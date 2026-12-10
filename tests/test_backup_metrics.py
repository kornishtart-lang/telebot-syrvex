"""
tests/test_backup_metrics.py — Phase C backup-metrics unit gates
================================================================================
Per PROMPT_PHASE_C STEP C.5 (new):
  * parsing pure functions (ISO→epoch, backup-state, drill-state);
  * missing files → zeros (never crashes — a dead sidecar must surface as a
    zero gauge, not a crashed /metrics endpoint);
  * corrupt JSON → zeros (same rule);
  * all five contract metric names rendered in Prometheus text format;
  * the /metrics wiring exists in monitoring/health.py (render hook appended
    to the existing endpoint — NO new endpoint; auth stays VULN-6.13).
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from monitoring.backup_metrics import (
    collect_backup_metrics,
    parse_backup_state,
    parse_cloud_state,
    parse_drill_state,
    parse_iso8601_epoch,
    render_backup_metrics,
)

# [V4 Phase C] two cloud gauges added (ADR-0018) — mechanical update to the
# METRIC_NAMES tuple; additive, not a weakening of existing assertions.
METRIC_NAMES = (
    "backup_last_success_timestamp",
    "backup_last_success_age_seconds",
    "backup_artifact_size_bytes",
    "backup_drill_last_success_timestamp",
    "backup_drill_last_success_age_seconds",
    "backup_cloud_last_success_timestamp",
    "backup_cloud_last_success_age_seconds",
)


# ══════════════════════════════════════════════════════════════════════════════
# PURE PARSING FUNCTIONS
# ══════════════════════════════════════════════════════════════════════════════

class TestParseIso8601Epoch:
    def test_valid_zulu_timestamp(self):
        from datetime import datetime, timezone
        expected = datetime(
            2026, 10, 31, 9, 20, 17, tzinfo=timezone.utc).timestamp()
        assert parse_iso8601_epoch("2026-10-31T09:20:17Z") == pytest.approx(expected)

    def test_valid_offset_timestamp(self):
        assert parse_iso8601_epoch("2026-10-31T09:20:17+00:00") > 1.7e9

    def test_naive_timestamp_treated_as_utc(self):
        assert parse_iso8601_epoch("2026-10-31T09:20:17") == pytest.approx(
            parse_iso8601_epoch("2026-10-31T09:20:17Z"), abs=2)

    @pytest.mark.parametrize("bad", [None, "", "   ", "garbage", "2026-13-99", 42, []])
    def test_unparsable_returns_zero(self, bad):
        assert parse_iso8601_epoch(bad) == 0.0


class TestParseBackupState:
    def test_full_payload(self):
        raw = {"last_success": "2026-10-31T09:20:17Z", "last_size_bytes": 4096}
        parsed = parse_backup_state(raw)
        assert parsed["last_success_epoch"] > 1.7e9
        assert parsed["artifact_size_bytes"] == 4096

    def test_missing_last_success_is_zero(self):
        parsed = parse_backup_state({"last_size_bytes": 10})
        assert parsed["last_success_epoch"] == 0.0

    @pytest.mark.parametrize("bad_size", [-5, "x", None])
    def test_bad_size_degrades_to_zero(self, bad_size):
        parsed = parse_backup_state({"last_size_bytes": bad_size})
        assert parsed["artifact_size_bytes"] == 0

    def test_float_size_truncates_like_json_number(self):
        """JSON numbers may legitimately decode as floats — 2048.0 → 2048."""
        parsed = parse_backup_state({"last_size_bytes": 2048.0})
        assert parsed["artifact_size_bytes"] == 2048

    @pytest.mark.parametrize("not_a_dict", [None, [], "x", 42])
    def test_non_dict_input_returns_zeroes(self, not_a_dict):
        parsed = parse_backup_state(not_a_dict)
        assert parsed == {"last_success_epoch": 0.0, "artifact_size_bytes": 0}


class TestParseDrillState:
    def test_ok_drill_yields_epoch(self):
        parsed = parse_drill_state(
            {"last_status": "ok", "last_run": "2026-10-31T05:30:00Z"})
        assert parsed["last_success_epoch"] > 1.7e9

    def test_failed_drill_does_not_refresh(self):
        """A failed drill must not look like a fresh success (staleness
        gauge semantics — Phase D watchdog depends on this)."""
        parsed = parse_drill_state(
            {"last_status": "failed", "last_run": "2026-10-31T05:30:00Z"})
        assert parsed["last_success_epoch"] == 0.0

    @pytest.mark.parametrize("not_a_dict", [None, [], "x"])
    def test_non_dict_input_returns_zero(self, not_a_dict):
        assert parse_drill_state(not_a_dict) == {"last_success_epoch": 0.0}


class TestParseCloudState:
    """[V4 Phase C / ADR-0018] cloud_state.json parser — mirrors drill semantics."""

    def test_ok_upload_yields_epoch(self):
        parsed = parse_cloud_state(
            {"last_upload_status": "ok", "last_sync": "2026-11-02T02:00:35Z"})
        assert parsed["last_success_epoch"] > 1.7e9

    def test_failed_upload_does_not_refresh(self):
        """A failed cloud upload must not refresh the staleness gauge."""
        parsed = parse_cloud_state(
            {"last_upload_status": "failed", "last_sync": "2026-11-02T02:00:35Z"})
        assert parsed["last_success_epoch"] == 0.0

    @pytest.mark.parametrize("not_a_dict", [None, [], "x"])
    def test_non_dict_input_returns_zero(self, not_a_dict):
        assert parse_cloud_state(not_a_dict) == {"last_success_epoch": 0.0}


# ══════════════════════════════════════════════════════════════════════════════
# MISSING FILES → ZEROS (never crashes)
# ══════════════════════════════════════════════════════════════════════════════

class TestCollectZeros:
    def test_missing_files_render_all_zeros(self, tmp_path, monkeypatch):
        monkeypatch.setenv("BACKUP_STATE_FILE",
                           str(tmp_path / "nope_backup_state.json"))
        monkeypatch.setenv("DRILL_STATE_FILE", str(tmp_path / "nope_drill.json"))
        monkeypatch.setenv("CLOUD_STATE_FILE", str(tmp_path / "nope_cloud.json"))
        m = collect_backup_metrics(now=1.9e9)
        assert set(m) == set(METRIC_NAMES)
        assert all(v == 0.0 for v in m.values()), m

    def test_corrupt_json_renders_zeros(self, tmp_path, monkeypatch):
        backup_state = tmp_path / "backup_state.json"
        backup_state.write_text("{ this is not json !!!", encoding="utf-8")
        drill_state = tmp_path / "drill_state.json"
        drill_state.write_text("", encoding="utf-8")
        cloud_state = tmp_path / "cloud_state.json"
        cloud_state.write_text("{broken", encoding="utf-8")
        monkeypatch.setenv("BACKUP_STATE_FILE", str(backup_state))
        monkeypatch.setenv("DRILL_STATE_FILE", str(drill_state))
        monkeypatch.setenv("CLOUD_STATE_FILE", str(cloud_state))
        m = collect_backup_metrics(now=1.9e9)
        assert all(v == 0.0 for v in m.values()), (
            "corrupt state files must degrade to zeros, not crash"
        )

    def test_valid_files_compute_ages(self, tmp_path, monkeypatch):
        now = time.time()
        backup_state = tmp_path / "backup_state.json"
        backup_state.write_text(json.dumps({
            "last_success": "2026-10-31T09:00:00Z", "last_size_bytes": 2048,
        }), encoding="utf-8")
        drill_state = tmp_path / "drill_state.json"
        drill_state.write_text(json.dumps({
            "last_status": "ok", "last_run": "2026-10-31T09:00:00Z",
        }), encoding="utf-8")
        cloud_state = tmp_path / "cloud_state.json"
        cloud_state.write_text(json.dumps({
            "last_upload_status": "ok", "last_sync": "2026-10-31T09:00:00Z",
        }), encoding="utf-8")
        monkeypatch.setenv("BACKUP_STATE_FILE", str(backup_state))
        monkeypatch.setenv("DRILL_STATE_FILE", str(drill_state))
        monkeypatch.setenv("CLOUD_STATE_FILE", str(cloud_state))
        m = collect_backup_metrics(now=now)
        expected_epoch = parse_iso8601_epoch("2026-10-31T09:00:00Z")
        assert m["backup_last_success_timestamp"] == pytest.approx(expected_epoch)
        assert m["backup_drill_last_success_timestamp"] == pytest.approx(expected_epoch)
        assert m["backup_cloud_last_success_timestamp"] == pytest.approx(expected_epoch)
        assert m["backup_last_success_age_seconds"] == pytest.approx(
            now - expected_epoch, rel=1e-6)
        assert m["backup_cloud_last_success_age_seconds"] == pytest.approx(
            now - expected_epoch, rel=1e-6)
        assert m["backup_artifact_size_bytes"] == 2048.0

    def test_future_timestamp_clamps_age_to_zero(self, tmp_path, monkeypatch):
        backup_state = tmp_path / "backup_state.json"
        backup_state.write_text(json.dumps({
            "last_success": "2999-01-01T00:00:00Z", "last_size_bytes": 1,
        }), encoding="utf-8")
        monkeypatch.setenv("BACKUP_STATE_FILE", str(backup_state))
        monkeypatch.setenv("DRILL_STATE_FILE",
                           str(tmp_path / "nope_drill.json"))
        monkeypatch.setenv("CLOUD_STATE_FILE",
                           str(tmp_path / "nope_cloud.json"))
        m = collect_backup_metrics(now=1.9e9)
        assert m["backup_last_success_age_seconds"] == 0.0


# ══════════════════════════════════════════════════════════════════════════════
# RENDER + /metrics WIRING
# ══════════════════════════════════════════════════════════════════════════════

class TestRender:
    def test_all_five_metric_names_rendered(self, tmp_path, monkeypatch):
        monkeypatch.setenv("BACKUP_STATE_FILE",
                           str(tmp_path / "missing_backup.json"))
        monkeypatch.setenv("DRILL_STATE_FILE", str(tmp_path / "missing_drill.json"))
        monkeypatch.setenv("CLOUD_STATE_FILE", str(tmp_path / "missing_cloud.json"))
        out = render_backup_metrics()
        for name in METRIC_NAMES:
            assert f"{name} " in out, f"metric not rendered: {name}"
            assert f"# TYPE {name} gauge" in out
            assert f"# HELP {name} " in out

    def test_rendered_values_are_numbers(self, tmp_path, monkeypatch):
        backup_state = tmp_path / "backup_state.json"
        backup_state.write_text(json.dumps({
            "last_success": "2026-10-31T09:00:00Z", "last_size_bytes": 2048,
        }), encoding="utf-8")
        monkeypatch.setenv("BACKUP_STATE_FILE", str(backup_state))
        monkeypatch.setenv("DRILL_STATE_FILE", str(tmp_path / "missing.json"))
        monkeypatch.setenv("CLOUD_STATE_FILE", str(tmp_path / "missing_cloud.json"))
        out = render_backup_metrics()
        for line in out.splitlines():
            if line and not line.startswith("#"):
                _, value = line.rsplit(" ", 1)
                float(value)  # must parse

    def test_metrics_wired_into_health_endpoint(self):
        """No new endpoint: the render hook is appended inside the existing
        auth-protected /metrics handler (VULN-6.13 stays intact)."""
        health = Path(__file__).resolve().parent.parent / "monitoring" / "health.py"
        content = health.read_text(encoding="utf-8")
        assert "from monitoring.backup_metrics import render_backup_metrics" in content
        # still exactly three routes — no new endpoint
        assert content.count("app.router.add_get(") == 3
        assert 'app.router.add_get("/metrics", _handle_metrics)' in content
