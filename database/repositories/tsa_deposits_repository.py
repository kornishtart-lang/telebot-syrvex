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


def extract_tx_from_marker(admin_message: Optional[str]) -> str:
    """[TH-1-FIX] رقم العملية الحقيقي من علامة القناة إن وُجدت — يُستخدم
    عند اعتماد/رفض الأدمن لتسجيله في ``external_tx_id`` فتبصر حماية
    الازدواج (``find_completed_deposit_by_tx``) المسار الإداري (كانت عمياء
    حرفياً: المسار الإداري لا يسجل المرجع قط → اعتماد TSAV ثم إعادة
    تقديم نفس العملية كان يقيّد الرصيد مرتين، ورفض الأدمن كان يُتجاوز
    بإعادة التقديم — برهانا D/F1).

    الصيغ المدعومة حرفياً كما تكتبها الجولة الحية:
      * ``TXTRY|{tx}``            → tx
      * ``TXTRY|{tx}|NF{n}``      → tx ([V20-P5/D-5] العلامة امتدت بعدّاد
        الإخفاقات — التحليل يصير ``split("|")[1]`` فيترك NF بموضعه الثالث)
      * ``TSAV|{reason}|{detail}|{tx}`` → tx (parts[3])
      * ``UNDERPAID|{code}|{detail}|{tx}`` → tx (parts[3]) — [V19/PHASE_2/D-5]:
        صفوف «أقل من الحد الأدنى التلقائي» تحمل رقم العملية في موضع رابع
        (نفس ترتيب TSAV) حتى يبصره ``extract_tx_from_marker`` عند حسم
        الأدمن — كان سيثبت NULL فيسجل رصيدين لنفس العملية (B-2 عائد).
    علامات بلا رقم عملية (بلا علامة/أبجدية أخرى) → "" (سلوك توافقي —
    الإيداع اليدوي البحت بلا مرجع كما كان)."""
    marker = str(admin_message or "").strip()
    if marker.startswith("TXTRY|"):
        # [V20-P5/D-5] الحقل الثاني حصراً — العلامة ذات القطعتين والثلاث
        # (NF) تُعطيان الرقم نفسه في كليهما.
        parts = marker.split("|")
        return (parts[1].strip()[:64] if len(parts) >= 2 else "")
    if marker.startswith(("TSAV|", "UNDERPAID|")):
        parts = marker.split("|")
        if len(parts) > 3:
            return parts[3].strip()[:64]
    return ""


