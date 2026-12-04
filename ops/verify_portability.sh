#!/usr/bin/env bash
# ops/verify_portability.sh — the R13 portability gate (PLAN_V4 §Phase B.3)
# ─────────────────────────────────────────────────────────────────────────────
# The ops/ subsystem must be SELF-CONTAINED (ADR-0020): graftable into a
# sibling project by copying this folder alone. This gate proves it — it is
# written to run with NO repo context (everything resolves relative to this
# script's own location), so a bare copy of ops/ passes exactly like the
# in-repo one. From Phase B onward this gate must exit 0 at EVERY phase exit.
#
# Checks (each prints a clear PASS/FAIL line):
#   1. no host-package references in ops/ CODE files — import/path patterns
#      database\. | services\. | modules\. | utils\. | config\.
#      (README.md / ops.env.example are documentation and are not scanned;
#      documented allowlist below covers the sanctioned integration points)
#   2. every env read in the subsystem appears in ops/ops.env.example
#      (parsed: ${VAR:-…} / ${VAR:?…} / ${VAR:=…} / ${VAR} in shell,
#       os.environ[...] / os.environ.get(...) / os.getenv(...) in python)
#   3. no absolute HOST paths in code files outside the documented container
#      targets: /backups /backup_cmds /gnupg /ops /etc/cron.d /usr /sbin
#      /var/log/bot_* (sidecar log family) /var/backups (host default)
#      /tmp — the forbidden class is repo/install prefixes (/opt/bot,
#      /home/, /root/, /app, /scripts)
#   4. bash -n on every shell script under ops/
#   5. python -m py_compile on every python file under ops/
#   6. the graft-checklist heading exists in ops/README.md
#
# Exit 0 only on all-pass. Output is greppable: "^PASS" / "^FAIL".
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail

OPS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FAILURES=0
pass() { echo "PASS $1 — $2"; }
fail() { echo "FAIL $1 — $2"; FAILURES=$((FAILURES + 1)); }

# Code files = the executable surface (docs/templates are prose, not imports).
# [V4 Phase C] added $OPS_DIR/cloud (ops/cloud/cloud_sync.sh).
# [V4 Phase G] added $OPS_DIR/provision (new_deployment.sh + ROLLBACK.sh +
# the fake-root harness: the kit is part of the graftable subsystem — it
# installs the release zip's OWN ops/ folder onto a fresh host, so it must
# obey the same no-host-imports / documented-env / no-repo-path contract).
SHELL_FILES="$(find "$OPS_DIR/backup" "$OPS_DIR/cloud" "$OPS_DIR/db" "$OPS_DIR/provision" -name '*.sh' 2>/dev/null | sort)
$(find "$OPS_DIR/provision/harness/bin" -type f 2>/dev/null | sort)"
PY_FILES="$(find "$OPS_DIR" -name '*.py' -not -path '*/__pycache__/*' 2>/dev/null | sort)"
CODE_FILES="$SHELL_FILES
$(find "$OPS_DIR/backup" "$OPS_DIR/cloud" "$OPS_DIR/db" "$OPS_DIR/provision" -name '*.crontab' -o -name 'Dockerfile' -o -name '*.sql' 2>/dev/null | sort)
$PY_FILES"

