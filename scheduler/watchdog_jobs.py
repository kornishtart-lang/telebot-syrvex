"""
scheduler/watchdog_jobs.py — [Phase D / PLAN_V3 §Step D.3]
[V4 Phase C / PLAN_V4 §Step C.5] cloud-staleness check added (ADR-0018).
[V4 Phase D / PLAN_V4 §Step D.5 / ADR-0019] restore-staleness check added.
[V4 Phase E / PLAN_V4 §Step E.2] in-memory 24h alert counter added for the
daily digest (get_watchdog_alerts_24h — no persistence, R-E1).
DB-subsystem watchdog: a dead sidecar must not be silent (G-8 alerting half).

Closes the alerting half of G-8 (the gauge half landed in Phase C as
monitoring/backup_metrics.py): turns stale backups / stale restore drills /
stale cloud uploads / pool saturation / stuck restores into **admin Telegram
alerts** with 6-hour deduplication and one-shot recovery notices.

R-D3 — the watchdog NEVER executes anything. It reads state files (the
read-only /backups mount) and pool stats, sends messages, that is all. No
backup execution from the bot, ever (ADR-0017 — execution stays sidecar-only).

Checks (each independently try/excepted — one failing check must not kill
the others):

1. Backup staleness — /backups/backup_state.json, age > 25 h → alert
   (missing file → treated as infinitely stale with a DISTINCT message).
2. Drill staleness — /backups/drill_state.json, age > 8 days (192 h).
3. Pool saturation — checked_out / (pool_size + max_overflow) > 0.9.
4. [Phase C] Cloud staleness — /backups/cloud_state.json, age > 25 h → alert
   (mirrors the local backup threshold; the cloud is the authoritative
   off-site target per ADR-0018 — its staleness is operationally critical).
5. [Phase D] Restore staleness — /backup_cmds/restore_state.json stuck in a
   terminal-or-progress phase (`restoring` / `sanity`) older than 30 min →
   CRITICAL alert with the runbook pointer (docs/runbooks/restore-from-
   telegram.md). The watchdog NEVER aborts a restore (R-D3); it only alerts.

Alert delivery (ADR-0016): the bot watchdog + Grafana/Prometheus rules for
dashboards — there is NO Alertmanager in this stack. Every alert is also
``logger.warning``-ed with a ``[WATCHDOG]`` prefix so Phase F soak scans can
grep for it. Dedup state lives in Redis with TTL (reusing the shared redis
client injected at startup — utils.lifecycle._g_redis); with no Redis the
watchdog degrades to an in-memory store (dev/tests) instead of going silent.

Scheduling (scheduler/registration.py — house pattern, unchanged values):

- interval = 15 minutes
- max_instances = 1, coalesce = True, misfire_grace_time = 300
- job id = ``watchdog_db_backup_health``
- wrapped in ``with_advisory_lock`` — the utility's FIRST real caller
  (PLAN_V3 F-11): two bot instances never double-alert admins.
"""
from __future__ import annotations

import json
import logging
import time
from collections import deque
from typing import Any, Awaitable, Callable, Deque, Dict, List, Optional

from aiogram import Bot

from scheduler.advisory_lock import with_advisory_lock

logger = logging.getLogger("scheduler")

