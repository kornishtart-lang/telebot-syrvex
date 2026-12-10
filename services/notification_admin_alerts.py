"""notification_admin_alerts — تنبيهات الأدمن الحرجة (المنقولة).

 تم نقل `_notify_admins_critical_failure` من `notification_service.py`
(548 سطر، تجاوز 48 سطر) للحفاظ على قاعدة الـ 500 سطر. الـ Facade الأصلي
يُعيد تصدير الدالة للحفاظ على توافق كل callers الحاليين.

تمت إضافة rate limiter لمنع flood التنبيهات في حال فشل متكرر.
يتم تطبيق redact_pii على الرسالة قبل الإرسال للأدمن أيضاً (defence-in-depth).
"""
import logging
import time
from collections import defaultdict
from typing import Dict, List, Optional

# [VULN-5.7] PII redaction — admin DMs may include caller-supplied text that
# contains user identifiers (e.g. "user 123456789 refund failed").
from utils.log_redaction import redact_pii

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────
# [VULN-5.6] Rate limiter — in-memory, per-process.
# Two layers:
# 1. Per-key limit: max RATE_LIMIT_MAX alerts per alert_key per window.
# Callers pass alert_key="low_balance" / "refund_failure" /
# "stuck_order:<id>" so unrelated alert types are NOT throttled together.
# 2. Global limit: max RATE_LIMIT_GLOBAL_MAX alerts per window across ALL
# keys — protects against alert-storm from many distinct failure types.
# Tunable defaults: 10 alerts/min per key, 100/min global. These are conservative
# enough to break alert storms while still notifying operators of genuine
# critical failures.
# ─────────────────────────────────────────────────────────────────────────
RATE_LIMIT_WINDOW: int = 60          # seconds
RATE_LIMIT_MAX: int = 10             # per alert_key per window
RATE_LIMIT_GLOBAL_MAX: int = 100     # total per window across all keys
_GLOBAL_KEY: str = "_global"

_alert_history: Dict[str, List[float]] = defaultdict(list)


def _prune_history(key: str, now: float) -> List[float]:
    """Drop entries older than RATE_LIMIT_WINDOW for the given key."""
    history = _alert_history.get(key, [])
    fresh = [t for t in history if now - t < RATE_LIMIT_WINDOW]
    _alert_history[key] = fresh
    return fresh


def _is_rate_limited(alert_key: Optional[str], now: float) -> bool:
    """Return True if the alert should be suppressed."""
    # Per-key check
    if alert_key:
        per_key = _prune_history(alert_key, now)
        if len(per_key) >= RATE_LIMIT_MAX:
            logger.warning(
                f"Rate limit hit for alert_key={alert_key} "
                f"({len(per_key)} in last {RATE_LIMIT_WINDOW}s) — suppressing"
            )
            return True
        _alert_history[alert_key].append(now)

    # Global check (counts the just-added per-key entry too)
    glob = _prune_history(_GLOBAL_KEY, now)
    if len(glob) >= RATE_LIMIT_GLOBAL_MAX:
        logger.warning(
            f"Global alert rate limit hit "
            f"({len(glob)} in last {RATE_LIMIT_WINDOW}s) — suppressing"
        )
        # Roll back the per-key append we just made so the next call has a fair shot
        if alert_key and _alert_history[alert_key] and _alert_history[alert_key][-1] == now:
            _alert_history[alert_key].pop()
        return True
    _alert_history[_GLOBAL_KEY].append(now)
    return False


def reset_alert_rate_limiter() -> None:
    """Clear the rate-limiter state — used by tests."""
    _alert_history.clear()