# ── documented ALLOWLIST (check 1) — the sanctioned host-integration points ──
# Format: "<file-relative-to-ops/>::<token>". Everything else must stay
# host-free. Entries are RELATIVE TO ops/ (the gate also runs on a bare
# copy of ops/ where no repo prefix exists — that is the point).
#   db/db_setup.sh          → database.manager  : the compose-mediated
#       boot-path invocation (docker compose run --rm bot python -c …) —
#       integration via compose wiring, R13 clause (a).
#   tests/test_migrations.py → database.models  : the schema-sync gate —
#       asserts the frozen snapshot matches the host ORM; a sibling project
#       re-points this import at ITS models (ops/README.md §graft-checklist).
#   tests/test_restore_drill.py → database.manager : docker-marked
#       functional seeding of the throwaway stack (auto-skips without
#       docker).
#   tests/test_backup_cloud.py → database.manager : [Phase C] docker-marked
#       functional cloud round-trip (MinIO + sidecar) — same boot-path
#       seeding pattern as test_restore_drill; auto-skips without docker.
#   File-protocol names (backup_state.json, trigger_backup, trigger_done,
#   restore_cmd, paused_ack, restore_state.json, cloud_state.json) never
#   match host-package patterns and need no allowlist entries.
# [V4 Phase G] provision additions — all HARNESS-ONLY seams (never set on a
#   real deployment), documented in ops/ops.env.example §provisioning:
#   PROVISION_ROOT / PROVISION_DB_SETUP / PROVISION_MIGRATE_VERIFY /
#   PROVISION_RESTORE_CMD (the kit + ROLLBACK), HARNESS_ROOT (the stubs).
ALLOWLIST="
db/db_setup.sh::database.manager
tests/test_migrations.py::database.models
tests/test_restore_drill.py::database.manager
tests/test_backup_cloud.py::database.manager
"
is_allowed() {  # is_allowed <file> <token>
    local rel="${1#"$OPS_DIR"/}"
    printf '%s' "$ALLOWLIST" | grep -qxF "$rel::$2"
}

# ── internal-variable allowlist (check 2) — read-shaped but NOT env contract ──
# FAILURE_REASON — a script-internal holder whose send_failure_alert uses a
# defensive ${FAILURE_REASON:-unknown}; it is never sourced from the env.
# TARGETS_JSON — a script-internal global set by backup.sh's success path;
# write_state reads it with a defensive ${TARGETS_JSON:-...} default. Never
# env-sourced.
# [Phase D / ADR-0019] restore-protocol handoff variables — set by the
# trigger poller (backup_trigger_poll.sh) when invoking restore_guarded.sh,
# NOT by the operator's env. They use ${VAR:-...} defaults so the guarded
# script can run standalone for testing, but they are NOT operator-tunable
# (the operator-tunable restore vars — RESTORE_GUARDED_SCRIPT, RESTORE_SCRIPT,
# RESTORE_RATE_LIMIT_MINUTES, RESTORE_PAUSE_TIMEOUT_S — ARE documented in
# ops/ops.env.example). RESTORE_ROLLBACK is the recursion-guard flag set by
# restore_guarded.sh itself when invoking the rollback path.
# PRE_MIGRATION_VERSION is a script-local variable in restore_guarded.sh
# (the result of get_latest_migration_version before restore); its only
# ${...:-...} use is a defensive default in a log line — never env-sourced.
# Variables beginning with "_" (e.g. _CLI_POSTGRES_DB) are internal by
# convention and excluded by the extractor pattern itself.
ENV_INTERNAL_ALLOWLIST="FAILURE_REASON
TARGETS_JSON
RESTORE_ADMIN_ID
RESTORE_ARTIFACT
RESTORE_CODE
RESTORE_STATE_FILE
RESTORE_CMD_FILE
PAUSED_ACK_FILE
RESTORE_ROLLBACK
PRE_MIGRATION_VERSION
# [V4 Phase G] provisioning-internal holders — assigned from CLI flags or
# measured values, then read with defensive ${VAR:-…} defaults; never
# operator-provided env. The REAL env seams of the kit (PROVISION_ROOT,
# PROVISION_DB_SETUP, PROVISION_MIGRATE_VERIFY, PROVISION_RESTORE_CMD,
# HARNESS_ROOT) ARE documented in ops/ops.env.example §provisioning.
ROOT_PREFIX
EUID
OS_ID
RAM_MB
DISK_MB
CLOUD_BUCKET
UP_SERVICES
CUSTOMER_LABEL
TMPDIR
# [phase-1.T1.2] ENV_SRC — a kit-internal holder (the detected existing
# .env path: target dir or CWD); assigned from file-existence checks, read
# with ${ENV_SRC:-…}-shaped defaults in the card. Never operator env.
ENV_SRC
# [phase-2.T2.3] CLOUD_PATH_OVERRIDE — kit-internal holder assigned from
# the --cloud-path CLI flag (preflight-validated), then read with a
# ${CLOUD_PATH_OVERRIDE:-…} default inside the render. Never operator env.
CLOUD_PATH_OVERRIDE
# [PHASE_2 / P2.1] CENTRAL_BUCKET — kit-internal holder assigned from the
# --central-bucket CLI flag (same class as CLOUD_BUCKET above), read with a
# ${CENTRAL_BUCKET:-…} default inside the central render. Never operator env
# (the operator seam is BACKUP_CENTRAL_BUCKET, documented in ops.env.example).
CENTRAL_BUCKET
# [PHASE_2 / P2.2] CENTRAL_ARTIFACT — central_sync.sh's internal holder for
# the newest signed artifact selected by its scan loop; read defensively in
# _write_state with a ${CENTRAL_ARTIFACT:-} default. Never operator env.
CENTRAL_ARTIFACT
# [G0fix6] HEALTH_API_KEY_VAL — generated on the host by gen_hex(32) at
# provisioning time (new_deployment.sh secrets-gen step) and read back only
# to render the __HEALTH_API_KEY__ placeholder into prometheus.yml; never
# operator-provided env (the operator-tunable seam around it, if any, is
# the .env HEALTH_API_KEY rendered into the deployment, which IS the
# output, not the input).
HEALTH_API_KEY_VAL
# [phase-9.preflight / PHASE_7 seam] FLEET_MODE — exported ONLY by the fleet
# tooling contract (botctl backends.py / backup.sh's own --deployment CLI
# flag) to switch backup/restore into per-tenant fleet mode; read back with
# a ${FLEET_MODE:-} default. Never operator-provided env (single-customer
# SAFE_LAUNCH deployments never set it — no fleet loader in their image).
FLEET_MODE
# [phase-9.preflight / PHASE_7 seam] VERIFY_BYTES — backup.sh-internal holder
# (the gpg plaintext-probe byte count) assigned inside the script's verify
# step, then read defensively with ${VERIFY_BYTES:-0}. Never env-sourced.
VERIFY_BYTES
# [phase-9.preflight / PHASE_7 seam] DRILL_ADMIN_USER / DRILL_ADMIN_PASSWORD
# — exported by ops/fleet/fleet_env_loader.sh (platform-manager account for
# fleet-mode drill DB creation only; customer role has no CREATEDB by
# design). Read defensively in restore_drill.sh's drill_createdb/dropdb.
# Never operator-provided env.
DRILL_ADMIN_USER
DRILL_ADMIN_PASSWORD"

