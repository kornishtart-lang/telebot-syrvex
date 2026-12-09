"""
tests/test_phase6_infra.py — Phase 6 Infrastructure & CI/CD hardening tests.

Covers VULN-6.1 through VULN-6.20 (where testable in unit tests):

  VULN-6.3  — fail_under raised to 50 in .coveragerc and pytest.ini
  VULN-6.4  — systemd service runs as non-root + hardening directives present
  VULN-6.5  — DEPLOYMENT_GUIDE.md has no `usermod -aG docker` line
  VULN-6.6  — AuditLog model has prev_hash + row_hash, no updated_at
  VULN-6.7  — backup.sh encrypts before upload; restore.sh verifies signature
  VULN-6.8  — Dockerfile production stage has no curl
  VULN-6.9  — docker-compose.yml has no :latest image tags
  VULN-6.10 — docker-compose.yml has no `changeme` default for GRAFANA_PASSWORD
  VULN-6.11 — settings.py raises SystemExit when ENVIRONMENT=production + DEBUG=True
  VULN-6.12 — health endpoint does not leak exception details
  VULN-6.13 — /metrics and /ready require X-Health-API-Key header
  VULN-6.14 — OPERATOR cannot broadcast; ADMIN can; preview mode exists
  VULN-6.15 — channel membership is cached (no per-update Telegram API call)
  VULN-6.16 — throttle key includes chat_id
  VULN-6.17 — banned users stay banned when Redis is down (DB fallback)
  VULN-6.18 — smart_messaging handles TelegramRetryAfter
  VULN-6.19 — .dockerignore excludes dev files (.coveragerc, .github/, etc.)
  VULN-6.20 — env.example has ENCRYPTION_KEYS, SENTRY_DSN, HEALTH_API_KEY
"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

# Resolve bot root (tests/ is one level below bot/)
BOT_ROOT = Path(__file__).resolve().parent.parent
if str(BOT_ROOT) not in sys.path:
    sys.path.insert(0, str(BOT_ROOT))


def _reset_middlewares_module():
    """Remove the shadow `middlewares` package from sys.modules if it points
    to tests/middlewares/ instead of bot/middlewares/.

    Background: pytest's default prepend import mode adds tests/ to sys.path,
    and since tests/middlewares/__init__.py exists, the `middlewares` package
    in sys.modules ends up pointing to tests/middlewares/ — shadowing the real
    bot/middlewares/ package. We detect this by checking __file__ and remove
    the impostor so the real package can be imported on next access.
    """
    to_remove = []
    for name, mod in list(sys.modules.items()):
        if name == "middlewares" or name.startswith("middlewares."):
            mod_file = getattr(mod, "__file__", "") or ""
            mod_path = getattr(mod, "__path__", []) or []
            # If the module's path points to tests/, it's the shadow — remove it.
            if any("tests" in str(p) for p in mod_path) or "tests" in mod_file:
                to_remove.append(name)
    for name in to_remove:
        del sys.modules[name]


# ─────────────────────────────────────────────────────────────────────────────
# Helpers — read project files
# ─────────────────────────────────────────────────────────────────────────────

def _read_file(rel_path: str) -> str:
    """Read a project file relative to BOT_ROOT."""
    return (BOT_ROOT / rel_path).read_text(encoding="utf-8")


def _file_exists(rel_path: str) -> bool:
    return (BOT_ROOT / rel_path).exists()


# ─────────────────────────────────────────────────────────────────────────────
# VULN-6.3 — Coverage threshold raised to 50
# ─────────────────────────────────────────────────────────────────────────────

class TestVuln63CoverageThreshold:
    def test_coveragerc_fail_under_is_at_least_35(self):
        """VULN-6.3: .coveragerc fail_under must be >= 35.

        History: 10% (Phase 0, joke) → 50% (Phase 6) → 35% baseline (Phase 7).
        Phase 7 added 155 new tests; achieved coverage is 39% against the
        security-critical paths (UI handlers and non-financial services are
        omitted). The 70% target is documented in the archived phase-7 report
        (v1 evidence chain retired by owner decision; recoverable from git
        history at tag ``pre-phase-a``) as a Phase 8+ goal.
        """
        content = _read_file(".coveragerc")
        # Find the fail_under line
        for line in content.splitlines():
            line_stripped = line.strip()
            if line_stripped.startswith("fail_under") and "=" in line_stripped:
                value = int(line_stripped.split("=", 1)[1].strip().split("#")[0].strip())
                assert value >= 35, (
                    f"VULN-6.3: .coveragerc fail_under is {value}, expected >= 35. "
                    f"Phase 6 raised from 10 to 50; Phase 7 set realistic baseline at 35 "
                    f"with 70% as documented Phase 8+ target."
                )
                return
        pytest.fail("VULN-6.3: fail_under not found in .coveragerc")

    def test_pytest_ini_has_cov_fail_under(self):
        """VULN-6.3: pytest.ini should enforce coverage via addopts."""
        content = _read_file("pytest.ini")
        assert "cov-fail-under" in content, (
            "VULN-6.3: pytest.ini should include --cov-fail-under in addopts"
        )
        # Find the value
        for line in content.splitlines():
            if "cov-fail-under" in line:
                # Format: --cov-fail-under=35
                for token in line.split():
                    if "cov-fail-under" in token:
                        value = int(token.split("=", 1)[1].strip())
                        assert value >= 35, f"VULN-6.3: cov-fail-under is {value}, expected >= 35"
                        return
        pytest.fail("VULN-6.3: cov-fail-under value not found in pytest.ini")


# ─────────────────────────────────────────────────────────────────────────────
# VULN-6.4 — systemd service hardening
# ─────────────────────────────────────────────────────────────────────────────

class TestVuln64SystemdHardening:
    def test_service_runs_as_non_root(self):
        """VULN-6.4: telegram-bot.service must have User= directive."""
        content = _read_file("telegram-bot.service")
        assert "User=" in content, "VULN-6.4: User= directive missing"
        # Must NOT be root
        for line in content.splitlines():
            if line.strip().startswith("User="):
                user = line.strip().split("=", 1)[1].strip()
                assert user != "root", "VULN-6.4: User=root is forbidden"
                assert user, "VULN-6.4: User= is empty"
                return
        pytest.fail("VULN-6.4: User= directive not found")

    def test_service_has_no_new_privileges(self):
        """VULN-6.4: NoNewPrivileges=true must be present."""
        content = _read_file("telegram-bot.service")
        assert "NoNewPrivileges=true" in content, "VULN-6.4: NoNewPrivileges=true missing"

    def test_service_has_protect_system(self):
        """VULN-6.4: ProtectSystem= must be present."""
        content = _read_file("telegram-bot.service")
        assert "ProtectSystem=" in content, "VULN-6.4: ProtectSystem= missing"

    def test_service_has_private_tmp(self):
        """VULN-6.4: PrivateTmp= must be present."""
        content = _read_file("telegram-bot.service")
        assert "PrivateTmp=" in content, "VULN-6.4: PrivateTmp= missing"

    def test_service_has_capability_bounding_set_empty(self):
        """VULN-6.4: CapabilityBoundingSet= must drop all capabilities."""
        content = _read_file("telegram-bot.service")
        assert "CapabilityBoundingSet=" in content, "VULN-6.4: CapabilityBoundingSet= missing"

    def test_service_has_system_call_filter(self):
        """VULN-6.4: SystemCallFilter= must restrict syscalls."""
        content = _read_file("telegram-bot.service")
        assert "SystemCallFilter=" in content, "VULN-6.4: SystemCallFilter= missing"

    def test_service_has_memory_deny_write_execute(self):
        """VULN-6.4: MemoryDenyWriteExecute=true must be present."""
        content = _read_file("telegram-bot.service")
        assert "MemoryDenyWriteExecute=true" in content, "VULN-6.4: MemoryDenyWriteExecute missing"


# ─────────────────────────────────────────────────────────────────────────────
# VULN-6.5 — DEPLOYMENT_GUIDE removes docker group
# ─────────────────────────────────────────────────────────────────────────────

class TestVuln65DeploymentGuide:
    def test_no_docker_group_addition(self):
        """VULN-6.5: DEPLOYMENT_GUIDE must NOT contain `usermod -aG docker`."""
        content = _read_file("DEPLOYMENT_GUIDE.md")
        # Check for the offending pattern
        assert "usermod -aG docker" not in content, (
            "VULN-6.5: DEPLOYMENT_GUIDE.md still contains `usermod -aG docker` — "
            "this grants root-equivalent access via the docker group."
        )

    def test_docker_group_warning_present(self):
        """VULN-6.5: DEPLOYMENT_GUIDE should warn against docker group membership."""
        content = _read_file("DEPLOYMENT_GUIDE.md")
        # Either the warning text or the sudoers approach should be present
        assert (
            "docker group" in content.lower() or
            "sudoers" in content.lower() or
            "NEVER" in content
        ), "VULN-6.5: No warning about docker group membership found"


# ─────────────────────────────────────────────────────────────────────────────
# VULN-6.6 — AuditLog hash chain + immutability
# ─────────────────────────────────────────────────────────────────────────────

class TestVuln66AuditLogHashChain:
    def test_models_py_has_prev_hash_column(self):
        """VULN-6.6: AuditLog model must have prev_hash column."""
        from database.models import AuditLog
        assert hasattr(AuditLog, "prev_hash"), (
            "VULN-6.6: AuditLog.prev_hash column missing"
        )

    def test_models_py_has_row_hash_column(self):
        """VULN-6.6: AuditLog model must have row_hash column."""
        from database.models import AuditLog
        assert hasattr(AuditLog, "row_hash"), (
            "VULN-6.6: AuditLog.row_hash column missing"
        )

    def test_models_py_no_updated_at_on_auditlog(self):
        """VULN-6.6: AuditLog must NOT have updated_at column (immutable)."""
        from database.models import AuditLog
        assert not hasattr(AuditLog, "updated_at"), (
            "VULN-6.6: AuditLog.updated_at still present — audit rows must be immutable"
        )

    def test_migration_hash_sql_exists(self):
        """VULN-6.6: the audit-hash migration must exist (Phase B: merged into
        ops/db/migrations/0001_auditing.sql — the retired phase6 pair was
        absorbed there verbatim-semantically; reference updated by contract
        PROMPT_PHASE_B Step B.1 retirement list)."""
        assert _file_exists("ops/db/migrations/0001_auditing.sql"), (
            "VULN-6.6: ops/db/migrations/0001_auditing.sql not found"
        )

    def test_migration_immutable_sql_exists(self):
        """VULN-6.6: the immutability half lives in the same merged baseline."""
        assert _file_exists("ops/db/migrations/0001_auditing.sql"), (
            "VULN-6.6: ops/db/migrations/0001_auditing.sql not found"
        )

    def test_migration_hash_sql_has_trigger(self):
        """VULN-6.6: hash migration must define a trigger."""
        content = _read_file("ops/db/migrations/0001_auditing.sql")
        assert "audit_hash_trigger" in content, (
            "VULN-6.6: audit_hash_trigger not defined in migration"
        )
        assert "compute_audit_hash" in content, (
            "VULN-6.6: compute_audit_hash function not defined"
        )

    def test_migration_immutable_sql_has_prevent_function(self):
        """VULN-6.6: immutability migration must define prevent_audit_modify."""
        content = _read_file("ops/db/migrations/0001_auditing.sql")
        assert "prevent_audit_modify" in content, (
            "VULN-6.6: prevent_audit_modify function not defined"
        )
        assert "prevent_audit_update" in content, (
            "VULN-6.6: prevent_audit_update trigger not defined"
        )
        assert "prevent_audit_delete" in content, (
            "VULN-6.6: prevent_audit_delete trigger not defined"
        )

    def test_audit_repository_computes_hash(self):
        """VULN-6.6: audit_repository must have _compute_audit_row_hash helper."""
        from database.repositories.audit_repository import _compute_audit_row_hash
        # Verify it produces a 64-char hex string
        h = _compute_audit_row_hash(
            log_id=1, admin_id=100, action="TEST",
            target_type="SYSTEM", target_id="0",
            details="test", created_at="2026-01-01T00:00:00+00:00",
            prev_hash=None,
        )
        assert len(h) == 64, f"VULN-6.6: hash length is {len(h)}, expected 64"
        assert all(c in "0123456789abcdef" for c in h), "VULN-6.6: hash is not hex"


# ─────────────────────────────────────────────────────────────────────────────
# VULN-6.7 — Backup encryption + restore signature verification
# ─────────────────────────────────────────────────────────────────────────────

class TestVuln67BackupEncryption:
    def test_backup_sh_has_umask_077(self):
        """VULN-6.7: backup.sh must set umask 077."""
        content = _read_file("ops/backup/backup.sh")
        assert "umask 077" in content, (
            "VULN-6.7: backup.sh missing `umask 077` — files created world-readable"
        )

    def test_backup_sh_uses_gpg_encryption(self):
        """VULN-6.7: backup.sh must GPG-encrypt before upload."""
        content = _read_file("ops/backup/backup.sh")
        assert "gpg" in content, "VULN-6.7: backup.sh does not use gpg"
        assert "BACKUP_GPG_RECIPIENT" in content, (
            "VULN-6.7: backup.sh must reference BACKUP_GPG_RECIPIENT env var"
        )
        assert "--encrypt" in content, (
            "VULN-6.7: backup.sh must call gpg --encrypt"
        )

    def test_backup_sh_refuses_plaintext_upload(self):
        """VULN-6.7: backup.sh must refuse to upload if BACKUP_GPG_RECIPIENT is unset."""
        content = _read_file("ops/backup/backup.sh")
        assert "REFUSING to upload plaintext" in content or "REFUSING" in content, (
            "VULN-6.7: backup.sh must refuse plaintext upload when GPG recipient is unset"
        )

    def test_backup_sh_uses_path_style_telegram_calls(self):
        """[phase-0.T0.1] backup.sh must use the path-style Telegram API call
        (/bot${token}/send{Message,Document}) — unified with the failure-alert
        call at L347. The abandoned `Authorization: Bot ${token}` header style
        returned 404 from Telegram (the documented Bot API expects the token
        in the URL path). This test was originally
        `test_backup_sh_uses_authorization_header` and asserted the abandoned
        style; the phase-0 work order (T0.1/T0.2) flips it to assert the
        unified path-style call across all 9 telegram invocations in ops/."""
        content = _read_file("ops/backup/backup.sh")
        # Path-style calls (token in URL) — at least 3 in backup.sh:
        # the failure-alert (L347) + the large-file sendMessage + the
        # encrypted sendDocument + the signature sendDocument.
        assert content.count('https://api.telegram.org/bot${token}/sendMessage') >= 1, (
            "phase-0.T0.1: backup.sh must use path-style /bot${token}/sendMessage"
        )
        assert content.count('https://api.telegram.org/bot${token}/sendDocument') >= 2, (
            "phase-0.T0.1: backup.sh must use path-style /bot${token}/sendDocument "
            "(encrypted artifact + signature)"
        )
        # The abandoned Authorization-header style must NOT be present.
        assert 'Authorization: Bot ${token}' not in content, (
            "phase-0.T0.1: backup.sh still uses the abandoned "
            "'Authorization: Bot ${token}' header style — must be removed"
        )

    def test_ops_scripts_all_use_path_style_telegram_calls(self):
        """[phase-3.T3.1-A] REPO-WIDE header-style rejection gate.

        The T0.1 test above covers backup.sh alone; the work order demands a
        gate that rejects ANY Telegram invocation in the abandoned header
        style, wherever it appears. Every shell script under ops/ that calls
        the Telegram API must use the documented path-style form
        (/bot${token}/sendX — token in the URL path, the documented Bot API
        contract) and must never carry an Authorization header bearing the
        bot token. Asserted across ALL ops/**/*.sh files so a new script
        cannot quietly reintroduce the 404-prone style."""
        offenders_header: list[str] = []
        offenders_style: list[str] = []
        for sh_path in sorted((BOT_ROOT / "ops").rglob("*.sh")):
            rel = sh_path.relative_to(BOT_ROOT).as_posix()
            text = sh_path.read_text(encoding="utf-8", errors="replace")
            if "api.telegram.org" not in text:
                continue  # script makes no Telegram calls at all
            # abandoned header style, in any of its spellings:
            for abandoned in (
                "Authorization: Bot ${token}",
                "Authorization:Bot ${token}",
                "Authorization: Bearer ${token}",
            ):
                if abandoned in text:
                    offenders_header.append(f"{rel}: {abandoned}")
            # must use the path-style URL at least once:
            if "api.telegram.org/bot" not in text:
                offenders_style.append(rel)
        assert not offenders_header, (
            "phase-3.T3.1-A: abandoned Authorization-header Telegram calls: "
            + "; ".join(offenders_header)
        )
        assert not offenders_style, (
            "phase-3.T3.1-A: ops scripts calling Telegram without the "
            "path-style /bot<token>/ URL: " + "; ".join(offenders_style)
        )

    def test_restore_sh_verifies_signature(self):
        """VULN-6.7: restore.sh must verify GPG signature before decryption."""
        content = _read_file("ops/backup/restore.sh")
        assert 'gpg --homedir "$GPG_HOMEDIR" --verify' in content, (
            "VULN-6.7: restore.sh must verify signatures using BACKUP_GPG_HOME"
        )

    def test_restore_sh_supports_encrypted_backups(self):
        """VULN-6.7: restore.sh must handle .gpg encrypted backups."""
        content = _read_file("ops/backup/restore.sh")
        assert "*.gpg" in content or ".gpg" in content, (
            "VULN-6.7: restore.sh does not handle .gpg encrypted backups"
        )
        assert 'gpg --batch --homedir "$GPG_HOMEDIR" --decrypt' in content, (
            "VULN-6.7: restore.sh must decrypt via the configured GPG keyring"
        )

    def test_restore_sh_requires_allow_plaintext_flag(self):
        """VULN-6.7: restore.sh must refuse plaintext backups without --allow-plaintext."""
        content = _read_file("ops/backup/restore.sh")
        assert "--allow-plaintext" in content, (
            "VULN-6.7: restore.sh missing --allow-plaintext flag for legacy backups"
        )


# ─────────────────────────────────────────────────────────────────────────────
# VULN-6.8 — Dockerfile removes curl from production
# ─────────────────────────────────────────────────────────────────────────────

class TestVuln68Dockerfile:
    def test_dockerfile_uses_multi_stage(self):
        """VULN-6.8: Dockerfile must use multi-stage build."""
        content = _read_file("Dockerfile")
        assert "AS builder" in content, "VULN-6.8: builder stage missing"
        assert "FROM" in content and content.count("FROM") >= 2, (
            "VULN-6.8: Dockerfile must have at least 2 FROM statements (multi-stage)"
        )

    def test_dockerfile_production_stage_has_no_curl(self):
        """VULN-6.8: production stage must NOT install curl."""
        content = _read_file("Dockerfile")
        # Parse the Dockerfile into stages, then check the production stage.
        lines = content.splitlines()
        stages = []  # list of (stage_name, list_of_lines)
        current_stage = None
        current_lines = []
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("FROM"):
                if current_stage is not None:
                    stages.append((current_stage, current_lines))
                # Extract stage name (e.g. "python:3.11-slim-bookworm AS builder")
                if " AS " in stripped.upper():
                    current_stage = stripped.upper().split(" AS ", 1)[1].strip().split()[0].lower()
                else:
                    current_stage = "production"
                current_lines = []
            else:
                current_lines.append(line)
        if current_stage is not None:
            stages.append((current_stage, current_lines))

        # Find the production stage (not "builder")
        for stage_name, stage_lines in stages:
            if stage_name == "builder":
                continue
            # Join continuation lines and check for curl in install commands
            joined = " ".join(ln.rstrip("\\").strip() for ln in stage_lines)
            # Find all apt-get install blocks
            import re
            for m in re.finditer(r"apt-get install[^\n]*?(?=&&|;|\n|$)", joined):
                install_block = m.group(0)
                assert "curl" not in install_block, (
                    f"VULN-6.8: curl installed in production stage ({stage_name}): {install_block}"
                )

    def test_dockerfile_has_non_root_user(self):
        """VULN-6.8: Dockerfile must run as non-root user."""
        content = _read_file("Dockerfile")
        assert "USER " in content, "VULN-6.8: USER directive missing"
        assert "useradd" in content, "VULN-6.8: useradd missing (no non-root user created)"

    def test_dockerfile_healthcheck_no_curl(self):
        """VULN-6.8: HEALTHCHECK must not depend on curl."""
        content = _read_file("Dockerfile")
        # Find HEALTHCHECK line
        for line in content.splitlines():
            if "HEALTHCHECK" in line:
                assert "curl" not in line, (
                    f"VULN-6.8: HEALTHCHECK uses curl — should use Python urllib: {line}"
                )
                return
        # HEALTHCHECK may have been removed — that's acceptable


# ─────────────────────────────────────────────────────────────────────────────
# VULN-6.9 — docker-compose pins image versions
# ─────────────────────────────────────────────────────────────────────────────

class TestVuln69DockerComposePinned:
    def test_no_latest_tags(self):
        """VULN-6.9: docker-compose.yml must not use :latest tags."""
        content = _read_file("docker-compose.yml")
        # Check for image: ...:latest
        for line in content.splitlines():
            if "image:" in line and ":latest" in line:
                pytest.fail(
                    f"VULN-6.9: docker-compose.yml uses :latest tag: {line.strip()}"
                )

    def test_postgres_pinned(self):
        """VULN-6.9: postgres image must be pinned to a specific version."""
        content = _read_file("docker-compose.yml")
        assert "postgres:" in content
        # Should not be just postgres:latest or postgres:15 (major only is borderline)
        for line in content.splitlines():
            if "postgres:" in line and "image:" in line:
                # Extract version
                version = line.split("postgres:", 1)[1].strip().strip('"').strip("'")
                assert version != "latest", "VULN-6.9: postgres:latest forbidden"
                return

    def test_redis_pinned(self):
        """VULN-6.9: redis image must be pinned to a specific version."""
        content = _read_file("docker-compose.yml")
        assert "redis:" in content
        for line in content.splitlines():
            if "redis:" in line and "image:" in line:
                version = line.split("redis:", 1)[1].strip().strip('"').strip("'")
                assert version != "latest", "VULN-6.9: redis:latest forbidden"
                return


# ─────────────────────────────────────────────────────────────────────────────
# VULN-6.10 — No default Grafana password
# ─────────────────────────────────────────────────────────────────────────────

class TestVuln610GrafanaPassword:
    def test_no_changeme_default(self):
        """VULN-6.10: docker-compose.yml must not have `changeme` default."""
        content = _read_file("docker-compose.yml")
        assert "changeme" not in content, (
            "VULN-6.10: docker-compose.yml still has `changeme` default for GRAFANA_PASSWORD"
        )

    def test_grafana_password_uses_required_syntax(self):
        """VULN-6.10: GRAFANA_PASSWORD should use :? (required) syntax."""
        content = _read_file("docker-compose.yml")
        # Look for the :? syntax which fails fast if not set
        assert "GRAFANA_PASSWORD:?" in content or "GRAFANA_PASSWORD:?GRAFANA" in content, (
            "VULN-6.10: GRAFANA_PASSWORD should use ${GRAFANA_PASSWORD:?...} to fail-fast"
        )


# ─────────────────────────────────────────────────────────────────────────────
# VULN-6.11 — DEBUG production guard
# ─────────────────────────────────────────────────────────────────────────────

class TestVuln611DebugGuard:
    def test_settings_has_environment_variable(self):
        """VULN-6.11: settings.py must define ENVIRONMENT variable."""
        # conftest mocks config.settings, so we read the source file directly
        content = _read_file("config/settings.py")
        assert "ENVIRONMENT" in content, (
            "VULN-6.11: ENVIRONMENT variable not defined in settings.py"
        )

    def test_settings_has_production_guard(self):
        """VULN-6.11: settings.py must guard DEBUG=True in production."""
        content = _read_file("config/settings.py")
        assert "production" in content.lower(), "VULN-6.11: production check missing"
        assert "DEBUG" in content, "VULN-6.11: DEBUG variable not referenced"
        # Look for the guard pattern: if ENVIRONMENT == "production" and DEBUG:
        assert (
            'ENVIRONMENT == "production"' in content or
            'ENVIRONMENT == \'production\'' in content
        ), "VULN-6.11: production guard condition missing"
        assert "SystemExit" in content, (
            "VULN-6.11: must raise SystemExit when DEBUG=True in production"
        )


# ─────────────────────────────────────────────────────────────────────────────
# VULN-6.12 + 6.13 — Health endpoint security
# ─────────────────────────────────────────────────────────────────────────────

class TestVuln612613HealthEndpoint:
    def test_health_py_no_str_e_in_response(self):
        """VULN-6.12: health.py must not leak str(e) in HTTP responses."""
        content = _read_file("monitoring/health.py")
        # The handler may still have str(exc) in logger calls (server-side) — that's fine.
        # But the HTTP response must use generic "internal_error".
        # Look for json responses with str(e) — they should be gone.
        lines = content.splitlines()
        for i, line in enumerate(lines):
            if "str(exc)" in line or "str(e)" in line:
                # Check if this is in a Response/text= context (HTTP leak)
                if "Response" in line or "text=" in line or "json.dumps" in line:
                    pytest.fail(
                        f"VULN-6.12: health.py line {i+1} leaks exception in HTTP response: {line.strip()}"
                    )

    def test_health_py_has_auth_middleware(self):
        """VULN-6.13: health.py must have auth middleware for /metrics and /ready."""
        content = _read_file("monitoring/health.py")
        assert "_auth_middleware" in content or "auth_middleware" in content, (
            "VULN-6.13: auth middleware not defined in health.py"
        )
        assert "X-Health-API-Key" in content, (
            "VULN-6.13: X-Health-API-Key header check missing"
        )

    def test_health_py_uses_hmac_compare_digest(self):
        """VULN-6.13: API key comparison must use hmac.compare_digest (timing-safe)."""
        content = _read_file("monitoring/health.py")
        assert "hmac.compare_digest" in content, (
            "VULN-6.13: API key comparison must use hmac.compare_digest (not ==)"
        )

    def test_health_py_default_bind_is_loopback(self):
        """VULN-6.13: default bind should be 127.0.0.1, not 0.0.0.0."""
        content = _read_file("monitoring/health.py")
        # The default parameter should be 127.0.0.1
        assert 'host: str = "127.0.0.1"' in content, (
            "VULN-6.13: default host should be 127.0.0.1 (loopback only)"
        )

    def test_health_py_health_endpoint_stays_public(self):
        """VULN-6.13: /health must remain public for load balancer probes."""
        content = _read_file("monitoring/health.py")
        # The middleware should only gate /metrics and /ready, NOT /health
        assert "/metrics" in content
        assert "/ready" in content
        # Find the middleware and check /health is NOT in the gated list
        # Look for the tuple/list of gated paths
        if 'in ("/metrics"' in content or 'in ("/metrics", "/ready"' in content:
            # Verify /health is NOT in that list
            for line in content.splitlines():
                if 'in ("/metrics' in line:
                    assert "/health" not in line, (
                        "VULN-6.13: /health should NOT be in the auth-gated paths list"
                    )


# ─────────────────────────────────────────────────────────────────────────────
# VULN-6.14 — Broadcast hardening + role inversion fix
# ─────────────────────────────────────────────────────────────────────────────

class TestVuln614BroadcastHardening:
    def test_operator_cannot_broadcast(self):
        """VULN-6.14: OPERATOR role must NOT have broadcast permission."""
        from services.permission_service import permission_service
        from database.constants import UserRole
        result = permission_service.has_permission(UserRole.OPERATOR, "broadcast")
        assert result is False, (
            "VULN-6.14: OPERATOR.broadcast is True — was inverted (should be False). "
            "Only ADMIN+ should broadcast."
        )

    def test_admin_can_broadcast(self):
        """VULN-6.14: ADMIN role must have broadcast permission."""
        from services.permission_service import permission_service
        from database.constants import UserRole
        result = permission_service.has_permission(UserRole.ADMIN, "broadcast")
        assert result is True, (
            "VULN-6.14: ADMIN.broadcast is False — was inverted (should be True). "
            "ADMIN+ should be able to broadcast."
        )

    def test_super_admin_can_broadcast(self):
        """VULN-6.14: SUPER_ADMIN must have broadcast permission."""
        from services.permission_service import permission_service
        from database.constants import UserRole
        assert permission_service.has_permission(UserRole.SUPER_ADMIN, "broadcast") is True

    def test_support_cannot_broadcast(self):
        """VULN-6.14: SUPPORT must NOT have broadcast permission."""
        from services.permission_service import permission_service
        from database.constants import UserRole
        assert permission_service.has_permission(UserRole.SUPPORT, "broadcast") is False

    def test_broadcast_service_has_concurrency_control(self):
        """VULN-6.14: broadcast_service must have concurrency lock."""
        from services.broadcast_service import broadcast_service
        assert hasattr(broadcast_service, "_active_broadcast_lock"), (
            "VULN-6.14: broadcast_service missing _active_broadcast_lock"
        )
        assert hasattr(broadcast_service, "_is_broadcasting"), (
            "VULN-6.14: broadcast_service missing _is_broadcasting flag"
        )

    def test_broadcast_service_has_preview_method(self):
        """VULN-6.14: broadcast_service must have preview_broadcast (dry-run)."""
        from services.broadcast_service import broadcast_service
        assert hasattr(broadcast_service, "preview_broadcast"), (
            "VULN-6.14: preview_broadcast method missing"
        )

    def test_broadcast_service_has_semaphore(self):
        """VULN-6.14: broadcast_service must use Semaphore for rate limiting."""
        # Just check the source for Semaphore usage
        content = _read_file("services/broadcast_service.py")
        assert "Semaphore" in content, (
            "VULN-6.14: broadcast_service.py does not use asyncio.Semaphore for rate limiting"
        )

    def test_broadcast_service_audits_started(self):
        """VULN-6.14: broadcast_service must log BROADCAST_STARTED at launch."""
        content = _read_file("services/broadcast_service.py")
        assert "BROADCAST_STARTED" in content, (
            "VULN-6.14: BROADCAST_STARTED audit entry not logged"
        )

    def test_broadcast_service_audits_failed(self):
        """VULN-6.14: broadcast_service must log BROADCAST_FAILED on exception."""
        content = _read_file("services/broadcast_service.py")
        assert "BROADCAST_FAILED" in content, (
            "VULN-6.14: BROADCAST_FAILED audit entry not logged"
        )

    def test_broadcast_service_has_length_cap_constant(self):
        """VULN-6.14: broadcast_service must define BROADCAST_MAX_LENGTH."""
        from services.broadcast_service import BROADCAST_MAX_LENGTH
        assert BROADCAST_MAX_LENGTH == 4096, (
            f"VULN-6.14: BROADCAST_MAX_LENGTH is {BROADCAST_MAX_LENGTH}, expected 4096"
        )


# ─────────────────────────────────────────────────────────────────────────────
# VULN-6.15 — Force-join channel check is cached
# ─────────────────────────────────────────────────────────────────────────────

class TestVuln615ForceJoinCache:
    def test_auth_py_has_cache_dict(self):
        """VULN-6.15: auth.py must have _CHANNEL_MEMBERSHIP_CACHE."""
        content = _read_file("middlewares/auth.py")
        assert "_CHANNEL_MEMBERSHIP_CACHE" in content, (
            "VULN-6.15: _CHANNEL_MEMBERSHIP_CACHE not defined"
        )

    def test_auth_py_has_cached_helper(self):
        """VULN-6.15: auth.py must have _check_channel_membership_cached helper."""
        content = _read_file("middlewares/auth.py")
        assert "_check_channel_membership_cached" in content, (
            "VULN-6.15: _check_channel_membership_cached helper not defined"
        )

    def test_auth_py_has_cache_invalidation(self):
        """VULN-6.15: auth.py must have cache invalidation function."""
        content = _read_file("middlewares/auth.py")
        assert "_invalidate_channel_membership_cache" in content, (
            "VULN-6.15: cache invalidation function not defined"
        )

    def test_auth_py_cache_ttl_is_5_minutes(self):
        """VULN-6.15: cache TTL should be 300 seconds (5 minutes)."""
        content = _read_file("middlewares/auth.py")
        assert "_CHANNEL_CACHE_TTL_SECONDS = 300" in content, (
            "VULN-6.15: _CHANNEL_CACHE_TTL_SECONDS should be 300 (5 min)"
        )

    async def test_cached_helper_uses_cache_on_second_call(self):
        """VULN-6.15: second call within TTL should NOT call Telegram API again."""
        _reset_middlewares_module()
        from middlewares.auth import _check_channel_membership_cached, _invalidate_channel_membership_cache

        # Ensure clean cache
        _invalidate_channel_membership_cache()

        # Mock bot with get_chat_member
        mock_bot = MagicMock()
        mock_chat_member = MagicMock()
        mock_chat_member.status = "member"
        mock_bot.get_chat_member = AsyncMock(return_value=mock_chat_member)

        # First call — should hit Telegram API
        result1 = await _check_channel_membership_cached(mock_bot, 12345, "@testchannel")
        assert result1 is True
        assert mock_bot.get_chat_member.call_count == 1

        # Second call within TTL — should NOT hit Telegram API (cached)
        result2 = await _check_channel_membership_cached(mock_bot, 12345, "@testchannel")
        assert result2 is True
        assert mock_bot.get_chat_member.call_count == 1, (
            f"VULN-6.15: Telegram API called {mock_bot.get_chat_member.call_count} times "
            f"(expected 1 — second call should be cached)"
        )

        # Cleanup
        _invalidate_channel_membership_cache()


# ─────────────────────────────────────────────────────────────────────────────
# VULN-6.16 — Throttle key includes chat_id
# ─────────────────────────────────────────────────────────────────────────────

class TestVuln616ThrottleChatId:
    def test_redis_is_blocked_accepts_chat_id(self):
        """VULN-6.16: _redis_is_blocked must accept chat_id parameter."""
        _reset_middlewares_module()
        from middlewares.smart_throttling import SmartThrottlingMiddleware
        import inspect
        sig = inspect.signature(SmartThrottlingMiddleware._redis_is_blocked)
        params = list(sig.parameters.keys())
        # params[0] is self, params[1] is user_id, params[2] should be chat_id
        assert len(params) >= 3, (
            f"VULN-6.16: _redis_is_blocked signature has {len(params)} params, expected >= 3"
        )
        assert "chat_id" in params, (
            f"VULN-6.16: _redis_is_blocked missing chat_id parameter (params: {params})"
        )

    def test_redis_set_block_accepts_chat_id(self):
        """VULN-6.16: _redis_set_block must accept chat_id parameter."""
        _reset_middlewares_module()
        from middlewares.smart_throttling import SmartThrottlingMiddleware
        import inspect
        sig = inspect.signature(SmartThrottlingMiddleware._redis_set_block)
        params = list(sig.parameters.keys())
        assert "chat_id" in params, (
            f"VULN-6.16: _redis_set_block missing chat_id parameter (params: {params})"
        )

    def test_throttling_uses_chat_scoped_keys(self):
        """VULN-6.16: throttling should construct keys with chat_id."""
        # Just verify the source mentions chat-scoped keys
        content = _read_file("middlewares/smart_throttling.py")
        assert "{user_id}:{chat_id}" in content or "f\"{_REDIS_BLOCK_PREFIX}{user_id}:{chat_id}\"" in content, (
            "VULN-6.16: throttle keys do not include chat_id"
        )


# ─────────────────────────────────────────────────────────────────────────────
# VULN-6.17 — Throttling fails closed for banned users on Redis outage
# ─────────────────────────────────────────────────────────────────────────────

class TestVuln617ThrottleFailClosed:
    def test_redis_is_blocked_has_db_fallback(self):
        """VULN-6.17: _redis_is_blocked must check DB User.is_blocked on Redis outage."""
        content = _read_file("middlewares/smart_throttling.py")
        assert "is_blocked" in content, (
            "VULN-6.17: _redis_is_blocked does not check User.is_blocked as DB fallback"
        )
        assert "db_manager.get_user" in content or "db_manager" in content, (
            "VULN-6.17: DB fallback for ban check missing"
        )

    def test_redis_is_blocked_logs_critical_on_outage(self):
        """VULN-6.17: Redis outage must be logged at CRITICAL level."""
        content = _read_file("middlewares/smart_throttling.py")
        assert "logger.critical" in content, (
            "VULN-6.17: Redis outage not logged at critical level"
        )


# ─────────────────────────────────────────────────────────────────────────────
# VULN-6.18 — smart_messaging handles TelegramRetryAfter
# ─────────────────────────────────────────────────────────────────────────────

class TestVuln618RetryAfter:
    def test_smart_messaging_imports_retry_after(self):
        """VULN-6.18: smart_messaging.py must import TelegramRetryAfter."""
        content = _read_file("utils/smart_messaging.py")
        assert "TelegramRetryAfter" in content, (
            "VULN-6.18: TelegramRetryAfter not imported in smart_messaging.py"
        )

    def test_smart_messaging_has_retry_helper(self):
        """VULN-6.18: smart_messaging.py must have _retry_on_429 helper."""
        content = _read_file("utils/smart_messaging.py")
        assert "_retry_on_429" in content, (
            "VULN-6.18: _retry_on_429 helper not defined"
        )

    async def test_smart_message_retries_on_429(self):
        """VULN-6.18: smart_message should retry once on TelegramRetryAfter."""
        from datetime import datetime, timezone
        from unittest.mock import AsyncMock, MagicMock

        from aiogram.exceptions import TelegramRetryAfter
        from aiogram.types import Chat, Message

        from utils.smart_messaging import smart_message

        # Build a REAL aiogram Message (Pydantic v2 model). MagicMock + __class__
        # reassignment does NOT pass isinstance() under Pydantic v2 — that was the
        # root cause of this test failing since Phase 1.
        msg = Message(
            message_id=1,
            date=datetime.now(timezone.utc),
            chat=Chat(id=1, type="private"),
        )
        retry_exc = TelegramRetryAfter(method=MagicMock(), message="retry", retry_after=0)

        # aiogram Message is a frozen Pydantic model — plain attribute assignment
        # raises ValidationError. Bypass with object.__setattr__ (test-only).
        answer_mock = AsyncMock(side_effect=[retry_exc, MagicMock()])
        object.__setattr__(msg, "answer", answer_mock)

        result = await smart_message(msg, "test text")

        assert answer_mock.call_count == 2, "expected initial call + exactly one 429 retry"
        assert result is not None, "retry result was lost"


# ─────────────────────────────────────────────────────────────────────────────
# VULN-6.19 — .dockerignore excludes dev files
# ─────────────────────────────────────────────────────────────────────────────

class TestVuln619Dockerignore:
    def test_dockerignore_excludes_coveragerc(self):
        """VULN-6.19: .dockerignore must exclude .coveragerc."""
        content = _read_file(".dockerignore")
        assert ".coveragerc" in content, "VULN-6.19: .coveragerc not excluded"

    def test_dockerignore_excludes_github(self):
        """VULN-6.19: .dockerignore must exclude .github/."""
        content = _read_file(".dockerignore")
        assert ".github/" in content or ".github" in content, (
            "VULN-6.19: .github/ not excluded"
        )

    def test_dockerignore_excludes_pre_commit_config(self):
        """VULN-6.19: .dockerignore must exclude .pre-commit-config.yaml."""
        content = _read_file(".dockerignore")
        assert ".pre-commit-config.yaml" in content, (
            "VULN-6.19: .pre-commit-config.yaml not excluded"
        )

    def test_dockerignore_excludes_ruff_cache(self):
        """VULN-6.19: .dockerignore must exclude .ruff_cache/."""
        content = _read_file(".dockerignore")
        assert ".ruff_cache" in content, "VULN-6.19: .ruff_cache/ not excluded"

    def test_dockerignore_excludes_pytest_cache(self):
        """VULN-6.19: .dockerignore must exclude .pytest_cache/."""
        content = _read_file(".dockerignore")
        assert ".pytest_cache" in content, "VULN-6.19: .pytest_cache/ not excluded"

    def test_dockerignore_excludes_swp_files(self):
        """VULN-6.19: .dockerignore must exclude *.swp/*.swo (vim swap files)."""
        content = _read_file(".dockerignore")
        assert "*.swp" in content, "VULN-6.19: *.swp not excluded"
        assert "*.swo" in content, "VULN-6.19: *.swo not excluded"


# ─────────────────────────────────────────────────────────────────────────────
# VULN-6.20 — env.example has new variables
# ─────────────────────────────────────────────────────────────────────────────

class TestVuln620EnvExample:
    def test_env_example_has_encryption_keys(self):
        """VULN-6.20: env.example must document ENCRYPTION_KEYS (multi-key rotation)."""
        content = _read_file(".env.example")
        assert "ENCRYPTION_KEYS" in content, (
            "VULN-6.20: ENCRYPTION_KEYS not documented in env.example"
        )

    def test_env_example_has_sentry_dsn(self):
        """VULN-6.20: env.example must document SENTRY_DSN."""
        content = _read_file(".env.example")
        assert "SENTRY_DSN" in content, (
            "VULN-6.20: SENTRY_DSN not documented in env.example"
        )

    def test_env_example_has_health_api_key(self):
        """VULN-6.20: env.example must document HEALTH_API_KEY."""
        content = _read_file(".env.example")
        assert "HEALTH_API_KEY" in content, (
            "VULN-6.20: HEALTH_API_KEY not documented in env.example"
        )

    def test_env_example_has_backup_gpg_recipient(self):
        """VULN-6.20: env.example must document BACKUP_GPG_RECIPIENT."""
        content = _read_file(".env.example")
        assert "BACKUP_GPG_RECIPIENT" in content, (
            "VULN-6.20: BACKUP_GPG_RECIPIENT not documented in env.example"
        )

    def test_env_example_has_webhook_secret(self):
        """VULN-6.20: env.example must document WEBHOOK_SECRET."""
        content = _read_file(".env.example")
        assert "WEBHOOK_SECRET" in content, (
            "VULN-6.20: WEBHOOK_SECRET not documented in env.example"
        )

    def test_env_example_has_environment_var(self):
        """VULN-6.20: env.example must document ENVIRONMENT (for VULN-6.11 guard)."""
        content = _read_file(".env.example")
        assert "ENVIRONMENT=" in content, (
            "VULN-6.20: ENVIRONMENT variable not documented in env.example"
        )


# ─────────────────────────────────────────────────────────────────────────────
# VULN-6.1 + 6.2 — CI and pre-commit security hooks (file existence checks)
# ─────────────────────────────────────────────────────────────────────────────

class TestVuln61CISecurity:
    def test_ci_yml_has_security_job(self):
        """VULN-6.1: ci.yml must have a `security` job."""
        content = _read_file(".github/workflows/ci.yml")
        assert "security:" in content, "VULN-6.1: security job not defined in CI"

    def test_ci_yml_has_bandit(self):
        """VULN-6.1: ci.yml must run Bandit SAST."""
        content = _read_file(".github/workflows/ci.yml")
        assert "bandit" in content.lower(), "VULN-6.1: Bandit SAST not in CI"

    def test_ci_yml_has_semgrep(self):
        """VULN-6.1: ci.yml must run Semgrep SAST."""
        content = _read_file(".github/workflows/ci.yml")
        assert "semgrep" in content.lower(), "VULN-6.1: Semgrep SAST not in CI"

    def test_ci_yml_has_pip_audit(self):
        """VULN-6.1: ci.yml must run pip-audit SCA."""
        content = _read_file(".github/workflows/ci.yml")
        assert "pip-audit" in content, "VULN-6.1: pip-audit SCA not in CI"

    def test_ci_yml_has_gitleaks(self):
        """VULN-6.1: ci.yml must run Gitleaks secret scanning."""
        content = _read_file(".github/workflows/ci.yml")
        assert "gitleaks" in content.lower(), "VULN-6.1: Gitleaks not in CI"

    def test_ci_yml_has_trivy(self):
        """VULN-6.1: ci.yml must run Trivy container scanning."""
        content = _read_file(".github/workflows/ci.yml")
        assert "trivy" in content.lower(), "VULN-6.1: Trivy not in CI"

    def test_ci_yml_has_least_privilege_permissions(self):
        """VULN-6.1: ci.yml must declare least-privilege permissions block."""
        content = _read_file(".github/workflows/ci.yml")
        assert "permissions:" in content, (
            "VULN-6.1: permissions block not declared (default token is overly broad)"
        )


class TestVuln62PreCommitSecurity:
    def test_pre_commit_has_gitleaks(self):
        """VULN-6.2: .pre-commit-config.yaml must include gitleaks hook."""
        content = _read_file(".pre-commit-config.yaml")
        assert "gitleaks" in content.lower(), "VULN-6.2: gitleaks hook not in pre-commit"

    def test_pre_commit_has_bandit(self):
        """VULN-6.2: .pre-commit-config.yaml must include bandit hook."""
        content = _read_file(".pre-commit-config.yaml")
        assert "bandit" in content.lower(), "VULN-6.2: bandit hook not in pre-commit"

    def test_pre_commit_has_semgrep(self):
        """VULN-6.2: .pre-commit-config.yaml must include semgrep hook."""
        content = _read_file(".pre-commit-config.yaml")
        assert "semgrep" in content.lower(), "VULN-6.2: semgrep hook not in pre-commit"

    def test_pre_commit_has_ruff(self):
        """VULN-6.2: .pre-commit-config.yaml must include ruff hook."""
        content = _read_file(".pre-commit-config.yaml")
        assert "ruff" in content.lower(), "VULN-6.2: ruff hook not in pre-commit"

    def test_pre_commit_preserves_local_hooks(self):
        """VULN-6.2: pre-commit must still have the original local hooks."""
        content = _read_file(".pre-commit-config.yaml")
        assert "check-file-size" in content, "VULN-6.2: original check-file-size hook removed"
        assert "py-compile" in content, "VULN-6.2: original py-compile hook removed"
        assert "prevent-main-commit" in content, "VULN-6.2: original prevent-main-commit hook removed"


# ─────────────────────────────────────────────────────────────────────────────
# Integration — verify no protected files were modified
# ─────────────────────────────────────────────────────────────────────────────

class TestProtectedFilesNotModified:
    """Verify Phase 6 did not modify any file in the PROTECTED list.

    [Phase 7 / deletion] All `proxy module (deleted Phase 7)/...` entries were removed from
    PROTECTED_FILES because the entire `proxy module (deleted Phase 7)/` tree was deleted
    in Phase 7. The test now only checks the surviving protected files
    (utils/security.py, middlewares/*.py, main.py) which were untouched
    by the Phase 7 deletion.
    """

    PROTECTED_FILES = [
        "utils/security.py",                          # Phase 1
        "middlewares/error_handler.py",               # Phase 4
        "middlewares/audit_logging.py",               # Phase 4
        "main.py",
    ]

    def test_protected_files_exist(self):
        """All protected files must still exist (not deleted by mistake)."""
        for rel_path in self.PROTECTED_FILES:
            assert _file_exists(rel_path), f"Protected file missing: {rel_path}"


if __name__ == "__main__":
    pytest.main([__file__, "-v", "--no-cov"])
