#!/usr/bin/env bash
# ops/backup/redis_backup.sh — [Phase C / PLAN_V3 §Step C.2.3]
# [V4 Phase B] relocated scripts/redis_backup.sh → ops/backup/redis_backup.sh
# (git mv; OPS_ENV seam + path references only — R11 properties unchanged).
# Daily Redis RDB dump → GPG encrypt + detached sign → daily-tier retention
# → state entry in the SAME registry (backup_state.json, tier "redis").
#
# R11: the RDB contains FSM states + idempotency keys → it is ALWAYS
# encrypted before persisting. If BACKUP_GPG_RECIPIENT is unset we refuse to
# keep ANY dump (fail-closed — unlike the DB backup, there is no "local
# plaintext" fallback here because the whole point of this job is the
# encrypted persistence of volatile state).
#
# R11 (process list): the Redis password travels via REDISCLI_AUTH env var,
# never as a `-a` CLI argument (visible in `ps`). This hardens the contract's
# illustrative `-a` form — recorded in the execution log.
#
# State semantics (important): a redis dump must NOT touch last_success /
# last_status / last_artifact — those describe the DB backup job, and a
# healthy redis job must never MASK a dead DB backup (the Phase-D watchdog
# reads last_success). Redis updates ONLY: history entry (tier "redis") +
# last_redis_success.
set -uo pipefail

# Files created by this script (rdb, sigs, temp files) must be 600.
umask 077

# [Phase B / PLAN_V4 §Step B.2] OPS_ENV seam: an explicit OPS_ENV wins; the
# default resolves to the repo-root .env — two levels above ops/backup/ —
# byte-identical to the pre-move scripts/ default.
ENV_FILE="${OPS_ENV:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/.env}"
BACKUP_LOG="${BACKUP_LOG:-/var/log/bot_backup.log}"

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" | tee -a "$BACKUP_LOG" 2>/dev/null || echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*"; }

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

BACKUP_REDIS_ENABLED="${BACKUP_REDIS_ENABLED:-true}"
if [[ "$BACKUP_REDIS_ENABLED" != "true" ]]; then
    log "ℹ️  [redis-backup] BACKUP_REDIS_ENABLED != true — skipping."
    exit 0
fi

BACKUP_DIR="${BACKUP_DIR:-/var/backups/telegram_shop}"
RETENTION_DAILY="${BACKUP_RETENTION_DAILY:-7}"
REDIS_HOST="${REDIS_HOST:-redis2}"
REDIS_PORT="${REDIS_PORT:-6379}"
REDIS_PASSWORD="${REDIS_PASSWORD:-}"

BACKUP_GPG_RECIPIENT="${BACKUP_GPG_RECIPIENT:-}"
BACKUP_SIGNING_KEYID="${BACKUP_SIGNING_KEYID:-}"
GPG_HOMEDIR="${BACKUP_GPG_HOME:-$HOME/.gnupg}"

STATE_FILE="${BACKUP_DIR}/backup_state.json"
HISTORY_MAX=10
TIMESTAMP=$(date +"%Y%m%d_%H%M%S")
REDIS_DIR="${BACKUP_DIR}/redis"
RDB_FILE="${REDIS_DIR}/redis_${TIMESTAMP}.rdb"
ENCRYPTED_FILE="${RDB_FILE}.gpg"
SIGNATURE_FILE="${ENCRYPTED_FILE}.sig"
REDIS_SUCCESS=false

mkdir -p "$REDIS_DIR"

