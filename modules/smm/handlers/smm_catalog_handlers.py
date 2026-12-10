"""
smm_catalog_handlers — تصفّح كتالوج الخدمات المنظَّم + البحث النصي داخل البوت.

[HOTFIX-3 / تقرير الإطلاق] جذر «البحث المبعثر»: المسار الوحيد لإيجاد خدمة
كان inline بحث substring خام بترتيب المزوّد. هذا الملف يضيف المسار الرئيسي
المنظَّم (منصات → فئات → خدمات → بطاقة خدمة → شراء) + البحث النصي المرتَّب
داخل البوت نفسه (لا يترك المحادثة) مع مرادفات عربية.

كل الأسعار المعروضة هنا أسعار بيع محسوبة بهامش الربح الحالي — سعر المزوّد
الخام لا يظهر للعميل في أي شاشة من هذه الشاشات.

يستهلك ``router`` الموحَّد من ``smm_user_handlers`` (نفس عرف smm_user_input)
و``SmmState`` من ``smm_states`` (أُضيفت حالة ``waiting_search_query``).
"""
import logging
from decimal import Decimal, InvalidOperation

from aiogram import F
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery, InlineKeyboardButton,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

from services.settings_service import settings_service
from utils.translations import get_text
from utils.callback_factories import (
    SmmCatalogCallback, SmmSearchCallback, SmmQtyCallback,
)
from utils.i18n import fetch_user_language
from utils.security import esc
from utils.callback_answers import answer_once
from utils.keyboards import append_home_row
from .smm_user_keyboards import input_cancel_button, build_retry_keyboard

from .smm_states import SmmState
from .smm_user_handlers import router  # الراوتر الموحَّد للموديول
from .smm_user_validators import _check_smm_enabled, _active_provider
from modules.smm.services.catalog import (
    build_catalog, find_category_services, search_ranked,
    compute_unit_sell_cents, format_cents, truncate,
    service_button_label, sort_services, normalize_sort,
)

logger = logging.getLogger(__name__)

# ترقيم الصفحات (نفس عرف PENDING_PAGE_SIZE في اللوحة)
PLATFORMS_PER_PAGE = 10   # 10 منصات بالصفحة (صفان لكل سطر)
CATEGORIES_PER_PAGE = 8    # 8 فئات بالصفحة
SERVICES_PER_PAGE = 8      # 8 خدمات بالصفحة
SEARCH_PER_PAGE = 8        # 8 نتائج بحث بالصفحة
SEARCH_MAX_RESULTS = 60    # سقف نتائج البحث المخزنة للمستخدم

# أيقونات المنصات المعروفة (خارج الخريطة → 🌐)
_PLATFORM_ICONS = {
    "Instagram": "📸", "TikTok": "🎵", "YouTube": "▶️", "Facebook": "📘",
    "Telegram": "✈️", "Twitter / X": "🐦", "Snapchat": "👻", "Spotify": "🎧",
    "Twitch": "🎮", "LinkedIn": "💼", "Pinterest": "📌", "Reddit": "👽",
    "Discord": "💬", "SoundCloud": "🔊", "Threads": "🧵", "VK": "🇷🇺",
    "Likee": "💚", "Kwai": "🎬", "IMO": "📞",
}


# ── مساعدات مشتركة ─────────────────────────────────────────────────────────

async def _get_margin() -> tuple:
    """قراءة هامش الربح الحالي (multiplier, fixed_fee_cents) — مصدر واحد
    لإعدادات العرض في كل شاشات الكتالوج والبحث."""
    try:
        mult = Decimal(str(await settings_service.get_setting(
            "smm_profit_multiplier", "2.0")))
        if mult < Decimal("1.0"):
            mult = Decimal("1.0")
    except (InvalidOperation, ValueError, TypeError, ArithmeticError):
        mult = Decimal("2.0")
    try:
        fee = int(await settings_service.get_setting(
            "smm_fixed_fee_cents", "0") or 0)
    except (ValueError, TypeError):
        fee = 0
    return mult, fee


def _platform_icon(platform: str) -> str:
    return _PLATFORM_ICONS.get(str(platform), "🌐")


# ── 1) جذر التصفّح — قائمة المنصات ────────────────────────────────────────

async def _render_platforms(catalog: list, page: int, lang: str):
    total = len(catalog)
    pages = max(1, (total + PLATFORMS_PER_PAGE - 1) // PLATFORMS_PER_PAGE)
    page = max(0, min(page, pages - 1))
    builder = InlineKeyboardBuilder()
    slice_ = catalog[page * PLATFORMS_PER_PAGE:(page + 1) * PLATFORMS_PER_PAGE]
    row = []
    for idx, node in enumerate(slice_):
        abs_idx = page * PLATFORMS_PER_PAGE + idx
        count = sum(len(c["services"]) for c in node["categories"])
        row.append(InlineKeyboardButton(
            text=truncate(
                f"{_platform_icon(node['platform'])} {node['platform']} ({count})",
                30),
            # [NAV-CAT v3.0 / P0-0.5 — P-01] ``ppage`` = صفحة المنصات الحالية:
            # الرجوع من الفئات يعيد لنفس صفحة المنصات لا للصفحة 0 (R4).
            callback_data=SmmCatalogCallback(
                action="cat", plat=abs_idx, ppage=page).pack()))
        if len(row) == 2:
            builder.row(*row)
            row = []
    if row:
        builder.row(*row)
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(
            text=get_text("btn_prev", lang),
            callback_data=SmmCatalogCallback(
                action="plat", page=page - 1).pack()))
    if page < pages - 1:
        nav.append(InlineKeyboardButton(
            text=get_text("btn_next", lang),
            callback_data=SmmCatalogCallback(
                action="plat", page=page + 1).pack()))
    if nav:
        builder.row(*nav)
    builder.row(InlineKeyboardButton(text=get_text("btn_back", lang),
                                     callback_data="smm_main"))
    # [NAV-CAT v3.0 / P0-0.2 — R3] شاشة عمق ≥3: صف [🏠 الرئيسية] بعد الرجوع
    append_home_row(builder, lang)
    header = get_text("smm_browse_title", lang,
                      page=page + 1, pages=pages, total=total)
    return header, builder.as_markup()


