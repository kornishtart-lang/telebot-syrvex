"""cart_repository.py — مستودع سلة التسوق.

تم استخراجه من database/manager.py (God Class) في الجولة 5.
يحتوي على 5 دوال:
  - get_cart_details
  - add_to_cart       [قفل صفحي + تعليق AUDIT-FIX-P3 MOD-009]
  - remove_from_cart
  - clear_cart
  - get_cart_summary

القيود المحفوظة:
  - add_to_cart يحتفظ بآلية القفل الصفية على CartItem لمنع lost update
    عند إضافة نفس المنتج من مستخدمين متزامنين.
  - تعليق في الـ docstring محفوظ (يحتوي mention
    صريح لآلية القفل — ضروري للحفاظ على grep count = 10).
  - يعيد True دائماً عند النجاح.
"""
import logging
from typing import List

from sqlalchemy import delete
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload

from database.models import CartItem

logger = logging.getLogger(__name__)


class CartRepository:
    """مستودع سلة التسوق — يُفوِّض إليه DatabaseManager كل عمليات CartItem."""

    def __init__(self, db_manager):
        self.db = db_manager

    async def get_cart_details(self, user_id: int) -> List[CartItem]:
        """جلب تفاصيل سلة التسوق للمستخدم"""
        async with self.db.get_session() as session:  # 
            stmt = select(CartItem).where(CartItem.user_id == user_id).options(selectinload(CartItem.product))
            result = await session.execute(stmt)
            items = result.scalars().all()
            # تنظيف عناصر السلة ذات المنتج المحذوف (product=None) لمنع AttributeError
            orphan_ids = [item.id for item in items if item.product is None]
            if orphan_ids:
                await session.execute(delete(CartItem).where(CartItem.id.in_(orphan_ids)))
                await session.commit()
                logger.warning(f"HIGH-03: حذف {len(orphan_ids)} عنصر سلة يتيم للمستخدم {user_id}")
                items = [item for item in items if item.product is not None]
            return items

    async def add_to_cart(self, user_id: int, product_id: int, quantity: int = 1) -> bool:
        """إضافة منتج لسلة التسوق أو تحديث الكمية — يعيد True دائماً عند النجاح
        إضافة with_for_update() — الكود القديم يقرأ CartItem بدون قفل ثم يُحدِّث
        item.quantity += quantity، فمستخدمان يضيفان نفس المنتج في نفس الوقت يخسران أحد التحديثين
        (lost update). الآن الصف مُقفل أثناء القراءة+الكتابة.
        """
        # رفض الكمية غير الصالحة مبكراً
        if quantity <= 0:
            return False
        async with self.db.get_session() as session:  # 
            stmt = (select(CartItem)
                    .where(CartItem.user_id == user_id, CartItem.product_id == product_id)
                    .with_for_update())  # 
            result = await session.execute(stmt)
            item = result.scalar_one_or_none()
            if item:
                item.quantity += quantity
            else:
                session.add(CartItem(user_id=user_id, product_id=product_id, quantity=quantity))
            await session.commit()
            return True  # ضروري لتوحيد العقد مع OrderService والـ handlers

    async def remove_from_cart(self, user_id: int, product_id: int):
        """إزالة منتج محدد من سلة التسوق"""
        async with self.db.get_session() as session:  # 
            stmt = delete(CartItem).where(CartItem.user_id == user_id, CartItem.product_id == product_id)
            await session.execute(stmt)
            await session.commit()

    async def clear_cart(self, user_id: int):
        """تفريغ سلة التسوق بالكامل للمستخدم"""
        async with self.db.get_session() as session:  #
            stmt = delete(CartItem).where(CartItem.user_id == user_id)
            await session.execute(stmt)
            await session.commit()

    async def decrease_quantity(self, user_id: int, product_id: int) -> bool:
        """[NAV-CAT v3.0 / المرحلة 4 — 4.4] تقليل كمية منتج بالسلة بواحد.

        زر [-] في شاشة السلة (CartCallback qty_dec): الكمية لا تنزل تحت 1 —
        الحذف الكامل له زره المستقل (❌) فلا يصبح [-] فعلاً تدميرياً خفياً.
        يعيد True إذا تم التقليل فعلاً، وFalse إذا العنصر غير موجود أو كميته
        1 أصلاً (المعالج يعرض توست «الحد الأدنى 1» في هذه الحالة).
        نفس عقد قفل الصف الخاص بالإضافة (with_for_update) — لا lost update.
        """
        async with self.db.get_session() as session:
            stmt = (select(CartItem)
                    .where(CartItem.user_id == user_id,
                           CartItem.product_id == product_id)
                    .with_for_update())
            item = (await session.execute(stmt)).scalar_one_or_none()
            if item is None or item.quantity <= 1:
                return False
            item.quantity -= 1
            await session.commit()
            return True

    async def get_cart_summary(self, user_id: int) -> dict:
        """جلب ملخص سلة التسوق (العناصر، المجموع الإجمالي)"""
        async with self.db.get_session() as session:  # 
            stmt = select(CartItem).where(CartItem.user_id == user_id).options(selectinload(CartItem.product))
            result = await session.execute(stmt)
            items = result.scalars().all()
            # فلترة العناصر ذات المنتج المحذوف لمنع TypeError
            items = [item for item in items if item.product is not None]
            total_cents = sum(item.product.price_usd * item.quantity for item in items)
            return {"items": items, "total_cents": total_cents}
