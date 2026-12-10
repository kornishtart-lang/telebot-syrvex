"""tests/proxy/test_phase13_cross_cutting.py — Phase 13 Cross-Cutting Concerns tests. Tests the 9 cross-cutting vulnerab..."""
from __future__ import annotations

import asyncio
import os
import sys
from datetime import datetime, timezone, timedelta

import pytest
from unittest.mock import AsyncMock, MagicMock

BOT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if BOT_ROOT not in sys.path:
    sys.path.insert(0, BOT_ROOT)

# VULN-13.1 (CRIT-012): bulk_create_financial_logs rollback + re-raise
class TestVuln13_1_BulkCreateFinancialLogsRollback:
    """bulk_create_financial_logs must rollback + re-raise."""
    async def test_bulk_create_raises_on_failure_with_session(self):
        """Functional: with a broken session, bulk_create raises (not returns 0)."""
        from services.wallet_service import WalletService

        # Create a mock session that raises on flush
        broken_session = AsyncMock()
        broken_session.add = MagicMock()  # add() is sync
        broken_session.flush = AsyncMock(side_effect=Exception("IntegrityError simulation"))
        broken_session.rollback = AsyncMock()

        logs = [
            {"user_id": 123, "amount": 100, "balance_before": 1000,
             "balance_after": 1100, "type": "DEPOSIT"},
        ]
        # Must raise, not return 0
        with pytest.raises(Exception, match="IntegrityError simulation"):
            await WalletService.bulk_create_financial_logs(logs, session=broken_session)

        # Rollback must have been called
        broken_session.rollback.assert_awaited()

    async def test_bulk_create_raises_on_failure_without_session(self):
        """Functional: with session=None and a broken DB, bulk_create raises."""
        from services.wallet_service import WalletService
        from database.manager import db_manager

        logs = [
            {"user_id": 123, "amount": 100, "balance_before": 1000,
             "balance_after": 1100, "type": "DEPOSIT"},
        ]
        # Patch get_session to raise
        original_get_session = db_manager.get_session
        try:
            @db_manager.get_session.register if hasattr(db_manager.get_session, 'register') else lambda f: f
            async def _broken_get_session():
                raise Exception("DB connection failed")
            # Simpler: just patch with a context manager that raises
            from contextlib import asynccontextmanager
            @asynccontextmanager
            async def broken_session_cm():
                raise Exception("DB connection failed")
                yield  # never reached
            db_manager.get_session = broken_session_cm

            with pytest.raises(Exception, match="DB connection failed"):
                await WalletService.bulk_create_financial_logs(logs)
        finally:
            db_manager.get_session = original_get_session

    async def test_bulk_create_empty_list_returns_zero(self):
        """Edge case: empty logs list returns 0 without error."""
        from services.wallet_service import WalletService
        result = await WalletService.bulk_create_financial_logs([])
        assert result == 0

# VULN-13.2 (HIGH-016): set_setting atomic (setting + audit log in one tx)
class TestVuln13_2_SetSettingAtomic:
    """set_setting must be atomic with audit log."""
    async def test_set_setting_atomic_with_real_db(self):
        """Functional: set_setting writes both setting and audit log atomically."""
        from services.settings_service import settings_service
        from database.manager import db_manager
        from database.models import Setting, AuditLog, User
        from database.constants import UserRole

        # Create a super admin user (required for audit log FK)
        admin_id = 99999913
        async with db_manager.get_session() as session:
            user = User(
                telegram_id=admin_id,
                username="test_admin_13",
                role=UserRole.SUPER_ADMIN,
            )
            session.add(user)
            await session.commit()

        try:
            # Call set_setting with admin_id
            result = await settings_service.set_setting("test_key_13", "test_value_13", admin_id=admin_id)
            assert result is True, "set_setting must return True on success"

            # Verify setting was written
            val = await settings_service.get_setting("test_key_13")
            assert val == "test_value_13", f"Setting value mismatch: {val}"

            # Verify audit log was written
            async with db_manager.get_session() as session:
                from sqlalchemy.future import select
                stmt = select(AuditLog).where(AuditLog.action == "UPDATE_SETTING").order_by(AuditLog.id.desc()).limit(1)
                result_q = await session.execute(stmt)
                audit = result_q.scalar_one_or_none()
                assert audit is not None, "Audit log must be written"
                assert audit.admin_id == admin_id, "Audit log admin_id mismatch"
                assert "test_key_13" in (audit.target_id or ""), "Audit log target_id must contain the key"
        finally:
            # Cleanup
            async with db_manager.get_session() as session:
                from sqlalchemy import delete
                await session.execute(delete(AuditLog).where(AuditLog.admin_id == admin_id))
                await session.execute(delete(Setting).where(Setting.key == "test_key_13"))
                await session.execute(delete(User).where(User.telegram_id == admin_id))
                await session.commit()

