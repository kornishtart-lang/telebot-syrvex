"""sms_user_handlers — المعالجات الرئيسية لموديول SMS.

يُعرِّف هذا الملف ``router = Router(name="sms_user")`` الموحَّد ويُستورَد
من باقي ملفات ``sms_user_*.py``. يحتوي على القائمة الرئيسية، اختيار المزود،
البحث inline للخدمات والدول، اختيار الدولة، السجل، ومعالجات legacy.

تم نقل هذه الدوال من ``sms_user.py`` الأصلي دون تغيير في المنطق كجزء من
المرحلة 2 (الجولة 3) من إعادة الهيكلة.

الاختبارات:
  - ``test_C10_sms_provider_callback_filter_registered`` يتطلب وجود النص
    ``SmsProviderCallback.filter`` — هذا الموديول يُسجِّله عبر decorator.
  - ``test_C11_sms_main_uses_get_all_providers`` يتطلب وجود ``get_all_providers``
    — يُستخدَم فعلياً في ``sms_main``.
"""
import logging
from decimal import Decimal
from datetime import datetime, timezone

from aiogram import Router, F, Bot
from aiogram.types import (
    CallbackQuery, InlineQuery, ChosenInlineResult,
    InlineQueryResultArticle, InputTextMessageContent,
    InlineKeyboardButton,
)
from aiogram.fsm.context import FSMContext
from aiogram.utils.keyboard import InlineKeyboardBuilder

from services.settings_service import settings_service
from modules.sms.services.smspool import SMSPoolError
from modules.sms.services.provider_registry import get_default_provider as _get_sms_client  # [BUG-05 FIX]
from utils.translations import get_text
from utils.security import esc
from utils.callback_factories import (
    CategoryCallback, SmsProviderCallback, SmsHistoryCallback, SmsOrderCallback,
)
# [DRY-FIX-1 + Round3 i18n] مساعد اللغة الموحَّد عبر utils.i18n
from utils.i18n import fetch_user_language
from utils.callback_answers import answer_once
from utils.state_hygiene import _clear_journey_state
from utils.keyboards import append_home_row

# استيراد المساعدات المشتركة
from .sms_user_validators import _check_sms_enabled, _is_valid_id, _get_user_balance_cents
from .sms_user_keyboards import (
    _build_country_picker_content, _show_active_order,
    build_confirm_keyboard, _get_margin, STATUS_ICONS,
)
from modules.sms.services.catalog import service_price_hint, truncate
# SmsState يُستورَد داخل الدوال (lazy) — نفس نمط الكود الأصلي.

logger = logging.getLogger(__name__)
router = Router(name="sms_user")


@router.callback_query(F.data == "sms_main")
async def sms_main(callback: CallbackQuery, state: FSMContext):
    if not await _check_sms_enabled(callback):
        return
    # [NAV-CAT v3.0 / P0-0.3 — P-37] جذر الميزة: مسح رحلة الشاشات السابقة
    # بحفظ صريح — لا update_data فوق بيانات عتيقة (نفس عقد smm_main).
    await _clear_journey_state(state)
    await answer_once(callback)
    lang = await fetch_user_language(callback.from_user.id)

    from modules.sms.services.provider_registry import get_all_providers
    providers = get_all_providers()
    builder = InlineKeyboardBuilder()

    if len(providers) == 1:
        single_id = next(iter(providers))
        await state.update_data(
            selected_provider_id=single_id,
            sms_origin_chat_id=callback.message.chat.id,
            sms_origin_msg_id=callback.message.message_id
        )
        # [NAV-CAT v3.0 / المرحلة 3 — 3.1/P-42] «تصفّح الخدمات» داخل البوت:
        # المسار الرئيسي المنظّم (خدمات مرقّمة → دول مرقّمة) — لم يكن
        # موجوداً والدخول الوحيد كان البحث inline بحد 20 نتيجة.
        builder.row(InlineKeyboardButton(
            text=get_text("sms_browse_btn", lang),
            callback_data="sms_browse"))
        builder.row(InlineKeyboardButton(
            text=get_text("sms_search_btn", lang),
            switch_inline_query_current_chat="sms:"
        ))
        builder.row(InlineKeyboardButton(text=get_text("sms_my_orders_btn", lang), callback_data="sms_history"))
        # [PHASE_13 / عيب 3] الرجوع إلى شاشة المتجر — الشاشة الأم للميزة
        # بعد انتقال زر الدخول إليها (الانحراف الموثق U2). category:browse
        # عام (None) في خريطة الصلاحيات — يعمل لكل المستخدمين.
        builder.row(InlineKeyboardButton(
            text=get_text("btn_back", lang), callback_data=CategoryCallback(action="browse").pack()))
        # [NAV-CAT v3.0 / P0-0.2 — R3] شاشة عمق ≥2: صف [🏠 الرئيسية] بعد الرجوع
        append_home_row(builder, lang)
        text = get_text("sms_main_prompt", lang)
    else:
        await state.update_data(
            sms_origin_chat_id=callback.message.chat.id,
            sms_origin_msg_id=callback.message.message_id
        )
        for p_id, provider in providers.items():
            display = getattr(provider, "display_name", p_id)
            builder.row(InlineKeyboardButton(text=f"🖥 {display}", callback_data=SmsProviderCallback(provider_id=p_id).pack()))
        builder.row(InlineKeyboardButton(text=get_text("sms_my_orders_btn", lang), callback_data="sms_history"))
        # [PHASE_13 / عيب 3] الرجوع إلى شاشة المتجر — الشاشة الأم للميزة
        # بعد انتقال زر الدخول إليها (الانحراف الموثق U2). category:browse
        # عام (None) في خريطة الصلاحيات — يعمل لكل المستخدمين.
        builder.row(InlineKeyboardButton(text=get_text("btn_back", lang), callback_data=CategoryCallback(action="browse").pack()))
        # [NAV-CAT v3.0 / P0-0.2 — R3] صف [🏠 الرئيسية] بعد صف الرجوع
        append_home_row(builder, lang)
        text = get_text("sms_main_choose_server", lang)

    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=builder.as_markup())
    except Exception:
        await callback.message.answer(text, parse_mode="HTML", reply_markup=builder.as_markup())


