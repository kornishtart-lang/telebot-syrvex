"""
واجهة مستخدم موديول SMS — بُناء لوحات المفاتيح وعروض الطلب النشط.

[NAV-CAT v3.0 / المرحلة 3] نقل أنماط HOTFIX-3 المثبتة في وحدة SMM:
  - ``_build_country_picker_content``: منتقي دول **مرقّم كامل** 10/صفحة
    بأعلام لكل دولة (بديل الـ12 الثابتة POPULAR_IDS — 3.3/P-18) مع
    سعر بيع ابتدائي في الزر إن وفره المزود (3.4/P-24).
  - ``_show_active_order``: بطاقة الطلب بمفاتيح locales (3.11/P-65)
    وسطر كود صادق + زرا [👁 إظهار الرقم]/[👁 إظهار الكود] (3.8/3.9).
  - لوحات شاشات الفشل السياقية (3.12/P-74) بنمط smm_user_keyboards.

ملاحظة: البنية الأصلية نُقلت من ``sms_user.py`` في المرحلة 2 (الجولة 3)
من إعادة الهيكلة؛ المرحلة 3 تستبدل محتوى الدالتين الرئيسيتين.
"""
import logging
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from aiogram.types import Message, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder

from modules.sms.services.provider_registry import get_default_provider as _get_sms_client  # [BUG-05 FIX]
from modules.sms.services.catalog import (
    format_cents, compute_sell_cents, truncate,
)
from services.settings_service import settings_service
from utils.translations import get_text
from utils.security import esc  # HTML escape for f-strings
from utils.callback_factories import (
    SmsOrderCallback, SmsHistoryCallback, SmsCountriesCallback, WalletCallback,
)
# [DRY-FIX-1 + Round3 i18n] مساعد اللغة الموحَّد عبر utils.i18n
from utils.i18n import fetch_user_language
from utils.keyboards import append_home_row

# استيراد المساعدات المشتركة (لا توجد مشكلة circular import لأن validators
# لا يستورد keyboards)
from .sms_user_validators import (
    _mask_phone, _get_user_order, _flag_from_short,
)

logger = logging.getLogger(__name__)

# [NAV-CAT v3.0 / المرحلة 3 — 3.3] منتقي الدول المرقّم: 10 دول بالصفحة.
COUNTRIES_PER_PAGE = 10

# أيقونات حالة الطلب في السجل — نفس خريطة SMM (smm_user_keyboards).
STATUS_ICONS = {
    "PENDING": "🔄",
    "WAITING_SMS": "⏳",
    "COMPLETED": "✅",
    "REFUNDED": "💸",
    "CANCELLED": "❌",
    "EXPIRED": "⏰",
    "FAILED": "💥",
}


async def _get_margin() -> tuple:
    """قراءة هامش ربح SMS (multiplier, fixed_fee_cents) — نفس معادلات
    sms_pick_country_cb الحرفية، مصدر واحد لكل شاشات المرحلة 3
    (نقل لنمط _get_margin في smm_catalog_handlers)."""
    try:
        mult = Decimal(str(await settings_service.get_setting(
            "sms_profit_multiplier", "2.0")))
        if mult < Decimal("1.0"):
            mult = Decimal("1.0")
    except (InvalidOperation, ValueError, TypeError, ArithmeticError):
        mult = Decimal("2.0")
    try:
        fee = int(await settings_service.get_setting(
            "sms_fixed_fee_cents", "0") or 0)
    except (ValueError, TypeError):
        fee = 0
    return mult, fee


async def _service_sell_prices(srv_id: str) -> dict:
    """خريطة {country_id: سعر بيع نصاً} لخدمة — من get_service_prices
    (سعر المزود الخام لا يُعرض للعميل أبداً؛ يُحسب سعر البيع بالهامش
    الحالي). الفشل/عدم التوفر → خريطة فارغة (السعر عند الضغط)."""
    try:
        rows = await _get_sms_client().get_service_prices(srv_id)
    except Exception as exc:
        logger.debug(f"_service_sell_prices({srv_id}) unavailable: {exc}")
        return {}
    if not isinstance(rows, list):
        return {}
    mult, fee = await _get_margin()
    prices = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        c_id = str(row.get("country_id", row.get("country", "")) or "")
        raw = row.get("price")
        if not c_id or raw in (None, ""):
            continue
        try:
            cost_cents = int(Decimal(str(raw)) * 100)
        except (InvalidOperation, ValueError, TypeError):
            continue
        if cost_cents <= 0:
            continue
        prices[c_id] = format_cents(compute_sell_cents(cost_cents, mult, fee))
    return prices


