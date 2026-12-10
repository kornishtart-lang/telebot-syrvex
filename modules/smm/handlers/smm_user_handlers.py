"""smm_user_handlers — المعالجات الرئيسية لموديول SMM.

يُعرِّف هذا الملف ``router = Router(name="smm_user")`` الموحَّد ويُستورَد
من باقي ملفات ``smm_user_*.py``. يحتوي على الشاشة الرئيسية، اختيار المزوّد،
البحث inline للخدمات، اختيار الخدمة (chosen_inline_result)، إدخال الرابط
والكمية، تغيير الرابط/الكمية، تأكيد الشراء (من smm_user_input هنا للترتيب)،
والسجل.

[PHASE_14] نمط modules/sms/handlers/sms_user_handlers.py بحقول SMM (خطة
§3.4-1→9). لا توجد معالجات legacy (خطة §3.4-14: لا بادئات smm تاريخية).

[HOTFIX-3 / تقرير الإطلاق]:
  - الشاشة الرئيسية: مساران أساسيان جديدان — التصفّح المنظَّم (smm_browse
    في smm_catalog_handlers) والبحث النصي داخل البوت (smm_search) — البحث
    inline يبقى مساراً مساعداً لا المسار الوحيد.
  - البحث inline: بحث مرتَّب متعدد الكلمات (search_ranked) بمرادفات عربية،
    والاستعلام الفارغ يعرض خدمات منظَّمة بأولوية المنصات الشائعة — لا
    «الخدمات الشائعة» بترتيب المزوّد الخام.
  - **أسعار البيع فقط**: وصف النتيجة يعرض سعر البيع لكل 1000 (بالهامش
    الحالي) — سعر المزوّد الخام لا يُعرض للعميل في أي مكان.
  - خطوة الكمية: مساعدتان مشتركتان ``_send_quantity_prompt`` و
    ``_finalize_quantity`` تستهلكهما مسار النص وأزرار الكميات الجاهزة
    (smm_catalog_handlers.smm_quantity_preset) — والقفل الزمني للسعر صار
    قابلاً للضبط (smm_price_lock_seconds، افتراضي 600 بدل 60).

**درس PHASE_13 hotfix-2:** بادئة البحث inline ``smm:`` مسجَّلة في
_KNOWN_INLINE_PREFIXES بالوسيط auth — الاختيار (chosen_inline_result) لا
يجوز أن يُبتلع بتقييد المعدل (اختبار رجعة في tests/smm/test_smm_integration).
"""
import logging
from datetime import datetime, timezone
from decimal import Decimal

from aiogram import Router, F, Bot
from aiogram.types import (
    CallbackQuery, InlineQuery, ChosenInlineResult,
    InlineQueryResultArticle, InputTextMessageContent,
    InlineKeyboardButton,
)
from aiogram.fsm.context import FSMContext
from aiogram.utils.keyboard import InlineKeyboardBuilder

from services.settings_service import settings_service
from modules.smm.services.smm_types import SmmServiceInfo
from utils.translations import get_text
from utils.callback_factories import (
    CategoryCallback, SmmProviderCallback, SmmHistoryCallback,
    SmmOrderCallback,
)
from utils.i18n import fetch_user_language
from utils.callback_answers import answer_once
from utils.state_hygiene import _clear_journey_state
from utils.keyboards import append_home_row

# استيراد المساعدات المشتركة
from .smm_user_validators import (
    _check_smm_enabled, _is_valid_link, _is_valid_quantity,
    _active_provider, MAX_LINK_LENGTH,
)
from .smm_states import SmmState
from .smm_user_keyboards import (
    build_confirm_keyboard, build_quantity_presets_keyboard, STATUS_ICONS,
    input_cancel_button,
)
from modules.smm.services.catalog import (
    build_catalog, compute_unit_sell_cents, format_cents,
    search_ranked, truncate,
)

logger = logging.getLogger(__name__)
router = Router(name="smm_user")

# منصات شائعة للاستعلام الفارغ (خطة §3.4-3: أول 15) — [HOTFIX-3] تُستخدم
# الآن لترتيب المنصات في العرض المنظَّم لا كفلترة substring خام.
POPULAR_PLATFORMS = (
    "instagram", "tiktok", "youtube", "facebook", "telegram",
    "twitter", "x", "spotify", "snapchat", "twitch", "linkedin",
)

