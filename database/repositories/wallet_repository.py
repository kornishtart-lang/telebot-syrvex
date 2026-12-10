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
from database.constants import DepositStatus, PROVIDER_DISPLAY_NAMES
from database.repositories.tsa_deposits_repository import extract_tx_from_marker
from sqlalchemy.exc import IntegrityError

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

    # [V19/PHASE_1/D-1] المزوّدات ذات قدرة find_tx — اعتمادها يتطلب رقم
    # العملية صراحة (يُسأل عنه الأدمن قبل الاعتماد؛ زر التخطي الصريح مسموح
    # لكنه موسوم غير موصى به). manual البحت يبقى بلا رقم — R13.
    TSA_FIND_PROVIDERS = frozenset({"tsa_sham", "tsa_syriatel"})

    async def process_deposit_approval(
        self, deposit_id: int, final_amount_cents: int, admin_id: int,
        tx_ref: str = "", allow_no_tx: bool = False,
        session: Optional[AsyncSession] = None,
    ) -> Tuple[bool, str]:
        """الموافقة على طلب شحن الرصيد وإضافة المبلغ لمحفظة المستخدم

        [TH-1-FIX / V16-SURGICAL] مطالبة ذرية للحالة أولاً (نمط V9-FIN-1
        الذي أثبت أمانه حتى على SQLite): UPDATE شرطي PENDING→COMPLETED —
        الفائز الوحيد يقيّد الرصيد؛ rowcount=0 → الصف حُسم مسبقاً (كان
        سباق اعتمادَي أدمن يعيدان «نجاح» كليهما والرصيد يزيد مرة — برهان A).
        **تسجيل ``external_tx_id``** المستخرج من علامة القناة (TSAV|/TXTRY|)
        في نفس المطالبة: كان المسار الإداري يسجل الحالة بلا مرجع قط فكان
        فحص الازدواج ``find_completed_deposit_by_tx`` أعمى عنه → اعتماد صف
        TSAV ثم إعادة تقديم نفس العملية كان يقيّد الرصيد **مرتين**
        (برهان F1/TH-1) ورفض الأدمن كان يُتجاوز بإعادة التقديم (برهان D).
        الفهرس الفريد الجزئي على external_tx_id يظل خط الدفاع الأخير
        (IntegrityError → رسالة ازدواج صريحة لا رفع).

        [V19/PHASE_1/D-1 — إغلاق B-2 نهائياً] ثلاث حصنات جديدة فوق TH-1:
          1. ``tx_ref`` صريح من الأدمن (زر «اعتماد برقم العملية») يُسجّل
             في external_tx_id — الاعتماد بلا علامة كان يثبّت NULL فيسجل
             نفس التحويل مرتين (اعتماد صورة + تحقق تلقائي لاحق).
          2. فحص الازدواج ``find_completed_deposit_by_tx`` **داخل معاملة
             الاعتماد** (كان في المسار التلقائي فقط): الرقم مقيّد بصف آخر
             → رفض صريح «⚠️ هذه العملية مقيّدة أصلاً بالإيداع #N».
          3. صفوف المزوّدين ذوي قدرة find_tx (tsa_sham/tsa_syriatel)
             بلا رقم صريح وبلا تخطٍّ صريح من الأدمن → رفض الاعتماد
             (يلزم الرقم أو زر ⏭ غير الموصى به)."""
        _session = session
        should_commit = False
        if _session is None:
            _session = self.db.AsyncSessionLocal()
            should_commit = True
        tx_ref = str(tx_ref or "").strip()[:128]

        try:
            # قراءة الصف (بلا قفل: القفل الحقيقي في مطالبة الحالة أدناه) —
            # user_id/العلامة ثابتان لا يتغيران أثناء السباق.
            stmt = select(PendingDeposit).where(PendingDeposit.id == int(deposit_id))
            res = await _session.execute(stmt)
            deposit = res.scalar_one_or_none()
            if not deposit or deposit.status != DepositStatus.PENDING:
                # [CRIT-01 FIX] rollback صريح قبل الخروج لتحرير الجلسة
                if should_commit:
                    await _session.rollback()
                return False, "طلب الشحن غير موجود أو تم معالجته مسبقاً."

            marker_tx = extract_tx_from_marker(deposit.admin_message)
            effective_tx = tx_ref or marker_tx

            # ── [V19/PHASE_1/D-1-حصنة 3] مزوّد find_tx بلا رقم → رفض
            # (يستثنيه تخطٍّ الأدمن الصريح allow_no_tx — «غير موصى به»).
            # يسري بغض النظر عن الصورة: سيناريو B-2 نفسه هو صف TSA بصورة
            # بلا علامة (تحويل يدوي من الرحلة التلقائية) كان يُعتمد بلا رقم.
            provider_name = str(getattr(deposit, "provider", "") or "")
            if (provider_name in self.TSA_FIND_PROVIDERS
                    and not effective_tx and not allow_no_tx):
                if should_commit:
                    await _session.rollback()
                return False, (
                    "اعتماد إيداع " + provider_name + " يتطلب رقم العملية "
                    "من الإيصال — استخدم «اعتماد برقم العملية» أو ⏭ التخطي"
                    " الصريح (غير موصى به).")

            # ── [V19/PHASE_1/D-1-حصنة 2] فحص الازدواج داخل المعاملة:
            # الرقم مقيّد بصف آخر (أي حالة) → رفض بتنبيه صريح بالرقم المعني
            if effective_tx:
                dup_stmt = (select(PendingDeposit.id)
                            .where(PendingDeposit.external_tx_id == effective_tx,
                                   PendingDeposit.id != int(deposit_id))
                            .limit(1))
                dup_row = (await _session.execute(dup_stmt)).scalar_one_or_none()
                if dup_row is not None:
                    if should_commit:
                        await _session.rollback()
                    return False, (
                        f"⚠️ هذه العملية مقيّدة أصلاً بالإيداع #{dup_row} — "
                        "ازدواج مرفوض.")

            # ── مطالبة ذرية: الفائز الوحيد يكمل (rowcount=0 = خسر السباق)
            claim = (update(PendingDeposit)
                     .where(PendingDeposit.id == int(deposit_id),
                            PendingDeposit.status == DepositStatus.PENDING)
                     .values(status=DepositStatus.COMPLETED,
                             processed_at=func.now(),
                             admin_id=int(admin_id),
                             final_amount_cents=int(final_amount_cents),
                             external_tx_id=(str(effective_tx)[:128]
                                             if effective_tx else None))
                     .execution_options(synchronize_session=False))
            claim_res = await _session.execute(claim)
            if claim_res.rowcount == 0:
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
                # [CRIT-01 FIX] rollback صريح عند فشل تحديث الرصيد (يفك المطالبة)
                if should_commit:
                    await _session.rollback()
                return False, f"فشل تحديث الرصيد: {result}"

            await self.db.add_audit_log(
                admin_id=int(admin_id),
                action="DEPOSIT_APPROVAL",
                target_type="DEPOSIT",
                target_id=str(deposit_id),
                details=(f"المبلغ المعتمد: {final_amount_cents}"
                         + (f" | المرجع: {tx_ref}" if tx_ref else "")),
                session=_session
            )
            if should_commit:
                await _session.commit()

            # ملاحظة: توزيع عمولة الإحالة يتم في wallet handler بعد هذا الاستدعاء
            # لأن الـ bot object متاح هناك فقط (لإرسال الإشعارات)
            return True, "تمت الموافقة على طلب الشحن بنجاح."
        except IntegrityError:
            # [TH-1-FIX] فهرس external_tx_id الفريد: نفس العملية اكتملت في صف
            # آخر (webhook/تحقق تلقائي/أدمن آخر) — ازدواج ممنوع صراحة.
            if should_commit:
                await _session.rollback()
            return False, "رقم العملية مستخدم في إيداع مكتمل آخر — ازدواج مرفوض."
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
        """رفض طلب شحن الرصيد

        [TH-1b-FIX] نفس مطالبة الحالة الذرية + تسجيل ``external_tx_id`` من
        علامة القناة **قبل** استبدال admin_message بسبب الرفض — كان الرفض لا
        يسجل المرجع فكان المستخدم يعيد تقديم نفس العملية فينجح التحقق ويقيّد
        الرصيد متجاوزاً قرار الأدمن (برهان D: رفض → إعادة تقديم → COMPLETED)."""
        async with self.db.get_session() as session:  #
            stmt = select(PendingDeposit).where(PendingDeposit.id == int(deposit_id))
            deposit = (await session.execute(stmt)).scalar_one_or_none()
            if not deposit or deposit.status != DepositStatus.PENDING:
                return False, "طلب الشحن غير موجود أو تم معالجته مسبقاً."

            tx_ref = extract_tx_from_marker(deposit.admin_message)
            claim = (update(PendingDeposit)
                     .where(PendingDeposit.id == int(deposit_id),
                            PendingDeposit.status == DepositStatus.PENDING)
                     .values(status=DepositStatus.REJECTED,
                             processed_at=func.now(),
                             admin_id=admin_id,
                             admin_message=str(reason)[:500],
                             external_tx_id=(str(tx_ref)[:128] if tx_ref else None))
                     .execution_options(synchronize_session=False))
            claim_res = await session.execute(claim)
            if claim_res.rowcount == 0:
                return False, "طلب الشحن غير موجود أو تم معالجته مسبقاً."

            await self.db.add_audit_log(
                admin_id=int(admin_id),
                action="DEPOSIT_REJECTION",
                target_type="DEPOSIT",
                target_id=str(deposit_id),
                details=(f"السبب: {reason}"
                         + (f" | المرجع: {tx_ref}" if tx_ref else "")),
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

        [TH-3-FIX] المطالبة صارت ذرية بشرط الحالة (UPDATE شرطي PENDING→
        COMPLETED + rowcount) — على SQLite حيث with_for_update لا قيمة له
        كان ائتمانان متزامنان بنفس العملية يعبران إعادة الفحص كليهما (كلٌّ
        يقرأ PENDING قبل تثبيت الآخر) فيقع قيدان في الدفاتر ورصيد واحد
        (برهان B). الفائز بالمطالبة وحده يقيّد.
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
            # [V20-P4/D-9 — بلاغ C6] السبب يُكتب بالاسم الودّي للمزوّد —
            # كود المزوّد الخام (tsa_sham/tsa_syriatel) كان يُخزَّن في
            # بيانات الزبون فيظهر في «معاملاتي» ككود تقني.
            provider_display = PROVIDER_DISPLAY_NAMES.get(
                str(provider), str(provider))
            success, result = await wallet_service.update_balance(
                target_uid=deposit.user_id,
                delta_cents=int(final_amount_cents),
                log_type="DEPOSIT_APPROVED",
                reason=(f"إيداع تلقائي {provider_display} "
                        f"(عملية #{tx_id})"),
                op_admin_id=None,
                session=session,
            )
            if not success:
                await session.rollback()
                return False, f"فشل تحديث الرصيد: {result}"

            # ── [TH-3-FIX] مطالبة ذرية بعد رصيد كافٍ: الفائز وحده يكمل —
            # الخاسر (rowcount=0) يُلغي رسالته بالكامل (الرصيد يدور في نفس
            # المعاملة فلا يُلمس قط). تسجيل external_tx_id هنا يجعل فحص
            # الازدواج يرى المسار التلقائي أيضاً.
            claim = (update(PendingDeposit)
                     .where(PendingDeposit.id == int(deposit_id),
                            PendingDeposit.status == DepositStatus.PENDING)
                     .values(status=DepositStatus.COMPLETED,
                             processed_at=func.now(),
                             admin_id=None,
                             final_amount_cents=int(final_amount_cents),
                             external_tx_id=str(tx_id)[:128],
                             provider=str(provider)[:32])
                     .execution_options(synchronize_session=False))
            claim_res = await session.execute(claim)
            if claim_res.rowcount == 0:
                await session.rollback()
                return False, "DUPLICATE_OR_PROCESSED"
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
