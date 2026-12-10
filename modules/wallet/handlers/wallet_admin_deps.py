"""modules/wallet/handlers/wallet_admin_deps.py — معالجات اعتماد/رفض إيداعات
المحفظة القائمة [PLAN_TSA v2.0 / PHASE_15 — 15-ج-1/§6].

**نقل حرفي** من modules/wallet/handlers/wallet.py (الأسطر 263-613 من النسخة
الأصلية: admin_approve_start · adm_dep_cancel · admin_approve_custom_amount ·
admin_approve_fixed_confirm · admin_approve_cancel · admin_approve_fixed ·
admin_reject_deposit) **بلا أي تغيير سلوك** — عرف ADR-0003: wallet.py يعيد
تصدير كل رمز منتقل فبقاء كل مستورد قائم بلا تعديل.

هذه الأزرار هي نفسها «أزرار الحسم» التي تعمل على رسائل القناة النصية
للمسار التلقائي (D20: مسارات edit_caption ملفوفة بـ try/except مكبوت أصلاً
فلا كسر على الرسائل النصية — قرار D20 الصريح).
"""
import logging
from decimal import Decimal, InvalidOperation

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from database.constants import DepositStatus
from database.manager import db_manager
from services.notification_service import notification_service
from services.permission_service import permission_service
from services.settings_service import settings_service
from services.user_service import user_service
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


@router.callback_query(DepositAdminCallback.filter(F.action == "approve"))
async def admin_approve_start(callback: CallbackQuery, callback_data: DepositAdminCallback, user, state: FSMContext):
    """بدء عملية قبول الشحن من قبل الأدمن (طلب المبلغ النهائي)"""
    lang = get_user_language(user)
    try:
        if not permission_service.has_permission(user.role, 'manage_users'):
            return await callback.answer(get_text('err_no_permission', lang), show_alert=True)

        deposit_id = callback_data.deposit_id
        deposit = await wallet_service.get_pending_deposit(deposit_id)

        if not deposit or deposit.status != DepositStatus.PENDING:
            await callback.answer(get_text('wallet_deposit_not_found_or_processed', lang), show_alert=True)
            return

        if callback.message.chat.type in ["group", "supergroup", "channel"]:
            await callback.answer(get_text('wallet_no_custom_amount_in_channel', lang), show_alert=True)
            return

        # [BLUEPRINT-FIX-2.1] حفظ deposit_id في FSM لاستخدامه عند استلام المبلغ
        # [P3-V2 / F6 / M-05] طابع بدء للمهلة (5 دقائق) — الحالة كانت تلتهم
        # أي رقم يكتبه الأدمن لاحقاً في أي سياق بلا مخرج.
        import time as _time
        await state.update_data(pending_deposit_id=deposit_id,
                                pending_deposit_started_at=_time.monotonic())
        await state.set_state(AdminDepositApprovalState.waiting_for_custom_amount)

        from aiogram.types import InlineKeyboardButton as _IB
        from aiogram.utils.keyboard import InlineKeyboardBuilder as _IKB
        _kb = _IKB()
        _kb.row(_IB(text=get_text("btn_cancel", lang),
                    callback_data="adm_dep_cancel"))
        from decimal import Decimal as _Decimal
        await callback.message.answer(
            get_text('wallet_admin_enter_final_amount',
                     lang, original_amount=str(
                         _Decimal(deposit.amount_cents) / _Decimal(100)))
            + "\n" + get_text('wallet_admin_amount_timeout_note', lang),
            reply_markup=_kb.as_markup(),
        )
        await callback.answer()
    except Exception as e:
        logger.error("Error in admin_approve_start: " + str(e))
        await callback.answer(get_text('err_generic_short', lang))


