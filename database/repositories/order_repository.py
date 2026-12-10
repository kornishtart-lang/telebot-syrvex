"""order_repository.py — مستودع الطلبات (استعلامات فقط).

تم استخراجه من database/manager.py (God Class) في الجولة 5.
يحتوي على 3 دوال:
  - get_daily_order_count
  - get_orders_by_status_paginated
  - get_user_orders

ملاحظة: الـ creation/payment/cancellation logic للطلبات موجود في services/
(order_creation_service, order_payment_service, order_cancellation_service)
التي تستدعي db_manager عبر الـ Facade. هذا المستودع يغطي فقط الاستعلامات
التي كانت أصلاً داخل DatabaseManager.
"""
import logging
from typing import List, Tuple
from datetime import datetime, time, timezone

from sqlalchemy import func, desc
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload

from database.models import Order

logger = logging.getLogger(__name__)


class OrderRepository:
    """مستودع الطلبات — استعلامات فقط (لا قفل صفحي)."""

    def __init__(self, db_manager):
        self.db = db_manager

    async def get_daily_order_count(self, user_id: int) -> int:
        """حساب عدد الطلبات التي قام بها المستخدم في اليوم الحالي"""
        today_start = datetime.combine(datetime.now(timezone.utc).date(), time.min)
        async with self.db.get_session() as session:  # 
            stmt = select(func.count(Order.id)).where(
                Order.user_id == user_id,
                Order.created_at >= today_start
            )
            result = await session.execute(stmt)
            return result.scalar() or 0

    async def get_orders_by_status_paginated(self, status: str, page: int = 1, page_size: int = 10) -> Tuple[List[Order], int]:
        """جلب الطلبات حسب الحالة مع الترقيم"""
        async with self.db.get_session() as session:  # 
            offset = (page - 1) * page_size

            # جلب الطلبات مع تحميل العلاقات مسبقاً لأن الجلسة تُغلق قبل عرضها في الـ handlers
            stmt = (
                select(Order)
                .where(Order.status == status)
                .options(selectinload(Order.user), selectinload(Order.product))
                .order_by(desc(Order.created_at))
                .offset(offset)
                .limit(page_size)
            )
            result = await session.execute(stmt)
            orders = result.scalars().all()

            # جلب العدد الإجمالي
            count_stmt = select(func.count(Order.id)).where(Order.status == status)
            count_result = await session.execute(count_stmt)
            total_count = count_result.scalar() or 0

            return orders, total_count

    async def get_user_orders(self, user_id: int, limit: int = 10) -> List[Order]:
        """جلب قائمة طلبات مستخدم معين"""
        async with self.db.get_session() as session:  # 
            stmt = select(Order).where(Order.user_id == user_id).options(
                selectinload(Order.product)
            ).order_by(desc(Order.created_at)).limit(limit)
            result = await session.execute(stmt)
            return result.scalars().all()
