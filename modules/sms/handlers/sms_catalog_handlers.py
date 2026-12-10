"""
sms_catalog_handlers — تصفّح خدمات الأرقام المرقّم + البحث النصي داخل البوت.

[NAV-CAT v3.0 / المرحلة 3 — 3.1/3.2] نقل مباشر لأنماط smm_catalog_handlers
المثبتة (HOTFIX-3) مكيَّفاً على كتالوج SMSPool المسطّح:

  المسار المنظَّم: خدمات المزود مرقّمة (10/صفحة) → منتقي دول مرقّم
  (10/صفحة بأعلام وأسعار ابتدائية) → تأكيد الشراء القائم (sms_pick_ctr).
  + البحث النصي المرتَّب داخل البوت نفسه (search_ranked بمرادفات عربية)
    — لا يترك المحادثة.

يستهلك ``router`` الموحَّد من ``sms_user_handlers`` (نفس عرف
smm_user_input/smm_user_keyboards) و``SmsState`` من ``sms_states``
(أُضيفت حالة ``waiting_search_query``).

أسوأ حالة كولباك ≤ 64 بايت لكل الأزرار الصادرة هنا (مختبرة في
tests/sms/test_phase3_navcat_sms.py).
"""
import logging

from aiogram import F
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery, Message, InlineKeyboardButton,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

from utils.translations import get_text
from utils.callback_factories import (
    SmsCatalogCallback, SmsSearchCallback, SmsCountriesCallback,
)
from utils.i18n import fetch_user_language
from utils.security import esc
from utils.callback_answers import answer_once
from utils.keyboards import append_home_row

from .sms_states import SmsState
from .sms_user_handlers import router  # الراوتر الموحَّد للموديول
from .sms_user_validators import (
    _check_sms_enabled, _active_provider, _is_valid_id,
)
from .sms_user_keyboards import (
    _build_country_picker_content, build_retry_keyboard,
)
from modules.sms.services.catalog import (
    search_ranked, sort_services_natural, service_id_of, service_name_of,
    truncate,
)

logger = logging.getLogger(__name__)

# ترقيم الصفحات (نفس عرف SMM في smm_catalog_handlers)
SERVICES_PER_PAGE = 10   # 10 خدمات بالصفحة (مرقّمة)
SEARCH_PER_PAGE = 8      # 8 نتائج بحث بالصفحة
SEARCH_MAX_RESULTS = 60  # سقف نتائج البحث المخزنة للمستخدم


# ── مساعدات مشتركة ─────────────────────────────────────────────────────────

async def _get_services(state: FSMContext) -> list:
    """جلب خدمات المزوّد النشط — الفشل يُطلق للمستدعي (يعرض شاشة الفشل)."""
    provider = await _active_provider(state)
    services = await provider.get_services()
    return services if isinstance(services, list) else []


async def _remember_picker(state: FSMContext, page: int, back_cb: str) -> None:
    """تخزين سياق منتقي الدول (الصفحة + وجهة الرجوع) في FSM — يستهلكه
    ترقيم الصفحات (SmsCountriesCallback) و«تغيير الدولة» من شاشة
    التأكيد (sms_back_to_countries) للعودة لنفس الموضع."""
    try:
        await state.update_data(sms_picker_page=int(page or 0),
                                sms_picker_back=str(back_cb)[:64])
    except Exception as exc:
        logger.warning(f"_remember_picker: {exc}")


async def _edit_or_answer(message, text: str, markup) -> None:
    """تعديل الرسالة الحالية مع fallback للإرسال (نفس عرف SMM)."""
    try:
        await message.edit_text(text, parse_mode="HTML", reply_markup=markup)
    except Exception:
        await message.answer(text, parse_mode="HTML", reply_markup=markup)


# ── 1) جذر التصفّح — قائمة الخدمات المرقّمة ────────────────────────────────