# [NAV-CAT v3.0 / المرحلة 5 — 5.10] القيد F.admin == 0: صف المزود في جذر
# لوحة المزودين (admin=1) يفتح لوحة القسم الإدارية من sms_admin — ليس
# منتقي الزبون. الكولباكات القديمة (بلا الحقل) تُفك بـ 0 فتبقى هنا.
@router.callback_query(SmsProviderCallback.filter(F.admin == 0))
async def sms_select_provider(callback: CallbackQuery, callback_data: SmsProviderCallback, state: FSMContext):
    if not await _check_sms_enabled(callback):
        return
    # [NAV-CAT v3.0 / P0-0.12] شاشة عرض صرفة: إسقاط حالة FSM العتيقة.
    await state.set_state(None)
    from modules.sms.services.provider_registry import get_provider
    provider = get_provider(callback_data.provider_id)
    lang = await fetch_user_language(callback.from_user.id)
    if not provider:
        await answer_once(callback, get_text("err_provider_unavailable", lang), show_alert=True)
        return
    await state.update_data(
        selected_provider_id=callback_data.provider_id,
        sms_origin_chat_id=callback.message.chat.id,
        sms_origin_msg_id=callback.message.message_id
    )
    display = getattr(provider, "display_name", callback_data.provider_id)
    builder = InlineKeyboardBuilder()
    # [NAV-CAT v3.0 / المرحلة 3 — 3.1/P-42] نفس مسار التصفّح بعد اختيار المزوّد.
    builder.row(InlineKeyboardButton(
        text=get_text("sms_browse_btn", lang), callback_data="sms_browse"))
    builder.row(InlineKeyboardButton(text=get_text("sms_search_btn", lang), switch_inline_query_current_chat="sms:"))
    builder.row(InlineKeyboardButton(text=get_text("sms_my_orders_btn", lang), callback_data="sms_history"))
    # [PHASE_13 / عيب 3] الرجوع إلى شاشة المتجر — الشاشة الأم للميزة
    # بعد انتقال زر الدخول إليها (الانحراف الموثق U2). category:browse
    # عام (None) في خريطة الصلاحيات — يعمل لكل المستخدمين.
    builder.row(InlineKeyboardButton(text=get_text("btn_back", lang), callback_data=CategoryCallback(action="browse").pack()))
    # [NAV-CAT v3.0 / P0-0.2 — R3] صف [🏠 الرئيسية] بعد صف الرجوع
    append_home_row(builder, lang)
    await callback.message.edit_text(
        get_text("sms_provider_selected", lang, name=display),
        reply_markup=builder.as_markup(), parse_mode="HTML"
    )
    await answer_once(callback)


