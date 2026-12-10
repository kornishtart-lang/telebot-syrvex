import logging
from html import escape
from aiogram import Router, F, Bot
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

from services.order_service import order_service
from database.models import User
from database.constants import OrderStatus
from services.permission_service import permission_service
from services.notification_service import notification_service
from utils.translations import get_text, get_user_language
from utils.callback_factories import AdminMenuCallback, ProviderCallback
from utils.keyboards import append_nav_footer
from .admin_states import AdminOrderSearchState

router = Router()
logger = logging.getLogger(__name__)

class AdminOrderStates(StatesGroup):
    waiting_for_delivery_data = State()

#: [NAV-CAT v3.0 / المرحلة 5 — 5.5/5.14/5.15] رموز سياق الرجوع المدمجة في
#: أزرار التأكيد المالي — القائمة التي فُتح منها الطلب تُعاد بعد الحسم.
#: الرمز 8 = جذر شاشة الطلبات (مدخل البحث بالرقم).
ORDER_BACK_PREFIXES = (
    "adm_ords_new",          # 0
    "adm_ords_unpaid",       # 1
    "adm_ords_pending",      # 2
    "adm_ords_inprogress",   # 3
    "adm_ords_completed",    # 4
    "adm_ords_cancelled",    # 5
    "adm_ords_failed",       # 6
    "adm_ords_refunded",     # 7
    "adm_ords",              # 8 — من بحث الرقم/الجذر
)


def _back_prefix_code(prefix: str) -> int:
    """رمز مدمج لبادئة قائمة الطلبات (افتراضي: جذر الطلبات)."""
    try:
        return ORDER_BACK_PREFIXES.index(prefix)
    except ValueError:
        return 8


def _prefix_from_code(code: int) -> str:
    if 0 <= int(code) < len(ORDER_BACK_PREFIXES):
        return ORDER_BACK_PREFIXES[int(code)]
    return "adm_ords"


def _parse_action_context(data: str) -> tuple[int, int, int]:
    """تفكيك أزرار أفعال الطلب: adm_ord_<act>_{oid}[_{code}_{page}].

    التوافق الخلفي: الكولباكات القديمة (adm_ord_confirm_pay_{oid} بلا
    سياق — تُلتقط من مسار التأكيد الجديد) تُفك بسياق الجذر (رمز 8،
    صفحة 0). يُمسح أول مقطع رقمي بعد الفعل بوصفه oid ثم المقاطع التي
    تليه بوصفها (code, page).
    """
    parts = data.split("_")
    numbers: list[int] = []
    for part in parts[3:]:
        if part.isdigit():
            numbers.append(int(part))
        elif numbers:
            break  # انتهت المقاطع الرقمية المتتالية
    if not numbers:
        return 0, 8, 0
    order_id = numbers[0]
    code = numbers[1] if len(numbers) > 1 else 8
    page = numbers[2] if len(numbers) > 2 else 0
    return order_id, code, page


@router.callback_query(F.data == "adm_ords")
async def admin_orders_main(callback: CallbackQuery, user: User,
                            state: FSMContext = None):
    try:
        if not permission_service.has_permission(user.role, "manage_orders"):
            return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)

        # [NAV-CAT v3.0 / المرحلة 5 — 5.12] الوجهة تمسح حالة الأدمن: أي
        # إدخال معلّق (بحث برقم/بيانات تسليم) لا يبتلع رسائل الأدمن بعد
        # العودة للجذر.
        if state is not None:
            from utils.state_hygiene import admin_cancel_clear
            await admin_cancel_clear(state)

        lang = get_user_language(user)
        builder = InlineKeyboardBuilder()
        # [NAV-CAT v3.0 / المرحلة 5 — 5.2/P-28] بحث الطلب برقمه — نقرتان
        # لشاشة التفاصيل من أي مكان.
        builder.row(InlineKeyboardButton(
            text=get_text("adm_osearch_btn", lang),
            callback_data="adm_osearch"))
        # [UX] الأهم أولاً + صفّان لكل زر بدل 8 صفوف متتالية — نفس الوظائف
        # كلها (لم يُحذف أي زر)، لكن اللوحة أصبحت مضغوطة وقابلة للمسح بالنظر.
        builder.row(
            InlineKeyboardButton(text=get_text("adm_orders_pending_btn", lang), callback_data="adm_ords_pending_0"),
            InlineKeyboardButton(text=get_text("adm_orders_unpaid_btn", lang), callback_data="adm_ords_unpaid_0"),
        )
        builder.row(
            InlineKeyboardButton(text=get_text("adm_orders_new_btn", lang), callback_data="adm_ords_new_0"),
            InlineKeyboardButton(text=get_text("adm_orders_inprogress_btn", lang), callback_data="adm_ords_inprogress_0"),
        )
        builder.row(
            InlineKeyboardButton(text=get_text("adm_orders_completed_btn", lang), callback_data="adm_ords_completed_0"),
            InlineKeyboardButton(text=get_text("adm_orders_cancelled_btn", lang), callback_data="adm_ords_cancelled_0"),
        )
        builder.row(
            InlineKeyboardButton(text=get_text("adm_orders_failed_btn", lang), callback_data="adm_ords_failed_0"),
            InlineKeyboardButton(text=get_text("adm_orders_refunded_btn", lang), callback_data="adm_ords_refunded_0"),
        )
        builder.row(InlineKeyboardButton(text=get_text("adm_orders_cleanup_btn", lang), callback_data="adm_cleanup_stuck_orders"))
        builder.row(InlineKeyboardButton(text=get_text("btn_back", lang), callback_data=AdminMenuCallback(action="main").pack()))

        await callback.message.edit_text(
            get_text("adm_orders_title", lang),
            reply_markup=builder.as_markup(),
            parse_mode="HTML"
        )
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in admin_orders_main: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


