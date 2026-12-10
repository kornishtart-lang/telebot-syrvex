# دمج الخدمتين في ملف واحد موحد (Zero-Trust Merge)
# هذا الملف هو المرجع الوحيد (Single Source of Truth) لخدمة المستخدمين
import logging
from typing import Tuple, List, Optional, Dict, Any
from sqlalchemy.future import select
from sqlalchemy import String, func

from database.manager import db_manager
from database.models import User, Order
from services.wallet_service import wallet_service

logger = logging.getLogger(__name__)


def _escape_like(query: str) -> str:
    """Escape LIKE wildcards so user input is treated literally.

    Backslash is escaped first (so an attacker cannot use `\\%` to undo our
    escaping), then `%` and `_` are prefixed with `\\`. The caller must pass
    `escape="\\\\"` to `ilike()` so the database engine interprets the
    backslash as the escape character.
    """
    if not isinstance(query, str):
        return ""
    return query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class UserService:
    # [P3-V2 / AD-7 / AD-09-9] حد نتائج بحث المستخدمين — يعرضه المعالج
    # كتنبيه قص عند بلوغه (كان العدد يوهم الاكتمال).
    SEARCH_USERS_LIMIT = 20

    """خدمة إدارة بيانات المستخدمين — النسخة الموحدة الشاملة"""

    async def get_user_by_telegram_id(self, telegram_id: int) -> User:
        """جلب بيانات مستخدم بواسطة معرف تيليجرام"""
        return await db_manager.get_user(telegram_id)

    async def get_or_create_user(self, telegram_id: int, referrer_id: Optional[int] = None, **kwargs) -> User:
        """جلب بيانات مستخدم أو إنشاؤه إذا لم يكن موجوداً"""
        return await db_manager.get_or_create_user(telegram_id, referrer_id=referrer_id, **kwargs)

    async def get_user_orders(self, user_id: int, limit: int = 10) -> List[Order]:
        """جلب قائمة طلبات المستخدم"""
        return await db_manager.get_user_orders(user_id, limit=limit)

    async def update_language(self, user_id: int, new_lang: str):
        """تحديث لغة المستخدم وتوثيق ذلك في سجل العمليات"""
        await db_manager.update_user_language(user_id, new_lang)
        await db_manager.add_audit_log(
            admin_id=user_id,
            action="LANGUAGE_CHANGE",
            target_type="User",
            target_id=str(user_id),
            details=f"تغيير اللغة إلى {new_lang}"
        )

    async def update_user_balance_admin(self, target_uid: int, new_balance_cents: int, admin_id: int) -> Tuple[bool, str, int]:
        """تحديث رصيد مستخدم من قبل المشرف مع ضمان الذرية (Atomicity)"""
        try:
            async with db_manager.get_session() as session:
                stmt = select(User).where(User.telegram_id == target_uid).with_for_update()
                result = await session.execute(stmt)
                target_user = result.scalar_one_or_none()

                if not target_user:
                    return False, "المستخدم غير موجود.", 0

                actual_diff_cents = new_balance_cents - target_user.balance

                success, result_msg = await wallet_service.update_balance(
                    target_uid=target_uid,
                    delta_cents=actual_diff_cents,
                    log_type="ADMIN_ADJUST",
                    reason=f"تعديل إداري مباشر للرصيد إلى {new_balance_cents / 100:.2f}$",
                    op_admin_id=admin_id,
                    session=session
                )

                if success:
                    await db_manager.add_audit_log(
                        admin_id=admin_id,
                        action="UPDATE_BALANCE",
                        target_type="USER",
                        target_id=str(target_uid),
                        details=f"الرصيد الجديد: {new_balance_cents / 100:.2f}$",
                        session=session
                    )
                    await session.commit()
                    return True, "تم تحديث الرصيد بنجاح.", actual_diff_cents
                else:
                    return False, result_msg, 0

        except Exception as e:
            logger.error(f"خطأ في دالة update_user_balance_admin: {e}")
            return False, "خطأ داخلي أثناء تحديث الرصيد.", 0

    async def search_users_advanced(self, query: str, limit: int = None) -> List[User]:
        """بحث متقدم عن المستخدمين بالاسم أو المعرف أو اليوزرنيم.

        LIKE wildcard injection prevention.
        Previously the raw query was wrapped as `f"%{query}%"` and fed to
        `ilike()`. An admin (or attacker who compromised an admin session)
        entering `%admin%` would match every row containing the literal
        substring "admin", and `_` would match any single char — wildcard
        injection. We now escape `\\`, `%`, and `_` and pass `escape="\\"`
        to `ilike()` so user input is treated literally.
        """
        # VULN-4.7: escape LIKE wildcards so user input is treated literally.
        if limit is None:
            limit = self.SEARCH_USERS_LIMIT
        escaped_query = _escape_like(query)
        async with db_manager.get_session() as session:
            search_filter = f"%{escaped_query}%"
            stmt = select(User).where(
                (User.username.ilike(search_filter, escape="\\")) |
                (User.first_name.ilike(search_filter, escape="\\")) |
                (User.last_name.ilike(search_filter, escape="\\")) |
                (func.cast(User.telegram_id, String).ilike(search_filter, escape="\\"))
            # [P3-V2 / AD-7 / AD-09-9] ترتيب حتمي (كان بلا order_by — نتيجة
            # متغيرة بين الاستعلامات لنفس البحث).
            ).order_by(User.telegram_id.asc()).limit(limit)
            result = await session.execute(stmt)
            return result.scalars().all()

    async def get_user_dossier(self, telegram_id: int) -> Optional[Dict[str, Any]]:
        """جلب ملف شامل (Dossier) للمستخدم"""
        from database.models import Referral, ReferralCommission, OrderStatus

        async with db_manager.get_session() as session:
            user = await self.get_user_by_telegram_id(telegram_id)
            if not user:
                return None

            orders_stmt = select(
                func.count(Order.id).label("total"),
                func.sum(Order.price_usd).filter(Order.status == OrderStatus.COMPLETED).label("total_spent")
            ).where(Order.user_id == telegram_id)
            orders_res = await session.execute(orders_stmt)
            orders_data = orders_res.first()

            referrals_count_stmt = select(func.count(Referral.id)).where(Referral.referrer_id == telegram_id)
            referrals_count = await session.execute(referrals_count_stmt)

            commissions_sum_stmt = select(func.sum(ReferralCommission.amount)).join(Referral).where(Referral.referrer_id == telegram_id)
            commissions_sum = await session.execute(commissions_sum_stmt)

            referrer_stmt = select(User).join(Referral, User.telegram_id == Referral.referrer_id).where(Referral.referred_id == telegram_id)
            referrer_res = await session.execute(referrer_stmt)
            referrer = referrer_res.scalar_one_or_none()

            return {
                "user": user,
                "orders_count": orders_data.total or 0,
                "total_spent": (orders_data.total_spent or 0) / 100,
                "referrals_count": referrals_count.scalar() or 0,
                "total_commissions": (commissions_sum.scalar() or 0) / 100,
                "referrer": referrer
            }

user_service = UserService()
