"""modules/wallet/handlers/wallet_admin_tx.py — [V19/PHASE_1/D-1 — O-3]
مسار «اعتماد برقم العملية» + «⏭ اعتماد بلا رقم (غير موصى به)».

فُصل من wallet_admin_deps.py احتراماً لحد الـ500 سطر (عرف V10-SPLIT —
نفس نمط admin_pay_balances) ويربط راوتره من هناك (ADR-0003).

يغلق ثقب B-2 في مساره الأخير المتبقي: اعتماد صف TSA (صورة/قرار) بلا
external_tx_id كان يسمح بتقديم نفس التحويل مرة ثانية تلقائياً فيقيّد
الرصيد مرتين («نفس العملية والرصيد مرتين» — بلاغ الميدان O-3).
"""
import logging
import re
from decimal import Decimal

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from database.constants import DepositStatus
from database.manager import db_manager
from services.permission_service import permission_service
from services.wallet_service import wallet_service
from modules.wallet.handlers.states import AdminDepositApprovalState
from utils.callback_factories import DepositAdminCallback
from utils.keyboards import get_deposit_verification_keyboard
from utils.translations import get_text

router = Router()
logger = logging.getLogger(__name__)


def get_user_language(user) -> str:
    from config.settings import DEFAULT_LANGUAGE
    return user.language if user and user.language else DEFAULT_LANGUAGE


# ══ [V19/PHASE_1/D-1 — O-3] مسار «اعتماد برقم العملية» + التخطي الصريح ═════
# يغلق ثقب B-2 في مساره الأخير المتبقي: اعتماد صف TSA (صورة/قرار) بلا
# external_tx_id كان يسمح بتقديم نفس التحويل مرة ثانية تلقائياً فيقيّد
# الرصيد مرتين («نفس العملية والرصيد مرتين» — بلاغ الميدان).

_TX_NUM_RE = re.compile(r"^[A-Za-z0-9]{4,64}$")


@router.callback_query(DepositAdminCallback.filter(F.action == "approve_tx_ask"))
async def admin_approve_tx_ask(callback: CallbackQuery, callback_data: DepositAdminCallback, user, state: FSMContext):
    """فتح FSM إدخال رقم العملية من الإيصال — يُقيّد external_tx_id عند
    الاعتماد فيبصر فحص الازدواج المسار الإداري (كان أعمى عنه)."""
    lang = get_user_language(user)
    try:
        if not permission_service.has_permission(user.role, 'manage_users'):
            return await callback.answer(get_text('err_no_permission', lang), show_alert=True)
        deposit = await wallet_service.get_pending_deposit(callback_data.deposit_id)
        if not deposit or deposit.status != DepositStatus.PENDING:
            return await callback.answer(
                get_text('wallet_deposit_not_found_or_processed', lang), show_alert=True)
        import time as _time
        await state.update_data(pending_tx_deposit_id=callback_data.deposit_id,
                                pending_tx_started_at=_time.monotonic())
        await state.set_state(AdminDepositApprovalState.waiting_for_tx_number)
        from aiogram.utils.keyboard import InlineKeyboardBuilder as _IKB
        from aiogram.types import InlineKeyboardButton as _IB
        _kb = _IKB()
        _kb.row(_IB(text=get_text("btn_cancel", lang), callback_data="adm_dep_cancel"))
        await callback.message.answer(
            get_text('adm_deposit_enter_tx_prompt', lang,
                     id=callback_data.deposit_id,
                     amount=str(Decimal(deposit.amount_cents or 0) / Decimal(100))),
            reply_markup=_kb.as_markup(), parse_mode="HTML")
        await callback.answer()
    except Exception as e:
        logger.error("Error in admin_approve_tx_ask: " + str(e))
        await callback.answer(get_text('err_generic_short', lang))


