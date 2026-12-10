"""services/order_creation_service.py — OrderCreationService
=============================================================

خدمة إنشاء الطلبات والذرية المالية: خصم الرصيد والمخزون داخل معاملة
واحدة ذرية. هذا الملف يحوي **كل** استدعاءات قفل الصفوف المتعلقة بإنشاء
الطلبات (9 فعلية + 4 تعليقات شرح). استُخرج من order_service.py (المرحلة 2
— الجولة 4 من 7) ضمن إعادة هيكلة OrderService إلى 4 خدمات + Facade.

الدوال هنا: create_order · execute_purchase (+charname/verified_nickname
[PHASE_10 / 0006] — حقلا رحلة المزود) · execute_cart_purchase
(reconcile_missing_referral_commissions انتقلت إلى order_query_service).

⚠️ مخاطر Deadlock (CORE-020): تسلسل القفل في execute_cart_purchase مُحفوظ
كما هو بالضبط:
    emergency_stop -> User -> daily count -> cart items -> Product
    -> Coupon -> balance deduct -> Order -> inventory -> commission
لا تُغيّر هذا التسلسل إطلاقاً وإلا حدث deadlock تحت load عالٍ.
"""
import logging
from decimal import Decimal, ROUND_HALF_UP
from typing import Tuple, Optional, Union, List

from sqlalchemy.future import select
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from database.manager import db_manager
from database.models import (
    User, Product, Order, CartItem, Coupon, InventoryItem,
)
from database.constants import OrderStatus, InventoryStatus
from services.wallet_service import wallet_service
from services.settings_service import \
    settings_service  # رفع الاستيراد للمستوى العلوي لتفعيل patch() في الاختبارات
from services.coupon_service import \
    coupon_service  # رفع الاستيراد للمستوى العلوي — استيراد داخل transaction يُسبب rollback غير متوقع عند الفشل
from services.order_query_service import order_query_service
from utils.translations import get_text
from utils.user_lang import fetch_user_language

logger = logging.getLogger(__name__)


