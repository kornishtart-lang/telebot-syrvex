#!/usr/bin/env python3
"""ops/db/migrate.py — versioned SQL migration runner (ADR-0014).

    python3 ops/db/migrate.py {status|up|down [N]|baseline|verify} [--json]

status    version | state(applied/pending) | checksum-ok | applied_at | duration_ms
up        apply pending in order (--dry-run lists only); per file ONE
          transaction (BEGIN; <file>; INSERT INTO schema_migrations; COMMIT).
          Recorded-checksum mismatch → refusal (exit 2), NOTHING applied.
down N    apply .down.sql in reverse order for the last N REVERTIBLE
          migrations (irreversible ones are skipped with a notice, not
          counted); a depth only satisfiable by reverting an irreversible
          migration → hard refusal (exit 3), nothing done.
baseline  stamp 0001..0003 ONLY after verify passes; NEVER stamps 0004
          (drops legacy tables — applied deliberately in Phase H, PLAN_V3).
verify    real drift detector (exit 0 clean / 1 drift / 2 error) — check
          suite in migrate_verify.py, expected schema in migrate_schema.py.

Connection (real env wins over the repo-root .env — parser mirrors the
backup.sh .env parser; [Phase B / PLAN_V4] the .env path now comes through
the OPS_ENV seam, default = repo root two levels above ops/db/):
  POSTGRES_CONTAINER  docker container to exec into (default telegram_shop_db2);
                      EMPTY value switches to direct psql (CI services, local
                      scratch servers) via POSTGRES_HOST/POSTGRES_PORT.
  POSTGRES_USER / POSTGRES_DB / POSTGRES_PASSWORD   credentials.
Refuses to run when POSTGRES_DB is unset. PGPASSWORD via child env only.
Exit codes: 0 ok · 1 drift · 2 error incl. tamper · 3 down past irreversible.
Stdlib only; boot path (init_db → create_all) untouched — R-B1. verify checks
live in migrate_verify.py (500-line rule), schema snapshot in migrate_schema.py.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from migrate_schema import AUX_TABLES, EXPECTED_TABLES  # noqa: E402

# [V18.1/PHASE_F7/F7-3] وجه العلم الإلزامي الحرفي لأمر rebaseline — اسم
# صريح لا لبس فيه (التصريح بأن الملف المعدّل فُحص يدوياً).
REBASELINE_FLAG_DEST = "--i-verified-the-file"

MIGRATIONS_DIR = SCRIPT_DIR / "migrations"
# [Phase B / PLAN_V4 §Step B.2] OPS_ENV seam — mirrors the shell scripts:
# an explicit OPS_ENV wins; the default resolves to the repo-root .env two
# levels above ops/db/ (identical to the pre-move scripts/ default).
ENV_FILE = (Path(os.environ["OPS_ENV"]) if os.environ.get("OPS_ENV")
            else SCRIPT_DIR / ".." / ".." / ".env")

EXIT_OK = 0
EXIT_DRIFT = 1
EXIT_ERROR = 2
EXIT_NO_DOWN = 3

SCHEMA_MIGRATIONS_DDL = """CREATE TABLE IF NOT EXISTS schema_migrations (
    version     TEXT PRIMARY KEY,
    checksum    TEXT NOT NULL,
    applied_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    duration_ms INTEGER,
    applied_by  TEXT
);"""


class RunnerError(Exception):
    """Operational failure (connection, psql error, malformed store)."""


# ── configuration ────────────────────────────────────────────────────────────

def _load_env_file(path: Path) -> dict[str, str]:
    """backup.sh .env parser: first-'=' split, outer quotes stripped,
    uppercase keys only (values may contain '=')."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("\"", "'"):
            value = value[1:-1]
        if re.fullmatch(r"[A-Z_][A-Z0-9_]*", key):
            values[key] = value
    return values


@dataclass
class Config:
    container: str          # "" => direct psql mode
    host: str
    port: int
    user: str
    db: str | None
    password: str


_CONFIG: Config | None = None


