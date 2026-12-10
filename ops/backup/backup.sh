#!/usr/bin/env bash
# ops/backup/backup.sh — نسخ احتياطي تلقائي + إرسال تيليغرام + رفع سحابي
# V4: VULN-6.7 — encrypted + signed backups before Telegram upload.
# V6 (PLAN_V4 Phase C / ADR-0018): cloud off-site via rclone — the
# authoritative target is now an S3-compatible remote (encrypt + sign BEFORE
# any upload — R11-cloud; Telegram demoted to immediate secondary + notify).
#
# الفرق عن V3:
#   - IFS='=' parser يكسر DATABASE_URL → تم الإصلاح بـ line%%=* / line#*=
#   - set -e محذوف من المستوى الأعلى، pg_dump يُنفَّذ بـ ( set -e; ... )
#   - http_code مُسجَّل دائماً بما فيها حالة الملف الكبير
#   - BACKUP_LOG موحّد من متغير واحد
#   - trap send_failure_alert EXIT يضمن الإبلاغ عن أي فشل
#
# VULN-6.7 (Phase 6) — CRITICAL: encrypted backups before Telegram upload.
#   - umask 077 — all created files are 600 by default
#   - GPG-encrypt the .sql.gz → .sql.gz.gpg BEFORE uploading to Telegram
#   - GPG detached signature → .sql.gz.gpg.sig uploaded alongside
#   - File permissions hardened (chmod 600 on the encrypted artifact)
#   - Refuse to upload plaintext if BACKUP_GPG_RECIPIENT is unset
#
# V4 Phase B: relocated scripts/backup.sh → ops/backup/backup.sh (git mv;
# PLAN_V4 §Phase B). Edits limited to the OPS_ENV seam + path references —
# every R11 security property of the chain is unchanged.
#
# V5 (Phase C / PLAN_V3 §Step C.2 — EVOLUTION, not rewrite; R-C1/R11):
#   - --tier daily|weekly|monthly|manual (default daily) → tiered artifact
#     naming db_backup_<tier>_<ts>.sql.gz.gpg + per-tier retention
#     (BACKUP_RETENTION_DAILY=7 / WEEKLY=28 / MONTHLY=180 days).
#   - --mode direct|exec (default direct): direct = pg_dump -h $POSTGRES_HOST
#     (sidecar path inside shop_network); exec = the legacy docker-exec path
#     (host-manual fallback). Both paths test-covered.
#   - --triggered-by <who> (internal, used by backup_trigger_poll.sh) —
#     recorded in the state registry as "schedule" (default) or "admin:<id>".
#   - GPG: every invocation now carries --homedir "${BACKUP_GPG_HOME:-$HOME/.gnupg}"
#     (container: /gnupg — see docker-compose.yml backup service).
#   - State registry (R-C3): /backups/backup_state.json written ATOMICALLY
#     (tmp+mv) after EVERY run — success AND failure (trap path) — with
#     history capped at 10. No secret material in state (R11).
#   Everything else (env parser, log(), failure-alert trap, GPG flow,
#   Authorization-header Telegram upload, shred, chmod 600) is unchanged.

set -uo pipefail

# VULN-6.7: Files created by this script (backups, sigs, temp files) must be 600.
umask 077

# [Phase B / PLAN_V4 §Step B.2] OPS_ENV seam: an explicit OPS_ENV (e.g.
# ops/ops.env) wins; the default resolves to the repo-root .env — two levels
# above ops/backup/ — byte-identical to the pre-move scripts/ default.
ENV_FILE="${OPS_ENV:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/.env}"
BACKUP_LOG="${BACKUP_LOG:-/var/log/bot_backup.log}"

# ── [V3] دالة log موحّدة ──────────────────────────────────────────────────────
log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" | tee -a "$BACKUP_LOG" 2>/dev/null || echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*"; }

# ── [V3] قراءة .env بأمان — يدعم القيم التي تحتوي = مثل DATABASE_URL ─────────
if [[ -f "$ENV_FILE" ]]; then
    while IFS= read -r line || [[ -n "$line" ]]; do
        [[ "$line" =~ ^[[:space:]]*# ]] && continue
        [[ -z "${line// }"           ]] && continue
        key="${line%%=*}"
        value="${line#*=}"
        # تنظيف علامات الاقتباس الخارجية فقط (لا يمسّ = داخل القيمة)
        if   [[ "$value" =~ ^\"(.*)\"$ ]]; then value="${BASH_REMATCH[1]}"
        elif [[ "$value" =~ ^\'(.*)\'$ ]]; then value="${BASH_REMATCH[1]}"
        fi
        [[ "$key" =~ ^[A-Z_][A-Z0-9_]*$ ]] && export "$key=$value"
    done < "$ENV_FILE"
fi

# ── [V5 / Phase C] CLI: --tier / --mode / --triggered-by ─────────────────────
# لا توجد قيم من .env لهذه الخيارات — CLI فقط. الأرقام في triggered_by
# أرقام فقط (admin:<id>) — لا يُنفَّذ شيء منها إطلاقاً.
TIER="daily"
BACKUP_MODE="direct"
TRIGGERED_BY="${TRIGGERED_BY:-schedule}"
# [PHASE_7 / FLEET_MODE] رايات إضافية (عقد backends.py):
#   --deployment <id>  وضع الأسطول لزبون واحد (FLEET_MODE + loader)
#   --verify <name>    تحقق فقط: توقيع + فك تجريبي لنسخة محددة ثم خروج
#   --verify-last      نفسه لآخر نسخة (أي tier) — عقد botctl doctor
FLEET_TENANT_ID_CLI=""
VERIFY_TARGET=""
VERIFY_LATEST=false
PREV_ARG=""
for arg in "$@"; do
    case "$arg" in
        --tier)          ;; # القيمة تُلتقط في التكرار التالي
        --mode)          ;;
        --triggered-by)  ;;
        --deployment)    ;;
        --verify)        ;;
        --verify-last)   VERIFY_LATEST=true ;;
        --tier=*)        TIER="${arg#*=}" ;;
        --mode=*)        BACKUP_MODE="${arg#*=}" ;;
        --triggered-by=*) TRIGGERED_BY="${arg#*=}" ;;
        --deployment=*)  FLEET_TENANT_ID_CLI="${arg#*=}" ;;
        --verify=*)      VERIFY_TARGET="${arg#*=}" ;;
        *)
            # قيمة الـ flag السابق (شكل: backup.sh --tier daily)
            case "$PREV_ARG" in
                --tier)          TIER="$arg" ;;
                --mode)          BACKUP_MODE="$arg" ;;
                --triggered-by)  TRIGGERED_BY="$arg" ;;
                --deployment)    FLEET_TENANT_ID_CLI="$arg" ;;
                --verify)        VERIFY_TARGET="$arg" ;;
            esac
            ;;
    esac
    PREV_ARG="$arg"
