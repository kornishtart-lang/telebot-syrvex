"""services/order_query_service.py — OrderQueryService
=================================================

خدمة استعلامات الطلبات (للقراءة فقط). تحتوي على كل الدوال التي تجلب
بيانات الطلبات للقراءة فقط — هذا الملف لا يُجري أي قفل صفوف.

تم استخراج هذا الملف من `services/order_service.py` (المرحلة 2 — الجولة 4
من 7) كجزء من إعادة هيكلة الـ OrderService إلى 4 خدمات متخصصة + Facade.

الدوال المُعرَّفة هنا:
    - get_order_by_id(order_id)
    - get_user_orders(user_id, limit)
    - get_user_orders_count(user_id)
    - get_daily_order_count(user_id)
    - get_orders_by_status_paginated(status, limit, offset)
    - reconcile_missing_referral_commissions(max_age_hours, batch_limit)

⚠️ ملاحظة هندسية:
    أي دالة تحتاج إلى قفل صفوف يجب أن تنتقل إلى
    `order_creation_service.py` / `order_payment_service.py` /
    `order_cancellation_service.py` وليست هنا.

    reconcile_missing_referral_commissions استثناء تقني: function body
    نفسها لا تُجري أي قفل صفوف — كلها SELECTs. الكتابات تحدث داخل
    referral_service.distribute_commission_on_purchase التي تفتح session
    خاصة بها.
"""
import logging
from typing import List, Tuple, Optional

from sqlalchemy.future import select
from sqlalchemy import func
from sqlalchemy.orm import selectinload

from database.manager import db_manager
from database.models import Order
from database.constants import OrderStatus

logger = logging.getLogger(__name__)

#: [PHASE_10.P3 / F3 — F-06] حجم صفحة «طلباتي» (10 طلبات/صفحة — نص V1).
USER_ORDERS_PAGE_SIZE = 10


