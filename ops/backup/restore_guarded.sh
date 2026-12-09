#!/usr/bin/env bash
# ops/backup/restore_guarded.sh — [Phase D / ADR-0019] guarded in-bot restore.
#
# Invoked by backup_trigger_poll.sh when a restore_cmd file is consumed.
# Implements the closed-loop protocol that makes every restore REVERSIBLE
# BY CONSTRUCTION:
#
#   1. write restore_state.json phase "received"
#   2. wait ≤ 90 s for /backup_cmds/paused_ack (the bot sets store
#      MAINTENANCE then writes the ack). Timeout → state "failed" + alert
#      + remove the cmd (DB UNTOUCHED — safe direction; R-D3).
#   3. safety backup: backup.sh --tier manual --triggered-by restore:<id>
#      → both targets (Telegram + cloud, like any backup). Failure →
#      state "failed" + alert (DB UNTOUCHED). R-D2: a restore without
#      a completed safety backup NEVER proceeds.
#   4. restore.sh --guarded <artifact>: signature verify BEFORE decrypt
#      (R11), decrypt-to-pipe (no plaintext on disk), restore.
#   5. sanity SQL: 14 ORM tables present in information_schema;
#      schema_migrations contains the latest applied version recorded
#      pre-restore; users ≥ 1; settings non-empty.
#   6. sanity PASS → state "done" + ack + Telegram success card;
#      sanity FAIL → AUTO-ROLLBACK: guarded-restore the just-created
#      safety artifact → re-verify → state "rolled_back" + CRITICAL alert.
#
# All state writes atomic (tmp+mv), 0600, secret-free, with phase
# timestamps. R11/R12/R13 untouched: the bot never executes SQL, never
# decrypts, never touches GPG material — only the sidecar (this script
# + restore.sh + backup.sh) does.
#
# Anti-recursion: when the rollback re-invokes restore.sh --guarded against
# the safety artifact, the env flag RESTORE_ROLLBACK=1 is exported so a
# sanity failure during rollback does NOT trigger another rollback (it
# would be infinite). A rollback sanity failure → state "failed" + CRITICAL
# alert + the operator runbook pointer (manual recovery).
#
# Inputs (env, set by the poller):
#   RESTORE_ADMIN_ID    — digits only (validated upstream)
#   RESTORE_ARTIFACT    — basename matching ^db_backup_[a-z]+_...sql.gz.gpg$
#   RESTORE_CODE        — YYYYMMDD (8 digits; validated upstream)
#   RESTORE_STATE_FILE  — /backup_cmds/restore_state.json
#   RESTORE_CMD_FILE    — /backup_cmds/restore_cmd (consumed by the poller)
#   PAUSED_ACK_FILE     — /backup_cmds/paused_ack
#
# Exit codes: 0 = done (sanity ok) | rolled_back (rollback succeeded);
#             1 = failed (any safe-direction abort). The poller records the
#             outcome in restore_state.json regardless of exit code.
set -uo pipefail
umask 077

ENV_FILE="${OPS_ENV:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/.env}"
BACKUP_LOG="${BACKUP_LOG:-/var/log/bot_backup.log}"
log() { echo "[$(date '+%Y-%m-%dT%H:%M:%SZ')] $*" | tee -a "$BACKUP_LOG" 2>/dev/null || echo "[$(date '+%Y-%m-%dT%H:%M:%SZ')] $*"; }

