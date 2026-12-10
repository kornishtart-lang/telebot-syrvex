import logging
from aiogram import Router, F
from aiogram.types import CallbackQuery, Message, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

from html import escape
from database.models import User
from services.permission_service import permission_service
from services.user_service import user_service
from utils.translations import get_text, get_user_language
from utils.callback_factories import AdminMenuCallback

router = Router()
logger = logging.getLogger(__name__)

class TeamState(StatesGroup):
    waiting_for_admin_id = State()
    confirm_promotion = State()

@router.callback_query(F.data == "adm_team")
async def show_team_menu(callback: CallbackQuery, user: User,
                         state: FSMContext = None):
    try:
        lang = get_user_language(user)
        # [NAV-CAT v3.0 / المرحلة 5 — 5.12-د/P-66] وجهة زر الإلغاء في تدفق
        # منح الرتب تمسح الحالة قبل العرض — كانت confirm_promotion تبقى
        # حية بمعرف الهدف.
        if state is not None:
            from utils.state_hygiene import admin_cancel_clear
            await admin_cancel_clear(state)
        if not permission_service.is_super_admin(user.role):
            await callback.answer(get_text("adm_team_super_only", lang), show_alert=True)
            return

        staff = await permission_service.get_staff_members()
        
        text = get_text("adm_team_title", lang)
        
        builder = InlineKeyboardBuilder()
        for member in staff:
            role_icon = "👑" if permission_service.is_super_admin(member.role) else "🛡️"
            text += f"\n{role_icon} {escape(member.first_name)} (<code>{member.telegram_id}</code>) - <b>{member.role}</b>"
            if not permission_service.is_super_admin(member.role):
                builder.row(InlineKeyboardButton(text=get_text("adm_team_demote_btn", lang, name=escape(member.first_name)), callback_data=f"team_demote_{member.telegram_id}"))
        
        builder.row(InlineKeyboardButton(text=get_text("adm_team_add_btn", lang), callback_data="team_add"))
        builder.row(InlineKeyboardButton(text=get_text("btn_back", lang), callback_data=AdminMenuCallback(action="main").pack()))
        
        await callback.message.edit_text(text, reply_markup=builder.as_markup(), parse_mode="HTML")
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in show_team_menu: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)), show_alert=True)

@router.callback_query(F.data == "team_add")
async def team_add_start(callback: CallbackQuery, user: User, state: FSMContext):
    try:
        lang = get_user_language(user)
        if not permission_service.is_super_admin(user.role):
            return await callback.answer(get_text("adm_team_super_only", lang), show_alert=True)
            
        await callback.message.edit_text(
            get_text("adm_team_add_prompt", lang),
            parse_mode="HTML"
        )
        await state.set_state(TeamState.waiting_for_admin_id)
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in team_add_start: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)), show_alert=True)

@router.message(TeamState.waiting_for_admin_id)
async def team_add_process(message: Message, state: FSMContext, user: User):
    try:
        lang = get_user_language(user)
        if not permission_service.is_super_admin(user.role):
            await message.answer(get_text("err_no_permission", lang))
            await state.clear()
            return

        target_id = None
        if message.forward_from:
            target_id = message.forward_from.id
        else:
            # [P3-V2 / AD-7 / AD-09-4] رسالة غير نصية (لا forward ولا نص)
            # كانت تنفجر AttributeError — الآن رسالة مهذبة والخطوة تبقى.
            if not message.text:
                await message.answer(get_text("adm_send_text_only", lang))
                return
            try:
                target_id = int(message.text.strip())
            except ValueError:
                await message.answer(get_text("adm_team_invalid_id", lang))
                return

        target_user = await user_service.get_user_by_telegram_id(target_id)
        if not target_user:
            await message.answer(get_text("adm_team_user_not_found", lang))
            await state.clear()
            return

        if not permission_service.is_regular_user(target_user.role):
            await message.answer(get_text("adm_team_already_staff", lang, role=target_user.role))
            await state.clear()
            return

        await state.update_data(target_id=target_id, target_name=target_user.first_name)
        builder = InlineKeyboardBuilder()
        builder.row(InlineKeyboardButton(text="🛡️ Admin", callback_data="promote_ADMIN"))
        builder.row(InlineKeyboardButton(text="⚙️ Operator", callback_data="promote_OPERATOR"))
        # [NAV-CAT v3.0 / المرحلة 5 — 5.19/P-78] زر SUPPORT — موجود في
        # ALLOWED_ROLES أصلاً لكن الواجهة كانت تعرض ADMIN وOPERATOR فقط.
        builder.row(InlineKeyboardButton(
            text=get_text("adm_team_role_support_btn", lang),
            callback_data="promote_SUPPORT"))
        builder.row(InlineKeyboardButton(text=get_text("btn_cancel", lang), callback_data="adm_team"))
        
        await message.answer(get_text("adm_team_choose_role", lang, name=escape(target_user.first_name)), reply_markup=builder.as_markup(), parse_mode="HTML")
        await state.set_state(TeamState.confirm_promotion)
    except Exception as e:
        logger.error(f"Error in team_add_process: {e}")
        await message.answer(get_text("err_internal_error", get_user_language(user)))
        await state.clear()