# VULN-13.3 (HIGH-017): set_setting ON CONFLICT (no TOCTOU on new keys)
class TestVuln13_3_SetSettingOnConflict:
    """set_setting must use ON CONFLICT or savepoint."""
    async def test_concurrent_set_setting_new_key_no_error(self):
        """Functional: concurrent set_setting on a NEW key doesn't raise IntegrityError."""
        from database.repositories.audit_repository import AuditRepository
        from database.manager import db_manager

        repo = AuditRepository(db_manager)
        key = "concurrent_test_key_13"

        # Clean up if exists from prior runs
        from database.models import Setting
        async with db_manager.get_session() as session:
            from sqlalchemy import delete
            await session.execute(delete(Setting).where(Setting.key == key))
            await session.commit()

        # Launch 5 concurrent set_setting calls on the same NEW key
        # On SQLite (serialized), this won't truly race, but it verifies no error.
        # On PostgreSQL, this would have triggered IntegrityError before the fix.
        results = await asyncio.gather(
            repo.set_setting(key, "value_1"),
            repo.set_setting(key, "value_2"),
            repo.set_setting(key, "value_3"),
            repo.set_setting(key, "value_4"),
            repo.set_setting(key, "value_5"),
            return_exceptions=True,
        )
        # None should raise
        for r in results:
            assert not isinstance(r, Exception), f"Concurrent set_setting raised: {r}"

        # Verify exactly one row exists with one of the values
        async with db_manager.get_session() as session:
            from sqlalchemy.future import select
            stmt = select(Setting).where(Setting.key == key)
            result = await session.execute(stmt)
            setting = result.scalar_one_or_none()
            assert setting is not None, "Setting must exist after concurrent writes"
            assert setting.value in ("value_1", "value_2", "value_3", "value_4", "value_5"), (
                f"Setting value must be one of the concurrent values, got: {setting.value}"
            )

        # Cleanup
        async with db_manager.get_session() as session:
            from sqlalchemy import delete
            await session.execute(delete(Setting).where(Setting.key == key))
            await session.commit()

# VULN-13.4 (HIGH-018): demote_user SUPER_ADMIN protection (verify Phase 8)
# VULN-13.5 (VULN-069): IdempotencyGuard DEFAULT_TTL=600
class TestVuln13_5_IdempotencyTTL600:
    """IdempotencyGuard DEFAULT_TTL_SECONDS must be 600."""
    def test_import_default_ttl_is_600(self):
        """Functional: import DEFAULT_TTL_SECONDS and check value."""
        from utils.idempotency import DEFAULT_TTL_SECONDS
        assert DEFAULT_TTL_SECONDS == 600, (
            f"DEFAULT_TTL_SECONDS must be 600, got {DEFAULT_TTL_SECONDS}"
        )

    async def test_guard_default_ttl_is_600(self, fake_redis):
        """Functional: IdempotencyGuard uses TTL=600 by default."""
        from utils.idempotency import IdempotencyGuard
        guard = IdempotencyGuard(fake_redis)
        assert guard._ttl == 600, f"Expected ttl=600, got {guard._ttl}"

# VULN-13.6 (VULN-070): IdempotencyGuard.extend method
class TestVuln13_6_IdempotencyExtendMethod:
    """IdempotencyGuard must have extend() method."""
    async def test_extend_existing_guard(self, fake_redis):
        """Functional: extend() returns True for an existing guard."""
        from utils.idempotency import IdempotencyGuard
        guard = IdempotencyGuard(fake_redis)
        # Acquire a guard
        acquired = await guard.acquire(order_id=1, user_id=100, action="test_extend")
        assert acquired is True
        # Extend it
        extended = await guard.extend(order_id=1, user_id=100, action="test_extend", additional_ttl=120)
        assert extended is True, "extend() must return True for existing guard"

    async def test_extend_nonexistent_guard(self, fake_redis):
        """Functional: extend() returns False for a non-existent guard."""
        from utils.idempotency import IdempotencyGuard
        guard = IdempotencyGuard(fake_redis)
        # Don't acquire — try to extend a non-existent guard
        extended = await guard.extend(order_id=999, user_id=999, action="nonexistent")
        assert extended is False, "extend() must return False for non-existent guard"

    async def test_extend_none_redis(self):
        """Functional: extend() returns False when Redis is None."""
        from utils.idempotency import IdempotencyGuard
        guard = IdempotencyGuard(None)
        extended = await guard.extend(order_id=1, user_id=1, action="test")
        assert extended is False, "extend() must return False when Redis is None"

    async def test_extend_updates_ttl(self, fake_redis):
        """Functional: extend() updates the TTL in Redis. Note: extend() sets the TTL to additional_ttl (Redis EXPIRE semantics)..."""
        from utils.idempotency import IdempotencyGuard
        guard = IdempotencyGuard(fake_redis)
        await guard.acquire(order_id=2, user_id=200, action="test_ttl_update")
        # Get original TTL (should be ~600s in the future, the DEFAULT_TTL_SECONDS)
        key = guard._build_key(2, 200, "test_ttl_update")
        original_ttl = fake_redis._ttls[key]
        # Extend with additional_ttl=900 (15 min) — larger than original 600s
        await guard.extend(2, 200, "test_ttl_update", additional_ttl=900)
        # New TTL should reflect the additional_ttl (now + 900s)
        new_ttl = fake_redis._ttls[key]
        now = datetime.now(timezone.utc)
        # New TTL should be ~900s in the future
        expected_min = now + timedelta(seconds=899)
        expected_max = now + timedelta(seconds=901)
        assert expected_min < new_ttl < expected_max, (
            f"extend() must set TTL to ~900s, got new_ttl={new_ttl}, "
            f"expected range=[{expected_min}, {expected_max}]"
        )
        assert new_ttl > original_ttl, (
            f"extend(900) should push TTL later than original 600s: "
            f"original={original_ttl}, new={new_ttl}"
        )

