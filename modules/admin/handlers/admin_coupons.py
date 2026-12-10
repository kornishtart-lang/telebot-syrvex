from utils.callback_factories import AdminMenuCallback

import logging
import re
from html import escape

from aiogram import Router, types, F
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder

from database.constants import CouponType
from database.models import User
from utils.translations import get_text, get_user_language
from services.permission_service import permission_service
from services.coupon_service import coupon_service

router = Router()
logger = logging.getLogger(__name__)

class CouponStates(StatesGroup):
    waiting_for_code       = State()
    waiting_for_type       = State()
    waiting_for_value      = State()
    waiting_for_max_uses   = State()
    waiting_for_min_amount = State()
    waiting_for_expiry     = State()  # [P3-V2 / AD-7 / AD-09-7] كل كوبون كان خالداً

# [P3-V2 / AD-7 / AD-09-13] الديكوريتور الميت أُزيل: لا مصدر يصدر «adm_coup»
# (المدخل الحي: AdminMenuCallback(action="coupons") في admin.py).
async def admin_coupons_main(callback: types.CallbackQuery, user: User,
                             state: FSMContext = None):

    # [NAV-CAT v3.0 / المرحلة 5 — 5.12-أ/P-66] كل وجهات الإلغاء الست في
    # تدفق الكوبون (AdminMenuCallback(action="coupons")) تمسح حالة الأدمن
    # قبل العرض — كانت الحالة تبقى حية فتُبتلع رسالة الأدمن اللاحقة كمدخل
    # للخطوة القديمة.
    if state is not None:
        await state.clear()

    if not permission_service.has_permission(user.role, "manage_coupons"):
        return await callback.answer(get_text("adm_coupons_manage_denied", get_user_language(user)), show_alert=True)


    from config.settings import DEFAULT_LANGUAGE
    lang = get_user_language(user) or DEFAULT_LANGUAGE  # 
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text="➕ " + get_text("create_coupon", lang), callback_data="adm_coup_add"))
    builder.row(InlineKeyboardButton(text="📋 " + get_text("list_coupons", lang), callback_data="adm_coup_list"))
    builder.row(InlineKeyboardButton(text=get_text("btn_back", lang), callback_data=AdminMenuCallback(action="main").pack()))

    await callback.message.edit_text(
        f"<b>{get_text('coupons_management', lang)}</b>",
        reply_markup=builder.as_markup(),
        parse_mode="HTML"
    )
    await callback.answer()

@router.callback_query(F.data.startswith("adm_coup_list"))
async def admin_coupon_list(callback: types.CallbackQuery, user: User):

    if not permission_service.has_permission(user.role, "manage_coupons"):
        return await callback.answer(get_text("adm_coupons_manage_denied", get_user_language(user)), show_alert=True)


    lang = get_user_language(user) or "ar"
    page = 0
    if "_" in callback.data and callback.data.count("_") >= 3:
        try:
            page = int(callback.data.split("_")[3])
        except (ValueError, IndexError):
            page = 0
        
    limit = 10
    # v2.1/Phase 10.5: `offset` كان ميتًا — get_coupons_paginated(page=..., limit=...)
    # يحسب الـ offset داخليًا من page.
    coupons, total_count = await coupon_service.get_coupons_paginated(page=page, limit=limit)

    if not coupons and page == 0:
        return await callback.answer(get_text("adm_no_coupons", lang), show_alert=True)

    builder = InlineKeyboardBuilder()
    text = get_text("adm_coupon_list_title", lang, page=page+1) + "\n\n"
    for c in coupons:
        type_display  = get_text("adm_coupon_percent_type", lang) if c.type == CouponType.PERCENT else get_text("adm_coupon_fixed_type", lang)
        value_display = f"{c.value}%" if c.type == CouponType.PERCENT else f"{c.value / 100:,.2f}$"
        status_icon   = get_text("adm_coupon_status_active", lang) if c.is_active else get_text("adm_coupon_status_disabled", lang)

        text += (
            f"🎫 <b>{escape(c.code)}</b>\n"
            f"• {get_text('adm_coupon_type_line', lang)}: {escape(type_display)} ({escape(value_display)})\n"
            f"• {get_text('adm_coupon_status_line', lang)}: {status_icon}\n"
            f"• {get_text('adm_coupon_usage_line', lang)}: <code>{c.used_count}/{c.max_uses}</code>\n"
            f"• {get_text('adm_coupon_min_order_line', lang)}: <code>{c.min_amount / 100:,.2f}$</code>\n"
        )
        
        toggle_text = get_text("adm_coupon_pause_btn", lang) if c.is_active else get_text("adm_coupon_activate_btn", lang)
        builder.row(
            InlineKeyboardButton(text=toggle_text, callback_data=f"adm_coup_tog_{c.id}_{page}"),
            InlineKeyboardButton(text=get_text("adm_delete_btn", lang), callback_data=f"adm_coup_del_{c.id}_{page}")
        )
        text += "━━━━━━━━━━━━━━━\n"

    nav_btns = []
    if page > 0:
        nav_btns.append(InlineKeyboardButton(text=get_text("adm_prev_btn", lang), callback_data=f"adm_coup_list_{page-1}"))
    if (page + 1) * limit < total_count:
        nav_btns.append(InlineKeyboardButton(text=get_text("adm_next_btn", lang), callback_data=f"adm_coup_list_{page+1}"))
    
    if nav_btns:
        builder.row(*nav_btns)
    builder.row(InlineKeyboardButton(text=get_text("btn_back", lang), callback_data=AdminMenuCallback(action="coupons").pack()))
    
    await callback.message.edit_text(text, reply_markup=builder.as_markup(), parse_mode="HTML")
    await callback.answer()

