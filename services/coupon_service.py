import logging
from typing import List, Tuple, Optional
from sqlalchemy.future import select
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession

from database.manager import db_manager
from database.models import Coupon, Order
from database.constants import CouponType

logger = logging.getLogger(__name__)

class CouponService:
    """خدمة إدارة كوبونات الخصم"""
    
    async def get_coupons_paginated(self, page: int = 0, limit: int = 10) -> Tuple[List[Coupon], int]:
        """جلب قائمة الكوبونات بنظام الصفحات"""
        offset = page * limit
        async with db_manager.get_session() as session:
            total_stmt = select(func.count(Coupon.id))
            total_count = (await session.execute(total_stmt)).scalar()
            
            stmt = select(Coupon).order_by(Coupon.created_at.desc()).limit(limit).offset(offset)
            result = await session.execute(stmt)
            coupons = result.scalars().all()
        return coupons, total_count

    async def get_coupon_by_code(self, code: str) -> Optional[Coupon]:
        """جلب بيانات الكوبون بواسطة الكود"""
        return await db_manager.get_coupon(code)

    async def calculate_discount(self, coupon: Coupon, total_cents: int) -> int:
        """
        حساب قيمة الخصم بناءً على نوع الكوبون والمبلغ الإجمالي.
        """
        if not coupon or not coupon.is_active:
            return 0
            
        if total_cents < coupon.min_amount:
            return 0
            
        if coupon.type == CouponType.PERCENT:
            from decimal import Decimal, ROUND_HALF_UP
            discount_cents = int((Decimal(total_cents) * Decimal(coupon.value) / Decimal(100)).to_integral_value(rounding=ROUND_HALF_UP))
        else:
            discount_cents = int(coupon.value)
            
        return min(discount_cents, total_cents)

    async def validate_coupon(self, coupon_code: str, user_id: int, total_cents: int, session: Optional[AsyncSession] = None) -> Tuple[bool, str]:
        """
        التحقق من صحة الكوبون وصلاحيته للاستخدام مع دعم i18n عبر إرجاع مفاتيح الترجمة.

         تحذير تعاقدي: عند استدعاء هذه الدالة بدون `session` (مسار الـ cart display
        والإعلان عن صلاحية الكوبون قبل الـ checkout)، تكون النتيجة **استشارية فقط**. يمكن لسباق
        متزامن (مستخدم آخر يستهلك الكوبون بين التحقق والاستخدام) أن يجعل الكوبون غير صالح
        فعلياً عند تنفيذ الشراء. لذلك يجب إعادة التحقق داخل transaction مع `with_for_update()` في
        `execute_purchase` / `execute_cart_purchase` قبل احتساب الخصم (وهو ما يفعله الكود فعلاً عبر
        تمرير `session` في مسار الـ checkout).
        """
        if not coupon_code:
            return False, "err_coupon_no_code"
            
        _session = session
        if _session:
            stmt = select(Coupon).where(Coupon.code == coupon_code).with_for_update()
            res = await _session.execute(stmt)
            coupon = res.scalar_one_or_none()
        else:
            coupon = await self.get_coupon_by_code(coupon_code)
        
        if not coupon:
            return False, "err_coupon_not_found"
            
        if not coupon.is_active:
            return False, "err_coupon_inactive"
            
        if coupon.used_count >= coupon.max_uses:
            return False, "err_coupon_max_uses"
            
        from datetime import datetime, timezone
        if coupon.expires_at:
            expires_utc = coupon.expires_at.replace(tzinfo=timezone.utc) if coupon.expires_at.tzinfo is None else coupon.expires_at
            if expires_utc < datetime.now(timezone.utc):
                return False, "err_coupon_expired"
            
        if total_cents < coupon.min_amount:
            # سنقوم بتمرير المبلغ كمعامل في الـ handler
            return False, "err_coupon_min_amount"

        # منع استخدام نفس الكوبون أكثر من مرة من المستخدم ذاته
        if _session:
            prior_stmt = select(Order).where(
                Order.coupon_code == coupon_code,
                Order.user_id == user_id
            ).limit(1)
            prior_result = await _session.execute(prior_stmt)
            if prior_result.scalar_one_or_none():
                return False, "err_coupon_already_used"
        else:
            async with db_manager.get_session() as check_session:
                prior_stmt = select(Order).where(
                    Order.coupon_code == coupon_code,
                    Order.user_id == user_id
                ).limit(1)
                prior_result = await check_session.execute(prior_stmt)
                if prior_result.scalar_one_or_none():
                    return False, "err_coupon_already_used"

        return True, "success_coupon_valid"

    async def create_coupon(self, code: str, coupon_type: CouponType, value: int, min_amount: int, max_uses: int, admin_id: int, expires_at=None) -> bool:
        """إنشاء كوبون جديد مع توثيق العملية.

        [P3-V2 / AD-7 / AD-09-7] expires_at اختياري (None = خالد) — توافق
        خلفي كامل مع كل المستدعين القدماء؛ خطوة FSM جديدة تضبطه.
        """
        async with db_manager.get_session() as session:
            try:
                await db_manager.create_coupon(
                    code=code,
                    type=coupon_type,
                    value=value,
                    min_amount=min_amount,
                    max_uses=max_uses,
                    session=session,
                    expires_at=expires_at,
                )
                
                await db_manager.add_audit_log(
                    admin_id=admin_id,
                    action="CREATE_COUPON",
                    target_type="COUPON",
                    target_id=code,
                    details=f"Type: {coupon_type}, Value: {value}",
                    session=session
                )
                await session.commit()
                return True
            except Exception as e:
                await session.rollback()
                logger.error(f"Error in CouponService.create_coupon: {e}")
                return False

    async def toggle_coupon_status(self, coupon_id: int, admin_id: int) -> Tuple[bool, str]:
        """تغيير حالة الكوبون (تفعيل/إيقاف)

         استخدام with_for_update() لقفل صف الكوبون أثناء التبديل،
        يمنع سباق التبديل المتزامن (toggle مزدوج من أدمنين يُلغي أحدهما الآخر).
        """
        async with db_manager.get_session() as session:
            try:
                # with_for_update لقفل صف الكوبون ومنع race
                stmt = select(Coupon).where(Coupon.id == coupon_id).with_for_update()
                res = await session.execute(stmt)
                coupon = res.scalar_one_or_none()
                
                if not coupon:
                    return False, "err_coupon_not_found"
                
                coupon.is_active = not coupon.is_active
                status_key = "active" if coupon.is_active else "paused"
                
                await db_manager.add_audit_log(
                    admin_id=admin_id,
                    action="TOGGLE_COUPON",
                    target_type="COUPON",
                    target_id=str(coupon_id),
                    details=f"Status toggled to {status_key} for coupon: {coupon.code}",
                    session=session
                )
                await session.commit()
                return True, status_key
            except Exception as e:
                await session.rollback()
                logger.error(f"Error in CouponService.toggle_coupon_status: {e}")
                return False, "err_internal_error"

coupon_service = CouponService()
