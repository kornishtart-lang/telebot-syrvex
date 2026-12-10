#!/usr/bin/env bash
# ops/ci/harness/run_harness.sh — [V4 Phase F / PLAN_V4 §Step F.4.2 / ADR-0021]
# ============================================================================
# The agent-side fake-docker harness driver (gate F-3). Runs
# ops/ci/staging_run.sh against the stub docker/rclone (bin/) in:
#   1. a CLEAN sandbox  → the script must exit 0 with "ALL 10 STEPS GREEN"
#   2. one sandbox per PLANTED FAILURE → the script must exit non-zero at
#      exactly the expected step (R-F3: a green run that swallowed an
#      expected failure is a blocker)
#
# Usage: bash ops/ci/harness/run_harness.sh
# Exit 0 = all cases behaved; 1 = at least one case misbehaved.
# The pytest wrapper (tests/test_phase_f2_staging_harness.py) invokes this.
# ============================================================================
set -uo pipefail

HARNESS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$HARNESS_DIR/../../.." && pwd)"
HBIN="$HARNESS_DIR/bin"
STAGING="$REPO_ROOT/ops/ci/staging_run.sh"

run_case() { # run_case <name> <expect: pass|fail> <expected-step> <plants...>
    local name="$1" expect="$2" want_step="$3"
    shift 3
    local plants=("$@")

    local H
    H="$(mktemp -d "${TMPDIR:-/tmp}/f-harness-${name}.XXXXXX")"
    mkdir -p "$H/backups" "$H/backup_cmds" "$H/cloud" "$H/planted" "$H/.sigreg"
    local p
    for p in "${plants[@]:-}"; do
        [[ -n "$p" ]] && touch "$H/planted/$p"
    done
    cat > "$H/.env" <<EOF
POSTGRES_USER=cibot
POSTGRES_PASSWORD=harness-pw
POSTGRES_DB=telegram_shop_ci
POSTGRES_HOST=db2
POSTGRES_PORT=5432
POSTGRES_CONTAINER=fake-db2
DRILL_DB=ci_drill
BACKUP_CLOUD_ENABLED=true
BACKUP_CLOUD_REMOTE=offsite
BACKUP_CLOUD_PATH=offsite:harness-bucket/backups
RCLONE_CONFIG_OFFSITE_TYPE=s3
RCLONE_CONFIG_OFFSITE_PROVIDER=Minio
RCLONE_CONFIG_OFFSITE_ACCESS_KEY_ID=harness-ak
RCLONE_CONFIG_OFFSITE_SECRET_ACCESS_KEY=harness-sk
RCLONE_CONFIG_OFFSITE_ENDPOINT=http://localhost:9100
EOF

    env -i \
        PATH="$HBIN:/usr/bin:/bin" \
        HOME="$H" \
        HARNESS_ROOT="$H" \
        DRILL_DB="ci_drill" \
        CI_ENV_FILE="$H/.env" \
        CI_COMPOSE_FILES="fake-base.yml fake-ci.yml" \
        CI_COMPOSE_PROJECT="ci_bot" \
        CI_MINIO_PORT="9100" \
        CI_TRIGGER_TIMEOUT="10" \
        CI_RESTORE_TIMEOUT="10" \
        CI_POLL_INTERVAL="1" \
        bash "$STAGING" > "$H/out.log" 2>&1
    local rc=$?

    local verdict="" detail=""
    if [[ "$expect" == "pass" ]]; then
        if [[ "$rc" -eq 0 ]] && grep -q "ALL 10 STEPS GREEN" "$H/out.log"; then
            verdict="PASS"
        else
            verdict="FAIL"
            detail="expected a clean green run, got rc=$rc"
        fi
    else
        local first_fail
        first_fail="$(grep -m1 'STAGING-FAIL' "$H/out.log" || true)"
        # grep -F: the step marker must match LITERALLY (a glob [$want_step]
        # would be parsed as a character class and match almost anything).
        if [[ "$rc" -ne 0 ]] && printf '%s\n' "$first_fail" | grep -qF "[$want_step]"; then
            verdict="PASS"
        else
            verdict="FAIL"
            detail="expected failure at [$want_step] (rc=$rc); first_fail='${first_fail:0:160}'"
        fi
    fi
    printf '%s  %-22s %s%s\n' "$verdict" "$name" "$([ "$expect" == pass ] && echo 'clean-run' || echo "fail-at: $want_step")" \
        "$([[ -n "$detail" ]] && printf '  ← %s' "$detail")"
    if [[ "$verdict" == "FAIL" ]]; then
        echo "──── output tail ────"
        tail -25 "$H/out.log" | sed 's/^/    /'
        echo "─────────────────────"
        rm -rf "$H"
        return 1
    fi
    rm -rf "$H"
    return 0
}