@router.callback_query(F.data.startswith("adm_coup_del_"))
async def admin_coupon_delete(callback: types.CallbackQuery, user: User):
    """[P3-V2 / AD-5] شاشة تأكيد قبل حذف الكوبون (نمط حذف المنتج) —
    كان الحذف ينفذ من الضغطة الأولى بلا تأكيد وبلا AuditLog."""
    if not permission_service.has_permission(user.role, "manage_coupons"):
        return await callback.answer(get_text("adm_coupons_delete_denied", get_user_language(user)), show_alert=True)

    # تحليل coupon_id و page بأمان — callback_data المُصنَّع
    # يدوياً قد يحتوي نص غير رقمي (مثلاً adm_coup_del_abc) فيُطلق ValueError خام
    # يُلتقط من except الخارجي ويعرض رسالة "خطأ داخلي" بدل رسالة واضحة للمستخدم.
    parts = callback.data.split("_")
    try:
        coupon_id = int(parts[3])
        page = max(0, int(parts[4])) if len(parts) > 4 else 0
    except (ValueError, IndexError):
        return await callback.answer(
            get_text("err_generic_short", get_user_language(user)),
            show_alert=True,
        )

    from database.manager import db_manager
    from database.models import Coupon
    from sqlalchemy import select as _select
    from html import escape as _escape
    lang = get_user_language(user)
    async with db_manager.get_session() as session:
        coupon = (await session.execute(
            _select(Coupon).where(Coupon.id == coupon_id)
        )).scalar_one_or_none()

    if coupon is None:
        return await callback.answer(
            get_text("adm_coupon_delete_failed", lang), show_alert=True)

    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("adm_coupon_delete_confirm_btn", lang),
        callback_data=f"adm_coup_delconf_{coupon_id}_{page}"))
    builder.row(InlineKeyboardButton(
        text=get_text("adm_cancel_btn", lang),
        callback_data=f"adm_coup_list_{page}"))
    await callback.message.edit_text(
        get_text("adm_coupon_delete_confirm_title", lang,
                 code=_escape(coupon.code)),
        reply_markup=builder.as_markup(), parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data.startswith("adm_coup_delconf_"))
async def admin_coupon_delete_execute(callback: types.CallbackQuery, user: User):
    """[P3-V2 / AD-5] تنفيذ حذف الكوبون بعد التأكيد — يمرر admin_id
    (telegram_id) فيكتب AuditLog ويعيد False لمعرف غير موجود."""
    if not permission_service.has_permission(user.role, "manage_coupons"):
        return await callback.answer(get_text("adm_coupons_delete_denied", get_user_language(user)), show_alert=True)

    parts = callback.data.split("_")
    try:
        coupon_id = int(parts[3])
        page = max(0, int(parts[4])) if len(parts) > 4 else 0
    except (ValueError, IndexError):
        return await callback.answer(
            get_text("err_generic_short", get_user_language(user)),
            show_alert=True,
        )

    from database.manager import db_manager
    success = await db_manager.delete_coupon(coupon_id, admin_id=user.telegram_id)

    if success:
        await callback.answer(get_text("adm_coupon_delete_success", get_user_language(user)), show_alert=True)
        # إعادة توجيه للصفحة الحالية لتحديث القائمة
        callback.data = f"adm_coup_list_{page}"
        await admin_coupon_list(callback, user)
    else:
        await callback.answer(get_text("adm_coupon_delete_failed", get_user_language(user)), show_alert=True)

