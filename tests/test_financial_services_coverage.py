"""Behavioral coverage tests for financial `services/`.

Target services (Task ID: 7b):
  - permission_service      (RBAC matrix + callback→permission map)
  - user_service             (_escape_like LIKE-injection guard, VULN-4.7)
  - wallet_service           (update_balance atomic deduct / insufficient / unknown-user)
  - broadcast_service        (length / concurrency constants)
  - audit_service            (log_admin_data_access wraps db_manager.add_audit_log, VULN-4.11)
  - settings_service         (get/set_setting round-trip + default fallback)
  - referral_service         (clawback_commission_on_order callable, VULN-2.10)

[V18/PHASE_9] قائمة الوحدات المالية بعد V18 (تحديث قائمة الخطة):
  * محذوفة مع ميزاتها: payout_service (السحب — O-1) · tsa_webhook
    (الويبهوك — D-7) · white-label crypto mixin.
  * مدخلة: services/payments/* (الطبقة المحايدة D-3) · recharge_categories
    · recharge_queue — تغطيتها السلوكية العميقة في tests/payments/ (150+
    حارساً) وهنا حارس بنيوي يؤكد سلامة الخريطة.

The autouse `setup_test_env` fixture (from the root conftest.py) rebuilds a
fresh SQLite schema for every test, so each test starts with an empty DB.
"""

from __future__ import annotations

import pytest
from unittest.mock import AsyncMock, patch

# ── Service singletons / module-level helpers ─────────────────────────────────
from services.wallet_service import wallet_service
from services.broadcast_service import (
    BROADCAST_MAX_LENGTH,
    BROADCAST_CONCURRENCY,
    BROADCAST_CAPTION_MAX_LENGTH,
)
from services import (
    audit_service as audit_service_module,
    referral_service,
)
from services.permission_service import permission_service as perm
from services.user_service import _escape_like
from services.audit_service import audit_service as audit_svc
from services.settings_service import settings_service as settings_svc
from services.referral_service import referral_service as referral_svc

# ── Domain models / constants ─────────────────────────────────────────────────
from database.constants import UserRole
from database.models import User
from database.manager import db_manager


# ─────────────────────────────────────────────────────────────────────────────
# Helper: insert a User row directly (avoids the conftest add_user
# `referred_by=None` TypeError that the worklog (Task 5b) documents).
# ─────────────────────────────────────────────────────────────────────────────
async def _add_user(
    *,
    telegram_id: int,
    username: str = "test",
    balance: int = 0,
    role: str = UserRole.USER,
    language: str = "ar",
    is_blocked: bool = False,
) -> None:
    async with db_manager.get_session() as session:
        session.add(
            User(
                telegram_id=telegram_id,
                username=username,
                balance=balance,
                role=role,
                language=language,
                is_blocked=is_blocked,
            )
        )
        await session.commit()


async def _get_balance(telegram_id: int) -> int:
    from sqlalchemy.future import select

    async with db_manager.get_session() as session:
        result = await session.execute(
            select(User.balance).where(User.telegram_id == telegram_id)
        )
        return int(result.scalar_one())


# ═════════════════════════════════════════════════════════════════════════════
# 1. PermissionService — RBAC matrix + callback sentinel
# ═════════════════════════════════════════════════════════════════════════════
class TestPermissionService:
    """Verify the role→permission matrix and the UNKNOWN_CALLBACK sentinel
    (AUDIT-FIX CORE-002: fail-closed for unregistered callbacks)."""

    def test_has_permission_user_cannot_manage_users(self):
        # USER role must NOT have manage_users (would be privilege escalation).
        assert perm.has_permission(UserRole.USER, "manage_users") is False

    def test_has_permission_admin_can_manage_users(self):
        # ADMIN role explicitly has manage_users=True.
        assert perm.has_permission(UserRole.ADMIN, "manage_users") is True

    def test_has_permission_super_admin_can_manage_settings(self):
        # Only SUPER_ADMIN has manage_settings=True (ADMIN is False).
        assert perm.has_permission(UserRole.SUPER_ADMIN, "manage_settings") is True
        # Cross-check: ADMIN must NOT have manage_settings.
        assert perm.has_permission(UserRole.ADMIN, "manage_settings") is False

    def test_has_permission_unknown_role_returns_false(self):
        # Unknown / typo'd roles must fail-closed to False (never True).
        assert perm.has_permission("UNKNOWN_ROLE", "manage_users") is False
        assert perm.has_permission("", "manage_users") is False

    def test_get_permission_for_callback_unknown_returns_sentinel(self):
        # Unregistered callback → "UNKNOWN_CALLBACK"
        # sentinel (forces AdminMiddleware to reject, not fail-open).
        result = perm.get_permission_for_callback("totally_unknown_xyz")
        assert result == "UNKNOWN_CALLBACK"


