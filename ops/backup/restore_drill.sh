#!/usr/bin/env bash
# ops/backup/restore_drill.sh — [Phase C / PLAN_V3 §Step C.3 / R-C2]
# [V4 Phase B] relocated scripts/restore_drill.sh → ops/backup/restore_drill.sh
# (git mv; OPS_ENV seam + path references only — R-C2 guards unchanged).
# [V4 Phase C / PLAN_V4 §Step C.4] --source cloud|local added (V-7 closure):
# the weekly drill now downloads the newest daily artifact from the cloud
# remote (rclone) when enabled+configured, proving the OFF-SITE chain
# restorable. Local-only drill stays the fallback (cloud disabled/unconfigured).
# Weekly automated restore-verification drill, run on the backup sidecar
# (ops/backup/cron/backup.crontab: 30 5 * * 0). Proves — end to end — that the
# newest DAILY artifact actually restores, with row counts that match the
# live DB, an intact audit chain, and the settings keys present.
#
# HARD GUARDS (R-C2 — the drill can NEVER touch the live DB):
#   * refuses to start if DRILL_DB == POSTGRES_DB (tested);
#   * only the newest db_backup_daily_*.sql.gz.gpg artifact is used;
#   * fail-closed signature policy identical to ops/backup/restore.sh:
#     missing .sig or failing gpg --verify → refusal, BEFORE any decrypt;
#     the automated drill has NO --allow-unsigned / --allow-plaintext escape
#     hatch (an automated verifier must not be weakenable);
#   * decrypt-to-pipe only — no plaintext on disk at any point (R11);
#   * the drill DB is dropped in ALL exit paths (cleanup trap).
#
# --source cloud|local (Phase C):
#   * cloud  — rclone copy the newest daily artifact + .sig from
#     $BACKUP_CLOUD_PATH/daily/ into a 600-perm tmp dir, then the identical
#     verify→decrypt→restore→row-count path. Default when cloud is
#     enabled AND configured (BACKUP_CLOUD_ENABLED=true + rclone present +
#     BACKUP_CLOUD_PATH set).
#   * local  — read the newest daily artifact from $BACKUP_DIR (the v3
#     behavior). Default when cloud is disabled or unconfigured.
#
# --dry-run: evaluates and prints the guards ONLY (no createdb/restore/
# dropdb, no Telegram, no state write) — implemented exactly for the
# docker-less guard test (PROMPT_PHASE_C STEP C.5) so the DRILL_DB refusal
# can be proven without a running PostgreSQL.
set -uo pipefail

# Temp/state files must be 600.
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

# CLI: --dry-run (guard evaluation only — see header)
#       --source cloud|local (Phase C — drill from the cloud remote or local)
#       --artifact <name> ([V4 Phase F] drill a NAMED local artifact instead of
#           the newest daily one — the CI failure-injection gate copies the
#           newest artifact, flips one byte in its .sig, and drills IT by
#           name to prove the fail-closed refusal. The name is validated
#           against the same closed charset the trigger protocol enforces;
#           only the LOCAL source is supported (a named cloud object is not
#           a production path). R-C2 guards are otherwise untouched.)
#       --deployment <id> ([PHASE_7/FLEET_MODE] drill for ONE fleet tenant —
#           loads fleet_env_loader.sh: per-tenant BACKUP_DIR/keyring/DRILL_DB;
#           the R-C2 guards below are untouched and keep applying.)
#       --post-restore-verify ([PHASE_7] read-only sanity battery on the
#           tenant's LIVE DB after a botctl restore — the backends.py
#           post_restore_verify contract: 14 ORM tables present in
#           information_schema + schema_migrations row + settings row.
#           Read-only SELECTs only; never mutates anything.)
DRY_RUN=false
DRILL_SOURCE=""
DRILL_ARTIFACT_NAME=""
FLEET_TENANT_ID_CLI=""
POST_RESTORE_VERIFY=false
PREV_ARG=""
for arg in "$@"; do
    case "$arg" in
        --dry-run) DRY_RUN=true ;;
        --source)  : ;; # value captured in next iteration
        --source=*) DRILL_SOURCE="${arg#*=}" ;;
        --artifact) : ;;
        --artifact=*) DRILL_ARTIFACT_NAME="${arg#*=}" ;;
        --deployment) : ;;
        --deployment=*) FLEET_TENANT_ID_CLI="${arg#*=}" ;;
        --post-restore-verify) POST_RESTORE_VERIFY=true ;;
    esac
    # capture --source/--artifact/--deployment <value> forms (the previous-arg pattern)
    case "$PREV_ARG" in
        --source)  DRILL_SOURCE="$arg" ;;
        --artifact) DRILL_ARTIFACT_NAME="$arg" ;;
        --deployment) FLEET_TENANT_ID_CLI="$arg" ;;
    esac
    PREV_ARG="$arg"
