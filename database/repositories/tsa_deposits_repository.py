"""database/repositories/tsa_deposits_repository.py — مستودع إيداعات TSA المساعد
[PLAN_TSA v2.0 / PHASE_15 — 15-ج-5 (فصل احتراماً لحد الـ500 سطر — الخط
الأحمر 9: «أي وظيفة جديدة لا تدخل ميزانية ملف قائم → ملف جديد»)].

``complete_auto_verified_deposit`` (العقد الذري D7/C-2) بقي حصراً في
``wallet_repository.py`` حيث ألزمت الخطة (ج-5) — هنا الدوال المساعدة فقط
(الصفوف/الأوسمة/البحث بالتتبع/الطوابير) وكلها قراءات وأوسمة عرضية بلا
منطق مالي (0 with_for_update).
"""
import logging
from typing import List, Optional

from sqlalchemy import func as _f, select, update

from database.constants import DepositStatus
from database.models import PendingDeposit

logger = logging.getLogger(__name__)


class TsaDepositsRepository:
    """مستودع صفوف الإيداع التلقائي المساعدة — يُفوِّض إليه DatabaseManager."""

    def __init__(self, db_manager):
        self.db = db_manager

    async def get_or_create_auto_deposit(
        self, user_id: int, provider: str, amount_cents: int,
        method_name: str, currency: str, raw_amount_text: str,
    ) -> PendingDeposit:
        """[POLICY:fail-fast] [D6] صف PENDING واحد نشط لكل مستخدم/مزوّد يُعاد
        استخدامه ويُحدَّث حتى يكتمل (لا عمليات مخفية عن الأدمن)."""
        async with self.db.get_session() as session:
            stmt = (select(PendingDeposit)
                    .where(PendingDeposit.user_id == int(user_id),
                           PendingDeposit.provider == str(provider),
                           PendingDeposit.status == DepositStatus.PENDING)
                    .order_by(PendingDeposit.id.desc())
                    .limit(1))
            deposit = (await session.execute(stmt)).scalar_one_or_none()
            if deposit is None:
                deposit = PendingDeposit(
                    user_id=int(user_id),
                    amount_cents=int(amount_cents),
                    method_name=str(method_name),
                    proof_photo_id=None,
                    status=DepositStatus.PENDING,
                    provider=str(provider)[:32],
                )
                session.add(deposit)
            deposit.amount_cents = int(amount_cents)
            deposit.currency = str(currency)[:16] if currency else None
            deposit.raw_amount_text = str(raw_amount_text)[:32] if raw_amount_text else None
            await session.commit()
            await session.refresh(deposit)
            return deposit

    async def attach_proof_to_deposit(self, deposit_id: int, proof_photo_id: str) -> bool:
        """[15-ج-6 / F-4] إلحاق صورة الإيصال **بنفس الصف PENDING القائم** عند
        التحويل اليدوي (لا صف جديد — التحويل اليدوي لا يفقد هوية الطلب)."""
        async with self.db.get_session() as session:
            stmt = (update(PendingDeposit)
                    .where(PendingDeposit.id == int(deposit_id),
                           PendingDeposit.status == DepositStatus.PENDING)
                    .values(proof_photo_id=str(proof_photo_id)))
            await session.execute(stmt)
            await session.commit()
            return True

    async def mark_deposit_queue_reason(self, deposit_id: int, marker: str) -> None:
        """[F-7/F-8/F-9] وسم صف PENDING بعلامة طابور القرار (مُتحقَّق قديم/
        EUR/مُتحقَّق فوق السقف) في admin_message — تُقرأها لوحة «مُتحقَّق مسبقاً»."""
        async with self.db.get_session() as session:
            stmt = (update(PendingDeposit)
                    .where(PendingDeposit.id == int(deposit_id))
                    .values(admin_message=str(marker)[:500]))
            await session.execute(stmt)
            await session.commit()

    async def set_deposit_amount_cents(self, deposit_id: int, amount_cents: int) -> None:
        """تعيين المبلغ المتحقق الفعلي على صف طابور القرار (F-9 — اعتماد
        approve_fixed_ask القائم يقيّد الفعلي بضغطة واحدة — شفاف للأدمن)."""
        async with self.db.get_session() as session:
            stmt = (update(PendingDeposit)
                    .where(PendingDeposit.id == int(deposit_id))
                    .values(amount_cents=int(amount_cents)))
            await session.execute(stmt)
            await session.commit()

    async def reject_deposit_system(self, deposit_id: int, reason: str) -> bool:
        """[POLICY:fail-closed] رفض نظامي (انتهاء صلاحية كريبتو D8 / مهمل
        النظافة 48س / استرداد كريبتو) — بلا أدمن، موثَّق كاملاً في AuditLog."""
        async with self.db.get_session() as session:
            stmt = (select(PendingDeposit)
                    .where(PendingDeposit.id == int(deposit_id))
                    .with_for_update())
            deposit = (await session.execute(stmt)).scalar_one_or_none()
            if not deposit or deposit.status != DepositStatus.PENDING:
                return False
            deposit.status = DepositStatus.REJECTED
            deposit.processed_at = _f.now()
            deposit.admin_message = str(reason)[:500]
            await self.db.add_audit_log(
                admin_id=None,
                action=("TSA_CRYPTO_EXPIRED" if "expired" in str(reason)
                        else "DEPOSIT_REJECTION"),
                target_type="DEPOSIT",
                target_id=str(deposit_id),
                details=f"رفض نظامي: {reason}",
                session=session,
            )
            await session.commit()
            return True

    async def mark_crypto_fields(self, deposit_id: int, track_id: str,
                                 crypto_address: str, expires_at,
                                 pay_amount_text: str) -> bool:
        """[16-4] بعد نجاح create_white_label: UPDATE الصف (جلسة قصيرة) بمعرف
        التتبع + العنوان + الصلاحية + المبلغ الدقيق من الرد (pay_amount)."""
        async with self.db.get_session() as session:
            stmt = (update(PendingDeposit)
                    .where(PendingDeposit.id == int(deposit_id))
                    .values(track_id=str(track_id)[:128],
                            crypto_address=str(crypto_address)[:128],
                            expires_at=expires_at,
                            raw_amount_text=str(pay_amount_text)[:32]))
            await session.execute(stmt)
            await session.commit()
            return True

    async def find_deposit_by_track_id(self, track_id: str) -> Optional[PendingDeposit]:
        """[D19] مفتاح بحث webhook الأساسي (فهرس idx_pending_deposits_track_id)."""
        async with self.db.get_session() as session:
            stmt = (select(PendingDeposit)
                    .where(PendingDeposit.track_id == str(track_id))
                    .limit(1))
            return (await session.execute(stmt)).scalar_one_or_none()

    async def find_deposit_by_order_id(self, order_id: str) -> Optional[PendingDeposit]:
        """[D19] مفتاح البحث الثانوي الاحتياطي (DEP-{id} — يُعاد حرفياً من TSA)."""
        async with self.db.get_session() as session:
            try:
                stmt = (select(PendingDeposit)
                        .where(PendingDeposit.id == int(order_id))
                        .limit(1))
                return (await session.execute(stmt)).scalar_one_or_none()
            except (TypeError, ValueError):
                return None

    async def list_pending_auto_deposits(
        self, min_age_seconds: int = 0, limit: int = 32,
        only_unverified: bool = False,
    ) -> List[PendingDeposit]:
        """[POLICY:fail-fast] طابور الإيداعات التلقائية المعلقة (اللوحة +
        reconcile) — قراءة عرض بلا قفل. only_unverified=بلا external_tx_id."""
        from datetime import datetime, timedelta, timezone

        async with self.db.get_session() as session:
            stmt = select(PendingDeposit).where(
                PendingDeposit.status == DepositStatus.PENDING,
                PendingDeposit.provider.like("tsa_%"))
            if only_unverified:
                stmt = stmt.where(PendingDeposit.external_tx_id.is_(None))
            if min_age_seconds > 0:
                cutoff = datetime.now(timezone.utc) - timedelta(seconds=min_age_seconds)
                stmt = stmt.where(PendingDeposit.created_at <= cutoff)
            stmt = stmt.order_by(PendingDeposit.id.asc()).limit(int(limit))
            return list((await session.execute(stmt)).scalars().all())

    async def count_pending_auto_deposits(self) -> int:
        """عدد الإيداعات التلقائية المعلقة (زر اللوحة + طابورها)."""
        from sqlalchemy import func as _f

        async with self.db.get_session() as session:
            stmt = (select(_f.count(PendingDeposit.id))
                    .where(PendingDeposit.status == DepositStatus.PENDING,
                           PendingDeposit.provider.like("tsa_%")))
            return int((await session.execute(stmt)).scalar() or 0)

    async def find_completed_deposit_by_tx(self, external_tx_id: str) -> bool:
        """[POLICY:fail-fast] Pre-flight (خريطة §5-ب): SELECT بلا قفل — هل أُكمل
        إيداع بهذا المرجع الخارجي سابقاً؟ (يمنع نداء API عبثاً — اختبار 13-1/9)."""
        async with self.db.get_session() as session:
            stmt = (select(PendingDeposit.id)
                    .where(PendingDeposit.external_tx_id == str(external_tx_id))
                    .limit(1))
            res = await session.execute(stmt)
            return res.scalar_one_or_none() is not None
