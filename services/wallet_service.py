import logging
from typing import Optional, Tuple, Any, List
from sqlalchemy.future import select
from database.manager import db_manager
from database.models import User, FinancialLog

logger = logging.getLogger(__name__)


class WalletService:
    """خدمة إدارة المحفظة والعمليات المالية"""

    @staticmethod
    async def update_balance(
            target_uid: int,
            delta_cents: int,
            log_type: str,
            reason: str = None,
            op_admin_id: int = None,
            session: Any = None,
            auto_commit: bool = True,
            commit_now: bool = False,
    ) -> Tuple[bool, Any]:
        """تحديث رصيد المستخدم مع ضمان الذرية المالية (Atomicity).

         توثيق العقد الصريح + إضافة auto_commit flag.
        إضافة commit_now flag صريح (non-breaking، default False).

        عقد الاستدعاء (Contract):
        - إذا مُرِّر session= (استدعاء داخل معاملة موجودة):
            * المُستدعي مسؤول عن commit/rollback افتراضياً (سلوك تاريخي للحفاظ
              على backward compatibility مع 19 مُستدعي موجود).
            * إذا commit_now=True: نُنفِّذ التحديث AND نُcommit فوراً داخل
              الـ session المُمرَّر (شريطة أن التحديث نجح). هذا يُتيح للمُستدعين
              الجدد (VULN-2.3, 2.4, 2.7) طلب commit صريح بدون الاعتماد على
              المُستدعي لتذكُّر استدعاء session.commit().
            * auto_commit يُتجاهَل عملياً (محفوظ للتوثيق فقط).
        - إذا لم يُمرَّر session (استدعاء مستقل):
            * نفتح session جديدة، نُنفِّذ التحديث، نُcommit عند النجاح،
              ونُrollback عند الفشل. auto_commit و commit_now يُتجاهَلان هنا.

        محاذير المُستدعين:
        - عند تمرير session= بدون commit_now=True، تأكد من استدعاء session.commit()
          بعد التحقق من النتيجة. إذا فشل شيء بعد update_balance، استدعِ session.rollback().
        - لا تستدعِ update_balance مرتين في نفس session بدون commit بينهما —
          قد يُؤدي إلى نتائج غير متوقعة.
        - commit_now=True يُناسب المُستدعين الذين يريدون commit فوري بعد update_balance
          بدون عمليات إضافية في نفس الـ session (مثلاً transactional outbox pattern
          في VULN-2.3/2.4/2.7 حيث الـ deduct يُcommit قبل HTTP call).
        """
        try:
            target_uid = int(target_uid)
            delta_cents = int(delta_cents)
            if op_admin_id:
                op_admin_id = int(op_admin_id)

            if session:
                # المُستدعي مسؤول عن commit (backward compat).
                # [VULN-2.11] commit_now=True يُتيح commit صريح داخل الـ session.
                # auto_commit flag محفوظ للتوثيق فقط — السلوك التاريخي يُحافَظ عليه.
                result = await WalletService._execute_update(session, target_uid, delta_cents, log_type, reason,
                                                             op_admin_id)
                # [VULN-2.11] لو commit_now=True والتحديث نجح، نُcommit فوراً.
                # لا نُcommit عند الفشل (مثلاً رصيد غير كافٍ) — المُستدعي يقرر ما يفعله.
                if commit_now and result[0]:
                    await session.commit()
                return result
            else:
                # لا session خارجي — نفتح واحداً جديداً ونُcommit (سلوك auto-commit).
                async with db_manager.get_session() as new_session:
                    try:
                        result = await WalletService._execute_update(new_session, target_uid, delta_cents, log_type,
                                                                     reason, op_admin_id)
                        await new_session.commit()
                        return result
                    except Exception as e:
                        await new_session.rollback()
                        logger.error(f"فشلت عملية تحديث المحفظة: {e}")
                        return False, f"فشل العملية: {e}"
        except Exception as e:
            logger.error(f"خطأ في دالة update_balance: {e}")
            return False, "خطأ في تحديث الرصيد"

    @staticmethod
    async def _execute_update(session, target_uid, delta_cents, log_type, reason, op_admin_id) -> Tuple[bool, Any]:
        """[TH-3-FIX] تحديث الرصيد ذرياً على أي محرك (SQLite/PostgreSQL):

        * ``with_for_update`` يبقى للقراءة الأولية (على PG يُسلسل المعاملات
          فيكون سجل before/after دقيقاً؛ على SQLite لا قيمة له).
        * الكتابة نفسها صارت **نسبية بالـSQL** (``balance = balance + :delta``)
          بشرط ذري ``balance + :delta >= 0`` بدل الكتابة بقيمة مطلقة محسوبة
          في بايثون — الكتابة المطلقة كانت تفقد التحديثات المتزامنة على
          SQLite (برهان F: 30 تحديثاً متزامناً فقد كل حساب تحديثين من ثلاثة:
          100100 بدل 100300) لأن كل كاتب يكتب قيمته المحسوبة من قراءة
          قديمة فتمحو الكتابة الأخيرة السابقة (lost update كلاسيكي). العبارة
          النسبية تنفَّذ ذرية على المحركين فتُطبَّق كل الفروق مهما تزامنت.
        * القيد في الـFinancialLog يُشتق من قيمة القراءة **بعد** التحديث داخل
          نفس المعاملة (balance_after - delta) فيكون مطابقاً للقيمة المخزنة
          فعلاً التي أوصلها عبارة UPDATE ذاتها."""
        from sqlalchemy import update as _sa_update

        stmt = select(User).where(User.telegram_id == target_uid).with_for_update()
        result = await session.execute(stmt)
        user = result.scalar_one_or_none()

        if not user:
            return False, "المستخدم غير موجود"

        balance_before = int(user.balance)
        if balance_before + delta_cents < 0:
            return False, "رصيد غير كافٍ"

        # ── الكتابة النسبية الذرية (لا قيمة مطلقة من بايثون أبداً)
        upd = (_sa_update(User)
               .where(User.telegram_id == target_uid,
                      User.balance + int(delta_cents) >= 0)
               .values(balance=User.balance + int(delta_cents))
               .execution_options(synchronize_session=False))
        upd_res = await session.execute(upd)
        if not upd_res.rowcount:
            # تراجع الرصيد تحت الصفر في السباق بين القراءة والكتابة
            return False, "رصيد غير كافٍ"

        # القراءة الطازجة داخل نفس المعاملة لقيمة السجل (لا التخمين)
        fresh = await session.execute(
            select(User.balance).where(User.telegram_id == target_uid))
        balance_after = int(fresh.scalar_one())
        # مزامنة كائن ORM (القراءة القديمة صارت باطلة)
        user.balance = balance_after

        log = FinancialLog(
            user_id=target_uid,
            amount=delta_cents,
            balance_before=balance_after - int(delta_cents),
            balance_after=balance_after,
            type=log_type,
            reason=reason,
            admin_id=op_admin_id
        )
        session.add(log)
        return True, user

    async def create_deposit_request(self, user_id: int, amount_cents: int, method_name: str,
                                     proof_photo_id: str) -> Any:
        try:
            return await db_manager.create_pending_deposit(user_id, amount_cents, method_name, proof_photo_id)
        except Exception as e:
            logger.error(f"Error in create_deposit_request: {e}")
            return None

    async def get_pending_deposit(self, deposit_id: int) -> Optional[Any]:
        try:
            return await db_manager.get_pending_deposit(deposit_id)
        except Exception as e:
            logger.error(f"Error in get_pending_deposit: {e}")
            return None

    async def approve_deposit(self, deposit_id: int, final_amount_cents: int, admin_id: int, tx_ref: str = "", allow_no_tx: bool = False) -> Tuple[bool, str]:
        try:
            # [V19/PHASE_1/D-1] tx_ref (رقم عملية صريح من الأدمن) وallow_no_tx
            # (تخطٍّ موثّق «غير موصى به») يمرّان للمستودع — بلا القيمة = بلا
            # تغيير عن المسار القائم (R13).
            return await db_manager.process_deposit_approval(
                deposit_id, final_amount_cents, admin_id,
                tx_ref=tx_ref, allow_no_tx=allow_no_tx)
        except Exception as e:
            logger.error(f"Error in approve_deposit: {e}")
            return False, f"خطأ داخلي: {str(e)}"

    async def reject_deposit(self, deposit_id: int, admin_id: int, reason: str) -> Tuple[bool, str]:
        try:
            return await db_manager.process_deposit_rejection(deposit_id, admin_id, reason)
        except Exception as e:
            logger.error(f"Error in reject_deposit: {e}")
            return False, f"خطأ داخلي: {str(e)}"

    async def update_deposit_admin_msg(self, deposit_id: int, message_id: int):
        try:
            await db_manager.update_pending_deposit_admin_msg(deposit_id, message_id)
        except Exception as e:
            logger.error(f"Error in update_deposit_admin_msg: {e}")

    # ──────────────────── Batch INSERT (TASK-4.10) ────────────────────

    @staticmethod
    async def bulk_create_financial_logs(
        logs: List[dict],
        session: Any = None,
        auto_commit: bool = True,
    ) -> int:
        """ batch INSERT لـ FinancialLog.

        تم إصلاح عيب الـ silent partial-commit.
        الكود القديم كان يلتقط أي استثناء ويُرجِع 0 بدون استدعاء session.rollback()
        على الـ session الخارجي — مما يترك N INSERTs معلَّقة في الـ session. إذا
        ارتكب المُستدعي عملاً آخر ثم commit، تُكتَب الـ logs الجزئية بدون تحديث
        رصيد مُقابِل. الآن: نُجري rollback على الـ session الخارجي ونُعيد raise
        الاستثناء ليتمكن المُستدعي من اتخاذ قرار صحيح.

        الكود القديم كان يُنشئ FinancialLog واحداً في كل update_balance() — مع 1000
        مستخدم نشط يومياً × 3-5 عمليات لكل مستخدم = 3000-5000 INSERT منفصل.
        PostgreSQL يُفضِّل batch INSERT (1 query لـ N rows) بدل N queries.

        الاستخدام:
          - يُستدعى من cron jobs أو bulk operations (مثلاً settlement يومي
            لعمولات الإحالة، refund batches، monthly report).
          - **لا** يُستبدل update_balance() — ذلك يستمر لتحديث رصيد المستخدم
            atomically مع log واحد. bulk_create_financial_logs لـ logs فقط
            بدون تحديث رصيد.

        عقد الاستدعاء (Contract) — :
          - إذا session=None: نفتح session جديد، نُدرج الكل، نُcommit. عند الفشل،
            نُجري rollback ونُعيد raise الاستثناء.
          - إذا تم تمرير session: نُدرج الكل في session المُستدعي. عند الفشل،
            نُجري rollback على session المُستدعي AND نُعيد raise — المُستدعي
            يجب أن يُعالج الاستثناء (مثلاً rollback عمله الخاص، تنبيه أدمن).
          - Returns: عدد الـ logs المُدرَجة بنجاح (0 بعد rollback عند الفشل).
          - Raises: Exception عند أي فشل (بعد rollback). المُستدعي MUST يُعالج.

        Args:
            logs: list of dicts with keys:
                - user_id (int)
                - amount (int, cents)
                - balance_before (int, cents)
                - balance_after (int, cents)
                - type (str or FinancialLogType: DEPOSIT/PURCHASE/REFUND/COMMISSION/...)
                - reason (str, optional)
                - admin_id (int, optional)
            session: session خارجي (اختياري). لو None، نفتح واحداً جديداً.
            auto_commit: لو True (default) وsession=None، نُcommit تلقائياً.

        Returns:
            int: عدد الـ logs المُنشَأة بنجاح.

        Raises:
            Exception: عند أي فشل (بعد rollback). المُستدعي MUST يُعالج.
        """
        if not logs:
            return 0
        inserted = 0
        try:
            if session:
                # [VULN-13.1] session خارجي — المُستدعي مسؤول عن commit.
                # نُدرج الكل، ثم flush لاكتشاف أي IntegrityError BEFORE أن يُcommit
                # المُستدعي عملاً آخر. لو فشل أي إدراج، نُجري rollback على session
                # المُستدعي لمنع الـ silent partial-commit.
                for log_data in logs:
                    log = FinancialLog(
                        user_id=int(log_data["user_id"]),
                        amount=int(log_data["amount"]),
                        balance_before=int(log_data["balance_before"]),
                        balance_after=int(log_data["balance_after"]),
                        type=str(log_data["type"]),
                        reason=log_data.get("reason"),
                        admin_id=log_data.get("admin_id"),
                    )
                    session.add(log)
                    inserted += 1
                # Flush لاكتشاف أي IntegrityError/CheckConstraint BEFORE المُستدعي
                # يُcommit عمله الآخر. هذا يُحوِّل الفشل الصامت إلى استثناء صريح.
                await session.flush()
                return inserted
            else:
                async with db_manager.get_session() as new_session:
                    for log_data in logs:
                        log = FinancialLog(
                            user_id=int(log_data["user_id"]),
                            amount=int(log_data["amount"]),
                            balance_before=int(log_data["balance_before"]),
                            balance_after=int(log_data["balance_after"]),
                            type=str(log_data["type"]),
                            reason=log_data.get("reason"),
                            admin_id=log_data.get("admin_id"),
                        )
                        new_session.add(log)
                        inserted += 1
                    if auto_commit:
                        await new_session.commit()
                    return inserted
        except Exception as e:
            logger.error(
                f"bulk_create_financial_logs failed after {inserted} inserts: {e}",
                exc_info=True,
            )
            # [VULN-13.1] Rollback لمنع الـ partial-commit.
            # لو session خارجي، نُجري rollback عليه ليُزيل الـ INSERTs المعلَّقة.
            # لو session داخلي (new_session)، الـ async with يُجري rollback تلقائياً،
            # لكن نُجريه صراحةً أيضاً للأمان.
            if session:
                try:
                    await session.rollback()
                    logger.info(
                        "Rolled back caller's session after bulk_create failure."
                    )
                except Exception as rb_e:
                    logger.error(f"[MODULE] Rollback failed: {rb_e}")
            # Re-raise ليتمكن المُستدعي من معرفة الفشل واتخاذ قرار صحيح.
            # الكود القديم كان يُرجع 0 صامتاً — هذا هو جوهر الـ CRIT-012.
            raise


wallet_service = WalletService()
