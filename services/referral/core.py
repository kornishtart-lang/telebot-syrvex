"""
services/referral/core.py — [Phase 19] Core referral operations.

Contains the ``ReferralServiceCore`` mixin with the pure-lookup methods:
- ``register_referred_user``
- ``get_user_referrals``
- ``get_user_commissions``

These methods do NOT depend on other ReferralService methods, so they can
safely live in a separate file. The unified ``ReferralService`` class in
``services/referral/__init__.py`` inherits from this mixin (along with
``ReferralServiceCommission`` and ``ReferralServiceNotification``).
"""

import logging
from typing import Tuple, List

from database.manager import db_manager
from database.models import User, Referral, ReferralCommission

logger = logging.getLogger("services.referral_service")


class ReferralServiceCore:
    """Mixin: core referral lookup/registration methods.

    Combined with ``ReferralServiceCommission`` and
    ``ReferralServiceNotification`` in ``services/referral/__init__.py`` to
    form the unified ``ReferralService`` class. Tests assert
    ``hasattr(ReferralService, "clawback_commission_on_order")`` — that
    contract is preserved via inheritance.
    """

    async def register_referred_user(self, referrer_id: int, referred_user: User) -> Tuple[bool, str]:
        """تسجيل مستخدم جديد كـ 'محال' بواسطة 'محيل'."""
        try:
            if referrer_id == referred_user.telegram_id:
                return False, "لا يمكن للمستخدم إحالة نفسه."

            # التحقق مما إذا كان المستخدم المحال قد تم إحالته بالفعل
            existing_referral = await db_manager.get_referral_by_referred_id(referred_user.telegram_id)
            if existing_referral:
                return False, "المستخدم تم إحالته بالفعل."

            # إنشاء سجل الإحالة
            referral = await db_manager.create_referral(referrer_id, referred_user.telegram_id)
            if not referral:
                return False, "فشل في إنشاء سجل الإحالة."

            logger.info(f"تم تسجيل المستخدم {referred_user.telegram_id} كـ محال بواسطة {referrer_id}")
            return True, "تم التسجيل بنجاح."
        except Exception as e:
            logger.error(f"Error in register_referred_user: {e}")
            return False, f"خطأ داخلي: {str(e)}"

    # record_purchase حُذِف — كان test helper في كود
    # الإنتاج: يُنشئ mock Order مفقود من الـ DB ويستدعي distribute_commission_on_purchase
    # عليه. أي اختبار يستخدمه يجب أن يُنشئ Order حقيقي في الـ DB أو يُمرِّر mock
    # مباشرةً لـ distribute_commission_on_purchase. لا يوجد استدعاء للدالة في أي
    # مكان خارج الاختبارات (تم التحقق عبر grep).

    async def get_user_referrals(self, user_id: int) -> List[Referral]:
        """جلب قائمة المستخدمين الذين أحالهم مستخدم معين."""
        try:
            return await db_manager.get_referrals_for_user(user_id)
        except Exception as e:
            logger.error(f"Error in get_user_referrals: {e}")
            return []

    async def get_user_commissions(self, user_id: int) -> List[ReferralCommission]:
        """جلب قائمة عمولات الإحالة التي حصل عليها مستخدم معين."""
        try:
            return await db_manager.get_referral_commissions_for_user(user_id)
        except Exception as e:
            logger.error(f"Error in get_user_commissions: {e}")
            return []
