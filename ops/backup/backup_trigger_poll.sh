#!/usr/bin/env bash
# ops/backup/backup_trigger_poll.sh — [Phase C / PLAN_V3 §Step C.2]
# [V4 Phase B] relocated scripts/backup_trigger_poll.sh → ops/backup/
# backup_trigger_poll.sh (git mv; OPS_ENV seam + path references only).
# [V4 Phase D / ADR-0019] protocol v2: the poller now consumes THREE
# command files on the same backup_cmds volume (all data-only JSON,
# parsed with the same restrictive-grep discipline — never eval'd):
#   1. trigger_backup  → backup.sh  --tier manual            (v3, unchanged)
#   2. restore_cmd     → restore_guarded.sh <artifact>      (NEW, Phase D)
#   3. verify_cmd      → signature-only preflight check     (NEW, Phase D)
# Trigger-file protocol: the bot (admin panel, Phase E) writes a DATA-ONLY
# JSON file on the tiny backup_cmds volume; this poller — running every
# minute on the sidecar (ops/backup/cron/backup.crontab) — consumes it,
# invokes backup.sh as a manual tier run, and writes the ack file.
#
# SECURITY (R11/R-C2 / R-D1): the trigger file content is read as DATA
# ONLY — never eval'd, never sourced, never executed. We extract exactly
# the fields with restrictive character-class greps (digits; the closed
# tier whitelist; the artifact charset pattern ^db_backup_[a-z]+_...sql.gz.gpg$;
# YYYYMMDD digits) and everything else in the file is ignored.
#
# Protocol (v2):
#   /backup_cmds/trigger_backup  ← bot writes {"admin_id":123,"tier":"manual"}
#   /backup_cmds/trigger_done    ← poller writes outcome JSON (atomic), then
#                                   removes the trigger file.
#   /backup_cmds/restore_cmd     ← bot writes {"admin_id":123,
#                                   "artifact":"db_backup_daily_...sql.gz.gpg",
#                                   "code":"20260915"} (Phase D, ADR-0019)
#   /backup_cmds/paused_ack      ← bot writes {} after setting MAINTENANCE
#                                   (the sidecar waits ≤ 90 s for this)
#   /backup_cmds/restore_state.json ← sidecar writes the machine-readable
#                                   phase state (atomic, secret-free):
#                                   received|paused|safety_backup_done|
#                                   verifying|restoring|sanity|done|failed|
#                                   rolled_back|rate_limited
#   /backup_cmds/verify_cmd      ← bot writes {"admin_id":123,"artifact":"..."}
#                                   for a signature-only preflight check
#   /backup_cmds/verify_done     ← poller writes {"ok":true/false,"reason":...}
set -uo pipefail

# Files created by this script (ack file) must be 600.
umask 077

# [Phase B / PLAN_V4 §Step B.2] OPS_ENV seam: an explicit OPS_ENV wins; the
# default resolves to the repo-root .env — two levels above ops/backup/ —
# byte-identical to the pre-move scripts/ default.
ENV_FILE="${OPS_ENV:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/.env}"
BACKUP_LOG="${BACKUP_LOG:-/var/log/bot_backup.log}"

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" | tee -a "$BACKUP_LOG" 2>/dev/null || echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*"; }

# Same safe .env parser as backup.sh (values containing '=' supported).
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

