"""
ops/tests/test_backup_scripts.py — backup.sh functional gates (F-01→F-04 + V5)
================================================================================
[V4 Phase B / PLAN_V4 §Step B.5 — R15-enumerated split]
Moved verbatim from tests/test_backup_and_reports.py (the host file keeps its
daily-report sections). Subject: ops/backup/backup.sh — tiers/modes, the .env
parser, GPG homedir discipline, state-registry writes on success AND failure,
per-tier retention. Mechanical path updates only:

  * BACKUP_SCRIPT resolves to <repo>/ops/backup/backup.sh;
  * the _run_v5 sandbox mirrors the ops/ layout so the OPS_ENV seam's
    default (script at repo/ops/backup/ → repo/.env) behaves exactly as
    in the real tree.

TestFunction's flat sandbox (script copied next to a .env it never read
pre-move) is preserved as-was: identical no-env-file-loaded behavior, zero
semantic delta from the relocation.
"""
from __future__ import annotations

import os
import subprocess
import textwrap
from pathlib import Path

import pytest


# ══════════════════════════════════════════════════════════════════════════════
# FUNCTION TESTS — F-01 → F-04
# اختبارات وظيفية للـ backup.sh بمحاكاة بيئة shell
# تتطلب bash على النظام (Linux/macOS)
# تُخطَأ تلقائياً على Windows
# ══════════════════════════════════════════════════════════════════════════════

BACKUP_SCRIPT = Path(__file__).resolve().parent.parent.parent / "ops" / "backup" / "backup.sh"

_bash_available = subprocess.run(
    ["which", "bash"], capture_output=True
).returncode == 0

# backup.sh uses `docker exec ... pg_dump` (line 111). The fake-bin
# shim in _run_script_with_env only fakes `pg_dump` and `curl`, NOT `docker` —
# so when docker is unavailable on the host, the script fails at the docker
# invocation. Skip these functional tests in environments without docker.
# (Unit + Integration + E2E tests that don't shell out to bash still run.)
_docker_available = subprocess.run(
    ["which", "docker"], capture_output=True
).returncode == 0


