"""
modules/sms/services/sms_service.py
المنطق المالي الكامل لشراء الأرقام المؤقتة.
منقول من sms_user.py::sms_confirm_purchase (المرحلة 4) — [PHASE_12] منقول
حرفياً من bot_phase25_clean (خطة النقل §3.2.6) مع تعديل واحد فقط (§4.2):
استيراد التنبيه الحرج من services.notification_admin_alerts بدل
modules.proxy.services.lifecycle.proxy_service (غير موجود في الوجهة).

المسؤوليات:
  1. فحص رصيد مزود SMS
  2. فحص رصيد المستخدم (with_for_update — Race Condition Guard)
  3. خصم الرصيد
  4. إنشاء SmsOrder بحالة PENDING
  5. طلب الرقم من المزود عبر Provider Registry
  6. استرداد فوري وآمن عند أي فشل

SmsOrderSummary, PurchaseStatus, PurchaseResult انتُقلت لـ sms_types.py
للحفاظ على قاعدة الـ 500 سطر. إعادة تصدير للحفاظ على توافق كل callers.
"""
from __future__ import annotations

import logging
from decimal import Decimal
from typing import Optional, List

# إعادة تصدير الأنواع المنقولة لـ sms_types.py
from modules.sms.services.sms_types import (
    SmsOrderSummary,
    PurchaseStatus,
    PurchaseResult,
)

logger = logging.getLogger(__name__)


# ── الخدمة المركزية ───────────────────────────────────────────────────────────