# ─── [NAV-CAT v3.0 / المرحلة 5 — 5.2/P-28] بحث الطلبات برقمها ──────────────

@router.callback_query(F.data == "adm_osearch")
async def admin_order_search_start(callback: CallbackQuery, state: FSMContext,
                                   user: User):
    """زر [🔍 بحث برقم الطلب] — خطوة إدخال واحدة ثم شاشة التفاصيل القائمة."""
    if not permission_service.has_permission(user.role, "manage_orders"):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)),
            show_alert=True)
    lang = get_user_language(user)
    await state.set_state(AdminOrderSearchState.waiting_for_order_id)
    builder = InlineKeyboardBuilder()
    append_nav_footer(builder, lang, include_cancel=True,
                      cancel_action="admin_action")
    await callback.message.answer(
        get_text("adm_osearch_prompt", lang),
        reply_markup=builder.as_markup(), parse_mode="HTML")
    await callback.answer()


@router.message(AdminOrderSearchState.waiting_for_order_id)
async def admin_order_search_run(message: Message, state: FSMContext,
                                 user: User):
    """رقم الطلب ← شاشة التفاصيل القائمة (نقرتان: زر البحث + الرقم)."""
    if not permission_service.has_permission(user.role, "manage_orders"):
        await state.clear()
        return await message.answer(
            get_text("err_no_permission", get_user_language(user)))
    lang = get_user_language(user)
    raw = (message.text or "").strip()
    if not raw.isdigit():
        return await message.answer(get_text("adm_osearch_invalid", lang))
    order_id = int(raw)
    order = await order_service.get_order_by_id(order_id)
    if not order:
        await state.clear()
        return await message.answer(
            get_text("adm_order_not_found", lang), parse_mode="HTML")
    await state.clear()
    await _render_order_detail(message, user, order_id,
                               _back_prefix_code("adm_ords"), 0,
                               new_message=True)


# ─── عرض الطلبات بالحالة - v4.7 ───────────────────────────────────────────────

@router.callback_query(F.data.startswith("adm_ords_new_"))
async def admin_orders_new(callback: CallbackQuery, user: User):
    """معالج طلبات OrderStatus.NEW المفقود"""
    await _show_orders_by_status(callback, user, OrderStatus.NEW, "adm_ords_new")

@router.callback_query(F.data.startswith("adm_ords_unpaid_"))
async def admin_orders_unpaid(callback: CallbackQuery, user: User):
    await _show_orders_by_status(callback, user, OrderStatus.PENDING, "adm_ords_unpaid")

@router.callback_query(F.data.startswith("adm_ords_pending_"))
async def admin_orders_pending(callback: CallbackQuery, user: User):
    await _show_orders_by_status(callback, user, OrderStatus.PAID, "adm_ords_pending")

@router.callback_query(F.data.startswith("adm_ords_inprogress_"))
async def admin_orders_inprogress(callback: CallbackQuery, user: User):
    await _show_orders_by_status(callback, user, OrderStatus.IN_PROGRESS, "adm_ords_inprogress")

@router.callback_query(F.data.startswith("adm_ords_completed_"))
async def admin_orders_completed(callback: CallbackQuery, user: User):
    await _show_orders_by_status(callback, user, OrderStatus.COMPLETED, "adm_ords_completed")

@router.callback_query(F.data.startswith("adm_ords_cancelled_"))
async def admin_orders_cancelled(callback: CallbackQuery, user: User):
    await _show_orders_by_status(callback, user, OrderStatus.CANCELLED, "adm_ords_cancelled")

# [BUG-H02 FIX] إضافة معالجات للحالات المفقودة
@router.callback_query(F.data.startswith("adm_ords_failed_"))
async def admin_orders_failed(callback: CallbackQuery, user: User):
    await _show_orders_by_status(callback, user, OrderStatus.FAILED, "adm_ords_failed")

@router.callback_query(F.data.startswith("adm_ords_refunded_"))
async def admin_orders_refunded(callback: CallbackQuery, user: User):
    await _show_orders_by_status(callback, user, OrderStatus.REFUNDED, "adm_ords_refunded")


