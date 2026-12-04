"""
ops/tests/test_central_sync.py — [PHASE_2 / STORAGE / P2.2]
================================================================================
The hourly CENTRAL-replication layer (ops/cloud/central_sync.sh) tested with
fake bins in tmp — zero network, zero docker, zero real rclone (the pattern
of ops/tests/test_backup_cloud.py). The work-order coverage contract:

  - a healthy path: the NEWEST signed .sql.gz.gpg + .sig land at
    central:<bucket>/<deployment-id>/backups/ (isolation by construction);
  - a failed upload (network): exit 3, central_state.json says failed —
    and the LOCAL backup is NOT failed by it (the deliberate opposite of
    cloud_sync.sh's semantics, recorded in the script header);
  - an unsigned artifact is REFUSED (R11-central: nothing unsigned ever
    leaves the machine, to the central server like to the managed cloud).

Also covered: the disabled skip (exit 0, no cron noise), the fail-closed
broken-config refusal (R-C6), newest-by-timestamp selection, retention
scoping (db_backup_* includes only — never the vault/ prefix), and the
secret-free shape of central_state.json.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
CENTRAL_SYNC_SCRIPT = REPO_ROOT / "ops" / "cloud" / "central_sync.sh"

DEPLOYMENT_ID = "cust-42"
BUCKET = "shopbot-central"

# The rclone stub logs every invocation so tests can assert exact remotes,
# paths and flags. FAKE_RCLONE_FAIL_COPYTO=1 plants a central outage.
_RCLONE_STUB = """#!/bin/bash
# fake rclone (P2.2 test) — logs args, plants failures on demand
echo "rclone $*" >> "$FAKE_RCLONE_LOG"
if [[ "$1" == "copyto" && -n "${FAKE_RCLONE_FAIL_COPYTO:-}" ]]; then
    echo "fake-rclone: planted copyto failure" >&2
    exit 1
