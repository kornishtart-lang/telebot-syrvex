"""
services/ops_health_service.py — [V4 Phase E / PLAN_V4 §Step E.2]
🩺 صحة التشغيل / Ops Health — the daily digest's ops section (closes V-3).

WHY: with N customer deployments (one bot + server each) the operator reads
one digest per deployment and must know at a glance whose backup is stale,
whose drill failed, whose DB grew. The business stats (daily_report_service)
answer "how is the shop doing"; this section answers "is the MACHINE
healthy". Together with the deployment identity (Step E.1 — also injected
into the report header, /health JSON and the admin DB-status footer) they
are the fleet foundation. The master-bot aggregator stays out of scope
(ADR-0022 placeholder: the digest + identity are its designed future inputs).

R-E1 — REUSE, DON'T RE-QUERY. Every number below comes from an EXISTING
surface; this module owns ZERO new queries and ZERO new persistence:

  * state JSON files (secret-free by R11), read through the same
    env-overridable paths every other consumer uses:
      backup_state.json  — ops/backup/backup.sh v6 (age, last_status,
                            targets matrix from Phase C)
      drill_state.json   — ops/backup/restore_drill.sh (result, source)
      cloud_state.json   — ops/cloud/cloud_sync.sh (last sync, per-tier)
      restore_state.json — ops/backup/restore_guarded.sh (Phase D phases)
  * services/db_admin_service read helpers (the admin panel's own data
    layer): DB size, pool snapshot, migration status, PG uptime
  * monitoring/db_metrics (slow queries — 24h window added in Phase E)
  * scheduler/watchdog_jobs (alerts — 24h in-memory counter, Phase E)
  * monitoring/health (process uptime)

R-E2 — identity is display-only metadata (never a secret, never a
credential): DEPLOYMENT_ID + CUSTOMER_LABEL surface in the section's first
row (the report header carries them too — Step E.1).

GRACEFUL DEGRADATION (the binding contract): the section renders even when
a state file is missing — the missing item shows "لا يوجد / none". A
digest that crashes on missing state is worse than no digest. Every part
is independently guarded; nothing here may ever raise into the daily
report path (send_daily_report also belt-and-braces try/excepts the call).

Rendering is bilingual ar|en on one line (house style of
daily_report_service._build_report_text); labels come from the
``report.ops.*`` i18n keys (ar/en parity test-locked with the content
contract — R-E3: a regression that silently drops a field fails CI).
"""
from __future__ import annotations

import json
import logging
import os
import time
from typing import Any, Dict, Optional

from config.settings import CUSTOMER_LABEL, DEPLOYMENT_ID
from services.db_admin_service import (
    DRILL_FRESH_HOURS,
    db_admin_service,
    humanize_bytes,
)
from monitoring.backup_metrics import parse_iso8601_epoch
from utils.translations import get_text

logger = logging.getLogger(__name__)

# Same thresholds as the panel and the watchdog — imported from the single
# source of truth (services/db_admin_service) whose parity with
# scheduler/watchdog_jobs is already enforced by tests. This module must
# NEVER declare its own copy.
_INDICATOR_EMOJI = {"green": "🟢", "yellow": "🟡", "red": "🔴"}


# ── state-file paths (env-overridable — identical names to the panel /  ──────
# watchdog / backup_metrics consumers, so tests plant files once for all)
def _backup_state_path() -> str:
    return os.getenv("BACKUP_STATE_FILE", "/backups/backup_state.json")


def _drill_state_path() -> str:
    return os.getenv("DRILL_STATE_FILE", "/backups/drill_state.json")


def _cloud_state_path() -> str:
    return os.getenv("CLOUD_STATE_FILE", "/backups/cloud_state.json")


def _restore_state_path() -> str:
    return os.getenv("RESTORE_STATE_FILE", "/backup_cmds/restore_state.json")