class SmsService:
    """
    الخدمة المركزية لشراء الأرقام المؤقتة.
    لا تتواصل مع Telegram مباشرة — تُعيد PurchaseResult فقط.
    """

    async def execute_purchase(
        self,
        user_id:      int,
        service_id:   str,
        service_name: str,
        country_id:   str,
        country_name: str,
        price_cents:  int,
        cost_cents:   int,
        provider_id:  Optional[str] = None,   # None = backward compatible
    ) -> PurchaseResult:
        """
        تُنفِّذ دورة شراء كاملة بشكل ذري وآمن.
        تضمن الاسترداد الفوري عند أي فشل بعد الخصم.

        provider_id=None    → المزود الافتراضي (سلوك قديم محفوظ)
        provider_id="smshub"→ المزود المحدد من المستخدم
        يرفض بـ PROVIDER_ERROR إذا provider_id محدداً وغير موجود —
        لا شراء صامت من مزود خاطئ.
        """

        # ── الخطوة 1: تحديد المزود ───────────────────────────────────────────
        try:
            if provider_id:
                from modules.sms.services.provider_registry import get_provider
                provider = get_provider(provider_id)
                if not provider:
                    logger.error(
                        f"SmsService: المزود '{provider_id}' غير موجود في registry. "
                        f"الشراء مرفوض — لا fallback صامت."
                    )
                    return PurchaseResult(
                        status=PurchaseStatus.PROVIDER_ERROR,
                        error_i18n_key="err_provider_unavailable",
                    )
            else:
                from modules.sms.services.provider_registry import get_default_provider
                provider = get_default_provider()

            provider_balance = await provider.get_balance()
            required_balance = Decimal(cost_cents) / 100

            if provider_balance < required_balance:
                logger.warning(
                    f"SmsService: رصيد مزود SMS منخفض — "
                    f"متاح={provider_balance:.2f}$ مطلوب={required_balance:.2f}$"
                )
                return PurchaseResult(
                    status=PurchaseStatus.INSUFFICIENT_PROVIDER_BALANCE,
                    error_i18n_key="sms_service_unavailable",
                    extra={"provider_balance": provider_balance, "required": required_balance},
                )
        except Exception as exc:
            logger.error(f"SmsService: فشل فحص رصيد مزود SMS: {exc}")
            return PurchaseResult(
                status=PurchaseStatus.PROVIDER_ERROR,
                error_i18n_key="sms_api_error",
            )

        # ── الخطوة 2: فحص رصيد المستخدم + خصمه + إنشاء الطلب ──────────────
        order_id: Optional[int] = None

        try:
            from database.manager import db_manager
            from database.models import User, SmsOrder
            from sqlalchemy import select
            from services.wallet_service import wallet_service

            async with db_manager.get_session() as session:
                # SECURITY: with_for_update يمنع Race Condition عند الضغط المتزامن
                result = await session.execute(
                    select(User)
                    .where(User.telegram_id == user_id)
                    .with_for_update()
                )
                user_obj = result.scalar_one_or_none()

                if not user_obj:
                    logger.error(f"SmsService: مستخدم {user_id} غير موجود في DB")
                    return PurchaseResult(
                        status=PurchaseStatus.DB_ERROR,
                        error_i18n_key="err_account_not_found",
                    )

                if user_obj.balance < price_cents:
                    return PurchaseResult(
                        status=PurchaseStatus.INSUFFICIENT_USER_BALANCE,
                        error_i18n_key="sms_no_balance",
                        extra={"price": price_cents, "balance": user_obj.balance},
                    )

                # TOCTOU fix — فحص الطلبات النشطة داخل نفس الجلسة المقفولة.
                # الكود القديم يفحص active_count في جلسة منفصلة قبل execute_purchase، فمستخدمان
                # متزامنان يرى كلاهما active_count=0 ثم يُكملان الخصم. الآن مع قفل صف User
                # + إعادة الفحص هنا، المستخدم الثاني ينتظر حتى يُ commit الأول، ثم يرى طلبه النشط.
                from sqlalchemy import func as sa_func
                active_count_res = await session.execute(
                    select(sa_func.count(SmsOrder.id)).where(
                        SmsOrder.user_id == user_id,
                        SmsOrder.status == 'WAITING_SMS'
                    )
                )
                active_count = active_count_res.scalar() or 0
                if active_count >= 1:
                    return PurchaseResult(
                        status=PurchaseStatus.DB_ERROR,
                        error_i18n_key="sms_active_order_exists",
                    )

                # خصم الرصيد داخل نفس الـ session المقفولة
                deduct_ok, _ = await wallet_service.update_balance(
                    target_uid=user_id,
                    delta_cents=-price_cents,
                    log_type="PURCHASE",
                    reason=f"شراء رقم: {service_name} ({country_name})",
                    session=session,
                )
                if not deduct_ok:
                    logger.error(f"SmsService: فشل خصم الرصيد للمستخدم {user_id}")
                    return PurchaseResult(
                        status=PurchaseStatus.DB_ERROR,
                        error_i18n_key="sms_balance_deduction_failed",
                    )

                # إنشاء الطلب بحالة PENDING
                new_order = SmsOrder(
                    user_id=user_id,
                    service_id=service_id,
                    service_name=service_name,
                    country_id=country_id,
                    country_name=country_name,
                    price_cents=price_cents,
                    cost_cents=cost_cents,
                    status="PENDING",
                    provider_id=provider.provider_id,      # حقل المزود
                )
                session.add(new_order)
                await session.flush()   # نحصل على الـ id قبل commit
                order_id = new_order.id
                await session.commit()

        except Exception as exc:
            logger.error(f"SmsService: خطأ في DB (خطوة الخصم/الطلب): {exc}", exc_info=True)
            return PurchaseResult(
                status=PurchaseStatus.DB_ERROR,
                error_i18n_key="sms_purchase_error",
            )

        # ── الخطوة 3: طلب الرقم من المزود (خارج الـ session) ────────────────
        try:
            number_result = await provider.get_number(service_id, country_id)

            # تحديث الطلب بالرقم والمعرف الخارجي
            from database.manager import db_manager
            from database.models import SmsOrder
            from sqlalchemy import select

            async with db_manager.get_session() as session:
                result = await session.execute(
                    select(SmsOrder).where(SmsOrder.id == order_id).with_for_update()
                )
                order = result.scalar_one()
                # تشفير phone_number قبل التخزين في DB.
                # رقم الهاتف PII حساس — تخزينه بنص صريح يُعرِّضه للتسريب عند
                # اختراق قاعدة البيانات. sms_code و full_sms يُشفَّران عند كتابتهما
                # لاحقاً في sms_user.py (عند وصول الكود).
                from utils.security import encrypt_value
                order.phone_number       = encrypt_value(number_result.phone_number) if number_result.phone_number else None
                order.smspool_order_id   = number_result.external_order_id   # حقل legacy
                order.provider_order_id  = number_result.external_order_id   # حقل جديد 
                order.status             = "WAITING_SMS"
                order.expires_at         = number_result.expires_at           # [BUG-01 FIX]
                await session.commit()

            # إخفاء رقم الهاتف في السجلات — PII لا يجب أن يُسجَّل بمستوى INFO.
            # نُظهر أول 4 وأخر 3 أرقام فقط للتمييز بين الطلبات في الـ logs.
            _phone = number_result.phone_number or ""
            _phone_masked = (_phone[:4] + "****" + _phone[-3:]) if len(_phone) >= 7 else "N/A"
            logger.info(
                f"SmsService: ✅ رقم جُلب بنجاح "
                f"order={order_id} phone={_phone_masked} provider={provider.provider_id}"
            )

            return PurchaseResult(
                status=PurchaseStatus.SUCCESS,
                order_id=order_id,
                phone_number=number_result.phone_number,
                smspool_order_id=number_result.external_order_id,
                # تعبئة provider_order_id الموحَّد
                provider_order_id=number_result.external_order_id,
                expires_in=number_result.raw_response.get("expires_in", 1200),
            )

        except Exception as exc:
            logger.error(f"SmsService: فشل جلب الرقم من المزود: {exc}", exc_info=True)

            # ── استرداد فوري ───────────────────────────────────────────────
            await self._refund_and_cancel(
                user_id=user_id,
                order_id=order_id,
                price_cents=price_cents,
                reason=f"استرداد تلقائي: فشل جلب رقم {service_name}",
            )

            return PurchaseResult(
                status=PurchaseStatus.PROVIDER_ERROR,
                error_i18n_key="sms_purchase_error",
            )

    # ── دوال مساعدة ───────────────────────────────────────────────────────────

    async def _refund_and_cancel(
        self,
        user_id:     int,
        order_id:    Optional[int],
        price_cents: int,
        reason:      str,
    ) -> None:
        """استرداد الرصيد وإلغاء الطلب عند الفشل — لا تُطلق استثناء.

        عند فشل الاسترداد نفسه (refund_ok=False)، نُطلق
        تنبيهاً حرجاً للأدمن للتسوية اليدوية. الكود القديم كان يُسكّت الفشل
        ويسجّل ERROR فقط — مما يُترك المستخدم بدون رصيد ولا أحد يعرف. الآن
        نُعيد استخدام آلية التنبيه الحرجة (نفس نمط proxy_service) مع الحفاظ
        على عدم إطلاق استثناء للمُستدعي."""
        try:
            from database.manager import db_manager
            from database.models import SmsOrder
            from sqlalchemy import select
            from services.wallet_service import wallet_service

            async with db_manager.get_session() as session:
                refund_ok, _ = await wallet_service.update_balance(
                    target_uid=user_id,
                    delta_cents=+price_cents,
                    log_type="REFUND",
                    reason=reason,
                    session=session,
                )
                if not refund_ok:
                    logger.error(
                        f"SmsService._refund_and_cancel: فشل الاسترداد للمستخدم {user_id}!"
                    )

                if order_id:
                    result = await session.execute(
                        select(SmsOrder).where(SmsOrder.id == order_id)
                    )
                    order = result.scalar_one_or_none()
                    if order:
                        order.status      = "FAILED"
                        order.is_refunded = refund_ok  # [BUG-04 FIX] ربط الحقل بنتيجة الاسترداد الفعلية

                await session.commit()
                logger.info(f"SmsService._refund_and_cancel: استرداد {price_cents}ف للمستخدم {user_id} ✅")

                # تنبيه الأدمن عند فشل الاسترداد للتسوية اليدوية.
                # نُعيد استخدام آلية _notify_admins_critical_failure الموحَّدة
                # (services/notification_admin_alerts.py — عرف الوجهة §4.2)
                # لتفادي تكرار منطق التنبيه. الاستيراد داخل الدالة
                # لتفادي circular import.
                if not refund_ok:
                    try:
                        from services.notification_admin_alerts import _notify_admins_critical_failure
                        await _notify_admins_critical_failure(
                            f"⚠️ فشل استرداد SMS: المستخدم {user_id}، الطلب #{order_id}، "
                            f"المبلغ {price_cents}ف. السبب المُسجَّل: {reason}. "
                            f"تحقق يدوياً عاجلاً — رصيد المستخدم لم يُسترجَع."
                        )
                    except Exception as notify_e:
                        logger.error(
                            f"SmsService._refund_and_cancel: فشل إرسال تنبيه الأدمن: {notify_e}"
                        )

        except Exception as exc:
            logger.critical(
                f"SmsService._refund_and_cancel: فشل الاسترداد الطارئ! user={user_id}: {exc}",
                exc_info=True,
            )
            # حتى لو فشل الاسترداد نفسه، أرسل تنبيهاً للأدمن
            try:
                from services.notification_admin_alerts import _notify_admins_critical_failure
                await _notify_admins_critical_failure(
                    f"🚨 فشل استرداد SMS طارئ! user={user_id} order={order_id} "
                    f"amount={price_cents}ف. استثناء: {exc}. تحقق فوراً من رصيد المستخدم وحالة الطلب."
                )
            except Exception as notify_e:
                logger.error(
                    f"SmsService._refund_and_cancel: فشل إرسال تنبيه الأدمن الطارئ: {notify_e}"
                )


    # ── دوال جلب الطلبات (تُعيد SmsOrderSummary — لا DetachedInstanceError) ──

    async def get_user_orders(self, user_id: int, limit: int = 50) -> List[SmsOrderSummary]:
        """
        جلب آخر N طلبات SMS للمستخدم.

        [NAV-CAT v3.0 / المرحلة 3 — 3.4/P-19/P-53] السقف الافتراضي رُفع
        من 10 إلى 50 — السجل المرقّم (8/صفحة) يصل حتى الطلب الخمسين
        بشارة صادقة، بدل أول 10 فقط.

        تُعيد SmsOrderSummary آمنة خارج الجلسة — لا ORM objects.

        فك تشفير phone_number و sms_code و full_sms عند
        القراءة. الـ handlers تستلم SmsOrderSummary بقيم مفكوك التشفير — لا حاجة
        لاستدعاء decrypt_value في الـ handler. سنُسلِّم full_sms المُفكوك عبر
        حقل sms_code إذا احتاجه الـ handler (نضيف full_sms للـ dataclass لاحقاً
        عند الحاجة). حالياً الـ handler يستخدم sms_code فقط.
        """
        from database.manager import db_manager
        from database.models import SmsOrder as SmsOrderModel
        from sqlalchemy import select, desc
        from utils.security import decrypt_value_or_default

        async with db_manager.get_session() as session:
            result = await session.execute(
                select(SmsOrderModel)
                .where(SmsOrderModel.user_id == user_id)
                .order_by(desc(SmsOrderModel.created_at))
                .limit(limit)
            )
            orders = result.scalars().all()
            # ⚠️ التحويل يجب أن يحدث قبل إغلاق الجلسة (داخل async with)
            return [
                SmsOrderSummary(
                    id=o.id,
                    service_name=o.service_name,
                    phone_number=decrypt_value_or_default(o.phone_number, default=None),
                    sms_code=decrypt_value_or_default(o.sms_code, default=None),
                    status=o.status,
                    price_cents=o.price_cents,
                    created_at=o.created_at,
                    expires_at=getattr(o, "expires_at", None),
                    smspool_order_id=o.smspool_order_id,
                    is_refunded=getattr(o, "is_refunded", False),
                    # تعبئة provider_order_id و provider_id
                    provider_order_id=getattr(o, "provider_order_id", None) or o.smspool_order_id,
                    provider_id=getattr(o, "provider_id", None),
                )
                for o in orders
            ]

    async def get_user_order(self, order_id: int, user_id: int) -> Optional[SmsOrderSummary]:
        """
        جلب طلب محدد مع التحقق من الملكية.
        يعيد None إذا لم يوجد أو لم يكن للمستخدم (حماية privacy).

        فك تشفير phone_number و sms_code عند القراءة.
        """
        from database.manager import db_manager
        from database.models import SmsOrder as SmsOrderModel
        from sqlalchemy import select
        from utils.security import decrypt_value_or_default

        async with db_manager.get_session() as session:
            result = await session.execute(
                select(SmsOrderModel).where(
                    SmsOrderModel.id == order_id,
                    SmsOrderModel.user_id == user_id
                )
            )
            o = result.scalar_one_or_none()
            if not o:
                return None
            # التحويل داخل الجلسة — يمنع DetachedInstanceError
            return SmsOrderSummary(
                id=o.id,
                service_name=o.service_name,
                phone_number=decrypt_value_or_default(o.phone_number, default=None),
                sms_code=decrypt_value_or_default(o.sms_code, default=None),
                status=o.status,
                price_cents=o.price_cents,
                created_at=o.created_at,
                expires_at=getattr(o, "expires_at", None),
                smspool_order_id=o.smspool_order_id,
                is_refunded=getattr(o, "is_refunded", False),
                # تعبئة provider_order_id و provider_id
                provider_order_id=getattr(o, "provider_order_id", None) or o.smspool_order_id,
                provider_id=getattr(o, "provider_id", None),
            )

    async def notify_admins_low_balance(
        self,
        bot,
        current_balance: float,
        required: float,
        provider_id: str = "smspool"
    ) -> None:
        """
        نُقلت من _notify_admins_low_balance في sms_user.py.
        تقرأ ADMIN_IDS من config — لا تستعلم DB.
        فشل إرسال تنبيه لمشرف واحد لا يوقف الباقين.
        """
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
                    f"{get_text('sms_low_balance_admin_title', lang)}\n"
                    f"━━━━━━━━━━━━━━━━━━━━━\n"
                    f"{get_text('sms_low_balance_current', lang, balance=current_balance)}\n"
                    f"{get_text('sms_low_balance_required', lang, required=required)}\n\n"
                    f"{get_text('sms_low_balance_action', lang)}"
                )
                await bot.send_message(admin_id, text, parse_mode="HTML")
            except Exception as e:
                logger.warning(
                    f"SmsService.notify_admins_low_balance: "
                    f"فشل إرسال تنبيه للمشرف {admin_id}: {e}"
                )


# Singleton
sms_service = SmsService()