echo "════════════════════════════════════════════════════════════════════"
echo " Phase F fake-docker harness — staging_run.sh assert chain (gate F-3)"
echo "════════════════════════════════════════════════════════════════════"

FAILURES=0
h() { run_case "$@" || FAILURES=$((FAILURES + 1)); }

# ── the clean run ─────────────────────────────────────────────────────────────
h clean pass ""

# ── step 1: the triggered backup ──────────────────────────────────────────────
h backup_fail        fail "manual backup (trigger protocol)"        backup_fail

# ── step 2: cloud asserts ─────────────────────────────────────────────────────
h cloud_upload_skip  fail "cloud asserts (MinIO objects)"           cloud_upload_skip
h cloud_lsf_fail     fail "cloud asserts (MinIO objects)"           cloud_lsf_fail
h cloud_hide_sig     fail "cloud asserts (MinIO objects)"           cloud_hide_sig
h cloud_size_mismatch fail "cloud asserts (MinIO objects)"          cloud_size_mismatch

# ── steps 3-4: the drills ─────────────────────────────────────────────────────
h drill_local_fail   fail "restore drill (local)"                   drill_local_fail
h scratch_present    fail "restore drill (local)"                   scratch_present
h drill_cloud_fail   fail "restore drill (cloud)"                   drill_cloud_fail

# ── step 5: retention ─────────────────────────────────────────────────────────
h retention_local_skip fail "retention purge (local + cloud)"       retention_local_skip
h retention_cloud_skip fail "retention purge (local + cloud)"       retention_cloud_skip

# ── step 6: tampered signature ────────────────────────────────────────────────
h tamper_accept      fail "failure injection A: tampered signature refused" tamper_accept

# ── step 7: unset recipient ───────────────────────────────────────────────────
h recipient_pass     fail "failure injection B: unset GPG recipient fails closed" recipient_pass

# ── step 8: metrics ───────────────────────────────────────────────────────────
h metrics_zero       fail "metrics (prometheus + exporter)"         metrics_zero
h exporter_down      fail "metrics (prometheus + exporter)"         exporter_down

# ── step 9: guarded restore ───────────────────────────────────────────────────
h restore_failed     fail "guarded restore smoke (protocol v2)"     restore_failed
h restore_rollback   fail "guarded restore smoke (protocol v2)"     restore_rollback
h restore_stuck      fail "guarded restore smoke (protocol v2)"     restore_stuck
h restore_corrupt_done fail "guarded restore smoke (protocol v2)"   restore_corrupt_done

# ── step 10: log scan ─────────────────────────────────────────────────────────
h logs_error         fail "log scan (zero unresolved ERROR)"        logs_error

echo "──────────────────────────────────────────────────────────────────"
if (( FAILURES == 0 )); then
    echo "HARNESS RESULT: PASS (20/20 — clean green + every planted failure trips its gate)"
    exit 0
else
    echo "HARNESS RESULT: FAIL (${FAILURES} case(s) misbehaved — R-F3 blocker)"
    exit 1
fi
