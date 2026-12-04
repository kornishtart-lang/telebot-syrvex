# admin_settings.py — إعدادات لوحة الأدمن
# المرحلة 4 من خطة إعادة الهيكلة الجراحية
# منقول من: admin.py (admin_settings_main_menu وكل دوال الإعدادات والـ Force Join)

import logging
from aiogram import Router, F, Bot
from aiogram.types import CallbackQuery, Message, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.fsm.context import FSMContext

from database.models import User
from services.permission_service import permission_service
from services.settings_service import settings_service
from utils.translations import get_text, get_user_language
from utils.callback_factories import AdminMenuCallback, AdminSettingsCallback
from utils.keyboards import get_back_button
from .admin_states import AdminState

router = Router()
logger = logging.getLogger(__name__)


# ── Helpers ──────────────────────────────────────────────────────────────────

def _admin_settings_keyboard(lang: str, user: User):
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text=get_text("adm_settings_store_modes", lang), callback_data="adm_mode"))
    builder.row(InlineKeyboardButton(text=get_text("adm_settings_exchange_rate", lang), callback_data="adm_rate"))
    builder.row(InlineKeyboardButton(text=get_text("adm_settings_referral_commission", lang), callback_data="adm_referral_commission"))
    builder.row(InlineKeyboardButton(text=get_text("adm_settings_signup_bonus", lang), callback_data="adm_signup_bonus"))
    builder.row(InlineKeyboardButton(text=get_text("adm_settings_force_join", lang), callback_data="adm_force_join"))
    if permission_service.is_super_admin(user.role):
        builder.row(InlineKeyboardButton(text=get_text("adm_settings_support_id", lang), callback_data="adm_set_supp"))
        builder.row(InlineKeyboardButton(text=get_text("adm_settings_team", lang), callback_data="adm_team"))
    # [V12-PAYMENT-HUB] صف الدفع في الإعدادات يقود إلى **بوابة الدفع** نفسها
    # (لا لقائمة الطرق حصراً) — بابان (اللوحة الرئيسية والإعدادات) ووجهة
    # واحدة: كل إدارة الدفع (الطرق/المزوّدون/الحسابات/المفاتيح) في مكان
    # واحد بطلب المالك الحرفي 2026-12-04. الصف في البوابة نفسها أول أزرارها.
    builder.row(InlineKeyboardButton(text=get_text("adm_settings_payment_methods", lang),
                                      callback_data=AdminMenuCallback(action="tsa").pack()))
    builder.row(InlineKeyboardButton(text=get_text("btn_back", lang), callback_data=AdminMenuCallback(action="main").pack()))
    return builder


def _signup_recipient_labels(lang: str):
    return {
        "referrer": get_text("adm_signup_recipient_referrer", lang),
        "referred": get_text("adm_signup_recipient_referred", lang),
        "both":     get_text("adm_signup_recipient_both", lang),
    }


def _signup_bonus_keyboard(lang: str, referrer_bonus: int, referred_bonus: int, recipient_type: str, back_callback="adm_signup_bonus"):
    recipient_labels = _signup_recipient_labels(lang)
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("adm_signup_referrer_bonus_btn", lang, amount=referrer_bonus / 100),
        callback_data=AdminSettingsCallback(action="set_referrer_bonus").pack()
    ))
    builder.row(InlineKeyboardButton(
        text=get_text("adm_signup_referred_bonus_btn", lang, amount=referred_bonus / 100),
        callback_data=AdminSettingsCallback(action="set_referred_bonus").pack()
    ))
    builder.row(InlineKeyboardButton(
        text=get_text("adm_signup_recipient_btn", lang, recipient=recipient_labels.get(recipient_type, recipient_type)),
        callback_data=AdminSettingsCallback(action="set_recipient_type").pack()
    ))
    builder.row(InlineKeyboardButton(
        text=get_text("adm_back_btn", lang),
        callback_data=back_callback if isinstance(back_callback, str) else back_callback.pack()
    ))
    return builder


# ── الإعدادات الرئيسية ────────────────────────────────────────────────────────

