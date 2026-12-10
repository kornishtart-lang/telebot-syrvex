"""
notifications/__init__.py — [Phase 19] Facade for the notifications package.

Backward-compatibility shim: re-exports EVERY public symbol that was available
from ``services.notification_service`` (the original flat module) so that
all existing imports of the form:

    from services.notification_service import notification_service
    from services.notification_service import _notify_admins_critical_failure
    from services.notification_service import NotificationService
    from services.notification_service import NotificationPriority, _PRIORITY_MAX_RETRIES
    from services.notification_service import get_notify_admins_metrics, reset_notify_admins_metrics
    from services.notification_service import get_notify_user_failures, reset_notify_user_failures
    from services.notification_service import flush_log_tasks, _log_tasks

continue to work without any caller changes.

Internal structure:
- ``_state.py`` — NotificationPriority enum, _PRIORITY_MAX_RETRIES, metrics
  counters + accessors, _log_tasks + flush_log_tasks, _notify_user_failures
  + accessors, _maybe_alert_consecutive_failures.
- ``_service.py`` — NotificationService class + notification_service /
  notification_manager singletons.
- ``user.py`` — re-exports user-side symbols.
- ``admin.py`` — re-exports admin-side symbols + _notify_admins_critical_failure.
"""

# [Phase 19] State + helpers from _state.py.
from services.notifications._state import (  # noqa: F401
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
)

# [Phase 19] NotificationService class + singletons from _service.py.
from services.notifications._service import (  # noqa: F401
    NotificationService,
    notification_service,
    notification_manager,
)

# [Phase 19] _notify_admins_critical_failure re-export (originally from
# services.notification_admin_alerts; re-exported by notification_service
# since Phase 14).
from services.notification_admin_alerts import _notify_admins_critical_failure  # noqa: F401

__all__ = [
    # Enum + retry config
    "NotificationPriority",
    "_PRIORITY_MAX_RETRIES",
    # Metrics state + accessors
    "_metrics_notify_admins_total",
    "_metrics_notify_admins_failed",
    "get_notify_admins_metrics",
    "reset_notify_admins_metrics",
    # User-failure tracking state + accessors
    "_notify_user_failures",
    "_NOTIFY_USER_ALERT_THRESHOLD",
    "get_notify_user_failures",
    "reset_notify_user_failures",
    "_maybe_alert_consecutive_failures",
    # Log-channel task tracking
    "_log_tasks",
    "flush_log_tasks",
    # The class + singletons
    "NotificationService",
    "notification_service",
    "notification_manager",
    # Critical-failure alert (re-export from notification_admin_alerts)
    "_notify_admins_critical_failure",
]
