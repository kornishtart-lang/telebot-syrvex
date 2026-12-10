"""
notifications/_state.py — [Phase 19] Shared module-level state, the
NotificationPriority enum, metrics accessors, log-task tracking, and the
``_maybe_alert_consecutive_failures`` helper.

Kept separate from ``_service.py`` (which holds the NotificationService
class) so that both stay under the 500-line maintainability threshold
introduced in Phase 19. Tests assert identity-based equality on the
singletons (e.g. ``_log_tasks is _log_tasks``) and on the accessor
functions, so the symbols MUST be imported (not redefined) by
``_service.py`` and by the package ``__init__.py``.
"""

import asyncio
import logging
from enum import Enum
from typing import Dict, Set

# [VULN-5.7] PII redaction helper — applied to every payload destined for
# LOG_CHANNEL_ID before the actual bot.send_message call. Imported here
# (rather than inside _maybe_alert_consecutive_failures) because both
# _service.py and _state.py need it; consolidating the import avoids
# subtle drift in the redaction policy between the two modules.
from config.settings import ADMIN_IDS, LOG_CHANNEL_ID  # noqa: F401 — re-exported for tests
from utils.log_redaction import redact_pii  # noqa: F401 — used by _service.py too

logger = logging.getLogger("services.notification_service")


# NotificationPriority — تصنيف أولوية الإشعارات.
# كل أولوية لها max_retries مختلفة + exponential backoff. CRITICAL يُحفِّز
# escalation لـ LOG_CHANNEL لو كل الأدمن فشلوا.
class NotificationPriority(Enum):
    """ أولويات الإشعارات الإدارية.

    - LOW: معلوماتي — محاولة واحدة فقط، لا retry.
    - NORMAL: تنبيه عادي — محاولتان مع backoff.
    - HIGH: حرج — 3 محاولات مع backoff أطول.
    - CRITICAL: وجودي — 5 محاولات + escalation لـ LOG_CHANNEL لو كل الأدمن فشلوا.
    """
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    CRITICAL = "critical"


# إعدادات retry لكل أولوية.
_PRIORITY_MAX_RETRIES: Dict[NotificationPriority, int] = {
    NotificationPriority.LOW: 1,
    NotificationPriority.NORMAL: 2,
    NotificationPriority.HIGH: 3,
    NotificationPriority.CRITICAL: 5,
}

# metrics counters (بسيطة — module-level لتفادي prometheus dependency).
_metrics_notify_admins_total: Dict[str, int] = {p.value: 0 for p in NotificationPriority}
_metrics_notify_admins_failed: Dict[str, int] = {p.value: 0 for p in NotificationPriority}


def get_notify_admins_metrics() -> Dict[str, Dict[str, int]]:
    """ يُرجع metrics لـ notify_admins (للـ /metrics endpoint).

    Returns:
        dict: {"total": {priority: count}, "failed": {priority: count}}
    """
    return {
        "total": dict(_metrics_notify_admins_total),
        "failed": dict(_metrics_notify_admins_failed),
    }


def reset_notify_admins_metrics() -> None:
    """ يُعيد تعيين counters (للاختبارات)."""
    for k in _metrics_notify_admins_total:
        _metrics_notify_admins_total[k] = 0
    for k in _metrics_notify_admins_failed:
        _metrics_notify_admins_failed[k] = 0


# مُتتبِّع مهام log_to_channel — يسمح لـ flush_log_tasks بانتظارها
# قبل الإيقاف. الكود القديم كان يُنشئ asyncio.create_task بدون tracking، فلو البوت
# توقف، السجل يُفقد. الآن نُضيف كل task للـ set ونُزيلها عند الانتهاء (done_callback).
# الـ set هو module-level (مشترك بين كل الاستدعاءات) لكن asyncio.create_task مرتبط
# بـ event loop الحالي، فلو البوت يُعاد تشغيله في نفس العملية (نادر)، الـ set القديم
# يُستبدل. هذا مقبول لأن flush_log_tasks يُستدعى فقط في graceful_shutdown.
_log_tasks: Set[asyncio.Task] = set()