# ── documented PATH allowlist (check 3) — negative locks + harness sandboxes ─
# Format: "<file-relative-to-ops/>::<substring>". A line containing the
# substring is skipped. Entry 1 is the retired host-crontab line that
# tests/test_phase11_backup_drill.py asserts does NOT reappear in the host
# guide — a negative lock ENFORCING the absence of host-cron, not a use of
# the path. Entry 2 [Phase G]: the provisioning harness builds its fake-root
# sandbox + release staging by mirroring host-style subpaths under mktemp
# dirs ($H/root/opt, $staging/scripts, …) — the substring /scripts in that
# ONE file is sandbox construction, not a host path in production code.
# Entry 3 [phase-1.T1.2]: the harness's GPG-reuse case plants a .env whose
# BACKUP_GPG_HOME is a host-style /opt/bot/backup-keys path and mirrors the
# real keyring under $H/fakeroot/opt/bot/backup-keys — the substring
# /opt/bot in that ONE file is fake-root sandbox construction (the kit
# prefixes ROOT_PREFIX before ever touching the path), never a production
# host path.
PATH_ALLOWLIST="
tests/test_phase11_backup_drill.py::0 2 * * * root cd /opt/bot
provision/harness/run_harness.sh::/scripts
provision/harness/run_harness.sh::/opt/bot
# [PHASE_2 / P2.4] the host key-escrow copy is the documented layer-1 of the
# preservation plan (docs/incidents/TEMPLATE.md names /root/key-escrow/).
# key_escrow.sh writes it by default and new_deployment.sh passes the
# ROOT_PREFIX-prefixed hint to the escrow step — both are host-side ROOT
# operations, not repo/install prefixes (the kit itself runs as root).
cloud/key_escrow.sh::/root/key-escrow
provision/new_deployment.sh::/root/key-escrow
# the harness's post_asserts (_escrow_locks + escrow_vault_fail) verify that
# very copy under the sandbox fakeroot mirror of the host layout
# (fakeroot/root/key-escrow/… under the harness sandbox dir) — assertion
# paths inside the throwaway sandbox only, never real host writes.
provision/harness/run_harness.sh::/root/key-escrow
# [phase-9.preflight / PHASE_7+8] ops/fleet/scripts/*.py — the flagged
# /scripts substrings are the scripts' OWN relative repo paths
# (ops/fleet/scripts/<name>.py) inside docstrings/usage text and log
# lines — self-referential documentation of an ops/-internal location,
# never a host/install path (no /opt/bot, no absolute target).
fleet/scripts/density_check.py::/scripts
fleet/scripts/generate_readiness_report.py::/scripts
fleet/scripts/update_prometheus_targets.py::/scripts
"
path_is_allowed() {  # path_is_allowed <file> <line>
    local rel="${1#"$OPS_DIR"/}"
    local sub
    while IFS= read -r entry; do
        [[ -z "$entry" ]] && continue
        sub="${entry#*::}"
        [[ "$rel" == "${entry%%::*}" && "$2" == *"$sub"* ]] && return 0
    done <<< "$PATH_ALLOWLIST"
    return 1
}