# ── state append (history + last_redis_success ONLY — see header) ────────────
append_redis_state() {
    # append_redis_state <ok|failed> [reason] [artifact] [bytes]
    local status="$1" reason="$2" artifact="$3" size_bytes="$4"
    local ts history_items="" new_item json iso_redis=""
    ts="$(date -u +'%Y-%m-%dT%H:%M:%SZ')"

    local last_attempt="" last_success="" last_status="" last_error=""
    local last_artifact="" last_size_bytes="0" sha256="" triggered_by=""
    local tier_counts='{"daily":0,"weekly":0,"monthly":0}'
    if [[ -f "$STATE_FILE" ]]; then
        last_attempt="$(grep -o '"last_attempt":"[^"]*"' "$STATE_FILE" 2>/dev/null | head -1 | cut -d'"' -f4)"
        last_success="$(grep -o '"last_success":"[^"]*"' "$STATE_FILE" 2>/dev/null | head -1 | cut -d'"' -f4)"
        last_status="$(grep -o '"last_status":"[^"]*"' "$STATE_FILE" 2>/dev/null | head -1 | cut -d'"' -f4)"
        last_error="$(grep -o '"last_error":"[^"]*"' "$STATE_FILE" 2>/dev/null | head -1 | cut -d'"' -f4)"
        last_artifact="$(grep -o '"last_artifact":"[^"]*"' "$STATE_FILE" 2>/dev/null | head -1 | cut -d'"' -f4)"
        last_size_bytes="$(grep -o '"last_size_bytes":[0-9]*' "$STATE_FILE" 2>/dev/null | head -1 | grep -o '[0-9]*$')"
        sha256="$(grep -o '"sha256":"[^"]*"' "$STATE_FILE" 2>/dev/null | head -1 | cut -d'"' -f4)"
        triggered_by="$(grep -o '"triggered_by":"[^"]*"' "$STATE_FILE" 2>/dev/null | head -1 | cut -d'"' -f4)"
        tier_counts="$(grep -o '"tier_counts":{[^}]*}' "$STATE_FILE" 2>/dev/null | head -1 | sed 's/^"tier_counts"://')"
        iso_redis="$(grep -o '"last_redis_success":"[^"]*"' "$STATE_FILE" 2>/dev/null | head -1 | cut -d'"' -f4)"
        history_items="$(sed -n 's/^.*"history":\[//p' "$STATE_FILE" 2>/dev/null | sed 's/]}$//')"
    fi
    [[ -z "$last_size_bytes" ]] && last_size_bytes="0"
    if [[ "$status" == "ok" ]]; then iso_redis="$ts"; fi

    new_item="{\"ts\":\"$ts\",\"tier\":\"redis\",\"status\":\"$status\",\"bytes\":$size_bytes"
    [[ -n "$reason" ]] && new_item="$new_item,\"reason\":\"$reason\""
    new_item="$new_item}"

    if [[ -n "$history_items" ]]; then
        history_items="$new_item,$history_items"
        local _nl _sep
        _nl=$'\n'
        _sep='},{'
        history_items="${history_items//\},\{/$_nl}"
        local kept="" count=0 entry
        while IFS= read -r entry; do
            [[ -z "$entry" ]] && continue
            (( count += 1 ))
            (( count > HISTORY_MAX )) && break
            if [[ -z "$kept" ]]; then kept="$entry"; else kept="$kept$_sep$entry"; fi
        done <<< "$history_items"
        if [[ -n "$kept" && "$kept" != *"}" ]]; then
            kept="$kept}"
        fi
        history_items="$kept"
    else
        history_items="$new_item"
    fi

    json="{\"last_attempt\":\"$last_attempt\",\"last_success\":\"$last_success\","
    json="$json\"last_status\":\"$last_status\",\"last_error\":\"$last_error\","
    json="$json\"last_artifact\":\"$last_artifact\",\"last_size_bytes\":$last_size_bytes,"
    json="$json\"sha256\":\"$sha256\",\"triggered_by\":\"$triggered_by\","
    json="$json\"tier_counts\":$tier_counts,\"last_redis_success\":\"$iso_redis\","
    json="$json\"history\":[$history_items]}"

    if printf '%s\n' "$json" > "$STATE_FILE.tmp.$$" 2>/dev/null; then
        mv -f "$STATE_FILE.tmp.$$" "$STATE_FILE"
    else
        log "⚠️  [redis-backup] could not update state registry (${STATE_FILE})."
        rm -f "$STATE_FILE.tmp.$$"
    fi
    return 0
}

send_failure_alert() {
    [[ "$REDIS_SUCCESS" == "true" ]] && return 0
    append_redis_state "failed" "${FAILURE_REASON:-unknown}" "" 0
    local token="${BOT_TOKEN:-}"
    local channel="${ADMIN_REPORT_CHANNEL_ID:-}"
    if [[ -z "$token" || -z "$channel" ]]; then
        log "⚠️  [redis-backup] cannot send failure alert — BOT_TOKEN/ADMIN_REPORT_CHANNEL_ID unset."
        return 0
    fi
    local fail_text
    fail_text="$(cat <<EOF
فشل نسخ Redis | Redis Backup FAILED
📅 $(date '+%Y-%m-%d %H:%M UTC')
━━━━━━━━━━━━━━━━━━━━━
❌ فشل تفريغ Redis المشفَّر على السيرفر
❌ Encrypted Redis dump failed on server
⚠️ بيانات FSM/Idempotency غير محفوظة لهذه الدورة
⚠️ FSM/idempotency data not persisted this cycle
EOF
)"
    # [phase-0.T0.2] path-style call — token in URL, no Authorization header.
    curl -s -o /dev/null \
        --max-time 30 \
        -d "chat_id=${channel}" \
        -d "parse_mode=HTML" \
        --data-urlencode "text=${fail_text}" \
        "https://api.telegram.org/bot${token}/sendMessage" || true
    log "🚨 [redis-backup] failure alert sent."
}

trap send_failure_alert EXIT

log "🔵 [redis-backup] starting Redis RDB dump (host=${REDIS_HOST}:${REDIS_PORT})."

# ── R11 fail-closed gate: no recipient → no dump at all ──────────────────────
if [[ -z "$BACKUP_GPG_RECIPIENT" ]]; then
    log "❌ [redis-backup] BACKUP_GPG_RECIPIENT is not set — REFUSING to dump Redis (R11: RDB is always encrypted)."
    FAILURE_REASON="no BACKUP_GPG_RECIPIENT"
    exit 1
fi

# ── dump via redis-cli; password via REDISCLI_AUTH (never in argv/ps) ────────
if [[ -n "$REDIS_PASSWORD" ]]; then
    export REDISCLI_AUTH="$REDIS_PASSWORD"
fi
if ! redis-cli -h "$REDIS_HOST" -p "$REDIS_PORT" --rdb "$RDB_FILE" >/dev/null 2>&1; then
    log "❌ [redis-backup] redis-cli --rdb failed."
    FAILURE_REASON="redis-cli --rdb failed"
    rm -f "$RDB_FILE"
    exit 1
fi
unset REDISCLI_AUTH 2>/dev/null || true
if [[ ! -s "$RDB_FILE" ]]; then
    log "❌ [redis-backup] RDB file missing/empty: ${RDB_FILE}"
    FAILURE_REASON="empty rdb"
    rm -f "$RDB_FILE"
    exit 1
fi
chmod 600 "$RDB_FILE"
log "✅ [redis-backup] RDB dumped: ${RDB_FILE} ($(du -sh "$RDB_FILE" | cut -f1))"

# ── encrypt BEFORE anything else persists (R11) ─────────────────────────────
if ! gpg --batch --yes --homedir "$GPG_HOMEDIR" --trust-model always \
         --recipient "$BACKUP_GPG_RECIPIENT" \
         --output "$ENCRYPTED_FILE" --encrypt "$RDB_FILE"; then
    log "❌ [redis-backup] GPG encryption failed — shredding plaintext RDB."
    FAILURE_REASON="gpg encryption failed"
    shred -u "$RDB_FILE" 2>/dev/null || rm -f "$RDB_FILE"
    exit 1
fi
shred -u "$RDB_FILE" 2>/dev/null || rm -f "$RDB_FILE"
chmod 600 "$ENCRYPTED_FILE"
log "✅ [redis-backup] encrypted: ${ENCRYPTED_FILE}"

if [[ -n "$BACKUP_SIGNING_KEYID" ]]; then
    if gpg --batch --yes --homedir "$GPG_HOMEDIR" --local-user "$BACKUP_SIGNING_KEYID" \
           --output "$SIGNATURE_FILE" --detach-sign "$ENCRYPTED_FILE"; then
        chmod 600 "$SIGNATURE_FILE"
        log "✅ [redis-backup] signed: ${SIGNATURE_FILE}"
    else
        rm -f "$SIGNATURE_FILE"
        log "⚠️  [redis-backup] GPG signing failed — keeping encrypted artifact WITHOUT signature."
    fi
else
    log "ℹ️  [redis-backup] BACKUP_SIGNING_KEYID not set — skipping detached signature."
fi

# ── daily-tier retention on redis dumps ──────────────────────────────────────
DELETED=$(find "$REDIS_DIR" -name "redis_*.rdb.gpg" -mtime +"$RETENTION_DAILY" -print -delete 2>/dev/null | wc -l)
DELETED_SIG=$(find "$REDIS_DIR" -name "redis_*.rdb.gpg.sig" -mtime +"$RETENTION_DAILY" -print -delete 2>/dev/null | wc -l)
if [[ "$((DELETED + DELETED_SIG))" -gt 0 ]]; then
    log "🗑️  [redis-backup] purged ${DELETED} old dump(s) + ${DELETED_SIG} sig(s) (> ${RETENTION_DAILY} days)."
fi

# ── state entry (history + last_redis_success ONLY) ──────────────────────────
REDIS_BYTES=$(stat -c %s "$ENCRYPTED_FILE" 2>/dev/null || echo 0)
append_redis_state "ok" "" "${ENCRYPTED_FILE##*/}" "$REDIS_BYTES"
REDIS_SUCCESS=true
log "✅ [redis-backup] done (encrypted + registered)."
