"""
modules/smm/services/smm_service.py
المنطق المالي الكامل لشراء خدمات السوشيال ميديا.

[PHASE_14] ميزة جديدة من الصفر — هندسة المعاملات حرفياً بنية
modules/sms/services/sms_service.py (خطة §3.3) مع فروقات SMM:
  - معادلات تسعير Decimal دالة الكمية (§3.3-أ) موحَّدة هنا حصراً.
  - PARTIAL باسترداد نسبي (حالة جديدة كلياً على النظام).
  - محرك حالة موحَّد (apply_provider_status) يستهلكه زر التحديث
    والمراقب معاً — مصدر واحد للحقيقة يمنع double-spend تحديث+مراقب.

المسؤوليات:
  1. فحص رصيد مزوّد SMM
  2. فحص رصيد المستخدم (with_for_update — Race Condition Guard)
  3. خصم الرصيد وإنشاء SmmOrder بحالة PENDING (المعاملة 1)
  4. إنشاء الطلب لدى المزوّد خارج أي معاملة DB (CORE-020) ثم تعبئة
     النتيجة في معاملة ثانية مقفولة (المعاملة 2)
  5. استرداد فوري/نسبي/كامل آمن عند أي فشل — بترتيب قفل موحَّد
     User → SmmOrder في كل المسارات (لا يُغيَّر أبداً)

لا تتواصل مع Telegram مباشرة — تُعيد PurchaseResult فقط.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from decimal import Decimal, ROUND_CEILING, InvalidOperation
from typing import List, Optional

from modules.smm.services.smm_types import (
    SmmOrderSummary,
    PurchaseStatus,
    PurchaseResult,
)

logger = logging.getLogger(__name__)


# ── معادلات التسعير (Decimal حصراً — تُطبَّق في مكان واحد ويُختبر §3.3-أ) ──

def compute_cost_cents(rate: Decimal, quantity: int) -> int:
    """تكلفة المزوّد = ceil(rate × quantity / 1000 × 100) — Ceiling يحمي
    من التحميل تحت الكلفة بفروق التقريب."""
    cents = (Decimal(str(rate)) * Decimal(str(quantity)) / Decimal("1000")
             * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_CEILING)
    return int(cents)


def compute_price_cents(cost_cents: int, multiplier: Decimal,
                        fixed_fee_cents: int) -> int:
    """سعر البيع = ceil(cost × multiplier) + fixed_fee — multiplier من
    smm_profit_multiplier (≥1.0) وfee من smm_fixed_fee_cents (≥0)."""
    cents = (Decimal(str(cost_cents)) * Decimal(str(multiplier))) \
        .quantize(Decimal("1"), rounding=ROUND_CEILING)
    return int(cents) + int(fixed_fee_cents)


def compute_partial_refund_cents(price_cents: int, remains: int,
                                 quantity: int) -> int:
    """استرداد Partial = ceil(price × remains / quantity) — Ceiling لصالح
    المستخدم (فرق ≤ سنت)."""
    if quantity <= 0 or remains <= 0:
        return 0
    cents = (Decimal(str(price_cents)) * Decimal(str(remains))
             / Decimal(str(quantity))).quantize(Decimal("1"),
                                                 rounding=ROUND_CEILING)
    return min(int(cents), int(price_cents))


# ── الخدمة المركزية ───────────────────────────────────────────────────────────

class SmmService:
    """
    الخدمة المركزية لشراء خدمات السوشيال ميديا.
    لا تتواصل مع Telegram مباشرة — تُعيد PurchaseResult فقط.
    """

    async def execute_purchase(
        self,
        user_id:          int,
        service_id:        str,
        service_name:     str,
        service_category:  Optional[str],
        link:              str,
        quantity:          int,
        cost_cents:       int,
        price_cents:      int,
        provider_id:      Optional[str] = None,
        service_refill:    bool = False,
        service_cancel:    bool = False,
    ) -> PurchaseResult:
        """تُنفِّذ دورة شراء كاملة بشكل ذري وآمن — الدورة الكاملة (§3.3-ب):

        provider_id=None  → المزود الافتراضي
        provider_id محدد → get_provider؛ غير مسجل → رفض فوري PROVIDER_ERROR
        بمفتاح err_provider_unavailable (لا fallback صامت أبداً).

        [NAV-CAT v3.0 / المرحلة 1 — المهمة 1.10] ``service_refill``/
        ``service_cancel``: قدرتا الخدمة من الكتالوج وقت الشراء تُخزّنان
        على صف الطلب (عمودان منطقيان — **بيانات عرض فقط، لا منطق مالي**)
        كي تُبنى أزرار بطاقة الطلب (تعبئة/إلغاء) من بيانات الطلب لا من
        قيمة يدوية — القيمة الافتراضية False تحفظ التوافق الخلفي التام.
        """
        # ── الخطوة 1: تحديد المزود ───────────────────────────────────────────
        try:
            if provider_id:
                from modules.smm.services.provider_registry import get_provider
                provider = get_provider(provider_id)
                if not provider:
                    logger.error(
                        "SmmService: المزود '%s' غير موجود في registry. "
                        "الشراء مرفوض — لا fallback صامت.", provider_id,
                    )
                    return PurchaseResult(
                        status=PurchaseStatus.PROVIDER_ERROR,
                        error_i18n_key="err_provider_unavailable",
                    )
            else:
                from modules.smm.services.provider_registry import get_default_provider
                provider = get_default_provider()

            # الخطوة 2: فحص رصيد المزوّد قبل أي خصم (تنبيه الأدمن من المعالج)
            provider_balance = await provider.get_balance()
            required_balance = Decimal(cost_cents) / 100
            if provider_balance < required_balance:
                logger.warning(
                    "SmmService: رصيد مزوّد SMM منخفض — متاح=%s$ مطلوب=%s$",
                    provider_balance, required_balance,
                )
                return PurchaseResult(
                    status=PurchaseStatus.INSUFFICIENT_PROVIDER_BALANCE,
                    error_i18n_key="smm_service_unavailable",
                    extra={"provider_balance": provider_balance,
                           "required": required_balance},
                )
        except Exception as exc:
            logger.error(f"SmmService: فشل فحص رصيد مزوّد SMM: {exc}")
            return PurchaseResult(
                status=PurchaseStatus.PROVIDER_ERROR,
                error_i18n_key="smm_provider_error",
            )

        # ── الخطوة 3: المعاملة 1 — قفل صف المستخدم + خصم + إنشاء PENDING ──
        order_id: Optional[int] = None
        try:
            from database.manager import db_manager
            from database.models import User, SmmOrder
            from sqlalchemy import select
            from services.wallet_service import wallet_service

            async with db_manager.get_session() as session:
                # SECURITY: with_for_update يمنع Race Condition عند الضغط المتزامن
                # (ترتيب القفل الموحَّد: User أولاً دائماً).
                result = await session.execute(
                    select(User)
                    .where(User.telegram_id == user_id)
                    .with_for_update()
                )
                user_obj = result.scalar_one_or_none()

                if not user_obj:
                    logger.error(f"SmmService: مستخدم {user_id} غير موجود في DB")
                    return PurchaseResult(
                        status=PurchaseStatus.DB_ERROR,
                        error_i18n_key="err_account_not_found",
                    )

                if user_obj.balance < price_cents:
                    return PurchaseResult(
                        status=PurchaseStatus.INSUFFICIENT_USER_BALANCE,
                        error_i18n_key="smm_no_balance",
                        extra={"price": price_cents, "balance": user_obj.balance},
                    )

                # لا حد لعدد الطلبات المتزامنة للمستخدم (OD-6) — المنع عبر
                # idempotency فقط (حاجز المعالج).

                # خصم الرصيد داخل نفس الـ session المقفولة
                deduct_ok, _ = await wallet_service.update_balance(
                    target_uid=user_id,
                    delta_cents=-price_cents,
                    log_type="PURCHASE",
                    reason=f"شراء خدمة سوشيال: {service_name} × {quantity}",
                    session=session,
                )
                if not deduct_ok:
                    logger.error(f"SmmService: فشل خصم الرصيد للمستخدم {user_id}")
                    return PurchaseResult(
                        status=PurchaseStatus.DB_ERROR,
                        error_i18n_key="smm_purchase_error",
                    )

                # إنشاء الطلب بحالة PENDING
                new_order = SmmOrder(
                    user_id=user_id,
                    provider_id=provider.provider_id,
                    service_id=service_id,
                    service_name=service_name,
                    service_category=service_category,
                    link=link,
                    quantity=quantity,
                    cost_cents=cost_cents,
                    price_cents=price_cents,
                    status="PENDING",
                    # [NAV-CAT v3.0 / المرحلة 1 — P-56] تجميد قدرتي الخدمة
                    # وقت الشراء (بيانات عرض — لا منطق مالي)
                    service_refill=bool(service_refill),
                    service_cancel=bool(service_cancel),
                )
                session.add(new_order)
                await session.flush()   # نحصل على الـ id قبل commit
                order_id = new_order.id
                await session.commit()

        except Exception as exc:
            logger.error(f"SmmService: خطأ في DB (خطوة الخصم/الطلب): {exc}",
                         exc_info=True)
            return PurchaseResult(
                status=PurchaseStatus.DB_ERROR,
                error_i18n_key="smm_purchase_error",
            )

        # ── الخطوة 4: إنشاء الطلب لدى المزوّد (خارج أي معاملة — CORE-020) ──
        ambiguous = False
        try:
            order_result = await provider.create_order(service_id, link, quantity)

            # المعاملة 2: جلسة جديدة، قفل صف الطلب، تعبئة النتيجة
            from database.manager import db_manager
            from database.models import SmmOrder
            from sqlalchemy import select

            async with db_manager.get_session() as session:
                result = await session.execute(
                    select(SmmOrder).where(SmmOrder.id == order_id).with_for_update()
                )
                order = result.scalar_one()
                order.provider_order_id = order_result.provider_order_id
                order.status = "IN_PROGRESS"
                await session.commit()

            # الرابط مقنَّع في السجلات — نطاق فقط (OD-3: _mask_link نمط المعالجات)
            logger.info(
                "SmmService: ✅ طلب SMM أُنشئ بنجاح order=%s provider=%s "
                "provider_order=%s (link مقنّع)",
                order_id, provider.provider_id, order_result.provider_order_id,
            )
            return PurchaseResult(
                status=PurchaseStatus.SUCCESS,
                order_id=order_id,
            )

        except Exception as exc:
            # فشل غامض (timeout/انقطاع بعد الإرسال — لا نعرف هل أُنشئ الطلب
            # لدى المزوّد)؟ نميّزه بالاسم: كل خطأ httpx شبكي = غامض؛ خطأ
            # SmmProError الصريح من اللوحة = معروف (اللوحة رفضت فلم يُنشأ شيء).
            import httpx
            ambiguous = isinstance(
                exc, (httpx.TimeoutException, httpx.TransportError, TimeoutError))
            if ambiguous:
                logger.error(
                    "SmmService: فشل غامض بعد الخصم (قد يكون الطلب أُنشئ لدى "
                    "المزوّد!) order=%s: %s", order_id, exc, exc_info=True)
            else:
                logger.error(
                    "SmmService: فشل إنشاء الطلب لدى المزوّد order=%s: %s",
                    order_id, exc, exc_info=True)

            # ── الخطوة 5: استرداد فوري ───────────────────────────────────────
            await self._refund_and_cancel(
                user_id=user_id,
                order_id=order_id,
                price_cents=price_cents,
                reason=f"استرداد تلقائي: فشل إرسال طلب سوشيال {service_name} × {quantity}",
            )
            if ambiguous:
                # سياسة OD-4: المستخدم استُرد كاملاً + تنبيه حرج فوري للأدمن
                # بمحتوى الطلب الكامل ليدقّق لوحة المزوّد يدوياً.
                try:
                    from services.notification_admin_alerts import (
                        _notify_admins_critical_failure,
                    )
                    await _notify_admins_critical_failure(
                        f"🚨 فشل غامض في إرسال طلب SMM — الطلب #{order_id} "
                        f"({service_name} × {quantity}، {price_cents / 100:.2f}$، "
                        f"المستخدم {user_id}، {datetime.now(timezone.utc).isoformat()}) — "
                        f"المستخدم استُرد كاملاً. تحقّق من لوحة المزوّد: قد يكون "
                        f"الطلب أُنشئ فعلاً لدى المزوّد."
                    )
                except Exception as notify_e:
                    logger.error(
                        f"SmmService: فشل إرسال تنبيه الفشل الغامض: {notify_e}")

            return PurchaseResult(
                status=PurchaseStatus.PROVIDER_ERROR,
                error_i18n_key="smm_purchase_error",
                ambiguous_failure=ambiguous,
                extra={"order_id": order_id},
            )

    # ── دوال الاسترداد (كلها بترتيب قفل موحّد User → SmmOrder) ─────────────

    async def _refund_and_cancel(
        self,
        user_id:     int,
        order_id:    Optional[int],
        price_cents: int,
        reason:      str,
    ) -> None:
        """استرداد الرصيد وإلغاء الطلب عند الفشل — لا تُطلق استثناء أبداً.

        عند فشل الاسترداد نفسه (refund_ok=False): تسجيل CRITICAL +
        _notify_admins_critical_failure للتسوية اليدوية (نمط SMS حرفياً)."""
        try:
            from database.manager import db_manager
            from database.models import SmmOrder
            from sqlalchemy import select
            from services.wallet_service import wallet_service

            async with db_manager.get_session() as session:
                # ترتيب القفل الموحَّد: User أولاً (wallet_service داخل نفس
                # الجلسة المقفولة عبر session=)
                refund_ok, _ = await wallet_service.update_balance(
                    target_uid=user_id,
                    delta_cents=+price_cents,
                    log_type="REFUND",
                    reason=reason,
                    session=session,
                )
                if not refund_ok:
                    logger.error(
                        f"SmmService._refund_and_cancel: فشل الاسترداد للمستخدم {user_id}!")

                if order_id:
                    result = await session.execute(
                        select(SmmOrder).where(SmmOrder.id == order_id)
                        .with_for_update()
                    )
                    order = result.scalar_one_or_none()
                    if order:
                        order.status = "FAILED"
                        # ربط الحقل بنتيجة الاسترداد الفعلية لا بالنية
                        if refund_ok:
                            order.is_refunded = True
                            order.refunded_cents = (order.refunded_cents or 0) + price_cents

                await session.commit()
                logger.info(
                    f"SmmService._refund_and_cancel: استرداد {price_cents}ف "
                    f"للمستخدم {user_id} ✅")

                if not refund_ok:
                    try:
                        from services.notification_admin_alerts import (
                            _notify_admins_critical_failure,
                        )
                        await _notify_admins_critical_failure(
                            f"⚠️ فشل استرداد SMM: المستخدم {user_id}، الطلب "
                            f"#{order_id}، المبلغ {price_cents}ف. السبب المُسجَّل: "
                            f"{reason}. تحقق يدوياً عاجلاً — رصيد المستخدم لم يُسترجَع."
                        )
                    except Exception as notify_e:
                        logger.error(
                            f"SmmService._refund_and_cancel: فشل إرسال تنبيه "
                            f"الأدمن: {notify_e}")

        except Exception as exc:
            logger.critical(
                f"SmmService._refund_and_cancel: فشل الاسترداد الطارئ! "
                f"user={user_id}: {exc}",
                exc_info=True,
            )
            try:
                from services.notification_admin_alerts import (
                    _notify_admins_critical_failure,
                )
                await _notify_admins_critical_failure(
                    f"🚨 فشل استرداد SMM طارئ! user={user_id} order={order_id} "
                    f"amount={price_cents}ف. استثناء: {exc}. تحقق فوراً من رصيد "
                    f"المستخدم وحالة الطلب."
                )
            except Exception as notify_e:
                logger.error(
                    f"SmmService._refund_and_cancel: فشل إرسال تنبيه الأدمن "
                    f"الطارئ: {notify_e}"
                )

    async def apply_partial(self, order_id: int, remains: int,
                            provider_charge_cents: Optional[int] = None,
                            start_count: Optional[int] = None) -> int:
        """حسم الطلب PARTIAL باسترداد نسبي (§3.3-ج) — داخل معاملة مقفولة مع
        إعادة فحص الحالة (منع سباق تحديث+زر). يُعيد قيمة الاسترداد
        للمُشعِر (0 عند التخطي)."""
        refund_cents = 0
        try:
            from database.manager import db_manager
            from database.models import User, SmmOrder
            from services.wallet_service import wallet_service
            from sqlalchemy import select

            async with db_manager.get_session() as session:
                # نقرأ الطلب أولاً لمعرفة المستخدم (بلا قفل) ثم نقفل بترتيب
                # موحَّد User → SmmOrder (نفس نمط apply_cancelled)
                order_res = await session.execute(
                    select(SmmOrder).where(SmmOrder.id == order_id)
                )
                order = order_res.scalar_one_or_none()
                if not order:
                    return 0
                target_user_id = order.user_id
                user_res = await session.execute(
                    select(User).where(User.telegram_id == target_user_id)
                    .with_for_update()
                )
                user_obj = user_res.scalar_one_or_none()
                if not user_obj:
                    logger.warning(f"SmmService.apply_partial: المستخدم {target_user_id} غير موجود")
                    return 0
                # إعادة قفل الطلب بترتيب موحَّد User → SmmOrder
                order_res = await session.execute(
                    select(SmmOrder).where(SmmOrder.id == order_id).with_for_update()
                )
                order = order_res.scalar_one_or_none()
                # إعادة فحص الحالة داخل المعاملة — الحالات الحية فقط (منع
                # استرداد مزدوج تحديث+مراقب)
                if not order or order.status not in ("PENDING", "IN_PROGRESS"):
                    await session.rollback()
                    return 0

                refund_cents = compute_partial_refund_cents(
                    order.price_cents, remains, order.quantity)
                delivered = order.quantity - (remains or 0)
                if refund_cents > 0:
                    # تحديث الرصيد دائماً عبر wallet_service.update_balance بجلسة
                    # الطلب المقفولة نفسها (سلوك §3.10-أ-6) — ترتيب القفل محفوظ:
                    # User مُقفل أعلاه قبل الطلب، وإعادة قفله داخل update_balance
                    # في نفس المعاملة no-op آمنة.
                    refund_ok, _ = await wallet_service.update_balance(
                        target_uid=target_user_id,
                        delta_cents=+refund_cents,
                        log_type="REFUND",
                        reason=(f"استرداد جزئي: طلب #{order_id} — "
                                f"سُلّم {delivered} من {order.quantity}"),
                        session=session,
                    )
                    if not refund_ok:
                        await session.rollback()
                        logger.error(
                            f"SmmService.apply_partial: فشل الاسترداد النسبي "
                            f"للمستخدم {target_user_id} (طلب #{order_id})!")
                        return 0
                order.status = "PARTIAL"
                order.remains = remains
                if provider_charge_cents is not None:
                    order.provider_charge_cents = provider_charge_cents
                if start_count is not None:
                    order.start_count = start_count
                order.refunded_cents = (order.refunded_cents or 0) + refund_cents
                order.completed_at = datetime.now(timezone.utc)
                await session.commit()
                logger.info(
                    "SmmService.apply_partial: ✅ PARTIAL #{order_id} — "
                    f"استرداد {refund_cents}ف (سُلّم {delivered}/{order.quantity})")
                return refund_cents
        except Exception as exc:
            logger.error(f"SmmService.apply_partial: خطأ #{order_id}: {exc}",
                         exc_info=True)
            return 0

    async def apply_cancelled(self, order_id: int, source: str = "مزوّد") -> int:
        """حسم الطلب CANCELLED باسترداد كامل — داخل معاملة مقفولة بترتيب
        User → SmmOrder مع إعادة فحص الحالة. يُعيد قيمة الاسترداد (0 عند
        التخطي)."""
        try:
            from database.manager import db_manager
            from database.models import User, SmmOrder
            from services.wallet_service import wallet_service
            from sqlalchemy import select

            async with db_manager.get_session() as session:
                # نقرأ الطلب أولاً لمعرفة المستخدم (بلا قفل) ثم نقفل
                # بترتيب موحَّد User → SmmOrder
                order_res = await session.execute(
                    select(SmmOrder).where(SmmOrder.id == order_id)
                )
                order = order_res.scalar_one_or_none()
                if not order:
                    return 0
                target_user_id = order.user_id
                price_cents = order.price_cents
                user_res = await session.execute(
                    select(User).where(User.telegram_id == target_user_id)
                    .with_for_update()
                )
                user_obj = user_res.scalar_one_or_none()
                if not user_obj:
                    logger.warning(
                        f"SmmService.apply_cancelled: المستخدم {target_user_id} غير موجود")
                    return 0
                order_res = await session.execute(
                    select(SmmOrder).where(SmmOrder.id == order_id).with_for_update()
                )
                order = order_res.scalar_one_or_none()
                # إعادة فحص الحالة — الحالات الحية فقط (idempotent)
                if not order or order.status not in ("PENDING", "IN_PROGRESS") or order.is_refunded:
                    await session.rollback()
                    return 0

                # تحديث الرصيد دائماً عبر wallet_service.update_balance بجلسة
                # الطلب المقفولة نفسها (سلوك §3.10-أ-6) — ترتيب القفل محفوظ:
                # User مُقفل أعلاه قبل الطلب، وإعادة قفله داخل update_balance
                # في نفس المعاملة no-op آمنة. السبب يذكر المصدر
                # (مزوّد/مستخدم/تلقائي/أدمن — §3.3-ج).
                refund_ok, _ = await wallet_service.update_balance(
                    target_uid=target_user_id,
                    delta_cents=+price_cents,
                    log_type="REFUND",
                    reason=f"إلغاء طلب SMM #{order_id} ({source})",
                    session=session,
                )
                if not refund_ok:
                    await session.rollback()
                    logger.error(
                        f"SmmService.apply_cancelled: فشل الاسترداد الكامل "
                        f"للمستخدم {target_user_id} (طلب #{order_id})!")
                    return 0
                order.status = "CANCELLED"
                order.is_refunded = True
                order.refunded_cents = (order.refunded_cents or 0) + price_cents
                order.completed_at = datetime.now(timezone.utc)
                await session.commit()
                logger.info(
                    f"SmmService.apply_cancelled: ✅ CANCELLED #{order_id} — "
                    f"استرداد {price_cents}ف ({source})")
                return price_cents
        except Exception as exc:
            logger.error(f"SmmService.apply_cancelled: خطأ #{order_id}: {exc}",
                         exc_info=True)
            return 0

    async def mark_completed(self, order_id: int, provider_charge_cents: Optional[int],
                              start_count: Optional[int] = None,
                              remains: int = 0) -> bool:
        """حسم الطلب COMPLETED — داخل معاملة مقفولة مع إعادة فحص الحالة
        (idempotent: خارج الحالات الحية → تخطٍّ صامت موثّق)."""
        try:
            from database.manager import db_manager
            from database.models import SmmOrder
            from sqlalchemy import select

            async with db_manager.get_session() as session:
                order_res = await session.execute(
                    select(SmmOrder).where(SmmOrder.id == order_id).with_for_update()
                )
                order = order_res.scalar_one_or_none()
                if not order or order.status not in ("PENDING", "IN_PROGRESS"):
                    # حُلَّت الحالة بمعاملة متزامنة (cancel/refund/complete) —
                    # تخطٍّ صامت موثّق (نمط SMS حرفياً)
                    await session.rollback()
                    return False
                order.status = "COMPLETED"
                order.completed_at = datetime.now(timezone.utc)
                if provider_charge_cents is not None:
                    order.provider_charge_cents = provider_charge_cents
                if start_count is not None:
                    order.start_count = start_count
                order.remains = remains
                await session.commit()
                return True
        except Exception as exc:
            logger.error(f"SmmService.mark_completed: خطأ #{order_id}: {exc}",
                         exc_info=True)
            return False

    # ── محرك الحالة الموحَّد (زر التحديث والمراقب — مصدر واحد للحقيقة) ────

    async def apply_provider_status(self, order_id: int, status_result: dict) -> str:
        """تمرير حالة المزوّد المُطبَّعة عبر محرك الحالة الموحَّد: دالة واحدة
        تُترجم الحالة وتستدعي mark_completed/apply_partial/apply_cancelled
        داخل معاملة مقفولة مع إعادة فحص — منع double-spend تحديث+مراقب
        (خطة §3.4-11 و§3.6-1).

        المُرجَع: الحالة النهائية للطلب بعد المعالجة:
        "COMPLETED" / "PARTIAL" / "CANCELLED" (بقيمة الاسترداد في
        refunded_cents) أو "IGNORED" (حالة حية/مجهولة — لا انتقال) أو
        "ERROR" (فشل داخلي)."""
        try:
            status = str(status_result.get("status", ""))
            if status.startswith("UNKNOWN:"):
                return "IGNORED"
            if status == "COMPLETED":
                ok = await self.mark_completed(
                    order_id,
                    provider_charge_cents=_to_cents(status_result.get("charge")),
                    start_count=status_result.get("start_count"),
                    remains=int(status_result.get("remains") or 0),
                )
                return "COMPLETED" if ok else "IGNORED"
            if status == "PARTIAL":
                remains = int(status_result.get("remains") or 0)
                if remains <= 0:
                    # Partial بلا remains → نعامله كامل (حماية من صفر استرداد)
                    ok = await self.mark_completed(
                        order_id,
                        provider_charge_cents=_to_cents(status_result.get("charge")),
                        start_count=status_result.get("start_count"),
                        remains=0,
                    )
                    return "COMPLETED" if ok else "IGNORED"
                refund = await self.apply_partial(
                    order_id, remains,
                    provider_charge_cents=_to_cents(status_result.get("charge")),
                    start_count=status_result.get("start_count"),
                )
                return "PARTIAL" if refund > 0 else "IGNORED"
            if status == "CANCELLED":
                refund = await self.apply_cancelled(order_id, source="مزوّد (مراقب)")
                return "CANCELLED" if refund > 0 else "IGNORED"
            # IN_PROGRESS أو قيمة حية أخرى — لا انتقال
            return "IGNORED"
        except Exception as exc:
            logger.error(
                f"SmmService.apply_provider_status: خطأ #{order_id}: {exc}",
                exc_info=True)
            return "ERROR"

    # ── دوال الجلب والعرض ────────────────────────────────────────────────────

    async def get_user_orders(self, user_id: int, limit: int = 10) -> List[SmmOrderSummary]:
        """جلب آخر N طلبات SMM للمستخدم — التحويل إلى dataclass داخل الجلسة
        (منع DetachedInstanceError — نمط SMS)."""
        from database.manager import db_manager
        from database.models import SmmOrder as SmmOrderModel
        from sqlalchemy import select, desc

        async with db_manager.get_session() as session:
            result = await session.execute(
                select(SmmOrderModel)
                .where(SmmOrderModel.user_id == user_id)
                .order_by(desc(SmmOrderModel.created_at))
                .limit(limit)
            )
            orders = result.scalars().all()
            # ⚠️ التحويل يجب أن يحدث قبل إغلاق الجلسة (داخل async with)
            return [_summary(o) for o in orders]

    async def get_user_order(self, order_id: int, user_id: int) -> Optional[SmmOrderSummary]:
        """جلب طلب محدد مع التحقق الإلزامي من الملكية — يعيد None إذا لم
        يوجد أو لم يكن للمستخدم (حماية privacy)."""
        from database.manager import db_manager
        from database.models import SmmOrder as SmmOrderModel
        from sqlalchemy import select

        async with db_manager.get_session() as session:
            result = await session.execute(
                select(SmmOrderModel).where(
                    SmmOrderModel.id == order_id,
                    SmmOrderModel.user_id == user_id,
                )
            )
            o = result.scalar_one_or_none()
            if not o:
                return None
            # التحويل داخل الجلسة — يمنع DetachedInstanceError
            return _summary(o)

    async def notify_admins_low_balance(
        self,
        bot,
        current_balance: float,
        required: float,
        provider_id: str = "smmpro",
    ) -> None:
        """تنبيه كل الأدمن برصيد مزوّد SMM منخفض — لغة كل أدمن من DB وفشل
        واحد لا يوقف الباقين (نمط SMS حرفياً)."""
        from config.settings import ADMIN_IDS
        from utils.translations import get_text

        async def _get_admin_lang(admin_id: int) -> str:
            try:
                from database.manager import db_manager
                from database.models import User
                from sqlalchemy import select
                async with db_manager.get_session() as session:
                    result = await session.execute(
                        select(User.language).where(User.telegram_id == admin_id)
                    )
                    from config.settings import DEFAULT_LANGUAGE
                    return result.scalar() or DEFAULT_LANGUAGE
            except Exception:
                return "ar"

        for admin_id in ADMIN_IDS:
            try:
                lang = await _get_admin_lang(admin_id)
                text = (
                    f"{get_text('smm_low_balance_admin_title', lang)}\n"
                    f"━━━━━━━━━━━━━━━━━━━━━\n"
                    f"{get_text('smm_low_balance_current', lang, balance=current_balance)}\n"
                    f"{get_text('smm_low_balance_required', lang, required=required)}\n\n"
                    f"{get_text('smm_low_balance_action', lang)}"
                )
                await bot.send_message(admin_id, text, parse_mode="HTML")
            except Exception as e:
                logger.warning(
                    f"SmmService.notify_admins_low_balance: "
                    f"فشل إرسال تنبيه للمشرف {admin_id}: {e}"
                )


# ── مساعدات داخلية ───────────────────────────────────────────────────────────

def _summary(o) -> SmmOrderSummary:
    """تحويل ORM → SmmOrderSummary داخل الجلسة (منع DetachedInstanceError).
    الحالة تُطبَّع إلى نص خام (str-enum repr يكسر العرض/f-string في py3.11+)."""
    raw_status = o.status
    status_text = raw_status.value if hasattr(raw_status, "value") else str(raw_status)
    return SmmOrderSummary(
        id=o.id,
        provider_id=getattr(o, "provider_id", None),
        service_name=o.service_name,
        service_category=o.service_category,
        link=o.link,
        quantity=o.quantity,
        price_cents=o.price_cents,
        cost_cents=o.cost_cents,
        refunded_cents=o.refunded_cents or 0,
        status=status_text,
        start_count=getattr(o, "start_count", None),
        remains=getattr(o, "remains", None),
        provider_order_id=getattr(o, "provider_order_id", None),
        refill_count=o.refill_count or 0,
        last_refill_at=getattr(o, "last_refill_at", None),
        # [NAV-CAT v3.0 / المرحلة 1 — P-56] قدرتا الخدمة المجمّدتان وقت الشراء
        service_refill=bool(getattr(o, "service_refill", False)),
        service_cancel=bool(getattr(o, "service_cancel", False)),
        created_at=o.created_at,
        completed_at=getattr(o, "completed_at", None),
    )


def _to_cents(value) -> Optional[int]:
    """دولار Decimal → سنتات int (None عند الفشل).

    [HOTFIX-3] InvalidOperation كانت مستخدمة بلا استيراد — خطأ كامن يُطلق
    NameError داخل بند except نفسه عند فشل التحويل (وجدته بوابة ruff F821
    في الفحص الشامل بعد الإطلاق)."""
    if value is None:
        return None
    try:
        return int((Decimal(str(value)) * Decimal("100"))
                   .quantize(Decimal("1"), rounding=ROUND_CEILING))
    except (ValueError, TypeError, InvalidOperation):
        return None


# Singleton
smm_service = SmmService()