def get_config(refresh: bool = False) -> Config:
    global _CONFIG
    if _CONFIG is not None and not refresh:
        return _CONFIG
    envfile = _load_env_file(ENV_FILE)

    def get(name: str, default: str | None = None) -> str | None:
        return os.environ.get(name) or envfile.get(name) or default

    try:
        port = int(get("POSTGRES_PORT", "5432") or 5432)
    except ValueError as exc:
        raise RunnerError(
            f"POSTGRES_PORT is not an integer: {get('POSTGRES_PORT')}") from exc
    _CONFIG = Config(
        container=os.environ.get(
            "POSTGRES_CONTAINER",
            envfile.get("POSTGRES_CONTAINER", "telegram_shop_db2")),
        host=get("POSTGRES_HOST", "localhost") or "localhost",
        port=port,
        user=get("POSTGRES_USER", "postgres") or "postgres",
        db=get("POSTGRES_DB"),
        password=get("POSTGRES_PASSWORD", "") or "",
    )
    return _CONFIG


# ── psql seam (tests monkeypatch _run_psql) ─────────────────────────────────

def _run_psql(sql: str, tuples_only: bool = False) -> tuple[int, str, str]:
    """Execute SQL via psql, ON_ERROR_STOP=1, UTF-8 safe. Docker-exec mode by
    default; direct mode when POSTGRES_CONTAINER is explicitly empty."""
    cfg = get_config()
    if cfg.container:
        cmd = ["docker", "exec", "-i", cfg.container, "psql"]
    else:
        cmd = ["psql", "-h", cfg.host, "-p", str(cfg.port)]
    if tuples_only:
        cmd += ["-A", "-t", "-F", "|"]
    cmd += ["-v", "ON_ERROR_STOP=1", "-U", cfg.user]
    if cfg.db:
        cmd += ["-d", cfg.db]
    env = dict(os.environ)
    if cfg.password:
        env["PGPASSWORD"] = cfg.password  # env only — never argv, never echoed
    try:
        proc = subprocess.run(cmd, input=sql, capture_output=True,
                              encoding="utf-8", errors="replace", env=env,
                              timeout=300)
    except subprocess.TimeoutExpired:
        return 124, "", "psql timed out after 300s"
    except FileNotFoundError as exc:
        raise RunnerError(f"'{'docker' if cfg.container else 'psql'}' binary "
                          f"not found: {exc}") from exc
    return proc.returncode, proc.stdout, proc.stderr


def _query(sql: str) -> list[list[str]]:
    """Run a query in tuples-only mode; returns rows of field lists."""
    rc, out, err = _run_psql(sql, tuples_only=True)
    if rc != 0:
        raise RunnerError(f"query failed (rc={rc}): {err.strip()[:400]}")
    return [line.split("|") for line in out.splitlines() if line.strip()]


def _sql_str(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _json_out(args: argparse.Namespace, payload: dict) -> None:
    """Emit payload as JSON on stdout when --json is active (else silent)."""
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=False))


# ── migration store ──────────────────────────────────────────────────────────

@dataclass
class Migration:
    version: str            # "0001"
    name: str               # "auditing"
    path: Path
    down_path: Path | None
    checksum: str

    @property
    def key(self) -> str:   # registry key: "0001_auditing"
        return f"{self.version}_{self.name}"


def discover_migrations(directory: Path | None = None) -> list[Migration]:
    """Ordered (by version) discovery + integrity validation of the store."""
    directory = directory or MIGRATIONS_DIR
    if not directory.is_dir():
        raise RunnerError(f"migrations directory not found: {directory}")
    ups: dict[str, Path] = {}
    downs: dict[str, Path] = {}
    for entry in sorted(directory.iterdir()):
        if not entry.is_file():
            continue
        up = re.fullmatch(r"(\d{4})_([a-z0-9_]+)\.sql", entry.name)
        down = re.fullmatch(r"(\d{4})_([a-z0-9_]+)\.down\.sql", entry.name)
        if up:
            ups[f"{up.group(1)}_{up.group(2)}"] = entry
        elif down:
            downs[f"{down.group(1)}_{down.group(2)}"] = entry
    seen: set[str] = set()
    migrations: list[Migration] = []
    for key in sorted(ups):
        version, name = key.split("_", 1)
        if version in seen:
            raise RunnerError(f"duplicate migration version {version}: {key}")
        seen.add(version)
        migrations.append(Migration(
            version=version, name=name, path=ups[key], down_path=downs.get(key),
            checksum=hashlib.sha256(ups[key].read_bytes()).hexdigest()))
    if not migrations:
        raise RunnerError(f"no NNNN_*.sql migrations found in {directory}")
    return migrations


def ensure_bookkeeping_table() -> None:
    rc, _, err = _run_psql(SCHEMA_MIGRATIONS_DDL)
    if rc != 0:
        raise RunnerError(f"cannot create schema_migrations: {err.strip()[:400]}")


