"""
واجهة مستخدم موديول SMM — بُناء لوحات المفاتيح وبطاقات الطلب.

[PHASE_14] نمط modules/sms/handlers/sms_user_keyboards.py بحقول SMM
(خطة §3.4-بطاقة الطلب النشط):
  - ``build_confirm_keyboard``: بطاقة تأكيد الشراء (تأكيد/تغيير الرابط/تغيير
    الكمية/رجوع).
  - ``build_history_keyboard``: لوحة السجل (رجوع).
  - ``_show_active_order``: بطاقة الطلب النشط بالحالة والأزرار المشروطة
    بالحالة وقدرات الخدمة والأعلام (إلغاء* خلف smm_cancel_enabled — OD-2،
    وتعبئة* للطلبات المكتملة بخدمة تدعم refill).
  - ``order_status_text``: الحالة بمفتاح smm_status_* المقابل بلغة المستخدم.

[HOTFIX-3]: ``build_quantity_presets_keyboard`` — أزرار كميات جاهزة بضغطة
واحدة (min/أوساط/max داخل حدود الخدمة) بدل الكتابة الإلزامية، وزر
«تغيير الكمية» في بطاقة التأكيد (عودة لخطوة الكمية بلا إعادة رحلة).
"""
import logging

from aiogram.types import Message, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder

from services.settings_service import settings_service
from utils.translations import get_text
from utils.security import esc
from utils.callback_factories import (
    SmmOrderCallback, SmmQtyCallback, CancelCallback,
    SmmHistoryCallback, WalletCallback,
)
from utils.keyboards import append_home_row
from utils.i18n import fetch_user_language

from .smm_user_validators import _get_user_order

logger = logging.getLogger(__name__)


# [NAV-CAT v3.0 / P0-0.8 — R2] زر [❌ إلغاء] لأنماط الإدخال: وجهته
# مشفّرة في الزر نفسه — إما بطاقة الخدمة الأصل (``view_cb`` من رحلة
# الكتالوج — إرجاع للمكان نفسه) أو CancelCallback(action="purchase")
# القائم (معالجه في handlers/cancel.py يمسح ويعيد للقائمة).
def input_cancel_button(lang: str, view_cb: str = None) -> InlineKeyboardButton:
    data = str(view_cb) if view_cb else CancelCallback(
        action="purchase").pack()
    return InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data=data[:64],
    )

# أيقونات حالة الطلب في السجل (خطة §3.4-9)
STATUS_ICONS = {
    "PENDING": "🔄",
    "IN_PROGRESS": "⏳",
    "COMPLETED": "✅",
    "PARTIAL": "⚠️",
    "CANCELLED": "❌",
    "FAILED": "💥",
}


def build_confirm_keyboard(lang: str, view_cb: str = None):
    """بطاقة تأكيد الشراء: تأكيد / تغيير الرابط / تغيير الكمية / رجوع.

    [NAV-CAT v3.0 / المرحلة 1 — P-03] ``view_cb``: وجهة بطاقة الخدمة الأصل
    (مُرمّزة في الزر نفسه من رحلة الكتالوج/البحث — عديمة الحالة) — [رجوع]
    يعيد **للبطاقة نفسها** بدل العودة العمياء لـ smm_main. بلا ``view_cb``
    (رحلة inline بلا بطاقة) يبقى السلوك القائم (smm_main) — توافق خلفي تام.
    """
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text=get_text("smm_confirm_btn", lang),
                                     callback_data="smm_confirm_purchase"))
    builder.row(InlineKeyboardButton(text=get_text("smm_change_qty_btn", lang),
                                     callback_data="smm_change_qty"))
    builder.row(InlineKeyboardButton(text=get_text("smm_change_link_btn", lang),
                                     callback_data="smm_change_link"))
    back_data = str(view_cb)[:64] if view_cb else "smm_main"
    builder.row(InlineKeyboardButton(text=get_text("btn_back", lang),
                                     callback_data=back_data))
    # [NAV-CAT v3.0 / P0-0.2 — R3] شاشة عمق ≥3: صف [🏠 الرئيسية] بعد الرجوع
    append_home_row(builder, lang)
    return builder.as_markup()