@router.inline_query(F.query.startswith("sms:"))
async def sms_inline_search(inline_query: InlineQuery):
    lang = await fetch_user_language(inline_query.from_user.id)
    is_enabled = (await settings_service.get_setting("sms_enabled", "true")).lower() != "false"
    if not is_enabled:
        return await inline_query.answer([], switch_pm_text=get_text("sms_service_disabled_short", lang),
            switch_pm_parameter="sms_disabled", cache_time=0)

    query = inline_query.query[4:].strip()
    try:
        if query:
            services = await _get_sms_client().search_services(query)
        else:
            all_services = await _get_sms_client().get_services()
            popular_names = ["telegram","whatsapp","google","facebook","instagram",
                             "twitter","tiktok","snapchat","microsoft","apple",
                             "amazon","netflix","discord","uber","paypal"]
            services = [s for s in all_services
                        if any(p in s.get("name","").lower() for p in popular_names)][:15]

        results = []
        # [NAV-CAT v3.0 / المرحلة 3 — 3.4/P-23] وصف النتيجة يعرض سعر
        # البيع الابتدائي «من X.XX$» إن وفره المزود بدل النص الإرشادي
        # العام — وغياب السعر يتراجع للنص القائم (السعر عند الضغط).
        mult, fee = await _get_margin()
        price_tpl = get_text("sms_inline_price_from", lang)
        for srv in services[:20]:
            srv_id   = str(srv.get('ID') or srv.get('id',''))
            srv_name = srv.get('name', srv_id)
            hint = service_price_hint(srv, mult, fee, price_tpl) \
                or get_text("sms_select_country_hint", lang)
            results.append(InlineQueryResultArticle(
                id=srv_id,
                title=f"📱 {srv_name}",
                description=hint,
                input_message_content=InputTextMessageContent(message_text=f"⏳ {srv_name}...")
            ))
        if not results:
            results.append(InlineQueryResultArticle(
                id="no_results",
                title=get_text("sms_no_results", lang, query=query) if query else "❌",
                description=f"'{query}'",
                input_message_content=InputTextMessageContent(message_text=get_text("sms_api_error", lang))
            ))
        await inline_query.answer(results, cache_time=0)
    except Exception as e:
        logger.error(f"sms inline search error: {e}")
        # [NAV-CAT v3.0 / المرحلة 3 — 3.12] خطأ API في بحث inline يُظهر
        # سبب الانقطاع بدل قائمة فارغة صامتة — نتيجة واحدة تشرح العطل.
        await inline_query.answer([InlineQueryResultArticle(
            id="api_error",
            title=get_text("sms_inline_unavailable_title", lang),
            description=get_text("sms_inline_unavailable_desc", lang),
            input_message_content=InputTextMessageContent(
                message_text=get_text("sms_api_error", lang)),
        )], cache_time=0)


@router.chosen_inline_result(F.query.startswith("sms:"))
async def sms_chosen_service(chosen: ChosenInlineResult, state: FSMContext, bot: Bot):
    srv_id = chosen.result_id
    # [NAV-CAT v3.0 / المرحلة 3 — 3.12] "api_error" نتيجة شرح العطل —
    # ليست خدمة قابلة للاختيار (كانت تفتح منتقي دولة لمعرّف وهمي).
    if srv_id in ("no_results", "api_error"):
        return
    user_id = chosen.from_user.id
    lang = await fetch_user_language(user_id)
    try:
        all_services = await _get_sms_client().get_services()
        srv_name = next((s.get('name', srv_id) for s in all_services
                         if str(s.get('ID', s.get('id',''))) == srv_id), srv_id)
    except Exception:
        srv_name = srv_id

    await state.update_data(service_id=srv_id, service_name=srv_name)
    data = await state.get_data()
    origin_chat_id = data.get("sms_origin_chat_id")
    origin_msg_id  = data.get("sms_origin_msg_id")
    # [NAV-CAT v3.0 / المرحلة 3 — 3.3/3.6] المنتقي المرقّم الكامل مع سياق
    # رجوع صادق إلى شاشة التصفّح الجديدة (sms_browse) بدل sms_main
    # بالتسمية المضلِّلة القديمة — وتخزين موضع المنتقي لترقيم صفحاته
    # ولزر «تغيير الدولة» من شاشة التأكيد.
    await state.update_data(sms_picker_page=0, sms_picker_back="sms_browse")
    text, markup = await _build_country_picker_content(srv_id, srv_name, lang)

    if origin_chat_id and origin_msg_id:
        try:
            await bot.edit_message_text(text=text, chat_id=origin_chat_id, message_id=origin_msg_id,
                                        parse_mode="HTML", reply_markup=markup)
            # استخدم edit_message_text(inline_message_id=...)
            # بدل bot.delete_message(chat_id, message_id=inline_message_id).
            # الكود القديم كان يمرّر inline_message_id كـ message_id عادي لـ
            # delete_message — وهذا API خاطئ (inline_message_id ليس message_id
            # ولا يُحذف بهذه الطريقة). الاستدعاء كان يفشل بصمت ويُلتقط في try/except.
            # الآن نُعدِّل الرسالة الـ inline لتُظهر المحتوى الفعلي بدل "⏳ ..." المؤقت.
            if chosen.inline_message_id:
                try:
                    await bot.edit_message_text(
                        text=text,
                        inline_message_id=chosen.inline_message_id,
                        parse_mode="HTML",
                        reply_markup=markup,
                    )
                except Exception as inline_e:
                    logger.warning(f"sms_chosen_service inline edit failed: {inline_e}")
            return
        except Exception as e:
            logger.warning(f"sms_chosen_service edit failed: {e}")
    await bot.send_message(user_id, text, parse_mode="HTML", reply_markup=markup)