echo "ops/verify_portability.sh — R13 gate (ops dir: $OPS_DIR)"
echo "──────────────────────────────────────────────────────────────"

# ═══ Check 1 — host-package references in code files ════════════════════════
hits=""
while IFS= read -r f; do
    [[ -z "$f" ]] && continue
    while IFS= read -r line; do
        token="$(printf '%s' "$line" | grep -oE '(database|services|modules|utils|config)\.[A-Za-z_][A-Za-z0-9_]*' | head -1 || true)"
        [[ -z "$token" ]] && continue
        if ! is_allowed "$f" "$token"; then
            hits="${hits}${f}: $(printf '%s' "$line" | cut -c1-90)
"
        fi
    done < <(grep -nE '(database|services|modules|utils|config)\.' "$f" 2>/dev/null || true)
done <<< "$CODE_FILES"
if [[ -z "$hits" ]]; then
    pass 1 "no host-package references in ops/ code (allowlist: db_setup.sh compose boot path, schema-sync test, docker-marked drill seeding)"
else
    fail 1 "host-package references outside the documented allowlist:
$hits"
fi

# ═══ Check 2 — every env read appears in ops/ops.env.example ════════════════
EXAMPLE="$OPS_DIR/ops.env.example"
if [[ ! -f "$EXAMPLE" ]]; then
    fail 2 "ops/ops.env.example is MISSING"
else
    # documented names: VAR= / #VAR= / "VAR  — comment" lines in the template
    documented="$(grep -oE '^[[:space:]]*#?[[:space:]]*[A-Z_][A-Z0-9_]*' "$EXAMPLE" | tr -d ' #')"
    missing=""
    while IFS= read -r f; do
        [[ -z "$f" ]] && continue
        # shell reads: ${VAR:-…} ${VAR:?…} ${VAR:=…} (uppercase, no leading _)
        reads="$(grep -ohE '\$\{[A-Z][A-Z0-9_]*(:-|:\?|:=)' "$f" 2>/dev/null | sed -E 's/^\$\{//; s/:-$//; s/:\?$//; s/:=$//' || true)"
        # python reads
        reads="$reads
