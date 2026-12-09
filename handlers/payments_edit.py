"""Manual payment-method edit handlers, split from the aggregate router."""
from __future__ import annotations

import logging
from html import escape
from typing import Any

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext
from aiogram.utils.keyboard import InlineKeyboardBuilder

from database.constants import PAYMENT_PROVIDER_CODES
from handlers.payments import PaymentMethodStates, _display_payment_methods_list
from services.payment_service import payment_service
from services.permission_service import permission_service
from utils.translations import get_text, get_user_language

router = Router()
logger = logging.getLogger(__name__)

@router.callback_query(F.data == "ap_edit_back")
async def admin_edit_pay_back(callback: types.CallbackQuery, state: FSMContext, user: Any):
    """[V21.2/FIX-NAV — بلاغ الميدان: «لا يمكنني تعديل طريقة دفع يدوية»]
    زر 🔙 على شاشتي مطالبة التحرير (الاسم/التفاصيل): كانا بلا أزرار إطلاقاً
    — الأدمن يدخل مطالبة «أرسل الاسم الجديد» فلا مجال للرجوع لشاشة التحرير
    إلا بإعادة فتح الطريقة من القائمة. الآن يعاد رسم شاشة التحرير كما هي
    من method_id المخزَّن في الحالة (وبفقده → الشاشة المجمّعة بلطف)."""
    lang = get_user_language(user)
    if not permission_service.has_permission(user.role, "manage_payment_methods"):
        await state.clear()
        return await callback.answer(get_text("err_no_permission", lang), show_alert=True)
    data = await state.get_data()
    method_id = data.get("method_id")
    if not method_id:
        await state.clear()
        await _display_payment_methods_list(callback, user, edit_message=True)
        return await callback.answer()
    method = await payment_service.get_payment_method_by_id(method_id)
    if not method:
        await state.clear()
        await _display_payment_methods_list(callback, user, edit_message=True)
        return await callback.answer(get_text("adm_paym_not_found", lang), show_alert=True)
    await _render_pay_edit_screen(callback, state, user, method)
    await callback.answer()


async def _render_pay_edit_screen(callback: types.CallbackQuery, state: FSMContext,
                                   user: Any, method) -> None:
    """[V21.2] رسم شاشة تحرير طريقة يدوية — مستخرج من admin_edit_pay_start
    ليُعاد استخدامه من زر 🔙 (ap_edit_back) دون تكرار."""
    lang = get_user_language(user)
    await state.update_data(method_id=method.id, original_name=method.name,
                             original_details=method.description_ar,
                             original_is_active=method.is_active)
    builder = InlineKeyboardBuilder()
    builder.row(types.InlineKeyboardButton(text=get_text("adm_paym_edit_name_btn", lang), callback_data="ap_edit_name"))
    builder.row(types.InlineKeyboardButton(text=get_text("adm_paym_edit_details_btn", lang), callback_data="ap_edit_details"))
    # [V20-P6/D-8 — O-8] زر «⚙️ نوع الطريقة» حُذف نهائياً: تحويل نوع
    # طريقة قائمة = محرم — الطريقة تولد من مسارها الصحيح (ap_kind_manual
    # أو apa_create) وتعيش فيه (R-3 موثَّق في الخطة).
    toggle_label = get_text("adm_paym_toggle_on", lang) if not method.is_active else get_text("adm_paym_toggle_off", lang)
    builder.row(types.InlineKeyboardButton(text=toggle_label, callback_data="ap_toggle_status"))
    builder.row(types.InlineKeyboardButton(text=get_text("btn_back", lang), callback_data="adm_paym"))
    status_label = get_text("adm_paym_active_status", lang) if method.is_active else get_text("adm_paym_disabled_status", lang)
    await callback.message.edit_text(
        get_text("adm_paym_edit_title", lang, name=escape(method.name), status=status_label),
        reply_markup=builder.as_markup(),
        parse_mode="HTML"
    )


