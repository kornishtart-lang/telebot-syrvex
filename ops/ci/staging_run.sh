#!/usr/bin/env bash
# ops/ci/staging_run.sh — [V4 Phase F / PLAN_V4 §Step F.3 / ADR-0021]
# ============================================================================
# THE CI staging assert chain. Drives the REAL compose stack (R-F2: real
# containers, real files, real MinIO objects — no mocks of the subsystem
# itself) through the full backup chain end-to-end and HARD-FAILS on the
# first violated assert (R-F3: a negative path that does NOT non-zero this
# script is a blocker, never a pass).
#
# Every step prints `==> <name>` in the contract's order:
#   1  manual backup (trigger protocol)
#   2  cloud asserts (MinIO objects)
#   3  restore drill (local)
#   4  restore drill (cloud)
#   5  retention purge (local + cloud)
#   6  failure injection A: tampered signature refused
#   7  failure injection B: unset GPG recipient fails closed
#   8  metrics (prometheus + exporter)
#   9  guarded restore smoke (protocol v2)
#   10 log scan (zero unresolved ERROR)
#
# The runner NEVER opens a second network path into the stack: everything
# goes through `docker compose exec` on the compose network (the documented
# file protocols), except the runner-side rclone asserts that use the merge's
# ONLY published port — MinIO's loopback publish (docker-compose.ci.yml).
#
# Step 1 note (recorded in docs/phases/V4_EXECUTION_LOG.md §Phase F): the
# triggered backup uses tier=daily. The trigger PROTOCOL is unchanged (v2
# data-only JSON); restore_drill.sh's R-C2 guard consumes only the newest
# db_backup_daily_* artifact, so the daily tier is what makes steps 3/4/9
# drill the artifact this run just produced.
#
# LOG-SCAN ALLOWLIST (step 10): patterns matched case-sensitively against
# `docker compose logs` lines containing the word ERROR. An entry may be
# added ONLY with a documented justification in the execution log; the list
# ships EMPTY by intent — the first real GitHub run decides whether any
# benign pattern exists (R-F4 evidence loop).
#
# Abort thresholds / timeouts (env-tunable; defaults in parentheses):
#   CI_TRIGGER_TIMEOUT   (90)  seconds waiting for /backup_cmds/trigger_done
#                              after writing trigger_backup (cron polls every
#                              minute + backup duration)
#   CI_RESTORE_TIMEOUT   (600) seconds waiting for restore_state.json to reach
#                              a terminal phase (cron latency + safety backup
#                              + restore + sanity; the bot panel uses 600 too)
#   CI_POLL_INTERVAL     (3)   seconds between trigger/restore polls
#
# Environment inputs (all optional):
#   CI_COMPOSE_FILES     (docker-compose.yml docker-compose.ci.yml)
#   CI_COMPOSE_PROJECT   (ci_bot)
#   CI_ENV_FILE          (./.env)  — read with the env_get house pattern;
#                        values are NEVER echoed
#   CI_MINIO_PORT        (9100)    — the merge's only published port
#
# Exit code: 0 = all 10 steps green; 1 = a gate failed (message prefixed
# STAGING-FAIL with the step name).
# ============================================================================
set -euo pipefail

COMPOSE_FILES="${CI_COMPOSE_FILES:-docker-compose.yml docker-compose.ci.yml}"
COMPOSE_PROJECT="${CI_COMPOSE_PROJECT:-ci_bot}"
CI_ENV_FILE="${CI_ENV_FILE:-.env}"
CI_MINIO_PORT="${CI_MINIO_PORT:-9100}"
CI_TRIGGER_TIMEOUT="${CI_TRIGGER_TIMEOUT:-90}"
CI_RESTORE_TIMEOUT="${CI_RESTORE_TIMEOUT:-600}"
CI_POLL_INTERVAL="${CI_POLL_INTERVAL:-3}"

DC=(docker compose)
for f in $COMPOSE_FILES; do DC+=(-f "$f"); done
DC+=(-p "$COMPOSE_PROJECT")

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

# ── house helpers ────────────────────────────────────────────────────────────
step() { echo ""; echo "==> $1"; }
die()  { echo "STAGING-FAIL [$CURRENT_STEP]: $*" >&2; exit 1; }
CURRENT_STEP="init"

env_get() {
    [[ -f "$CI_ENV_FILE" ]] && sed -n "s/^${1}=//p" "$CI_ENV_FILE" | head -1 \
        | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//"
}

