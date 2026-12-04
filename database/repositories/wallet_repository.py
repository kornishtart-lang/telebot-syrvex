"""wallet_repository.py — مستودع المحفظة والشحنات وطرق الدفع.

تم استخراجه من database/manager.py (God Class) في الجولة 5.
يحتوي على 12 دالة:
  - create_pending_deposit
  - get_pending_deposit
  - update_pending_deposit_admin_msg
  - process_deposit_approval       [قفل صفحي — PendingDeposit]
  - process_deposit_rejection      [قفل صفحي — PendingDeposit]
  - get_payment_methods
  - get_payment_method
  - get_payment_method_by_id
  - add_payment_method
  - delete_payment_method          [قفل صفحي — PaymentMethod]
  - soft_delete_payment_method
  - update_payment_method          [قفل صفحي — PaymentMethod]

القيود المحفوظة:
  - 4 آليات قفل صفية محفوظة في أماكنها الأصلية (2 على PendingDeposit
    داخل process_deposit_* و2 على PaymentMethod داخل delete/update).
  - process_deposit_approval يستدعي wallet_service.update_balance + self.db.add_audit_log
    عبر Facade لتمرير نفس session (atomicity).
  - process_deposit_rejection يستدعي self.db.add_audit_log عبر Facade.
  - update_payment_method يستدعي self.db.add_audit_log عبر Facade.
  - [CRIT-01 FIX] rollback صريح عند كل مسار فشل محفوظ.
"""
import logging
from typing import List, Optional, Tuple

from sqlalchemy import update, func
from sqlalchemy.future import select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import PendingDeposit, PaymentMethod
from database.constants import DepositStatus

logger = logging.getLogger(__name__)