@pytest.mark.skipif(
    not BACKUP_SCRIPT.exists(),
    reason="backup.sh غير موجود في المسار المتوقع"
)
@pytest.mark.skipif(
    not _bash_available,
    reason="bash غير متوفر في هذه البيئة"
)
@pytest.mark.skipif(
    not _docker_available,
    reason="backup.sh يستخدم docker exec pg_dump — docker غير متوفر في هذه البيئة"
)
class TestFunction:
    """
    اختبارات وظيفية للـ backup.sh — تحاكي shell حقيقي بدون DB.
    تتحقق من سلوك السكريبت مع .env مختلفة وبيئات مختلفة.
    """

    def _run_script_with_env(
        self, env_content: str, extra_env: dict | None = None
    ) -> subprocess.CompletedProcess:
        """Helper: يُنشئ .env مؤقت ويُشغّل السكريبت في مجلد مؤقت."""
        import tempfile
        with tempfile.TemporaryDirectory() as tmpdir:
            tmpdir = Path(tmpdir)
            # نسخ السكريبت
            script_copy = tmpdir / "backup.sh"
            script_copy.write_text(BACKUP_SCRIPT.read_text())
            script_copy.chmod(0o755)
            # إنشاء .env
            env_file = tmpdir / ".env"
            env_file.write_text(env_content)
            # إنشاء مجلد backup مؤقت
            backup_dir = tmpdir / "backups"
            backup_dir.mkdir()

            env = os.environ.copy()
            env["BACKUP_DIR"] = str(backup_dir)
            env["BACKUP_LOG"] = str(tmpdir / "backup.log")
            # نضمن عدم استدعاء pg_dump الحقيقي
            env["PATH"] = str(tmpdir / "fake_bin") + ":" + env.get("PATH", "")
            if extra_env:
                env.update(extra_env)

            # fake pg_dump يعمل بنجاح (يكتب بيانات وهمية)
            fake_bin = tmpdir / "fake_bin"
            fake_bin.mkdir()
            fake_pg_dump = fake_bin / "pg_dump"
            fake_pg_dump.write_text("#!/bin/bash\necho 'fake dump data'\n")
            fake_pg_dump.chmod(0o755)
            # fake curl يُرجع 200 دائماً
            fake_curl = fake_bin / "curl"
            fake_curl.write_text("#!/bin/bash\necho '200'\nexit 0\n")
            fake_curl.chmod(0o755)

            result = subprocess.run(
                ["bash", str(script_copy)],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
                cwd=str(tmpdir),
            )
            return result

    # F-01
    def test_env_parser_handles_equals_in_value(self):
        """
        [V3 حاسم] parser يجب أن يتعامل مع القيم التي تحتوي = مثل DATABASE_URL.
        الخطأ في V1: IFS='=' يقطع DATABASE_URL عند أول =
        """
        env_content = textwrap.dedent("""
            BOT_TOKEN=123:abc
            DATABASE_URL=postgresql://user:pass@host:5432/db?sslmode=require
            POSTGRES_PASSWORD=p@ssw0rd=complex==value
            POSTGRES_DB=telegram_shop
            POSTGRES_HOST=localhost
            POSTGRES_USER=postgres
            ADMIN_REPORT_CHANNEL_ID=0
        """).strip()
        result = self._run_script_with_env(env_content)
        # يجب ألّا يرمي خطأ في مرحلة parser (ينجح أو يفشل عند pg_dump فقط)
        assert "bad substitution" not in result.stderr.lower(), \
            f"خطأ في parser:\n{result.stderr}"

    # F-02
    def test_backup_success_sets_flag_correctly(self):
        """
        [V3] BACKUP_SUCCESS=true يجب أن يُعيَّن عند نجاح السكريبت
        لمنع الـ trap من إرسال إشعار فشل زائف.
        """
        env_content = textwrap.dedent("""
            POSTGRES_DB=test_db
            POSTGRES_HOST=localhost
            POSTGRES_USER=postgres
            POSTGRES_PASSWORD=test
            BOT_TOKEN=0
            ADMIN_REPORT_CHANNEL_ID=0
        """).strip()
        result = self._run_script_with_env(env_content)
        output = result.stdout + result.stderr
        assert "اكتمل بنجاح" in output or result.returncode == 0, (
            f"السكريبت يجب أن يكتمل بنجاح مع pg_dump مزيّف\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )

    # F-03
    def test_no_token_skips_telegram_send(self):
        """عدم وجود BOT_TOKEN يجب أن يتخطى إرسال تيليغرام بدون خطأ."""
        env_content = textwrap.dedent("""
            POSTGRES_DB=test_db
            POSTGRES_HOST=localhost
            POSTGRES_USER=postgres
            POSTGRES_PASSWORD=test
        """).strip()
        result = self._run_script_with_env(env_content)
        output = result.stdout + result.stderr
        assert "تم تخطي الإرسال" in output or result.returncode == 0

    # F-04
    def test_quoted_values_parsed_correctly(self):
        """
        القيم المحاطة بعلامات اقتباس يجب أن تُزال علامات الاقتباس منها.
        مثال: POSTGRES_PASSWORD="my secret" تُقرأ كـ 'my secret'
        """
        env_content = textwrap.dedent("""
            POSTGRES_DB="telegram_shop"
            POSTGRES_HOST='localhost'
            POSTGRES_USER="postgres"
            POSTGRES_PASSWORD="simple_pass"
            BOT_TOKEN=0
            ADMIN_REPORT_CHANNEL_ID=0
        """).strip()
        result = self._run_script_with_env(env_content)
        assert "bad substitution" not in result.stderr.lower(), \
            f"خطأ في parsing علامات الاقتباس:\n{result.stderr}"


# ══════════════════════════════════════════════════════════════════════════════
# [Phase C / PLAN_V3 §Step C.5] V5 EXTENSIONS — tier naming/retention, dump
# transport modes, GPG homedir, and state-registry writes on success AND
# failure. ADDITIONS ONLY (R-C5b): nothing above this block is modified.
# These run docker-free: backup.sh v5 defaults to --mode direct, so a fake
# pg_dump on PATH is all that is needed (no `docker exec` involved).
# ══════════════════════════════════════════════════════════════════════════════

import json as _json  # noqa: E402


class TestBackupV5TiersAndModes:
    """اختبارات V5 البنيوية + الوظيفية (بلا docker — وضع direct مع bins مزيَّفة)."""

    # ── structural gates (text-level, like the VULN-6.7 house style) ──

    def test_v5_tier_flag_parsed_with_whitelist(self):
        content = BACKUP_SCRIPT.read_text(encoding="utf-8")
        assert "--tier" in content, "V5: --tier flag missing"
        assert "daily|weekly|monthly|manual" in content, (
            "V5: tier whitelist (daily|weekly|monthly|manual) missing"
        )

    def test_v5_mode_direct_and_exec_both_present(self):
        """[Phase C] direct = sidecar network path; exec = host-manual fallback."""
        content = BACKUP_SCRIPT.read_text(encoding="utf-8")
        assert 'pg_dump -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" "$DB_NAME"' in content, (
            "V5: --mode direct pg_dump invocation missing"
        )
        assert 'docker exec "$DB_CONTAINER" pg_dump' in content, (
            "V5: --mode exec (legacy docker exec) path missing"
        )

    def test_encrypted_artifact_permissions_match_staging_contract(self):
        """The bot's backup downloader reads encrypted files as GID 2999;
        the staging gate must enforce the same 640 group-read contract."""
        content = BACKUP_SCRIPT.read_text(encoding="utf-8")
        staging = (BACKUP_SCRIPT.parents[2] / "ops" / "ci" /
                   "staging_run.sh").read_text(encoding="utf-8")
        assert 'chgrp 2999 "$ENCRYPTED_FILE"' in content
        assert 'chmod 640 "$ENCRYPTED_FILE"' in content
        assert 'chgrp 2999 "$SIGNATURE_FILE"' in content
        assert 'chmod 640 "$SIGNATURE_FILE"' in content
        assert r'stat -c %a \"/backups/$ARTIFACT\")\" = 640' in staging
        assert r'stat -c %a \"/backups/$ARTIFACT.sig\")\" = 640' in staging

    def test_v5_homedir_on_every_gpg_invocation(self):
        """R11/C.2: every gpg call in backup.sh must carry --homedir."""
        import re
        content = BACKUP_SCRIPT.read_text(encoding="utf-8")
        # invocations appear as `gpg --batch ...` possibly after `if ! ` — each
        # logical invocation starts on a line containing `gpg --` (continuation
        # lines carry no `gpg` token) and --homedir must sit on that same line.
        gpg_lines = [ln for ln in content.splitlines()
                     if re.search(r'\bgpg\s+--', ln)]
        assert gpg_lines, "no gpg invocations found in backup.sh?"
        for line in gpg_lines:
            assert "--homedir" in line, (
                f"gpg invocation without --homedir: {line.strip()}"
            )

    def test_v5_state_registry_wired_into_failure_trap(self):
        """R-C3: a dead job must be visible — the failure trap writes state."""
        content = BACKUP_SCRIPT.read_text(encoding="utf-8")
        assert 'write_state "failed"' in content, (
            "V5: failure path does not write the state registry"
        )
        trap_pos = content.index("trap send_failure_alert EXIT")
        write_pos = content.index("write_state \"failed\"")
        assert write_pos > trap_pos or 'write_state "failed" "${FAILURE_REASON' in content

    def test_v5_retention_per_tier_env_vars(self):
        content = BACKUP_SCRIPT.read_text(encoding="utf-8")
        assert 'RETENTION_DAILY="${BACKUP_RETENTION_DAILY:-7}"' in content
        assert 'RETENTION_WEEKLY="${BACKUP_RETENTION_WEEKLY:-28}"' in content
        assert 'RETENTION_MONTHLY="${BACKUP_RETENTION_MONTHLY:-180}"' in content
        assert 'find "$BACKUP_DIR" -name "db_backup_${TIER}_*.sql.gz.gpg" -mtime +"$TIER_RETENTION"' in content

    # ── functional gates (subprocess + fake bins; direct mode → no docker) ──

    @staticmethod
    def _run_v5(tmp_path, tier: str, pg_dump_succeeds: bool = True,
                extra_env: dict | None = None):
        """Run backup.sh v5 in an isolated sandbox; returns (result, backups_dir)."""
        # [V4 Phase B] sandbox mirrors the ops/ layout: script at
        # repo/ops/backup/backup.sh so the OPS_ENV seam default (two levels
        # up) resolves repo/.env — exactly as in the repo.
        repo = tmp_path / "repo"
        (repo / "ops" / "backup").mkdir(parents=True, exist_ok=True)
        fake_bin = tmp_path / "fake_bin"
        fake_bin.mkdir(exist_ok=True)
        backups_dir = tmp_path / "backups"
        backups_dir.mkdir(exist_ok=True)
        (repo / "ops" / "backup" / "backup.sh").write_text(
            BACKUP_SCRIPT.read_text(encoding="utf-8"))
        (repo / ".env").write_text("\n".join([
            "POSTGRES_DB=v5db",
            "POSTGRES_HOST=localhost",
            "POSTGRES_PORT=5432",
            "POSTGRES_USER=postgres",
            "POSTGRES_PASSWORD=v5pw",
            "BOT_TOKEN=1:v5fake",
            "ADMIN_REPORT_CHANNEL_ID=-1005",
            "BACKUP_GPG_RECIPIENT=ops@example.test",
            "BACKUP_SIGNING_KEYID=V5FAKEKEY",
        ]) + "\n")
        (fake_bin / "pg_dump").write_text(
            "#!/bin/bash\necho 'v5 fake dump'\n" if pg_dump_succeeds
            else "#!/bin/bash\nexit 2\n")
        (fake_bin / "pg_dump").chmod(0o755)
        (fake_bin / "gpg").write_text(
            "#!/bin/bash\n"
            "out=\"\"; prev=\"\"\n"
            "for a in \"$@\"; do\n"
            "  [[ \"$prev\" == \"--output\" ]] && out=\"$a\"\n"
            "  prev=\"$a\"\n"
            "done\n"
            "[[ -n \"$out\" ]] && echo 'V5GPG' > \"$out\"\n"
            "exit 0\n")
        (fake_bin / "gpg").chmod(0o755)
        (fake_bin / "curl").write_text("#!/bin/bash\necho '200'\nexit 0\n")
        (fake_bin / "curl").chmod(0o755)

        env = os.environ.copy()
        env["PATH"] = str(fake_bin) + ":" + env.get("PATH", "")
        env["BACKUP_DIR"] = str(backups_dir)
        env["BACKUP_LOG"] = str(tmp_path / "backup.log")
        if extra_env:
            env.update(extra_env)
        result = subprocess.run(
            ["bash", str(repo / "ops" / "backup" / "backup.sh"), "--tier", tier],
            env=env, capture_output=True, text=True, timeout=60, cwd=str(repo))
        return result, backups_dir

    def test_v5_tier_naming_produces_tiered_artifact(self, tmp_path):
        result, backups_dir = self._run_v5(tmp_path, "weekly")
        assert result.returncode == 0, result.stderr
        artifacts = list(backups_dir.glob("db_backup_weekly_*.sql.gz.gpg"))
        assert len(artifacts) == 1, "weekly-tier artifact not produced"
        assert list(backups_dir.glob("db_backup_weekly_*.sql.gz.gpg.sig")), (
            "weekly-tier signature not produced"
        )
        # no plaintext residue (R11)
        assert not list(backups_dir.glob("db_backup_*.sql.gz")), (
            "plaintext dump left on disk"
        )

    def test_v5_state_written_on_success(self, tmp_path):
        result, backups_dir = self._run_v5(tmp_path, "daily")
        assert result.returncode == 0, result.stderr
        state = _json.loads((backups_dir / "backup_state.json").read_text())
        assert state["last_status"] == "ok"
        assert state["last_artifact"].startswith("db_backup_daily_")
        assert state["triggered_by"] == "schedule"
        assert len(state["sha256"]) == 64

    def test_v5_state_written_on_failure(self, tmp_path):
        result, backups_dir = self._run_v5(tmp_path, "daily",
                                           pg_dump_succeeds=False)
        assert result.returncode != 0, "failing pg_dump must exit non-zero"
        state = _json.loads((backups_dir / "backup_state.json").read_text())
        assert state["last_status"] == "failed"
        assert "pg_dump" in state["last_error"]
        assert state["history"][0]["status"] == "failed"

    def test_v5_retention_purges_per_tier(self, tmp_path):
        """C-5 gate: daily > 7d purged, weekly > 28d purged, monthly kept."""
        result, backups_dir = self._run_v5(tmp_path, "daily")
        assert result.returncode == 0, result.stderr
        old = "40 days ago"
        for tier in ("daily", "weekly", "monthly"):
            for suffix in (".sql.gz.gpg", ".sql.gz.gpg.sig"):
                f = backups_dir / f"db_backup_{tier}_20200101_000000{suffix}"
                f.write_text("old")
                import subprocess as _sp
                _sp.run(["touch", "-d", old, str(f)], check=True)
        # daily sweep purges only old daily artifacts
        result, _ = self._run_v5(tmp_path, "daily")
        assert not (backups_dir / "db_backup_daily_20200101_000000.sql.gz.gpg").exists(), (
            "old daily artifact not purged (>7d)"
        )
        assert (backups_dir / "db_backup_monthly_20200101_000000.sql.gz.gpg").exists(), (
            "monthly artifact wrongly purged by the daily sweep (40d < 180d)"
        )
        # weekly sweep purges old weekly artifacts
        result, _ = self._run_v5(tmp_path, "weekly")
        assert not (backups_dir / "db_backup_weekly_20200101_000000.sql.gz.gpg").exists(), (
            "old weekly artifact not purged (>28d)"
        )
        assert (backups_dir / "db_backup_monthly_20200101_000000.sql.gz.gpg").exists(), (
            "monthly artifact must survive daily AND weekly sweeps"
        )


# ══════════════════════════════════════════════════════════════════════════════
# [phase-0.T0.3] FAILURE_REASON truthfulness matrix (ADR-0018 semantics)
# ══════════════════════════════════════════════════════════════════════════════

class TestFailureReasonMatrix:
    """
    مصفوفة الحالات الخمس per ADR-0018:
      (telegram ok,    cloud ok)      → ok              (no failure reason)
      (telegram ok,    cloud failed)  → failed          (reason = "cloud upload failed")
      (telegram failed, cloud ok)     → ok-with-warning (reason = "telegram upload failed")
      (telegram failed, cloud skipped)→ failed          (reason = "telegram upload failed")
      (telegram ok,    cloud skipped) → ok              (no failure reason)

    The previous code hardcoded FAILURE_REASON="cloud upload failed (...)" at the
    final failure branch — masking the actual cause. These tests assert the
    honest-matrix behavior: the first real cause recorded at the failure point
    propagates, and the final branch is a default-if-empty, not an overwrite.
    """

    # ── structural gates (text-level) ──

    def test_T03_no_hardcoded_failure_reason_assignment(self):
        """The literal cloud-only failure string must NOT be unconditionally
        assigned to FAILURE_REASON at the final failure branch."""
        content = BACKUP_SCRIPT.read_text(encoding="utf-8")
        # The unconditional assignment that masked real causes is gone:
        # the only remaining occurrences should be inside comments.
        import re
        # Find every assignment line `FAILURE_REASON="...cloud upload failed..."`
        pattern = re.compile(
            r'^\s*FAILURE_REASON="cloud upload failed \(authoritative target per ADR-0018\)"',
            re.MULTILINE,
        )
        matches = pattern.findall(content)
        assert matches == [], (
            "T0.3: the unconditional hardcoded FAILURE_REASON assignment is still "
            f"present ({len(matches)} occurrence(s)). The final branch must be a "
            "default-if-empty, not an overwrite."
        )

    def test_T03_final_branch_is_default_if_empty(self):
        """The final failure branch must guard against overwriting an existing
        reason — only default when no failure point set FAILURE_REASON."""
        content = BACKUP_SCRIPT.read_text(encoding="utf-8")
        # The defensive default appears in the final branch.
        assert '[[ -z "$FAILURE_REASON" ]]' in content, (
            "T0.3: final failure branch must guard against overwriting the real "
            "cause — expected `[[ -z \"$FAILURE_REASON\" ]]` default-if-empty."
        )

    def test_T03_telegram_failure_records_cause(self):
        """Each telegram-upload failure point must record
        FAILURE_REASON='telegram upload failed' (if not already set)."""
        content = BACKUP_SCRIPT.read_text(encoding="utf-8")
        # Two failure points in send_to_telegram (large-file path + main path).
        occurrences = content.count('FAILURE_REASON="telegram upload failed"')
        assert occurrences >= 2, (
            f"T0.3: expected ≥2 telegram-failure recordings, found {occurrences}."
        )

    def test_T03_cloud_failure_points_record_cause(self):
        """Each cloud-upload failure point must record a cloud-specific reason
        (if not already set) — covering missing script and exit 3 / unknown exit."""
        content = BACKUP_SCRIPT.read_text(encoding="utf-8")
        # cloud_sync.sh missing + exit 3 + generic exit
        assert 'cloud upload failed (cloud_sync.sh missing)' in content, (
            "T0.3: missing-cloud_sync.sh failure point must record its own reason."
        )
        assert 'cloud upload failed (cloud_sync exit 3)' in content, (
            "T0.3: cloud_sync exit 3 failure point must record its own reason."
        )
        assert 'cloud upload failed (cloud_sync exit ${cloud_exit})' in content, (
            "T0.3: generic cloud_sync failure point must record its own reason."
        )

    # ── functional gates (matrix states via fake bins + sandbox) ──

    @staticmethod
    def _run_matrix(tmp_path, *, telegram_ok: bool, cloud_enabled: bool,
                    cloud_script_exits: int = 0):
        """
        Drive backup.sh into one of the 5 matrix states and return
        (result, backups_dir, state_json_dict_or_None).
        """
        repo = tmp_path / "repo"
        (repo / "ops" / "backup").mkdir(parents=True, exist_ok=True)
        (repo / "ops" / "cloud").mkdir(parents=True, exist_ok=True)
        (repo / "ops" / "backup" / "cron").mkdir(parents=True, exist_ok=True)
        fake_bin = tmp_path / "fake_bin"
        fake_bin.mkdir(exist_ok=True)
        backups_dir = tmp_path / "backups"
        backups_dir.mkdir(exist_ok=True)
        (repo / "ops" / "backup" / "backup.sh").write_text(
            BACKUP_SCRIPT.read_text(encoding="utf-8"))
        (repo / ".env").write_text("\n".join([
            "POSTGRES_DB=mdb",
            "POSTGRES_HOST=localhost",
            "POSTGRES_PORT=5432",
            "POSTGRES_USER=postgres",
            "POSTGRES_PASSWORD=pw",
            "BOT_TOKEN=1:fake",
            "ADMIN_REPORT_CHANNEL_ID=-1005",
            "BACKUP_GPG_RECIPIENT=ops@example.test",
            "BACKUP_SIGNING_KEYID=FAKEKEY",
        ]) + "\n")
        (fake_bin / "pg_dump").write_text("#!/bin/bash\necho 'fake dump'\n")
        (fake_bin / "pg_dump").chmod(0o755)
        (fake_bin / "gpg").write_text(
            "#!/bin/bash\n"
            "out=\"\"; prev=\"\"\n"
            "for a in \"$@\"; do\n"
            "  [[ \"$prev\" == \"--output\" ]] && out=\"$a\"\n"
            "  prev=\"$a\"\n"
            "done\n"
            "[[ -n \"$out\" ]] && echo 'GPGFAKE' > \"$out\"\n"
            "exit 0\n")
        (fake_bin / "gpg").chmod(0o755)
        # Fake curl: telegram sendMessage/sendDocument → 200 or 500.
        curl_script = (
            "#!/bin/bash\n"
            "case \"$*\" in\n"
            "  *\"bot1:fake/sendMessage\"*)\n"
            f"    echo '{'200' if telegram_ok else '500'}'\n"
            f"    exit {'0' if telegram_ok else '0'}\n"
            "    ;;\n"
            "  *\"bot1:fake/sendDocument\"*)\n"
            f"    echo '{'200' if telegram_ok else '500'}'\n"
            "    exit 0\n"
            "    ;;\n"
            "  *) echo '200'; exit 0 ;;\n"
            "esac\n"
        )
        (fake_bin / "curl").write_text(curl_script)
        (fake_bin / "curl").chmod(0o755)
        # Fake rclone (only needed when cloud is enabled — _validate_cloud_config
        # just checks `command -v rclone`).
        (fake_bin / "rclone").write_text("#!/bin/bash\nexit 0\n")
        (fake_bin / "rclone").chmod(0o755)
        # Fake cloud_sync.sh that exits with the requested code.
        cloud_sync = repo / "ops" / "cloud" / "cloud_sync.sh"
        cloud_sync.write_text(
            f"#!/bin/bash\nexit {cloud_script_exits}\n")
        cloud_sync.chmod(0o755)

        env = os.environ.copy()
        env["PATH"] = str(fake_bin) + ":" + env.get("PATH", "")
        env["BACKUP_DIR"] = str(backups_dir)
        env["BACKUP_LOG"] = str(tmp_path / "backup.log")
        env["BACKUP_CLOUD_ENABLED"] = "true" if cloud_enabled else "false"
        if cloud_enabled:
            env["BACKUP_CLOUD_PATH"] = "offsite:shopbot-backups/test/backups"
            env["BACKUP_CLOUD_REMOTE"] = "OFFSITE"
            env["RCLONE_CONFIG_OFFSITE_TYPE"] = "s3"
            env["RCLONE_CONFIG_OFFSITE_ACCESS_KEY_ID"] = "fake"
            env["RCLONE_CONFIG_OFFSITE_SECRET_ACCESS_KEY"] = "fake"
        result = subprocess.run(
            ["bash", str(repo / "ops" / "backup" / "backup.sh"), "--tier", "daily"],
            env=env, capture_output=True, text=True, timeout=60, cwd=str(repo))
        state_file = backups_dir / "backup_state.json"
        state = _json.loads(state_file.read_text()) if state_file.exists() else None
        return result, backups_dir, state

    def test_T03_matrix_telegram_ok_cloud_ok(self, tmp_path):
        """(telegram ok, cloud ok) → final ok; no failure reason recorded."""
        result, _, state = self._run_matrix(
            tmp_path, telegram_ok=True, cloud_enabled=True, cloud_script_exits=0)
        assert result.returncode == 0, result.stderr
        assert state is not None
        assert state["last_status"] == "ok", state
        # No failure → last_error is empty.
        assert state.get("last_error", "") == "", state

    def test_T03_matrix_telegram_ok_cloud_failed(self, tmp_path):
        """(telegram ok, cloud failed) → final failed; reason = cloud upload failed."""
        result, _, state = self._run_matrix(
            tmp_path, telegram_ok=True, cloud_enabled=True, cloud_script_exits=3)
        # State registry is the source of truth (T0.3 scope = FAILURE_REASON
        # truthfulness, not exit-code semantics which pre-existed this fix).
        assert state is not None, (
            f"backup_state.json not written. stdout={result.stdout}\n"
            f"stderr={result.stderr}"
        )
        assert state["last_status"] == "failed", state
        assert "cloud upload failed" in state.get("last_error", ""), state

    def test_T03_matrix_telegram_failed_cloud_ok(self, tmp_path):
        """(telegram failed, cloud ok) → ok-with-warning; reason records
        telegram upload failed (diagnostic, not a hard failure)."""
        result, _, state = self._run_matrix(
            tmp_path, telegram_ok=False, cloud_enabled=True, cloud_script_exits=0)
        # ok-with-warning → exit 0 (the artifact was uploaded to the cloud,
        # the authoritative target per ADR-0018).
        assert result.returncode == 0, result.stderr
        assert state is not None
        assert state["last_status"] == "ok-with-warning", state
        # Diagnostic reason recorded even though final status is non-failed.
        assert "telegram upload failed" in state.get("last_error", ""), state

    def test_T03_matrix_telegram_failed_cloud_skipped(self, tmp_path):
        """(telegram failed, cloud skipped=disabled) → failed; reason = telegram upload failed."""
        result, _, state = self._run_matrix(
            tmp_path, telegram_ok=False, cloud_enabled=False)
        assert state is not None, (
            f"backup_state.json not written. stdout={result.stdout}\n"
            f"stderr={result.stderr}"
        )
        assert state["last_status"] == "failed", state
        assert "telegram upload failed" in state.get("last_error", ""), state

    def test_T03_matrix_telegram_ok_cloud_skipped(self, tmp_path):
        """(telegram ok, cloud skipped=disabled) → ok; no failure reason."""
        result, _, state = self._run_matrix(
            tmp_path, telegram_ok=True, cloud_enabled=False)
        assert result.returncode == 0, result.stderr
        assert state is not None
        assert state["last_status"] == "ok", state
        assert state.get("last_error", "") == "", state


# ══════════════════════════════════════════════════════════════════════════════
# [phase-0.T0.9] Honest caption: Encrypted + signed | Encrypted (no signature)
# ══════════════════════════════════════════════════════════════════════════════

class TestHonestCaption:
    """
    T0.9: the Telegram caption for the encrypted artifact must reflect the
    actual authenticity proof on disk — "Encrypted + signed" when a .sig file
    exists, "Encrypted (no signature — set BACKUP_SIGNING_KEYID)" otherwise.

    The previous code hardcoded "Encrypted + signed" unconditionally, even
    when BACKUP_SIGNING_KEYID was unset and no signature was produced.
    """

    def test_T09_caption_branches_on_signature_file_presence(self):
        """Structural: the caption uses a conditional sign_status_line that
        branches on $SIGNATURE_FILE existence, not a hardcoded string."""
        content = BACKUP_SCRIPT.read_text(encoding="utf-8")
        # The honest caption block was introduced by phase-0.T0.9.
        assert 'if [[ -f "$SIGNATURE_FILE" ]]; then' in content, (
            "T0.9: caption must branch on $SIGNATURE_FILE presence"
        )
        # Both branches must exist.
        assert "Encrypted + signed" in content, (
            "T0.9: caption missing the 'Encrypted + signed' branch"
        )
        assert "Encrypted (no signature" in content, (
            "T0.9: caption missing the 'no signature' branch"
        )
        # The old unconditional hardcoded line must be gone (the
        # phase-0.T0.9 edit replaced it with the ${sign_status_line} var).
        # The literal appears only inside the if-branch now, not as a
        # standalone heredoc line.
        import re
        # Look for the standalone hardcoded line that the old caption used.
        # The new structure has the string ONLY inside the if-branch.
        standalone = re.findall(
            r'^✅ النسخة مشفَّرة وموقَّعة \| Encrypted \+ signed\s*$',
            content, re.MULTILINE,
        )
        assert standalone == [], (
            "T0.9: caption still has the unconditional hardcoded "
            "'Encrypted + signed' line — must be wrapped in a conditional"
        )

    @staticmethod
    def _run_caption_case(tmp_path, *, signing_keyid_set: bool):
        """Run backup.sh and capture the Telegram caption sent. Returns the
        caption string (or None if no sendDocument call was made)."""
        repo = tmp_path / "repo"
        (repo / "ops" / "backup").mkdir(parents=True, exist_ok=True)
        fake_bin = tmp_path / "fake_bin"
        fake_bin.mkdir(exist_ok=True)
        backups_dir = tmp_path / "backups"
        backups_dir.mkdir(exist_ok=True)
        (repo / "ops" / "backup" / "backup.sh").write_text(
            BACKUP_SCRIPT.read_text(encoding="utf-8"))
        env_lines = [
            "POSTGRES_DB=cdb",
            "POSTGRES_HOST=localhost",
            "POSTGRES_PORT=5432",
            "POSTGRES_USER=postgres",
            "POSTGRES_PASSWORD=pw",
            "BOT_TOKEN=1:fake",
            "ADMIN_REPORT_CHANNEL_ID=-1005",
            "BACKUP_GPG_RECIPIENT=ops@example.test",
        ]
        if signing_keyid_set:
            env_lines.append("BACKUP_SIGNING_KEYID=FAKESIGNKEY")
        (repo / ".env").write_text("\n".join(env_lines) + "\n")
        (fake_bin / "pg_dump").write_text("#!/bin/bash\necho 'fake dump'\n")
        (fake_bin / "pg_dump").chmod(0o755)
        # Fake gpg: when called with --detach-sign, produce the .sig file
        # (so $SIGNATURE_FILE exists and the caption takes the +signed branch).
        (fake_bin / "gpg").write_text(
            "#!/bin/bash\n"
            "out=\"\"; prev=\"\"; mode=\"encrypt\"\n"
            "for a in \"$@\"; do\n"
            "  [[ \"$prev\" == \"--output\" ]] && out=\"$a\"\n"
            "  [[ \"$a\" == \"--detach-sign\" ]] && mode=\"sign\"\n"
            "  prev=\"$a\"\n"
            "done\n"
            "if [[ -n \"$out\" ]]; then\n"
            "  if [[ \"$mode\" == \"sign\" ]]; then\n"
            "    echo 'FAKESIG' > \"$out\"\n"
            "  else\n"
            "    echo 'GPGFAKE' > \"$out\"\n"
            "  fi\n"
            "fi\n"
            "exit 0\n")
        (fake_bin / "gpg").chmod(0o755)
        # Fake curl: capture the caption from -F "caption=..." so the test
        # can assert on it. The curl invocation uses `-F "caption=<value>"`,
        # so we look for an argv that starts with "caption=". Capture the
        # FIRST occurrence only — backup.sh makes two sendDocument calls when
        # a signature exists (artifact + signature), and the main caption is
        # the first one.
        capture_file = tmp_path / "captured_caption.txt"
        (fake_bin / "curl").write_text(
            "#!/bin/bash\n"
            f"captured='{capture_file}'\n"
            "for a in \"$@\"; do\n"
            "  case \"$a\" in\n"
            "    caption=*)\n"
            "      if [[ ! -f \"$captured\" ]]; then\n"
            "        printf '%s' \"${a#caption=}\" > \"$captured\"\n"
            "      fi\n"
            "      ;;\n"
            "  esac\n"
            "done\n"
            "echo '200'\nexit 0\n")
        (fake_bin / "curl").chmod(0o755)
        env = os.environ.copy()
        env["PATH"] = str(fake_bin) + ":" + env.get("PATH", "")
        env["BACKUP_DIR"] = str(backups_dir)
        env["BACKUP_LOG"] = str(tmp_path / "backup.log")
        result = subprocess.run(
            ["bash", str(repo / "ops" / "backup" / "backup.sh"), "--tier", "daily"],
            env=env, capture_output=True, text=True, timeout=60, cwd=str(repo))
        caption = capture_file.read_text() if capture_file.exists() else None
        return result, caption

    def test_T09_caption_says_signed_when_signature_present(self, tmp_path):
        """When BACKUP_SIGNING_KEYID is set AND signing succeeds (the .sig
        file is produced), the caption must say 'Encrypted + signed'."""
        result, caption = self._run_caption_case(tmp_path, signing_keyid_set=True)
        assert result.returncode == 0, result.stderr
        assert caption is not None, "curl was never called — caption not captured"
        assert "Encrypted + signed" in caption, (
            f"T0.9: caption should say 'Encrypted + signed' when signature "
            f"exists. Got: {caption!r}"
        )
        assert "no signature" not in caption.lower(), (
            f"T0.9: caption incorrectly says 'no signature' when signature "
            f"exists. Got: {caption!r}"
        )

    def test_T09_caption_says_encrypted_only_when_no_signature(self, tmp_path):
        """When BACKUP_SIGNING_KEYID is unset (no signing attempted, no .sig
        file produced), the caption must say 'Encrypted (no signature'."""
        result, caption = self._run_caption_case(tmp_path, signing_keyid_set=False)
        assert result.returncode == 0, result.stderr
        assert caption is not None, "curl was never called — caption not captured"
        assert "Encrypted (no signature" in caption, (
            f"T0.9: caption should say 'Encrypted (no signature' when no "
            f"signature exists. Got: {caption!r}"
        )
        assert "+ signed" not in caption.lower(), (
            f"T0.9: caption incorrectly claims '+ signed' when no signature "
            f"exists. Got: {caption!r}"
        )


# ══════════════════════════════════════════════════════════════════════════════
# [phase-2.T2.1] الطبقة الساعية — hourly tier (RPO 1h, cloud-only)
# العزل الإشاري مقصود: لا شيء إلى تيليجرام إطلاقًا (ولا حتى تنبيه الفشل)؛
# السحابة هي الفيصل في مصفوفة الحالة؛ الاحتفاظ عددي (أحدث N) لا أيام mtime.
# ══════════════════════════════════════════════════════════════════════════════

import re as _re  # noqa: E402

_REPO_ROOT = BACKUP_SCRIPT.parent.parent.parent


class TestHourlyTier:
    """[phase-2.T2.1] hourly tier: Telegram isolation + cloud-decider matrix
    + count-based retention (follows the _run_matrix sandbox house style)."""

    # ── structural gates (text-level, like the VULN-6.7 house style) ──

    def test_hourly_structural_gates(self):
        content = BACKUP_SCRIPT.read_text(encoding="utf-8")
        # tier whitelist includes hourly
        assert "daily|weekly|monthly|manual|hourly" in content, (
            "T2.1: hourly missing from the --tier whitelist"
        )
        # count-based retention var
        assert 'RETENTION_HOURLY="${BACKUP_RETENTION_HOURLY:-24}"' in content, (
            "T2.1: BACKUP_RETENTION_HOURLY default missing"
        )
        # Telegram isolation by design (send + failure alert)
        assert "Telegram isolated by design" in content, (
            "T2.1: the hourly send isolation log line missing"
        )
        # the honest cloud-disabled warning (exact wording locked)
        assert "cloud disabled — hourly tier has no target" in content, (
            "T2.1: the cloud-disabled warning missing"
        )
        # the legacy sweep must NOT swallow hourly artifacts
        legacy = content[content.index("DELETED_LEGACY=$(find"):content.index("DELETED_LEGACY_SIG")]
        assert '! -name "db_backup_hourly_*"' in legacy, (
            "T2.1: legacy sweep would eat hourly artifacts"
        )
        # crontab: minute 45 (NOT 15 — collides with the redis dump at 02:15)
        crontab = (_REPO_ROOT / "ops" / "backup" / "cron" / "backup.crontab").read_text(encoding="utf-8")
        assert "45 * * * *      /bin/bash /ops/backup/backup.sh --tier hourly" in crontab, (
            "T2.1: the hourly cron line (minute 45) missing"
        )
        assert not _re.search(r"^15\s+\* \* \* \s+.*--tier hourly", crontab, _re.M), (
            "T2.1: hourly must NOT be scheduled at minute 15 (redis collision)"
        )
        # .env.example documents the new retention knob
        env_example = (_REPO_ROOT / ".env.example").read_text(encoding="utf-8")
        assert "BACKUP_RETENTION_HOURLY=24" in env_example, (
            "T2.1: BACKUP_RETENTION_HOURLY=24 missing from .env.example"
        )

    # ── functional gates (sandbox + fake bins; every curl call is logged) ──

    @staticmethod
    def _run_hourly(tmp_path, *, cloud_enabled: bool = True,
                    cloud_script_exits: int = 0, pg_dump_succeeds: bool = True,
                    real_cloud_sync: bool = False):
        """Run backup.sh --tier hourly; returns (result, backups_dir, state, curl_log).
        [phase-2.T2.1-bugfix] real_cloud_sync=True stages the REAL
        cloud_sync.sh (fake rclone logging every call) instead of the
        exit-N stub — the stub is exactly what hid the tier-rejection seam
        from the unified session's battery."""
        repo = tmp_path / "repo"
        (repo / "ops" / "backup").mkdir(parents=True, exist_ok=True)
        (repo / "ops" / "cloud").mkdir(parents=True, exist_ok=True)
        fake_bin = tmp_path / "fake_bin"
        fake_bin.mkdir(exist_ok=True)
        backups_dir = tmp_path / "backups"
        backups_dir.mkdir(exist_ok=True)
        (repo / "ops" / "backup" / "backup.sh").write_text(
            BACKUP_SCRIPT.read_text(encoding="utf-8"))
        (repo / ".env").write_text("\n".join([
            "POSTGRES_DB=hdb",
            "POSTGRES_HOST=localhost",
            "POSTGRES_PORT=5432",
            "POSTGRES_USER=postgres",
            "POSTGRES_PASSWORD=pw",
            "BOT_TOKEN=1:fakehourly",
            "ADMIN_REPORT_CHANNEL_ID=-1007",
            "BACKUP_GPG_RECIPIENT=ops@example.test",
            "BACKUP_SIGNING_KEYID=FAKEKEY",
        ]) + "\n")
        (fake_bin / "pg_dump").write_text(
            "#!/bin/bash\necho 'fake dump'\n" if pg_dump_succeeds
            else "#!/bin/bash\nexit 2\n")
        (fake_bin / "pg_dump").chmod(0o755)
        (fake_bin / "gpg").write_text(
            "#!/bin/bash\n"
            "out=\"\"; prev=\"\"\n"
            "for a in \"$@\"; do\n"
            "  [[ \"$prev\" == \"--output\" ]] && out=\"$a\"\n"
            "  prev=\"$a\"\n"
            "done\n"
            "[[ -n \"$out\" ]] && echo 'GPGFAKE' > \"$out\"\n"
            "exit 0\n")
        (fake_bin / "gpg").chmod(0o755)
        # fake curl logs EVERY invocation (the hourly tier must produce ZERO
        # telegram calls — success AND failure paths), then answers 200.
        (fake_bin / "curl").write_text(
            "#!/bin/bash\necho \"$*\" >> \"${CURL_LOG:?}\"\necho '200'\nexit 0\n")
        (fake_bin / "curl").chmod(0o755)
        (fake_bin / "rclone").write_text(
            "#!/bin/bash\n"
            "if [[ -n \"${RCLONE_LOG:?}\" ]]; then printf '%s\n' \"$*\" >> \"$RCLONE_LOG\"; fi\n"
            "exit 0\n")
        (fake_bin / "rclone").chmod(0o755)
        cloud_sync = repo / "ops" / "cloud" / "cloud_sync.sh"
        if real_cloud_sync:
            cloud_sync.write_text(
                (_REPO_ROOT / "ops" / "cloud" / "cloud_sync.sh").read_text(encoding="utf-8"))
        else:
            cloud_sync.write_text(f"#!/bin/bash\nexit {cloud_script_exits}\n")
        cloud_sync.chmod(0o755)

        env = os.environ.copy()
        env["PATH"] = str(fake_bin) + ":" + env.get("PATH", "")
        env["BACKUP_DIR"] = str(backups_dir)
        env["BACKUP_LOG"] = str(tmp_path / "backup.log")
        env["CURL_LOG"] = str(tmp_path / "curl.log")
        env["RCLONE_LOG"] = str(tmp_path / "rclone.log")
        env["BACKUP_CLOUD_ENABLED"] = "true" if cloud_enabled else "false"
        if cloud_enabled:
            env["BACKUP_CLOUD_PATH"] = "offsite:shopbot-backups/harness/backups"
            env["BACKUP_CLOUD_REMOTE"] = "OFFSITE"
            env["RCLONE_CONFIG_OFFSITE_TYPE"] = "s3"
            env["RCLONE_CONFIG_OFFSITE_ACCESS_KEY_ID"] = "fake"
            env["RCLONE_CONFIG_OFFSITE_SECRET_ACCESS_KEY"] = "fake"
        result = subprocess.run(
            ["bash", str(repo / "ops" / "backup" / "backup.sh"), "--tier", "hourly"],
            env=env, capture_output=True, text=True, timeout=60, cwd=str(repo))
        state_file = backups_dir / "backup_state.json"
        state = _json.loads(state_file.read_text()) if state_file.exists() else None
        curl_log_path = tmp_path / "curl.log"
        curl_calls = curl_log_path.read_text() if curl_log_path.exists() else ""
        return result, backups_dir, state, curl_calls

    def test_hourly_cloud_ok_artifact_signed_no_telegram(self, tmp_path):
        """hourly + cloud ok → ok; signed encrypted artifact; tier_counts.hourly;
        ZERO Telegram calls (isolation by design — not even attempted)."""
        result, backups_dir, state, curl_calls = self._run_hourly(
            tmp_path, cloud_enabled=True)
        assert result.returncode == 0, result.stderr
        artifacts = list(backups_dir.glob("db_backup_hourly_*.sql.gz.gpg"))
        assert len(artifacts) == 1, "hourly-tier artifact not produced"
        assert list(backups_dir.glob("db_backup_hourly_*.sql.gz.gpg.sig")), (
            "hourly-tier signature not produced"
        )
        assert not list(backups_dir.glob("db_backup_*.sql.gz")), (
            "plaintext dump left on disk (R11)"
        )
        assert state["last_status"] == "ok", state
        assert state["targets"]["telegram"] == "skipped", state
        assert state["targets"]["cloud"] == "ok", state
        assert state["tier_counts"]["hourly"] == 1, state
        assert "api.telegram.org" not in curl_calls, (
            "T2.1: the hourly tier MUST NEVER call Telegram (isolation by design)"
        )

    def test_hourly_real_cloud_sync_regression(self, tmp_path):
        """[phase-2.T2.1-bugfix] the REAL cloud_sync.sh must accept the hourly
        tier. Regression lock: the unified session's T2.1 taught backup.sh to
        pass tier=hourly to cloud_sync.sh but never taught cloud_sync.sh the
        tier — in production every hourly backup with cloud enabled ended
        `failed` (cloud_sync exit 3 'invalid tier'), while the battery stayed
        green because these very tests stubbed cloud_sync.sh with `exit 0`.
        This gate runs the REAL script (fake rclone logging invocations)."""
        result, backups_dir, state, curl_calls = self._run_hourly(
            tmp_path, cloud_enabled=True, real_cloud_sync=True)
        assert result.returncode == 0, (
            f"hourly + cloud enabled + REAL cloud_sync must be ok — got exit "
            f"{result.returncode}: {result.stderr[-600:]}"
        )
        assert state is not None, "backup_state.json not written"
        assert state["last_status"] == "ok", state
        assert state["targets"]["cloud"] == "ok", state
        rclone_log = (tmp_path / "rclone.log").read_text()
        # the upload landed under the HOURLY prefix of the scoped cloud path
        assert "offsite:shopbot-backups/harness/backups/hourly/db_backup_hourly_" in rclone_log, (
            "the artifact was not copyto'd to the hourly tier prefix"
        )
        assert ".sql.gz.gpg.sig" in rclone_log, "the .sig was not uploaded alongside"
        # count-based cloud retention ran (lsf listing under the hourly prefix)
        assert "lsf" in rclone_log, "the count-based hourly retention listing missing"
        assert "api.telegram.org" not in curl_calls

    def test_cloud_sync_accepts_hourly_tier_structurally(self):
        """[phase-2.T2.1-bugfix] cloud_sync.sh whitelist carries hourly + the
        count-based retention branch + hourly in the state fallbacks."""
        content = (_REPO_ROOT / "ops" / "cloud" / "cloud_sync.sh").read_text(encoding="utf-8")
        assert "daily|weekly|monthly|manual|hourly" in content, (
            "cloud_sync.sh tier whitelist missing hourly"
        )
        assert 'RETENTION_HOURLY="${BACKUP_RETENTION_HOURLY:-24}"' in content, (
            "cloud_sync.sh must consume BACKUP_RETENTION_HOURLY (count-based)"
        )
        assert '"hourly":[]' in content, (
            "cloud_state.json fallbacks must include the hourly tier"
        )

    def test_hourly_retention_is_count_based(self, tmp_path):
        """hourly retention deletes the OLDEST beyond BACKUP_RETENTION_HOURLY
        (count, not mtime-days): 29 planted + 2 fresh runs → keep newest 24."""
        result, _, _, _ = self._run_hourly(tmp_path, cloud_enabled=True)
        assert result.returncode == 0, result.stderr
        for i in range(29):  # 20260101_000000 … 20260101_280000 (name-sorted = oldest)
            art = tmp_path / "backups" / f"db_backup_hourly_20260101_{i:02d}0000.sql.gz.gpg"
            art.write_text("old")
            (tmp_path / "backups" / f"db_backup_hourly_20260101_{i:02d}0000.sql.gz.gpg.sig").write_text("old")
        result2, _, state2, _ = self._run_hourly(tmp_path, cloud_enabled=True)
        assert result2.returncode == 0, result2.stderr
        remaining = sorted(p.name for p in (tmp_path / "backups").glob("db_backup_hourly_*.sql.gz.gpg"))
        # 29 planted + 1-2 fresh (two runs may share one second-resolution
        # timestamp → one file) = 30-31 → victims = the 6-7 OLDEST planted.
        # Timing-robust assertions: exactly 24 kept, the oldest planted are
        # gone (with their .sig), the newest planted survive.
        assert len(remaining) == 24, f"expected 24 kept, got {len(remaining)}: {remaining}"
        assert "db_backup_hourly_20260101_000000.sql.gz.gpg" not in remaining, (
            "the oldest hourly artifact survived the count-based sweep"
        )
        assert "db_backup_hourly_20260101_010000.sql.gz.gpg" not in remaining, (
            "the 2nd-oldest hourly artifact survived the count-based sweep"
        )
        assert not (tmp_path / "backups" / "db_backup_hourly_20260101_000000.sql.gz.gpg.sig").exists(), (
            "the swept artifact's .sig file survived"
        )
        assert "db_backup_hourly_20260101_280000.sql.gz.gpg" in remaining
        # the swept artifacts' .sig files are gone too
        assert not (tmp_path / "backups" / "db_backup_hourly_20260101_000000.sql.gz.gpg.sig").exists()
        assert state2["tier_counts"]["hourly"] == 24, state2

    def test_hourly_cloud_failure_is_failed_with_cloud_reason(self, tmp_path):
        """hourly + cloud failed → failed (cloud is the decider); the failure
        alert stays OUT of Telegram too (isolation by design)."""
        result, _, state, curl_calls = self._run_hourly(
            tmp_path, cloud_enabled=True, cloud_script_exits=3)
        assert state is not None, (
            f"backup_state.json not written. stdout={result.stdout}\nstderr={result.stderr}"
        )
        assert state["last_status"] == "failed", state
        assert "cloud upload failed" in state.get("last_error", ""), state
        assert "api.telegram.org" not in curl_calls, (
            "T2.1: hourly failure must not page Telegram (isolation by design)"
        )

    def test_hourly_cloud_disabled_warns_without_lying(self, tmp_path):
        """hourly + cloud disabled → the exact warning in the log + state
        ok-with-warning with that reason (no silent failure, no fake ok)."""
        result, _, state, curl_calls = self._run_hourly(
            tmp_path, cloud_enabled=False)
        assert result.returncode == 0, result.stderr
        log_text = (tmp_path / "backup.log").read_text()
        assert "cloud disabled — hourly tier has no target" in log_text, (
            "T2.1: the cloud-disabled warning missing from the log"
        )
        assert state["last_status"] == "ok-with-warning", state
        assert "cloud disabled — hourly tier has no target" in state.get("last_error", ""), state
        assert state["targets"] == {"telegram": "skipped", "cloud": "skipped"}, state
        assert "api.telegram.org" not in curl_calls

    def test_hourly_pg_dump_failure_no_telegram_alert(self, tmp_path):
        """hourly + failing pg_dump → failed in the state registry, and the
        failure-alert trap does NOT page Telegram for this tier."""
        result, _, state, curl_calls = self._run_hourly(
            tmp_path, cloud_enabled=True, pg_dump_succeeds=False)
        assert result.returncode != 0, "failing pg_dump must exit non-zero"
        assert state["last_status"] == "failed", state
        assert "pg_dump" in state.get("last_error", ""), state
        assert "api.telegram.org" not in curl_calls, (
            "T2.1: the hourly failure-alert trap must not send to Telegram"
        )