sidecar_sh() { # sidecar_sh '<shell snippet>' — runs inside the backup sidecar
    "${DC[@]}" exec -T backup sh -c "$1"
}

fetch_state() { # fetch_state <container-path> <local-name> — cat a state file
    sidecar_sh "cat '$1'" > "$WORK/$2" 2>/dev/null \
        || die "cannot read $1 from the sidecar"
}

jassert() { # jassert <file> <python-expr over d> <label>
    python3 - "$1" "$2" "$3" "$CURRENT_STEP" <<'PYEOF'
import json, sys
path, expr, label, step = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
try:
    with open(path) as fh:
        d = json.load(fh)
except Exception as exc:
    print(f"STAGING-FAIL [{step}]: {label}: cannot parse {path}: {exc}")
    sys.exit(1)
if not eval(expr, {"d": d}):
    print(f"STAGING-FAIL [{step}]: {label}: assert failed: {expr}")
    print(f"  file content: {json.dumps(d)[:300]}")
    sys.exit(1)
PYEOF
}

jget() { # jget <file> <python-expr over d> — prints the value
    python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(eval(sys.argv[2], {"d": d}))' "$1" "$2"
}

# ── inputs from the rendered CI .env (never echoed) ──────────────────────────
PG_USER="$(env_get POSTGRES_USER)"
PG_DB="$(env_get POSTGRES_DB)"
DRILL_DB="$(env_get DRILL_DB)"
CLOUD_PATH="$(env_get BACKUP_CLOUD_PATH)"
for v in PG_USER PG_DB DRILL_DB CLOUD_PATH; do
    [[ -n "${!v:-}" ]] || { echo "STAGING-FAIL [init]: $v missing from $CI_ENV_FILE" >&2; exit 1; }
done

# Runner-side rclone remote — same env-config contract as the sidecar
# (R11-cloud: env-only, no rclone.conf on disk), endpoint pointed at the
# merge's ONLY published port (runner loopback → MinIO).
export RCLONE_CONFIG_OFFSITE_TYPE="s3"
export RCLONE_CONFIG_OFFSITE_PROVIDER="Minio"
export RCLONE_CONFIG_OFFSITE_ENDPOINT="http://localhost:${CI_MINIO_PORT}"
export RCLONE_CONFIG_OFFSITE_ACCESS_KEY_ID="$(env_get RCLONE_CONFIG_OFFSITE_ACCESS_KEY_ID)"
export RCLONE_CONFIG_OFFSITE_SECRET_ACCESS_KEY="$(env_get RCLONE_CONFIG_OFFSITE_SECRET_ACCESS_KEY)"
[[ -n "$RCLONE_CONFIG_OFFSITE_ACCESS_KEY_ID" && -n "$RCLONE_CONFIG_OFFSITE_SECRET_ACCESS_KEY" ]] \
    || { echo "STAGING-FAIL [init]: MinIO credentials missing from $CI_ENV_FILE" >&2; exit 1; }

# ── shared wait: the trigger protocol round-trip ─────────────────────────────
# write trigger_backup (data-only JSON, the documented protocol) → poll
# trigger_done → return the ack JSON path in $WORK.
trigger_backup() { # trigger_backup <tier>
    local tier="$1" waited=0
    sidecar_sh 'rm -f /backup_cmds/trigger_done' \
        || die "cannot clear a stale trigger_done"
    sidecar_sh "printf '%s' '{\"admin_id\":0,\"tier\":\"${tier}\"}' > /backup_cmds/trigger_backup" \
        || die "cannot write the trigger_backup file (protocol write failed)"
    while ! sidecar_sh 'test -f /backup_cmds/trigger_done' >/dev/null 2>&1; do
        (( waited += CI_POLL_INTERVAL ))
        (( waited > CI_TRIGGER_TIMEOUT )) && die "no trigger_done within ${CI_TRIGGER_TIMEOUT}s (tier=${tier})"
        sleep "$CI_POLL_INTERVAL"
    done
    fetch_state /backup_cmds/trigger_done trigger_done.json
    jassert "$WORK/trigger_done.json" "d.get('status') == 'ok'" \
        "trigger_backup ack status must be ok (tier=${tier})"
}

newest_daily() { # newest daily artifact basename inside the sidecar
    sidecar_sh 'ls -1t /backups/db_backup_daily_*.sql.gz.gpg 2>/dev/null | head -1' \
        | sed 's#.*/##' | tr -d '\r\n'
}

