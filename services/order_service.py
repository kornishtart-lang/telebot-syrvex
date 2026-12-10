"""services/order_service.py — Facade
=======================================

⚠️ Facade فقط — كل المنطق انتقل إلى 4 خدمات متخصصة (المرحلة 2 — الجولة 4):
    - services.order_query_service.OrderQueryService (استعلامات فقط)
    - services.order_creation_service.OrderCreationService (create + execute_*)
    - services.order_payment_service.OrderPaymentService (approve/paid/refund)
    - services.order_cancellation_service.OrderCancellationService (reject/cancel)

القيود المُحترَمة:
    - كل تعليقات مُحفوظة في ملفاتها الأصلية.
    - تسلسل القفل في execute_cart_purchase لم يُلمَس إطلاقاً.
    - كل الـ 20 استدعاء قفل صفوف (grep matches) مُوزَّعة على الملفات الـ 4.
"""
import logging
from typing import List, Tuple, Optional, Union
from sqlalchemy.ext.asyncio import AsyncSession

# CartSummary مُعرَّفة هنا للـ backward compat (test_cart_handlers_full +
# test_surgical_fixes يستوردونها من هنا) — لا تحتوي على منطق ولم تُنقل.

from database.models import Order

from services.order_query_service import order_query_service
from services.order_creation_service import order_creation_service
from services.order_payment_service import order_payment_service
from services.order_cancellation_service import order_cancellation_service

logger = logging.getLogger(__name__)


class CartSummary:
    """ملخص سلة التسوق — مُعرَّف على مستوى الوحدة لإتاحة الاستيراد والـ type checking"""

    def __init__(self, summary: dict, items: list):
        self.total_cents: int = summary.get("total_cents", 0)
        self.total_items: int = summary.get("total_items", 0)
        self.items: list = items