class OrderCreationService:
    """خدمة إنشاء الطلبات والذرية المالية FA-01.

    كل استدعاءات قفل الصفوف المتعلقة بإنشاء الطلبات موجودة هنا حصراً.
    """

    # ══════════════════════════════════════════════════════════════════════════
    # إنشاء طلب واحد — بدون قفل صفوف (يستخدم session خارجية اختيارية)
    # ══════════════════════════════════════════════════════════════════════════

    async def create_order(self, user_id: int, product_id: int, price_usd: int, player_id: Optional[str] = None,
                           session: Optional[AsyncSession] = None) -> Order:
        """إنشاء طلب جديد في قاعدة البيانات مع دعم الجلسات الخارجية"""
        _session = session
        should_commit = False
        if _session is None:
            _session = db_manager.AsyncSessionLocal()
            should_commit = True

        try:
            order = Order(
                user_id=user_id,
                product_id=product_id,
                price_usd=price_usd,
                player_id=player_id,
                status=OrderStatus.PENDING
            )
            _session.add(order)
            if should_commit:
                await _session.commit()
                await _session.refresh(order)
            else:
                await _session.flush()
            return order
        except Exception:
            if should_commit:
                await _session.rollback()  # rollback عند فشل commit لمنع DB lock
            raise
        finally:
            if should_commit:
                await _session.close()

    # ══════════════════════════════════════════════════════════════════════════
    # ⚠️ الذرية المالية FA-01 — لا تنقل هذه الدوال أبداً
    # ══════════════════════════════════════════════════════════════════════════

    async def execute_purchase(self, user_id: int, product_id: int, coupon_code: Optional[str] = None,
                               player_id: Optional[str] = None, server_id: Optional[str] = None, charname: Optional[str] = None,
                               verified_nickname: Optional[str] = None) -> Tuple[bool, str, Optional[Order]]:
        """تنفيذ عملية شراء منتج واحد ذرياً — [PHASE_9 / T5.1] المرحلة أ:
        منتج provider_code ← الخصم/الكوبون/الحد اليومي كما هو حرفياً؛ التغيير
        الوحيد عند إنشاء الطلب (IN_PROGRESS + أعمدة المزود + partner_order_id
        بعد flush؛ لا حجز مخزون). المرحلة ب (الإرسال) خارج المعاملة —
        provider_dispatch_service (CORE-020). تسلسل القفل لم يُمس.
        [PHASE_10 / 0006] charname/verified_nickname: حقلا رحلة المزود (E-01/E-03).
        """
        try:
            # [P3-V2 / F8] لغة الزبون أولاً — تخدم كل رسائل الرفض أدناه
            # (كانت رسائل الفشل عربية صلبة حتى لزبون EN).
            purchase_lang = await fetch_user_language(user_id)
            if await settings_service.is_emergency_stop():
                return False, get_text("purchase_fail_maintenance", purchase_lang), None

            store_mode = await settings_service.get_setting("store_mode", "MANUAL")
            if str(store_mode).upper() == "MAINTENANCE":
                return False, get_text("purchase_fail_maintenance", purchase_lang), None

            max_daily = await settings_service.get_max_daily_orders()

            # [PHASE_10.P3v2 / F7 — F-18 + M-07] (لغة الزبون جُلبت أعلاه
            # لكل رسائل الرفض — F8) + أرضي الكوبون القابل للضبط من
            # الإعدادات بمفتاح aluu_coupon_margin_floor_cents (قرار المشغل
            # 2: 0 انطلاقاً — التكلفة حداً). القراءة قبل فتح المعاملة (عرف
            # قراءات الإعدادات في هذه الدالة — لا جلسة متداخلة أبداً).
            try:
                coupon_floor_cents = int(str(await settings_service.get_setting(
                    "aluu_coupon_margin_floor_cents", "0")).strip() or "0")
            except (TypeError, ValueError):
                coupon_floor_cents = 0

            async with db_manager.get_session() as session:
                user_stmt = select(User).where(User.telegram_id == user_id).with_for_update()
                user = (await session.execute(user_stmt)).scalar_one_or_none()
                if not user:
                    await session.rollback()
                    return False, get_text("purchase_fail_user_not_found", purchase_lang), None

                from datetime import datetime, time as dt_time, timezone as dt_timezone
                today_start = datetime.combine(datetime.now(dt_timezone.utc).date(), dt_time.min)
                daily_count_stmt = select(func.count(Order.id)).where(
                    Order.user_id == user_id,
                    Order.created_at >= today_start,
                    Order.status.notin_([
                        OrderStatus.CANCELLED,
                        OrderStatus.REFUNDED,
                        OrderStatus.FAILED
                    ])
                )
                current_daily = (await session.execute(daily_count_stmt)).scalar() or 0
                if current_daily >= max_daily:
                    await session.rollback()
                    return False, get_text("purchase_fail_daily_limit", purchase_lang), None

                product_stmt = select(Product).where(Product.id == product_id).with_for_update()
                product = (await session.execute(product_stmt)).scalar_one_or_none()
                if not product:
                    await session.rollback()
                    return False, get_text("purchase_fail_product_not_found", purchase_lang), None

                if not product.is_active:
                    await session.rollback()
                    return False, get_text("purchase_fail_product_unavailable", purchase_lang), None

                if product.effective_requires_player_id and not player_id:
                    await session.rollback()
                    return False, get_text("purchase_fail_player_id_required", purchase_lang), None

                # [PHASE_10 / 1-1] فشل مغلق: requiresCharName بلا اسم ← رفض قبل أي خصم (E-01).
                if product.provider_code and product.requires_charname and not (charname or "").strip():
                    await session.rollback()
                    return False, get_text("purchase_fail_charname_required", purchase_lang), None

                # [PHASE_10.P3v2 / F7 — ضم M-07] دفاع عمق: منتج مزود يتطلب
                # سيرفر (requires_server_id) بلا سيرفر ← رفض قبل أي خصم.
                # الرحلة الطبيعية تجمع السيرفر دائماً — هذا الحارس يغلق مع
                # تصفير بيانات الرحلة في S2 (لا سيرفر مهجور يعبر).
                if (product.provider_code and product.requires_server_id
                        and not (server_id or "").strip()):
                    await session.rollback()
                    return False, get_text(
                        "err_server_id_required", purchase_lang), None

                inventory_item_id = None
                delivery_data = None
                if product.has_auto_inventory:
                    inv_stmt = select(InventoryItem).where(
                        InventoryItem.product_id == product.id,
                        InventoryItem.status == InventoryStatus.AVAILABLE
                    ).limit(1).with_for_update()
                    inv_item = (await session.execute(inv_stmt)).scalar_one_or_none()
                    if not inv_item:
                        await session.rollback()
                        return False, get_text("purchase_fail_out_of_stock", purchase_lang), None
                    inv_item.status = InventoryStatus.RESERVED
                    inventory_item_id = inv_item.id
                    delivery_data = inv_item.item_data
                elif product.stock_quantity == 0:
                    await session.rollback()
                    return False, get_text("purchase_fail_out_of_stock", purchase_lang), None

                total_price = product.price_usd
                discount = 0
                if coupon_code:
                    is_valid, msg = await coupon_service.validate_coupon(coupon_code, user_id, total_price,
                                                                         session=session)
                    if not is_valid:
                        await session.rollback()
                        return False, msg, None

                    coupon_stmt = select(Coupon).where(Coupon.code == coupon_code).with_for_update()
                    coupon = (await session.execute(coupon_stmt)).scalar_one_or_none()
                    if coupon:
                        discount = await coupon_service.calculate_discount(coupon, total_price)
                        # [PHASE_10.P3v2 / F7 — F-18] القاعدة الأرضية لمنتجات
                        # المزود: الكوبون لا يستطيع خفض السعر النهائي تحت
                        # (التكلفة + الأرضي) — كوبون 10% على باقة هامشها 5%
                        # = بيع تحت التكلفة (وربما بخسارة). الفحص قبل
                        # استهلاك الكوبون (used_count لا يزيد عند رفض الأرضي —
                        # نص V1 حرفياً) وقبل أي خصم — فشل نظيف مثل سائر
                        # الفحوصات: لا طلب إطلاقاً. منتج يدوي: سلوك اليوم
                        # حرفياً بلا أرضي (معيار قبول 3).
                        final_after_coupon = max(0, total_price - discount)
                        if (product.provider_code
                                and product.provider_cost_cents is not None
                                and final_after_coupon
                                < (product.provider_cost_cents
                                   + coupon_floor_cents)):
                            await session.rollback()
                            return False, get_text(
                                "err_coupon_below_provider_floor",
                                purchase_lang), None
                        coupon.used_count += 1
                        if coupon.used_count >= coupon.max_uses:
                            coupon.is_active = False

                final_price = max(0, total_price - discount)
                if user.balance < final_price:
                    current_balance = user.balance
                    required_amount = final_price
                    await session.rollback()
                    return False, get_text(
                        "purchase_fail_insufficient_balance", purchase_lang,
                        required=Decimal(required_amount) / Decimal("100"),
                        balance=Decimal(current_balance) / Decimal("100")), None

                success, res = await wallet_service.update_balance(
                    target_uid=user_id, delta_cents=-final_price,
                    log_type="PURCHASE", reason=f"شراء منتج: {product.name}",
                    session=session
                )
                if not success:
                    await session.rollback()
                    return False, res, None

                if product.has_auto_inventory and inventory_item_id:
                    inv_item_to_mark = (await session.execute(
                        select(InventoryItem).where(InventoryItem.id == inventory_item_id).with_for_update()
                    )).scalar_one_or_none()
                    if not inv_item_to_mark:
                        # استدعاء update_balance قبل rollback كان dead-code —
                        # rollback يُلغي كل التغييرات في الجلسة بما فيها الاسترداد. نكتفي بالـ rollback
                        # لإعادة الرصيد (لم يُ commit الخصم بعد).
                        await session.rollback()
                        logger.warning(
                            f"[execute_purchase] Inventory item {inventory_item_id} vanished mid-transaction "
                            f"for user {user_id}"
                        )
                        return False, get_text("purchase_fail_out_of_stock", purchase_lang), None
                    inv_item_to_mark.status = InventoryStatus.SOLD
                elif not product.has_auto_inventory and product.stock_quantity > 0:
                    product.stock_quantity -= 1

                # [PHASE_9 / T5.1] فرع المزود — أقل تدخل (الخط الأحمر 2).
                is_provider = bool(product.provider_code)
                order = Order(
                    user_id=user_id, product_id=product.id,
                    price_usd=final_price, discount_amount=discount,
                    coupon_code=coupon_code,
                    status=(
                        OrderStatus.IN_PROGRESS if is_provider
                        else (OrderStatus.COMPLETED if product.has_auto_inventory else OrderStatus.PAID)
                    ),
                    execution_type="API" if is_provider else "MANUAL",
                    inventory_item_id=inventory_item_id,
                    delivery_data=delivery_data,
                    player_id=player_id,
                    # أعمدة رحلة المزود (0005) + حقلا رحلة الشراء (0006 — E-01/E-03):
                    server_id=server_id if is_provider else None,
                    provider_code=product.provider_code if is_provider else None,
                    provider_cost_cents=product.provider_cost_cents if is_provider else None,
                    charname=(charname.strip() if charname else None) if is_provider else None,
                    verified_nickname=(verified_nickname or None) if is_provider else None,
                )
                session.add(order)
                await session.flush()

                if is_provider:
                    # partner_order_id مقدس (الخط الأحمر 5): ORD-{id} مرة واحدة —
                    # إعادة الإرسال بنفسه آمنة (409 يعيد القائم؛ لا شحن مزدوج).
                    order.partner_order_id = f"ORD-{order.id}"

                if inventory_item_id:
                    inv_link_stmt = select(InventoryItem).where(InventoryItem.id == inventory_item_id)
                    inv_obj = (await session.execute(inv_link_stmt)).scalar_one_or_none()
                    if inv_obj:
                        inv_obj.order_id = order.id

                await session.commit()
                order_id = order.id
                # توزيع عمولة الإحالة بعد commit (وليس فقط عند الإيداع).
                # distribute_commission_on_purchase تُدار ذريياً: تستخدم with_for_update على
                # Referral + فحص ReferralCommission المُسبق لمنع التكرار. لو فشلت لا تُكسر
                # عملية الشراء (logger.error فقط) — العميل حصل على طلبه.
                try:
                    from services.referral_service import referral_service
                    await referral_service.distribute_commission_on_purchase(order)
                except Exception as comm_err:
                    logger.error(
                        f"[execute_purchase] فشل توزيع عمولة الإحالة للطلب {order_id}: {comm_err}"
                    )
                return True, "تمت عملية الشراء بنجاح", order
        except Exception as e:
            logger.error(f"خطأ في دالة OrderCreationService.execute_purchase: {e}")
            return False, f"خطأ داخلي: {str(e)}", None

    async def execute_cart_purchase(self, user_id: int, coupon_code: Optional[str] = None) -> Tuple[
        bool, Union[str, dict]]:
        """تنفيذ شراء جميع محتويات السلة ذرياً"""
        try:
            # [P3-V2 / F8] لغة الزبون قبل كل رسائل الرفض (كانت صلبة بالعربية
            # حتى لزبون EN — الخط الأحمر 7).
            stock_lang = await fetch_user_language(user_id)
            if await settings_service.is_emergency_stop():
                return False, get_text("purchase_fail_maintenance", stock_lang)

            max_daily = await settings_service.get_max_daily_orders()

            async with db_manager.get_session() as session:
                user_stmt = select(User).where(User.telegram_id == user_id).with_for_update()
                user = (await session.execute(user_stmt)).scalar_one_or_none()
                # [AUDIT-FIX-P5 CORE-020] rollback صريح قبل كل early return لتجنب أي
                # carry-over للـ pending state ضمن الجلسة.
                if not user:
                    await session.rollback()
                    return False, get_text(
                        "purchase_fail_user_not_found", stock_lang)

                from datetime import datetime, time as dt_time, timezone as dt_timezone
                today_start = datetime.combine(datetime.now(dt_timezone.utc).date(), dt_time.min)
                daily_count_stmt = select(func.count(Order.id)).where(
                    Order.user_id == user_id,
                    Order.created_at >= today_start,
                    Order.status.notin_([
                        OrderStatus.CANCELLED,
                        OrderStatus.REFUNDED,
                        OrderStatus.FAILED
                    ])
                )
                current_daily = (await session.execute(daily_count_stmt)).scalar() or 0
                if current_daily >= max_daily:
                    await session.rollback()
                    return False, get_text("purchase_fail_daily_limit", stock_lang)

                cart_stmt = select(CartItem).where(CartItem.user_id == user_id).options(selectinload(CartItem.product))
                cart_items = (await session.execute(cart_stmt)).scalars().all()
                if not cart_items:
                    # [AUDIT-FIX-P5 CORE-020] rollback صريح
                    await session.rollback()
                    return False, get_text("purchase_fail_cart_empty", stock_lang)

                for item in cart_items:
                    p = item.product
                    if p is None:
                        # [AUDIT-FIX-P5 CORE-020] rollback صريح
                        await session.rollback()
                        return False, get_text("purchase_fail_cart_deleted_product", stock_lang)
                    # [PHASE_9 / T5.4] دفاع بالعمق: منتجات المزود خارج السلة
                    # كلياً — لو وصلت واحدة حتى هنا تُرفض السلة كلها.
                    # [NAV-CAT v3.0 / المرحلة 4 — 4.6] النص الخام العربي صار
                    # مفتاح i18n (كان يظهر خاماً لزبون EN في الـ toast).
                    if getattr(p, "provider_code", None):
                        await session.rollback()
                        return False, get_text(
                            "cart_fail_provider_product", stock_lang)
                    if not p.is_active:
                        # [AUDIT-FIX-P5 CORE-020] rollback صريح
                        # [NAV-CAT v3.0 / المرحلة 4 — 4.6] مفتاح i18n بدل النص الخام.
                        await session.rollback()
                        return False, get_text(
                            "cart_fail_product_inactive", stock_lang,
                            name=p.name)
                    if not p.has_auto_inventory and p.stock_quantity == 0:
                        # [AUDIT-FIX-P5 CORE-020] rollback صريح
                        # [NAV-CAT v3.0 / المرحلة 4 — 4.6] المفتاح القائم
                        # cart_stock_exhausted بدل النص الخام المكرر.
                        await session.rollback()
                        return False, get_text(
                            "cart_stock_exhausted", stock_lang, name=p.name)
                    # [PHASE_10.P3v2 / S4 — عائد الفحص S-04] الفحص كان == 0
                    # فقط: سلة 5 وحدات لمنتج مخزونه 2 كانت تمرّ وتُخصم ثم
                    # تُنشئ طلبات بلا مخزون (التجاوز الصامت في حلقة الشراء).
                    # الآن: كمية العنصر كاملة مقابل المخزون قبل أي خصم
                    # (الخط الأحمر 2: قبل الخصم داخل نفس الترتيب — لا إعادة
                    # ترتيب) — برسالة تحدد المنتج والمتاح عبر get_text.
                    if (not p.has_auto_inventory
                            and p.stock_quantity != -1
                            and item.quantity > p.stock_quantity):
                        # القيم تُلتقط قبل rollback — الـ rollback يُبطل صلاحية
                        # الكائنات فيكسر أي وصول لاحق لسماتها (greenlet).
                        _p_name = p.name
                        _p_stock = p.stock_quantity
                        await session.rollback()
                        return False, get_text(
                            "cart_over_stock", stock_lang,
                            name=_p_name, stock=_p_stock)

                cart_total_items = sum(item.quantity for item in cart_items)
                if current_daily + cart_total_items > max_daily:
                    remaining = max(0, max_daily - current_daily)
                    # [AUDIT-FIX-P5 CORE-020] rollback صريح
                    # [NAV-CAT v3.0 / المرحلة 4 — 4.6] نفس صنف العيب: نص عربي
                    # خام من نفس الدالة يظهر لزبون EN — مفتاح i18n (ar/en).
                    await session.rollback()
                    return False, get_text(
                        "cart_fail_daily_limit", stock_lang,
                        count=cart_total_items, remaining=remaining,
                        max=max_daily)

                limited_product_ids = [
                    item.product_id for item in cart_items
                    if not item.product.has_auto_inventory
                       and item.product.stock_quantity > 0
                ]
                if limited_product_ids:
                    locked_stmt = select(Product).where(
                        Product.id.in_(limited_product_ids)
                    ).with_for_update()
                    locked = (await session.execute(locked_stmt)).scalars().all()
                    locked_map = {p.id: p for p in locked}
                    for item in cart_items:
                        if item.product_id in locked_map:
                            item.product = locked_map[item.product_id]

                total_cents = sum(item.product.price_usd * item.quantity for item in cart_items)
                discount_cents = 0

                if coupon_code:
                    is_valid, msg = await coupon_service.validate_coupon(coupon_code, user_id, total_cents,
                                                                         session=session)
                    if not is_valid:
                        # [AUDIT-FIX-P5 CORE-020] rollback صريح
                        await session.rollback()
                        return False, msg

                    coupon_stmt = select(Coupon).where(Coupon.code == coupon_code).with_for_update()
                    coupon_obj = (await session.execute(coupon_stmt)).scalar_one_or_none()
                    if coupon_obj:
                        discount_cents = await coupon_service.calculate_discount(coupon_obj, total_cents)
                        coupon_obj.used_count += 1
                        if coupon_obj.used_count >= coupon_obj.max_uses:
                            coupon_obj.is_active = False

                final_total = max(0, total_cents - discount_cents)
                if user.balance < final_total:
                    # [AUDIT-FIX-P5 CORE-020] rollback صريح
                    # [NAV-CAT v3.0 / المرحلة 4 — 4.6/‏P-43] رسالة الرصيد كانت
                    # نصاً خاماً يكشف رصيد المستخدم في toast السلة — الآن مفتاح
                    # i18n بلا أرقام رصيد إطلاقاً (المطلوب فقط، لا الرصيد).
                    await session.rollback()
                    return False, get_text(
                        "cart_fail_insufficient_balance", stock_lang)

                success, result_msg = await wallet_service.update_balance(
                    target_uid=user_id, delta_cents=-final_total,
                    log_type="CART_PURCHASE", reason="شراء سلة التسوق",
                    session=session
                )
                if not success:
                    await session.rollback()
                    return False, result_msg

                orders_created = 0
                deliveries = []  # قائمة بيانات التسليم للمنتجات التلقائية
                # العمولة تُوزَّع على الإيداع فقط (wallet.py) — لا استيراد يتيم هنا
                for item in cart_items:
                    for _ in range(item.quantity):
                        item_price = item.product.price_usd
                        if total_cents > 0:
                            # [PHASE_10.P3v2 / F7 — ضم M-08] الحساب المالي
                            # بالـDecimal حصراً (الخط الأحمر 5): توزيع خصم
                            # السلة بـROUND_HALF_UP — القسمة الطافية كانت
                            # تقصّ بلا نصافٍ (int() truncates) وتعتمد تمثيل
                            # float الثنائي في حساب مالي.
                            item_discount = int(
                                (Decimal(discount_cents) * Decimal(item_price)
                                 / Decimal(total_cents)).quantize(
                                    Decimal("1"), rounding=ROUND_HALF_UP))
                        else:
                            item_discount = 0
                        item_final_price = max(0, item_price - item_discount)

                        item_inventory_id = None
                        item_delivery_data = None
                        if item.product.has_auto_inventory:
                            inv_stmt = select(InventoryItem).where(
                                InventoryItem.product_id == item.product.id,
                                InventoryItem.status == InventoryStatus.AVAILABLE
                            ).limit(1).with_for_update()
                            inv_item = (await session.execute(inv_stmt)).scalar_one_or_none()
                            if not inv_item:
                                # استدعاء update_balance قبل
                                # rollback كان dead-code — rollback يُلغي الخصم تلقائياً.
                                # [NAV-CAT v3.0 / المرحلة 4 — 4.6] نفس نص :384 —
                                # المفتاح القائم + التقاط الاسم/المعرف قبل rollback
                                # (إبطال صلاحية الكائنات بعد rollback — عرف :510).
                                _inv_name = item.product.name
                                _inv_pid = item.product.id
                                await session.rollback()
                                logger.warning(
                                    f"[execute_cart_purchase] Inventory for product {_inv_pid} "
                                    f"vanished mid-transaction for user {user_id}"
                                )
                                return False, get_text(
                                    "cart_stock_exhausted", stock_lang,
                                    name=_inv_name)
                            inv_item.status = InventoryStatus.SOLD
                            item_inventory_id = inv_item.id
                            item_delivery_data = inv_item.item_data
                        elif item.product.stock_quantity != -1:
                            # [PHASE_10.P3v2 / S4 — عائد الفحص S-04] خلفية
                            # دفاعية: عند نفاد المخزون منتصف الحلقة (سباق على
                            # الصف بين الفحص والقفل) لا يُنشأ الطلب — الكود
                            # القديم كان يتجاوز صامتاً (بلا خصم وبلا رفض)
                            # ويُنشئ الطلب رغم ذلك.
                            if item.product.stock_quantity <= 0:
                                # القيم قبل rollback (إبطال صلاحية الكائنات)
                                _ex_name = item.product.name
                                _ex_pid = item.product.id
                                await session.rollback()
                                logger.warning(
                                    f"[execute_cart_purchase] Stock for product "
                                    f"{_ex_pid} exhausted mid-loop for "
                                    f"user {user_id} — rollback, no order created"
                                )
                                return False, get_text(
                                    "cart_stock_exhausted", stock_lang,
                                    name=_ex_name)
                            item.product.stock_quantity -= 1

                        new_order = Order(
                            user_id=user_id, product_id=item.product.id,
                            price_usd=item_final_price,
                            discount_amount=item_discount,
                            status=OrderStatus.COMPLETED if item.product.has_auto_inventory else OrderStatus.PAID,
                            coupon_code=coupon_code,
                            inventory_item_id=item_inventory_id,
                            delivery_data=item_delivery_data,
                        )
                        session.add(new_order)
                        await session.flush()

                        if item_inventory_id:
                            inv_link = (await session.execute(
                                select(InventoryItem).where(InventoryItem.id == item_inventory_id)
                            )).scalar_one_or_none()
                            if inv_link:
                                inv_link.order_id = new_order.id

                        if item_delivery_data:
                            deliveries.append({
                                "product_name": item.product.name,
                                "delivery_data": item_delivery_data,
                                "order_id": new_order.id
                            })
                        orders_created += 1
                    await session.delete(item)

                # نجمع ids الطلبات المُنشأة قبل commit لتوزيع
                # العمولة بعدها. flush() يضمن تعبئة id في كل Order قبل commit.
                await session.flush()
                created_order_ids: List[int] = [
                    o.id for o in session.new if isinstance(o, Order) and o.id is not None
                ]

                await session.commit()
                # توزيع عمولة الإحالة لكل طلب بعد commit.
                # كل استدعاء مستقل وقابل لإعادة المحاولة (with_for_update على Referral
                # + فحص ReferralCommission المُسبق لمنع التكرار).
                try:
                    from services.referral_service import referral_service
                    for oid in created_order_ids:
                        try:
                            # نُمرِّر كائن Order خفيف — نحتاج فقط id, user_id, price_usd.
                            light_order = await order_query_service.get_order_by_id(oid)
                            if light_order:
                                await referral_service.distribute_commission_on_purchase(light_order)
                        except Exception as comm_err:
                            logger.error(
                                f"[execute_cart_purchase] فشل توزيع عمولة الإحالة للطلب {oid}: {comm_err}"
                            )
                except Exception as outer_err:
                    logger.error(
                        f"[execute_cart_purchase] خطأ عام في توزيع العمولات: {outer_err}"
                    )

                return True, {
                    "total_price": final_total,
                    "order_count": orders_created,
                    "deliveries": deliveries  # قائمة بيانات التسليم للمنتجات التلقائية
                }
        except Exception as e:
            logger.error(f"خطأ في دالة OrderCreationService.execute_cart_purchase: {e}")
            return False, f"خطأ داخلي: {str(e)}"



# مثال وحيد للخدمة — يُستورَد عبر Facade في services/order_service.py
order_creation_service = OrderCreationService()
