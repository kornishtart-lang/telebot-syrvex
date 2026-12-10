"""audit_repository.py — مستودع سجلات التدقيق والإعدادات العامة.

تم استخراجه من database/manager.py (God Class) في الجولة 5.
يحتوي على 4 دوال:
  - add_audit_log   (يقبل session=None لاستدعائه من داخل transactions أخرى)
  - get_audit_logs
  - get_setting     (إعدادات عامة — مُجمَّعة هنا لعدم وجود repo مستقل)
  - set_setting

VULN-6.6 (Phase 6): add_audit_log now computes prev_hash + row_hash at the
application layer so the chain is tamper-evident even on SQLite (which lacks
pgcrypto). When running on PostgreSQL, the DB-level trigger
(ops/db/migrations/0001_auditing.sql — merged from the retired phase6 pair)
ALSO computes the hash — the app-layer
value is overwritten by the trigger before INSERT, so the chain is consistent
either way.

ملاحظة: الإعدادات (get_setting/set_setting) وُضعت هنا لعدم وجود مستودع
مستقل لها ضمن الـ 7 المطلوبة. audit_repository هو الأنسب لأنه يتعامل مع
جداول "نظامية" (AuditLog, Setting) لا ترتبط بمجال أعمال محدد.
"""
import hashlib
import json
import logging
from typing import List, Any, Optional

from sqlalchemy import desc, func
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import AuditLog, Setting

logger = logging.getLogger(__name__)


