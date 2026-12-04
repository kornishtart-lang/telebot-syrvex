"""services/deposit_crypto_service.py — فرز webhook الكريبتو
[PLAN_TSA v2.0 / PHASE_16 — 16-5 — فصل من deposit_auto_service.py احتراماً
لحد الـ500 سطر (الخط الأحمر 9 — «أي وظيفة جديدة لا تدخل ميزانية ملف قائم
→ ملف جديد في موديولها»)].

العقد المثبت §11 محفوظ: ``deposit_auto_service.apply_crypto_webhook`` يُعاد
تصديره من هنا بنفس كائن الدالة (عرف ADR-0003).
"""
from __future__ import annotations

import logging
from decimal import ROUND_HALF_UP, Decimal

from services.deposit_auto_service import (
    OUTCOME_COMPLETED,
    OUTCOME_DUP,
    OUTCOME_ERROR,
    _after_commit,
    AutoVerifyResult,
)
from utils.security import esc
from utils.translations import get_text

logger = logging.getLogger(__name__)

# ── [PHASE_16 / 16-5] الكريبتو — خريطة §5-ج ─────────────────────────────────

CRYPTO_STATUS_PAID = "Paid"
CRYPTO_STATUS_PAYING = "Paying"
CRYPTO_STATUS_UNDERPAID = "Underpaid"
CRYPTO_STATUS_MANUAL_ACCEPT = "Manual_accept"
CRYPTO_STATUS_REFUNDED = "Refunded"


async def apply_crypto_webhook(
    deposit, status: str, received_amount_text: str,
    track_id: str, bot=None,
) -> AutoVerifyResult:
    """[POLICY:fail-closed] [16-5] فرز حالة webhook الكريبتو — القيد دائماً
    على received_amount (وليس amount — بند المواصفة CRITICAL §4.3) بنفس
    عقد D7 الذري مع external_tx_id=track_id + fx_rate_used="USDT 1:1"."""
    from database.manager import db_manager
    from decimal import InvalidOperation as _IO
    result = AutoVerifyResult(
        outcome=OUTCOME_ERROR, deposit_id=getattr(deposit, "id", None),
        tx_id=track_id, currency="USDT", raw_amount_text=received_amount_text)
    try:
        received = Decimal(str(received_amount_text))
    except (_IO, TypeError, ValueError):
        received = None
    status = (status or "").strip()

    if status == CRYPTO_STATUS_PAYING:
        result.outcome = "PAYING"           # إبقاء PENDING + إشعار المستخدم
        return result
    if status in (CRYPTO_STATUS_PAID, CRYPTO_STATUS_MANUAL_ACCEPT):
        if received is None:
            logger.error("TSA: Paying بحقل received غير قابل للتحليل (%r) — "
                         "لا قيد", received_amount_text)
            result.outcome = OUTCOME_ERROR
            return result
        cents = int((received * Decimal("100")).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP))
        success, msg = await db_manager.complete_auto_verified_deposit(
            deposit_id=deposit.id, final_amount_cents=cents,
            provider="tsa_crypto", tx_id=track_id,
            raw_amount_text=str(received)[:32], fx_rate_used="USDT 1:1")
        if success:
            from database.manager import db_manager as _dbm
            await _dbm.add_audit_log(
                admin_id=None, action="TSA_WEBHOOK_CREDITED",
                target_type="DEPOSIT", target_id=str(deposit.id),
                details=f"USDT webhook {status}: {cents} سنت (received)")
            result.outcome = OUTCOME_COMPLETED
            result.final_cents = cents
            result.verified = True
            await _after_commit(deposit, track_id, result, bot)
        else:
            result.outcome = OUTCOME_DUP    # idempotent — خسر السباق سليماً
        return result
    if status == CRYPTO_STATUS_UNDERPAID:
        # لا قيد + تنبيه CRITICAL (ADR-0013) + إبقاء PENDING — Manual_accept
        # من لوحة TSA أو رفض (قرار مشغّل)
        result.outcome = "UNDERPAID"
        await _alert_underpaid(deposit, received_amount_text, track_id, bot)
        return result
    if status == CRYPTO_STATUS_REFUNDED:
        ok = await db_manager.reject_deposit_system(
            deposit.id, "tsa_crypto_refunded")
        result.outcome = "REFUNDED" if ok else OUTCOME_ERROR
        return result
    # حالة غير معروفة → لا قيد (fail-closed — المراقب/الإداري يحسم)
    logger.warning("TSA: حالة webhook كريبتو غير معروفة: %s", status)
    return result


async def _alert_underpaid(deposit, received_text: str, track_id: str, bot) -> None:
    """[F-13 / ADR-0013] تنبيه CRITICAL للدفعة الناقصة + قائمة اللوحة."""
    from database.manager import db_manager
    await db_manager.mark_deposit_queue_reason(
        deposit.id, f"UNDERPAID|received={received_text}|track={track_id}")
    if bot is None:
        return
    try:
        from services.notification_service import notification_service
        from services.notifications._state import NotificationPriority
        await notification_service.notify_admins(
            bot,
            get_text("tsa_crypto_underpaid_admin", "ar",
                     id=deposit.id, received=str(received_text),
                     required=f"{int(deposit.amount_cents or 0) / 100:.2f}",
                     track_id=esc(str(track_id)[:64])),
            priority=NotificationPriority.CRITICAL)
    except Exception as exc:
        logger.error("TSA: فشل تنبيه الدفعة الناقصة: %s", exc)