async def _show_orders_by_status(callback: CallbackQuery, user: User, status: OrderStatus, prefix: str):
    """عرض قائمة الطلبات حسب الحالة مع نظام الصفحات"""
    try:
        if not permission_service.has_permission(user.role, "manage_orders"):
            return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)

        # تحليل رقم الصفحة بشكل آمن — callback_data المُصنَّع
        # قد يحتوي قيمة سالبة أو ضخمة أو نص غير رقمي. الكود القديم كان يطلق
        # ValueError على int('abc') أو ينتج offset سالب/ضخم يكسر SQL LIMIT.
        try:
            page = max(0, int(callback.data.split("_")[-1]))
        except (ValueError, IndexError):
            page = 0
        await _render_orders_by_status(callback, user, status, prefix, page)
    except Exception as e:
        logger.error(f"خطأ في _show_orders_by_status: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


async def _render_orders_by_status(callback: CallbackQuery, user: User,
                                   status: OrderStatus, prefix: str, page: int):
    """[NAV-CAT v3.0 / المرحلة 5 — 5.17] رسم قائمة الحالة معزولاً عن
    تفكيك الكولباك — يُستدعى من المعالج ومن إعادة الرسم بعد الأفعال."""
    lang = get_user_language(user)
    orders, total = await order_service.get_orders_by_status_paginated(status, limit=8, offset=page*8)

    status_labels = {
        OrderStatus.NEW: get_text("adm_orders_new_btn", lang),
        OrderStatus.PENDING: get_text("adm_orders_unpaid_btn", lang),
        OrderStatus.PAID: get_text("adm_orders_pending_btn", lang),
        OrderStatus.IN_PROGRESS: get_text("adm_orders_inprogress_btn", lang),
        OrderStatus.COMPLETED: get_text("adm_orders_completed_btn", lang),
        OrderStatus.CANCELLED: get_text("adm_orders_cancelled_btn", lang),
        OrderStatus.FAILED: get_text("adm_orders_failed_btn", lang),
        OrderStatus.REFUNDED: get_text("adm_orders_refunded_btn", lang),
    }
    title = status_labels.get(status, get_text("adm_orders_title", lang))
    text = get_text("adm_orders_page_title", lang, title=title, page=page + 1, total=total)

    builder = InlineKeyboardBuilder()
    if not orders:
        text += get_text("adm_orders_no_items", lang)
    else:
        for o in orders:
            user_name = escape(o.user.first_name) if o.user else get_text("adm_orders_unknown_user", lang)
            prod_name = escape(o.product.name[:15]) if o.product else get_text("adm_orders_deleted_product", lang)
            text += f"• #{o.id} | {user_name} | {prod_name} | {o.price_usd/100:.2f}$\n"
            builder.row(InlineKeyboardButton(
                text=get_text("adm_orders_view_btn", lang, id=o.id),
                callback_data=f"adm_ord_detail_{o.id}_{prefix}_{page}"
            ))

    # أزرار التنقل بين الصفحات
    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton(text=get_text("btn_prev", lang), callback_data=f"{prefix}_{page - 1}"))
    if (page + 1) * 8 < total:
        nav_row.append(InlineKeyboardButton(text=get_text("btn_next", lang), callback_data=f"{prefix}_{page + 1}"))
    if nav_row:
        builder.row(*nav_row)

    builder.row(InlineKeyboardButton(text=get_text("adm_back_btn", lang), callback_data="adm_ords"))
    await callback.message.edit_text(text, reply_markup=builder.as_markup(), parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data.startswith("adm_ord_detail_"))