TRIGGER_DIR="${TRIGGER_DIR:-/backup_cmds}"
# [phase-0.T0.4] the whole ./ops tree is mounted at /ops (unified mount):
# backup.sh, restore_guarded.sh, and restore.sh all live under /ops/backup/.
# Previously the nested ./ops/backup:/ops:ro mount placed them at /ops/*.
BACKUP_SCRIPT="${BACKUP_SCRIPT:-/ops/backup/backup.sh}"
# [Phase D / ADR-0019] the guarded-restore driver (state machine + safety
# backup + sanity + rollback). Lives next to backup.sh under /ops/backup/.
RESTORE_GUARDED_SCRIPT="${RESTORE_GUARDED_SCRIPT:-/ops/backup/restore_guarded.sh}"
# restore.sh (used for the verify-only preflight — signature check alone).
RESTORE_SCRIPT="${RESTORE_SCRIPT:-/ops/backup/restore.sh}"
TRIGGER_FILE="${TRIGGER_DIR}/trigger_backup"
DONE_FILE="${TRIGGER_DIR}/trigger_done"
# [Phase D] restore protocol files on the same volume.
RESTORE_CMD_FILE="${TRIGGER_DIR}/restore_cmd"
PAUSED_ACK_FILE="${TRIGGER_DIR}/paused_ack"
RESTORE_STATE_FILE="${TRIGGER_DIR}/restore_state.json"
VERIFY_CMD_FILE="${TRIGGER_DIR}/verify_cmd"
VERIFY_DONE_FILE="${TRIGGER_DIR}/verify_done"
# [Phase D] rate-limit state: a sentinel file whose mtime records the
# last consumed restore_cmd. Default 10 min (RESTORE_RATE_LIMIT_MINUTES).
RESTORE_RATE_LIMIT_MINUTES="${RESTORE_RATE_LIMIT_MINUTES:-10}"
RESTORE_LAST_RUN_FILE="${TRIGGER_DIR}/.restore_last_run"

# ── [Phase D] verify_cmd preflight (signature-only check) ────────────────────
# Consumed BEFORE the trigger_backup branch so a preflight in flight doesn't
# get blocked by a queued backup. Reads only the artifact's .sig + .gpg — no
# DB touch, no decrypt (R11: verify BEFORE decrypt).
handle_verify_cmd() {
    if [[ ! -f "$VERIFY_CMD_FILE" ]]; then
        return 0
    fi
    log "🔵 [trigger-poll] verify_cmd detected — signature preflight (as DATA only)."
    local payload admin_id artifact artifact_basename artifact_path sig_path
    payload="$(cat "$VERIFY_CMD_FILE" 2>/dev/null || true)"
    admin_id="$(printf '%s' "$payload" | grep -o '"admin_id"[[:space:]]*:[[:space:]]*[0-9]\{1,15\}' | grep -o '[0-9]\{1,15\}$' || true)"
    artifact="$(printf '%s' "$payload" | grep -o '"artifact"[[:space:]]*:[[:space:]]*"[^"]*"' | sed 's/.*"\([^"]*\)"$/\1/' || true)"
    if ! [[ "$admin_id" =~ ^[0-9]{1,15}$ ]]; then
        admin_id="0"
        log "⚠️  [trigger-poll] verify_cmd admin_id missing/invalid — defaulting to 0."
    fi
    # Restrictive artifact pattern: basename only; reject any '/', '..', shell
    # metachar. The closed charset mirrors the contract.
    if ! [[ "$artifact" =~ ^db_backup_[a-z]+_[0-9A-Za-zTZ._-]+\.sql\.gz\.gpg$ ]]; then
        log "⚠️  [trigger-poll] verify_cmd artifact rejected (invalid pattern): ${artifact}"
        _write_verify_done "false" "invalid artifact pattern" "$admin_id"
        rm -f "$VERIFY_CMD_FILE"
        return 0
    fi
    artifact_basename="$artifact"
    artifact_path="${BACKUP_DIR:-/backups}/${artifact_basename}"
    sig_path="${artifact_path}.sig"
    local vok="false" vreason=""
    if [[ ! -f "$artifact_path" ]]; then
        vreason="artifact file missing on /backups"
    elif [[ ! -f "$sig_path" ]]; then
        vreason="signature file missing (.sig) — unsigned artifact"
    else
        if gpg --homedir "$GPG_HOMEDIR" --verify "$sig_path" "$artifact_path" >/dev/null 2>&1; then
            vok="true"
            vreason="signature verified"
        else
            vreason="GPG signature verification FAILED"
        fi
    fi
    _write_verify_done "$vok" "$vreason" "$admin_id"
    rm -f "$VERIFY_CMD_FILE"
    log "✅ [trigger-poll] verify_cmd done — ok=${vok} reason=${vreason}"
}

