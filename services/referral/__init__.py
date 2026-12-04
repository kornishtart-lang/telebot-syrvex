"""
services/referral/__init__.py — [Phase 19] Facade for the referral package.

Defines the unified ``ReferralService`` class as a composition of three
mixins (core / commission / notification) and creates the singleton
``referral_service`` instance.

Backward compatibility: the old ``services.referral_service`` module path
still works via the Facade shim at ``services/referral_service.py``, which
re-exports ``ReferralService`` and ``referral_service`` from here.
"""

from services.referral.core import ReferralServiceCore
from services.referral.commission import ReferralServiceCommission
from services.referral.notification import ReferralServiceNotification


class ReferralService(
    ReferralServiceCore,
    ReferralServiceCommission,
    ReferralServiceNotification,
):
    """خدمة إدارة نظام الإحالة — [Phase 19] unified via mixin composition.

    The class is composed of three mixins, each living in its own file:
    - ``ReferralServiceCore`` (``core.py``): register_referred_user,
      get_user_referrals, get_user_commissions.
    - ``ReferralServiceCommission`` (``commission.py``):
      distribute_commission_on_purchase, distribute_signup_bonus,
      distribute_commission_on_deposit, clawback_commission_on_order.
    - ``ReferralServiceNotification`` (``notification.py``):
      _notify_referrer_deposit_commission, notify_referrer_new_signup,
      _notify_referrer_signup_bonus.

    All public methods are accessible on both the class and the singleton
    instance, preserving the test contract
    ``hasattr(ReferralService, "clawback_commission_on_order")``.
    """

    pass


# Singleton — importable as ``from services.referral import referral_service``
# OR (via the Facade shim) as ``from services.referral_service import referral_service``.
referral_service = ReferralService()

__all__ = [
    "ReferralService",
    "referral_service",
    # Re-export mixins for callers who want type-specific references.
    "ReferralServiceCore",
    "ReferralServiceCommission",
    "ReferralServiceNotification",
]