@router.callback_query(F.data == "smm_browse")
async def smm_browse(callback: CallbackQuery, state: FSMContext):
    if not await _check_smm_enabled(callback):
        return
    # [NAV-CAT v3.0 / المرحلة 6 — 6.5/M2] بصمة قياس شاشة (بلا تغيير سلوك)
    # — متوسط نقرات الوصول لبطاقة الخدمة (scripts/measure_navcat_baseline.py).
    logger.info("[NAV-CAT] screen=smm_plat user=%s", callback.from_user.id)
    # [NAV-CAT v3.0 / P0-0.12] شاشة عرض صرفة: إسقاط حالة FSM العتيقة.
    await state.set_state(None)
    lang = await fetch_user_language(callback.from_user.id)
    await answer_once(callback)
    try:
        provider = await _active_provider(state)
        services = await provider.get_services()
    except Exception as exc:
        logger.warning(f"smm_browse: فشل جلب الخدمات: {exc}")
        # [NAV-CAT v3.0 / المرحلة 1 — P-10] شاشة فشل مزوّد سياقية: [🔄 إعادة
        # المحاولة] يعيد فتح نفس الشاشة + [🏠 الرئيسية] بدل نص ميت.
        await callback.message.edit_text(
            get_text("smm_service_unavailable", lang),
            reply_markup=build_retry_keyboard(lang, "smm_browse"))
        return
    text, markup = await _render_platforms(build_catalog(services), 0, lang)
    try:
        await callback.message.edit_text(text, parse_mode="HTML",
                                         reply_markup=markup)
    except Exception:
        await callback.message.answer(text, parse_mode="HTML",
                                      reply_markup=markup)


@router.callback_query(SmmCatalogCallback.filter(F.action == "plat"))
async def smm_browse_platforms_page(callback: CallbackQuery,
                                    callback_data: SmmCatalogCallback,
                                    state: FSMContext):
    """ترقيم صفحات قائمة المنصات."""
    if not await _check_smm_enabled(callback):
        return
    # [NAV-CAT v3.0 / المرحلة 6 — 6.5/M2] بصمة قياس شاشة (بلا تغيير سلوك).
    logger.info("[NAV-CAT] screen=smm_plat user=%s", callback.from_user.id)
    # [NAV-CAT v3.0 / P0-0.12] شاشة عرض صرفة: إسقاط حالة FSM العتيقة.
    await state.set_state(None)
    lang = await fetch_user_language(callback.from_user.id)
    await answer_once(callback)
    try:
        provider = await _active_provider(state)
        services = await provider.get_services()
    except Exception as exc:
        logger.warning(f"smm_browse_platforms_page: {exc}")
        # [NAV-CAT v3.0 / المرحلة 1 — P-10] إعادة المحاولة لنفس الصفحة + الرئيسية.
        retry_cb = SmmCatalogCallback(action="plat",
                                      page=callback_data.page).pack()
        await callback.message.edit_text(
            get_text("smm_service_unavailable", lang),
            reply_markup=build_retry_keyboard(lang, retry_cb))
        return
    text, markup = await _render_platforms(build_catalog(services),
                                           callback_data.page, lang)
    try:
        await callback.message.edit_text(text, parse_mode="HTML",
                                         reply_markup=markup)
    except Exception:
        await callback.message.answer(text, parse_mode="HTML",
                                      reply_markup=markup)


# ── 2) فئات المنصة ────────────────────────────────────────────────────────

def _render_categories(catalog: list, plat_idx: int, page: int, lang: str,
                       plat_page: int = 0):
    """[NAV-CAT v3.0 / P0-0.5 — P-02] ``plat_page`` (من ``ppage`` المشفّر في
    زر الدخول) يحدد وجهة الرجوع: صفحة المنصات نفسها التي فُتحت منها الفئات."""
    if not (0 <= plat_idx < len(catalog)):
        return None, None
    node = catalog[plat_idx]
    cats = node["categories"]
    total = len(cats)
    pages = max(1, (total + CATEGORIES_PER_PAGE - 1) // CATEGORIES_PER_PAGE)
    page = max(0, min(page, pages - 1))
    builder = InlineKeyboardBuilder()
    for idx, cat in enumerate(
            cats[page * CATEGORIES_PER_PAGE:(page + 1) * CATEGORIES_PER_PAGE]):
        abs_idx = page * CATEGORIES_PER_PAGE + idx
        builder.row(InlineKeyboardButton(
            text=truncate(
                f"📂 {cat['name']} ({len(cat['services'])})", 40),
            # ``ppage`` = صفحة الفئات الحالية — رجوع الخدمات يعيد لها (R4).
            callback_data=SmmCatalogCallback(
                action="svc", plat=plat_idx, cat=abs_idx,
                ppage=page).pack()))
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(
            text=get_text("btn_prev", lang),
            callback_data=SmmCatalogCallback(
                action="cat", plat=plat_idx, page=page - 1).pack()))
    if page < pages - 1:
        nav.append(InlineKeyboardButton(
            text=get_text("btn_next", lang),
            callback_data=SmmCatalogCallback(
                action="cat", plat=plat_idx, page=page + 1).pack()))
    if nav:
        builder.row(*nav)
    # [NAV-CAT v3.0 / P0-0.5 — P-01] الرجوع الواعي بالصفحة إلى المنصات.
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=SmmCatalogCallback(
            action="plat", page=plat_page).pack()))
    # [NAV-CAT v3.0 / P0-0.2 — R3] صف [🏠 الرئيسية] بعد صف الرجوع
    append_home_row(builder, lang)
    header = get_text(
        "smm_browse_cats_title", lang,
        platform=f"{_platform_icon(node['platform'])} {esc(node['platform'])}",
        page=page + 1, pages=pages)
    return header, builder.as_markup()