# عدد نتائج البحث inline (حد تيليجرام المريح للاستعراض)
INLINE_RESULTS_LIMIT = 20


def _smm_main_keyboard(lang: str) -> "InlineKeyboardBuilder":
    """لوحة الشاشة الرئيسية — التصفّح والبحث مساران أساسيان (صفوف أزرار
    جاهزة تُدمج في لوحة الشاشة عبر export/row — aiogram بلا .rows)."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("smm_browse_btn", lang), callback_data="smm_browse"))
    builder.row(InlineKeyboardButton(
        text=get_text("smm_search_btn_inbot", lang), callback_data="smm_search"))
    return builder


def _merge_rows(target: InlineKeyboardBuilder, source: InlineKeyboardBuilder):
    """دمج صفوف لوحة مصدر في لوحة هدف (aiogram: export() يعيد الصفوف)."""
    for row in source.export():
        target.row(*row)


# ── 1) الشاشة الرئيسية ────────────────────────────────────────────────────

@router.callback_query(F.data == "smm_main")
async def smm_main(callback: CallbackQuery, state: FSMContext):
    if not await _check_smm_enabled(callback):
        return
    # [NAV-CAT v3.0 / المرحلة 6 — قياس الأساس 6.5/M2] بصمة قياس (بلا أي
    # تغيير سلوك): تُحسب متوسطات نقرات الوصول لبطاقة الخدمة من هذه البصمة
    # وبصمات شاشات الكتالوج (scripts/measure_navcat_baseline.py).
    logger.info("[NAV-CAT] screen=smm_main user=%s",
                callback.from_user.id)
    # [NAV-CAT v3.0 / P0-0.3 — P-37] جذر الميزة: مسح رحلة الشاشات السابقة
    # (بحث/رحلة شراء سابقة) بحفظ صريح — لا update_data فوق بيانات عتيقة.
    await _clear_journey_state(state)
    await answer_once(callback)
    lang = await fetch_user_language(callback.from_user.id)

    from modules.smm.services.provider_registry import get_all_providers
    providers = get_all_providers()
    builder = InlineKeyboardBuilder()

    if len(providers) == 1:
        single_id = next(iter(providers))
        await state.update_data(
            selected_provider_id=single_id,
            smm_origin_chat_id=callback.message.chat.id,
            smm_origin_msg_id=callback.message.message_id,
        )
        # [HOTFIX-3] المساران الأساسيان: تصفّح منظَّم + بحث نصي داخل البوت
        _merge_rows(builder, _smm_main_keyboard(lang))
        builder.row(InlineKeyboardButton(
            text=get_text("smm_search_inline_btn", lang),
            switch_inline_query_current_chat="smm:"))
        builder.row(InlineKeyboardButton(text=get_text("smm_my_orders_btn", lang),
                                         callback_data="smm_history"))
        # [PHASE_13-U2 نفس نمط SMS] الرجوع إلى شاشة المتجر — الشاشة الأم للميزة
        builder.row(InlineKeyboardButton(
            text=get_text("btn_back", lang),
            callback_data=CategoryCallback(action="browse").pack()))
        # [NAV-CAT v3.0 / P0-0.2 — R3] شاشة عمق ≥2: صف [🏠 الرئيسية] بعد الرجوع
        append_home_row(builder, lang)
        text = get_text("smm_main_prompt", lang)
    else:
        await state.update_data(
            smm_origin_chat_id=callback.message.chat.id,
            smm_origin_msg_id=callback.message.message_id,
        )
        for p_id, provider in providers.items():
            display = getattr(provider, "display_name", p_id)
            builder.row(InlineKeyboardButton(
                text=f"🖥 {display}",
                callback_data=SmmProviderCallback(provider_id=p_id).pack()))
        builder.row(InlineKeyboardButton(text=get_text("smm_my_orders_btn", lang),
                                         callback_data="smm_history"))
        builder.row(InlineKeyboardButton(
            text=get_text("btn_back", lang),
            callback_data=CategoryCallback(action="browse").pack()))
        # [NAV-CAT v3.0 / P0-0.2 — R3] صف [🏠 الرئيسية] بعد صف الرجوع
        append_home_row(builder, lang)
        text = get_text("smm_main_choose_server", lang)

    try:
        await callback.message.edit_text(text, parse_mode="HTML",
                                          reply_markup=builder.as_markup())
    except Exception:
        await callback.message.answer(text, parse_mode="HTML",
                                       reply_markup=builder.as_markup())


# ── 2) اختيار المزوّد (عند تعددها) ────────────────────────────────────────

# [NAV-CAT v3.0 / المرحلة 5 — 5.10] القيد F.admin == 0: صف المزود في جذر
# لوحة المزودين (admin=1) يفتح لوحة القسم الإدارية من smm_admin — ليس
# منتقي الزبون. الكولباكات القديمة (بلا الحقل) تُفك بـ 0 فتبقى هنا.
@router.callback_query(SmmProviderCallback.filter(F.admin == 0))
async def smm_select_provider(callback: CallbackQuery,
                              callback_data: SmmProviderCallback,
                              state: FSMContext):
    if not await _check_smm_enabled(callback):
        return
    # [NAV-CAT v3.0 / P0-0.12] شاشة عرض صرفة: إسقاط حالة FSM العتيقة —
    # المدخل العشوائي بعدها لا يُستهلك بأي انتظار سابق.
    await state.set_state(None)
    from modules.smm.services.provider_registry import get_provider
    provider = get_provider(callback_data.provider_id)
    lang = await fetch_user_language(callback.from_user.id)
    if not provider:
        await answer_once(callback, get_text("err_provider_unavailable", lang),
                          show_alert=True)
        return
    await state.update_data(
        selected_provider_id=callback_data.provider_id,
        smm_origin_chat_id=callback.message.chat.id,
        smm_origin_msg_id=callback.message.message_id,
    )
    display = getattr(provider, "display_name", callback_data.provider_id)
    builder = InlineKeyboardBuilder()
    _merge_rows(builder, _smm_main_keyboard(lang))
    builder.row(InlineKeyboardButton(
        text=get_text("smm_search_inline_btn", lang),
        switch_inline_query_current_chat="smm:"))
    builder.row(InlineKeyboardButton(text=get_text("smm_my_orders_btn", lang),
                                     callback_data="smm_history"))
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=CategoryCallback(action="browse").pack()))
    # [NAV-CAT v3.0 / P0-0.2 — R3] صف [🏠 الرئيسية] بعد صف الرجوع
    append_home_row(builder, lang)
    await callback.message.edit_text(
        get_text("smm_provider_selected", lang, name=display),
        reply_markup=builder.as_markup(), parse_mode="HTML",
    )
    await answer_once(callback)


# ── 3) البحث inline عن الخدمات (بادئة smm:) ──────────────────────────────

async def _inline_popular(services: list) -> list:
    """خدمات منظَّمة للاستعلام الفارغ: أول 3 خدمات من كل منصة شائعة بترتيب
    POPULAR_PLATFORMS ثم بقية المنصات أبجدياً — حد 15 خدمة (خطة §3.4-3
    محفوظ رقمياً؛ الترتيب صار منظَّماً لا بترتيب رد المزوّد)."""
    catalog = build_catalog(services)
    picked: list = []
    seen_platforms: set = set()
    ordered = []
    # المنصات الشائعة أولاً (بترتيبها)، ثم البقية أبجدياً
    display_to_popular = {}
    for kw in POPULAR_PLATFORMS:
        for node in catalog:
            if node["platform"].lower() not in seen_platforms and kw in node["platform"].lower():
                ordered.append(node)
                seen_platforms.add(node["platform"].lower())
                display_to_popular[node["platform"]] = kw
    for node in catalog:
        if node["platform"].lower() not in seen_platforms:
            ordered.append(node)
            seen_platforms.add(node["platform"].lower())
    for node in ordered:
        for cat in node["categories"]:
            for svc in cat["services"][:3]:
                if len(picked) >= 15:
                    return picked
                picked.append(svc)
    return picked


@router.inline_query(F.query.startswith("smm:"))
async def smm_inline_search(inline_query: InlineQuery, state: FSMContext):
    lang = await fetch_user_language(inline_query.from_user.id)
    is_enabled = (await settings_service.get_setting("smm_enabled", "true")).lower() != "false"
    if not is_enabled:
        return await inline_query.answer(
            [],
            switch_pm_text=get_text("smm_service_disabled_short", lang),
            switch_pm_parameter="smm_disabled", cache_time=0)

    query = inline_query.query[4:].strip()
    try:
        # [NAV-CAT v3.0 / المرحلة 1 — P-61] مزوّد الحالة نفسه لمسار التصفّح
        # (_active_provider) — كان get_default_provider مباشراً فيعرض البحث
        # نتائج مزوّداً آخر غير المختار (لا اتساق مع مسار التصفّح/الشراء).
        provider = await _active_provider(state)
        all_services = await provider.get_services()
        if query:
            services = search_ranked(all_services, query,
                                     limit=INLINE_RESULTS_LIMIT)
        else:
            services = await _inline_popular(all_services)

        # [HOTFIX-3] سعر البيع فقط — هامش الربح الحالي مُطبَّق على الوصف
        # (سعر المزوّد الخام لا يُعرض للعميل أبداً).
        try:
            mult = Decimal(str(await settings_service.get_setting(
                "smm_profit_multiplier", "2.0")))
            if mult < Decimal("1.0"):
                mult = Decimal("1.0")
        except Exception:
            mult = Decimal("2.0")
        try:
            fee = int(await settings_service.get_setting(
                "smm_fixed_fee_cents", "0") or 0)
        except Exception:
            fee = 0

        results = []
        for srv in services[:INLINE_RESULTS_LIMIT]:
            srv_id = str(srv.get("service", srv.get("id", "")))
            srv_name = str(srv.get("name", srv_id))
            try:
                sell_cents = compute_unit_sell_cents(
                    srv.get("rate", "0"), mult, fee)
            except Exception:
                sell_cents = 0
            mn = srv.get("min", "?")
            mx = srv.get("max", "?")
            results.append(InlineQueryResultArticle(
                id=srv_id,
                title=truncate(srv_name, 70),
                description=get_text(
                    "smm_rate_hint", lang,
                    rate=format_cents(sell_cents), min=mn, max=mx),
                input_message_content=InputTextMessageContent(
                    message_text=get_text("smm_fetching_price_short", lang)),
            ))
        if not results:
            results.append(InlineQueryResultArticle(
                id="no_results",
                title=get_text("smm_no_results", lang),
                description=(f"'{query}'" if query else "—"),
                input_message_content=InputTextMessageContent(
                    message_text=get_text("smm_no_results", lang)),
            ))
        await inline_query.answer(results, cache_time=0)
    except Exception as e:
        logger.error(f"smm inline search error: {e}")
        await inline_query.answer([], cache_time=0)


# ── 4) اختيار الخدمة (chosen_inline_result — درس hotfix-2) ────────────────

@router.chosen_inline_result(F.query.startswith("smm:"))
async def smm_chosen_service(chosen: ChosenInlineResult, state: FSMContext, bot: Bot):
    srv_id = chosen.result_id
    if srv_id == "no_results":
        return
    user_id = chosen.from_user.id
    lang = await fetch_user_language(user_id)
    # جلب بيانات الخدمة الكاملة من الكاش عبر get_service (تحويل صارم —
    # تالف → استثناء يُبتلع مع تحذير وتجاهل)
    try:
        # [NAV-CAT v3.0 / المرحلة 1 — P-61] مزوّد الحالة نفسه — الشراء يجري
        # على المزوّد المختار لا على الافتراضي دائماً.
        provider = await _active_provider(state)
        info: SmmServiceInfo = await provider.get_service(srv_id)
    except Exception as exc:
        logger.warning(f"smm_chosen_service: get_service({srv_id}) فشل: {exc}")
        # [NAV-CAT v3.0 / المرحلة 1 — P-61] فشل الاختيار الصامت كان يترك
        # الرسالة الوسيطة «⏳ جاري احتساب السعر...» معلقة للأبد — تُحرَّر
        # إلى رسالة خطأ واضحة (لا لمس لرسالة الأصل هنا).
        if chosen.inline_message_id:
            try:
                await bot.edit_message_text(
                    text=get_text("smm_fetch_price_error", lang),
                    inline_message_id=chosen.inline_message_id,
                    parse_mode="HTML",
                )
            except Exception as edit_err:
                logger.warning(
                    f"smm_chosen_service: فشل تحرير رسالة الinline للخطأ: {edit_err}")
        return

    # تخزين كل حقول الخدمة في FSM (المرجع نفسه المستخدم عند حساب السعر
    # وعند التنفيذ — service_rate)
    await state.update_data(
        service_id=info.service_id,
        service_name=info.name,
        service_category=info.category,
        service_rate=str(info.rate),
        service_min=info.min_quantity,
        service_max=info.max_quantity,
        service_refill=info.refill,
        service_cancel=info.cancel,
    )
    await state.set_state(SmmState.waiting_link)

    data = await state.get_data()
    link_prompt = get_text("smm_link_prompt_service", lang,
                           service=str(info.name))
    origin_chat_id = data.get("smm_origin_chat_id")
    origin_msg_id = data.get("smm_origin_msg_id")

    # تعديل الرسالة الinline إلى مطالبة الرابط (edit_message_text
    # بـ inline_message_id — نمط sms_chosen_service بعد إصلاح delete الخاطئ)
    # [NAV-CAT v3.0 / المرحلة 1 — P-78] **رسالة واحدة فقط** — الأقرب
    # للاختيار (رسالة الinline): نجاح تعديلها يكفي، ورسالة الأصل (قائمة
    # smm_main) تبقى قائمة سليمة بلا ازدواج نفس النص على رسالتين.
    if chosen.inline_message_id:
        try:
            await bot.edit_message_text(
                text=link_prompt,
                inline_message_id=chosen.inline_message_id,
                parse_mode="HTML",
            )
            return
        except Exception as inline_e:
            logger.warning(
                f"smm_chosen_service inline edit failed — fallback للأصل: {inline_e}")

    # [NAV-CAT v3.0 / P0-0.8 — R2] مطالبة الرابط (مسار الinline) تحمل
    # [❌ إلغاء] — لا إحداثيات كتالوج هنا فعديم الحالة عبر CancelCallback
    # القائم (يمسح الرحلة ويعيد للقائمة). تُلحق بالرسالة داخل المحادثة
    # فقط (رسالة الinline بلا callback.message — تجنب معالجات تلمسها).
    cancel_kb = InlineKeyboardBuilder()
    cancel_kb.row(input_cancel_button(lang))
    cancel_markup = cancel_kb.as_markup()

    # fallback: لا رسالة inline قابلة للتعديل — رسالة الأصل (أو إرسال جديد)
    if origin_chat_id and origin_msg_id:
        try:
            await bot.edit_message_text(
                text=link_prompt,
                chat_id=origin_chat_id,
                message_id=origin_msg_id,
                parse_mode="HTML",
                reply_markup=cancel_markup,
            )
            return
        except Exception as e:
            logger.warning(f"smm_chosen_service edit failed: {e}")
    await bot.send_message(user_id, link_prompt, parse_mode="HTML",
                           reply_markup=cancel_markup)


# ── 5) إدخال الرابط ───────────────────────────────────────────────────────

@router.message(SmmState.waiting_link)
async def smm_receive_link(message, state: FSMContext):
    from aiogram.types import Message
    if not isinstance(message, Message):
        return
    lang = await fetch_user_language(message.from_user.id)
    value = (message.text or "").strip()
    if not _is_valid_link(value):
        await message.answer(get_text("smm_invalid_link", lang, max=MAX_LINK_LENGTH))
        return
    await state.update_data(target_link=value)
    await state.set_state(SmmState.waiting_quantity)
    await _send_quantity_prompt(message, state, lang)


# ── 6) إدخال الكمية + حساب السعر الحي ─────────────────────────────────────

async def _send_quantity_prompt(message, state: FSMContext, lang: str):
    """مطالبة الكمية — بطاقة الخدمة + سعر البيع لكل 1000 + أزرار كميات
    جاهزة (بضغطة) + إدخال نصي حر. مشتركة بين مسار النص ومسار العودة من
    التأكيد (تغيير الكمية) وأزرار الكميات الجاهزة."""
    data = await state.get_data()
    srv_min = int(data.get("service_min", 1) or 1)
    srv_max = int(data.get("service_max", 1000000) or 1000000)
    service_name = str(data.get("service_name", "") or "")
    # سعر البيع لكل 1000 بالهامش الحالي (لا سعر المزوّد الخام)
    unit_sell_txt = "—"
    try:
        mult = Decimal(str(await settings_service.get_setting(
            "smm_profit_multiplier", "2.0")))
        if mult < Decimal("1.0"):
            mult = Decimal("1.0")
        fee = int(await settings_service.get_setting(
            "smm_fixed_fee_cents", "0") or 0)
        unit_sell = compute_unit_sell_cents(
            data.get("service_rate", "0"), mult, fee)
        unit_sell_txt = format_cents(unit_sell)
    except Exception:
        pass
    text = get_text(
        "smm_quantity_prompt_service", lang,
        service=service_name, unit=unit_sell_txt,
        min=srv_min, max=srv_max)
    markup = build_quantity_presets_keyboard(
        lang, srv_min, srv_max, view_cb=data.get("smm_view_cb"))
    try:
        await message.edit_text(text, parse_mode="HTML", reply_markup=markup)
    except Exception:
        await message.answer(text, parse_mode="HTML", reply_markup=markup)


async def _read_price_lock_seconds() -> int:
    """قفل السعر الزمني قابل للضبط (smm_price_lock_seconds) — عبر القارئ
    الموحَّد ``utils/price_lock.read_price_lock_seconds`` (المهمة 1.8: الوحدتان
    SMM وSMS تقرآن المفتاح القائم نفسه بافتراضي موحَّد 300 ثانية قابل
    للإرجاع إلى 600 من الإعدادات)."""
    from utils.price_lock import read_price_lock_seconds
    return await read_price_lock_seconds()


async def _finalize_quantity(message, state: FSMContext, quantity: int,
                             lang: str) -> bool:
    """المسار المشترك لحسم الكمية: حساب السعر الحي بمعادلات §3.3-أ ثم
    بطاقة التأكيد. يُستهلك من مسار النص وأزرار الكميات الجاهزة.
    يعيد True عند النجاح."""
    data = await state.get_data()
    # حساب السعر الحي بمعادلات §3.3-أ من service_rate المخزّن (المرجع نفسه
    # المستخدم عند التنفيذ)
    from modules.smm.services.smm_service import (
        compute_cost_cents, compute_price_cents,
    )
    try:
        multiplier = Decimal(await settings_service.get_setting(
            "smm_profit_multiplier", "2.0"))
        if multiplier < Decimal("1.0"):
            multiplier = Decimal("1.0")
        fixed_fee = int(await settings_service.get_setting(
            "smm_fixed_fee_cents", "0") or 0)
        cost_cents = compute_cost_cents(Decimal(str(data.get("service_rate", "0"))),
                                        quantity)
        price_cents = compute_price_cents(cost_cents, multiplier, fixed_fee)
    except Exception as exc:
        logger.error(f"_finalize_quantity: فشل حساب السعر: {exc}")
        return False

    await state.update_data(
        quantity=quantity,
        cost_cents=cost_cents,
        price_cents=price_cents,
        price_lock_ts=datetime.now(timezone.utc).isoformat(),
    )
    await state.set_state(SmmState.waiting_confirm)

    link = str(data.get("target_link", ""))
    # كل قيم العرض عبر esc() — روابط تحتوي & و < (سلوك §3.10-د-28، نفس
    # بطاقة الطلب)؛ الرابط يُعرض كاملاً للمستخدم (عنصر مراجعة — OD-3).
    from utils.security import esc
    text = get_text(
        "smm_confirm_text", lang,
        service=esc(str(data.get("service_name", data.get("service_id", "")))),
        link=esc(link),
        qty=quantity,
        price=f"{price_cents / 100:.2f}",
    )
    # [NAV-CAT v3.0 / المرحلة 1 — P-03] [رجوع] التأكيد يعود لبطاقة الخدمة
    # المُرمّزة في الرحلة (smm_view_cb) بدل smm_main العمياء — بلا وجهة
    # (رحلة inline) يبقى السلوك القائم.
    confirm_markup = build_confirm_keyboard(lang, view_cb=data.get("smm_view_cb"))
    try:
        await message.edit_text(text, parse_mode="HTML",
                                reply_markup=confirm_markup)
    except Exception:
        await message.answer(text, parse_mode="HTML",
                             reply_markup=confirm_markup)
    return True


@router.message(SmmState.waiting_quantity)
async def smm_receive_quantity(message, state: FSMContext):
    from aiogram.types import Message
    if not isinstance(message, Message):
        return
    lang = await fetch_user_language(message.from_user.id)
    data = await state.get_data()
    srv_min = data.get("service_min", 1)
    srv_max = data.get("service_max", 1000000)
    raw = (message.text or "").strip()
    if not _is_valid_quantity(raw, srv_min, srv_max):
        await message.answer(get_text("smm_invalid_quantity", lang,
                                       min=srv_min, max=srv_max))
        return
    quantity = int(raw)
    ok = await _finalize_quantity(message, state, quantity, lang)
    if not ok:
        await message.answer(get_text("smm_fetch_price_error", lang))


# ── 7) تغيير الرابط/الكمية (عودة نظيفة للرحلة) ───────────────────────────

@router.callback_query(F.data == "smm_change_link", SmmState.waiting_confirm)
async def smm_change_link(callback: CallbackQuery, state: FSMContext):
    if not await _check_smm_enabled(callback):
        return
    lang = await fetch_user_language(callback.from_user.id)
    await state.set_state(SmmState.waiting_link)
    await answer_once(callback)
    data = await state.get_data()
    text = get_text("smm_link_prompt_service", lang,
                    service=str(data.get("service_name", "")))
    # [NAV-CAT v3.0 / P0-0.8 — R2] نفس عقد إلغاء مطالبة الرابط: بطاقة
    # الخدمة الأصل إن وُجدت في بيانات الرحلة وإلا الإلغاء العام.
    builder = InlineKeyboardBuilder()
    builder.row(input_cancel_button(lang, data.get("smm_view_cb")))
    try:
        await callback.message.edit_text(text, parse_mode="HTML",
                                         reply_markup=builder.as_markup())
    except Exception:
        await callback.message.answer(text, parse_mode="HTML",
                                       reply_markup=builder.as_markup())


# ── 8) تأكيد الشراء ───────────────────────────────────────────────────────
# (معرَّف في smm_user_input.py — يستورد الـ router من هنا)

# ── 9) السجل (مرقّم — 8 طلبات بالصفحة) ────────────────────────────────────

HISTORY_PAGE_SIZE = 8
#: سقف السجل المعروض — شارة «آخر {limit} طلباً» الصادقة ([NAV-CAT v3.0 /
#: المرحلة 1 — P-14]: العدد نفسه الذي يجلبه get_user_orders).
HISTORY_LIMIT = 50


async def _render_history(user_id: int, page: int, lang: str):
    from modules.smm.services.smm_service import smm_service
    orders = await smm_service.get_user_orders(user_id, limit=HISTORY_LIMIT)
    if not orders:
        return None, None, 0, 0
    total = len(orders)
    pages = max(1, (total + HISTORY_PAGE_SIZE - 1) // HISTORY_PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    slice_ = orders[page * HISTORY_PAGE_SIZE:(page + 1) * HISTORY_PAGE_SIZE]
    from utils.security import esc
    text = get_text("smm_orders_title", lang,
                    page=page + 1, pages=pages)
    # [NAV-CAT v3.0 / المرحلة 1 — P-14] شارة «آخر 50 طلباً» الصادقة — السجل
    # يعرض آخر HISTORY_LIMIT طلباً لا كل التاريخ.
    text += get_text("smm_history_badge", lang, limit=HISTORY_LIMIT) + "\n"
    # [NAV-CAT v3.0 / المرحلة 1 — P-75] سطر السجل عبر قالب i18n
    # (smm_history_line) — كان f-string مبيناً خارج الترجمة بالكامل.
    for o in slice_:
        icon = STATUS_ICONS.get(str(o.status), "❓")
        text += get_text(
            "smm_history_line", lang,
            icon=icon, id=o.id, service=esc(o.service_name),
            qty=o.quantity, price=f"{o.price_cents / 100:.2f}")
    builder = InlineKeyboardBuilder()
    # [NAV-CAT v3.0 / المرحلة 1 — P-14/P-53] زر لكل طلب يفتح بطاقته — المعالج
    # (smm_ord:view في smm_user_input) كان موجوداً ولا زر يصدره: السطر النصي
    # كان ميتاً بلا طريقة لفتح الطلب. ``page`` تُرمَّز في الزر كي يعيد [رجوع]
    # البطاقة لنفس صفحة السجل (P-15).
    for o in slice_:
        builder.row(InlineKeyboardButton(
            text=get_text("smm_history_btn", lang,
                          id=o.id, service=truncate(o.service_name, 30)),
            callback_data=SmmOrderCallback(
                action="view", order_id=o.id, page=page).pack()))
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(
            text=get_text("btn_prev", lang),
            callback_data=SmmHistoryCallback(page=page - 1).pack()))
    if page < pages - 1:
        nav.append(InlineKeyboardButton(
            text=get_text("btn_next", lang),
            callback_data=SmmHistoryCallback(page=page + 1).pack()))
    if nav:
        builder.row(*nav)
    builder.row(InlineKeyboardButton(text=get_text("btn_back", lang),
                                     callback_data="smm_main"))
    # [NAV-CAT v3.0 / P0-0.2 — R3] صف [🏠 الرئيسية] بعد صف الرجوع
    append_home_row(builder, lang)
    return text, builder.as_markup(), page, pages


@router.callback_query(F.data == "smm_history")
async def smm_history(callback: CallbackQuery, state: FSMContext):
    if not await _check_smm_enabled(callback):
        return
    # [NAV-CAT v3.0 / P0-0.12] شاشة عرض صرفة: إسقاط حالة FSM العتيقة.
    await state.set_state(None)
    lang = await fetch_user_language(callback.from_user.id)
    text, markup, _, _ = await _render_history(callback.from_user.id, 0, lang)
    if text is None:
        return await answer_once(callback, get_text("smm_no_orders", lang),
                                 show_alert=True)
    await answer_once(callback)
    try:
        await callback.message.edit_text(text, parse_mode="HTML",
                                          reply_markup=markup)
    except Exception:
        await callback.message.answer(text, parse_mode="HTML",
                                       reply_markup=markup)


@router.callback_query(SmmHistoryCallback.filter())
async def smm_history_page(callback: CallbackQuery,
                          callback_data: SmmHistoryCallback,
                          state: FSMContext):
    if not await _check_smm_enabled(callback):
        return
    # [NAV-CAT v3.0 / P0-0.12] شاشة عرض صرفة: إسقاط حالة FSM العتيقة.
    await state.set_state(None)
    lang = await fetch_user_language(callback.from_user.id)
    text, markup, _, _ = await _render_history(
        callback.from_user.id, callback_data.page, lang)
    if text is None:
        return await answer_once(callback, get_text("smm_no_orders", lang),
                                 show_alert=True)
    await answer_once(callback)
    try:
        await callback.message.edit_text(text, parse_mode="HTML",
                                          reply_markup=markup)
    except Exception:
        await callback.message.answer(text, parse_mode="HTML",
                                       reply_markup=markup)


__all__ = [
    "router",
    "POPULAR_PLATFORMS",
    "INLINE_RESULTS_LIMIT",
    "HISTORY_PAGE_SIZE",
    "HISTORY_LIMIT",
    "smm_main",
    "smm_select_provider",
    "smm_inline_search",
    "smm_chosen_service",
    "smm_receive_link",
    "smm_receive_quantity",
    "smm_change_link",
    "smm_history",
    "smm_history_page",
    "_send_quantity_prompt",
    "_finalize_quantity",
    "_read_price_lock_seconds",
    "_inline_popular",
    "logger",
]
