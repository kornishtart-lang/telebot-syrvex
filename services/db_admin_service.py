"""
services/db_admin_service.py — [Phase E / PLAN_V3 §Step E.2]
Data layer for the "🗄 قاعدة البيانات / Database" admin panel.

Design contract (PROMPT_PHASE_E):
  * The HANDLER stays thin — every DB query, filesystem read/write and audit
    row lives HERE (services-layer convention, like catalog_service /
    analytics_service). No raw SQL in the handler.
  * READ-ONLY view queries only, except the three explicitly contracted
    actions: backup-now trigger file, VACUUM ANALYZE (advisory-locked,
    autocommit), stuck-order cleanup (one transaction, mirroring
    ops/db/ops_sql/cleanup_stuck_orders.sql semantics EXACTLY).
  * R-E4 (amended by ADR-0019, v4 Phase D): NO migration execution, NO data
    deletion from inside Telegram — those stay host-side (the panel text
    carries the exact host command; the service never runs them). In-bot
    RESTORE is now permitted EXCLUSIVELY via the guarded sidecar protocol
    (request → pause-handshake → safety backup → verified restore → sanity →
    auto-rollback), SUPER_ADMIN + typed YYYYMMDD confirmation. The service
    layer writes the data-only `restore_cmd`/`paused_ack`/`verify_cmd` files
    and polls `restore_state.json` (read-only); it never executes SQL,
    never decrypts, never touches GPG material. See `request_restore_*`
    methods below + `docs/adr/0019-guarded-inbot-restore.md` for the full
    protocol and the runbook `docs/runbooks/restore-from-telegram.md`.
  * R-E5: the bot NEVER writes backups. "Backup now" writes ONLY the
    /backup_cmds/trigger_backup protocol file and polls for the sidecar's
    trigger_done ack (ops/backup/backup_trigger_poll.sh).
  * R-E6: no secrets in any returned payload — hosts appear as names/paths,
    artifacts as name+size+sha. State files are secret-free by R11.
  * Every query degrades gracefully (None / [] / {"ok": False, ...}) — a
    catalog query must never traceback to the admin. PostgreSQL-only
    catalogs (pg_stat_*, information_schema, schema_migrations) simply
    return the unknown shape on SQLite/dev.

Audit events written here (house pattern: db_manager.add_audit_log):
  db_backup_triggered · db_backup_downloaded · db_maintenance_run ·
  db_stuck_orders_cleaned — operator id + parameters in the details string.
  [Phase D / ADR-0019] restore audit events (the guarded protocol):
  db_restore_requested · db_restore_safety_backup_done ·
  db_restore_completed · db_restore_failed · db_restore_rolled_back —
  admin_id + artifact name in details (never secrets).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, select, text

from database.manager import db_manager
from database.models import Base

logger = logging.getLogger(__name__)


# ── constants (PLAN_V3 Appendix D / §Step E.2) ──────────────────────────────

# The 14 live ORM tables (asserted == 14 by tests; PLAN_V3 "expected 14").
# Base.metadata.tables preserves model-definition order and — unlike
# sorted_tables — never warns about the known inventory_items↔orders FK
# cycle (that cycle is intentional: post_update link, models.py).
_ORM_TABLES: Tuple[str, ...] = tuple(Base.metadata.tables.keys())
EXPECTED_LIVE_TABLES = len(_ORM_TABLES)

# Phase B store: 0001..0004 (the bot image does not ship scripts/ — the
# count is a known constant, PLAN_V3 §Step E.2 "pending = 4 − applied").
KNOWN_MIGRATION_COUNT = 4

# Backup-age indicators — MUST stay in sync with the watchdog thresholds
# (scheduler/watchdog_jobs.py) and monitoring/prometheus-rules.yml; parity
# is enforced by tests/core/test_admin_database.py.
BACKUP_FRESH_HOURS = 25.0     # 🟢 below this
BACKUP_WARN_HOURS = 32.0      # 🟡 below this, 🔴 worse
DRILL_FRESH_HOURS = 192.0     # 8 days — 🟢 below this

# Telegram document ceiling (ADR-0015 / backup.sh TELEGRAM_MAX_SIZE_MB).
BACKUP_DOWNLOAD_LIMIT_BYTES = 50 * 1024 * 1024

# Backup-now trigger protocol (ops/backup/backup_trigger_poll.sh): the sidecar
# polls every minute, so 90 s patience covers one poll cycle + a short run.
BACKUP_POLL_INTERVAL_S = 3.0
BACKUP_POLL_PATIENCE_S = 90.0

# [Phase D / ADR-0019] Guarded in-bot restore protocol constants.
# Rate limit (mirrors the sidecar's RESTORE_RATE_LIMIT_MINUTES).
RESTORE_RATE_LIMIT_MINUTES = 10
# Pause-handshake patience: the bot writes paused_ack immediately after
# setting MAINTENANCE; the sidecar waits ≤ 90 s for it. The bot's poll for
# the safety_backup_done phase can take longer (a real backup run), so the
# restore poll patience is generous (10 min) — the sidecar's own
# restore_state.json records every phase transition.
RESTORE_PAUSE_HANDSHAKE_S = 90.0
RESTORE_POLL_INTERVAL_S = 4.0
RESTORE_POLL_PATIENCE_S = 600.0   # 10 min — covers safety backup + restore + sanity
# Restore state-file phases (must match restore_guarded.sh).
RESTORE_PHASES = (
    "received", "paused", "safety_backup_done",
    "verifying", "restoring", "sanity",
    "done", "failed", "rolled_back", "rate_limited",
)
RESTORE_TERMINAL_PHASES = ("done", "failed", "rolled_back", "rate_limited")
# Cloud state file (for the artifact list merge — Phase C cloud_state.json).
DEFAULT_CLOUD_STATE_FILE = "/backups/cloud_state.json"
DEFAULT_RESTORE_STATE_FILE = "/backup_cmds/restore_state.json"
# Artifact name pattern (must match the sidecar's restrictive grep).
RESTORE_ARTIFACT_RE = re.compile(
    r"^db_backup_[a-z]+_[0-9A-Za-zTZ._-]+\.sql\.gz\.gpg$")

# Stuck-order cleanup — mirrors ops/db/ops_sql/cleanup_stuck_orders.sql EXACTLY
# (status transitions + the same reject_reason text; the SQL file performs
# no financial-log/wallet writes — PENDING/NEW orders are unpaid, refunds
# exist only for PAID/COMPLETED, see order_payment_service.refund_order).
STUCK_ORDER_DAYS = 30
# [P3-V2 / AD-6] السبب صار لكل زبون بلغته (مفتاح adm_db_stuck_reason) —
# الثابت يبقى مرجع النص العربي لأداة SQL اليدوية ops/db/ops_sql/… فقط.
STUCK_ORDER_REASON = "إلغاء تلقائي — طلب عالق أكثر من 30 يوماً بدون معالجة"

# PostgreSQL variant — verbatim semantics of ops/db/ops_sql/cleanup_stuck_orders.sql
# (NOW() - INTERVAL '30 days' computed server-side) — PREVIEW (COUNT) only:
# [P3-V2 / AD-6] the destructive UPDATE moved to the ORM below (per-language
# reasons + operator_id + affected list for out-of-transaction notifications).
STUCK_COUNT_SQL_PG = (
    "SELECT count(*) FROM orders "
    "WHERE status IN ('PENDING', 'NEW') "
    "AND created_at < NOW() - INTERVAL '30 days'"
)
# SQLite variant (unit tests / dev) — same semantics, sqlite datetime().
STUCK_COUNT_SQL_LITE = (
    "SELECT count(*) FROM orders "
    "WHERE status IN ('PENDING', 'NEW') "
    "AND created_at < datetime('now', '-30 days')"
)

# Advisory-lock key for VACUUM ANALYZE — distinct from the watchdog's 0x0DBA
# (scheduler/watchdog_jobs.WATCHDOG_LOCK_KEY): 0x0DBB. Two bot instances
# never run maintenance concurrently (with_advisory_lock, fail-closed).
DB_MAINTENANCE_LOCK_KEY = 0x0DBB

# Paths (env-overridable for tests — mirrors monitoring/backup_metrics.py):
#   /backups           — ro mount in the bot container (state + artifacts)
#   /backup_cmds       — rw mount, the ONLY backup-related write surface
DEFAULT_BACKUP_STATE_FILE = "/backups/backup_state.json"
DEFAULT_DRILL_STATE_FILE = "/backups/drill_state.json"
DEFAULT_BACKUP_CMDS_DIR = "/backup_cmds"
DEFAULT_BACKUP_DIR = "/backups"


# ── small helpers (never raise) ─────────────────────────────────────────────

def _backup_state_path() -> str:
    return os.getenv("BACKUP_STATE_FILE", DEFAULT_BACKUP_STATE_FILE)


def _drill_state_path() -> str:
    return os.getenv("DRILL_STATE_FILE", DEFAULT_DRILL_STATE_FILE)


def _backup_cmds_dir() -> str:
    return os.getenv("BACKUP_CMDS_DIR", DEFAULT_BACKUP_CMDS_DIR)


def _backup_artifacts_dir() -> str:
    return os.getenv("BACKUP_DIR", DEFAULT_BACKUP_DIR)


def _load_json(path: str) -> Optional[Any]:
    """Load a JSON file; missing/unreadable/corrupt → None (never raises)."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return None
    except Exception as exc:
        logger.warning("db_admin_service: could not read %s (%s)", path, exc)
        return None