done
case "$TIER" in
    daily|weekly|monthly|manual|hourly) ;;
    *)
        echo "❌ [V5] --tier غير صالح: '${TIER}' (المسموح: daily|weekly|monthly|manual|hourly)"
        exit 1
        ;;
esac
case "$BACKUP_MODE" in
    direct|exec) ;;
    *)
        echo "❌ [V5] --mode غير صالح: '${BACKUP_MODE}' (المسموح: direct|exec)"
        exit 1
        ;;
esac
# [V5/R-C2] triggered_by يُكتب في state — قصره على محارف آمنة فقط
# (schedule | admin:<digits>)؛ أي شيء آخر يُعاد إلى "schedule".
if ! [[ "$TRIGGERED_BY" =~ ^[A-Za-z0-9:_-]{1,64}$ ]]; then
    TRIGGERED_BY="schedule"
fi

# ── [PHASE_7 / FLEET_MODE] درز وضع الأسطول — عقد backends.py الموثق ─────────
# --deployment <id> يفعّل وضع الزبون الواحد: يُحمّل fleet_env_loader.sh فوق
# بيئة المنصة (عزل BACKUP_DIR/keyring/مسار السحاب لكل زبون). يوضع هنا عمداً
# — بعد تنقية CLI وقبل كل الافتراضيات (BACKUP_DIR/GPG/السحاب) — كي تتقدم
# متغيرات الزبون عليها. بلا FLEET_MODE لا أثر إطلاقاً (المسار الأحادي كما هو).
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

BACKUP_DIR="${BACKUP_DIR:-/var/backups/telegram_shop}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-7}"
# [V5] per-tier retention (days). manual → يتبع قاعدة daily.
RETENTION_DAILY="${BACKUP_RETENTION_DAILY:-7}"
RETENTION_WEEKLY="${BACKUP_RETENTION_WEEKLY:-28}"
RETENTION_MONTHLY="${BACKUP_RETENTION_MONTHLY:-180}"
# [phase-2.T2.1] hourly retention is COUNT-based (not mtime-days): the newest
# N hourly artifacts are kept, older ones deleted. Default 24 ≈ one day of
# hourly backups (RPO 1h) — see hourly_retention_sweep below.
RETENTION_HOURLY="${BACKUP_RETENTION_HOURLY:-24}"
TIMESTAMP=$(date +"%Y%m%d_%H%M%S")
# [V5] tiered artifact name — db_backup_<tier>_<ts>.sql.gz(.gpg)
BACKUP_FILE="${BACKUP_DIR}/db_backup_${TIER}_${TIMESTAMP}.sql.gz"

DB_HOST="${POSTGRES_HOST:-localhost}"
DB_PORT="${POSTGRES_PORT:-5432}"
DB_NAME="${POSTGRES_DB:-telegram_shop}"
DB_USER="${POSTGRES_USER:-postgres}"
# [DEV-11-A — Phase 11] honor POSTGRES_CONTAINER exactly like restore.sh does
# (restore.sh: DB_CONTAINER="${POSTGRES_CONTAINER:-telegram_shop_db2}"). The old
# hardcoded `docker exec telegram_shop_db2` targeted the PRODUCTION container
# name even on the isolated test stack (docker-compose.test-bot.yml renames the
# container to test_bot-db2), so `bash ops/backup/backup.sh` on the test host
# would pg_dump the wrong (or a nonexistent) container. Default stays
# byte-compatible with production; nothing is weakened.
DB_CONTAINER="${POSTGRES_CONTAINER:-telegram_shop_db2}"
export PGPASSWORD="${POSTGRES_PASSWORD:-}"

TELEGRAM_MAX_SIZE_MB=50
BACKUP_SUCCESS=false     # flag للـ trap — يمنع إشعار فشل زائف عند النجاح
FAILURE_REASON=""        # [V5] يُملأ عند كل نقطة فشل — يُكتب في state registry

# VULN-6.7: GPG encryption configuration
BACKUP_GPG_RECIPIENT="${BACKUP_GPG_RECIPIENT:-}"
BACKUP_SIGNING_KEYID="${BACKUP_SIGNING_KEYID:-}"
# [V5] GPG homedir: container sidecar → /gnupg (bind-mounted from
# ${BACKUP_GPG_HOME} on the host); host-manual → ~/.gnupg default.
GPG_HOMEDIR="${BACKUP_GPG_HOME:-$HOME/.gnupg}"
ENCRYPTED_FILE="${BACKUP_FILE}.gpg"
SIGNATURE_FILE="${ENCRYPTED_FILE}.sig"

# ── [V6 / Phase C / ADR-0018] Cloud off-site configuration ──────────────────
# The authoritative off-site target is an S3-compatible remote via rclone.
# Cloud is ENABLED by the operator in .env (BACKUP_CLOUD_ENABLED=true); when
# unset (the test sandbox, host-manual v3 layout) it defaults to false —
# preserving the v5 behavior (Telegram-only) so existing tests stay green.
# R-C6 fail-closed: enabled BUT missing/broken config → exit 1 at startup,
# never silently skip the authoritative target.
BACKUP_CLOUD_ENABLED="${BACKUP_CLOUD_ENABLED:-false}"
BACKUP_CLOUD_REMOTE="${BACKUP_CLOUD_REMOTE:-offsite}"
BACKUP_CLOUD_PATH="${BACKUP_CLOUD_PATH:-}"
# cloud_sync.sh location: auto-detect (sidecar layout /ops/cloud/ OR host
# layout ops/backup/../cloud/). Override via CLOUD_SYNC_SCRIPT for custom
# layouts. The sidecar also receives the path via compose env pin.
CLOUD_SYNC_SCRIPT="${CLOUD_SYNC_SCRIPT:-}"
if [[ -z "$CLOUD_SYNC_SCRIPT" ]]; then
    if [[ -f "$(dirname "${BASH_SOURCE[0]}")/cloud/cloud_sync.sh" ]]; then
        CLOUD_SYNC_SCRIPT="$(dirname "${BASH_SOURCE[0]}")/cloud/cloud_sync.sh"
    elif [[ -f "$(dirname "${BASH_SOURCE[0]}")/../cloud/cloud_sync.sh" ]]; then
        CLOUD_SYNC_SCRIPT="$(dirname "${BASH_SOURCE[0]}")/../cloud/cloud_sync.sh"
    else
        CLOUD_SYNC_SCRIPT="/ops/cloud/cloud_sync.sh"
    fi
fi

mkdir -p "$BACKUP_DIR"

