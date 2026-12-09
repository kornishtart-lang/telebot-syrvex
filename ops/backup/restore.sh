#!/usr/bin/env bash
# ops/backup/restore.sh — استعادة آمنة من نسخة احتياطية مشفَّرة
# [FIX: OPS-01] [VULN-6.7 — Phase 6: signature verification + GPG decrypt]
# [V4 Phase B] relocated scripts/restore.sh → ops/backup/restore.sh (git mv;
# OPS_ENV seam + path references only — R11 properties unchanged).
#
# [PHASE8C-FIX H6] استخدم docker exec telegram_shop_db2 psql بدل psql -h المباشر —
# [FIX 20261118-R1] مع الكشف التلقائي: داخل حاوية الـ sidecar لا يوجد docker
# أصلاً (CLI أو socket) فيُستخدم الوضع direct (psql -h عبر الشبكة) تلقائياً؛
# exec يبقى للمشغل على المضيف. انظر detect_restore_mode/_psql_run أدناه.
# Dockerfile يثبّت libpq5 فقط (مكتبة) ولا يثبّت postgresql-client، كما أن
# .dockerignore يستثني ops/ من الـ image. الطريقة الوحيدة لاستدعاء psql
# دون تثبيت إضافي على host VPS هي docker exec داخل container الـ DB.
#
# [PHASE8C-FIX H7] أضف DROP SCHEMA public CASCADE; CREATE SCHEMA public;
# قبل pipe الاستعادة — يمنع تعارضات PK أو الدمج الصامت للبيانات القديمة
# مع الجديدة عند INSERT في جداول موجودة.
#
# VULN-6.7 (Phase 6) — Encrypted backup support:
#   - Verify GPG detached signature (.sig) BEFORE decrypting — prevents
#     tampering / malicious backup injection.
#   - Decrypt .sql.gz.gpg → .sql.gz via GPG to a pipe (no plaintext on disk).
#   - Refuse to restore if signature is missing or fails verification.
#   - Refuse to restore plaintext backups unless --allow-plaintext is passed.
#
# الاستخدام:
#   bash ops/backup/restore.sh /var/backups/telegram_shop/db_backup_20260515_020000.sql.gz.gpg
#   bash ops/backup/restore.sh /path/to/legacy.sql.gz --allow-plaintext   # legacy fallback
#   bash ops/backup/restore.sh --guarded <artifact.sql.gz.gpg>            # [Phase D]
#
# [Phase D / ADR-0019] --guarded mode: the in-bot restore protocol's
# terminal step. Invoked by restore_guarded.sh, NOT by the operator directly.
# Differences from the plain host-mode flow:
#   * the interactive CONFIRM prompt is SKIPPED (the typed YYYYMMDD code at
#     the bot side replaces it — R-D4); the operator's host-mode run keeps
#     the CONFIRM prompt byte-identical for safety.
#   * the docker-exec container-up check is RETAINED (the guarded driver
#     already proved the container is up, but re-checking is cheap and
#     fail-closed — never weaken the host-mode guard).
# The plain host-mode behavior (no --guarded) stays BYTE-IDENTICAL for
# runbook use (the operator's manual flow).
#
# ⚠️  تحذير: سيُحذف محتوى قاعدة البيانات الحالية ويُستبدل بالنسخة المحددة.

set -euo pipefail

# VULN-6.7: temp files must be 600
umask 077

# [Phase B / PLAN_V4 §Step B.2] OPS_ENV seam: an explicit OPS_ENV wins; the
# default resolves to the repo-root .env — two levels above ops/backup/ —
# byte-identical to the pre-move scripts/ default.
ENV_FILE="${OPS_ENV:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/.env}"

# [DEV-11-B — Phase 11] CLI environment must win over the .env file for the
# DESTRUCTIVE targeting variables. `source .env` with `set -o allexport`
# below overwrites inherited environment variables, so the drill contract's
# own command —
#     POSTGRES_DB=shopbot_drill bash ops/backup/restore.sh <file>.gpg
# — was silently retargeted to the .env's POSTGRES_DB (the LIVE database),
# making the scratch-DB isolation a no-op: DROP SCHEMA would hit the live DB
# while the operator believes they are restoring into the scratch copy.
# Snapshot the externally-provided values FIRST; after sourcing, an explicit
# command-line value takes precedence over .env (absent → .env → default).
_CLI_POSTGRES_DB="${POSTGRES_DB:-}"
_CLI_POSTGRES_USER="${POSTGRES_USER:-}"
_CLI_POSTGRES_CONTAINER="${POSTGRES_CONTAINER:-}"