@router.callback_query(SmmCatalogCallback.filter(F.action == "cat"))
async def smm_browse_categories(callback: CallbackQuery,
                                callback_data: SmmCatalogCallback,
                                state: FSMContext):
    if not await _check_smm_enabled(callback):
        return
    # [NAV-CAT v3.0 / المرحلة 6 — 6.5/M2] بصمة قياس شاشة (بلا تغيير سلوك).
    logger.info("[NAV-CAT] screen=smm_cat user=%s", callback.from_user.id)
    # [NAV-CAT v3.0 / P0-0.12] شاشة عرض صرفة: إسقاط حالة FSM العتيقة.
    await state.set_state(None)
    lang = await fetch_user_language(callback.from_user.id)
    await answer_once(callback)
    try:
        provider = await _active_provider(state)
        services = await provider.get_services()
    except Exception as exc:
        logger.warning(f"smm_browse_categories: {exc}")
        # [NAV-CAT v3.0 / المرحلة 1 — P-10] إعادة المحاولة لنفس الشاشة + الرئيسية.
        retry_cb = SmmCatalogCallback(
            action="cat", plat=callback_data.plat, page=callback_data.page,
            ppage=callback_data.ppage).pack()
        await callback.message.edit_text(
            get_text("smm_service_unavailable", lang),
            reply_markup=build_retry_keyboard(lang, retry_cb))
        return
    text, markup = _render_categories(build_catalog(services),
                                       callback_data.plat,
                                       callback_data.page, lang,
                                       plat_page=callback_data.ppage)
    if markup is None:
        # [NAV-CAT v3.0 / P0-0.10 — R14] بعد نداء المزوّد البطيء: إشعار
        # edit_text لا alert ثانٍ (كان إجابة ثانية على نفس الاستعلام).
        try:
            await callback.message.edit_text(
                get_text("smm_service_unavailable", lang))
        except Exception:
            pass
        return
    try:
        await callback.message.edit_text(text, parse_mode="HTML",
                                         reply_markup=markup)
    except Exception:
        await callback.message.answer(text, parse_mode="HTML",
                                      reply_markup=markup)


# ── 3) خدمات الفئة ────────────────────────────────────────────────────────

def _svc_id(svc: dict) -> str:
    return str(svc.get("service", svc.get("id", "")))


def _render_services(node: dict, page: int, lang: str,
                     plat_idx: int, cat_idx: int, cat_page: int = 0,
                     sort: str = "n", mult=None, fee: int = 0):
    """[NAV-CAT v3.0 / P0-0.5 — P-02] ``cat_page`` (من ``ppage``) يحدد وجهة
    الرجوع: نفس صفحة الفئات التي فُتحت منها الخدمات (R4).

    [NAV-CAT v3.0 / المرحلة 1 — P-21/P-22] كل زر خدمة يعرض **سعر البيع**
    (سعر المزوّد الخام لا يُعرض أبداً) عبر service_button_label: أيقونة
    النوع + اسم مقصوص (24–28) + «— X.XX$/1k».

    [NAV-CAT v3.0 / المرحلة 1 — P-23] ``sort`` (n/a/d): الفرز على القائمة
    المجمّعة في الذاكرة (sort_services) + رقائق الفرز أعلى القائمة تعيد
    فتح الشاشة بالفرز المختار (تبديل الفرز يعيد للصفحة 0)؛ كل أزرار
    الخدمة/التنقل تحمل ``sort`` كي يبقى الرجوع الواعي على نفس الفرز.
    """
    services = sort_services(node["services"], sort, mult, fee)
    total = len(services)
    pages = max(1, (total + SERVICES_PER_PAGE - 1) // SERVICES_PER_PAGE)
    page = max(0, min(page, pages - 1))
    builder = InlineKeyboardBuilder()
    # رقائق الفرز أعلى القائمة (فئة واحدة بلا خيار فرز — لا رقائق)
    if total > 1:
        builder.row(
            InlineKeyboardButton(
                text=get_text("smm_sort_cheapest_btn", lang),
                callback_data=SmmCatalogCallback(
                    action="svc", plat=plat_idx, cat=cat_idx, page=0,
                    ppage=cat_page, sort="a").pack()),
            InlineKeyboardButton(
                text=get_text("smm_sort_expensive_btn", lang),
                callback_data=SmmCatalogCallback(
                    action="svc", plat=plat_idx, cat=cat_idx, page=0,
                    ppage=cat_page, sort="d").pack()),
            InlineKeyboardButton(
                text=get_text("smm_sort_default_btn", lang),
                callback_data=SmmCatalogCallback(
                    action="svc", plat=plat_idx, cat=cat_idx, page=0,
                    ppage=cat_page, sort="n").pack()),
        )
    price_tpl = get_text("smm_service_btn_price", lang)
    for idx, svc in enumerate(
            services[page * SERVICES_PER_PAGE:(page + 1) * SERVICES_PER_PAGE]):
        abs_idx = page * SERVICES_PER_PAGE + idx
        builder.row(InlineKeyboardButton(
            text=service_button_label(svc, mult, fee, price_tpl),
            callback_data=SmmCatalogCallback(
                action="view", plat=plat_idx, cat=cat_idx,
                svc=abs_idx, page=page, sort=sort).pack()))
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(
            text=get_text("btn_prev", lang),
            callback_data=SmmCatalogCallback(
                action="svc", plat=plat_idx, cat=cat_idx, page=page - 1,
                ppage=cat_page, sort=sort).pack()))
    if page < pages - 1:
        nav.append(InlineKeyboardButton(
            text=get_text("btn_next", lang),
            callback_data=SmmCatalogCallback(
                action="svc", plat=plat_idx, cat=cat_idx, page=page + 1,
                ppage=cat_page, sort=sort).pack()))
    if nav:
        builder.row(*nav)
    # [NAV-CAT v3.0 / P0-0.5 — P-02] الرجوع الواعي بالصفحة إلى الفئات.
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=SmmCatalogCallback(
            action="cat", plat=plat_idx, page=cat_page).pack()))
    # [NAV-CAT v3.0 / P0-0.2 — R3] صف [🏠 الرئيسية] بعد صف الرجوع
    append_home_row(builder, lang)
    header = get_text(
        "smm_browse_services_title", lang,
        platform=esc(node["platform"]), category=esc(node["category"]),
        page=page + 1, pages=pages, total=total)
    return header, builder.as_markup()


