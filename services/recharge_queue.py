"""services/recharge_queue.py — طابور الشحن الإداري والحسم اليدوي
[V18 / PHASE_6-7 / D-11 · D-12].

فُصلت من ``recharge_service.py`` احتراماً لحد الـ500 سطر (عرف المشروع) —
الاستهلاك عبر الواجهتين مباشرة أو عبر واجهة ``recharge_service``
(إعادة التصدير — نمط ADR-0003).

شاشة الطابور (``modules/admin/handlers/admin_recharge.py``) تعرض صفوف
PENDING/PROCESSING من ``recharge_requests``:

  * **إعادة تحقق** → ``recharge_service.recheck_recharge`` — يعيد نداء
    المزوّد **بنفس idempotency_key من الصف حرفياً** (D-11)؛ الغموضة تبقى
    غموضة (لا استرداد آلي أبداً — D-12).
  * **حسم يدوي** → ``resolve_recharge_manually`` — القرار الوحيد الخارج
    من الغموض: مطالبة ذرية للحالة أولاً (نمط برهان V16/TH-1: UPDATE شرطي
    بشرط الحالة + rowcount — سباق أدمنَين = فائز واحد وتدقيق واحد) ثم
    إما إغلاق مكتمل أو FAILED + استرداد المحفظة مرة واحدة، وكل حسم
    موثَّق AuditLog.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

from database.models import RechargeRequest

logger = logging.getLogger(__name__)

OPEN_STATUSES = ("PENDING", "PROCESSING")

RESOLVE_COMPLETED = "completed"        # الشحن تم فعلاً — إغلاق بلا استرداد
RESOLVE_REFUND = "failed_refund"       # لم يتم — FAILED + استرداد المحفظة


async def count_open_recharge_requests() -> int:
    """عدد صفوف PENDING/PROCESSING (شارة زر الطابور في قائمة الطوابير)."""
    from database.manager import db_manager
    from sqlalchemy import func, select
    try:
        async with db_manager.get_session() as session:
            return int((await session.execute(
                select(func.count()).select_from(RechargeRequest)
                .where(RechargeRequest.status.in_(OPEN_STATUSES))
            )).scalar() or 0)
    except Exception as exc:
        logger.error("RECHARGE: فشل عدّ صفوف الطابور: %s", exc)
        return 0


async def list_open_recharge_requests(limit: int = 200,
                                      offset: int = 0) -> list:
    """صفوف الطابور المفتوحة — الأحدث أولاً (العرض بصفحات 8)."""
    from database.manager import db_manager
    from sqlalchemy import select
    async with db_manager.get_session() as session:
        rows = (await session.execute(
            select(RechargeRequest)
            .where(RechargeRequest.status.in_(OPEN_STATUSES))
            .order_by(RechargeRequest.created_at.desc(),
                      RechargeRequest.id.desc())
            .limit(int(limit)).offset(int(offset)))).scalars().all()
        return list(rows)


async def get_recharge_request(recharge_id: int) -> Optional[RechargeRequest]:
    """قراءة صف واحد (شاشة الحسم)."""
    from database.manager import db_manager
    async with db_manager.get_session() as session:
        return await session.get(RechargeRequest, int(recharge_id))


def _already_resolved(row: RechargeRequest):
    """نتيجة idempotent لصف محسوم سابقاً (لا حسم مزدوج أبداً)."""
    from services.recharge_service import (
        OUTCOME_COMPLETED, OUTCOME_FAILED, OUTCOME_PROCESSING, RechargeResult)
    outcome = {"COMPLETED": OUTCOME_COMPLETED,
               "PROCESSING": OUTCOME_PROCESSING}.get(
                   str(row.status), OUTCOME_FAILED)
    return RechargeResult(outcome, bill_code=str(row.ref or ""),
                          detail="already_resolved",
                          recharge_id=int(row.id))


async def resolve_recharge_manually(recharge_id: int, decision: str,
                                    admin_id: int, bot=None,
                                    note: str = ""):
    """[D-12] الحسم اليدوي — القرار الوحيد الخارج من الغموضة.

    ``completed`` → COMPLETED (المال قائم لدى المزوّد — لا استرداد) ·
    ``failed_refund`` → FAILED + استرداد المحفظة مرة واحدة بالضبط.

    **المطالبة الذرية أولاً** (نمط TH-1/V16): UPDATE شرطي بشرط الحالة —
    rowcount==1 وحده يملك الحسم؛ أدمنان متسابقان = فائز واحد وتدقيق واحد،
    والخاسر يرى ``already_resolved``. فشل الاسترداد بعد فوز المطالبة لا
    يضيع صامتاً: AuditLog ``RECH_REFUND_FAILED`` + تنبيه CRITICAL للأدمن
    (عرف H-1 — تدخل يدوي عاجل).
    """
    from database.manager import db_manager
    from services.recharge_service import (
        OUTCOME_COMPLETED, OUTCOME_FAILED, RechargeResult)
    from sqlalchemy import update

    if decision not in (RESOLVE_COMPLETED, RESOLVE_REFUND):
        return RechargeResult(OUTCOME_FAILED, detail="bad_decision")

    row = await get_recharge_request(recharge_id)
    if row is None:
        return RechargeResult(OUTCOME_FAILED, detail="row_not_found")
    rid = int(row.id)
    if str(row.status) not in OPEN_STATUSES:
        return _already_resolved(row)

    user_id = int(row.user_id)
    cents = int(row.charged_cents or 0)
    phone = str(row.target_gsm or "")
    category = str(row.category or "")
    final_status = ("COMPLETED" if decision == RESOLVE_COMPLETED else "FAILED")
    marker = (f"MANUAL_OK:{admin_id}" if decision == RESOLVE_COMPLETED
              else f"MANUAL_REFUND:{admin_id}")
    orig_reason = str(row.failure_reason or "").strip()
    new_reason = (f"{orig_reason} | {marker}" if orig_reason else marker)[:500]

    # المطالبة الذرية — الفائز وحده يمضي (rowcount)
    async with db_manager.get_session() as session:
        res = await session.execute(
            update(RechargeRequest)
            .where(RechargeRequest.id == rid,
                   RechargeRequest.status.in_(OPEN_STATUSES))
            .values(status=final_status,
                    processed_at=datetime.now(timezone.utc),
                    failure_reason=new_reason))
        await session.commit()
    if res.rowcount != 1:
        fresh = await get_recharge_request(rid)
        if fresh is not None:
            return _already_resolved(fresh)
        return RechargeResult(OUTCOME_FAILED, detail="row_not_found")

    detail = "manual_completed"
    if decision == RESOLVE_REFUND:
        from services.wallet_service import wallet_service
        ok, refund_res = await wallet_service.update_balance(
            target_uid=user_id, delta_cents=cents, log_type="REFUND",
            reason=(f"حسم يدوي لشحن غامض #{rid} "
                    f"{category or 'حر'} → {phone}"))
        if not ok:
            # لا ضياع صامت لمال (عرف H-1): تدقيق + تنبيه CRITICAL
            logger.error("RECHARGE: فشل استرداد الحسم اليدوي #%s: %s",
                         rid, refund_res)
            await _audit(admin_id, "RECH_REFUND_FAILED", rid,
                         f"فشل الاسترداد بعد الحسم (المبلغ {cents} سنتاً "
                         f"للمستخدم {user_id}): {str(refund_res)[:200]} — "
                         f"تدخل يدوي عاجل")
            await _critical_alert(
                bot, rid, user_id, cents, str(refund_res)[:150])
            return RechargeResult(OUTCOME_FAILED, detail="refund_failed",
                                  recharge_id=rid)
        detail = "manual_refunded"

    await _audit(
        admin_id,
        "RECH_MANUAL_COMPLETED" if decision == RESOLVE_COMPLETED
        else "RECH_MANUAL_REFUND",
        rid,
        f"حسم يدوي لشحن {'حر' if not category else category} → {phone} · "
        f"المستخدم {user_id} · المبلغ {cents} سنتاً"
        + (f" · ملاحظة: {note[:120]}" if note else ""))
    return RechargeResult(OUTCOME_COMPLETED, detail=detail, recharge_id=rid)


async def _audit(admin_id: int, action: str, rid: int, details: str) -> None:
    """توثيق الحسم في AuditLog (أفضل جهد — الحسم نفسه لا يتراجع)."""
    from database.manager import db_manager
    await db_manager.add_audit_log(
        admin_id=int(admin_id), action=action,
        target_type="RECHARGE", target_id=str(rid),
        details=details[:500])


async def _critical_alert(bot, rid: int, user_id: int, cents: int,
                          reason: str) -> None:
    """تنبيه CRITICAL: استرداد الحسم فشل — مال الزبون لم يعد بعد."""
    try:
        from services.notification_service import notification_service
        from services.notifications._state import NotificationPriority
        from utils.translations import get_text
        await notification_service.notify_admins(
            bot, get_text(
                "rechadm_refund_failed_alert", "ar", id=rid, user=user_id,
                amount=f"{cents / 100:.2f}", reason=reason),
            priority=NotificationPriority.CRITICAL)
    except Exception as exc:  # pragma: no cover — أفضل جهد
        logger.error("RECHARGE: فشل إرسال تنبيه فشل الاسترداد #%s: %s",
                     rid, exc)
