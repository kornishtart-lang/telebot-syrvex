"""ops/tests/test_phase_g_provision.py — [V4 Phase G / PLAN_V4 §Step G.1]

Gate G-1 as battery tests, in two layers:

1. STATIC CONTRACT LOCKS on ops/provision/new_deployment.sh + ROLLBACK.sh —
   the invariants that must hold on every future edit (R7 pinning, VULN-6.5
   no-docker-group, R11 secrets-never-echoed, GPG batch tradeoff + setgid
   normalization, .env 600,
   the bot-excluded first `up`, typed-confirm rollback, path guard).
2. THE HARNESS WRAPPER — runs ops/provision/harness/run_harness.sh (stub
   docker/apt/… , REAL gpg) and asserts 29/29 PASS.

No host imports (R13): subprocess + pathlib only.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

OPS = Path(__file__).resolve().parent.parent
REPO = OPS.parent
KIT = OPS / "provision" / "new_deployment.sh"
RB = OPS / "provision" / "ROLLBACK.sh"
HARNESS = OPS / "provision" / "harness" / "run_harness.sh"

_bash = subprocess.run(["which", "bash"], capture_output=True).returncode == 0


def _kit_text() -> str:
    return KIT.read_text(encoding="utf-8")


def _rb_text() -> str:
    return RB.read_text(encoding="utf-8")


# ── existence / strictness ───────────────────────────────────────────────────
def test_kit_and_rollback_exist_executable() -> None:
    for f in (KIT, RB, HARNESS):
        assert f.is_file(), f"missing {f}"
        assert f.stat().st_mode & 0o111, f"{f} is not executable"


def test_scripts_run_strict() -> None:
    for text in (_kit_text(), _rb_text()):
        assert "set -euo pipefail" in text, "strict mode missing"


def test_bash_syntax_clean() -> None:
    for f in (KIT, RB, HARNESS):
        proc = subprocess.run(["bash", "-n", str(f)], capture_output=True, text=True)
        assert proc.returncode == 0, f"bash -n failed on {f}: {proc.stderr}"


# ── G-1: pinned docker install (R7) ─────────────────────────────────────────
def test_docker_install_is_pinned_and_held() -> None:
    text = _kit_text()
    assert re.search(r"DOCKER_CE_VERSION_DEFAULT=\",?[0-9]:", text) or \
        re.search(r"DOCKER_CE_VERSION_DEFAULT=\"5:", text), "no pinned docker version"
    assert "docker-ce=\"${DOCKER_CE_VERSION}\"" in text, "install not version-pinned"
    assert "apt-mark hold docker-ce" in text, "pin not held after install"
    assert "docker-compose-plugin" in text


def test_install_shortcut_still_verified() -> None:
    # when docker is already functional the kit skips install but MUST still
    # verify the compose plugin answers (the shortcut is not a blind trust)
    text = _kit_text()
    assert "command -v docker" in text and "docker compose version" in text
    assert text.count("docker compose version") >= 2


# ── VULN-6.5: deploy user never gets the docker group ───────────────────────
def test_no_docker_group_membership() -> None:
    text = _kit_text()
    assert "usermod -aG docker" not in text, "docker-group grant must never appear"
    assert "useradd --create-home" in text
    # the tripwire: kit refuses to continue if the user is in the docker group
    assert re.search(r'id "\$DEPLOY_USER" \| grep -q "docker"', text), \
        "docker-group membership tripwire missing"


def test_sudoers_is_restricted() -> None:
    text = _kit_text()
    assert "NOPASSWD: ALL" not in text, "unrestricted sudoers forbidden"
    for cmd in ("docker compose up -d", "docker compose down",
                "docker compose restart", "docker compose ps"):
        assert f"NOPASSWD: /usr/bin/{cmd}" in text, f"missing sudoers line: {cmd}"
    assert "chmod 0440" in text and "visudo -cf" in text, "440 + visudo validation missing"


# ── R11: secrets generated fresh, never echoed ──────────────────────────────
def test_secrets_generated_on_host_never_echoed() -> None:
    text = _kit_text()
    for gen in ("openssl rand -hex", "urlsafe_b64encode(os.urandom(32))"):
        assert gen in text, f"fresh generation missing: {gen}"
    # no secret value may reach stdout/stderr: no echo/printf of the *_VAL vars
    for var in ("POSTGRES_PASSWORD_VAL", "REDIS_PASSWORD_VAL", "GRAFANA_PASSWORD_VAL",
                "HEALTH_API_KEY_VAL", "PG_MONITOR_PASSWORD_VAL", "WEBHOOK_SECRET_VAL",
                "FERNET_1", "FERNET_2"):
        assert not re.search(rf'echo[^|]*\$\{{{var}\}}', text), \
            f"{var} is echoed somewhere — values must never be printed"
    # the card prints LENGTHS only
    assert "48 hex chars" in text and "2 × 44-char Fernet keys" in text


def test_gpg_keypair_batch_tradeoff() -> None:
    text = _kit_text()
    assert "%no-protection" in text, "batch keygen recipe missing"
    assert "--batch --gen-key" in text
    assert 'chmod 700 "$GPG_HOME"' in text
    # the 700 perms are VERIFIED after keygen, not just set
    assert 'stat -c %a "$GPG_HOME"' in text
    assert "armor --export" in text, "public half export (runbook step 4) missing"


def test_gpg_homedir_setgid_normalized_after_genkey() -> None:
    # G0fix regression guard (live G0 run — Ubuntu 24.04, GnuPG 2.4.4 as root):
    # genkey can leave setgid (2700) on the homedir. GNU `chmod 700` does NOT
    # strip setgid on directories (verified empirically: 2700 survives), so the
    # kit must run the explicit `chmod g-s` right after genkey and BEFORE the
    # strict ==700 check — removing it re-opens the live failure
    # PROVISION-FAIL: gpg-keygen (perms are 2700, expected 700).
    text = _kit_text()
    norm = 'chmod 700 "$GPG_HOME" && chmod g-s "$GPG_HOME"'
    assert norm in text, "post-genkey setgid normalization (700 + g-s) missing"
    genkey_at = text.index("--gen-key")
    norm_at = text.index(norm)
    check_at = text.index('stat -c %a "$GPG_HOME")" == "700"')
    assert genkey_at < norm_at < check_at, \
        "normalization must sit between the genkey call and the strict 700 check"


# ── G-1/G0fix-2: compose resource limits — ONE syntax per service ────────────
_SHIPPED_COMPOSE = [
    REPO / "docker-compose.yml",
    REPO / "docker-compose.ci.yml",
    REPO / "docker-compose.ci-smoke.yml",
    REPO / "docker-compose.test-bot.yml",
]


def test_compose_resource_limits_single_syntax() -> None:
    # G0fix-2 regression guard (live G0 run — Ubuntu 24.04, Docker Compose
    # v5.6.1): `docker compose up` aborted the WHOLE project with
    #     "db2 service: can't set distinct values on 'pids_limit' and
    #     'deploy.resources.limits.pids': invalid compose project"
    # (verbatim error cites the service-path `services.<name>` — reworded
    # here so the R13 check-1 grep does not read it as a host import)
    # Root cause: every service carried its memory/cpus caps in a
    # deploy.resources.limits block AND its pids cap in the legacy flat
    # `pids_limit` field beside it. Older Compose silently tolerated the mix;
    # v5 rejects it. House rule now: resource limits live in exactly ONE
    # syntax — the deploy.resources.limits block (pids included there).
    for path in _SHIPPED_COMPOSE:
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        for flat in ("pids_limit", "mem_limit"):
            assert not re.search(rf"^\s+{flat}\s*:", text, re.M), (
                f"{path.name}: flat '{flat}:' found — Docker Compose >= v5 "
                "aborts a service that mixes a flat resource field with a "
                "deploy.resources.limits block (the distinct-values error); "
                "move the value into the deploy block"
            )
        assert not re.search(r"^    cpus\s*:", text, re.M), (
            f"{path.name}: service-level flat 'cpus:' found — use "
            "deploy.resources.limits.cpus (one syntax per file)"
        )


def test_compose_every_capped_service_declares_pids_in_deploy() -> None:
    # VULN-6.17 stays intact after G0fix-2: the caps only MOVED (values
    # unchanged). Every service that declares a deploy.resources.limits block
    # must still declare its pids cap there — this also catches anyone
    # "resolving" the distinct-values conflict by DELETING the pids caps.
    for name in ("docker-compose.yml", "docker-compose.ci.yml"):
        text = (REPO / name).read_text(encoding="utf-8")
        # service headers are exactly 2-space-indented `name:` lines
        parts = re.split(r"(?m)^  ([A-Za-z0-9_.-]+):\s*$", text)
        svc_bodies = {parts[i]: parts[i + 1] for i in range(1, len(parts) - 1, 2)}
        assert svc_bodies, f"{name}: no service headers parsed"
        for svc, body in svc_bodies.items():
            if "deploy:" in body:
                assert re.search(r"^\s+pids:\s*\d+\s*$", body, re.M), (
                    f"{name} services.{svc}: deploy block without a pids cap — "
                    "VULN-6.17 requires the pids limit (inside "
                    "deploy.resources.limits, never flat pids_limit)"
                )


def test_fernet_sanity_accepts_real_key_format() -> None:
    # 32 bytes → 43 urlsafe chars + '=' padding — the harness caught the
    # original {44} charset rejecting EVERY valid key; lock the fixed pattern
    text = _kit_text()
    assert "[A-Za-z0-9_-]{43}=" in text, "Fernet sanity pattern must accept '=' padding"


# ── .env rendering (600) + placeholder token ────────────────────────────────
def test_env_render_600_and_sanity() -> None:
    text = _kit_text()
    assert 'chmod 600 "$ENV_DST"' in text
    assert 'stat -c %a "$ENV_DST")" == "600"' in text, "perms verification missing"
    assert "BOT_TOKEN_PLACEHOLDER=" in text
    assert "BOT_TOKEN must be the placeholder" in text
    assert "ENCRYPTION_KEYS is not two fresh" in text


def test_production_hardening_rendered() -> None:
    text = _kit_text()
    assert '"production" [ENVIRONMENT]="production" [DEBUG]="false"' in text
    assert "POSTGRES_CONTAINER" in text and "DRILL_DB" in text


# ── the bot starts ONLY with a real token; placeholder keeps it down ─────
def test_initial_up_excludes_bot() -> None:
    # [phase-1.T1.2] two literal up invocations now exist: the placeholder
    # path (bot EXCLUDED — unchanged behavior for a fresh render) and the
    # real-token path (bot INCLUDED with the same up command). Both locks
    # are asserted — the guard got STRONGER, not weaker.
    text = _kit_text()
    m = re.search(r"docker compose up -d --build ([a-z0-9 _-]+)", text)
    assert m, "initial compose up not found"
    services = m.group(1).split()
    assert "bot" not in services, "the bot must not start with a placeholder token"
    assert set(services) == {"db2", "redis2", "backup", "node-exporter",
                             "prometheus", "grafana"}
    # the conditional real-token branch: bot appended to the same list
    m2 = re.search(r"docker compose up -d --build ([a-z0-9 _-]+)", text[m.end():])
    assert m2, "the real-token (bot included) compose up not found"
    services2 = m2.group(1).split()
    assert "bot" in services2, "the bot must join the up when .env has a real token"
    assert set(services2) == {"db2", "redis2", "backup", "node-exporter",
                             "prometheus", "grafana", "bot"}
    # the branches are guarded by BOT_REAL (the token reality in .env)
    assert "if (( ! BOT_REAL ))" in text, "BOT_REAL guard missing"


def test_existing_env_respected_not_re_rendered() -> None:
    # [phase-1.T1.2] an existing bootstrap-init .env (target or CWD) is used
    # AS-IS: the exact log line, no secret regeneration, sanity gates verify
    # its values, render only when no .env exists at all.
    text = _kit_text()
    assert "استُخدم .env الموجود (bootstrap init)" in text, \
        "the 'استُخدم .env الموجود (bootstrap init)' log line is missing"
    assert 'ENV_SRC="$TARGET/.env"' in text and 'ENV_SRC="$PWD/.env"' in text, \
        "the two detection sources (target dir / staging CWD) missing"
    assert "used AS-IS" in text
    # GPG interaction: valid values in .env → reuse, nothing generated
    assert "REUSING the existing keyring" in text
    # only the three GPG wiring values are ever injected
    assert "recipient/signing/homedir ONLY" in text
    # the real token → bot up + 8 services expected in final-health
    assert "BOT_REAL=1" in text
    assert "expected 8 — the bot was started with the stack" in text


def test_first_drill_is_a_delivery_condition() -> None:
    # [phase-1.T1.3] the kit runs restore_drill.sh inside the backup sidecar
    # (the same exec pattern as verify_bringup.sh check 15) AFTER the health
    # probes and BEFORE the card; a failure aborts via fail "first-drill".
    text = _kit_text()
    assert "docker compose exec -T backup /ops/backup/restore_drill.sh" in text, \
        "the first-drill exec invocation is missing"
    assert 'fail "first-drill"' in text, \
        'fail "first-drill" is missing from the failure path'
    # ordering: the drill runs after the backup-health gate and before the card
    health_at = text.index("backup sidecar health is")
    drill_at = text.index("docker compose exec -T backup /ops/backup/restore_drill.sh")
    card_at = text.index("DEPLOYMENT CARD")
    assert health_at < drill_at < card_at, \
        "the first drill must sit between the health probes and the card"
    # DRILL_DB sanity: non-empty and never the production DB (R-C2)
    assert "DRILL_DB missing or empty" in text
    assert "would restore over production (R-C2)" in text


# ── preflight + zip + health gates present ──────────────────────────────────
def test_preflight_gates_present() -> None:
    text = _kit_text()
    for needle in ("uname -m", "free -m", "df -Pm", "ss -ltn",
                   "EUID", "verify_release.sh", "ports 3000/9090"):
        assert needle in text, f"preflight gate missing: {needle}"


def test_zip_verified_before_unpack() -> None:
    text = _kit_text()
    assert text.index("verify_release.sh \"$RELEASE_ZIP\"") < text.index("unzip -q \"$RELEASE_ZIP\"")


def test_health_probes_via_docker_exec() -> None:
    text = _kit_text()
    assert "pg_isready" in text
    assert "docker inspect --format '{{.State.Health.Status}}' telegram_shop_backup" in text
    assert "--filter status=running" in text


def test_db_flow_present() -> None:
    text = _kit_text()
    assert "db_setup" in text and "migrate-verify" in text
    assert "pg_monitor TO bot_monitor" in text, "monitor role grant missing (R-D1)"


def test_card_prints_operator_todos() -> None:
    text = _kit_text()
    assert "FRESH BotFather token" in text
    assert "docker compose up -d bot" in text
    assert "DEPLOYMENT READY (infra)" in text


# ── R12: no docker socket anywhere in the provisioning surface ──────────────
def test_no_docker_socket_reference() -> None:
    for f in (OPS / "provision").rglob("*"):
        if f.is_file():
            assert "/var/run/docker.sock" not in f.read_text(encoding="utf-8"), \
                f"docker socket reference in {f}"


# ── ROLLBACK.sh safety rails ────────────────────────────────────────────────
def test_rollback_typed_confirmation() -> None:
    text = _rb_text()
    assert "read -r CONFIRM" in text
    assert "confirmation mismatch" in text, "wrong confirmation must refuse"


def test_rollback_path_guard() -> None:
    text = _rb_text()
    assert 'case "$TARGET" in' in text
    assert '"${ROOT_PREFIX}/opt"/*' in text, "purge must be limited to kit deployments"


def test_rollback_restore_delegates_to_r11_path() -> None:
    text = _rb_text()
    assert "PROVISION_RESTORE_CMD:-bash ops/backup/restore.sh" in text
    assert "verified BEFORE decrypt" in text


def test_rollback_requires_deployment_dir() -> None:
    text = _rb_text()
    assert "not-deploy-dir" in text


# ── R13: the portability gate covers the new folder + env contract ──────────
def test_portability_gate_scans_provision() -> None:
    text = (OPS / "verify_portability.sh").read_text(encoding="utf-8")
    assert "$OPS_DIR/provision" in text, "ops/provision not under the R13 gate"


def test_ops_env_documents_provision_seams() -> None:
    text = (OPS / "ops.env.example").read_text(encoding="utf-8")
    for var in ("PROVISION_ROOT", "PROVISION_DB_SETUP",
                "PROVISION_MIGRATE_VERIFY", "PROVISION_RESTORE_CMD"):
        assert f"#{var}" in text or f"{var}=" in text, f"{var} not documented"


# ── gate G-5/G-2 companions: runbook + advisory closure ─────────────────────
def test_runbook_is_v4_and_covers_launch_story() -> None:
    text = (REPO / "bringup" / "OPERATOR_RUNBOOK.md").read_text(encoding="utf-8")
    assert "new_deployment.sh" in text, "runbook must drive the provisioning kit"
    assert "18" in text and "soak" in text.lower()
    assert "SUPER_ADMIN" in text, "first-customer checklist (role model pointer) missing"
    assert "ROLLBACK.sh" in text


def test_rotation_advisory_archived_with_closing_note() -> None:
    archived = REPO / "docs" / "history" / "SECURITY_ROTATION_Advisory.md"
    assert archived.is_file(), "advisory must live in docs/history/ after Phase G"
    text = archived.read_text(encoding="utf-8")
    assert "CLOSED" in text and "fresh" in text.lower()
    assert not (REPO / "SECURITY_ROTATION_Advisory.md").exists(), \
        "root-level advisory must be gone (archived)"


def test_no_dangling_references_to_root_advisory() -> None:
    # docs + code may only reference the archived location now. The ONE
    # exception is docs/phases/V4_EXECUTION_LOG.md — an append-only
    # historical record (R8) whose Phase-A..F entries legitimately describe
    # the tree as it WAS (advisory at the root "until G").
    scan_targets = [
        REPO / "README.md", REPO / "DEPLOYMENT_GUIDE.md", REPO / "ARCHITECTURE.md",
        REPO / "CONTRIBUTING.md", OPS / "README.md",
        *sorted((REPO / "docs" / "runbooks").glob("*.md")),
        *sorted((REPO / "docs" / "adr").glob("*.md")),
        *sorted((REPO / "docs" / "qa").glob("*.md")),
        REPO / "bringup" / "OPERATOR_RUNBOOK.md",
    ]
    offenders: list[str] = []
    for f in scan_targets:
        if not f.is_file():
            continue
        body = f.read_text(encoding="utf-8", errors="ignore")
        for m in re.finditer(r"SECURITY_ROTATION_Advisory\.md", body):
            line = body[max(0, m.start() - 40):m.end() + 5]
            if "docs/history" not in line and "history" not in line:
                offenders.append(f"{f.name}: …{line.strip()[:70]}…")
    assert not offenders, f"dangling root-level advisory references: {offenders}"


# ── the harness itself (gate G-1 dynamic half) ──────────────────────────────
@pytest.mark.skipif(not _bash, reason="bash not available")
def test_provision_harness_all_cases() -> None:
    proc = subprocess.run(
        ["bash", str(HARNESS)], capture_output=True, text=True, timeout=900)
    tail = proc.stdout[-2000:]
    assert proc.returncode == 0, f"harness reported failures:\n{tail}"
    # [PHASE_2 / P2.1+P2.4] 34 → 36: + clean_central (the four --central-*
    # flags render the central remote + the vault upload fires) and
    # + escrow_vault_fail (a failed vault upload aborts at [escrow] with the
    # host copy already saved). Keep this count in lockstep with run_harness.sh's
    # TOTAL — the gate lives INSIDE the battery (T3.1-fix lesson).
    assert "HARNESS RESULT: PASS (36/36" in proc.stdout, (
        f"unexpected harness result line:\n{tail}"
    )
    assert proc.stdout.count("PASS  ") == 36
    assert "FAIL  " not in proc.stdout


@pytest.mark.skipif(not _bash, reason="bash not available")
def test_harness_covers_gate_g1_areas() -> None:
    """Every area named by gate G-1 must have at least one planted failure."""
    text = HARNESS.read_text(encoding="utf-8")
    for area, plant in (
        ("preflight", "low_ram"),           # + arch/disk/ports/net/zip/target
        ("pinned docker install", "apt_fail"),
        ("secret generation incl. GPG keypair", "gpg_fail"),
        ("env rendering 600-perms", "env_missing_key"),
        ("compose up", "compose_up_fail"),
        ("db_setup", "db_setup_fail"),
        ("health verify", "backup_unhealthy"),
        # [phase-1.T1.2] the existing-.env surface (reuse / bad values)
        ("existing .env respected", "env_bad"),
        # [phase-1.T1.3] the first-drill delivery condition
        ("first restore drill", "first_drill_fail"),
    ):
        assert plant in text, f"harness lacks a {area} case ({plant})"
