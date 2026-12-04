"""scheduler/payout_jobs.py — مهام طابور السحب
[PLAN_TSA v2.0 / PHASE_18 — 18-ح / D15 / ADR-0025].

مهمتان بمعيار البيت + advisory عائلة 0x75Ax (D15):
  ``tsa_payout_process`` (60ث · 0x75A6) معالجة PENDING المنتهية نافذتها
    الموافية أو المباشرة — أقفال صفوف withdrawal بـ with_for_update بترتيب
    id صاعد · Semaphore(3) + return_exceptions (ARCHITECTURE §6).
  ``tsa_payout_stale``   (60ث · 0x75A7) كاشف العالق: PROCESSING عمره >10
    دقائق → find_outgoing_tx → COMPLETED بمرجع أو E4 استرداد +
    AuditLog(WD_REFUND) + تنبيه CRITICAL — عقد sms_refund_stale_pending الحرفي.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from sqlalchemy import select

from scheduler.advisory_lock import with_advisory_lock
from scheduler.tsa_jobs import (
    TSA_PAYOUT_PROCESS_LOCK_KEY,
    TSA_PAYOUT_STALE_LOCK_KEY,
)

logger = logging.getLogger("scheduler")

PAYOUT_CONCURRENCY = 3   # Semaphore(3) — خطة §11
PAYOUT_STALE_MINUTES = 10  # كاشف العالق


async def tsa_payout_process(bot: Bot) -> None:
    """[POLICY:fail-closed] 60ث + advisory 0x75A6 — تنفيذ الطلبات PENDING
    خارج نافذة الموافقة اليدوية (E8) أو المعبَّدة لتنفيذ فوري."""
    from database.manager import db_manager
    from database.models import WithdrawalRequest
    from services import payout_service

    async def _cycle() -> None:
        if await payout_service.in_manual_window():
            return  # كل طلب جديد ينتظر اعتماد الأدمن (E8)
        async with db_manager.get_session() as session:
            stmt = (select(WithdrawalRequest)
                    .where(WithdrawalRequest.status == "PENDING")
                    .order_by(WithdrawalRequest.id.asc()).limit(10))
            rows = list((await session.execute(stmt)).scalars().all())
        if not rows:
            return
        sem = asyncio.Semaphore(PAYOUT_CONCURRENCY)

        async def _one(wd_id: int):
            async with sem:
                try:
                    await payout_service.execute_withdrawal(wd_id, bot=bot)
                except Exception as exc:
                    logger.error("PAYOUT process: فشل تنفيذ #%s: %s", wd_id, exc)

        await asyncio.gather(
            *[_one(wd.id) for wd in rows],
            return_exceptions=True)

    await with_advisory_lock(TSA_PAYOUT_PROCESS_LOCK_KEY, _cycle)


async def tsa_payout_stale(bot: Bot) -> None:
    """[POLICY:fail-closed] 60ث + advisory 0x75A7 — PROCESSING عمره >10 دقائق →
    تحقق صادر → COMPLETED بمرجع أو استرداد E4 + تنبيه CRITICAL (wdadm_stuck_alert)."""
    from database.manager import db_manager
    from database.models import WithdrawalRequest
    from services import payout_service

    async def _cycle() -> None:
        now = datetime.now(timezone.utc)
        cutoff = now - timedelta(minutes=PAYOUT_STALE_MINUTES)
        async with db_manager.get_session() as session:
            stmt = (select(WithdrawalRequest)
                    .where(WithdrawalRequest.status == "PROCESSING")
                    .order_by(WithdrawalRequest.id.asc()).limit(10))
            rows = list((await session.execute(stmt)).scalars().all())
        for wd in rows:
            updated = wd.updated_at or wd.created_at
            if isinstance(updated, str):
                from dateutil import parser as _dp
                updated = _dp.parse(updated)
            if updated.tzinfo is None:
                updated = updated.replace(tzinfo=timezone.utc)
            if updated >= cutoff:
                continue
            try:
                result = await payout_service.stale_resolve(wd.id, bot=bot)
                logger.warning(
                    "PAYOUT stale: حسم الطلب #%s: %s", wd.id, result.outcome)
            except Exception as exc:
                logger.error("PAYOUT stale: فشل حسم #%s: %s", wd.id, exc)

    await with_advisory_lock(TSA_PAYOUT_STALE_LOCK_KEY, _cycle)
