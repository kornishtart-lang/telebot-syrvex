"""
notifications/user.py — [Phase 19] User-facing notification helpers.

Re-exports the user-side symbols from notifications/_shared.py so callers
can import them from a logical location:

    from services.notifications.user import (
        notification_service,
        NotificationService,
        notify_order_status_change,
        notify_balance_change,
        get_notify_user_failures,
        reset_notify_user_failures,
        flush_log_tasks,
    )

The NotificationService class itself stays unified in _shared.py (see the
module docstring there for the rationale).
"""

# [Phase 19] All user-side notification functionality lives on the
# NotificationService class in _service.py (failure tracking in _state.py).
# [v2.1/Phase 10.5 BUGFIX] كان الاستيراد من _shared.py — وحدة غير موجودة
# (انقسمت إلى _state.py + _service.py في Phase 19 ولم تُحدَّث هذه الواجهة) —
# ما جعل استيراد هذا الملف يفشل بـ ModuleNotFoundError. أُصلح المسار فقط.
from services.notifications._service import (
    NotificationService,
    notification_service,
)
from services.notifications._state import (
    get_notify_user_failures,
    reset_notify_user_failures,
    flush_log_tasks,
)

# Convenience aliases (bound to the actual staticmethod objects).
notify_user = NotificationService.notify_user
notify_order_status_change = NotificationService.notify_order_status_change
notify_balance_change = NotificationService.notify_balance_change

__all__ = [
    "NotificationService",
    "notification_service",
    "notify_user",
    "notify_order_status_change",
    "notify_balance_change",
    "get_notify_user_failures",
    "reset_notify_user_failures",
    "flush_log_tasks",
]