@router.inline_query(F.query.startswith("smsc:"))
async def sms_inline_country_search(inline_query: InlineQuery):
    lang = await fetch_user_language(inline_query.from_user.id)
    raw = inline_query.query[5:]
    if ":" in raw:
        srv_id, _, search = raw.partition(":")
        search = search.strip()
    else:
        await inline_query.answer([], cache_time=0)
        return
    try:
        all_countries = await _get_sms_client().get_countries()
        if search:
            countries = [c for c in all_countries if search.lower() in c.get("name","").lower()][:20]
        else:
            popular_ids = {"1","2","3","23","24","21","6","13","19","5","8","10"}
            countries = [c for c in all_countries if str(c.get('ID',c.get('id',''))) in popular_ids][:12]
            if not countries:
                countries = all_countries[:12]

        FLAGS = {"US":"🇺🇸","GB":"🇬🇧","NL":"🇳🇱","FR":"🇫🇷","DE":"🇩🇪","PL":"🇵🇱",
                 "SE":"🇸🇪","RO":"🇷🇴","DK":"🇩🇰","LV":"🇱🇻","PT":"🇵🇹","EE":"🇪🇪"}
        results = []
        for c in countries:
            c_id   = str(c.get('ID', c.get('id','')))
            c_name = c.get('name', c_id)
            flag   = FLAGS.get(c.get("short_name",""), "🌍")
            results.append(InlineQueryResultArticle(
                id=f"{srv_id}:{c_id}",
                title=f"{flag} {c_name}",
                description=get_text("sms_show_price_hint", lang),
                input_message_content=InputTextMessageContent(message_text=f"⏳ {flag} {c_name}...")
            ))
        if not results:
            results.append(InlineQueryResultArticle(
                id="no_country",
                title=get_text("sms_no_results", lang, query=search),
                description=search,
                input_message_content=InputTextMessageContent(message_text=get_text("sms_api_error", lang))
            ))
        await inline_query.answer(results, cache_time=0)
    except Exception as e:
        logger.error(f"Country inline search error: {e}")
        # [NAV-CAT v3.0 / المرحلة 3 — 3.12] إظهار سبب الانقطاع بدل قائمة
        # فارغة صامتة — نفس عقد بحث الخدمات أعلاه (id بلا ":" فيتجاهله
        # sms_chosen_country عبر حارس ":" not in result_id).
        await inline_query.answer([InlineQueryResultArticle(
            id="api_error",
            title=get_text("sms_inline_unavailable_title", lang),
            description=get_text("sms_inline_unavailable_desc", lang),
            input_message_content=InputTextMessageContent(
                message_text=get_text("sms_api_error", lang)),
        )], cache_time=0)


@router.chosen_inline_result(F.query.startswith("smsc:"))
async def sms_chosen_country(chosen: ChosenInlineResult, state: FSMContext, bot: Bot):
    if chosen.result_id == "no_country":
        return
    user_id = chosen.from_user.id
    lang = await fetch_user_language(user_id)
    if ":" not in chosen.result_id:
        return
    srv_id, c_id = chosen.result_id.split(":", 1)
    try:
        all_services  = await _get_sms_client().get_services()
        all_countries = await _get_sms_client().get_countries()
        srv_name = next((s.get('name',srv_id) for s in all_services
                         if str(s.get('ID',s.get('id',''))) == srv_id), srv_id)
        c_name   = next((c.get('name',c_id) for c in all_countries
                         if str(c.get('ID',c.get('id',''))) == c_id), c_id)

        cost_cents  = await _get_sms_client().get_service_price(c_id, srv_id)
        multiplier  = Decimal(await settings_service.get_setting("sms_profit_multiplier","2.0"))
        fixed_fee   = int(await settings_service.get_setting("sms_fixed_fee_cents","0"))
        price_cents = int(Decimal(str(cost_cents)) * multiplier) + fixed_fee

        from modules.sms.handlers.sms_states import SmsState
        await state.set_state(SmsState.waiting_confirm)
        await state.update_data({
            "service_id": srv_id, "service_name": srv_name,
            "country_id": c_id,   "country_name": c_name,
            "cost_cents": cost_cents, "price_cents": price_cents,
            "price_lock_ts": datetime.now(timezone.utc).isoformat()
        })

        # [NAV-CAT v3.0 / المرحلة 3 — 3.11/P-65] رصيد المستخدم الفعلي بدل
        # balance="" الذي كان يُظهر «رصيدك: $» فارغاً دائماً.
        balance_cents = await _get_user_balance_cents(user_id)
        balance_txt = f"{balance_cents / 100:.2f}" if balance_cents is not None else "—"
        text = get_text("sms_confirm_text", lang,
            service=srv_name, country=c_name,
            price=f"{price_cents/100:.2f}", balance=balance_txt)
        markup = build_confirm_keyboard(lang, srv_id)

        data = await state.get_data()
        origin_chat_id = data.get("sms_origin_chat_id")
        origin_msg_id  = data.get("sms_origin_msg_id")
        if origin_chat_id and origin_msg_id:
            try:
                await bot.edit_message_text(text=text, chat_id=origin_chat_id, message_id=origin_msg_id,
                                            parse_mode="HTML", reply_markup=markup)
                # استخدم edit_message_text(inline_message_id=...)
                # بدل bot.delete_message الخاطئ (نفس الإصلاح في sms_chosen_service).
                if chosen.inline_message_id:
                    try:
                        await bot.edit_message_text(
                            text=text,
                            inline_message_id=chosen.inline_message_id,
                            parse_mode="HTML",
                            reply_markup=markup,
                        )
                    except Exception as inline_e:
                        logger.warning(f"sms_chosen_country inline edit failed: {inline_e}")
                return
            except Exception as e:
                logger.warning(f"sms_chosen_country edit failed: {e}")
        await bot.send_message(user_id, text, parse_mode="HTML", reply_markup=markup)
    except SMSPoolError as e:
        logger.warning(f"SMSPool error: {e}")
        # [NAV-CAT v3.0 / المرحلة 3 — 3.12] فشل السعر من مسار الدول
        # inline: رسالة الخطأ على الرسالة الأصلية (أو رسالة جديدة) مع
        # أزرار رجوع بدل نص ميت — [⬅️ رجوع] يعيد لمنتقي الدول نفسه.
        await _send_price_error_screen(bot, user_id, chosen, lang, srv_id,
                                       get_text("sms_provider_error", lang))
    except Exception as e:
        logger.error(f"sms_chosen_country error: {e}")
        await _send_price_error_screen(bot, user_id, chosen, lang, srv_id,
                                       get_text("sms_price_fetch_failed", lang))