fi
exit 0
"""


def _sandbox(tmp_path: Path) -> Path:
    """Sandbox mirroring the ops/ layout (the OPS_ENV seam resolves repo/.env)."""
    repo = tmp_path / "repo"
    (repo / "ops" / "cloud").mkdir(parents=True)
    (repo / "ops" / "cloud" / "central_sync.sh").write_text(
        CENTRAL_SYNC_SCRIPT.read_text(encoding="utf-8"))
    (repo / ".env").write_text("\n".join([
        f"DEPLOYMENT_ID={DEPLOYMENT_ID}",
        "BACKUP_CENTRAL_ENABLED=true",
        f"BACKUP_CENTRAL_BUCKET={BUCKET}",
        "BACKUP_CENTRAL_REMOTE=central",
        "BACKUP_CENTRAL_RETENTION_DAYS=30",
        "RCLONE_CONFIG_CENTRAL_TYPE=s3",
        "RCLONE_CONFIG_CENTRAL_PROVIDER=Minio",
        "RCLONE_CONFIG_CENTRAL_ACCESS_KEY_ID=fake-ak",
        "RCLONE_CONFIG_CENTRAL_SECRET_ACCESS_KEY=fake-sk",
        "RCLONE_CONFIG_CENTRAL_ENDPOINT=https://minio.example.invalid:9000",
        "RCLONE_CONFIG_CENTRAL_REGION=us-east-1",
    ]) + "\n")
    fake_bin = tmp_path / "fake_bin"
    fake_bin.mkdir()
    (fake_bin / "rclone").write_text(_RCLONE_STUB)
    (fake_bin / "rclone").chmod(0o755)
    (tmp_path / "backups").mkdir()
    return tmp_path


def _plant_artifact(tmp_path: Path, tier: str, stamp: str,
                    signed: bool = True) -> Path:
    """Plant a db_backup_<tier>_<stamp>.sql.gz.gpg (+ .sig when signed)."""
    backups = tmp_path / "backups"
    art = backups / f"db_backup_{tier}_{stamp}.sql.gz.gpg"
    art.write_bytes(b"FAKEENCRYPTED-" + stamp.encode())
    if signed:
        (backups / f"{art.name}.sig").write_bytes(b"FAKESIG-" + stamp.encode())
    return art


def _run(tmp_path: Path, extra_env: dict | None = None):
    env = os.environ.copy()
    env["PATH"] = str(tmp_path / "fake_bin") + ":" + env.get("PATH", "")
    env["OPS_ENV"] = str(tmp_path / "repo" / ".env")
    env["BACKUP_DIR"] = str(tmp_path / "backups")
    env["BACKUP_LOG"] = str(tmp_path / "central.log")
    env["FAKE_RCLONE_LOG"] = str(tmp_path / "rclone.log")
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["bash", str(tmp_path / "repo" / "ops" / "cloud" / "central_sync.sh")],
        env=env, capture_output=True, text=True, timeout=60,
        cwd=str(tmp_path / "repo"))


def _state(tmp_path: Path) -> dict:
    return json.loads(
        (tmp_path / "backups" / "central_state.json").read_text(encoding="utf-8"))


def _patch_env_file(tmp_path: Path, **overrides: str) -> None:
    """The OPS_ENV seam is FILE-WINS (the parser exports .env over the process
    env, same as backup.sh) — config variations must be written into the
    sandbox .env itself, never passed via os.environ."""
    envf = tmp_path / "repo" / ".env"
    lines = envf.read_text(encoding="utf-8").splitlines()
    for key, value in overrides.items():
        pattern = f"{key}="
        for i, ln in enumerate(lines):
            if ln.startswith(pattern):
                lines[i] = f"{key}={value}"
                break
        else:
            lines.append(f"{key}={value}")
    envf.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _rclone_log(tmp_path: Path) -> str:
    log = tmp_path / "rclone.log"
    return log.read_text(encoding="utf-8") if log.exists() else ""


class TestCentralHappyPath:
    """A healthy replication: the newest SIGNED pair, uploaded scoped."""

    def test_newest_signed_artifact_uploaded_scoped(self, tmp_path):
        _sandbox(tmp_path)
        _plant_artifact(tmp_path, "daily", "20261110_030000")
        _plant_artifact(tmp_path, "hourly", "20261111_234500")
        _plant_artifact(tmp_path, "hourly", "20261112_000000")
        result = _run(tmp_path)
        assert result.returncode == 0, result.stderr + result.stdout
        log = _rclone_log(tmp_path)
        scoped = f"central:{BUCKET}/{DEPLOYMENT_ID}/backups/"
        # the artifact AND its signature, both under the deployment-scoped path
        assert "copyto" in log and f"{scoped}db_backup_hourly_20261112_000000.sql.gz.gpg" in log, (
            "the newest artifact must be copyto'd to the scoped central path")
        assert f"{scoped}db_backup_hourly_20261112_000000.sql.gz.gpg.sig" in log, (
            "the .sig must ride along (R11-central: signed pairs only)")
        # NOT the older ones — the layer replicates the newest artifact only
        assert "20261111_234500" not in log, "only the NEWEST artifact is replicated"
        assert "20261110_030000" not in log, "older tiers are not re-uploaded"
        state = _state(tmp_path)
        assert state["last_status"] == "ok", state
        assert state["artifact"]["name"].endswith(
            "db_backup_hourly_20261112_000000.sql.gz.gpg"), state
        assert state["artifact"]["size"] > 0, state

    def test_state_secret_free(self, tmp_path):
        """central_state.json carries names/sizes/modtimes ONLY (R11 pattern
        of cloud_state.json) — never keys, endpoints or secrets."""
        _sandbox(tmp_path)
        _plant_artifact(tmp_path, "hourly", "20261112_010000")
        _run(tmp_path)
        raw = (tmp_path / "backups" / "central_state.json").read_text(encoding="utf-8")
        assert "fake-sk" not in raw and "fake-ak" not in raw, (
            "credentials must never land in central_state.json")
        assert "minio.example.invalid" not in raw, (
            "endpoints must never land in central_state.json")
        state = _state(tmp_path)
        assert set(state["artifact"]) == {"name", "size", "modtime"}, (
            f"artifact block must be name/size/modtime only, got: {state['artifact']}")

    def test_state_file_mode_640(self, tmp_path):
        """[fix-20261118 cross-visibility] central_state.json is 640 group
        backupcmd(2999) — the bot's panel reads it; content stays secret-free."""
        _sandbox(tmp_path)
        _plant_artifact(tmp_path, "hourly", "20261112_020000")
        _run(tmp_path)
        mode = oct((tmp_path / "backups" / "central_state.json").stat().st_mode & 0o777)
        assert mode == "0o640", f"central_state.json must be 640, got {mode}"

    def test_retention_scoped_never_vault(self, tmp_path):
        """The retention sweep includes db_backup_* patterns ONLY — the
        vault/ prefix (P2.4 escrow copies) and other deployments' objects
        are never matched (isolation by construction)."""
        _sandbox(tmp_path)
        _plant_artifact(tmp_path, "hourly", "20261112_030000")
        result = _run(tmp_path)
        assert result.returncode == 0, result.stderr
        log = _rclone_log(tmp_path)
        assert "delete" in log, "the retention sweep must run after the upload"
        assert "--include db_backup_*_*.sql.gz.gpg" in log, (
            "retention must be include-scoped to backup artifacts")
        assert "vault" not in log, (
            "the vault/ prefix must NEVER appear in a central_sync invocation")


