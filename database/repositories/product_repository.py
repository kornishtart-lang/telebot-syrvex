"""product_repository.py — مستودع المنتجات والأقسام.

تم استخراجه من database/manager.py (God Class) في الجولة 5.
يحتوي على 10 دوال:
  - get_category
  - get_categories
  - create_category
  - get_all_categories
  - get_all_products
  - create_product
  - update_product
  - get_products
  - get_product
  - delete_category  [قفل صفحي على Category و Products]

القيود المحفوظة:
  - delete_category يحتفظ بآليتي القفل الصفية على Category و Products.
  - delete_category يستدعي self.db.add_audit_log عبر Facade لتمرير نفس session.
"""
import logging
from typing import List, Optional

from sqlalchemy import update, delete, func
from sqlalchemy.future import select

from database.models import Product, Category, Order, CartItem, InventoryItem
from database.constants import OrderStatus, InventoryStatus

logger = logging.getLogger(__name__)


class ProductRepository:
    """مستودع المنتجات والأقسام — يُفوِّض إليه DatabaseManager كل عمليات Product/Category."""

    def __init__(self, db_manager):
        self.db = db_manager

    async def get_category(self, category_id: int) -> Optional[Category]:
        """جلب بيانات قسم محدد"""
        async with self.db.get_session() as session:  # 
            stmt = select(Category).where(Category.id == int(category_id))
            result = await session.execute(stmt)
            return result.scalar_one_or_none()

    async def get_categories(self, only_active: bool = True) -> List[Category]:
        """جلب قائمة الأقسام"""
        async with self.db.get_session() as session:  # 
            stmt = select(Category)
            if only_active:
                stmt = stmt.where(Category.is_active.is_(True))
            result = await session.execute(stmt)
            return result.scalars().all()

    async def create_category(self, name: str, **kwargs) -> Category:
        """إنشاء قسم جديد"""
        async with self.db.get_session() as session:  # 
            category = Category(
                name=name,
                is_active=True
            )
            session.add(category)
            await session.commit()
            await session.refresh(category)
            return category

    async def get_all_categories(self) -> List[Category]:
        """جلب جميع الأقسام (نشطة وغير نشطة)"""
        return await self.get_categories(only_active=False)

    async def get_all_products(self) -> List[Product]:
        """جلب جميع المنتجات (نشطة وغير نشطة)"""
        return await self.get_products(only_active=False)

    async def create_product(self, category_id: int, name: str, description: str, price_usd: int, stock_quantity: int, has_auto_inventory: bool, requires_player_id: bool = False, product_type: str = "digital") -> Product:
        """إنشاء منتج جديد في قاعدة البيانات"""
        async with self.db.get_session() as session:  # 
            product = Product(
                category_id=category_id,
                name=name,
                description_ar=description,
                price_usd=price_usd,
                stock_quantity=stock_quantity,
                has_auto_inventory=has_auto_inventory,
                requires_player_id=requires_player_id,
                product_type=product_type,
                is_active=True
            )
            session.add(product)
            await session.commit()
            await session.refresh(product)
            return product

    async def update_product(self, product_id: int, **kwargs) -> bool:
        """تحديث بيانات منتج موجود"""
        async with self.db.get_session() as session:  # 
            stmt = update(Product).where(Product.id == product_id).values(**kwargs)
            await session.execute(stmt)
            await session.commit()
            return True

    async def get_products(self, category_id: int = None, only_active: bool = True) -> List[Product]:
        """جلب قائمة المنتجات (مع إمكانية الفلترة حسب القسم)

        [PHASE_10.P3 / F4-ب — F-09] احتياط ثبات: order_by حديداً — بلاه
        كانت القائمة بترتيب الإدراج (ترتيب رد المزود) أي «عشوائية» العرض.
        الفرز الحقيقي للعرض (طبيعي) في طبقة العرض فوق هذه القائمة
        (utils/natural_sort.py — بلا عمود DB جديد وبلا ترحيل، نص V1).
        """
        async with self.db.get_session() as session:  # 
            stmt = select(Product)
            if category_id:
                stmt = stmt.where(Product.category_id == int(category_id))
            if only_active:
                stmt = stmt.where(Product.is_active.is_(True))
            stmt = stmt.order_by(Product.is_active.desc(), Product.name)
            result = await session.execute(stmt)
            return result.scalars().all()

    async def get_product(self, product_id: int) -> Optional[Product]:
        """جلب تفاصيل منتج محدد"""
        async with self.db.get_session() as session:  # 
            stmt = select(Product).where(Product.id == int(product_id))
            result = await session.execute(stmt)
            return result.scalar_one_or_none()

    async def delete_category(self, category_id: int, admin_id: int) -> tuple[bool, str]:
        """حذف قسم بأمان مع تنظيف المخزون وفصل الطلبات التاريخية.

        [P3-V2 / AD-2] حارسان قبل أي شيء (يغلقان AD-03):
        1. قسم مُدار بمزامنة المزود ← رفض صريح: الحذف «لا يلتصق» —
           المزامنة التالية تستنسخ البنية كاملة بمعرفات جديدة (وحذف الجذر
           كان يتيّم أقسام الألعاب فتصير جذوراً يتيمة ظاهرة للزبون) —
           عطّله إدارياً بدل الحذف.
        2. أي قسم له أقسام فرعية ← رفض مع عددها (لا فحص فرعيات كان قائماً).
        """
        try:
            async with self.db.get_session() as session:
                stmt = select(Category).where(Category.id == category_id).with_for_update()
                category = (await session.execute(stmt)).scalar_one_or_none()
                if not category:
                    return False, "القسم غير موجود."

                # الحارس 1: قسم مُدار بالمزود لا يُحذف أبداً (AD-03).
                if getattr(category, "is_provider_managed", False):
                    return False, (
                        "قسم مُدار بمزامنة المزود — عطّله بدل الحذف: "
                        "الحذف لا يلتصق والمزامنة القادمة تستنسخه بمعرفات جديدة.")

                # الحارس 2: أقسام فرعية ← رفض مع العدد (تيتم الأبناء AD-03).
                children_count = (await session.execute(
                    select(func.count(Category.id)).where(
                        Category.parent_id == category_id)
                )).scalar() or 0
                if children_count:
                    return False, (
                        f"لا يمكن حذف القسم: يحتوي على {children_count} قسم فرعي "
                        "— احذف أو انقل الأقسام الفرعية أولاً.")

                products_stmt = select(Product).where(Product.category_id == category_id).with_for_update()
                products = (await session.execute(products_stmt)).scalars().all()
                active_products = [product for product in products if product.is_active]
                if active_products:
                    return False, f"لا يمكن حذف القسم: يحتوي على {len(active_products)} منتج نشط. عطّل المنتجات أولاً."

                product_ids = [product.id for product in products]
                if product_ids:
                    orders_count_stmt = select(func.count(Order.id)).where(
                        Order.product_id.in_(product_ids),
                        Order.status.in_([
                            OrderStatus.NEW,
                            OrderStatus.PENDING,
                            OrderStatus.PAID,
                            OrderStatus.IN_PROGRESS
                        ])
                    )
                    orders_count = (await session.execute(orders_count_stmt)).scalar() or 0
                    if orders_count:
                        return False, f"لا يمكن حذف القسم: توجد {orders_count} طلبات مرتبطة بمنتجاته المعطلة."

                    # فصل الطلبات التاريخية (product_id → NULL)
                    await session.execute(
                        update(Order).where(
                            Order.product_id.in_(product_ids),
                            Order.status.notin_([
                                OrderStatus.NEW,
                                OrderStatus.PENDING,
                                OrderStatus.PAID,
                                OrderStatus.IN_PROGRESS
                            ])
                        ).values(product_id=None)
                    )

                    # تنظيف CartItem
                    await session.execute(delete(CartItem).where(CartItem.product_id.in_(product_ids)))

                    # تنظيف InventoryItem قبل حذف المنتجات
                    await session.execute(
                        delete(InventoryItem).where(
                            InventoryItem.product_id.in_(product_ids),
                            InventoryItem.status == InventoryStatus.AVAILABLE
                        )
                    )
                    await session.execute(
                        update(InventoryItem).where(
                            InventoryItem.product_id.in_(product_ids),
                            InventoryItem.status != InventoryStatus.AVAILABLE
                        ).values(product_id=None)
                    )

                    # إجبار ORM على إعادة تحميل identity map بعد SQL bulk DELETE
                    # لتجنب تعارض cascade="all, delete-orphan" مع الحذف الـ SQL الصريح
                    for product in products:
                        await session.refresh(product)
                        await session.delete(product)

                cat_name = category.name
                await self.db.add_audit_log(
                    admin_id=admin_id,
                    action="DELETE_CATEGORY",
                    target_type="Category",
                    target_id=str(category_id),
                    details=f"حذف القسم: {cat_name} مع {len(product_ids)} منتج معطل — تنظيف المخزون وفصل الطلبات التاريخية",
                    session=session
                )
                await session.delete(category)
                await session.commit()
                return True, f"تم حذف القسم '{cat_name}' بنجاح."
        except Exception as e:
            logger.error(f"Error in delete_category (id={category_id}): {e}")
            return False, f"خطأ داخلي: {str(e)}"