done
case "$DRILL_SOURCE" in
    cloud|local|"") ;;
    *)
        echo "❌ [drill] --source غير صالح: '${DRILL_SOURCE}' (المسموح: cloud|local)"
        exit 1
        ;;
esac
# [V4 Phase F] --artifact validation: closed charset (the trigger protocol's
# artifact pattern) and LOCAL source only — anything else is a hard usage
# refusal BEFORE any guard/state side effects.
if [[ -n "$DRILL_ARTIFACT_NAME" ]]; then
    if ! [[ "$DRILL_ARTIFACT_NAME" =~ ^db_backup_[a-z]+_[0-9A-Za-zTZ._-]+\.sql\.gz\.gpg$ ]]; then
        echo "❌ [drill] --artifact invalid pattern (allowed: db_backup_<tier>_<ts>.sql.gz.gpg): '${DRILL_ARTIFACT_NAME}'"
        exit 1
    fi
    if [[ "$DRILL_SOURCE" == "cloud" ]]; then
        echo "❌ [drill] --artifact supports the LOCAL source only (a named cloud object is not a production path)."
        exit 1
    fi
    DRILL_SOURCE="local"
fi

# ── [PHASE_7 / FLEET_MODE] درز وضع الأسطول — عقد backends.py الموثق ─────────
# --deployment <id>: تفعيل وضع الزبون الواحد (loader فوق بيئة المنصة) قبل
# ضبط DRILL_DB/BACKUP_DIR كي يتقدم دليل الزبون المعزول وقاعدة التدريب
# الخاصة به (shopbot_drill_<id>). حرس R-C2 (DRILL_DB != POSTGRES_DB) يظل
# يعمل بالبناء — البادئات مختلفة أصلاً. بلا FLEET_MODE لا أثر إطلاقاً.
if [[ -n "$FLEET_TENANT_ID_CLI" ]]; then
    export FLEET_MODE="true"
    export FLEET_TENANT_ID="$FLEET_TENANT_ID_CLI"
fi
if [[ "${FLEET_MODE:-}" == "true" ]]; then
    _fleet_loader="$(dirname "${BASH_SOURCE[0]}")/../fleet/fleet_env_loader.sh"
    [[ -f "$_fleet_loader" ]] || _fleet_loader="/ops/fleet/fleet_env_loader.sh"
    # shellcheck disable=SC1090
    source "$_fleet_loader"
fi

# ── [PHASE_7] --post-restore-verify: بطارية سلامة قراءة-فقط على القاعدة ────
# الحية للزبون (عقد post_restore_verify في backends.py — يُستدعى بعد
# botctl restore): جداول ORM الأربعة عشر موجودة في information_schema +
# سطر schema_migrations + سطر settings. SELECT قراءة فقط — لا يغيّر شيئاً.
if [[ "$POST_RESTORE_VERIFY" == "true" ]]; then
    DB_HOST="${POSTGRES_HOST:-localhost}"
    DB_PORT="${POSTGRES_PORT:-5432}"
    DB_NAME="${POSTGRES_DB:-telegram_shop}"
    DB_USER="${POSTGRES_USER:-postgres}"
    export PGPASSWORD="${POSTGRES_PASSWORD:-}"
    PRV_FAILS=0
    for _t in users categories products coupons orders financial_logs audit_logs cart_items settings pending_deposits payment_methods inventory_items referrals referral_commissions; do
        _n="$(psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" -t -A -c \
            "SELECT count(*) FROM information_schema.tables WHERE table_schema='public' AND table_name='${_t}'" 2>/dev/null || echo 0)"
        [[ "$_n" == "1" ]] || { echo "❌ [post-restore-verify] جدول مفقود: ${_t}"; PRV_FAILS=$((PRV_FAILS+1)); }
    done
    _mig="$(psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" -t -A -c \
        "SELECT count(*) FROM schema_migrations" 2>/dev/null || echo 0)"
    [[ "$_mig" -ge 1 ]] || { echo "❌ [post-restore-verify] schema_migrations فارغة/مفقودة"; PRV_FAILS=$((PRV_FAILS+1)); }
    _set="$(psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" -t -A -c \
        "SELECT count(*) FROM settings" 2>/dev/null || echo 0)"
    [[ "$_set" -ge 1 ]] || { echo "❌ [post-restore-verify] settings فارغة"; PRV_FAILS=$((PRV_FAILS+1)); }
    if [[ "$PRV_FAILS" -gt 0 ]]; then
        echo "❌ [post-restore-verify] فشل (${PRV_FAILS} بند/بنود حمراء) على ${DB_NAME}"
        exit 1
    fi
    echo "POST-RESTORE-VERIFY OK: 14 tables + schema_migrations + settings على ${DB_NAME}"
    exit 0