# ── thresholds (PLAN_V3 §Step D.3 / §0.6 gate D-4) ──────────────────────────
BACKUP_STALE_THRESHOLD_HOURS = 25.0      # alert window starts here (🟠)
BACKUP_CRITICAL_THRESHOLD_HOURS = 32.0   # escalates to 🔴
DRILL_STALE_THRESHOLD_HOURS = 192.0      # 8 days
CLOUD_STALE_THRESHOLD_HOURS = 25.0       # [Phase C] mirrors local backup (ADR-0018)
# [phase-0.T0.10] First-deployment grace for the drill check: a brand-new
# deployment has no drill_state.json yet (the first weekly drill fires Sunday
# 05:30). During this window, a MISSING drill_state.json is informational
# (gray), not a red alert — the red alert still fires once the deployment is
# older than 48h with no drill on record.
DRILL_FIRST_DEPLOYMENT_GRACE_HOURS = 48.0
POOL_SATURATION_THRESHOLD = 0.90         # checked_out / (pool_size + max_overflow)
# [Phase D / ADR-0019] restore-staleness threshold (in MINUTES — restore is a
# short-lived operation; 30 min in `restoring`/`sanity` is a hard stuck signal).
RESTORE_STALE_THRESHOLD_MINUTES = 30.0
# Phases that count as "stuck-suspect": a restore in one of these for > 30 min
# means the sidecar died mid-restore or psql hung — the DB may be in a partial
# state. The watchdog NEVER aborts (R-D3); it alerts with the runbook pointer.
RESTORE_STUCK_PHASES = ("restoring", "sanity")

# Dedup: no repeat of the same alert within 6 h (Redis key with TTL).
ALERT_DEDUP_SECONDS = 6 * 3600

# Advisory-lock key — distinct, stable int (identity of the watchdog job
# across instances). Chosen as a readable constant: 0x0DBA (=3578).
WATCHDOG_LOCK_KEY = 0x0DBA

# Check identities (dedup/alerting Redis key namespace).
_CHECK_BACKUP = "backup_stale"
_CHECK_DRILL = "drill_stale"
_CHECK_CLOUD = "cloud_stale"
_CHECK_POOL = "pool_saturation"
_CHECK_RESTORE = "restore_stale"

_DEDUP_PREFIX = "watchdog:dedup:"
_ALERTING_PREFIX = "watchdog:alerting:"

# ── [V4 Phase E / PLAN_V4 §Step E.2] lightweight 24h alert counter ────────────
# The daily digest's "Watchdog alerts (24h)" line needs a rolling count. No
# counter existed — this is a PURE IN-MEMORY addition (R-E1: no new
# persistence, no new queries; a lost count on restart is acceptable — the
# digest is informational, the alerts themselves were already delivered).
# Single-writer: _alert() appends after the dedup gate; the daily report
# reads once per cycle. Recoveries (🟢) are NOT alerts — only 🔴/🟠 count.
ALERT_EVENT_WINDOW_S = 24 * 3600.0
_ALERT_EVENT_TIMES: Deque[float] = deque()


def record_watchdog_alert_event(now: Optional[float] = None) -> None:
    """Append one fired-alert event (callers pass their resolved `now` so
    clock-spoofed tests stay deterministic). Never raises."""
    _ALERT_EVENT_TIMES.append(time.time() if now is None else now)


def get_watchdog_alerts_24h(now: Optional[float] = None) -> int:
    """Count of alerts fired in the last 24 h (lazy-pruned on read)."""
    _now = time.time() if now is None else now
    cutoff = _now - ALERT_EVENT_WINDOW_S
    while _ALERT_EVENT_TIMES and _ALERT_EVENT_TIMES[0] <= cutoff:
        _ALERT_EVENT_TIMES.popleft()  # oldest first — deque pops from the left
    return len(_ALERT_EVENT_TIMES)