@router.callback_query(F.data.startswith("adm_coup_tog_"))
async def admin_coupon_toggle(callback: types.CallbackQuery, user: User):
    if not permission_service.has_permission(user.role, "manage_coupons"):
        return await callback.answer(get_text("adm_coupons_edit_denied", get_user_language(user)), show_alert=True)

    # نفس إصلاح admin_coupon_delete — تحليل آمن للأرقام.
    parts = callback.data.split("_")
    try:
        coupon_id = int(parts[3])
        page = max(0, int(parts[4])) if len(parts) > 4 else 0
    except (ValueError, IndexError):
        return await callback.answer(
            get_text("err_generic_short", get_user_language(user)),
            show_alert=True,
        )
    
    from services.coupon_service import coupon_service
    # [P3-V2 / AD-5 / AD-09-11] telegram_id لا PK الداخلي — سجل التدقيق كان
    # يُخزّن معرفاً داخلياً لا يطابق أي أدمن حقيقي عند التفتيش.
    success, result = await coupon_service.toggle_coupon_status(
        coupon_id, user.telegram_id)
    
    if success:
        await callback.answer(get_text("adm_coupon_toggle_success", get_user_language(user), result=result), show_alert=True)
        # تحديث القائمة
        callback.data = f"adm_coup_list_{page}"
        await admin_coupon_list(callback, user)
    else:
        await callback.answer(get_text("adm_coupon_toggle_failed", get_user_language(user), result=result), show_alert=True)

@router.callback_query(F.data == "adm_coup_add")
async def admin_coupon_create_start(callback: types.CallbackQuery, state: FSMContext, user: User):

    if not permission_service.has_permission(user.role, "manage_coupons"):
        return await callback.answer(get_text("adm_coupons_manage_denied", get_user_language(user)), show_alert=True)

    lang = get_user_language(user)
    await state.clear()  # مسح أي حالة FSM سابقة قبل البدء لمنع التضارب
    await state.set_state(CouponStates.waiting_for_code)

    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text=get_text("btn_cancel", lang), callback_data=AdminMenuCallback(action="coupons").pack()))

    await callback.message.edit_text(
        get_text("adm_coupon_create_step1", lang),
        reply_markup=builder.as_markup(),
        parse_mode="HTML"
    )
    await callback.answer()

@router.message(CouponStates.waiting_for_code)
async def admin_coupon_code_received(message: types.Message, state: FSMContext, user: User):

    if not permission_service.has_permission(user.role, "manage_coupons"):
        await message.answer(get_text("adm_coupons_manage_denied", get_user_language(user)))
        await state.clear()
        return

    lang = get_user_language(user)
    # [P3-V2 / AD-7 / AD-09-4] رسالة غير نصية لا تقتل الخطوة.
    if not message.text:
        return await message.answer(get_text("adm_send_text_only", lang))
    code = message.text.strip().upper()

    if not re.match(r'^[A-Z0-9_]{3,20}$', code):
        await message.answer(
            get_text("adm_coupon_invalid_code", lang),
            parse_mode="HTML"
        )
        return

    existing = await coupon_service.get_coupon_by_code(code)
    if existing:
        await message.answer(
            get_text("adm_coupon_code_exists", lang, code=escape(code)),
            parse_mode="HTML"
        )
        return

    await state.update_data(code=code)
    await state.set_state(CouponStates.waiting_for_type)

    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text=get_text("adm_coupon_percent_btn", lang), callback_data="adm_coup_type_percent"),
        InlineKeyboardButton(text=get_text("adm_coupon_fixed_btn", lang),  callback_data="adm_coup_type_fixed")
    )
    builder.row(InlineKeyboardButton(text=get_text("btn_cancel", lang), callback_data=AdminMenuCallback(action="coupons").pack()))

    await message.answer(
        get_text("adm_coupon_code_step2", lang, code=escape(code)),
        reply_markup=builder.as_markup(),
        parse_mode="HTML"
    )

