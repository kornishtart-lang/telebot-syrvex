#!/usr/bin/env bash
# ops/cloud/cloud_sync.sh — [V4 Phase C / PLAN_V4 §Step C.2 / ADR-0018]
# The authoritative off-site copy uploader. Called by ops/backup/backup.sh
# AFTER the GPG encrypt + detached-sign + Telegram-upload block (R11-cloud:
# the cloud upload consumes the ALREADY-encrypted .sql.gz.gpg + .sig —
# encrypt-then-upload, NEVER plaintext).
#
# Cloud config is ENV-ONLY (R-C3): the rclone remote materializes from
# RCLONE_CONFIG_<REMOTE>_* env vars (rclone-native env-config mode). NO
# rclone.conf with secrets ever lands on disk. rclone flags may carry the
# remote NAME (e.g. `offsite:bucket/path`) but NEVER a secret.
#
# Usage: bash ops/cloud/cloud_sync.sh <artifact-path> <tier>
#   <artifact-path> — the encrypted .sql.gz.gpg produced by backup.sh
#   <tier>           — daily | weekly | monthly | manual | hourly
#                      (manual → daily retention; hourly → COUNT-based
#                      cloud retention mirroring backup.sh's local sweep —
#                      [phase-2.T2.1-bugfix] the tier was previously
#                      rejected here, so an hourly backup with cloud enabled
#                      ALWAYS ended `failed` in production while the battery
#                      stayed green: the unified session's hourly tests
#                      stubbed cloud_sync.sh with `exit 0`, hiding the seam)
#
# Exit codes (caller decides the targets matrix):
#   0 — upload ok (retention ok OR retention skipped; cloud_state.json written)
#   3 — upload failed (cloud=failed; cloud_state.json best-effort, no stale wipe)
#   4 — upload ok BUT retention failed (cloud=ok for the matrix; warning logged)
#
# State: writes /backups/cloud_state.json (atomic tmp+mv, 600, secret-free —
# names/sizes/modtimes ONLY, R11-cloud). The bot reads it read-only via the
# existing /backups mount (R13 file-protocol integration).
set -uo pipefail

# State files must be 600.
umask 077

# ── [Phase C] OPS_ENV seam: an explicit OPS_ENV wins; the default resolves to
#    the repo-root .env — TWO levels above ops/cloud/ ([phase-0.T0.4] the
#    sidecar's unified /ops mount surfaces the whole ./ops tree at /ops, so
#    /ops/cloud/cloud_sync.sh's ../.. resolves to / in the container — which
#    is never the case; the sidecar receives env via compose env_file +
#    scoped environment pins, OPS_ENV is host-manual-only). The default path
#    here is for host-manual runs against the repo layout.
ENV_FILE="${OPS_ENV:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/.env}"
BACKUP_LOG="${BACKUP_LOG:-/var/log/bot_backup.log}"

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] [cloud] $*" | tee -a "$BACKUP_LOG" 2>/dev/null || echo "[$(date '+%Y-%m-%d %H:%M:%S')] [cloud] $*"; }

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

# ── args + env contract ─────────────────────────────────────────────────────
ARTIFACT="${1:-}"
TIER="${2:-daily}"
case "$TIER" in
    daily|weekly|monthly|manual|hourly) ;;
    *)
        log "❌ invalid tier: '${TIER}' (allowed: daily|weekly|monthly|manual|hourly)"
        exit 3
        ;;
esac

BACKUP_DIR="${BACKUP_DIR:-/var/backups/telegram_shop}"
STATE_FILE="${BACKUP_DIR}/cloud_state.json"
CLOUD_PATH="${BACKUP_CLOUD_PATH:-}"
RETENTION_DAILY="${BACKUP_RETENTION_DAILY:-7}"
RETENTION_WEEKLY="${BACKUP_RETENTION_WEEKLY:-28}"
RETENTION_MONTHLY="${BACKUP_RETENTION_MONTHLY:-180}"
# [phase-2.T2.1-bugfix] hourly cloud retention is COUNT-based (the newest N
# objects), mirroring backup.sh's local hourly sweep — the same
# BACKUP_RETENTION_HOURLY knob drives BOTH sides with the same meaning.
RETENTION_HOURLY="${BACKUP_RETENTION_HOURLY:-24}"

if [[ -z "$ARTIFACT" || ! -f "$ARTIFACT" ]]; then
    log "❌ artifact missing or not a file: '${ARTIFACT}'"
    exit 3
fi
if [[ -z "$CLOUD_PATH" ]]; then
    log "❌ BACKUP_CLOUD_PATH unset — cannot upload (R-C3: cloud config must be explicit)."
    exit 3
fi
# R11-cloud: the artifact MUST be the encrypted form (.sql.gz.gpg). Refuse
# plaintext — defense in depth alongside backup.sh's own encrypt-before-upload.
case "$ARTIFACT" in
    *.sql.gz.gpg) ;;
    *)
        log "❌ REFUSING plaintext upload: artifact is not .sql.gz.gpg — R11-cloud violation."
        exit 3
        ;;
