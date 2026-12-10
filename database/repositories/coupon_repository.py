"""coupon_repository.py — مستودع الكوبونات.

تم استخراجه من database/manager.py (God Class) في الجولة 5.
يحتوي على 3 دوال:
  - get_coupon
  - create_coupon
  - delete_coupon

ملاحظة: use_coupon حُذف سابقاً كـ dead code (انظر تعليق AUDIT-FIX-P6 CORE-030
في الـ manager الأصلي). منطق استخدام الكوبون الفعلي في coupon_service +
order_service.execute_purchase.
"""
import logging
from typing import Optional

from sqlalchemy import delete
from sqlalchemy.future import select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Coupon
from database.constants import CouponType

logger = logging.getLogger(__name__)


class CouponRepository:
    """مستودع الكوبونات — يُفوِّض إليه DatabaseManager كل عمليات Coupon."""

    def __init__(self, db_manager):
        self.db = db_manager

    async def get_coupon(self, code: str) -> Optional[Coupon]:
        """جلب بيانات كوبون بواسطة الكود الخاص به"""
        async with self.db.get_session() as session:  # 
            stmt = select(Coupon).where(Coupon.code == code)
            result = await session.execute(stmt)
            return result.scalar_one_or_none()

    async def create_coupon(self, code: str, type: CouponType, value: int, min_amount: int = 0, max_uses: int = 1, session: Optional[AsyncSession] = None, expires_at=None):
        """إنشاء كوبون خصم جديد"""
        _session = session
        should_commit = False
        if _session is None:
            _session = self.db.AsyncSessionLocal()
            should_commit = True

        try:
            coupon = Coupon(
                code=str(code).upper(),
                type=type,
                value=int(value),
                min_amount=int(min_amount),
                max_uses=int(max_uses),
                expires_at=expires_at,
            )
            _session.add(coupon)
            if should_commit:
                await _session.commit()
        except Exception:
            if should_commit:
                await _session.rollback()
            raise
        finally:
            if should_commit:
                await _session.close()

    async def delete_coupon(self, coupon_id: int, admin_id: int = 0) -> bool:
        """حذف كوبون من النظام — [P3-V2 / AD-5] مع تحقق وجود + AuditLog.

        كان يحذف مباشرة بلا فحص ويعيد True دائماً — حذف معرّف غير موجود
        كان يظهر «نجاحاً» وهمياً وبلا أي سجل تدقيق (AD-07).
        """
        async with self.db.get_session() as session:  #
            coupon = (await session.execute(
                select(Coupon).where(Coupon.id == int(coupon_id))
            )).scalar_one_or_none()
            if coupon is None:
                return False
            code = coupon.code
            await session.execute(
                delete(Coupon).where(Coupon.id == int(coupon_id)))
            await self.db.add_audit_log(
                admin_id=admin_id,
                action="DELETE_COUPON",
                target_type="COUPON",
                target_id=str(coupon_id),
                details=f"حذف الكوبون: {code}",
                session=session,
            )
            await session.commit()
            return True

    # use_coupon حُذِف — dead code. المنطق الفعلي لاستخدام
    # الكوبون مُضمَّن داخل order_service.execute_purchase / execute_cart_purchase
    # عبر coupon_service.validate_coupon + calculate_discount ثم increment_usage
    # (في coupon_service). الدالة هنا لم تُستدعَ في أي مكان في الكود.
