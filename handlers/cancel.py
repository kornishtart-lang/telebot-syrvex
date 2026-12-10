from aiogram import Router, types, F
from aiogram.types import CallbackQuery
from aiogram.fsm.context import FSMContext
from utils.translations import get_text, get_user_language
from utils.keyboards import get_inline_main_menu, get_admin_main_menu
from database.models import User
from utils.callback_factories import CancelCallback
from services.permission_service import permission_service
from utils.state_hygiene import _clear_journey_state

router = Router()


def _cancel_destination(user: User, lang: str):
    """[NAV-CAT v3.0 / P0-0.6 — P-66] وجهة الإلغاء حسب الدور.

    الطاقم الإداري (admin/super_admin/operator/support) يُعاد إلى لوحة
    الأدمن (أزرار AdminMenuCallback(action="main") داخل get_admin_main_menu
    — نفس لوحة show_admin_panel_from_reply في user.py)؛ المستخدم العادي
    يرى القائمة الرئيسية كما كان. يعيد (نص، لوحة).
    """
    if permission_service.is_staff(user.role):
        return get_text("adm_panel_title_short", lang), \
            get_admin_main_menu(lang, user.role)
    return get_text("btn_cancel", lang), \
        get_inline_main_menu(user.role, lang)


@router.callback_query(CancelCallback.filter())
async def cancel_callback(callback: CallbackQuery, callback_data: CancelCallback, state: FSMContext, user: User):
    """إلغاء العملية الحالية عبر أزرار الـ Callback المعتمدة على المصنع"""
    lang = get_user_language(user)
    # [NAV-CAT v3.0 / R12] مسح بحفظ صريح بدل state.clear() العمياء:
    # إلغاء المستخدم يوقف الرحلة لكنه يحمي selected_provider_id (P-37).
    await _clear_journey_state(state)

    # تحديد نص رسالة الإلغاء بناءً على نوع العملية من بيانات الـ Callback
    # [PHASE_10.P3v2 / F8 — F-19] النصوص الصلبة الثلاثة صارت مفاتيح ar/en.
    if callback_data.action == "deposit":
        text = get_text("cancel_deposit_done", lang)
    elif callback_data.action == "admin_action":
        text = get_text("cancel_admin_action_done", lang)
    elif callback_data.action == "purchase":
        text = get_text("cancel_purchase_done", lang)
    else:
        text = get_text("btn_cancel", lang)

    # [NAV-CAT v3.0 / P0-0.6 — P-66] الطاقم الإداري يُعاد إلى لوحة الأدمن
    # (نص العملية يبقى حسب action؛ الوجهة تتبع الدور).
    markup = get_admin_main_menu(lang, user.role) \
        if permission_service.is_staff(user.role) \
        else get_inline_main_menu(user.role, lang)

    # إرسال رسالة التأكيد وحذف الرسالة الأصلية إن أمكن
    await callback.message.answer(text, reply_markup=markup)
    try:
        await callback.message.delete()
    except Exception:
        pass  # non-critical
    await callback.answer()

@router.message(F.text.in_(["❌ إلغاء", "❌ Cancel", "/cancel", "إلغاء"]))
async def global_cancel_handler(message: types.Message, state: FSMContext, user: User):
    """
    معالج الإلغاء العالمي - يعمل في أي حالة FSM لإعادة المستخدم للقائمة الرئيسية
    """
    current_state = await state.get_state()
    if current_state is None:
        return

    lang = get_user_language(user)
    # [NAV-CAT v3.0 / R12] مسح بحفظ صريح (selected_provider_id محمي — P-37).
    await _clear_journey_state(state)

    # [NAV-CAT v3.0 / P0-0.6 — P-66] الطاقم يرى لوحة الأدمن بدل قائمة
    # المستخدم العادي — وجهة الإلغاء المنطقية لدوره.
    text, markup = _cancel_destination(user, lang)

    await message.answer(
        text,
        reply_markup=markup,
        parse_mode="HTML"
    )
