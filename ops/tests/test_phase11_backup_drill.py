"""ops/tests/test_phase11_backup_drill.py — Phase 11 backup/restore drill regressions
================================================================================
[V4 Phase B / PLAN_V4 §Step B.5] relocated tests/test_phase11_backup_drill.py →
ops/tests/ (git mv; mechanical path updates only — R-B4/R15). The one host
file this suite reads that is NOT part of ops/ — scripts/seed_drill_data.py
(project tooling) — stays referenced at its living path; a sibling project
provides its own seeder (ops/README.md §graft-checklist).

PROMPT_PHASE_11.md exercises ``ops/backup/backup.sh`` / ``ops/backup/restore.sh``
against a scratch database. Two contract-blocker defects were found and fixed
in-phase (fix-don't-dodge, R1; see the archived phase-11 report §Findings —
v2.1 evidence chain retired by owner decision, recoverable from git history
at tag ``pre-phase-a``):

  * **DEV-11-A** — backup.sh hardcoded the PRODUCTION container name
    (``docker exec telegram_shop_db2``) while restore.sh honors
    ``POSTGRES_CONTAINER``. On the isolated test stack
    (docker-compose.test-bot.yml → container ``test_bot-db2``) the backup
    would dump the wrong/nonexistent container.
    Fix: ``DB_CONTAINER="${POSTGRES_CONTAINER:-telegram_shop_db2}"`` — the
    exact restore.sh pattern; production default unchanged.

  * **DEV-11-B** — restore.sh sourced ``.env`` with ``set -o allexport``
    BEFORE reading ``POSTGRES_DB``, so an explicitly exported CLI value
    (the drill contract's own ``POSTGRES_DB=shopbot_drill bash
    ops/backup/restore.sh …``) was silently overwritten by the .env value —
    i.e. the restore would target the LIVE database while the operator
    believes it targets the scratch copy (silent violation of the
    "never restore into the live DB" rule).
    Fix: snapshot the CLI values BEFORE ``source``, CLI wins after.

These tests pin both fixes text-structurally (house style of
test_phase6_infra.py VULN-6.7 tests) plus the gate invariants the drill
relies on, so the next phases cannot silently regress them:

  * tamper gate: ``gpg --verify`` precedes any ``--decrypt`` in restore.sh;
  * scratch-DB targeting vars resolved AFTER the .env source, CLI first;
  * drill tooling present (scripts/seed_drill_data.py + PII probe key);
  * the production crontab line in DEPLOYMENT_GUIDE.md matches the
    contract's Step 11.4 entry byte-for-byte (cross-check).
"""
from __future__ import annotations

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _read(relpath: str) -> str:
    path = REPO_ROOT / relpath
    assert path.exists(), f"missing file: {relpath}"
    return path.read_text(encoding="utf-8")


# ─────────────────────────────────────────────────────────────────────────────
# DEV-11-A — backup.sh must honor POSTGRES_CONTAINER
# ─────────────────────────────────────────────────────────────────────────────

class TestDev11ABackupContainer:
    def test_backup_sh_defines_db_container_from_env(self):
        """DEV-11-A: DB_CONTAINER is derived from POSTGRES_CONTAINER …"""
        content = _read("ops/backup/backup.sh")
        assert 'DB_CONTAINER="${POSTGRES_CONTAINER:-telegram_shop_db2}"' in content, (
            "DEV-11-A regression: backup.sh no longer honors POSTGRES_CONTAINER "
            "with the production default telegram_shop_db2"
        )

    def test_backup_sh_pg_dump_uses_variable_not_hardcoded_name(self):
        """DEV-11-A: the pg_dump exec targets "$DB_CONTAINER", not a literal."""
        content = _read("ops/backup/backup.sh")
        assert 'docker exec "$DB_CONTAINER" pg_dump' in content, (
            "DEV-11-A regression: pg_dump exec no longer uses $DB_CONTAINER"
        )
        # … and the hardcoded production name must NOT appear in any exec line.
        for line in content.splitlines():
            stripped = line.strip()
            if stripped.startswith("docker exec"):
                assert "telegram_shop_db2" not in stripped, (
                    f"DEV-11-A regression: hardcoded container in exec line: {stripped}"
                )

    def test_backup_sh_matches_restore_sh_container_convention(self):
        """Both scripts must agree on the container variable convention."""
        backup = _read("ops/backup/backup.sh")
        restore = _read("ops/backup/restore.sh")
        assert 'POSTGRES_CONTAINER:-telegram_shop_db2' in backup
        assert 'POSTGRES_CONTAINER:-telegram_shop_db2' in restore