@router.callback_query(F.data.startswith("ap_edit_") & ~F.data.in_(["ap_edit_name", "ap_edit_details", "ap_edit_back"]))
async def admin_edit_pay_start(callback: types.CallbackQuery, state: FSMContext, user: Any):
    try:
        if not permission_service.has_permission(user.role, "manage_payment_methods"):
            return await callback.answer("⛔ ليس لديك صلاحية.", show_alert=True)
        # استخراج المعرف بشكل آمن
        parts = callback.data.split("_")
        if len(parts) < 3 or not parts[2].isdigit():
            # إذا كان callback داخلي مثل ap_edit_name، نحاول جلبه من state
            data = await state.get_data()
            method_id = data.get("method_id")
        else:
            method_id = int(parts[2])
        method = await payment_service.get_payment_method_by_id(method_id)
        lang = get_user_language(user)
        if not method:
            return await callback.answer(get_text("adm_paym_not_found", lang), show_alert=True)

        # [V20-P6/D-7·D-8 — O-8] طريقة تلقائية (ذات كود)؟ **لا شاشة تحرير
        # إطلاقاً** — تحرير الاسم/التعليمات للتلقائي محرم في كل سطح جديد
        # (تعليماتها ميتة أصلاً: رحلة الزبون لا تقرؤها قط — جذر A8)؛
        # تُدار من شاشة المزوّد حصراً فتُحال إليها بلطف (التعليمات الحية
        # هناك). زر ✏️ القديم العالق في رسائل ما قبل V20 يلتقي نفس المسار.
        code = getattr(method, "code", None)
        if code:
            from utils.callback_factories import TsaAdminCallback
            provider = PAYMENT_PROVIDER_CODES.get(code)
            await callback.answer(
                get_text("adm_paym_auto_redirect", lang), show_alert=True)
            if provider == "tsa_syriatel":
                from modules.admin.handlers.admin_pay_setup import tsa_provider_screen
                return await tsa_provider_screen(
                    callback, TsaAdminCallback(action="provider",
                                               value="syriatel"), user, state)
            if provider == "tsa_sham":
                from modules.admin.handlers.admin_pay_setup import tsa_provider_screen
                return await tsa_provider_screen(
                    callback, TsaAdminCallback(action="provider",
                                               value="sham"), user, state)
            from modules.admin.handlers.admin_pay import tsa_keys_screen
            return await tsa_keys_screen(
                callback, TsaAdminCallback(action="keys"), user, state)

        await _render_pay_edit_screen(callback, state, user, method)
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in admin_edit_pay_start: {e}")
        await callback.answer("❌ خطأ داخلي.", show_alert=True)

@router.callback_query(F.data == "ap_edit_name")
async def admin_edit_pay_name_prompt(callback: types.CallbackQuery, state: FSMContext, user: Any):
    # [P3-V2 / AD-7 / AD-09-1] فحص الصلاحية — كان غائباً في معالجات التحرير الخمسة.
    if not permission_service.has_permission(user.role, "manage_payment_methods"):
        await state.clear()
        return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
    lang = get_user_language(user)
    await state.set_state(PaymentMethodStates.waiting_for_edit_name)
    # [V21.2/FIX-NAV] زر 🔙 لشاشة التحرير — كانت مطالبة بلا أزرار (فخ).
    builder = InlineKeyboardBuilder()
    builder.row(types.InlineKeyboardButton(
        text=get_text("btn_back", lang), callback_data="ap_edit_back"))
    await callback.message.edit_text(
        get_text("adm_paym_edit_name_prompt", lang),
        reply_markup=builder.as_markup())
    await callback.answer()

@router.message(PaymentMethodStates.waiting_for_edit_name)
async def admin_edit_pay_name_process(message: types.Message, state: FSMContext, user: Any):
    lang = get_user_language(user)
    # [P3-V2 / AD-7 / AD-09-1] إعادة فحص الصلاحية داخل خطوة FSM.
    if not permission_service.has_permission(user.role, "manage_payment_methods"):
        await state.clear()
        return await message.answer(get_text("err_no_permission", lang))
    # [P3-V2 / AD-7 / AD-09-4] رسالة غير نصية لا تقتل الخطوة.
    if not message.text:
        return await message.answer(get_text("adm_send_text_only", lang))
    # [P3-V2 / AD-7 / AD-09-2] فقدان الحالة (data["method_id"] كان KeyError
    # خاماً) ← رسالة مهذبة + خروج نظيف.
    data = await state.get_data()
    method_id = data.get("method_id")
    if not method_id:
        await state.clear()
        return await message.answer(get_text("adm_paym_state_lost", lang))
    new_name = message.text.strip()
    if not new_name:
        await message.answer(get_text("adm_paym_name_empty", lang))
        return
    # [P3-V2 / AD-7 / AD-09-2] جلب القيم الحالية لا لقطة FSM القديمة —
    # أدمنان يفتحان التحرير معاً: كتابة snapshot أحدهما كانت تدفن تعديل
    # الآخر (lost update). تعديل الاسم يحمل الوصف/الحالة الحالية كما هي.
    current = await payment_service.get_payment_method_by_id(method_id)
    if not current:
        await state.clear()
        return await message.answer(get_text("adm_paym_not_found", lang))
    success, msg = await payment_service.update_payment_method(
        method_id=method_id,
        name=new_name,
        description_ar=current.description_ar,
        description_en=current.description_en,  # [G-18 FIX] يحفظ الوصف الإنجليزي بدل مسحه
        is_active=current.is_active,
        admin_id=user.telegram_id,
        code=current.code,  # [ج-9] يحفظ الكود الحالي
    )
    if success:
        await message.answer(get_text("adm_paym_edit_name_success", lang, name=escape(new_name)), parse_mode="HTML")
    else:
        await message.answer(get_text("adm_paym_edit_failed", lang, msg=msg))
    await state.clear()
    await _display_payment_methods_list(message, user) # العودة للقائمة الرئيسية

