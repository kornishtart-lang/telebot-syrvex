"""
modules/admin/handlers/admin_broadcast.py — Broadcast handler.


Hardening:
  1. ADMIN+ only (enforced by permission_service after VULN-6.14 fix that
     flipped ADMIN.broadcast=True and OPERATOR.broadcast=False).
  2. Message length cap (4096 chars for text, 1024 for caption) — verified
     BEFORE the broadcast task starts, so admins get immediate feedback.
  3. Dry-run / preview mode — admin can preview the broadcast to themselves
     without sending to any users.
  4. Refuses to start a new broadcast if one is already running.
"""
from utils.callback_factories import AdminMenuCallback
import logging
from aiogram import Router, types, F, Bot
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

from database.models import User
from services.permission_service import permission_service
from services.broadcast_service import broadcast_service, BROADCAST_MAX_LENGTH, BROADCAST_CAPTION_MAX_LENGTH
from utils.translations import get_text, get_user_language

router = Router()
logger = logging.getLogger(__name__)

class BroadcastStates(StatesGroup):
    waiting_for_message = State()
    confirming = State()


# [P3-V2 / AD-7 / AD-09-13] الديكوريتور الميت أُزيل: لا مصدر يصدر الكولباك
# الحرفي «adm_brdcst» (المدخل الحي: AdminMenuCallback(action="broadcast")
# في admin.py الذي يستدعي start_broadcast من هنا).
async def start_broadcast(callback: types.CallbackQuery, state: FSMContext, user: User):
    try:
        # VULN-6.14: ADMIN+ only — OPERATOR was previously able to broadcast
        if not permission_service.has_permission(user.role, "broadcast"):
            await callback.answer(get_text("adm_broadcast_no_permission", get_user_language(user)), show_alert=True)
            return

        # [BLUEPRINT-FIX-3.2] إضافة زر إلغاء يعود للقائمة الرئيسية
        cancel_kb = types.InlineKeyboardMarkup(inline_keyboard=[
            [types.InlineKeyboardButton(
                text=get_text("btn_cancel", get_user_language(user)),
                callback_data=AdminMenuCallback(action="main").pack()
            )]
        ])
        await state.set_state(BroadcastStates.waiting_for_message)
        lang = get_user_language(user)
        await callback.message.edit_text(
            get_text("adm_broadcast_prompt", lang),
            parse_mode="HTML",
            reply_markup=cancel_kb
        )
        # [P3-V2 / AD-7 / AD-09-3] مسار النجاح كان لا يجيب الضغطة ← دوّار دائم.
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in start_broadcast: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


@router.message(BroadcastStates.waiting_for_message)
async def process_broadcast_message(message: types.Message, state: FSMContext, user: User):
    try:
        # VULN-6.14: ADMIN+ only
        if not permission_service.has_permission(user.role, "broadcast"):
            await message.answer(get_text("adm_broadcast_no_permission_full", get_user_language(user)))
            await state.clear()
            return

        # VULN-6.14: Length cap — Telegram text limit is 4096 chars, caption 1024.
        # Check BOTH based on whether the admin sent a text or a media message.
        # [NAV-CAT v3.0 / المرحلة 5 — 5.20/P-75] النصوص الصلبة → مفاتيح.
        if message.text and len(message.text) > BROADCAST_MAX_LENGTH:
            await message.answer(
                get_text("adm_broadcast_text_too_long",
                         get_user_language(user),
                         current=len(message.text), max=BROADCAST_MAX_LENGTH)
            )
            return  # Don't clear state — let admin retry with shorter text
        if message.caption and len(message.caption) > BROADCAST_CAPTION_MAX_LENGTH:
            await message.answer(
                get_text("adm_broadcast_caption_too_long",
                         get_user_language(user),
                         current=len(message.caption),
                         max=BROADCAST_CAPTION_MAX_LENGTH)
            )
            return

        await state.update_data(broadcast_message=message.model_dump_json())
        await state.set_state(BroadcastStates.confirming)

        # VULN-6.14: Add a "preview" button alongside confirm/cancel
        builder = types.InlineKeyboardMarkup(inline_keyboard=[
            [types.InlineKeyboardButton(
                text=get_text("adm_broadcast_confirm_btn", get_user_language(user)),
                callback_data="confirm_broadcast"
            )],
            [types.InlineKeyboardButton(
                text=get_text("adm_broadcast_preview_btn",
                              get_user_language(user)),
                callback_data="preview_broadcast"
            )],
            [types.InlineKeyboardButton(
                text=get_text("btn_cancel", get_user_language(user)),
                callback_data=AdminMenuCallback(action="main").pack()
            )]
        ])

        await message.answer(
            get_text("adm_broadcast_confirm_text", get_user_language(user)),
            parse_mode="HTML",
            reply_markup=builder
        )
    except Exception as e:
        logger.error(f"Error in process_broadcast_message: {e}")
        await message.answer(get_text("adm_broadcast_process_error", get_user_language(user)))
        await state.clear()