def _render_services(services: list, page: int, lang: str):
    """خدمات المزوّد مرقّمة 10/صفحة بفرز طبيعي — كل زر يفتح منتقي دول
    الخدمة (``ppage`` = صفحة الخدمات الحالية: رجوع المنتقي يعيد لنفس
    الصفحة لا للصفحة 0 — R4 بنمط SMM)."""
    ordered = sort_services_natural(services)
    total = len(ordered)
    pages = max(1, (total + SERVICES_PER_PAGE - 1) // SERVICES_PER_PAGE)
    page = max(0, min(page, pages - 1))
    builder = InlineKeyboardBuilder()
    for idx, svc in enumerate(
            ordered[page * SERVICES_PER_PAGE:(page + 1) * SERVICES_PER_PAGE]):
        abs_idx = page * SERVICES_PER_PAGE + idx
        n = abs_idx + 1  # ترقيم مطلق 1-based
        builder.row(InlineKeyboardButton(
            text=truncate(f"{n}. 📱 {service_name_of(svc)}", 60),
            callback_data=SmsCatalogCallback(
                action="ctr", svc=abs_idx, ppage=page).pack()))
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(
            text=get_text("btn_prev", lang),
            callback_data=SmsCatalogCallback(
                action="svc", page=page - 1).pack()))
    if page < pages - 1:
        nav.append(InlineKeyboardButton(
            text=get_text("btn_next", lang),
            callback_data=SmsCatalogCallback(
                action="svc", page=page + 1).pack()))
    if nav:
        builder.row(*nav)
    # [المرحلة 3 — 3.2] البحث النصي داخل البوت من جذر التصفّح نفسه.
    builder.row(InlineKeyboardButton(
        text=get_text("sms_browse_search_btn", lang),
        callback_data="sms_search"))
    builder.row(InlineKeyboardButton(text=get_text("btn_back", lang),
                                     callback_data="sms_main"))
    # [NAV-CAT v3.0 / P0-0.2 — R3] شاشة عمق ≥2: صف [🏠 الرئيسية] بعد الرجوع
    append_home_row(builder, lang)
    header = get_text("sms_browse_title", lang,
                      page=page + 1, pages=pages, total=total)
    return header, builder.as_markup()


@router.callback_query(F.data == "sms_browse")
async def sms_browse(callback: CallbackQuery, state: FSMContext):
    """جذر التصفّح — خدمات المزوّد مرقّمة (يغلق P-42: الدخول الوحيد كان
    inline بحد 20 نتيجة)."""
    if not await _check_sms_enabled(callback):
        return
    # [NAV-CAT v3.0 / P0-0.12] شاشة عرض صرفة: إسقاط حالة FSM العتيقة.
    await state.set_state(None)
    lang = await fetch_user_language(callback.from_user.id)
    await answer_once(callback)
    try:
        services = await _get_services(state)
    except Exception as exc:
        logger.warning(f"sms_browse: فشل جلب الخدمات: {exc}")
        # [المرحلة 3 — 3.12/P-10] شاشة فشل مزوّد سياقية بدل نص ميت.
        await callback.message.edit_text(
            get_text("sms_service_unavailable", lang),
            reply_markup=build_retry_keyboard(lang, "sms_browse"))
        return
    text, markup = _render_services(services, 0, lang)
    await _edit_or_answer(callback.message, text, markup)


@router.callback_query(SmsCatalogCallback.filter(F.action == "svc"))
async def sms_browse_services_page(callback: CallbackQuery,
                                   callback_data: SmsCatalogCallback,
                                   state: FSMContext):
    """ترقيم صفحات قائمة الخدمات."""
    if not await _check_sms_enabled(callback):
        return
    # [NAV-CAT v3.0 / P0-0.12] شاشة عرض صرفة: إسقاط حالة FSM العتيقة.
    await state.set_state(None)
    lang = await fetch_user_language(callback.from_user.id)
    await answer_once(callback)
    try:
        services = await _get_services(state)
    except Exception as exc:
        logger.warning(f"sms_browse_services_page: {exc}")
        retry_cb = SmsCatalogCallback(
            action="svc", page=callback_data.page).pack()
        await callback.message.edit_text(
            get_text("sms_service_unavailable", lang),
            reply_markup=build_retry_keyboard(lang, retry_cb))
        return
    text, markup = _render_services(services, callback_data.page, lang)
    await _edit_or_answer(callback.message, text, markup)


# ── 2) منتقي الدول المرقّم لخدمة ───────────────────────────────────────────

