"""
notifications/admin.py — [Phase 19] Admin alert helpers.

Re-exports the admin-side symbols from notifications/_shared.py so callers
can import them from a logical location:

    from services.notifications.admin import (
        NotificationPriority,
        notify_admins,
        notify_admins_new_order,
        notify_admins_new_deposit,
        get_notify_admins_metrics,
        reset_notify_admins_metrics,
        _notify_admins_critical_failure,
    )

The NotificationService class itself stays unified in _shared.py (see the
module docstring there for the rationale). ``_notify_admins_critical_failure``
is re-exported from ``services.notification_admin_alerts`` (unchanged from
Phase 14).
"""

# [Phase 19] Admin-side notification functionality lives on the
# NotificationService class in _service.py (state/metrics in _state.py).
# [v2.1/Phase 10.5 BUGFIX] كان الاستيراد من _shared.py — وحدة غير موجودة
# (انقسمت إلى _state.py + _service.py في Phase 19 ولم تُحدَّث هذه الواجهة) —
# ما جعل استيراد هذا الملف يفشل بـ ModuleNotFoundError. أُصلح المسار فقط،
# دون أي تغيير في الرموز المُعادة تصديرها.
from services.notifications._state import (
    NotificationPriority,
    _PRIORITY_MAX_RETRIES,
    _metrics_notify_admins_total,
    _metrics_notify_admins_failed,
    get_notify_admins_metrics,
    reset_notify_admins_metrics,
)
from services.notifications._service import NotificationService

# Convenience aliases (bound to the actual staticmethod objects).
notify_admins = NotificationService.notify_admins
notify_admins_new_order = NotificationService.notify_admins_new_order
notify_admins_new_deposit = NotificationService.notify_admins_new_deposit

# _notify_admins_critical_failure was moved to notification_admin_alerts.py
# in Phase 14 (to keep notification_service.py under 500 lines). We re-export
# it from here for callers who want an "admin alerts" import path. The
# symbol's identity MUST be the same object as
# services.notification_admin_alerts._notify_admins_critical_failure — tests
# assert this via Facade integrity checks (test_phase18_hidden_bugs.py:409).
from services.notification_admin_alerts import (  # noqa: F401,E402
    _notify_admins_critical_failure,
)

__all__ = [
    "NotificationPriority",
    "NotificationService",
    "notify_admins",
    "notify_admins_new_order",
    "notify_admins_new_deposit",
    "get_notify_admins_metrics",
    "reset_notify_admins_metrics",
    "_PRIORITY_MAX_RETRIES",
    "_metrics_notify_admins_total",
    "_metrics_notify_admins_failed",
    "_notify_admins_critical_failure",
]
