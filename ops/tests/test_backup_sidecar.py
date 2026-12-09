"""
ops/tests/test_backup_sidecar.py — Phase C static gates for the backup sidecar
================================================================================
[V4 Phase B / PLAN_V4 §Step B.5] relocated tests/test_backup_sidecar.py →
ops/tests/ (git mv; mechanical path updates only — R-B4/R15).

Per PROMPT_PHASE_C STEP C.5 (new file; nothing existing is weakened):

  * Compose static gates: the `backup` service exists, NO docker socket,
    read-only ./ops/backup mount, resource limits (one deploy block, pids inside), healthy
    depends_on, bot mounts backups read-only (R12).
  * Crontab content gates: the five schedule lines (+ the per-minute trigger
    poll) and every /ops path the crontab references exists in the repo.
  * ops/backup/Dockerfile gates: alpine:3.20, non-root USER, tini +
    supercronic entrypoint, required packages, no docker client/socket.
  * State-registry schema gate: runs backup.sh v5 end-to-end with fake
    binaries (direct mode — no docker needed) and validates
    /backups/backup_state.json: required keys, history cap at 10, atomic
    write leaves no .tmp residue, 600 perms, and a NO-SECRET scan (the state
    must not echo token/password material — R-C3/R11).
"""
from __future__ import annotations

import json
import os
import subprocess
import textwrap
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
BACKUP_SCRIPT = REPO_ROOT / "ops" / "backup" / "backup.sh"

_bash_available = subprocess.run(
    ["which", "bash"], capture_output=True
).returncode == 0


def _read(relpath: str) -> str:
    path = REPO_ROOT / relpath
    assert path.exists(), f"missing file: {relpath}"
    return path.read_text(encoding="utf-8")


# ══════════════════════════════════════════════════════════════════════════════
# Compose static gates
# ══════════════════════════════════════════════════════════════════════════════

class TestComposeStaticGates:
    def test_backup_service_present(self):
        content = _read("docker-compose.yml")
        assert "backup:" in content, "Phase C: `backup` service missing from compose"

    def test_no_docker_socket_anywhere(self):
        content = _read("docker-compose.yml")
        assert "/var/run/docker.sock" not in content, (
            "R12 violation: docker socket mounted in docker-compose.yml"
        )

    def test_scripts_mounted_read_only(self):
        content = _read("docker-compose.yml")
        # [phase-0.T0.4] the two nested mounts (./ops/backup:/ops:ro +
        # ./ops/cloud:/ops/cloud:ro) collapsed into a single ./ops:/ops:ro.
        assert "./ops:/ops:ro" in content, (
            "R-C4: the sidecar must mount ./ops READ-ONLY (unified tree mount)"
        )
        # the nested mounts must NOT remain — they would shadow the unified one.
        assert "./ops/backup:/ops:ro" not in content, (
            "phase-0.T0.4: nested ./ops/backup:/ops:ro mount must be removed "
            "(replaced by ./ops:/ops:ro)"
        )
        assert "./ops/cloud:/ops/cloud:ro" not in content, (
            "phase-0.T0.4: nested ./ops/cloud:/ops/cloud:ro mount must be removed "
            "(replaced by ./ops:/ops:ro)"
        )

    def test_crontab_mounted_read_only(self):
        content = _read("docker-compose.yml")
        assert "./ops/backup/cron/backup.crontab:/etc/cron.d/backup:ro" in content

    def test_backups_volumes_declared(self):
        content = _read("docker-compose.yml")
        assert "backups:" in content.split("volumes:")[-1], "volumes: backups missing"
        assert "backup_cmds:" in content.split("volumes:")[-1], "volumes: backup_cmds missing"

    def test_bot_mounts_backups_read_only(self):
        """R12: the bot OBSERVES backups; its only write is the trigger file."""
        content = _read("docker-compose.yml")
        bot_section = content.split("\n  bot:")[1].split("\n  db2:")[0]
        assert "backups:/backups:ro" in bot_section, (
            "R12 violation: bot's backups mount is not read-only"
        )
        assert "backup_cmds:/backup_cmds" in bot_section, (
            "bot must mount backup_cmds (rw) for the admin trigger file"
        )

    def test_backup_resource_limits_and_pids(self):
        content = _read("docker-compose.yml")
        # service body runs from the service key to the ROOT-level networks: key
        backup_section = content.split("\n  backup:")[1].split("\nnetworks:")[0]
        assert "memory: 512M" in backup_section
        assert "cpus: '0.5'" in backup_section
        # [G0fix2] the pids cap lives inside deploy.resources.limits now — the
        # flat pids_limit form is banned (Docker Compose ≥ v5 rejects the mix:
        # "can't set distinct values on 'pids_limit' and 'deploy.resources.limits.pids'")
        assert "pids: 100" in backup_section
        assert "pids_limit" not in backup_section

    def test_backup_depends_on_db2_healthy(self):
        content = _read("docker-compose.yml")
        backup_section = content.split("\n  backup:")[1].split("\nnetworks:")[0]
        assert "db2:" in backup_section
        assert "condition: service_healthy" in backup_section

    def test_backup_json_file_log_rotation(self):
        """Retired host logrotate: docker json-file rotation replaces it."""
        content = _read("docker-compose.yml")
        backup_section = content.split("\n  backup:")[1].split("\nnetworks:")[0]
        assert "json-file" in backup_section
        assert 'max-size: "10m"' in backup_section
        assert 'max-file: "3"' in backup_section

    def test_backup_scoped_environment_pins(self):
        """R12: compose environment pins the container-internal view."""
        content = _read("docker-compose.yml")
        backup_section = content.split("\n  backup:")[1].split("\nnetworks:")[0]
        assert "BACKUP_DIR: /backups" in backup_section
        assert "BACKUP_GPG_HOME: /gnupg" in backup_section
        assert "${POSTGRES_HOST:-db2}" in backup_section