# ── state-file loading (distinguishes MISSING from corrupt/empty) ───────────
def _load_state_raw(path: str) -> Optional[Any]:
    """Load a state JSON file. Returns the decoded payload, or None when the
    file is MISSING (the distinct-message case). Corrupt JSON → {} (unknown
    state, degrades to the never-succeeded path). Never raises."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return None
    except Exception as exc:
        logger.warning("[WATCHDOG] state file %s unreadable (%s)", path, exc)
        return {}


def _state_paths() -> tuple:
    """Resolve state-file locations from env (mirrors backup_metrics._state_paths
    — tests override BACKUP_STATE_FILE / DRILL_STATE_FILE / CLOUD_STATE_FILE /
    RESTORE_STATE_FILE). [Phase D] the 4th element is restore_state.json on
    the backup_cmds volume — written by restore_guarded.sh."""
    import os

    return (
        os.getenv("BACKUP_STATE_FILE", "/backups/backup_state.json"),
        os.getenv("DRILL_STATE_FILE", "/backups/drill_state.json"),
        os.getenv("CLOUD_STATE_FILE", "/backups/cloud_state.json"),
        os.getenv("RESTORE_STATE_FILE", "/backup_cmds/restore_state.json"),
    )


# ── dedup/alerting store (Redis with TTL → in-memory fallback) ──────────────
# Shared MODULE-LEVEL fallback dict: the 15-min cron creates a fresh store
# object per run, so a per-instance dict would forget the dedup state between
# runs — the fallback must persist across runs like Redis does. Tests reset
# it via reset_watchdog_memory() (autouse fixture in tests/test_watchdog.py).
_MEMORY_FALLBACK: Dict[str, float] = {}


def reset_watchdog_memory() -> None:
    """Test helper — clear the no-Redis fallback state (dedup/alerting keys)
    and the in-memory 24h alert counter (Phase E)."""
    _MEMORY_FALLBACK.clear()
    _ALERT_EVENT_TIMES.clear()


class _WatchdogStore:
    """Dedup + alerting-state store.

    Primary backend: the shared Redis client (utils.lifecycle._g_redis) —
    keys ``watchdog:dedup:<check>`` (TTL 6 h) and ``watchdog:alerting:<check>``
    (no TTL; deleted on recovery). Fallback (no Redis — dev/tests): the shared
    module-level dict of expiry epochs, checked against this run's ``now``
    (clock-spoofable: dedup windows are honored in fake time, matching the
    clock-spoofed staleness scenarios). Both expose the same tiny async
    surface and never raise.
    """

    def __init__(self, redis_client=None, now: Optional[float] = None,
                 memory: Optional[Dict[str, float]] = None):
        self._redis = redis_client
        # A LIVE clock by default (direct usage: keys expire in real time);
        # a fixed clock when `now` is spoofed (run_watchdog_checks always
        # passes its resolved now — dedup windows honor fake time).
        self._clock = (lambda: now) if now is not None else time.time
        self._memory = _MEMORY_FALLBACK if memory is None else memory

    async def exists(self, key: str) -> bool:
        if self._redis is not None:
            try:
                return bool(await self._redis.exists(key))
            except Exception as exc:
                logger.warning("[WATCHDOG] redis exists(%s) failed: %s", key, exc)
                return False
        expiry = self._memory.get(key)
        if expiry is None:
            return False
        if expiry and expiry <= self._clock():
            self._memory.pop(key, None)
            return False
        return True

    async def set_ttl(self, key: str, ttl_seconds: float) -> None:
        if self._redis is not None:
            try:
                await self._redis.set(key, "1", ex=int(ttl_seconds))
                return
            except Exception as exc:
                logger.warning("[WATCHDOG] redis set(%s) failed: %s", key, exc)
                return
        self._memory[key] = self._clock() + ttl_seconds

    async def set_forever(self, key: str) -> None:
        if self._redis is not None:
            try:
                await self._redis.set(key, "1")
                return
            except Exception as exc:
                logger.warning("[WATCHDOG] redis set(%s) failed: %s", key, exc)
                return
        self._memory[key] = 0.0  # no expiry

    async def delete(self, key: str) -> None:
        if self._redis is not None:
            try:
                await self._redis.delete(key)
            except Exception as exc:
                logger.warning("[WATCHDOG] redis delete(%s) failed: %s", key, exc)
        self._memory.pop(key, None)


def _shared_redis_client():
    """The shared redis client already injected at startup (acquire_instance_lock
    sets utils.lifecycle._g_redis). Lazy import per house style."""
    try:
        from utils.lifecycle import _g_redis
        return _g_redis
    except Exception:
        return None


# ── the three checks (independent, never raise) ─────────────────────────────

def _format_age_hours(age_seconds: float) -> str:
    return f"{age_seconds / 3600.0:.1f}h"


async def _check_backup_staleness(store: _WatchdogStore, now: float) -> List[str]:
    """Backup staleness → alert / recovery messages to send. Never raises."""
    backup_path, _, _, _ = _state_paths()
    raw = _load_state_raw(backup_path)
    if raw is None:
        # Missing → treated as infinitely stale, DISTINCT message (D.3.1).
        return [
            await _alert(
                store, _CHECK_BACKUP,
                "🔴 [WATCHDOG] backup_state.json MISSING — no backup evidence at "
                "all. The backup sidecar has never run, or the /backups mount is "
                "broken. Investigate `docker ps` + `docker logs telegram_shop_backup`.",
                now=now,
            )
        ]
    from monitoring.backup_metrics import parse_backup_state

    parsed = parse_backup_state(raw)
    epoch = parsed["last_success_epoch"]
    if epoch <= 0:
        return [
            await _alert(
                store, _CHECK_BACKUP,
                "🔴 [WATCHDOG] No successful backup on record (backup_state.json "
                "exists but last_success is empty/failed). Backups are not "
                "happening — check the sidecar logs.",
                now=now,
            )
        ]
    age = max(0.0, now - epoch)
    if age > BACKUP_STALE_THRESHOLD_HOURS * 3600:
        if age > BACKUP_CRITICAL_THRESHOLD_HOURS * 3600:
            message = (
                f"🔴 [WATCHDOG] Backup CRITICALLY stale: age "
                f"{_format_age_hours(age)} > {BACKUP_CRITICAL_THRESHOLD_HOURS:.0f}h "
                f"(threshold {BACKUP_STALE_THRESHOLD_HOURS:.0f}h). Last success: "
                f"{time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(epoch))}."
            )
        else:
            message = (
                f"🟠 [WATCHDOG] Backup stale: age "
                f"{_format_age_hours(age)} > {BACKUP_STALE_THRESHOLD_HOURS:.0f}h "
                f"threshold. Last success: "
                f"{time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(epoch))}."
            )
        return [await _alert(store, _CHECK_BACKUP, message, now=now)]
    # Fresh — send a one-shot recovery notice if we were alerting.
    return [await _recovery(
        store, _CHECK_BACKUP,
        f"🟢 [WATCHDOG] Backup recovered: fresh backup observed "
        f"(age {_format_age_hours(age)} ≤ {BACKUP_STALE_THRESHOLD_HOURS:.0f}h).",
    )]


async def _check_drill_staleness(store: _WatchdogStore, now: float) -> List[str]:
    """Drill staleness (threshold 8 days = 192 h) → messages. Never raises.

    [phase-0.T0.10] A missing drill_state.json is informational (gray) for the
    first DRILL_FIRST_DEPLOYMENT_GRACE_HOURS (48h) of a deployment's life —
    the first weekly drill fires Sunday 05:30, so a fresh deployment has no
    drill on record yet. After 48h, the missing-state case escalates to the
    red alert as before. The deployment age is derived from the oldest file
    in the /backups directory (the first artifact marks deployment start).
    """
    _, drill_path, _, _ = _state_paths()
    raw = _load_state_raw(drill_path)
    if raw is None:
        # [phase-0.T0.10] grace window: if the deployment is younger than
        # 48h, the missing drill_state.json is expected (first weekly drill
        # hasn't fired yet). Send an informational gray notice, not a red alert.
        deployment_age_s = _deployment_age_seconds(now)
        if deployment_age_s is not None and \
                deployment_age_s < DRILL_FIRST_DEPLOYMENT_GRACE_HOURS * 3600:
            age_h = deployment_age_s / 3600.0
            return [
                await _info(
                    store, _CHECK_DRILL,
                    f"ℹ️ [WATCHDOG] drill_state.json not found yet — deployment "
                    f"is {age_h:.0f}h old (≤ {DRILL_FIRST_DEPLOYMENT_GRACE_HOURS:.0f}h "
                    f"first-deployment grace). The weekly restore drill is "
                    f"expected to fire Sunday 05:30; no action required yet.",
                    now=now,
                )
            ]
        return [
            await _alert(
                store, _CHECK_DRILL,
                "🔴 [WATCHDOG] drill_state.json MISSING — the automated restore "
                "drill has never run. Restore-verification is not happening; "
                "check the sidecar cron (ops/backup/cron/backup.crontab).",
                now=now,
            )
        ]
    from monitoring.backup_metrics import parse_drill_state

    epoch = parse_drill_state(raw)["last_success_epoch"]
    if epoch <= 0:
        return [
            await _alert(
                store, _CHECK_DRILL,
                "🔴 [WATCHDOG] No successful restore drill on record (last run "
                "failed or state has no success). Backups exist but restores "
                "are UNPROVEN — run ops/backup/restore_drill.sh.",
                now=now,
            )
        ]
    age = max(0.0, now - epoch)
    if age > DRILL_STALE_THRESHOLD_HOURS * 3600:
        message = (
            f"🟠 [WATCHDOG] Restore drill stale: age "
            f"{age / 3600.0:.0f}h > {DRILL_STALE_THRESHOLD_HOURS:.0f}h "
            f"(8 days). Last green drill: "
            f"{time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(epoch))}."
        )
        return [await _alert(store, _CHECK_DRILL, message, now=now)]
    return [await _recovery(
        store, _CHECK_DRILL,
        f"🟢 [WATCHDOG] Restore drill recovered: last green drill "
        f"{age / 3600.0:.0f}h ago (≤ {DRILL_STALE_THRESHOLD_HOURS:.0f}h).",
    )]


def _deployment_age_seconds(now: float) -> Optional[float]:
    """[phase-0.T0.10] Derive the deployment age in seconds from the oldest
    file in /backups (the first artifact marks deployment start). Returns
    None if /backups is empty or unreadable (in which case we can't tell age
    and the grace window does not apply — the red alert fires as before).

    The age is `now - oldest_mtime`. The /backups directory location is
    resolved from the BACKUP_STATE_FILE env var's parent (tests override
    BACKUP_STATE_FILE to point at a tmpdir).
    """
    import os
    backup_state_file = os.getenv("BACKUP_STATE_FILE", "/backups/backup_state.json")
    backups_dir = os.path.dirname(backup_state_file) or "/backups"
    try:
        entries = os.listdir(backups_dir)
    except (OSError, FileNotFoundError):
        return None
    oldest_mtime: Optional[float] = None
    for name in entries:
        full = os.path.join(backups_dir, name)
        try:
            mtime = os.path.getmtime(full)
        except OSError:
            continue
        if oldest_mtime is None or mtime < oldest_mtime:
            oldest_mtime = mtime
    if oldest_mtime is None:
        return None
    return max(0.0, now - oldest_mtime)


async def _check_cloud_staleness(store: _WatchdogStore, now: float) -> List[str]:
    """[Phase C / ADR-0018] Cloud off-site staleness (threshold 25 h) → messages.

    Mirrors the local backup threshold: the cloud is the authoritative off-site
    target — its staleness is operationally critical. A missing cloud_state.json
    when cloud is NOT enabled is benign (returns no messages); when cloud IS
    enabled, a missing state file is an alert (the sidecar never uploaded).
    Never raises.
    """
    _, _, cloud_path, _ = _state_paths()
    raw = _load_state_raw(cloud_path)
    # Detect whether cloud is enabled (env var read defensively — tests don't
    # set it, so we treat cloud as opt-in: if the file is absent and cloud is
    # not explicitly enabled, the check is silent).
    import os
    cloud_enabled = os.getenv("BACKUP_CLOUD_ENABLED", "false").lower() == "true"
    if raw is None:
        if not cloud_enabled:
            # Cloud disabled and no state file — nothing to alert on.
            return []
        return [
            await _alert(
                store, _CHECK_CLOUD,
                "🔴 [WATCHDOG] cloud_state.json MISSING but BACKUP_CLOUD_ENABLED=true "
                "— the cloud off-site upload has never succeeded. The authoritative "
                "off-site target (ADR-0018) is not being written. Check the sidecar "
                "logs + rclone config.",
                now=now,
            )
        ]
    from monitoring.backup_metrics import parse_cloud_state

    epoch = parse_cloud_state(raw)["last_success_epoch"]
    if epoch <= 0:
        if not cloud_enabled:
            return []
        return [
            await _alert(
                store, _CHECK_CLOUD,
                "🔴 [WATCHDOG] No successful cloud off-site upload on record "
                "(cloud_state.json exists but last_upload_status is not ok). "
                "The authoritative off-site target is failing — check rclone "
                "config + sidecar logs.",
                now=now,
            )
        ]
    age = max(0.0, now - epoch)
    if age > CLOUD_STALE_THRESHOLD_HOURS * 3600:
        message = (
            f"🟠 [WATCHDOG] Cloud off-site stale: age "
            f"{_format_age_hours(age)} > {CLOUD_STALE_THRESHOLD_HOURS:.0f}h "
            f"threshold. Last successful cloud upload: "
            f"{time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(epoch))}. "
            f"(ADR-0018: cloud is the authoritative off-site target.)"
        )
        return [await _alert(store, _CHECK_CLOUD, message, now=now)]
    return [await _recovery(
        store, _CHECK_CLOUD,
        f"🟢 [WATCHDOG] Cloud off-site recovered: fresh cloud upload observed "
        f"(age {_format_age_hours(age)} ≤ {CLOUD_STALE_THRESHOLD_HOURS:.0f}h).",
    )]


async def _check_restore_staleness(store: _WatchdogStore, now: float) -> List[str]:
    """[Phase D / ADR-0019] Restore-staleness check (threshold 30 min).

    Reads /backup_cmds/restore_state.json. If the `phase` field is one of
    RESTORE_STUCK_PHASES (`restoring` / `sanity`) AND the `ts` is older than
    RESTORE_STALE_THRESHOLD_MINUTES → CRITICAL alert with the runbook pointer.

    A missing restore_state.json is benign (no restore has ever run, or the
    sidecar just cleaned up after a completed one). A terminal phase
    (`done` / `failed` / `rolled_back` / `rate_limited`) is NEVER alertable —
    only a STUCK progress phase is.

    The watchdog NEVER aborts a restore (R-D3) — it only alerts. The operator
    follows docs/runbooks/restore-from-telegram.md for manual recovery.
    """
    _, _, _, restore_path = _state_paths()
    raw = _load_state_raw(restore_path)
    if not isinstance(raw, dict):
        # Missing or non-dict — no restore in flight. Silent.
        return []
    phase = str(raw.get("phase") or "")
    if phase not in RESTORE_STUCK_PHASES:
        # Terminal or pre-restoring phase — not stuck-suspect.
        return []
    ts_value = raw.get("ts")
    # Reuse the same ISO parser as the other checks (parse_iso8601_epoch).
    from monitoring.backup_metrics import parse_iso8601_epoch
    epoch = parse_iso8601_epoch(ts_value)
    if epoch <= 0:
        # No parseable timestamp — can't prove staleness. Silent (don't
        # false-alarm on a malformed but recent state file).
        return []
    age_seconds = max(0.0, now - epoch)
    if age_seconds > RESTORE_STALE_THRESHOLD_MINUTES * 60:
        artifact = str(raw.get("artifact") or "—")
        admin_id = raw.get("admin_id", "—")
        message = (
            f"🔴 [WATCHDOG] Restore STUCK: phase '{phase}' for "
            f"{age_seconds / 60.0:.0f} min > {RESTORE_STALE_THRESHOLD_MINUTES:.0f} min "
            f"threshold. Artifact: {artifact}, admin: {admin_id}. "
            f"The sidecar may have died mid-restore — the DB may be in a "
            f"partial state. Manual recovery required: see "
            f"docs/runbooks/restore-from-telegram.md (the watchdog NEVER "
            f"aborts a restore — R-D3)."
        )
        return [await _alert(store, _CHECK_RESTORE, message, now=now)]
    return []


async def _check_pool_saturation(store: _WatchdogStore) -> List[str]:
    """Pool saturation > 90% → alert with current numbers. Never raises.

    pool_size == 0 means no pool semantics (SQLite NullPool in dev/tests, or
    the dependency not yet injected) — skip rather than false-alarm."""
    from monitoring.pool_metrics import collect_pool_metrics

    pool = collect_pool_metrics()
    checked_out = int(pool.get("checked_out", 0))
    pool_size = int(pool.get("pool_size", 0))
    max_overflow = int(pool.get("max_overflow", 0))
    capacity = pool_size + max_overflow
    if capacity <= 0:
        return []
    ratio = checked_out / capacity
    if ratio > POOL_SATURATION_THRESHOLD:
        message = (
            f"🔴 [WATCHDOG] DB pool saturation {ratio:.0%}: checked_out "
            f"{checked_out} / (pool_size {pool_size} + max_overflow "
            f"{max_overflow}) = {checked_out}/{capacity}. The bot is close to "
            f"exhausting its connection pool — expect pool timeouts."
        )
        return [await _alert(store, _CHECK_POOL, message)]  # no clock — saturation is instantaneous
    return [await _recovery(
        store, _CHECK_POOL,
        f"🟢 [WATCHDOG] DB pool saturation cleared: {ratio:.0%} "
        f"({checked_out}/{capacity} checked out).",
    )]


# ── dedup plumbing (shared by all checks) ───────────────────────────────────

async def _alert(store: _WatchdogStore, check: str,
                 message: str, now: Optional[float] = None) -> Optional[str]:
    """Dedup gate for alerts: no repeat of the same alert within 6 h.

    Returns the message to send, or None when suppressed by dedup. On send:
    marks the dedup key (TTL) + the alerting key (for recovery tracking),
    logger.warning's with the [WATCHDOG] prefix (grep-able in soak scans) and
    records the event in the 24h counter (Phase E — the digest's "watchdog
    alerts 24h" line). `now` is the cycle's resolved clock (spoofable)."""
    dedup_key = _DEDUP_PREFIX + check
    alerting_key = _ALERTING_PREFIX + check
    if await store.exists(dedup_key):
        logger.debug("[WATCHDOG] dedup: %s alert suppressed (<6h)", check)
        return None
    await store.set_ttl(dedup_key, ALERT_DEDUP_SECONDS)
    await store.set_forever(alerting_key)
    record_watchdog_alert_event(now)
    logger.warning(message)  # [WATCHDOG]-prefixed, grep-able (Phase F soak)
    return message


async def _info(store: _WatchdogStore, check: str,
                message: str, now: Optional[float] = None) -> Optional[str]:
    """[phase-0.T0.10] Informational notice — NOT an alert. Logs and returns
    the message, but does NOT set the dedup or alerting keys. This means:
      * the 24h alert counter is NOT incremented (this is not an alert);
      * when the grace window expires and the real alert should fire, it
        fires fresh without dedup interference from this notice;
      * no recovery notice is sent when the condition clears (informational
        notices are not "recovered from" — they just stop appearing).

    Use for expected/transient states that the operator should see once per
    dedup cycle but that do NOT represent a degradation. The drill-first-
    deployment grace is the canonical case (missing drill_state.json during
    the first 48h)."""
    logger.info(message)
    return message


async def _recovery(store: _WatchdogStore, check: str,
                     message: str) -> Optional[str]:
    """One-shot recovery notice: sent ONLY when a previously-alerted state
    turns fresh; clears both keys so it can not repeat."""
    dedup_key = _DEDUP_PREFIX + check
    alerting_key = _ALERTING_PREFIX + check
    if not await store.exists(alerting_key):
        return None
    await store.delete(alerting_key)
    await store.delete(dedup_key)
    logger.warning(message)  # recovery is also a [WATCHDOG] log event
    return message


# ── the job (advisory-locked; ADR-0017: observe + alert, never execute) ──────

async def _send_admin_alert(bot: Bot, message: str) -> int:
    """Deliver one alert to the admins via the existing notify service."""
    from services.notifications.admin import NotificationPriority, notify_admins

    return await notify_admins(
        bot=bot,
        message=message,
        priority=NotificationPriority.HIGH,
    )


async def run_watchdog_checks(
    bot: Bot,
    redis_client=None,
    now: Optional[float] = None,
    send: Optional[Callable[[str], Awaitable[int]]] = None,
) -> Dict[str, int]:
    """Run the three checks and deliver alerts. Returns a small summary
    ({"alerts_sent": n, "recoveries_sent": n}) for tests and logging.

    Injectables (tests): redis_client (or None → shared/_g_redis → memory),
    now (clock-spoofing), send (alert delivery spy — no network)."""
    if now is None:
        now = time.time()
    if redis_client is None:
        redis_client = _shared_redis_client()
    store = _WatchdogStore(redis_client, now=now)

    messages: List[str] = []
    # Each check is independently guarded — one failing check must not kill
    # the others (D.3 requirement).
    for name, coro_factory in (
        ("backup", lambda: _check_backup_staleness(store, now)),
        ("drill", lambda: _check_drill_staleness(store, now)),
        ("cloud", lambda: _check_cloud_staleness(store, now)),
        ("restore", lambda: _check_restore_staleness(store, now)),
        ("pool", lambda: _check_pool_saturation(store)),
    ):
        try:
            messages.extend(msg for msg in await coro_factory() if msg)
        except Exception as exc:
            logger.error("[WATCHDOG] check %s crashed (others continue): %s",
                         name, exc, exc_info=True)

    alerts_sent = 0
    recoveries_sent = 0
    if messages:
        if send is None:
            async def _default_send(text: str) -> int:
                return await _send_admin_alert(bot, text)
            send = _default_send
        for message in messages:
            # Count the attempt BEFORE delivery: a Telegram outage must not
            # erase the fact that the watchdog FIRED (delivery failure is
            # already error-logged above; the dedup keys are already set).
            if message.startswith("🟢"):
                recoveries_sent += 1
            else:
                alerts_sent += 1
            try:
                await send(message)
            except Exception as exc:
                logger.error("[WATCHDOG] alert delivery failed: %s", exc,
                             exc_info=True)
        logger.info(
            "[WATCHDOG] cycle complete: %d alert(s), %d recovery notice(s)",
            alerts_sent, recoveries_sent,
        )
    return {"alerts_sent": alerts_sent, "recoveries_sent": recoveries_sent}


async def watchdog_check_task(bot: Bot) -> None:
    """Cron entry point — every 15 min (scheduler/registration.py).

    Wrapped in ``with_advisory_lock`` (the utility's first real caller,
    PLAN_V3 F-11): with two bot instances only the lock holder runs the
    checks, so admins are never double-alerted. On SQLite (tests) the lock
    is a no-op and the checks run directly."""
    result = await with_advisory_lock(WATCHDOG_LOCK_KEY, run_watchdog_checks, bot)
    if result is None:
        logger.warning(
            "[WATCHDOG] cycle SKIPPED — advisory lock %s held elsewhere or "
            "lock path failed (fail-closed, will retry next interval)",
            WATCHDOG_LOCK_KEY,
        )


__all__ = [
    "watchdog_check_task",
    "run_watchdog_checks",
    "reset_watchdog_memory",
    "record_watchdog_alert_event",
    "get_watchdog_alerts_24h",
    "ALERT_EVENT_WINDOW_S",
    "BACKUP_STALE_THRESHOLD_HOURS",
    "BACKUP_CRITICAL_THRESHOLD_HOURS",
    "DRILL_STALE_THRESHOLD_HOURS",
    "CLOUD_STALE_THRESHOLD_HOURS",
    "RESTORE_STALE_THRESHOLD_MINUTES",
    "RESTORE_STUCK_PHASES",
    "POOL_SATURATION_THRESHOLD",
    "ALERT_DEDUP_SECONDS",
    "WATCHDOG_LOCK_KEY",
]