# كميات جاهزة مقترحة داخل حدود الخدمة (تُقص/تُطبَّق على المدى الفعلي)
_PRESET_QUANTITIES = (100, 500, 1000, 5000, 10000)


def _quantity_presets(srv_min: int, srv_max: int) -> list:
    """كميات جاهزة منظَّمة داخل [min, max]: الحدود + الأوساط — مُصغّاة
    مُسبقاً (banded to the service range) بلا تكرار وبترتيب تصاعدي.

    خدمة 100–100000 → [100, 500, 1000, 5000, 10000, 100000]
    خدمة 50–300    → [50, 100, 300]
    """
    lo = max(1, int(srv_min or 1))
    hi = max(lo, int(srv_max or lo))
    values = {lo}
    for q in _PRESET_QUANTITIES:
        if lo < q < hi:
            values.add(q)
    values.add(hi)
    return sorted(values)


def build_quantity_presets_keyboard(lang: str, srv_min: int, srv_max: int,
                                    view_cb: str = None):
    """أزرار الكميات الجاهزة لخطوة الكمية — صفان في السطر (مع الإلغاء
    بالزر الرجوع أو /cancel). الإدخال النصي الحر يبقى متاحاً بالتوازي.

    [NAV-CAT v3.0 / P0-0.8 — R2] صف [❌ إلغاء] قبل صف الرجوع: وجهته
    ``view_cb`` (بطاقة الخدمة الأصل من رحلة الكتالوج) أو إلغاء الشراء
    العام — عديم الحالة بذاته.

    [NAV-CAT v3.0 / المرحلة 1 — P-03] [رجوع] كذلك يعود لبطاقة الخدمة
    المُرمّزة في ``view_cb`` (بدل smm_main العمياء) — بلا ``view_cb`` يبقى
    السلوك القائم (smm_main).
    """
    builder = InlineKeyboardBuilder()
    presets = _quantity_presets(srv_min, srv_max)
    row = []
    for q in presets:
        row.append(InlineKeyboardButton(
            text=f"{q:,}",
            callback_data=SmmQtyCallback(quantity=q).pack()))
        if len(row) == 3:
            builder.row(*row)
            row = []
    if row:
        builder.row(*row)
    builder.row(input_cancel_button(lang, view_cb))
    back_data = str(view_cb)[:64] if view_cb else "smm_main"
    builder.row(InlineKeyboardButton(text=get_text("btn_back", lang),
                                     callback_data=back_data))
    # [NAV-CAT v3.0 / P0-0.2 — R3] صف [🏠 الرئيسية] بعد صف الرجوع
    append_home_row(builder, lang)
    return builder.as_markup()