def fetch_applied() -> dict[str, dict[str, str]]:
    rows = _query("SELECT version, checksum, applied_at, duration_ms "
                  "FROM schema_migrations ORDER BY version;")
    return {r[0]: {"checksum": r[1], "applied_at": r[2], "duration_ms": r[3]}
            for r in rows if len(r) >= 4}


def unexpected_tables() -> list[str]:
    """Base tables in public beyond the 14 ORM tables + bookkeeping. Non-empty
    on pre-v3 production; empty on fresh installs."""
    rows = _query("SELECT table_name FROM information_schema.tables "
                  "WHERE table_schema = 'public' AND table_type = 'BASE TABLE';")
    names = {r[0] for r in rows if r}
    return sorted(names - EXPECTED_TABLES - AUX_TABLES)


def _verified_backup_on_record() -> bool:
    """[phase-0.T0.12] Pre-execution guard for --confirm-drop-legacy: returns
    True iff a backup_state.json exists AND its last_status == 'ok' (a verified
    backup on record). The state file path resolves from the BACKUP_STATE_FILE
    env var (mirrors watchdog_jobs._state_paths), defaulting to /backups/backup_state.json.

    This is a DEFENSE-IN-DEPTH check — the operator is expected to have run a
    manual backup immediately before --confirm-drop-legacy. The check proves
    the backup actually succeeded (last_status == 'ok'), not just that a file
    exists. A missing or unreadable file returns False (refusal).
    """
    import json as _json
    state_path = Path(os.environ.get(
        "BACKUP_STATE_FILE", "/backups/backup_state.json"))
    if not state_path.is_file():
        return False
    try:
        state = _json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, _json.JSONDecodeError):
        return False
    return state.get("last_status") == "ok"


# ── commands ─────────────────────────────────────────────────────────────────

def cmd_status(args: argparse.Namespace) -> int:
    applied = fetch_applied()
    migrations = discover_migrations()
    if not args.json:
        print(f"{'version':<38} {'state':<9} {'checksum-ok':<12} "
              f"{'applied_at':<28} duration_ms")
    result: dict = {"migrations": []}
    for m in migrations:
        rec = applied.get(m.key)
        state = "applied" if rec else "pending"
        cko = ("ok" if rec["checksum"] == m.checksum else "MISMATCH") if rec else "-"
        result["migrations"].append({
            "version": m.key, "state": state, "checksum_ok": cko,
            "applied_at": rec["applied_at"] if rec else None,
            "duration_ms": rec["duration_ms"] if rec else None})
        if not args.json:
            at = rec["applied_at"] if rec else "-"
            ms = rec["duration_ms"] if rec else "-"
            print(f"{m.key:<38} {state:<9} {cko:<12} {at:<28} {ms}")
    orphans = [v for v in applied if v not in {m.key for m in migrations}]
    result["unknown_recorded_versions"] = orphans
    if orphans:
        print(f"WARNING: recorded versions with no file: {', '.join(orphans)}",
              file=sys.stderr)
    _json_out(args, result)
    return EXIT_OK


def _tamper_check(migrations: list[Migration],
                  applied: dict[str, dict[str, str]]) -> str | None:
    """Refusal message when any recorded checksum mismatches its file, a
    recorded version lost its file, or a pending file precedes applied ones."""
    for m in migrations:
        rec = applied.get(m.key)
        if rec and rec["checksum"] != m.checksum:
            return (f"migration {m.key} was modified after being applied "
                    f"(recorded {rec['checksum'][:12]}, file {m.checksum[:12]}). "
                    "Refusing to continue — restore the file or investigate.")
    known = {m.key for m in migrations}
    for version in applied:
        if version not in known:
            return (f"recorded migration {version} has no file in the store. "
                    "Refusing to continue — restore the missing file.")
    return None