_write_verify_done() {
    # _write_verify_done <ok> <reason> <admin_id>  → atomic JSON, 0600.
    local ok="$1" reason="$2" admin_id="$3"
    local ts="$(date -u +'%Y-%m-%dT%H:%M:%SZ')"
    # sanitize reason to safe charset (no quotes/braces/newlines)
    reason="$(printf '%s' "$reason" | tr -d '"{}[]' | tr '\n\r' '  ' | cut -c1-200)"
    local ack="{\"ok\":${ok},\"reason\":\"${reason}\",\"admin_id\":${admin_id},\"ts\":\"${ts}\"}"
    local tmp="${VERIFY_DONE_FILE}.tmp.$$"
    if printf '%s\n' "$ack" > "$tmp" 2>/dev/null; then
        mv -f "$tmp" "$VERIFY_DONE_FILE"
        # [fix-20261118 cross-visibility] البوت يقرأ الإشعار (setgid يضمن زمرة 2999)
        chmod 640 "$VERIFY_DONE_FILE" 2>/dev/null || true
    else
        rm -f "$tmp"
        log "⚠️  [trigger-poll] could not write verify_done ack."
    fi
}

# ── [Phase D] restore_cmd → restore_guarded.sh (with rate limit) ─────────────
handle_restore_cmd() {
    if [[ ! -f "$RESTORE_CMD_FILE" ]]; then
        return 0
    fi
    log "🔵 [trigger-poll] restore_cmd detected — guarded restore (as DATA only)."
    local payload admin_id artifact code
    payload="$(cat "$RESTORE_CMD_FILE" 2>/dev/null || true)"
    admin_id="$(printf '%s' "$payload" | grep -o '"admin_id"[[:space:]]*:[[:space:]]*[0-9]\{1,15\}' | grep -o '[0-9]\{1,15\}$' || true)"
    artifact="$(printf '%s' "$payload" | grep -o '"artifact"[[:space:]]*:[[:space:]]*"[^"]*"' | sed 's/.*"\([^"]*\)"$/\1/' || true)"
    code="$(printf '%s' "$payload" | grep -o '"code"[[:space:]]*:[[:space:]]*"[0-9]\{8\}"' | grep -o '[0-9]\{8\}' || true)"

    # Validate against closed whitelists; anything unexpected → safe abort.
    local bad=""
    if ! [[ "$admin_id" =~ ^[0-9]{1,15}$ ]]; then
        bad="${bad}admin_id invalid; "
    fi
    if ! [[ "$artifact" =~ ^db_backup_[a-z]+_[0-9A-Za-zTZ._-]+\.sql\.gz\.gpg$ ]]; then
        bad="${bad}artifact pattern invalid; "
    fi
    if ! [[ "$code" =~ ^[0-9]{8}$ ]]; then
        bad="${bad}code must be YYYYMMDD (8 digits); "
    fi
    if [[ -n "$bad" ]]; then
        log "⚠️  [trigger-poll] restore_cmd rejected — ${bad} ignoring + alerting."
        _write_restore_state "failed" "malformed restore_cmd: ${bad}"
        _send_restore_alert "restore_cmd rejected (malformed): ${bad}"
        rm -f "$RESTORE_CMD_FILE" "$PAUSED_ACK_FILE"
        return 0
    fi

    # Rate limit: one restore per RESTORE_RATE_LIMIT_MINUTES per deployment.
    if [[ -f "$RESTORE_LAST_RUN_FILE" ]]; then
        local now_s last_s elapsed
        now_s="$(date +%s)"
        last_s="$(stat -c %Y "$RESTORE_LAST_RUN_FILE" 2>/dev/null || echo 0)"
        elapsed=$(( now_s - last_s ))
        local limit_s=$(( RESTORE_RATE_LIMIT_MINUTES * 60 ))
        if (( elapsed < limit_s )); then
            local remaining=$(( (limit_s - elapsed) / 60 ))
            remaining=$(( remaining < 1 ? 1 : remaining ))
            log "⚠️  [trigger-poll] restore_cmd rate-limited — ${remaining} min remaining."
            _write_restore_state "rate_limited" "one restore per ${RESTORE_RATE_LIMIT_MINUTES} min — retry in ${remaining} min"
            _send_restore_alert "restore_cmd rate-limited (admin=${admin_id}, artifact=${artifact}): ${remaining} min remaining"
            rm -f "$RESTORE_CMD_FILE" "$PAUSED_ACK_FILE"
            return 0
        fi
    fi

    # Mark the rate-limit sentinel BEFORE invocation (so a long-running
    # restore doesn't permit a second concurrent one).
    touch "$RESTORE_LAST_RUN_FILE"

    # Hand off to restore_guarded.sh. The guarded script:
    #   - waits ≤ 90 s for paused_ack (R-D3)
    #   - safety backup via backup.sh --tier manual --triggered-by restore:<id>
    #   - restore.sh --guarded <artifact> (signature BEFORE decrypt; R11)
    #   - post-restore sanity SQL
    #   - auto-rollback on sanity failure
    #   - writes restore_state.json at every phase (atomic, secret-free)
    # It receives the env vars: RESTORE_ADMIN_ID, RESTORE_ARTIFACT,
    # RESTORE_CODE, RESTORE_STATE_FILE, RESTORE_CMD_FILE, PAUSED_ACK_FILE.
    RESTORE_ADMIN_ID="$admin_id" \
    RESTORE_ARTIFACT="$artifact" \
    RESTORE_CODE="$code" \
    RESTORE_STATE_FILE="$RESTORE_STATE_FILE" \
    RESTORE_CMD_FILE="$RESTORE_CMD_FILE" \
    PAUSED_ACK_FILE="$PAUSED_ACK_FILE" \
    bash "$RESTORE_GUARDED_SCRIPT"
    local rc=$?
    rm -f "$RESTORE_CMD_FILE" "$PAUSED_ACK_FILE"
    if (( rc == 0 )); then
        log "✅ [trigger-poll] restore_cmd done (rc=0)."
    else
        log "⚠️  [trigger-poll] restore_cmd completed with rc=${rc} (see restore_state.json)."
    fi
}