def build_history_keyboard(lang: str):
    """لوحة السجل — رجوع للشاشة الرئيسية للميزة."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text=get_text("btn_back", lang),
                                     callback_data="smm_main"))
    # [NAV-CAT v3.0 / P0-0.2 — R3] صف [🏠 الرئيسية] بعد صف الرجوع
    append_home_row(builder, lang)
    return builder.as_markup()


def order_status_text(status: str, lang: str) -> str:
    """الحالة بمفتاح smm_status_* المقابل (PENDING→smm_status_pending...) —
    قيمة مجهولة تُعرض خاماً (esc في المستدعي)."""
    key = "smm_status_" + str(status).lower()
    text = get_text(key, lang)
    return text if text != key else str(status)


def build_active_order_keyboard(lang: str, order, cancel_enabled: bool,
                                hist_page: int = 0):
    """بطاقة الطلب النشط — الأزرار مبنية **من بيانات الطلب نفسه** (خطة
    §3.4-بطاقة الطلب + [NAV-CAT v3.0 / المرحلة 1 — P-15/P-56]):

    - PENDING/IN_PROGRESS: [تحديث] [إلغاء*] [طلب جديد] [رجوع]
    - COMPLETED (بخدمة تدعم refill): [تعبئة*] [طلب جديد] [رجوع]
    - الحالات النهائية الأخرى: [طلب جديد] [رجوع]

    (* إلغاء: مشروط بقدرة الخدمة المجمّدة على الطلب ``service_cancel``
     (عمود 0012) + الحالة الحية + علم ``cancel_enabled`` (smm_cancel_enabled
     من المستدعي — OD-2). كان يُعرض سابقاً بغض النظر عن قدرة الخدمة.
     * تعبئة: مشروطة بقدرة الخدمة المجمّدة ``service_refill`` — كانت
     معطلة كلياً بقيمة يدوية False.)

    [رجوع] يعود **للسجل بنفس الصفحة** (``hist_page`` من زر فتح البطاقة —
    SmmOrderCallback.page) بدل تكرار smm_main؛ [طلب جديد] وحده يذهب
    لـ smm_main (P-15). استدعاءات بلا ``hist_page`` (بعد شراء مباشر
    مثلاً) → الصفحة 0 — أحدث الطلبات.
    """
    builder = InlineKeyboardBuilder()
    status = str(order.status)
    # القدرات من بيانات الطلب (عمودا 0012 — getattr للتوافق مع الكائنات
    # القديمة بلا الحقلين: قدرة مجهولة = False محافظة)
    svc_refill = bool(getattr(order, "service_refill", False))
    svc_cancel = bool(getattr(order, "service_cancel", False))
    cancel_capable = (status in ("PENDING", "IN_PROGRESS")
                      and svc_cancel and cancel_enabled)
    refill_capable = status == "COMPLETED" and svc_refill
    back_data = SmmHistoryCallback(page=max(0, int(hist_page or 0))).pack()
    if status in ("PENDING", "IN_PROGRESS"):
        builder.row(InlineKeyboardButton(
            text=get_text("smm_refresh_btn", lang),
            callback_data=SmmOrderCallback(
                action="refresh", order_id=order.id, page=hist_page).pack()))
        if cancel_capable:
            builder.row(InlineKeyboardButton(
                text=get_text("smm_cancel_btn", lang),
                callback_data=SmmOrderCallback(
                    action="cancel", order_id=order.id, page=hist_page).pack()))
        builder.row(InlineKeyboardButton(
            text=get_text("smm_new_order_btn", lang), callback_data="smm_main"))
        builder.row(InlineKeyboardButton(
            text=get_text("btn_back", lang), callback_data=back_data))
    elif status == "COMPLETED":
        if refill_capable:
            builder.row(InlineKeyboardButton(
                text=get_text("smm_refill_btn", lang),
                callback_data=SmmOrderCallback(
                    action="refill", order_id=order.id, page=hist_page).pack()))
        builder.row(InlineKeyboardButton(
            text=get_text("smm_new_order_btn", lang), callback_data="smm_main"))
        builder.row(InlineKeyboardButton(
            text=get_text("btn_back", lang), callback_data=back_data))
    else:
        builder.row(InlineKeyboardButton(
            text=get_text("smm_new_order_btn", lang), callback_data="smm_main"))
        builder.row(InlineKeyboardButton(
            text=get_text("btn_back", lang), callback_data=back_data))
    return builder.as_markup()


async def _order_card(order, lang: str) -> str:
    """نص بطاقة الطلب (smm_order_card) — كل القيم عبر esc() (روابط تحتوي
    & و < — الخط الأحمر §2.3)."""
    delivered = order.quantity - (order.remains or 0) if order.remains is not None else None
    return get_text(
        "smm_order_card", lang,
        id=order.id,
        service=esc(order.service_name),
        link=esc(order.link),
        qty=order.quantity,
        status=esc(order_status_text(order.status, lang)),
        start=(esc(str(order.start_count)) if order.start_count is not None else "—"),
        delivered=(delivered if delivered is not None else "—"),
        price=f"{order.price_cents / 100:.2f}",
    )


async def _show_active_order(message: Message, order_id: int, user_id: int,
                              hist_page: int = 0):
    """عرض بطاقة الطلب النشط بأزرار مشروطة بالحالة والقدرة.

    [NAV-CAT v3.0 / المرحلة 1 — P-15] ``hist_page``: صفحة السجل التي فُتحت
    منها البطاقة — [رجوع] يعود إليها (افتراضياً 0: بعد شراء مباشر حيث
    أحدث الطلبات في الصفحة الأولى).
    """
    lang = await fetch_user_language(user_id)
    order = await _get_user_order(order_id, user_id)
    if not order:
        return
    # زر الإلغاء: مشروط بقدرة الخدمة المجمّدة على الطلب (عمود 0012) وعلم
    # smm_cancel_enabled (OD-2) — الحارس الفعلي داخل المعالج.
    try:
        cancel_enabled = str(await settings_service.get_setting(
            "smm_cancel_enabled", "false") or "false").lower() == "true"
    except Exception:
        cancel_enabled = False
    text = await _order_card(order, lang)
    markup = build_active_order_keyboard(lang, order, cancel_enabled,
                                          hist_page=hist_page)
    try:
        await message.edit_text(text, parse_mode="HTML", reply_markup=markup)
    except Exception:
        await message.answer(text, parse_mode="HTML", reply_markup=markup)


# ── [NAV-CAT v3.0 / المرحلة 1] لوحات شاشات الفشل السياقية ────────────────────

def build_balance_error_keyboard(lang: str, view_cb: str = None):
    """شاشة «رصيد غير كافٍ» (P-10) — [💳 اشحن المحفظة] (WalletCallback
    deposit القائم) + [رجوع للخدمة] بوجهة بطاقة الخدمة المُرمّزة في الزر
    (``view_cb`` من رحلة الكتالوج/البحث). بلا ``view_cb`` (رحلة inline بلا
    بطاقة) → [🏠 الرئيسية] بدل الرجوع للخدمة."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("smm_charge_wallet_btn", lang),
        callback_data=WalletCallback(action="deposit").pack()))
    if view_cb:
        builder.row(InlineKeyboardButton(
            text=get_text("smm_back_to_service_btn", lang),
            callback_data=str(view_cb)[:64]))
    # [NAV-CAT v3.0 / P0-0.2 — R3] صف [🏠 الرئيسية] في كل الأحوال
    append_home_row(builder, lang)
    return builder.as_markup()


def build_retry_keyboard(lang: str, retry_cb: str):
    """شاشة «فشل مزوّد» (P-10/P-39) — [🔄 إعادة المحاولة] بوجهة
    ``retry_cb`` (إعادة تنفيذ نفس المسار — كولباك معاد دخولاً) +
    [🏠 الرئيسية]."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("smm_retry_btn", lang),
        callback_data=str(retry_cb)[:64]))
    append_home_row(builder, lang)
    return builder.as_markup()


def build_orders_end_keyboard(lang: str):
    """شاشة نهاية مسار الإلغاء (P-74) — [📦 طلباتي] + [🏠 الرئيسية]
    بدل نص ميت بلا أزرار."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("smm_my_orders_btn", lang),
        callback_data="smm_history"))
    append_home_row(builder, lang)
    return builder.as_markup()


__all__ = [
    "STATUS_ICONS",
    "build_confirm_keyboard",
    "build_quantity_presets_keyboard",
    "build_history_keyboard",
    "input_cancel_button",
    "order_status_text",
    "build_active_order_keyboard",
    "build_balance_error_keyboard",
    "build_retry_keyboard",
    "build_orders_end_keyboard",
    "_order_card",
    "_show_active_order",
    "logger",
]