def cmd_up(args: argparse.Namespace) -> int:
    applied = fetch_applied()
    migrations = discover_migrations()
    refusal = _tamper_check(migrations, applied)
    if refusal:
        print(f"TAMPER REFUSAL: {refusal}", file=sys.stderr)
        print("NOTHING was applied.", file=sys.stderr)
        return EXIT_ERROR
    pending = [m for m in migrations if m.key not in applied]
    if not pending:
        _json_out(args, {"applied": [], "dry_run": args.dry_run})
        if not args.json:
            print(f"Already up to date ({len(applied)} applied).")
        return EXIT_OK
    if args.dry_run:
        _json_out(args, {"applied": [m.key for m in pending], "dry_run": True})
        if not args.json:
            print("Pending (dry run — nothing applied):")
            for m in pending:
                print(f"  {m.key}")
        return EXIT_OK
    # [phase-0.T0.12] 0004_drop_legacy_tables is irreversible (no .down.sql).
    # It requires an EXPLICIT opt-in: `--confirm-drop-legacy`. Without it, the
    # runner hard-refuses (exit 2) BEFORE touching anything — the 5-second
    # auto-pause is removed for this migration alone (a pause is not a guard;
    # an explicit flag is). With the flag, a backup_state.json check runs:
    # the file must exist AND last_status == "ok" (a verified backup on record).
    # `--force` overrides the backup check for clean environments (fresh installs,
    # CI) where there is no data to lose.
    drop_legacy_pending = [m for m in pending if "drop_legacy" in m.name]
    if drop_legacy_pending and not args.dry_run:
        if not getattr(args, "confirm_drop_legacy", False):
            print("REFUSAL: a drop_legacy migration is pending:", file=sys.stderr)
            for m in drop_legacy_pending:
                print(f"  - {m.key}", file=sys.stderr)
            print("The deletion is PERMANENT — no .down.sql exists. The recovery "
                  "path is restore-from-backup, not down-migration.", file=sys.stderr)
            print("Phase H preconditions (PLAN_V3): prod stable >= 7 days + "
                  "verified backup < 24 h.", file=sys.stderr)
            print("To proceed, re-run with the explicit opt-in flag:",
                  file=sys.stderr)
            print("  python3 ops/db/migrate.py up --confirm-drop-legacy",
                  file=sys.stderr)
            print("(add --force ONLY on a clean environment with no data to "
                  "lose, e.g. fresh installs / CI.)", file=sys.stderr)
            print("NOTHING was applied.", file=sys.stderr)
            return EXIT_ERROR
        # --confirm-drop-legacy is set — verify the backup-state precondition.
        if not getattr(args, "force", False):
            if not _verified_backup_on_record():
                print("REFUSAL: --confirm-drop-legacy is set but no verified "
                      "backup is on record (backup_state.json missing or "
                      "last_status != 'ok'). The deletion is irreversible — "
                      "a verified backup MUST exist before proceeding.",
                      file=sys.stderr)
                print("Run a backup first (ops/backup/backup.sh --tier manual) "
                      "and confirm backup_state.json shows last_status == 'ok'.",
                      file=sys.stderr)
                print("OR, on a clean environment with no data to lose, add "
                      "--force to override this check. NEVER use --force on "
                      "production.", file=sys.stderr)
                print("NOTHING was applied.", file=sys.stderr)
                return EXIT_ERROR
    who = os.environ.get("USER") or "unknown"
    for m in pending:
        t0 = time.monotonic()
        sql = ("BEGIN;\n" + m.path.read_text(encoding="utf-8") + "\n"
               "INSERT INTO schema_migrations (version, checksum, applied_at,"
               " duration_ms, applied_by) VALUES ("
               f"{_sql_str(m.key)}, {_sql_str(m.checksum)}, now(), NULL, "
               f"{_sql_str(who)});\nCOMMIT;\n")
        rc, _, err = _run_psql(sql)
        if rc != 0:
            print(f"FAILED applying {m.key} (rc={rc}) — transaction rolled "
                  f"back, nothing recorded:\n{err.strip()[:600]}",
                  file=sys.stderr)
            return EXIT_ERROR
        ms = int((time.monotonic() - t0) * 1000)
        rc2, _, err2 = _run_psql("UPDATE schema_migrations SET duration_ms = "
                                 f"{ms} WHERE version = {_sql_str(m.key)};")
        if rc2 != 0:
            print(f"note: duration update failed for {m.key}: "
                  f"{err2.strip()[:200]}", file=sys.stderr)
        if not args.json:
            print(f"applied {m.key} ({ms} ms)")
    _json_out(args, {"applied": [m.key for m in pending], "dry_run": False})
    return EXIT_OK


