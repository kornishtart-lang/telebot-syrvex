"""
notification_service.py — [Phase 19] Facade shim.

The actual implementation now lives in the ``services.notifications`` package
(``services/notifications/_shared.py`` for the NotificationService class and
shared state, ``services/notifications/user.py`` for user-facing helpers,
``services/notifications/admin.py`` for admin alerts).

This file remains as a permanent Facade shim so that all existing imports
of the form ``from services.notification_service import X`` continue to work
without any caller changes. The re-exports below cover every public symbol
that was previously available here.
"""

# [Phase 19] Tests use ``patch("services.notification_service.asyncio.sleep", ...)``
# and similar patches that require ``asyncio`` to be accessible as a module
# attribute. Importing it here preserves that contract.
import asyncio  # noqa: F401

# [Phase 19] Re-export everything from the new package, including symbols
# that were NOT in the original __all__ but ARE imported by tests/callers.
from services.notifications import (  # noqa: F401
    NotificationPriority,
    _PRIORITY_MAX_RETRIES,
    _metrics_notify_admins_total,
    _metrics_notify_admins_failed,
    get_notify_admins_metrics,
    reset_notify_admins_metrics,
    _notify_user_failures,
    _NOTIFY_USER_ALERT_THRESHOLD,
    get_notify_user_failures,
    reset_notify_user_failures,
    _maybe_alert_consecutive_failures,
    _log_tasks,
    flush_log_tasks,
    NotificationService,
    notification_service,
    notification_manager,
    _notify_admins_critical_failure,
)

# [Phase 19] Some tests patch services.notification_service.LOG_CHANNEL_ID
# and services.notification_service.ADMIN_IDS directly. Re-export them for
# that purpose. Other modules import them from config.settings — we don't
# break them.
from config.settings import ADMIN_IDS, LOG_CHANNEL_ID  # noqa: F401

__all__ = [
    "NotificationPriority",
    "_PRIORITY_MAX_RETRIES",
    "_metrics_notify_admins_total",
    "_metrics_notify_admins_failed",
    "get_notify_admins_metrics",
    "reset_notify_admins_metrics",
    "_notify_user_failures",
    "_NOTIFY_USER_ALERT_THRESHOLD",
    "get_notify_user_failures",
    "reset_notify_user_failures",
    "_maybe_alert_consecutive_failures",
    "_log_tasks",
    "flush_log_tasks",
    "NotificationService",
    "notification_service",
    "notification_manager",
    "_notify_admins_critical_failure",
]