async def admin_order_detail(callback: CallbackQuery, state: FSMContext, user: User):
    """عرض تفاصيل طلب محدد مع أزرار الموافقة والرفض"""
    try:
        if not permission_service.has_permission(user.role, "manage_orders"):
            return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)

        parts = callback.data.split("_")
        # Format: adm_ord_detail_{order_id}_{prefix}_{page}
        order_id = int(parts[3])
        back_prefix = "_".join(parts[4:-1])
        back_page = parts[-1]

        if state is not None:
            await state.clear()
        await _render_order_detail(
            callback, user, order_id,
            _back_prefix_code(back_prefix),
            max(0, int(back_page)) if back_page.isdigit() else 0)
    except Exception as e:
        logger.error(f"خطأ في admin_order_detail: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


async def _render_order_detail(src, user: User, order_id: int, back_code: int,
                               back_page: int, new_message: bool = False):
    """رسم شاشة تفاصيل الطلب — تُستدعى من الكولباك ومن بحث الرقم.

    [NAV-CAT v3.0 / المرحلة 5 — 5.5/5.14/5.15/5.18]:
      - كل فعل مالي عكسي (رفض PAID / إلغاء NEW) خلف شاشة تأكيد، وزره في
        صف مستقل لا يجاور زر الموافقة.
      - أزرار حسم IN_PROGRESS تحمل مزود الطلب الفعلي (كان الافتراضي aluu
        دائماً — callback_factories.py:90) وتقود لتأكيد لوحة المزود.
    """
    order = await order_service.get_order_by_id(order_id)
    if not order:
        if new_message:
            return await src.answer(
                get_text("adm_order_not_found", get_user_language(user)),
                parse_mode="HTML")
        return await src.answer(
            get_text("adm_order_not_found", get_user_language(user)),
            show_alert=True)

    lang = get_user_language(user)
    user_name = escape(order.user.first_name) if order.user else get_text("adm_orders_unknown_user", lang)
    prod_name = escape(order.product.name) if order.product else get_text("adm_orders_deleted_product", lang)
    player_id_text = get_text("adm_order_player_id", lang, player_id=escape(order.player_id)) if order.player_id else ""
    order_date = order.created_at.strftime('%Y-%m-%d %H:%M') if order.created_at else get_text("adm_unknown", lang)
    text = get_text("adm_order_details", lang, id=order.id, user=user_name, user_id=order.user_id, product=prod_name, price=order.price_usd/100, status=order.status.value if hasattr(order.status, 'value') else order.status, date=order_date, player_id=player_id_text)

    # [PHASE_10.P3 / F5-ب — F-17] أسطر رحلة المزود الغائبة من شاشة
    # التفاصيل — الحسم الواعي كان يستلزم فتح لوحة المزودين لرؤيتها.
    if order.server_id:
        text += get_text("adm_order_server", lang,
                         server=escape(str(order.server_id)))
    if order.charname:
        text += get_text("adm_order_charname", lang,
                         charname=escape(str(order.charname)))
    if order.verified_nickname:
        text += get_text("adm_order_nickname", lang,
                         nickname=escape(str(order.verified_nickname)))
    if order.provider_order_id or order.partner_order_id:
        text += get_text(
            "adm_order_provider_refs", lang,
            provider_ref=escape(str(order.provider_order_id or "—")),
            partner_ref=escape(str(order.partner_order_id or "—")))

    builder = InlineKeyboardBuilder()
    if order.status == OrderStatus.PAID:
        # [5.5/P-31/P-45] الموافقة والرفض في صفين مستقلين — والرفض خلف
        # شاشة تأكيد تعرض الطلب والمبلغ والمستخدم.
        builder.row(
            InlineKeyboardButton(
                text=get_text("adm_order_accept_deliver_btn", lang),
                callback_data=f"adm_ord_approve_{order_id}"))
        builder.row(
            InlineKeyboardButton(
                text=get_text("adm_order_reject_refund_btn", lang),
                callback_data=f"adm_ord_rejask_{order_id}_{back_code}_{back_page}"))
    elif order.status == OrderStatus.NEW:
        # [5.14/P-70] تأكيد الدفع وإلغاء الطلب: صفان مستقلان + تأكيد لكل.
        builder.row(
            InlineKeyboardButton(
                text=get_text("adm_order_confirm_payment_btn", lang),
                callback_data=f"adm_ord_payask_{order_id}_{back_code}_{back_page}"))
        builder.row(
            InlineKeyboardButton(
                text=get_text("adm_order_cancel_btn", lang),
                callback_data=f"adm_ord_cnlask_{order_id}_{back_code}_{back_page}"))
    elif (order.status == OrderStatus.IN_PROGRESS
            and order.provider_code):
        # [PHASE_10.P3 / F5-ب — F-17] طلب مزود قيد التنفيذ كان يُفتح بلا
        # أي زر حسم (الأزرار في لوحة المزودين فقط — 5 نقرات عمقاً).
        # إعادة استخدام معالجات اللوحة نفسها حرفياً: نفس الـ callback_data
        # → نفس الدوال → العقد الموحد finalize_provider_order يحكم — لا
        # مسار مالي جديد إطلاقاً (نص V1).
        # [5.18/P-77] مزود الطلب الفعلي لا الافتراضي aluu + [5.15] فصل
        # الاسترجاع عن الإكمال في صفين (الاسترجاع خلف تأكيد اللوحة).
        provider_pid = order.provider_code or "aluu"
        builder.row(
            InlineKeyboardButton(
                text=get_text("adm_prov_pending_complete_btn", lang,
                              order_id=order.id),
                callback_data=ProviderCallback(
                    action="aluu_pending_complete", order_id=order.id,
                    provider_id=provider_pid).pack()))
        builder.row(
            InlineKeyboardButton(
                text=get_text("adm_prov_pending_refund_btn", lang,
                              order_id=order.id),
                callback_data=ProviderCallback(
                    action="aluu_pending_refund", order_id=order.id,
                    provider_id=provider_pid).pack()))
        # توجيه بسيط: فتح شاشة الطلبات المعلقة مباشرة (F5-ب).
        builder.row(InlineKeyboardButton(
            text=get_text("adm_order_provider_panel_btn", lang),
            callback_data=ProviderCallback(
                action="aluu_pending", provider_id=provider_pid).pack()))
    back_prefix = _prefix_from_code(back_code)
    # [V3-N7 FIX 2026-12 / تقرير التدقيق 02 §5-N7] زر [رجوع] من مسار بحث
    # الطلب (back_code=8) كان يُبنى «adm_ords_{page}» — ولا يوجد معالج لهذا
    # النمط (الموجود: «adm_ords» التام و«adm_ords_{status}_» إلخ) فكان
    # الزر ميتاً (toast «انتهت صلاحية العملية»). عند الرمز 8 الوجهة هي
    # الجذر التام «adm_ords» بلا لاحقة صفحة؛ بقية البادئات تبقى مرقّمة
    # (لها معالجات adm_ords_{status}_{page}).
    back_destination = ("adm_ords" if back_prefix == "adm_ords"
                        else f"{back_prefix}_{back_page}")
    builder.row(InlineKeyboardButton(
        text=get_text("adm_back_btn", lang),
        callback_data=back_destination))
    if new_message:
        await src.answer(text, reply_markup=builder.as_markup(),
                         parse_mode="HTML")
    else:
        await src.message.edit_text(
            text, reply_markup=builder.as_markup(), parse_mode="HTML")
        await src.answer()


# ═════════════════════════════════════════════════════════════════════════════
# [NAV-CAT v3.0 / المرحلة 5 — 5.5/5.14] شاشات التأكيد المالي
# (نمط admin_products_fsm.py:332-356: رقم الطلب + المبلغ + المستخدم،
#  وزر التنفيذ في صف وزر الإلغاء في صف مستقل).
# ═════════════════════════════════════════════════════════════════════════════

def _order_confirm_keyboard(lang: str, confirm_cb: str, confirm_text_key: str,
                            order_id: int, back_code: int, back_page: int):
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text(confirm_text_key, lang),
        callback_data=confirm_cb))
    builder.row(InlineKeyboardButton(
        text=get_text("adm_cancel_btn", lang),
        callback_data=(f"adm_ord_detail_{order_id}_"
                       f"{_prefix_from_code(back_code)}_{back_page}")))
    return builder.as_markup()


