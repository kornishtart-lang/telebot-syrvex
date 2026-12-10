# services/cart_service.py
# المرحلة 3 من خطة إعادة الهيكلة الجراحية
# منقول من: services/order_service.py
# المسؤولية: عمليات السلة فقط — إضافة، عرض، حذف، تفريغ، تفاصيل
# ⚠️ الخطوط الحمراء:
# - execute_cart_purchase تبقى في order_service.py (ذرية مالية FA-01)
# - CartSummary تبقى في order_service.py وتُعاد تصديرها من هنا للـ type hints
# - لا تعديل في منطق أي دالة — نقل حرفي فقط

import logging
from typing import List

from sqlalchemy.future import select
from sqlalchemy.orm import selectinload

from database.manager import db_manager
from database.models import CartItem

# CartSummary مُعرَّفة في order_service — نستوردها هنا للـ type hints
# المستوردون الخارجيون يجب أن يستوردوا CartSummary من services.order_service مباشرة
from services.order_service import CartSummary

logger = logging.getLogger(__name__)


class CartService:
    """خدمة عمليات سلة التسوق — إضافة وعرض وحذف وتفريغ"""

    async def get_product_quantity_in_cart(self, user_id: int, product_id: int) -> int:
        """كمية منتج محدد موجودة حالياً بسلة المستخدم (0 إن لم يوجد)."""
        async with db_manager.get_session() as session:
            stmt = select(CartItem).where(
                CartItem.user_id == user_id,
                CartItem.product_id == product_id)
            item = (await session.execute(stmt)).scalar_one_or_none()
            return item.quantity if item else 0

    async def add_product_to_cart(self, user_id: int, product_id: int, quantity: int = 1) -> bool:
        """ إضافة منتج للسلة مع فحص is_active والمخزون"""
        try:
            # التحقق من حالة المنتج والمخزون قبل الإضافة
            product = await db_manager.get_product(product_id)
            if not product:
                logger.warning(f"add_product_to_cart: المنتج {product_id} غير موجود")
                return False
            if not product.is_active:
                logger.warning(f"add_product_to_cart: المنتج {product_id} معطّل")
                return False
            if not product.has_auto_inventory and product.stock_quantity == 0:
                logger.warning(f"add_product_to_cart: المنتج {product_id} نفذت كميته")
                return False
            # [PHASE_10.P3v2 / S4 — عائد الفحص S-04] الفحص كان == 0 فقط:
            # إضافة 5 وحدات لمنتج مخزونه 2 كانت تمرّ، فينفجر مسار التنفيذ
            # برسالة متأخرة أو يتجاوز المخزون صامتاً داخل حلقة الشراء.
            # الآن: الموجود بالسلة + المطلوب لا يتجاوز المخزون المتاح
            # (منتجات المخزون العددي حصراً — ‎-1 غير محدود والتلقائي بمخزون
            # بنود مستقلة). فحص استباقي؛ الحكم النهائي تحت قفل التنفيذ.
            if (not product.has_auto_inventory
                    and product.stock_quantity != -1):
                current_qty = await self.get_product_quantity_in_cart(
                    user_id, product_id)
                if current_qty + quantity > product.stock_quantity:
                    logger.warning(
                        f"add_product_to_cart: طلب {current_qty + quantity} من "
                        f"المنتج {product_id} والمتاح {product.stock_quantity}")
                    return False
            await db_manager.add_to_cart(user_id, product_id, quantity)
            return True
        except Exception as e:
            logger.error(f"Error in add_product_to_cart (user={user_id}, product={product_id}): {e}")
            return False

    async def get_cart_items(self, user_id: int) -> List[CartItem]:
        """جلب محتويات سلة التسوق"""
        async with db_manager.get_session() as session:
            stmt = select(CartItem).where(CartItem.user_id == user_id).options(selectinload(CartItem.product))
            result = await session.execute(stmt)
            return result.scalars().all()

    async def remove_from_cart(self, user_id: int, product_id: int):
        """حذف منتج من سلة التسوق"""
        try:
            await db_manager.remove_from_cart(user_id, product_id)
        except Exception as e:
            logger.error(f"Error in remove_from_cart: {e}")

    async def decrease_quantity(self, user_id: int, product_id: int) -> bool:
        """[NAV-CAT v3.0 / المرحلة 4 — 4.4] تقليل كمية منتج بالسلة بواحد
        (زر [-]) — لا ينزل تحت 1؛ يعيد False عند الكمية 1 أو العنصر الغائب."""
        try:
            return await db_manager.decrease_cart_quantity(user_id, product_id)
        except Exception as e:
            logger.error(
                f"Error in decrease_quantity (user={user_id}, product={product_id}): {e}")
            return False

    async def clear_cart(self, user_id: int):
        """تفريغ سلة التسوق بالكامل"""
        try:
            await db_manager.clear_cart(user_id)
        except Exception as e:
            logger.error(f"Error in clear_cart: {e}")

    async def get_cart_details(self, user_id: int) -> CartSummary:
        """جلب تفاصيل السلة للمستخدم — تعيد CartSummary"""
        try:
            items = await db_manager.get_cart_details(user_id)
            summary = await db_manager.get_cart_summary(user_id)
            return CartSummary(summary, items)
        except Exception as e:
            logger.error(f"Error in get_cart_details: {e}")
            return None


cart_service = CartService()