class TestCentralUploadFailure:
    """The DECISION (work order P2.2): a central failure does NOT fail the
    local backup — the opposite exit-code semantics of cloud_sync.sh, on
    purpose. The failure surfaces in central_state.json + the log + exit 3."""

    def test_upload_failure_exit3_state_failed(self, tmp_path):
        _sandbox(tmp_path)
        art = _plant_artifact(tmp_path, "hourly", "20261112_040000")
        before = art.read_bytes()
        result = _run(tmp_path, extra_env={"FAKE_RCLONE_FAIL_COPYTO": "1"})
        assert result.returncode == 3, (
            f"a failed central upload must exit 3, got {result.returncode}")
        state = _state(tmp_path)
        assert state["last_status"] == "failed", state
        # the LOCAL backup is untouched and NOT failed by this layer
        assert art.read_bytes() == before, "the local artifact must be untouched"
        assert (tmp_path / "backups" / f"{art.name}.sig").exists(), (
            "the local .sig must be untouched")

    def test_semantics_opposite_of_cloud_sync_recorded(self):
        """The opposite-of-cloud_sync decision must stay recorded in BOTH
        script headers (a future session must not 'fix' it silently)."""
        central = CENTRAL_SYNC_SCRIPT.read_text(encoding="utf-8")
        cloud = (REPO_ROOT / "ops" / "cloud" / "cloud_sync.sh").read_text(encoding="utf-8")
        assert "does\n# NOT fail the local backup" in central or \
               "NOT fail the local backup" in central, (
            "central_sync.sh must record the does-not-fail-the-backup decision")
        # cloud_sync.sh keeps the AUTHORITATIVE semantics (its failure fails
        # the backup) — the two layers must never converge silently
        assert "failed" in cloud and "exit 3" in cloud, (
            "cloud_sync.sh keeps its authoritative failure semantics")


class TestCentralUnsignedRefusal:
    """R11-central: an unsigned artifact never leaves the machine."""

    def test_all_unsigned_exit3_nothing_uploaded(self, tmp_path):
        _sandbox(tmp_path)
        _plant_artifact(tmp_path, "hourly", "20261112_050000", signed=False)
        _plant_artifact(tmp_path, "daily", "20261111_030000", signed=False)
        result = _run(tmp_path)
        assert result.returncode == 3, (
            "ALL candidates unsigned = the signing chain broke — loud failure")
        log = _rclone_log(tmp_path)
        assert "copyto" not in log, "nothing may be uploaded (R11-central)"
        state = _state(tmp_path)
        assert state["last_status"] == "failed", state

    def test_newest_unsigned_older_signed_uploaded(self, tmp_path):
        """The newest artifact lacks its .sig → refused with a warning; the
        newest SIGNED artifact is replicated instead (defense in depth —
        central_sync never signs or guesses, it just skips the broken one)."""
        _sandbox(tmp_path)
        _plant_artifact(tmp_path, "hourly", "20261112_060000", signed=False)
        _plant_artifact(tmp_path, "hourly", "20261112_053000")
        result = _run(tmp_path)
        assert result.returncode == 0, result.stdout + result.stderr
        log = _rclone_log(tmp_path)
        assert "db_backup_hourly_20261112_053000.sql.gz.gpg" in log, (
            "the newest SIGNED artifact must be the one replicated")
        assert "db_backup_hourly_20261112_060000.sql.gz.gpg " not in log and \
               "060000.sql.gz.gpg\n" not in log, (
            "the unsigned artifact must not be uploaded")

    def test_unsigned_refusal_logged(self, tmp_path):
        """The refusal is visible in the log (diagnosable, not silent)."""
        _sandbox(tmp_path)
        _plant_artifact(tmp_path, "hourly", "20261112_070000", signed=False)
        _plant_artifact(tmp_path, "hourly", "20261112_063000")
        _run(tmp_path)
        log = (tmp_path / "central.log").read_text(encoding="utf-8")
        assert "refusing unsigned" in log, (
            "the unsigned refusal must be logged loudly")


