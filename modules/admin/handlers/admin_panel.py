# admin_panel.py — لوحة التحكم الرئيسية للأدمن
# المرحلة 4 من خطة إعادة الهيكلة الجراحية
# منقول من: admin.py (admin_panel, admin_panel_cb, handle_admin_main_callback)

import logging
from aiogram import Router, F
from aiogram.types import CallbackQuery, Message
from aiogram.fsm.context import FSMContext

from database.models import User
from services.permission_service import permission_service
from utils.translations import get_text, get_user_language
from utils.callback_factories import AdminMenuCallback

router = Router()
logger = logging.getLogger(__name__)


async def admin_panel(event, user: User):
    """عرض لوحة التحكم الإدارية (تدعم Message و CallbackQuery)"""
    try:
        if not permission_service.is_staff(user.role):
            msg = get_text("err_no_permission", get_user_language(user))
            if isinstance(event, Message):
                await event.answer(msg)
            else:
                await event.answer(msg, show_alert=True)
            return

        lang = get_user_language(user)
        from utils.keyboards import get_admin_main_menu
        text = get_text("adm_panel_title", lang)
        reply_markup = get_admin_main_menu(lang, user.role)

        if isinstance(event, Message):
            await event.answer(text, reply_markup=reply_markup, parse_mode="HTML")
        else:
            await event.message.edit_text(text, reply_markup=reply_markup, parse_mode="HTML")
            await event.answer()
    except Exception as e:
        logger.error(f"خطأ في عرض لوحة الإدارة: {e}")
        if isinstance(event, CallbackQuery):
            await event.answer(get_text("err_internal_error", get_user_language(user)), show_alert=True)


@router.callback_query(AdminMenuCallback.filter(F.action == "main"))
async def admin_panel_cb(callback: CallbackQuery, user: User, state: FSMContext):
    # نقل فحص الصلاحية قبل state.clear() —
    # الكود القديم كان يمسح FSM state أولاً، ثم يستدعي admin_panel الذي يفحص
    # is_staff. لو ضغط مستخدم عادي على زر "القائمة الرئيسية الإدارية" (مثلاً
    # من رسالة قديمة محفوظة)، يُمحى أي تقدم FSM كان يقوم به (مثلاً إدخال
    # كمية سلة) قبل أن نكتشف أنه غير مصرَّح. الآن نُفحص أولاً.
    if not permission_service.is_staff(user.role):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)),
            show_alert=True,
        )
    # [BLUEPRINT-FIX-3.2] مسح أي FSM نشط عند العودة للقائمة (المستخدم مصرَّح له)
    try:
        await state.clear()
    except Exception as e:
        logger.debug(f"non-critical exception suppressed: {e}")
    await admin_panel(callback, user)


# [P3-V2 / AD-7 / AD-09-13] معالج «admin_main» الميت حُذف — لا مصدر يصدر
# الكولباك الحرفي (المدخل الحي: AdminMenuCallback(action="main") أعلاه
# وhandle_admin_command للأوامر النصية إن وجدت).
