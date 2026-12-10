"""services/order_payment_service.py — OrderPaymentService
============================================================

خدمة عمليات الدفع على الطلبات. تحتوي على الدوال التي تُغيِّر حالة الطلب
ضمن مسار الدفع: الموافقة على الطلب المُسلَّم يدوياً، تأكيد دفع طلب NEW،
واسترداد مبلغ طلب مُلتزم.

⚠️ هذا الملف يحوي 5 استدعاءات قفل الصفوف على Order/Product/
InventoryItem — كلها مُحفوظة كما هي من النسخة الأصلية (المرحلة 2 —
الجولة 4 من 7).

الدوال المُعرَّفة هنا:
    - approve_order(order_id, delivery_data, admin_id)
    - mark_order_paid(order_id, admin_id)
    - refund_order(order_id, admin_id)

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


class OrderPaymentService:
    """خدمة عمليات الدفع على الطلبات (الموافقة، تأكيد الدفع، الاسترداد)."""

    async def approve_order(self, order_id: int, delivery_data: str, admin_id: int) -> bool:
        """الموافقة على طلب يدوي وتوصيله"""
        try:
            async with db_manager.get_session() as session:
                order_stmt = select(Order).where(Order.id == order_id).with_for_update()
                order = (await session.execute(order_stmt)).scalar_one_or_none()
                if not order or order.status != OrderStatus.PAID:
                    return False

                order.status = OrderStatus.COMPLETED
                order.delivery_data = delivery_data
                order.operator_id = admin_id

                await db_manager.add_audit_log(
                    admin_id=admin_id,
                    action="ORDER_APPROVED",
                    target_type="Order",
                    target_id=str(order.id),
                    details=f"تمت الموافقة على الطلب #{order.id} وتوصيله",
                    session=session
                )
                await session.commit()
                return True
        except Exception as e:
            logger.error(f"خطأ في دالة OrderPaymentService.approve_order: {e}")
            return False

    async def mark_order_paid(self, order_id: int, admin_id: int) -> Tuple[bool, str]:
        """ تأكيد دفع طلب بحالة NEW وتحويله إلى PAID مع سجل تدقيق"""
        try:
            async with db_manager.get_session() as session:
                stmt = select(Order).where(Order.id == order_id).with_for_update()
                order = (await session.execute(stmt)).scalar_one_or_none()

                if not order:
                    return False, "الطلب غير موجود"
                if order.status != OrderStatus.NEW:
                    return False, f"لا يمكن تأكيد الدفع: حالة الطلب الحالية هي '{order.status}' وليست NEW"

                order.status = OrderStatus.PAID
                order.operator_id = admin_id

                await db_manager.add_audit_log(
                    admin_id=admin_id,
                    action="ORDER_MARKED_PAID",
                    target_type="Order",
                    target_id=str(order_id),
                    details=f"تأكيد دفع الطلب #{order_id} — تحويله من NEW إلى PAID بواسطة المشرف {admin_id}",
                    session=session
                )
                await session.commit()
                return True, f"تم تأكيد دفع الطلب #{order_id} بنجاح"
        except Exception as e:
            logger.error(f"خطأ في دالة OrderPaymentService.mark_order_paid: {e}")
            return False, f"خطأ داخلي: {str(e)}"

    async def refund_order(self, order_id: int, admin_id: Optional[int] = None) -> Tuple[
        bool, str, Optional[int], Optional[int]]:
        """استرداد مبلغ طلب للمستخدم
         استرجاع عناصر المخزون إذا كان المنتج has_auto_inventory"""
        try:
            async with db_manager.get_session() as session:
                stmt = select(Order).where(Order.id == order_id).with_for_update()
                result = await session.execute(stmt)
                order = result.scalar_one_or_none()

                if not order:
                    return False, "الطلب غير موجود", None, None
                if order.status == OrderStatus.REFUNDED:
                    return False, "الطلب تم استرداده مسبقاً", None, None
                if order.status not in [OrderStatus.PAID, OrderStatus.COMPLETED]:
                    return False, "لا يمكن استرداد طلب في حالته الحالية", None, None

                refund_amount = int(order.price_usd)
                success, update_res = await wallet_service.update_balance(
                    target_uid=order.user_id,
                    delta_cents=refund_amount,
                    log_type="REFUND",
                    reason=f"استرداد يدوي لمبلغ الطلب #{order.id}",
                    session=session
                )

                if not success:
                    return False, f"فشل إرجاع الرصيد: {update_res}", None, None

                # استرجاع عناصر المخزون إذا كان المنتج has_auto_inventory
                # هذا يمنع "خسارة مزدوجة": استرداد + احتفاظ بالأصل الرقمي
                # [VULN-2.9] استرجاع stock_quantity للمنتجات غير auto-inventory أيضاً.
                inventory_restored = 0
                try:
                    if order.product_id:
                        prod_stmt = select(Product).where(Product.id == order.product_id).with_for_update()
                        product = (await session.execute(prod_stmt)).scalar_one_or_none()
                        if product and product.has_auto_inventory and order.inventory_item_id:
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
                                    f"[P0-13] InventoryItem #{inv_item.id} restored to AVAILABLE for order #{order.id}"
                                )
                        elif product and not product.has_auto_inventory:
                            # [VULN-2.9] استرجاع stock_quantity للمنتجات غير auto-inventory.
                            # stock_quantity = -1 يعني "غير محدود" — لا تعدّله.
                            if product.stock_quantity != -1:
                                product.stock_quantity += 1
                                logger.info(
                                    f"Restored stock_quantity for product #{product.id} "
                                    f"(+1, now {product.stock_quantity}) for refunded order #{order.id}"
                                )
                except Exception as inv_e:
                    logger.error(f"[P0-13] Failed to restore inventory for order #{order.id}: {inv_e}")

                # [VULN-2.10] استرجاع عمولة الإحالة (clawback) لو وُجدت.
                try:
                    from services.referral_service import referral_service
                    await referral_service.clawback_commission_on_order(order.id, session=session)
                except Exception as claw_e:
                    # لا نُطلق استثناء — الاسترداد نفسه نجح، الـ clawback يمكن متابعته يدوياً.
                    logger.error(
                        f"Failed to clawback referral commission for refunded order #{order.id}: {claw_e}",
                        exc_info=True,
                    )

                order.status = OrderStatus.REFUNDED
                await db_manager.add_audit_log(
                    admin_id=admin_id,
                    action="ORDER_REFUNDED",
                    target_type="Order",
                    target_id=str(order.id),
                    details=f"تم استرداد مبلغ الطلب #{order.id}" + (
                        f" بواسطة المشرف #{admin_id}" if admin_id else " (تلقائي)") + (
                        f" — استرجاع {inventory_restored} عنصر مخزون" if inventory_restored else ""),
                    session=session
                )
                await session.commit()
                return True, "تم استرداد مبلغ الطلب بنجاح", order.user_id, refund_amount
        except Exception as e:
            logger.error(f"خطأ في دالة OrderPaymentService.refund_order: {e}")
            return False, f"خطأ داخلي: {str(e)}", None, None


# مثال وحيد للخدمة — يُستورَد عبر Facade في services/order_service.py
order_payment_service = OrderPaymentService()