async def _render_order_confirm_screen(callback: CallbackQuery, user: User,
                                       order_id: int, back_code: int,
                                       back_page: int, text_key: str,
                                       confirm_action: str,
                                       confirm_btn_key: str,
                                       expect_status: OrderStatus):
    """شاشة تأكيد موحدة لأفعال الطلب المالية — تعرض الطلب والمبلغ والمستخدم."""
    if not permission_service.has_permission(user.role, "manage_orders"):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)),
            show_alert=True)
    lang = get_user_language(user)
    order = await order_service.get_order_by_id(order_id)
    if not order:
        return await callback.answer(
            get_text("adm_order_not_found", lang), show_alert=True)
    if order.status != expect_status:
        # تغيّرت حالة الطلب بعد بناء الزر — إعادة رسم الشاشة القائمة.
        await _render_order_detail(callback, user, order_id, back_code,
                                   back_page)
        return
    user_name = (escape(order.user.first_name) if order.user
                 else get_text("adm_orders_unknown_user", lang))
    text = get_text(
        text_key, lang, id=order.id, user=user_name,
        user_id=order.user_id, amount=order.price_usd / 100)
    confirm_cb = (f"adm_ord_{confirm_action}_{order_id}_"
                  f"{back_code}_{back_page}")
    await callback.message.edit_text(
        text,
        reply_markup=_order_confirm_keyboard(
            lang, confirm_cb, confirm_btn_key, order_id, back_code,
            back_page),
        parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data.startswith("adm_ord_rejask_"))
@router.callback_query(F.data.startswith("adm_ord_reject_"))
async def admin_order_reject_confirm_screen(callback: CallbackQuery,
                                            user: User):
    """[5.5/P-31] رفض PAID — شاشة تأكيد قبل الاسترجاع (الكولباك القديم
    adm_ord_reject_{oid} يقود للتأكيد نفسه: لا تنفيذ بلا تأكيد من أي سطح)."""
    order_id, back_code, back_page = _parse_action_context(callback.data)
    if not order_id:
        return await callback.answer(
            get_text("err_internal_error", get_user_language(user)))
    await _render_order_confirm_screen(
        callback, user, order_id, back_code, back_page,
        "adm_ord_rejectconfirm_text", "rejconf",
        "adm_ord_rejectconfirm_btn", OrderStatus.PAID)


@router.callback_query(F.data.startswith("adm_ord_payask_"))
@router.callback_query(F.data.startswith("adm_ord_confirm_pay_"))
async def admin_order_pay_confirm_screen(callback: CallbackQuery, user: User):
    """[5.14/P-70] تأكيد دفع NEW — شاشة تأكيد قبل التنفيذ."""
    order_id, back_code, back_page = _parse_action_context(callback.data)
    if not order_id:
        return await callback.answer(
            get_text("err_internal_error", get_user_language(user)))
    await _render_order_confirm_screen(
        callback, user, order_id, back_code, back_page,
        "adm_ord_payconfirm_text", "payconf",
        "adm_ord_payconfirm_btn", OrderStatus.NEW)


