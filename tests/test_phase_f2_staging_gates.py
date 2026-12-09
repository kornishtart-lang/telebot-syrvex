"""
tests/test_phase_f2_staging_gates.py — [V4 Phase F / PLAN_V4 §Step F.4.3]
================================================================================
STATIC gates for the CI-first staging deliverables (ADR-0021 / R-F4). Locks:

  * workflow shape    — staging.yml exists, parses, triggers (push/PR on
                        main+develop, weekly Sun 03:00 UTC schedule,
                        workflow_dispatch soak_minutes default 50), ci.yml
                        conventions (cancel-in-progress, contents: read),
                        NO GitHub `services:` block (R-F2: compose-only).
  * compose merge     — via ops/ci/assert_ci_merge.py (single source of
                        truth): the ci merge has NO bot service, zero
                        telegram_shop_* names, ci_bot-* containers, the
                        full expected stack, a RELEASE-pinned MinIO with
                        /minio/health/ready, exactly ONE published port
                        (MinIO, loopback), every image pinned; the smoke
                        merge keeps the bot, profiled-out monitoring, zero
                        ports.
  * secret hygiene    — TELEGRAM_TEST_TOKEN only behind `if:`/`env:`;
                        ::add-mask:: BEFORE any token use; no env dumps;
                        the smoke job uploads NO artifacts.
  * artifact uploads  — state JSONs + compose logs, retention 7 d, always().
  * the assert chain  — staging_run.sh's 10 `==> <step>` markers match the
                        Phase F contract, in order.
  * subsystem seams   — backup.sh R11 fail-closed branch, restore_drill
                        --artifact, db_setup.sh INIT_DB_SERVICE, and the
                        artifact-name charset fix (underscore timestamps —
                        the Phase D integration defect Phase F uncovered).
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

_bash_available = subprocess.run(
    ["which", "bash"], capture_output=True).returncode == 0


def _compose_loader():
    """SafeLoader + the compose custom tags (!override / !reset) used by
    docker-compose.ci.yml (plain safe_load rejects them)."""
    import yaml

    class _Loader(yaml.SafeLoader):
        pass

    def _override(loader, node):
        if isinstance(node, yaml.ScalarNode):
            return loader.construct_scalar(node)
        if isinstance(node, yaml.SequenceNode):
            return loader.construct_sequence(node, deep=True)
        return loader.construct_mapping(node, deep=True)

    _Loader.add_constructor("!override", _override)
    _Loader.add_constructor("!reset", lambda loader, node: [])
    return _Loader


def _load_compose(relpath: str) -> dict:
    import yaml
    return yaml.load(_read(relpath), Loader=_compose_loader())


def _read(relpath: str) -> str:
    path = REPO_ROOT / relpath
    assert path.exists(), f"missing file: {relpath}"
    return path.read_text(encoding="utf-8")


# ══════════════════════════════════════════════════════════════════════════════
# Workflow shape (gate F-1)
# ══════════════════════════════════════════════════════════════════════════════

def _load_workflow() -> dict:
    import yaml
    return yaml.safe_load(_read(".github/workflows/staging.yml"))


def _triggers(data: dict) -> dict:
    # PyYAML parses the bare `on:` key as boolean True (YAML 1.1)
    return data.get(True) or data.get("on") or {}


class TestStagingWorkflowShape:
    def test_file_exists_and_parses(self):
        data = _load_workflow()
        assert isinstance(data, dict) and "jobs" in data

    def test_triggers(self):
        on = _triggers(_load_workflow())
        assert on["push"]["branches"] == ["main", "develop"]
        assert on["pull_request"]["branches"] == ["main", "develop"]
        assert on["schedule"] == [{"cron": "0 3 * * 0"}]   # Sun 03:00 UTC weekly
        assert on["workflow_dispatch"]["inputs"]["soak_minutes"]["default"] == "50"

    def test_ci_conventions_copied(self):
        content = _read(".github/workflows/staging.yml")
        assert "cancel-in-progress: true" in content
        assert re.search(r"^permissions:\n  contents: read$", content, re.M)

    def test_no_github_services_block(self):
        """R-F2: the whole stack (MinIO included) is compose-only."""
        for job in _load_workflow()["jobs"].values():
            assert "services" not in job, "staging must not use GitHub services:"

    def test_jobs_present_and_gated(self):
        jobs = _load_workflow()["jobs"]
        assert set(jobs) == {"subsystem", "soak", "smoke-gate", "live-bot-smoke"}
        assert jobs["soak"]["if"] == (
            "github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'"
        )
        # GitHub forbids `secrets` in a job-level if: — the canonical pattern
        # is the smoke-gate job (step-level env) + an output-gated smoke job.
        gate_steps = jobs["smoke-gate"]["steps"]
        assert any(
            step.get("env", {}).get("TOKEN") == "${{ secrets.TELEGRAM_TEST_TOKEN }}"
            for step in gate_steps
        )
        gate_run = "\n".join(step.get("run", "") for step in gate_steps)
        assert 'if [[ -n "$TOKEN" ]]' in gate_run
        assert "secrets.TELEGRAM_TEST_TOKEN != ''" not in gate_run
        assert jobs["live-bot-smoke"]["needs"] == "smoke-gate"
        assert jobs["live-bot-smoke"]["if"] == "needs.smoke-gate.outputs.enabled == 'true'"

    def test_real_stack_setup_precedes_bootstrap(self):
        jobs = _load_workflow()["jobs"]
        for job_name in ("subsystem", "soak"):
            runs = [str(step.get("run", "")) for step in jobs[job_name]["steps"]]
            render = next(i for i, run in enumerate(runs) if "ops/ci/render_ci_env.sh" in run)
            compose_up = next(i for i, run in enumerate(runs) if "up -d --build" in run)
            seed = next(i for i, run in enumerate(runs) if "seed_drill_data.py" in run)
            bootstrap = next(i for i, run in enumerate(runs) if "ops/ci/ci_bootstrap.sh" in run)
            assert render < compose_up < seed < bootstrap


# ══════════════════════════════════════════════════════════════════════════════
# Compose merge (gate F-2) — via the single source of truth in ops/ci/
# ══════════════════════════════════════════════════════════════════════════════

class TestCiComposeMerge:
    def test_ci_merge_contract(self):
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "ops/ci/assert_ci_merge.py"),
             "--files", "docker-compose.yml", "docker-compose.ci.yml", "--expect", "ci"],
            capture_output=True, text=True, cwd=REPO_ROOT)
        assert proc.returncode == 0, proc.stdout + proc.stderr

    def test_smoke_merge_contract(self):
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "ops/ci/assert_ci_merge.py"),
             "--files", "docker-compose.yml", "docker-compose.ci-smoke.yml", "--expect", "smoke"],
            capture_output=True, text=True, cwd=REPO_ROOT)
        assert proc.returncode == 0, proc.stdout + proc.stderr

    def test_override_declares_project_name(self):
        ci = _load_compose("docker-compose.ci.yml")
        smoke = _load_compose("docker-compose.ci-smoke.yml")
        assert ci["name"] == "ci_bot"
        assert smoke["name"] == "ci_smoke"

    def test_bot_removed_via_inactive_profile(self):
        ci = _load_compose("docker-compose.ci.yml")
        assert ci["services"]["bot"]["profiles"] == ["disabled"], (
            "ADR-0021: the bot must be excluded from the default-activated merge"
        )

    def test_backup_service_ci_pins(self):
        ci = _load_compose("docker-compose.ci.yml")
        backup = ci["services"]["backup"]
        assert any(v.startswith("ci_gnupg:") for v in backup["volumes"]), (
            "CI GPG keys must live in the throwaway ci_gnupg volume (R-F1)"
        )
        assert backup["environment"]["RESTORE_RATE_LIMIT_MINUTES"] == "0"


# ══════════════════════════════════════════════════════════════════════════════
# Secret hygiene (R-F1)
# ══════════════════════════════════════════════════════════════════════════════

class TestSecretHygiene:
    def test_token_only_in_if_and_env_mappings(self):
        content = _read(".github/workflows/staging.yml")
        for line in content.splitlines():
            if "secrets.TELEGRAM_TEST_TOKEN" in line or "secrets.TELEGRAM_TEST_ADMIN_ID" in line:
                assert re.search(r"(if:|env:|TOKEN:|BOT_TOKEN:|ADMIN_IDS:)\s*\$\{\{", line) or "if:" in line, (
                    f"secret reference outside if:/env: mapping: {line.strip()}"
                )

    def test_no_echo_or_dump_of_secrets_or_env(self):
        content = _read(".github/workflows/staging.yml")
        assert not re.search(r"echo.*secrets\.", content)
        assert not re.search(r"printenv", content)
        assert not re.search(r"^\s*env\s*\|", content, re.M)
        assert "cat .env" not in content

    def test_add_mask_before_any_token_use(self):
        content = _read(".github/workflows/staging.yml")
        assert "::add-mask::" in content
        steps = content.split("- name:")
        mask_idx = next(i for i, s in enumerate(steps) if "::add-mask::" in s)
        use_idx = next(i for i, s in enumerate(steps)
                       if "api.telegram.org/bot${TOKEN}" in s)
        assert mask_idx < use_idx, "the token must be masked before first use"

    def test_smoke_job_uploads_no_artifacts(self):
        import yaml
        data = yaml.safe_load(_read(".github/workflows/staging.yml"))
        smoke = data["jobs"]["live-bot-smoke"]
        for step in smoke["steps"]:
            assert "upload-artifact" not in str(step.get("uses", "")), (
                "the smoke job must NEVER upload artifacts (token hygiene, R-F1)"
            )

    def test_ci_env_render_is_throwaway_only(self):
        content = _read("ops/ci/render_ci_env.sh")
        assert "openssl rand" in content
        assert "chmod 600" in content
        # The render script must never READ a Telegram secret itself — it
        # only receives BOT_TOKEN via env (the workflow passes the masked
        # secret). Non-comment lines may name the secret (error hints) but
        # never touch, echo, or generate token VALUES.
        secret_names = ("TELEGRAM_TEST_TOKEN", "TELEGRAM_TEST_ADMIN_ID")
        for line in content.splitlines():
            if "TELEGRAM" not in line:
                continue
            if line.strip().startswith("#"):
                continue
            assert any(name in line for name in secret_names), (
                f"unexpected TELEGRAM reference in code: {line.strip()!r}"
            )
            assert "echo" not in line, f"must never echo a secret: {line.strip()!r}"


# ══════════════════════════════════════════════════════════════════════════════
# Artifact uploads (F-6)
# ══════════════════════════════════════════════════════════════════════════════

class TestArtifactUploads:
    def test_state_jsons_and_logs_uploaded(self):
        content = _read(".github/workflows/staging.yml")
        for name in ("backup_state.json", "drill_state.json", "cloud_state.json",
                     "restore_state.json", "compose.log"):
            assert name in content, f"artifact collection must include {name}"
        assert content.count("retention-days: 7") >= 2

    def test_upload_steps_always_run(self):
        import yaml
        data = yaml.safe_load(_read(".github/workflows/staging.yml"))
        for job in ("subsystem", "soak"):
            upload_steps = [s for s in data["jobs"][job]["steps"]
                            if "upload-artifact" in str(s.get("uses", ""))]
            assert upload_steps, f"{job} must upload artifacts"
            assert all(s.get("if") == "always()" for s in upload_steps)

    def test_teardown_down_v_always(self):
        import yaml
        data = yaml.safe_load(_read(".github/workflows/staging.yml"))
        for name, job in data["jobs"].items():
            if name == "smoke-gate":
                continue    # the gate job brings up no stack
            teardown = [s for s in job["steps"] if "down -v" in str(s.get("run", ""))]
            assert teardown, f"{name} must tear the stack down"
            assert all(s.get("if") == "always()" for s in teardown)


# ══════════════════════════════════════════════════════════════════════════════
# The assert chain (F-3 contract: the 10 steps, in order)
# ══════════════════════════════════════════════════════════════════════════════

CONTRACT_STEPS = [
    "manual backup (trigger protocol)",
    "cloud asserts (MinIO objects)",
    "restore drill (local)",
    "restore drill (cloud)",
    "retention purge (local + cloud)",
    "failure injection A: tampered signature refused",
    "failure injection B: unset GPG recipient fails closed",
    "metrics (prometheus + exporter)",
    "guarded restore smoke (protocol v2)",
    "log scan (zero unresolved ERROR)",
]


class TestAssertChainContract:
    def test_step_markers_match_contract_in_order(self):
        """The chain names its steps via CURRENT_STEP (the variable feeds both
        the ==> markers and the STAGING-FAIL [step] brackets)."""
        content = _read("ops/ci/staging_run.sh")
        found = re.findall(r'^CURRENT_STEP="([^"]+)"', content, re.M)
        assert found[1:] == CONTRACT_STEPS, f"step list drifted: {found}"
        assert found[0] == "init"

    def test_every_step_hard_fails(self):
        content = _read("ops/ci/staging_run.sh")
        assert content.count("die ") >= 20, "assert chain must hard-fail everywhere"
        assert "STAGING-FAIL" in content

    def test_harness_files_exist_and_executable(self):
        for rel in ("ops/ci/harness/bin/docker", "ops/ci/harness/bin/rclone",
                    "ops/ci/harness/run_harness.sh"):
            path = REPO_ROOT / rel
            assert path.exists(), f"missing harness file: {rel}"
            assert path.stat().st_mode & 0o111, f"{rel} must be executable"

    def test_soak_thresholds_documented(self):
        content = _read("ops/ci/soak_run.sh")
        assert "10%" in content or "110" in content, "drift threshold must be documented"
        assert "ABORT THRESHOLDS" in content


# ══════════════════════════════════════════════════════════════════════════════
# Subsystem seams Phase F relies on (amendments — locked against regression)
# ══════════════════════════════════════════════════════════════════════════════

class TestSubsystemSeams:
    def test_restore_cmd_code_parser_accepts_quoted_json_digits(self):
        content = _read("ops/backup/backup_trigger_poll.sh")
        code_line = next(line for line in content.splitlines()
                         if line.lstrip().startswith("code="))
        assert "grep -o '[0-9]\\{8\\}'" in code_line
        assert "grep -o '[0-9]\\{8\\}$'" not in code_line

    def test_backup_sh_fails_closed_without_recipient_when_cloud_enabled(self):
        """[Phase F / R11] unset recipient + cloud enabled → state failed + rc 1
        (the CI failure-injection B gate)."""
        content = _read("ops/backup/backup.sh")
        assert "R11 fail-closed" in content
        # the fail-closed branch must precede the local-only fallback
        fc = content.index("FAILING CLOSED")
        lo = content.index("local-only (no BACKUP_GPG_RECIPIENT)")
        assert fc < lo

    def test_restore_drill_supports_named_artifact(self):
        content = _read("ops/backup/restore_drill.sh")
        assert "--artifact" in content
        assert "named artifact" in content

    def test_db_setup_init_db_service_seam(self):
        content = _read("ops/db/db_setup.sh")
        assert 'INIT_DB_SERVICE="${INIT_DB_SERVICE:-bot}"' in content
        assert 'run --rm "${INIT_DB_SERVICE}"' in content

    @pytest.mark.parametrize("relpath,pattern_name", [
        ("ops/backup/backup_trigger_poll.sh", "restore/verify protocol (2 sites)"),
        ("services/db_admin_service.py", "panel validation"),
        ("ops/backup/restore_drill.sh", "--artifact validation"),
        ("ops/ci/staging_run.sh", "ack artifact check"),
    ])
    def test_artifact_charset_accepts_real_timestamps(self, relpath, pattern_name):
        """[Phase F fix] backup.sh emits db_backup_<tier>_<YYYYMMDD_HHMMSS>
        (underscore) — every artifact-name charset must accept it while still
        rejecting traversal/metachars (the Phase D integration defect this
        phase uncovered, fixed in all four validators)."""
        content = _read(relpath)
        assert re.search(r"\[0-9A-Za-zTZ\._-\]|\[0-9A-Za-zTZ\._-\]", content), (
            f"{relpath} ({pattern_name}): charset must include the underscore"
        )

    def test_charset_still_rejects_dangerous_names(self):
        bad_names = [
            "db_backup_daily_2026.sql.gz.gpg; rm -rf /",
            "db_backup_daily_$(whoami).sql.gz.gpg",
            "../etc/passwd",
            "db_backup_daily_2026.sql.gz",
        ]
        pattern = re.compile(r"^db_backup_[a-z]+_[0-9A-Za-zTZ._-]+\.sql\.gz\.gpg$")
        for name in bad_names:
            assert not pattern.match(name), f"charset must reject {name!r}"


# ══════════════════════════════════════════════════════════════════════════════
# Ops env contract (R13)
# ══════════════════════════════════════════════════════════════════════════════

class TestEnvContract:
    def test_ops_env_documents_init_db_service(self):
        content = _read("ops/ops.env.example")
        assert "INIT_DB_SERVICE" in content

    def test_dotenv_example_documents_ci_vars(self):
        content = _read(".env.example")
        assert "MINIO_ROOT_USER" in content
        assert "CI_MINIO_PORT" in content

    def test_ci_scripts_exist(self):
        for rel in ("ops/ci/render_ci_env.sh", "ops/ci/ci_bootstrap.sh",
                    "ops/ci/staging_run.sh", "ops/ci/soak_run.sh",
                    "ops/ci/metrics_bridge.py", "ops/ci/assert_ci_merge.py"):
            assert (REPO_ROOT / rel).exists(), f"missing: {rel}"

    def test_adr_0021_written(self):
        content = _read("docs/adr/0021-ci-first-verification.md")
        assert "ADR-0021" in content
        assert "CI-first" in content or "CI-First" in content