def _load_json(path: str) -> Optional[Any]:
    """Load a state JSON; missing/unreadable/corrupt → None (never raises)."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return None
    except Exception as exc:
        logger.warning("ops_health: could not read %s (%s)", path, exc)
        return None


# ── pure helpers (unit-testable) ─────────────────────────────────────────────

def _fmt_age(seconds: Optional[float]) -> str:
    """Age rendering: < 48 h → '5.2h', older → '3d' (language-neutral)."""
    if seconds is None or seconds < 0:
        return "—"
    if seconds < 48 * 3600:
        return f"{seconds / 3600:.1f}h"
    return f"{seconds / 86400:.0f}d"


def _indicator_for_age(age_s: Optional[float]) -> str:
    """🟢 < 25 h · 🟡 < 32 h · 🔴 worse — the panel's exact semantics,
    reusing db_admin_service.backup_age_indicator (single source of truth).
    No success on record (age None) → red: an unknown backup age is never
    green."""
    if age_s is None:
        return _INDICATOR_EMOJI["red"]
    name = db_admin_service.backup_age_indicator(age_s)  # green|yellow|red
    return _INDICATOR_EMOJI.get(name or "red", _INDICATOR_EMOJI["red"])


def _drill_indicator(status: Optional[str], age_s: Optional[float]) -> str:
    """🟢 ≤ 8 d AND last_status == ok — a failed drill never shows green
    (the Phase-C rule shared with the panel: only last_status == 'ok'
    counts as a green drill)."""
    if status == "ok" and age_s is not None and age_s <= DRILL_FRESH_HOURS * 3600:
        return "🟢"
    return "🔴"


def _age_since(iso_value: Any, now: float) -> Optional[float]:
    """ISO timestamp → age in seconds (None when unparsable/absent)."""
    epoch = parse_iso8601_epoch(iso_value)
    if epoch <= 0:
        return None
    return max(0.0, now - epoch)


def _targets_matrix(state: Dict[str, Any]) -> str:
    """'tg:ok · cloud:ok' from the Phase-C targets matrix ('' when absent)."""
    targets = state.get("targets")
    if not isinstance(targets, dict):
        return ""
    parts = []
    for key, label in (("telegram", "tg"), ("cloud", "cloud")):
        val = targets.get(key)
        if isinstance(val, str) and val:
            parts.append(f"{label}:{val}")
    return " · ".join(parts)


# ── the collector (each part independently guarded — never raises) ──────────

def _collect_identity() -> Dict[str, str]:
    return {"deployment_id": str(DEPLOYMENT_ID), "customer_label": str(CUSTOMER_LABEL)}


def _collect_backup(now: float) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "missing": True, "age_s": None, "indicator": "🔴",
        "last_status": None, "targets": "",
    }
    state = _load_json(_backup_state_path())
    if not isinstance(state, dict):
        return out  # missing/corrupt → the line renders "none"
    age_s = _age_since(state.get("last_success"), now)
    status = state.get("last_status")
    out.update({
        "missing": False,
        "age_s": age_s,
        "indicator": _indicator_for_age(age_s),
        "last_status": status if isinstance(status, str) else None,
        "targets": _targets_matrix(state),
    })
    return out


def _collect_drill(now: float) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "missing": True, "status": None, "age_s": None,
        "indicator": "🔴", "source": None,
    }
    state = _load_json(_drill_state_path())
    if not isinstance(state, dict):
        return out
    age_s = _age_since(state.get("last_run"), now)
    status = state.get("last_status")
    source = state.get("source")
    out.update({
        "missing": False,
        "status": status if isinstance(status, str) else None,
        "age_s": age_s,
        "indicator": _drill_indicator(
            status if isinstance(status, str) else None, age_s),
        "source": source if isinstance(source, str) else None,
    })
    return out


def _collect_cloud(now: float) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "missing": True, "age_s": None, "tier_counts": {},
    }
    state = _load_json(_cloud_state_path())
    if not isinstance(state, dict):
        return out
    tiers = state.get("tiers")
    counts: Dict[str, int] = {}
    if isinstance(tiers, dict):
        for tier in ("daily", "weekly", "monthly"):
            entries = tiers.get(tier)
            counts[tier] = len(entries) if isinstance(entries, list) else 0
    out.update({
        "missing": False,
        "age_s": _age_since(state.get("last_sync"), now),
        "tier_counts": counts,
    })
    return out


def _collect_restore(now: float) -> Dict[str, Any]:
    out: Dict[str, Any] = {"missing": True, "phase": None, "age_s": None}
    state = _load_json(_restore_state_path())
    if not isinstance(state, dict):
        return out
    phase = state.get("phase")
    out.update({
        "missing": False,
        "phase": phase if isinstance(phase, str) else None,
        "age_s": _age_since(state.get("ts"), now),
    })
    return out


async def _collect_db() -> Dict[str, Any]:
    """DB size + pool snapshot + migration status + PG uptime — every read
    goes through db_admin_service's EXISTING helpers (the panel's data
    layer; R-E1: no new queries — the daily digest runs once a day at
    08:00 UTC, far off the hot path)."""
    out: Dict[str, Any] = {
        "db_size_bytes": None,
        "pool": None,
        "migrations_pending": None,
        "migrations_latest": None,
        "pg_uptime": None,
    }
    try:
        out["db_size_bytes"] = await db_admin_service.get_db_size_bytes()
    except Exception as exc:
        logger.debug("ops_health: get_db_size_bytes degraded: %s", exc)
    try:
        out["pool"] = db_admin_service.get_pool_snapshot()
    except Exception as exc:
        logger.debug("ops_health: get_pool_snapshot degraded: %s", exc)
    try:
        applied_total = await db_admin_service.get_applied_total()
        out["migrations_pending"] = (
            db_admin_service.get_pending_migration_count(applied_total))
        rows = await db_admin_service.get_migration_rows(limit=1)
        out["migrations_latest"] = rows[0]["version"] if rows else None
    except Exception as exc:
        logger.debug("ops_health: migration status degraded: %s", exc)
    try:
        pg = await db_admin_service.get_pg_version_and_uptime()
        out["pg_uptime"] = (pg or {}).get("uptime")
    except Exception as exc:
        logger.debug("ops_health: pg uptime degraded: %s", exc)
    return out


def _collect_counters(now: float) -> Dict[str, int]:
    """The two Phase-E in-memory 24h counters (R-E1: no persistence; restart
    loses the window — acceptable for an informational digest line)."""
    slow = 0
    alerts = 0
    try:
        from monitoring.db_metrics import get_slow_queries_24h
        slow = get_slow_queries_24h(now)
    except Exception as exc:
        logger.debug("ops_health: slow-query counter degraded: %s", exc)
    try:
        from scheduler.watchdog_jobs import get_watchdog_alerts_24h
        alerts = get_watchdog_alerts_24h(now)
    except Exception as exc:
        logger.debug("ops_health: watchdog counter degraded: %s", exc)
    return {"slow_queries_24h": slow, "watchdog_alerts_24h": alerts}


def _collect_uptime() -> Dict[str, Any]:
    out: Dict[str, Any] = {"process_s": None}
    try:
        from monitoring.health import get_process_uptime_seconds
        seconds = get_process_uptime_seconds()
        out["process_s"] = seconds if seconds > 0 else None
    except Exception as exc:
        logger.debug("ops_health: process uptime degraded: %s", exc)
    return out


async def collect_ops_health(now: Optional[float] = None) -> Dict[str, Any]:
    """Assemble the whole section's data (never raises; missing parts
    render as none/unavailable)."""
    if now is None:
        now = time.time()
    data: Dict[str, Any] = {"now": now}
    for name, part in (
        ("identity", lambda: _collect_identity()),
        ("backup", lambda: _collect_backup(now)),
        ("drill", lambda: _collect_drill(now)),
        ("cloud", lambda: _collect_cloud(now)),
        ("restore", lambda: _collect_restore(now)),
        ("counters", lambda: _collect_counters(now)),
        ("uptime", lambda: _collect_uptime()),
    ):
        try:
            data[name] = part()
        except Exception as exc:  # pragma: no cover — defensive per-part
            logger.warning("ops_health: part %s crashed: %s", name, exc)
            data[name] = None
    try:
        data["db"] = await _collect_db()
    except Exception as exc:  # pragma: no cover — defensive
        logger.warning("ops_health: db part crashed: %s", exc)
        data["db"] = None
    return data


# ── the renderer (pure; bilingual ar|en on one line — house report style) ────

def _none_value() -> str:
    """The bilingual 'none' token for a missing state item (R-E2 contract:
    the section renders even when a state file is missing)."""
    return f"{get_text('report.ops.none', 'ar')} | {get_text('report.ops.none', 'en')}"


def _unavailable_value() -> str:
    """The bilingual 'unavailable' token for a degraded DB read
    (PG-only catalogs on SQLite dev, unreadable schema_migrations)."""
    return (
        f"{get_text('report.ops.unavailable', 'ar')} | "
        f"{get_text('report.ops.unavailable', 'en')}"
    )


def _bi(key: str) -> str:
    """'{ar} | {en}' — the report's bilingual label pattern."""
    return f"{get_text(key, 'ar')} | {get_text(key, 'en')}"