# ═════════════════════════════════════════════════════════════════════════════
# 2. UserService._escape_like — VULN-4.7 LIKE wildcard injection guard
# ═════════════════════════════════════════════════════════════════════════════
class TestUserServiceEscapeLike:
    """User-supplied search queries must escape LIKE wildcards
    so `%`/`_`/`\\` are treated literally by ilike()."""

    def test_escape_like_percent(self):
        # `%` must become `\%` so it can't match arbitrary substrings.
        assert _escape_like("100%") == "100\\%"

    def test_escape_like_underscore(self):
        # `_` must become `\_` so it can't match any single char.
        assert _escape_like("my_name") == "my\\_name"

    def test_escape_like_backslash(self):
        # `\\` must be escaped FIRST — otherwise an attacker could pre-escape
        # our escape char (`\\%` would undo our `%` escaping).
        assert _escape_like("a\\b") == "a\\\\b"

    def test_escape_like_non_string_returns_empty(self):
        # Non-string inputs (None, int, etc.) short-circuit to "" — never raise.
        assert _escape_like(None) == ""
        assert _escape_like(123) == ""
        assert _escape_like([]) == ""


# ═════════════════════════════════════════════════════════════════════════════
# 3. WalletService.update_balance — atomic balance mutation (VULN-2.11)
# ═════════════════════════════════════════════════════════════════════════════
class TestWalletService:
    """WalletService.update_balance must atomically: lock the user row
    (with_for_update), reject negative resulting balances, insert a
    FinancialLog row, and return (True, user) on success."""

    @pytest.mark.asyncio
    async def test_update_balance_insufficient_returns_false(self):
        # User has 100 cents; trying to deduct 200 → balance would go negative.
        await _add_user(telegram_id=2001, balance=100)
        ok, payload = await wallet_service.update_balance(
            target_uid=2001, delta_cents=-200, log_type="PURCHASE"
        )
        assert ok is False
        # Failure payload is the Arabic rejection reason string.
        assert isinstance(payload, str)
        assert "رصيد" in payload  # "رصيد غير كافٍ" (insufficient balance)
        # Balance must be unchanged (no partial mutation).
        assert await _get_balance(2001) == 100

    @pytest.mark.asyncio
    async def test_update_balance_success_deducts(self):
        # User has 10000 cents; deducting 500 → 9500 (≥0, allowed).
        await _add_user(telegram_id=2002, balance=10000)
        ok, payload = await wallet_service.update_balance(
            target_uid=2002, delta_cents=-500, log_type="PURCHASE"
        )
        assert ok is True
        # Success payload is the mutated User ORM instance.
        assert payload is not None
        assert int(payload.balance) == 9500
        # Persisted balance must reflect the deduction.
        assert await _get_balance(2002) == 9500

    @pytest.mark.asyncio
    async def test_update_balance_unknown_user_returns_false(self):
        # Non-existent telegram_id → (False, "المستخدم غير موجود").
        ok, payload = await wallet_service.update_balance(
            target_uid=999999, delta_cents=100, log_type="DEPOSIT"
        )
        assert ok is False
        assert isinstance(payload, str)
        assert "غير موجود" in payload  # "المستخدم غير موجود"


# ═════════════════════════════════════════════════════════════════════════════
# 4. BroadcastService — module-level constants
# ═════════════════════════════════════════════════════════════════════════════
class TestBroadcastServiceConstants:
    """Broadcast length/concurrency caps must match the documented contract
    (Telegram message limit = 4096, caption limit = 1024, concurrency = 5)."""

    def test_broadcast_max_length_is_4096(self):
        assert BROADCAST_MAX_LENGTH == 4096

    def test_broadcast_concurrency_is_5(self):
        assert BROADCAST_CONCURRENCY == 5

    def test_broadcast_caption_max_length_is_1024(self):
        assert BROADCAST_CAPTION_MAX_LENGTH == 1024