# ═════════════════════════════════════════════════════════════════════════════
CURRENT_STEP="manual backup (trigger protocol)"
step "$CURRENT_STEP"
# tier=daily — see the header note: the drill's R-C2 guard consumes only the
# newest db_backup_daily_* artifact; the trigger protocol itself is unchanged.
trigger_backup daily
ARTIFACT="$(jget "$WORK/trigger_done.json" "d.get('artifact') or ''")"
[[ -n "$ARTIFACT" && "$ARTIFACT" =~ ^db_backup_[a-z]+_[0-9A-Za-zTZ._-]+\.sql\.gz\.gpg$ ]] \
    || die "trigger ack carries no valid artifact name (got: '${ARTIFACT}')"
fetch_state /backups/backup_state.json backup_state.json
jassert "$WORK/backup_state.json" "d.get('last_status') == 'ok'" "backup_state.last_status == ok"
jassert "$WORK/backup_state.json" "d.get('targets', {}).get('cloud') == 'ok'" "backup_state.targets.cloud == ok"
jassert "$WORK/backup_state.json" "d.get('targets', {}).get('telegram') in ('ok', 'skipped')" \
    "backup_state.targets.telegram in (ok, skipped) — CI uses a dummy token (ADR-0021)"
jassert "$WORK/backup_state.json" "d.get('last_artifact') == '$ARTIFACT'" "state last_artifact matches the ack"
sidecar_sh "test -f \"/backups/$ARTIFACT\" && test -f \"/backups/$ARTIFACT.sig\"" \
    || die "artifact or .sig missing on /backups (container view)"
sidecar_sh "test \"\$(stat -c %a \"/backups/$ARTIFACT\")\" = 640 && test \"\$(stat -c %a \"/backups/$ARTIFACT.sig\")\" = 640" \
    || die "artifact/.sig permissions are not 640 (backupcmd group-read contract)"
echo "    artifact=$ARTIFACT (state ok, cloud ok, perms 640)"

# ═════════════════════════════════════════════════════════════════════════════
CURRENT_STEP="cloud asserts (MinIO objects)"
step "$CURRENT_STEP"
rclone lsf "${CLOUD_PATH}/daily/" --no-traverse > "$WORK/cloud_daily.txt" \
    || die "rclone lsf failed against the MinIO remote (runner-side, loopback)"
grep -qx "$ARTIFACT" "$WORK/cloud_daily.txt" \
    || die "$ARTIFACT not listed in the cloud daily prefix"
grep -qx "$ARTIFACT.sig" "$WORK/cloud_daily.txt" \
    || die "$ARTIFACT.sig not listed in the cloud daily prefix"
rclone lsjson "${CLOUD_PATH}/daily/" --no-traverse > "$WORK/cloud_daily.json" \
    || die "rclone lsjson failed against the MinIO remote"
LOCAL_BYTES="$(sidecar_sh "stat -c %s \"/backups/$ARTIFACT\"" | tr -d '\r\n')"
jassert "$WORK/cloud_daily.json" \
    "any(e.get('Name') == '$ARTIFACT' and e.get('Size') == $LOCAL_BYTES for e in d)" \
    "cloud object size matches local artifact (${LOCAL_BYTES} bytes)"
echo "    cloud daily prefix lists artifact + sig, sizes match"

# ═════════════════════════════════════════════════════════════════════════════
CURRENT_STEP="restore drill (local)"
step "$CURRENT_STEP"
rc=0; "${DC[@]}" exec -T backup /ops/backup/restore_drill.sh --source local || rc=$?
[[ "$rc" -eq 0 ]] || die "restore_drill.sh --source local exited $rc (expected 0)"
fetch_state /backups/drill_state.json drill_state.json
jassert "$WORK/drill_state.json" "d.get('last_status') == 'ok'" "drill_state.last_status == ok (local)"
jassert "$WORK/drill_state.json" "d.get('source') == 'local'" "drill_state.source == local"
jassert "$WORK/drill_state.json" "d.get('tables_checked') == d.get('tables_ok') == 14" "drill tables 14/14"
jassert "$WORK/drill_state.json" "d.get('audit_chain_ok') is True and d.get('settings_ok') is True" \
    "drill audit chain + settings keys OK"
SCRATCH="$("${DC[@]}" exec -T db2 psql -U "$PG_USER" -d "$PG_DB" -t -A \
    -c "SELECT 1 FROM pg_database WHERE datname = '${DRILL_DB}'" 2>/dev/null || true)"