async def _send_price_error_screen(bot: Bot, user_id: int, chosen, lang: str,
                                   srv_id: str, error_text: str) -> None:
    """شاشة فشل جلب السعر من مسار الدول — [⬅️ رجوع] لمنتقي الدول نفسه +
    [🏠 الرئيسية]. تحرّر الرسالة الأصلية إن وُجدت وإلا رسالة جديدة
    ([NAV-CAT v3.0 / المرحلة 3 — 3.12/P-74])."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=f"sms_back_to_countries|{srv_id}"))
    append_home_row(builder, lang)
    markup = builder.as_markup()
    origin_ok = False
    if getattr(chosen, "inline_message_id", None):
        try:
            await bot.edit_message_text(
                text=error_text, inline_message_id=chosen.inline_message_id,
                parse_mode="HTML", reply_markup=markup)
            origin_ok = True
        except Exception as e:
            logger.warning(f"_send_price_error_screen inline edit failed: {e}")
    if not origin_ok:
        try:
            await bot.send_message(user_id, error_text, parse_mode="HTML",
                                   reply_markup=markup)
        except Exception as e:
            logger.warning(f"_send_price_error_screen send failed: {e}")


@router.callback_query(F.data.startswith("sms_back_to_countries|"))
async def sms_back_to_countries(callback: CallbackQuery, state: FSMContext):
    parts  = callback.data.split("|")
    srv_id = parts[1]
    lang   = await fetch_user_language(callback.from_user.id)
    # تحقق من صحة service_id قبل المتابعة
    if not _is_valid_id(srv_id):
        logger.warning(f"[SMS-018] Invalid service_id in sms_back_to_countries: {srv_id!r}")
        await answer_once(callback, get_text("sms_session_expired", lang), show_alert=True)
        return
    # [NAV-CAT v3.0 / P0-0.12] شاشة عرض صرفة: إسقاط حالة FSM العتيقة —
    # اختيار الدولة لاحقاً يعيد ضبط waiting_confirm بنفسه.
    await state.set_state(None)
    data   = await state.get_data()
    srv_name = data.get("service_name", srv_id)
    await state.update_data(sms_origin_chat_id=callback.message.chat.id, sms_origin_msg_id=callback.message.message_id)
    # [NAV-CAT v3.0 / المرحلة 3 — 3.3] المنتقي المرقّم الكامل بنفس موضع
    # المستخدم (صفحة/وجهة رجوع من سياق المنتقي المخزّن) — كان يعيد
    # للـ12 دولة الشائعة فقط.
    page = int(data.get("sms_picker_page") or 0)
    back_cb = str(data.get("sms_picker_back") or "sms_browse")[:64]
    try:
        text, markup = await _build_country_picker_content(
            srv_id, srv_name, lang, page=page, back_cb=back_cb)
    except Exception as e:
        logger.warning(f"sms_back_to_countries picker failed: {e}")
        await answer_once(callback, get_text("sms_service_unavailable", lang))
        return
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)
    except Exception as e:
        logger.warning(f"sms_back_to_countries edit failed: {e}")
    await answer_once(callback)


@router.callback_query(F.data.startswith("sms_pick_ctr|"))
async def sms_pick_country_cb(callback: CallbackQuery, state: FSMContext, bot: Bot):
    parts   = callback.data.split("|")
    srv_id  = parts[1]
    c_id    = parts[2]
    user_id = callback.from_user.id
    lang    = await fetch_user_language(user_id)
    # تحقق من صحة service_id و country_id قبل المتابعة.
    # هذه القيم تُمرَّر مباشرةً للمزود (get_service_price) و purchase_number،
    # فأي قيمة مشوَّهة قد تُسبِّب سلوكاً غير متوقع أو تُستغل لتجاوز فحوصات.
    if not _is_valid_id(srv_id) or not _is_valid_id(c_id):
        logger.warning(
            f"[SMS-018] Invalid IDs in sms_pick_ctr: srv_id={srv_id!r} c_id={c_id!r}"
        )
        await answer_once(callback, get_text("sms_session_expired", lang), show_alert=True)
        return
    # [NAV-CAT v3.0 / المرحلة 3 — 3.11-ج/P-57] لا إجابة مبكرة «جاري جلب
    # السعر»: جلب السعر نداء مزوّد بطيء (حتى 15 ثانية) — الإجابة الواحدة
    # تُحسم عند النتيجة (كانت الإجابة الأولى تُستهلك ثم يُجاب ثانيةً في
    # مساري الخطأ فيرفع TelegramBadRequest «خطأ فني» رغم نجاح العملية).
    try:
        all_services  = await _get_sms_client().get_services()
        all_countries = await _get_sms_client().get_countries()
        srv_name = next((s.get('name',srv_id) for s in all_services if str(s.get('ID',s.get('id',''))) == srv_id), srv_id)
        c_name   = next((c.get('name',c_id) for c in all_countries if str(c.get('ID',c.get('id',''))) == c_id), c_id)
        cost_cents  = await _get_sms_client().get_service_price(c_id, srv_id)
        multiplier  = Decimal(await settings_service.get_setting("sms_profit_multiplier","2.0"))
        fixed_fee   = int(await settings_service.get_setting("sms_fixed_fee_cents","0"))
        price_cents = int(Decimal(str(cost_cents)) * multiplier) + fixed_fee
        from modules.sms.handlers.sms_states import SmsState
        await state.set_state(SmsState.waiting_confirm)
        await state.update_data({"service_id":srv_id,"service_name":srv_name,"country_id":c_id,
            "country_name":c_name,"cost_cents":cost_cents,"price_cents":price_cents,
            "price_lock_ts":datetime.now(timezone.utc).isoformat()})
        # [NAV-CAT v3.0 / المرحلة 3 — 3.11/P-65] رصيد المستخدم الفعلي بدل
        # balance="" الذي كان يُظهر «رصيدك: $» فارغاً دائماً.
        balance_cents = await _get_user_balance_cents(user_id)
        balance_txt = f"{balance_cents / 100:.2f}" if balance_cents is not None else "—"
        text = get_text("sms_confirm_text", lang, service=srv_name, country=c_name,
                        price=f"{price_cents/100:.2f}", balance=balance_txt)
        markup = build_confirm_keyboard(lang, srv_id)
        try:
            await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)
        except Exception:
            await bot.send_message(user_id, text, parse_mode="HTML", reply_markup=markup)
        # [المرحلة 3 — 3.11-ج] الإجابة الواحدة عند حسم النتيجة (شاشة التأكيد).
        await answer_once(callback)
    except SMSPoolError as e:
        logger.warning(f"SMSPool error: {e}")
        # [المرحلة 3 — 3.12] فشل السعر: شاشة بأزرار رجوع ([⬅️ رجوع] لمنتقي
        # الدول + الرئيسية) + toast واحدة — لا alert ثانٍ على استعلام مُجاب.
        await _edit_price_error_screen(callback, lang, srv_id,
                                       get_text("sms_provider_error", lang))
        await answer_once(callback, get_text("sms_provider_error", lang))
    except Exception as e:
        logger.error(f"sms_pick_country_cb error: {e}")
        await _edit_price_error_screen(callback, lang, srv_id,
                                       get_text("sms_price_fetch_failed", lang))
        await answer_once(callback, get_text("sms_fetch_price_error", lang))


async def _edit_price_error_screen(callback: CallbackQuery, lang: str,
                                   srv_id: str, error_text: str) -> None:
    """شاشة فشل جلب السعر من مسار الكولباك — تحرّر الرسالة الحالية إلى
    نص الخطأ مع [⬅️ رجوع] لمنتقي الدول + [🏠 الرئيسية]
    ([NAV-CAT v3.0 / المرحلة 3 — 3.12/P-74])."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=f"sms_back_to_countries|{srv_id}"))
    append_home_row(builder, lang)
    try:
        await callback.message.edit_text(
            error_text, parse_mode="HTML", reply_markup=builder.as_markup())
    except Exception as e:
        logger.warning(f"_edit_price_error_screen edit failed: {e}")