fi

DRILL_DB="${DRILL_DB:-shopbot_drill}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/telegram_shop}"
DB_HOST="${POSTGRES_HOST:-localhost}"
DB_PORT="${POSTGRES_PORT:-5432}"
DB_NAME="${POSTGRES_DB:-telegram_shop}"
DB_USER="${POSTGRES_USER:-postgres}"
export PGPASSWORD="${POSTGRES_PASSWORD:-}"
GPG_HOMEDIR="${BACKUP_GPG_HOME:-$HOME/.gnupg}"

# ── [PHASE_7 / FLEET_MODE] درز مدير المنصة لقاعدة التدريب فقط ────────────────
# في وضع الأسطول، دور الزبون بلا امتياز CREATEDB (عزل بالتصميم — لا يمكن
# لأي زبون إنشاء/إسقاط قواعد)، بينما createdb/dropdb يتطلبان الامتياز.
# المُحمّل (fleet_env_loader) يصدّر DRILL_ADMIN_USER/_PASSWORD من حساب مدير
# المنصة. المدير ينشئ قاعدة التدريب مملوكةً لدور الزبون (-O "$DB_USER")
# كي تُستعاد وتُفحص بدور الزبون نفسه — المدير لا يظهر في أي خطوة أخرى
# إطلاقاً (لا استعادة ولا عدّ ولا تدقيق بهويته). بلا DRILL_ADMIN_USER
# (النشر الواحد SAFE_LAUNCH) السلوك حرفياً كما كان: createdb/dropdb
# بدور التطبيق نفسه.
drill_createdb() {
    # createdb لقاعدة التدريب — بوسيط DRILL_DB العام (نفس الصيغة الحرفية
    # التي يحرسها اختبار البوابة الساكنة R-C2)
    if [[ -n "${DRILL_ADMIN_USER:-}" ]]; then
        PGPASSWORD="${DRILL_ADMIN_PASSWORD:-}" createdb \
            -h "$DB_HOST" -p "$DB_PORT" -U "$DRILL_ADMIN_USER" \
            -O "$DB_USER" "$DRILL_DB"
    else
        createdb -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" "$DRILL_DB"
    fi
}
drill_dropdb() {
    # dropdb لقاعدة التدريب في كل المسارات (الحرس R-C2)
    if [[ -n "${DRILL_ADMIN_USER:-}" ]]; then
        PGPASSWORD="${DRILL_ADMIN_PASSWORD:-}" dropdb \
            -h "$DB_HOST" -p "$DB_PORT" -U "$DRILL_ADMIN_USER" \
            --if-exists "$DRILL_DB"
    else
        dropdb -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" --if-exists "$DRILL_DB"
    fi
}

# ── [Phase C] Cloud config (for --source cloud defaulting + the download) ────
BACKUP_CLOUD_ENABLED="${BACKUP_CLOUD_ENABLED:-false}"
BACKUP_CLOUD_PATH="${BACKUP_CLOUD_PATH:-}"
# Default --source: cloud when enabled AND rclone present AND path set; else local.
_cloud_ready() {
    [[ "$BACKUP_CLOUD_ENABLED" == "true" ]] || return 1
    [[ -n "$BACKUP_CLOUD_PATH" ]] || return 1
    command -v rclone >/dev/null 2>&1 || return 1
    return 0
}
if [[ -z "$DRILL_SOURCE" ]]; then
    if _cloud_ready; then
        DRILL_SOURCE="cloud"
    else
        DRILL_SOURCE="local"
    fi
