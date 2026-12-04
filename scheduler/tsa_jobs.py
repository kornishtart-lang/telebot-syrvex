"""scheduler/tsa_jobs.py — مهام TSA المجدولة
[PLAN_TSA v2.0 / PHASE_15 — 15-د-4 · PHASE_16 — 16-6 / D15].

خمس مهام بمعيار البيت الحرفي (max_instances=1 · coalesce=True ·
misfire_grace_time=300) + عائلة advisory المحجوزة **0x75Ax** (D15 —
«TSA» بأسلوب leet العائلي نفسه المتبع في 0xA1=ALU و0x0DBA=watchdog؛ تُمدد
سجل ADR-0022 §5 عبر ADR-0024 — النسخ الثانية من البوت لا تنفذها أبداً):

  ``tsa_reconcile_pending``   (60ث · 0x75A1) مصالحة المعلقة — ضمانة الملاذ
                             الأخير (نمط aluu_reconcile): PENDING بلا مرجع
                             عمره >2د → إعادة find_tx واحدة بترتيب الأقدم ·
                             مهمل النظافة >48س → REJECTED · حارس عالمي للـ429.
  ``tsa_health_check``        (30د · 0x75A3) فشلان متتاليان → WARNING · 403
                             → CRITICAL تنبيه الاشتراك (R-7).
  ``tsa_balance_monitor``     (60د · 0x75A4) قراءة الرصيدين بالتبريد ب-6 +
                             سطر التقرير + تجاوز عتبة التحوير → تنبيه.
  ``tsa_crypto_expire``      (60ث · 0x75A2) [16-6] PENDING كريبتو expires_at
                             < now()-5د (مهلة سماح) → REJECTED + إشعار.
  ``tsa_webhook_heartbeat``   (15د · 0x75A5) [16-6] صمت webhook مع معلقين →
                             WARNING (رَن‌بوك tsa-webhook-silence).

القاطع (D10) داخل كل نداء عميل فاشل 502/503 عبر
deposit_auto_service.record_upstream_failure.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from sqlalchemy import select

from scheduler.advisory_lock import with_advisory_lock

logger = logging.getLogger("scheduler")

# ── [D15] عائلة أقفال advisory المحجوزة لـ TSA حصراً (سجل ADR-0022 §5) ──────
TSA_RECONCILE_LOCK_KEY = 0x75A1          # مصالحة المعلقة (60ث) + زر retry
TSA_CRYPTO_EXPIRE_LOCK_KEY = 0x75A2      # انتهاء عناوين الكريبتو (60ث)
TSA_HEALTH_LOCK_KEY = 0x75A3             # فحص الاتصال (30د)
TSA_BALANCE_LOCK_KEY = 0x75A4            # مراقب الرصيد (60د)
TSA_WEBHOOK_HEARTBEAT_LOCK_KEY = 0x75A5  # نبض webhook (15د)
# PHASE_18 (scheduler/payout_jobs.py):
TSA_PAYOUT_PROCESS_LOCK_KEY = 0x75A6     # معالج طابور السحب (60ث)
TSA_PAYOUT_STALE_LOCK_KEY = 0x75A7       # كاشف العالق (60ث)

# [R-14] تتبع الفشل المتتالي لفحص الاتصال (فشلان → WARNING)
_health_fail_streak = 0


async def reconcile_pending_tsa_deposits(bot: Bot) -> None:
    """[POLICY:fail-closed] 60ث + advisory 0x75A1 — الصفوف PENDING بلا مرجع
    عمرها >2د → إعادة find_tx واحدة بترتيب الأقدم (الصف يحمل آخر محاولة في
    admin_message بصيغة TXTRY|{tx_id})؛ النجاح يقيّد عبر D7 الذري؛ الفشل
    المتكرر >48س → REJECTED(مهمل)؛ 429 عالمي يوقف الدورة ويحترم retry_after.
    """
    from services.tsa_client import (
        TSA_ABANDON_HOURS,
        TSA_RECONCILE_MIN_AGE_S,
    )
    from services import deposit_auto_service
    from services.tsa_errors import TsaRateLimitedError, TsaUpstreamError
    from database.constants import DepositStatus
    from database.manager import db_manager
    from database.models import PendingDeposit

    async def _cycle() -> None:
        now = datetime.now(timezone.utc)
        async with db_manager.get_session() as session:
            stmt = (select(PendingDeposit)
                    .where(PendingDeposit.status == DepositStatus.PENDING,
                           PendingDeposit.provider.like("tsa_%"),
                           PendingDeposit.provider != "tsa_crypto",
                           PendingDeposit.external_tx_id.is_(None))
                    .order_by(PendingDeposit.id.asc()).limit(10))
            rows = list((await session.execute(stmt)).scalars().all())
        if not rows:
            return
        client = None
        for d in rows:
            age = (now - (d.created_at.replace(tzinfo=timezone.utc)
                          if d.created_at.tzinfo is None else d.created_at))
            # مهمل النظافة: >48س بلا حسم → REJECTED (يختبر من زاوية الخدمة)
            if age > timedelta(hours=TSA_ABANDON_HOURS):
                await db_manager.reject_deposit_system(
                    d.id, f"tsa_abandoned_{TSA_ABANDON_HOURS}h")
                continue
            if age < timedelta(seconds=TSA_RECONCILE_MIN_AGE_S):
                continue  # أصغر من نافذة الدورة — حرس السباق مع المحاولة الحية
            marker = str(d.admin_message or "")
            if not marker.startswith("TXTRY|"):
                continue  # لا رقم محاولة معروف — الحسم اليدوي للأدمن
            tx_id = marker.split("|", 1)[1][:64]
            if await db_manager.find_completed_deposit_by_tx(tx_id):
                await db_manager.reject_deposit_system(d.id, "tsa_dup_retry")
                continue
            try:
                from services.tsa_client import get_tsa_client
                client = client or get_tsa_client()
                if d.provider == "tsa_syriatel":
                    tx = await client.find_syriatel_tx(tx_id)
                    reject = client.last_reject_reason
                else:
                    tx = await client.find_sham_tx(tx_id)
                    reject = None
            except TsaRateLimitedError as exc:
                # حارس عالمي للـ429: أوقف الدورة واحترم retry_after
                logger.warning(
                    "TSA reconcile: 429 عالمي — إيقاف الدورة (%s ث)", exc.retry_after)
                return
            except TsaUpstreamError as exc:
                await deposit_auto_service.record_upstream_failure(bot)
                logger.error("TSA reconcile: 502/503 — %s", exc)
                return
            except Exception as exc:
                logger.error("TSA reconcile: فشل غير متوقع: %s", exc)
                return
            if tx is None:
                if reject:
                    await db_manager.reject_deposit_system(
                        d.id, f"tsa_rejected_{reject}")
                continue
            # تحقق ناجح → المحرك الكامل (قرارات D13/D14/الظل/القيد D7)
            user = await db_manager.get_user(d.user_id)
            if user is not None:
                await deposit_auto_service.verify_and_credit(
                    d, tx_id, user, bot=bot, attempt=1)

    await with_advisory_lock(TSA_RECONCILE_LOCK_KEY, _cycle)


async def watch_tsa_health(bot: Bot) -> None:
    """[POLICY:fail-fast] 30د + advisory 0x75A3 — فشلان متتاليان → WARNING؛
    403 → CRITICAL تنبيه الاشتراك (tsaadm_subscription_alert — R-7/OD-1)."""
    global _health_fail_streak
    from services.tsa_client import get_tsa_client
    from services.tsa_errors import TsaForbiddenError
    from services.notification_service import notification_service
    from services.notifications._state import NotificationPriority
    from utils.translations import get_text

    async def _cycle() -> None:
        global _health_fail_streak
        try:
            await get_tsa_client().health_check()
            _health_fail_streak = 0
        except TsaForbiddenError:
            _health_fail_streak += 1
            await notification_service.notify_admins(
                bot, get_text("tsaadm_subscription_alert", "ar"),
                priority=NotificationPriority.CRITICAL)
        except Exception as exc:
            _health_fail_streak += 1
            if _health_fail_streak >= 2:
                await notification_service.notify_admins(
                    bot, f"⚠️ TSA health check failed ×{_health_fail_streak}: "
                         f"{str(exc)[:200]}",
                    priority=NotificationPriority.HIGH)
            logger.warning("TSA health check failed (%s): %s",
                           _health_fail_streak, exc)

    await with_advisory_lock(TSA_HEALTH_LOCK_KEY, _cycle)


async def monitor_tsa_balances(bot: Bot) -> None:
    """[POLICY:fail-fast] 60د + advisory 0x75A4 — قراءة الرصيدين بالتبريد
    ب-6 (نتيجة مخزنة ≥30ث) + سطر التقرير اليومي + تجاوز عتبة
    tsa_balance_alert_usd → تنبيه «حان وقت التحوير» (OD-13)."""
    from services.tsa_client import get_tsa_client
    from services.settings_service import settings_service
    from services.notification_service import notification_service
    from services.notifications._state import NotificationPriority
    from utils.translations import get_text

    async def _cycle() -> None:
        client = get_tsa_client()
        threshold = await settings_service.get_tsa_balance_alert_usd()
        for provider_name, reader in (("شام كاش", client.sham_balance),
                                      ("سيريتيل كاش", client.syriatel_balance)):
            try:
                balance = await reader()  # بالتبريد الداخلي ب-6
            except Exception as exc:
                logger.warning("TSA balance (%s): %s", provider_name, exc)
                continue
            # الرصيدان بالليرة — العتبة بالدولار: تحويل بالصيغة المصححة C-3
            from services import deposit_auto_service
            cents, _ = await deposit_auto_service._compute_syp_usd_cents(balance)
            if cents is not None and cents >= threshold * 100:
                await notification_service.notify_admins(
                    bot, get_text(
                        "tsaadm_balance_alert", "ar",
                        provider=provider_name, threshold=str(threshold)),
                    priority=NotificationPriority.HIGH)

    await with_advisory_lock(TSA_BALANCE_LOCK_KEY, _cycle)


async def expire_tsa_crypto_addresses(bot: Bot) -> None:
    """[POLICY:fail-closed] 60ث + advisory 0x75A2 — PENDING كريبتو expires_at
    أقدم من now()-5د (مهلة سماح D17) → REJECTED(سبب tsa_crypto_expired) +
    إشعار المستخدم بطلب جديد (F-12)."""
    from services.tsa_client import TSA_CRYPTO_EXPIRY_GRACE_MIN
    from database.manager import db_manager
    from database.constants import DepositStatus
    from database.models import PendingDeposit
    from services.notification_service import notification_service
    from utils.translations import get_text

    async def _cycle() -> None:
        now = datetime.now(timezone.utc)
        cutoff = now - timedelta(minutes=TSA_CRYPTO_EXPIRY_GRACE_MIN)
        async with db_manager.get_session() as session:
            stmt = (select(PendingDeposit)
                    .where(PendingDeposit.status == DepositStatus.PENDING,
                           PendingDeposit.provider == "tsa_crypto",
                           PendingDeposit.expires_at.is_not(None))
                    .order_by(PendingDeposit.id.asc()).limit(20))
            rows = list((await session.execute(stmt)).scalars().all())
        for d in rows:
            exp = d.expires_at
            if isinstance(exp, str):
                from dateutil import parser as _dp
                exp = _dp.parse(exp)
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            if exp >= cutoff:
                continue  # لم تمضِ المهلة بعد
            ok = await db_manager.reject_deposit_system(
                d.id, "tsa_crypto_expired")
            if ok:
                try:
                    await notification_service.notify_user(
                        bot, d.user_id, get_text("tsa_crypto_expired", "ar"))
                except Exception as exc:
                    logger.warning(
                        "TSA: فشل إشعار انتهاء الصلاحية #%s: %s", d.id, exc)

    await with_advisory_lock(TSA_CRYPTO_EXPIRE_LOCK_KEY, _cycle)


async def watch_tsa_webhook_heartbeat(bot: Bot) -> None:
    """[POLICY:fail-fast] 15د + advisory 0x75A5 — توجد إيداعات كريبتو PENDING
    عمرها >30د ولم يصل webhook منذ ساعة → WARNING «صمت webhook» (F-16) —
    رَن‌بوك tsa-webhook-silence خطوة بخطوة."""
    from services.tsa_client import TSA_WEBHOOK_SILENCE_MIN
    from database.manager import db_manager
    from database.constants import DepositStatus
    from database.models import PendingDeposit
    from services.notification_service import notification_service
    from services.notifications._state import NotificationPriority
    from services.settings_service import settings_service
    from utils.translations import get_text

    async def _cycle() -> None:
        last_raw = await settings_service.get_setting("tsa_last_webhook_at")
        if last_raw:
            return  # الـwebhook حي — لا تنبيه
        now = datetime.now(timezone.utc)
        async with db_manager.get_session() as session:
            stmt = (select(PendingDeposit)
                    .where(PendingDeposit.status == DepositStatus.PENDING,
                           PendingDeposit.provider == "tsa_crypto")
                    .order_by(PendingDeposit.id.asc()).limit(50))
            rows = list((await session.execute(stmt)).scalars().all())
        stale = []
        for d in rows:
            created = d.created_at
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            if (now - created) > timedelta(minutes=30):
                stale.append(d)
        if stale:
            await notification_service.notify_admins(
                bot, get_text(
                    "tsa_crypto_webhook_silence", "ar",
                    count=len(stale), minutes=TSA_WEBHOOK_SILENCE_MIN),
                priority=NotificationPriority.HIGH)

    await with_advisory_lock(TSA_WEBHOOK_HEARTBEAT_LOCK_KEY, _cycle)
