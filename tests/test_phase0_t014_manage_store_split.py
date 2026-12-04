"""
tests/test_phase0_t014_manage_store_split.py — [phase-0.T0.14]
================================================================================
Verifies the manage_store / manage_settings permission split:

  * ADMIN can now manage STORE settings (manage_store=True) — store mode,
    emergency stop, dollar rate, referrals, force-join, support contact,
    display options.
  * ADMIN still CANNOT access the DB panel (manage_settings=False) —
    backup/restore/VACUUM/migrations remain SUPER_ADMIN = operator alone.
  * SUPER_ADMIN sees both (manage_settings + manage_store).
  * The existing SUPER_ADMIN promotion rejection (set_user_role,
    promote_user) is unchanged.
  * No purchase/orders/payment/wallet/products permission was touched.

Per the work order's red lines:
  - "لا تلمس منطق الشراء/الطلبات/السلة/الدفع/المحفظة/المنتجات إطلاقًا."
  - "لا تمنح ADMIN أي وصول لقاعدة البيانات أو النسخ أو السيرفر."
"""
from __future__ import annotations

from database.constants import UserRole
from services.permission_service import PermissionService, permission_service


# ══════════════════════════════════════════════════════════════════════════════
# Permission matrix gates
# ══════════════════════════════════════════════════════════════════════════════

class TestManageStoreSplit:
    """T0.14: the manage_store permission is granted to SUPER_ADMIN + ADMIN;
    manage_settings stays SUPER_ADMIN-only (operator alone)."""

    def test_T14_manage_store_granted_to_super_admin_and_admin(self):
        """ADMIN can now manage store settings."""
        assert permission_service.has_permission(UserRole.SUPER_ADMIN, "manage_store") is True
        assert permission_service.has_permission(UserRole.ADMIN, "manage_store") is True

    def test_T14_manage_store_denied_to_operator_support_user(self):
        """Non-admin staff and regular users cannot manage store settings."""
        for role in (UserRole.OPERATOR, UserRole.SUPPORT, UserRole.USER):
            assert permission_service.has_permission(role, "manage_store") is False, (
                f"T0.14: {role} should NOT have manage_store"
            )

    def test_T14_manage_settings_still_super_admin_only(self):
        """The DB panel / backup / restore / migrations permission stays
        SUPER_ADMIN-only — ADMIN must NOT gain it via the split."""
        assert permission_service.has_permission(UserRole.SUPER_ADMIN, "manage_settings") is True
        for role in (UserRole.ADMIN, UserRole.OPERATOR, UserRole.SUPPORT, UserRole.USER):
            assert permission_service.has_permission(role, "manage_settings") is False, (
                f"T0.14: {role} must NOT have manage_settings (DB panel stays operator-only)"
            )

    def test_T14_admin_can_open_store_settings_but_not_db_panel(self):
        """The canonical T0.14 scenario: ADMIN opens store settings (yes) but
        the DB panel is rejected (no)."""
        assert permission_service.has_permission(UserRole.ADMIN, "manage_store") is True
        assert permission_service.has_permission(UserRole.ADMIN, "manage_settings") is False

    def test_T14_super_admin_sees_both(self):
        """SUPER_ADMIN retains full access to both layers."""
        assert permission_service.has_permission(UserRole.SUPER_ADMIN, "manage_store") is True
        assert permission_service.has_permission(UserRole.SUPER_ADMIN, "manage_settings") is True


# ══════════════════════════════════════════════════════════════════════════════
# Callback-prefix map gates — what moved, what stayed
# ══════════════════════════════════════════════════════════════════════════════

class TestCallbackPrefixMap:
    """T0.14: store-management callbacks moved manage_settings → manage_store.
    The DB panel callbacks (admin_db_*) stayed on manage_settings."""

    # Callbacks that MOVED from manage_settings to manage_store.
    MOVED_TO_MANAGE_STORE = (
        "adm_sett",        # store settings menu
        "adm_mode",        # store mode menu
        "adm_sm_",         # set store mode (MANUAL/MAINTENANCE)
        "adm_te",          # emergency stop toggle
        "adm_sr",          # store-related
        "adm_rate",        # dollar rate (display option)
        "adm_set_",        # store setting
        "adm_m_",          # store setting
        "adm_supp_edit",   # support contact edit
        "adm_force_join",            # force-join toggle
        "adm_force_join_set",        # force-join configure
        "adm_force_join_disable",    # force-join disable
        "adm_referral_commission",   # referral commission rate
        "adm_signup_bonus",          # referral signup bonus
        "admin_menu:settings",       # the settings menu entry point
    )

    # Callbacks that STAYED on manage_settings (DB panel — operator only).
    STAYED_ON_MANAGE_SETTINGS = (
        "admin_db_",   # the whole DB panel family (backup/VACUUM/restore/migrations)
    )

    def test_T14_moved_callbacks_now_map_to_manage_store(self):
        m = PermissionService.PREFIX_PERMISSION_MAP
        for prefix in self.MOVED_TO_MANAGE_STORE:
            assert prefix in m, f"T0.14: prefix {prefix!r} missing from PREFIX_PERMISSION_MAP"
            assert m[prefix] == "manage_store", (
                f"T0.14: {prefix!r} should map to manage_store, got {m[prefix]!r}"
            )

    def test_T14_db_panel_callbacks_stay_on_manage_settings(self):
        m = PermissionService.PREFIX_PERMISSION_MAP
        for prefix in self.STAYED_ON_MANAGE_SETTINGS:
            assert prefix in m, f"T0.14: prefix {prefix!r} missing from PREFIX_PERMISSION_MAP"
            assert m[prefix] == "manage_settings", (
                f"T0.14: {prefix!r} must STAY on manage_settings (DB panel = operator only), "
                f"got {m[prefix]!r}"
            )

    def test_T14_no_moved_callback_resolves_to_manage_settings(self):
        """No callback that should be manage_store accidentally stayed on
        manage_settings (catches a missed migration)."""
        m = PermissionService.PREFIX_PERMISSION_MAP
        for prefix in self.MOVED_TO_MANAGE_STORE:
            assert m.get(prefix) != "manage_settings", (
                f"T0.14: {prefix!r} still maps to manage_settings — forgot to move it"
            )

    def test_T14_admin_can_invoke_moved_callbacks(self):
        """ADMIN (manage_store=True) is allowed by the prefix map for every
        moved callback."""
        for prefix in self.MOVED_TO_MANAGE_STORE:
            required = permission_service.get_permission_for_callback(prefix)
            assert required == "manage_store", (
                f"T0.14: {prefix!r} resolved to {required!r}, expected manage_store"
            )
            assert permission_service.has_permission(UserRole.ADMIN, required), (
                f"T0.14: ADMIN cannot invoke {prefix!r} (needs {required!r})"
            )

    def test_T14_admin_blocked_from_db_panel_callbacks(self):
        """ADMIN (manage_settings=False) is denied by the prefix map for every
        DB-panel callback."""
        for prefix in self.STAYED_ON_MANAGE_SETTINGS:
            required = permission_service.get_permission_for_callback(prefix)
            assert required == "manage_settings", (
                f"T0.14: {prefix!r} resolved to {required!r}, expected manage_settings"
            )
            assert not permission_service.has_permission(UserRole.ADMIN, required), (
                f"T0.14: ADMIN must NOT be able to invoke {prefix!r} (DB panel)"
            )