fi

STATE_FILE="${BACKUP_DIR}/drill_state.json"
DRILL_CREATED=false
DRILL_OK=false
FAILURE_REASON=""

# The 14 live ORM tables (migrate_schema.EXPECTED_TABLES — Phase B frozen set).
DRILL_TABLES="users categories products coupons orders financial_logs audit_logs cart_items settings pending_deposits payment_methods inventory_items referrals referral_commissions"
# Core settings keys that must survive any restore (config/settings.py DEFAULT_SETTINGS subset).
DRILL_SETTINGS_KEYS="dollar_rate,emergency_stop,store_mode,min_deposit"

# ── telegram notify (path-style call — token in URL, no Authorization header) ─
send_drill_notice() {
    # send_drill_notice <ok|failed> <text>
    local token="${BOT_TOKEN:-}"
    local channel="${ADMIN_REPORT_CHANNEL_ID:-}"
    if [[ -z "$token" || -z "$channel" ]]; then
        log "⚠️  [drill] BOT_TOKEN/ADMIN_REPORT_CHANNEL_ID unset — notice skipped."
        return 0
    fi
    local http_code
    http_code=$(curl -s -o /dev/null -w "%{http_code}" \
        --max-time 30 \
        -d "chat_id=${channel}" \
        -d "parse_mode=HTML" \
        --data-urlencode "text=$2" \
        "https://api.telegram.org/bot${token}/sendMessage" || echo "timeout")
    if [[ "$http_code" == "200" ]]; then
        log "✅ [drill] notice sent (HTTP 200)."
    else
        log "❌ [drill] notice failed (HTTP ${http_code})."
    fi
}

# ── drill state writer (atomic; secret-free; R-C3) ───────────────────────────
write_drill_state() {
    # write_drill_state <ok|failed> <reason> <tables_checked> <tables_ok> <audit_ok> <settings_ok> <duration_s>
    local status="$1" reason="$2" tables_checked="$3" tables_ok="$4"
    local audit_ok="$5" settings_ok="$6" duration_s="$7"
    reason="$(printf '%s' "$reason" | tr -d '"{}[]' | tr '\n\r' '  ' | cut -c1-200)"
    local ts json artifact_name
    ts="$(date -u +'%Y-%m-%dT%H:%M:%SZ')"
    artifact_name="${DRILL_ARTIFACT##*/}"
    # [Phase C] "source" records cloud|local — proves which chain was drilled.
    json="{\"last_run\":\"$ts\",\"last_status\":\"$status\",\"last_error\":\"$reason\","
    json="$json\"artifact\":\"$artifact_name\",\"drill_db\":\"$DRILL_DB\","
    json="$json\"source\":\"$DRILL_SOURCE\","
    json="$json\"tables_checked\":$tables_checked,\"tables_ok\":$tables_ok,"
    json="$json\"audit_chain_ok\":$audit_ok,\"settings_ok\":$settings_ok,"
    json="$json\"duration_seconds\":$duration_s}"
    if printf '%s\n' "$json" > "$STATE_FILE.tmp.$$" 2>/dev/null; then
        mv -f "$STATE_FILE.tmp.$$" "$STATE_FILE"
        # [fix-20261118 cross-visibility] watchdog البوت يقرأ drill_state.json
        chgrp 2999 "$STATE_FILE" 2>/dev/null || true
        chmod 640 "$STATE_FILE" 2>/dev/null || true
    else
        log "⚠️  [drill] could not write drill state (${STATE_FILE})."
        rm -f "$STATE_FILE.tmp.$$"
    fi
    return 0
}