_write_restore_state() {
    # _write_restore_state <phase> [reason]  → atomic JSON, 0600, secret-free.
    local phase="$1"
    local reason="$(printf '%s' "$2" | tr -d '"{}[]' | tr '\n\r' '  ' | cut -c1-200)"
    local ts="$(date -u +'%Y-%m-%dT%H:%M:%SZ')"
    local json="{\"phase\":\"${phase}\",\"ts\":\"${ts}\"}"
    [[ -n "$reason" ]] && json="{\"phase\":\"${phase}\",\"ts\":\"${ts}\",\"reason\":\"${reason}\"}"
    local tmp="${RESTORE_STATE_FILE}.tmp.$$"
    if printf '%s\n' "$json" > "$tmp" 2>/dev/null; then
        mv -f "$tmp" "$RESTORE_STATE_FILE"
        # [fix-20261118 cross-visibility] watchdog البوت يقرأ حالة الاستعادة
        chmod 640 "$RESTORE_STATE_FILE" 2>/dev/null || true
    else
        rm -f "$tmp"
        log "⚠️  [trigger-poll] could not write restore_state.json."
    fi
}

_send_restore_alert() {
    # Minimal Telegram notify (mirrors backup.sh send_failure_alert style).
    local msg="$1"
    local token="${BOT_TOKEN:-}"
    local channel="${ADMIN_REPORT_CHANNEL_ID:-}"
    log "🚨 [restore-alert] ${msg}"
    [[ -z "$token" || -z "$channel" ]] && return 0
    # [phase-0.T0.2] path-style call — token in URL, no Authorization header.
    curl -s -o /dev/null --max-time 30 \
        -d "chat_id=${channel}" \
        -d "parse_mode=HTML" \
        --data-urlencode "text=🚨 [RESTORE] ${msg}" \
        "https://api.telegram.org/bot${token}/sendMessage" || true
}