async def _build_country_picker_content(srv_id: str, srv_name: str, lang: str,
                                        page: int = 0,
                                        back_cb: str = None):
    """منتقي الدول المرقّم الكامل لخدمة SMS محدَّدة.

    [NAV-CAT v3.0 / المرحلة 3 — 3.3/P-18] كل دول المزود (~151) مرقّمة
    10/صفحة بأعلام (بديل الـ12 الثابتة) — الشراء لدولة خارج الشائعة
    بلا inline إطلاقاً.

    [المرحلة 3 — 3.4/P-24] كل زر دولة يعرض سعر البيع الابتدائي إن
    وفره المزود (get_service_prices) — وإلا يُجلب عند الضغط (سلوك
    sms_pick_ctr القائم).

    [المرحلة 3 — 3.6/P-04] ``back_cb``: وجهة زر الرجوع مرمَّزة من
    المستدعي (صفحة الخدمات/نتائج البحث) — الافتراضي ``sms_browse``
    (شاشة التصفّح الجديدة) بدل sms_main بالتسمية المضلِّلة القديمة.
    """
    try:
        all_countries = await _get_sms_client().get_countries()
    except Exception:
        all_countries = []
    countries = [c for c in (all_countries or []) if isinstance(c, dict)]

    # فرز طبيعي بالاسم — ترقيم مستقر داخل عمر الكاش (نفس عرف SMM).
    from utils.natural_sort import natural_sort_key
    countries.sort(key=lambda c: natural_sort_key(
        str(c.get("name", c.get("ID", c.get("id", ""))))))

    total = len(countries)
    pages = max(1, (total + COUNTRIES_PER_PAGE - 1) // COUNTRIES_PER_PAGE)
    page = max(0, min(int(page or 0), pages - 1))
    prices = await _service_sell_prices(srv_id)

    builder = InlineKeyboardBuilder()
    for idx, c in enumerate(
            countries[page * COUNTRIES_PER_PAGE:
                      (page + 1) * COUNTRIES_PER_PAGE]):
        n = page * COUNTRIES_PER_PAGE + idx + 1  # ترقيم مطلق 1-based
        c_id = str(c.get("ID", c.get("id", "")))
        c_name = str(c.get("name", c_id))
        flag = _flag_from_short(c.get("short_name"))
        label = f"{n}. {flag} {c_name}"
        if c_id in prices:
            label += f" — {prices[c_id]}$"
        builder.row(InlineKeyboardButton(
            text=truncate(label, 60),
            callback_data=f"sms_pick_ctr|{srv_id}|{c_id}"
        ))
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(
            text=get_text("btn_prev", lang),
            callback_data=SmsCountriesCallback(srv=srv_id,
                                               page=page - 1).pack()))
    if page < pages - 1:
        nav.append(InlineKeyboardButton(
            text=get_text("btn_next", lang),
            callback_data=SmsCountriesCallback(srv=srv_id,
                                               page=page + 1).pack()))
    if nav:
        builder.row(*nav)
    builder.row(InlineKeyboardButton(
        text=get_text("sms_search_country_btn", lang),
        switch_inline_query_current_chat=f"smsc:{srv_id}:"
    ))
    # [المرحلة 3 — 3.6/P-04] وجهة صادقة بدل sms_main المضلِّل.
    builder.row(InlineKeyboardButton(
        text=get_text("sms_back_to_search_btn", lang),
        callback_data=str(back_cb)[:64] if back_cb else "sms_browse"))
    # [NAV-CAT v3.0 / P0-0.2 — R3] شاشة اختيار الدولة (عمق ≥3): صف
    # [🏠 الرئيسية] بعد صف الرجوع.
    append_home_row(builder, lang)
    # [V3-N3 FIX 2026-12 / تقرير التدقيق 02 §5-N3] تهريب srv_name قبل
    # HTML — القالب يحوي <b>{srv_name}</b> ويُرسل بـ parse_mode="HTML"
    # (عبر _edit_or_answer). اسم مزود يحوي < أو & يكسر الشاشة أو يحقن
    # وسماً. النظير SMM يهرِّب (service=esc(info.name)) — SMS الآن مثله.
    text = get_text("sms_country_picker_title", lang,
                    srv_name=esc(srv_name), page=page + 1, pages=pages,
                    total=total)
    return text, builder.as_markup()