if [[ -f "$ENV_FILE" ]]; then
    set -o allexport
    # shellcheck disable=SC1090
    source "$ENV_FILE"
    set +o allexport
fi

DB_NAME="${_CLI_POSTGRES_DB:-${POSTGRES_DB:-telegram_shop}}"
DB_USER="${_CLI_POSTGRES_USER:-${POSTGRES_USER:-postgres}}"
DB_CONTAINER="${_CLI_POSTGRES_CONTAINER:-${POSTGRES_CONTAINER:-telegram_shop_db2}}"
GPG_HOMEDIR="${BACKUP_GPG_HOME:-$HOME/.gnupg}"
export PGPASSWORD="${POSTGRES_PASSWORD:-}"

# ── [FIX 20261118-R1] وضع الاستعادة: docker-exec أم direct عبر الشبكة ──────
# المشكلة: هذا السكربت كان يستخدم `docker exec` حصراً للوصول إلى psql. هذا
# يعمل على المضيف (host runbook) لكنه يفشل دائماً داخل حاوية النسخ الاحتياطي
# (telegram_shop_backup): لا يوجد docker CLI ولا /var/run/docker.sock في تلك
# الحاوية (R12: أقل صلاحية) → زر الاستعادة في اللوحة يفشل في كل مرة عند
# فحص "docker ps" (docker: not found) قبل لمس قاعدة البيانات أصلاً.
# الإصلاح: نفس نمط backup.sh (BACKUP_MODE direct|exec) — الكشف التلقائي:
#   - direct (الشبكة): psql -h POSTGRES_HOST — العميل مثبت في صورة الـ sidecar
#     (postgresql15-client) وهو المسار الوحيد الممكن داخل الحاوية.
#   - exec (docker exec): للمشغل على المضيف حيث docker متوفر.
# RESTORE_MODE=direct|exec|auto (الافتراضي auto) من البيئة أو CLI يتفوق.
RESTORE_MODE="${RESTORE_MODE:-auto}"
DB_HOST="${POSTGRES_HOST:-localhost}"
DB_PORT="${POSTGRES_PORT:-5432}"

detect_restore_mode() {
    if [[ "$RESTORE_MODE" == "direct" || "$RESTORE_MODE" == "exec" ]]; then
        return 0
    fi
    # auto: نوثّق exec فقط عندما يكون docker CLI متوفراً وديمونه يستجيب.
    if command -v docker >/dev/null 2>&1 && docker ps >/dev/null 2>&1; then
        RESTORE_MODE="exec"
    else
        RESTORE_MODE="direct"
    fi
}

_psql_run() {
    # استدعاء psql في الوضع النشط — ينقل stdin كما هو (نفس سلوك docker exec -i).
    if [[ "$RESTORE_MODE" == "exec" ]]; then
        docker exec -i "$DB_CONTAINER" psql -U "$DB_USER" -d "$DB_NAME" "$@"
    else
        psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" "$@"
    fi
}

detect_restore_mode

# ── التحقق من الوسيطة ────────────────────────────────────────────────────────
BACKUP_FILE="${1:-}"
ALLOW_PLAINTEXT=false
ALLOW_UNSIGNED=false
# [Phase D / ADR-0019] --guarded: skip the interactive CONFIRM prompt — the
# in-bot protocol's typed YYYYMMDD code is the equivalent confirmation. The
# host-mode flow (no --guarded) keeps the CONFIRM prompt byte-identical.
GUARDED_MODE=false

# VULN-6.7: support --allow-plaintext flag for legacy backups;
# [DEV-11-E — Phase 11] --allow-unsigned: explicit operator opt-in for
# encrypted-but-unsigned artifacts (e.g. produced while BACKUP_SIGNING_KEYID
# was unset). The default is now FAIL-CLOSED — see the no-signature branch below.
for arg in "$@"; do
    case "$arg" in
        --allow-plaintext) ALLOW_PLAINTEXT=true ;;
        --allow-unsigned)  ALLOW_UNSIGNED=true ;;
        --guarded)         GUARDED_MODE=true ;;
    esac