def _is_postgres() -> bool:
    """True when the live engine targets PostgreSQL (prod/staging)."""
    try:
        return str(db_manager.engine.url).startswith("postgresql")
    except Exception:
        return False


def _epoch(iso_value: Any) -> float:
    """ISO-8601 → epoch seconds (0.0 = unknown). Reuses the Phase-C parser."""
    from monitoring.backup_metrics import parse_iso8601_epoch

    return parse_iso8601_epoch(iso_value)


def humanize_bytes(size_bytes: Optional[int]) -> str:
    """1234567 → '1.2 MB' (display-only; None/negative → '—')."""
    try:
        n = int(size_bytes)
    except (TypeError, ValueError):
        return "—"
    if n < 0:
        return "—"
    if n < 1024:
        return f"{n} B"
    for unit in ("KB", "MB", "GB", "TB"):
        n /= 1024.0
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}"
    return "—"


def _fmt_ts(iso_value: Any) -> str:
    """Localized-safe timestamp rendering ('2026-10-31 09:20 UTC' / '—')."""
    epoch = _epoch(iso_value)
    if epoch <= 0:
        return "—"
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime(
        "%Y-%m-%d %H:%M UTC")


async def _audit(admin_id: int, action: str, details: Dict[str, Any]) -> None:
    """Audit row via the house facade (services-layer convention).

    Failure never breaks the admin flow — audit problems are logged, not
    raised (same policy as services/audit_service.py).
    """
    try:
        await db_manager.add_audit_log(
            admin_id=admin_id,
            action=action,
            target_type="DATABASE",
            target_id="0",
            details=json.dumps(details, ensure_ascii=False, default=str),
        )
    except Exception as exc:
        logger.error(
            "db_admin_service: audit write failed for %s: %s", action, exc,
            exc_info=True,
        )


