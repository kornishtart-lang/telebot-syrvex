

import logging
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation
from html import escape
from aiogram import Router, types, F
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.filters import StateFilter

from database.models import User
from config.settings import StoreMode
from services.settings_service import settings_service
from services.permission_service import permission_service
from utils.translations import get_text, get_user_language
from utils.callback_factories import AdminMenuCallback

router = Router()
logger = logging.getLogger(__name__)

# VULN-4.8: Whitelist of valid store_mode values.
# The spec suggested {"MANUAL", "MAINTENANCE", "AUTOMATIC"} but that was
# wrong — AUTO was deliberately removed from StoreMode via and
# AUTOMATIC belongs to ProductType (a different enum). The correct whitelist
# is the set of StoreMode class attributes: MANUAL / MAINTENANCE / EMERGENCY.
# Forging a callback like `adm_sm_DROP` would previously store "DROP" as
# the store_mode — corrupting business logic downstream (order_creation_service
# checks `str(store_mode).upper() == "MAINTENANCE"`). Now we reject any value
# not in the whitelist.
ALLOWED_STORE_MODES = {StoreMode.MANUAL, StoreMode.MAINTENANCE, StoreMode.EMERGENCY}

class DollarSettings(StatesGroup):
    waiting_for_rate = State()

class SupportSettings(StatesGroup):
    waiting_for_contact = State()

def get_modes_keyboard(current_mode: str, emergency_stop: bool, lang: str,
                       user_role: str = "SUPER_ADMIN"):
    # AUTO mode removed — no actual business logic behind it
    # [P3-V2 / AD-7 / AD-09-12] زر «إيقاف الطوارئ» يُعرض للأدمن العادي ثم
    # يُرفض دائماً (emergency_stop = SUPER_ADMIN حصراً) — يُخفى الآن عن غير
    # المصرح لهم أصلاً (لا زر يوهم ثم يرفض).
    rows = [
        [types.InlineKeyboardButton(text=f"{'✅ ' if current_mode == StoreMode.MANUAL else ''}🟡 {get_text('adm_mode_manual', lang)}", callback_data=f"adm_sm_{StoreMode.MANUAL}")],
        [types.InlineKeyboardButton(text=f"{'✅ ' if current_mode == StoreMode.MAINTENANCE else ''}🛠 {get_text('adm_mode_maintenance', lang)}", callback_data=f"adm_sm_{StoreMode.MAINTENANCE}")],
    ]
    if permission_service.has_permission(user_role, "emergency_stop"):
        rows.append([types.InlineKeyboardButton(
            text=get_text("adm_emergency_stop_on_btn", lang) if not emergency_stop else get_text("adm_emergency_stop_off_btn", lang),
            callback_data="adm_te"
        )])
    rows.append([types.InlineKeyboardButton(text=get_text("btn_back", lang), callback_data=AdminMenuCallback(action="settings").pack())])
    builder = types.InlineKeyboardMarkup(inline_keyboard=rows)
    return builder

@router.callback_query(F.data == "adm_mode")
async def show_store_modes(callback: types.CallbackQuery, user: User, **kwargs):
    if not permission_service.has_permission(user.role, "manage_store"):
        return await callback.answer(get_text("adm_settings_access_denied", get_user_language(user)), show_alert=True)

    lang = get_user_language(user)
    current_mode = await settings_service.get_setting("store_mode", StoreMode.MANUAL)
    emergency_stop = await settings_service.is_emergency_stop()
    
    status_text = get_text("adm_store_modes_text", lang, mode=current_mode, emergency=get_text("adm_enabled", lang) if emergency_stop else get_text("adm_disabled", lang))

    await callback.message.edit_text(status_text, reply_markup=get_modes_keyboard(current_mode, emergency_stop, lang, user.role), parse_mode="HTML")
    # [P3-V2 / AD-7 / AD-09-3] مسار النجاح كان لا يجيب الضغطة ← دوّار دائم.
    await callback.answer()

@router.callback_query(F.data.startswith("adm_sm_"))
async def set_mode(callback: types.CallbackQuery, user: User, **kwargs):
    if not permission_service.has_permission(user.role, "manage_store"):
        return await callback.answer(get_text("adm_mode_edit_denied", get_user_language(user)), show_alert=True)

    new_mode = callback.data.replace("adm_sm_", "")
    # VULN-4.8: callback_data is a forgeable packed string. Validate that
    # new_mode is in the allowed enum before persisting — otherwise an
    # attacker (or buggy client) could store an arbitrary string as
    # store_mode and corrupt downstream business logic.
    if new_mode not in ALLOWED_STORE_MODES:
        logger.warning(
            "Rejected invalid store_mode=%r (user=%s)",
            new_mode, user.telegram_id,
        )
        # [NAV-CAT v3.0 / المرحلة 5 — 5.20/P-75] نص صلب → مفتاح ترجمة.
        return await callback.answer(
            get_text("adm_mode_invalid_value", get_user_language(user)),
            show_alert=True)
    await settings_service.set_setting("store_mode", new_mode, admin_id=user.telegram_id)
    await callback.answer(get_text("adm_mode_changed", get_user_language(user), mode=new_mode))
    await show_store_modes(callback, user)

@router.callback_query(F.data == "adm_te")
async def toggle_emergency(callback: types.CallbackQuery, user: User, **kwargs):
    if not permission_service.has_permission(user.role, "emergency_stop"):
        return await callback.answer(get_text("adm_super_admin_only", get_user_language(user)), show_alert=True)

    current = await settings_service.is_emergency_stop()
    new_val = not current
    await settings_service.set_setting("emergency_stop", str(new_val).lower(), admin_id=user.telegram_id)
    
    msg = get_text("adm_emergency_enabled", get_user_language(user)) if new_val else get_text("adm_emergency_disabled", get_user_language(user))
    await callback.answer(msg, show_alert=True)
    await show_store_modes(callback, user)

