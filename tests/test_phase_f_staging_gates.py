"""
tests/test_phase_f_staging_gates.py — Phase F static gates for the staging
verification artifacts
================================================================================
Per PROMPT_PHASE_F STEP F.1 (new file; nothing existing is weakened — R-F5):
locks the Phase F deliverables against regression until the staging run closes
gates F-1…F-4 with real evidence.

  * Compose isolation gates: the `backup` sidecar mirror exists in the
    test-bot override (without it the merged compose would create a container
    NAMED telegram_shop_backup → production collision); the FULL merge
    resolves all 8 container names to test_bot-* (0 telegram_shop_*); the
    sidecar carries the Phase F healthcheck (check 13's "healthy").
  * env.test_bot.example gates: every v3 var the contract enumerates
    (BACKUP_RETENTION_DAILY/WEEKLY/MONTHLY, BACKUP_GPG_HOME, DRILL_DB,
    BACKUP_REDIS_ENABLED, POSTGRES_HOST, PG_MONITOR_USER/PASSWORD,
    BACKUP_GPG_RECIPIENT, BACKUP_SIGNING_KEYID) + isolation invariants
    (DRILL_DB ≠ POSTGRES_DB, staging GPG homedir ≠ prod's, Redis index 1,
    9 [OPERATOR] markers, no inline comments on value lines).
  * verify-script gates: the three new Phase F modes exist in
    verify_bringup.sh and grep exactly the contract's evidence anchors
    ("read crontab", backup/drill state files, /metrics gauge names,
    postgres-exporter target, trigger_done ack, [WATCHDOG] counter in
    verify_soak.sh); both scripts pass `bash -n`.
  * db_setup.sh gate: the COMPOSE override (DEV-F-C) — a bare
    `docker compose` on the staging host would address the production
    telegram_shop_* containers.
  * QA-doc gates: TEST_CHECKLIST carries rows 13–18 + the F-2 gate line with
    rows 1–12 intact; both operator runbooks point at the new services, the
    two provisioning runbooks, and the 18-check list.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

_bash_available = subprocess.run(
    ["which", "bash"], capture_output=True
).returncode == 0


def _read(relpath: str) -> str:
    path = REPO_ROOT / relpath
    assert path.exists(), f"missing file: {relpath}"
    return path.read_text(encoding="utf-8")


def _env_kv(relpath: str) -> dict[str, str]:
    """Parse the example env: bare KEY=VALUE lines only (comments excluded)."""
    kv: dict[str, str] = {}
    for line in _read(relpath).splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        kv[key.strip()] = value.strip()
    return kv


# ══════════════════════════════════════════════════════════════════════════════
# Compose isolation gates (the Phase F mirror + the full 8-container census)
# ══════════════════════════════════════════════════════════════════════════════

class TestComposeIsolationGates:
    def test_backup_mirror_in_override(self):
        """F.1.1: the Phase C sidecar gets its test mirror — without the
        override the merged compose would try to create a container NAMED
        telegram_shop_backup and collide with production (isolation R-F1)."""
        content = _read("docker-compose.test-bot.yml")
        assert "  backup:" in content, "backup mirror service missing from override"
        assert "container_name: test_bot-backup" in content

    def test_postgres_exporter_mirror_in_override(self):
        content = _read("docker-compose.test-bot.yml")
        assert "container_name: test_bot-pg_exporter" in content

    def test_full_merge_isolation_eight_containers(self):
        """Compose-merge semantics (override service keys win over base):
        all EIGHT services must resolve to test_bot-* and NONE may keep a
        telegram_shop_* name — the preflight's row-4 census, proven here
        statically (docker absent in dev sessions)."""
        try:
            import yaml
        except ImportError:  # pragma: no cover
            pytest.skip("pyyaml not installed")
        base = yaml.safe_load(_read("docker-compose.yml"))
        override = yaml.safe_load(_read("docker-compose.test-bot.yml"))
        merged: dict[str, dict] = {}
        for name, svc in base["services"].items():
            merged[name] = {**svc, **override.get("services", {}).get(name, {})}
        assert len(merged) == 8, f"expected 8 services, got {len(merged)}"
        for name, svc in merged.items():
            cname = svc.get("container_name", "")
            assert cname.startswith("test_bot-"), (
                f"service {name} resolves to {cname!r} — production collision"
            )

    def test_backup_sidecar_healthcheck_present(self):
        """Check 13 requires `docker inspect` → healthy; the sidecar gained a
        compose healthcheck (crontab readable + supercronic alive) in Phase F.

        [phase-3.T3.1-B] assertion flipped to the G0fix5 reality: busybox
        `pgrep -x` NEVER matches (exact-match semantics are broken in
        busybox pgrep), so the probe was silent-failing while logs claimed
        success. G0fix5 dropped the `-x` flag; the old assertion here kept
        demanding the abandoned form — the test had been failing since
        G0fix5 landed. The negative guard below locks the busybox lesson
        (AGENT_CONTEXT rule #1) so it cannot regress."""
        content = _read("docker-compose.yml")
        backup_section = content.split("\n  backup:")[1].split("\nnetworks:")[0]
        assert "healthcheck:" in backup_section
        assert "test -r /etc/cron.d/backup" in backup_section
        assert "pgrep supercronic" in backup_section
        # busybox pgrep -x never matches — must NOT come back (G0fix5):
        assert "pgrep -x supercronic" not in backup_section
        # sane cadence: fast enough for the 15-min verification windows
        assert "interval: 30s" in backup_section
        assert "retries: 3" in backup_section


# ══════════════════════════════════════════════════════════════════════════════
# env.test_bot.example gates (F.1.2)
# ══════════════════════════════════════════════════════════════════════════════

class TestEnvTestBotV3Vars:
    def test_all_contract_vars_present(self):
        kv = _env_kv("bringup/env.test_bot.example")
        for var in (
            "BACKUP_RETENTION_DAILY",
            "BACKUP_RETENTION_WEEKLY",
            "BACKUP_RETENTION_MONTHLY",
            "BACKUP_GPG_HOME",
            "DRILL_DB",
            "BACKUP_REDIS_ENABLED",
            "POSTGRES_HOST",
            "PG_MONITOR_USER",
            "PG_MONITOR_PASSWORD",
            "BACKUP_GPG_RECIPIENT",
            "BACKUP_SIGNING_KEYID",
        ):
            assert var in kv, f"{var} missing from env.test_bot.example"

    def test_drill_db_differs_from_postgres_db(self):
        kv = _env_kv("bringup/env.test_bot.example")
        assert kv["DRILL_DB"] != kv["POSTGRES_DB"], (
            "DRILL_DB == POSTGRES_DB — restore_drill.sh would refuse to run"
        )
        assert kv["DRILL_DB"] == "shopbot_drill"

    def test_staging_gpg_homedir_is_not_prods(self):
        kv = _env_kv("bringup/env.test_bot.example")
        assert kv["BACKUP_GPG_HOME"] == "/opt/test_bot/backup-keys", (
            "the staging keyring must live under /opt/test_bot — sharing prod's "
            "/opt/bot/backup-keys violates R-F1"
        )

    def test_redis_index_one(self):
        kv = _env_kv("bringup/env.test_bot.example")
        assert kv["REDIS_DB"] == "1"

    def test_tier_retention_matches_production_defaults(self):
        kv = _env_kv("bringup/env.test_bot.example")
        prod = _env_kv(".env.example")
        for var in ("BACKUP_RETENTION_DAILY", "BACKUP_RETENTION_WEEKLY",
                    "BACKUP_RETENTION_MONTHLY"):
            assert kv[var] == prod[var], f"{var} diverges from production default"

    def test_nine_operator_markers(self):
        content = _read("bringup/env.test_bot.example")
        markers = re.findall(r"\[OPERATOR\] (\d)/9", content)
        assert sorted(set(markers)) == [str(i) for i in range(1, 10)], (
            f"expected [OPERATOR] 1/9..9/9 markers, found {sorted(set(markers))}"
        )

    def test_no_inline_comments_on_value_lines(self):
        """Every value on its own bare line — the bash/python/compose parsers
        must all agree (house rule, documented in the file header)."""
        for line in _read("bringup/env.test_bot.example").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                assert "#" not in line, f"inline comment on value line: {line!r}"


# ══════════════════════════════════════════════════════════════════════════════
# verify-script gates (F.1.4)
# ══════════════════════════════════════════════════════════════════════════════

class TestVerifyBringupPhaseFModes:
    def test_three_new_modes_declared(self):
        content = _read("bringup/verify_bringup.sh")
        for mode in ("--db-subsystem", "--drill", "--backup-panel"):
            assert f'== "{mode}"' in content, f"mode {mode} missing"

    def test_check13_evidence_anchors(self):
        content = _read("bringup/verify_bringup.sh")
        assert "read crontab" in content, "supercronic crontab-load grep missing"
        assert "{{.State.Health.Status}}' \"$BK_C\"" in content or \
               "State.Health.Status}}' \"$BK_C\"" in content

    def test_check14_15_state_anchors(self):
        content = _read("bringup/verify_bringup.sh")
        assert "/backups/backup_state.json" in content
        assert "/backups/drill_state.json" in content
        assert "triggered_by" in content
        assert "pg_database" in content, "scratch-DB absence SQL missing"

    def test_check16_ack_anchor(self):
        content = _read("bringup/verify_bringup.sh")
        assert "/backup_cmds/trigger_done" in content
        assert "db_backup_triggered" in content, "audit-row SQL missing"

    def test_check17_metric_anchors(self):
        content = _read("bringup/verify_bringup.sh")
        for anchor in ("db_pool_size", "backup_last_success_timestamp",
                       "backup_artifact_size_bytes", "postgres-exporter",
                       "api/v1/targets"):
            assert anchor in content, f"check-17 anchor missing: {anchor}"

    def test_no_plaintext_residue_check(self):
        content = _read("bringup/verify_bringup.sh")
        assert "plaintext residue" in content

    @pytest.mark.skipif(not _bash_available, reason="bash not available")
    def test_syntax_valid(self):
        for script in ("bringup/verify_bringup.sh", "bringup/verify_soak.sh"):
            result = subprocess.run(
                ["bash", "-n", str(REPO_ROOT / script)],
                capture_output=True, text=True,
            )
            assert result.returncode == 0, f"{script}: {result.stderr}"


class TestVerifySoakPhaseFExtensions:
    def test_watchdog_counter_present(self):
        """R-F3's soak scanner extension: the [WATCHDOG] line counter
        (expected 0 while healthy)."""
        content = _read("bringup/verify_soak.sh")
        assert "watchdog_counter()" in content
        assert "\\[WATCHDOG\\]" in content or "[WATCHDOG]" in content
        # wired into --logs-scan AND --db-health
        assert content.count("watchdog_counter") >= 3

    def test_db_health_mode_present(self):
        content = _read("bringup/verify_soak.sh")
        assert '== "--db-health"' in content
        # threshold parity with scheduler/watchdog_jobs.py
        assert "25 h" in content and "192 h" in content

    def test_thresholds_match_watchdog_constants(self):
        """The scanner's alert ages must equal the watchdog's constants
        (BACKUP_STALE_THRESHOLD_HOURS=25, DRILL_STALE=192) — parity so the
        soak scanner never contradicts the alerting code."""
        watchdog = _read("scheduler/watchdog_jobs.py")
        assert "BACKUP_STALE_THRESHOLD_HOURS = 25.0" in watchdog
        assert "DRILL_STALE_THRESHOLD_HOURS = 192.0" in watchdog


# ══════════════════════════════════════════════════════════════════════════════
# db_setup.sh staging-safety gate (DEV-F-C)
# ══════════════════════════════════════════════════════════════════════════════

class TestDbSetupStagingSafety:
    def test_compose_override_supported(self):
        """A bare `docker compose` in db_setup.sh addresses the production
        telegram_shop_* containers; staging MUST pass COMPOSE= explicitly.

        [phase-0.T0.5] db_setup.sh now splits COMPOSE into an argv array
        (`read -r -a COMPOSE_BIN <<< "${COMPOSE:-docker compose}"` +
        `"${COMPOSE_BIN[@]}"` expansions) so multi-word COMPOSE overrides
        (staging's `-f ... -p ci_bot` flags) reach docker as separate argv
        elements instead of one space-joined string. The assertions below
        were updated to the array pattern — the test's INTENT is unchanged:
        the COMPOSE env var is still honored, and staging still MUST pass
        COMPOSE= explicitly (a bare invocation still targets the production
        telegram_shop_* containers)."""
        content = _read("ops/db/db_setup.sh")
        assert 'read -r -a COMPOSE_BIN <<< "${COMPOSE:-docker compose}"' in content, (
            "T0.5: db_setup.sh must split COMPOSE into an argv array "
            "(read -r -a) — the flat string breaks multi-word overrides"
        )
        assert '"${COMPOSE_BIN[@]}" up -d db2' in content, (
            "T0.5: db_setup.sh must expand COMPOSE_BIN as an array "
            '("${COMPOSE_BIN[@]}") for `up -d db2`'
        )
        assert '"${COMPOSE_BIN[@]}" run --rm bot' in content, (
            "T0.5: db_setup.sh must expand COMPOSE_BIN as an array "
            '("${COMPOSE_BIN[@]}") for `run --rm bot`'
        )
        # The old flat-string pattern must be GONE (it was the bug).
        assert 'COMPOSE_BIN="${COMPOSE:-docker compose}"' not in content, (
            "T0.5: the flat-string COMPOSE_BIN assignment must be replaced "
            "by the array form"
        )
        assert '"${COMPOSE_BIN}" ' not in content, (
            "T0.5: un-arrayed \"${COMPOSE_BIN}\" expansion must not remain"
        )

    def test_default_path_unchanged_for_production(self):
        """The production fresh-install invocation (no COMPOSE set) keeps the
        bare `docker compose` semantics — R-F5: no behavior change."""
        content = _read("ops/db/db_setup.sh")
        assert "docker compose" in content  # the default value itself


# ══════════════════════════════════════════════════════════════════════════════
# QA-doc gates (F.1.3 + F.1.5)
# ══════════════════════════════════════════════════════════════════════════════

class TestChecklistPhaseFRows:
    def test_rows_13_to_18_present_with_gate(self):
        content = _read("docs/qa/TEST_CHECKLIST.md")
        assert "## Phase F — DB-subsystem gate" in content
        for row in ("| 13 |", "| 14 |", "| 15 |", "| 16 |", "| 17 |", "| 18 |"):
            assert row in content, f"checklist row missing: {row}"
        assert "Gate F-2" in content
        assert "18/18" in content

    def test_legacy_rows_intact(self):
        """R-F2 keeps the legacy table untouched — rows 1–12 with their
        [OPERATOR-PENDING] evidence slots still there."""
        content = _read("docs/qa/TEST_CHECKLIST.md")
        for row in ("| 1 |", "| 6 |", "| 12 |"):
            assert row in content
        assert content.count("[OPERATOR-PENDING") >= 16, (
            "evidence slots lost (legacy 12 + Phase F 6 minimum)"
        )


class TestOperatorRunbooksPhaseF:
    def test_bringup_runbook_covers_new_services_and_runbooks(self):
        content = _read("bringup/OPERATOR_RUNBOOK.md")
        assert "test_bot-backup" in content
        assert "test_bot-pg_exporter" in content
        assert "docs/runbooks/backup-gpg-keys.md" in content
        assert "docs/runbooks/db-monitoring.md" in content
        assert "9 `[OPERATOR]`" in content or "9 [OPERATOR] values" in content
        # DEV-F-B / DEV-F-C corrections documented
        assert "DEV-F-B" in content and "DEV-F-C" in content
        # the three new collector modes
        for mode in ("--db-subsystem", "--drill", "--backup-panel"):
            assert mode in content

    def test_soak_harness_covers_phase_f(self):
        """R15 (PLAN_V4 Phase A): the soak RUNBOOK was retired to the external
        history archive (pointer: docs/history/README.md); the living soak
        artifact is the harness below. Same coverage markers, new target file."""
        content = _read("bringup/verify_soak.sh")
        assert "--db-health" in content
        assert "[WATCHDOG]" in content
        assert "F-3" in content
        assert "check 18" in content