def build_confirm_keyboard(lang: str, srv_id: str):
    """لوحة شاشة تأكيد الشراء — مشترك بين مساري المنتقي والـinline
    (كانت تُبنى منسوخة في الموضعين)."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("sms_confirm_btn", lang),
        callback_data="sms_confirm_purchase"))
    builder.row(InlineKeyboardButton(
        text=get_text("sms_change_country_btn", lang),
        callback_data=f"sms_back_to_countries|{srv_id}"))
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang), callback_data="sms_main"))
    # [NAV-CAT v3.0 / P0-0.2 — R3] شاشة عمق ≥3: صف [🏠 الرئيسية]
    append_home_row(builder, lang)
    return builder.as_markup()


def _code_display(order, lang: str) -> str:
    """سطر الكود في كرت الطلب — صادق دائماً:

    - لا كود بعد → «لم يصل الكود بعد» (كان يُحشى قالب
      ``sms_waiting_text`` كاملاً بقيم فارغة فيظهر «الرقم: / الخدمة: /
      خلال 0 دقيقة» — [المرحلة 3 — 3.11/P-65]).
    - كود موجود → «مخفي — اضغط [👁 إظهار الكود]» (الزر موجود فعلاً
      الآن — كان الوعد القديم «اضغط زر التحديث» كاذباً والتحديث يرفض
      غير WAITING_SMS — [المرحلة 3 — 3.9/P-64]).
    """
    if order.sms_code:
        return get_text("sms_code_hidden", lang)
    return get_text("sms_code_pending", lang)


def build_active_order_keyboard(lang: str, order, hist_page: int = 0):
    """أزرار بطاقة الطلب حسب الحالة — بنمط build_active_order_keyboard
    في SMM ([NAV-CAT v3.0 / المرحلة 3 — 3.8/3.9/P-15]):

    - WAITING_SMS: [👁 إظهار الرقم] + [تحديث] + [إعادة إرسال] +
      [إلغاء واسترداد] + [رجوع للسجل بنفس الصفحة]
    - COMPLETED بكود: [👁 إظهار الكود] + [طلب رقم جديد] + [رجوع]
    - الحالات النهائية الأخرى: [طلب رقم جديد] + [رجوع]

    الرقم الكامل والكود يُعرضان في callback popup عابر فقط — لا في
    نص الرسالة الدائمة (سياسة PII المعتمدة).
    """
    builder = InlineKeyboardBuilder()
    status = str(order.status)
    back_data = SmsHistoryCallback(page=max(0, int(hist_page or 0))).pack()
    if status == "WAITING_SMS":
        # [المرحلة 3 — 3.8/P-55] إظهار الرقم الكامل فور الشراء.
        if order.phone_number:
            builder.row(InlineKeyboardButton(
                text=get_text("sms_reveal_phone_btn", lang),
                callback_data=SmsOrderCallback(
                    action="phone", order_id=order.id,
                    page=hist_page).pack()))
        builder.row(InlineKeyboardButton(
            text=get_text("sms_refresh_btn", lang),
            callback_data=SmsOrderCallback(
                action="refresh", order_id=order.id,
                page=hist_page).pack()))
        builder.row(InlineKeyboardButton(
            text=get_text("sms_resend_btn", lang),
            callback_data=SmsOrderCallback(
                action="resend", order_id=order.id,
                page=hist_page).pack()))
        builder.row(InlineKeyboardButton(
            text=get_text("sms_cancel_btn", lang),
            callback_data=SmsOrderCallback(
                action="cancel", order_id=order.id,
                page=hist_page).pack()))
    elif status == "COMPLETED" and order.sms_code:
        # [المرحلة 3 — 3.9/P-64] استرجاع الكود بعد الاكتمال.
        builder.row(InlineKeyboardButton(
            text=get_text("sms_reveal_code_btn", lang),
            callback_data=SmsOrderCallback(
                action="code", order_id=order.id,
                page=hist_page).pack()))
    builder.row(InlineKeyboardButton(
        text=get_text("sms_new_order_btn", lang), callback_data="sms_main"))
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang), callback_data=back_data))
    # [NAV-CAT v3.0 / P0-0.2 — R3] صف [🏠 الرئيسية] بعد صف الرجوع
    append_home_row(builder, lang)
    return builder.as_markup()


async def _order_card(order, lang: str) -> str:
    """نص بطاقة الطلب عبر مفتاح ``sms_order_card`` — كل القيم المدمَجة
    في HTML تُمرَّر esc() (كان النص العربي مضمناً حرفياً — [المرحلة 3 —
    3.11/P-65] نقل نصوص الكرت إلى locales)."""
    # [BUG-01 FIX] guard against None expires_at
    if not order.expires_at:
        remaining_total = 20 * 60
    else:
        remaining_total = int((
            order.expires_at.replace(tzinfo=timezone.utc)
            - datetime.now(timezone.utc)).total_seconds())
    mins = max(0, remaining_total // 60)
    secs = max(0, remaining_total % 60)
    return get_text(
        "sms_order_card", lang,
        id=order.id,
        service=esc(order.service_name),
        phone=esc(_mask_phone(order.phone_number)),
        status=esc(str(order.status)),
        code=esc(_code_display(order, lang)),
        time=f"{mins}:{secs:02d}",
    )


async def _show_active_order(message: Message, order_id: int, user_id: int,
                             hist_page: int = 0):
    """عرض بطاقة الطلب النشط بأزرار مشروطة بالحالة.

    [NAV-CAT v3.0 / المرحلة 3 — P-15 بنمط SMM] ``hist_page``: صفحة
    السجل التي فُتحت منها البطاقة — [رجوع] يعود إليها بدل تكرار
    sms_main (افتراضياً 0: بعد شراء مباشر حيث أحدث الطلبات أولاً).
    """
    lang = await fetch_user_language(user_id)
    order = await _get_user_order(order_id, user_id)
    if not order:
        return
    text = await _order_card(order, lang)
    markup = build_active_order_keyboard(lang, order, hist_page=hist_page)
    try:
        await message.edit_text(text, parse_mode="HTML", reply_markup=markup)
    except Exception:
        await message.answer(text, parse_mode="HTML", reply_markup=markup)


# ── [NAV-CAT v3.0 / المرحلة 3 — 3.12] لوحات شاشات الفشل السياقية ────────────
# نقل مباشر من smm_user_keyboards (المرحلة 1 — P-10/P-74) بحقول SMS.

def build_balance_error_keyboard(lang: str):
    """شاشة «رصيد غير كافٍ» — [💳 اشحن الرصيد] (WalletCallback deposit
    القائم) + [🔄 إعادة المحاولة] (sms_confirm_purchase — رحلة الشراء
    مستعادة) + [🏠 الرئيسية]."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("sms_charge_wallet_btn", lang),
        callback_data=WalletCallback(action="deposit").pack()))
    builder.row(InlineKeyboardButton(
        text=get_text("sms_retry_btn", lang),
        callback_data="sms_confirm_purchase"))
    # [NAV-CAT v3.0 / P0-0.2 — R3] صف [🏠 الرئيسية] في كل الأحوال
    append_home_row(builder, lang)
    return builder.as_markup()