# ─────────────────────────────────────────────────────────────────────────
# _notify_admins_critical_failure — انتُقلت حرفيًا من
# notification_service.py دون أي تغيير في المنطق (نقل فقط).
# notification_service.py يستورد هذه الدالة من هنا ويُعيد تصديرها (re-export)
# للحفاظ على توافق كل الـ callers الحاليين.
# ─────────────────────────────────────────────────────────────────────────
async def _notify_admins_critical_failure(
    message: str,
    alert_key: Optional[str] = None,
) -> None:
    """ Send critical alert to all admin IDs.

     استخدام Singleton Bot بدل إنشاء Bot() جديد لكل استدعاء.
    الكود القديم كان يُنشئ Bot(token=BOT_TOKEN) في كل مرة ثم يُغلقه — هذا يُهدر
    الموارد (TCP connection pool)، قد يُفعّل rate-limit من Telegram، ويُبطّئ
    التنبيهات الحرجة. الآن نُعيد استخدام بوت مُشترَك على مستوى الـ module.

    البوت يُحقَن عبر set_admin_notifier_bot(bot) عند بدء التشغيل (main.py) بعد
    إنشاء الـ Bot الفعلي. إذا لم يُحقَن بعد (مثلاً استدعاء قبل on_startup)،
    نُسجّل تحذيراً ونُحاول إنشاء بوت مؤقت كـ fallback (مع إغلاقه بعد الاستخدام).
    هذا يضمن عدم كسر أي استدعاء حالي للدالة.

    Rate limiter — callers SHOULD pass ``alert_key`` to deduplicate
    related alerts. Alerts sharing the same key are throttled to
    RATE_LIMIT_MAX per RATE_LIMIT_WINDOW. A global cap (RATE_LIMIT_GLOBAL_MAX)
    protects against alert storms spanning many distinct keys. Suppressed
    alerts are logged at WARNING level so operators can still see the storm.

    ``message`` is run through ``redact_pii`` before being sent to
    each admin — admin DMs may include caller-supplied text that contains
    Telegram IDs, phone numbers, or other PII. Existing length truncation
    (``[:1900]``) is preserved.

    Args:
        message: Alert body (will be PII-redacted and truncated to 1900 chars).
        alert_key: Optional dedup key (e.g. "low_balance", "refund_failure",
            ``f"stuck_order:{order_id}"``). Alerts with the same key share
            a per-key rate-limit budget.
    """
    # [VULN-5.6] Rate-limit BEFORE any work — even before PII redaction — so a
    # storm cannot overwhelm the redaction regex itself.
    if _is_rate_limited(alert_key, time.time()):
        return

    # [VULN-5.7] Redact PII defensively (admin DMs may forward user-supplied text).
    safe_message = redact_pii(message)[:1900]

    try:
        from config.settings import ADMIN_IDS
        # Import directly from services.admin_notifier (the canonical home
        # since Phase 3 / Section B / Move 2).
        from services.admin_notifier import _get_admin_notifier_bot
        bot = _get_admin_notifier_bot()
        if bot is None:
            logger.error(
                "[ADMIN-NOTIFY] Singleton Bot not injected yet — falling back to "
                "temporary Bot instance. Call set_admin_notifier_bot(bot) at startup."
            )
            # Fallback: أنشئ بوت مؤقت (يُغلق بعد الاستخدام) لتفادي فقدان التنبيه
            from aiogram import Bot
            from config.settings import BOT_TOKEN
            if not BOT_TOKEN:
                logger.error("[ADMIN-NOTIFY] BOT_TOKEN missing — cannot send alert")
                return
            bot = Bot(token=BOT_TOKEN)
            try:
                for admin_id in ADMIN_IDS:
                    try:
                        await bot.send_message(admin_id, safe_message)
                    except Exception as e:
                        logger.error(f"[ADMIN-NOTIFY] Failed to notify {admin_id}: {e}")
            finally:
                await bot.session.close()
            return
        # المسار الرئيسي: استخدم Singleton Bot (لا إغلاق — يُغلَق عند shutdown)
        for admin_id in ADMIN_IDS:
            try:
                await bot.send_message(admin_id, safe_message)
            except Exception as e:
                logger.error(f"[ADMIN-NOTIFY] Failed to notify {admin_id}: {e}")
    except Exception as e:
        logger.error(f"[ADMIN-NOTIFY] Critical failure: {e}")


__all__ = [
    "_notify_admins_critical_failure",
    "reset_alert_rate_limiter",
    "RATE_LIMIT_WINDOW",
    "RATE_LIMIT_MAX",
    "RATE_LIMIT_GLOBAL_MAX",
]
