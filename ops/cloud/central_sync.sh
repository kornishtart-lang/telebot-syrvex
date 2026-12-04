#!/usr/bin/env bash
# ops/cloud/central_sync.sh — [PHASE_2 / STORAGE / P2.2]
# ============================================================================
# The hourly CENTRAL-replication layer: copies the NEWEST local encrypted
# backup (.sql.gz.gpg + .sig) to the operator's self-hosted central server
# (MinIO) at central:${BACKUP_CENTRAL_BUCKET}/${DEPLOYMENT_ID}/backups/.
#
# NOT the same layer as either of these (deliberate separation):
#   - cloud_sync.sh        — the AUTHORITATIVE managed-cloud upload, invoked
#                            by backup.sh; its failure marks the backup failed.
#   - backup_trigger_poll.sh — the per-minute admin-panel trigger poller; it
#                            exists untouched before this layer and after it.
# This script is a STANDALONE cron job (minute 0, offset from the hourly
# backup tier at minute 45 — it replicates the artifact produced 15 min
# earlier). It never creates, deletes or grades local backups.
#
# DECISION (recorded per the work order): a central-replication failure does
# NOT fail the local backup — this layer is an ADDITION on top of it. The
# opposite exit-code semantics of cloud_sync.sh are intentional: there the
# cloud is the authoritative target (its failure fails the backup); here the
# central server is a second, operator-owned copy. A failure surfaces in
# central_state.json + the log + cron's exit code, and nowhere else.
#
# Cloud config is ENV-ONLY (R-C3, same as the offsite remote): the `central`
# remote materializes from RCLONE_CONFIG_CENTRAL_* env vars. NO rclone.conf
# with secrets ever lands on disk.
#
# Usage:   bash ops/cloud/central_sync.sh        (cron: 0 * * * *)
# Exits:     0 — uploaded ok / retention-warning / disabled-skip / no artifact
#            3 — upload failed OR enabled-but-broken config (fail-closed, R-C6)
# ============================================================================
set -uo pipefail

# State files must be 600.
umask 077

# ── OPS_ENV seam: same as every ops/ sibling ─────────────────────────────────
ENV_FILE="${OPS_ENV:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/.env}"
BACKUP_LOG="${BACKUP_LOG:-/var/log/bot_backup.log}"

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] [central] $*" | tee -a "$BACKUP_LOG" 2>/dev/null || echo "[$(date '+%Y-%m-%d %H:%M:%S')] [central] $*"; }

# Same safe .env parser as backup.sh / cloud_sync.sh.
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

# [PHASE_7 / FLEET_MODE] درز وضع الأسطول — عقد backends.py/fleet_cron_dispatch:
# عند التشغيل لكل زبون (FLEET_TENANT_ID مضبوطة من المُرسِل) يُحمّل loader
# الزبون: DEPLOYMENT_ID=<id> (بادئة مركزية معزولة) + BACKUP_DIR/<id> (state
# لكل زبون) + إعداد rclone central من متغيرات الزبون. بلا FLEET_MODE يظل
# المسار الأحادي كما هو بلا أي أثر.
if [[ "${FLEET_MODE:-}" == "true" ]]; then
    _fleet_loader="$(dirname "${BASH_SOURCE[0]}")/../fleet/fleet_env_loader.sh"
    [[ -f "$_fleet_loader" ]] || _fleet_loader="/ops/fleet/fleet_env_loader.sh"
    # shellcheck disable=SC1090
    source "$_fleet_loader"
fi

BACKUP_DIR="${BACKUP_DIR:-/var/backups/telegram_shop}"
STATE_FILE="${BACKUP_DIR}/central_state.json"
CENTRAL_ENABLED="${BACKUP_CENTRAL_ENABLED:-false}"
CENTRAL_REMOTE="${BACKUP_CENTRAL_REMOTE:-central}"
CENTRAL_BUCKET="${BACKUP_CENTRAL_BUCKET:-shopbot-central}"
DEPLOYMENT_ID="${DEPLOYMENT_ID:-}"
# Age-based retention on the central copies (mirrors cloud_sync.sh's tier
# sweeps; scoped includes below never touch the vault/ prefix).
CENTRAL_RETENTION_DAYS="${BACKUP_CENTRAL_RETENTION_DAYS:-30}"