@router.callback_query(SmmCatalogCallback.filter(F.action == "svc"))
async def smm_browse_services(callback: CallbackQuery,
                              callback_data: SmmCatalogCallback,
                              state: FSMContext):
    if not await _check_smm_enabled(callback):
        return
    # [NAV-CAT v3.0 / المرحلة 6 — 6.5/M2] بصمة قياس شاشة (بلا تغيير سلوك).
    logger.info("[NAV-CAT] screen=smm_svc user=%s", callback.from_user.id)
    # [NAV-CAT v3.0 / P0-0.12] شاشة عرض صرفة: إسقاط حالة FSM العتيقة.
    await state.set_state(None)
    lang = await fetch_user_language(callback.from_user.id)
    await answer_once(callback)
    # [NAV-CAT v3.0 / المرحلة 1 — P-23] الفرز الموحّد n/a/d (توافق خلفي R13:
    # الكولباكات القديمة بلا الحقل تُفك بالافتراضي "n") + هامش أزرار الأسعار.
    sort = normalize_sort(callback_data.sort)
    try:
        provider = await _active_provider(state)
        services = await provider.get_services()
    except Exception as exc:
        logger.warning(f"smm_browse_services: {exc}")
        # [NAV-CAT v3.0 / المرحلة 1 — P-10] إعادة المحاولة لنفس الشاشة (بنفس
        # الفرز) + الرئيسية.
        retry_cb = SmmCatalogCallback(
            action="svc", plat=callback_data.plat, cat=callback_data.cat,
            page=callback_data.page, ppage=callback_data.ppage,
            sort=sort).pack()
        await callback.message.edit_text(
            get_text("smm_service_unavailable", lang),
            reply_markup=build_retry_keyboard(lang, retry_cb))
        return
    node = find_category_services(build_catalog(services),
                                  callback_data.plat, callback_data.cat)
    if node is None:
        # [NAV-CAT v3.0 / P0-0.10 — R14] بعد نداء المزوّد البطيء: إشعار
        # edit_text لا alert ثانٍ (كان إجابة ثانية على نفس الاستعلام).
        try:
            await callback.message.edit_text(
                get_text("smm_service_unavailable", lang))
        except Exception:
            pass
        return
    mult, fee = await _get_margin()
    text, markup = _render_services(node, callback_data.page, lang,
                                    callback_data.plat, callback_data.cat,
                                    cat_page=callback_data.ppage, sort=sort,
                                    mult=mult, fee=fee)
    try:
        await callback.message.edit_text(text, parse_mode="HTML",
                                         reply_markup=markup)
    except Exception:
        await callback.message.answer(text, parse_mode="HTML",
                                      reply_markup=markup)


# ── 4) بطاقة الخدمة + بدء الشراء ─────────────────────────────────────────

async def _service_info_from_id(service_id: str, state: FSMContext):
    """بطاقة خدمة صارمة (SmmServiceInfo) عبر provider.get_service — الفشل
    يعيد None (المستدعي يعرض رسالة عدم التوفر)."""
    try:
        provider = await _active_provider(state)
        return await provider.get_service(service_id)
    except Exception as exc:
        logger.warning(f"_service_info_from_id({service_id}) فشل: {exc}")
        return None


async def _render_service_card(service_id: str, state: FSMContext, lang: str,
                               back_callback: str, buy_callback: str):
    """بطاقة الخدمة بنصّها وأزرارها — سعر البيع لكل 1000 (لا سعر المزوّد).

    [NAV-CAT v3.0 / المرحلة 1 — P-38] ``buy_callback`` إلزامي: زر الشراء
    يحمل إحداثيات البطاقة **دائماً** (action="buy" المُوثَّق في المصنعين —
    SmmCatalogCallback لرحلة التصفح وSmmSearchCallback لرحلة البحث). صيغة
    ``f"smm_buy:{service_id}"[:64]`` القديمة كانت تقصّ المعرفات الطويلة
    (>56 حرفاً) فيفشل الشراء من بطاقة البحث — أُسقطت كلياً؛ المسار القديم
    ``smm_service_buy`` يبقى لخدمة الرسائل القديمة القائمة فقط (R13).
    """
    info = await _service_info_from_id(service_id, state)
    if info is None:
        return None, None
    mult, fee = await _get_margin()
    sell = compute_unit_sell_cents(info.rate, mult, fee)
    refill_txt = get_text("smm_cap_yes", lang) if info.refill \
        else get_text("smm_cap_no", lang)
    cancel_txt = get_text("smm_cap_yes", lang) if info.cancel \
        else get_text("smm_cap_no", lang)
    text = get_text(
        "smm_service_card", lang,
        service=esc(info.name),
        category=esc(info.category or "—"),
        price=format_cents(sell),
        min=info.min_quantity, max=info.max_quantity,
        refill=refill_txt, cancel=cancel_txt,
    )
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("smm_buy_btn", lang),
        callback_data=str(buy_callback)[:64]))
    builder.row(InlineKeyboardButton(text=get_text("btn_back", lang),
                                     callback_data=str(back_callback)[:64]))
    # [NAV-CAT v3.0 / P0-0.2 — R3] شاشة عمق ≥4: صف [🏠 الرئيسية] بعد الرجوع
    append_home_row(builder, lang)
    return text, builder.as_markup()