if [[ -f "$ENV_FILE" ]]; then
    while IFS= read -r line || [[ -n "$line" ]]; do
        [[ "$line" =~ ^[[:space:]]*# ]] && continue
        [[ -z "${line// }"           ]] && continue
        key="${line%%=*}"
        value="${line#*=}"
        if   [[ "$value" =~ ^\"(.*)\"$ ]]; then value="${BASH_REMATCH[1]}"
        elif [[ "$value" =~ ^\'(.*)\'$ ]]; then value="${BASH_REMATCH[1]}"
        fi
        [[ "$key" =~ ^[A-Z_][A-Z0-9_]*$ ]] && export "$key=$value"
    done < "$ENV_FILE"
fi
GPG_HOMEDIR="${BACKUP_GPG_HOME:-$HOME/.gnupg}"
export PGPASSWORD="${POSTGRES_PASSWORD:-}"

# ── [PHASE_7 / FLEET_MODE] CLI seam — عقد backends.py الموثق ────────────────
# restore_guarded.sh --deployment <id> --backup <backup_id> [ --admin <id> ]
# يستوعب نداء botctl restore (الرايات تتقدم على متغيرات البيئة القائمة).
# ملاحظة معمارية موثقة (PHASE_7): مراسم المصافحة (paused_ack عبر
# /backup_cmds) تتطلب تحميل cmds-volume للبوت — ليس مفعّلاً بعد في overlay
# الأسطول؛ لذا على الصندوق تنتهي هذه المراسم بالاتجاه الآمن (مهلة 90 ثانية
# ثم إجهاض بلا لمس القاعدة) حتى يُفعَّل في PHASE_8. الدليل المعتمد لـPHASE_7
# هو الدريل اليدوي (المهمة 17.2) + botctl backup --verify.
_FLEET_TENANT_ID_CLI=""
PREV_ARG=""
for _arg in "$@"; do
    case "$_arg" in
        --deployment)    : ;;
        --deployment=*)  _FLEET_TENANT_ID_CLI="${_arg#*=}" ;;
        --backup)        : ;;
        --backup=*)      RESTORE_ARTIFACT="${_arg#*=}" ;;
        --admin)         : ;;
        --admin=*)       RESTORE_ADMIN_ID="${_arg#*=}" ;;
    esac
    case "$PREV_ARG" in
        --deployment)    _FLEET_TENANT_ID_CLI="$_arg" ;;
        --backup)        RESTORE_ARTIFACT="$_arg" ;;
        --admin)         RESTORE_ADMIN_ID="$_arg" ;;
    esac
    PREV_ARG="$_arg"
done
if [[ -n "$_FLEET_TENANT_ID_CLI" ]]; then
    export FLEET_MODE="true"
    export FLEET_TENANT_ID="$_FLEET_TENANT_ID_CLI"
fi
if [[ "${FLEET_MODE:-}" == "true" ]]; then
    _fleet_loader="$(dirname "${BASH_SOURCE[0]}")/../fleet/fleet_env_loader.sh"
    [[ -f "$_fleet_loader" ]] || _fleet_loader="/ops/fleet/fleet_env_loader.sh"
    # shellcheck disable=SC1090
    source "$_fleet_loader"
fi

# ── inputs (with safe defaults so the script never runs undefined) ──────────
ADMIN_ID="${RESTORE_ADMIN_ID:-0}"
ARTIFACT="${RESTORE_ARTIFACT:-}"
CODE="${RESTORE_CODE:-}"
STATE_FILE="${RESTORE_STATE_FILE:-/backup_cmds/restore_state.json}"
PAUSED_ACK_FILE="${PAUSED_ACK_FILE:-/backup_cmds/paused_ack}"
BACKUP_DIR="${BACKUP_DIR:-/backups}"
# [phase-0.T0.4] unified /ops tree mount — scripts live under /ops/backup/.
BACKUP_SCRIPT="${BACKUP_SCRIPT:-/ops/backup/backup.sh}"
RESTORE_SCRIPT="${RESTORE_SCRIPT:-/ops/backup/restore.sh}"
PAUSE_TIMEOUT_S="${RESTORE_PAUSE_TIMEOUT_S:-90}"

