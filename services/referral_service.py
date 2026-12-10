"""
referral_service.py — [Phase 19] Facade shim.

The actual implementation now lives in the ``services.referral`` package
(``services/referral/core.py`` for registration + lookups,
``services/referral/commission.py`` for commission distribution + clawback,
``services/referral/notification.py`` for referral-related notifications,
``services/referral/__init__.py`` for the unified ``ReferralService`` class
composed via mixins and the singleton).

This file remains as a permanent Facade shim so that all existing imports
of the form ``from services.referral_service import X`` continue to work
without any caller changes. Three import styles are supported:

1. ``from services.referral_service import referral_service``  (singleton)
2. ``from services.referral_service import ReferralService``  (class)
3. ``from services import referral_service``  (module-level, then
   ``referral_service.referral_service.<method>``)
"""

# [Phase 19] Re-export the unified class + singleton.
from services.referral import (  # noqa: F401
    ReferralService,
    referral_service,
    ReferralServiceCore,
    ReferralServiceCommission,
    ReferralServiceNotification,
)

__all__ = [
    "ReferralService",
    "referral_service",
    "ReferralServiceCore",
    "ReferralServiceCommission",
    "ReferralServiceNotification",
]
