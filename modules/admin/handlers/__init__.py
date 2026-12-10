from . import (
    admin,
    admin_panel,
    admin_settings,
    admin_users_handler,
    admin_states,
    admin_categories_fsm,
    admin_products_fsm,
    admin_fsm,           # stub يجمع admin_categories_fsm + admin_products_fsm
    admin_stats,
    admin_audit,
    admin_modes,
    admin_orders,
    admin_broadcast,
    admin_coupons,
    admin_team,
    admin_inventory,
    admin_database,      # V3-DB [Phase E / PLAN_V3 §Step E.1]
    admin_providers,     # [PHASE_9 / T10] لوحة «⚙️ المزودون»
)

# v2.1 / Phase 10.5 (F-1): explicit re-export surface. main.py imports these
# 17 submodules THROUGH this package — without __all__, a blind `ruff --fix`
# would delete the "unused" re-exports and break the bot at boot (ImportError).
__all__ = [
    "admin", "admin_panel", "admin_settings", "admin_users_handler",
    "admin_states", "admin_categories_fsm", "admin_products_fsm",
    "admin_fsm", "admin_stats", "admin_audit", "admin_modes",
    "admin_orders", "admin_broadcast", "admin_coupons", "admin_team",
    "admin_inventory", "admin_database", "admin_providers",
]