class DbAdminService:
    """Read-only DB panel data + the three contracted admin actions."""

    # ════════════════════════════════════════════════════════════════════
    # STATUS VIEW (§Step E.2.1) — every section degrades to unknown/None
    # ════════════════════════════════════════════════════════════════════

    async def get_pg_version_and_uptime(self) -> Dict[str, Any]:
        """PG version string + uptime (pg_postgres_start_time). Never raises."""
        try:
            async with db_manager.get_session() as session:
                row = (await session.execute(text(
                    "SELECT version(), pg_postgres_start_time(), "
                    "now() - pg_postgres_start_time()"
                ))).one()
            version = str(row[0]).split(" on ")[0]  # strip host arch (R-E6)
            started = row[1]
            uptime = row[2]
            if hasattr(uptime, "total_seconds"):
                seconds = int(uptime.total_seconds())
                uptime_h = f"{seconds // 86400}d {(seconds % 86400) // 3600}h"
            else:
                uptime_h = str(uptime)
            started_s = _fmt_ts(
                started.isoformat() if hasattr(started, "isoformat")
                else str(started))
            return {"version": version, "started": started_s, "uptime": uptime_h}
        except Exception as exc:
            logger.debug("get_pg_version_and_uptime degraded: %s", exc)
            return {"version": None, "started": None, "uptime": None}

    async def get_db_size_bytes(self) -> Optional[int]:
        """pg_database_size(current_database()) — None when unavailable."""
        try:
            async with db_manager.get_session() as session:
                size = (await session.execute(text(
                    "SELECT pg_database_size(current_database())"
                ))).scalar()
            return int(size)
        except Exception as exc:
            logger.debug("get_db_size_bytes degraded: %s", exc)
            return None

    async def get_top_tables(self, limit: int = 10) -> List[Dict[str, Any]]:
        """Top tables by pg_total_relation_size + EXACT row counts.

        Exact COUNT(*) per table (PLAN_V3 §Step E.2: "pick exact counts,
        tables are small") — counted ONLY for tables present in the ORM
        metadata (whitelist → identifier injection impossible).
        """
        try:
            async with db_manager.get_session() as session:
                rows = (await session.execute(text(
                    "SELECT c.relname AS table_name, "
                    "pg_total_relation_size(c.oid) AS total_size "
                    "FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'public' AND c.relkind = 'r' "
                    "ORDER BY total_size DESC LIMIT :lim"
                ), {"lim": limit})).all()
        except Exception as exc:
            logger.debug("get_top_tables degraded: %s", exc)
            return []
        result: List[Dict[str, Any]] = []
        orm_names = set(_ORM_TABLES)
        for name, size in rows:
            rows_count: Optional[int] = None
            if name in orm_names:
                try:
                    table = Base.metadata.tables[name]
                    async with db_manager.get_session() as session:
                        rows_count = int((await session.execute(
                            select(func.count()).select_from(table)
                        )).scalar())
                except Exception as exc:
                    logger.debug("count(%s) degraded: %s", name, exc)
                    rows_count = None
            result.append({
                "name": str(name),
                "size_bytes": int(size or 0),
                "rows": rows_count,
            })
        return result

    async def get_connections(self) -> Dict[str, Optional[int]]:
        """pg_stat_activity count vs max_connections."""
        try:
            async with db_manager.get_session() as session:
                row = (await session.execute(text(
                    "SELECT (SELECT count(*) FROM pg_stat_activity), "
                    "(SELECT setting::int FROM pg_settings "
                    " WHERE name = 'max_connections')"
                ))).one()
            return {"used": int(row[0]), "max": int(row[1])}
        except Exception as exc:
            logger.debug("get_connections degraded: %s", exc)
            return {"used": None, "max": None}

    def get_pool_snapshot(self) -> Dict[str, int]:
        """Live pool gauges — reuses monitoring/pool_metrics (Phase D)."""
        from monitoring.pool_metrics import collect_pool_metrics

        return collect_pool_metrics()

    def get_ready_latency_ms(self) -> Optional[float]:
        """Last /ready SELECT 1 latency — reuses monitoring/db_metrics."""
        from monitoring.db_metrics import get_ready_query_seconds

        seconds = get_ready_query_seconds()
        return seconds if seconds > 0 else None

    async def get_migration_rows(self, limit: int = 10) -> List[Dict[str, Any]]:
        """Last applied rows from schema_migrations (newest first).

        [] when the table does not exist yet (SQLite dev, pre-baseline prod).
        """
        try:
            async with db_manager.get_session() as session:
                rows = (await session.execute(text(
                    "SELECT version, applied_at, duration_ms "
                    "FROM schema_migrations ORDER BY version DESC LIMIT :lim"
                ), {"lim": limit})).all()
            return [
                {
                    "version": str(r[0]),
                    "applied_at": _fmt_ts(
                        r[1].isoformat() if hasattr(r[1], "isoformat")
                        else str(r[1])),
                    "duration_ms": int(r[2]) if r[2] is not None else None,
                }
                for r in rows
            ]
        except Exception as exc:
            logger.debug("get_migration_rows degraded: %s", exc)
            return []

    async def get_table_drift(self) -> Dict[str, Any]:
        """Light drift: live BASE TABLE count in 'public' vs the ORM 14.

        live == 14 → fresh install (pre-migrations); 15 → + schema_migrations
        (expected post-Phase-B); > 15 → extra tables (the legacy leftovers
        still present on prod until the Phase-H drop migration) → flagged.
        """
        try:
            async with db_manager.get_session() as session:
                live = int((await session.execute(text(
                    "SELECT count(*) FROM information_schema.tables "
                    "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
                ))).scalar())
            expected = EXPECTED_LIVE_TABLES
            ok = expected <= live <= expected + 1  # + schema_migrations
            return {"live": live, "expected": expected, "ok": ok}
        except Exception as exc:
            logger.debug("get_table_drift degraded: %s", exc)
            return {"live": None, "expected": EXPECTED_LIVE_TABLES, "ok": None}

    async def get_status_view(self) -> Dict[str, Any]:
        """Aggregate the whole Status view (each part fails independently)."""
        version_block = await self.get_pg_version_and_uptime()
        return {
            "pg": version_block,
            "db_size_bytes": await self.get_db_size_bytes(),
            "top_tables": await self.get_top_tables(limit=10),
            "connections": await self.get_connections(),
            "pool": self.get_pool_snapshot(),
            "ready_latency_ms": self.get_ready_latency_ms(),
            "migrations": {
                "applied": await self.get_migration_rows(limit=10),
                "pending": self.get_pending_migration_count(
                    await self.get_applied_total()),
            },
            "drift": await self.get_table_drift(),
        }

    @staticmethod
    def get_pending_migration_count(applied_total: Optional[int]) -> Optional[int]:
        """pending = 4 − applied (None when schema_migrations is unreadable)."""
        if applied_total is None:
            return None
        pending = KNOWN_MIGRATION_COUNT - applied_total
        return pending if pending >= 0 else 0

    # ════════════════════════════════════════════════════════════════════
    # BACKUPS VIEW (§Step E.2.2) — state files only (ro /backups mount)
    # ════════════════════════════════════════════════════════════════════

    @staticmethod
    def backup_age_indicator(age_seconds: Optional[float]) -> Optional[str]:
        """🟢 <25 h · 🟡 <32 h · 🔴 worse · None = unknown."""
        if age_seconds is None or age_seconds < 0:
            return None
        if age_seconds < BACKUP_FRESH_HOURS * 3600:
            return "green"
        if age_seconds < BACKUP_WARN_HOURS * 3600:
            return "yellow"
        return "red"

    def get_backups_view(self, now: Optional[float] = None) -> Dict[str, Any]:
        """Backup + drill state, ages and indicators (never raises)."""
        if now is None:
            now = time.time()
        state = _load_json(_backup_state_path())
        drill = _load_json(_drill_state_path())

        view: Dict[str, Any] = {
            "state_missing": state is None,
            "drill_missing": drill is None,
            "last_success": None,
            "last_success_age_s": None,
            "last_success_indicator": None,
            "last_attempt": None,
            "last_status": None,
            "artifact": None,
            "size_bytes": None,
            "sha256": None,
            "triggered_by": None,
            "tier_counts": {},
            "drill_status": None,
            "drill_last_run": None,
            "drill_age_s": None,
            "drill_indicator": None,
        }
        if isinstance(state, dict):
            last_success = state.get("last_success")
            epoch = _epoch(last_success)
            age = max(0.0, now - epoch) if epoch > 0 else None
            view.update({
                "last_success": _fmt_ts(last_success),
                "last_success_age_s": age,
                "last_success_indicator": (
                    self.backup_age_indicator(age) if age is not None else None),
                "last_attempt": _fmt_ts(state.get("last_attempt")),
                "last_status": state.get("last_status"),
                "artifact": state.get("last_artifact"),
                "size_bytes": state.get("last_size_bytes"),
                "sha256": state.get("sha256"),
                "triggered_by": state.get("triggered_by"),
                "tier_counts": state.get("tier_counts") or {},
            })
        if isinstance(drill, dict):
            drill_run = drill.get("last_run")
            drill_epoch = _epoch(drill_run)
            drill_age = max(0.0, now - drill_epoch) if drill_epoch > 0 else None
            view.update({
                "drill_status": drill.get("last_status"),
                "drill_last_run": _fmt_ts(drill_run),
                "drill_age_s": drill_age,
                # A failed drill must not show a green age (Phase C rule —
                # only last_status == "ok" counts as a green drill).
                "drill_indicator": (
                    "green" if (
                        drill.get("last_status") == "ok" and drill_age is not None
                        and drill_age < DRILL_FRESH_HOURS * 3600)
                    else None),
            })
        return view

    # ── Backup now: the ONLY thing the bot writes in this phase (R-E5) ──

    def trigger_paths(self) -> Tuple[str, str]:
        """(trigger_backup, trigger_done) paths on the backup_cmds volume."""
        cmds_dir = _backup_cmds_dir()
        return (
            os.path.join(cmds_dir, "trigger_backup"),
            os.path.join(cmds_dir, "trigger_done"),
        )

    async def trigger_backup_now(
        self,
        admin_id: int,
        poll_interval: float = BACKUP_POLL_INTERVAL_S,
        patience: float = BACKUP_POLL_PATIENCE_S,
        sleep: Any = asyncio.sleep,
        now: Any = time.time,
    ) -> Dict[str, Any]:
        """Write the trigger file, then poll for the sidecar's ack.

        Protocol (ops/backup/backup_trigger_poll.sh): the poller runs every
        minute, reads the payload as DATA ONLY, runs backup.sh --tier manual
        --triggered-by admin:<id>, writes trigger_done (atomic JSON ack:
        status/tier/admin_id/ts/artifact/error) and removes the trigger.

        Returns one of:
          {"status": "already_queued"}                      — trigger present
          {"status": "trigger_error", "error": str}         — could not write
          {"status": "ok"|"failed", "ack": {...}, "state": {...},
           "duration_s": float}                             — ack received
          {"status": "timeout", "duration_s": float}        — patience spent

        Audit: db_backup_triggered with the outcome (skipped for
        already_queued — no new trigger was written).
        """
        trigger_file, done_file = self.trigger_paths()
        if os.path.exists(trigger_file):
            return {"status": "already_queued"}

        t0 = now()
        try:
            os.makedirs(os.path.dirname(trigger_file), exist_ok=True)
            payload = json.dumps({"admin_id": int(admin_id), "tier": "manual"})
            tmp_file = trigger_file + ".tmp"
            fd = os.open(tmp_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
            # [fix-20261118 cross-visibility] 0640 (not 0600): /backup_cmds is
            # setgid backupcmd(2999) — group read lets the sidecar (user
            # `backup`) read the payload; symmetric with trigger_done 640.
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp_file, trigger_file)  # atomic publish
        except OSError as exc:
            logger.error("trigger_backup write failed: %s", exc)
            await _audit(admin_id, "db_backup_triggered", {
                "tier": "manual", "outcome": "trigger_error",
                "error": str(exc),
            })
            return {"status": "trigger_error", "error": str(exc)}

        deadline = t0 + patience
        while now() < deadline:
            await sleep(poll_interval)
            # Accept only a FRESH ack: the poller removes trigger_done before
            # each run, so a done-file newer than our trigger is ours.
            if os.path.exists(done_file):
                try:
                    if os.path.getmtime(done_file) >= t0 - 5:
                        ack = _load_json(done_file) or {}
                        await _audit(admin_id, "db_backup_triggered", {
                            "tier": "manual",
                            "outcome": str(ack.get("status", "unknown")),
                            "artifact": ack.get("artifact"),
                            "duration_s": round(now() - t0, 1),
                        })
                        return {
                            "status": str(ack.get("status", "unknown")),
                            "ack": ack,
                            "state": _load_json(_backup_state_path()),
                            "duration_s": round(now() - t0, 1),
                        }
                except OSError:
                    continue  # raced with the poller — keep polling

        await _audit(admin_id, "db_backup_triggered", {
            "tier": "manual", "outcome": "timeout",
            "duration_s": round(now() - t0, 1),
        })
        return {"status": "timeout", "duration_s": round(now() - t0, 1)}

    # ── Download last backup (.gpg only, ≤ 50 MB) ────────────────────────

    def get_last_artifact(self) -> Dict[str, Any]:
        """Locate the last encrypted artifact for the download button.

        R-E5: ONLY the encrypted .gpg artifact is ever returned — anything
        else in the state (or a non-.gpg name) is rejected as invalid.
        The artifact filename is basename()-guarded (no traversal).
        """
        state = _load_json(_backup_state_path())
        if not isinstance(state, dict):
            return {"path": None, "size_bytes": None, "error": "missing_state"}
        artifact = state.get("last_artifact")
        if not artifact or not str(artifact).endswith(".gpg"):
            return {"path": None, "size_bytes": None, "error": "invalid"}
        path = os.path.join(
            _backup_artifacts_dir(), os.path.basename(str(artifact)))
        if not os.path.isfile(path):
            return {"path": path, "size_bytes": None, "error": "missing"}
        try:
            size = os.path.getsize(path)
        except OSError as exc:
            logger.warning("get_last_artifact stat failed: %s", exc)
            return {"path": path, "size_bytes": None, "error": "missing"}
        if size > BACKUP_DOWNLOAD_LIMIT_BYTES:
            return {"path": path, "size_bytes": size, "error": "too_large"}
        return {"path": path, "size_bytes": size, "error": None}

    async def log_backup_download(
        self, admin_id: int, artifact: str, size_bytes: int, ok: bool,
    ) -> None:
        """Audit db_backup_downloaded (called by the handler after the send)."""
        await _audit(admin_id, "db_backup_downloaded", {
            "artifact": artifact,
            "size_bytes": size_bytes,
            "outcome": "ok" if ok else "failed",
        })

    # ════════════════════════════════════════════════════════════════════
    # MAINTENANCE VIEW (§Step E.2.3)
    # ════════════════════════════════════════════════════════════════════

    @staticmethod
    def orm_table_names() -> Tuple[str, ...]:
        """The live tables list (the 14 ORM tables — self-updating)."""
        return _ORM_TABLES

    async def _sum_dead_tuples(self) -> Optional[int]:
        """Σ n_dead_tup from pg_stat_user_tables (None = unavailable)."""
        try:
            async with db_manager.get_session() as session:
                total = (await session.execute(text(
                    "SELECT coalesce(sum(n_dead_tup), 0) "
                    "FROM pg_stat_user_tables"
                ))).scalar()
            return int(total)
        except Exception as exc:
            logger.debug("_sum_dead_tuples degraded: %s", exc)
            return None

    async def _vacuum_inner(self) -> Dict[str, Any]:
        """VACUUM ANALYZE the live tables on ONE autocommit connection.

        VACUUM cannot run inside a transaction — the dedicated connection is
        switched to AUTOCOMMIT before the first statement (PLAN_V3 §Step E.2).
        """
        dead_before = await self._sum_dead_tuples()
        started = time.monotonic()
        vacuumed: List[str] = []
        async with db_manager.engine.connect() as conn:
            await conn.execution_options(isolation_level="AUTOCOMMIT")
            for name in _ORM_TABLES:  # ORM metadata allowlist; not user input.
                quoted = conn.dialect.identifier_preparer.quote(name)
                await conn.exec_driver_sql(f"VACUUM ANALYZE {quoted}")
                vacuumed.append(name)
        duration_s = round(time.monotonic() - started, 1)
        dead_after = await self._sum_dead_tuples()
        return {
            "ok": True,
            "tables": vacuumed,
            "table_count": len(vacuumed),
            "dead_before": dead_before,
            "dead_after": dead_after,
            "duration_s": duration_s,
        }

    async def run_vacuum_analyze(self, admin_id: Optional[int] = None) -> Dict[str, Any]:
        """Advisory-locked VACUUM ANALYZE + audit row db_maintenance_run.

        Fail-closed on the lock (another instance is maintaining → skip),
        PostgreSQL-only (SQLite dev/tests get a clean "postgres_only" card,
        never a traceback).
        """
        if not _is_postgres():
            return {"ok": False, "error": "postgres_only"}
        from scheduler.advisory_lock import with_advisory_lock

        result = await with_advisory_lock(
            DB_MAINTENANCE_LOCK_KEY, self._vacuum_inner)
        if result is None:
            # Lock held elsewhere or lock path failed — nothing was executed.
            return {"ok": False, "error": "lock_busy"}
        if admin_id is not None:
            await _audit(admin_id, "db_maintenance_run", {
                "action": "vacuum_analyze",
                "tables": result["table_count"],
                "dead_before": result["dead_before"],
                "dead_after": result["dead_after"],
                "duration_s": result["duration_s"],
            })
        return result

    # ── Stuck-orders cleanup (mirrors ops/db/ops_sql/cleanup_stuck_orders.sql) ──

    @staticmethod
    def stuck_cleanup_statements() -> Tuple[str, str]:
        """(count_sql, update_sql) for the CURRENT backend — PREVIEW only.

        [P3-V2 / AD-6] The destructive UPDATE moved to the ORM in
        ``cleanup_stuck_orders`` (per-language reasons + operator_id +
        the affected list for out-of-transaction notifications); the raw
        count SQL stays the preview path (verbatim semantics of
        ops/db/ops_sql/cleanup_stuck_orders.sql: same statuses, same
        30-day window computed server-side). Returned update_sql is now
        always the empty string (kept in the tuple for signature compat).
        """
        if _is_postgres():
            return STUCK_COUNT_SQL_PG, ""
        return STUCK_COUNT_SQL_LITE, ""

    async def preview_stuck_orders(self) -> int:
        """Count of PENDING/NEW orders older than 30 days (preview)."""
        count_sql, _ = self.stuck_cleanup_statements()
        try:
            async with db_manager.get_session() as session:
                return int((await session.execute(text(count_sql))).scalar())
        except Exception as exc:
            logger.error("preview_stuck_orders failed: %s", exc)
            return -1  # -1 = query failed → handler shows the error card

    async def cleanup_stuck_orders(self, admin_id: int) -> Dict[str, Any]:
        """Cancel stuck orders in ONE transaction + audit row.

        [P3-V2 / AD-6] Same semantics as ops/db/ops_sql/
        cleanup_stuck_orders.sql (PENDING/NEW older than 30 days →
        CANCELLED, unpaid statuses only — no refund writes), now with the
        AD-06 obligations: every affected order records ``operator_id``,
        its reject_reason is stored in the TARGET CUSTOMER's language
        (grouped per language — the F2-c/V2-4 pattern), and the service
        returns the affected list (order_id/user_id/lang) so the HANDLER
        notifies each customer OUTSIDE the transaction (red line 8).
        """
        from datetime import timedelta

        from sqlalchemy import select as _select, update as _update

        from database.constants import OrderStatus
        from database.models import Order, User as UserModel
        from utils.translations import get_text

        affected_rows: list = []
        try:
            async with db_manager.get_session() as session:
                cutoff = datetime.now(timezone.utc) - timedelta(
                    days=STUCK_ORDER_DAYS)
                affected_rows = (await session.execute(
                    _select(Order.id, Order.user_id, UserModel.language)
                    .outerjoin(
                        UserModel, Order.user_id == UserModel.telegram_id)
                    .where(Order.status.in_(
                        [OrderStatus.PENDING, OrderStatus.NEW]))
                    .where(Order.created_at < cutoff.replace(tzinfo=None))
                )).all()

                by_lang: dict[str, list[int]] = {}
                for oid, uid, lang in affected_rows:
                    by_lang.setdefault(lang or "ar", []).append(oid)

                cancelled = 0
                for reason_lang, ids in by_lang.items():
                    result = await session.execute(
                        _update(Order).where(Order.id.in_(ids)).values(
                            status=OrderStatus.CANCELLED,
                            reject_reason=get_text(
                                "adm_db_stuck_reason", reason_lang,
                                days=STUCK_ORDER_DAYS),
                            operator_id=admin_id,
                        ))
                    cancelled += int(result.rowcount or 0)
                await session.commit()
        except Exception as exc:
            logger.error("cleanup_stuck_orders failed: %s", exc, exc_info=True)
            return {"ok": False, "error": str(exc), "count": 0,
                    "affected": []}
        await _audit(admin_id, "db_stuck_orders_cleaned", {
            "cancelled": cancelled,
            "older_than_days": STUCK_ORDER_DAYS,
        })
        return {
            "ok": True,
            "count": cancelled,
            # للمعالج: إشعار كل متأثر خارج المعاملة (الخط الأحمر 8).
            "affected": [
                {"order_id": oid, "user_id": uid, "lang": lang or "ar"}
                for oid, uid, lang in affected_rows
            ],
        }

    # ════════════════════════════════════════════════════════════════════
    # MIGRATIONS VIEW (§Step E.2.4)
    # ════════════════════════════════════════════════════════════════════

    async def get_migrations_view(self) -> Dict[str, Any]:
        """Last 10 applied rows + pending count + light drift line."""
        return {
            "applied": await self.get_migration_rows(limit=10),
            "applied_total": await self.get_applied_total(),
            "drift": await self.get_table_drift(),
        }

    async def get_applied_total(self) -> Optional[int]:
        """Total applied rows in schema_migrations (None = table absent)."""
        try:
            async with db_manager.get_session() as session:
                total = (await session.execute(text(
                    "SELECT count(*) FROM schema_migrations"
                ))).scalar()
            return int(total)
        except Exception as exc:
            logger.debug("get_applied_total degraded: %s", exc)
            return None

    # ════════════════════════════════════════════════════════════════════
    # GUARDED IN-BOT RESTORE (Phase D / ADR-0019)
    # ──────────────────────────────────────────────────────────────────────
    # The bot is REQUESTOR + REPORTER only. The sidecar (restore_guarded.sh)
    # executes everything (safety backup, signature verify, decrypt, restore,
    # sanity, rollback). The bot writes data-only JSON command files on the
    # backup_cmds volume, polls restore_state.json (read-only), and runs
    # bot-side post-checks via the EXISTING db_manager read paths only
    # (SELECT 1 + expected table count). No SQL execution, no decrypt, no
    # GPG material, no docker socket (R-D1 / R11 / R12).
    # ════════════════════════════════════════════════════════════════════

    @staticmethod
    def _cloud_state_path() -> str:
        return os.getenv("CLOUD_STATE_FILE", DEFAULT_CLOUD_STATE_FILE)

    @staticmethod
    def _restore_state_path() -> str:
        return os.getenv("RESTORE_STATE_FILE", DEFAULT_RESTORE_STATE_FILE)

    def restore_protocol_paths(self) -> Dict[str, str]:
        """All Phase-D protocol files on the backup_cmds volume."""
        cmds = _backup_cmds_dir()
        return {
            "restore_cmd": os.path.join(cmds, "restore_cmd"),
            "paused_ack": os.path.join(cmds, "paused_ack"),
            "restore_state": os.path.join(cmds, "restore_state.json"),
            "verify_cmd": os.path.join(cmds, "verify_cmd"),
            "verify_done": os.path.join(cmds, "verify_done"),
        }

    def list_restore_artifacts(self, limit_per_tier: int = 10) -> List[Dict[str, Any]]:
        """Merge backup_state.json history + cloud_state.json (names/sizes/
        dates only) → list of artifact cards for the Restore view.

        R-E6: no secrets in any returned payload — names/sizes/timestamps/
        tier only. Drilled artifacts (matching drill_state.json's last
        artifact) get a `drill_verified: True` badge.
        """
        backup_state = _load_json(_backup_state_path()) or {}
        cloud_state = _load_json(self._cloud_state_path()) or {}
        drill_state = _load_json(_drill_state_path()) or {}
        drilled_name = None
        if isinstance(drill_state, dict):
            drilled_name = drill_state.get("artifact")

        seen: Dict[str, Dict[str, Any]] = {}
        # 1. backup_state.json — the single most-recent LOCAL artifact
        #    (last_artifact + its size/sha/tier). The history array carries
        #    no artifact names (only ts/tier/status/bytes), so it is not a
        #    source for the list; the canonical local artifact is last_artifact.
        if isinstance(backup_state, dict):
            last_artifact = backup_state.get("last_artifact")
            if last_artifact and str(last_artifact).endswith(".gpg"):
                seen[str(last_artifact)] = {
                    "name": str(last_artifact),
                    "size_bytes": backup_state.get("last_size_bytes"),
                    "sha256": backup_state.get("sha256"),
                    "tier": self._tier_from_name(str(last_artifact)),
                    "source": "local",
                    "ts": backup_state.get("last_success"),
                    "drill_verified": str(last_artifact) == drilled_name,
                }

        # 2. cloud_state.json tiers (names/sizes/modtimes only — R-E6/R11-cloud).
        if isinstance(cloud_state, dict):
            tiers = cloud_state.get("tiers") or {}
            if isinstance(tiers, dict):
                for tier_name, entries in tiers.items():
                    if not isinstance(entries, list):
                        continue
                    for entry in entries[:limit_per_tier]:
                        if not isinstance(entry, dict):
                            continue
                        name = str(entry.get("name") or "")
                        if not name or not name.endswith(".gpg"):
                            continue
                        if name in seen:
                            # Merge: cloud data supplements the local entry.
                            seen[name]["source"] = "local+cloud"
                            seen[name]["cloud_size"] = entry.get("size")
                            seen[name]["cloud_modtime"] = entry.get("modtime")
                            continue
                        seen[name] = {
                            "name": name,
                            "size_bytes": entry.get("size"),
                            "sha256": None,  # cloud list carries no hashes
                            "tier": tier_name,
                            "source": "cloud",
                            "ts": entry.get("modtime"),
                            "drill_verified": name == drilled_name,
                        }

        # Return as a list, sorted by ts desc (newest first).
        result = list(seen.values())
        result.sort(key=lambda a: a.get("ts") or "", reverse=True)
        return result

    @staticmethod
    def _tier_from_name(name: str) -> str:
        """db_backup_daily_... → 'daily' (or 'unknown')."""
        m = re.match(r"^db_backup_([a-z]+)_", name)
        return m.group(1) if m else "unknown"

    def artifact_code(self, artifact_name: str) -> Optional[str]:
        """Extract the YYYYMMDD code from an artifact name (for typed confirm).

        Returns the 8-digit code, or None if the name doesn't carry a
        parseable date. Used by the confirm-2 step: the admin must type
        exactly this code to launch the restore (R-D4).
        """
        if not artifact_name:
            return None
        # db_backup_<tier>_<YYYYMMDD>T<...>.sql.gz.gpg  (the canonical form)
        m = re.search(r"_(\d{8})T\d{4,}", artifact_name)
        if m:
            return m.group(1)
        # Fallback: any 8-digit run anywhere in the name.
        m = re.search(r"(\d{8})", artifact_name)
        return m.group(1) if m else None

    def validate_artifact_name(self, name: str) -> bool:
        """Closed-charset validation — must match the sidecar's pattern."""
        return bool(RESTORE_ARTIFACT_RE.match(name or ""))

    async def preflight_verify(
        self,
        admin_id: int,
        artifact: str,
        sleep: Any = asyncio.sleep,
        patience: float = 30.0,
        now: Any = time.time,
    ) -> Dict[str, Any]:
        """Write verify_cmd, poll verify_done (≤ 30 s), return the signature
        preflight result. The sidecar runs gpg --verify ONLY — no DB touch,
        no decrypt (R11: verify BEFORE decrypt).

        Returns:
          {"ok": True/False, "reason": str, "duration_s": float}
          {"status": "timeout"} — poller didn't write verify_done in time.
          {"status": "trigger_error", "error": str} — couldn't write verify_cmd.
        """
        paths = self.restore_protocol_paths()
        verify_cmd = paths["verify_cmd"]
        verify_done = paths["verify_done"]
        if os.path.exists(verify_done):
            try:
                os.remove(verify_done)
            except OSError:
                pass
        t0 = now()
        try:
            os.makedirs(os.path.dirname(verify_cmd), exist_ok=True)
            payload = json.dumps({
                "admin_id": int(admin_id), "artifact": str(artifact)})
            tmp = verify_cmd + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp, verify_cmd)
        except OSError as exc:
            logger.error("verify_cmd write failed: %s", exc)
            return {"status": "trigger_error", "error": str(exc)}

        deadline = t0 + patience
        while now() < deadline:
            await sleep(1.0)
            if os.path.exists(verify_done):
                try:
                    if os.path.getmtime(verify_done) >= t0 - 5:
                        result = _load_json(verify_done) or {}
                        return {
                            "ok": bool(result.get("ok")),
                            "reason": str(result.get("reason") or ""),
                            "duration_s": round(now() - t0, 1),
                        }
                except OSError:
                    continue
        return {"status": "timeout", "duration_s": round(now() - t0, 1)}

    def _restore_rate_limit_seconds(self) -> int:
        """Read RESTORE_RATE_LIMIT_MINUTES from env (default 10). Mirrors
        the sidecar's gate; both layers enforce independently."""
        try:
            minutes = int(os.getenv("RESTORE_RATE_LIMIT_MINUTES",
                                    str(RESTORE_RATE_LIMIT_MINUTES)))
            return max(1, minutes) * 60
        except (TypeError, ValueError):
            return RESTORE_RATE_LIMIT_MINUTES * 60

    def check_restore_rate_limit(self, now: float = None) -> Dict[str, Any]:
        """Returns {"ok": True} or {"ok": False, "retry_in_minutes": int}.

        The state is the mtime of the .restore_last_run sentinel on the
        backup_cmds volume (written by the sidecar's poller when it consumes
        a restore_cmd). Mirrors the sidecar's gate so a rate-limited restore
        is rejected at the bot layer BEFORE writing restore_cmd.
        """
        if now is None:
            now = time.time()
        paths = self.restore_protocol_paths()
        sentinel = os.path.join(os.path.dirname(paths["restore_cmd"]),
                                ".restore_last_run")
        if not os.path.exists(sentinel):
            return {"ok": True}
        try:
            last = os.path.getmtime(sentinel)
        except OSError:
            return {"ok": True}
        elapsed = now - last
        limit_s = self._restore_rate_limit_seconds()
        if elapsed < limit_s:
            remaining = max(1, int((limit_s - elapsed) / 60))
            return {"ok": False, "retry_in_minutes": remaining}
        return {"ok": True}

    async def request_restore(
        self,
        admin_id: int,
        artifact: str,
        code: str,
        set_maintenance: Any = None,
        clear_maintenance: Any = None,
        sleep: Any = asyncio.sleep,
        now: Any = time.time,
        poll_interval: float = RESTORE_POLL_INTERVAL_S,
        patience: float = RESTORE_POLL_PATIENCE_S,
        on_phase: Any = None,
    ) -> Dict[str, Any]:
        """Execute the guarded restore protocol from the bot side.

        Steps (the bot is REQUESTOR + REPORTER — the sidecar executes):
          1. audit db_restore_requested
          2. set StoreMode.MAINTENANCE (via set_maintenance callback)
          3. write paused_ack
          4. write restore_cmd (data-only JSON: admin_id + artifact + code)
          5. poll restore_state.json (≤ 10 min), invoking on_phase(phase, state)
             for each transition (the handler renders the progress card)
          6. on terminal phase: audit db_restore_completed|failed|rolled_back
             (+ db_restore_safety_backup_done when that phase is observed)
          7. bot-side post-checks via existing read paths (SELECT 1 + table
             count) — read-only, never execution
          8. clear StoreMode.MAINTENANCE (via clear_maintenance callback)
          9. return the final state dict

        The `set_maintenance` / `clear_maintenance` callbacks are async
        callables injected by the handler (so the service stays testable
        without depending on settings_service directly). `on_phase` is an
        async callable (phase_name, state_dict) -> None used to render the
        progress card.

        R-D1 / R-E4 (amended): no SQL execution, no decrypt, no GPG material,
        no docker socket. The bot writes ONLY data-only JSON files on the
        backup_cmds volume + reads restore_state.json + runs SELECT 1 / count
        via db_manager's existing read paths.
        """
        paths = self.restore_protocol_paths()
        restore_cmd = paths["restore_cmd"]
        paused_ack = paths["paused_ack"]
        state_file = paths["restore_state"]

        # Validate inputs (closed charset — must match the sidecar's greps).
        if not self.validate_artifact_name(artifact):
            await _audit(admin_id, "db_restore_failed", {
                "artifact": artifact, "reason": "invalid artifact name"})
            return {"status": "invalid_artifact"}
        if not (code and re.match(r"^\d{8}$", code)):
            await _audit(admin_id, "db_restore_failed", {
                "artifact": artifact, "reason": "invalid code format"})
            return {"status": "invalid_code"}
        # R-D4 defense in depth: the code must MATCH the artifact's YYYYMMDD.
        # The handler already compares typed vs expected; the service double-
        # checks so a buggy caller can never bypass the typed confirmation.
        expected_code = self.artifact_code(artifact) or ""
        if expected_code and code != expected_code:
            await _audit(admin_id, "db_restore_failed", {
                "artifact": artifact,
                "reason": "code_mismatch",
                "expected": expected_code})
            return {"status": "code_mismatch", "expected": expected_code}
        # Rate limit guard (mirrors the sidecar's gate).
        rl = self.check_restore_rate_limit()
        if not rl.get("ok"):
            await _audit(admin_id, "db_restore_failed", {
                "artifact": artifact,
                "reason": "rate_limited",
                "retry_in_minutes": rl.get("retry_in_minutes")})
            return {"status": "rate_limited",
                    "retry_in_minutes": rl.get("retry_in_minutes")}

        await _audit(admin_id, "db_restore_requested", {
            "artifact": artifact, "code": code})

        # 1. set MAINTENANCE (callback injected by the handler).
        if set_maintenance is not None:
            try:
                await set_maintenance()
            except Exception as exc:
                logger.error("set_maintenance failed: %s", exc)
                await _audit(admin_id, "db_restore_failed", {
                    "artifact": artifact, "reason": "maintenance_set_failed"})
                return {"status": "failed",
                        "reason": "maintenance_set_failed"}

        # 2. write paused_ack (the sidecar is waiting ≤ 90 s for this).
        try:
            os.makedirs(os.path.dirname(paused_ack), exist_ok=True)
            tmp = paused_ack + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write("{}\n")
            os.replace(tmp, paused_ack)
        except OSError as exc:
            logger.error("paused_ack write failed: %s", exc)
            await _audit(admin_id, "db_restore_failed", {
                "artifact": artifact, "reason": "paused_ack_write_failed"})
            if clear_maintenance is not None:
                try:
                    await clear_maintenance()
                except Exception:
                    pass
            return {"status": "failed", "reason": "paused_ack_write_failed"}

        # 3. write restore_cmd (data-only JSON: admin_id + artifact + code).
        try:
            tmp = restore_cmd + ".tmp"
            payload = json.dumps({
                "admin_id": int(admin_id),
                "artifact": str(artifact),
                "code": str(code),
            })
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp, restore_cmd)
        except OSError as exc:
            logger.error("restore_cmd write failed: %s", exc)
            await _audit(admin_id, "db_restore_failed", {
                "artifact": artifact, "reason": "restore_cmd_write_failed"})
            try:
                os.remove(paused_ack)
            except OSError:
                pass
            if clear_maintenance is not None:
                try:
                    await clear_maintenance()
                except Exception:
                    pass
            return {"status": "failed", "reason": "restore_cmd_write_failed"}

        # 4. poll restore_state.json (≤ 10 min).
        t0 = now()
        deadline = t0 + patience
        last_phase = None
        safety_backup_audited = False
        final_state: Dict[str, Any] = {"status": "timeout"}
        while now() < deadline:
            await sleep(poll_interval)
            state = _load_json(state_file)
            if not isinstance(state, dict):
                continue
            phase = str(state.get("phase") or "")
            if phase and phase != last_phase:
                last_phase = phase
                if on_phase is not None:
                    try:
                        await on_phase(phase, state)
                    except Exception as exc:
                        logger.debug("on_phase callback error: %s", exc)
                # Audit the safety_backup_done transition once.
                if phase == "safety_backup_done" and not safety_backup_audited:
                    safety_backup_audited = True
                    await _audit(admin_id, "db_restore_safety_backup_done", {
                        "artifact": artifact,
                        "safety_artifact": state.get("safety_artifact")})
            if phase in RESTORE_TERMINAL_PHASES:
                final_state = {
                    "status": phase,
                    "state": state,
                    "duration_s": round(now() - t0, 1),
                }
                break

        # 5. audit the terminal outcome.
        terminal = final_state.get("status")
        if terminal == "done":
            await _audit(admin_id, "db_restore_completed", {
                "artifact": artifact,
                "duration_s": final_state.get("duration_s")})
        elif terminal == "rolled_back":
            await _audit(admin_id, "db_restore_rolled_back", {
                "artifact": artifact,
                "rollback_artifact": (final_state.get("state") or {}).get(
                    "rollback_artifact"),
                "reason": (final_state.get("state") or {}).get("reason")})
        else:
            # failed / timeout / rate_limited
            await _audit(admin_id, "db_restore_failed", {
                "artifact": artifact,
                "outcome": str(terminal),
                "reason": (final_state.get("state") or {}).get("reason") or
                          ("" if terminal != "timeout" else "poll timeout"),
                "duration_s": final_state.get("duration_s")})

        # 6. bot-side post-checks (read-only via db_manager): SELECT 1 +
        #    expected table count. Never execution; never decrypt.
        post_check = await self._restore_post_check()
        final_state["post_check"] = post_check

        # 7. clear MAINTENANCE (always — even on failure, the store must not
        #    stay locked).
        if clear_maintenance is not None:
            try:
                await clear_maintenance()
            except Exception as exc:
                logger.error("clear_maintenance failed: %s", exc)

        # 8. clean up the ack + cmd files (the sidecar may have already
        #    removed them; the cleanup is best-effort).
        for f in (paused_ack, restore_cmd):
            try:
                os.remove(f)
            except OSError:
                pass

        return final_state

    async def _restore_post_check(self) -> Dict[str, Any]:
        """Read-only post-restore sanity via the EXISTING db_manager paths.

        SELECT 1 + expected ORM table count. This is a SECONDARY check — the
        sidecar's sanity SQL (14 tables + schema_migrations + users + settings)
        is the authoritative one; the bot-side check is a quick "is the DB
        responding" smoke that does NOT duplicate the sidecar's authority.
        """
        result: Dict[str, Any] = {"select_1": False, "table_count": None}
        try:
            async with db_manager.get_session() as session:
                ok = (await session.execute(text("SELECT 1"))).scalar()
                result["select_1"] = (ok == 1)
        except Exception as exc:
            logger.debug("post-check SELECT 1 degraded: %s", exc)
            result["select_1"] = False
        try:
            async with db_manager.get_session() as session:
                live = (await session.execute(text(
                    "SELECT count(*) FROM information_schema.tables "
                    "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
                ))).scalar()
                result["table_count"] = int(live) if live is not None else None
        except Exception as exc:
            logger.debug("post-check table count degraded: %s", exc)
        return result

    def get_restore_state(self) -> Optional[Dict[str, Any]]:
        """Read restore_state.json (None if missing). Used by the bot's boot
        path to surface a stuck restore (the sidecar owns execution; the bot
        only resumes polling / surfaces the state — never silent resume)."""
        return _load_json(self._restore_state_path())


db_admin_service = DbAdminService()
