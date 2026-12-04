"""
tests/test_watchdog.py — Phase D unit gates for the watchdog job
================================================================================
Per PROMPT_PHASE_D STEP D.3 (new file; no network, no docker):

  * Clock-spoofed backup_state.json: old last_success → EXACTLY ONE alert;
    second run within 6 h → no repeat (dedup); fresh state after the alert →
    one-shot recovery notice (and it never repeats while healthy).
  * Missing state files → the DISTINCT missing-message (not the age message).
  * State present but no success on record → the no-success message.
  * Drill staleness math (192 h = 8 d threshold) + recovery.
  * Pool saturation math (checked_out / (pool_size + max_overflow) > 0.9) —
    with current numbers in the message; capacity 0 → skipped (SQLite).
  * One failing check must not kill the others.
  * [WATCHDOG] logger.warning prefix (grep-able for Phase F soak scans).
  * Advisory-lock usage: the task is wrapped with with_advisory_lock (first
    real caller, F-11); sqlite-compatible path runs the checks directly.
  * Registration gates: 15-min interval, house pattern values, job id.
  * R-D3: the watchdog module never executes backups (no subprocess/pg_dump
    references — observe-and-alert only).
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

import scheduler.watchdog_jobs as wd
from monitoring import pool_metrics

REPO_ROOT = Path(__file__).resolve().parent.parent


def _read(relpath: str) -> str:
    path = REPO_ROOT / relpath
    assert path.exists(), f"missing file: {relpath}"
    return path.read_text(encoding="utf-8")


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


class AlertSpy:
    """Send-callable spy — no network, records every delivered message."""

    def __init__(self):
        self.messages: list = []

    async def __call__(self, message: str) -> int:
        self.messages.append(message)
        return 1

    @property
    def alerts(self):
        return [m for m in self.messages if not m.startswith("🟢")]

    @property
    def recoveries(self):
        return [m for m in self.messages if m.startswith("🟢")]


@pytest.fixture(autouse=True)
def _reset_watchdog_state():
    """Isolate the module-level no-Redis fallback between tests (the cron's
    dedup state must persist across RUNS but not leak across TESTS)."""
    wd.reset_watchdog_memory()
    yield
    wd.reset_watchdog_memory()


@pytest.fixture()
def state_files(tmp_path, monkeypatch):
    """Point the watchdog at tmp state files; return their paths.

    [Phase D] also points RESTORE_STATE_FILE + CLOUD_STATE_FILE at tmp paths
    so the new checks don't accidentally read the real /backup_cmds volume.
    The fixture returns the (backup, drill) 2-tuple for backwards compat;
    the restore + cloud tests access the tmp paths via env vars directly."""
    backup = tmp_path / "backup_state.json"
    drill = tmp_path / "drill_state.json"
    restore = tmp_path / "restore_state.json"
    cloud = tmp_path / "cloud_state.json"
    monkeypatch.setenv("BACKUP_STATE_FILE", str(backup))
    monkeypatch.setenv("DRILL_STATE_FILE", str(drill))
    monkeypatch.setenv("RESTORE_STATE_FILE", str(restore))
    monkeypatch.setenv("CLOUD_STATE_FILE", str(cloud))
    # Cloud is opt-in (BACKUP_CLOUD_ENABLED env) — default false so the
    # cloud check is silent unless a test explicitly enables it.
    monkeypatch.setenv("BACKUP_CLOUD_ENABLED", "false")
    return backup, drill


def _healthy_drill(drill_path, now):
    drill_path.write_text(json.dumps(
        {"last_status": "ok", "last_run": _iso(now - 3600)}))


def _healthy_backup(backup_path, now):
    backup_path.write_text(json.dumps(
        {"last_success": _iso(now - 3600), "last_size_bytes": 4096}))


@pytest.fixture()
def clean_pool_dependency():
    """Isolate pool_metrics module state between tests."""
    yield
    pool_metrics.set_pool_metrics_dependencies(None)


# ══════════════════════════════════════════════════════════════════════════════
# Backup staleness — the clock-spoofed D-4 gate scenario
# ══════════════════════════════════════════════════════════════════════════════

class TestBackupStaleness:
    async def test_stale_backup_fires_exactly_one_alert_then_dedup(
            self, state_files):
        """THE gate-D-4 scenario: old last_success → exactly ONE alert; a
        second run within 6 h does NOT repeat; a third run after the state
        turns fresh sends the one-shot recovery notice."""
        backup_path, drill_path = state_files
        now = time.time()
        # healthy drill (must not add noise to this scenario)
        drill_path.write_text(json.dumps(
            {"last_status": "ok", "last_run": _iso(now - 3600)}))
        # STALE backup: 27 h old (> 25 h threshold)
        backup_path.write_text(json.dumps(
            {"last_success": _iso(now - 27 * 3600), "last_size_bytes": 4096}))

        spy = AlertSpy()
        # Run 1 — the alert fires exactly once
        r1 = await wd.run_watchdog_checks(bot=None, now=now, send=spy)
        assert r1["alerts_sent"] == 1
        assert len(spy.alerts) == 1
        assert "27.0h" in spy.alerts[0]
        assert "25h" in spy.alerts[0]
        assert spy.alerts[0].startswith("🟠 [WATCHDOG]")

        # Run 2 — within 6 h: dedup suppresses the repeat
        r2 = await wd.run_watchdog_checks(bot=None, now=now + 300, send=spy)
        assert r2["alerts_sent"] == 0
        assert len(spy.alerts) == 1, "dedup violated: alert repeated within 6h"

        # Run 3 — state turns fresh (age 1 h): one-shot recovery notice
        backup_path.write_text(json.dumps(
            {"last_success": _iso(now + 3500 - 3600), "last_size_bytes": 4096}))
        r3 = await wd.run_watchdog_checks(bot=None, now=now + 3500, send=spy)
        assert r3["recoveries_sent"] == 1
        assert len(spy.recoveries) == 1
        assert spy.recoveries[0].startswith("🟢 [WATCHDOG]")

        # Run 4 — still fresh: the recovery never repeats
        r4 = await wd.run_watchdog_checks(bot=None, now=now + 4000, send=spy)
        assert r4["recoveries_sent"] == 0
        assert len(spy.recoveries) == 1

    async def test_alert_repeats_only_after_six_hours(self, state_files):
        """No repeat WITHIN 6 h — but after the TTL expires the alert fires
        again (the problem is still unsolved; admins must keep hearing it)."""
        backup_path, drill_path = state_files
        now = time.time()
        _healthy_drill(drill_path, now)
        backup_path.write_text(json.dumps(
            {"last_success": _iso(now - 30 * 3600)}))
        spy = AlertSpy()
        await wd.run_watchdog_checks(bot=None, now=now, send=spy)
        await wd.run_watchdog_checks(bot=None, now=now + 5.9 * 3600, send=spy)
        assert len(spy.alerts) == 1, "repeated before the 6h TTL expired"
        await wd.run_watchdog_checks(bot=None, now=now + 6.1 * 3600, send=spy)
        assert len(spy.alerts) == 2, "alert did not re-fire after 6h"

    async def test_critical_escalation_above_32h(self, state_files):
        backup_path, drill_path = state_files
        now = time.time()
        _healthy_drill(drill_path, now)
        backup_path.write_text(json.dumps(
            {"last_success": _iso(now - 40 * 3600)}))
        spy = AlertSpy()
        await wd.run_watchdog_checks(bot=None, now=now, send=spy)
        assert len(spy.alerts) == 1
        assert spy.alerts[0].startswith("🔴 [WATCHDOG]")
        assert "40.0h" in spy.alerts[0]
        assert "32h" in spy.alerts[0]

    async def test_fresh_backup_is_silent(self, state_files):
        backup_path, drill_path = state_files
        now = time.time()
        backup_path.write_text(json.dumps(
            {"last_success": _iso(now - 2 * 3600)}))
        drill_path.write_text(json.dumps(
            {"last_status": "ok", "last_run": _iso(now - 3600)}))
        spy = AlertSpy()
        result = await wd.run_watchdog_checks(bot=None, now=now, send=spy)
        assert spy.messages == [], "healthy state must stay silent"
        assert result == {"alerts_sent": 0, "recoveries_sent": 0}

    async def test_missing_backup_state_file_distinct_message(self, state_files):
        """Missing → infinitely stale with a DISTINCT message (D.3.1)."""
        _, drill_path = state_files
        _healthy_drill(drill_path, time.time())
        spy = AlertSpy()
        result = await wd.run_watchdog_checks(bot=None, now=time.time(), send=spy)
        assert result["alerts_sent"] == 1
        assert len(spy.alerts) == 1
        assert "MISSING" in spy.alerts[0]
        assert "age" not in spy.alerts[0].split("MISSING")[0], (
            "the missing-file alert must be the distinct message, not the age one"
        )

    async def test_missing_file_alert_also_dedupes_and_recovers(self, state_files):
        """The missing-file alert follows the same dedup/recovery protocol."""
        backup_path, drill_path = state_files
        now = time.time()
        _healthy_drill(drill_path, now)
        spy = AlertSpy()
        await wd.run_watchdog_checks(bot=None, now=now, send=spy)
        await wd.run_watchdog_checks(bot=None, now=now + 60, send=spy)
        assert len(spy.alerts) == 1, "missing-file alert repeated within 6h"
        # the sidecar comes up and succeeds → recovery notice
        backup_path.write_text(json.dumps(
            {"last_success": _iso(now + 120 - 1800)}))
        r = await wd.run_watchdog_checks(bot=None, now=now + 120, send=spy)
        assert r["recoveries_sent"] == 1
        assert spy.recoveries[0].startswith("🟢 [WATCHDOG]")

    async def test_state_present_but_never_succeeded(self, state_files):
        backup_path, drill_path = state_files
        _healthy_drill(drill_path, time.time())
        backup_path.write_text(json.dumps(
            {"last_success": "", "last_status": "failed"}))
        spy = AlertSpy()
        await wd.run_watchdog_checks(bot=None, now=time.time(), send=spy)
        assert len(spy.alerts) == 1
        assert "No successful backup on record" in spy.alerts[0]

    async def test_failed_status_does_not_refresh_age(self, state_files):
        """A FAILED recent backup attempt keeps the old success age — a failing
        sidecar must not look fresh (parse_backup_state semantics)."""
        backup_path, drill_path = state_files
        now = time.time()
        _healthy_drill(drill_path, now)
        backup_path.write_text(json.dumps({
            "last_attempt": _iso(now - 600),
            "last_success": _iso(now - 30 * 3600),  # old success
            "last_status": "failed",                 # recent failure
        }))
        spy = AlertSpy()
        await wd.run_watchdog_checks(bot=None, now=now, send=spy)
        assert len(spy.alerts) == 1
        assert "30.0h" in spy.alerts[0]


# ══════════════════════════════════════════════════════════════════════════════
# Drill staleness (threshold 8 days = 192 h)
# ══════════════════════════════════════════════════════════════════════════════

class TestDrillStaleness:
    async def test_stale_drill_alerts_after_eight_days(self, state_files):
        backup_path, drill_path = state_files
        now = time.time()
        backup_path.write_text(json.dumps(
            {"last_success": _iso(now - 3600)}))
        drill_path.write_text(json.dumps(
            {"last_status": "ok", "last_run": _iso(now - 200 * 3600)}))
        spy = AlertSpy()
        result = await wd.run_watchdog_checks(bot=None, now=now, send=spy)
        assert result["alerts_sent"] == 1
        assert "200h" in spy.alerts[0]
        assert "192h" in spy.alerts[0]
        assert "drill" in spy.alerts[0].lower()

    async def test_seven_day_drill_is_still_fresh(self, state_files):
        backup_path, drill_path = state_files
        now = time.time()
        backup_path.write_text(json.dumps(
            {"last_success": _iso(now - 3600)}))
        drill_path.write_text(json.dumps(
            {"last_status": "ok", "last_run": _iso(now - 7 * 24 * 3600)}))
        spy = AlertSpy()
        result = await wd.run_watchdog_checks(bot=None, now=now, send=spy)
        assert spy.messages == []
        assert result["alerts_sent"] == 0

    async def test_failed_drill_alerts_as_unproven(self, state_files):
        backup_path, drill_path = state_files
        now = time.time()
        backup_path.write_text(json.dumps(
            {"last_success": _iso(now - 3600)}))
        # last run FAILED recently → no success epoch → UNPROVEN restores
        drill_path.write_text(json.dumps(
            {"last_status": "failed", "last_run": _iso(now - 3600)}))
        spy = AlertSpy()
        await wd.run_watchdog_checks(bot=None, now=now, send=spy)
        assert len(spy.alerts) == 1
        assert "UNPROVEN" in spy.alerts[0]

    async def test_missing_drill_state_distinct_message(self, state_files):
        """[phase-0.T0.10] Red alert still fires when drill_state.json is
        MISSING and the deployment is OLDER than the 48h grace window. The
        deployment age is derived from the oldest file in /backups (the
        backup_state.json's parent dir = tmp_path here); we backdate an
        arbitrary file in that dir to >48h ago so the grace does NOT apply."""
        backup_path, _ = state_files
        now = time.time()
        _healthy_backup(backup_path, now)
        # Backdate a sentinel file in /backups (tmp_path) to 72h ago — older
        # than the 48h grace, so the missing-drill-state case escalates to red.
        import os as _os
        sentinel = backup_path.parent / ".deployment_marker"
        sentinel.write_text("birth")
        _os.utime(sentinel, (now - 72 * 3600, now - 72 * 3600))
        spy = AlertSpy()
        await wd.run_watchdog_checks(bot=None, now=now, send=spy)
        assert len(spy.alerts) == 1, (
            f"expected 1 red alert for missing drill + old deployment; "
            f"got {spy.alerts}"
        )
        assert "drill_state.json MISSING" in spy.alerts[0]

    async def test_T10_missing_drill_state_young_deployment_is_informational(
            self, state_files):
        """[phase-0.T0.10] A missing drill_state.json during the first 48h of
        a deployment is INFORMATIONAL (gray), not a red alert — the first
        weekly drill fires Sunday 05:30, so a fresh deployment has no drill
        on record yet. The deployment age is derived from the oldest file in
        /backups; with all files fresh (mtime ~now), age ~0 < 48h → grace."""
        backup_path, _ = state_files
        now = time.time()
        _healthy_backup(backup_path, now)
        spy = AlertSpy()
        await wd.run_watchdog_checks(bot=None, now=now, send=spy)
        # No RED alert — the informational notice is not a degradation.
        red_alerts = [m for m in spy.messages if m.startswith("🔴")]
        assert red_alerts == [], (
            f"expected NO red alerts during the 48h grace window; "
            f"got {red_alerts}"
        )
        # An informational notice IS sent (ℹ️ prefix, not 🔴 or 🟢).
        infos = [m for m in spy.messages if m.startswith("ℹ️")]
        assert len(infos) == 1, (
            f"expected exactly one informational notice during grace; "
            f"got {infos} (all messages: {spy.messages})"
        )
        assert "drill_state.json not found yet" in infos[0]
        assert "first-deployment grace" in infos[0]

    async def test_T10_missing_drill_state_olds_to_red_after_grace_expires(
            self, state_files):
        """[phase-0.T0.10] The grace window is 48h; once the deployment is
        older than 48h with no drill_state.json, the red alert fires (this
        is the same setup as test_missing_drill_state_distinct_message but
        expressed as an explicit boundary test for the grace threshold)."""
        backup_path, _ = state_files
        now = time.time()
        _healthy_backup(backup_path, now)
        # Backdate the sentinel to exactly 49h ago — just past the 48h grace.
        import os as _os
        sentinel = backup_path.parent / ".deployment_marker"
        sentinel.write_text("birth")
        _os.utime(sentinel, (now - 49 * 3600, now - 49 * 3600))
        spy = AlertSpy()
        await wd.run_watchdog_checks(bot=None, now=now, send=spy)
        assert len(spy.alerts) == 1
        assert "drill_state.json MISSING" in spy.alerts[0]

    async def test_drill_dedup_and_recovery(self, state_files):
        backup_path, drill_path = state_files
        now = time.time()
        backup_path.write_text(json.dumps(
            {"last_success": _iso(now - 3600)}))
        drill_path.write_text(json.dumps(
            {"last_status": "ok", "last_run": _iso(now - 250 * 3600)}))
        spy = AlertSpy()
        await wd.run_watchdog_checks(bot=None, now=now, send=spy)
        await wd.run_watchdog_checks(bot=None, now=now + 300, send=spy)
        assert len(spy.alerts) == 1
        drill_path.write_text(json.dumps(
            {"last_status": "ok", "last_run": _iso(now + 4000 - 3600)}))
        r = await wd.run_watchdog_checks(bot=None, now=now + 4000, send=spy)
        assert r["recoveries_sent"] == 1


# ══════════════════════════════════════════════════════════════════════════════
# Pool saturation math
# ══════════════════════════════════════════════════════════════════════════════

class _FakePoolManager:
    """db_manager-shaped fake whose pool speaks the canonical status string."""

    class _Engine:
        class _Pool:
            _max_overflow = 30

            def __init__(self, size, in_pool, overflow, checked_out):
                self._status = (f"Pool size: {size}  Connections in pool: "
                                f"{in_pool} Current Overflow: {overflow} "
                                f"Current Checked out connections: "
                                f"{checked_out}")

            def status(self):
                return self._status

        def __init__(self, *args):
            self.pool = self._Pool(*args)

    def __init__(self, *args):
        self.engine = self._Engine(*args)


class TestPoolSaturation:
    async def test_saturation_above_90pct_alerts_with_numbers(self, state_files):
        backup_path, drill_path = state_files
        now = time.time()
        backup_path.write_text(json.dumps(
            {"last_success": _iso(now - 3600)}))
        drill_path.write_text(json.dumps(
            {"last_status": "ok", "last_run": _iso(now - 3600)}))
        # 46 / (20 + 30) = 92% → saturation
        pool_metrics.set_pool_metrics_dependencies(
            _FakePoolManager(20, 4, 26, 46))
        spy = AlertSpy()
        result = await wd.run_watchdog_checks(bot=None, now=now, send=spy)
        assert result["alerts_sent"] == 1
        alert = spy.alerts[0]
        assert "92%" in alert
        assert "46/50" in alert
        assert "20" in alert and "30" in alert

    async def test_saturation_at_90pct_not_alerted(self, state_files):
        """Strictly > 0.9: exactly 90% (45/50) must NOT alert."""
        backup_path, drill_path = state_files
        now = time.time()
        backup_path.write_text(json.dumps(
            {"last_success": _iso(now - 3600)}))
        drill_path.write_text(json.dumps(
            {"last_status": "ok", "last_run": _iso(now - 3600)}))
        pool_metrics.set_pool_metrics_dependencies(
            _FakePoolManager(20, 5, 25, 45))
        spy = AlertSpy()
        result = await wd.run_watchdog_checks(bot=None, now=now, send=spy)
        assert result["alerts_sent"] == 0
        assert spy.messages == []

    async def test_zero_capacity_skips_check(self, state_files):
        """SQLite NullPool / pre-injection (pool_size=0, max_overflow=0):
        no pool semantics — no false alarm, no crash."""
        backup_path, drill_path = state_files
        now = time.time()
        backup_path.write_text(json.dumps(
            {"last_success": _iso(now - 3600)}))
        drill_path.write_text(json.dumps(
            {"last_status": "ok", "last_run": _iso(now - 3600)}))
        pool_metrics.set_pool_metrics_dependencies(None)
        spy = AlertSpy()
        result = await wd.run_watchdog_checks(bot=None, now=now, send=spy)
        assert result["alerts_sent"] == 0
        assert spy.messages == []

    async def test_saturation_recovery_notice(self, state_files):
        backup_path, drill_path = state_files
        now = time.time()
        backup_path.write_text(json.dumps(
            {"last_success": _iso(now - 3600)}))
        drill_path.write_text(json.dumps(
            {"last_status": "ok", "last_run": _iso(now - 3600)}))
        # saturated → alert
        pool_metrics.set_pool_metrics_dependencies(
            _FakePoolManager(20, 4, 26, 46))
        spy = AlertSpy()
        await wd.run_watchdog_checks(bot=None, now=now, send=spy)
        assert len(spy.alerts) == 1
        # pressure drops → one-shot recovery
        pool_metrics.set_pool_metrics_dependencies(
            _FakePoolManager(20, 30, 0, 10))
        r = await wd.run_watchdog_checks(bot=None, now=now + 300, send=spy)
        assert r["recoveries_sent"] == 1
        assert "cleared" in spy.recoveries[0]
        # healthy again → silent
        r = await wd.run_watchdog_checks(bot=None, now=now + 600, send=spy)
        assert r["recoveries_sent"] == 0
        assert len(spy.messages) == 2


# ══════════════════════════════════════════════════════════════════════════════
# [Phase D / ADR-0019] Restore-staleness — stuck restore > 30 min → CRITICAL
# ══════════════════════════════════════════════════════════════════════════════

class TestRestoreStaleness:
    """Gate D-5: a restore stuck in `restoring` or `sanity` for > 30 min
    fires EXACTLY ONE CRITICAL alert with the runbook pointer. The
    watchdog NEVER aborts a restore (R-D3) — it only alerts."""

    def _restore_path(self, monkeypatch):
        """Resolve the tmp restore_state.json path (set by the state_files
        fixture)."""
        import os
        return os.environ["RESTORE_STATE_FILE"]

    async def test_stuck_restoring_fires_critical_alert_once(
            self, state_files, monkeypatch):
        """restore_state.json phase=restoring, ts=45 min ago → 1 alert;
        second run within 6 h → dedup (no repeat)."""
        backup_path, drill_path = state_files
        now = time.time()
        _healthy_backup(backup_path, now)
        _healthy_drill(drill_path, now)
        restore_path = self._restore_path(monkeypatch)
        # 45 min ago — past the 30-min threshold.
        Path(restore_path).write_text(json.dumps({
            "phase": "restoring",
            "ts": _iso(now - 45 * 60),
            "artifact": "db_backup_daily_20261102T020000.sql.gz.gpg",
            "admin_id": 12345,
        }))
        spy = AlertSpy()
        r = await wd.run_watchdog_checks(bot=None, now=now, send=spy)
        assert r["alerts_sent"] == 1
        alert = spy.alerts[0]
        assert "Restore STUCK" in alert
        assert "restoring" in alert
        assert "45 min" in alert
        assert "30 min" in alert  # threshold mentioned
        assert "docs/runbooks/restore-from-telegram.md" in alert
        # Second run within 6 h → dedup (no repeat).
        r2 = await wd.run_watchdog_checks(bot=None, now=now + 300, send=spy)
        assert r2["alerts_sent"] == 0

    async def test_stuck_sanity_also_alerts(self, state_files, monkeypatch):
        """phase=sanity > 30 min → alert (sanity is millisecond-class;
        30 min there means the sidecar died between restoring and sanity)."""
        backup_path, drill_path = state_files
        now = time.time()
        _healthy_backup(backup_path, now)
        _healthy_drill(drill_path, now)
        restore_path = self._restore_path(monkeypatch)
        Path(restore_path).write_text(json.dumps({
            "phase": "sanity",
            "ts": _iso(now - 35 * 60),
            "artifact": "db_backup_weekly_20261101T030000.sql.gz.gpg",
            "admin_id": 999,
        }))
        spy = AlertSpy()
        r = await wd.run_watchdog_checks(bot=None, now=now, send=spy)
        assert r["alerts_sent"] == 1
        assert "sanity" in spy.alerts[0]

    async def test_recent_restoring_is_silent(self, state_files, monkeypatch):
        """phase=restoring but only 5 min old → NOT alertable (still in
        progress; the 30-min threshold is the stuck signal)."""
        backup_path, drill_path = state_files
        now = time.time()
        _healthy_backup(backup_path, now)
        _healthy_drill(drill_path, now)
        restore_path = self._restore_path(monkeypatch)
        Path(restore_path).write_text(json.dumps({
            "phase": "restoring",
            "ts": _iso(now - 5 * 60),
            "artifact": "db_backup_daily_x.sql.gz.gpg",
            "admin_id": 1,
        }))
        spy = AlertSpy()
        r = await wd.run_watchdog_checks(bot=None, now=now, send=spy)
        assert r["alerts_sent"] == 0
        assert spy.messages == []

    async def test_terminal_phases_never_alert(self, state_files, monkeypatch):
        """done/failed/rolled_back/rate_limited → NEVER alertable (terminal)."""
        backup_path, drill_path = state_files
        now = time.time()
        _healthy_backup(backup_path, now)
        _healthy_drill(drill_path, now)
        restore_path = self._restore_path(monkeypatch)
        for terminal in ("done", "failed", "rolled_back", "rate_limited"):
            Path(restore_path).write_text(json.dumps({
                "phase": terminal, "ts": _iso(now - 3600),  # 1 h ago
                "artifact": "x.sql.gz.gpg", "admin_id": 1,
            }))
            spy = AlertSpy()
            r = await wd.run_watchdog_checks(bot=None, now=now, send=spy)
            assert r["alerts_sent"] == 0, \
                f"terminal phase {terminal} must not alert"
            # Reset dedup state between iterations.
            wd.reset_watchdog_memory()

    async def test_pre_restoring_phases_never_alert(
            self, state_files, monkeypatch):
        """received/paused/safety_backup_done/verifying → not stuck-suspect
        (these are short-lived; only restoring + sanity count as stuck)."""
        backup_path, drill_path = state_files
        now = time.time()
        _healthy_backup(backup_path, now)
        _healthy_drill(drill_path, now)
        restore_path = self._restore_path(monkeypatch)
        for phase in ("received", "paused", "safety_backup_done", "verifying"):
            Path(restore_path).write_text(json.dumps({
                "phase": phase, "ts": _iso(now - 3600),
                "artifact": "x.sql.gz.gpg", "admin_id": 1,
            }))
            spy = AlertSpy()
            r = await wd.run_watchdog_checks(bot=None, now=now, send=spy)
            assert r["alerts_sent"] == 0, \
                f"phase {phase} must not alert (only restoring/sanity do)"
            wd.reset_watchdog_memory()

    async def test_missing_restore_state_is_silent(self, state_files):
        """No restore_state.json → no restore in flight → silent."""
        backup_path, drill_path = state_files
        now = time.time()
        _healthy_backup(backup_path, now)
        _healthy_drill(drill_path, now)
        # restore_state.json is the tmp path set by the fixture — never written.
        spy = AlertSpy()
        r = await wd.run_watchdog_checks(bot=None, now=now, send=spy)
        assert r["alerts_sent"] == 0

    async def test_threshold_constant_matches_contract(self):
        """The 30-min threshold is the contract value (single source of truth)."""
        assert wd.RESTORE_STALE_THRESHOLD_MINUTES == 30.0
        assert set(wd.RESTORE_STUCK_PHASES) == {"restoring", "sanity"}


# ══════════════════════════════════════════════════════════════════════════════
# Isolation of checks + logging + delivery resilience
# ══════════════════════════════════════════════════════════════════════════════

class TestCheckIsolationAndLogging:
    async def test_one_failing_check_does_not_kill_others(
            self, state_files, monkeypatch):
        backup_path, drill_path = state_files
        now = time.time()
        # backup is MISSING → its alert must still fire even if drill crashes
        drill_path.write_text(json.dumps(
            {"last_status": "ok", "last_run": _iso(now - 3600)}))

        async def exploding_drill(store, now):
            raise RuntimeError("drill check exploded")

        monkeypatch.setattr(wd, "_check_drill_staleness", exploding_drill)
        spy = AlertSpy()
        result = await wd.run_watchdog_checks(bot=None, now=now, send=spy)
        assert result["alerts_sent"] == 1
        assert "MISSING" in spy.alerts[0]

    async def test_alerts_logged_with_watchdog_prefix(
            self, state_files, caplog):
        backup_path, drill_path = state_files
        now = time.time()
        _healthy_drill(drill_path, now)
        backup_path.write_text(json.dumps(
            {"last_success": _iso(now - 27 * 3600)}))
        spy = AlertSpy()
        with caplog.at_level(logging.WARNING, logger="scheduler"):
            await wd.run_watchdog_checks(bot=None, now=now, send=spy)
        watchdog_warnings = [r for r in caplog.records
                             if "[WATCHDOG]" in r.getMessage()]
        assert watchdog_warnings, "alert must logger.warning with [WATCHDOG]"

    async def test_delivery_failure_does_not_raise(self, state_files):
        backup_path, drill_path = state_files
        _healthy_drill(drill_path, time.time())
        backup_path.write_text(json.dumps(
            {"last_success": _iso(time.time() - 27 * 3600)}))

        async def broken_send(message):
            raise RuntimeError("telegram down")

        result = await wd.run_watchdog_checks(
            bot=None, now=time.time(), send=broken_send)
        assert result["alerts_sent"] == 1  # attempted, delivery failed, logged

    async def test_default_delivery_uses_notify_admins(self, state_files, monkeypatch):
        """Without an injected send, alerts go through the real admin-notify
        service (HIGH priority) — proven with a patched notify_admins."""
        backup_path, drill_path = state_files
        _healthy_drill(drill_path, time.time())
        backup_path.write_text(json.dumps(
            {"last_success": _iso(time.time() - 27 * 3600)}))
        delivered = []

        async def fake_notify_admins(bot, message, parse_mode="HTML",
                                      admin_ids=None, priority=None):
            delivered.append((message, priority))
            return 1

        monkeypatch.setattr(
            "services.notifications.admin.notify_admins", fake_notify_admins)
        result = await wd.run_watchdog_checks(bot=None, now=time.time())
        assert result["alerts_sent"] == 1
        assert len(delivered) == 1
        message, priority = delivered[0]
        assert message.startswith("🟠 [WATCHDOG]")
        assert priority is not None


# ══════════════════════════════════════════════════════════════════════════════
# Dedup store — Redis backend (fake client) vs in-memory fallback
# ══════════════════════════════════════════════════════════════════════════════

class TestDedupStore:
    async def test_redis_backend_ttls_and_keys(self):
        fake = MagicMock()
        fake.exists = AsyncMock(return_value=False)
        fake.set = AsyncMock()
        fake.delete = AsyncMock()
        store = wd._WatchdogStore(fake)
        assert await store.exists("watchdog:dedup:x") is False
        await store.set_ttl("watchdog:dedup:x", 6 * 3600)
        fake.set.assert_called_once_with("watchdog:dedup:x", "1", ex=21600)
        await store.set_forever("watchdog:alerting:x")
        fake.set.assert_called_with("watchdog:alerting:x", "1")
        await store.delete("watchdog:dedup:x")
        fake.delete.assert_called_once_with("watchdog:dedup:x")

    async def test_in_memory_fallback_expires(self):
        store = wd._WatchdogStore(None)
        await store.set_ttl("k", 0.05)
        assert await store.exists("k") is True
        await asyncio.sleep(0.08)
        assert await store.exists("k") is False

    async def test_in_memory_forever_persists(self):
        store = wd._WatchdogStore(None)
        await store.set_forever("k")
        assert await store.exists("k") is True
        await store.delete("k")
        assert await store.exists("k") is False

    async def test_redis_errors_degrade_to_absent(self):
        fake = MagicMock()
        fake.exists = AsyncMock(side_effect=RuntimeError("redis down"))
        fake.set = AsyncMock(side_effect=RuntimeError("redis down"))
        fake.delete = AsyncMock(side_effect=RuntimeError("redis down"))
        store = wd._WatchdogStore(fake)
        assert await store.exists("k") is False  # degraded, never raises
        await store.set_ttl("k", 60)            # logged + swallowed
        await store.delete("k")

    async def test_dedup_with_fake_redis_backend(self, state_files):
        """The same clock-spoofed scenario through a Redis-shaped store:
        TTL key written with ex=21600, alert deduped across runs."""
        backup_path, drill_path = state_files
        now = time.time()
        drill_path.write_text(json.dumps(
            {"last_status": "ok", "last_run": _iso(now - 3600)}))
        backup_path.write_text(json.dumps(
            {"last_success": _iso(now - 27 * 3600)}))
        keys = {}

        class FakeRedis:
            async def exists(self, key):
                return key in keys

            async def set(self, key, value, ex=None):
                keys[key] = (value, ex)

            async def delete(self, key):
                keys.pop(key, None)

        spy = AlertSpy()
        await wd.run_watchdog_checks(
            bot=None, now=now, redis_client=FakeRedis(), send=spy)
        await wd.run_watchdog_checks(
            bot=None, now=now + 300, redis_client=FakeRedis(), send=spy)
        assert len(spy.alerts) == 1, "redis-backed dedup failed"
        assert keys["watchdog:dedup:backup_stale"] == ("1", 21600)
        assert "watchdog:alerting:backup_stale" in keys


# ══════════════════════════════════════════════════════════════════════════════
# Advisory-lock usage (F-11 — the utility's first real caller)
# ══════════════════════════════════════════════════════════════════════════════

class TestAdvisoryLockUsage:
    async def test_task_wrapped_in_with_advisory_lock(self, monkeypatch):
        """watchdog_check_task delegates through with_advisory_lock with the
        documented lock key (F-11)."""
        calls = {}

        async def fake_with_advisory_lock(lock_key, func, *args, **kwargs):
            calls["lock_key"] = lock_key
            calls["func"] = func
            return await func(*args, **kwargs)

        monkeypatch.setattr(wd, "with_advisory_lock", fake_with_advisory_lock)
        ran = {}

        async def fake_run(bot, **kwargs):
            ran["yes"] = True
            return {"alerts_sent": 0, "recoveries_sent": 0}

        monkeypatch.setattr(wd, "run_watchdog_checks", fake_run)
        await wd.watchdog_check_task(bot=object())
        assert calls["lock_key"] == wd.WATCHDOG_LOCK_KEY
        assert calls["func"] is wd.run_watchdog_checks
        assert ran.get("yes") is True

    async def test_sqlite_path_runs_checks_directly(self, state_files):
        """SQLite-compatible path (house test env): with_advisory_lock is a
        documented no-op → the task executes the checks for real."""
        backup_path, drill_path = state_files
        now = time.time()
        drill_path.write_text(json.dumps(
            {"last_status": "ok", "last_run": _iso(now - 3600)}))
        backup_path.write_text(json.dumps(
            {"last_success": _iso(now - 27 * 3600)}))
        spy = AlertSpy()
        # exercise via the task itself with a patched default sender (the
        # REAL with_advisory_lock runs: sqlite → documented no-op → checks run)
        import scheduler.watchdog_jobs as w
        orig = w._send_admin_alert

        async def patched_send(bot, message):
            await spy(message)
            return 1

        w._send_admin_alert = patched_send
        try:
            await w.watchdog_check_task(bot=None)
        finally:
            w._send_admin_alert = orig
        assert len(spy.alerts) == 1
        assert "27.0h" in spy.alerts[0]

    def test_lock_key_is_stable_and_documented(self):
        assert wd.WATCHDOG_LOCK_KEY == 0x0DBA
        content = _read("scheduler/watchdog_jobs.py")
        assert "with_advisory_lock(WATCHDOG_LOCK_KEY" in content


# ══════════════════════════════════════════════════════════════════════════════
# Registration + R-D3 static gates
# ══════════════════════════════════════════════════════════════════════════════

class TestRegistrationGates:
    def test_watchdog_registered_with_house_pattern(self):
        content = _read("scheduler/registration.py")
        assert "watchdog_check_task" in content
        assert 'minutes=15' in content
        assert 'id="watchdog_db_backup_health"' in content
        assert "max_instances=1, coalesce=True, misfire_grace_time=300" in content

    def test_registration_imports_watchdog(self):
        content = _read("scheduler/registration.py")
        assert "from scheduler.watchdog_jobs import watchdog_check_task" in content

    def test_r_d3_watchdog_never_executes_anything(self):
        """R-D3 / ADR-0017: observe + alert only — no subprocess, no pg_dump,
        no backup.sh, no trigger-file writes from the watchdog module.

        [Phase D / ADR-0019 amendment — R15 enumerated]: the watchdog now READS
        /backup_cmds/restore_state.json (the sidecar-written state file, mirroring
        backup_state.json on /backups) for the restore-staleness check. This is
        observe-only — the watchdog still never WRITES to /backup_cmds and never
        executes anything. The amendment TIGHTENS the rule: alongside the
        execution primitives, the WRITE-surface filenames (trigger_backup,
        restore_cmd, paused_ack, verify_cmd) are explicitly forbidden in the
        watchdog source — only restore_state.json (a read-only state file) may
        be referenced under /backup_cmds."""
        content = _read("scheduler/watchdog_jobs.py")
        # Execution primitives — unchanged (still forbidden).
        for forbidden in ("subprocess", "pg_dump", "backup.sh", "Popen",
                          "create_subprocess", "os.system"):
            assert forbidden not in content, (
                f"R-D3 violation: watchdog references '{forbidden}'"
            )
        # Write-surface filenames on /backup_cmds — the watchdog must NEVER
        # write any of these (it only reads restore_state.json).
        for write_surface in ("trigger_backup", "restore_cmd", "paused_ack",
                              "verify_cmd"):
            assert write_surface not in content, (
                f"R-D3 violation: watchdog references write-surface "
                f"'{write_surface}' on /backup_cmds"
            )
        # restore_state.json is the ONLY /backup_cmds file the watchdog reads
        # (the restore-staleness check). Assert it appears as a READ-only
        # state file (mirrors backup_state.json on /backups).
        assert "restore_state.json" in content
        assert "backup_state.json" in content
        # reading state + sending messages is all it does
        assert "notify_admins" in content

    def test_thresholds_match_the_contract(self):
        assert wd.BACKUP_STALE_THRESHOLD_HOURS == 25.0
        assert wd.DRILL_STALE_THRESHOLD_HOURS == 192.0  # 8 days
        assert wd.POOL_SATURATION_THRESHOLD == 0.90
        assert wd.ALERT_DEDUP_SECONDS == 6 * 3600