[[ -z "$SCRATCH" ]] || die "scratch DB '$DRILL_DB' still present after the drill (R-C2 cleanup)"
echo "    drill ok (local), 14/14 tables, scratch DB dropped"

# ═════════════════════════════════════════════════════════════════════════════
CURRENT_STEP="restore drill (cloud)"
step "$CURRENT_STEP"
rc=0; "${DC[@]}" exec -T backup /ops/backup/restore_drill.sh --source cloud || rc=$?
[[ "$rc" -eq 0 ]] || die "restore_drill.sh --source cloud exited $rc (expected 0)"
fetch_state /backups/drill_state.json drill_state.json
jassert "$WORK/drill_state.json" "d.get('last_status') == 'ok'" "drill_state.last_status == ok (cloud)"
jassert "$WORK/drill_state.json" "d.get('source') == 'cloud'" "drill_state.source == cloud"
echo "    drill ok (cloud — the off-site chain is proven restorable)"

# ═════════════════════════════════════════════════════════════════════════════
CURRENT_STEP="retention purge (local + cloud)"
step "$CURRENT_STEP"
NEWEST="$(newest_daily)"
[[ -n "$NEWEST" ]] || die "no daily artifact to clone for the retention plant"
PLANTED="db_backup_daily_20200101_000000.sql.gz.gpg"   # forged-old, deterministic
sidecar_sh "cp \"/backups/$NEWEST\" \"/backups/$PLANTED\"" \
    || die "cannot plant the forged-old LOCAL artifact"
sidecar_sh "cp \"/backups/$NEWEST.sig\" \"/backups/$PLANTED.sig\"" \
    || die "cannot plant the forged-old LOCAL .sig"
sidecar_sh "touch -t 202001010000 \"/backups/$PLANTED\" \"/backups/$PLANTED.sig\"" \
    || die "cannot forge the old mtimes (touch -t)"
"${DC[@]}" cp "backup:/backups/$NEWEST" "$WORK/$NEWEST" >/dev/null 2>&1 \
    || die "docker compose cp failed pulling the artifact for the cloud plant"
"${DC[@]}" cp "backup:/backups/$NEWEST.sig" "$WORK/$NEWEST.sig" >/dev/null 2>&1 \
    || die "docker compose cp failed pulling the .sig for the cloud plant"
touch -t 202001010000 "$WORK/$NEWEST" "$WORK/$NEWEST.sig"
rclone copyto "$WORK/$NEWEST" "${CLOUD_PATH}/daily/$PLANTED" --no-traverse \
    || die "cannot plant the forged-old CLOUD object"
rclone copyto "$WORK/$NEWEST.sig" "${CLOUD_PATH}/daily/$PLANTED.sig" --no-traverse \
    || die "cannot plant the forged-old CLOUD .sig"
trigger_backup daily   # the retention pass rides the next daily-tier run
sidecar_sh "test ! -e \"/backups/$PLANTED\" && test ! -e \"/backups/$PLANTED.sig\"" \
    || die "forged-old LOCAL files were NOT purged by the daily retention pass"
rclone lsf "${CLOUD_PATH}/daily/" --no-traverse > "$WORK/cloud_after.txt" \
    || die "rclone lsf failed after the retention run"
if grep -qx "$PLANTED" "$WORK/cloud_after.txt" || grep -qx "$PLANTED.sig" "$WORK/cloud_after.txt"; then
    die "forged-old CLOUD objects were NOT purged by the cloud retention pass"
fi
echo "    forged-old local + cloud objects purged (7-day daily retention)"

# ═════════════════════════════════════════════════════════════════════════════
CURRENT_STEP="failure injection A: tampered signature refused"
step "$CURRENT_STEP"
NEWEST="$(newest_daily)"
[[ -n "$NEWEST" ]] || die "no daily artifact to clone for the tamper test"
TS="$(date +%Y%m%d_%H%M%S)"
TAMPERED="db_backup_manual_${TS}-tampered.sql.gz.gpg"   # manual prefix: never
# becomes the newest DAILY artifact (the guarded-restore step must keep using
# a good daily artifact)
sidecar_sh "cp \"/backups/$NEWEST\" \"/backups/$TAMPERED\"" \
    || die "cannot copy the artifact for tampering"
sidecar_sh "cp \"/backups/$NEWEST.sig\" \"/backups/$TAMPERED.sig\"" \
    || die "cannot copy the .sig for tampering"