def build_retry_keyboard(lang: str, retry_cb: str):
    """شاشة «فشل مزوّد» — [🔄 إعادة المحاولة] بوجهة ``retry_cb`` +
    [🏠 الرئيسية] (نقل حرفي من SMM)."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("sms_retry_btn", lang),
        callback_data=str(retry_cb)[:64]))
    append_home_row(builder, lang)
    return builder.as_markup()


def build_orders_end_keyboard(lang: str):
    """شاشة نهاية مسار الإلغاء — [🔄 طلب رقم جديد] + [⬅️ رجوع للسجل]
    بدل نص ميت بلا أزرار ([المرحلة 3 — 3.7/P-40])."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("sms_new_order_btn", lang),
        callback_data="sms_main"))
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang), callback_data="sms_history"))
    # [NAV-CAT v3.0 / P0-0.2 — R3] صف [🏠 الرئيسية] بعد صف الرجوع
    append_home_row(builder, lang)
    return builder.as_markup()


__all__ = [
    "STATUS_ICONS",
    "COUNTRIES_PER_PAGE",
    "_build_country_picker_content",
    "build_confirm_keyboard",
    "build_active_order_keyboard",
    "build_balance_error_keyboard",
    "build_retry_keyboard",
    "build_orders_end_keyboard",
    "_order_card",
    "_show_active_order",
    "_get_margin",
    "_service_sell_prices",
    "logger",
]
