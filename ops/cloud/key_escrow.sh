#!/usr/bin/env bash
# ops/cloud/key_escrow.sh — [PHASE_2 / STORAGE / P2.4]
# ============================================================================
# Export the deployment's backup GPG keypair PROTECTED (symmetric AES256) to:
#   1. the HOST escrow copy — KEY_ESCROW_HINT
#      (default /root/key-escrow/backup-key-<DEPLOYMENT_ID>.gpg — the same
#      path doctor's [11/12] check verifies)
#   2. the CENTRAL vault — central:${BACKUP_CENTRAL_BUCKET}/${DEPLOYMENT_ID}/
#      vault/ (only when BACKUP_CENTRAL_ENABLED=true)
#
# Why (the recorded context): docs/incidents/TEMPLATE.md names the three
# escrow locations (/root/key-escrow/ + the central server + an offline
# copy); docs/runbooks/backup-gpg-keys.md covered generating the key and
# exporting the PUBLIC half only. Without an escrow of the PRIVATE half,
# losing the VPS loses every restore (G1 impossible).
#
# Passphrase circularity (decision per the work order, recorded here): the
# keyring itself is batch/no-passphrase (ADR-0015-era tradeoff — the key never
# leaves the VPS), so exporting it "as is" would be a secret with no lock.
# The escrow copy is therefore symmetric-encrypted with a passphrase that is
# generated per export and lives ONLY in the operator's password manager OFF
# the server — the same trust pattern as the kit's other provisioning
# secrets. It is NEVER written to any file or log.
#
# Runs on the HOST as root — from the provisioning kit's [escrow] step, or
# standalone to re-export (key rotation / a stale-escrow doctor warning).
#
# Usage:  sudo bash ops/cloud/key_escrow.sh
# Exits:    0 — ok (host copy [+ central vault when enabled])
#           3 — broken config / validation (fail-closed, R-C6)
#           4 — export/protect failure
#           5 — host copy ok BUT the central vault upload failed
# ============================================================================
set -uo pipefail

umask 077

# ── OPS_ENV seam: same as every ops/ sibling ─────────────────────────────────
ENV_FILE="${OPS_ENV:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/.env}"
BACKUP_LOG="${BACKUP_LOG:-/var/log/bot_backup.log}"

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] [escrow] $*" | tee -a "$BACKUP_LOG" 2>/dev/null || echo "[$(date '+%Y-%m-%d %H:%M:%S')] [escrow] $*"; }

# Same safe .env parser as backup.sh / cloud_sync.sh / central_sync.sh.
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

# [harness seam] PROVISION_ROOT prefixes every host path in sandbox runs
# (never set on a real deployment — same seam as the provisioning kit).
ROOT_PREFIX="${PROVISION_ROOT:-}"
GPG_HOME="${ROOT_PREFIX}${BACKUP_GPG_HOME:-}"
RECIPIENT="${BACKUP_GPG_RECIPIENT:-}"
DEPLOYMENT_ID="${DEPLOYMENT_ID:-}"
ESCROW_PATH="${KEY_ESCROW_HINT:-${ROOT_PREFIX}/root/key-escrow/backup-key-${DEPLOYMENT_ID}.gpg}"
CENTRAL_ENABLED="${BACKUP_CENTRAL_ENABLED:-false}"
CENTRAL_REMOTE="${BACKUP_CENTRAL_REMOTE:-central}"
CENTRAL_BUCKET="${BACKUP_CENTRAL_BUCKET:-shopbot-central}"

# ── validation (fail-closed) ─────────────────────────────────────────────────
_errs=""
[[ -n "$DEPLOYMENT_ID" ]] || _errs="${_errs}DEPLOYMENT_ID unset; "
[[ -n "$RECIPIENT"    ]] || _errs="${_errs}BACKUP_GPG_RECIPIENT unset; "
[[ -n "$GPG_HOME"     ]] || _errs="${_errs}BACKUP_GPG_HOME unset; "
[[ -d "$GPG_HOME"     ]] || _errs="${_errs}GPG homedir missing: ${GPG_HOME}; "
command -v gpg     >/dev/null 2>&1 || _errs="${_errs}gpg not on PATH; "
command -v openssl >/dev/null 2>&1 || _errs="${_errs}openssl not on PATH; "
if [[ -n "$_errs" ]]; then
    log "❌ escrow export refused — broken inputs: ${_errs}"
    exit 3
fi
if ! gpg --homedir "$GPG_HOME" --batch --list-secret-keys "$RECIPIENT" >/dev/null 2>&1; then
    log "❌ the keyring at ${GPG_HOME} holds no secret key for '${RECIPIENT}' — refusing to escrow nothing."
    exit 3
fi

# ── passphrase: caller-provided (kit prints it once on the card) or fresh ───
GENERATED_PASS=0
if [[ -n "${ESCROW_PASSPHRASE:-}" ]]; then
    PASSPHRASE="$ESCROW_PASSPHRASE"