@router.callback_query(F.data.in_({"adm_coup_type_percent", "adm_coup_type_fixed"}), CouponStates.waiting_for_type)
async def admin_coupon_type_received(callback: types.CallbackQuery, state: FSMContext, user: User):
    # [FINAL-FIX MOD-005] فحص صلاحية in-handler.
    if not permission_service.has_permission(user.role, "manage_coupons"):
        await state.clear()
        return await callback.answer(get_text("adm_coupons_manage_denied", get_user_language(user)), show_alert=True)
    lang = get_user_language(user)
    coupon_type = CouponType.PERCENT if callback.data == "adm_coup_type_percent" else CouponType.FIXED
    # تخزين قيمة الـ string فقط لأن Redis لا يدعم تسلسل Enum مباشرة
    await state.update_data(type=coupon_type.value)
    await state.set_state(CouponStates.waiting_for_value)

    type_label = get_text("adm_coupon_percent_type", lang) if coupon_type == CouponType.PERCENT else get_text("adm_coupon_fixed_type", lang)
    hint = get_text("adm_coupon_value_hint_percent", lang) if coupon_type == CouponType.PERCENT else get_text("adm_coupon_value_hint_fixed", lang)

    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text=get_text("btn_cancel", lang), callback_data=AdminMenuCallback(action="coupons").pack()))

    await callback.message.edit_text(
        get_text("adm_coupon_type_step3", lang, type_label=type_label, hint=hint),
        reply_markup=builder.as_markup(),
        parse_mode="HTML"
    )
    await callback.answer()

@router.message(CouponStates.waiting_for_value)
async def admin_coupon_value_received(message: types.Message, state: FSMContext, user: User):
    # [FINAL-FIX MOD-005] فحص صلاحية in-handler.
    if not permission_service.has_permission(user.role, "manage_coupons"):
        await state.clear()
        return await message.answer(get_text("adm_coupons_manage_denied", get_user_language(user)))
    lang = get_user_language(user)
    # [P3-V2 / AD-7 / AD-09-4] رسالة غير نصية لا تقتل الخطوة.
    if not message.text:
        return await message.answer(get_text("adm_send_text_only", lang))
    # حد أعلى لقيمة الكوبونات الثابتة (FIXED) — 100_000 cents = 1000$.
    # منع إدخال قيمة ضخعة بالخطأ (1M$ coupon). PERCENT له حدّه المنطقي 100%.
    MAX_FIXED_COUPON_CENTS = 100_000
    try:
        value = int(message.text.strip())
        if value <= 0:
            raise ValueError(get_text("adm_coupon_value_positive", lang))

        data = await state.get_data()
        # data['type'] مخزون كـ string (مثل "PERCENT") وليس CouponType enum
        if data.get("type") == CouponType.PERCENT.value and value > 100:
            await message.answer(
                get_text("adm_coupon_percent_too_high", lang),
                parse_mode="HTML"
            )
            return

        # حد أعلى للكوبونات FIXED
        if data.get("type") == CouponType.FIXED.value and value > MAX_FIXED_COUPON_CENTS:
            await message.answer(
                get_text("adm_coupon_fixed_too_high", lang, max=MAX_FIXED_COUPON_CENTS),
                parse_mode="HTML"
            )
            return

    except ValueError:
        await message.answer(get_text("adm_coupon_invalid_number", lang), parse_mode="HTML")
        return

    await state.update_data(value=value)
    await state.set_state(CouponStates.waiting_for_max_uses)

    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text=get_text("adm_coupon_unlimited_btn", lang), callback_data="adm_coup_uses_unlim"))
    builder.row(InlineKeyboardButton(text=get_text("btn_cancel", lang), callback_data=AdminMenuCallback(action="coupons").pack()))

    await message.answer(
        get_text("adm_coupon_step4", lang, value=value),
        reply_markup=builder.as_markup(),
        parse_mode="HTML"
    )

@router.callback_query(F.data == "adm_coup_uses_unlim")
async def admin_coupon_unlimited_uses(callback: types.CallbackQuery, state: FSMContext, user: User):
    # [FINAL-FIX MOD-005] فحص صلاحية in-handler.
    if not permission_service.has_permission(user.role, "manage_coupons"):
        await state.clear()
        return await callback.answer(get_text("adm_coupons_manage_denied", get_user_language(user)), show_alert=True)
    await state.update_data(max_uses=999_999)
    await _admin_coupon_ask_min_amount(callback, state, user)
    await callback.answer()