# ── [PHASE_7] وضع التحقق فقط: --verify <name> / --verify-last ──────────────
# عقد backends.py (backup_final_verified / verify_backup): تحقق التوقيع
# (fail-closed: لا .sig = رفض) + فك تجريبي إلى /dev/null (لا نص مكشوف على
# القرص — R11) ثم طباعة VERIFIED وخروج. لا نسخ ولا تنبيهات في هذا الوضع.
if [[ "$VERIFY_LATEST" == "true" || -n "$VERIFY_TARGET" ]]; then
    if [[ -n "$VERIFY_TARGET" ]]; then
        if ! [[ "$VERIFY_TARGET" =~ ^db_backup_[a-z]+_[0-9A-Za-zTZ._-]+\.sql\.gz\.gpg$ ]]; then
            echo "❌ [verify] اسم نسخة غير صالح: '${VERIFY_TARGET}' (المسموح: db_backup_<tier>_<ts>.sql.gz.gpg)"
            exit 1
        fi
        VERIFY_FILE="${BACKUP_DIR}/${VERIFY_TARGET}"
        if [[ ! -f "$VERIFY_FILE" ]]; then
            echo "❌ [verify] النسخة غير موجودة: ${VERIFY_FILE}"
            exit 1
        fi
    else
        VERIFY_FILE="$(ls -1t "${BACKUP_DIR}"/db_backup_*.sql.gz.gpg 2>/dev/null | head -1 || true)"
        if [[ -z "$VERIFY_FILE" || ! -f "$VERIFY_FILE" ]]; then
            echo "❌ [verify] لا نسخ موجودة تحت ${BACKUP_DIR}"
            exit 1
        fi
    fi
    if [[ ! -f "${VERIFY_FILE}.sig" ]]; then
        echo "❌ [verify] ${VERIFY_FILE##*/} بلا توقيع (.sig مفقود) — رفض fail-closed"
        exit 1
    fi
    if ! gpg --batch --homedir "$GPG_HOMEDIR" --verify "${VERIFY_FILE}.sig" "$VERIFY_FILE" >/dev/null 2>&1; then
        echo "❌ [verify] فشل تحقق التوقيع لـ ${VERIFY_FILE##*/}"
        exit 1
    fi
    VERIFY_BYTES=$(gpg --batch --homedir "$GPG_HOMEDIR" --decrypt "$VERIFY_FILE" 2>/dev/null | wc -c)
    if [[ "${VERIFY_BYTES:-0}" -le 0 ]]; then
        echo "❌ [verify] الفك التجريبي فشل (المفتاح الخاص لا يفك ${VERIFY_FILE##*/})"
        exit 1
    fi
    echo "VERIFIED ${VERIFY_FILE##*/} (signature OK, decrypt OK, ${VERIFY_BYTES} bytes plaintext-probe)"
    exit 0
fi

# ── [V6 / R-C6] Cloud config validation (fail-closed at startup) ────────────
# Runs ONLY when cloud is explicitly enabled. Verifies rclone is installed,
# the remote path is set, and the rclone env-config vars for the named remote
# are present. A missing/broken config with BACKUP_CLOUD_ENABLED=true → exit 1
# BEFORE pg_dump — the authoritative target must never be silently skipped.
_validate_cloud_config() {
    [[ "$BACKUP_CLOUD_ENABLED" != "true" ]] && return 0
    local errs=""
    if ! command -v rclone >/dev/null 2>&1; then
        errs="${errs}rclone not on PATH (install in ops/backup/Dockerfile); "
    fi
    if [[ -z "$BACKUP_CLOUD_PATH" ]]; then
        errs="${errs}BACKUP_CLOUD_PATH unset; "
    fi
    # rclone env-config: RCLONE_CONFIG_<REMOTE>_TYPE / _ACCESS_KEY_ID /
    # _SECRET_ACCESS_KEY must be set. _PROVIDER/_ENDPOINT/_REGION are optional
    # per provider (e.g. AWS S3 needs no endpoint).
    local remote_upper
    remote_upper="$(printf '%s' "$BACKUP_CLOUD_REMOTE" | tr '[:lower:]' '[:upper:]')"
    for var in TYPE ACCESS_KEY_ID SECRET_ACCESS_KEY; do
        local env_name="RCLONE_CONFIG_${remote_upper}_${var}"
        if [[ -z "${!env_name:-}" ]]; then
            errs="${errs}${env_name} unset; "
        fi
    done
    if [[ -n "$errs" ]]; then
        echo "❌ [V6] BACKUP_CLOUD_ENABLED=true but cloud config is broken: ${errs}"
        echo "   R11-cloud: the authoritative off-site target must never be silently skipped."
        echo "   Either fix the config or set BACKUP_CLOUD_ENABLED=false (logged opt-out)."
        FAILURE_REASON="cloud config broken: ${errs}"
        exit 1
    fi
    log "☁️  [V6] cloud off-site ENABLED (remote=${BACKUP_CLOUD_REMOTE}, path=${BACKUP_CLOUD_PATH})."
}
_validate_cloud_config

# ── [V5 / Phase C] State registry (R-C3) ─────────────────────────────────────
# backup_state.json — atomic (tmp+mv), secret-free (R11), history capped at 10.
# الكاتب يُصدِر دائماً صيغة canonical سطر-واحد بقيم آمنة المحارف فقط
# (ISO timestamps / أسماء artifacts / hex sha256 / ok|failed / admin:<digits>)
# لذا فإن استرجاع last_success وhistory بـ grep/sed موثوق.
STATE_FILE="${BACKUP_DIR}/backup_state.json"
HISTORY_MAX=10

_sanitize_state_text() {
    # قصر النص على محارف لا تكسر JSON canonical (لا اقتباسات/أقواس/أسطر جديدة)
    printf '%s' "$1" | tr -d '"{}[]' | tr '\n\r' '  ' | cut -c1-200
}