$(grep -ohE 'os\.environ(\.get\(|\[)[[:space:]]*"[A-Z_][A-Z0-9_]*"' "$f" 2>/dev/null | grep -oE '"[A-Z_][A-Z0-9_]*"' | tr -d '"' || true)
$(grep -ohE 'os\.getenv\([[:space:]]*"[A-Z_][A-Z0-9_]*"' "$f" 2>/dev/null | grep -oE '"[A-Z_][A-Z0-9_]*"' | tr -d '"' || true)"
        for var in $reads; do
            [[ -z "$var" ]] && continue
            if printf '%s' "$ENV_INTERNAL_ALLOWLIST" | grep -qxF "$var"; then continue; fi
            if ! printf '%s' "$documented" | grep -qxF "$var"; then
                missing="${missing}${f##*/}: ${var}
"
            fi
        done
    done <<< "$(find "$OPS_DIR/backup" "$OPS_DIR/cloud" "$OPS_DIR/db" "$OPS_DIR/provision" \( -name '*.sh' -o -name '*.py' \) 2>/dev/null | sort)"
    if [[ -z "$missing" ]]; then
        pass 2 "every env read is documented in ops/ops.env.example"
    else
        fail 2 "env reads missing from ops/ops.env.example:
$missing"
    fi
fi

# ═══ Check 3 — no absolute HOST paths outside documented targets ════════════
# Forbidden class: repo/install prefixes. Documented targets: container mount
# points + image-internal paths + the sidecar log family + the host BACKUP_DIR
# default (/var/backups) + /tmp scratch.
bad_paths=""
while IFS= read -r f; do
    [[ -z "$f" ]] && continue
    while IFS= read -r line; do
        if path_is_allowed "$f" "$line"; then continue; fi
        bad_paths="${bad_paths}${f}: $(printf '%s' "$line" | cut -c1-90)
"
    done < <(grep -nE '(/opt/bot|/home/|/root/|/app([^a-z]|$)|/scripts)' "$f" 2>/dev/null | grep -vE '/app[[:space:]]*=-|\.pyc' || true)
done <<< "$CODE_FILES"
if [[ -z "$bad_paths" ]]; then
    pass 3 "no absolute host/repo paths in code (documented targets: /backups /backup_cmds /gnupg /ops /etc/cron.d /usr /sbin /var/log/bot_* /var/backups /tmp)"
else
    fail 3 "absolute host-path references outside documented targets:
$bad_paths"
fi

# ═══ Check 4 — bash -n every shell script ════════════════════════════════════
synerr=""
while IFS= read -r f; do
    [[ -z "$f" ]] && continue
    if ! bash -n "$f" 2>/dev/null; then
        synerr="${synerr}$f
"
    fi
done <<< "$SHELL_FILES"
if [[ -z "$synerr" ]]; then
    pass 4 "bash -n clean on $(printf '%s' "$SHELL_FILES" | grep -c .) shell script(s)"
else
    fail 4 "bash -n failed on:
$synerr"
fi

# ═══ Check 5 — py_compile every python file ══════════════════════════════════
pyerr=""
npys=0
while IFS= read -r f; do
    [[ -z "$f" ]] && continue
    npys=$((npys + 1))
    if ! python3 -m py_compile "$f" 2>/dev/null; then
        pyerr="${pyerr}$f
"
    fi
done <<< "$PY_FILES"
if [[ -z "$pyerr" ]]; then
    pass 5 "python -m py_compile clean on ${npys} python file(s)"
else
    fail 5 "py_compile failed on:
$pyerr"
fi

# ═══ Check 6 — graft-checklist heading exists in ops/README.md ══════════════
if grep -q '^## Graft checklist' "$OPS_DIR/README.md" 2>/dev/null; then
    pass 6 "graft checklist present in ops/README.md"
else
    fail 6 "ops/README.md has no '## Graft checklist' section"
fi

# ═══ Verdict ═════════════════════════════════════════════════════════════════
echo "──────────────────────────────────────────────────────────────"
if (( FAILURES == 0 )); then
    echo "RESULT: PASS — ops/ is self-contained (R13 portability gate, 6/6 checks)"
    exit 0
else
    echo "RESULT: FAIL — ${FAILURES} check(s) failed (see FAIL lines above)"
    exit 1
fi
