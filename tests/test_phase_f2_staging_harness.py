"""
tests/test_phase_f2_staging_harness.py — [V4 Phase F / PLAN_V4 §Step F.4.2]
================================================================================
Gate F-3 as a battery test: runs the fake-docker harness
(ops/ci/harness/run_harness.sh — stub docker/rclone in PATH) which drives
ops/ci/staging_run.sh through:

  * one CLEAN sandbox  → exit 0 + "ALL 10 STEPS GREEN"
  * 19 planted-failure sandboxes → exit non-zero at exactly the expected
    step (R-F3: a green run that swallowed an expected failure is a blocker)

Auto-skips without bash (the dev-container / Windows-host case).
Runtime ≈ 30-60 s (the restore_stuck case waits out a short timeout).
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
HARNESS = REPO_ROOT / "ops" / "ci" / "harness" / "run_harness.sh"

_bash_available = subprocess.run(
    ["which", "bash"], capture_output=True).returncode == 0


@pytest.mark.skipif(not _bash_available, reason="bash not available")
def test_fake_docker_harness_all_cases():
    proc = subprocess.run(
        ["bash", str(HARNESS)], capture_output=True, text=True, timeout=600)
    tail = proc.stdout[-2000:]
    assert proc.returncode == 0, f"harness reported failures:\n{tail}"
    assert "HARNESS RESULT: PASS (20/20" in proc.stdout, (
        f"unexpected harness result line:\n{tail}"
    )
    # R-F3 evidence in the output itself: every planted failure tripped its gate
    assert proc.stdout.count("PASS  ") == 20
    assert "FAIL  " not in proc.stdout


@pytest.mark.skipif(not _bash_available, reason="bash not available")
def test_harness_proves_r_f3_negative_paths():
    """The harness output must show the three contract-mandated negative
    paths specifically: tampered signature refused, unset recipient failed
    closed, and a clean green run."""
    proc = subprocess.run(
        ["bash", str(HARNESS)], capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:  # pragma: no cover - covered by the test above
        pytest.skip("harness failed; see test_fake_docker_harness_all_cases")
    for needle in (
        "PASS  clean",
        "PASS  tamper_accept",
        "PASS  recipient_pass",
        "PASS  logs_error",
    ):
        assert needle in proc.stdout, f"missing verdict line: {needle!r}"