@router.message(CouponStates.waiting_for_max_uses)
async def admin_coupon_max_uses_received(message: types.Message, state: FSMContext, user: User):
    # [FINAL-FIX MOD-005] فحص صلاحية in-handler.
    if not permission_service.has_permission(user.role, "manage_coupons"):
        await state.clear()
        return await message.answer(get_text("adm_coupons_manage_denied", get_user_language(user)))
    lang = get_user_language(user)
    # [P3-V2 / AD-7 / AD-09-4] رسالة غير نصية لا تقتل الخطوة.
    if not message.text:
        return await message.answer(get_text("adm_send_text_only", lang))
    try:
        max_uses = int(message.text.strip())
        if max_uses <= 0:
            raise ValueError()
        await state.update_data(max_uses=max_uses)
        await _admin_coupon_ask_min_amount(message, state, user)
    except ValueError:
        await message.answer(get_text("adm_coupon_invalid_positive_int", get_user_language(user)), parse_mode="HTML")

async def _admin_coupon_ask_min_amount(event, state: FSMContext, user: User):
    lang = get_user_language(user)
    await state.set_state(CouponStates.waiting_for_min_amount)

    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text=get_text("adm_coupon_no_min_btn", lang), callback_data="adm_coup_min_zero"))
    builder.row(InlineKeyboardButton(text=get_text("btn_cancel", lang), callback_data=AdminMenuCallback(action="coupons").pack()))

    data = await state.get_data()
    text = get_text("adm_coupon_step5", lang, max_uses=data.get("max_uses"))

    if isinstance(event, types.CallbackQuery):
        await event.message.edit_text(f"<b>{text}</b>", reply_markup=builder.as_markup(), parse_mode="HTML")
    else:
        await event.answer(f"<b>{text}</b>", reply_markup=builder.as_markup(), parse_mode="HTML")

@router.callback_query(F.data == "adm_coup_min_zero", CouponStates.waiting_for_min_amount)
async def admin_coupon_min_amount_zero(callback: types.CallbackQuery, state: FSMContext, user: User):
    # [FINAL-FIX MOD-005] فحص صلاحية in-handler.
    if not permission_service.has_permission(user.role, "manage_coupons"):
        await state.clear()
        return await callback.answer(get_text("adm_coupons_manage_denied", get_user_language(user)), show_alert=True)
    await state.update_data(min_amount=0)
    await _admin_coupon_ask_expiry(callback, state, user)
    await callback.answer()

@router.message(CouponStates.waiting_for_min_amount)
async def admin_coupon_min_amount_received(message: types.Message, state: FSMContext, user: User):
    # [FINAL-FIX MOD-005] فحص صلاحية in-handler.
    if not permission_service.has_permission(user.role, "manage_coupons"):
        await state.clear()
        return await message.answer(get_text("adm_coupons_manage_denied", get_user_language(user)))
    lang = get_user_language(user)
    # [P3-V2 / AD-7 / AD-09-4] رسالة غير نصية لا تقتل الخطوة.
    if not message.text:
        return await message.answer(get_text("adm_send_text_only", lang))
    try:
        min_amount = int(message.text.strip())
        if min_amount < 0:
            raise ValueError()
        await state.update_data(min_amount=min_amount)
        await _admin_coupon_ask_expiry(message, state, user)
    except ValueError:
        await message.answer(get_text("adm_coupon_invalid_nonnegative_int", get_user_language(user)), parse_mode="HTML")

async def _admin_coupon_ask_expiry(event, state: FSMContext, user: User):
    """[P3-V2 / AD-7 / AD-09-7] خطوة الانتهاء: عدد الأيام أو /skip (خالد).

    كان العمود موجوداً ومُتحقَقاً منه لكن FSM الإنشاء لا يضبطه أبداً —
    كل كوبون في النظام خالد بلا استثناء.
    """
    lang = get_user_language(user)
    await state.set_state(CouponStates.waiting_for_expiry)

    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("adm_coupon_no_expiry_btn", lang),
        callback_data="adm_coup_expiry_skip"))
    builder.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data=AdminMenuCallback(action="coupons").pack()))

    text = get_text("adm_coupon_step6_expiry", lang)
    if isinstance(event, types.CallbackQuery):
        await event.message.edit_text(text, reply_markup=builder.as_markup(), parse_mode="HTML")
    else:
        await event.answer(text, reply_markup=builder.as_markup(), parse_mode="HTML")