# ── state-writer (atomic, secret-free, 0600) ─────────────────────────────────
write_state() {
    # write_state <phase> [reason] [extra_fields_json]
    local phase="$1"
    local reason="$2"
    local extra="${3:-}"
    local reason_clean
    reason_clean="$(printf '%s' "$reason" | tr -d '"{}[]' | tr '\n\r' '  ' | cut -c1-200)"
    local ts
    ts="$(date -u +'%Y-%m-%dT%H:%M:%SZ')"
    local json="{\"phase\":\"${phase}\",\"ts\":\"${ts}\""
    [[ -n "$reason_clean" ]] && json="${json},\"reason\":\"${reason_clean}\""
    json="${json},\"admin_id\":${ADMIN_ID},\"artifact\":\"${ARTIFACT}\""
    [[ -n "$extra" ]] && json="${json},${extra}"
    json="${json}}"
    local tmp="${STATE_FILE}.tmp.$$"
    if printf '%s\n' "$json" > "$tmp" 2>/dev/null; then
        mv -f "$tmp" "$STATE_FILE"
        # [fix-20261118 cross-visibility] watchdog البوت يقرأ حالة الاستعادة
        chmod 640 "$STATE_FILE" 2>/dev/null || true
    else
        rm -f "$tmp"
        log "⚠️  [restore-guarded] could not write state ${STATE_FILE}."
    fi
}

send_alert() {
    # send_alert <message>  — Telegram + log (no-op without token/channel).
    local msg="$1"
    local token="${BOT_TOKEN:-}"
    local channel="${ADMIN_REPORT_CHANNEL_ID:-}"
    log "🚨 [restore-guarded] ${msg}"
    [[ -z "$token" || -z "$channel" ]] && return 0
    # [phase-0.T0.2] path-style call — token in URL, no Authorization header.
    curl -s -o /dev/null --max-time 30 \
        -d "chat_id=${channel}" \
        -d "parse_mode=HTML" \
        --data-urlencode "text=${msg}" \
        "https://api.telegram.org/bot${token}/sendMessage" || true
}

send_success_card() {
    # send_success_card — final "done" Telegram card (admin report channel).
    local token="${BOT_TOKEN:-}"
    local channel="${ADMIN_REPORT_CHANNEL_ID:-}"
    local card
    card="$(cat <<EOF
✅ <b>Guarded restore completed</b> | استعادة مُتحَصِّنة ناجحة
📦 Artifact: <code>${ARTIFACT}</code>
👤 Admin: <code>${ADMIN_ID}</code>
🕐 $(date -u +'%Y-%m-%d %H:%M UTC')
━━━━━━━━━━━━━━━━━━━━━
✅ Safety backup created + uploaded (both targets)
✅ Signature verified (R11: BEFORE decrypt)
✅ Sanity checks passed (14 tables · schema_migrations · users ≥ 1 · settings)
EOF
)"
    [[ -z "$token" || -z "$channel" ]] && return 0
    # [phase-0.T0.2] path-style call — token in URL, no Authorization header.
    curl -s -o /dev/null --max-time 30 \
        -d "chat_id=${channel}" \
        -d "parse_mode=HTML" \
        --data-urlencode "text=${card}" \
        "https://api.telegram.org/bot${token}/sendMessage" || true
}

# ── record the latest applied migration version BEFORE restore ───────────────
# The sanity check asserts this version is still the latest in schema_migrations
# after restore (a restore must not regress migrations).
DB_NAME="${POSTGRES_DB:-telegram_shop}"
DB_USER="${POSTGRES_USER:-postgres}"
DB_CONTAINER="${POSTGRES_CONTAINER:-telegram_shop_db2}"

# ── [FIX 20261118-R1] وضع الاستعادة: docker-exec أم direct عبر الشبكة ──────
# نفس إصلاح restore.sh: فحوصات sanity كانت تستخدم docker exec حصراً — وهو غير
# موجود داخل حاوية الـ sidecar (لا CLI ولا socket) فكانت كل استعادة من اللوحة
# تفشل. الكشف التلقائي نفسه: exec على المضيف، direct داخل الحاوية.
RESTORE_MODE="${RESTORE_MODE:-auto}"
DB_HOST="${POSTGRES_HOST:-localhost}"
DB_PORT="${POSTGRES_PORT:-5432}"