# ── cleanup: the scratch DB must die in EVERY path (R-C2) ────────────────────
# [Phase C] also shred the cloud-download tmp dir if --source cloud was used.
cleanup_drill_db() {
    if [[ "$DRILL_CREATED" == "true" ]]; then
        if drill_dropdb 2>/dev/null; then
            log "🧹 [drill] scratch DB '${DRILL_DB}' dropped."
        else
            log "⚠️  [drill] failed to drop scratch DB '${DRILL_DB}' — manual cleanup needed."
        fi
        DRILL_CREATED=false
    fi
    if [[ -n "$DRILL_CLOUD_TMP" && -d "$DRILL_CLOUD_TMP" ]]; then
        rm -rf "$DRILL_CLOUD_TMP" 2>/dev/null
        DRILL_CLOUD_TMP=""
    fi
}
trap cleanup_drill_db EXIT

log "🔵 [drill] restore drill starting (drill_db=${DRILL_DB}, live_db=${DB_NAME})."

# ═════════════════════════════════════════════════════════════════════════════
# GUARD 1 — the drill must NEVER target the live DB (R-C2, hard refusal)
# ═════════════════════════════════════════════════════════════════════════════
if [[ -z "$DRILL_DB" || "$DRILL_DB" == "$DB_NAME" ]]; then
    echo "❌ [drill] REFUSING: DRILL_DB ('${DRILL_DB}') equals POSTGRES_DB ('${DB_NAME}') — the drill must never touch the live DB."
    log "❌ [drill] REFUSING: DRILL_DB == POSTGRES_DB ('${DB_NAME}')."
    FAILURE_REASON="DRILL_DB == POSTGRES_DB"
    if [[ "$DRY_RUN" == "true" ]]; then exit 1; fi
    write_drill_state "failed" "$FAILURE_REASON" 0 0 false false 0
    exit 1
fi

# ═════════════════════════════════════════════════════════════════════════════
# GUARD 2 — only the newest DAILY artifact (R-C2)
# [Phase C] --source cloud: rclone copy the newest daily artifact + .sig from
# $BACKUP_CLOUD_PATH/daily/ into a 600-perm tmp dir; --source local: read
# from $BACKUP_DIR (the v3 behavior). The tmp dir is shredded in cleanup.
# ═════════════════════════════════════════════════════════════════════════════
DRILL_CLOUD_TMP=""
DRILL_ARTIFACT=""
if [[ -n "$DRILL_ARTIFACT_NAME" ]]; then
    # [V4 Phase F] named-artifact path (local only — validated above): the
    # SAME fail-closed signature policy + scratch-DB guards apply; only the
    # newest-daily selection is bypassed, by explicit caller request.
    DRILL_ARTIFACT="${BACKUP_DIR}/${DRILL_ARTIFACT_NAME}"
    if [[ ! -f "$DRILL_ARTIFACT" ]]; then
        echo "❌ [drill] named artifact not found: ${DRILL_ARTIFACT}"
        log "❌ [drill] named artifact not found — cannot drill."
        FAILURE_REASON="named artifact not found (${DRILL_ARTIFACT_NAME})"
        if [[ "$DRY_RUN" == "true" ]]; then exit 1; fi
        write_drill_state "failed" "$FAILURE_REASON" 0 0 false false 0
        exit 1
    fi
    log "🎯 [drill] named artifact mode: ${DRILL_ARTIFACT_NAME} (local)"