@router.callback_query(AdminMenuCallback.filter(F.action == "settings"))
async def admin_settings_main_menu(callback: CallbackQuery, user: User,
                                   state: FSMContext = None):
    try:
        # [NAV-CAT v3.0 / المرحلة 5 — 5.12-ج/P-66] وجهة زر رجوع شاشة عمولة
        # الإحالة تمسح الحالة قبل العرض — كتابة «50» لاحقاً كانت تغيّر
        # العمولة فعلياً بعد «الإلغاء».
        if state is not None:
            from utils.state_hygiene import admin_cancel_clear
            await admin_cancel_clear(state)
        if not permission_service.has_permission(user.role, "manage_store"):
            return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
        lang = get_user_language(user)
        builder = _admin_settings_keyboard(lang, user)
        await callback.message.edit_text(get_text("adm_settings_title", lang), reply_markup=builder.as_markup(), parse_mode="HTML")
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in admin_settings: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


# ── عمولة الإحالة ─────────────────────────────────────────────────────────────

@router.callback_query(F.data == "adm_referral_commission")
async def admin_referral_commission_prompt(callback: CallbackQuery, state: FSMContext, user: User):
    try:
        if not permission_service.has_permission(user.role, "manage_store"):
            return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
        lang = get_user_language(user)
        current_percentage = await settings_service.get_referral_commission_percentage()
        await callback.message.edit_text(
            get_text("adm_referral_commission_prompt", lang).format(current_percentage=current_percentage),
            reply_markup=get_back_button(AdminMenuCallback(action="settings"), lang),
            parse_mode="HTML"
        )
        await state.set_state(AdminState.waiting_for_referral_commission_percentage)
        await callback.answer()
    except Exception as e:
        logger.error(f"خطأ في admin_referral_commission_prompt: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)), show_alert=True)


@router.message(AdminState.waiting_for_referral_commission_percentage)
async def admin_set_referral_commission_percentage(message: Message, state: FSMContext, user: User):
    try:
        if not permission_service.has_permission(user.role, "manage_store"):
            await message.answer(get_text("err_no_permission", get_user_language(user)))
            await state.clear()
            return
        lang = get_user_language(user)
        try:
            # [P3-V2 / AD-7 / AD-09-4] ملصق/صورة: message.text=None كان يرفع
            # TypeError لا يلتقطه except ValueError — الآن يُلتقط صراحة.
            new_percentage = int(message.text)
            if not (0 <= new_percentage <= 100):
                await message.answer(get_text("err_invalid_percentage", lang))
                return
        except (ValueError, TypeError):
            await message.answer(get_text("err_invalid_percentage", lang))
            return
        await settings_service.set_setting("referral_commission_percentage", str(new_percentage), admin_id=user.telegram_id)
        await message.answer(get_text("adm_referral_commission_updated", lang).format(new_percentage=new_percentage))
        await state.clear()
        text = get_text("adm_settings_title", lang)
        builder = _admin_settings_keyboard(lang, user)
        await message.answer(text, reply_markup=builder.as_markup(), parse_mode="HTML")
    except Exception as e:
        logger.error(f"خطأ في admin_set_referral_commission_percentage: {e}")
        await message.answer(get_text("err_internal_error", get_user_language(user)))
        await state.clear()


# ── مكافأة التسجيل ───────────────────────────────────────────────────────────

@router.callback_query(F.data == "adm_signup_bonus")
async def admin_signup_bonus_menu(callback: CallbackQuery, state: FSMContext, user: User):
    """[BLUEPRINT-UI] قائمة إعدادات مكافأة التسجيل"""
    if not permission_service.has_permission(user.role, "manage_store"):
        return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
    try:
        await state.clear()
        lang = get_user_language(user)
        referrer_bonus  = await settings_service.get_signup_bonus_cents()
        referred_bonus  = await settings_service.get_referral_new_user_bonus_cents()
        recipient_type  = await settings_service.get_referral_bonus_recipient()
        builder = _signup_bonus_keyboard(lang, referrer_bonus, referred_bonus, recipient_type, AdminMenuCallback(action="settings"))
        await callback.message.edit_text(
            get_text("adm_signup_bonus_menu_text", lang),
            reply_markup=builder.as_markup(),
            parse_mode="HTML"
        )
        await callback.answer()
    except Exception as e:
        logger.error(f"خطأ في admin_signup_bonus_menu: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


@router.callback_query(AdminSettingsCallback.filter(F.action == "set_referrer_bonus"))
async def admin_set_referrer_bonus_prompt(callback: CallbackQuery, state: FSMContext, user: User):
    if not permission_service.has_permission(user.role, "manage_store"):
        return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
    try:
        current = await settings_service.get_signup_bonus_cents()
        cancel_builder = InlineKeyboardBuilder()
        cancel_builder.row(InlineKeyboardButton(
            text=get_text("adm_cancel_btn", get_user_language(user)), callback_data="adm_signup_bonus"
        ))
        await callback.message.edit_text(
            get_text("adm_signup_bonus_current_referrer_prompt", get_user_language(user), cents=current, amount=current / 100),
            reply_markup=cancel_builder.as_markup(),
            parse_mode="HTML"
        )
        await state.set_state(AdminState.waiting_for_signup_bonus_referrer_amount)
        await callback.answer()
    except Exception as e:
        logger.error(f"خطأ في admin_set_referrer_bonus_prompt: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


@router.message(AdminState.waiting_for_signup_bonus_referrer_amount)
async def admin_set_referrer_bonus_amount(message: Message, state: FSMContext, user: User):
    # [FINAL-FIX MOD-005] فحص صلاحية in-handler.
    if not permission_service.has_permission(user.role, "manage_store"):
        await state.clear()
        return await message.answer(get_text("err_no_permission", get_user_language(user)))
    # حد أعلى لمكافأة التسجيل لمنع إدخال قيمة ضخمة عن طريق الخطأ
    # أو سوء استخدام (1M$ signup bonus). الحد = 100_000 cents = 1000$.
    MAX_SIGNUP_BONUS_CENTS = 100_000
    try:
        val = int(message.text.strip())
        if val < 0:
            await message.answer(get_text("adm_value_non_negative", get_user_language(user)))
            return
        if val > MAX_SIGNUP_BONUS_CENTS:
            await message.answer(
                get_text("adm_value_too_high", get_user_language(user), max=MAX_SIGNUP_BONUS_CENTS),
                parse_mode="HTML"
            )
            return
        await settings_service.set_setting("referral_signup_bonus_cents", str(val), admin_id=user.telegram_id)
        await message.answer(
            get_text("adm_signup_referrer_updated", get_user_language(user), cents=val, amount=val / 100),
            parse_mode="HTML"
        )
        await state.clear()
    except ValueError:
        await message.answer(get_text("adm_send_integer_only", get_user_language(user)))
    except Exception as e:
        logger.error(f"خطأ في admin_set_referrer_bonus_amount: {e}")
        await state.clear()


@router.callback_query(AdminSettingsCallback.filter(F.action == "set_referred_bonus"))
async def admin_set_referred_bonus_prompt(callback: CallbackQuery, state: FSMContext, user: User):
    if not permission_service.has_permission(user.role, "manage_store"):
        return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
    try:
        current = await settings_service.get_referral_new_user_bonus_cents()
        cancel_builder = InlineKeyboardBuilder()
        cancel_builder.row(InlineKeyboardButton(
            text=get_text("adm_cancel_btn", get_user_language(user)), callback_data="adm_signup_bonus"
        ))
        await callback.message.edit_text(
            get_text("adm_signup_bonus_current_referred_prompt", get_user_language(user), cents=current, amount=current / 100),
            reply_markup=cancel_builder.as_markup(),
            parse_mode="HTML"
        )
        await state.set_state(AdminState.waiting_for_signup_bonus_referred_amount)
        await callback.answer()
    except Exception as e:
        logger.error(f"خطأ في admin_set_referred_bonus_prompt: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


@router.message(AdminState.waiting_for_signup_bonus_referred_amount)
async def admin_set_referred_bonus_amount(message: Message, state: FSMContext, user: User):
    # [FINAL-FIX MOD-005] فحص صلاحية in-handler.
    if not permission_service.has_permission(user.role, "manage_store"):
        await state.clear()
        return await message.answer(get_text("err_no_permission", get_user_language(user)))
    # حد أعلى موحَّد لمكافأة المستخدم الجديد — نفس القيد.
    MAX_SIGNUP_BONUS_CENTS = 100_000
    try:
        val = int(message.text.strip())
        if val < 0:
            await message.answer(get_text("adm_value_non_negative", get_user_language(user)))
            return
        if val > MAX_SIGNUP_BONUS_CENTS:
            await message.answer(
                get_text("adm_value_too_high", get_user_language(user), max=MAX_SIGNUP_BONUS_CENTS),
                parse_mode="HTML"
            )
            return
        await settings_service.set_setting("referral_new_user_bonus_cents", str(val), admin_id=user.telegram_id)
        await message.answer(
            get_text("adm_signup_referred_updated", get_user_language(user), cents=val, amount=val / 100),
            parse_mode="HTML"
        )
        await state.clear()
    except ValueError:
        await message.answer(get_text("adm_send_integer_only", get_user_language(user)))
    except Exception as e:
        logger.error(f"خطأ في admin_set_referred_bonus_amount: {e}")
        await state.clear()


@router.callback_query(AdminSettingsCallback.filter(F.action == "set_recipient_type"))
async def admin_set_recipient_type_menu(callback: CallbackQuery, state: FSMContext, user: User):
    if not permission_service.has_permission(user.role, "manage_store"):
        return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
    try:
        current = await settings_service.get_referral_bonus_recipient()
        lang = get_user_language(user)
        builder = InlineKeyboardBuilder()
        labels = _signup_recipient_labels(lang)
        for val, label in [("referrer", labels["referrer"]), ("referred", labels["referred"]), ("both", labels["both"])]:
            check = "✅ " if current == val else ""
            builder.row(InlineKeyboardButton(
                text=f"{check}{label}",
                callback_data=AdminSettingsCallback(action="save_recipient_type", value=val).pack()
            ))
        builder.row(InlineKeyboardButton(
            text=get_text("adm_back_btn", lang), callback_data="adm_signup_bonus"
        ))
        current_label = labels.get(current, current)
        await callback.message.edit_text(
            get_text("adm_signup_recipient_title", lang) + "\n\n" +
            f"{get_text('adm_signup_recipient_current', lang)}: <b>{current_label}</b>",
            reply_markup=builder.as_markup(),
            parse_mode="HTML"
        )
        await callback.answer()
    except Exception as e:
        logger.error(f"خطأ في admin_set_recipient_type_menu: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


@router.callback_query(AdminSettingsCallback.filter(F.action == "save_recipient_type"))
async def admin_save_recipient_type(
    callback: CallbackQuery,
    callback_data: AdminSettingsCallback,
    state: FSMContext,
    user: User
):
    if not permission_service.has_permission(user.role, "manage_store"):
        return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
    try:
        lang = get_user_language(user)
        new_type = callback_data.value
        valid_types = {"referrer", "referred", "both"}
        if new_type not in valid_types:
            return await callback.answer(get_text("adm_invalid_value", lang), show_alert=True)
        await settings_service.set_setting("referral_bonus_recipient", new_type, admin_id=user.telegram_id)
        labels = _signup_recipient_labels(lang)
        await callback.answer(f"{get_text('adm_signup_recipient_updated', lang)}: {labels.get(new_type, new_type)}", show_alert=True)
        # إعادة تحميل قائمة مكافأة التسجيل
        referrer_bonus = await settings_service.get_signup_bonus_cents()
        referred_bonus = await settings_service.get_referral_new_user_bonus_cents()
        recipient_type = await settings_service.get_referral_bonus_recipient()
        builder = _signup_bonus_keyboard(lang, referrer_bonus, referred_bonus, recipient_type, AdminMenuCallback(action="settings"))
        await callback.message.edit_text(
            get_text("adm_signup_bonus_menu_text", lang),
            reply_markup=builder.as_markup(),
            parse_mode="HTML"
        )
    except Exception as e:
        logger.error(f"خطأ في admin_save_recipient_type: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


@router.message(AdminState.waiting_for_signup_bonus)
async def admin_set_signup_bonus(message: Message, state: FSMContext, user: User):
    """Legacy handler — للتوافق مع حالات FSM القديمة المعلّقة فقط"""
    # [FINAL-FIX MOD-005] فحص صلاحية in-handler.
    if not permission_service.has_permission(user.role, "manage_store"):
        await state.clear()
        return await message.answer(get_text("err_no_permission", get_user_language(user)))
    lang = get_user_language(user)
    try:
        val = int(message.text.strip())
        if val < 0:
            await message.answer(get_text("adm_value_non_negative", get_user_language(user)))
            return
        await settings_service.set_setting("referral_signup_bonus_cents", str(val), admin_id=user.telegram_id)
        await message.answer(
            get_text("adm_signup_bonus_updated_success", lang) +
            f" <b>{val} {get_text('adm_cents_unit', lang)} ({val / 100:.2f}$)</b>",
            parse_mode="HTML"
        )
        await state.clear()
    except ValueError:
        await message.answer(get_text("adm_send_integer_only", get_user_language(user)))


# ── Force Join ───────────────────────────────────────────────────────────────

@router.callback_query(F.data == "adm_force_join")
async def admin_force_join_menu(callback: CallbackQuery, user: User, bot: Bot,
                                 state: FSMContext = None):
    if not permission_service.has_permission(user.role, "manage_store"):
        return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
    # [NAV-CAT v3.0 / المرحلة 5 — 5.12-ج/P-66] وجهة زر إلغاء شاشة قناة
    # الانضمام تمسح الحالة قبل العرض.
    if state is not None:
        from utils.state_hygiene import admin_cancel_clear
        await admin_cancel_clear(state)
    lang = get_user_language(user)
    try:
        channel_id = await settings_service.get_required_channel_id()
        if channel_id:
            try:
                # [FORCE-JOIN-FIX] مرّر المعرف الرقمي كـ int (النص الرقمي
                # يُفسَّر كـ @username فيفشل get_chat) واحجز رابطاً صالحاً للعرض
                from middlewares.auth import _parse_channel_ref, _resolve_channel_join_url
                chat = await bot.get_chat(_parse_channel_ref(channel_id))
                channel_name = chat.title or channel_id
                channel_link = ""
                if getattr(chat, "username", None):
                    channel_link = f"https://t.me/{chat.username}"
                elif getattr(chat, "invite_link", None):
                    channel_link = chat.invite_link
                if not channel_link:
                    channel_link = await _resolve_channel_join_url(bot, channel_id)
                channel_line = (
                    f"{get_text('adm_force_join_channel_label', lang)}: "
                    f"<a href='{channel_link}'>{channel_name}</a>\n"
                    if channel_link and not channel_link.startswith("https://t.me/c/")
                    else f"{get_text('adm_force_join_channel_label', lang)}: <b>{channel_name}</b>\n"
                )
                status_text = (
                    f"{get_text('adm_force_join_title', lang)}\n\n"
                    f"{get_text('adm_force_join_active', lang)}\n"
                    f"{channel_line}"
                    f"{get_text('adm_force_join_id_label', lang)}: <code>{channel_id}</code>\n\n"
                    f"{get_text('adm_force_join_choose', lang)}"
                )
            except Exception:
                status_text = (
                    f"{get_text('adm_force_join_title', lang)}\n\n"
                    f"{get_text('adm_force_join_active', lang)}\n"
                    f"{get_text('adm_force_join_id_label', lang)}: <code>{channel_id}</code>\n"
                    f"{get_text('adm_force_join_fetch_error', lang)}\n\n"
                    f"{get_text('adm_force_join_choose', lang)}"
                )
        else:
            status_text = (
                f"{get_text('adm_force_join_title', lang)}\n\n"
                f"{get_text('adm_force_join_disabled_status', lang)}\n\n"
                f"{get_text('adm_force_join_choose', lang)}"
            )
        builder = InlineKeyboardBuilder()
        builder.row(InlineKeyboardButton(text=get_text("adm_force_join_change_btn", lang), callback_data="adm_force_join_set"))
        if channel_id:
            builder.row(InlineKeyboardButton(text=get_text("adm_force_join_disable_btn", lang), callback_data="adm_force_join_disable"))
        builder.row(InlineKeyboardButton(text=get_text("btn_back", lang), callback_data=AdminMenuCallback(action="settings").pack()))
        await callback.message.edit_text(status_text, reply_markup=builder.as_markup(), parse_mode="HTML", disable_web_page_preview=True)
        await callback.answer()
    except Exception as e:
        logger.error(f"خطأ في admin_force_join_menu: {e}", exc_info=True)
        await callback.answer(get_text("err_internal_error", lang), show_alert=True)


@router.callback_query(F.data == "adm_force_join_set")
async def admin_force_join_set_prompt(callback: CallbackQuery, state: FSMContext, user: User):
    if not permission_service.has_permission(user.role, "manage_store"):
        return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
    cancel_kb = InlineKeyboardBuilder()
    cancel_kb.row(InlineKeyboardButton(text=get_text("adm_cancel_btn", get_user_language(user)), callback_data="adm_force_join"))
    await callback.message.edit_text(
        get_text("adm_force_join_change_title", get_user_language(user)) + "\n\n" +
        get_text("adm_force_join_change_prompt", get_user_language(user)),
        reply_markup=cancel_kb.as_markup(),
        parse_mode="HTML"
    )
    await state.set_state(AdminState.waiting_for_force_join_channel)
    await callback.answer()


@router.message(AdminState.waiting_for_force_join_channel)
async def admin_force_join_save(message: Message, state: FSMContext, user: User, bot: Bot):
    if not permission_service.has_permission(user.role, "manage_store"):
        await state.clear()
        return await message.answer(get_text("err_no_permission", get_user_language(user)))
    channel_input = message.text.strip() if message.text else ""
    if not channel_input:
        return await message.answer(get_text("adm_force_join_empty", get_user_language(user)))

    # [FORCE-JOIN-FIX 2026-11-19] قبول الروابط الكاملة — الكود القديم كان
    # يقبل فقط @username أو -100… ويُلصق "@" بأي إدخال آخر، فأي رابط كامل
    # مثل https://t.me/mychannel كان يتحول إلى "@https://t.me/mychannel"
    # ويفشل get_chat — فتظهر رسالة الخطأ باستمرار مهما أرسل الأدمن.
    # الآن نطبّع: https://t.me/name / t.me/name / telegram.me/name / name / @name / -100xxx
    import re as _re
    _link_match = _re.search(
        r"(?:https?://)?(?:www\.)?(?:t(?:elegram)?\.(?:me|dog))/(.+)",
        channel_input,
        _re.IGNORECASE,
    )
    if _link_match:
        _link_part = _link_match.group(1).strip().rstrip("/")
        # روابط الدعوة الخاصة (+hash أو joinchat/hash) — لا يمكن حلها عبر
        # get_chat (تيليجرام يقبل فقط @username أو معرفاً رقمياً).
        if _link_part.startswith("+") or _link_part.lower().startswith("joinchat"):
            await state.clear()
            return await message.answer(
                get_text("adm_force_join_invite_link_hint", get_user_language(user)),
                parse_mode="HTML"
            )
        # خذ الجزء الأول فقط (يتجاهل /123 في روابط المنشورات وبارامترات ؟)
        _username_part = _link_part.split("/")[0].split("?")[0].strip()
        if not _username_part or _username_part.lower() == "c":
            await state.clear()
            return await message.answer(
                get_text("adm_force_join_access_error", get_user_language(user),
                         input=channel_input, details="رابط غير صالح"),
                parse_mode="HTML"
            )
        channel_input = "@" + _username_part.lstrip("@")
    elif not channel_input.startswith("@") and not channel_input.startswith("-"):
        channel_input = "@" + channel_input

    # [FORCE-JOIN-FIX] مرّر المعرف الرقمي كـ int — النص الرقمي يُفسَّر
    # كـ @username فيفشل get_chat بـ "chat not found".
    if channel_input.lstrip("-").isdigit():
        channel_input = int(channel_input)
    try:
        chat = await bot.get_chat(channel_input)
        bot_member = await bot.get_chat_member(chat.id, (await bot.get_me()).id)
        if bot_member.status not in ("administrator", "creator"):
            return await message.answer(get_text("adm_force_join_not_admin", get_user_language(user), name=chat.title), parse_mode="HTML")
        # حفظ chat.id الرقمي دائماً كـ string — الكود القديم
        # كان يفضّل @username إن وُجد، لكن username قد يتغيَّر في تيليجرام (يُحرَّر
        # ثم يُختار من جديد من مستخدم آخر)، فنخزّن معرّفاً عابراً للزمن. الـ username
        # نعرضه فقط للقراءة في UI الأدمن (chat.title أعلاه يخدم الغرض).
        channel_id_to_save = str(chat.id)
        channel_name = chat.title
        # [FORCE-JOIN-FIX] خزّن رابط انضمام صالح لاستخدامه في رسائل
        # "يجب الاشتراك" — المعرف الرقمي وحده يُنتج رابطاً مكسوراً
        # (https://t.me/-100… لا يفتح القناة أبداً).
        join_url = ""
        if getattr(chat, "username", None):
            join_url = f"https://t.me/{chat.username}"
        elif getattr(chat, "invite_link", None):
            join_url = chat.invite_link
        if not join_url:
            try:
                join_url = await bot.export_chat_invite_link(chat.id)
            except Exception:
                join_url = ""
    except Exception as e:
        return await message.answer(
            get_text("adm_force_join_access_error", get_user_language(user), input=channel_input, details=str(e)[:100]),
            parse_mode="HTML"
        )
    await settings_service.set_setting("required_channel_id", channel_id_to_save, admin_id=user.telegram_id)
    # [FORCE-JOIN-FIX] بلا admin_id — إعداد مُشتق من القناة نفسها، والتوثيق
    # الأصلي أعلاه يكفي
    await settings_service.set_setting("required_channel_join_url", join_url)
    await state.clear()
    lang = get_user_language(user)
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text=get_text("adm_force_join_manage_btn", lang), callback_data="adm_force_join"))
    builder.row(InlineKeyboardButton(text=get_text("btn_back", lang), callback_data=AdminMenuCallback(action="settings").pack()))
    await message.answer(
        get_text("adm_force_join_success_title", lang) + "\n\n" +
        get_text("adm_force_join_channel_info", lang, name=channel_name, id=channel_id_to_save),
        reply_markup=builder.as_markup(),
        parse_mode="HTML"
    )


@router.callback_query(F.data == "adm_force_join_disable")
async def admin_force_join_disable(callback: CallbackQuery, user: User):
    if not permission_service.has_permission(user.role, "manage_store"):
        return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
    await settings_service.set_setting("required_channel_id", "", admin_id=user.telegram_id)
    # [FORCE-JOIN-FIX] امسح رابط الانضمام المخزّن أيضاً — وإلا بقي رابطاً
    # يتيم لا يشير لإعداد مفعّل
    await settings_service.set_setting("required_channel_join_url", "")
    lang = get_user_language(user)
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text=get_text("adm_force_join_manage_btn", lang), callback_data="adm_force_join"))
    builder.row(InlineKeyboardButton(text=get_text("btn_back", lang), callback_data=AdminMenuCallback(action="settings").pack()))
    await callback.message.edit_text(get_text("adm_force_join_disabled_text", lang), reply_markup=builder.as_markup(), parse_mode="HTML")
    await callback.answer(get_text("adm_disabled_done", lang))