class WalletRepository:
    """مستودع المحفظة والشحنات وطرق الدفع — يُفوِّض إليه DatabaseManager."""

    def __init__(self, db_manager):
        self.db = db_manager

    # ──────────────────── Pending Deposits ────────────────────

    async def create_pending_deposit(self, user_id: int, amount_cents: int, method_name: str, proof_photo_id: str) -> PendingDeposit:
        """إنشاء طلب شحن رصيد جديد بانتظار موافقة الإدارة"""
        async with self.db.get_session() as session:  # 
            deposit = PendingDeposit(
                user_id=int(user_id),
                amount_cents=int(amount_cents),
                method_name=str(method_name),
                proof_photo_id=str(proof_photo_id),
                status=DepositStatus.PENDING
            )
            session.add(deposit)
            await session.flush()
            await session.commit()
            await session.refresh(deposit)
            return deposit

    async def get_pending_deposit(self, deposit_id: int) -> Optional[PendingDeposit]:
        """جلب بيانات طلب شحن رصيد قيد الانتظار"""
        async with self.db.get_session() as session:  # 
            stmt = select(PendingDeposit).where(PendingDeposit.id == int(deposit_id))
            result = await session.execute(stmt)
            return result.scalar_one_or_none()

    async def update_pending_deposit_admin_msg(self, deposit_id: int, message_id: int):
        """تحديث معرف رسالة الإدارة الخاصة بطلب الشحن"""
        async with self.db.get_session() as session:  # 
            stmt = update(PendingDeposit).where(PendingDeposit.id == int(deposit_id)).values(admin_message_id=str(message_id))
            await session.execute(stmt)
            await session.commit()

    async def process_deposit_approval(self, deposit_id: int, final_amount_cents: int, admin_id: int, session: Optional[AsyncSession] = None) -> Tuple[bool, str]:
        """الموافقة على طلب شحن الرصيد وإضافة المبلغ لمحفظة المستخدم"""
        _session = session
        should_commit = False
        if _session is None:
            _session = self.db.AsyncSessionLocal()
            should_commit = True

        try:
            stmt = select(PendingDeposit).where(PendingDeposit.id == int(deposit_id)).with_for_update()
            res = await _session.execute(stmt)
            deposit = res.scalar_one_or_none()
            if not deposit or deposit.status != DepositStatus.PENDING:
                # [CRIT-01 FIX] rollback صريح قبل الخروج لتحرير القفل
                if should_commit:
                    await _session.rollback()
                return False, "طلب الشحن غير موجود أو تم معالجته مسبقاً."

            from services.wallet_service import wallet_service
            success, result = await wallet_service.update_balance(
                target_uid=deposit.user_id,
                delta_cents=int(final_amount_cents),
                log_type="DEPOSIT_APPROVED",
                reason=f"شحن رصيد (طلب #{deposit_id})",
                op_admin_id=int(admin_id),
                session=_session
            )

            if not success:
                # [CRIT-01 FIX] rollback صريح عند فشل تحديث الرصيد
                if should_commit:
                    await _session.rollback()
                return False, f"فشل تحديث الرصيد: {result}"

            deposit.status = DepositStatus.COMPLETED
            deposit.processed_at = func.now()
            deposit.admin_id = admin_id
            deposit.final_amount_cents = final_amount_cents

            await self.db.add_audit_log(
                admin_id=int(admin_id),
                action="DEPOSIT_APPROVAL",
                target_type="DEPOSIT",
                target_id=str(deposit_id),
                details=f"المبلغ المعتمد: {final_amount_cents}",
                session=_session
            )
            if should_commit:
                await _session.commit()

            # ملاحظة: توزيع عمولة الإحالة يتم في wallet handler بعد هذا الاستدعاء
            # لأن الـ bot object متاح هناك فقط (لإرسال الإشعارات)
            return True, "تمت الموافقة على طلب الشحن بنجاح."
        except Exception as e:
            # [CRIT-01 FIX] rollback صريح عند أي استثناء غير متوقع
            logger.error(f"خطأ في process_deposit_approval (deposit_id={deposit_id}): {e}")
            if should_commit:
                await _session.rollback()
            raise
        finally:
            if should_commit:
                await _session.close()

    async def process_deposit_rejection(self, deposit_id: int, admin_id: int, reason: str) -> Tuple[bool, str]:
        """رفض طلب شحن الرصيد"""
        async with self.db.get_session() as session:  # 
            stmt = select(PendingDeposit).where(PendingDeposit.id == int(deposit_id)).with_for_update()
            res = await session.execute(stmt)
            deposit = res.scalar_one_or_none()
            if not deposit or deposit.status != DepositStatus.PENDING:
                return False, "طلب الشحن غير موجود أو تم معالجته مسبقاً."

            deposit.status = DepositStatus.REJECTED
            deposit.processed_at = func.now()
            deposit.admin_id = admin_id
            deposit.admin_message = reason

            await self.db.add_audit_log(
                admin_id=int(admin_id),
                action="DEPOSIT_REJECTION",
                target_type="DEPOSIT",
                target_id=str(deposit_id),
                details=f"السبب: {reason}",
                session=session
            )
            await session.commit()
            return True, "تم رفض طلب الشحن."

    # ──────────── [PLAN_TSA v2.0 / PHASE_15 — 15-ج-5] الدفع التلقائي ────────────

    async def complete_auto_verified_deposit(
        self,
        deposit_id: int,
        final_amount_cents: int,
        provider: str,
        tx_id: str,
        raw_amount_text: str,
        fx_rate_used: str,
    ) -> Tuple[bool, str]:
        """[POLICY:fail-closed] [15-ج-5 / D7 / C-2] القيد الذري للإيداع المتحقق
        تلقائياً — **بنفس ترتيب قفل المسار القائم حرفياً** (process_deposit_approval):
        قفل صف الإيداع with_for_update أولاً ← إعادة فحص PENDING داخل المعاملة ←
        wallet_service.update_balance (يقفل User) بنفس الجلسة ← AuditLog ← commit.
        هذا الترتيب الموحد (Deposit→User) يلغي deadlock AB-BA بين مسارَي الإيداع
        اليدوي والتلقائي على نفس الصف (C-2/R-17). الفهرس الفريد الجزئي +
        إعادة الفحص هما خط الدفاع الأخير ضد الائتمان المزدوج تحت أي سباق.
        IntegrityError على الفهرس الفريد = خسر سباق القيد → rollback → DUP سليم.
        """
        from sqlalchemy.exc import IntegrityError
        from sqlalchemy.exc import PendingRollbackError

        session = self.db.AsyncSessionLocal()
        try:
            stmt = (select(PendingDeposit)
                    .where(PendingDeposit.id == int(deposit_id))
                    .with_for_update())
            res = await session.execute(stmt)
            deposit = res.scalar_one_or_none()
            if not deposit or deposit.status != DepositStatus.PENDING:
                await session.rollback()
                return False, "DUPLICATE_OR_PROCESSED"

            from services.wallet_service import wallet_service
            success, result = await wallet_service.update_balance(
                target_uid=deposit.user_id,
                delta_cents=int(final_amount_cents),
                log_type="DEPOSIT_APPROVED",
                reason=f"إيداع تلقائي {provider} (عملية #{tx_id})",
                op_admin_id=None,
                session=session,
            )
            if not success:
                await session.rollback()
                return False, f"فشل تحديث الرصيد: {result}"

            deposit.status = DepositStatus.COMPLETED
            deposit.processed_at = func.now()
            deposit.admin_id = None
            deposit.final_amount_cents = int(final_amount_cents)
            deposit.external_tx_id = str(tx_id)[:128]
            deposit.provider = str(provider)[:32]
            if raw_amount_text is not None:
                deposit.raw_amount_text = str(raw_amount_text)[:32]
            if fx_rate_used is not None:
                deposit.fx_rate_used = str(fx_rate_used)[:32]

            await self.db.add_audit_log(
                admin_id=None,
                action="TSA_AUTO_VERIFIED",
                target_type="DEPOSIT",
                target_id=str(deposit_id),
                details=(f"المبلغ: {final_amount_cents} سنت | العملة: "
                         f"{deposit.currency} | الخام: {raw_amount_text} | "
                         f"السعر: {fx_rate_used}"),
                session=session,
            )
            await session.commit()
            return True, "تم ائتمان الإيداع المتحقق تلقائياً."
        except IntegrityError:
            # الفهرس الفريد الجزئي: خسر سباق القيد (webhook × find_tx × أدمن) —
            # الخاسر يستقبل DUP: لا ائتمان مزدوج ممكن رياضياً (R-2).
            await session.rollback()
            return False, "DUPLICATE_TX"
        except PendingRollbackError:
            # [13-1/10] انعكاس ثانٍ لنفس السباق: الـIntegrityError قد يظهر داخل
            # autoflush في add_audit_log (يُبتلع هناك) ويطلق لاحقاً — نفس الحسم.
            await session.rollback()
            return False, "DUPLICATE_TX"
        except Exception as e:
            logger.error(
                f"خطأ في complete_auto_verified_deposit (deposit_id={deposit_id}): {e}")
            await session.rollback()
            raise
        finally:
            await session.close()

    # ──────────────────── Payment Methods ────────────────────

    async def get_payment_methods(self, only_active: bool = True) -> List[PaymentMethod]:
        """جلب قائمة طرق الدفع المتاحة"""
        async with self.db.get_session() as session:  # 
            stmt = select(PaymentMethod)
            if only_active:
                stmt = stmt.where(PaymentMethod.is_active.is_(True))
            result = await session.execute(stmt)
            return result.scalars().all()

    async def get_payment_method(self, method_id: int) -> Optional[PaymentMethod]:
        """جلب بيانات طريقة دفع محددة"""
        async with self.db.get_session() as session:  # 
            stmt = select(PaymentMethod).where(PaymentMethod.id == int(method_id))
            result = await session.execute(stmt)
            return result.scalar_one_or_none()

    # [BUG-C03 FIX] alias لتوحيد الاستدعاء في payment_service
    async def get_payment_method_by_id(self, method_id: int) -> Optional[PaymentMethod]:
        """جلب بيانات طريقة دفع محددة (alias لـ get_payment_method)"""
        return await self.get_payment_method(method_id)

    async def add_payment_method(self, name: str, description_ar: str = None, description_en: str = None, code: str = None) -> PaymentMethod:
        """إضافة طريقة دفع جديدة

        [PLAN_TSA / ج-9] code: sham_cash | syriatel_cash | usdt | NULL=يدوي (D3).
        """
        async with self.db.get_session() as session:  # 
            method = PaymentMethod(
                name=name,
                description_ar=description_ar,
                description_en=description_en,
                is_active=True,
                code=(str(code)[:32] if code else None),
            )
            session.add(method)
            await session.commit()
            await session.refresh(method)
            return method

    async def delete_payment_method(self, method_id: int) -> bool:
        """حذف طريقة دفع نهائياً بعد قفل السجل والتحقق من وجوده."""
        try:
            async with self.db.get_session() as session:
                stmt = select(PaymentMethod).where(PaymentMethod.id == int(method_id)).with_for_update()
                method = (await session.execute(stmt)).scalar_one_or_none()
                if not method:
                    return False
                await session.delete(method)
                await session.commit()
                return True
        except Exception as e:
            logger.error(f"Error in delete_payment_method (id={method_id}): {e}")
            return False

    async def soft_delete_payment_method(self, method_id: int) -> bool:
        """توافق رجعي: لم يعد الحذف ناعماً؛ يستدعي الحذف الحقيقي."""
        return await self.delete_payment_method(method_id)

    async def update_payment_method(self, method_id: int, name: str, description_ar: Optional[str], description_en: Optional[str], is_active: bool, admin_id: Optional[int] = None, code: Optional[str] = None) -> Tuple[bool, str]:
        """تحديث طريقة دفع موجودة

        [PLAN_TSA / ج-9] عمود code: القيمة الصريحة تُعيَّن ("" = NULL يدوي) ·
        None يُبقي القيمة الحالية (المحررات الثلاثة تمرر current.code للحفاظ).
        [G-18] المُحرِّر مسؤول عن تمرير current.description_en للحفاظ على الوصف.
        """
        try:
            async with self.db.get_session() as session:  # 
                stmt = select(PaymentMethod).where(PaymentMethod.id == method_id).with_for_update()
                result = await session.execute(stmt)
                method = result.scalar_one_or_none()
                if not method:
                    return False, "طريقة الدفع غير موجودة."
                method.name = name
                method.description_ar = description_ar
                method.description_en = description_en
                method.is_active = is_active
                # [PLAN_TSA / ج-9] None يُبقي القيمة الحالية · "" يصفرها (يدوي)
                if code is not None:
                    method.code = str(code)[:32] if code else None
                # دمج audit log داخل نفس session لضمان الـ atomicity
                if admin_id is not None:
                    await self.db.add_audit_log(
                        admin_id=admin_id,
                        action="UPDATE_PAYMENT_METHOD",
                        target_type="SETTING",
                        target_id=str(method_id),
                        details=f"Updated payment method {name} (ID: {method_id})",
                        session=session
                    )
                await session.commit()
                return True, "تم تحديث طريقة الدفع بنجاح."
        except Exception as e:
            logger.error(f"Error in update_payment_method (id={method_id}): {e}")
            return False, f"خطأ داخلي: {str(e)}"
