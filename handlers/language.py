import logging
from html import escape
from typing import Union
from aiogram import Router, F
from aiogram.types import CallbackQuery, Message
from database.models import User
from services.user_service import user_service  # استبدال db_manager المباشر
from utils.keyboards import get_language_keyboard, get_inline_main_menu
from utils.translations import get_text
from utils.callback_factories import LanguageCallback

router = Router()
logger = logging.getLogger(__name__)

async def show_language_selection(event: Union[CallbackQuery, Message], user: User):
    """عرض قائمة اختيار اللغة للمستخدم"""
    text = "<b>الرجاء اختيار اللغة / Please choose your language:</b>"
    keyboard = get_language_keyboard()
    
    if isinstance(event, CallbackQuery):
        await event.message.edit_text(text, reply_markup=keyboard, parse_mode="HTML")
    else:
        await event.answer(text, reply_markup=keyboard, parse_mode="HTML")

@router.callback_query(LanguageCallback.filter(F.lang_code == "select"))
async def handle_select_language_callback(callback: CallbackQuery, user: User):
    """معالج طلب تغيير اللغة من القائمة"""
    await show_language_selection(callback, user)
    await callback.answer()

@router.callback_query(LanguageCallback.filter(F.lang_code.in_(["ar", "en"])))
async def set_language(callback: CallbackQuery, callback_data: LanguageCallback, user: User):
    """حفظ اللغة المختارة وتحديث واجهة البوت"""
    lang = callback_data.lang_code
    try:
        await user_service.update_language(user.telegram_id, lang)  # 
        user.language = lang # تحديث الكائن الحالي في الذاكرة
        
        success_text = get_text("lang_updated", lang)
        welcome_text = get_text("welcome_msg", lang, name=escape(user.first_name or ""))
        
        # حذف رسالة اختيار اللغة لتنظيف الدردشة
        try:
            await callback.message.delete()
        except Exception:
            pass  # non-critical
        
        # إرسال القائمة الرئيسية Inline فقط (بدون Reply Keyboard)
        await callback.message.answer(
            welcome_text,
            reply_markup=get_inline_main_menu(user.role, lang),
            parse_mode="HTML"
        )
        await callback.answer(success_text)
    except Exception as e:
        logger.error(f"خطأ أثناء تحديث اللغة للمستخدم {user.telegram_id}: {e}")
        # إظهار خطأ واضح للمستخدم بدلاً من الصمت
        try:
            await callback.answer("❌ حدث خطأ أثناء حفظ اللغة. حاول مرة أخرى.", show_alert=True)
        except Exception as e:
            pass  # non-critical