# ── dispatch the three command files (independent, each consumed) ───────────
# verify_cmd first (cheap preflight), then restore_cmd (heavy), then the
# v3 trigger_backup. They are mutually exclusive in practice — the panel
# only writes one at a time — but consuming them in this order is safe.
handle_verify_cmd
handle_restore_cmd

# Nothing to do — the common case (polled every minute).
if [[ ! -f "$TRIGGER_FILE" ]]; then
    exit 0
fi

log "🔵 [trigger-poll] trigger_backup detected — consuming (as DATA only)."

# ── read the payload as DATA (R-C2) ──────────────────────────────────────────
payload="$(cat "$TRIGGER_FILE" 2>/dev/null || true)"
admin_id="$(printf '%s' "$payload" | grep -o '"admin_id"[[:space:]]*:[[:space:]]*[0-9]\{1,15\}' | grep -o '[0-9]\{1,15\}$' || true)"
tier="$(printf '%s' "$payload" | grep -o '"tier"[[:space:]]*:[[:space:]]*"[a-z]\{1,10\}"' | sed 's/.*"\([a-z]*\)"$/\1/' || true)"

# Validate against a closed whitelist; anything unexpected → safe defaults.
if ! [[ "$admin_id" =~ ^[0-9]{1,15}$ ]]; then
    admin_id="0"
    log "⚠️  [trigger-poll] admin_id missing/invalid in trigger file — defaulting to 0."
fi
case "$tier" in
    daily|weekly|monthly|manual) ;;
    *) tier="manual" ;;
esac

# ── invoke the backup with an explicit trigger attribution ───────────────────
rm -f "$DONE_FILE"
status="failed"
if bash "$BACKUP_SCRIPT" --tier "$tier" --triggered-by "admin:${admin_id}"; then
    status="ok"
else
    status="failed"
fi

# ── outcome ack (DATA-only JSON, atomic write) ───────────────────────────────
ts="$(date -u +'%Y-%m-%dT%H:%M:%SZ')"
artifact=""
error=""
STATE_FILE="${BACKUP_DIR:-/backups}/backup_state.json"
if [[ -f "$STATE_FILE" ]]; then
    artifact="$(grep -o '"last_artifact":"[^"]*"' "$STATE_FILE" 2>/dev/null | head -1 | cut -d'"' -f4)"
    error="$(grep -o '"last_error":"[^"]*"' "$STATE_FILE" 2>/dev/null | head -1 | cut -d'"' -f4)"
fi
ack="{\"status\":\"${status}\",\"tier\":\"${tier}\",\"admin_id\":${admin_id},"
ack="${ack}\"ts\":\"${ts}\",\"artifact\":\"${artifact}\",\"error\":\"${error}\"}"

DONE_TMP="${DONE_FILE}.tmp.$$"
if printf '%s\n' "$ack" > "$DONE_TMP" 2>/dev/null; then
    mv -f "$DONE_TMP" "$DONE_FILE"
    # [fix-20261118 cross-visibility] البوت يقرأ ack النسخة ليُظهر النتيجة للمالك
    chmod 640 "$DONE_FILE" 2>/dev/null || true
else
    rm -f "$DONE_TMP"
    log "⚠️  [trigger-poll] could not write ack file ${DONE_FILE}."
fi

# ── consume the trigger (always — one-shot semantics) ────────────────────────
rm -f "$TRIGGER_FILE"
log "✅ [trigger-poll] done — status=${status}, tier=${tier}, admin=${admin_id}."
[[ "$status" == "ok" ]] && exit 0 || exit 1