@router.callback_query(F.data.startswith("smm_buy:"))
async def smm_service_buy(callback: CallbackQuery, state: FSMContext):
    """بدء الشراء من بطاقة الخدمة (كتالوج أو بحث) — يستدعي المشترك
    ``_begin_purchase`` بنفس رحلة الinline الحالية: بطاقة الخدمة → رابط →
    كمية → تأكيد. معرّف الخدمة رقمي قصير عادةً؛ القيم الطويلة تُقص عند 64."""
    if not await _check_smm_enabled(callback):
        return
    service_id = str(callback.data or "").split(":", 1)[1].strip()
    if not service_id:
        await callback.answer(get_text("smm_service_unavailable", "ar"),
                              show_alert=True)
        return
    await _begin_purchase(callback, state, service_id)


async def _begin_purchase(callback: CallbackQuery, state: FSMContext,
                          service_id: str, view_cb: str = None):
    """تخزين بيانات الخدمة في FSM والدخول لرحلة الرابط (نفس حقول
    smm_chosen_service الحرفية — المرجع نفسه لحساب السعر والتنفيذ).

    [NAV-CAT v3.0 / P0-0.8 — R2] ``view_cb`` (بطاقة الخدمة الأصل من رحلة
    الكتالوج) يُخزَّن بيانات رحلة ويُرمَّ في زر [❌ إلغاء] على مطالبة
    الرابط: العودة عديمة الحالة لنفس البطاقة (معالج view يمسح الحالة).
    """
    lang = await fetch_user_language(callback.from_user.id)
    info = await _service_info_from_id(service_id, state)
    if info is None:
        await answer_once(callback, get_text("smm_service_unavailable", lang),
                          show_alert=True)
        return
    await state.update_data(
        service_id=info.service_id,
        service_name=info.name,
        service_category=info.category,
        service_rate=str(info.rate),
        service_min=info.min_quantity,
        service_max=info.max_quantity,
        service_refill=info.refill,
        service_cancel=info.cancel,
        smm_view_cb=view_cb,
    )
    await state.set_state(SmmState.waiting_link)
    await answer_once(callback)
    text = get_text("smm_link_prompt_service", lang, service=esc(info.name))
    # [NAV-CAT v3.0 / P0-0.8 — R2] مطالبة الرابط تحمل [❌ إلغاء] بوجهة
    # مشفّرة في الزر (بطاقة الخدمة أو الإلغاء العام).
    builder = InlineKeyboardBuilder()
    builder.row(input_cancel_button(lang, view_cb))
    try:
        await callback.message.edit_text(text, parse_mode="HTML",
                                         reply_markup=builder.as_markup())
    except Exception:
        await callback.message.answer(text, parse_mode="HTML",
                                      reply_markup=builder.as_markup())


@router.callback_query(SmmCatalogCallback.filter(F.action == "buy"))
async def smm_catalog_buy(callback: CallbackQuery,
                          callback_data: SmmCatalogCallback,
                          state: FSMContext):
    """[NAV-CAT v3.0 / P0-0.8] بدء الشراء من بطاقة الكتالوج بإحداثياتها
    الكاملة — مطالبة الرابط تحمل إلغاءً يعيد لنفس البطاقة بعينها."""
    if not await _check_smm_enabled(callback):
        return
    # [NAV-CAT v3.0 / المرحلة 1 — P-23] الإحداثيات تشير لقائمة مرتَّبة — نفس
    # فرز العرض يُطبَّق قبل الفهرسة (توافق خلفي R13: بلا الحقل = "n").
    sort = normalize_sort(callback_data.sort)
    view_cb = SmmCatalogCallback(
        action="view", plat=callback_data.plat, cat=callback_data.cat,
        svc=callback_data.svc, page=callback_data.page, sort=sort).pack()
    # service_id يُستخرج من الكتالوج عبر الإحداثيات (نفس مسار view).
    lang = await fetch_user_language(callback.from_user.id)
    try:
        provider = await _active_provider(state)
        services = await provider.get_services()
    except Exception as exc:
        logger.warning(f"smm_catalog_buy: {exc}")
        await answer_once(callback, get_text("smm_service_unavailable", lang),
                          show_alert=True)
        return
    node = find_category_services(build_catalog(services),
                                  callback_data.plat, callback_data.cat)
    mult, fee = await _get_margin()
    ordered = sort_services(node["services"] if node else [], sort, mult, fee)
    if node is None or not (0 <= callback_data.svc < len(ordered)):
        # [NAV-CAT v3.0 / P0-0.10 — R14] إشعار edit_text بعد نداء المزوّد.
        try:
            await callback.message.edit_text(
                get_text("smm_service_unavailable", lang))
        except Exception:
            pass
        return
    service_id = _svc_id(ordered[callback_data.svc])
    await _begin_purchase(callback, state, service_id, view_cb=view_cb)