write_state() {
    # write_state <ok|failed|ok-with-warning> [reason] [artifact] [size_bytes] [sha256]
    # [V6 / Phase C] the targets matrix is read from the global TARGETS_JSON
    # (set by the success path after Telegram + cloud upload). Defaults to
    # both-skipped (failure trap / early-exit paths).
    local status="$1" reason artifact size_bytes sha
    reason="$(_sanitize_state_text "${2:-}")"
    artifact="$(_sanitize_state_text "${3:-}")"
    size_bytes="${4:-0}"
    sha="${5:-}"
    # [V6] targets matrix from the global TARGETS_JSON (set by the success
    # path). Separate assignment because bash parameter-expansion defaults
    # do not brace-match: a default containing a closing brace would leak a
    # literal brace when the variable is set. The empty-default form keeps
    # us safe under set -u, and the fallback literal is applied separately.
    local targets="${TARGETS_JSON:-}"
    [[ -z "$targets" ]] && targets='{"telegram":"skipped","cloud":"skipped"}'
    local ts iso_success="" history_items="" new_item json
    local count_daily count_weekly count_monthly
    ts="$(date -u +'%Y-%m-%dT%H:%M:%SZ')"

    # استرجاع last_success وhistory من الملف الكانوني الحالي (إن وُجد)
    if [[ -f "$STATE_FILE" ]]; then
        iso_success="$(grep -o '"last_success":"[^"]*"' "$STATE_FILE" 2>/dev/null | head -1 | cut -d'"' -f4)"
        # الملف الكانوني ينتهي بـ ..."history":[<entries>]} — نقتطع القوسين الختاميين ]} للجذر
        history_items="$(sed -n 's/^.*"history":\[//p' "$STATE_FILE" 2>/dev/null | sed 's/]}$//')"
    fi
    if [[ "$status" == "ok" || "$status" == "ok-with-warning" ]]; then
        iso_success="$ts"
    fi

    # المدخل الجديد (الأحدث أولاً)
    new_item="{\"ts\":\"$ts\",\"tier\":\"$TIER\",\"status\":\"$status\",\"bytes\":$size_bytes"
    [[ -n "$reason" ]] && new_item="$new_item,\"reason\":\"$reason\""
    new_item="$new_item}"

    # append + cap (bash-only؛ لا اعتماد على awk/jq غير متوفرين في alpine sidecar)
    if [[ -n "$history_items" ]]; then
        history_items="$new_item,$history_items"
        # فصل المدخلات على حدود },{ — يجب تهريب الأقواس في النمط وإلا أنهى
        # bash التوسيع عند أول } (سلوك متحقَّق منه)، والسطر الجديد عبر متغير
        # لأن حقل الاستبدال لا يفسّر $'\n' مباشرة. إعادة الوصل تكون بـ '},{'
        # نفسها — الأقواس استُهلكت عند الفصل فيجب إرجاعها (وإلا اندمجت
        # المدخلات في كائن واحد بمفاتيح مكرَّرة).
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
        # عند إسقاط مدخلات قديمة: آخر مدخل محتفَظ به فقد } الختامية (كانت
        # جزءاً من الحد },{ الذي استُهلك عند الفصل) — أرجِعها ليصبح JSON سليماً.
        if [[ -n "$kept" && "$kept" != *"}" ]]; then
            kept="$kept}"
        fi
        history_items="$kept"
    else
        history_items="$new_item"
    fi

    # عدد artifacts لكل tier (manual غير مُدرَج في tier_counts)
    # [phase-2.T2.1] hourly يُدرَج كسائر الطبقات
    count_daily=$(find "$BACKUP_DIR" -maxdepth 1 -name 'db_backup_daily_*.sql.gz.gpg' 2>/dev/null | wc -l)
    count_weekly=$(find "$BACKUP_DIR" -maxdepth 1 -name 'db_backup_weekly_*.sql.gz.gpg' 2>/dev/null | wc -l)
    count_monthly=$(find "$BACKUP_DIR" -maxdepth 1 -name 'db_backup_monthly_*.sql.gz.gpg' 2>/dev/null | wc -l)
    count_hourly=$(find "$BACKUP_DIR" -maxdepth 1 -name 'db_backup_hourly_*.sql.gz.gpg' 2>/dev/null | wc -l)

    json="{\"last_attempt\":\"$ts\",\"last_success\":\"$iso_success\",\"last_status\":\"$status\","
    json="$json\"last_error\":\"$reason\",\"last_artifact\":\"$artifact\",\"last_size_bytes\":$size_bytes,"
    json="$json\"sha256\":\"$sha\",\"triggered_by\":\"$(_sanitize_state_text "$TRIGGERED_BY")\","
    json="$json\"targets\":$targets,"
    json="$json\"tier_counts\":{\"daily\":$count_daily,\"weekly\":$count_weekly,\"monthly\":$count_monthly,\"hourly\":$count_hourly},"
    json="$json\"history\":[$history_items]}"

    # كتابة ذرّية: tmp ثم mv (R-C3) — umask 077 يضمن 600 على الـ tmp
    if printf '%s\n' "$json" > "$STATE_FILE.tmp.$$" 2>/dev/null; then
        mv -f "$STATE_FILE.tmp.$$" "$STATE_FILE"
        # [fix-20261118 cross-visibility] حاوية البوت (botuser، زمرة 2999)
        # تقرأ ملف الحالة (watchdog + لوحة النسخ + زر التنزيل) — /backups
        # بلا setgid فالمجموعة الافتراضية "backup" وحدها؛ نُنسبه لزمرة 2999
        # المشترَكة (backupcmd) ونجعله مقروءاً للزمرة. المحتوى secret-free (R11).
        chgrp 2999 "$STATE_FILE" 2>/dev/null || true
        chmod 640 "$STATE_FILE" 2>/dev/null || true
    else
        log "⚠️  [V5] تعذّرت كتابة state registry (${STATE_FILE}) — النسخة نفسها سليمة."
        rm -f "$STATE_FILE.tmp.$$"
    fi
    return 0
}

# ── [V3] دالة إشعار الفشل — تُستدعى تلقائياً عبر trap ───────────────────────
send_failure_alert() {
    [[ "$BACKUP_SUCCESS" == "true" ]] && return 0
    # [V5 / R-C3] الفشل يجب أن يكون مرئياً في state registry أيضاً — قبل أي
    # شيء آخر (حتى لو فشل إرسال التنبيه نفسه).
    write_state "failed" "${FAILURE_REASON:-unknown}"
    # [phase-2.T2.1] العزل الإشاري مقصود: الطبقة الساعية لا ترسل شيئًا إلى
    # تيليجرام إطلاقًا — ولا حتى تنبيه الفشل. السجل + state registry هما
    # المظهر (يظهر الفشل في /metrics كمقياس متقادم/فاشل، R-C3).
    if [[ "$TIER" == "hourly" ]]; then
        log "⚠️  [V7/hourly] failure recorded in backup_state.json ONLY (Telegram isolation by design — no alert sent)."
        return 0
    fi
    local token="${BOT_TOKEN:-}"
    local channel="${ADMIN_REPORT_CHANNEL_ID:-}"
    if [[ -z "$token" || -z "$channel" ]]; then
        log "⚠️  لا يمكن إرسال إشعار الفشل — BOT_TOKEN أو ADMIN_REPORT_CHANNEL_ID غير محدد."
        return 0
    fi
    local fail_text
    fail_text="$(cat <<EOF
فشل Backup اليومي | Daily Backup FAILED
📅 $(date '+%Y-%m-%d %H:%M UTC')
━━━━━━━━━━━━━━━━━━━━━
❌ فشلت عملية النسخ الاحتياطي على السيرفر
❌ Daily backup process failed on server
🗄️ DB: ${DB_NAME}
📁 المسار المتوقع: ${BACKUP_FILE}
⚠️ تصرّف فوراً — لا توجد نسخة احتياطية لليوم
⚠️ Action required — no backup exists for today
EOF
)"
    curl -s -o /dev/null \
        --max-time 30 \
        -d "chat_id=${channel}" \
        -d "parse_mode=HTML" \
        --data-urlencode "text=${fail_text}" \
        "https://api.telegram.org/bot${token}/sendMessage" || true
    log "🚨 تم إرسال إشعار الفشل لتيليغرام."
}

trap send_failure_alert EXIT

# ─────────────────────────────────────────────────────────────────────────────
log "🔵 بدء النسخ الاحتياطي: ${DB_NAME} (tier=${TIER}, mode=${BACKUP_MODE}, triggered_by=${TRIGGERED_BY})"