# VULN-6.14: New preview handler — sends the broadcast to admin only
@router.callback_query(F.data == "preview_broadcast")
async def preview_broadcast_cb(callback: types.CallbackQuery, state: FSMContext, user: User, bot: Bot):
    try:
        if not permission_service.has_permission(user.role, "broadcast"):
            await callback.answer(get_text("adm_broadcast_no_permission", get_user_language(user)), show_alert=True)
            return

        data = await state.get_data()
        msg_json = data.get('broadcast_message')
        if not msg_json:
            await callback.answer(
                get_text("adm_broadcast_no_message", get_user_language(user)),
                show_alert=True)
            return

        # VULN-6.14: Send preview to admin only — no users contacted
        await callback.answer(
            get_text("adm_broadcast_preview_sending",
                     get_user_language(user)), show_alert=False)
        ok = await broadcast_service.preview_broadcast(bot, user.telegram_id, msg_json)
        if ok:
            await callback.message.answer(
                get_text("adm_broadcast_preview_done",
                         get_user_language(user)),
                parse_mode="HTML")
        else:
            await callback.message.answer(
                get_text("adm_broadcast_preview_failed",
                         get_user_language(user)))
    except Exception as e:
        logger.error(f"Error in preview_broadcast_cb: {e}")
        await callback.answer(
            get_text("adm_broadcast_preview_error",
                     get_user_language(user)), show_alert=True)


@router.callback_query(F.data == "confirm_broadcast")
async def confirm_broadcast_cb(callback: types.CallbackQuery, state: FSMContext, user: User, bot: Bot):
    try:
        # VULN-6.14: ADMIN+ only
        if not permission_service.has_permission(user.role, "broadcast"):
            await callback.answer(get_text("adm_broadcast_launch_denied", get_user_language(user)), show_alert=True)
            return

        # VULN-6.14: Refuse if another broadcast is running
        if broadcast_service.is_broadcasting:
            await callback.answer(
                get_text("adm_broadcast_already_running",
                         get_user_language(user)),
                show_alert=True
            )
            return

        data = await state.get_data()
        msg_json = data.get('broadcast_message')

        if not msg_json:
            await callback.answer(get_text("adm_broadcast_bad_data", get_user_language(user)))
            return

        # التحقق من بنية msg_json قبل تشغيل البث —
        # الكود القديم كان يُمرِّر JSON تالف لـ run_broadcast فيُفشل في أول copy_message
        # بعد إهدار دورة على آلاف المستخدمين. الآن نتحقق من وجود chat.id و message_id.
        import json as _json
        try:
            parsed = _json.loads(msg_json)
        except (ValueError, TypeError) as json_err:
            logger.warning(f"[MOD-018] broadcast msg_json غير قابل للparse: {json_err}")
            await callback.answer(
                get_text("adm_broadcast_invalid_json", get_user_language(user)),
                show_alert=True
            )
            return

        if not isinstance(parsed, dict):
            await callback.answer(
                get_text("adm_broadcast_invalid_json", get_user_language(user)),
                show_alert=True
            )
            return

        chat_block = parsed.get("chat")
        if not isinstance(chat_block, dict) or "id" not in chat_block:
            await callback.answer(
                get_text("adm_broadcast_invalid_json", get_user_language(user)),
                show_alert=True
            )
            return

        if "message_id" not in parsed:
            await callback.answer(
                get_text("adm_broadcast_invalid_json", get_user_language(user)),
                show_alert=True
            )
            return

        # VULN-6.14: Final length re-check (admin may have edited via FSM)
        text = parsed.get("text") or ""
        caption = parsed.get("caption") or ""
        _lang = get_user_language(user)
        if len(text) > BROADCAST_MAX_LENGTH:
            await callback.answer(
                get_text("adm_broadcast_text_len_alert", _lang,
                         current=len(text), max=BROADCAST_MAX_LENGTH),
                show_alert=True
            )
            return
        if len(caption) > BROADCAST_CAPTION_MAX_LENGTH:
            await callback.answer(
                get_text("adm_broadcast_caption_len_alert", _lang,
                         current=len(caption),
                         max=BROADCAST_CAPTION_MAX_LENGTH),
                show_alert=True
            )
            return

        broadcast_service.start_broadcast_task(bot, user.telegram_id, msg_json)

        await state.clear()
        lang = get_user_language(user)
        await callback.message.edit_text(
            get_text("adm_broadcast_started_text", lang),
            parse_mode="HTML"
        )
    except Exception as e:
        logger.error(f"Error in confirm_broadcast_cb: {e}")
        await callback.answer(get_text("adm_broadcast_launch_error", get_user_language(user)))
        await state.clear()