detect_restore_mode() {
    if [[ "$RESTORE_MODE" == "direct" || "$RESTORE_MODE" == "exec" ]]; then
        return 0
    fi
    if command -v docker >/dev/null 2>&1 && docker ps >/dev/null 2>&1; then
        RESTORE_MODE="exec"
    else
        RESTORE_MODE="direct"
    fi
}

_psql_run() {
    # استدعاء psql في الوضع النشط (exec أو direct) — أعلام psql تُمرَّر كما هي.
    if [[ "$RESTORE_MODE" == "exec" ]]; then
        docker exec -i "$DB_CONTAINER" psql -U "$DB_USER" -d "$DB_NAME" "$@"
    else
        psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" "$@"
    fi
}

detect_restore_mode

get_latest_migration_version() {
    # Prints the latest version string from schema_migrations, or "" if the
    # table is absent (e.g. fresh DB before any migration). Never raises.
    local migrations_table
    migrations_table="$(_psql_run -t -A \
        -c "SELECT to_regclass('public.schema_migrations') IS NOT NULL" 2>/dev/null \
        | tr -d '[:space:]' || true)"
    [[ "$migrations_table" == "t" ]] || return 0
    _psql_run -t -A \
        -c "SELECT version FROM public.schema_migrations ORDER BY version DESC LIMIT 1" 2>/dev/null \
        | tr -d '[:space:]' || true
}

# ── sanity SQL (R-D3 / Appendix D) ───────────────────────────────────────────
# Returns 0 if ALL four checks pass, 1 otherwise. Reason text printed to stderr.
run_sanity_checks() {
    local pre_version="$1"
    local fail_reason=""

    # 1. 14 ORM tables present in information_schema (public BASE TABLES).
    #    + schema_migrations → live count is 14 or 15.
    local live_tables
    live_tables="$(_psql_run -t -A \
        -c "SELECT count(*) FROM information_schema.tables \
            WHERE table_schema = 'public' AND table_type = 'BASE TABLE'" 2>/dev/null \
        | tr -d '[:space:]' || echo 0)"
    if ! [[ "$live_tables" =~ ^[0-9]+$ ]]; then live_tables=0; fi
    # Expected: 14 ORM tables + schema_migrations = 15. Allow 14 (pre-migration
    # fresh state) — the restore itself doesn't apply migrations. Anything < 14
    # or wildly different is a sanity failure.
    if (( live_tables < 14 )); then
        fail_reason="sanity FAIL: only ${live_tables} tables in information_schema (expected ≥ 14)"
        echo "$fail_reason" >&2
        return 1
    fi

    # 2. schema_migrations contains the latest applied version recorded
    #    pre-restore (no migration regression).
    if [[ -n "$pre_version" ]]; then
        local post_version
        post_version="$(get_latest_migration_version)"
        if [[ "$post_version" != "$pre_version" ]]; then
            fail_reason="sanity FAIL: schema_migrations latest version regressed (pre=${pre_version}, post=${post_version})"
            echo "$fail_reason" >&2
            return 1
        fi
    fi

    # 3. users ≥ 1
    local users_count
    users_count="$(_psql_run -t -A \
        -c "SELECT count(*) FROM users" 2>/dev/null \
        | tr -d '[:space:]' || echo 0)"
    if ! [[ "$users_count" =~ ^[0-9]+$ ]]; then users_count=0; fi
    if (( users_count < 1 )); then
        fail_reason="sanity FAIL: users count = ${users_count} (expected ≥ 1)"
        echo "$fail_reason" >&2
        return 1
    fi

    # 4. settings non-empty
    local settings_count
    settings_count="$(_psql_run -t -A \
        -c "SELECT count(*) FROM settings" 2>/dev/null \
        | tr -d '[:space:]' || echo 0)"
    if ! [[ "$settings_count" =~ ^[0-9]+$ ]]; then settings_count=0; fi
    if (( settings_count < 1 )); then
        fail_reason="sanity FAIL: settings count = ${settings_count} (expected ≥ 1)"
        echo "$fail_reason" >&2
        return 1
    fi

    return 0
}