class OrderQueryService:
    """خدمة استعلامات الطلبات — قراءة فقط، لا قفل صفوف إطلاقاً."""

    async def get_order_by_id(self, order_id: int) -> Optional[Order]:
        """جلب بيانات طلب محدد"""
        async with db_manager.get_session() as session:
            stmt = select(Order).where(Order.id == order_id).options(
                selectinload(Order.product),
                selectinload(Order.user)
            )
            result = await session.execute(stmt)
            return result.scalar_one_or_none()

    async def get_user_orders(self, user_id: int, limit: int = 10) -> List[Order]:
        """جلب آخر طلبات المستخدم"""
        async with db_manager.get_session() as session:
            stmt = select(Order).where(Order.user_id == user_id).order_by(Order.created_at.desc()).limit(limit)
            # [PHASE_10.P3 / F3 — F-06] تحميل المنتج المنتسب: اسم الباقة
            # كان غير متاح فلا يمكن عرضه في «طلباتي» أصلاً.
            stmt = stmt.options(selectinload(Order.product))
            result = await session.execute(stmt)
            return result.scalars().all()

    # ── [PHASE_10.P3 / F3 — F-06] «طلباتي» الموحدة: صفحة + عدد ───────────

    async def get_user_orders_page(
        self, user_id: int, page: int = 0,
        page_size: int = USER_ORDERS_PAGE_SIZE,
    ) -> Tuple[List[Order], int]:
        """صفحة طلبات المستخدم (الأحدث أولاً) + العدد الكلي.

        الترقيم بدل limit=10 الصامت (نص F3-أ): أزرار سابق/تالي على نمط
        adm_ords القائم — والمنتج مُحمَّل منتسباً لكل صفحة.
        """
        page = max(0, int(page))
        async with db_manager.get_session() as session:
            total = (await session.execute(
                select(func.count(Order.id)).where(
                    Order.user_id == user_id))).scalar() or 0
            stmt = (
                select(Order)
                .where(Order.user_id == user_id)
                .order_by(Order.created_at.desc(), Order.id.desc())
                .offset(page * page_size).limit(page_size)
                .options(selectinload(Order.product))
            )
            orders = (await session.execute(stmt)).scalars().all()
            return list(orders), int(total)

    @staticmethod
    def order_status_text(status, lang: str) -> str:
        """خريطة الحالات الكاملة (نص F3-أ/F-05) — كل الحالات الثمانية عبر
        get_text بمفاتيح my_orders_status_* (بما فيها IN_PROGRESS — الحالة
        الأكثر شيوعاً في المتجر كانت تسقط إلى نص enum خام)."""
        from utils.translations import get_text
        keys = {
            OrderStatus.NEW: "my_orders_status_new",
            OrderStatus.PENDING: "my_orders_status_pending",
            OrderStatus.PAID: "my_orders_status_paid",
            OrderStatus.IN_PROGRESS: "my_orders_status_in_progress",
            OrderStatus.COMPLETED: "my_orders_status_completed",
            OrderStatus.CANCELLED: "my_orders_status_cancelled",
            OrderStatus.FAILED: "my_orders_status_failed",
            OrderStatus.REFUNDED: "my_orders_status_refunded",
        }
        key = keys.get(status)
        if key is None:
            return str(getattr(status, "value", status))
        return get_text(key, lang)

    @staticmethod
    def render_user_orders_text(orders, lang: str) -> str:
        """بناء أسطر قائمة «طلباتي» — التنفيذ الوحيد الذي تستهلكه نقطتا
        الدخول (كولباك navigation + زر النص user.py — كانا تنفيذين متضاربين:
        أحدهما بلا حالة أصلاً والآخر بخريطة ناقصة)."""
        from decimal import Decimal

        from utils.translations import get_text
        lines = []
        for o in orders:
            product_name = (o.product.name if o.product else "—")
            line = get_text(
                "my_orders_line", lang,
                id=o.id,
                status=OrderQueryService.order_status_text(o.status, lang),
                product=product_name,
                price=Decimal(o.price_usd) / Decimal(100),
            )
            # [إضافة V2 رقم 2] اللقب من بيانات التسليم إن وجد — مختصراً.
            nickname = ""
            if o.delivery_data:
                try:
                    import json as _json
                    nickname = str(
                        _json.loads(o.delivery_data).get("nickname") or "")
                except Exception:
                    nickname = ""
            if nickname:
                line = line.rstrip("\n") + get_text(
                    "my_orders_nickname_suffix", lang,
                    nickname=nickname[:24]) + "\n"
            lines.append(line)
        return "".join(lines)

    @staticmethod
    def render_user_order_detail(order, lang: str) -> str:
        """شاشة تفاصيل طلب الزبون (نص F3-ب — أول وجود لها في المستودع).

        الأمان: كل قيمة عرضية تمر عبر html.escape (لا تكرار ثغرة XSS
        القديمة) — بيانات التسليم مصدرها رد المزود وإدخال أدمن حر.
        """
        import json as _json
        from decimal import Decimal
        from html import escape

        from utils.translations import get_text

        text = get_text("my_order_detail_title", lang, id=order.id)
        if order.product is not None:
            text += get_text(
                "my_order_detail_product", lang,
                product=escape(str(order.product.name)))
            game = getattr(order.product, "external_game_code", None)
            if game:
                text += get_text(
                    "my_order_detail_game", lang, game=escape(str(game)))
        text += get_text(
            "my_order_detail_price", lang,
            price=Decimal(order.price_usd) / Decimal(100))
        text += get_text(
            "my_order_detail_status", lang,
            status=OrderQueryService.order_status_text(order.status, lang))
        if order.player_id:
            text += get_text(
                "my_order_detail_player", lang,
                player=escape(str(order.player_id)))
        if order.server_id:
            text += get_text(
                "my_order_detail_server", lang,
                server=escape(str(order.server_id)))
        if order.verified_nickname:
            text += get_text(
                "my_order_detail_nickname", lang,
                nickname=escape(str(order.verified_nickname)))
        if order.created_at:
            text += get_text(
                "my_order_detail_created", lang,
                created=order.created_at.strftime("%Y-%m-%d %H:%M"))

        # بيانات التسليم عند الاكتمال (منتج مزود: JSON مفاتيح معيارية؛
        # طلب يدوي مكتمل: النص كما أدخله الأدمن — مهرباً في الحالتين).
        from database.constants import OrderStatus as _OS
        if order.status == _OS.COMPLETED and order.delivery_data:
            text += get_text("my_order_delivery_title", lang)
            payload = None
            try:
                payload = _json.loads(order.delivery_data)
            except Exception:
                payload = None
            if isinstance(payload, dict):
                if payload.get("reference"):
                    text += get_text(
                        "my_order_delivery_ref", lang,
                        reference=escape(str(payload["reference"])))
                if payload.get("nickname"):
                    text += get_text(
                        "my_order_delivery_nickname", lang,
                        nickname=escape(str(payload["nickname"])))
                if payload.get("amount") is not None:
                    try:
                        amount = Decimal(str(payload["amount"]))
                    except Exception:
                        amount = None
                    if amount is not None:
                        text += get_text(
                            "my_order_delivery_amount", lang, amount=amount)
                # [إضافة V2 رقم 1] أكواد التسليم (بطاقات الهدايا/المفاتيح —
                # بنية T5/T6 الجاهزة تُستهلك أول مرة أمام الزبون).
                codes = payload.get("voucher_codes")
                if isinstance(codes, list) and codes:
                    text += get_text("my_order_codes_title", lang)
                    for code in codes[:20]:
                        text += get_text(
                            "my_order_code_line", lang,
                            code=escape(str(code)))
            else:
                # نص حر (تسليم يدوي) — مهرب بالكامل:
                text += escape(str(order.delivery_data))[:1500] + "\n"
        return text

    async def get_user_orders_count(self, user_id: int) -> int:
        """ جلب عدد طلبات المستخدم الكلي بـ COUNT مباشرة بدون جلب البيانات"""
        async with db_manager.get_session() as session:
            stmt = select(func.count(Order.id)).where(Order.user_id == user_id)
            result = await session.execute(stmt)
            return result.scalar() or 0

    async def get_daily_order_count(self, user_id: int) -> int:
        """جلب عدد طلبات المستخدم اليوم"""
        return await db_manager.get_daily_order_count(user_id)

    async def get_orders_by_status_paginated(self, status: str, limit: int, offset: int) -> Tuple[List[Order], int]:
        """جلب الطلبات حسب الحالة مع الترقيم — توحيد limit/offset مباشرة"""
        page_size = limit if limit > 0 else 10
        page = (offset // page_size) + 1 if page_size > 0 and offset >= 0 else 1
        return await db_manager.get_orders_by_status_paginated(status, page, page_size)

    # ══════════════════════════════════════════════════════════════════════════
    # مصالحة عمولات الإحالة المفقودة
    # ══════════════════════════════════════════════════════════════════════════
    # المشكلة: distribute_commission_on_purchase يُستدعى بعد session.commit()
    # في execute_purchase و execute_cart_purchase. لو فشل (DB error, deadlock)，
    # الطلب ملتزم لكن العمولة لم تُوزَّع — لا توجد آلية إعادة محاولة.
    # الإصلاح: لا ننقل distribute_commission خارج الـ transaction (يحافظ على
    # عقد الذرية المالية الموجود). بدلاً من ذلك، نُضيف هذه الدالة التي تبحث عن
    # الطلبات الملتزمة (COMPLETED/PAID) بدون ReferralCommission وتُعيد توزيع
    # العمولة بأمان. تُستدعى من cron job كل 5 دقائق في main.py.
    # ══════════════════════════════════════════════════════════════════════════

    async def reconcile_missing_referral_commissions(
        self, max_age_hours: int = 24, batch_limit: int = 100
    ) -> int:
        """ مصالحة عمولات الإحالة المفقودة للطلبات الملتزمة.

        يبحث عن طلبات بحالة COMPLETED أو PAID (ملتزمة) لم يُسجَّل لها
        ReferralCommission، ويُعيد توزيع العمولة بأمان. آمن للتشغيل المتكرر —
        distribute_commission_on_purchase يستخدم with_for_update على Referral
        + فحص ReferralCommission المُسبق لمنع التكرار.

        Args:
            max_age_hours: أقصى عمر للطلب بالساعات (للحد من حجم البحث ومنع
                إعادة معالجة طلبات قديمة جداً قد تكون أُهملت عمداً). الافتراضي 24 ساعة.
            batch_limit: أقصى عدد طلبات يُعالجها كل استدعاء (للحد من load
                على DB عند تراكم الطلبات بعد outage). الافتراضي 100.

        Returns:
            عدد الطلبات التي تمت مصالحتها بنجاح (قد يكون 0 لو لا توجد طلبات
            مفقودة أو جميع المحاولات فشلت).
        """
        try:
            from datetime import datetime, timezone as dt_timezone, timedelta
            from database.models import ReferralCommission
            from services.referral_service import referral_service

            cutoff = datetime.now(dt_timezone.utc) - timedelta(hours=max_age_hours)
            committed_statuses = [OrderStatus.COMPLETED, OrderStatus.PAID]

            # ── Phase 1: SELECT قصير لجلب IDs الطلبات المفقودة فقط ─────────
            # LEFT JOIN على ReferralCommission.order_id + WHERE IS NULL يكشف
            # الطلبات بدون أي سجل عمولة. نُجلب IDs فقط ثم نُغلق session سريعاً
            # لتفادي احتجاز connection أثناء معالجة كل طلب.
            orphan_order_ids: list = []
            async with db_manager.get_session() as session:
                stmt = (
                    select(Order.id)
                    .outerjoin(
                        ReferralCommission,
                        ReferralCommission.order_id == Order.id,
                    )
                    .where(
                        Order.status.in_(committed_statuses),
                        Order.created_at >= cutoff,
                        ReferralCommission.id.is_(None),
                    )
                    .order_by(Order.created_at.asc())
                    .limit(batch_limit)
                )
                result = await session.execute(stmt)
                orphan_order_ids = [row[0] for row in result.all()]

            if not orphan_order_ids:
                return 0

            logger.info(
                f"[reconcile_missing_referral_commissions] وجد {len(orphan_order_ids)} "
                f"طلب ملتزم بدون ReferralCommission (نافذة {max_age_hours}h). جاري المصالحة..."
            )

            # ── Phase 2: معالجة كل طلب في معاملة مستقلة ───────────────────
            # distribute_commission_on_purchase يفتح session خاصة به عند تمرير
            # session=None (الـ default) ويستخدم with_for_update على Referral
            # + فحص ReferralCommission المُسبق. آمن للتشغيل المتزامن مع
            # execute_purchase العادي — لو سبق ووُزِّعت العمولة، الدالة تتخطاه.
            reconciled = 0
            for oid in orphan_order_ids:
                try:
                    order = await self.get_order_by_id(oid)
                    if not order:
                        logger.warning(
                            f"[reconcile_missing_referral_commissions] الطلب {oid} "
                            f"اختفى بين Phase 1 و Phase 2 — تخطٍّ."
                        )
                        continue
                    # فحص مبدئي للحالة — قد تكون تغيّرت أثناء المعالجة
                    if order.status not in committed_statuses:
                        logger.info(
                            f"[reconcile_missing_referral_commissions] الطلب {oid} "
                            f"حالته تغيّرت إلى {order.status} — تخطٍّ."
                        )
                        continue
                    await referral_service.distribute_commission_on_purchase(order)
                    reconciled += 1
                except Exception as order_err:
                    logger.error(
                        f"[reconcile_missing_referral_commissions] فشل مصالحة "
                        f"الطلب {oid}: {order_err}",
                        exc_info=True,
                    )

            if reconciled > 0:
                logger.info(
                    f"[reconcile_missing_referral_commissions] تمت مصالحة "
                    f"{reconciled} طلب بنجاح من أصل {len(orphan_order_ids)}."
                )
            else:
                logger.info(
                    "[reconcile_missing_referral_commissions] لم تُصالح أي عمولة "
                    "(قد تكون جميع الطلبات بلا محيل أو العمولة = 0)."
                )
            return reconciled
        except Exception as e:
            logger.error(
                f"خطأ في reconcile_missing_referral_commissions: {e}",
                exc_info=True,
            )
            return 0


# مثال وحيد للخدمة — يُستورَد عبر Facade في services/order_service.py
order_query_service = OrderQueryService()
