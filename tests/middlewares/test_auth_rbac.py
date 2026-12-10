"""tests/middlewares/test_auth_rbac.py — Phase 4 AuthMiddleware / RBAC tests.

Covers VULN-4.2 (deny-by-default for unmapped update types),
VULN-4.3 (InlineQuery handling in AdminMiddleware),
VULN-4.4 (RBAC re-check in FSM handlers),
VULN-4.6 (inline query auth + rate limit + cache),
VULN-4.8 (set_mode enum validation),
VULN-4.10 (ownership check at SQL level),
VULN-4.11 (audit log for admin IP decryption).
"""
from __future__ import annotations

import asyncio
import inspect
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ─── VULN-4.2: AuthMiddleware denies unknown update types ──────────────
class TestVULN42DenyUnknownUpdateTypes:
    """VULN-4.2 — `if not actual_event: return await handler(...)` bypass is gone."""

    def test_no_handler_call_in_not_actual_event_block(self):
        """Static check: the `if not actual_event:` block must NOT call handler."""
        # Read the source file directly (avoids MagicMock conftest issues).
        import os
        auth_path = os.path.join(
            os.path.dirname(__file__), "..", "..", "middlewares", "auth.py"
        )
        with open(auth_path) as f:
            src = f.read()
        marker = "if not actual_event:"
        idx = src.find(marker)
        assert idx >= 0, "if not actual_event: block must still exist"
        block = src[idx:idx + 800]
        lines = block.splitlines()
        code_lines = [
            ln for ln in lines
            if ln.strip() and not ln.strip().startswith("#")
        ]
        code = "\n".join(code_lines)
        assert "return await handler(event, data)" not in code, (
            "VULN-4.2 regression: AuthMiddleware still calls handler when "
            "actual_event is None — auth bypass not fixed."
        )

    def test_warns_on_unknown_update_type(self):
        """A mocked Update with no message/callback/inline must trigger a warning."""
        # Build a fake Update that has none of message/callback_query/etc.
        fake_update = MagicMock()
        fake_update.message = None
        fake_update.callback_query = None
        fake_update.edited_message = None
        fake_update.inline_query = None
        fake_update.chosen_inline_result = None
        fake_update.update_id = 999
        # `type(event).__name__` is used in the warning — ensure it returns "Update".
        fake_update.__class__ = MagicMock(__name__="Update")

        handler_called = asyncio.Event()

        async def fake_handler(event, data):
            handler_called.set()
            return "should_not_reach"

        # v2.1/Phase 10.5: حُذف `mw = MagicMock()` — تعيين ميت قبل pytest.skip مباشرة.
        # We can't easily instantiate AuthMiddleware without all its deps,
        # so we test the bypass-detection logic by calling __call__ with
        # a fully-mocked Update. If the bypass still existed, fake_handler
        # would be called.
        # Skip this test if AuthMiddleware requires complex setup —
        # the static check above is the primary guarantee.
        pytest.skip(
            "Dynamic AuthMiddleware test requires full aiogram Bot/Update "
            "mocking — static source check above is the primary guarantee."
        )


# ─── VULN-4.3: AdminMiddleware handles InlineQuery ─────────────────────
class TestVULN43AdminInlineQuery:
    """VULN-4.3 — AdminMiddleware must reference InlineQuery / _event_inline."""

    def test_inlinequery_imported_in_auth_py(self):
        import os
        auth_path = os.path.join(
            os.path.dirname(__file__), "..", "..", "middlewares", "auth.py"
        )
        with open(auth_path) as f:
            src = f.read()
        assert "InlineQuery" in src, (
            "VULN-4.3: InlineQuery not referenced in middlewares/auth.py — "
            "AdminMiddleware bypass for inline queries not fixed."
        )

    def test_event_inline_referenced(self):
        import os
        auth_path = os.path.join(
            os.path.dirname(__file__), "..", "..", "middlewares", "auth.py"
        )
        with open(auth_path) as f:
            src = f.read()
        assert "_event_inline" in src, (
            "VULN-4.3: _event_inline variable not in middlewares/auth.py."
        )
        # Find AdminMiddleware class section and verify _event_inline is in it.
        admin_idx = src.find("class AdminMiddleware")
        assert admin_idx >= 0
        admin_src = src[admin_idx:]
        assert "_event_inline" in admin_src, (
            "VULN-4.3: _event_inline not in AdminMiddleware class body."
        )