# VULN-13.7 (VULN-121): AuditLog indexes on created_at, admin_id
class TestVuln13_7_AuditLogIndexes:
    """AuditLog must have indexes on created_at, admin_id."""
    def test_model_has_table_args(self):
        """Functional: AuditLog.__table_args__ contains the indexes."""
        from database.models import AuditLog
        assert AuditLog.__table_args__ is not None, "AuditLog must have __table_args__"
        index_names = [idx.name for idx in AuditLog.__table_args__ if hasattr(idx, 'name')]
        assert "ix_auditlog_created_at" in index_names, (
            f"ix_auditlog_created_at must be in __table_args__, got: {index_names}"
        )
        assert "ix_auditlog_admin_id" in index_names, (
            f"ix_auditlog_admin_id must be in __table_args__, got: {index_names}"
        )
# VULN-13.8 (VULN-122): FinancialLog indexes on (user_id, created_at), type
class TestVuln13_8_FinancialLogIndexes:
    """FinancialLog must have indexes."""
    def test_model_has_table_args(self):
        """Functional: FinancialLog.__table_args__ contains the indexes."""
        from database.models import FinancialLog
        assert FinancialLog.__table_args__ is not None, "FinancialLog must have __table_args__"
        index_names = [idx.name for idx in FinancialLog.__table_args__ if hasattr(idx, 'name')]
        assert "ix_financiallog_user_id_created_at" in index_names, (
            f"ix_financiallog_user_id_created_at must be in __table_args__, got: {index_names}"
        )
        assert "ix_financiallog_type" in index_names, (
            f"ix_financiallog_type must be in __table_args__, got: {index_names}"
        )
# VULN-13.9 (VULN-123): FinancialLogType enum (type-safe FinancialLog.type)
class TestVuln13_9_FinancialLogTypeEnum:
    """FinancialLog.type must use Enum(FinancialLogType)."""
    def test_enum_has_all_used_values(self):
        """Functional: FinancialLogType includes all values used in the codebase."""
        from database.models import FinancialLogType
        # These are all the type values found by auditing the codebase
        expected_values = {
            "DEPOSIT", "DEPOSIT_APPROVED", "PURCHASE", "CART_PURCHASE",
            "REFUND", "COMMISSION", "REFERRAL_COMMISSION", "REFERRAL_SIGNUP_BONUS",
            "SIGNUP_BONUS", "REFERRAL_DEPOSIT_COMMISSION", "COMMISSION_CLAWBACK",
            "WITHDRAWAL", "ADMIN_ADJUST", "ADJUSTMENT",
        }
        actual_values = {e.value for e in FinancialLogType}
        missing = expected_values - actual_values
        assert not missing, (
            f"FinancialLogType missing values used in codebase: {missing}"
        )

    def test_enum_inherits_str(self):
        """Functional: FinancialLogType inherits (str, enum.Enum) for backward compat."""
        from database.models import FinancialLogType
        # str inheritance ensures string coercion works (e.g., type="REFUND")
        assert issubclass(FinancialLogType, str), (
            "FinancialLogType must inherit from str for backward compatibility (VULN-13.9)"
        )
        # Verify string value access
        assert FinancialLogType.REFUND == "REFUND"
        assert FinancialLogType.PURCHASE == "PURCHASE"
    async def test_financiallog_accepts_string_type(self):
        """Functional: FinancialLog accepts string type values (backward compat)."""
        from database.models import FinancialLog, FinancialLogType
        # Creating with a string should work (SQLAlchemy coerces to enum)
        log = FinancialLog(
            user_id=123456,
            amount=100,
            balance_before=1000,
            balance_after=1100,
            type="DEPOSIT",  # string, not enum member
        )
        # The string should be coerced
        assert log.type in ("DEPOSIT", FinancialLogType.DEPOSIT)

    async def test_financiallog_accepts_enum_type(self):
        """Functional: FinancialLog accepts FinancialLogType enum member."""
        from database.models import FinancialLog, FinancialLogType
        log = FinancialLog(
            user_id=123456,
            amount=100,
            balance_before=1000,
            balance_after=1100,
            type=FinancialLogType.REFUND,
        )
        assert log.type == FinancialLogType.REFUND
        assert log.type == "REFUND"  # str inheritance

# Deliverables verification