async def _open_service_picker(message, state: FSMContext, lang: str,
                               srv_id: str, srv_name: str,
                               page: int = 0, back_cb: str = None) -> bool:
    """فتح منتقي الدول لخدمة بمعرّفها الخام — يخزّن سياق المنتقي في FSM
    ويعرضه. الفشل يُعيد False (المستدعي يعرض toast ويُبقي الشاشة
    الحية — P-39)."""
    try:
        text, markup = await _build_country_picker_content(
            srv_id, srv_name, lang, page=page, back_cb=back_cb)
    except Exception as exc:
        logger.warning(f"_open_service_picker({srv_id}): {exc}")
        return False
    await _remember_picker(state, page, back_cb or "sms_browse")
    await _edit_or_answer(message, text, markup)
    return True


@router.callback_query(SmsCatalogCallback.filter(F.action == "ctr"))
async def sms_browse_countries(callback: CallbackQuery,
                               callback_data: SmsCatalogCallback,
                               state: FSMContext):
    """فتح منتقي الدول للخدمة رقم ``svc`` من قائمة التصفّح — الرجوع
    الواعي لصفحة الخدمات نفسها (``ppage`` — R4)."""
    if not await _check_sms_enabled(callback):
        return
    lang = await fetch_user_language(callback.from_user.id)
    # [المرحلة 3 — P-39 بنمط SMM] لا إجابة مبكرة: فتح المنتقي يستدعي
    # المزوّد (دول/أسعار) — تُحسم الإجابة عند النتيجة.
    try:
        services = await _get_services(state)
    except Exception as exc:
        logger.warning(f"sms_browse_countries: {exc}")
        await answer_once(callback, get_text("sms_service_unavailable", lang))
        return
    ordered = sort_services_natural(services)
    if not (0 <= callback_data.svc < len(ordered)):
        # [NAV-CAT v3.0 / P0-0.10 — R14] بعد نداء المزوّد: إشعار
        # edit_text لا alert ثانٍ (كان إجابة ثانية على نفس الاستعلام).
        await answer_once(callback)
        try:
            await callback.message.edit_text(
                get_text("sms_service_unavailable", lang))
        except Exception:
            pass
        return
    svc = ordered[callback_data.svc]
    srv_id = service_id_of(svc)
    if not _is_valid_id(srv_id):
        await answer_once(callback, get_text("sms_service_unavailable", lang))
        return
    # [NAV-CAT v3.0 / P0-0.12] شاشة عرض صرفة.
    await state.set_state(None)
    back_cb = SmsCatalogCallback(
        action="svc", page=callback_data.ppage).pack()
    ok = await _open_service_picker(
        callback.message, state, lang,
        srv_id, service_name_of(svc), page=0, back_cb=back_cb)
    if not ok:
        # [المرحلة 3 — P-39] فشل الجلب = toast فقط — قائمة الخدمات تبقى حية.
        await answer_once(callback, get_text("sms_fetch_price_error", lang))
        return
    await answer_once(callback)


@router.callback_query(SmsCountriesCallback.filter())
async def sms_countries_page(callback: CallbackQuery,
                             callback_data: SmsCountriesCallback,
                             state: FSMContext):
    """ترقيم صفحات منتقي الدول — الخدمة بمعرّفها الخام ووجهة الرجوع من
    سياق المنتقي المخزّن في FSM (يعمل من مساري التصفّح والبحث معاً)."""
    if not await _check_sms_enabled(callback):
        return
    lang = await fetch_user_language(callback.from_user.id)
    srv_id = str(callback_data.srv or "")
    if not _is_valid_id(srv_id):
        await answer_once(callback, get_text("sms_session_expired", lang),
                          show_alert=True)
        return
    # اسم الخدمة من المزوّد (كاش) — الفشل يعرض المعرّف كما كان العرف القائم.
    srv_name = srv_id
    try:
        services = await _get_services(state)
        for svc in services:
            if service_id_of(svc) == srv_id:
                srv_name = service_name_of(svc)
                break
    except Exception as exc:
        logger.warning(f"sms_countries_page: get_services: {exc}")
    try:
        data = await state.get_data()
    except Exception:
        data = {}
    back_cb = str(data.get("sms_picker_back") or "sms_browse")[:64]
    # [NAV-CAT v3.0 / P0-0.12] شاشة عرض صرفة.
    await state.set_state(None)
    ok = await _open_service_picker(
        callback.message, state, lang,
        srv_id, srv_name, page=callback_data.page, back_cb=back_cb)
    if not ok:
        await answer_once(callback, get_text("sms_fetch_price_error", lang))
        return
    await answer_once(callback)