class TsaDepositsRepository:
    """مستودع صفوف الإيداع التلقائي المساعدة — يُفوِّض إليه DatabaseManager."""

    def __init__(self, db_manager):
        self.db = db_manager

    async def get_or_create_auto_deposit(
        self, user_id: int, provider: str, amount_cents: int,
        method_name: str, currency: str, raw_amount_text: str,
        provider_gsm: Optional[str] = None,
        fx_rate_pinned: Optional[str] = None,
    ) -> PendingDeposit:
        """[POLICY:fail-fast] [D6] صف PENDING واحد نشط لكل مستخدم/مزوّد يُعاد
        استخدامه ويُحدَّث حتى يكتمل (لا عمليات مخفية عن الأدمن).

        [TH-4-FIX] ``provider_gsm``: حساب سيريتيل المختار للتناوب عند بدء
        الرحلة — **يُحفظ على الصف** (كان في FSM حصراً فكانت المصالحة وزر
        إعادة التحقق تتحققان على الحساب الرئيسي لا الحساب الذي دفع فيه
        الزبون فعلاً → إيداعات حسابات الأصدقاء تبقى معلقة 48س ثم تُرفض —
        برهان E).

        [V19/PHASE_2/D-4] ``fx_rate_pinned``: سعر ل.س/$ لحظة إدخال المبلغ —
        يُخزَّن على الصف ليُستخدم عند الائتمان خلال نافذة الرحلة بدل سعر
        لحظة التحقق (انزياح السعر كان يولّد إشعار mismatch كاذباً — B-3a).
        None = لا تغيير (R13: المتصل القائم يبقى كما هو)؛ لا يُفرَّغ أبداً
        بقيمة NULL صريحة إن مرره المتصل مرة (تحديثه فقط عند قيمة)."""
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
                if fx_rate_pinned:
                    deposit.fx_rate_pinned = str(fx_rate_pinned)[:32]
                session.add(deposit)
            deposit.amount_cents = int(amount_cents)
            deposit.currency = str(currency)[:16] if currency else None
            deposit.raw_amount_text = str(raw_amount_text)[:32] if raw_amount_text else None
            if provider_gsm:
                deposit.provider_gsm = str(provider_gsm)[:32]
            if fx_rate_pinned:
                deposit.fx_rate_pinned = str(fx_rate_pinned)[:32]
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

    async def mark_deposit_txtry(self, deposit_id: int, tx: str) -> None:
        """[V20-P5/D-5 — O-7] وسم TXTRY **قبل** نداء التحقق مع حفظ عدّاد
        NF القائم (إعادة تقديم نفس الرقم — أو رقم آخر داخل الرحلة — لا
        تصفّر عدّاد إخفاقات الصف: عدّاد موحّد للصف من الزبون أو المصالحة،
        جذر بلاغ الميدان A7) · علامة بلا NF (قطعتان) تبقى كما هي — تُعدّ
        1 عند أول فشل قادم (توافق خلفي D-5)."""
        tx_clean = str(tx or "")[:64]
        async with self.db.get_session() as session:
            stmt = select(PendingDeposit).where(
                PendingDeposit.id == int(deposit_id))
            deposit = (await session.execute(stmt)).scalar_one_or_none()
            if deposit is None:
                return
            marker = str(getattr(deposit, "admin_message", None) or "")
            nf = ""
            if marker.startswith("TXTRY|"):
                parts = marker.split("|")
                if len(parts) >= 3 and parts[2].startswith("NF"):
                    nf = parts[2]
            new_marker = f"TXTRY|{tx_clean}" + (f"|{nf}" if nf else "")
            deposit.admin_message = new_marker[:500]
            await session.commit()

    async def bump_txtry_not_found(self, deposit_id: int, tx: str) -> int:
        """[V20-P5/D-5·D-6 — O-7] عدّاد إخفاقات find_tx الصريحة الموحّد على
        الصف: يقرأ علامة TXTRY الحالية ويكتب ``TXTRY|{tx}|NF{n+1}`` ويعيد
        n+1 (المصدر عند بلوغ ``TSA_NOT_FOUND_TRIES`` يُغلق الصف
        ``tsa_not_found_3x`` — من أي مسار، زبون حي أو مصالحة).

        قواعد العد (D-5 — عدّاد يطابق عرف الزبون «3 محاولات»):
          * علامة ثلاثية ``NF{n}`` → n+1 (عدّاد الصف مستمر أياً كان الرقم
            الأخير — عدّاد صف لا رقم).
          * علامة ذات قطعتين/بلا علامة → 0 إخفاق مسجَّل، فأول bump يسجّل
            الإخفاق الأول ويعيد 1 («بلا n = تُعدّ 1 عند أول فشل قادم») —
            المحاولة الحية نفسها هي الأولى فلا تُعدّ مرتين.
          * صف غير موجود → 0 (مسار آمن للمعاودة)."""
        tx_clean = str(tx or "")[:64]
        async with self.db.get_session() as session:
            stmt = select(PendingDeposit).where(
                PendingDeposit.id == int(deposit_id))
            deposit = (await session.execute(stmt)).scalar_one_or_none()
            if deposit is None:
                return 0
            marker = str(getattr(deposit, "admin_message", None) or "")
            n = 0
            if marker.startswith("TXTRY|"):
                parts = marker.split("|")
                if len(parts) >= 3 and parts[2].startswith("NF"):
                    try:
                        n = int(parts[2][2:])
                    except (ValueError, IndexError):
                        n = 0
            deposit.admin_message = f"TXTRY|{tx_clean}|NF{n + 1}"[:500]
            await session.commit()
            return n + 1

    async def set_deposit_amount_cents(self, deposit_id: int, amount_cents: int) -> None:
        """تعيين المبلغ المتحقق الفعلي على صف طابور القرار (F-9 — اعتماد
        approve_fixed_ask القائم يقيّد الفعلي بضغطة واحدة — شفاف للأدمن)."""
        async with self.db.get_session() as session:
            stmt = (update(PendingDeposit)
                    .where(PendingDeposit.id == int(deposit_id))
                    .values(amount_cents=int(amount_cents)))
            await session.execute(stmt)
            await session.commit()

    async def set_deposit_provider_gsm(self, deposit_id: int, gsm: str) -> None:
        """[V21.3/D-1 — O-1] تسجيل الحساب الذي قبض المال فعلاً على الصف:
        البحث مروح على كل حسابات سيريتيل المؤهلة (الزبون حوّل لأي كود) —
        هذا الحقل يخبر الأدمن أيّ رقم من أرقام المتجر قبض الإيداع. أفضل
        جهد: فشل التسجيل لا يوقف القيد المالي (يستدعيه verify_and_credit
        داخل try)."""
        gsm = str(gsm or "").strip()
        if not gsm:
            return
        async with self.db.get_session() as session:
            stmt = (update(PendingDeposit)
                    .where(PendingDeposit.id == int(deposit_id))
                    .values(provider_gsm=gsm))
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

    # [V18/PHASE_5/0017] mark_crypto_fields حُذفت مع عمودي white-label

    # [V18/PHASE_5/0017] find_deposit_by_track_id حُذفت مع عمودي white-label

    # [V18/PHASE_5/0017] find_deposit_by_order_id حُذفت مع عمودي white-label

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

    # ── [V19/PHASE_3/D-6] دورة حياة الصف الوهمي ──────────────────────────

    _PROTECTED_MARKERS = ("TXTRY|", "TSAV|", "UNDERPAID|", "AMBIG|")

    async def close_auto_deposit_journey(
        self, user_id: int, provider: Optional[str], reason: str,
    ) -> int:
        """[V19/PHASE_3/D-6 — O-6] إغلاق رحلات الإيداع المهجورة نظامياً.

        يُغلق (REJECTED) صفوف PENDING **بلا علامة** (admin_message فارغ —
        رحلة أدخل صاحبها المبلغ ثم غادر بلا دفع) لمستخدم/مزوّد. لا يُمسّ
        أبداً صفوف TXTRY (المصالحة مالكة إياه — عقد V14) ولا صفوف القرار
        TSAV/UNDERPAID/AMBIG (حسم مالي معلق بيد الأدمن).

        السبب يُخزَّن في admin_message بصيغة ``abandoned|{reason}`` (لا يتصادم
        مع عائلات العلامات المحمية — يبدأ بـ"abandoned|") + AuditLog
        (DEPOSIT_JOURNEY_CLOSED, admin_id=None — نظامي).

        يُستدعى من: زر الإلغاء · أمر أثناء الرحلة (fsm_command_escape) ·
        تغيير الطريقة (deposit_step1) · مهمة النظافة hygiene_journeys
        (abandoned_ttl — عمر >30 دقيقة).

        يعود بعدد الصفوف المغلقة (0 = لا شيء مؤهل — مسار آمن للمعاودة)."""
        marker_filter = str(reason or "journey_exit")[:64]
        async with self.db.get_session() as session:
            stmt = select(PendingDeposit).where(
                PendingDeposit.user_id == int(user_id),
                PendingDeposit.status == DepositStatus.PENDING,
                PendingDeposit.provider.like("tsa_%"))
            if provider:
                stmt = stmt.where(PendingDeposit.provider == str(provider)[:32])
            rows = list((await session.execute(stmt)).scalars().all())
            closed = 0
            for row in rows:
                marker = str(getattr(row, "admin_message", None) or "").strip()
                if marker and marker.startswith(self._PROTECTED_MARKERS):
                    continue  # محمي: مصالحة/قرار — لا يُغلق من قنوات الرحلة
                if marker and not marker.startswith("abandoned|"):
                    # نص غير معروف على صف قائم — لا نمسّه (فشل مغلق بالمال)
                    continue
                if row.status != DepositStatus.PENDING:
                    continue
                row.status = DepositStatus.REJECTED
                row.processed_at = _f.now()
                row.admin_message = f"abandoned|{marker_filter}"[:500]
                closed += 1
            if closed:
                await self.db.add_audit_log(
                    admin_id=None,
                    action="DEPOSIT_JOURNEY_CLOSED",
                    target_type="DEPOSIT",
                    target_id=f"user:{int(user_id)}",
                    details=(f"إغلاق نظامي لرحلة مهجورة: {marker_filter} "
                             f"({closed} صفاً — لم يُحرَّك مال)"),
                    session=session,
                )
                await session.commit()
            return closed

    async def list_abandoned_journeys(self, older_than_minutes: int = 30) -> list:
        """[V19/PHASE_3/D-6] صفوف رحلة بلا علامة عمرها > كذا — تُغلق
        نظامياً ``abandoned_ttl`` (مهمة hygiene_journeys كل 5 دقائق)."""
        from datetime import datetime, timedelta, timezone

        cutoff = datetime.now(timezone.utc) - timedelta(
            minutes=int(older_than_minutes))
        async with self.db.get_session() as session:
            stmt = select(PendingDeposit).where(
                PendingDeposit.status == DepositStatus.PENDING,
                PendingDeposit.provider.like("tsa_%"))
            rows = list((await session.execute(stmt)).scalars().all())
            out = []
            for row in rows:
                marker = str(getattr(row, "admin_message", None) or "").strip()
                if marker:
                    continue  # بلا علامة حصراً (O-6)
                created = getattr(row, "created_at", None)
                if created is None:
                    continue
                if created.tzinfo is None:
                    created = created.replace(tzinfo=timezone.utc)
                if created <= cutoff:
                    out.append(row)
            return out

    async def recent_completed_for_double_check(
        self, user_id: int, provider: str, exclude_deposit_id: int,
        within_minutes: int = 10,
    ) -> list:
        """[V19/PHASE_5/D-13 — O-5 «التحويل المزدوج»] صفوف COMPLETED حديثة
        لنفس المستخدم/المزوّد خلال النافذة — يقرؤها كاشف التحويل المزدوج
        لإرفاق إشعار لطيف بالإيصال (لا منع — المال مال الزبون؛ الشفافية)."""
        from datetime import datetime, timedelta, timezone

        cutoff = datetime.now(timezone.utc) - timedelta(
            minutes=int(within_minutes))
        async with self.db.get_session() as session:
            stmt = (select(PendingDeposit)
                    .where(PendingDeposit.user_id == int(user_id),
                           PendingDeposit.provider == str(provider)[:32],
                           PendingDeposit.status == DepositStatus.COMPLETED,
                           PendingDeposit.id != int(exclude_deposit_id))
                    .order_by(PendingDeposit.id.desc()).limit(10))
            rows = list((await session.execute(stmt)).scalars().all())
            out = []
            for row in rows:
                processed = getattr(row, "processed_at", None)
                if processed is None:
                    processed = getattr(row, "created_at", None)
                if processed is None:
                    continue
                if processed.tzinfo is None:
                    processed = processed.replace(tzinfo=timezone.utc)
                if processed >= cutoff:
                    out.append(row)
            return out
