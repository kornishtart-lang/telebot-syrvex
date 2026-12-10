"""
services/referral/commission.py — [Phase 19] Commission calculation, distribution, and clawback.

Contains the ``ReferralServiceCommission`` mixin with the commission-related
methods:
- ``distribute_commission_on_purchase``
- ``distribute_signup_bonus``
- ``distribute_commission_on_deposit``
- ``clawback_commission_on_order``

These methods use ``self._notify_referrer_deposit_commission`` (defined in
``ReferralServiceNotification``) — the cross-mixin call works because the
unified ``ReferralService`` class inherits from both mixins.
"""

import logging
from typing import Optional
from decimal import Decimal, ROUND_HALF_UP
from sqlalchemy.ext.asyncio import AsyncSession

from database.manager import db_manager
from database.models import Referral, ReferralCommission, Order
from services.wallet_service import wallet_service
from services.settings_service import settings_service

logger = logging.getLogger("services.referral_service")


class ReferralServiceCommission:
    """Mixin: commission calculation + distribution + clawback methods.

    Cross-mixin calls (e.g. ``self._notify_referrer_deposit_commission``)
    resolve via the unified ``ReferralService`` class's MRO at runtime —
    ``self`` is always a ``ReferralService`` instance, never a bare mixin.
    """

    async def distribute_commission_on_purchase(self, order: Order, session: Optional[AsyncSession] = None) -> None:
        """توزيع عمولة الإحالة عند إتمام عملية شراء مع ضمان الذرية."""
        if not order.user_id:
            logger.warning(f"الطلب {order.id} ليس له user_id، لا يمكن توزيع عمولة إحالة.")
            return

        # جلب النسبة قبل فتح الـ session لتجنب تداخل async contexts
        try:
            commission_percentage = await settings_service.get_referral_commission_percentage()
        except Exception as e:
            logger.error(f"فشل جلب نسبة العمولة: {e}")
            return

        _session = session
        should_commit = False
        if _session is None:
            _session = db_manager.AsyncSessionLocal()
            should_commit = True

        try:
            # جلب سجل الإحالة مع القفل لمنع التوزيع المتكرر
            from sqlalchemy.future import select
            stmt = select(Referral).where(Referral.referred_id == order.user_id).with_for_update()
            res = await _session.execute(stmt)
            referral = res.scalar_one_or_none()

            if not referral:
                logger.info(f"المستخدم {order.user_id} ليس لديه محيل، لا توجد عمولة إحالة للطلب {order.id}.")
                return

            # التحقق مما إذا كانت العمولة قد وزعت بالفعل لهذا الطلب
            check_stmt = select(ReferralCommission).where(
                ReferralCommission.referral_id == referral.id,
                ReferralCommission.order_id == order.id
            )
            check_res = await _session.execute(check_stmt)
            if check_res.scalar_one_or_none():
                logger.warning(f"العمولة للطلب {order.id} قد وزعت بالفعل.")
                return

            # حساب العمولة — استخدام Decimal لمنع خسارة الدقة
            commission_amount = int(
                (Decimal(str(order.price_usd)) * Decimal(str(commission_percentage)) / Decimal("100"))
                .to_integral_value(rounding=ROUND_HALF_UP)
            )

            if commission_amount <= 0:
                return

            # إضافة العمولة إلى محفظة المحيل
            success, msg = await wallet_service.update_balance(
                target_uid=referral.referrer_id,
                delta_cents=commission_amount,
                log_type="REFERRAL_COMMISSION",
                reason=f"عمولة إحالة من طلب #{order.id} للمستخدم {order.user_id}",
                session=_session
            )

            if success:
                # تسجيل العمولة
                await db_manager.add_referral_commission(
                    referral_id=referral.id,
                    order_id=order.id,
                    amount=commission_amount,
                    commission_type="purchase_percentage",
                    session=_session
                )
                if should_commit:
                    await _session.commit()
                logger.info(f"تم توزيع عمولة {commission_amount} سنت للمحيل {referral.referrer_id} من الطلب {order.id}.")
            else:
                logger.error(f"فشل توزيع عمولة الإحالة للمحيل {referral.referrer_id} من الطلب {order.id}: {msg}")
        except Exception as e:
            if should_commit:
                await _session.rollback()
            logger.error(f"خطأ في توزيع عمولة الإحالة: {e}")
        finally:
            if should_commit:
                await _session.close()

    async def distribute_signup_bonus(
        self,
        referrer_id: int,
        referred_id: int,
        session=None,
        bot=None
    ) -> Optional[int]:
        """ توزيع مكافأة التسجيل بناءً على referral_bonus_recipient.
        ASSERT: signup_bonus يُضاف مرة واحدة فقط لكل إحالة (FOR UPDATE)
        ASSERT: إذا كلا المبلغين = 0 → لا يُنفَّذ أي كود
        يدعم: referrer فقط | referred فقط | كلاهما
        """
        try:
            bonus_for_referrer = await settings_service.get_signup_bonus_cents()
            bonus_for_referred = await settings_service.get_referral_new_user_bonus_cents()
            recipient_type = await settings_service.get_referral_bonus_recipient()

            if bonus_for_referrer <= 0 and bonus_for_referred <= 0:
                return None

            _session = session or db_manager.AsyncSessionLocal()
            should_commit = session is None
            total_distributed = 0
            try:
                from sqlalchemy.future import select as sa_select
                # قفل صف Referral داخل الجلسة بدل جلبه خارجها —
                # الكود القديم يجلب referral خارج الجلسة (line 162) ثم يفتح جلسة لفحص ReferralCommission
                # بـ with_for_update() — لكن FOR UPDATE على نتيجة فارغة لا يقفل شيئاً في PostgreSQL،
                # فمستدعيان متزامنان يرى كلاهما "لا عمولة موجودة" ويوزعان مكافأة مزدوجة.
                # القفل الآن على referral.id نفسه يمنع كلاهما من المتابعة معاً.
                ref_stmt = sa_select(Referral).where(
                    Referral.referred_id == referred_id
                ).with_for_update()
                referral = (await _session.execute(ref_stmt)).scalar_one_or_none()
                if not referral:
                    return None

                # فحص العمولة السابقة — لا حاجة لـ FOR UPDATE هنا لأن صف Referral مُقفل بالفعل
                check_stmt = sa_select(ReferralCommission).where(
                    ReferralCommission.referral_id == referral.id,
                    ReferralCommission.commission_type.in_(
                        ["signup_bonus", "signup_bonus_referrer", "signup_bonus_referred"]
                    )
                )
                existing = (
                    await _session.execute(check_stmt)
                ).scalar_one_or_none()
                if existing:
                    return None

                # ── المحيل ──────────────────────────────────────────────────
                if recipient_type in ("referrer", "both") and bonus_for_referrer > 0:
                    success, _ = await wallet_service.update_balance(
                        target_uid=referrer_id,
                        delta_cents=bonus_for_referrer,
                        log_type="REFERRAL_SIGNUP_BONUS",
                        reason=f"مكافأة إحالة مستخدم #{referred_id}",
                        session=_session
                    )
                    if success:
                        await db_manager.add_referral_commission(
                            referral_id=referral.id,
                            order_id=None,
                            amount=bonus_for_referrer,
                            commission_type="signup_bonus_referrer",
                            session=_session
                        )
                        total_distributed += bonus_for_referrer
                        logger.info(
                            f"[BLUEPRINT] signup_bonus_referrer {bonus_for_referrer} سنت"
                            f" → المحيل {referrer_id}"
                        )
                        if bot:
                            try:
                                await bot.send_message(
                                    referrer_id,
                                    f"🎉 حصلت على مكافأة إحالة!\n"
                                    f"💰 <b>{bonus_for_referrer / 100:.2f}$</b> أُضيفت لرصيدك "
                                    f"لإحالة مستخدم جديد.",
                                    parse_mode="HTML"
                                )
                            except Exception:
                                pass  # non-critical

                # ── المستخدم الجديد ─────────────────────────────────────────
                if recipient_type in ("referred", "both") and bonus_for_referred > 0:
                    success, _ = await wallet_service.update_balance(
                        target_uid=referred_id,
                        delta_cents=bonus_for_referred,
                        log_type="SIGNUP_BONUS",
                        reason=f"مكافأة تسجيل من المحيل #{referrer_id}",
                        session=_session
                    )
                    if success:
                        await db_manager.add_referral_commission(
                            referral_id=referral.id,
                            order_id=None,
                            amount=bonus_for_referred,
                            commission_type="signup_bonus_referred",
                            session=_session
                        )
                        total_distributed += bonus_for_referred
                        logger.info(
                            f"[BLUEPRINT] signup_bonus_referred {bonus_for_referred} سنت"
                            f" → المستخدم الجديد {referred_id}"
                        )
                        if bot:
                            try:
                                await bot.send_message(
                                    referred_id,
                                    f"🎁 مكافأة ترحيب!\n"
                                    f"💰 <b>{bonus_for_referred / 100:.2f}$</b> أُضيفت لرصيدك "
                                    f"كمكافأة تسجيل.",
                                    parse_mode="HTML"
                                )
                            except Exception:
                                pass  # non-critical

                if should_commit and total_distributed > 0:
                    await _session.commit()

                return total_distributed if total_distributed > 0 else None
            finally:
                if should_commit:
                    await _session.close()
        except Exception as e:
            logger.error(f"خطأ في distribute_signup_bonus: {e}", exc_info=True)

    async def distribute_commission_on_deposit(
        self,
        user_id: int,
        deposit_id: int,
        amount_cents: int,
        bot=None
    ) -> None:
        """توزيع عمولة الإحالة عند شحن الرصيد (وليس عند الشراء).
        ASSERT: يُحسب النسبة من مبلغ الشحن
        ASSERT: لا يتم التوزيع مرتين لنفس الإيداع
        ASSERT: إذا لم يكن للمستخدم محيل → لا شيء يحدث
        """
        try:
            async with db_manager.AsyncSessionLocal() as _session:
                from sqlalchemy.future import select as sa_select
                # 1. جلب سجل الإحالة
                stmt = sa_select(Referral).where(Referral.referred_id == user_id).with_for_update()
                referral = (await _session.execute(stmt)).scalar_one_or_none()

                if not referral:
                    logger.info(f"المستخدم {user_id} ليس لديه محيل — لا عمولة شحن.")
                    return

                # 2. منع التوزيع المزدوج لنفس الإيداع — استخدام deposit_id وليس order_id
                dup_stmt = sa_select(ReferralCommission).where(
                    ReferralCommission.referral_id == referral.id,
                    ReferralCommission.commission_type == "deposit_percentage",
                    ReferralCommission.deposit_id == deposit_id
                )
                if (await _session.execute(dup_stmt)).scalar_one_or_none():
                    logger.warning(f"عمولة الشحن #{deposit_id} وُزِّعت مسبقاً.")
                    return

                # 3. حساب العمولة
                commission_percentage = await settings_service.get_referral_commission_percentage()
                commission_amount = int(
                    (Decimal(str(amount_cents)) * Decimal(str(commission_percentage)) / Decimal("100"))
                    .to_integral_value(rounding=ROUND_HALF_UP)
                )
                if commission_amount <= 0:
                    return

                # 4. إضافة الرصيد للمحيل
                success, _ = await wallet_service.update_balance(
                    target_uid=referral.referrer_id,
                    delta_cents=commission_amount,
                    log_type="REFERRAL_DEPOSIT_COMMISSION",
                    reason=f"عمولة إحالة من شحن رصيد للمستخدم #{user_id} (إيداع #{deposit_id})",
                    session=_session
                )

                if success:
                    await db_manager.add_referral_commission(
                        referral_id=referral.id,
                        order_id=None,          # لا تخلط order_id مع deposit_id
                        deposit_id=deposit_id,  # استخدام الحقل الصحيح
                        amount=commission_amount,
                        commission_type="deposit_percentage",
                        session=_session
                    )
                    await _session.commit()
                    logger.info(
                        f"[REFERRAL-DEPOSIT] عمولة {commission_amount} سنت → المحيل {referral.referrer_id}"
                        f" من شحن المستخدم {user_id} (إيداع #{deposit_id})"
                    )
                    # إرسال إشعار للمحيل إذا كان bot متاحاً
                    if bot:
                        await self._notify_referrer_deposit_commission(
                            bot=bot,
                            referrer_id=referral.referrer_id,
                            referred_id=user_id,
                            commission_amount=commission_amount
                        )
                else:
                    await _session.rollback()
                    logger.error(f"فشل إضافة عمولة الإحالة للمحيل {referral.referrer_id}")
        except Exception as e:
            logger.error(f"خطأ في distribute_commission_on_deposit: {e}", exc_info=True)

    async def clawback_commission_on_order(
        self, order_id: int, session: Optional[AsyncSession] = None
    ) -> bool:
        """استرجاع عمولة الإحالة عند استرداد الطلب (clawback).

        عند استرداد طلب (reject_order أو refund_order)، العمولة التي وُزِّعت على
        المُحيل عند الشراء يجب استرجاعها. بدون هذا، يستطيع المستخدم:
          1. إنشاء حساب → إحالة نفسه بحساب ثانٍ.
          2. الشراء عبر رابط الإحالة → المُحيل يستلم العمولة.
          3. استرداد الطلب → المستخدم يسترد المبلغ كاملاً.
          4. المُحيل يحتفظ بالعمولة = خسارة للمشغِّل.

        هذه الدالة:
          - تبحث عن ReferralCommission حيث order_id = order_id.
          - لو وُجدت ولم تكن is_clawed_back → تخصم المبلغ من محفظة المُحيل
            (log_type="COMMISSION_CLAWBACK") وتضبط is_clawed_back=True.
          - لو لم تُوجَد → تخرج بصمت (لا عمولة للاسترجاع).
          - لو is_clawed_back=True مسبقاً → تخرج بصمت (idempotent).

        Args:
            order_id: معرّف الطلب المُسترد.
            session: session خارجي (اختياري). لو None، نفتح واحداً جديداً.

        Returns:
            True لو تم الاسترجاع (أو كان idempotent)، False لو فشل.
        """
        from sqlalchemy.future import select

        _session = session
        should_commit = False
        if _session is None:
            _session = db_manager.AsyncSessionLocal()
            should_commit = True

        try:
            # ابحث عن ReferralCommission المرتبطة بهذا الطلب.
            stmt = select(ReferralCommission).where(
                ReferralCommission.order_id == order_id
            ).with_for_update()
            res = await _session.execute(stmt)
            commission = res.scalar_one_or_none()

            if not commission:
                # لا توجد عمولة لهذا الطلب — لا شيء للاسترجاع. ليس خطأً.
                logger.info(
                    f"No ReferralCommission found for order #{order_id} — "
                    f"no clawback needed."
                )
                return True

            if commission.is_clawed_back:
                # سبق استرجاعها — idempotent. لا تسترجع مرتين.
                logger.warning(
                    f"ReferralCommission #{commission.id} for order #{order_id} "
                    f"is already clawed_back — skipping (idempotent)."
                )
                return True

            # ابحث عن الـ Referral لمعرفة referrer_id.
            ref_stmt = select(Referral).where(Referral.id == commission.referral_id).with_for_update()
            ref_res = await _session.execute(ref_stmt)
            referral = ref_res.scalar_one_or_none()

            if not referral:
                # الـ Referral اختفى (لا يجب أن يحدث) — لا يمكننا معرفة المُحيل.
                logger.error(
                    f"Referral #{commission.referral_id} not found for "
                    f"ReferralCommission #{commission.id} — cannot clawback. "
                    f"Marking commission as clawed_back to prevent retry."
                )
                commission.is_clawed_back = True
                if should_commit:
                    await _session.commit()
                return False

            # خصم المبلغ من محفظة المُحيل.
            # ملاحظة: amount مخزَّن كـ BigInteger (سنتات) — نفس وحدة delta_cents.
            clawback_amount = int(commission.amount)
            success, msg = await wallet_service.update_balance(
                target_uid=referral.referrer_id,
                delta_cents=-clawback_amount,
                log_type="COMMISSION_CLAWBACK",
                reason=f"استرجاع عمولة إحالة للطلب #{order_id} (تم استرداد الطلب)",
                session=_session,
            )

            if success:
                commission.is_clawed_back = True
                if should_commit:
                    await _session.commit()
                logger.info(
                    f"Clawed back {clawback_amount} cents from referrer "
                    f"{referral.referrer_id} for order #{order_id} (ReferralCommission #{commission.id})."
                )
                return True
            else:
                logger.error(
                    f"Failed to clawback commission for order #{order_id}: {msg}. "
                    f"ReferralCommission #{commission.id} left un-clawed — manual review needed."
                )
                if should_commit:
                    await _session.rollback()
                return False

        except Exception as e:
            if should_commit:
                try:
                    await _session.rollback()
                except Exception:
                    pass
            logger.error(
                f"Error in clawback_commission_on_order for order #{order_id}: {e}",
                exc_info=True,
            )
            return False
        finally:
            if should_commit:
                try:
                    await _session.close()
                except Exception:
                    pass