else
    PASSPHRASE="$(openssl rand -base64 24 2>/dev/null)" || { log "❌ openssl rand failed."; exit 4; }
    GENERATED_PASS=1
fi

# ── export + protect (secret + public halves in one armored blob) ───────────
WORK="$(mktemp -d "${TMPDIR:-/tmp}/key-escrow.XXXXXX")" || { log "❌ mktemp failed."; exit 4; }
trap 'rm -rf "$WORK"' EXIT
{
    # armored on purpose: the DECRYPTED blob must be inspectable text at
    # restore time (gpg --import handles concatenated armored blocks fine).
    gpg --homedir "$GPG_HOME" --batch --yes --armor --export-secret-keys "$RECIPIENT" 2>/dev/null
    gpg --homedir "$GPG_HOME" --batch --yes --armor --export "$RECIPIENT" 2>/dev/null
} > "$WORK/pair.asc"
if [[ ! -s "$WORK/pair.asc" ]]; then
    log "❌ GPG export produced nothing for '${RECIPIENT}'."
    exit 4
fi
if ! printf '%s' "$PASSPHRASE" | gpg --homedir "$GPG_HOME" --batch --yes \
        --pinentry-mode loopback --passphrase-fd 0 \
        --symmetric --cipher-algo AES256 --output "$WORK/escrow.gpg" \
        "$WORK/pair.asc" 2>/dev/null; then
    log "❌ symmetric protection (gpg --symmetric AES256) failed."
    exit 4
fi
# the plaintext pair leaves the machine only inside the protected blob
shred -u "$WORK/pair.asc" 2>/dev/null || rm -f "$WORK/pair.asc"

# ── 1) host escrow copy (the doctor [11/12] target) ──────────────────────────
if ! mkdir -p "$(dirname "$ESCROW_PATH")"; then
    log "❌ could not create the escrow directory $(dirname "$ESCROW_PATH")."
    exit 4
fi
chmod 700 "$(dirname "$ESCROW_PATH")" 2>/dev/null || true
if ! install -m 600 "$WORK/escrow.gpg" "$ESCROW_PATH"; then
    log "❌ could not write the host escrow copy: ${ESCROW_PATH}."
    exit 4
fi
log "✅ host escrow copy written: ${ESCROW_PATH} ($(stat -c %s "$ESCROW_PATH") bytes, 600)"

# ── 2) central vault (when enabled — fail-closed on broken config) ──────────
if [[ "$CENTRAL_ENABLED" == "true" ]]; then
    _cerrs=""
    command -v rclone >/dev/null 2>&1 || _cerrs="${_cerrs}rclone not on PATH (install it on the host); "
    [[ -n "$CENTRAL_BUCKET" ]] || _cerrs="${_cerrs}BACKUP_CENTRAL_BUCKET unset; "
    for _v in TYPE ACCESS_KEY_ID SECRET_ACCESS_KEY ENDPOINT; do
        _env_name="RCLONE_CONFIG_CENTRAL_${_v}"
        [[ -n "${!_env_name:-}" ]] || _cerrs="${_cerrs}${_env_name} unset; "
    done
    if [[ -n "$_cerrs" ]]; then
        log "❌ central vault upload refused — broken central config: ${_cerrs}"
        exit 3
    fi
    VAULT_PATH="${CENTRAL_REMOTE}:${CENTRAL_BUCKET}/${DEPLOYMENT_ID}/vault/$(basename "$ESCROW_PATH")"
    # capture rc explicitly — `$?` inside `if ! cmd` would read the INVERTED
    # status ("exit 0" in a failure line is actively misleading at diagnosis)
    rclone copyto "$ESCROW_PATH" "$VAULT_PATH" --no-traverse --timeout 5m 2>/dev/null
    _vault_rc=$?
    if (( _vault_rc != 0 )); then
        log "❌ central vault upload FAILED (exit ${_vault_rc}) — the HOST copy is safe at ${ESCROW_PATH}; re-run this script once the central server is reachable."
        exit 5
    fi
    log "✅ central vault copy uploaded: ${VAULT_PATH}"
else
    log "ℹ️  central replication disabled — host escrow copy only (BACKUP_CENTRAL_ENABLED != true)."
fi

# ── one-time passphrase banner (only when generated HERE) ────────────────────
if (( GENERATED_PASS )); then
    echo ""
    echo "══════════════════════════════════════════════════════════════════"
    echo "  🔑 ESCROW PASSPHRASE — printed ONCE, never again:"
    echo "      ${PASSPHRASE}"
    echo "  Store it in your password manager OFF this server NOW."
    echo "  Without it the escrow copy cannot be opened (by design)."
    echo "══════════════════════════════════════════════════════════════════"
    echo ""
fi
exit 0