# ══════════════════════════════════════════════════════════════════════════════
# Crontab content gates
# ══════════════════════════════════════════════════════════════════════════════

class TestCrontabGates:
    def test_five_schedule_lines_plus_trigger_poll(self):
        """The contract's five schedule lines (daily/weekly/monthly/drill/redis)
        plus the every-minute trigger poll — all locked individually.
        [phase-0.T0.4] paths updated to the unified /ops tree mount:
        every script lives under /ops/backup/, invoked via /bin/bash."""
        content = _read("ops/backup/cron/backup.crontab")
        for line in (
            "0  2 * * *      /bin/bash /ops/backup/backup.sh --tier daily",
            "0  3 * * 0      /bin/bash /ops/backup/backup.sh --tier weekly",
            "0  4 1 * *      /bin/bash /ops/backup/backup.sh --tier monthly",
            "30 5 * * 0      /bin/bash /ops/backup/restore_drill.sh",
            "15 2 * * *      /bin/bash /ops/backup/redis_backup.sh",
            "*  * * * *      /bin/bash /ops/backup/backup_trigger_poll.sh",
        ):
            assert line in content, f"schedule line missing from crontab: {line!r}"

    def test_every_crontab_path_exists_in_repo(self):
        """supercronic invokes /ops/backup/<x> — the unified ro mount maps
        ./ops → /ops, so every referenced script must exist at
        ops/backup/<x> in the repo."""
        content = _read("ops/backup/cron/backup.crontab")
        import re
        refs = set(re.findall(r"/ops/backup/([a-z_]+\.sh)", content))
        assert refs == {
            "backup.sh", "restore_drill.sh", "redis_backup.sh",
            "backup_trigger_poll.sh",
        }, f"crontab references drifted: {refs}"
        for ref in refs:
            assert (REPO_ROOT / "ops" / "backup" / ref).exists(), (
                f"crontab references ops/backup/{ref} which does not exist"
            )
        # [phase-0.T0.4] no leftover /ops/<x>.sh (old mount layout) references.
        leftover = re.findall(r"/ops/([a-z_]+\.sh)\b", content)
        leftover = [p for p in leftover if p not in {"backup.sh"}]
        # the regex above would also match /ops/backup/... entries; filter those out.
        real_leftover = [p for p in leftover
                         if f"/ops/{p}" in content and f"/ops/backup/{p}" not in content]
        assert real_leftover == [], (
            f"phase-0.T0.4: crontab still references old-style /ops/<x>.sh "
            f"paths (should be /ops/backup/<x>.sh): {real_leftover}"
        )

    def test_no_host_cron_required_statement_in_guide(self):
        guide = _read("DEPLOYMENT_GUIDE.md")
        assert "لا يلزم أي cron على المضيف" in guide