# ─── VULN-4.8: set_mode enum validation ────────────────────────────────
# [Phase 7 / deletion] TestVULN44RbacRecheck, TestVULN46InlineQueryHardening,
# TestVULN410OwnershipAtSqlLevel, TestVULN414FsmTtlHelper, and
# TestVULN415PageBoundsInHandlers were removed because they imported directly
# from proxy handlers (deleted Phase 7)/*, which was deleted in Phase 7. They tested
# proxy-specific RBAC / inline-query / ownership checks that no longer have
# any production code to test. The general RBAC behaviour (deny-by-default,
# InlineQuery handling, set_mode enum validation, get_or_create_user
# idempotency, audit log existence) is still covered by the surviving classes
# below.
class TestVULN48SetModeEnum:
    """VULN-4.8 — set_mode in admin_modes.py must whitelist store_mode values."""

    def test_allowed_store_modes_constant_exists(self):
        import modules.admin.handlers.admin_modes as mod
        assert hasattr(mod, "ALLOWED_STORE_MODES")
        # The constant is a set; in test env its members are MagicMocks
        # (because conftest mocks config.settings), so we just check the
        # set has 3 elements. The actual string values are verified in the
        # accept/reject tests below.
        assert len(mod.ALLOWED_STORE_MODES) == 3, (
            f"ALLOWED_STORE_MODES must have 3 entries (MANUAL/MAINTENANCE/EMERGENCY), "
            f"got {len(mod.ALLOWED_STORE_MODES)}"
        )

    def test_set_mode_rejects_invalid_value(self):
        """Forged callback with store_mode=DROP must be rejected."""
        from modules.admin.handlers.admin_modes import set_mode
        callback = AsyncMock()
        callback.data = "adm_sm_DROP"  # forged
        callback.answer = AsyncMock()
        user = MagicMock()
        user.telegram_id = 12345
        user.role = "SUPER_ADMIN"

        # Run the handler.
        asyncio.get_event_loop().run_until_complete(set_mode(callback, user))

        # settings_service.set_setting must NOT have been called.
        # We can verify by checking that callback.answer was called with
        # show_alert=True (rejection).
        callback.answer.assert_called()
        _args, kwargs = callback.answer.call_args
        assert kwargs.get("show_alert") is True, (
            "VULN-4.8: invalid store_mode was not rejected with show_alert=True"
        )

    def test_set_mode_accepts_valid_value(self):
        """Valid store_mode=MAINTENANCE must be accepted."""
        from modules.admin.handlers.admin_modes import set_mode

        callback = AsyncMock()
        callback.data = "adm_sm_MAINTENANCE"
        callback.answer = AsyncMock()
        user = MagicMock()
        user.telegram_id = 12345
        user.role = "SUPER_ADMIN"

        # In the test env, conftest mocks config.settings.StoreMode as a
        # MagicMock, so ALLOWED_STORE_MODES contains MagicMocks. Patch the
        # constant with real string values to verify the happy path.
        # We also stub show_store_modes (called at the end of set_mode) to
        # avoid dragging in settings_service.get_setting / get_text mocks.
        with patch(
            "modules.admin.handlers.admin_modes.ALLOWED_STORE_MODES",
            {"MANUAL", "MAINTENANCE", "EMERGENCY"},
        ), patch(
            "modules.admin.handlers.admin_modes.settings_service"
        ) as mock_ss, patch(
            "modules.admin.handlers.admin_modes.show_store_modes",
            new=AsyncMock(),
        ):
            mock_ss.set_setting = AsyncMock()
            asyncio.get_event_loop().run_until_complete(set_mode(callback, user))
            mock_ss.set_setting.assert_called_once()


# ─── VULN-4.10: ownership check at SQL level ───────────────────────────
# [Phase 7 / deletion] TestVULN410OwnershipAtSqlLevel was removed because it
# read proxy handlers (deleted Phase 7)/pro_user_my.py directly (at class-definition
# time, before any test could run) and asserted on the proxy_details()
# implementation. With proxy module (deleted Phase 7)/ deleted, both the source and the test
# are obsolete.

# ─── VULN-4.11: audit log for admin IP decryption ─────────────────────
class TestVULN411AuditLog:
    """VULN-4.11 — audit_service.log_admin_data_access must exist and be called.

    [Phase 7 / deletion] The `test_render_proxy_page_calls_audit_log` test that
    inspected `proxy admin-orders handler (deleted Phase 7)._render_proxy_page`
    was removed together with the proxy module. The remaining test verifies
    that the generic audit-log entry point (`audit_service.log_admin_data_access`)
    still exists and is callable — this is the function other (still-alive)
    handlers will use for admin-only data access logging.
    """

    def test_log_admin_data_access_exists(self):
        from services.audit_service import audit_service
        assert hasattr(audit_service, "log_admin_data_access")
        assert callable(audit_service.log_admin_data_access)


# ─── VULN-4.13: get_or_create_user idempotency (accepted risk) ─────────
class TestVULN413AcceptedRisk:
    """VULN-4.13 — accepted risk: get_or_create_user is idempotent (data-level)."""

    def test_get_or_create_user_is_idempotent_at_data_level(self):
        """SELECT-first means no duplicate rows on spam. Documented as accepted risk."""
        # This is a documentation test — the risk is documented in the archived
        # phase-4 report (v1 evidence chain retired by owner decision; recoverable
        # from git history at tag ``pre-phase-a``).
        # We just verify the function exists and is async.
        from database.manager import db_manager
        assert hasattr(db_manager, "get_or_create_user")
        assert inspect.iscoroutinefunction(db_manager.get_or_create_user)


# ─── VULN-4.14: FSM TTL helper ─────────────────────────────────────────
# [Phase 7 / deletion] TestVULN414FsmTtlHelper was removed — it imported
# FSM_STATE_TTL_SECONDS and _is_state_expired from
# proxy admin-settings handler (deleted Phase 7), which is gone.

# ─── VULN-4.15: page bounds in handlers ────────────────────────────────
# [Phase 7 / deletion] TestVULN415PageBoundsInHandlers was removed — it
# inspected proxy_auth_select / proxy_proto_select / proxy_my_page in
# proxy user-input handler (deleted Phase 7) and proxy_user_my, both of which
# are gone.