class TestCentralDisabledAndConfig:
    """The disabled skip + the fail-closed broken config (R-C6)."""

    def test_disabled_skip_exit0(self, tmp_path):
        _sandbox(tmp_path)
        _plant_artifact(tmp_path, "hourly", "20261112_080000")
        _patch_env_file(tmp_path, BACKUP_CENTRAL_ENABLED="false")
        result = _run(tmp_path)
        assert result.returncode == 0, (
            f"disabled must be a logged skip (exit 0), got {result.returncode}")
        assert _rclone_log(tmp_path) == "", "disabled must not touch rclone"
        state = _state(tmp_path)
        assert state["last_status"] == "skipped", state

    def test_no_artifact_exit0(self, tmp_path):
        """A fresh deployment before the first backup — skip, not an error."""
        _sandbox(tmp_path)
        result = _run(tmp_path)
        assert result.returncode == 0, result.stderr
        state = _state(tmp_path)
        assert state["last_status"] == "no-artifact", state

    def test_broken_config_fail_closed(self, tmp_path):
        """Enabled + RCLONE_CONFIG_CENTRAL_* unset → exit 3 (R-C6: an
        explicitly requested target is never silently skipped)."""
        _sandbox(tmp_path)
        _patch_env_file(
            tmp_path,
            RCLONE_CONFIG_CENTRAL_TYPE="",
            RCLONE_CONFIG_CENTRAL_ACCESS_KEY_ID="",
            RCLONE_CONFIG_CENTRAL_SECRET_ACCESS_KEY="",
            RCLONE_CONFIG_CENTRAL_ENDPOINT="")
        result = _run(tmp_path)
        assert result.returncode == 3, (
            f"broken central config must exit 3, got {result.returncode}")
        combined = result.stdout + result.stderr
        assert "RCLONE_CONFIG_CENTRAL_TYPE unset" in combined, (
            f"the diagnosis must name the missing vars, got: {combined}")
        assert _rclone_log(tmp_path) == "", "no upload may happen on broken config"

    def test_missing_deployment_id_fail_closed(self, tmp_path):
        """DEPLOYMENT_ID unset → exit 3 (the scoped path cannot be built —
        refusing beats writing into a shared/unscoped prefix, the P2.3 class
        of collision)."""
        _sandbox(tmp_path)
        _plant_artifact(tmp_path, "hourly", "20261112_090000")
        _patch_env_file(tmp_path, DEPLOYMENT_ID="")
        result = _run(tmp_path)
        assert result.returncode == 3, (
            f"missing DEPLOYMENT_ID must exit 3, got {result.returncode}")
        assert _rclone_log(tmp_path) == "", "nothing may be uploaded unscoped"


class TestCentralCronWiring:
    """The hourly cron line exists (minute 0, offset from the :45 tier)."""

    def test_crontab_has_hourly_central_line(self):
        crontab = (REPO_ROOT / "ops" / "backup" / "cron" / "backup.crontab").read_text(
            encoding="utf-8")
        assert "0  * * * *      /bin/bash /ops/cloud/central_sync.sh" in crontab, (
            "the central sync cron line must be exactly minute 0 of every hour")
        assert "45 * * * *      /bin/bash /ops/backup/backup.sh --tier hourly" in crontab, (
            "the hourly backup tier stays at :45 (the 15-minute offset is the design)")

    def test_crontab_documents_the_layer_separation(self):
        """The crontab must keep documenting that this is NOT the per-minute
        backup_trigger_poll.sh layer (the work order's mandatory clarification)."""
        crontab = (REPO_ROOT / "ops" / "backup" / "cron" / "backup.crontab").read_text(
            encoding="utf-8")
        assert "backup_trigger_poll.sh" in crontab, "the poller line stays"
        assert "NOT the per-minute backup_trigger_poll.sh layer" in crontab or \
               "not the per-minute" in crontab.lower(), (
            "the layer-separation note must stay in the crontab comments")