@router.callback_query(F.data == "ap_edit_details")
async def admin_edit_pay_details_prompt(callback: types.CallbackQuery, state: FSMContext, user: Any):
    # [P3-V2 / AD-7 / AD-09-1] فحص الصلاحية.
    if not permission_service.has_permission(user.role, "manage_payment_methods"):
        await state.clear()
        return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
    lang = get_user_language(user)
    await state.set_state(PaymentMethodStates.waiting_for_edit_details)
    # [V21.2/FIX-NAV] زر 🔙 لشاشة التحرير — كانت مطالبة بلا أزرار (فخ).
    builder = InlineKeyboardBuilder()
    builder.row(types.InlineKeyboardButton(
        text=get_text("btn_back", lang), callback_data="ap_edit_back"))
    await callback.message.edit_text(
        get_text("adm_paym_edit_details_prompt", lang),
        reply_markup=builder.as_markup())
    await callback.answer()

@router.message(PaymentMethodStates.waiting_for_edit_details)
async def admin_edit_pay_details_process(message: types.Message, state: FSMContext, user: Any):
    lang = get_user_language(user)
    # [P3-V2 / AD-7 / AD-09-1] إعادة فحص الصلاحية داخل خطوة FSM.
    if not permission_service.has_permission(user.role, "manage_payment_methods"):
        await state.clear()
        return await message.answer(get_text("err_no_permission", lang))
    # [P3-V2 / AD-7 / AD-09-4] حارس غير نصي.
    if not message.text:
        return await message.answer(get_text("adm_send_text_only", lang))
    data = await state.get_data()
    method_id = data.get("method_id")
    if not method_id:
        await state.clear()
        return await message.answer(get_text("adm_paym_state_lost", lang))
    new_details = message.text.strip()
    # [P3-V2 / AD-7 / AD-09-2] القيم الحالية لا اللقطة (lost update).
    current = await payment_service.get_payment_method_by_id(method_id)
    if not current:
        await state.clear()
        return await message.answer(get_text("adm_paym_not_found", lang))
    success, msg = await payment_service.update_payment_method(
        method_id=method_id,
        name=current.name,
        description_ar=new_details,
        description_en=current.description_en,  # [G-18 FIX] يحفظ الوصف الإنجليزي بدل مسحه
        is_active=current.is_active,
        admin_id=user.telegram_id,
        code=current.code,  # [ج-9] يحفظ الكود الحالي
    )
    if success:
        await message.answer(get_text("adm_paym_edit_details_success", lang))
    else:
        await message.answer(get_text("adm_paym_edit_failed", lang, msg=msg))
    await state.clear()
    await _display_payment_methods_list(message, user) # العودة للقائمة الرئيسية

@router.callback_query(F.data == "ap_toggle_status")
async def admin_toggle_pay_status(callback: types.CallbackQuery, state: FSMContext, user: Any):
    lang = get_user_language(user)
    # [P3-V2 / AD-7 / AD-09-1] فحص الصلاحية.
    if not permission_service.has_permission(user.role, "manage_payment_methods"):
        await state.clear()
        return await callback.answer(get_text("err_no_permission", lang), show_alert=True)
    data = await state.get_data()
    # [P3-V2 / AD-7 / AD-09-2] فقدان الحالة ← رسالة لا KeyError.
    method_id = data.get("method_id")
    if not method_id:
        await state.clear()
        return await callback.answer(get_text("adm_paym_state_lost", lang), show_alert=True)
    # [P3-V2 / AD-7 / AD-09-2] القلب على القيم الحالية لا اللقطة القديمة —
    # الحالة الحالية تُقرأ من الصف نفسه (أدمن آخر قد قلبها بين فتحك الشاشة
    # وضغطك: اللقطة كانت تعكسها للقديم).
    current = await payment_service.get_payment_method_by_id(method_id)
    if not current:
        await state.clear()
        return await callback.answer(get_text("adm_paym_not_found", lang), show_alert=True)
    new_status = not current.is_active
    success, msg = await payment_service.update_payment_method(
        method_id=method_id,
        name=current.name,
        description_ar=current.description_ar,
        description_en=current.description_en,  # [G-18 FIX] يحفظ الوصف الإنجليزي بدل مسحه
        is_active=new_status,
        admin_id=user.telegram_id,
        code=current.code,  # [ج-9] يحفظ الكود الحالي
    )
    if success:
        status_text = get_text("adm_paym_active_status", lang) if new_status else get_text("adm_paym_disabled_status", lang)
        await callback.answer(get_text("adm_paym_toggle_success", lang, status=status_text), show_alert=True)
    else:
        await callback.answer(get_text("adm_paym_edit_failed", lang, msg=msg), show_alert=True)
    await state.clear()
    await _display_payment_methods_list(callback, user, edit_message=True) # العودة للقائمة الرئيسية