elif [[ "$DRILL_SOURCE" == "cloud" ]]; then
    log "☁️  [drill] --source cloud: downloading newest daily artifact from ${BACKUP_CLOUD_PATH}/daily/"
    if ! _cloud_ready; then
        echo "❌ [drill] --source cloud requested but cloud is not ready (BACKUP_CLOUD_ENABLED=${BACKUP_CLOUD_ENABLED}, BACKUP_CLOUD_PATH=${BACKUP_CLOUD_PATH:+set}, rclone=$(command -v rclone >/dev/null 2>&1 && echo present || echo missing))."
        log "❌ [drill] --source cloud: cloud not ready — refusing."
        FAILURE_REASON="cloud not ready for --source cloud"
        if [[ "$DRY_RUN" == "true" ]]; then exit 1; fi
        write_drill_state "failed" "$FAILURE_REASON" 0 0 false false 0
        send_drill_notice "failed" "🔴 فشل Drill — السحابة غير جاهزة | Drill FAILED — cloud not ready for --source cloud"
        exit 1
    fi
    if [[ "$DRY_RUN" != "true" ]]; then
        DRILL_CLOUD_TMP="$(mktemp -d "${BACKUP_DIR}/drill-cloud.XXXXXX")"
        chmod 700 "$DRILL_CLOUD_TMP"
        # rclone copy with --include pattern + --max-age 26h to grab the newest
        # daily artifact + its .sig. --no-traverse for a small known set.
        if ! rclone copy "${BACKUP_CLOUD_PATH}/daily/" "$DRILL_CLOUD_TMP" \
                --include "db_backup_daily_*.sql.gz.gpg" \
                --include "db_backup_daily_*.sql.gz.gpg.sig" \
                --max-age 26h --no-traverse --timeout 5m 2>/dev/null; then
            log "❌ [drill] rclone copy from cloud FAILED — cannot drill from cloud."
            FAILURE_REASON="rclone copy failed (cloud download)"
            rm -rf "$DRILL_CLOUD_TMP" 2>/dev/null
            DRILL_CLOUD_TMP=""
            write_drill_state "failed" "$FAILURE_REASON" 0 0 false false 0
            send_drill_notice "failed" "🔴 فشل Drill — فشل تنزيل النسخة من السحابة | Drill FAILED — cloud download failed"
            exit 1
        fi
        DRILL_ARTIFACT="$(ls -1t "${DRILL_CLOUD_TMP}"/db_backup_daily_*.sql.gz.gpg 2>/dev/null | head -1 || true)"
        if [[ -z "$DRILL_ARTIFACT" || ! -f "$DRILL_ARTIFACT" ]]; then
            echo "❌ [drill] no daily backup artifact found in cloud (${BACKUP_CLOUD_PATH}/daily/)."
            log "❌ [drill] no daily artifact in cloud — cannot drill."
            FAILURE_REASON="no daily artifact in cloud"
            rm -rf "$DRILL_CLOUD_TMP" 2>/dev/null
            DRILL_CLOUD_TMP=""
            write_drill_state "failed" "$FAILURE_REASON" 0 0 false false 0
            send_drill_notice "failed" "🔴 فشل Drill — لا توجد نسخة daily في السحابة | Drill FAILED — no daily artifact in cloud"
            exit 1
        fi
        log "☁️  [drill] cloud artifact downloaded: ${DRILL_ARTIFACT##*/}"
    else
        # dry-run + --source cloud: cloud is ready but we skip the actual
        # download (no rclone I/O). Report no-artifact — the guards are what
        # the dry-run evaluates, and a real cloud dry-run needs the artifact
        # present locally already (the docker-marked functional test covers
        # the real download path).
        echo "❌ [drill] no daily backup artifact found in cloud (dry-run skips download)."
        log "❌ [drill] no daily artifact in cloud (dry-run)."
        exit 1
    fi
else
    # --source local (the v3 behavior)
    DRILL_ARTIFACT="$(ls -1t "${BACKUP_DIR}"/db_backup_daily_*.sql.gz.gpg 2>/dev/null | head -1 || true)"
    if [[ -z "$DRILL_ARTIFACT" || ! -f "$DRILL_ARTIFACT" ]]; then
        echo "❌ [drill] no daily backup artifact found in ${BACKUP_DIR}."
        log "❌ [drill] no daily artifact — cannot drill."
        FAILURE_REASON="no daily artifact"
        if [[ "$DRY_RUN" == "true" ]]; then exit 1; fi
        write_drill_state "failed" "$FAILURE_REASON" 0 0 false false 0
        send_drill_notice "failed" "🔴 فشل Drill الأسبوعي — لا توجد نسخة daily للتحقق | Weekly drill FAILED — no daily artifact found"
        exit 1
    fi
fi

# ═════════════════════════════════════════════════════════════════════════════
# GUARD 3 — fail-closed signature policy (identical to restore.sh; R-C2)
# Verify BEFORE decrypt; missing/failing .sig → refusal. No opt-out flags here.
# ═════════════════════════════════════════════════════════════════════════════
SIGNATURE_FILE="${DRILL_ARTIFACT}.sig"
if [[ ! -f "$SIGNATURE_FILE" ]]; then
    echo "❌ [drill] no signature file at ${SIGNATURE_FILE} — refusing (fail-closed)."
    log "❌ [drill] unsigned artifact refused."
    FAILURE_REASON="unsigned artifact"
    if [[ "$DRY_RUN" == "true" ]]; then exit 1; fi
    write_drill_state "failed" "$FAILURE_REASON" 0 0 false false 0
    send_drill_notice "failed" "🔴 فشل Drill — النسخة بلا توقيع (fail-closed) | Drill FAILED — artifact is unsigned"
    exit 1