SIG_SIZE="$(sidecar_sh "stat -c %s \"/backups/$TAMPERED.sig\"" | tr -d '\r\n')"
[[ "$SIG_SIZE" -gt 1 ]] || die "suspicious .sig size: $SIG_SIZE"
# flip ONE byte: overwrite the last sig byte with NUL (busybox dd, in-container)
sidecar_sh "dd if=/dev/zero of=\"/backups/$TAMPERED.sig\" bs=1 seek=$((SIG_SIZE - 1)) count=1 conv=notrunc 2>/dev/null" \
    || die "dd byte-flip failed"
rc=0; "${DC[@]}" exec -T backup /ops/backup/restore_drill.sh --source local --artifact "$TAMPERED" || rc=$?
[[ "$rc" -ne 0 ]] || die "drill ACCEPTED a tampered .sig (rc=0) — R-F3 violation"
fetch_state /backups/drill_state.json drill_state.json
jassert "$WORK/drill_state.json" "d.get('last_status') == 'failed'" "drill_state.last_status == failed (refusal)"
jassert "$WORK/drill_state.json" "'signature' in (d.get('last_error') or '').lower()" \
    "drill refusal message mentions the signature"
echo "    tampered .sig refused (rc=$rc, state=failed, signature error recorded)"

# ═════════════════════════════════════════════════════════════════════════════
CURRENT_STEP="failure injection B: unset GPG recipient fails closed"
step "$CURRENT_STEP"
# one-shot in-container run with the recipient EMPTY and the .env parser
# disabled (OPS_ENV=/dev/null is not a regular file) — env comes from the
# container: cloud stays ENABLED, so the R11 fail-closed gate must refuse
# loudly instead of silently skipping the authoritative target.
rc=0; sidecar_sh 'BACKUP_GPG_RECIPIENT= OPS_ENV=/dev/null bash /ops/backup/backup.sh --tier manual' || rc=$?
[[ "$rc" -ne 0 ]] || die "backup with an UNSET recipient exited 0 — R11 fail-closed gate did not fire"
fetch_state /backups/backup_state.json backup_state.json
jassert "$WORK/backup_state.json" "d.get('last_status') == 'failed'" \
    "backup_state.last_status == failed (unset recipient + cloud enabled)"
echo "    unset recipient failed loudly (rc=$rc, state=failed) — R11 fail-closed"

# ═════════════════════════════════════════════════════════════════════════════
CURRENT_STEP="metrics (prometheus + exporter)"
step "$CURRENT_STEP"
"${DC[@]}" exec -T prometheus wget -qO- \
    'http://localhost:9090/api/v1/query?query=backup_last_success_timestamp' \
    > "$WORK/prom_backup.json" || die "prometheus query failed (backup gauge)"
jassert "$WORK/prom_backup.json" \
    "d.get('status') == 'success' and d['data']['result'] and float(d['data']['result'][0]['value'][1]) > 0" \
    "backup_last_success_timestamp > 0 (state → metrics → prometheus chain)"
"${DC[@]}" exec -T prometheus wget -qO- \
    'http://localhost:9090/api/v1/query?query=up%7Bjob%3D%22postgres-exporter%22%7D' \
    > "$WORK/prom_up.json" || die "prometheus query failed (exporter up)"
jassert "$WORK/prom_up.json" \
    "d.get('status') == 'success' and d['data']['result'] and float(d['data']['result'][0]['value'][1]) == 1" \
    "postgres-exporter target UP"
echo "    backup_last_success_timestamp > 0 · postgres-exporter UP"

