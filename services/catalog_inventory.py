"""catalog_inventory — إدارة المخزون (Inventory) كـ Mixin منفصل.

 تم نقل methods الـ Inventory من `catalog_service.py` (521 سطر، تجاوز 21)
للحفاظ على قاعدة الـ 500 سطر. الـ Mixin يُدمج في CatalogService عبر الوراثة،
فكل callers يرون نفس الـ API: `catalog_service.add_inventory_items(...)`.

المنطق منقول حرفياً — لا تغيير.
"""
import logging
from typing import List, Tuple

from sqlalchemy import delete
from sqlalchemy.future import select as future_select

from database.manager import db_manager
from database.models import InventoryItem, Product
from database.constants import InventoryStatus

logger = logging.getLogger(__name__)


class CatalogInventoryMixin:
    """Mixin لإدارة المخزون — يُدمج في CatalogService."""

    # ═══════════════════════════════════════════════════
    # المجموعة الثالثة: المخزون (Inventory)
    # ═══════════════════════════════════════════════════

    async def add_inventory_items(self, product_id: int, items_data: List[str], admin_id: int) -> int:
        """إضافة عناصر مخزون لمنتج معين"""
        try:
            async with db_manager.get_session() as session:
                count = 0
                for item in items_data:
                    if not item.strip():
                        continue
                    inv_item = InventoryItem(
                        product_id=product_id,
                        item_data=item.strip(),
                        status=InventoryStatus.AVAILABLE
                    )
                    session.add(inv_item)
                    count += 1

                # تحديث كمية المخزون في جدول المنتجات
                stmt = future_select(Product).where(Product.id == product_id).with_for_update()
                product = (await session.execute(stmt)).scalar_one_or_none()
                if product:
                    if product.stock_quantity == -1:
                        product.stock_quantity = count
                    else:
                        product.stock_quantity += count

                await db_manager.add_audit_log(
                    admin_id=admin_id,
                    action="ADD_INVENTORY",
                    target_type="Product",
                    target_id=str(product_id),
                    details=f"تم إضافة {count} عنصر مخزون",
                    session=session
                )
                await session.commit()
                return count
        except Exception as e:
            logger.error(f"Error in add_inventory_items: {e}")
            return 0

    async def count_available_inventory(self, product_id: int) -> int:
        """[P3-V2 / AD-5] عدد عناصر المخزون المتاحة لمنتج — لشاشة تأكيد
        المسح (تعرض العدد الذي سيُحذف قبل التنفيذ)."""
        async with db_manager.get_session() as session:
            try:
                from sqlalchemy import func as _func
                return int((await session.execute(
                    future_select(_func.count(InventoryItem.id)).where(
                        InventoryItem.product_id == product_id,
                        InventoryItem.status == InventoryStatus.AVAILABLE)
                )).scalar() or 0)
            except Exception as e:
                logger.error(f"Error in count_available_inventory: {e}")
                return 0

    async def clear_inventory(self, product_id: int, admin_id: int) -> Tuple[bool, int]:
        """مسح المخزون المتاح لمنتج معين"""
        async with db_manager.get_session() as session:
            try:
                stmt = delete(InventoryItem).where(
                    InventoryItem.product_id == product_id,
                    InventoryItem.status == InventoryStatus.AVAILABLE
                )
                result = await session.execute(stmt)
                deleted_count = result.rowcount

                await db_manager.add_audit_log(
                    admin_id=admin_id,
                    action="CLEAR_INVENTORY",
                    target_type="PRODUCT",
                    target_id=str(product_id),
                    details=f"تم مسح {deleted_count} عنصر متاح من المخزون",
                    session=session
                )
                await session.commit()
                return True, deleted_count
            except Exception as e:
                await session.rollback()
                logger.error(f"خطأ في دالة CatalogService.clear_inventory: {e}")
                return False, 0


__all__ = ["CatalogInventoryMixin"]