@router.callback_query(F.data == "adm_dep_cancel")
async def admin_deposit_amount_cancel(callback: CallbackQuery, state: FSMContext, user):
    """[P3-V2 / F6 / M-05] إلغاء حالة «أدخل المبلغ النهائي» — مخرج صريح
    (كانت الحالة تلتهم أي رقم لاحق بلا زر إلغاء ولا مهلة)."""
    lang = get_user_language(user)
    await state.clear()
    await callback.message.edit_text(
        get_text('wallet_admin_amount_cancelled', lang))
    await callback.answer()


@router.message(AdminDepositApprovalState.waiting_for_custom_amount)
async def admin_approve_custom_amount(message: Message, state: FSMContext, user, bot: Bot):
    """[BLUEPRINT-FIX-2.1] معالجة المبلغ المخصص الذي أدخله الأدمن والموافقة على الإيداع"""
    admin_lang = get_user_language(user)
    lang = admin_lang  # للرسائل الموجهة للأدمن
    try:
        if not permission_service.has_permission(user.role, 'manage_users'):
            await state.clear()
            await message.answer(get_text('err_no_permission', lang))
            return

        fsm_data = await state.get_data()
        deposit_id = fsm_data.get("pending_deposit_id")
        if not deposit_id:
            await state.clear()
            await message.answer(get_text('err_generic_short', lang))
            return

        # [P3-V2 / F6 / M-05] مهلة 5 دقائق: رقمٌ كتبه الأدمن بعد نسيان
        # الموافقة المفتوحة كان يُطبَّق على الإيداع القديم — تنتهي الحالة
        # تلقائياً وبرسالة صريحة.
        import time as _time
        started_at = fsm_data.get("pending_deposit_started_at")
        if started_at is not None and                 (_time.monotonic() - float(started_at)) > 300:
            await state.clear()
            await message.answer(
                get_text('wallet_admin_amount_expired', lang))
            return

        # [P3-V2 / F6 / M-05] تحقق أن الرسالة رقمية: ملصق/صورة كانت تنفجر
        # AttributeError على message.text.replace.
        if not message.text:
            await message.answer(get_text('wallet_invalid_amount', lang))
            return

        try:
            custom_amount_usd = Decimal(message.text.replace('$', '').strip())
            # [P3-V2 / F6 / M-04] NaN/Infinity يجتازان المقارنات (فخ V2-10):
            if custom_amount_usd.is_nan() or custom_amount_usd.is_infinite():
                raise ValueError("NaN/Infinity")
            if custom_amount_usd <= 0:
                raise ValueError("Amount must be positive")
            # حد أعلى للموافقة اليدوية — الكود القديم بدون سقف,
            # فالأدمن يستطيع ائتمان $999,999,999 في موافقة واحدة عبر نص حر.
            # نُطبِّق نفس سقف MAX_DEPOSIT_APPROVAL_USD للمسار المخصص.
            MAX_DEPOSIT_APPROVAL_USD = Decimal("10000")  # mirror user-side MAX_DEPOSIT_USD
            if custom_amount_usd > MAX_DEPOSIT_APPROVAL_USD:
                await message.answer(
                    f"❌ الحد الأقصى للموافقة اليدوية هو {MAX_DEPOSIT_APPROVAL_USD}$."
                )
                return
            custom_amount_cents = int(custom_amount_usd * 100)
        except (ValueError, InvalidOperation):
            await message.answer(get_text('wallet_invalid_amount', lang))
            return

        deposit = await wallet_service.get_pending_deposit(deposit_id)
        if not deposit or deposit.status != DepositStatus.PENDING:
            await state.clear()
            await message.answer(get_text('wallet_deposit_not_found_or_processed', lang))
            return

        success, msg = await wallet_service.approve_deposit(
            deposit_id=deposit_id,
            final_amount_cents=custom_amount_cents,
            admin_id=user.telegram_id
        )

        await state.clear()

        if success:
            # [BLUEPRINT-FIX-2.3] عرض المبلغ بالعملة المحلية في إشعار القبول
            # [BUG-01-FIX] dollar_rate بمقياس ×100 → يجب القسمة على 100 للحصول على ل.س صحيحة
            dollar_rate = await settings_service.get_dollar_rate()
            local_amount = (Decimal(custom_amount_cents) / 100) * (Decimal(dollar_rate) / 100)

            await message.answer(
                get_text('wallet_deposit_approved_custom', lang,
                         deposit_id=deposit_id,
                         amount=custom_amount_cents / 100,
                         local_amount=local_amount),
                parse_mode="HTML"
            )
            # إشعار المستخدم
            target_user = await db_manager.get_user(deposit.user_id)
            from config.settings import DEFAULT_LANGUAGE
            user_lang = get_user_language(target_user) if target_user else DEFAULT_LANGUAGE
            await notification_service.notify_balance_change(
                bot, deposit.user_id, custom_amount_cents,
                reason=get_text('wallet_deposit_reason', user_lang, deposit_id=deposit_id),
                user_lang=user_lang  # HIGH-01: لغة المستخدم الفعلية لا لغة الأدمن
            )
            # [BLUEPRINT-FIX-2.1] توزيع عمولة الإحالة عند الموافقة المخصصة
            try:
                from services.referral_service import referral_service
                await referral_service.distribute_commission_on_deposit(
                    user_id=deposit.user_id,
                    deposit_id=deposit_id,
                    amount_cents=custom_amount_cents,
                    bot=bot
                )
            except Exception as ref_err:
                logger.warning(f"referral commission skipped after custom deposit approval: {ref_err}")
        else:
            await message.answer(get_text('err_failed_with_reason', lang, reason=str(msg)))
    except Exception as e:
        logger.error("Error in admin_approve_custom_amount: " + str(e))
        await state.clear()
        await message.answer(get_text('err_generic_short', lang))