esac
SIGNATURE_FILE="${ARTIFACT}.sig"
if [[ ! -f "$SIGNATURE_FILE" ]]; then
    log "❌ signature file missing: ${SIGNATURE_FILE} — refusing to upload unsigned (R11-cloud)."
    exit 3
fi

# Per-tier retention (manual → daily rule, mirroring backup.sh).
case "$TIER" in
    daily|manual)   TIER_RETENTION="$RETENTION_DAILY" ;;
    weekly)         TIER_RETENTION="$RETENTION_WEEKLY" ;;
    monthly)        TIER_RETENTION="$RETENTION_MONTHLY" ;;
    hourly)         TIER_RETENTION="$RETENTION_HOURLY" ;;
    *)              TIER_RETENTION="$RETENTION_DAILY" ;;
esac

ARTIFACT_BASENAME="${ARTIFACT##*/}"
SIG_BASENAME="${SIGNATURE_FILE##*/}"
TIER_PATH="${CLOUD_PATH}/${TIER}"

# ── rclone presence check (fail loudly — R-C6 fail-closed) ──────────────────
if ! command -v rclone >/dev/null 2>&1; then
    log "❌ rclone not found on PATH — install rclone in the sidecar image (Phase C: ops/backup/Dockerfile)."
    exit 3
fi

# ── UPLOAD (encrypt-then-upload — R11-cloud) ────────────────────────────────
# rclone copyto is idempotent: re-uploads only if size/mtime differ. We pass
# --no-traverse (small known set) and a 5-min timeout per operation.
UPLOAD_OK=true
log "☁️  uploading ${ARTIFACT_BASENAME} → ${TIER_PATH}/${ARTIFACT_BASENAME}"
if ! rclone copyto "$ARTIFACT" "${TIER_PATH}/${ARTIFACT_BASENAME}" \
        --no-traverse --timeout 5m 2>/dev/null; then
    log "❌ rclone copyto artifact FAILED (exit $?) — cloud upload failed."
    UPLOAD_OK=false
fi
if [[ "$UPLOAD_OK" == "true" ]]; then
    log "☁️  uploading ${SIG_BASENAME} → ${TIER_PATH}/${SIG_BASENAME}"
    if ! rclone copyto "$SIGNATURE_FILE" "${TIER_PATH}/${SIG_BASENAME}" \
            --no-traverse --timeout 5m 2>/dev/null; then
        log "❌ rclone copyto signature FAILED (exit $?) — cloud upload failed (signature missing)."
        UPLOAD_OK=false
    fi
fi
if [[ "$UPLOAD_OK" != "true" ]]; then
    # Best-effort state write (no retention; cloud=failed).
    _write_state "failed" "upload failed" ""
    exit 3
fi
log "✅ cloud upload ok: ${TIER_PATH}/${ARTIFACT_BASENAME} (+ sig)"

# ── RETENTION (per tier — mirrors local: 7/28/180 days) ─────────────────────
# rclone delete --min-age <Nd> deletes objects older than N days under the
# tier prefix. We scope to db_backup_<tier>_*.sql.gz.gpg{,.sig} so unrelated
# objects (manual uploads, other tiers' files) are never touched.
RETENTION_OK=true
# [phase-2.T2.1-bugfix] hourly is COUNT-based instead (keep the newest N
# artifact pairs) — mirroring backup.sh's local hourly sweep; the timestamped
# basenames sort chronologically, so name order is recency order.
if [[ "$TIER" == "hourly" ]]; then
    log "🗑️  cloud retention: keeping the newest ${RETENTION_HOURLY} ${TIER} artifact pairs (count-based)"
    _kept=0
    while IFS= read -r _n; do
        [[ -z "$_n" ]] && continue
        _kept=$(( _kept + 1 ))
        (( _kept <= RETENTION_HOURLY )) && continue
        if ! rclone deletefile "${TIER_PATH}/${_n}" --timeout 5m 2>/dev/null; then
            log "⚠️  cloud retention: could not delete ${TIER_PATH}/${_n}"
            RETENTION_OK=false
        fi
        # its .sig companion (best-effort — absence is not an error)
        rclone deletefile "${TIER_PATH}/${_n}.sig" --timeout 5m 2>/dev/null || true
    done < <(rclone lsf "${TIER_PATH}/" --include "db_backup_${TIER}_*.sql.gz.gpg" --no-traverse 2>/dev/null | sort -r || true)
else
    log "🗑️  cloud retention: purging ${TIER} objects older than ${TIER_RETENTION} days"
    if ! rclone delete "${TIER_PATH}/" \
            --include "db_backup_${TIER}_*.sql.gz.gpg" \
            --include "db_backup_${TIER}_*.sql.gz.gpg.sig" \
            --min-age "${TIER_RETENTION}d" \
            --no-traverse --timeout 5m 2>/dev/null; then
        log "⚠️  cloud retention FAILED for ${TIER} (exit $?) — upload is ok; warning only."
        RETENTION_OK=false
    fi