_write_state() {
    # _write_state <status:ok|failed|skipped|no-artifact> <detail>
    # Secret-free: names/sizes/modtimes of the LOCAL artifact only.
    local status="$1" detail="$2" ts json size modtime
    ts="$(date -u +'%Y-%m-%dT%H:%M:%SZ')"
    detail="$(printf '%s' "$detail" | tr -d '"{}[]' | tr '\n\r' '  ' | cut -c1-200)"
    size=0; modtime=""
    if [[ -n "${CENTRAL_ARTIFACT:-}" && -f "$CENTRAL_ARTIFACT" ]]; then
        size="$(stat -c %s "$CENTRAL_ARTIFACT" 2>/dev/null || echo 0)"
        modtime="$(date -u -r "$CENTRAL_ARTIFACT" +'%Y-%m-%dT%H:%M:%SZ' 2>/dev/null || true)"
    fi
    json="{\"last_sync\":\"$ts\",\"last_status\":\"$status\",\"last_error\":\"$detail\","
    json="$json\"artifact\":{\"name\":\"${CENTRAL_ARTIFACT:-}\",\"size\":$size,\"modtime\":\"$modtime\"}}"
    if printf '%s\n' "$json" > "$STATE_FILE.tmp.$$" 2>/dev/null; then
        mv -f "$STATE_FILE.tmp.$$" "$STATE_FILE"
        # [fix-20261118 cross-visibility] لوحة البوت تقرأ central_state.json
        chgrp 2999 "$STATE_FILE" 2>/dev/null || true
        chmod 640 "$STATE_FILE" 2>/dev/null || true
    else
        log "⚠️  could not write central_state.json (${STATE_FILE})."
        rm -f "$STATE_FILE.tmp.$$"
    fi
}

# ── disabled: a logged skip, never an error (cron noise stays zero) ──────────
if [[ "$CENTRAL_ENABLED" != "true" ]]; then
    log "ℹ️  central replication disabled (BACKUP_CENTRAL_ENABLED != true) — skip (deferred, not an error)."
    _write_state "skipped" "central disabled"
    exit 0
fi

# ── fail-closed config validation (R-C6 — an explicitly requested target is
#    never silently skipped) ───────────────────────────────────────────────────
_errs=""
command -v rclone >/dev/null 2>&1 || _errs="${_errs}rclone not on PATH; "
[[ -n "$DEPLOYMENT_ID" ]]               || _errs="${_errs}DEPLOYMENT_ID unset; "
[[ -n "$CENTRAL_BUCKET" ]]              || _errs="${_errs}BACKUP_CENTRAL_BUCKET unset; "
for _v in TYPE ACCESS_KEY_ID SECRET_ACCESS_KEY ENDPOINT; do
    _env_name="RCLONE_CONFIG_CENTRAL_${_v}"
    [[ -n "${!_env_name:-}" ]] || _errs="${_errs}${_env_name} unset; "
done
if [[ -n "$_errs" ]]; then
    log "❌ central replication enabled but config is broken: ${_errs}"
    log "   Fix the RCLONE_CONFIG_CENTRAL_* / BACKUP_CENTRAL_* values in .env or set BACKUP_CENTRAL_ENABLED=false."
    _write_state "failed" "config broken: ${_errs}"
    exit 3
fi

CENTRAL_PATH="${CENTRAL_REMOTE}:${CENTRAL_BUCKET}/${DEPLOYMENT_ID}/backups"

# ── pick the NEWEST signed artifact (R11: unsigned is never uploaded) ────────
# Candidates newest-first: sort key = the YYYYMMDD_HHMMSS segment of the
# basename (tiers never contain '_'; timestamped names sort chronologically).
# An artifact without its .sig is REFUSED (skipped with a loud warning) —
# defense in depth alongside backup.sh's own sign-before-upload chain.
CENTRAL_ARTIFACT=""
_map_file="$(mktemp "${TMPDIR:-/tmp}/central-sync.XXXXXX")"
for _f in "$BACKUP_DIR"/db_backup_*_*.sql.gz.gpg; do
    [[ -f "$_f" ]] || continue
    _base="${_f##*/}"
    # db_backup_<tier>_<YYYYMMDD_HHMMSS>.sql.gz.gpg
    _stem="${_base#db_backup_}"
    _stem="${_stem%.sql.gz.gpg}"
    _key="${_stem#*_}"          # drop the tier prefix → 20260101_000000
    printf '%s %s\n' "$_key" "$_f" >> "$_map_file"