@router.callback_query(DepositAdminCallback.filter(F.action == "approve_fixed_ask"))
async def admin_approve_fixed_confirm(callback: CallbackQuery, callback_data: DepositAdminCallback, user, bot: Bot):
    """[NAV-CAT v3.0 / المرحلة 5 — 5.16/P-72-أ] خطوة تأكيد ثانية قبل القبول
    بالمبلغ الأصلي — شاشة تعرض رقم الإيداع والمبلغ، وزر التنفيذ في صف
    وزر الإلغاء في صف مستقل (كان approve_fixed ينفذ فوراً من أول ضغطة)."""
    admin_lang = get_user_language(user)
    try:
        if not permission_service.has_permission(user.role, 'manage_users'):
            return await callback.answer(get_text('err_unauthorized', admin_lang), show_alert=True)
        deposit_id = callback_data.deposit_id
        deposit = await wallet_service.get_pending_deposit(deposit_id)
        if not deposit or deposit.status != DepositStatus.PENDING:
            return await callback.answer(get_text('wallet_deposit_not_found_or_processed', admin_lang), show_alert=True)
        amount_cents = deposit.amount_cents or 0

        builder = InlineKeyboardBuilder()
        builder.row(InlineKeyboardButton(
            text=get_text("adm_deposit_approve_fixed_confirm_btn", admin_lang),
            callback_data=DepositAdminCallback(
                action="approve_fixed", deposit_id=deposit_id,
                amount=amount_cents).pack()))
        builder.row(InlineKeyboardButton(
            text=get_text("btn_cancel", admin_lang),
            callback_data=DepositAdminCallback(
                action="approve_cancel", deposit_id=deposit_id).pack()))
        await callback.message.answer(
            get_text("adm_deposit_approve_fixed_confirm_text", admin_lang,
                     id=deposit_id, amount=amount_cents / 100),
            reply_markup=builder.as_markup(), parse_mode="HTML")
        await callback.answer()
    except Exception as e:
        logger.error("Error in admin_approve_fixed_confirm: " + str(e))
        await callback.answer(get_text('err_generic_short', admin_lang))