fi
if ! gpg --homedir "$GPG_HOMEDIR" --verify "$SIGNATURE_FILE" "$DRILL_ARTIFACT" >/dev/null 2>&1; then
    echo "❌ [drill] signature verification FAILED — refusing (fail-closed)."
    log "❌ [drill] signature verification failed for ${DRILL_ARTIFACT}."
    FAILURE_REASON="signature verification failed"
    if [[ "$DRY_RUN" == "true" ]]; then exit 1; fi
    write_drill_state "failed" "$FAILURE_REASON" 0 0 false false 0
    send_drill_notice "failed" "🔴 فشل Drill — التوقيع غير صالح | Drill FAILED — signature invalid"
    exit 1
fi
log "✅ [drill] signature verified: ${DRILL_ARTIFACT}"

# ── dry-run stops here: guards evaluated, nothing touched ────────────────────
if [[ "$DRY_RUN" == "true" ]]; then
    echo "DRY-RUN guards OK: drill_db=${DRILL_DB} live_db=${DB_NAME} artifact=${DRILL_ARTIFACT} signature=verified"
    exit 0
fi

# ═════════════════════════════════════════════════════════════════════════════
# RESTORE into the scratch DB (decrypt-to-pipe — no plaintext on disk; R11)
# ═════════════════════════════════════════════════════════════════════════════
START_TS=$(date +%s)
TABLES_CHECKED=0
TABLES_OK=0
AUDIT_OK=false
SETTINGS_OK=false

drill_dropdb 2>/dev/null || true
if ! drill_createdb; then
    log "❌ [drill] createdb ${DRILL_DB} failed."
    write_drill_state "failed" "createdb failed" 0 0 false false 0
    send_drill_notice "failed" "🔴 فشل Drill — createdb فشل | Drill FAILED — createdb failed"
    exit 1
fi
DRILL_CREATED=true
log "✅ [drill] scratch DB created: ${DRILL_DB}"

if ! gpg --batch --homedir "$GPG_HOMEDIR" --decrypt "$DRILL_ARTIFACT" 2>/dev/null \
        | gunzip -c \
        | psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DRILL_DB" -v ON_ERROR_STOP=1 -q; then
    log "❌ [drill] restore into scratch DB failed."
    FAILURE_REASON="restore failed"
    cleanup_drill_db
    write_drill_state "failed" "$FAILURE_REASON" "$TABLES_CHECKED" "$TABLES_OK" false false 0
    send_drill_notice "failed" "🔴 فشل Drill — الاستعادة فشلت | Drill FAILED — restore into scratch DB failed"
    exit 1
fi
log "✅ [drill] artifact restored into ${DRILL_DB} (no plaintext on disk)."

# ═════════════════════════════════════════════════════════════════════════════
# ROW-COUNT COMPARISON — 14 tables, tolerance abs(src-dst) ≤ max(50, 2% src)
# (the live DB keeps moving during the drill; both counts are logged)
# ═════════════════════════════════════════════════════════════════════════════
for t in $DRILL_TABLES; do
    src="$(psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" -t -A -c "SELECT count(*) FROM ${t}" 2>/dev/null || echo "ERR")"
    dst="$(psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DRILL_DB" -t -A -c "SELECT count(*) FROM ${t}" 2>/dev/null || echo "ERR")"
    TABLES_CHECKED=$((TABLES_CHECKED + 1))
    if [[ "$src" == "ERR" || "$dst" == "ERR" ]]; then
        log "❌ [drill] table ${t}: count query failed (src=${src}, dst=${dst})."
        continue
    fi
    diff=$(( src > dst ? src - dst : dst - src ))
    tol=$(( src * 2 / 100 ))
    if (( tol < 50 )); then tol=50; fi
    log "   [drill] ${t}: src=${src} dst=${dst} diff=${diff} tol=${tol}"
    if (( diff <= tol )); then
        TABLES_OK=$((TABLES_OK + 1))
    else
        log "❌ [drill] table ${t}: OUT OF TOLERANCE (diff=${diff} > tol=${tol})."
    fi
