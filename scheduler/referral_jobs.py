"""
scheduler/referral_jobs.py — Referral commission cron jobs.

Contains the cron task that reconciles missing referral commissions every 5
minutes. This is a *cross-cutting* cron that walks Order rows, looks up their
ReferralCommission rows, and re-distributes commissions for any committed
order (COMPLETED/PAID) that lost its commission record due to a transient
DB error / deadlock immediately after the order commit.

Why this file exists separately:
- The reconciliation logic has no provider-specific dependency, only an
  ``order_service`` dependency. Keeping it isolated from any specific
  service module makes future maintenance cleaner.

CRITICAL — do not change the scheduling parameters in
``scheduler/registration.py``:
- interval = 5 minutes
- max_instances = 1
- coalesce = True
- misfire_grace_time = 300
- job id = ``commission_reconcile_missing``

The function body is moved verbatim — no logic change.
"""

import logging

from aiogram import Bot

logger = logging.getLogger("scheduler")


# مهمة مصالحة عمولات الإحالة المفقودة (كل 5 دقائق).
# تبحث عن الطلبات الملتزمة (COMPLETED/PAID) بدون ReferralCommission وتُعيد
# توزيع العمولة بأمان. يمنع فقدان العمولات عند فشل distribute_commission_on_purchase
# بعد commit الطلب (DB error، deadlock). الـ bot يُمرَّر للاتساق مع باقي cron jobs
# لكن الدالة لا تستخدمه — المصالحة تعمل على DB فقط دون تفاعل مع تيليجرام.
async def reconcile_missing_referral_commissions_task(bot: Bot) -> None:
    """ Cron task — مصالحة عمولات الإحالة المفقودة.

    يبحث عن طلبات ملتزمة (COMPLETED/PAID) لم تُسجَّل لها ReferralCommission،
    ويُعيد توزيع العمولة بأمان عبر referral_service.distribute_commission_on_purchase.
    الـ bot parameter يُمرَّر للاتساق مع توقيع باقي cron jobs لكن الدالة لا تستخدمه.
    """
    try:
        from services.order_service import order_service
        reconciled = await order_service.reconcile_missing_referral_commissions()
        if reconciled > 0:
            logger.info(
                f"[Commission-Reconcile] تمت مصالحة {reconciled} عمولة إحالة مفقودة."
            )
    except Exception as e:
        logger.error(
            f"[Commission-Reconcile] فشل مهمة مصالحة عمولات الإحالة: {e}",
            exc_info=True,
        )


__all__ = [
    "reconcile_missing_referral_commissions_task",
]