@router.callback_query(DepositAdminCallback.filter(F.action == "approve_cancel"))
async def admin_approve_cancel(callback: CallbackQuery, callback_data: DepositAdminCallback, user):
    """[NAV-CAT v3.0 / المرحلة 5 — 5.16] إلغاء شاشة تأكيد الاعتماد — لا
    يُعتمد شيء ويعاد عرض أزرار المراجعة الأصلية على رسالة الطلب نفسها."""
    admin_lang = get_user_language(user)
    try:
        if not permission_service.has_permission(user.role, 'manage_users'):
            return await callback.answer(get_text('err_unauthorized', admin_lang), show_alert=True)
        deposit_id = callback_data.deposit_id
        deposit = await wallet_service.get_pending_deposit(deposit_id)
        amount_cents = (deposit.amount_cents if deposit else 0) or 0
        await callback.message.edit_reply_markup(
            reply_markup=get_deposit_verification_keyboard(
                deposit_id, amount_cents, admin_lang,
                provider=str(getattr(deposit, "provider", "") or "")))
        await callback.answer(
            get_text("adm_deposit_approve_canceled", admin_lang))
    except Exception as e:
        logger.error("Error in admin_approve_cancel: " + str(e))
        await callback.answer(
            get_text("adm_deposit_approve_canceled", admin_lang))


@router.callback_query(DepositAdminCallback.filter(F.action == "approve_fixed"))
async def admin_approve_fixed(callback: CallbackQuery, callback_data: DepositAdminCallback, user, bot: Bot):
    """القبول بالمبلغ الأصلي المكتوب في الطلب — بعد خطوة التأكيد (5.16)"""
    admin_lang = get_user_language(user)
    lang = admin_lang  # للرسائل الموجهة للأدمن
    try:
        if not permission_service.has_permission(user.role, 'manage_users'):
            return await callback.answer(get_text('err_unauthorized', lang), show_alert=True)

        deposit_id = callback_data.deposit_id
        # لا تثق بالمبلغ من CallbackData — الأدمن يستطيع تعديل الـ callback
        # أو إرسال callback مخصص بمبلغ أكبر من المودع. نجلب المبلغ من DB ونُجاهِل callback_data.amount.
        deposit = await wallet_service.get_pending_deposit(deposit_id)
        if not deposit or deposit.status != DepositStatus.PENDING:
            return await callback.answer(get_text('wallet_deposit_not_found_or_processed', lang), show_alert=True)
        amount_cents = deposit.amount_cents  # ← نثق بقاعدة البيانات، لا بـ CallbackData

        if not amount_cents or amount_cents <= 0:
            await callback.answer(get_text('err_generic_short', lang), show_alert=True)
            return

        success, msg = await wallet_service.approve_deposit(
            deposit_id=deposit_id,
            final_amount_cents=amount_cents,
            admin_id=user.telegram_id
        )

        if success:
            deposit = await wallet_service.get_pending_deposit(deposit_id)
            await callback.answer(
                get_text('wallet_deposit_approved_success', lang, amount=str(amount_cents / 100)),
                show_alert=True
            )
            try:
                await callback.message.edit_caption(
                    caption=callback.message.caption + "\n\n" +
                            get_text('wallet_admin_approved_caption', lang, amount=str(amount_cents / 100)),
                    parse_mode="HTML"
                )
            except Exception as e:
                logger.debug(f"non-critical exception suppressed: {e}")

            if deposit:
                # [BLUEPRINT-FIX-2.3] إشعار المستخدم بالمبلغ + المعادل المحلي
                try:
                    dollar_rate = await settings_service.get_dollar_rate()
                    # [BUG-01-FIX] dollar_rate بمقياس ×100 → يجب القسمة على 100 للحصول على ل.س صحيحة
                    local_amount = (Decimal(amount_cents) / 100) * (Decimal(dollar_rate) / 100)
                    user_notify_msg = (
                        f"🎉 تم قبول طلب شحن رصيدك بنجاح!\n"
                        f"💰 المبلغ المضاف: <b>{amount_cents / 100:.2f}$</b> "
                        f"(<b>{local_amount:.2f} ل.س</b>)"
                    )
                    from services.notification_service import notification_service as ns
                    await ns.notify_user(bot, deposit.user_id, user_notify_msg)
                except Exception as e:
                    logger.debug(f"non-critical exception suppressed: {e}")
                target_user = await db_manager.get_user(deposit.user_id)
                from config.settings import DEFAULT_LANGUAGE
                user_lang = get_user_language(target_user) if target_user else DEFAULT_LANGUAGE
                await notification_service.notify_balance_change(
                    bot, deposit.user_id, amount_cents,
                    reason=get_text('wallet_deposit_reason', user_lang, deposit_id=deposit_id),
                    user_lang=user_lang  # HIGH-01: لغة المستخدم الفعلية لا لغة الأدمن
                )
                # إرسال إشعار عمولة الإحالة للمحيل إذا وُجد
                try:
                    from services.referral_service import referral_service
                    await referral_service.distribute_commission_on_deposit(
                        user_id=deposit.user_id,
                        deposit_id=deposit_id,
                        amount_cents=amount_cents,
                        bot=bot
                    )
                except Exception as ref_err:
                    logger.warning(f"referral notification skipped after deposit approval: {ref_err}")
        else:
            await callback.answer(
                get_text('err_failed_with_reason', lang, reason=str(msg)),
                show_alert=True
            )
    except Exception as e:
        logger.error("Error in admin_approve_fixed: " + str(e))
        await callback.answer(get_text('err_generic_short', lang))