# ═════════════════════════════════════════════════════════════════════════════
CURRENT_STEP="guarded restore smoke (protocol v2)"
step "$CURRENT_STEP"
# happy path: the CI script plays the BOT side of the documented file protocol
# (write paused_ack after restore_cmd — Phase D, ADR-0019) and asserts the
# terminal phase. CI runs with RESTORE_RATE_LIMIT_MINUTES=0 (compose pin) so
# the two variants may run back-to-back.
guard_restore() { # guard_restore <artifact> <code> — echoes the terminal phase
    local artifact="$1" code="$2" waited=0 phase=""
    sidecar_sh 'rm -f /backup_cmds/restore_state.json' \
        || die "cannot clear a stale restore_state.json"
    sidecar_sh "printf '%s' '{\"admin_id\":0,\"artifact\":\"${artifact}\",\"code\":\"${code}\"}' > /backup_cmds/restore_cmd" \
        || die "cannot write restore_cmd (protocol write failed)"
    sidecar_sh "printf '%s' '{}' > /backup_cmds/paused_ack" \
        || die "cannot write paused_ack (protocol write failed)"
    while :; do
        phase="$(sidecar_sh "cat /backup_cmds/restore_state.json 2>/dev/null" \
            | python3 -c 'import json,sys
try:
    print(json.load(sys.stdin).get("phase", ""))
except Exception:
    print("")' 2>/dev/null || true)"
        case "$phase" in
            done|failed|rolled_back) break ;;
        esac
        (( waited += CI_POLL_INTERVAL ))
        (( waited > CI_RESTORE_TIMEOUT )) && die "restore_state.json never reached a terminal phase within ${CI_RESTORE_TIMEOUT}s (last: '${phase}')"
        sleep "$CI_POLL_INTERVAL"
    done
    echo "$phase"
}
GOOD="$(newest_daily)"
[[ -n "$GOOD" ]] || die "no daily artifact for the guarded restore"
CODE="$(printf '%s' "$GOOD" | grep -oE '[0-9]{8}' | head -1)"
[[ "$CODE" =~ ^[0-9]{8}$ ]] || die "cannot derive the YYYYMMDD code from $GOOD"
GOOD_PHASE="$(guard_restore "$GOOD" "$CODE")"
if [[ "$GOOD_PHASE" != "done" ]]; then
    RESTORE_FAILURE_STATE="$(sidecar_sh 'cat /backup_cmds/restore_state.json' 2>/dev/null || echo unavailable)"
    echo "    restore_state=${RESTORE_FAILURE_STATE:0:500}"
    echo "    recent backup sidecar diagnostics (last 80 lines):"
    sidecar_sh 'tail -n 80 /var/log/bot_backup.log' 2>/dev/null | tail -n 80 || true
    die "guarded restore happy path ended in phase '${GOOD_PHASE}' (expected done)"
fi
sidecar_sh 'cat /backup_cmds/restore_state.json' > "$WORK/restore_state.json" 2>/dev/null || true
jassert "$WORK/restore_state.json" "d.get('phase') == 'done'" "restore_state.json terminal phase done"
# corrupted variant: the tampered artifact from injection A — the protocol
# must close in a REFUSAL terminal phase (verify-before-decrypt → failed; a
# sanity-failure would present as rolled_back — both are terminal refusals).
TCODE="$(printf '%s' "$TAMPERED" | grep -oE '[0-9]{8}' | head -1)"
[[ "$TCODE" =~ ^[0-9]{8}$ ]] || die "cannot derive the code from $TAMPERED"
BAD_PHASE="$(guard_restore "$TAMPERED" "$TCODE")"
case "$BAD_PHASE" in
    failed|rolled_back) ;;
    *) die "corrupted-artifact restore ended in phase '${BAD_PHASE}' (expected failed|rolled_back)" ;;
esac
echo "    guarded restore: happy=$GOOD_PHASE · corrupted=$BAD_PHASE (terminal refusal)"

# ═════════════════════════════════════════════════════════════════════════════
CURRENT_STEP="log scan (zero unresolved ERROR)"
step "$CURRENT_STEP"
# Known-benign allowlist — see the header: ships EMPTY by intent; entries
# require a documented justification in docs/phases/V4_EXECUTION_LOG.md.
LOG_ALLOWLIST=(
    # (none yet — the first evidenced GitHub run decides)
)
"${DC[@]}" logs --no-color > "$WORK/compose.log" 2>&1 || true
python3 - "$WORK/compose.log" "$CURRENT_STEP" "${LOG_ALLOWLIST[@]}" <<'PYEOF'
import re, sys
log_path, step_name, allowlist = sys.argv[1], sys.argv[2], sys.argv[3:]
with open(log_path, encoding="utf-8", errors="replace") as fh:
    lines = fh.readlines()
bad = []
for line in lines:
    if not re.search(r"\bERROR\b", line):
        continue
    if any(re.search(pat, line) for pat in allowlist):
        continue
    bad.append(line.rstrip())
if bad:
    print(f"STAGING-FAIL [{step_name}]: {len(bad)} unresolved ERROR line(s) in `docker compose logs`:")
    for line in bad[:20]:
        print(f"  {line[:240]}")
    sys.exit(1)
print(f"    scanned {len(lines)} log lines — 0 unresolved ERROR")
PYEOF

# ═════════════════════════════════════════════════════════════════════════════
echo ""
echo "STAGING RUN: ALL 10 STEPS GREEN"