@router.callback_query(F.data.startswith("adm_ord_cnlask_"))
@router.callback_query(F.data.startswith("adm_ord_cancel_"))
async def admin_order_cancel_confirm_screen(callback: CallbackQuery,
                                            user: User):
    """[5.14/P-70] إلغاء NEW — شاشة تأكيد قبل الإلغاء والاسترجاع."""
    order_id, back_code, back_page = _parse_action_context(callback.data)
    if not order_id:
        return await callback.answer(
            get_text("err_internal_error", get_user_language(user)))
    await _render_order_confirm_screen(
        callback, user, order_id, back_code, back_page,
        "adm_ord_cancelconfirm_text", "cnlconf",
        "adm_ord_cancelconfirm_btn", OrderStatus.NEW)


# معالجات أزرار طلبات NEW — التنفيذ بعد التأكيد
@router.callback_query(F.data.startswith("adm_ord_payconf_"))
async def admin_order_confirm_payment(callback: CallbackQuery, user: User):
    """تأكيد الدفع لطلب NEW وتحويله إلى PAID — بعد شاشة التأكيد (5.14)."""
    try:
        if not permission_service.has_permission(user.role, "manage_orders"):
            return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
        order_id, back_code, back_page = _parse_action_context(callback.data)

        # منع الأدمن من تأكيد دفع طلبه الخاص — يفتح باب
        # الاحتيال (أدمن يضع طلب NEW ثم يؤكد دفعه بدون تحويل أموال فعلي). يستثنى
        # منه SUPER_ADMIN فقط (يملك صلاحية تجاوز هذا القيد لمعالجة الحالات اليدوية).
        order = await order_service.get_order_by_id(order_id)
        if order and order.user_id == user.telegram_id and not permission_service.is_super_admin(user.role):
            logger.warning(
                f"[MOD-014] admin {user.telegram_id} حاول تأكيد دفع طلبه الخاص #{order_id} — مرفوض"
            )
            return await callback.answer(
                get_text("adm_order_mark_paid_own_order_blocked", get_user_language(user)),
                show_alert=True
            )

        success, msg = await order_service.mark_order_paid(order_id, user.telegram_id)
        if success:
            lang = get_user_language(user)
            await callback.answer(get_text("adm_order_payment_confirmed", lang), show_alert=True)
            # [PHASE_10.P3 / F2-ج — F-03] آلة إشعارات تغيير الحالة كانت ميتة
            # (صفر مستدعين): الزبون لا يعلم أبداً بأن دفعه أُكد وطلبه صار
            # مدفوعاً بانتظار التسليم. الآن يصل إشعار الحالة بلغة الزبون.
            try:
                paid_order = await order_service.get_order_by_id(order_id)
                if paid_order:
                    from config.settings import DEFAULT_LANGUAGE
                    target_lang = (get_user_language(paid_order.user)
                                   if paid_order.user else DEFAULT_LANGUAGE)
                    await notification_service.notify_order_status_change(
                        bot=callback.bot, user_id=paid_order.user_id,
                        order_id=order_id, status="PAID",
                        user_lang=target_lang)
            except Exception as notify_err:
                logger.error(
                    f"[F2] فشل إشعار زبون تأكيد الدفع للطلب {order_id}: {notify_err}")
            # [NAV-CAT v3.0 / المرحلة 5 — 5.17/P-73] إعادة رسم القائمة
            # الأصلية (كانت رسالة نصية بلا أزرار — الأدمن يعيد فتح الشاشة
            # يدوياً بعد كل حسم).
            try:
                await _render_orders_by_status(
                    callback, user, OrderStatus.NEW,
                    _prefix_from_code(back_code), back_page)
            except Exception as redraw_err:
                logger.error(f"[5.17] فشل إعادة رسم قائمة NEW: {redraw_err}")
        else:
            # [5.20/P-75] رسالة الخدمة الخام عبر مفتاح ترجمة لا لصق خام.
            await callback.answer(
                get_text("adm_op_failed_reason", get_user_language(user),
                         reason=msg),
                show_alert=True)
    except Exception as e:
        logger.error(f"خطأ في admin_order_confirm_payment: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


@router.callback_query(F.data.startswith("adm_ord_cnlconf_"))
async def admin_order_cancel(callback: CallbackQuery, user: User):
    """إلغاء طلب NEW — بعد شاشة التأكيد (5.14)"""
    try:
        if not permission_service.has_permission(user.role, "manage_orders"):
            return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
        order_id, back_code, back_page = _parse_action_context(callback.data)
        # [PHASE_10.P3 / F2-ج — إضافة V2 رقم 4] سبب الإلغاء يُخزَّن بلغة
        # الزبون المستهدف لا بلغة الأدمن (كان get_user_language(user) بلغة
        # الأدمن — الزبون EN يقرأ سبباً عربياً في سجل طلبه).
        target_order = await order_service.get_order_by_id(order_id)
        from config.settings import DEFAULT_LANGUAGE
        target_lang = (get_user_language(target_order.user)
                       if target_order and target_order.user else DEFAULT_LANGUAGE)
        success, msg, *_ = await order_service.cancel_order(
            order_id,
            reason=get_text("adm_order_admin_cancel_reason", target_lang),
            admin_id=user.telegram_id
        )
        if success:
            lang = get_user_language(user)
            await callback.answer(get_text("adm_order_cancelled", lang), show_alert=True)
            # [PHASE_10.P3 / F2-ج — F-03] إشعار حالة للزبون عند الإلغاء:
            # الإلغاء كان صامتاً كلياً تجاه الزبون.
            if target_order:
                try:
                    await notification_service.notify_order_status_change(
                        bot=callback.bot, user_id=target_order.user_id,
                        order_id=order_id, status="CANCELED",
                        details=get_text("adm_order_admin_cancel_reason", target_lang),
                        user_lang=target_lang)
                except Exception as notify_err:
                    logger.error(
                        f"[F2] فشل إشعار زبون إلغاء الطلب {order_id}: {notify_err}")
            # [NAV-CAT v3.0 / المرحلة 5 — 5.17/P-73] إعادة رسم القائمة الأصلية.
            try:
                await _render_orders_by_status(
                    callback, user, OrderStatus.NEW,
                    _prefix_from_code(back_code), back_page)
            except Exception as redraw_err:
                logger.error(f"[5.17] فشل إعادة رسم قائمة NEW: {redraw_err}")
        else:
            await callback.answer(
                get_text("adm_op_failed_reason", get_user_language(user),
                         reason=msg),
                show_alert=True)
    except Exception as e:
        logger.error(f"خطأ في admin_order_cancel: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


@router.callback_query(F.data.startswith("adm_ord_approve_"))
async def admin_order_approve_start(callback: CallbackQuery, state: FSMContext, user: User):
    """بدء عملية الموافقة على طلب - طلب بيانات التسليم"""
    try:
        if not permission_service.has_permission(user.role, "manage_orders"):
            return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)

        order_id = int(callback.data.split("_")[-1])
        await state.update_data(order_id=order_id)
        await state.set_state(AdminOrderStates.waiting_for_delivery_data)
        # [NAV-CAT v3.0 / المرحلة 5 — 5.6/P-32] إلغاء inline لمطالبة FSM
        # الإدارية عبر التذييل الموحد (get_nav_footer).
        builder = InlineKeyboardBuilder()
        append_nav_footer(builder, get_user_language(user), include_cancel=True,
                          cancel_action="admin_action")
        await callback.message.answer(
            get_text("adm_order_delivery_prompt", get_user_language(user), id=order_id),
            reply_markup=builder.as_markup(),
            parse_mode="HTML"
        )
        await callback.answer()
    except Exception as e:
        logger.error(f"خطأ في admin_order_approve_start: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


@router.message(AdminOrderStates.waiting_for_delivery_data)
async def admin_order_approve_finish(message: Message, state: FSMContext, user: User, bot: Bot):
    """إتمام الموافقة على الطلب وإرسال بيانات التسليم للمستخدم"""
    try:
        # فحص الصلاحيات في FSM message handler
        if not permission_service.has_permission(user.role, "manage_orders"):
            await message.answer(get_text("err_no_permission", get_user_language(user)))
            await state.clear()
            return
        data = await state.get_data()
        order_id = data.get("order_id")
        delivery_data = message.text.strip()

        # حد أقصى لطول delivery_data — 4000 حرف. لصق 50KB
        # كان يُفشل notify_user (Telegram limit) ويُسقط الـ handler. الـ reject هنا
        # لا يمسح FSM state ليتمكن الأدمن من التعديل بـ /cancel أو الإعادة.
        MAX_DELIVERY_DATA_LEN = 4000
        if len(delivery_data) > MAX_DELIVERY_DATA_LEN:
            await message.answer(
                get_text(
                    "adm_order_delivery_too_long",
                    get_user_language(user),
                    max=MAX_DELIVERY_DATA_LEN,
                    current=len(delivery_data)
                )
            )
            return

        success = await order_service.approve_order(order_id, delivery_data, user.telegram_id)
        if not success:
            await message.answer(get_text("adm_order_approve_failed", get_user_language(user)))
            await state.clear()
            return

        # [PHASE_10.P3 / F2-ج — F-03] الموافقة كانت ترسل بيانات التسليم فقط
        # بلا أي إشعار حالة: الآن إشعار الحالة الموحّد يحمل بيانات التسليم
        # الحالية كتفاصيل (نص V1) — آلة الحالة محيوة في كل مسارات الحسم.
        # جلب بيانات الطلب لإشعار المستخدم
        order = await order_service.get_order_by_id(order_id)
        if order:
            from config.settings import DEFAULT_LANGUAGE
            target_lang = get_user_language(order.user) if order.user else DEFAULT_LANGUAGE  #
            await notification_service.notify_order_status_change(
                bot=bot, user_id=order.user_id, order_id=order_id,
                status="COMPLETED",
                details=escape(delivery_data),
                user_lang=target_lang)

        await message.answer(get_text("adm_order_approved_admin", get_user_language(user), id=order_id))
        await state.clear()
    except Exception as e:
        logger.error(f"خطأ في admin_order_approve_finish: {e}")
        await message.answer(get_text("err_internal_error", get_user_language(user)))
        await state.clear()


@router.callback_query(F.data.startswith("adm_ord_rejconf_"))
async def admin_order_reject(callback: CallbackQuery, user: User, bot: Bot):
    """رفض الطلب وإرجاع الرصيد للمستخدم — بعد شاشة التأكيد (5.5/P-31)."""
    try:
        if not permission_service.has_permission(user.role, "manage_orders"):
            return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)

        order_id, back_code, back_page = _parse_action_context(callback.data)
        success, msg, target_user_id, refund_amount = await order_service.reject_order(order_id, user.telegram_id)

        if success and target_user_id:
            # تمرير لغة المستخدم المُستهدَف إن أمكن
            order = await order_service.get_order_by_id(order_id)
            from config.settings import DEFAULT_LANGUAGE
            target_lang = get_user_language(order.user) if order and order.user else DEFAULT_LANGUAGE  #
            await notification_service.notify_balance_change(
                bot, target_user_id, refund_amount,
                reason=get_text("adm_order_refund_reason", target_lang, id=order_id)
            )
            # [PHASE_10.P3 / F2-ج — F-03] إشعار حالة REFUNDED للزبون عند
            # الرفض: كان الرفض يصل كتغيير رصيد فقط بلا أي إشعار حالة.
            try:
                await notification_service.notify_order_status_change(
                    bot=bot, user_id=target_user_id, order_id=order_id,
                    status="REFUNDED",
                    details=get_text("adm_order_refund_reason", target_lang, id=order_id),
                    user_lang=target_lang)
            except Exception as notify_err:
                logger.error(
                    f"[F2] فشل إشعار زبون رفض الطلب {order_id}: {notify_err}")
            # [P3-V2 / F8] عرض مالي Decimal (الخط الأحمر 5).
            from decimal import Decimal as _Decimal
            await callback.answer(get_text("adm_order_rejected_refunded", get_user_language(user), amount=_Decimal(refund_amount) / _Decimal(100)), show_alert=True)
            # [NAV-CAT v3.0 / المرحلة 5 — 5.17/P-73] إعادة رسم القائمة الأصلية
            # (كان الرفض لا يعيد رسم شيئاً — الشاشة تبقى على أزرار الطلب المحسوم).
            try:
                await _render_orders_by_status(
                    callback, user, OrderStatus.PAID,
                    _prefix_from_code(back_code), back_page)
            except Exception as redraw_err:
                logger.error(f"[5.17] فشل إعادة رسم قائمة PAID: {redraw_err}")
        else:
            # [5.20/P-75] رسالة الخدمة الخام عبر مفتاح ترجمة.
            await callback.answer(
                get_text("adm_op_failed_reason", get_user_language(user),
                         reason=msg),
                show_alert=True)
    except Exception as e:
        logger.error(f"خطأ في admin_order_reject: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


# معالج إلغاء الطلبات العالقة يدوياً من لوحة الإدارة
@router.callback_query(F.data == "adm_cleanup_stuck_orders")
async def admin_cleanup_stuck_orders(callback: CallbackQuery, user: User):
    """[P3-V2 / AD-6] توجيه للأداة الموحدة — لا تنفيذ فوري هنا (قرار
    تنفيذي موثق).

    كانت هناك أداتان متعارضتان تلغيان جماعياً بلا إشعار أي مستخدم وبلا
    operator_id: هذه (NEW فقط >7 أيام، تنفيذ فوري بلا معاينة) وأداة لوحة
    قاعدة البيانات (PENDING+NEW >30 يوماً، معاينة+تأكيد). الأداة الناجية
    بأمر V2: لوحة قاعدة البيانات (المعاينة+التأكيد + إشعار كل متأثر +
    operator_id بعد AD-6). هذا الزر يعرض عدد الطلبات العالقة (بندل
    الأداة الموحدة) ويوجّه الأدمن إليها — لا يلغي شيئاً بنفسه.
    """
    try:
        if not permission_service.has_permission(user.role, "manage_orders"):
            return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)

        from services.db_admin_service import db_admin_service
        lang = get_user_language(user)
        try:
            count = await db_admin_service.preview_stuck_orders()
        except Exception:
            count = -1

        builder = InlineKeyboardBuilder()
        builder.row(InlineKeyboardButton(
            text=get_text("btn_back", lang),
            callback_data="adm_ords"))
        await callback.message.edit_text(
            get_text("adm_orders_cleanup_redirected", lang,
                     count=max(count, 0), days=30),
            reply_markup=builder.as_markup(), parse_mode="HTML")
        await callback.answer()
    except Exception as e:
        logger.error(f"خطأ في admin_cleanup_stuck_orders: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))