# ── 3) البحث النصي داخل البوت (search_ranked) ──────────────────────────────

@router.callback_query(F.data == "sms_search")
async def sms_search_open(callback: CallbackQuery, state: FSMContext):
    """زر البحث داخل البوت — ينتظر نصاً من المستخدم (مرادفات عربية تدعم)."""
    if not await _check_sms_enabled(callback):
        return
    lang = await fetch_user_language(callback.from_user.id)
    await state.set_state(SmsState.waiting_search_query)
    await answer_once(callback)
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text=get_text("btn_back", lang),
                                     callback_data="sms_main"))
    # [NAV-CAT v3.0 / P0-0.2 — R3] شاشة عمق ≥2: صف [🏠 الرئيسية] بعد الرجوع
    append_home_row(builder, lang)
    await _edit_or_answer(callback.message,
                          get_text("sms_search_prompt", lang), builder.as_markup())


@router.message(SmsState.waiting_search_query, F.text)
async def sms_search_receive(message: Message, state: FSMContext):
    """استقبال نص البحث → بحث مرتَّب → تخزين النتائج في FSM → شاشة
    النتائج (نقل مباشر من smm_search_receive)."""
    if not isinstance(message, Message):
        return
    lang = await fetch_user_language(message.from_user.id)
    query = (message.text or "").strip()
    if not query:
        await message.answer(get_text("sms_search_prompt", lang))
        return
    try:
        services = await _get_services(state)
    except Exception as exc:
        logger.warning(f"sms_search_receive: {exc}")
        # [NAV-CAT v3.0 / P0-0.4 — P-58] فشل المزوّد يُسقط حالة انتظار
        # البحث — لا تبقى مغلفة للمستخدم مدخلاً ميتاً بعد الرسالة.
        await state.set_state(None)
        # [NAV-CAT v3.0 / المرحلة 6 — صفر شاشات ميتة] شاشة الفشل بأزرار
        # (النص مسار إدخال لا يُعاد بكولباك — الرئيسية/الرجوع للميزة).
        fail_builder = InlineKeyboardBuilder()
        fail_builder.row(InlineKeyboardButton(
            text=get_text("btn_back", lang), callback_data="sms_main"))
        append_home_row(fail_builder, lang)
        await message.answer(get_text("sms_service_unavailable", lang),
                             reply_markup=fail_builder.as_markup())
        return
    results = search_ranked(services, query, limit=SEARCH_MAX_RESULTS)
    ids = [service_id_of(s) for s in results]
    names = {service_id_of(s): service_name_of(s) for s in results}
    await state.update_data(sms_search_ids=ids, sms_search_names=names,
                            sms_search_query=query)
    await state.set_state(None)
    if not ids:
        builder = InlineKeyboardBuilder()
        builder.row(InlineKeyboardButton(
            text=get_text("sms_search_again_btn", lang),
            callback_data="sms_search"))
        builder.row(InlineKeyboardButton(text=get_text("btn_back", lang),
                                         callback_data="sms_main"))
        # [NAV-CAT v3.0 / P0-0.2 — R3] صف [🏠 الرئيسية] بعد صف الرجوع
        append_home_row(builder, lang)
        await message.answer(get_text("sms_no_results", lang, query=query),
                             reply_markup=builder.as_markup())
        return
    await _send_search_results(message, ids, names, query, 0, lang)