# ═════════════════════════════════════════════════════════════════════════════
# 5. AuditService.log_admin_data_access — VULN-4.11 audit trail for bulk
#    admin data-decryption events.
# ═════════════════════════════════════════════════════════════════════════════
class TestAuditService:
    """log_admin_data_access must delegate to db_manager.add_audit_log so
    every bulk admin data-decryption leaves a forensic trail."""

    def test_log_admin_data_access_is_callable(self):
        # Smoke check: the method exists and is callable on the singleton.
        assert callable(audit_svc.log_admin_data_access)
        assert callable(audit_service_module.audit_service.log_admin_data_access)

    @pytest.mark.asyncio
    async def test_log_admin_data_access_calls_db_manager(self):
        # Patch the db_manager reference that audit_service.py imported,
        # so we can assert the call without touching the real audit table.
        with patch.object(
            audit_service_module.db_manager,
            "add_audit_log",
            new=AsyncMock(return_value=None),
        ) as mock_add:
            await audit_svc.log_admin_data_access(
                admin_id=1,
                action="TEST_VIEW",
                target_type="USER",
                target_id="page:1",
                details="Viewed page 1 of users",
            )
            mock_add.assert_awaited_once()
            # Verify the kwargs forwarded match the documented contract.
            _, kwargs = mock_add.call_args
            assert kwargs["admin_id"] == 1
            assert kwargs["action"] == "TEST_VIEW"
            assert kwargs["target_type"] == "USER"
            assert kwargs["target_id"] == "page:1"
            assert kwargs["details"] == "Viewed page 1 of users"


# ═════════════════════════════════════════════════════════════════════════════
# 6. SettingsService — get/set_setting round-trip + default fallback
# ═════════════════════════════════════════════════════════════════════════════
class TestSettingsService:
    """get_setting must return the default for unknown keys; set_setting must
    persist so a subsequent get_setting returns the stored value."""

    @pytest.mark.asyncio
    async def test_get_setting_returns_default_for_unknown_key(self):
        # No row → must return the caller-supplied default verbatim.
        result = await settings_svc.get_setting(
            "nonexistent_key_xyz", default="fallback"
        )
        assert result == "fallback"

    @pytest.mark.asyncio
    async def test_set_setting_then_get_returns_value(self):
        # Create an admin user first so the audit-log FK (admin_id →
        # users.telegram_id) is satisfied when set_setting writes an
        # UPDATE_SETTING audit record.
        await _add_user(telegram_id=1, username="admin", role=UserRole.SUPER_ADMIN)

        await settings_svc.set_setting("test_key_7b", "test_value", admin_id=1)
        result = await settings_svc.get_setting("test_key_7b")
        assert result == "test_value"


# ═════════════════════════════════════════════════════════════════════════════
# 7. ReferralService.clawback_commission_on_order — VULN-2.10 callable guard
# ═════════════════════════════════════════════════════════════════════════════
class TestReferralService:
    """clawback_commission_on_order must exist and be callable — it is the
    VULN-2.10 fix that OrderCancellationService.reject_order invokes to
    reverse referral commissions on refunds (prevents self-referral abuse)."""

    def test_clawback_commission_is_callable(self):
        assert callable(referral_svc.clawback_commission_on_order)
        assert callable(referral_service.referral_service.clawback_commission_on_order)


# ═════════════════════════════════════════════════════════════════════════════
# 8. [V18/PHASE_9] خريطة الوحدات المالية بعد V18 — حارس بنيوي
# ═════════════════════════════════════════════════════════════════════════════
class TestV18FinancialModulesMap:
    """الوحدات المحذوفة غائبة فعلاً (لا ظلال ميتة) والطبقة المحايدة حاضرة
    بتفرعاتها — العمق السلوكي في tests/payments/ وهذا حارس الخريطة."""

    def test_deleted_financial_modules_are_gone(self):
        import importlib.util
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        for deleted in ("services/payout_service.py",
                        "monitoring/tsa_webhook.py",
                        "modules/wallet/handlers/admin_withdraw.py"):
            assert not (root / deleted).exists(), deleted
        for name in ("services.payout_service", "monitoring.tsa_webhook"):
            assert importlib.util.find_spec(name) is None, name

    def test_payments_layer_modules_present(self):
        import importlib
        for name in ("services.payments",
                     "services.payments.base",
                     "services.payments.errors",
                     "services.payments.envelope",
                     "services.payments.registry",
                     "services.payments.providers.tsa",
                     "services.payments.providers.apisyria",
                     "services.recharge_categories",
                     "services.recharge_queue"):
            module = importlib.import_module(name)
            assert module is not None, name

    def test_registry_shape_post_v18(self):
        from services.payments.registry import (
            IMPLEMENTED, KNOWN_UNIMPLEMENTED)
        assert set(IMPLEMENTED) == {"tsa"}          # D-21: tsa حصراً
        assert "apisyria" in KNOWN_UNIMPLEMENTED
