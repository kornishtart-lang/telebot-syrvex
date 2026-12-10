"""
monitoring/backup_metrics.py — [Phase C / PLAN_V3 §Step C.3]
[V4 Phase C / PLAN_V4 §Step C.5] cloud gauges added (ADR-0018).
Backup-subsystem metrics for Prometheus.

Parses the sidecar's secret-free state registry (R-C3) that lives on the
read-only ``/backups`` mount (bot service: ``backups:/backups:ro``):

  * ``backup_state.json``  — written by ops/backup/backup.sh v6 (and
    ops/backup/redis_backup.sh for the redis tier);
  * ``drill_state.json``   — written by ops/backup/restore_drill.sh;
  * ``cloud_state.json``   — written by ops/cloud/cloud_sync.sh (Phase C).

Exposes (via the existing auth-protected ``/metrics`` endpoint — wired in
monitoring/health.py; NO new endpoint):

  * ``backup_last_success_timestamp``       — epoch seconds of last DB backup success
  * ``backup_last_success_age_seconds``     — seconds since then (0 = never/unknown)
  * ``backup_artifact_size_bytes``          — size of the last artifact
  * ``backup_drill_last_success_timestamp`` — epoch seconds of last drill success
  * ``backup_drill_last_success_age_seconds``— seconds since then (0 = never/unknown)
  * ``backup_cloud_last_success_timestamp`` — [Phase C] epoch seconds of last cloud upload success
  * ``backup_cloud_last_success_age_seconds``— [Phase C] seconds since then (0 = never/unknown)

Design mirrors monitoring/pool_metrics.py: module-level config, pure
parsing functions (unit-testable without any filesystem dependency beyond
the file they read), and a render hook that never raises. Missing or
corrupt state files render as zeros — a dead sidecar must be visible as a
stale/zero gauge, not as a crashed metrics endpoint (R-C3: a dead job must
be visible, not silent — and the endpoint must survive it).

State files contain no secret material (R11) — only timestamps, sizes,
sha256 digests, artifact names, and admin IDs. cloud_state.json carries
names/sizes/modtimes only (R11-cloud).
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timezone
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

# Bot-side view of the sidecar's state files (read-only mount; Phase C).
DEFAULT_BACKUP_STATE_FILE = "/backups/backup_state.json"
DEFAULT_DRILL_STATE_FILE = "/backups/drill_state.json"
DEFAULT_CLOUD_STATE_FILE = "/backups/cloud_state.json"


# ── pure helpers (unit-testable) ─────────────────────────────────────────────

def parse_iso8601_epoch(value: Any) -> float:
    """Parse an ISO-8601 timestamp ("2026-10-31T09:20:17Z") to epoch seconds.

    Pure function. Returns 0.0 for anything unparsable (None, empty string,
    wrong type, garbage) — callers treat 0 as "unknown".
    """
    if not isinstance(value, str) or not value.strip():
        return 0.0
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return 0.0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def parse_backup_state(raw: Any) -> Dict[str, Any]:
    """Pure parser for the backup_state.json payload.

    Accepts the raw decoded JSON (any type). Never raises; anything missing
    or malformed degrades to the zero/unknown shape:
    {"last_success_epoch": 0.0, "artifact_size_bytes": 0}
    """
    zero = {"last_success_epoch": 0.0, "artifact_size_bytes": 0}
    if not isinstance(raw, dict):
        return zero
    try:
        last_success = parse_iso8601_epoch(raw.get("last_success"))
        size_bytes = raw.get("last_size_bytes", 0)
        if not isinstance(size_bytes, (int, float)) or size_bytes < 0:
            size_bytes = 0
        return {
            "last_success_epoch": last_success,
            "artifact_size_bytes": int(size_bytes),
        }
    except Exception:  # pragma: no cover — defensive, parser must never raise
        return zero


def parse_drill_state(raw: Any) -> Dict[str, Any]:
    """Pure parser for the drill_state.json payload.

    A drill "success timestamp" only exists when last_status == "ok" — a
    failed drill must not refresh the staleness gauge.
    """
    zero = {"last_success_epoch": 0.0}
    if not isinstance(raw, dict):
        return zero
    try:
        if raw.get("last_status") != "ok":
            return zero
        return {"last_success_epoch": parse_iso8601_epoch(raw.get("last_run"))}
    except Exception:  # pragma: no cover — defensive
        return zero


def parse_cloud_state(raw: Any) -> Dict[str, Any]:
    """Pure parser for the cloud_state.json payload (Phase C / ADR-0018).

    A cloud "success timestamp" exists when last_upload_status == "ok" —
    a failed upload must not refresh the staleness gauge (mirrors the drill
    semantics). The state file carries names/sizes/modtimes only (R11-cloud).
    """
    zero = {"last_success_epoch": 0.0}
    if not isinstance(raw, dict):
        return zero
    try:
        if raw.get("last_upload_status") != "ok":
            return zero
        return {"last_success_epoch": parse_iso8601_epoch(raw.get("last_sync"))}
    except Exception:  # pragma: no cover — defensive
        return zero


def _load_json(path: str) -> Any:
    """Load a JSON file; missing/unreadable/corrupt → None (never raises)."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return None
    except Exception as exc:  # unreadable / corrupt JSON — visible, not fatal
        logger.warning("backup_metrics: could not read %s (%s)", path, exc)
        return None