done

# Find the first non-flag argument as the backup file
for arg in "$@"; do
    if [[ "$arg" != --* ]]; then
        BACKUP_FILE="$arg"
        break
    fi
done

if [[ -z "$BACKUP_FILE" ]]; then
    echo "❌ الاستخدام: bash ops/backup/restore.sh <مسار_ملف_النسخة.sql.gz.gpg>"
    echo "   للاستعادة من نسخة غير مشفَّرة (legacy): bash ops/backup/restore.sh <file.sql.gz> --allow-plaintext"
    echo "   [Phase D] guarded (in-bot): bash ops/backup/restore.sh --guarded <file.sql.gz.gpg>"
    exit 1
fi

if [[ ! -f "$BACKUP_FILE" ]]; then
    echo "❌ الملف غير موجود: ${BACKUP_FILE}"
    exit 1
fi

# ── [PHASE8C-FIX H6 + FIX 20261118-R1] التحقق من الوصول إلى قاعدة البيانات ────
# exec mode: الحاوية يجب أن تكون قائمة (docker ps). direct mode: اتصال شبكي
# حي (SELECT 1). كلاهما fail-closed — لا نتابع بلا قاعدة مستجيبة.
if [[ "$RESTORE_MODE" == "exec" ]]; then
    if ! docker ps --format '{{.Names}}' | grep -qx "$DB_CONTAINER"; then
        echo "❌ Container الـ DB '$DB_CONTAINER' غير يعمل. ابدأ الـ stack أولاً:"
        echo "   docker compose up -d db"
        exit 1
    fi
else
    if ! psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" \
            -t -A -c 'SELECT 1' >/dev/null 2>&1; then
        echo "❌ تعذر الاتصال بقاعدة البيانات (direct mode): ${DB_HOST}:${DB_PORT}/${DB_NAME}"
        echo "   تحقق من POSTGRES_HOST/POSTGRES_PORT/POSTGRES_DB وأن حاوية postgres تعمل."
        exit 1
    fi
fi

# ── VULN-6.7: Detect encrypted vs plaintext backups and enforce policy ──────
IS_ENCRYPTED=false
DECRYPT_CMD=("cat")  # default: pass-through (plaintext)

if [[ "$BACKUP_FILE" == *.gpg ]]; then
    IS_ENCRYPTED=true
    SIGNATURE_FILE="${BACKUP_FILE}.sig"
    echo "🔐 VULN-6.7: Detected encrypted backup: ${BACKUP_FILE}"

    # VULN-6.7: Verify signature BEFORE decrypting — prevents tampering
    if [[ -f "$SIGNATURE_FILE" ]]; then
        echo "✍️  VULN-6.7: Verifying GPG signature..."
        if ! gpg --homedir "$GPG_HOMEDIR" --verify "$SIGNATURE_FILE" "$BACKUP_FILE"; then
            echo "❌ VULN-6.7: Signature verification FAILED — refusing to restore."
            echo "   The backup may have been tampered with or the signing key is not trusted."
            echo "   If you are certain this is safe, manually decrypt and run with --allow-plaintext."
            exit 1
        fi
        echo "✅ Signature verified."
    else
        # [DEV-11-E — Phase 11] FAIL-CLOSED. The old branch printed a warning,
        # slept 10s, and PROCEEDED — an unauthenticated .gpg (anyone can encrypt
        # to the public recipient key) then reached DROP SCHEMA + restore. The
        # Phase-11 drill demonstrated the blast radius live: a tampered artifact
        # without an adjacent .sig dropped the live DB schema and only failed at
        # the (corrupted) decryption step. Authenticity must be refused by
        # default; unsigned artifacts require the explicit --allow-unsigned flag,
        # mirroring the --allow-plaintext pattern above.
        if [[ "$ALLOW_UNSIGNED" != "true" ]]; then
            echo "❌ VULN-6.7: No signature file found at ${SIGNATURE_FILE} — refusing to restore."
            echo "   An encrypted backup without a detached signature cannot be authenticated:"
            echo "   anyone holding the (public) recipient key can craft a .gpg that decrypts."
            echo "   To proceed anyway: bash ops/backup/restore.sh \"$BACKUP_FILE\" --allow-unsigned"
            exit 1
        fi
        echo "⚠️  VULN-6.7: Restoring UNSIGNED encrypted backup (--allow-unsigned passed)."
        echo "   Authenticity CANNOT be verified — proceed only for known-good artifacts."
    fi

    # VULN-6.7: Set up decryption pipe (no plaintext on disk)
    DECRYPT_CMD=(gpg --batch --homedir "$GPG_HOMEDIR" --decrypt "$BACKUP_FILE")
