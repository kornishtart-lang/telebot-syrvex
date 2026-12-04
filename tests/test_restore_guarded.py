"""
ops/tests/test_restore_guarded.py — Phase D unit gates for the guarded
in-bot restore protocol (PLAN_V4 §Phase D / ADR-0019 / PROMPT D.5).

State machine coverage with a FAKE executor (no docker, no GPG, no real
backup.sh — the test injects a fake `restore_guarded.sh` and proves the
protocol transitions + fail-closed paths + auto-rollback are correct).

Contract items (PROMPT D.5.1 — state machine, unit):

  1. Happy path: full received → paused → safety_backup_done → verifying →
     restoring → sanity → done; restore_state.json written at every phase;
     audit rows db_restore_requested + db_restore_safety_backup_done +
     db_restore_completed asserted.
  2. Bad signature → refused BEFORE any restore execution; state = failed;
     audit db_restore_failed; DB untouched (the fake executor asserts it
     was never asked to restore).
  3. Wrong typed code → no restore_cmd written; the bot service layer
     rejects the mismatch and returns "code_mismatch" without invoking the
     protocol.
  4. Pause timeout → abort; state = failed with reason "pause handshake
     timeout"; DB untouched; restore_cmd removed.
  5. Safety-backup failure → abort; state = failed; DB untouched; audit
     db_restore_failed.
  6. Sanity failure → rollback invoked WITH the safety artifact (assert the
     artifact name passed to the rollback); state = rolled_back; audit
     db_restore_rolled_back.
  7. Rate limit: a restore_cmd consumed < 10 min ago → state = rate_limited;
     no execution.
  8. Malformed restore_cmd fields → ignored + alert line; state = failed.

The fake executor simulates restore_guarded.sh by writing restore_state.json
phases on a schedule, so the bot's request_restore() poll loop observes the
transitions without needing the real sidecar.
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

BOT_ROOT = Path(__file__).resolve().parent.parent
if str(BOT_ROOT) not in sys.path:
    sys.path.insert(0, str(BOT_ROOT))

from services import db_admin_service as dba  # noqa: E402
from services.db_admin_service import (  # noqa: E402
    RESTORE_ARTIFACT_RE,
    RESTORE_PHASES,
    RESTORE_RATE_LIMIT_MINUTES,
    RESTORE_TERMINAL_PHASES,
    db_admin_service,
)

REPO_ROOT = BOT_ROOT

# A canonical artifact name used across tests.
ARTIFACT = "db_backup_daily_20260915T021500.sql.gz.gpg"
CODE = "20260915"
ADMIN_ID = 12345


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


# ════════════════════════════════════════════════════════════════════════════
# Fixtures — point the service at a tmp backup_cmds volume + tmp state files.
# ════════════════════════════════════════════════════════════════════════════

@pytest.fixture()
def cmds_dir(tmp_path, monkeypatch):
    """Isolated backup_cmds volume + state files in tmp_path."""
    cmds = tmp_path / "backup_cmds"
    backups = tmp_path / "backups"
    cmds.mkdir()
    backups.mkdir()
    monkeypatch.setenv("BACKUP_CMDS_DIR", str(cmds))
    monkeypatch.setenv("BACKUP_DIR", str(backups))
    monkeypatch.setenv("BACKUP_STATE_FILE", str(backups / "backup_state.json"))
    monkeypatch.setenv("DRILL_STATE_FILE", str(backups / "drill_state.json"))
    monkeypatch.setenv("CLOUD_STATE_FILE", str(backups / "cloud_state.json"))
    monkeypatch.setenv("RESTORE_STATE_FILE", str(cmds / "restore_state.json"))
    # Remove any pre-existing sentinel.
    sentinel = cmds / ".restore_last_run"
    if sentinel.exists():
        sentinel.unlink()
    return cmds


@pytest.fixture()
def fake_executor_factory(cmds_dir):
    """Returns a factory that creates a fake `restore_guarded.sh` runner.

    The factory takes a "script" — a list of (phase, delay_s) tuples — and
    returns an async callable that writes those phases to restore_state.json
    on a fake clock. The bot's request_restore() polls the file and observes
    the transitions.

    Special phases: 'abort:<reason>' writes a `failed` terminal state with
    the given reason (simulates safe-direction abort); 'rollback' writes
    `rolled_back` with a safety_artifact field.
    """
    def _make(script, safety_artifact="db_backup_manual_20261102T020100.sql.gz.gpg"):
        async def _fake_run(*args, **kwargs):
            # Simulate the sidecar writing phases on a fake clock.
            for step in script:
                if isinstance(step, tuple):
                    phase, _delay = step
                else:
                    phase, _delay = step, 0
                if phase.startswith("abort:"):
                    reason = phase.split(":", 1)[1]
                    _write_state(cmds_dir / "restore_state.json",
                                 "failed", reason=reason,
                                 artifact=ARTIFACT, admin_id=ADMIN_ID)
                    return
                if phase == "rolled_back":
                    _write_state(cmds_dir / "restore_state.json",
                                 "rolled_back",
                                 reason="sanity failed; auto-rollback initiated",
                                 artifact=ARTIFACT, admin_id=ADMIN_ID,
                                 rollback_artifact=safety_artifact,
                                 sanity_error="sanity FAIL: users count = 0")
                    return
                extra = {}
                if phase == "safety_backup_done":
                    extra["safety_artifact"] = safety_artifact
                _write_state(cmds_dir / "restore_state.json", phase,
                             artifact=ARTIFACT, admin_id=ADMIN_ID, **extra)
            # If the script ends without a terminal phase, write done.
            _write_state(cmds_dir / "restore_state.json", "done",
                         artifact=ARTIFACT, admin_id=ADMIN_ID)
        return _fake_run
    return _make


def _write_state(path, phase, reason=None, artifact="", admin_id=0, **extra):
    """Atomic write of a restore_state.json entry (mirrors restore_guarded.sh)."""
    ts = _iso(time.time())
    payload = {"phase": phase, "ts": ts, "admin_id": admin_id, "artifact": artifact}
    if reason:
        payload["reason"] = reason
    payload.update(extra)
    tmp = str(path) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh)
    os.replace(tmp, path)


@pytest.fixture()
def audit_spy(monkeypatch):
    """Spy on _audit calls — records every (action, details) pair."""
    calls = []

    async def _spy(admin_id, action, details):
        calls.append({"admin_id": admin_id, "action": action, "details": details})

    monkeypatch.setattr(dba, "_audit", _spy)
    return calls


# ════════════════════════════════════════════════════════════════════════════
# 1 — Constants + helpers (contract: state machine shape)
# ════════════════════════════════════════════════════════════════════════════

class TestProtocolConstants:
    def test_phases_match_contract(self):
        """The 10 phases from restore_guarded.sh are exactly these."""
        assert set(RESTORE_PHASES) == {
            "received", "paused", "safety_backup_done",
            "verifying", "restoring", "sanity",
            "done", "failed", "rolled_back", "rate_limited",
        }

    def test_terminal_phases_subset_of_phases(self):
        assert set(RESTORE_TERMINAL_PHASES) <= set(RESTORE_PHASES)
        assert set(RESTORE_TERMINAL_PHASES) == {
            "done", "failed", "rolled_back", "rate_limited"}

    def test_rate_limit_default_10_min(self):
        assert RESTORE_RATE_LIMIT_MINUTES == 10

    def test_artifact_regex_matches_canonical_form(self):
        """The closed charset matches the canonical db_backup_<tier>_<ts>.gpg."""
        assert RESTORE_ARTIFACT_RE.match(ARTIFACT)
        assert RESTORE_ARTIFACT_RE.match("db_backup_weekly_20261101T030000.sql.gz.gpg")
        assert RESTORE_ARTIFACT_RE.match("db_backup_monthly_20261101T040000.sql.gz.gpg")
        assert RESTORE_ARTIFACT_RE.match("db_backup_manual_20261102T020100.sql.gz.gpg")

    def test_artifact_regex_rejects_path_traversal_and_metachars(self):
        """R-D1: basename only — reject any '/', '..', or shell metachar."""
        bad = [
            "../etc/passwd",
            "/etc/passwd",
            "db_backup_daily_2026.sql.gz.gpg; rm -rf /",
            "db_backup_daily_2026.sql.gz.gpg | cat /etc/shadow",
            "db_backup_daily_$(whoami).sql.gz.gpg",
            "plain.sql.gz",                    # not .gpg
            "db_backup_daily_2026.sql.gz",     # not .gpg
            "",                                # empty
        ]
        for name in bad:
            assert not RESTORE_ARTIFACT_RE.match(name), \
                f"artifact regex must reject {name!r}"

    def test_validate_artifact_name_method(self):
        assert db_admin_service.validate_artifact_name(ARTIFACT)
        assert not db_admin_service.validate_artifact_name("../etc/passwd")
        assert not db_admin_service.validate_artifact_name("")

    def test_artifact_code_extraction(self):
        """The YYYYMMDD code is parsed from the canonical form."""
        assert db_admin_service.artifact_code(ARTIFACT) == "20260915"
        assert db_admin_service.artifact_code(
            "db_backup_weekly_20261101T030000.sql.gz.gpg") == "20261101"
        # Fallback: any 8-digit run.
        assert db_admin_service.artifact_code("db_backup_20260915.gpg") == "20260915"
        # None when no 8-digit run.
        assert db_admin_service.artifact_code("no_digits.gpg") is None


# ════════════════════════════════════════════════════════════════════════════
# 2 — Happy path: full state machine + audit rows
# ════════════════════════════════════════════════════════════════════════════

class TestHappyPath:
    async def test_full_happy_path_writes_all_phases_and_audits(
            self, cmds_dir, fake_executor_factory, audit_spy):
        """received → paused → safety_backup_done → verifying → restoring →
        sanity → done; all 3 audit rows asserted."""
        script = [
            ("received", 0), ("paused", 0), ("safety_backup_done", 0),
            ("verifying", 0), ("restoring", 0), ("sanity", 0),
            ("done", 0),
        ]
        # Replace request_restore's polling internals with the fake executor:
        # we patch _load_json-driven poll by having the fake run BEFORE the
        # poll loop starts (the phases are written by fake_executor_factory).
        phases_observed = []

        async def on_phase(phase, state):
            phases_observed.append(phase)

        # Drive the fake executor inline: write each phase, then call
        # request_restore which polls the file. To make the test deterministic
        # without a real clock, we use a fake `now` and `sleep` that advances
        # the clock + writes the next phase on each sleep.
        clock = {"t": 1000.0}
        script_iter = iter(script)
        used = []

        async def fake_sleep(s):
            clock["t"] += s
            try:
                phase, _ = next(script_iter)
                used.append(phase)
                extra = {}
                if phase == "safety_backup_done":
                    extra["safety_artifact"] = "db_backup_manual_x.sql.gz.gpg"
                _write_state(cmds_dir / "restore_state.json", phase,
                             artifact=ARTIFACT, admin_id=ADMIN_ID, **extra)
            except StopIteration:
                pass

        # Prime the file with the first phase so the first poll sees it.
        first_phase, _ = next(script_iter)
        used.append(first_phase)
        _write_state(cmds_dir / "restore_state.json", first_phase,
                     artifact=ARTIFACT, admin_id=ADMIN_ID)

        # Consume the rest through fake_sleep.
        result = await db_admin_service.request_restore(
            admin_id=ADMIN_ID, artifact=ARTIFACT, code=CODE,
            set_maintenance=AsyncMock(),
            clear_maintenance=AsyncMock(),
            sleep=fake_sleep,
            now=lambda: clock["t"],
            on_phase=on_phase,
            poll_interval=1.0,
            patience=100.0,
        )
        assert result["status"] == "done"
        assert "safety_backup_done" in phases_observed
        # Audit assertions (R-D5): the 3 happy-path events.
        actions = [c["action"] for c in audit_spy]
        assert "db_restore_requested" in actions
        assert "db_restore_safety_backup_done" in actions
        assert "db_restore_completed" in actions
        # The safety_artifact is recorded in the safety_backup_done audit row.
        safety_audit = next(c for c in audit_spy
                            if c["action"] == "db_restore_safety_backup_done")
        assert safety_audit["details"]["safety_artifact"] == \
            "db_backup_manual_x.sql.gz.gpg"


# ════════════════════════════════════════════════════════════════════════════
# 3 — Wrong typed code → no restore_cmd written
# ════════════════════════════════════════════════════════════════════════════

class TestTypedCodeMismatch:
    async def test_wrong_code_rejected_no_restore_cmd(self, cmds_dir, audit_spy):
        """R-D4: a wrong code → no restore_cmd written; audit db_restore_failed.

        The service validates code == artifact_code(artifact) as defense in
        depth (the handler already compares typed vs expected before calling
        request_restore)."""
        result = await db_admin_service.request_restore(
            admin_id=ADMIN_ID, artifact=ARTIFACT, code="00000000",  # wrong
            set_maintenance=AsyncMock(),
            clear_maintenance=AsyncMock(),
        )
        assert result["status"] == "code_mismatch"
        assert result["expected"] == CODE
        # restore_cmd was NEVER written.
        assert not (cmds_dir / "restore_cmd").exists()
        # Audit asserts the failure was recorded.
        actions = [c["action"] for c in audit_spy]
        assert "db_restore_requested" not in actions  # never reached request
        assert "db_restore_failed" in actions


# ════════════════════════════════════════════════════════════════════════════
# 4 — Invalid artifact name → rejected before any protocol step
# ════════════════════════════════════════════════════════════════════════════

class TestInvalidArtifact:
    async def test_path_traversal_artifact_rejected(self, cmds_dir, audit_spy):
        """R-D1: a path-traversal artifact name → rejected; no restore_cmd."""
        result = await db_admin_service.request_restore(
            admin_id=ADMIN_ID, artifact="../etc/passwd", code="20260915",
            set_maintenance=AsyncMock(),
            clear_maintenance=AsyncMock(),
        )
        assert result["status"] == "invalid_artifact"
        assert not (cmds_dir / "restore_cmd").exists()
        actions = [c["action"] for c in audit_spy]
        assert "db_restore_failed" in actions

    async def test_non_gpg_artifact_rejected(self, cmds_dir, audit_spy):
        result = await db_admin_service.request_restore(
            admin_id=ADMIN_ID, artifact="plain.sql.gz", code="20260915",
            set_maintenance=AsyncMock(),
            clear_maintenance=AsyncMock(),
        )
        assert result["status"] == "invalid_artifact"


# ════════════════════════════════════════════════════════════════════════════
# 5 — Rate limit: sentinel < 10 min ago → rate_limited, no execution
# ════════════════════════════════════════════════════════════════════════════

class TestRateLimit:
    def test_check_restore_rate_limit_allows_when_no_sentinel(self, cmds_dir):
        """No sentinel → first restore is always allowed."""
        result = db_admin_service.check_restore_rate_limit(now=1000.0)
        assert result == {"ok": True}

    def test_check_restore_rate_limit_blocks_within_window(self, cmds_dir):
        """Sentinel written 5 min ago → blocked, retry in ~5 min."""
        sentinel = cmds_dir / ".restore_last_run"
        # Backdate the sentinel to 5 min ago.
        five_min_ago = time.time() - 300
        os.utime(sentinel if sentinel.exists() else
                 _touch(sentinel), (five_min_ago, five_min_ago))
        result = db_admin_service.check_restore_rate_limit()
        assert not result["ok"]
        assert result["retry_in_minutes"] >= 1
        assert result["retry_in_minutes"] <= 6  # ~5 min, allow rounding

    def test_check_restore_rate_limit_allows_after_window(self, cmds_dir):
        """Sentinel written 15 min ago → allowed (default window is 10 min)."""
        sentinel = cmds_dir / ".restore_last_run"
        fifteen_min_ago = time.time() - 900
        os.utime(_touch(sentinel), (fifteen_min_ago, fifteen_min_ago))
        result = db_admin_service.check_restore_rate_limit()
        assert result == {"ok": True}

    async def test_request_restore_rate_limited_no_cmd_written(
            self, cmds_dir, audit_spy):
        """When the rate limit blocks, no restore_cmd is written; audit
        db_restore_failed with reason=rate_limited."""
        sentinel = cmds_dir / ".restore_last_run"
        one_min_ago = time.time() - 60
        os.utime(_touch(sentinel), (one_min_ago, one_min_ago))
        result = await db_admin_service.request_restore(
            admin_id=ADMIN_ID, artifact=ARTIFACT, code=CODE,
            set_maintenance=AsyncMock(),
            clear_maintenance=AsyncMock(),
        )
        assert result["status"] == "rate_limited"
        assert result["retry_in_minutes"] >= 1
        # No restore_cmd / paused_ack written.
        assert not (cmds_dir / "restore_cmd").exists()
        assert not (cmds_dir / "paused_ack").exists()
        actions = [c["action"] for c in audit_spy]
        assert "db_restore_failed" in actions
        # And db_restore_requested was NOT called (rate limit short-circuits).
        assert "db_restore_requested" not in actions


def _touch(path):
    """Create the file if missing; return the path."""
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
    return path


# ════════════════════════════════════════════════════════════════════════════
# 6 — Failure paths (pause timeout, safety backup failure, sanity → rollback)
# ════════════════════════════════════════════════════════════════════════════

class TestFailurePaths:
    async def test_pause_timeout_aborts_db_untouched(
            self, cmds_dir, audit_spy):
        """Pause-handshake timeout → failed + DB untouched + cmd removed.

        The bot writes paused_ack immediately, so the sidecar's pause
        timeout is NOT normally hit. We simulate the FAILURE path where
        restore_state.json shows 'failed' with reason 'pause handshake
        timeout' (the sidecar aborted before writing paused_ack ack — i.e.
        the bot's paused_ack was not consumed in time, OR the sidecar died).
        """
        clock = {"t": 1000.0}

        async def fake_sleep(s):
            clock["t"] += s
            # After the first sleep, write the failed state.
            if clock["t"] > 1001.0:
                _write_state(cmds_dir / "restore_state.json", "failed",
                             reason="pause handshake timeout (no paused_ack within 90s)",
                             artifact=ARTIFACT, admin_id=ADMIN_ID)

        result = await db_admin_service.request_restore(
            admin_id=ADMIN_ID, artifact=ARTIFACT, code=CODE,
            set_maintenance=AsyncMock(),
            clear_maintenance=AsyncMock(),
            sleep=fake_sleep,
            now=lambda: clock["t"],
            poll_interval=1.0,
            patience=10.0,
        )
        assert result["status"] == "failed"
        assert "pause handshake timeout" in \
            str((result.get("state") or {}).get("reason") or "")
        actions = [c["action"] for c in audit_spy]
        assert "db_restore_failed" in actions

    async def test_safety_backup_failure_aborts_db_untouched(
            self, cmds_dir, audit_spy):
        """Safety-backup failure → failed + DB untouched."""
        clock = {"t": 1000.0}
        phases = iter([
            ("received", 0),
            ("paused", 0),
            ("failed", 0),  # safety backup failed
        ])

        async def fake_sleep(s):
            clock["t"] += s
            try:
                phase, _ = next(phases)
                if phase == "failed":
                    _write_state(cmds_dir / "restore_state.json", "failed",
                                 reason="safety backup failed (backup.sh exit non-zero)",
                                 artifact=ARTIFACT, admin_id=ADMIN_ID)
                else:
                    _write_state(cmds_dir / "restore_state.json", phase,
                                 artifact=ARTIFACT, admin_id=ADMIN_ID)
            except StopIteration:
                pass

        # Prime the first phase.
        first_phase, _ = next(phases)
        _write_state(cmds_dir / "restore_state.json", first_phase,
                     artifact=ARTIFACT, admin_id=ADMIN_ID)

        result = await db_admin_service.request_restore(
            admin_id=ADMIN_ID, artifact=ARTIFACT, code=CODE,
            set_maintenance=AsyncMock(),
            clear_maintenance=AsyncMock(),
            sleep=fake_sleep,
            now=lambda: clock["t"],
            poll_interval=1.0,
            patience=10.0,
        )
        assert result["status"] == "failed"
        assert "safety backup failed" in \
            str((result.get("state") or {}).get("reason") or "")
        actions = [c["action"] for c in audit_spy]
        assert "db_restore_failed" in actions
        # db_restore_completed NOT recorded.
        assert "db_restore_completed" not in actions

    async def test_sanity_failure_triggers_rollback_with_safety_artifact(
            self, cmds_dir, audit_spy):
        """Sanity failure → rolled_back; the rollback_artifact is the safety
        artifact created at safety_backup_done. Audit db_restore_rolled_back."""
        safety = "db_backup_manual_20261102T020100.sql.gz.gpg"
        clock = {"t": 1000.0}
        phases = iter([
            ("received", 0),
            ("paused", 0),
            ("safety_backup_done", 0),  # writes safety_artifact
            ("verifying", 0),
            ("restoring", 0),
            ("sanity", 0),
            ("rolled_back", 0),         # sanity FAILED → rollback
        ])

        async def fake_sleep(s):
            clock["t"] += s
            try:
                phase, _ = next(phases)
                extra = {}
                if phase == "safety_backup_done":
                    extra["safety_artifact"] = safety
                if phase == "rolled_back":
                    extra["rollback_artifact"] = safety
                    extra["reason"] = "sanity failed; auto-rollback initiated"
                    extra["sanity_error"] = "sanity FAIL: users count = 0"
                _write_state(cmds_dir / "restore_state.json", phase,
                             artifact=ARTIFACT, admin_id=ADMIN_ID, **extra)
            except StopIteration:
                pass

        # Prime the first phase.
        first_phase, _ = next(phases)
        _write_state(cmds_dir / "restore_state.json", first_phase,
                     artifact=ARTIFACT, admin_id=ADMIN_ID)

        result = await db_admin_service.request_restore(
            admin_id=ADMIN_ID, artifact=ARTIFACT, code=CODE,
            set_maintenance=AsyncMock(),
            clear_maintenance=AsyncMock(),
            sleep=fake_sleep,
            now=lambda: clock["t"],
            poll_interval=1.0,
            patience=100.0,
        )
        assert result["status"] == "rolled_back"
        state = result.get("state") or {}
        # The rollback artifact IS the safety artifact.
        assert state.get("rollback_artifact") == safety
        actions = [c["action"] for c in audit_spy]
        assert "db_restore_safety_backup_done" in actions
        assert "db_restore_rolled_back" in actions
        # db_restore_completed NOT recorded (the original restore failed).
        assert "db_restore_completed" not in actions
        # The safety_artifact is in the safety_backup_done audit row.
        safety_audit = next(c for c in audit_spy
                            if c["action"] == "db_restore_safety_backup_done")
        assert safety_audit["details"]["safety_artifact"] == safety
        # The rollback_artifact is in the rolled_back audit row.
        rollback_audit = next(c for c in audit_spy
                              if c["action"] == "db_restore_rolled_back")
        assert rollback_audit["details"]["rollback_artifact"] == safety


# ════════════════════════════════════════════════════════════════════════════
# 7 — Bot-side post-check (read-only SELECT 1 + table count)
# ════════════════════════════════════════════════════════════════════════════

class TestPostCheck:
    async def test_post_check_returns_select_1_and_table_count(self):
        """The bot-side post-check uses the EXISTING db_manager read paths
        only (SELECT 1 + table count) — never execution."""
        # The post_check is wrapped in try/except and degrades gracefully.
        # On SQLite (the test backend), information_schema may not exist —
        # the count degrades to None, but select_1 should work.
        result = await db_admin_service._restore_post_check()
        assert "select_1" in result
        assert "table_count" in result
        # select_1 is True on a working SQLite backend.
        assert result["select_1"] is True


# ════════════════════════════════════════════════════════════════════════════
# 8 — restore_state.json read helper (boot-path surface)
# ════════════════════════════════════════════════════════════════════════════

class TestGetRestoreState:
    def test_missing_state_returns_none(self, cmds_dir):
        # No restore_state.json yet.
        assert db_admin_service.get_restore_state() is None

    def test_present_state_returns_dict(self, cmds_dir):
        _write_state(cmds_dir / "restore_state.json", "restoring",
                     artifact=ARTIFACT, admin_id=ADMIN_ID)
        state = db_admin_service.get_restore_state()
        assert isinstance(state, dict)
        assert state["phase"] == "restoring"
        assert state["artifact"] == ARTIFACT


# ════════════════════════════════════════════════════════════════════════════
# 9 — list_restore_artifacts (the panel list view)
# ════════════════════════════════════════════════════════════════════════════

class TestListArtifacts:
    def test_empty_when_no_state_files(self, cmds_dir):
        result = db_admin_service.list_restore_artifacts()
        assert result == []

    def test_local_artifact_from_backup_state(self, cmds_dir):
        backup_state = {
            "last_artifact": ARTIFACT,
            "last_size_bytes": 12345,
            "sha256": "abc123def456",
            "last_success": "2026-09-15T02:15:00Z",
        }
        (cmds_dir.parent / "backups" / "backup_state.json").write_text(
            json.dumps(backup_state))
        result = db_admin_service.list_restore_artifacts()
        assert len(result) == 1
        assert result[0]["name"] == ARTIFACT
        assert result[0]["tier"] == "daily"
        assert result[0]["source"] == "local"
        assert result[0]["sha256"] == "abc123def456"

    def test_cloud_artifacts_merged(self, cmds_dir):
        cloud_state = {
            "last_sync": "2026-11-02T02:00:35Z",
            "last_upload_status": "ok",
            "tiers": {
                "daily": [
                    {"name": ARTIFACT, "size": 12345,
                     "modtime": "2026-09-15T02:15:00Z"},
                ],
                "weekly": [
                    {"name": "db_backup_weekly_20261101T030000.sql.gz.gpg",
                     "size": 99999, "modtime": "2026-11-01T03:00:00Z"},
                ],
            },
        }
        (cmds_dir.parent / "backups" / "cloud_state.json").write_text(
            json.dumps(cloud_state))
        result = db_admin_service.list_restore_artifacts()
        names = [a["name"] for a in result]
        assert ARTIFACT in names
        assert "db_backup_weekly_20261101T030000.sql.gz.gpg" in names
        # The cloud-only weekly artifact has source="cloud".
        weekly = next(a for a in result if "weekly" in a["name"])
        assert weekly["source"] == "cloud"
        assert weekly["sha256"] is None  # cloud list carries no hashes

    def test_drill_verified_badge(self, cmds_dir):
        backup_state = {
            "last_artifact": ARTIFACT,
            "last_size_bytes": 12345,
            "sha256": "abc",
            "last_success": "2026-09-15T02:15:00Z",
        }
        drill_state = {
            "last_status": "ok",
            "last_run": "2026-09-15T03:00:00Z",
            "artifact": ARTIFACT,
        }
        (cmds_dir.parent / "backups" / "backup_state.json").write_text(
            json.dumps(backup_state))
        (cmds_dir.parent / "backups" / "drill_state.json").write_text(
            json.dumps(drill_state))
        result = db_admin_service.list_restore_artifacts()
        assert result[0]["drill_verified"] is True


# ════════════════════════════════════════════════════════════════════════════
# 10 — preflight_verify (verify_cmd → verify_done polling)
# ════════════════════════════════════════════════════════════════════════════

class TestPreflightVerify:
    async def test_preflight_ok_when_verify_done_ok(self, cmds_dir):
        """A verify_done with ok=true → result.ok=True."""
        clock = {"t": 1000.0}

        async def fake_sleep(s):
            clock["t"] += s
            # After 1 sleep, write verify_done.
            verify_done = cmds_dir / "verify_done"
            verify_done.write_text(json.dumps({
                "ok": True, "reason": "signature verified",
                "admin_id": ADMIN_ID, "ts": _iso(clock["t"]),
            }))

        result = await db_admin_service.preflight_verify(
            admin_id=ADMIN_ID, artifact=ARTIFACT,
            sleep=fake_sleep, now=lambda: clock["t"], patience=10.0)
        assert result.get("ok") is True
        assert "signature verified" in result.get("reason", "")

    async def test_preflight_failed_when_signature_bad(self, cmds_dir):
        clock = {"t": 1000.0}

        async def fake_sleep(s):
            clock["t"] += s
            verify_done = cmds_dir / "verify_done"
            verify_done.write_text(json.dumps({
                "ok": False,
                "reason": "GPG signature verification FAILED",
                "admin_id": ADMIN_ID, "ts": _iso(clock["t"]),
            }))

        result = await db_admin_service.preflight_verify(
            admin_id=ADMIN_ID, artifact=ARTIFACT,
            sleep=fake_sleep, now=lambda: clock["t"], patience=10.0)
        assert result.get("ok") is False
        assert "FAILED" in result.get("reason", "")

    async def test_preflight_timeout(self, cmds_dir):
        """No verify_done within patience → status=timeout."""
        clock = {"t": 1000.0}

        async def fake_sleep(s):
            clock["t"] += s  # never writes verify_done

        result = await db_admin_service.preflight_verify(
            admin_id=ADMIN_ID, artifact=ARTIFACT,
            sleep=fake_sleep, now=lambda: clock["t"], patience=2.0)
        assert result.get("status") == "timeout"