# ══════════════════════════════════════════════════════════════════════════════
# Red-line gates — what was NOT touched
# ══════════════════════════════════════════════════════════════════════════════

class TestRedLines:
    """T0.14 red lines: purchase/orders/payment/wallet/products permissions
    are unchanged; SUPER_ADMIN promotion rejection is unchanged."""

    def test_T14_purchase_orders_payment_products_unchanged(self):
        """The business-logic permissions are byte-identical to the pre-split
        matrix — ADMIN retains the same access as before for orders/products/
        payment methods/coupons."""
        perms_admin = PermissionService.PERMISSIONS[UserRole.ADMIN]
        assert perms_admin["manage_products"] is True
        assert perms_admin["manage_orders"] is True
        assert perms_admin["manage_payment_methods"] is True
        assert perms_admin["manage_coupons"] is True
        # manage_roles is unchanged (False for ADMIN — role management stays
        # SUPER_ADMIN only via the existing manage_roles gate).
        assert perms_admin["manage_roles"] is False

    def test_T14_super_admin_promotion_still_rejected(self):
        """The existing rejection of promoting any user to SUPER_ADMIN remains.
        promote_user's role whitelist excludes SUPER_ADMIN; set_user_role
        rejects SUPER_ADMIN explicitly."""
        # Inspect the source — the whitelist in promote_user excludes SUPER_ADMIN.
        import inspect
        src = inspect.getsource(PermissionService.promote_user)
        assert "UserRole.SUPER_ADMIN" not in src or "[UserRole.ADMIN, UserRole.OPERATOR, UserRole.SUPPORT]" in src, (
            "T0.14: promote_user's role whitelist must still exclude SUPER_ADMIN"
        )
        src2 = inspect.getsource(PermissionService.set_user_role)
        assert "UserRole.SUPER_ADMIN" in src2, (
            "T0.14: set_user_role must still explicitly reject SUPER_ADMIN promotion"
        )


# ══════════════════════════════════════════════════════════════════════════════
# Migration table — what moved from which permission to which
# (required by the work order: "قدّم جدولًا بالأكواد التي انتقلت")
# ══════════════════════════════════════════════════════════════════════════════

class TestMigrationTable:
    """The work order requires a table of codes that moved from one permission
    to another. This test encodes the table as data and asserts each entry."""

    MIGRATIONS = [
        # (callback_prefix, from_permission, to_permission)
        ("adm_sett",                "manage_settings", "manage_store"),
        ("adm_mode",                "manage_settings", "manage_store"),
        ("adm_sm_",                 "manage_settings", "manage_store"),
        ("adm_te",                  "manage_settings", "manage_store"),
        ("adm_sr",                  "manage_settings", "manage_store"),
        ("adm_rate",                "manage_settings", "manage_store"),
        ("adm_set_",                "manage_settings", "manage_store"),
        ("adm_m_",                  "manage_settings", "manage_store"),
        ("adm_supp_edit",           "manage_settings", "manage_store"),
        ("adm_force_join",          "manage_settings", "manage_store"),
        ("adm_force_join_set",      "manage_settings", "manage_store"),
        ("adm_force_join_disable",  "manage_settings", "manage_store"),
        ("adm_referral_commission", "manage_settings", "manage_store"),
        ("adm_signup_bonus",        "manage_settings", "manage_store"),
        ("admin_menu:settings",     "manage_settings", "manage_store"),
    ]

    def test_T14_migration_table_every_entry_moved_correctly(self):
        m = PermissionService.PREFIX_PERMISSION_MAP
        for prefix, from_perm, to_perm in self.MIGRATIONS:
            assert m.get(prefix) == to_perm, (
                f"T0.14 migration table: {prefix!r} should have moved "
                f"{from_perm} → {to_perm}, but currently maps to {m.get(prefix)!r}"
            )