# ══════════════════════════════════════════════════════════════════════════════
# Dockerfile.backup gates
# ══════════════════════════════════════════════════════════════════════════════

class TestDockerfileBackupGates:
    def test_alpine_320_base(self):
        content = _read("ops/backup/Dockerfile")
        assert "FROM alpine:3.20" in content, "sidecar must pin alpine:3.20 (R7)"

    def test_non_root_user(self):
        content = _read("ops/backup/Dockerfile")
        assert "USER backup" in content, "sidecar must not run as root"
        assert "adduser -S -u 10001 -G backup backup" in content

    def test_tini_entrypoint(self):
        content = _read("ops/backup/Dockerfile")
        assert '"/usr/bin/tini", "--"' in content, "tini must supervise PID 1"

    def test_supercronic_entrypoint(self):
        content = _read("ops/backup/Dockerfile")
        assert '"/usr/local/bin/supercronic", "-passthrough-logs", "/etc/cron.d/backup"' in content

    def test_required_packages(self):
        content = _read("ops/backup/Dockerfile")
        for pkg in ("postgresql15-client", "gnupg", "curl", "bash",
                    "supercronic", "tini", "redis"):
            assert pkg in content, f"ops/backup/Dockerfile missing package: {pkg}"

    def test_no_docker_client_or_socket(self):
        content = _read("ops/backup/Dockerfile")
        assert "docker" not in content.replace("Dockerfile.backup", "").replace(
            "docker-compose", ""), (
            "R12 violation: docker CLI (or socket) baked into the sidecar image"
        )

    def test_no_application_code_baked_in(self):
        """All logic arrives via the read-only ./ops/backup mount."""
        content = _read("ops/backup/Dockerfile")
        assert "COPY" not in content, "sidecar must not COPY application code"
        assert "ADD " not in content

    def test_gnupg_dir_created_and_chowned(self):
        content = _read("ops/backup/Dockerfile")
        # [phase-0.T0.4] /ops/cloud and /ops/backup dirs are pre-created so the
        # unified ro mount has stable targets; /etc/cron.d for the crontab mount.
        assert "mkdir -p /backups /backup_cmds /gnupg /ops/cloud /ops/backup /etc/cron.d" in content
        # [phase-0.T0.6] /backup_cmds is owned by backup:backupcmd with mode 2770
        # (setgid — new files inherit the shared group, ending the ownership war
        # between bot and backup sidecar over the trigger-file volume).
        assert "chown backup:backupcmd /backup_cmds" in content
        assert "chmod 2770 /backup_cmds" in content
        # /backups still owned by backup:backup (the sidecar's own user).
        assert "chown -R backup:backup /backups" in content

    def test_T06_shared_backupcmd_group_present(self):
        """[phase-0.T0.6] the backupcmd group with fixed GID 2999 is created
        in the backup image and the backup user is added to it."""
        content = _read("ops/backup/Dockerfile")
        assert "addgroup -g 2999 -S backupcmd" in content, (
            "T0.6: backupcmd group with GID 2999 not created in ops/backup/Dockerfile"
        )
        assert "addgroup backup backupcmd" in content, (
            "T0.6: backup user not added to backupcmd group"
        )

    def test_T06_backupcmd_group_in_bot_image(self):
        """[phase-0.T0.6] the backupcmd group is also created in the bot image
        (Dockerfile) and botuser is added to it — so the bot can write trigger
        files that the backup sidecar (group 2999) can read+delete."""
        content = _read("Dockerfile")
        assert "groupadd --system --gid 2999 backupcmd" in content, (
            "T0.6: backupcmd group with GID 2999 not created in the bot Dockerfile"
        )
        assert "usermod -aG backupcmd botuser" in content, (
            "T0.6: botuser not added to backupcmd group in the bot Dockerfile"
        )

    def test_T06_group_add_in_compose(self):
        """[phase-0.T0.6] docker-compose.yml declares group_add: 2999 for both
        the bot and backup services (defensive — the image-level group is the
        primary mechanism, but group_add survives base-image swaps)."""
        content = _read("docker-compose.yml")
        bot_section = content.split("\n  bot:")[1].split("\n  db2:")[0]
        assert '"2999"' in bot_section, (
            "T0.6: bot service missing group_add: ['2999']"
        )
        backup_section = content.split("\n  backup:")[1].split("\nnetworks:")[0]
        assert '"2999"' in backup_section, (
            "T0.6: backup service missing group_add: ['2999']"
        )