# ── السجل (مرقّم — 8 طلبات بالصفحة) ────────────────────────────────────────
# [NAV-CAT v3.0 / المرحلة 3 — 3.4] نقل مباشر لنمط _render_history في
# smm_user_handlers (HOTFIX-3): ترقيم 8/صفحة + شارة «آخر 50 طلباً»
# الصادقة + زر لكل طلب يفتح بطاقته (كان السطر النصي ميتاً بلا زر).

HISTORY_PAGE_SIZE = 8
#: سقف السجل المعروض — شارة «آخر {limit} طلباً» الصادقة: العدد نفسه
#: الذي يجلبه get_user_orders (رُفع سقفه من 10 إلى 50).
HISTORY_LIMIT = 50


async def _render_history(user_id: int, page: int, lang: str):
    from modules.sms.services.sms_service import sms_service
    orders = await sms_service.get_user_orders(user_id, limit=HISTORY_LIMIT)
    if not orders:
        return None, None, 0, 0
    total = len(orders)
    pages = max(1, (total + HISTORY_PAGE_SIZE - 1) // HISTORY_PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    slice_ = orders[page * HISTORY_PAGE_SIZE:(page + 1) * HISTORY_PAGE_SIZE]
    text = get_text("sms_orders_title", lang, page=page + 1, pages=pages)
    # [NAV-CAT v3.0 / المرحلة 3 — 3.4/P-19] شارة «آخر 50 طلباً» الصادقة.
    text += get_text("sms_history_badge", lang, limit=HISTORY_LIMIT) + "\n"
    for o in slice_:
        icon = STATUS_ICONS.get(str(o.status), "❓")
        text += get_text(
            "sms_history_line", lang,
            icon=icon, id=o.id, service=esc(o.service_name),
            price=f"{o.price_cents / 100:.2f}")
    builder = InlineKeyboardBuilder()
    # [المرحلة 3 — 3.4/P-53] زر لكل طلب يفتح بطاقته — ``page`` تُرمَّز في
    # الزر كي يعيد [رجوع] البطاقة لنفس صفحة السجل (P-15 بنمط SMM).
    for o in slice_:
        builder.row(InlineKeyboardButton(
            text=truncate(get_text(
                "sms_history_btn", lang,
                id=o.id, service=o.service_name), 60),
            callback_data=SmsOrderCallback(
                action="view", order_id=o.id, page=page).pack()))
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(
            text=get_text("btn_prev", lang),
            callback_data=SmsHistoryCallback(page=page - 1).pack()))
    if page < pages - 1:
        nav.append(InlineKeyboardButton(
            text=get_text("btn_next", lang),
            callback_data=SmsHistoryCallback(page=page + 1).pack()))
    if nav:
        builder.row(*nav)
    builder.row(InlineKeyboardButton(text=get_text("btn_back", lang),
                                     callback_data="sms_main"))
    # [NAV-CAT v3.0 / P0-0.2 — R3] صف [🏠 الرئيسية] بعد صف الرجوع
    append_home_row(builder, lang)
    return text, builder.as_markup(), page, pages