# ════════════════════════════════════════════════════════════════════════════
# Protocol execution
# ════════════════════════════════════════════════════════════════════════════

if [[ -z "$ARTIFACT" ]]; then
    write_state "failed" "no artifact supplied"
    send_alert "🚨 [RESTORE] aborted: no artifact supplied (env RESTORE_ARTIFACT unset)."
    exit 1
fi

ARTIFACT_PATH="${BACKUP_DIR}/${ARTIFACT}"
if [[ ! -f "$ARTIFACT_PATH" ]]; then
    write_state "failed" "artifact not found: ${ARTIFACT}"
    send_alert "🚨 [RESTORE] aborted: artifact ${ARTIFACT} not found on /backups."
    exit 1
fi

# ── phase: received ─────────────────────────────────────────────────────────
write_state "received" ""
log "🔵 [restore-guarded] received restore request (admin=${ADMIN_ID}, artifact=${ARTIFACT}, code=${CODE})."

# ── phase: wait for paused_ack (≤ 90 s) ──────────────────────────────────────
# The bot must set StoreMode.MAINTENANCE then write paused_ack. Timeout →
# safe abort (DB untouched). R-D3.
PAUSE_DEADLINE=$(( $(date +%s) + PAUSE_TIMEOUT_S ))
ack_seen=""
while (( $(date +%s) < PAUSE_DEADLINE )); do
    if [[ -f "$PAUSED_ACK_FILE" ]]; then
        ack_seen="yes"
        break
    fi
    sleep 2
done
if [[ -z "$ack_seen" ]]; then
    write_state "failed" "pause handshake timeout (no paused_ack within ${PAUSE_TIMEOUT_S}s)"
    send_alert "🚨 [RESTORE] aborted: pause handshake timeout — bot did not write paused_ack within ${PAUSE_TIMEOUT_S}s (admin=${ADMIN_ID}, artifact=${ARTIFACT}). DB UNTOUCHED."
    # Remove the cmd so the next poll cycle doesn't re-trigger.
    rm -f "$RESTORE_CMD_FILE" "$PAUSED_ACK_FILE"
    exit 1
fi
write_state "paused" ""
log "🟡 [restore-guarded] paused_ack received — store in MAINTENANCE."

# ── phase: safety backup (R-D2 — UNCONDITIONAL) ─────────────────────────────
# backup.sh --tier manual --triggered-by restore:<admin_id>. The backup
# script uploads to BOTH targets (Telegram + cloud) per the v6 status matrix.
# Failure → abort (DB untouched). The safety artifact's basename is captured
# from backup_state.json so the rollback path knows what to restore.
SAFETY_ARTIFACT=""
if ! bash "$BACKUP_SCRIPT" --tier manual --triggered-by "restore:${ADMIN_ID}" 2>&1; then
    write_state "failed" "safety backup failed (backup.sh exit non-zero)"
    send_alert "🚨 [RESTORE] aborted: safety backup FAILED (admin=${ADMIN_ID}, artifact=${ARTIFACT}). DB UNTOUCHED. Check sidecar logs."
    rm -f "$PAUSED_ACK_FILE"
    exit 1