@router.callback_query(SmmCatalogCallback.filter(F.action == "view"))
async def smm_service_view(callback: CallbackQuery,
                           callback_data: SmmCatalogCallback,
                           state: FSMContext):
    if not await _check_smm_enabled(callback):
        return
    # [NAV-CAT v3.0 / P0-0.12] شاشة عرض صرفة: إسقاط حالة FSM العتيقة —
    # يخدم كذلك وجهة [❌ إلغاء] من مطالبة الرابط (إلغاء الرحلة بالعرض).
    await state.set_state(None)
    lang = await fetch_user_language(callback.from_user.id)
    # [NAV-CAT v3.0 / المرحلة 6 — 6.5/M2] بطاقة الخدمة المعروضة بالسعر —
    # نقطة نهاية قياس عمق النقرات (بلا تغيير سلوك).
    logger.info("[NAV-CAT] screen=smm_view user=%s", callback.from_user.id)
    # [NAV-CAT v3.0 / المرحلة 1 — P-39] لا إجابة مبكرة: تُحسم عند نتيجة جلب
    # البطاقة — الفشل يُجاب toast (يُبقي قائمة الخدمات الحية على الشاشة)
    # والنجاح يُجاب فارغة. نداء المزوّد هنا من الكاش (سريع في الأعم الأغلب).
    sort = normalize_sort(callback_data.sort)
    try:
        provider = await _active_provider(state)
        services = await provider.get_services()
    except Exception as exc:
        logger.warning(f"smm_service_view: {exc}")
        await answer_once(callback)
        # [NAV-CAT v3.0 / المرحلة 6 — صفر شاشات ميتة] فشل جلب البطاقة:
        # [🔄 إعادة المحاولة] يعيد فتح نفس البطاقة (كولباك معاد الدخول) +
        # [🏠 الرئيسية] — بنفس عرف plat/cat/svc المجاورة أعلاه (P-10).
        await callback.message.edit_text(
            get_text("smm_service_unavailable", lang),
            reply_markup=build_retry_keyboard(lang, callback_data.pack()))
        return
    node = find_category_services(build_catalog(services),
                                  callback_data.plat, callback_data.cat)
    mult, fee = await _get_margin()
    ordered = sort_services(node["services"] if node else [], sort, mult, fee)
    if node is None or not (0 <= callback_data.svc < len(ordered)):
        # [NAV-CAT v3.0 / P0-0.10 — R14] بعد نداء المزوّد البطيء: إشعار
        # edit_text لا alert ثانٍ (كان إجابة ثانية على نفس الاستعلام).
        await answer_once(callback)
        try:
            await callback.message.edit_text(
                get_text("smm_service_unavailable", lang))
        except Exception:
            pass
        return
    service_id = _svc_id(ordered[callback_data.svc])
    back_cb = SmmCatalogCallback(
        action="svc", plat=callback_data.plat, cat=callback_data.cat,
        page=callback_data.page, sort=sort).pack()
    # [NAV-CAT v3.0 / P0-0.8] زر الشراء بإحداثيات البطاقة — مطالبة الرابط
    # تحمل إلغاءاً يعيد لهذه البطاقة بعينها.
    buy_cb = SmmCatalogCallback(
        action="buy", plat=callback_data.plat, cat=callback_data.cat,
        svc=callback_data.svc, page=callback_data.page, sort=sort).pack()
    text, markup = await _render_service_card(
        service_id, state, lang, back_cb, buy_callback=buy_cb)
    if text is None:
        # [NAV-CAT v3.0 / المرحلة 1 — P-39] فشل جلب البطاقة = toast فقط —
        # **لا استبدال الشاشة الحية**: قائمة الخدمات تبقى قائمة على الشاشة
        # والمستخدم يعيد المحاولة أو يختار غيرها (كانت تُستبدل بموت القائمة).
        await answer_once(callback, get_text("smm_fetch_price_error", lang))
        return
    await answer_once(callback)
    try:
        await callback.message.edit_text(text, parse_mode="HTML",
                                         reply_markup=markup)
    except Exception:
        await callback.message.answer(text, parse_mode="HTML",
                                      reply_markup=markup)


# ── 5) البحث النصي داخل البوت ──────────────────────────────────────────────

@router.callback_query(F.data == "smm_search")
async def smm_search_open(callback: CallbackQuery, state: FSMContext):
    """زر البحث داخل البوت — ينتظر نصاً من المستخدم (مرادفات عربية تدعم)."""
    if not await _check_smm_enabled(callback):
        return
    lang = await fetch_user_language(callback.from_user.id)
    await state.set_state(SmmState.waiting_search_query)
    await answer_once(callback)
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text=get_text("btn_back", lang),
                                     callback_data="smm_main"))
    # [NAV-CAT v3.0 / P0-0.2 — R3] شاشة عمق ≥3: صف [🏠 الرئيسية] بعد الرجوع
    append_home_row(builder, lang)
    text = get_text("smm_search_prompt", lang)
    try:
        await callback.message.edit_text(text, parse_mode="HTML",
                                        reply_markup=builder.as_markup())
    except Exception:
        await callback.message.answer(text, parse_mode="HTML",
                                      reply_markup=builder.as_markup())