def cmd_down(args: argparse.Namespace) -> int:
    """Revert the last N revertible migrations (reverse order; irreversible
    ones are skipped with a notice, not counted). Depth only satisfiable by
    reverting an irreversible migration → exit 3, nothing done."""
    if args.count < 1:
        print("ERROR: down count must be >= 1.", file=sys.stderr)
        return EXIT_ERROR
    applied = fetch_applied()
    migrations = discover_migrations()
    applied_desc = [m for m in reversed(migrations) if m.key in applied]
    irreversible = [m for m in applied_desc if m.down_path is None]
    revertible = [m for m in applied_desc if m.down_path is not None]
    if args.count > len(revertible) and irreversible:
        for m in irreversible:  # pre-flight: refuse before touching anything
            print(f"REFUSAL: no .down.sql for {m.key} — it cannot be reverted.",
                  file=sys.stderr)
            if "drop_legacy" in m.name:
                print("  Irreversible by policy (see the migration header): "
                      "recovery path is restore-from-backup; Phase H "
                      "preconditions apply.", file=sys.stderr)
        print(f"Requested depth {args.count} exceeds the {len(revertible)} "
              "revertible migration(s). NOTHING was reverted.", file=sys.stderr)
        return EXIT_NO_DOWN
    for m in irreversible:
        print(f"note: {m.key} is irreversible (no .down.sql) — skipped, not "
              "counted.", file=sys.stderr)
    targets = revertible[:args.count]
    if not targets:
        if not args.json:
            print("Nothing to revert.")
        return EXIT_OK
    for m in targets:
        sql = ("BEGIN;\n" + m.down_path.read_text(encoding="utf-8") + "\n"
               f"DELETE FROM schema_migrations WHERE version = {_sql_str(m.key)};"
               "\nCOMMIT;\n")
        rc, _, err = _run_psql(sql)
        if rc != 0:
            print(f"FAILED reverting {m.key} (rc={rc}) — transaction rolled "
                  f"back:\n{err.strip()[:600]}", file=sys.stderr)
            return EXIT_ERROR
        if not args.json:
            print(f"reverted {m.key}")
    _json_out(args, {"reverted": [m.key for m in targets],
                     "skipped_irreversible": [m.key for m in irreversible]})
    return EXIT_OK


def cmd_verify(args: argparse.Namespace) -> int:
    from migrate_verify import cmd_verify as _verify  # lazy (see its header)
    return _verify(args)


def cmd_baseline(args: argparse.Namespace) -> int:
    if not args.json:
        print("Running verify before baseline (nothing is stamped on drift)…")
    from migrate_verify import run_verify_checks  # lazy (see its header)
    failed = [c for c in run_verify_checks() if not c.ok]
    if failed:
        for c in failed:
            print(f"FAIL {c.name}  ({c.detail})", file=sys.stderr)
        print("BASELINE REFUSED: verify found drift — fix the drift first; "
              "baseline only stamps a database that already matches the "
              "models + baseline migrations.", file=sys.stderr)
        return EXIT_DRIFT
    if not unexpected_tables():
        print("BASELINE REFUSED: no unexpected (legacy) tables found — this "
              "looks like a fresh install (or an already-migrated database), "
              "not pre-v3 production. Use `migrate.py up` instead (the "
              "baseline migrations are idempotent-safe).", file=sys.stderr)
        return EXIT_ERROR
    applied = fetch_applied()
    stampable = [m for m in discover_migrations()
                 if m.version < "0004" and m.key not in applied]
    who = os.environ.get("USER") or "baseline"
    for m in stampable:
        rc, _, err = _run_psql(
            "INSERT INTO schema_migrations (version, checksum, applied_at, "
            f"applied_by) VALUES ({_sql_str(m.key)}, {_sql_str(m.checksum)}, "
            "now(), " + _sql_str(who) + ") ON CONFLICT (version) DO NOTHING;")
        if rc != 0:
            print(f"FAILED stamping {m.key}: {err.strip()[:400]}",
                  file=sys.stderr)
            return EXIT_ERROR
        if not args.json:
            print(f"stamped {m.key} (baseline)")
    _json_out(args, {"stamped": [m.key for m in stampable]})
    print("0004 stays PENDING: 0004 drops legacy tables — applied "
          "deliberately in Phase H (PLAN_V3 §Phase H: prod stable >= 7 days "
          "+ verified backup < 24 h).")
    return EXIT_OK