fi
# Read the safety artifact basename from backup_state.json (canonical writer).
STATE_BACKUP="${BACKUP_DIR}/backup_state.json"
if [[ -f "$STATE_BACKUP" ]]; then
    SAFETY_ARTIFACT="$(grep -o '"last_artifact":"[^"]*"' "$STATE_BACKUP" 2>/dev/null | head -1 | cut -d'"' -f4)"
fi
if [[ -z "$SAFETY_ARTIFACT" ]]; then
    write_state "failed" "safety backup completed but last_artifact missing from backup_state.json"
    send_alert "🚨 [RESTORE] aborted: safety backup completed but artifact name missing from state. DB UNTOUCHED."
    rm -f "$PAUSED_ACK_FILE"
    exit 1
fi
write_state "safety_backup_done" "" "\"safety_artifact\":\"${SAFETY_ARTIFACT}\""
log "🟢 [restore-guarded] safety backup created: ${SAFETY_ARTIFACT}"

# ── phase: verifying (signature BEFORE decrypt — R11) ────────────────────────
write_state "verifying" ""
SIGNATURE_FILE="${ARTIFACT_PATH}.sig"
if [[ ! -f "$SIGNATURE_FILE" ]]; then
    write_state "failed" "signature file missing for ${ARTIFACT} — R11 violation"
    send_alert "🚨 [RESTORE] aborted: signature file missing for ${ARTIFACT} (R11: unsigned artifact refused). DB UNTOUCHED."
    rm -f "$PAUSED_ACK_FILE"
    exit 1
fi
if ! gpg --homedir "$GPG_HOMEDIR" --verify "$SIGNATURE_FILE" "$ARTIFACT_PATH" >/dev/null 2>&1; then
    write_state "failed" "GPG signature verification FAILED for ${ARTIFACT}"
    send_alert "🚨 [RESTORE] aborted: GPG signature verification FAILED for ${ARTIFACT}. DB UNTOUCHED. Possible tampering."
    rm -f "$PAUSED_ACK_FILE"
    exit 1
fi
log "✅ [restore-guarded] signature verified."

# ── record pre-restore latest migration version ─────────────────────────────
PRE_MIGRATION_VERSION="$(get_latest_migration_version)"
log "ℹ️  [restore-guarded] pre-restore latest migration: ${PRE_MIGRATION_VERSION:-<none>}"

# ── phase: restoring ────────────────────────────────────────────────────────
write_state "restoring" ""
# restore.sh --guarded: signature already verified above; --guarded tells
# restore.sh to skip its own interactive CONFIRM prompt (the typed code is
# the equivalent here) and to NOT re-run the docker-exec container check
# redundantly. The --guarded flag also disables the operator CONFIRM read
# (R-D4: typed code at the bot side replaces the host CONFIRM).
if ! bash "$RESTORE_SCRIPT" --guarded "$ARTIFACT_PATH" 2>&1; then
    write_state "failed" "restore.sh --guarded exited non-zero (decrypt or psql failure)"
    send_alert "🚨 [RESTORE] FAILED during restore execution (admin=${ADMIN_ID}, artifact=${ARTIFACT}). DB may be in a partial state — INITIATE ROLLBACK via runbook if restore_state stays 'failed'."
    rm -f "$PAUSED_ACK_FILE"
    exit 1
fi
log "🟢 [restore-guarded] restore pipeline completed."

# ── phase: sanity ───────────────────────────────────────────────────────────
write_state "sanity" ""
SANITY_ERR=""
if ! SANITY_ERR="$(run_sanity_checks "$PRE_MIGRATION_VERSION" 2>&1 >/dev/null)"; then
    # sanity failed → AUTO-ROLLBACK (unless we are ALREADY in a rollback)
    if [[ "${RESTORE_ROLLBACK:-0}" == "1" ]]; then
        write_state "failed" "rollback sanity also failed: ${SANITY_ERR}"
        send_alert "🚨 [RESTORE] CRITICAL: rollback restore succeeded BUT sanity also failed (artifact=${SAFETY_ARTIFACT}). DB is in an UNKNOWN state. Manual recovery required — see docs/runbooks/restore-from-telegram.md. Reason: ${SANITY_ERR}"
        rm -f "$PAUSED_ACK_FILE"
        exit 1
    fi
    log "🚨 [restore-guarded] sanity FAILED — initiating auto-rollback to ${SAFETY_ARTIFACT}. Reason: ${SANITY_ERR}"
    write_state "rolled_back" "sanity failed; auto-rollback initiated" "\"rollback_artifact\":\"${SAFETY_ARTIFACT}\",\"sanity_error\":\"${SANITY_ERR}\""

    # Auto-rollback: re-invoke the guarded restore path against the safety
    # artifact, with RESTORE_ROLLBACK=1 to prevent recursion.
    SAFETY_ARTIFACT_PATH="${BACKUP_DIR}/${SAFETY_ARTIFACT}"
    SAFETY_SIG="${SAFETY_ARTIFACT_PATH}.sig"
    if [[ ! -f "$SAFETY_ARTIFACT_PATH" || ! -f "$SAFETY_SIG" ]]; then
        write_state "failed" "rollback aborted: safety artifact or its .sig missing"
        send_alert "🚨 [RESTORE] CRITICAL: rollback aborted — safety artifact ${SAFETY_ARTIFACT} or its .sig missing. Manual recovery required."
        rm -f "$PAUSED_ACK_FILE"
        exit 1
    fi
    # Re-verify the safety signature (R11 still holds during rollback).
    if ! gpg --homedir "$GPG_HOMEDIR" --verify "$SAFETY_SIG" "$SAFETY_ARTIFACT_PATH" >/dev/null 2>&1; then
        write_state "failed" "rollback aborted: safety artifact signature verification FAILED"
        send_alert "🚨 [RESTORE] CRITICAL: rollback aborted — safety artifact signature verification FAILED. Manual recovery required."
        rm -f "$PAUSED_ACK_FILE"
        exit 1
    fi
    # Re-run the restore with the safety artifact (no second safety backup —
    # we are already in a rollback; the operator must intervene if this fails).
    if ! RESTORE_ROLLBACK=1 bash "$RESTORE_SCRIPT" --guarded "$SAFETY_ARTIFACT_PATH" 2>&1; then
        write_state "failed" "rollback restore.sh --guarded exited non-zero"
        send_alert "🚨 [RESTORE] CRITICAL: rollback restore.sh failed (artifact=${SAFETY_ARTIFACT}). DB in UNKNOWN state — manual recovery required."
        rm -f "$PAUSED_ACK_FILE"
        exit 1
    fi
    # Rollback sanity (no recursion): if this fails, surface CRITICAL.
    POST_ROLLBACK_VERSION="$(get_latest_migration_version)"
    if ! run_sanity_checks "$POST_ROLLBACK_VERSION" 2>/dev/null; then
        write_state "failed" "rollback sanity FAILED — DB in unknown state"
        send_alert "🚨 [RESTORE] CRITICAL: rollback completed but sanity FAILED. DB in UNKNOWN state — manual recovery required (artifact=${SAFETY_ARTIFACT})."
        rm -f "$PAUSED_ACK_FILE"
        exit 1
    fi
    # Rollback succeeded — DB is back to the safety backup state.
    write_state "rolled_back" "auto-rollback to ${SAFETY_ARTIFACT} succeeded; sanity OK"
    send_alert "🚨 [RESTORE] CRITICAL: original restore sanity FAILED → auto-rollback to safety backup ${SAFETY_ARTIFACT} succeeded. Original artifact ${ARTIFACT} is suspect — investigate. DB is back to pre-restore state. (admin=${ADMIN_ID})"
    rm -f "$PAUSED_ACK_FILE"
    exit 1  # rolled_back is still a non-zero exit — the original restore failed
fi

# ── phase: done ─────────────────────────────────────────────────────────────
write_state "done" ""
log "✅ [restore-guarded] all phases complete — sanity OK."
send_success_card
rm -f "$PAUSED_ACK_FILE"
exit 0