# ─────────────────────────────────────────────────────────────────────────────
# DEV-11-B — CLI env must win over .env for the destructive targeting vars
# ─────────────────────────────────────────────────────────────────────────────

class TestDev11BCliPrecedence:
    def test_restore_sh_snapshots_cli_vars_before_source(self):
        """DEV-11-B: _CLI_* snapshot lines appear BEFORE the `source .env` line."""
        content = _read("ops/backup/restore.sh")
        snapshot_line = content.index('_CLI_POSTGRES_DB="${POSTGRES_DB:-}"')
        source_line = content.index('source "$ENV_FILE"')
        assert snapshot_line < source_line, (
            "DEV-11-B regression: CLI snapshot must be taken before .env is sourced"
        )

    @pytest.mark.parametrize("var,expr", [
        ("DB_NAME", '${_CLI_POSTGRES_DB:-${POSTGRES_DB:-telegram_shop}}'),
        ("DB_USER", '${_CLI_POSTGRES_USER:-${POSTGRES_USER:-postgres}}'),
        ("DB_CONTAINER", '${_CLI_POSTGRES_CONTAINER:-${POSTGRES_CONTAINER:-telegram_shop_db2}}'),
    ])
    def test_restore_sh_targets_resolved_cli_first(self, var: str, expr: str):
        """DEV-11-B: the resolved targeting variable prefers the CLI value."""
        content = _read("ops/backup/restore.sh")
        assert f'{var}="{expr}"' in content, (
            f"DEV-11-B regression: {var} no longer prefers the CLI-provided value"
        )

    def test_restore_sh_env_file_still_sourced(self):
        """The .env is still loaded (allexport), only precedence changed."""
        content = _read("ops/backup/restore.sh")
        assert 'source "$ENV_FILE"' in content
        assert "set -o allexport" in content


# ─────────────────────────────────────────────────────────────────────────────
# DEV-11-E — missing .sig on an encrypted backup must FAIL CLOSED
# ─────────────────────────────────────────────────────────────────────────────

class TestDev11EUnsignedRefusal:
    """The Phase-11 drill found the no-signature branch fail-open: a .gpg
    without an adjacent .sig printed a warning, slept 10s, and PROCEEDED to
    DROP SCHEMA + restore — an unauthenticated artifact anyone can craft with
    the public recipient key. The live drill DB lost its schema to exactly
    this path during the (contract-verbatim) tamper test. Now it must refuse
    unless --allow-unsigned is passed (mirrors --allow-plaintext)."""

    def test_unsigned_refusal_message_present(self):
        content = _read("ops/backup/restore.sh")
        assert ("No signature file found at ${SIGNATURE_FILE} — refusing to "
                "restore.") in content, (
            "DEV-11-E regression: unsigned encrypted backups are no longer "
            "refused by default"
        )

    def test_allow_unsigned_flag_defined_and_gated(self):
        content = _read("ops/backup/restore.sh")
        assert "--allow-unsigned)  ALLOW_UNSIGNED=true" in content
        assert 'if [[ "$ALLOW_UNSIGNED" != "true" ]]' in content

    def test_fail_open_sleep_branch_gone(self):
        """The old 10-second grace period must not come back."""
        content = _read("ops/backup/restore.sh")
        assert "sleep 10" not in content, (
            "DEV-11-E regression: fail-open 'sleep 10 then proceed' branch "
            "reintroduced"
        )
        assert "Press Ctrl-C within 10 seconds to abort" not in content