# [V3] pg_dump في subshell بـ set -e الخاص به — الفشل ينتقل للـ parent عبر exit code
# [PHASE8C-FIX H8] توحيد طريقة الوصول للـ DB مع restore.sh — كلا السكربتين يستخدم
# docker exec <DB_CONTAINER> للوصول لـ postgres client tools داخل container
# الـ DB. هذا يُلغي الحاجة لتثبيت postgresql-client على host VPS ويتماشى مع
# .dockerignore الذي يستثني ops/ من الـ image. backup.sh كان يستخدم docker
# exec مسبقاً (V3) — هذا التعليق يُوثِّق الاتساق مع restore.sh بعد إصلاح Phase 8C.
# [DEV-11-A] <DB_CONTAINER> بدل الاسم الصلب — انظر التعليق أعلاه عند تعريف المتغير.
# [V5 / Phase C] --mode direct (الافتراضي — مسار الـ sidecar داخل shop_network):
# pg_dump مباشرة عبر الشبكة بمتغيرات POSTGRES_HOST/PORT. exec يبقى كما هو
# للتشغيل اليدوي على الـ host (fallback) — كلا المسارين مُغطى بالاختبارات.
if [[ "$BACKUP_MODE" == "exec" ]]; then
    if ! ( set -e
           docker exec "$DB_CONTAINER" pg_dump -U "$DB_USER" "$DB_NAME" | gzip > "$BACKUP_FILE"
         ); then
        FAILURE_REASON="pg_dump failed (exec mode)"
        log "❌ فشل pg_dump — انتهى السكريبت."
        # VULN-6.7: shred the partial file if any
        [[ -f "$BACKUP_FILE" ]] && shred -u "$BACKUP_FILE" 2>/dev/null || rm -f "$BACKUP_FILE"
        exit 1
    fi
else
    if ! ( set -e
           pg_dump -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" "$DB_NAME" | gzip > "$BACKUP_FILE"
         ); then
        FAILURE_REASON="pg_dump failed (direct mode)"
        log "❌ فشل pg_dump — انتهى السكريبت."
        # VULN-6.7: shred the partial file if any
        [[ -f "$BACKUP_FILE" ]] && shred -u "$BACKUP_FILE" 2>/dev/null || rm -f "$BACKUP_FILE"
        exit 1
    fi
fi

# VULN-6.7: Restrict permissions on the plaintext backup immediately
chmod 600 "$BACKUP_FILE"

log "✅ تم حفظ النسخة: ${BACKUP_FILE}"
FILE_SIZE_MB=$(du -m "$BACKUP_FILE" | cut -f1)
FILE_SIZE_HUMAN=$(du -sh "$BACKUP_FILE" | cut -f1)
log "   الحجم: ${FILE_SIZE_HUMAN}"

# ── VULN-6.7: Encrypt backup BEFORE upload ──────────────────────────────────
# GPG-encrypt the .sql.gz to the recipient's public key. Without this step,
# anyone with channel access (or Telegram insiders) can read all PII.
if [[ -z "$BACKUP_GPG_RECIPIENT" ]]; then
    # [V4 Phase F / PLAN_V4 §Step F.3 (failure injection B) / R11 fail-closed]
    # With the cloud target ENABLED, an unset recipient means the authoritative
    # off-site copy (ADR-0018) cannot be produced — R11-cloud requires
    # encrypt + sign BEFORE any upload. The historical "ok, local-only"
    # outcome would SILENTLY SKIP the authoritative target: the exact failure
    # mode R-C6's fail-closed clause forbids. Refuse loudly instead:
    # state failed + non-zero exit + alert (the CI staging gate asserts this).
    if [[ "$BACKUP_CLOUD_ENABLED" == "true" ]]; then
        log "❌ [V6/R11] BACKUP_GPG_RECIPIENT unset while BACKUP_CLOUD_ENABLED=true — FAILING CLOSED."
        log "   The cloud is the authoritative off-site target (ADR-0018) — it must never be silently skipped."
        shred -u "$BACKUP_FILE" 2>/dev/null || rm -f "$BACKUP_FILE"
        FAILURE_REASON="BACKUP_GPG_RECIPIENT unset with cloud enabled (R11 fail-closed)"
        write_state "failed" "$FAILURE_REASON" "" 0 ""
        exit 1
    fi
    # [phase-2.T2.1] hourly + cloud disabled + no recipient: the tier's ONLY
    # target is the cloud and nothing can be encrypted — a local-only "ok"
    # would be fake success for this tier. Honest failure instead (the
    # local-only outcome stays valid for the Telegram-backed tiers below).
    if [[ "$TIER" == "hourly" ]]; then
        log "❌ [V7/hourly] BACKUP_GPG_RECIPIENT unset with cloud disabled — the hourly tier has NO uploadable target."
        shred -u "$BACKUP_FILE" 2>/dev/null || rm -f "$BACKUP_FILE"
        FAILURE_REASON="BACKUP_GPG_RECIPIENT unset — hourly tier cannot encrypt (cloud-only tier)"
        write_state "failed" "$FAILURE_REASON" "" 0 ""
        exit 1
    fi
    log "❌ VULN-6.7: BACKUP_GPG_RECIPIENT is not set — REFUSING to upload plaintext backup."
    log "   Set BACKUP_GPG_RECIPIENT in your .env (GPG key ID or email)."
    log "   The plaintext backup remains locally at: ${BACKUP_FILE}"
    log "   To upload manually: gpg -r \"<recipient>\" -e \"${BACKUP_FILE}\" && curl -F document=@\"${BACKUP_FILE}.gpg\" ..."
    # Don't exit non-zero — the local backup is fine, only the upload is refused.
    # But mark as success to avoid spurious failure alerts.
    # [V5] state registry: نسخة محلية فقط (non-encrypted, non-uploaded) —
    # تُسجَّل ok مع بيان حجمها النصي الواضح.
    # [V6] targets matrix: both skipped (no encryption → no upload to either).
    # (Cloud-disabled path ONLY — see the fail-closed branch above.)
    TARGETS_JSON='{"telegram":"skipped","cloud":"skipped"}'
    PLAINTEXT_BYTES=$(stat -c %s "$BACKUP_FILE" 2>/dev/null || echo 0)
    write_state "ok" "local-only (no BACKUP_GPG_RECIPIENT)" "${BACKUP_FILE##*/}" "$PLAINTEXT_BYTES" ""
    BACKUP_SUCCESS=true
    log "✅ النسخ الاحتياطي اكتمل (محلي فقط — لم يُشفَّر ولم يُرفع)."
    exit 0
fi

log "🔐 VULN-6.7: Encrypting backup with GPG (recipient: ${BACKUP_GPG_RECIPIENT})..."
if ! gpg --batch --yes --homedir "$GPG_HOMEDIR" --trust-model always --recipient "$BACKUP_GPG_RECIPIENT" \
         --output "$ENCRYPTED_FILE" --encrypt "$BACKUP_FILE"; then
    log "❌ VULN-6.7: GPG encryption failed — refusing to upload plaintext."
    FAILURE_REASON="gpg encryption failed"
    # Keep the local plaintext so admin can manually retry, but mark success=false
    # so the failure alert fires.
    exit 1
