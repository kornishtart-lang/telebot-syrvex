"""services/order_cancellation_service.py — OrderCancellationService
====================================================================

خدمة إلغاء ورفض الطلبات. تحتوي على الدوال التي تُحوِّل حالة الطلب إلى
ملغى أو مرفوض مع إعادة المبلغ للمستخدم عند الرفض.

⚠️ هذا الملف يحوي 2 استدعاءات قفل الصفوف على Order — كلها
مُحفوظة كما هي من النسخة الأصلية (المرحلة 2 — الجولة 4 من 7).

الدوال المُعرَّفة هنا:
    - reject_order(order_id, admin_id, reason)
    - cancel_order(order_id, reason, admin_id)

تم استخراج هذا الملف من `services/order_service.py` كجزء من إعادة هيكلة
الـ OrderService إلى 4 خدمات متخصصة + Facade.
"""
import logging
from typing import Tuple, Optional

from sqlalchemy.future import select

from database.manager import db_manager
from database.models import Order, Product, InventoryItem
from database.constants import OrderStatus, InventoryStatus
from services.wallet_service import wallet_service

logger = logging.getLogger(__name__)


class OrderCancellationService:
    """خدمة رفض وإلغاء الطلبات مع إعادة المبلغ عند الحاجة."""

    async def reject_order(self, order_id: int, admin_id: int, reason: str = "تم رفض الطلب من قبل الإدارة") -> Tuple[
        bool, str, Optional[int], Optional[int]]:
        """رفض طلب وإعادة المبلغ للمستخدم

        استرجاع عناصر المخزون (InventoryItem) من SOLD إلى AVAILABLE
        و/أو استرجاع stock_quantity للمنتجات غير auto-inventory. السلوك القديم
        كان يُعید المبلغ فقط بدون استرجاع المخزون — يُؤدي لخسارة الأصول الرقمية.
        الآن نطابق نفس نمط refund_order (order_payment_service.py).
        استدعِ clawback_commission لاسترجاع عمولة الإحالة."""
        try:
            async with db_manager.get_session() as session:
                order_stmt = select(Order).where(Order.id == order_id).with_for_update()
                order = (await session.execute(order_stmt)).scalar_one_or_none()
                if not order or order.status != OrderStatus.PAID:
                    return False, "الطلب غير صالح أو تم معالجته مسبقاً.", None, None

                refund_amount = int(order.price_usd)
                success, update_res = await wallet_service.update_balance(
                    target_uid=order.user_id,
                    delta_cents=refund_amount,
                    log_type="REFUND",
                    reason=f"إرجاع مبلغ الطلب المرفوض #{order.id}",
                    session=session
                )

                if not success:
                    return False, f"فشل إرجاع الرصيد: {update_res}", None, None

                # استرجاع عناصر المخزون إذا كان المنتج has_auto_inventory.
                # هذا يمنع "خسارة مزدوجة": استرداد + احتفاظ بالأصل الرقمي (نفس نمط refund_order).
                inventory_restored = 0
                try:
                    if order.product_id:
                        prod_stmt = select(Product).where(Product.id == order.product_id).with_for_update()
                        product = (await session.execute(prod_stmt)).scalar_one_or_none()
                        if product and product.has_auto_inventory and order.inventory_item_id:
                            # استرجاع InventoryItem من SOLD إلى AVAILABLE.
                            inv_stmt = select(InventoryItem).where(
                                InventoryItem.id == order.inventory_item_id
                            ).with_for_update()
                            inv_item = (await session.execute(inv_stmt)).scalar_one_or_none()
                            if inv_item and inv_item.status == InventoryStatus.SOLD:
                                inv_item.status = InventoryStatus.AVAILABLE
                                # [VULN-2.9] افصل الـ InventoryItem عن الطلب ليُباع مجدداً.
                                inv_item.order_id = None
                                inventory_restored += 1
                                logger.info(
                                    f"InventoryItem #{inv_item.id} restored from SOLD to AVAILABLE "
                                    f"for rejected order #{order.id}"
                                )
                        elif product and not product.has_auto_inventory:
                            # [VULN-2.9] استرجاع stock_quantity للمنتجات غير auto-inventory.
                            # stock_quantity = -1 يعني "غير محدود" — لا تعدّله.
                            if product.stock_quantity != -1:
                                product.stock_quantity += 1
                                logger.info(
                                    f"Restored stock_quantity for product #{product.id} "
                                    f"(+1, now {product.stock_quantity}) for rejected order #{order.id}"
                                )
                except Exception as inv_e:
                    logger.error(
                        f"Failed to restore inventory for rejected order #{order.id}: {inv_e}",
                        exc_info=True,
                    )

                # [VULN-2.10] استرجاع عمولة الإحالة (clawback) لو وُجدت.
                try:
                    from services.referral_service import referral_service
                    await referral_service.clawback_commission_on_order(order.id, session=session)
                except Exception as claw_e:
                    # لا نُطلق استثناء — الاسترداد نفسه نجح، الـ clawback يمكن متابعته يدوياً.
                    logger.error(
                        f"Failed to clawback referral commission for rejected order #{order.id}: {claw_e}",
                        exc_info=True,
                    )

                order.status = OrderStatus.REFUNDED  # 
                order.reject_reason = reason
                order.operator_id = admin_id

                await db_manager.add_audit_log(
                    admin_id=admin_id,
                    action="ORDER_REJECTED",
                    target_type="Order",
                    target_id=str(order.id),
                    details=f"تم رفض الطلب #{order.id} لسبب: {reason}" + (
                        f" — استرجاع {inventory_restored} عنصر مخزون" if inventory_restored else ""),
                    session=session
                )

                await session.commit()
                return True, "تم رفض الطلب وإعادة المبلغ للمستخدم بنجاح", order.user_id, refund_amount
        except Exception as e:
            logger.error(f"خطأ في دالة OrderCancellationService.reject_order: {e}")
            return False, f"خطأ داخلي: {str(e)}", None, None

    async def cancel_order(self, order_id: int, reason: str, admin_id: Optional[int] = None) -> Tuple[bool, str]:
        """إلغاء طلب وتحديث حالته"""
        try:
            async with db_manager.get_session() as session:
                stmt = select(Order).where(Order.id == order_id).with_for_update()
                result = await session.execute(stmt)
                order = result.scalar_one_or_none()

                if not order:
                    return False, "الطلب غير موجود"
                if order.status == OrderStatus.CANCELLED:
                    return False, "الطلب ملغي بالفعل"
                if order.status in [OrderStatus.PAID, OrderStatus.COMPLETED, OrderStatus.REFUNDED]:
                    return False, "لا يمكن إلغاء طلب تم دفعه أو معالجته"

                order.status = OrderStatus.CANCELLED
                order.operator_id = admin_id
                order.reject_reason = reason

                await db_manager.add_audit_log(
                    admin_id=admin_id,
                    action="ORDER_CANCELLED",
                    target_type="Order",
                    target_id=str(order.id),
                    details=f"تم إلغاء الطلب {order.id} بسبب: {reason}",
                    session=session
                )
                await session.commit()
                return True, "تم إلغاء الطلب بنجاح"
        except Exception as e:
            logger.error(f"خطأ في دالة OrderCancellationService.cancel_order: {e}")
            return False, f"خطأ داخلي: {str(e)}"


# مثال وحيد للخدمة — يُستورَد عبر Facade في services/order_service.py
order_cancellation_service = OrderCancellationService()