async def _send_search_results(message, ids: list, names: dict,
                               query: str, page: int, lang: str):
    """إرسال/تعديل شاشة نتائج البحث بأسماء الخدمات الحقيقية على الأزرار
    (نقل مباشر من _send_search_results في SMM — النتائج في FSM)."""
    total = len(ids)
    pages = max(1, (total + SEARCH_PER_PAGE - 1) // SEARCH_PER_PAGE)
    page = max(0, min(page, pages - 1))
    builder = InlineKeyboardBuilder()
    for idx in range(page * SEARCH_PER_PAGE,
                     min((page + 1) * SEARCH_PER_PAGE, total)):
        name = names.get(ids[idx], ids[idx]) if names else ids[idx]
        builder.row(InlineKeyboardButton(
            text=truncate(f"📱 {name}", 60),
            callback_data=SmsSearchCallback(
                action="view", idx=idx, page=page).pack()))
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(
            text=get_text("btn_prev", lang),
            callback_data=SmsSearchCallback(action="page",
                                            page=page - 1).pack()))
    if page < pages - 1:
        nav.append(InlineKeyboardButton(
            text=get_text("btn_next", lang),
            callback_data=SmsSearchCallback(action="page",
                                            page=page + 1).pack()))
    if nav:
        builder.row(*nav)
    builder.row(InlineKeyboardButton(
        text=get_text("sms_search_again_btn", lang),
        callback_data="sms_search"))
    builder.row(InlineKeyboardButton(text=get_text("btn_back", lang),
                                     callback_data="sms_main"))
    # [NAV-CAT v3.0 / P0-0.2 — R3] صف [🏠 الرئيسية] بعد صف الرجوع
    append_home_row(builder, lang)
    text = get_text("sms_search_results_title", lang,
                    query=esc(query), page=page + 1, pages=pages)
    markup = builder.as_markup()
    try:
        await message.edit_text(text, parse_mode="HTML", reply_markup=markup)
    except Exception:
        await message.answer(text, parse_mode="HTML", reply_markup=markup)


@router.callback_query(SmsSearchCallback.filter(F.action == "page"))
async def sms_search_results_page(callback: CallbackQuery,
                                  callback_data: SmsSearchCallback,
                                  state: FSMContext):
    if not await _check_sms_enabled(callback):
        return
    # [NAV-CAT v3.0 / P0-0.12] شاشة عرض صرفة: إسقاط حالة FSM العتيقة.
    await state.set_state(None)
    lang = await fetch_user_language(callback.from_user.id)
    data = await state.get_data()
    ids = data.get("sms_search_ids") or []
    if not ids:
        await answer_once(callback, get_text("sms_session_expired", lang),
                          show_alert=True)
        return
    await answer_once(callback)
    await _send_search_results(
        callback.message, ids, data.get("sms_search_names") or {},
        str(data.get("sms_search_query") or ""), callback_data.page, lang)


@router.callback_query(SmsSearchCallback.filter(F.action == "view"))
async def sms_search_service_view(callback: CallbackQuery,
                                  callback_data: SmsSearchCallback,
                                  state: FSMContext):
    """فتح منتقي الدول لنتيجة بحث — الرجوع الواعي لنفس صفحة النتائج."""
    if not await _check_sms_enabled(callback):
        return
    lang = await fetch_user_language(callback.from_user.id)
    data = await state.get_data()
    ids = data.get("sms_search_ids") or []
    if not (0 <= callback_data.idx < len(ids)):
        await answer_once(callback, get_text("sms_session_expired", lang),
                          show_alert=True)
        return
    srv_id = str(ids[callback_data.idx])
    if not _is_valid_id(srv_id):
        await answer_once(callback, get_text("sms_session_expired", lang),
                          show_alert=True)
        return
    names = data.get("sms_search_names") or {}
    srv_name = names.get(srv_id, srv_id)
    # [NAV-CAT v3.0 / P0-0.12] شاشة عرض صرفة.
    await state.set_state(None)
    back_cb = SmsSearchCallback(
        action="page", page=callback_data.page).pack()
    # [المرحلة 3 — P-39] لا إجابة مبكرة — المنتقي يستدعي المزوّد.
    ok = await _open_service_picker(
        callback.message, state, lang,
        srv_id, srv_name, page=0, back_cb=back_cb)
    if not ok:
        await answer_once(callback, get_text("sms_fetch_price_error", lang))
        return
    await answer_once(callback)


__all__ = [
    "router",
    "SERVICES_PER_PAGE",
    "SEARCH_PER_PAGE",
    "SEARCH_MAX_RESULTS",
    "sms_browse",
    "sms_browse_services_page",
    "sms_browse_countries",
    "sms_countries_page",
    "sms_search_open",
    "sms_search_receive",
    "sms_search_results_page",
    "sms_search_service_view",
    "_get_services",
    "_remember_picker",
    "_open_service_picker",
    "_send_search_results",
    "logger",
]
