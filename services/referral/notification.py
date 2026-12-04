"""
services/referral/notification.py — [Phase 19] Referral-related notifications.

Contains the ``ReferralServiceNotification`` mixin with notification helpers:
- ``_notify_referrer_deposit_commission``
- ``notify_referrer_new_signup``
- ``_notify_referrer_signup_bonus``

All three lazy-import ``services.notification_service.notification_service``
to avoid a circular import (notification_service is itself split in Phase 19
and may lazy-import referral_service).

``_notify_referrer_signup_bonus`` appears to have no internal callers in the
current codebase — it's preserved for backward compatibility (external
callers may invoke it via ``referral_service._notify_referrer_signup_bonus``).
"""

import logging

from database.manager import db_manager
from utils.translations import get_text, get_user_language  # i18n

logger = logging.getLogger("services.referral_service")


class ReferralServiceNotification:
    """Mixin: referral-related notification helpers.

    These methods lazy-import ``services.notification_service`` (which is
    itself split in Phase 19) to avoid a circular import.
    """

    async def _notify_referrer_deposit_commission(
        self, bot, referrer_id: int, referred_id: int, commission_amount: int
    ) -> None:
        """إرسال إشعار للمحيل عند حصوله على عمولة شحن رصيد — جلب لغة المحيل"""
        try:
            amount_usd = commission_amount / 100
            # جلب user object للمحيل لمعرفة لغته
            referrer = await db_manager.get_user(referrer_id)
            from config.settings import DEFAULT_LANGUAGE
            lang = get_user_language(referrer) if referrer else DEFAULT_LANGUAGE  # 
            msg = get_text("notify_referrer_commission", lang, referred_id=referred_id, amount=amount_usd)
            await bot.send_message(referrer_id, msg, parse_mode="HTML")
        except Exception as e:
            logger.warning(f"فشل إرسال إشعار عمولة الإحالة للمحيل {referrer_id}: {e}")

    async def notify_referrer_new_signup(
        self, bot, referrer_id: int, referred_id: int, signup_bonus: int = 0
    ) -> None:
        """إشعار المحيل عند انضمام شخص عبر رابطه — جلب لغة المحيل"""
        try:
            # جلب user object للمحيل لمعرفة لغته
            referrer = await db_manager.get_user(referrer_id)
            from config.settings import DEFAULT_LANGUAGE  # 
            lang = get_user_language(referrer) if referrer else DEFAULT_LANGUAGE  # 
            if signup_bonus > 0:
                msg = get_text("notify_referrer_signup_with_bonus", lang,
                               referred_id=referred_id, bonus=signup_bonus / 100)
            else:
                msg = get_text("notify_referrer_signup_no_bonus", lang, referred_id=referred_id)
            # [Phase 19] Lazy-import to avoid circular import with notification_service.
            from services.notification_service import notification_service
            await notification_service.notify_user(bot, referrer_id, msg)
        except Exception as e:
            logger.warning(f"فشل إرسال إشعار انضمام للمحيل {referrer_id}: {e}")

    async def _notify_referrer_signup_bonus(
        self, bot, referrer_id: int, referred_id: int, bonus_amount: int
    ) -> None:
        """إرسال إشعار للمحيل عند حصوله على مكافأة تسجيل — جلب لغة المحيل"""
        try:
            amount_usd = bonus_amount / 100
            # جلب user object للمحيل لمعرفة لغته
            referrer = await db_manager.get_user(referrer_id)
            from config.settings import DEFAULT_LANGUAGE  # 
            lang = get_user_language(referrer) if referrer else DEFAULT_LANGUAGE  # 
            msg = get_text("notify_referrer_signup_bonus", lang, referred_id=referred_id, amount=amount_usd)
            # [Phase 19] Lazy-import to avoid circular import with notification_service.
            from services.notification_service import notification_service
            await notification_service.notify_user(bot, referrer_id, msg)
        except Exception as e:
            logger.warning(f"فشل إرسال إشعار مكافأة تسجيل للمحيل {referrer_id}: {e}")