@router.callback_query(DepositAdminCallback.filter(F.action == "reject"))
async def admin_reject_deposit(callback: CallbackQuery, callback_data: DepositAdminCallback, user, bot: Bot):
    """رفض طلب الشحن من قبل الأدمن"""
    lang = get_user_language(user)
    try:
        if not permission_service.has_permission(user.role, 'manage_users'):
            return await callback.answer(get_text('err_no_permission', lang), show_alert=True)

        deposit_id = callback_data.deposit_id
        deposit = await wallet_service.get_pending_deposit(deposit_id)

        if not deposit or deposit.status != DepositStatus.PENDING:
            await callback.answer(get_text('wallet_deposit_not_found_or_processed', lang), show_alert=True)
            return

        admin_lang = get_user_language(user)
        success, msg = await wallet_service.reject_deposit(
            deposit_id=deposit_id,
            admin_id=user.telegram_id,
            reason=get_text("wallet_reject_default_reason", admin_lang)
        )

        if success:
            await callback.answer(get_text("wallet_reject_success_alert", admin_lang), show_alert=True)
            try:
                await callback.message.edit_caption(
                    caption=callback.message.caption + f"\n\n❌ <b>{get_text('wallet_rejected_label', admin_lang)}</b>",
                    parse_mode="HTML"
                )
            except Exception as e:
                logger.debug(f"non-critical exception suppressed: {e}")

            # إرسال إشعار للمستخدم بالرفض
            if deposit:
                target_user = await user_service.get_user_by_telegram_id(deposit.user_id)
                target_lang = target_user.language if target_user and target_user.language else 'ar'
                reject_msg = get_text('wallet_deposit_rejected', target_lang, deposit_id=deposit_id, reason=get_text("wallet_reject_default_reason", target_lang))
                await notification_service.notify_user(bot, deposit.user_id, reject_msg)
        else:
            await callback.answer(get_text('err_generic_short', lang), show_alert=True)
    except Exception as e:
        logger.error("Error in admin_reject_deposit: " + str(e))
        await callback.answer(get_text('err_generic_short', lang))


# ── [V19/PHASE_1/D-1 — O-3] مسار «اعتماد برقم العملية» فُصل إلى
# wallet_admin_tx.py (حد الـ500 — عرف V10-SPLIT) ويربط راوتره هنا كي
# يبقى wallet.py مستورداً كما هو (ADR-0003 — لا تعديل مستورد قائم).
from modules.wallet.handlers import wallet_admin_tx  # noqa: E402
router.include_router(wallet_admin_tx.router)