@router.callback_query(F.data == "adm_coup_expiry_skip", CouponStates.waiting_for_expiry)
async def admin_coupon_expiry_skip(callback: types.CallbackQuery, state: FSMContext, user: User):
    if not permission_service.has_permission(user.role, "manage_coupons"):
        await state.clear()
        return await callback.answer(get_text("adm_coupons_manage_denied", get_user_language(user)), show_alert=True)
    await state.update_data(expires_days=None)
    await admin_coupon_finalize(callback, state, user)
    await callback.answer()

@router.message(CouponStates.waiting_for_expiry)
async def admin_coupon_expiry_received(message: types.Message, state: FSMContext, user: User):
    if not permission_service.has_permission(user.role, "manage_coupons"):
        await state.clear()
        return await message.answer(get_text("adm_coupons_manage_denied", get_user_language(user)))
    lang = get_user_language(user)
    # [P3-V2 / AD-7 / AD-09-4] رسالة غير نصية لا تقتل الخطوة.
    if not message.text:
        return await message.answer(get_text("adm_send_text_only", lang))
    raw = message.text.strip()
    if raw == "/skip":
        await state.update_data(expires_days=None)
        await admin_coupon_finalize(message, state, user)
        return
    try:
        days = int(raw)
        if not (1 <= days <= 3650):
            raise ValueError()
        await state.update_data(expires_days=days)
        await admin_coupon_finalize(message, state, user)
    except ValueError:
        await message.answer(
            get_text("adm_coupon_invalid_expiry", lang), parse_mode="HTML")

async def admin_coupon_finalize(event, state: FSMContext, user: User):
    lang = get_user_language(user)
    data = await state.get_data()
    
    try:
        # إعادة تحويل الـ string المخزون في Redis إلى CouponType enum
        coupon_type_value = data.get('type', 'FIXED')
        coupon_type_enum = CouponType(coupon_type_value)

        # [P3-V2 / AD-7 / AD-09-7] الانتهاء من الأيام (بلا خطوة كانت كل
        # الكوبونات خالدة — العمود موجود ومُتحقق منه لكنه لا يُضبط أبداً).
        from datetime import datetime as _dt, timedelta as _td, timezone as _tz
        expires_days = data.get('expires_days')
        expires_at = (
            _dt.now(_tz.utc) + _td(days=int(expires_days))
            if expires_days else None)

        success = await coupon_service.create_coupon(
            code=data['code'],
            coupon_type=coupon_type_enum,
            value=data['value'],
            min_amount=data.get('min_amount', 0),
            max_uses=data.get('max_uses', 1),
            admin_id=user.telegram_id,
            expires_at=expires_at,
        )
        if not success:
            raise Exception("Failed to create coupon via service")

        success_text = get_text("adm_coupon_create_success", lang)
        if isinstance(event, types.CallbackQuery):
            await event.message.edit_text(success_text, parse_mode="HTML")
        else:
            await event.answer(success_text, parse_mode="HTML")
            


        await state.clear()
        

        if isinstance(event, types.CallbackQuery):
            await admin_coupons_main(event, user)
        else:

            builder = InlineKeyboardBuilder()
            builder.row(InlineKeyboardButton(text=get_text("create_coupon", lang), callback_data="adm_coup_add"))
            builder.row(InlineKeyboardButton(text=get_text("list_coupons", lang), callback_data="adm_coup_list"))
            builder.row(InlineKeyboardButton(text=get_text("btn_back", lang), callback_data=AdminMenuCallback(action="main").pack()))
            await event.answer(get_text("coupon_management_prompt", lang), reply_markup=builder.as_markup(), parse_mode="HTML")

    except Exception as e:
        logger.error(f"Error creating coupon: {e}")
        error_text = get_text("adm_coupon_create_critical", lang)
        if isinstance(event, types.CallbackQuery):
            await event.message.edit_text(error_text, parse_mode="HTML")
        else:
            await event.answer(error_text, parse_mode="HTML")