done

# ═════════════════════════════════════════════════════════════════════════════
# AUDIT-CHAIN SPOT CHECK — hash completeness + immutability triggers survived
# ═════════════════════════════════════════════════════════════════════════════
AUDIT_UNHASHED="$(psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DRILL_DB" -t -A -c "SELECT count(*) FROM audit_logs WHERE row_hash IS NULL OR row_hash = ''" 2>/dev/null || echo "ERR")"
AUDIT_TRIGGERS="$(psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DRILL_DB" -t -A -c "SELECT count(*) FROM pg_trigger WHERE tgrelid = 'audit_logs'::regclass AND NOT tgisinternal" 2>/dev/null || echo "0")"
if [[ "$AUDIT_UNHASHED" == "0" && "$AUDIT_TRIGGERS" -ge 3 ]]; then
    AUDIT_OK=true
    log "✅ [drill] audit chain: 0 unhashed rows, ${AUDIT_TRIGGERS} immutability/hash triggers present."
else
    log "❌ [drill] audit chain spot check FAILED (unhashed=${AUDIT_UNHASHED}, triggers=${AUDIT_TRIGGERS})."
fi

# ═════════════════════════════════════════════════════════════════════════════
# SETTINGS-KEYS CHECK — core keys must exist in the restored copy
# ═════════════════════════════════════════════════════════════════════════════
SETTINGS_FOUND="$(psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DRILL_DB" -t -A -c \
    "SELECT count(*) FROM settings WHERE key IN ('${DRILL_SETTINGS_KEYS//,/','}')" 2>/dev/null || echo "0")"
if [[ "$SETTINGS_FOUND" -ge 4 ]]; then
    SETTINGS_OK=true
    log "✅ [drill] settings keys present (${SETTINGS_FOUND}/4 core keys)."
else
    log "❌ [drill] settings keys check FAILED (${SETTINGS_FOUND}/4)."
fi

DURATION=$(( $(date +%s) - START_TS ))

# ── drop the scratch DB BEFORE writing state (R-C2: never leaves residue) ────
cleanup_drill_db

# ═════════════════════════════════════════════════════════════════════════════
# VERDICT + state + notice
# ═════════════════════════════════════════════════════════════════════════════
if [[ "$TABLES_OK" -eq "$TABLES_CHECKED" && "$AUDIT_OK" == "true" && "$SETTINGS_OK" == "true" ]]; then
    DRILL_OK=true
    write_drill_state "ok" "" "$TABLES_CHECKED" "$TABLES_OK" true true "$DURATION"
    send_drill_notice "ok" "🟢 Drill أسبوعي ناجح | Weekly restore drill PASSED
📅 $(date '+%Y-%m-%d %H:%M UTC')
📦 Artifact: ${DRILL_ARTIFACT##*/}
🗄️ Tables: ${TABLES_OK}/${TABLES_CHECKED} within tolerance · audit chain ✓ · settings ✓ · ${DURATION}s"
    log "✅ [drill] PASSED — ${TABLES_OK}/${TABLES_CHECKED} tables OK."
    exit 0
else
    write_drill_state "failed" "tables ${TABLES_OK}/${TABLES_CHECKED}, audit=${AUDIT_OK}, settings=${SETTINGS_OK}" \
        "$TABLES_CHECKED" "$TABLES_OK" "$AUDIT_OK" "$SETTINGS_OK" "$DURATION"
    send_drill_notice "failed" "🔴 فشل Drill الأسبوعي | Weekly restore drill FAILED
📅 $(date '+%Y-%m-%d %H:%M UTC')
📦 Artifact: ${DRILL_ARTIFACT##*/}
🗄️ Tables: ${TABLES_OK}/${TABLES_CHECKED} · audit chain: ${AUDIT_OK} · settings: ${SETTINGS_OK} · ${DURATION}s"
    log "❌ [drill] FAILED — tables ${TABLES_OK}/${TABLES_CHECKED}, audit=${AUDIT_OK}, settings=${SETTINGS_OK}."
    exit 1
fi