done
_saw_candidates=0
while IFS= read -r _line; do
    _f="${_line#* }"
    _base="${_f##*/}"
    _saw_candidates=$((_saw_candidates + 1))
    if [[ ! -f "${_f}.sig" ]]; then
        log "⚠️  refusing unsigned (no .sig): ${_base} — R11-central."
        continue
    fi
    CENTRAL_ARTIFACT="$_f"
    break
done < <(sort -r "$_map_file" 2>/dev/null || true)
rm -f "$_map_file"

if [[ -z "$CENTRAL_ARTIFACT" ]]; then
    if (( _saw_candidates > 0 )); then
        # Artifacts exist but EVERY one is unsigned — an anomaly worth failing
        # loudly (the signing chain broke); nothing was uploaded (R11 held).
        log "❌ ${_saw_candidates} encrypted artifact(s) under ${BACKUP_DIR} and ALL lack a .sig — refusing to upload anything (R11-central)."
        _write_state "failed" "all ${_saw_candidates} candidates unsigned — nothing uploaded"
        exit 3
    fi
    log "ℹ️  no signed local artifact to replicate (fresh deployment before the first backup?) — skip."
    _write_state "no-artifact" "no db_backup_*.sql.gz.gpg under ${BACKUP_DIR}"
    exit 0
fi

ARTIFACT_BASENAME="${CENTRAL_ARTIFACT##*/}"
log "☁️  replicating newest artifact ${ARTIFACT_BASENAME} → ${CENTRAL_PATH}/"

UPLOAD_OK=true
# rc captured explicitly — `$?` inside `if ! cmd` reads the INVERTED status
# (a failure line saying "exit 0" is actively misleading at diagnosis time)
rclone copyto "$CENTRAL_ARTIFACT" "${CENTRAL_PATH}/${ARTIFACT_BASENAME}" \
        --no-traverse --timeout 5m 2>/dev/null
_up_rc=$?
if (( _up_rc != 0 )); then
    log "❌ rclone copyto artifact FAILED (exit ${_up_rc}) — central replication failed."
    UPLOAD_OK=false
fi
if [[ "$UPLOAD_OK" == "true" ]]; then
    rclone copyto "${CENTRAL_ARTIFACT}.sig" "${CENTRAL_PATH}/${ARTIFACT_BASENAME}.sig" \
            --no-traverse --timeout 5m 2>/dev/null
    _sig_rc=$?
    if (( _sig_rc != 0 )); then
        log "❌ rclone copyto signature FAILED (exit ${_sig_rc}) — central replication failed."
        UPLOAD_OK=false
    fi
fi
if [[ "$UPLOAD_OK" != "true" ]]; then
    # The DECISION: the local backup is untouched and NOT failed by this —
    # the failure lives here (state + log + exit) and in monitoring only.
    _write_state "failed" "upload failed"
    exit 3
fi
log "✅ central replication ok: ${CENTRAL_PATH}/${ARTIFACT_BASENAME} (+ sig)"

# ── central retention (age-based, scoped — never the vault/, never another
#    deployment's prefix: both the ${DEPLOYMENT_ID} segment and the
#    db_backup_* includes enforce the scope) ──────────────────────────────────
log "🗑️  central retention: purging objects older than ${CENTRAL_RETENTION_DAYS} days under ${CENTRAL_PATH}/"
if ! rclone delete "${CENTRAL_PATH}/" \
        --include "db_backup_*_*.sql.gz.gpg" \
        --include "db_backup_*_*.sql.gz.gpg.sig" \
        --min-age "${CENTRAL_RETENTION_DAYS}d" \
        --no-traverse --timeout 5m 2>/dev/null; then
    log "⚠️  central retention FAILED (exit $?) — upload is ok; warning only."
    _write_state "ok" "retention failed"
    exit 0
fi

_write_state "ok" ""
exit 0