@router.callback_query(F.data == "adm_rate")
async def dollar_settings_main(callback: types.CallbackQuery, user: User, state: FSMContext, **kwargs):
    if not permission_service.has_permission(user.role, "manage_store"):
        return await callback.answer(get_text("adm_financial_settings_denied", get_user_language(user)), show_alert=True)

    await state.clear()
    lang = get_user_language(user)
    rate_cents = await settings_service.get_dollar_rate()
    
    text = get_text("adm_dollar_settings_text", lang, rate=rate_cents/100)
    
    builder = types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(text=get_text("adm_edit_rate_btn", lang), callback_data="adm_sr")],
        [types.InlineKeyboardButton(text=get_text("btn_back", lang), callback_data=AdminMenuCallback(action="settings").pack())]
    ])
    
    await callback.message.edit_text(text, reply_markup=builder, parse_mode="HTML")
    # [P3-V2 / AD-7 / AD-09-3] مسار النجاح كان لا يجيب الضغطة.
    await callback.answer()

@router.callback_query(F.data == "adm_sr")
async def set_rate_start(callback: types.CallbackQuery, state: FSMContext, user: User, **kwargs):

    if not permission_service.has_permission(user.role, "manage_store"):
        return await callback.answer(get_text("adm_settings_edit_denied", get_user_language(user)), show_alert=True)

    await state.set_state(DollarSettings.waiting_for_rate)
    builder = types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(text=get_text("btn_cancel", get_user_language(user)), callback_data="adm_rate")]
    ])
    await callback.message.edit_text(get_text("adm_rate_prompt", get_user_language(user)), reply_markup=builder, parse_mode="HTML")
    # [P3-V2 / AD-7 / AD-09-3] مسار النجاح كان لا يجيب الضغطة.
    await callback.answer()

@router.message(F.text, StateFilter(DollarSettings.waiting_for_rate))
async def set_rate_finish(message: types.Message, state: FSMContext, user: User, **kwargs):

    if not permission_service.has_permission(user.role, "manage_store"):
        await message.answer(get_text("adm_settings_edit_denied", get_user_language(user)))
        await state.clear()
        return

    try:
        new_rate_str = message.text.strip().replace(",", ".")
        new_rate_decimal = Decimal(new_rate_str).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        if new_rate_decimal <= 0 or new_rate_decimal > 1000000:
            return await message.answer(get_text("adm_rate_range_error", get_user_language(user)))

        new_rate_cents = int(new_rate_decimal * 100)
        await settings_service.set_setting("dollar_rate", str(new_rate_cents), admin_id=user.telegram_id)

        await state.clear()
        await message.answer(get_text("adm_rate_updated", get_user_language(user), rate=new_rate_decimal))

    except (ValueError, InvalidOperation):
        await message.answer(get_text("adm_rate_invalid", get_user_language(user)))
    except Exception as e:
        logger.error(f"Error in set_rate_finish: {e}")
        await message.answer(get_text("adm_rate_update_error", get_user_language(user)))

@router.callback_query(F.data == "adm_set_supp")
async def support_settings_main(callback: types.CallbackQuery, user: User, state: FSMContext, **kwargs):
    if not permission_service.is_super_admin(user.role):
        return await callback.answer(get_text("adm_super_admin_only", get_user_language(user)), show_alert=True)
        
    await state.clear()
    lang = get_user_language(user)
    current_contact = await settings_service.get_support_contact()
    
    text = get_text("adm_support_settings_text", lang, contact=current_contact)
    
    builder = types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(text=get_text("adm_edit_support_btn", lang), callback_data="adm_supp_edit")],
        [types.InlineKeyboardButton(text=get_text("btn_back", lang), callback_data=AdminMenuCallback(action="settings").pack())]
    ])
    
    await callback.message.edit_text(text, reply_markup=builder, parse_mode="HTML")
    # [P3-V2 / AD-7 / AD-09-3] مسار النجاح كان لا يجيب الضغطة.
    await callback.answer()

@router.callback_query(F.data == "adm_supp_edit")
async def set_support_start(callback: types.CallbackQuery, state: FSMContext, user: User, **kwargs):

    if not permission_service.is_super_admin(user.role):
        return await callback.answer(get_text("adm_support_edit_denied", get_user_language(user)), show_alert=True)

    await state.set_state(SupportSettings.waiting_for_contact)
    builder = types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(text=get_text("btn_cancel", get_user_language(user)), callback_data="adm_set_supp")]
    ])
    await callback.message.edit_text(get_text("adm_support_prompt", get_user_language(user)), reply_markup=builder, parse_mode="HTML")
    # [P3-V2 / AD-7 / AD-09-3] مسار النجاح كان لا يجيب الضغطة.
    await callback.answer()

@router.message(F.text, StateFilter(SupportSettings.waiting_for_contact))
async def set_support_finish(message: types.Message, state: FSMContext, user: User, **kwargs):

    if not permission_service.is_super_admin(user.role):
        await message.answer(get_text("adm_support_edit_denied", get_user_language(user)))
        await state.clear()
        return

    new_contact = message.text.strip()
    
    if not (new_contact.startswith("@") or new_contact.startswith("http")):
        return await message.answer(get_text("adm_support_invalid", get_user_language(user)))

    await settings_service.set_setting("support_contact", new_contact, admin_id=user.telegram_id)
    await state.clear()
    await message.answer(get_text("adm_support_updated", get_user_language(user), contact=escape(new_contact)))
