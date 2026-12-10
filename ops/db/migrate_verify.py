"""ops/db/migrate_verify.py — drift-verification check suite (ADR-0014).

[Phase B / PLAN_V4] relocated scripts/migrate_verify.py → ops/db/
migrate_verify.py (git mv; docstring paths only — checks unchanged).

The check suite behind `migrate.py verify` / `migrate.py baseline`, split out
of the runner purely to respect the project's 500-line file rule. Queries
information_schema / pg_catalog — never the migration table alone — so it is
a REAL drift detector: exit 0 clean / 1 drift. The expected schema lives in
migrate_schema.py (kept in sync with the ORM by ops/tests/test_migrations.py).

Imported lazily by migrate.py (function-level import) to avoid a circular
module dependency; _query is resolved through migrate's module namespace at
call time, so monkeypatching migrate._run_psql in tests works as intended.
"""
from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from migrate_schema import (  # noqa: E402  (peer module, not a package)
    AUX_TABLES, EXPECTED_SCHEMA, EXPECTED_TABLES, family_of,
)

EXIT_DRIFT = 1
EXIT_OK = 0


@dataclass
class CheckResult:
    name: str
    ok: bool
    detail: str = ""


def run_verify_checks() -> list[CheckResult]:
    from migrate import _query  # lazy: breaks the import cycle (see header)
    checks: list[CheckResult] = []

    def exists(name: str, sql: str, what: str) -> None:
        rows = _query(sql)
        checks.append(CheckResult(name, bool(rows),
                                  "" if rows else f"{what} not found"))

    exists("pgcrypto extension",
           "SELECT 1 FROM pg_extension WHERE extname = 'pgcrypto';",
           "extension pgcrypto")
    trig = {r[0] for r in _query(
        "SELECT tgname FROM pg_trigger WHERE tgrelid = to_regclass('audit_logs') "
        "AND NOT tgisinternal;")}
    wanted = {"audit_hash_trigger", "prevent_audit_update",
              "prevent_audit_delete", "prevent_audit_truncate"}
    checks.append(CheckResult("audit_logs triggers (hash + immutability)",
                              wanted <= trig,
                              "" if wanted <= trig
                              else f"missing: {sorted(wanted - trig)}"))
    exists("ux_referral_commissions_signup_bonus",
           "SELECT 1 FROM pg_indexes WHERE indexname = "
           "'ux_referral_commissions_signup_bonus';", "partial unique index")
    exists("idx_referral_commissions_order_clawed",
           "SELECT 1 FROM pg_indexes WHERE indexname = "
           "'idx_referral_commissions_order_clawed';", "partial clawback index")
    # [PHASE_9 / 0005] ALU provider contract indexes
    exists("uq_orders_partner_order_id",
           "SELECT 1 FROM pg_indexes WHERE indexname = "
           "'uq_orders_partner_order_id';",
           "partial unique partner_orderid idempotency index")
    exists("ix_orders_inprogress_provider",
           "SELECT 1 FROM pg_indexes WHERE indexname = "
           "'ix_orders_inprogress_provider';",
           "partial IN_PROGRESS watchdog polling index")
    exists("users.check_users_balance_nonnegative",
           "SELECT 1 FROM pg_constraint WHERE conname = "
           "'check_users_balance_nonnegative' AND conrelid = to_regclass('users');",
           "CHECK constraint")
    exists("financiallogtype native enum",
           "SELECT 1 FROM pg_type WHERE typname = 'financiallogtype';",
           "enum type")
    exists("settings_key_unique",
           "SELECT 1 FROM pg_constraint WHERE conname = 'settings_key_unique' "
           "AND conrelid = to_regclass('settings');", "unique constraint")
    tables = {r[0] for r in _query(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema = 'public' AND table_type = 'BASE TABLE';")}
    missing_tables = sorted(EXPECTED_TABLES - tables)
    checks.append(CheckResult("14 ORM tables present", not missing_tables,
                              "" if not missing_tables
                              else f"missing: {missing_tables}"))
    extras = sorted((tables - EXPECTED_TABLES) - AUX_TABLES)
    checks.append(CheckResult(
        "unexpected tables (informational)", True,
        "none" if not extras else f"{', '.join(extras)} (expected on "
        "pre-Phase-H production; removed by 0004 / Phase H)"))
    for table, columns in EXPECTED_SCHEMA.items():
        live = {r[0]: family_of(r[1]) for r in _query(
            "SELECT column_name, data_type FROM information_schema.columns "
            f"WHERE table_schema = 'public' AND table_name = '{table}';")
            if len(r) >= 2}
        problems = [f"-{c}" for c in sorted(set(columns) - set(live))]
        problems += [f"+{c}" for c in sorted(set(live) - set(columns))]
        problems += [f"~{c}:{live[c]}!={columns[c]}"
                     for c in sorted(set(columns) & set(live))
                     if columns[c] != live[c]]
        checks.append(CheckResult(f"columns: {table}", not problems,
                                  "" if not problems else " ".join(problems)))
    return checks


def cmd_verify(args) -> int:
    """Human/JSON PASS-FAIL table; exit 0 clean / 1 drift."""
    import json
    checks = run_verify_checks()
    failed = [c for c in checks if not c.ok]
    if args.json:
        print(json.dumps({"checks": [{"name": c.name, "ok": c.ok,
                                      "detail": c.detail} for c in checks],
                          "drift": bool(failed)}, ensure_ascii=False, indent=2))
        return EXIT_DRIFT if failed else EXIT_OK
    for c in checks:
        line = f"{'PASS' if c.ok else 'FAIL':<5} {c.name}"
        if c.detail:
            line += f"  ({c.detail})"
        print(line)
    print(f"\n{len(checks) - len(failed)}/{len(checks)} checks passed"
          + (" — DRIFT DETECTED" if failed else " — clean"))
    return EXIT_DRIFT if failed else EXIT_OK