def _value_backup(part: Dict[str, Any]) -> str:
    if part.get("missing"):
        return _none_value()
    bits = [part.get("indicator", "🔴"), _fmt_age(part.get("age_s"))]
    status = part.get("last_status")
    bits.append(status if status else "—")
    if part.get("targets"):
        bits.append(part["targets"])
    return " · ".join(bits)


def _value_drill(part: Dict[str, Any]) -> str:
    if part.get("missing"):
        return _none_value()
    bits = [part.get("indicator", "🔴"), _fmt_age(part.get("age_s"))]
    status = part.get("status")
    bits.append(status if status else "—")
    if part.get("source"):
        bits.append(f"source:{part['source']}")
    return " · ".join(bits)


def _value_cloud(part: Dict[str, Any]) -> str:
    if part.get("missing"):
        return _none_value()
    bits = [_fmt_age(part.get("age_s"))]
    for tier in ("daily", "weekly", "monthly"):
        bits.append(f"{tier}:{part.get('tier_counts', {}).get(tier, 0)}")
    return " · ".join(bits)


def _value_restore(part: Dict[str, Any]) -> str:
    if part.get("missing"):
        return _none_value()
    phase = part.get("phase") or "—"
    return f"{phase} · {_fmt_age(part.get('age_s'))}"