fi

# VULN-6.7: shred the plaintext file — only the encrypted copy should persist
shred -u "$BACKUP_FILE" 2>/dev/null || rm -f "$BACKUP_FILE"
# [fix-20261118 cross-visibility] الملف مُشفَّر أصلًا (ويُرفَع لقناة عامة)
# فإتاحة قراءته لزمرة 2999 آمنة — زر التنزيل في اللوحة يقرؤه لإرساله للمالك.
chgrp 2999 "$ENCRYPTED_FILE" 2>/dev/null || true
chmod 640 "$ENCRYPTED_FILE"

ENCRYPTED_SIZE_HUMAN=$(du -sh "$ENCRYPTED_FILE" | cut -f1)
ENCRYPTED_SIZE_BYTES=$(stat -c %s "$ENCRYPTED_FILE" 2>/dev/null || echo 0)
log "✅ Encrypted: ${ENCRYPTED_FILE} (${ENCRYPTED_SIZE_HUMAN})"

# VULN-6.7: detached signature for integrity verification on restore
if [[ -n "$BACKUP_SIGNING_KEYID" ]]; then
    log "✍️  VULN-6.7: Signing backup with key ${BACKUP_SIGNING_KEYID}..."
    if ! gpg --batch --yes --homedir "$GPG_HOMEDIR" --local-user "$BACKUP_SIGNING_KEYID" \
             --output "$SIGNATURE_FILE" --detach-sign "$ENCRYPTED_FILE"; then
        log "⚠️  VULN-6.7: GPG signing failed — backup will be uploaded WITHOUT signature."
        log "   Restore will not be able to verify authenticity (only integrity via decryption)."
        rm -f "$SIGNATURE_FILE"
    else
        # [fix-20261118 cross-visibility] التوقيع عام بطبيعته — مقروء لزمرة 2999
        chgrp 2999 "$SIGNATURE_FILE" 2>/dev/null || true
        chmod 640 "$SIGNATURE_FILE"
        log "✅ Signed: ${SIGNATURE_FILE}"
    fi
else
    log "ℹ️  VULN-6.7: BACKUP_SIGNING_KEYID not set — skipping detached signature."
    log "   Set BACKUP_SIGNING_KEYID to enable authenticity verification on restore."
fi

# ── [V5 / Phase C] حذف النسخ القديمة — لكل tier على حدة ──────────────────────
# (المشفَّرة فقط — النصوص الواضحة حُذفت أعلاه بواسطة shred)
# manual يتبع قاعدة retention الـ daily.
case "$TIER" in
    daily|manual)   TIER_RETENTION="$RETENTION_DAILY" ;;
    weekly)         TIER_RETENTION="$RETENTION_WEEKLY" ;;
    monthly)        TIER_RETENTION="$RETENTION_MONTHLY" ;;
    hourly)         TIER_RETENTION="$RETENTION_HOURLY" ;;
    *)              TIER_RETENTION="$RETENTION_DAILY" ;;
esac
if [[ "$TIER" == "hourly" ]]; then
    # [phase-2.T2.1] hourly retention is COUNT-based: keep the newest
    # BACKUP_RETENTION_HOURLY (default 24) encrypted artifacts and delete the
    # older ones (+ their .sig). Artifact names embed %Y%m%d_%H%M%S so lexical
    # sort == chronological order — no mtime games.
    _h_total=$(find "$BACKUP_DIR" -maxdepth 1 -name 'db_backup_hourly_*.sql.gz.gpg' 2>/dev/null | wc -l)
    if (( _h_total > RETENTION_HOURLY )); then
        _h_victims=$(find "$BACKUP_DIR" -maxdepth 1 -name 'db_backup_hourly_*.sql.gz.gpg' 2>/dev/null \
            | sort | head -n $((_h_total - RETENTION_HOURLY)))
        _h_deleted=0
        while IFS= read -r _hf; do
            [[ -z "$_hf" ]] && continue
            rm -f "$_hf" "${_hf}.sig"
            _h_deleted=$((_h_deleted + 1))
        done <<< "$_h_victims"
        if (( _h_deleted > 0 )); then
            log "🗑️  [V7/hourly] حذفت ${_h_deleted} نسخة ساعية قديمة (أكثر من العدد ${RETENTION_HOURLY})"
        fi
    fi
else
DELETED=$(find "$BACKUP_DIR" -name "db_backup_${TIER}_*.sql.gz.gpg" -mtime +"$TIER_RETENTION" -print -delete 2>/dev/null | wc -l)
DELETED_SIG=$(find "$BACKUP_DIR" -name "db_backup_${TIER}_*.sql.gz.gpg.sig" -mtime +"$TIER_RETENTION" -print -delete 2>/dev/null | wc -l)
if [[ "$((DELETED + DELETED_SIG))" -gt 0 ]]; then
    log "🗑️  حُذفت ${DELETED} نسخة ${TIER} مشفَّرة قديمة + ${DELETED_SIG} توقيع (أكثر من ${TIER_RETENTION} أيام)"
fi
fi
# [V5] legacy sweep: بقايا v4 غير المُصنَّفة (db_backup_<ts> فقط، بلا tier) —
# نفس سلوك V4 القديم، مع استثناء ملفات الـ tiers حتى لا تُحذف مرتين
# بقاعدة daily الأقصر (يكسر retention الأطول لـ weekly/monthly).
DELETED_LEGACY=$(find "$BACKUP_DIR" -maxdepth 1 -name "db_backup_*.sql.gz.gpg" \
    ! -name "db_backup_daily_*" ! -name "db_backup_weekly_*" \
    ! -name "db_backup_monthly_*" ! -name "db_backup_manual_*" \
    ! -name "db_backup_hourly_*" \
    -mtime +"$RETENTION_DAYS" -print -delete 2>/dev/null | wc -l)
DELETED_LEGACY_SIG=$(find "$BACKUP_DIR" -maxdepth 1 -name "db_backup_*.sql.gz.gpg.sig" \
    ! -name "db_backup_daily_*" ! -name "db_backup_weekly_*" \
    ! -name "db_backup_monthly_*" ! -name "db_backup_manual_*" \
    ! -name "db_backup_hourly_*" \
    -mtime +"$RETENTION_DAYS" -print -delete 2>/dev/null | wc -l)
if [[ "$((DELETED_LEGACY + DELETED_LEGACY_SIG))" -gt 0 ]]; then
    log "🗑️  حُذفت ${DELETED_LEGACY} نسخة legacy غير مُصنَّفة + ${DELETED_LEGACY_SIG} توقيع (أكثر من ${RETENTION_DAYS} أيام)"
fi