# تتبُّع فشل notify_user — عداد متزامن (thread-safe
# ضمن event loop واحد). يُستخدم لرصد الانقطاعات المستمرة في إرسال الرسائل
# (مثلاً لو Telegram API معطّل لفترة طويلة، العداد يرتفع ونُنبِّه الأدمن).
_notify_user_failures: int = 0
# عتبة التنبيه — لو فشل notify_user هذا العدد من المرات المتتالية،
# نُنبِّه الأدمن (تجنُّب spam في الفشل الفردي).
_NOTIFY_USER_ALERT_THRESHOLD = 50


def get_notify_user_failures() -> int:
    """ يُرجع عدد فشل notify_user المتتالي (للمراقبة)."""
    return _notify_user_failures


def reset_notify_user_failures() -> None:
    """ يُعيد تعيين عداد الفشل (يُستدعى بعد تنبيه الأدمن)."""
    global _notify_user_failures
    _notify_user_failures = 0


async def _maybe_alert_consecutive_failures() -> None:
    """ لو فشل notify_user للـ threshold، نُنبِّه الأدمن.

    نُسجِّل في الـ log channel (لو مُهيَّأ) بدل إرسال رسالة لكل أدمن (تفادي spam).
    لو LOG_CHANNEL_ID غير مُهيَّأ، نسجّل فقط في الـ logger (لا تنبيه مباشر).
    هذا آمن للاستدعاء من notify_user (الـ bot غير متاح هناك — نستخدم log channel).
    """
    global _notify_user_failures
    if _notify_user_failures < _NOTIFY_USER_ALERT_THRESHOLD:
        return
    if _notify_user_failures == _NOTIFY_USER_ALERT_THRESHOLD:
        # نسجّل مرة واحدة عند الوصول للـ threshold (لا نكرر في كل فشل بعده).
        logger.critical(
            f"notify_user failed {_notify_user_failures} consecutive times. "
            f"Telegram API may be down or bot may be rate-limited globally. "
            f"Check @BotFather status and Telegram API status page."
        )
        # محاولة إرسال للـ log channel (لو مُهيَّأ). لا نُطلق استثناء لو فشل.
        try:
            if LOG_CHANNEL_ID:
                from aiogram import Bot
                from config.settings import BOT_TOKEN
                if BOT_TOKEN:
                    bot = Bot(token=BOT_TOKEN)
                    try:
                        # [VULN-5.7] Redact PII before sending to the shared log channel.
                        # This particular alert contains no end-user PII but we apply
                        # redaction defensively in case future edits add caller-supplied text.
                        safe_text = redact_pii(
                            f"🚨 <b>تنبيه: فشل متتالي في notify_user</b>\n\n"
                            f"عدد الفشل المتتالي: <b>{_notify_user_failures}</b>\n"
                            f"قد تكون Telegram API معطّلة أو البوت محروم مؤقتاً.\n"
                            f"تحقّق من status.telegram.org و @BotFather."
                        )
                        await bot.send_message(
                            LOG_CHANNEL_ID,
                            safe_text,
                        )
                    finally:
                        await bot.session.close()
        except Exception as e:
            logger.warning(f"Failed to alert log channel: {e}")


# ─────────────────────────────────────────────────────────────────────────
# flush_log_tasks — يُستدعى في graceful_shutdown قبل إغلاق
# bot.session لضمان عدم فقدان سجلات log_to_channel المعلَّقة.
# ─────────────────────────────────────────────────────────────────────────
async def flush_log_tasks() -> None:
    """ ينتظر كل مهام log_to_channel المعلَّقة.

    يُستدعى في graceful_shutdown قبل إغلاق bot.session. لو لم نستدعِها، الـ tasks
    المعلَّقة ستُلغى عند إغلاق الـ event loop والسجل يُفقد.

    آمنة للاستدعاء حتى لو لم تكن هناك مهام معلَّقة (no-op).
    آمنة للاستدعاء المتعدد (كل استدعاء ينتظر نفس الـ set — لكن الـ set قد يتغير
    أثناء الانتظار لو أُضيفت مهام جديدة، وهذا مقبول لأن graceful_shutdown يجب
    أن يكون آخر استدعاء في دورة حياة البوت).
    """
    if not _log_tasks:
        return
    pending = list(_log_tasks)
    logger.info(f"flush_log_tasks: waiting for {len(pending)} pending log tasks")
    await asyncio.gather(*pending, return_exceptions=True)
    logger.info("flush_log_tasks: all pending log tasks completed")