@router.message(AdminDepositApprovalState.waiting_for_tx_number)
async def admin_approve_tx_number(message: Message, state: FSMContext, user, bot: Bot):
    """تنفيذ الاعتماد برقم العملية الصريح — حصنات D-1 الثلاث داخل المستودع:
    رقم مقيّد بصف آخر → رفض «⚠️ مقيّدة أصلاً بالإيداع #N» (يكسر B-2 حتى
    لو أخطى الأدمن)، والرقم يُسجَّل في external_tx_id في نفس المطالبة."""
    lang = get_user_language(user)
    try:
        if not permission_service.has_permission(user.role, 'manage_users'):
            await state.clear()
            return await message.answer(get_text('err_no_permission', lang))

        data = await state.get_data()
        deposit_id = data.get("pending_tx_deposit_id")
        if not deposit_id:
            await state.clear()
            return await message.answer(get_text('err_generic_short', lang))

        import time as _time
        started_at = data.get("pending_tx_started_at")
        if started_at is not None and (_time.monotonic() - float(started_at)) > 300:
            await state.clear()
            return await message.answer(get_text('wallet_admin_amount_expired', lang))

        raw = (message.text or "").strip()
        if not message.text or not _TX_NUM_RE.match(raw):
            await message.answer(get_text('adm_deposit_tx_invalid', lang))
            return

        deposit = await wallet_service.get_pending_deposit(deposit_id)
        if not deposit or deposit.status != DepositStatus.PENDING:
            await state.clear()
            return await message.answer(get_text('wallet_deposit_not_found_or_processed', lang))

        amount_cents = int(deposit.amount_cents or 0)
        if amount_cents <= 0:
            await state.clear()
            return await message.answer(get_text('err_generic_short', lang))

        success, msg = await wallet_service.approve_deposit(
            deposit_id=deposit_id,
            final_amount_cents=amount_cents,
            admin_id=user.telegram_id,
            tx_ref=raw,
        )
        await state.clear()
        if not success:
            return await message.answer(get_text(
                'err_failed_with_reason', lang, reason=str(msg)))

        from services.notification_service import notification_service as _ns
        target_user = await db_manager.get_user(deposit.user_id)
        from config.settings import DEFAULT_LANGUAGE
        user_lang = get_user_language(target_user) if target_user else DEFAULT_LANGUAGE
        await _ns.notify_balance_change(
            bot, deposit.user_id, amount_cents,
            reason=get_text('wallet_deposit_reason', user_lang, deposit_id=deposit_id),
            user_lang=user_lang)
        try:
            from services.referral_service import referral_service
            await referral_service.distribute_commission_on_deposit(
                user_id=deposit.user_id, deposit_id=deposit_id,
                amount_cents=amount_cents, bot=bot)
        except Exception as ref_err:
            logger.warning(f"referral commission skipped after tx approval: {ref_err}")
        await message.answer(
            get_text('adm_deposit_tx_approved', lang, id=deposit_id, tx=raw),
            parse_mode="HTML")
    except Exception as e:
        logger.error("Error in admin_approve_tx_number: " + str(e))
        await state.clear()
        await message.answer(get_text('err_generic_short', lang))


@router.callback_query(DepositAdminCallback.filter(F.action == "approve_bare"))
async def admin_approve_bare(callback: CallbackQuery, callback_data: DepositAdminCallback, user, bot: Bot):
    """«⏭ اعتماد بلا رقم (غير موصى به)» — تخطٍّ صريح موثّق للأدمن:
    يقيّد المبلغ بلا external_tx_id (حصن الوحيد المتبقي لهذا الصف هو
    المطالبة الذرية) — يُستخدم للطرق البحتة بلا رقم كالحوالات المصرفية."""
    lang = get_user_language(user)
    try:
        if not permission_service.has_permission(user.role, 'manage_users'):
            return await callback.answer(get_text('err_no_permission', lang), show_alert=True)
        deposit = await wallet_service.get_pending_deposit(callback_data.deposit_id)
        if not deposit or deposit.status != DepositStatus.PENDING:
            return await callback.answer(
                get_text('wallet_deposit_not_found_or_processed', lang), show_alert=True)
        # المبلغ من DB لا من CallbackData (نفس عرف approve_fixed)
        amount_cents = int(deposit.amount_cents or 0)
        if amount_cents <= 0:
            return await callback.answer(get_text('err_generic_short', lang), show_alert=True)
        success, msg = await wallet_service.approve_deposit(
            deposit_id=callback_data.deposit_id,
            final_amount_cents=amount_cents,
            admin_id=user.telegram_id,
            allow_no_tx=True,
        )
        if not success:
            return await callback.answer(
                get_text('err_failed_with_reason', lang, reason=str(msg)), show_alert=True)
        await db_manager.add_audit_log(
            admin_id=user.telegram_id, action="DEPOSIT_APPROVED_BARE",
            target_type="DEPOSIT", target_id=str(callback_data.deposit_id),
            details="اعتماد بلا رقم عملية (تخطٍّ صريح غير موصى به)")
        await callback.answer(
            get_text('adm_deposit_bare_done', lang,
                     amount=str(amount_cents / 100)), show_alert=True)
        try:
            await callback.message.edit_reply_markup(
                reply_markup=get_deposit_verification_keyboard(
                    deposit.id, amount_cents, lang))
        except Exception as e:
            logger.debug(f"non-critical exception suppressed: {e}")
    except Exception as e:
        logger.error("Error in admin_approve_bare: " + str(e))
        await callback.answer(get_text('err_generic_short', lang))