# ── إرسال لتيليغرام (المشفَّر + التوقيع) ───────────────────────────────────────
# [V6 / Phase C] TELEGRAM_STATUS tracks ok|failed|skipped for the targets matrix.
TELEGRAM_STATUS="skipped"
send_to_telegram() {
    local token="${BOT_TOKEN:-}"
    local channel="${ADMIN_REPORT_CHANNEL_ID:-}"
    if [[ -z "$token" || -z "$channel" ]]; then
        log "⚠️  BOT_TOKEN أو ADMIN_REPORT_CHANNEL_ID غير محدد — تم تخطي الإرسال."
        TELEGRAM_STATUS="skipped"
        return 0
    fi
    if [[ "$FILE_SIZE_MB" -ge "$TELEGRAM_MAX_SIZE_MB" ]]; then
        log "⚠️  الملف أكبر من ${TELEGRAM_MAX_SIZE_MB}MB — سيُرسل إشعار نصي فقط."
        local notice_text
        notice_text="$(cat <<EOF
Backup يومي | Daily Backup (Encrypted)
📅 $(date '+%Y-%m-%d %H:%M UTC')
━━━━━━━━━━━━━━━━━━━━━
⚠️ الملف كبير جداً للإرسال (${ENCRYPTED_SIZE_HUMAN})
⚠️ File too large to send (${ENCRYPTED_SIZE_HUMAN})
📁 محفوظ محلياً (مشفَّر) | Saved locally (encrypted):
${ENCRYPTED_FILE}
🔐 GPG recipient: ${BACKUP_GPG_RECIPIENT}
✅ النسخة آمنة على السيرفر
✅ Backup is safe on server
EOF
)"
        # [phase-0.T0.1] path-style call (token in URL, no Authorization header) —
        # unified with the failure-alert call at L347. The container is single-user
        # and isolated; whoever owns the server owns .env, so the `ps` threat model
        # that motivated the abandoned Authorization style does not apply here.
        local http_code
        http_code=$(curl -s -o /dev/null -w "%{http_code}" \
            --max-time 30 \
            -d "chat_id=${channel}" \
            -d "parse_mode=HTML" \
            --data-urlencode "text=${notice_text}" \
            "https://api.telegram.org/bot${token}/sendMessage" || echo "timeout")
        if [[ "$http_code" == "200" ]]; then
            log "✅ تم إرسال الإشعار النصي بنجاح (HTTP 200)."
            TELEGRAM_STATUS="ok"
        else
            log "❌ فشل إرسال الإشعار النصي (HTTP ${http_code}) — النسخة محفوظة محلياً."
            TELEGRAM_STATUS="failed"
            # [phase-0.T0.3] record the first real cause — only if no earlier
            # failure point already set it (pg_dump / gpg).
            [[ -z "$FAILURE_REASON" ]] && FAILURE_REASON="telegram upload failed"
        fi
        return 0
    fi
    # [phase-0.T0.9] caption is honest about the authenticity proof: when the
    # detached signature file exists (BACKUP_SIGNING_KEYID set AND signing
    # succeeded), the caption says "Encrypted + signed"; otherwise it says
    # "Encrypted" only. The skipped/failed-signature warning above (L464) still
    # logs the degradation — this just keeps the Telegram card consistent with
    # the actual artifact on disk.
    local sign_status_line
    if [[ -f "$SIGNATURE_FILE" ]]; then
        sign_status_line="✅ النسخة مشفَّرة وموقَّعة | Encrypted + signed"
    else
        sign_status_line="🔐 النسخة مشفَّرة فقط | Encrypted (no signature — set BACKUP_SIGNING_KEYID)"
    fi
    local caption
    caption="$(cat <<EOF
Backup يومي | Daily Backup (Encrypted)
📅 $(date '+%Y-%m-%d %H:%M UTC')
📦 الحجم | Size: ${ENCRYPTED_SIZE_HUMAN}
🗄️ DB: ${DB_NAME}
🔐 GPG recipient: ${BACKUP_GPG_RECIPIENT}
━━━━━━━━━━━━━━━━━━━━━
${sign_status_line}
EOF
)"
    # [phase-0.T0.1] path-style call — unified with the failure-alert call at L347.
    local http_code
    http_code=$(curl -s -o /dev/null -w "%{http_code}" \
        --max-time 120 \
        -F "chat_id=${channel}" \
        -F "document=@${ENCRYPTED_FILE}" \
        -F "caption=${caption}" \
        -F "parse_mode=HTML" \
        "https://api.telegram.org/bot${token}/sendDocument" || echo "timeout")
    if [[ "$http_code" == "200" ]]; then
        log "✅ تم إرسال النسخة المشفَّرة لتيليغرام بنجاح (HTTP 200)."
        TELEGRAM_STATUS="ok"
    else
        log "❌ فشل إرسال تيليغرام (HTTP ${http_code}) — النسخة المحلية محفوظة."
        TELEGRAM_STATUS="failed"
        # [phase-0.T0.3] record the first real cause — only if no earlier
        # failure point already set it (pg_dump / gpg).
        [[ -z "$FAILURE_REASON" ]] && FAILURE_REASON="telegram upload failed"
    fi

    # [phase-0.T0.1] also upload the signature file for restore-time verification.
    # Path-style call — unified with the failure-alert call at L347.
    if [[ -f "$SIGNATURE_FILE" ]]; then
        local sig_http_code
        sig_http_code=$(curl -s -o /dev/null -w "%{http_code}" \
            --max-time 30 \
            -F "chat_id=${channel}" \
            -F "document=@${SIGNATURE_FILE}" \
            -F "caption=📝 Signature for ${ENCRYPTED_FILE##*/}" \
            "https://api.telegram.org/bot${token}/sendDocument" || echo "timeout")
        if [[ "$sig_http_code" == "200" ]]; then
            log "✅ تم إرسال التوقيع بنجاح."
        else
            log "⚠️  فشل إرسال التوقيع (HTTP ${sig_http_code}) — الاستعادة ستفشل في التحقق."
            # [V6] signature upload failure does not nullify the artifact upload
            # success — but it does degrade the restore-time authenticity proof.
            # Keep TELEGRAM_STATUS as-is (the artifact itself was uploaded).
        fi
    fi
}

if [[ "$TIER" == "hourly" ]]; then
    # [phase-2.T2.1] العزل الإشاري وفرٌ مقصود: الطبقة الساعية لا ترسل شيئًا
    # إلى تيليجرام إطلاقًا — TELEGRAM_STATUS يبقى "skipped" دائماً لهذه
    # الطبقة (غيابه ليس فشلاً ولا تحذيراً — مصفوفة الحالة أدناه تعامل
    # السحابة كفيصل وحيد).
    log "ℹ️  [V7/hourly] Telegram isolated by design for the hourly tier — no send attempted (TELEGRAM_STATUS=skipped)."
else
    send_to_telegram
fi