def _value_db_size(db: Optional[Dict[str, Any]]) -> str:
    if not db:
        return _unavailable_value()
    size = db.get("db_size_bytes")
    if size is None:
        return _unavailable_value()
    return humanize_bytes(size)


def _value_pool(db: Optional[Dict[str, Any]]) -> str:
    if not db:
        return _unavailable_value()
    pool = db.get("pool") or {}
    pool_size = int(pool.get("pool_size", 0) or 0)
    if pool_size <= 0:
        # No pool semantics (SQLite NullPool in dev/tests) — same skip rule
        # as the watchdog's saturation check: never false-alarm on 0/0.
        return _unavailable_value()
    checked_out = int(pool.get("checked_out", 0) or 0)
    overflow = int(pool.get("overflow", 0) or 0)
    return f"{checked_out}/{pool_size} (+{overflow})"


def _value_migrations(db: Optional[Dict[str, Any]]) -> str:
    if not db:
        return _unavailable_value()
    pending = db.get("migrations_pending")
    if pending is None:
        return _unavailable_value()
    latest = db.get("migrations_latest") or "—"
    return f"{pending} · latest {latest}"


def _value_uptime(data: Dict[str, Any]) -> str:
    db = data.get("db")
    parts = []
    up = data.get("uptime") or {}
    process_s = up.get("process_s")
    parts.append(
        f"{get_text('report.ops.uptime_process', 'ar')}/{get_text('report.ops.uptime_process', 'en')} "
        f"{_fmt_age(process_s) if process_s else '—'}")
    pg_uptime = (db or {}).get("pg_uptime")
    parts.append(
        f"{get_text('report.ops.uptime_db', 'ar')}/{get_text('report.ops.uptime_db', 'en')} "
        f"{pg_uptime if pg_uptime else '—'}")
    return " · ".join(parts)


def render_ops_health(data: Dict[str, Any]) -> str:
    """Render the section (pure — no I/O; the content contract test-locks
    every line, R-E3)."""
    lines: list = []
    lines.append(f"🩺 {_bi('report.ops.title')}")

    ident = data.get("identity") or {}
    dep_id = ident.get("deployment_id", "main")
    label = ident.get("customer_label", "")
    ident_value = f"[{dep_id}]" + (f" — {label}" if label else "")
    lines.append(f"🚀 {_bi('report.ops.deployment')}: {ident_value}")

    backup = data.get("backup") or {}
    lines.append(f"💾 {_bi('report.ops.backup')}: {_value_backup(backup)}")

    drill = data.get("drill") or {}
    lines.append(f"🧪 {_bi('report.ops.drill')}: {_value_drill(drill)}")

    cloud = data.get("cloud") or {}
    lines.append(f"☁️ {_bi('report.ops.cloud')}: {_value_cloud(cloud)}")

    restore = data.get("restore") or {}
    lines.append(f"♻️ {_bi('report.ops.restore')}: {_value_restore(restore)}")

    db = data.get("db")
    lines.append(f"🗄️ {_bi('report.ops.db_size')}: {_value_db_size(db)}")
    lines.append(f"🔀 {_bi('report.ops.pool')}: {_value_pool(db)}")

    counters = data.get("counters") or {}
    lines.append(
        f"🐢 {_bi('report.ops.slow_queries')}: {counters.get('slow_queries_24h', 0)}")
    lines.append(
        f"📢 {_bi('report.ops.watchdog')}: {counters.get('watchdog_alerts_24h', 0)}")

    lines.append(f"⏳ {_bi('report.ops.migrations')}: {_value_migrations(db)}")
    lines.append(f"⏱️ {_bi('report.ops.uptime')}: {_value_uptime(data)}")
    return "\n".join(lines)


async def build_ops_health_section(now: Optional[float] = None) -> str:
    """Collect + render. NEVER raises into the daily report path — on a
    catastrophic failure the daily report still goes out (without this
    section), which is strictly better than no digest at all."""
    try:
        data = await collect_ops_health(now)
        return render_ops_health(data)
    except Exception as exc:  # pragma: no cover — defensive by contract
        logger.error("ops_health: section build failed: %s", exc, exc_info=True)
        return f"🩺 {_bi('report.ops.title')}: {_none_value()}"