def _compute_audit_row_hash(
    log_id: Optional[int],
    admin_id: Optional[int],
    action: str,
    target_type: Optional[str],
    target_id: Optional[str],
    details: Optional[str],
    created_at,
    prev_hash: Optional[str],
) -> str:
    """VULN-6.6: compute SHA-256 hex over canonical JSON of audit row contents.

    Mirrors the canonical_json construction in the audit-hash trigger
    (ops/db/migrations/0001_auditing.sql) so the app-layer hash matches the
    DB trigger hash (when both are computed).
    """
    canonical = json.dumps({
        "id": log_id,
        "admin_id": admin_id,
        "action": action,
        "target_type": target_type,
        "target_id": target_id,
        "details": details,
        "created_at": str(created_at) if created_at is not None else None,
        "prev_hash": prev_hash,
    }, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class AuditRepository:
    """مستودع سجلات التدقيق والإعدادات — يُفوِّض إليه DatabaseManager."""

    def __init__(self, db_manager):
        self.db = db_manager

    # ──────────────────── Audit Logs ────────────────────

    async def add_audit_log(self, admin_id: int, action: str, target_type: str = None, target_id: str = None, details: str = None, session: Optional[AsyncSession] = None):
        """إضافة سجل لعملية إدارية (Audit Log) لضمان الشفافية والمراقبة.

        VULN-6.6: Computes prev_hash (the row_hash of the most recent audit log)
        before INSERT so the hash chain is maintained at the application layer.
        On PostgreSQL, the DB trigger will recompute row_hash on INSERT, but the
        app-layer value provides a portable fallback for SQLite (tests/dev).
        """
        _session = session
        should_commit = False
        if _session is None:
            _session = self.db.AsyncSessionLocal()
            should_commit = True

        try:
            # VULN-6.6: Fetch previous row_hash for chain linkage
            prev_hash = None
            try:
                stmt_prev = (
                    select(AuditLog.row_hash)
                    .where(AuditLog.row_hash.isnot(None))
                    .order_by(desc(AuditLog.id))
                    .limit(1)
                )
                result_prev = await _session.execute(stmt_prev)
                row = result_prev.scalar_one_or_none()
                if row:
                    prev_hash = row
            except Exception as prev_err:
                # Don't fail the audit insert if we can't fetch prev_hash
                logger.warning(f"[MODULE] Could not fetch prev_hash: {prev_err}")
                prev_hash = None

            log = AuditLog(
                admin_id=int(admin_id) if admin_id is not None else None,
                action=str(action),
                target_type=str(target_type) if target_type else None,
                target_id=str(target_id) if target_id else None,
                details=str(details) if details else None,
                prev_hash=prev_hash,
                # row_hash computed below via flush + refresh; for SQLite (no
                # trigger) we compute it explicitly after id is assigned.
            )
            _session.add(log)
            # Flush to get the id and server_default created_at
            await _session.flush()

            # VULN-6.6: compute row_hash at app layer (covers SQLite / no-trigger case)
            try:
                row_hash = _compute_audit_row_hash(
                    log_id=log.id,
                    admin_id=log.admin_id,
                    action=log.action,
                    target_type=log.target_type,
                    target_id=log.target_id,
                    details=log.details,
                    created_at=log.created_at,
                    prev_hash=log.prev_hash,
                )
                # Update without triggering ORM "dirty" chain — set attribute directly
                # Note: on PostgreSQL the BEFORE INSERT trigger already set row_hash;
                # this UPDATE may be rejected by the immutability trigger. To avoid
                # that, we only UPDATE if row_hash is still NULL.
                from sqlalchemy import update
                upd = (
                    update(AuditLog)
                    .where(AuditLog.id == log.id)
                    .where(AuditLog.row_hash.is_(None))
                    .values(row_hash=row_hash)
                )
                await _session.execute(upd)
            except Exception as hash_err:
                logger.warning(f"[MODULE] Could not compute/set row_hash: {hash_err}")

            if should_commit:
                await _session.commit()
        except Exception:
            if should_commit:
                await _session.rollback()
            raise
        finally:
            if should_commit:
                await _session.close()

    async def get_audit_logs(self, limit: int = 20) -> List[AuditLog]:
        """جلب آخر العمليات الإدارية المسجلة"""
        async with self.db.get_session() as session:  #
            stmt = select(AuditLog).options(selectinload(AuditLog.admin)).order_by(desc(AuditLog.created_at)).limit(limit)
            result = await session.execute(stmt)
            return result.scalars().all()

    async def get_audit_logs_page(
        self, page: int, page_size: int = 20
    ) -> tuple[List[AuditLog], int]:
        """[P3-V2 / AD-3] صفحة من سجل التدقيق + الإجمالي (ترقيم 20/صفحة).

        الصفحة 0 = الأحدث؛ إجمالي السجلات يُعاد ثانياً لحساب عدد الصفحات.
        """
        async with self.db.get_session() as session:
            total = (await session.execute(
                select(func.count(AuditLog.id)))).scalar() or 0
            stmt = (
                select(AuditLog)
                .options(selectinload(AuditLog.admin))
                .order_by(desc(AuditLog.created_at))
                .offset(max(page, 0) * page_size)
                .limit(page_size)
            )
            rows = (await session.execute(stmt)).scalars().all()
            return rows, int(total)

    # ──────────────────── Settings ────────────────────
    # (مُجمَّعة هنا لعدم وجود repo مستقل ضمن الـ 7 المطلوبة)

    async def get_setting(self, key: str, default: Any = None) -> Any:
        """جلب قيمة إعداد معين من جدول الإعدادات"""
        async with self.db.get_session() as session:  # 
            stmt = select(Setting).where(Setting.key == key)
            result = await session.execute(stmt)
            setting = result.scalar_one_or_none()
            return setting.value if setting else default

    async def set_setting(self, key: str, value: str, session: Optional[AsyncSession] = None):
        """إضافة أو تحديث إعداد في النظام.

        تم إصلاح سباق TOCTOU على المفاتيح الجديدة.
        الكود القديم كان: SELECT → if found UPDATE; else INSERT. استدعاءان متزامنان
        لمفتاح جديد كلاهما يرى None → كلاهما INSERT → الثاني يفشل بـ IntegrityError.
        الآن نستخدم ON CONFLICT DO UPDATE (PostgreSQL) أو fallback إلى SELECT-then-UPDATE
        (SQLite/غيرها) — atomic وخالي من السباق.

        يدعم الآن session خارجي. هذا يُتيح
        لـ settings_service.set_setting تنفيذ الإعداد + audit log في معاملة واحدة.

        Args:
            key: مفتاح الإعداد.
            value: قيمة الإعداد.
            session: session خارجي (اختياري). لو None، نفتح واحداً جديداً ونُcommit.
                    لو مُمرَّر، نُنفِّذ العملية بدونه commit (المُستدعي مسؤول).
        """
        from datetime import datetime, timezone

        # [VULN-13.3] اكتشاف الـ dialect مرة واحدة من engine الـ db_manager.
        # هذا يُجنِّبنا trial-and-error الذي قد يُترك الـ session في حالة خطأ.
        dialect_name = "unknown"
        try:
            dialect_name = self.db.engine.dialect.name
        except Exception:
            pass

        now = datetime.now(timezone.utc)

        async def _upsert_pg(_session: AsyncSession):
            # PostgreSQL: INSERT ... ON CONFLICT (key) DO UPDATE — atomic, race-free.
            # Setting.key هو PK (implicit UNIQUE) — ON CONFLICT (key) يعمل بدون
            # constraint إضافي.
            from sqlalchemy.dialects.postgresql import insert as pg_insert
            stmt = pg_insert(Setting).values(
                key=key, value=value, updated_at=now,
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=[Setting.key],
                set_={"value": stmt.excluded.value, "updated_at": stmt.excluded.updated_at},
            )
            await _session.execute(stmt)

        async def _upsert_portable(_session: AsyncSession):
            # SQLite / غيرها: SELECT-then-UPDATE/INSERT مع savepoint لمعالجة السباق.
            # نستخدم begin_nested() (SAVEPOINT) لعزل محاولة INSERT — لو فشلت بسبب
            # سباق (IntegrityError)، الـ savepoint يُلغى بدون تأثير على المعاملة
            # الخارجية، ثم نُجري UPDATE بدلاً من ذلك.
            from sqlalchemy import update as sa_update
            existing = await _session.execute(
                select(Setting).where(Setting.key == key)
            )
            setting = existing.scalar_one_or_none()
            if setting:
                setting.value = value
                setting.updated_at = now
            else:
                try:
                    async with _session.begin_nested():
                        _session.add(Setting(key=key, value=value, updated_at=now))
                    # begin_nested يُcommit (release savepoint) عند النجاح.
                except Exception:
                    # سباق: مفتاح آخر أُدرج بين SELECT و INSERT. نُجري UPDATE.
                    # الـ savepoint rollback ضمن begin_nested يُحمي الـ session.
                    await _session.execute(
                        sa_update(Setting)
                        .where(Setting.key == key)
                        .values(value=value, updated_at=now)
                    )

        if session is not None:
            # [VULN-13.2] session خارجي — لا نُcommit (المُستدعي مسؤول).
            if dialect_name == "postgresql":
                await _upsert_pg(session)
            else:
                await _upsert_portable(session)
        else:
            async with self.db.get_session() as new_session:
                if dialect_name == "postgresql":
                    await _upsert_pg(new_session)
                else:
                    await _upsert_portable(new_session)
                await new_session.commit()