@router.message(SmmState.waiting_search_query, F.text)
async def smm_search_receive(message, state: FSMContext):
    """استقبال نص البحث → بحث مرتَّب → تخزين النتائج في FSM → شاشة النتائج."""
    from aiogram.types import Message
    if not isinstance(message, Message):
        return
    lang = await fetch_user_language(message.from_user.id)
    query = (message.text or "").strip()
    if not query:
        await message.answer(get_text("smm_search_prompt", lang))
        return
    try:
        provider = await _active_provider(state)
        services = await provider.get_services()
    except Exception as exc:
        logger.warning(f"smm_search_receive: {exc}")
        # [NAV-CAT v3.0 / P0-0.4 — P-58] فشل المزوّد يُسقط حالة انتظار
        # البحث — لا تبقى مغلفة للمستخدم مدخلاً ميتاً بعد الرسالة.
        await state.set_state(None)
        # [NAV-CAT v3.0 / المرحلة 6 — صفر شاشات ميتة] شاشة الفشل بأزرار
        # (النص مسار إدخال لا يُعاد بكولباك — الرئيسية/الرجوع للميزة).
        fail_builder = InlineKeyboardBuilder()
        fail_builder.row(InlineKeyboardButton(
            text=get_text("btn_back", lang), callback_data="smm_main"))
        append_home_row(fail_builder, lang)
        await message.answer(get_text("smm_service_unavailable", lang),
                             reply_markup=fail_builder.as_markup())
        return
    results = search_ranked(services, query, limit=SEARCH_MAX_RESULTS)
    ids = [_svc_id(s) for s in results]
    names = {s.get("service", s.get("id")): s.get("name") for s in results}
    # [NAV-CAT v3.0 / المرحلة 1 — P-21/P-22] النتائج الكاملة (بالـrate) تُخزَّن
    # كي تعرض أزرار النتائج سعر البيع — المفاتيح القائمة تُصان كما هي (توافق).
    await state.update_data(smm_search_ids=ids, smm_search_names=names,
                            smm_search_svcs=[dict(s) for s in results],
                            smm_search_query=query)
    await state.set_state(None)
    if not ids:
        builder = InlineKeyboardBuilder()
        builder.row(InlineKeyboardButton(
            text=get_text("smm_search_again_btn", lang),
            callback_data="smm_search"))
        builder.row(InlineKeyboardButton(text=get_text("btn_back", lang),
                                         callback_data="smm_main"))
        # [NAV-CAT v3.0 / P0-0.2 — R3] صف [🏠 الرئيسية] بعد صف الرجوع
        append_home_row(builder, lang)
        await message.answer(get_text("smm_no_results", lang),
                             reply_markup=builder.as_markup())
        return
    await _send_search_results(message, ids, names, query, 0, lang,
                               svcs=results)


async def _send_search_results(message, ids: list, names: dict,
                               query: str, page: int, lang: str,
                               svcs: list = None):
    """إرسال/تعديل شاشة نتائج البحث بأسماء الخدمات الحقيقية على الأزرار.

    [NAV-CAT v3.0 / المرحلة 1 — P-21/P-22] ``svcs``: النتائج الكاملة من FSM
    (بها rate) — كل زر نتيجة يعرض سعر البيع عبر service_button_label؛ جلسات
    FSM أقدم من الترقية (بلا ``svcs``) تتراجع لصيغة الاسم المجردة القائمة.
    """
    total = len(ids)
    pages = max(1, (total + SEARCH_PER_PAGE - 1) // SEARCH_PER_PAGE)
    page = max(0, min(page, pages - 1))
    builder = InlineKeyboardBuilder()
    mult, fee = await _get_margin()
    price_tpl = get_text("smm_service_btn_price", lang)
    for idx in range(page * SEARCH_PER_PAGE,
                     min((page + 1) * SEARCH_PER_PAGE, total)):
        svc = svcs[idx] if isinstance(svcs, list) and idx < len(svcs) else None
        if svc is not None:
            label = service_button_label(svc, mult, fee, price_tpl)
        else:
            name = names.get(ids[idx], ids[idx]) if names else ids[idx]
            label = truncate(f"📦 {name}", 44)
        builder.row(InlineKeyboardButton(
            text=label,
            callback_data=SmmSearchCallback(
                action="view", idx=idx, page=page).pack()))
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(
            text=get_text("btn_prev", lang),
            callback_data=SmmSearchCallback(action="page", page=page - 1).pack()))
    if page < pages - 1:
        nav.append(InlineKeyboardButton(
            text=get_text("btn_next", lang),
            callback_data=SmmSearchCallback(action="page", page=page + 1).pack()))
    if nav:
        builder.row(*nav)
    builder.row(InlineKeyboardButton(
        text=get_text("smm_search_again_btn", lang),
        callback_data="smm_search"))
    builder.row(InlineKeyboardButton(text=get_text("btn_back", lang),
                                     callback_data="smm_main"))
    # [NAV-CAT v3.0 / P0-0.2 — R3] صف [🏠 الرئيسية] بعد صف الرجوع
    append_home_row(builder, lang)
    text = get_text("smm_search_results_title", lang,
                    query=esc(query), page=page + 1, pages=pages)
    markup = builder.as_markup()
    try:
        await message.edit_text(text, parse_mode="HTML", reply_markup=markup)
    except Exception:
        await message.answer(text, parse_mode="HTML", reply_markup=markup)


@router.callback_query(SmmSearchCallback.filter(F.action == "page"))
async def smm_search_results_page(callback: CallbackQuery,
                                  callback_data: SmmSearchCallback,
                                  state: FSMContext):
    if not await _check_smm_enabled(callback):
        return
    # [NAV-CAT v3.0 / P0-0.12] شاشة عرض صرفة: إسقاط حالة FSM العتيقة.
    await state.set_state(None)
    lang = await fetch_user_language(callback.from_user.id)
    data = await state.get_data()
    ids = data.get("smm_search_ids") or []
    if not ids:
        await answer_once(callback, get_text("smm_no_results", lang),
                          show_alert=True)
        return
    await answer_once(callback)
    await _send_search_results(callback.message, ids,
                               data.get("smm_search_names") or {},
                               str(data.get("smm_search_query") or ""),
                               callback_data.page, lang,
                               svcs=data.get("smm_search_svcs"))