def _state_paths() -> tuple:
    """Resolve the state-file locations from env (overridable for tests)."""
    backup_state = os.getenv(
        "BACKUP_STATE_FILE", DEFAULT_BACKUP_STATE_FILE)
    drill_state = os.getenv(
        "DRILL_STATE_FILE", DEFAULT_DRILL_STATE_FILE)
    cloud_state = os.getenv(
        "CLOUD_STATE_FILE", DEFAULT_CLOUD_STATE_FILE)
    return backup_state, drill_state, cloud_state


# ── collection + render (pool_metrics.py pattern) ────────────────────────────

def collect_backup_metrics(now: float | None = None) -> Dict[str, float]:
    """Collect the backup/drill/cloud gauges. Never raises; missing files → zeros."""
    if now is None:
        now = time.time()
    backup_path, drill_path, cloud_path = _state_paths()
    backup = parse_backup_state(_load_json(backup_path))
    drill = parse_drill_state(_load_json(drill_path))
    cloud = parse_cloud_state(_load_json(cloud_path))

    backup_age = 0.0
    if backup["last_success_epoch"] > 0:
        backup_age = max(0.0, now - backup["last_success_epoch"])
    drill_age = 0.0
    if drill["last_success_epoch"] > 0:
        drill_age = max(0.0, now - drill["last_success_epoch"])
    cloud_age = 0.0
    if cloud["last_success_epoch"] > 0:
        cloud_age = max(0.0, now - cloud["last_success_epoch"])

    return {
        "backup_last_success_timestamp": backup["last_success_epoch"],
        "backup_last_success_age_seconds": backup_age,
        "backup_artifact_size_bytes": float(backup["artifact_size_bytes"]),
        "backup_drill_last_success_timestamp": drill["last_success_epoch"],
        "backup_drill_last_success_age_seconds": drill_age,
        "backup_cloud_last_success_timestamp": cloud["last_success_epoch"],
        "backup_cloud_last_success_age_seconds": cloud_age,
    }


def render_backup_metrics() -> str:
    """Render the backup gauges in Prometheus text format (never raises)."""
    lines: List[str] = []
    try:
        m = collect_backup_metrics()
    except Exception as exc:  # pragma: no cover — defensive
        logger.warning("backup_metrics: collect failed (%s)", exc)
        m = {
            "backup_last_success_timestamp": 0.0,
            "backup_last_success_age_seconds": 0.0,
            "backup_artifact_size_bytes": 0.0,
            "backup_drill_last_success_timestamp": 0.0,
            "backup_drill_last_success_age_seconds": 0.0,
            "backup_cloud_last_success_timestamp": 0.0,
            "backup_cloud_last_success_age_seconds": 0.0,
        }
    lines.append("# HELP backup_last_success_timestamp Epoch seconds of the last successful DB backup")
    lines.append("# TYPE backup_last_success_timestamp gauge")
    lines.append(f"backup_last_success_timestamp {m['backup_last_success_timestamp']:.0f}")
    lines.append("# HELP backup_last_success_age_seconds Seconds since the last successful DB backup (0 = never/unknown)")
    lines.append("# TYPE backup_last_success_age_seconds gauge")
    lines.append(f"backup_last_success_age_seconds {m['backup_last_success_age_seconds']:.0f}")
    lines.append("# HELP backup_artifact_size_bytes Size in bytes of the last backup artifact")
    lines.append("# TYPE backup_artifact_size_bytes gauge")
    lines.append(f"backup_artifact_size_bytes {m['backup_artifact_size_bytes']:.0f}")
    lines.append("# HELP backup_drill_last_success_timestamp Epoch seconds of the last successful restore drill")
    lines.append("# TYPE backup_drill_last_success_timestamp gauge")
    lines.append(f"backup_drill_last_success_timestamp {m['backup_drill_last_success_timestamp']:.0f}")
    lines.append("# HELP backup_drill_last_success_age_seconds Seconds since the last successful restore drill (0 = never/unknown)")
    lines.append("# TYPE backup_drill_last_success_age_seconds gauge")
    lines.append(f"backup_drill_last_success_age_seconds {m['backup_drill_last_success_age_seconds']:.0f}")
    lines.append("# HELP backup_cloud_last_success_timestamp Epoch seconds of the last successful cloud off-site upload (Phase C / ADR-0018)")
    lines.append("# TYPE backup_cloud_last_success_timestamp gauge")
    lines.append(f"backup_cloud_last_success_timestamp {m['backup_cloud_last_success_timestamp']:.0f}")
    lines.append("# HELP backup_cloud_last_success_age_seconds Seconds since the last successful cloud off-site upload (0 = never/unknown)")
    lines.append("# TYPE backup_cloud_last_success_age_seconds gauge")
    lines.append(f"backup_cloud_last_success_age_seconds {m['backup_cloud_last_success_age_seconds']:.0f}")
    return "\n".join(lines) + "\n"