fi

# ── cloud_state.json (atomic, secret-free — R11-cloud) ──────────────────────
# Refresh from rclone lsf --json (JSON Lines). Filter to {name,size,modtime},
# cap at 10 per tier, merge across tiers. The bot reads this read-only for
# the admin panel, /metrics, and the watchdog (R13 file-protocol integration).
_list_tier_objects() {
    # _list_tier_objects <tier> → echoes up to 10 entries as
    # {"name":"...","size":N,"modtime":"..."} comma-separated, one per line.
    local tier="$1" line name size modtime count=0
    while IFS= read -r line; do
        [[ -z "$line" ]] && continue
        name="$(printf '%s' "$line" | grep -oE '"Name":"[^"]*"' | head -1 | cut -d'"' -f4 || true)"
        size="$(printf '%s' "$line" | grep -oE '"Size":[0-9]+' | head -1 | cut -d':' -f2 || true)"
        modtime="$(printf '%s' "$line" | grep -oE '"ModTime":"[^"]*"' | head -1 | cut -d'"' -f4 || true)"
        [[ -z "$name" || -z "$size" ]] && continue
        (( count += 1 ))
        (( count > 10 )) && break
        # Sanitize — strip any char that could break the canonical JSON line.
        name="$(printf '%s' "$name" | tr -d '"{}[]\\' | tr '\n\r' '  ' | cut -c1-200)"
        modtime="$(printf '%s' "$modtime" | tr -d '"{}[]\\' | tr '\n\r' '  ' | cut -c1-40)"
        printf '{"name":"%s","size":%s,"modtime":"%s"}\n' "$name" "$size" "$modtime"
    done < <(rclone lsf "${CLOUD_PATH}/${tier}/" --json --no-traverse 2>/dev/null || true)
}

_build_tiers_json() {
    # Builds "daily":[...],"weekly":[...],"monthly":[...],"hourly":[...]
    # from the four lists ([phase-2.T2.1-bugfix] hourly joined the state).
    local tier entries entry_list first
    for tier in daily weekly monthly hourly; do
        entries="$(_list_tier_objects "$tier")"
        entry_list=""
        first=1
        while IFS= read -r entry; do
            [[ -z "$entry" ]] && continue
            if [[ "$first" == "1" ]]; then
                entry_list="$entry"
                first=0
            else
                entry_list="${entry_list},${entry}"
            fi
        done <<< "$entries"
        printf '"%s":[%s]' "$tier" "$entry_list"
        [[ "$tier" != "hourly" ]] && printf ','
    done
}

_write_state() {
    # _write_state <upload_status:ok|failed> <error:text> <retention_status:ok|failed|skipped>
    local upload_status="$1" error="$2" retention_status="$3"
    local ts json tiers
    ts="$(date -u +'%Y-%m-%dT%H:%M:%SZ')"
    error="$(printf '%s' "$error" | tr -d '"{}[]' | tr '\n\r' '  ' | cut -c1-200)"
    if [[ "$upload_status" == "ok" ]]; then
        tiers="$(_build_tiers_json)"
    else
        # Upload failed — best-effort: keep prior tiers if the state file exists.
        if [[ -f "$STATE_FILE" ]]; then
            tiers="$(grep -oE '"tiers":\{.*\}' "$STATE_FILE" 2>/dev/null | head -1 | sed 's/^"tiers"://; s/}$//' || true)"
            # fallback to empty if malformed
            [[ -z "$tiers" ]] && tiers='{"daily":[],"weekly":[],"monthly":[],"hourly":[]}'
        else
            tiers='{"daily":[],"weekly":[],"monthly":[],"hourly":[]}'
        fi
        # ensure the tiers block is well-formed (begins with { ends with })
        [[ "$tiers" != \{* ]] && tiers='{"daily":[],"weekly":[],"monthly":[],"hourly":[]}'
    fi
    json="{\"last_sync\":\"$ts\",\"last_upload_status\":\"$upload_status\","
    json="$json\"last_retention_status\":\"$retention_status\",\"last_error\":\"$error\","
    json="$json\"tiers\":$tiers}"
    if printf '%s\n' "$json" > "$STATE_FILE.tmp.$$" 2>/dev/null; then
        mv -f "$STATE_FILE.tmp.$$" "$STATE_FILE"
        # [fix-20261118 cross-visibility] watchdog البوت يقرأ cloud_state.json عند تفعيل السحابة
        chgrp 2999 "$STATE_FILE" 2>/dev/null || true
        chmod 640 "$STATE_FILE" 2>/dev/null || true
    else
        log "⚠️  could not write cloud_state.json (${STATE_FILE})."
        rm -f "$STATE_FILE.tmp.$$"
    fi
}

if [[ "$RETENTION_OK" == "true" ]]; then
    _write_state "ok" "" "ok"
    exit 0
else
    _write_state "ok" "retention failed for ${TIER}" "failed"
    exit 4
fi