@router.callback_query(SmmSearchCallback.filter(F.action == "view"))
async def smm_search_service_view(callback: CallbackQuery,
                                  callback_data: SmmSearchCallback,
                                  state: FSMContext):
    if not await _check_smm_enabled(callback):
        return
    # [NAV-CAT v3.0 / P0-0.12] شاشة عرض صرفة: إسقاط حالة FSM العتيقة.
    await state.set_state(None)
    lang = await fetch_user_language(callback.from_user.id)
    data = await state.get_data()
    ids = data.get("smm_search_ids") or []
    if not (0 <= callback_data.idx < len(ids)):
        await answer_once(callback, get_text("smm_service_unavailable", lang),
                          show_alert=True)
        return
    # [NAV-CAT v3.0 / المرحلة 1 — P-39] لا إجابة مبكرة: فشل جلب البطاقة يُجاب
    # toast (قائمة النتائج تبقى حية) والنجاح يُجاب فارغة عند حسم النتيجة.
    back_cb = SmmSearchCallback(action="page",
                                page=callback_data.page).pack()
    # [NAV-CAT v3.0 / المرحلة 1 — P-38] زر الشراء بإحداثيات نتيجة البحث
    # (action="buy" المُوثَّق في مصنع SmmSearchCallback) — لا f-string قاصّة
    # للمعرفات الطويلة (>56 حرفاً كانت تفشل هنا).
    buy_cb = SmmSearchCallback(action="buy", idx=callback_data.idx,
                               page=callback_data.page).pack()
    text, markup = await _render_service_card(
        ids[callback_data.idx], state, lang, back_cb, buy_callback=buy_cb)
    if text is None:
        # [NAV-CAT v3.0 / المرحلة 1 — P-39] فشل جلب البطاقة = toast فقط —
        # قائمة نتائج البحث تبقى حية على الشاشة (لا استبدال).
        await answer_once(callback, get_text("smm_fetch_price_error", lang))
        return
    await answer_once(callback)
    try:
        await callback.message.edit_text(text, parse_mode="HTML",
                                         reply_markup=markup)
    except Exception:
        await callback.message.answer(text, parse_mode="HTML",
                                      reply_markup=markup)


@router.callback_query(SmmSearchCallback.filter(F.action == "buy"))
async def smm_search_service_buy(callback: CallbackQuery,
                                 callback_data: SmmSearchCallback,
                                 state: FSMContext):
    """[NAV-CAT v3.0 / المرحلة 1 — P-38] بدء الشراء من بطاقة نتيجة البحث
    بإحداثياتها (idx داخل قائمة نتائج FSM) — المعرف يُستخرج من النتائج
    المخزنة كاملاً غير مقصوص، ومطالبة الرابط تحمل إلغاءً يعيد لنفس البطاقة
    (فعل ``buy`` موثَّق أصلاً في مصنع SmmSearchCallback)."""
    if not await _check_smm_enabled(callback):
        return
    lang = await fetch_user_language(callback.from_user.id)
    data = await state.get_data()
    ids = data.get("smm_search_ids") or []
    if not (0 <= callback_data.idx < len(ids)):
        await answer_once(callback, get_text("smm_service_unavailable", lang),
                          show_alert=True)
        return
    view_cb = SmmSearchCallback(action="view", idx=callback_data.idx,
                                page=callback_data.page).pack()
    await _begin_purchase(callback, state, ids[callback_data.idx],
                          view_cb=view_cb)


# ── 6) أزرار الكميات الجاهزة + تغيير الكمية ────────────────────────────────

@router.callback_query(SmmQtyCallback.filter(),
                       StateFilter(SmmState.waiting_quantity))
async def smm_quantity_preset(callback: CallbackQuery,
                              callback_data: SmmQtyCallback, state: FSMContext):
    """اختيار كمية جاهزة بضغطة — نفس مسار النص الحرفي (تحقق + سعر + تأكيد)
    عبر ``_finalize_quantity`` المشترك في smm_user_handlers."""
    from .smm_user_handlers import _finalize_quantity
    lang = await fetch_user_language(callback.from_user.id)
    data = await state.get_data()
    srv_min = data.get("service_min", 1)
    srv_max = data.get("service_max", 1000000)
    quantity = int(callback_data.quantity)
    if not (int(srv_min) <= quantity <= int(srv_max)):
        await callback.answer(get_text("smm_invalid_quantity", lang,
                                       min=srv_min, max=srv_max), show_alert=True)
        return
    # [NAV-CAT v3.0 / المرحلة 1 — P-39] الفشل يُجاب toast واحدة (بلا إجابة
    # مبكرة قبل الحسم) ولوحة الكميات الحية تبقى على الشاشة — كان الاستبدال
    # يقتل الرحلة كلها. _finalize_quantity حساب محلي سريع (لا نداء مزوّد).
    ok = await _finalize_quantity(callback.message, state, quantity, lang)
    if not ok:
        await answer_once(callback, get_text("smm_fetch_price_error", lang))
        return
    await answer_once(callback)


@router.callback_query(F.data == "smm_change_qty",
                       StateFilter(SmmState.waiting_confirm))
async def smm_change_quantity(callback: CallbackQuery, state: FSMContext):
    """العودة لخطوة الكمية من بطاقة التأكيد (بدل إعادة الرحلة كاملة)."""
    if not await _check_smm_enabled(callback):
        return
    from .smm_user_handlers import _send_quantity_prompt
    lang = await fetch_user_language(callback.from_user.id)
    await state.set_state(SmmState.waiting_quantity)
    await callback.answer()
    await _send_quantity_prompt(callback.message, state, lang)


__all__ = [
    "router",
    "PLATFORMS_PER_PAGE",
    "CATEGORIES_PER_PAGE",
    "SERVICES_PER_PAGE",
    "SEARCH_PER_PAGE",
    "SEARCH_MAX_RESULTS",
    "smm_browse",
    "smm_browse_platforms_page",
    "smm_browse_categories",
    "smm_browse_services",
    "smm_service_buy",
    "smm_catalog_buy",
    "smm_service_view",
    "smm_search_open",
    "smm_search_receive",
    "smm_search_results_page",
    "smm_search_service_view",
    "smm_search_service_buy",
    "smm_quantity_preset",
    "smm_change_quantity",
    "_get_margin",
    "_active_provider",
    "_render_service_card",
    "_begin_purchase",
    "_send_search_results",
    "logger",
]
