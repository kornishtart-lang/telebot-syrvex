"""services/payout_service.py — مسار السحب الذري الكامل
[PLAN_TSA v2.0 / PHASE_18 — 18-هـ / ADR-0025].

العقد (خريطة 18-هـ حرفياً):
  [1] فحوص الرحلة (بلا معاملة): الطوارئ (الخط الأحمر 19) · payout_enabled ·
      تبريد {cooldown}س بين آخر إيداع مكتمل والسحب (E6) · الحد اليومي (E7 —
      مجموع الطلبات غير المرفوضة) · الحد الأدنى · تنسيق الوجهة (E11)
  [2] resolve شام (خارج المعاملة — E9): الاسم يُحل قبل التأكيد
  [3] المعاملة (E3 — hold-at-request): قفل User → update_balance(-cents,
      WITHDRAWAL) → INSERT صف PENDING → commit → transfer خارجها (CORE-020)
  [4] رد ناجح → COMPLETED + tx_ref + إشعارات (E14) — بنافذة الموافقة
      اليدوية (E8) يبقى PENDING حتى اعتماد الأدمن
  [5] فشل معلوم → استرداد فوري E4 · انقطاع/غير معلوم → E5: PROCESSING +
      CRITICAL + لا retry آلي أبداً — الحسم بـ find_outgoing_tx (18-ح)
  [6] رفض أدمن → REJECTED + استرداد E4 + إشعار المستخدم

ترتيب الأقفال: السحب يقفل User أولاً — لا تعارض AB-BA مع C-2 (المساران لا
يتقاسمان صفاً: الإيداع deposit→user والسحب user→insert — E3).
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from services.settings_service import settings_service
from services.tsa_errors import TsaTransientError, TsaUpstreamError
from utils.security import esc
from utils.translations import get_text

logger = logging.getLogger(__name__)

# نتائج الرحلة
PO_OK = "OK"                             # قُبِل (PENDING بنافذة الموافقة)
PO_COMPLETED = "COMPLETED"               # نُفِّذ وحُوِّل (+ tx_ref)
PO_PENDING_APPROVAL = "PENDING_APPROVAL" # E8: نافذة الموافقة اليدوية
PO_FAILED_REFUNDED = "FAILED_REFUNDED"   # E4: فشل معلوم + استرداد فوري
PO_PROCESSING = "PROCESSING"             # E5: مجهولة — لا retry آلي أبداً
PO_REJECTED = "REJECTED"                 # [6] رفض أدمن + استرداد
PO_COOLDOWN = "COOLDOWN"                 # E6: تبريد الإيداع→السحب
PO_DAILY_LIMIT = "DAILY_LIMIT"           # E7
PO_MIN = "MIN"                           # الحد الأدنى
PO_NOT_ENABLED = "NOT_ENABLED"
PO_INVALID_DEST = "INVALID_DEST"         # E11
PO_RESOLVE_FAILED = "RESOLVE_FAILED"     # E9
PO_INSUFFICIENT = "INSUFFICIENT"
PO_ALREADY = "ALREADY"                   # الصف ليس PENDING

# E11: تنسيق الوجهة
_SYRIATEL_GSM_RE = re.compile(r"^09\d{8}$")
_SHAM_ADDRESS_RE = re.compile(r"^[A-Za-z0-9]{8,64}$")

PAYOUT_STALE_MINUTES = 10             # 18-ح: كاشف العالق
PAYOUT_CONCURRENCY = 3                # Semaphore(3) في المعالج


@dataclass
class PayoutResult:
    outcome: str
    wd_id: Optional[int] = None
    tx_ref: Optional[str] = None
    resolved_name: Optional[str] = None
    detail: Optional[str] = None
    recharge: Optional[object] = None  # TsaRechargeResult (للشحن)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def _audit(action: str, wd_id: int, details: str,
                 admin_id: Optional[int] = None) -> None:
    from database.manager import db_manager
    await db_manager.add_audit_log(
        admin_id=admin_id, action=action, target_type="WITHDRAWAL",
        target_id=str(wd_id), details=details)


async def _notify_user(bot, user_id: int, text: str) -> None:
    """[POLICY:fail-open] إشعار المستخدم بلغته (E14 — لا يوقف المسار)."""
    if bot is None:
        return
    try:
        from services.notification_service import notification_service
        await notification_service.notify_user(bot, user_id, text)
    except Exception as exc:
        logger.warning("PAYOUT: فشل إشعار المستخدم %s (fail-open): %s", user_id, exc)


async def _notify_admins(bot, text: str, critical: bool = True) -> None:
    """[POLICY:fail-open] تنبيه الأسطول (ADR-0013: CRITICAL فوري)."""
    if bot is None:
        return
    try:
        from services.notification_service import notification_service
        from services.notifications._state import NotificationPriority
        await notification_service.notify_admins(
            bot, text,
            priority=(NotificationPriority.CRITICAL if critical
                      else NotificationPriority.HIGH))
    except Exception as exc:
        logger.warning("PAYOUT: فشل تنبيه الأسطول (fail-open): %s", exc)


async def in_manual_window() -> bool:
    """[E8/OD-19] نافذة الموافقة اليدوية الإلزامية (14 يوماً من أول تفعيل)."""
    until_raw = await settings_service.get_payout_manual_approve_until()
    if not until_raw:
        return False
    try:
        from dateutil import parser as _dp
        until = _dp.parse(until_raw)
        if until.tzinfo is None:
            until = until.replace(tzinfo=timezone.utc)
        return _utcnow() < until
    except Exception:
        return False


async def check_journey_guards(user, cents: int, destination: str,
                               provider: str) -> PayoutResult:
    """[1] فحوص الرحلة بلا معاملة (الطوارئ/التفعيل/التبريد/الحدود/E11)."""
    from database.models import FinancialLog, WithdrawalRequest
    from sqlalchemy import func as _f, select
    from database.manager import db_manager

    if await settings_service.is_emergency_stop():
        return PayoutResult(PO_NOT_ENABLED, detail="emergency_stop")
    if not await settings_service.is_payout_enabled():
        return PayoutResult(PO_NOT_ENABLED)

    # E11: تنسيق الوجهة
    if provider == "tsa_syriatel":
        if not _SYRIATEL_GSM_RE.match((destination or "").strip()):
            return PayoutResult(PO_INVALID_DEST)
    else:
        if not _SHAM_ADDRESS_RE.match((destination or "").strip()):
            return PayoutResult(PO_INVALID_DEST)

    # E6: تبريد {cooldown}س بين آخر إيداع مكتمل وأول سحب
    cooldown_hours = await settings_service.get_payout_cooldown_hours()
    if cooldown_hours > 0:
        cutoff = _utcnow() - timedelta(hours=cooldown_hours)
        async with db_manager.get_session() as session:
            stmt = (select(FinancialLog.id)
                    .where(FinancialLog.user_id == user.telegram_id,
                           FinancialLog.type == "DEPOSIT_APPROVED",
                           FinancialLog.created_at >= cutoff)
                    .limit(1))
            recent = (await session.execute(stmt)).scalar_one_or_none()
        if recent is not None:
            return PayoutResult(PO_COOLDOWN, detail=str(cooldown_hours))

    # E7: الحد اليومي (مجموع طلبات اليوم غير المرفوضة) + الحد الأدنى
    min_cents = await settings_service.get_payout_min_cents()
    if cents < min_cents:
        return PayoutResult(PO_MIN, detail=str(min_cents))
    daily_limit = await settings_service.get_payout_daily_limit_cents()
    day_start = _utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    async with db_manager.get_session() as session:
        stmt = (select(_f.coalesce(_f.sum(WithdrawalRequest.amount_cents), 0))
                .where(WithdrawalRequest.user_id == user.telegram_id,
                       WithdrawalRequest.status != "REJECTED",
                       WithdrawalRequest.created_at >= day_start))
        today_total = int((await session.execute(stmt)).scalar() or 0)
    if today_total + cents > daily_limit:
        return PayoutResult(PO_DAILY_LIMIT, detail=str(daily_limit))
    return PayoutResult(PO_OK)


async def _deduct_and_insert(user, cents: int, provider: str,
                            destination: str, resolved_name: str):
    """[3 / E3] المعاملة الواحدة: قفل User (with_for_update عبر update_balance)
    → INSERT صف PENDING → commit. خصم فوري عند الطلب (hold-at-request): المستخدم
    يرى رصيده ينقص فوراً (لا إنفاق مزدوج أثناء الانتظار)."""
    from database.manager import db_manager
    from database.models import WithdrawalRequest
    from services.wallet_service import wallet_service

    session = db_manager.AsyncSessionLocal()
    try:
        wd = WithdrawalRequest(
            user_id=int(user.telegram_id), amount_cents=int(cents),
            provider=str(provider)[:32], destination=str(destination)[:128],
            resolved_name=(str(resolved_name)[:128] if resolved_name else None),
            status="PENDING")
        session.add(wd)
        await session.flush()  # id متاح لسطر السبب
        success, result = await wallet_service.update_balance(
            target_uid=user.telegram_id, delta_cents=-int(cents),
            log_type="WITHDRAWAL",
            reason=f"سحب (طلب #{wd.id})",
            op_admin_id=None, session=session)
        if not success:
            await session.rollback()
            return None, str(result)
        await session.commit()
        await session.refresh(wd)
        await _audit("WD_REQUESTED", wd.id,
                     f"سحب {provider} {cents} سنت → {destination}")
        return wd, None
    except Exception as exc:
        logger.error("PAYOUT: فشل معاملة الخصم والإدراج: %s", exc)
        await session.rollback()
        raise
    finally:
        await session.close()


async def _refund_withdrawal(wd, reason: str, bot=None,
                             admin_id: Optional[int] = None,
                             pre_claimed: bool = False) -> None:
    """[E4 / V9-FIN-2] استرداد فوري كامل — idempotent: مطالبة ذرية للحالة
    قبل قيد الرصيد؛ ``pre_claimed=True`` لمسار رفض الأدمن (الصف REJECTED
    مسبقاً بمطالبته الذرية فالاسترداد هنا واجب مرة واحدة). لا دين صمت."""
    from services.wallet_service import wallet_service
    if not pre_claimed and not await _claim_refund(int(wd.id)):
        logger.warning(
            "PAYOUT: تخطي استرداد #%s — الصف حُسم مسبقاً (idempotent)", wd.id)
        return
    success, _ = await wallet_service.update_balance(
        target_uid=wd.user_id, delta_cents=int(wd.amount_cents),
        log_type="ADJUSTMENT",
        reason=f"استرداد سحب فاشل (طلب #{wd.id})",
        op_admin_id=admin_id)
    if not success:
        # فشل قيد الاسترداد — لا صمت: سجل + تنبيه (لا دين خفي)
        logger.error(
            "PAYOUT: فشل قيد استرداد #%s (%s سنت) — تحقق يدوي عاجل",
            wd.id, wd.amount_cents)
        await _notify_admins(bot, get_text(
            "wdadm_refund_failed_alert", "ar", id=wd.id))
        return
    await _audit("WD_REFUND", wd.id, f"استرداد {wd.amount_cents} سنت: {reason}",
                 admin_id=admin_id)
    _notify = get_text(
        "wd_failed_refunded", "ar", id=wd.id, reason=str(reason)[:120],
        amount=f"{int(wd.amount_cents) / 100:.2f}")
    await _notify_user(bot, wd.user_id, _notify)


async def _mark_completed(wd_id: int, tx_ref: str,
                         admin_id: Optional[int] = None) -> bool:
    """[4] صف COMPLETED + tx_ref + processed_at (المعاملة النهائية)."""
    from sqlalchemy import update
    from database.manager import db_manager
    from database.models import WithdrawalRequest
    async with db_manager.get_session() as session:
        stmt = (update(WithdrawalRequest)
                .where(WithdrawalRequest.id == int(wd_id),
                       WithdrawalRequest.status.in_(("PENDING", "PROCESSING")))
                .values(status="COMPLETED", tx_ref=str(tx_ref)[:128],
                        processed_at=_utcnow()))
        res = await session.execute(stmt)
        await session.commit()
        if res.rowcount:
            await _audit("WD_EXECUTED", wd_id, f"مرجع خارجي {tx_ref}",
                         admin_id=admin_id)
            return True
        return False


async def request_withdrawal(user, provider: str, destination: str,
                             cents: int, bot=None, client=None) -> PayoutResult:
    """[1]→[5] الرحلة الكاملة — الخصم فوري والتنفيذ خارج المعاملة (CORE-020)."""
    guard = await check_journey_guards(user, int(cents), destination, provider)
    if guard.outcome != PO_OK:
        return guard

    # [2] resolve شام فقط (خارج المعاملة — E9): الاسم يُعرض في التأكيد المزدوج
    resolved_name = ""
    if provider == "tsa_sham":
        tsa = client or _transfers_client()
        try:
            recipient = await tsa.resolve_sham_recipient(destination)
        except Exception as exc:
            logger.error("PAYOUT: فشل resolve شام: %s", exc)
            return PayoutResult(PO_RESOLVE_FAILED)
        if recipient is None:
            return PayoutResult(PO_RESOLVE_FAILED)
        resolved_name = recipient.name

    wd, err = await _deduct_and_insert(user, int(cents), provider, destination,
                                       resolved_name)
    if wd is None:
        return PayoutResult(PO_INSUFFICIENT, detail=err)

    # [E8] نافذة الموافقة اليدوية: الصف يبقى PENDING + إشعار أدمن بالطابور
    if await in_manual_window():
        await _notify_user(bot, user.telegram_id, get_text(
            "wd_status_pending", "ar", id=wd.id))
        return PayoutResult(PO_PENDING_APPROVAL, wd_id=wd.id,
                            resolved_name=resolved_name)

    # [4]/[5] التنفيذ الفوري (خارج المعاملة)
    return await execute_withdrawal(wd.id, bot=bot, client=client)


def _transfers_client():
    """عميل الصادر المشترك (حقن client للاختبارات)."""
    from services.tsa_transfers import get_tsa_transfers
    return get_tsa_transfers()


async def _claim_for_execution(wd_id: int) -> bool:
    """[V9-FIN-1 / fail-closed] مطالبة ذرية PENDING→PROCESSING قبل أي نداء
    مالي — الفائز وحده يستدعي transfer. قبلها كان زر الأدمن × مهمة المجدول
    يقرآن PENDING معاً فيتحول المال مرتين (تحويل مزدوج)."""
    from sqlalchemy import update
    from database.manager import db_manager
    from database.models import WithdrawalRequest
    async with db_manager.get_session() as session:
        stmt = (update(WithdrawalRequest)
                .where(WithdrawalRequest.id == int(wd_id),
                       WithdrawalRequest.status == "PENDING")
                .values(status="PROCESSING"))
        res = await session.execute(stmt)
        await session.commit()
        return bool(res.rowcount)


async def _claim_refund(wd_id: int) -> bool:
    """[V9-FIN-2 / fail-closed] مطالبة ذرية PENDING/PROCESSING→FAILED —
    الفائز وحده يقيّد استرداد الرصيد (قبلها كان قيد الاسترداد يقع قبل أي
    فحص للحالة فكان سباق استردادين يضاعف الرصيد المُعاد)."""
    from sqlalchemy import update
    from database.manager import db_manager
    from database.models import WithdrawalRequest
    async with db_manager.get_session() as session:
        stmt = (update(WithdrawalRequest)
                .where(WithdrawalRequest.id == int(wd_id),
                       WithdrawalRequest.status.in_(("PENDING", "PROCESSING")))
                .values(status="FAILED", processed_at=_utcnow()))
        res = await session.execute(stmt)
        await session.commit()
        return bool(res.rowcount)


async def execute_withdrawal(wd_id: int, bot=None, client=None,
                             admin_id: Optional[int] = None) -> PayoutResult:
    """[3+] تنفيذ طلب سحب PENDING: **مطالبة ذرية أولاً** (PENDING→PROCESSING —
    V9-FIN-1: الفائز وحده يستدعي transfer؛ سباق زر الأدمن × المجدول كان يُرسل
    المال مرتين) ثم نداء transfer خارج أي معاملة — رد ناجح → COMPLETED ·
    فشل معلوم → استرداد E4 · غير معلوم/انقطاع → يبقى PROCESSING (E5:
    لا retry آلي أبداً — الحسم بتحقق صادر)."""

    if not await _claim_for_execution(wd_id):
        return PayoutResult(PO_ALREADY, wd_id=wd_id)
    wd = await _get_wd(wd_id)
    if wd is None or wd.status != "PROCESSING":
        return PayoutResult(PO_ALREADY, wd_id=wd_id)
    await _audit("WD_CLAIMED", wd_id, "مطالبة تنفيذ ذرية (PENDING→PROCESSING)",
                 admin_id=admin_id)
    tsa = client or _transfers_client()
    from decimal import Decimal as _D
    # [V10-FIN-4] الصيغة المرجعية (deposit_manual.py:112 + wallet_admin_deps
    # + خطة C-3): سنتات ÷100 → دولار × syp_per_usd (السعر ÷100). القديمة
    # أسقطت ÷100 الأولى = تحويل 100× المبلغ ($10 بسعر 12500 → 12.5M ل.س!).
    syp_per_usd = _D(str(await settings_service.get_dollar_rate())) / _D("100")
    amount_syp = ((_D(int(wd.amount_cents)) / _D("100")) * syp_per_usd).quantize(
        _D("0.01"))
    try:
        if wd.provider == "tsa_sham":
            tr = await tsa.sham_transfer(str(wd.destination), amount_syp)
        else:
            tr = await tsa.syriatel_transfer_cash(str(wd.destination), amount_syp)
    except (TsaUpstreamError, TsaTransientError) as exc:
        # E5: انقطاع بعد الإرسال وقبل الرد = حالة مجهولة — لا retry آلي
        logger.error("PAYOUT: حالة مجهولة لطلب #%s (لا retry): %s", wd_id, exc)
        await _mark_processing(wd_id, str(exc))
        await _notify_admins(bot, get_text(
            "wdadm_stuck_alert", "ar", id=wd_id,
            amount=f"{int(wd.amount_cents) / 100:.2f}", provider=wd.provider))
        return PayoutResult(PO_PROCESSING, wd_id=wd_id)
    except Exception as exc:
        # فشل معلوم الرد → E4 استرداد فوري
        logger.error("PAYOUT: فشل معلوم لطلب #%s: %s", wd_id, exc)
        await _refund_withdrawal(wd, str(exc), bot=bot, admin_id=admin_id)
        return PayoutResult(PO_FAILED_REFUNDED, wd_id=wd_id, detail=str(exc))

    ok = await _mark_completed(wd_id, tr.tran_id, admin_id=admin_id)
    if not ok:
        return PayoutResult(PO_ALREADY, wd_id=wd_id)
    await _notify_user(bot, wd.user_id, get_text(
        "wd_completed", "ar", id=wd_id,
        amount=f"{int(wd.amount_cents) / 100:.2f}", tx_ref=esc(tr.tran_id)))
    return PayoutResult(PO_COMPLETED, wd_id=wd_id, tx_ref=tr.tran_id)


async def _get_wd(wd_id: int):
    from sqlalchemy import select
    from database.manager import db_manager
    from database.models import WithdrawalRequest
    async with db_manager.get_session() as session:
        return (await session.execute(
            select(WithdrawalRequest)
            .where(WithdrawalRequest.id == int(wd_id)))).scalar_one_or_none()


async def _mark_processing(wd_id: int, reason: str) -> None:
    """[E5] الصف → PROCESSING (الحسم اليدوي عبر تحقق صادر).
    [V9-FIN-1] بعد المطالبة الذرية الصف PROCESSING أصلاً — الشرط يقبل
    الحالتين حفاظاً على العقد لأي مستدعٍ مباشر مستقبلي (تعيين السبب فقط)."""
    from sqlalchemy import update
    from database.manager import db_manager
    from database.models import WithdrawalRequest
    async with db_manager.get_session() as session:
        stmt = (update(WithdrawalRequest)
                .where(WithdrawalRequest.id == int(wd_id),
                       WithdrawalRequest.status.in_(("PENDING", "PROCESSING")))
                .values(status="PROCESSING",
                        failure_reason=str(reason)[:500]))
        await session.execute(stmt)
        await session.commit()


async def check_outgoing(wd_id: int, bot=None, client=None,
                         admin_id: Optional[int] = None) -> PayoutResult:
    """[E5/18-ز] زر «🔍 تحقق صادر»: find_outgoing_tx — صادرة مؤكدة → COMPLETED
    بمرجع · لا أثر → عرض النتيجة (لا يسترد ذاتياً — الحسم بقرار موثق بعد
    مهلة العالق 10 دقائق)."""
    wd = await _get_wd(wd_id)
    if wd is None or wd.status not in ("PENDING", "PROCESSING"):
        return PayoutResult(PO_ALREADY, wd_id=wd_id)
    tsa = client or _transfers_client()
    try:
        tx = await tsa.find_outgoing_tx(wd.provider, str(wd.tx_ref or wd.id))
    except Exception as exc:
        logger.error("PAYOUT: فشل التحقق الصادر لطلب #%s: %s", wd_id, exc)
        return PayoutResult(PO_PROCESSING, wd_id=wd_id, detail=str(exc))
    if tx is None:
        return PayoutResult(PO_PROCESSING, wd_id=wd_id,
                            detail=tsa.last_reject_reason or "no_trace")
    ok = await _mark_completed(wd_id, tx.tran_id, admin_id=admin_id)
    if ok:
        await _notify_user(bot, wd.user_id, get_text(
            "wd_completed", "ar", id=wd_id,
            amount=f"{int(wd.amount_cents) / 100:.2f}", tx_ref=esc(tx.tran_id)))
    return PayoutResult(PO_COMPLETED if ok else PO_ALREADY,
                        wd_id=wd_id, tx_ref=tx.tran_id)


async def stale_resolve(wd_id: int, bot=None, client=None) -> PayoutResult:
    """[18-ح] كاشف العالق: PROCESSING عمره >10 دقائق → تحقق صادر → صادرة
    مؤكدة → COMPLETED · لا أثر → استرداد E4 + AuditLog(WD_REFUND) + تنبيه
    CRITICAL (عقد sms_refund_stale_pending الحرفي)."""
    wd = await _get_wd(wd_id)
    if wd is None or wd.status != "PROCESSING":
        return PayoutResult(PO_ALREADY, wd_id=wd_id)
    updated = wd.updated_at or wd.created_at
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=timezone.utc)
    if (_utcnow() - updated).total_seconds() < PAYOUT_STALE_MINUTES * 60:
        return PayoutResult(PO_PROCESSING, wd_id=wd_id, detail="not_stale_yet")
    tsa = client or _transfers_client()
    try:
        tx = await tsa.find_outgoing_tx(wd.provider, str(wd.tx_ref or wd.id))
    except Exception as exc:
        return PayoutResult(PO_PROCESSING, wd_id=wd_id, detail=str(exc))
    if tx is not None:
        ok = await _mark_completed(wd_id, tx.tran_id)
        if ok:
            await _notify_user(bot, wd.user_id, get_text(
                "wd_completed", "ar", id=wd_id,
                amount=f"{int(wd.amount_cents) / 100:.2f}",
                tx_ref=esc(tx.tran_id)))
        return PayoutResult(PO_COMPLETED if ok else PO_ALREADY,
                            wd_id=wd_id, tx_ref=tx.tran_id)
    await _refund_withdrawal(wd, "stale_no_trace")
    await _notify_admins(bot, get_text(
        "wdadm_stuck_alert", "ar", id=wd_id,
        amount=f"{int(wd.amount_cents) / 100:.2f}", provider=wd.provider))
    return PayoutResult(PO_FAILED_REFUNDED, wd_id=wd_id, detail="stale_no_trace")


async def admin_reject_withdrawal(wd_id: int, admin_id: int,
                                  bot=None) -> PayoutResult:
    """[6] رفض أدمن (قبل التنفيذ): REJECTED + استرداد E4 + إشعار المستخدم."""
    wd = await _get_wd(wd_id)
    if wd is None or wd.status != "PENDING":
        return PayoutResult(PO_ALREADY, wd_id=wd_id)
    from database.manager import db_manager
    from database.models import WithdrawalRequest
    from sqlalchemy import update
    async with db_manager.get_session() as session:
        stmt = (update(WithdrawalRequest)
                .where(WithdrawalRequest.id == int(wd_id),
                       WithdrawalRequest.status == "PENDING")
                .values(status="REJECTED", admin_id=int(admin_id),
                        processed_at=_utcnow()))
        res = await session.execute(stmt)
        await session.commit()
        if not res.rowcount:
            return PayoutResult(PO_ALREADY, wd_id=wd_id)
    await _audit("WD_REJECTED", wd_id, "رفض أدمن", admin_id=admin_id)
    await _refund_withdrawal(wd, "admin_reject", bot=bot, admin_id=admin_id,
                             pre_claimed=True)
    return PayoutResult(PO_REJECTED, wd_id=wd_id)