# ─────────────────────────────────────────────────────────────────────────────
# Gate invariants the drill leans on (unchanged by the fixes)
# ─────────────────────────────────────────────────────────────────────────────

class TestDrillGateInvariants:
    def test_tamper_gate_verification_precedes_decryption(self):
        """VULN-6.7: signature verification happens BEFORE decryption."""
        content = _read("ops/backup/restore.sh")
        verify_pos = content.index('gpg --homedir "$GPG_HOMEDIR" --verify')
        decrypt_pos = content.index('gpg --batch --homedir "$GPG_HOMEDIR" --decrypt')
        assert verify_pos < decrypt_pos, (
            "tamper gate regression: decryption must never precede verification"
        )

    def test_refusal_message_present(self):
        """The refusal text the tamper test must be able to produce."""
        content = _read("ops/backup/restore.sh")
        assert "Signature verification FAILED — refusing to restore." in content

    def test_plaintext_refusal_still_required(self):
        """VULN-6.7: plaintext restore still requires --allow-plaintext."""
        content = _read("ops/backup/restore.sh")
        assert "--allow-plaintext" in content

    def test_seed_drill_data_script_ships_with_probe(self):
        """Step 11.3 PII probe tooling: seeder + probe key are in the tree."""
        content = _read("scripts/seed_drill_data.py")
        assert "drill_pii_probe_phone" in content
        assert "encrypt_value" in content

    def test_deployment_guide_crontab_matches_contract(self):
        """[Phase C / R-C5a — the ONE enumerated test change of this phase]

        OLD assertion (v2.1 host-cron era, retired):
            DEPLOYMENT_GUIDE.md contains the exact host-crontab line::

                0 2 * * * root cd /opt/bot && /usr/bin/bash scripts/backup.sh \
                    >> /var/log/bot_backup.log 2>&1

        NEW assertions (PROMPT_PHASE_C STEP C.4.2): the backup contract moved
        into the sidecar —
          * docker-compose.yml contains the ``backup`` service;
          * ops/backup/cron/backup.crontab contains the five schedule lines;
          * DEPLOYMENT_GUIDE.md states no host cron is required.

        The contract's "five schedule lines" are the five time-tiered jobs
        (daily / weekly / monthly / drill / redis dump); the crontab carries a
        sixth line — the every-minute trigger poll. This test locks ALL six
        lines individually (strictly stronger than locking only five).
        Recorded in the Phase C execution log (R-C5a).
        """
        compose = _read("docker-compose.yml")
        assert "backup:" in compose, (
            "Phase C contract regression: docker-compose.yml has no `backup` "
            "service"
        )

        crontab = _read("ops/backup/cron/backup.crontab")
        # [phase-0.T0.4] schedule paths updated to the unified /ops tree mount
        # (every script lives under /ops/backup/, invoked via /bin/bash).
        for line in (
            "0  2 * * *      /bin/bash /ops/backup/backup.sh --tier daily",
            "0  3 * * 0      /bin/bash /ops/backup/backup.sh --tier weekly",
            "0  4 1 * *      /bin/bash /ops/backup/backup.sh --tier monthly",
            "30 5 * * 0      /bin/bash /ops/backup/restore_drill.sh",
            "15 2 * * *      /bin/bash /ops/backup/redis_backup.sh",
            "*  * * * *      /bin/bash /ops/backup/backup_trigger_poll.sh",
        ):
            assert line in crontab, (
                f"Phase C contract regression: schedule line missing from "
                f"ops/backup/cron/backup.crontab: {line!r}"
            )

        guide = _read("DEPLOYMENT_GUIDE.md")
        assert "لا يلزم أي cron على المضيف" in guide or (
            "no host cron is required" in guide.lower()), (
            "Phase C contract regression: DEPLOYMENT_GUIDE.md no longer states "
            "that no host cron is required"
        )
        # … and the retired host-crontab line must not creep back in.
        assert "0 2 * * * root cd /opt/bot" not in guide, (
            "R-C5a regression: the retired host-crontab line reappeared in "
            "DEPLOYMENT_GUIDE.md — backups are sidecar-scheduled now"
        )
