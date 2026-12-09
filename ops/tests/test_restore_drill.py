"""
ops/tests/test_restore_drill.py — Phase C restore-drill gates
================================================================================
[V4 Phase B / PLAN_V4 §Step B.5] relocated tests/test_restore_drill.py →
ops/tests/ (git mv; mechanical path updates only — R-B4/R15).

Per PROMPT_PHASE_C STEP C.5 (new, docker-marked):

  * Guard tests — the drill REFUSES DRILL_DB == POSTGRES_DB. These run
    WITHOUT docker via the script's own ``--dry-run`` flag (implemented
    exactly for this, R-C2): the refusal happens before any DB touch.
  * Signature fail-closed path — unsigned / failing-signature artifacts are
    refused BEFORE any decrypt, mirroring restore.sh's policy (R-C2/R11);
    also verified text-structurally (verify precedes decrypt; no
    --allow-unsigned/--allow-plaintext escape hatches in the AUTOMATED drill).
  * Full flow against a throwaway PostgreSQL — docker-marked, auto-skips
    when docker (or the host psql/pg_dump/gpg clients) is unavailable
    (existing skip pattern; Phase F staging is the authoritative hardware
    proof per the contract's docker-unavailable protocol).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DRILL_SCRIPT = REPO_ROOT / "ops" / "backup" / "restore_drill.sh"
BACKUP_SCRIPT = REPO_ROOT / "ops" / "backup" / "backup.sh"

_bash_available = subprocess.run(
    ["which", "bash"], capture_output=True).returncode == 0
_docker_available = subprocess.run(
    ["which", "docker"], capture_output=True).returncode == 0
# The docker-marked functional flow additionally needs real client tools on
# the host (psql/createdb/dropdb/pg_dump + gpg) because the drill and the
# backup that feeds it run in direct mode against the mapped port.
_host_pg_clients = all(shutil.which(t) for t in
                       ("psql", "pg_dump", "createdb", "dropdb"))
_host_gpg = shutil.which("gpg") is not None


def _read(rel: str) -> str:
    path = REPO_ROOT / rel
    assert path.exists(), f"missing file: {rel}"
    return path.read_text(encoding="utf-8")


# ══════════════════════════════════════════════════════════════════════════════
# STATIC GATES (no docker, no subprocess)
# ══════════════════════════════════════════════════════════════════════════════

class TestDrillStaticGates:
    def test_guard_refuses_drill_db_equals_postgres_db(self):
        """R-C2 hard guard structure: the equality check exists and precedes
        the artifact hunt."""
        content = _read("ops/backup/restore_drill.sh")
        assert '"$DRILL_DB" == "$DB_NAME"' in content, (
            "R-C2 regression: DRILL_DB == POSTGRES_DB guard missing"
        )
        guard_pos = content.index('"$DRILL_DB" == "$DB_NAME"')
        # first EXECUTABLE reference to daily artifacts (the ls -1t hunt),
        # not the header comment that documents it
        artifact_pos = content.index('ls -1t "${BACKUP_DIR}"/db_backup_daily_')
        assert guard_pos < artifact_pos, (
            "the live-DB guard must run before the artifact is selected"
        )

    def test_only_newest_daily_artifact_used(self):
        content = _read("ops/backup/restore_drill.sh")
        assert 'ls -1t "${BACKUP_DIR}"/db_backup_daily_*.sql.gz.gpg' in content

    def test_verify_precedes_decrypt(self):
        content = _read("ops/backup/restore_drill.sh")
        verify_pos = content.index("gpg --homedir \"$GPG_HOMEDIR\" --verify")
        decrypt_pos = content.index("gpg --batch --homedir \"$GPG_HOMEDIR\" --decrypt")
        assert verify_pos < decrypt_pos, (
            "R-C2: signature verification must precede decryption"
        )

    def test_restore_paths_use_configured_gpg_homedir(self):
        """Signing, preflight, restore, and rollback must share the backup keyring."""
        restore = _read("ops/backup/restore.sh")
        guarded = _read("ops/backup/restore_guarded.sh")
        poller = _read("ops/backup/backup_trigger_poll.sh")

        assert 'export PGPASSWORD="${POSTGRES_PASSWORD:-}"' in restore
        assert restore.index('export PGPASSWORD="${POSTGRES_PASSWORD:-}"') < restore.index("\ndetect_restore_mode\n")
        assert "docker exec -i ... psql" not in restore
        assert 'export PGPASSWORD="${POSTGRES_PASSWORD:-}"' in guarded
        assert "to_regclass('public.schema_migrations') IS NOT NULL" in guarded
        assert guarded.index("to_regclass('public.schema_migrations') IS NOT NULL") < guarded.index(
            'SELECT version FROM schema_migrations ORDER BY version DESC LIMIT 1'
        )
        assert 'GPG_HOMEDIR="${BACKUP_GPG_HOME:-$HOME/.gnupg}"' in restore
        assert 'GPG_HOMEDIR="${BACKUP_GPG_HOME:-$HOME/.gnupg}"' in guarded
        assert 'GPG_HOMEDIR="${BACKUP_GPG_HOME:-$HOME/.gnupg}"' in poller
        assert 'gpg --homedir "$GPG_HOMEDIR" --verify "$SIGNATURE_FILE" "$BACKUP_FILE"' in restore
        assert 'gpg --batch --homedir "$GPG_HOMEDIR" --decrypt "$BACKUP_FILE"' in restore
        assert guarded.count('gpg --homedir "$GPG_HOMEDIR" --verify') == 2
        assert 'gpg --homedir "$GPG_HOMEDIR" --verify "$sig_path" "$artifact_path"' in poller

    def test_no_escape_hatch_flags_in_automated_drill(self):
        """restore.sh keeps its human --allow-* flags; the AUTOMATED drill
        must not be weakenable, so it parses neither of them."""
        content = _read("ops/backup/restore_drill.sh")
        assert "--allow-unsigned)" not in content, (
            "automated drill must not offer --allow-unsigned"
        )
        assert "--allow-plaintext)" not in content, (
            "automated drill must not offer --allow-plaintext"
        )

    def test_scratch_db_dropped_in_all_paths(self):
        """R-C2: cleanup trap + dropdb --if-exists guard the scratch DB."""
        content = _read("ops/backup/restore_drill.sh")
        assert "trap cleanup_drill_db EXIT" in content
        assert 'dropdb -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" --if-exists "$DRILL_DB"' in content

    def test_drill_db_default_is_shopbot_drill(self):
        content = _read("ops/backup/restore_drill.sh")
        assert 'DRILL_DB="${DRILL_DB:-shopbot_drill}"' in content

    def test_fourteen_live_tables_enumerated(self):
        content = _read("ops/backup/restore_drill.sh")
        for table in ("users", "categories", "products", "coupons", "orders",
                      "financial_logs", "audit_logs", "cart_items", "settings",
                      "pending_deposits", "payment_methods", "inventory_items",
                      "referrals", "referral_commissions"):
            assert table in content, f"drill missing table: {table}"

    def test_core_settings_keys_are_comma_delimited(self):
        content = _read("ops/backup/restore_drill.sh")
        assert 'DRILL_SETTINGS_KEYS="\'dollar_rate\',\'emergency_stop\',\'store_mode\',\'min_deposit\'"' in content
        assert '"SELECT count(*) FROM settings WHERE key IN (${DRILL_SETTINGS_KEYS})"' in content

    def test_row_count_tolerance_formula(self):
        """abs(src-dst) <= max(50, 2% src) — both counts logged."""
        content = _read("ops/backup/restore_drill.sh")
        assert "tol=$(( src * 2 / 100 ))" in content
        assert "if (( tol < 50 )); then tol=50; fi" in content
        assert "diff=$(( src > dst ? src - dst : dst - src ))" in content

    def test_state_file_is_drill_state_json_atomic(self):
        content = _read("ops/backup/restore_drill.sh")
        assert 'STATE_FILE="${BACKUP_DIR}/drill_state.json"' in content
        assert 'mv -f "$STATE_FILE.tmp.$$" "$STATE_FILE"' in content

    def test_dry_run_flag_implemented(self):
        content = _read("ops/backup/restore_drill.sh")
        assert "--dry-run) DRY_RUN=true" in content

    def test_drill_state_schema_keys(self):
        """R-C3 schema: the drill state carries exactly these keys."""
        content = _read("ops/backup/restore_drill.sh").replace('\\"', '"')
        for key in ("last_run", "last_status", "last_error", "artifact",
                    "drill_db", "tables_checked", "tables_ok",
                    "audit_chain_ok", "settings_ok", "duration_seconds"):
            assert f'"{key}"' in content, f"drill state missing key: {key}"

    def test_no_secret_patterns_in_drill_state_writer(self):
        """R11: state files contain no secret material — the writer only
        composes counters/booleans/names/timestamps."""
        content = _read("ops/backup/restore_drill.sh")
        write_block = content[content.index("write_drill_state()"):]
        write_block = write_block[:write_block.index("cleanup_drill_db()")]
        for secretish in ("PGPASSWORD", "BOT_TOKEN", "POSTGRES_PASSWORD",
                          "REDIS_PASSWORD", "ENCRYPTION_KEY"):
            assert secretish not in write_block, (
                f"secret material ({secretish}) referenced inside the state writer"
            )


# ══════════════════════════════════════════════════════════════════════════════
# DRY-RUN GUARD TESTS (subprocess + fake gpg — NO docker needed)
# ══════════════════════════════════════════════════════════════════════════════

@pytest.mark.skipif(not _bash_available, reason="bash غير متوفر")
class TestDrillDryRunGuards:
    """The --dry-run flag evaluates guards only — this is exactly how the
    DRILL_DB refusal is proven docker-free (PROMPT_PHASE_C STEP C.5)."""

    @staticmethod
    def _sandbox(tmp_path: Path, gpg_verify_succeeds: bool = True) -> Path:
        # [V4 Phase B] sandbox mirrors the ops/ layout: scripts at
        # repo/ops/backup/ so the OPS_ENV seam default resolves repo/.env.
        repo = tmp_path / "repo"
        (repo / "ops" / "backup").mkdir(parents=True)
        fake_bin = tmp_path / "fake_bin"
        fake_bin.mkdir()
        backups_dir = tmp_path / "backups"
        backups_dir.mkdir()
        for script in (DRILL_SCRIPT, BACKUP_SCRIPT):
            target = repo / "ops" / "backup" / script.name
            target.write_text(script.read_text(encoding="utf-8"))
        (repo / ".env").write_text("\n".join([
            "POSTGRES_DB=livedb",
            "POSTGRES_HOST=localhost",
            "POSTGRES_PORT=5432",
            "POSTGRES_USER=postgres",
            "POSTGRES_PASSWORD=drillpw",
            "BOT_TOKEN=1:drillfake",
            "ADMIN_REPORT_CHANNEL_ID=-1006",
            "BACKUP_GPG_RECIPIENT=ops@example.test",
            "BACKUP_SIGNING_KEYID=DRILLKEY",
        ]) + "\n")
        (fake_bin / "gpg").write_text(
            "#!/bin/bash\n"
            "if [[ \"$1\" == \"--verify\"* || \"$*\" == *\" --verify \"* ]]; then\n"
            f"  exit {0 if gpg_verify_succeeds else 1}\n"
            "fi\n"
            "out=\"\"; prev=\"\"\n"
            "for a in \"$@\"; do\n"
            "  [[ \"$prev\" == \"--output\" ]] && out=\"$a\"\n"
            "  prev=\"$a\"\n"
            "done\n"
            "[[ -n \"$out\" ]] && echo 'DRILLGPG' > \"$out\"\n"
            "exit 0\n")
        (fake_bin / "gpg").chmod(0o755)
        return tmp_path

    @staticmethod
    def _run(tmp_path: Path, *args: str, extra_env: dict | None = None):
        env = os.environ.copy()
        env["PATH"] = str(tmp_path / "fake_bin") + ":" + env.get("PATH", "")
        env["BACKUP_DIR"] = str(tmp_path / "backups")
        env["BACKUP_LOG"] = str(tmp_path / "drill.log")
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            ["bash", str(tmp_path / "repo" / "ops" / "backup" / "restore_drill.sh"), *args],
            env=env, capture_output=True, text=True, timeout=60,
            cwd=str(tmp_path / "repo"))

    def test_refuses_drill_db_equals_postgres_db(self, tmp_path):
        """R-C2 THE guard: DRILL_DB == POSTGRES_DB → refusal, before anything."""
        self._sandbox(tmp_path)
        result = self._run(tmp_path, "--dry-run",
                           extra_env={"DRILL_DB": "livedb"})
        assert result.returncode != 0, "drill must refuse DRILL_DB == POSTGRES_DB"
        assert "REFUSING: DRILL_DB" in result.stdout + result.stderr
        # nothing was touched: no state, no artifact hunt side effects
        assert not (tmp_path / "backups" / "drill_state.json").exists()

    def test_refusal_happens_even_without_any_artifacts(self, tmp_path):
        """The live-DB guard fires BEFORE the artifact guard — an empty
        backups dir must not mask the more dangerous refusal."""
        self._sandbox(tmp_path)
        result = self._run(tmp_path, "--dry-run",
                           extra_env={"DRILL_DB": "livedb"})
        combined = result.stdout + result.stderr
        assert "no daily backup artifact" not in combined, (
            "artifact guard fired before the live-DB guard"
        )

    def test_no_artifact_refusal(self, tmp_path):
        self._sandbox(tmp_path)
        result = self._run(tmp_path, "--dry-run",
                           extra_env={"DRILL_DB": "otherdb"})
        assert result.returncode != 0
        assert "no daily backup artifact" in result.stdout + result.stderr

    def test_unsigned_artifact_refused_fail_closed(self, tmp_path):
        """Missing .sig → refusal (fail-closed, identical policy to restore.sh)."""
        self._sandbox(tmp_path)
        artifact = tmp_path / "backups" / "db_backup_daily_20260101_000000.sql.gz.gpg"
        artifact.write_bytes(b"fake-encrypted")
        result = self._run(tmp_path, "--dry-run",
                           extra_env={"DRILL_DB": "otherdb"})
        assert result.returncode != 0
        assert "no signature file" in (result.stdout + result.stderr).lower()

    def test_failing_signature_refused_fail_closed(self, tmp_path):
        """gpg --verify fails → refusal BEFORE any decrypt attempt."""
        self._sandbox(tmp_path, gpg_verify_succeeds=False)
        artifact = tmp_path / "backups" / "db_backup_daily_20260101_000000.sql.gz.gpg"
        artifact.write_bytes(b"tampered-encrypted")
        (tmp_path / "backups" /
         "db_backup_daily_20260101_000000.sql.gz.gpg.sig").write_text("sig")
        result = self._run(tmp_path, "--dry-run",
                           extra_env={"DRILL_DB": "otherdb"})
        assert result.returncode != 0
        assert "signature verification FAILED" in result.stdout + result.stderr

    def test_dry_run_green_with_verified_artifact(self, tmp_path):
        self._sandbox(tmp_path)
        artifact = tmp_path / "backups" / "db_backup_daily_20260101_000000.sql.gz.gpg"
        artifact.write_bytes(b"fake-encrypted")
        (tmp_path / "backups" /
         "db_backup_daily_20260101_000000.sql.gz.gpg.sig").write_text("sig")
        result = self._run(tmp_path, "--dry-run",
                           extra_env={"DRILL_DB": "otherdb"})
        assert result.returncode == 0, result.stderr
        combined = result.stdout + result.stderr
        assert "DRY-RUN guards OK" in combined
        assert "signature=verified" in combined
        assert "drill_db=otherdb" in combined and "live_db=livedb" in combined
        # dry-run touches nothing
        assert not (tmp_path / "backups" / "drill_state.json").exists()


# ══════════════════════════════════════════════════════════════════════════════
# FUNCTIONAL FLOW — docker-marked (skips cleanly without docker/clients;
# Phase F staging re-runs it on real hardware per the contract protocol)
# ══════════════════════════════════════════════════════════════════════════════

@pytest.mark.skipif(
    not (_docker_available and _host_pg_clients and _host_gpg),
    reason=(
        "التدفق الوظيفي للتدقيق يحتاج docker + عملاء postgres/gpg على المضيف — "
        "يتخطى تلقائيًا وفق بروتوكول غياب docker (البرهان الفعلي في Phase F)"
    ),
)
class TestDrillFunctionalDocker:
    """Full flow on a throwaway postgres: seed → real backup (PG15 exec mode) →
    real drill → scratch created+dropped → row counts within tolerance →
    drill_state.json ok."""

    def test_full_drill_round_trip(self, tmp_path):
        import socket
        import time as _time
        import uuid

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        container = f"phasec-drill-{uuid.uuid4().hex[:10]}"
        password = "phasec_drill_pw"
        subprocess.run(
            ["docker", "run", "-d", "--rm", "--name", container,
             "-e", f"POSTGRES_PASSWORD={password}",
             "-e", "POSTGRES_DB=livedb",
             "-p", f"{port}:5432", "postgres:15.19-alpine"],
            check=True, capture_output=True)
        try:
            for _ in range(60):
                if subprocess.run(
                        ["docker", "exec", container, "pg_isready",
                         "-U", "postgres", "-d", "livedb"],
                        capture_output=True).returncode == 0:
                    break
                _time.sleep(1)
            else:
                pytest.fail("postgres container never became ready")

            # ORM tables via the untouched boot path (Phase-B pattern)
            env = os.environ.copy()
            env.update({
                "DATABASE_URL":
                    f"postgresql+asyncpg://postgres:{password}@127.0.0.1:{port}/livedb",
                "BOT_TOKEN": "1:phasec", "ADMIN_IDS": "1",
                "ENCRYPTION_KEYS": "A" * 43 + "=",
            })
            subprocess.run(
                [sys_python(), "-c",
                 "import asyncio; from database.manager import db_manager; "
                 "asyncio.run(db_manager.init_db())"],
                check=True, capture_output=True, env=env, cwd=str(REPO_ROOT))

            # migrations (audit triggers) + core settings rows
            psql_base = ["psql", "-h", "127.0.0.1", "-p", str(port),
                         "-U", "postgres", "-d", "livedb", "-v",
                         "ON_ERROR_STOP=1"]
            pg_env = os.environ.copy()
            pg_env["PGPASSWORD"] = password
            for migration in ("0001_auditing.sql", "0002_financial_guards.sql",
                              "0003_types_and_indexes.sql"):
                subprocess.run(
                    psql_base + ["-f", str(REPO_ROOT / "ops" / "db" / "migrations" / migration)],
                    check=True, capture_output=True, env=pg_env)
            subprocess.run(
                psql_base + ["-c",
                             "INSERT INTO settings (key, value) VALUES "
                             "('dollar_rate','12500'), ('emergency_stop','false'), "
                             "('store_mode','MANUAL'), ('min_deposit','100') "
                             "ON CONFLICT (key) DO NOTHING;"],
                check=True, capture_output=True, env=pg_env)

            # throwaway GPG homedir with a passphrase-less key
            gnupg_home = tmp_path / "gnupg"
            gnupg_home.mkdir()
            subprocess.run(
                ["gpg", "--homedir", str(gnupg_home), "--batch",
                 "--passphrase", "", "--quick-generate-key",
                 "phasec-drill-key default default never"],
                check=True, capture_output=True, timeout=120)
            keyinfo = subprocess.run(
                ["gpg", "--homedir", str(gnupg_home),
                 "--list-secret-keys", "--with-colons"],
                check=True, capture_output=True, text=True).stdout
            keyid = next(line.split(":")[4] for line in keyinfo.splitlines()
                         if line.startswith("sec"))

            # real backup (direct mode) into the sandbox backups dir
            backups_dir = tmp_path / "backups"
            backups_dir.mkdir()
            backup_env = os.environ.copy()
            backup_env.update({
                "PATH": os.path.dirname(shutil.which("pg_dump")) + ":"
                        + backup_env.get("PATH", ""),
                "PGPASSWORD": password,
                "POSTGRES_PASSWORD": password,
                "POSTGRES_HOST": "127.0.0.1",
                "POSTGRES_PORT": str(port),
                "POSTGRES_CONTAINER": container,
                "POSTGRES_DB": "livedb",
                "POSTGRES_USER": "postgres",
                "BACKUP_DIR": str(backups_dir),
                "BACKUP_GPG_HOME": str(gnupg_home),
                "BACKUP_GPG_RECIPIENT": keyid,
                "BACKUP_SIGNING_KEYID": keyid,
                "BOT_TOKEN": "", "ADMIN_REPORT_CHANNEL_ID": "",
                "BACKUP_LOG": str(tmp_path / "backup.log"),
            })
            result = subprocess.run(
                ["bash", str(REPO_ROOT / "ops" / "backup" / "backup.sh"),
                 "--tier", "daily", "--mode", "exec"],
                env=backup_env, capture_output=True, text=True, timeout=120,
                cwd=str(REPO_ROOT))
            assert result.returncode == 0, result.stderr
            artifacts = list(backups_dir.glob("db_backup_daily_*.sql.gz.gpg"))
            assert len(artifacts) == 1, "real backup artifact missing"
            assert list(backups_dir.glob("db_backup_daily_*.sql.gz.gpg.sig"))
            assert not list(backups_dir.glob("db_backup_*.sql.gz")), (
                "plaintext dump left behind (R11 violation)"
            )

            # the drill itself
            drill_env = dict(backup_env)
            drill_env["DRILL_DB"] = "shopbot_drill"
            drill_result = subprocess.run(
                ["bash", str(REPO_ROOT / "ops" / "backup" / "restore_drill.sh")],
                env=drill_env, capture_output=True, text=True, timeout=300,
                cwd=str(REPO_ROOT))
            assert drill_result.returncode == 0, (
                drill_result.stdout + drill_result.stderr)

            state = json.loads((backups_dir / "drill_state.json").read_text())
            assert state["last_status"] == "ok"
            assert state["tables_checked"] == 14
            assert state["tables_ok"] == 14
            assert state["audit_chain_ok"] is True
            assert state["settings_ok"] is True

            # the scratch DB must be gone (R-C2)
            listing = subprocess.run(
                psql_base + ["-t", "-A", "-c",
                             "SELECT count(*) FROM pg_database "
                             "WHERE datname = 'shopbot_drill';"],
                check=True, capture_output=True, text=True,
                env=pg_env).stdout.strip()
            assert listing == "0", "scratch drill DB was not dropped"
        finally:
            subprocess.run(["docker", "rm", "-f", container],
                           capture_output=True)


def sys_python() -> str:
    return shutil.which("python3") or "python3"