# ── [V6 / Phase C / ADR-0018] Cloud off-site upload (encrypt-then-upload) ────
# Runs AFTER Telegram (the immediate secondary). The cloud upload consumes the
# ALREADY-encrypted .sql.gz.gpg + .sig — R11-cloud: encrypt + sign BEFORE any
# upload, both targets. cloud_sync.sh returns 0/3/4; the matrix logic below
# decides the final status per ADR-0018:
#   both ok               → ok
#   telegram ok, cloud ok → ok
#   telegram failed, cloud ok → ok-with-warning (Telegram is no longer authoritative)
#   cloud failed          → failed (cloud is authoritative now; ADR-0018)
#   both failed           → failed
#   cloud skipped (disabled) → status follows telegram (v5 behavior)
CLOUD_STATUS="skipped"
if [[ "$BACKUP_CLOUD_ENABLED" == "true" ]]; then
    if [[ ! -f "$CLOUD_SYNC_SCRIPT" ]]; then
        log "❌ [V6] cloud_sync.sh not found at ${CLOUD_SYNC_SCRIPT} — cloud upload FAILED."
        CLOUD_STATUS="failed"
        # [phase-0.T0.3] record the first real cause.
        [[ -z "$FAILURE_REASON" ]] && FAILURE_REASON="cloud upload failed (cloud_sync.sh missing)"
    else
        log "☁️  [V6] invoking cloud_sync.sh (artifact=${ENCRYPTED_FILE##*/}, tier=${TIER})"
        bash "$CLOUD_SYNC_SCRIPT" "$ENCRYPTED_FILE" "$TIER"
        cloud_exit=$?
        case "$cloud_exit" in
            0)  CLOUD_STATUS="ok"; log "☁️  [V6] cloud upload ok." ;;
            4)  CLOUD_STATUS="ok"; log "☁️  [V6] cloud upload ok (retention warning — see cloud_state.json)." ;;
            3)  CLOUD_STATUS="failed"; log "❌ [V6] cloud upload FAILED (cloud_sync exit 3).";
                [[ -z "$FAILURE_REASON" ]] && FAILURE_REASON="cloud upload failed (cloud_sync exit 3)" ;;
            *)  CLOUD_STATUS="failed"; log "❌ [V6] cloud upload FAILED (cloud_sync exit ${cloud_exit}).";
                [[ -z "$FAILURE_REASON" ]] && FAILURE_REASON="cloud upload failed (cloud_sync exit ${cloud_exit})" ;;
        esac
    fi
else
    log "ℹ️  [V6] BACKUP_CLOUD_ENABLED != true — cloud off-site SKIPPED (logged opt-out, ADR-0015 v3 behavior)."
    # [phase-2.T2.1] السحابة هي الهدف الوحيد للطبقة الساعية — جدولتها مع
    # سحابة معطّلة تعني أن النسخة لا وجهة لها: تحذير صريح في السجل (لا
    # فشل صامت ولا نجاح زائف؛ الحالة أدناه ok-with-warning بسببه).
    if [[ "$TIER" == "hourly" ]]; then
        log "⚠️  [V7/hourly] cloud disabled — hourly tier has no target"
    fi
fi

# ── [V6] Compute the targets matrix + final status ──────────────────────────
TARGETS_JSON="{\"telegram\":\"${TELEGRAM_STATUS}\",\"cloud\":\"${CLOUD_STATUS}\"}"

FINAL_STATUS="ok"
if [[ "$TIER" == "hourly" ]]; then
    # [phase-2.T2.1] مصفوفة الحالة للطبقة الساعية (تصحيح الصدق المثبت في
    # PHASE_0): السحابة هي الفيصل — فشلها = failed؛ نجاحها = ok (غياب
    # تيليجرام مقصود وليس فشلاً)؛ تعطيلها = ok-with-warning بسبب التحذير
    # المسجّل أعلاه (cloud disabled — hourly tier has no target).
    if [[ "$CLOUD_STATUS" == "failed" ]]; then
        FINAL_STATUS="failed"
    elif [[ "$CLOUD_STATUS" == "ok" ]]; then
        FINAL_STATUS="ok"
    else
        FINAL_STATUS="ok-with-warning"
        [[ -z "$FAILURE_REASON" ]] && FAILURE_REASON="cloud disabled — hourly tier has no target"
    fi
elif [[ "$CLOUD_STATUS" == "failed" ]]; then
    # cloud is authoritative — its failure is a hard failure (ADR-0018).
    FINAL_STATUS="failed"
elif [[ "$TELEGRAM_STATUS" == "failed" ]]; then
    if [[ "$CLOUD_STATUS" == "ok" ]]; then
        FINAL_STATUS="ok-with-warning"
    else
        FINAL_STATUS="failed"
    fi
elif [[ "$TELEGRAM_STATUS" == "ok" && "$CLOUD_STATUS" == "ok" ]]; then
    FINAL_STATUS="ok"
elif [[ "$CLOUD_STATUS" == "skipped" ]]; then
    # cloud disabled — status follows telegram (v5 behavior).
    FINAL_STATUS="$TELEGRAM_STATUS"
fi

# ── [V5 / Phase C] كتابة state registry — مسار النجاح (R-C3) ────────────────
SHA256_HEX=$(sha256sum "$ENCRYPTED_FILE" 2>/dev/null | cut -d' ' -f1)
# [phase-0.T0.3] pass FAILURE_REASON through to the registry — for ok it is
# empty (no failure), for ok-with-warning it carries the diagnostic reason
# (e.g. "telegram upload failed"), for failed it carries the authoritative
# cause. This makes the matrix truthful in the persisted state, not just in
# the alert text.
write_state "$FINAL_STATUS" "${FAILURE_REASON}" "${ENCRYPTED_FILE##*/}" "$ENCRYPTED_SIZE_BYTES" "$SHA256_HEX"

# تحديث الـ flag — يمنع الـ trap من إرسال إشعار فشل زائف
if [[ "$FINAL_STATUS" == "ok" || "$FINAL_STATUS" == "ok-with-warning" ]]; then
    BACKUP_SUCCESS=true
    if [[ "$FINAL_STATUS" == "ok-with-warning" ]]; then
        log "⚠️  النسخ الاحتياطي اكتمل بتحذير (Telegram فشل، السحابة OK) | Backup OK with warning (Telegram failed, cloud OK)."
    else
        log "✅ النسخ الاحتياطي اكتمل بنجاح (مشفَّر + موقَّع + رفع مزدوج)."
    fi
else
    # FINAL_STATUS == failed — the trap will send the failure alert.
    # [phase-0.T0.3] FAILURE_REASON reflects the FIRST real cause recorded
    # during the run (set at each failure point: pg_dump, gpg, telegram, cloud).
    # Do NOT overwrite it here with a fixed string. Only default to a generic
    # message if no failure point set it (defensive — should not happen).
    if [[ -z "$FAILURE_REASON" ]]; then
        FAILURE_REASON="backup failed (no specific cause recorded)"
    fi
    log "❌ النسخ الاحتياطي فشل: ${FAILURE_REASON}"
fi