@router.callback_query(F.data == "sms_history")
async def sms_history(callback: CallbackQuery, state: FSMContext):
    if not await _check_sms_enabled(callback):
        return
    # [NAV-CAT v3.0 / P0-0.12] شاشة عرض صرفة: إسقاط حالة FSM العتيقة.
    await state.set_state(None)
    lang = await fetch_user_language(callback.from_user.id)
    text, markup, _, _ = await _render_history(callback.from_user.id, 0, lang)
    if text is None:
        return await answer_once(callback, get_text("sms_no_orders", lang),
                                 show_alert=True)
    await answer_once(callback)
    try:
        await callback.message.edit_text(text, parse_mode="HTML",
                                         reply_markup=markup)
    except Exception:
        await callback.message.answer(text, parse_mode="HTML",
                                      reply_markup=markup)


@router.callback_query(SmsHistoryCallback.filter())
async def sms_history_page(callback: CallbackQuery,
                           callback_data: SmsHistoryCallback,
                           state: FSMContext):
    """ترقيم صفحات سجل الأرقام — 8 طلبات بالصفحة ([المرحلة 3 — 3.4])."""
    if not await _check_sms_enabled(callback):
        return
    # [NAV-CAT v3.0 / P0-0.12] شاشة عرض صرفة: إسقاط حالة FSM العتيقة.
    await state.set_state(None)
    lang = await fetch_user_language(callback.from_user.id)
    text, markup, _, _ = await _render_history(
        callback.from_user.id, callback_data.page, lang)
    if text is None:
        return await answer_once(callback, get_text("sms_no_orders", lang),
                                 show_alert=True)
    await answer_once(callback)
    try:
        await callback.message.edit_text(text, parse_mode="HTML",
                                         reply_markup=markup)
    except Exception:
        await callback.message.answer(text, parse_mode="HTML",
                                      reply_markup=markup)