class OrderService:
    """Facade — يُفوِّض إلى 4 خدمات متخصصة + catalog/cart للـ backward compat."""

    # ── OrderQueryService — استعلامات فقط، لا قفل صفوف ──────────────

    async def get_order_by_id(self, order_id: int) -> Optional[Order]:
        return await order_query_service.get_order_by_id(order_id)

    async def get_user_orders(self, user_id: int, limit: int = 10) -> List[Order]:
        return await order_query_service.get_user_orders(user_id, limit)

    async def get_user_orders_count(self, user_id: int) -> int:
        return await order_query_service.get_user_orders_count(user_id)

    async def get_daily_order_count(self, user_id: int) -> int:
        return await order_query_service.get_daily_order_count(user_id)

    async def get_orders_by_status_paginated(self, status: str, limit: int, offset: int) -> Tuple[List[Order], int]:
        return await order_query_service.get_orders_by_status_paginated(status, limit, offset)

    async def reconcile_missing_referral_commissions(self, max_age_hours: int = 24, batch_limit: int = 100) -> int:
        return await order_query_service.reconcile_missing_referral_commissions(max_age_hours, batch_limit)

    # ── OrderCreationService — كل قفل الصفوف الخاصة بإنشاء الطلبات ─────

    async def create_order(self, user_id: int, product_id: int, price_usd: int, player_id: Optional[str] = None,
                           session: Optional[AsyncSession] = None) -> Order:
        return await order_creation_service.create_order(user_id, product_id, price_usd, player_id, session)

    async def execute_purchase(self, user_id: int, product_id: int, coupon_code: Optional[str] = None,
                               player_id: Optional[str] = None, server_id: Optional[str] = None, charname: Optional[str] = None,
                               verified_nickname: Optional[str] = None) -> Tuple[bool, str, Optional[Order]]:
        # [PHASE_9 / T5.1] server_id: سيرفر لعبة طلبات المزود. [PHASE_10 / 0006]
        # charname/verified_nickname: اسم اللاعب المُدخل + اللقب الموثّق (على الطلب).
        return await order_creation_service.execute_purchase(
            user_id, product_id, coupon_code, player_id, server_id, charname,
            verified_nickname)

    async def execute_cart_purchase(self, user_id: int, coupon_code: Optional[str] = None) -> Tuple[
        bool, Union[str, dict]]:
        return await order_creation_service.execute_cart_purchase(user_id, coupon_code)

    # ── OrderPaymentService — approve / mark_paid / refund ─────────────────

    async def approve_order(self, order_id: int, delivery_data: str, admin_id: int) -> bool:
        return await order_payment_service.approve_order(order_id, delivery_data, admin_id)

    async def mark_order_paid(self, order_id: int, admin_id: int) -> Tuple[bool, str]:
        return await order_payment_service.mark_order_paid(order_id, admin_id)

    async def refund_order(self, order_id: int, admin_id: Optional[int] = None) -> Tuple[
        bool, str, Optional[int], Optional[int]]:
        return await order_payment_service.refund_order(order_id, admin_id)

    # ── OrderCancellationService — reject / cancel ─────────────────────────

    async def reject_order(self, order_id: int, admin_id: int, reason: str = "تم رفض الطلب من قبل الإدارة") -> Tuple[
        bool, str, Optional[int], Optional[int]]:
        return await order_cancellation_service.reject_order(order_id, admin_id, reason)

    async def cancel_order(self, order_id: int, reason: str, admin_id: Optional[int] = None) -> Tuple[bool, str]:
        return await order_cancellation_service.cancel_order(order_id, reason, admin_id)

    # ── Delegation إلى catalog_service / cart_service ───────
    # الكود الجديد يستورد مباشرة من catalog_service / cart_service

    async def get_categories(self, only_active: bool = True):
        from services.catalog_service import catalog_service
        return await catalog_service.get_categories(only_active=only_active)

    async def get_categories_admin(self):
        from services.catalog_service import catalog_service
        return await catalog_service.get_categories_admin()

    async def get_category_details(self, category_id: int):
        from services.catalog_service import catalog_service
        return await catalog_service.get_category_details(category_id)

    async def create_category(self, name: str, admin_id: int):
        from services.catalog_service import catalog_service
        return await catalog_service.create_category(name=name, admin_id=admin_id)

    async def update_category(self, category_id: int, name: str, admin_id: int):
        from services.catalog_service import catalog_service
        return await catalog_service.update_category(category_id, name, admin_id)

    async def toggle_category(self, category_id: int, admin_id: int):
        from services.catalog_service import catalog_service
        return await catalog_service.toggle_category(category_id, admin_id)

    async def get_products_by_category(self, category_id: int, only_active: bool = True):
        from services.catalog_service import catalog_service
        return await catalog_service.get_products_by_category(category_id, only_active=only_active)

    async def get_products_by_category_admin(self, category_id: int):
        from services.catalog_service import catalog_service
        return await catalog_service.get_products_by_category_admin(category_id)

    async def get_product_details(self, product_id: int):
        from services.catalog_service import catalog_service
        return await catalog_service.get_product_details(product_id)

    async def get_product_price(self, product_id: int):
        from services.catalog_service import catalog_service
        return await catalog_service.get_product_price(product_id)

    async def create_product(self, **kwargs):
        from services.catalog_service import catalog_service
        return await catalog_service.create_product(**kwargs)

    async def update_product(self, product_id: int, admin_id: int, **kwargs):
        from services.catalog_service import catalog_service
        return await catalog_service.update_product(product_id=product_id, admin_id=admin_id, **kwargs)

    async def toggle_product(self, product_id: int, admin_id: int):
        from services.catalog_service import catalog_service
        return await catalog_service.toggle_product(product_id, admin_id)

    async def delete_product(self, product_id: int, admin_id: int):
        from services.catalog_service import catalog_service
        return await catalog_service.delete_product(product_id, admin_id)

    async def add_inventory_items(self, product_id: int, items_data, admin_id: int):
        from services.catalog_service import catalog_service
        return await catalog_service.add_inventory_items(product_id, items_data, admin_id)

    async def clear_inventory(self, product_id: int, admin_id: int):
        from services.catalog_service import catalog_service
        return await catalog_service.clear_inventory(product_id, admin_id)

    async def add_product_to_cart(self, user_id: int, product_id: int, quantity: int = 1):
        from services.cart_service import cart_service
        return await cart_service.add_product_to_cart(user_id, product_id, quantity)

    async def get_cart_items(self, user_id: int):
        from services.cart_service import cart_service
        return await cart_service.get_cart_items(user_id)

    async def remove_from_cart(self, user_id: int, product_id: int):
        from services.cart_service import cart_service
        return await cart_service.remove_from_cart(user_id, product_id)

    async def clear_cart(self, user_id: int):
        from services.cart_service import cart_service
        return await cart_service.clear_cart(user_id)

    async def get_cart_details(self, user_id: int):
        from services.cart_service import cart_service
        return await cart_service.get_cart_details(user_id)


order_service = OrderService()

# ═══════════════════════════════════════════════════════════════════════════════
# Backward-compatible re-exports
# ═══════════════════════════════════════════════════════════════════════════════
from services.catalog_service import catalog_service as _catalog_service  # noqa: E402
admin_product_service = _catalog_service  # يشير الآن لـ catalog_service
# CartSummary تبقى مُعرَّفة هنا (أعلاه) — الاختبارات تستوردها من هنا