# ══════════════════════════════════════════════════════════════════════════════
# State-registry schema gate (runs backup.sh v5 with fake bins — no docker)
# ══════════════════════════════════════════════════════════════════════════════

SECRET_PASSWORD = "Sup3rS3cretPW-do-not-leak"
SECRET_TOKEN = "9988776655:AAFakeTokenValueMustNeverAppear"
SECRET_REDIS_PW = "RedisS3cret-never-in-state"


class TestStateRegistrySchemaGate:
    """R-C3: the registry is sacred (atomic, secret-free) — proven by RUNNING
    the script (direct mode + fake bins, docker-free) and inspecting the file."""

    @staticmethod
    def _make_env(tmpdir: Path) -> Path:
        # [V4 Phase B] sandbox mirrors the ops/ layout: script at
        # repo/ops/backup/backup.sh so the OPS_ENV seam's default
        # (two levels up) resolves to repo/.env — exactly as in the repo.
        (tmpdir / "repo" / "ops" / "backup").mkdir(parents=True)
        (tmpdir / "fake_bin").mkdir()
        (tmpdir / "backups").mkdir()
        (tmpdir / "repo" / "ops" / "backup" / "backup.sh").write_text(
            BACKUP_SCRIPT.read_text(encoding="utf-8"))
        (tmpdir / "repo" / ".env").write_text(textwrap.dedent(f"""
            POSTGRES_DB=statedb
            POSTGRES_HOST=localhost
            POSTGRES_PORT=5432
            POSTGRES_USER=postgres
            POSTGRES_PASSWORD={SECRET_PASSWORD}
            REDIS_PASSWORD={SECRET_REDIS_PW}
            BOT_TOKEN={SECRET_TOKEN}
            ADMIN_REPORT_CHANNEL_ID=-100555
            BACKUP_GPG_RECIPIENT=ops@example.test
            BACKUP_SIGNING_KEYID=FAKESIGNKEY123
        """).strip() + "\n")
        fake_pg_dump = tmpdir / "fake_bin" / "pg_dump"
        fake_pg_dump.write_text("#!/bin/bash\necho 'fake dump data'\n")
        fake_pg_dump.chmod(0o755)
        fake_gpg = tmpdir / "fake_bin" / "gpg"
        fake_gpg.write_text(
            "#!/bin/bash\n"
            "out=\"\"; prev=\"\"\n"
            "for a in \"$@\"; do\n"
            "  if [[ \"$prev\" == \"--output\" ]]; then out=\"$a\"; fi\n"
            "  prev=\"$a\"\n"
            "done\n"
            "[[ -n \"$out\" ]] && echo 'FAKEGPGDATA' > \"$out\"\n"
            "exit 0\n")
        fake_gpg.chmod(0o755)
        fake_curl = tmpdir / "fake_bin" / "curl"
        fake_curl.write_text("#!/bin/bash\necho '200'\nexit 0\n")
        fake_curl.chmod(0o755)
        return tmpdir

    @staticmethod
    def _run(tmpdir: Path, *args: str) -> subprocess.CompletedProcess:
        env = os.environ.copy()
        env["PATH"] = str(tmpdir / "fake_bin") + ":" + env.get("PATH", "")
        env["BACKUP_DIR"] = str(tmpdir / "backups")
        env["BACKUP_LOG"] = str(tmpdir / "backup.log")
        return subprocess.run(
            ["bash", str(tmpdir / "repo" / "ops" / "backup" / "backup.sh"), *args],
            env=env, capture_output=True, text=True, timeout=60,
            cwd=str(tmpdir / "repo"),
        )

    @pytest.fixture()
    def envdir(self, tmp_path: Path) -> Path:
        return self._make_env(tmp_path)

    def test_state_schema_required_keys(self, envdir: Path):
        result = self._run(envdir, "--tier", "daily")
        assert result.returncode == 0, result.stderr
        state = json.loads((envdir / "backups" / "backup_state.json").read_text())
        for key in ("last_attempt", "last_success", "last_status", "last_error",
                    "last_artifact", "last_size_bytes", "sha256",
                    "triggered_by", "tier_counts", "history"):
            assert key in state, f"state missing required key: {key}"
        assert state["last_status"] == "ok"
        assert state["last_artifact"].startswith("db_backup_daily_")
        assert state["sha256"] and len(state["sha256"]) == 64
        # [phase-2.T2.1] hourly joined tier_counts (count-based retention tier)
        assert set(state["tier_counts"]) == {"daily", "weekly", "monthly", "hourly"}

    def test_state_no_secret_material(self, envdir: Path):
        """R-C3/R11 no-secret scan: token/password values must never leak into
        the state registry (checked against the exact values set in .env)."""
        self._run(envdir, "--tier", "daily")
        raw = (envdir / "backups" / "backup_state.json").read_text()
        for secret in (SECRET_PASSWORD, SECRET_TOKEN, SECRET_REDIS_PW):
            assert secret not in raw, f"SECRET VALUE leaked into state: {secret}"
        lowered = raw.lower()
        for forbidden_key in ('"password"', '"token"', '"secret"', '"apikey"'):
            assert forbidden_key not in lowered, (
                f"state contains a secret-ish key name: {forbidden_key}"
            )

    def test_state_atomic_write_no_tmp_residue(self, envdir: Path):
        self._run(envdir, "--tier", "daily")
        self._run(envdir, "--tier", "daily")
        leftovers = [p.name for p in (envdir / "backups").iterdir()
                     if ".tmp." in p.name]
        assert not leftovers, f"atomic write left tmp residue: {leftovers}"

    def test_state_file_perms_640(self, envdir: Path):
        """[fix-20261118 cross-visibility] state is 640 group backupcmd(2999) —
        the bot container (botuser in 2999) reads it for watchdog + panel."""
        self._run(envdir, "--tier", "daily")
        perms = oct((envdir / "backups" / "backup_state.json").stat().st_mode & 0o777)
        assert perms == "0o640", f"state perms {perms}, expected 640"

    def test_history_capped_at_10(self, envdir: Path):
        for _ in range(12):
            self._run(envdir, "--tier", "daily")
        state = json.loads((envdir / "backups" / "backup_state.json").read_text())
        assert len(state["history"]) == 10, len(state["history"])
        assert all(set(e) >= {"ts", "tier", "status", "bytes"}
                   for e in state["history"])

    def test_failure_updates_state_with_reason(self, envdir: Path):
        self._run(envdir, "--tier", "daily")  # seed a success
        # break pg_dump
        fail = envdir / "fake_bin" / "pg_dump"
        fail.write_text("#!/bin/bash\nexit 2\n")
        fail.chmod(0o755)
        result = self._run(envdir, "--tier", "daily")
        assert result.returncode != 0
        state = json.loads((envdir / "backups" / "backup_state.json").read_text())
        assert state["last_status"] == "failed"
        assert "pg_dump" in state["last_error"]
        # a dead job must be visible, not silent — and must not erase the
        # last known success
        assert state["last_success"] not in ("", None)
        assert state["history"][0]["status"] == "failed"