# ── Legacy handlers ───────────────────────────────────────────────────────────

@router.callback_query(F.data.startswith("sms_countries|"))
async def sms_legacy_countries(callback: CallbackQuery, state: FSMContext, bot: Bot):
    parts    = callback.data.split("|")
    srv_id   = parts[1]
    srv_name = parts[2] if len(parts) > 2 else srv_id
    lang = await fetch_user_language(callback.from_user.id)
    # تحقق من صحة service_id قبل المتابعة
    if not _is_valid_id(srv_id):
        logger.warning(f"[SMS-018] Invalid service_id in sms_legacy_countries: {srv_id!r}")
        await answer_once(callback, get_text("sms_session_expired", lang), show_alert=True)
        return
    await state.update_data(service_id=srv_id, service_name=srv_name,
        sms_origin_chat_id=callback.message.chat.id, sms_origin_msg_id=callback.message.message_id,
        # [NAV-CAT v3.0 / المرحلة 3 — 3.3/3.6] نفس سياق المنتقي المرقّم
        # الكامل مع وجهة رجوع صادقة (sms_browse).
        sms_picker_page=0, sms_picker_back="sms_browse")
    try:
        text, markup = await _build_country_picker_content(srv_id, srv_name, lang)
    except Exception:
        await answer_once(callback, get_text("sms_service_unavailable", lang))
        return
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)
    except Exception:
        await bot.send_message(callback.from_user.id, text, parse_mode="HTML", reply_markup=markup)
    await answer_once(callback)

@router.callback_query(F.data.startswith("smsprice|"))
async def sms_legacy_price(callback: CallbackQuery, state: FSMContext, bot: Bot):
    parts = callback.data.split("|")
    srv_id = parts[1]
    c_id = parts[2] if len(parts) > 2 else "1"
    lang = await fetch_user_language(callback.from_user.id)
    # تحقق من صحة service_id و country_id قبل إعادة التوجيه
    if not _is_valid_id(srv_id) or not _is_valid_id(c_id):
        logger.warning(f"[SMS-018] Invalid IDs in sms_legacy_price: srv_id={srv_id!r} c_id={c_id!r}")
        await callback.answer(get_text("sms_session_expired", lang), show_alert=True)
        return
    callback.data = f"sms_pick_ctr|{srv_id}|{c_id}"
    await sms_pick_country_cb(callback, state, bot)

@router.callback_query(F.data.startswith("sms_refresh|"))
async def _legacy_sms_refresh(callback: CallbackQuery):
    try:
        order_id = int(callback.data.split("|")[1])
        await _show_active_order(callback.message, order_id, callback.from_user.id)
        await callback.answer()
    except Exception:
        lang = await fetch_user_language(callback.from_user.id)
        await callback.answer(get_text("sms_session_expired", lang), show_alert=True)

@router.callback_query(F.data.startswith("sms_resend|"))
async def _legacy_sms_resend(callback: CallbackQuery):
    # الرسالة القديمة "انتهت صلاحية الجلسة" كانت مضلِّلة:
    # المستخدم يضغط زر "إعادة إرسال" على لوحة مفاتيح قديمة (ربما من رسالة محفوظة
    # أو forwarded) فيُخبر بأن "الجلسة انتهت" رغم أن لا جلسة فعلاً. الآن نوضح
    # أن المشكلة في اللوحة نفسها ونوجِّه المستخدم لإعادة فتح الطلب.
    lang = await fetch_user_language(callback.from_user.id)
    await callback.answer(get_text("sms_keyboard_outdated", lang), show_alert=True)

@router.callback_query(F.data.startswith("sms_cancel|"))
async def _legacy_sms_cancel(callback: CallbackQuery):
    # نفس الإصلاح المطبَّق على _legacy_sms_resend.
    lang = await fetch_user_language(callback.from_user.id)
    await callback.answer(get_text("sms_keyboard_outdated", lang), show_alert=True)


__all__ = [
    # Router (يُستورَد لباقي ملفات sms_user_*)
    "router",
    # Main menu + provider selection
    "sms_main",
    "sms_select_provider",
    # Inline search (services + countries)
    "sms_inline_search",
    "sms_chosen_service",
    "sms_inline_country_search",
    "sms_chosen_country",
    # Country picker callbacks
    "sms_back_to_countries",
    "sms_pick_country_cb",
    # History
    "sms_history",
    "sms_history_page",
    "_render_history",
    "HISTORY_PAGE_SIZE",
    "HISTORY_LIMIT",
    # Legacy handlers
    "sms_legacy_countries",
    "sms_legacy_price",
    "_legacy_sms_refresh",
    "_legacy_sms_resend",
    "_legacy_sms_cancel",
    # Logger
    "logger",
]
