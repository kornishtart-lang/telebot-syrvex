"""
scheduler/__init__.py — Facade for the scheduler package.

The package contains:
- ``advisory_lock.py`` — generic ``with_advisory_lock`` utility (kept for
  future cross-instance mutual-exclusion needs; no current caller uses it
  after v2.0 cleanup, but it is harmless and may be useful again).
- ``referral_jobs.py`` — referral commission reconciliation (every 5 min).
  This is a cross-cutting cron with no provider-specific dependency.
- ``registration.py`` — ``register_all_jobs`` registers all 3 remaining crons:
  lock renewal, daily report, commission reconciliation.

Symbols re-exported here are only the ones still consumed by main.py and
the test suite.
"""

# Advisory lock helper — generic utility, kept for future use.
from scheduler.advisory_lock import (  # noqa: F401
    with_advisory_lock,
)
# Referral commission reconciliation cron.
from scheduler.referral_jobs import (  # noqa: F401
    reconcile_missing_referral_commissions_task,
)
# Registration (register_all_jobs only).
from scheduler.registration import (  # noqa: F401
    register_all_jobs,
)

__all__ = [
    # Advisory lock
    "with_advisory_lock",
    # Referral commission reconciliation
    "reconcile_missing_referral_commissions_task",
    # Registration
    "register_all_jobs",
]