elif [[ "$BACKUP_FILE" == *.gz ]]; then
    # Plaintext gzip backup — VULN-6.7 requires explicit opt-in
    if [[ "$ALLOW_PLAINTEXT" != "true" ]]; then
        echo "❌ VULN-6.7: Refusing to restore plaintext backup without --allow-plaintext."
        echo "   Plaintext backups are unsafe — they expose PII if intercepted."
        echo "   To proceed anyway: bash ops/backup/restore.sh \"$BACKUP_FILE\" --allow-plaintext"
        exit 1
    fi
    echo "⚠️  VULN-6.7: Restoring PLAINTEXT backup (--allow-plaintext passed)."
    DECRYPT_CMD=("cat")
else
    echo "❌ VULN-6.7: Unrecognized backup format: ${BACKUP_FILE}"
    echo "   Expected: *.sql.gz.gpg (encrypted, recommended) or *.sql.gz (plaintext, legacy)"
    exit 1
fi

# ── تأكيد صريح قبل الكتابة ───────────────────────────────────────────────────
# [Phase D / ADR-0019] in --guarded mode the confirmation is the typed
# YYYYMMDD code at the bot side (R-D4) — skip the interactive CONFIRM read
# (restore_guarded.sh is the caller, not a human). The host-mode flow keeps
# the CONFIRM prompt byte-identical for safety.
if [[ "$GUARDED_MODE" != "true" ]]; then
    echo ""
    echo "⚠️  ═══════════════════════════════════════════════════════════"
    echo "⚠️   تحذير: هذا الإجراء سيحذف قاعدة البيانات الحالية بالكامل!"
    echo "⚠️   قاعدة البيانات: ${DB_NAME} على container ${DB_CONTAINER}"
    echo "⚠️   النسخة المراد استعادتها: ${BACKUP_FILE}"
    echo "⚠️   مشفَّرة: ${IS_ENCRYPTED}"
    echo "⚠️  ═══════════════════════════════════════════════════════════"
    echo ""
    read -r -p "اكتب 'CONFIRM' للمتابعة: " USER_INPUT

    if [[ "$USER_INPUT" != "CONFIRM" ]]; then
        echo "❌ تم إلغاء العملية."
        exit 0
    fi
else
    echo "[Phase D] --guarded mode: skipping interactive CONFIRM (typed YYYYMMDD at bot side)."
fi

echo "[$(date '+%Y-%m-%d %H:%M:%S')] 🔵 بدء الاستعادة من: ${BACKUP_FILE}"

# ── [PHASE8C-FIX H7] إسقاط الـ schema الحالي قبل الاستعادة ──────────────────
echo "[$(date '+%Y-%m-%d %H:%M:%S')] 🧹 إسقاط schema public الحالي..."
_psql_run \
    -v ON_ERROR_STOP=1 \
    -c "DROP SCHEMA public CASCADE;" \
    -c "CREATE SCHEMA public;"

# ── VULN-6.7: Decrypt (if encrypted) → gunzip → psql ────────────────────────
 docker exec -i ... psql| docker exec -i ... psql
# Plaintext never touches disk. Each stage runs in its own process; if any
# fails, the pipe breaks and `set -euo pipefail` propagates the exit code.
echo "[$(date '+%Y-%m-%d %H:%M:%S')] 📥 استعادة البيانات..."
"${DECRYPT_CMD[@]}" | gunzip -c | _psql_run -v ON_ERROR_STOP=1

echo "[$(date '+%Y-%m-%d %H:%M:%S')] ✅ تمت الاستعادة بنجاح."