@router.callback_query(TeamState.confirm_promotion, F.data.startswith("promote_"))
async def team_confirm_promotion(callback: CallbackQuery, state: FSMContext, user: User):
    try:
        lang = get_user_language(user)
        if not permission_service.is_super_admin(user.role):
            await callback.answer(get_text("adm_team_unauthorized", lang), show_alert=True)
            await state.clear()
            return

        new_role = callback.data.split("_")[1]

        # قائمة بيضاء صريحة بـ string literals —
        # الكود القديم كان يقارن new_role (string) ضد UserRole.ADMIN (string attr
        # في الكلاس الحالي). لو حُوِّل UserRole إلى enum.Enum مستقبلاً، المقارنة
        # ستفشل بصمت لأن str != enum member. الآن نستخدم string literals صريحة
        # لا تعتمد على نوع UserRole. راجع database/constants.py للقيم المعتمدة.
        ALLOWED_ROLES = {"ADMIN", "OPERATOR", "SUPPORT"}
        if new_role not in ALLOWED_ROLES:
            await callback.answer(get_text("adm_team_role_denied", lang), show_alert=True)
            await state.clear()
            return

        data = await state.get_data()
        target_id = data['target_id']

        await permission_service.promote_user(target_id, new_role, user.telegram_id)
        await callback.message.edit_text(get_text("adm_team_promote_success", lang, role=new_role, name=escape(data['target_name'])), parse_mode="HTML")
        await state.clear()
        await callback.answer()
    except Exception as e:
        logger.error(f"Promotion error: {e}")
        await callback.message.edit_text(get_text("err_internal_error", get_user_language(user)))
        await state.clear()
        await callback.answer()

@router.callback_query(F.data.startswith("team_demote_"))
async def team_demote(callback: CallbackQuery, user: User):
    try:
        lang = get_user_language(user)
        if not permission_service.is_super_admin(user.role):
            await callback.answer(get_text("err_no_permission", lang), show_alert=True)
            return

        target_id = int(callback.data.split("_")[2])
        # منع تخفيض الرتبة الذاتي + منع تخفيض super admin آخر —
        # الكود القديم يسمح بـ:
        #   1) super admin يخفض نفسه → يُفقد وصوله للوحة الإدارة
        #   2) super admin يخفض super admin آخر → حرب تراجع للثقة
        # كلاهما يُهدِّد سلسلة الثقة الإدارية.
        if target_id == user.telegram_id:
            return await callback.answer(
                get_text("adm_team_demote_self_denied", lang), show_alert=True)
        target_user = await user_service.get_user_by_telegram_id(target_id)
        if not target_user:
            return await callback.answer(get_text("adm_user_not_found", lang), show_alert=True)
        if permission_service.is_super_admin(target_user.role):
            return await callback.answer(
                get_text("adm_team_demote_super_denied", lang), show_alert=True)

        await permission_service.demote_user(target_id, user.telegram_id)
        await callback.answer(get_text("adm_team_demote_success", lang), show_alert=True)
        await show_team_menu(callback, user)
    except Exception as e:
        logger.error(f"Demotion error: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)), show_alert=True)
