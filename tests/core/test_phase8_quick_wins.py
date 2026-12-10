"""
tests/core/test_phase8_quick_wins.py — Phase 8 cross-cutting quick-wins tests.

[Phase 3 / Section C / Split] Extracted from ``tests/proxy/test_phase8_quick_wins.py``.

What was moved (3 tests):
  - test_vuln_8_10_admin_menu_callback_has_page_field      — utils.callback_factories.AdminMenuCallback
  - test_vuln_8_10_prev_next_registered_in_permission_map  — services.permission_service.PermissionService.PREFIX_PERMISSION_MAP
  - test_vuln_8_11_demote_refuses_super_admin              — services.permission_service.PermissionService.demote_user

What was kept in tests/proxy/test_phase8_quick_wins.py (6 tests):
  - test_vuln_8_2_timeout_no_retry_non_idempotent          — proxy provider-client domain (deleted Phase 7)
  - test_vuln_8_2_timeout_does_retry_idempotent             — proxy provider-client domain (deleted Phase 7)
  - test_vuln_8_4_order_response_uses_total_price_not_total_amount — proxy provider-client domain (deleted Phase 7)
  - test_vuln_8_5_http_204_handling                         — proxy provider-client domain (deleted Phase 7)
  - test_vuln_8_6_get_balance_no_retry_on_401               — proxy provider-client domain (deleted Phase 7)
  - test_vuln_8_12_health_check_force_refresh               — proxy provider-client domain (deleted Phase 7)

The moved tests import only from ``utils.callback_factories`` and
``services.permission_service`` — no ``proxy module (deleted Phase 7)`` / ``sms module (deleted Phase 7)`` imports.
"""
from __future__ import annotations

import os
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

BOT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if BOT_ROOT not in sys.path:
    sys.path.insert(0, BOT_ROOT)


def test_vuln_8_10_admin_menu_callback_has_page_field():
    """AdminMenuCallback must define a `page` field with default 0 so that pagination in proxy_admin_orders.py works (pydant..."""
    from utils.callback_factories import AdminMenuCallback

    fields = AdminMenuCallback.model_fields
    assert "page" in fields, "AdminMenuCallback must have `page` field — VULN-8.10 fix"
    # Default value should be 0.
    field_info = fields["page"]
    assert field_info.default == 0, (
        f"AdminMenuCallback.page default should be 0, got {field_info.default}"
    )

def test_vuln_8_10_prev_next_registered_in_permission_map():
    """admin_menu:proxy_admin_all_prev and admin_menu:proxy_admin_all_next must
    resolve to PUBLIC (None) via PREFIX_PERMISSION_MAP. v2.0 (Oct 2026): the
    map now uses catch-all prefix entries (e.g. ``'admin_menu:proxy_admin_'``)
    instead of listing every specific callback, so we verify the lookup
    behavior via get_permission_for_callback()."""
    from services.permission_service import PermissionService

    svc = PermissionService()
    # Both pagination callbacks must resolve to None (PUBLIC) via the
    # ``'admin_menu:proxy_admin_'`` catch-all prefix.
    for cb in ("admin_menu:proxy_admin_all_prev", "admin_menu:proxy_admin_all_next"):
        perm = svc.get_permission_for_callback(cb)
        assert perm is None, (
            f"{cb!r} should resolve to None (PUBLIC) via "
            f"'admin_menu:proxy_admin_' catch-all — VULN-8.10"
        )

@pytest.mark.asyncio
async def test_vuln_8_11_demote_refuses_super_admin():
    """demote_user must refuse to demote a SUPER_ADMIN, matching promote_user's protection. Without this, a manage_roles hol..."""
    from services.permission_service import PermissionService
    from database.constants import UserRole

    svc = PermissionService()
    # Mock db_manager.get_user to return a SUPER_ADMIN.
    super_admin = MagicMock()
    super_admin.role = UserRole.SUPER_ADMIN

    with patch("services.permission_service.db_manager") as mock_db:
        mock_db.get_user = AsyncMock(return_value=super_admin)
        mock_db.update_user_role_atomic = AsyncMock()
        result = await svc.demote_user(target_id=999, admin_id=1)
        assert result is False, "demote_user should refuse to demote SUPER_ADMIN (return False)"
        # And must NOT have called update_user_role_atomic.
        mock_db.update_user_role_atomic.assert_not_called()