# ── entry point ──────────────────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="migrate.py", description=(
            "Versioned SQL migration runner (ADR-0014). Connection via "
            "POSTGRES_* env vars or the repo-root .env via OPS_ENV "
            "(docker-exec mode by default; set POSTGRES_CONTAINER=\"\" for "
            "direct psql)."))
    parser.add_argument("--json", action="store_true", dest="json_global",
                        help="machine-readable JSON output (status/verify)")
    sub = parser.add_subparsers(dest="command", required=True)

    def mk(name: str, help_: str):
        sp = sub.add_parser(name, help=help_)
        sp.add_argument("--json", action="store_true", dest="json_sub",
                        default=False,
                        help="machine-readable JSON output (same as global)")
        return sp

    mk("status", "list applied/pending + checksum state")
    up = mk("up", "apply pending migrations in order")
    up.add_argument("--dry-run", action="store_true", help="list only")
    up.add_argument("--yes", action="store_true",
                    help="skip the drop_legacy confirmation pause (DEPRECATED: "
                         "use --confirm-drop-legacy for 0004; --yes is kept "
                         "for backwards compat but no longer pauses.)")
    # [phase-0.T0.12] 0004_drop_legacy_tables is irreversible (no .down.sql) —
    # it requires an EXPLICIT opt-in flag, plus either a verified backup on
    # record or --force (clean env with no data). The 5s auto-pause is removed.
    up.add_argument("--confirm-drop-legacy", action="store_true",
                    help="REQUIRED to apply 0004_drop_legacy_tables. The "
                         "deletion is permanent (no .down.sql); recovery path "
                         "is restore-from-backup.")
    up.add_argument("--force", action="store_true",
                    help="override the backup_state.json check for --confirm-"
                         "drop-legacy on a clean environment with no data to "
                         "lose (fresh installs, CI). NEVER use on production.")
    down = mk("down", "revert the last N migrations")
    down.add_argument("count", type=int, nargs="?", default=1)
    mk("baseline", "stamp 0001..0003 on an existing pre-v3 production DB")
    mk("verify", "drift check (exit 0 clean / 1 drift)")
    # [V18.1/PHASE_F7] preflight: تقرير واحد جاهز للنسخ (الأعلام المطلوبة
    # + الأمر الصحيح + حالة checksum + verify) — باب خروج 0/2 صريح.
    mk("preflight", "[V18.1/F7-2] one report: pending/0004 flags/checksums/"
                     "the exact command to run/verify — exit 0 clean, "
                     "2 needs operator attention")
    # [V18.1/PHASE_F7] rebaseline: فك قفل checksum الموثّق بعد تصريح صريح
    reb = mk("rebaseline", "[V18.1/F7-3] re-stamp the checksum of ONE "
                            "APPLIED migration after a deliberate "
                            "post-apply file edit (unlocks TAMPER REFUSAL)")
    reb.add_argument("version", help="e.g. 0010 (must be APPLIED)")
    reb.add_argument(REBASELINE_FLAG_DEST, action="store_true",
                     required=False,
                     help="explicit operator attestation that the modified "
                          "file was manually verified — without it the "
                          "command refuses")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    args.json = bool(getattr(args, "json_global", False)
                     or getattr(args, "json_sub", False))
    cfg = get_config(refresh=True)
    if not cfg.db:
        print("ERROR: POSTGRES_DB is not set (env or .env) — refusing to run.",
              file=sys.stderr)
        return EXIT_ERROR
    try:
        # [V18.1/PHASE_F7] الأمران الجديدان عبر الوحدة الشقيقة (استيراد
        # كسول بنمط migrate_verify — الفصل احتراماً لحد الـ500 سطر).
        if args.command in ("preflight", "rebaseline"):
            import migrate_preflight
            from migrate_preflight import (
                cmd_preflight, cmd_rebaseline)
            # تمرير الوحدة المستدعية صراحةً (تعمل رقع اختبار T12 على
            # النسخة المحمّلة نفسها — monkeypatch على main() يصل للأوامر)
            migrate_preflight.set_caller(sys.modules[__name__])
            ensure_bookkeeping_table()  # IF NOT EXISTS, every invocation
            if args.command == "preflight":
                return cmd_preflight(args)
            return cmd_rebaseline(args)
        ensure_bookkeeping_table()  # IF NOT EXISTS, every invocation
        if args.command == "status":
            return cmd_status(args)
        if args.command == "up":
            return cmd_up(args)
        if args.command == "down":
            return cmd_down(args)
        if args.command == "baseline":
            return cmd_baseline(args)
        return cmd_verify(args)
    except RunnerError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
