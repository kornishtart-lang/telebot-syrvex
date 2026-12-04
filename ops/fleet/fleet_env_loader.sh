#!/usr/bin/env bash
# ops/fleet/fleet_env_loader.sh — [PHASE_7] حامِل بيئة الزبون لوضع الأسطول.
# ============================================================================
# يُسوَّر (source) في بداية backup.sh / restore_drill.sh / restore_guarded.sh /
# central_sync.sh عندما FLEET_MODE=true — بعد قراءة .env المنصة وقبل ضبط
# الافتراضيات، كي تتقدم متغيرات الزبون فوقها:
#
#   [[ "${FLEET_MODE:-}" == "true" ]] && source "$(dirname "${BASH_SOURCE[0]}")/../fleet/fleet_env_loader.sh"
#
# [PHASE_5 → PHASE_7] هذا هو «عقد backup.sh المؤجَّل بوعي» الموثق في رأس
# backends.py وlaunch-log §PHASE_5: botctl يستدعي داخل حاوية fleet_backup:
#     backup.sh --deployment <id> --tier <tier>
# فالراية --deployment تضبط FLEET_TENANT_ID ثم يُحمَّل هذا الملف.
#
# ما يفعله (بالكامل فوق بيئة المنصة):
#   1. يقرأ tenants/<FLEET_TENANT_ID>/.env (set -a → مُصدَّرة)
#   2. يعزل مسار العمل لكل زبون: BACKUP_DIR=${BACKUP_DIR}/<id> (نسخ + state
#      + drill_state لكل زبون على حدة) + DRILL_DB=shopbot_drill_<id>
#   3. DEPLOYMENT_ID=<id> (مسار central_sync المعزول مركزياً)
#   4. BACKUP_GPG_RECIPIENT=<مفتاح الزبون> (backup.sh يشفّر لمفتاح الزبون
#      لا لمفتاح المنصة — عزل النسخ) + BACKUP_SIGNING_KEYID نفسه (زوج sign+encr)
#   5. BACKUP_CLOUD_PATH=<CLOUD_PATH الزبون> + يبني إعداد rclone للريموتين
#      offsite/central من متغيرات الزبون (لا rclone.conf على القرص — R11)
#   6. يجسّد نسخة قابلة للكتابة من keyring الزبون (tenants/keyrings/<id>)
#      في ${FLEET_GNUPG_BASE} — لأن /tenants مُحمَّل read-only وgpg يحتاج
#      أقفالاً + agent socket داخل GNUPGHOME — ويصدّر BACKUP_GPG_HOME إليها
#   7. يصدّر DRILL_ADMIN_USER/_PASSWORD من مدير المنصة — لإنشاء/إسقاط قاعدة
#      التدريب فقط (restore_drill)؛ دور الزبون يملكها ويفحصها بنفسه
#
# Fail-closed (رمز 2 = isolation-critical كما في مواصفة الخطة):
#   - FLEET_TENANT_ID فارغ/غير صالح، أو .env الزبون مفقود، أو متغير حرج
#     ناقص، أو keyring الزبون مفقود → خروج فوري 2. لا عمل أبداً بقيم
#     المنصة فوق بيانات زبون (كان ذلك يكسر عزل النسخ صامتاً).
#
# بيئتان لنفس المسار: داخل الحاوية (/tenants من compose.platform.yml)
# وعلى المضيف للاختبار (tenants/ النسبية من جذر المستودع).
# ============================================================================

# ملف source — لا set -e هنا؛ الأب يتحكم. آمن مع set -u (كل شيء بـ :-).

FLEET_TENANT_ID="${FLEET_TENANT_ID:-}"
FLEET_TENANTS_DIR="${FLEET_TENANTS_DIR:-}"

# اكتشاف دليل الزبائن: صريح ← داخل الحاوية (/tenants) ← نسبي للمستودع.
if [[ -z "${FLEET_TENANTS_DIR}" ]]; then
    if [[ -d /tenants ]]; then
        FLEET_TENANTS_DIR="/tenants"
    else
        _loader_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
        FLEET_TENANTS_DIR="${_loader_dir}/../../tenants"
    fi
fi

if [[ -z "${FLEET_TENANT_ID}" ]]; then
    echo "❌ [fleet_env_loader] FLEET_MODE=true لكن FLEET_TENANT_ID غير مضبوط" >&2
    echo "   يُضبط عبر راية --deployment <id> أو متغير البيئة FLEET_TENANT_ID" >&2
    exit 2
fi
if ! [[ "${FLEET_TENANT_ID}" =~ ^[a-z0-9][a-z0-9-]{0,31}$ ]]; then
    echo "❌ [fleet_env_loader] معرف زبون غير صالح: '${FLEET_TENANT_ID}'" >&2
    exit 2
fi

TENANT_ENV="${FLEET_TENANTS_DIR}/${FLEET_TENANT_ID}/.env"
if [[ ! -f "${TENANT_ENV}" ]]; then
    echo "❌ [fleet_env_loader] .env الزبون غير موجود: ${TENANT_ENV}" >&2
    echo "   نفّذ أولاً: botctl new ${FLEET_TENANT_ID}" >&2
    exit 2
fi
if [[ "$(stat -c %a "${TENANT_ENV}" 2>/dev/null || echo 000)" != "600" ]]; then
    echo "⚠️  [fleet_env_loader] ${TENANT_ENV} chmod != 600 (تحذير أمني)" >&2
fi

# ── 1) تحميل متغيرات الزبون فوق بيئة المنصة ────────────────────────────────
set -a
# shellcheck disable=SC1090
source "${TENANT_ENV}"
set +a

# ── 2) المتغيرات الحرجة (عقد tenant.env.tpl الحقيقي — لا عقد V2 الوهمي) ────
_critical_missing=""
for _var in POSTGRES_DB POSTGRES_USER POSTGRES_PASSWORD CLOUD_PATH BACKUP_GPG_KEY_ID; do
    if [[ -z "${!_var:-}" ]]; then
        _critical_missing="${_critical_missing}${_var} "
    fi
done
if [[ -n "${_critical_missing}" ]]; then
    echo "❌ [fleet_env_loader] متغيرات حرجة ناقصة في ${TENANT_ENV}: ${_critical_missing}" >&2
    exit 2
fi

# ── 3) عزل مسارات العمل لكل زبون ───────────────────────────────────────────
# الأب: BACKUP_DIR الصريح (تضبطه compose على /backups في الحاوية) ← وإلا
# /backups إن وجد قابلاً للكتابة (الحاوية) ← وإلا افتراضي المضيف
# /var/backups/telegram_shop (نفس افتراضي backup.sh/restore_drill/central_sync).
# كل من backup.sh (نسخ + retention + state) وrestore_drill.sh وcentral_sync.sh
# يقرؤون BACKUP_DIR بعد هذا السطر فيرون الدليل المعزول.
_FLEET_BACKUP_PARENT="${BACKUP_DIR:-}"
if [[ -z "${_FLEET_BACKUP_PARENT}" ]]; then
    if [[ -d /backups && -w /backups ]]; then
        _FLEET_BACKUP_PARENT="/backups"
    else
        _FLEET_BACKUP_PARENT="/var/backups/telegram_shop"
    fi
fi
BACKUP_DIR="${_FLEET_BACKUP_PARENT}/${FLEET_TENANT_ID}"
mkdir -p "${BACKUP_DIR}" 2>/dev/null || {
    echo "❌ [fleet_env_loader] تعذر إنشاء ${BACKUP_DIR}" >&2
    exit 2
}
unset _FLEET_BACKUP_PARENT
# قاعدة تدريبية معزولة لكل زبون (حرس R-C2: != POSTGRES_DB دائماً بالبناء)
DRILL_DB="shopbot_drill_${FLEET_TENANT_ID}"
export BACKUP_DIR DRILL_DB

# ── 4) هوية النسخ السحابية/المركزية ────────────────────────────────────────
export DEPLOYMENT_ID="${FLEET_TENANT_ID}"
export BACKUP_CLOUD_PATH="${CLOUD_PATH}"
export BACKUP_GPG_RECIPIENT="${BACKUP_GPG_KEY_ID}"
export BACKUP_SIGNING_KEYID="${BACKUP_SIGNING_KEYID:-${BACKUP_GPG_KEY_ID}}"
export BACKUP_CENTRAL_ENABLED="${BACKUP_CENTRAL_ENABLED:-true}"
export BACKUP_CENTRAL_BUCKET="${CENTRAL_BUCKET:-shopbot-central}"

# ── 4b) مدير المنصة لقاعدة التدريب فقط (عقد restore_drill في FLEET_MODE) ────
# دور الزبون بلا امتياز CREATEDB (عزل بالتصميم)، بينما دريل الاستعادة يحتاج
# createdb/dropdb لقاعدة التدريب shopbot_drill_<id>. المدير ينشئها مملوكةً
# لدور الزبون ثم يختفي — لا خطوة أخرى تعمل بهويته (راجع درز drill_createdb
# في restore_drill.sh). المصدر: متغيرا مدير المنصة في .env المنصة فقط —
# إن غابا يبقيان فارغين ويسلك الدريـل مسار النشر الواحد القديم.
export DRILL_ADMIN_USER="${PLATFORM_PG_ADMIN_USER:-}"
export DRILL_ADMIN_PASSWORD="${PLATFORM_PG_ADMIN_PASSWORD:-}"

# rclone من البيئة فقط (R11-cloud — لا rclone.conf أبداً):
# ريموت offsite (cloud_sync — الهدف الموثوق) من متغيرات CLOUD_* للزبون:
export RCLONE_CONFIG_OFFSITE_TYPE="${RCLONE_CONFIG_OFFSITE_TYPE:-s3}"
export RCLONE_CONFIG_OFFSITE_PROVIDER="${RCLONE_CONFIG_OFFSITE_PROVIDER:-Minio}"
export RCLONE_CONFIG_OFFSITE_ENDPOINT="${CLOUD_ENDPOINT}"
export RCLONE_CONFIG_OFFSITE_ACCESS_KEY_ID="${CLOUD_ACCESS_KEY_ID}"
export RCLONE_CONFIG_OFFSITE_SECRET_ACCESS_KEY="${CLOUD_SECRET_ACCESS_KEY}"
export RCLONE_CONFIG_OFFSITE_REGION="${RCLONE_CONFIG_OFFSITE_REGION:-us-east-1}"
# ريموت central (central_sync — النسخة المركزية الثانية) من CENTRAL_*:
export RCLONE_CONFIG_CENTRAL_TYPE="${RCLONE_CONFIG_CENTRAL_TYPE:-s3}"
export RCLONE_CONFIG_CENTRAL_PROVIDER="${RCLONE_CONFIG_CENTRAL_PROVIDER:-Minio}"
export RCLONE_CONFIG_CENTRAL_ENDPOINT="${CENTRAL_ENDPOINT}"
export RCLONE_CONFIG_CENTRAL_ACCESS_KEY_ID="${CENTRAL_AK}"
export RCLONE_CONFIG_CENTRAL_SECRET_ACCESS_KEY="${CENTRAL_SK}"
export RCLONE_CONFIG_CENTRAL_REGION="${RCLONE_CONFIG_CENTRAL_REGION:-us-east-1}"

# ── 5) keyring الزبون: نسخة قابلة للكتابة للـGNUPGHOME ─────────────────────
# المصدر (يملكه botctl على المضيف): tenants/keyrings/<id>/ — مُحمَّل read-only
# داخل الحاوية. gpg يحتاج كتابة الأقفال/agent socket داخل homedir، لذا
# نُجسّد نسخة خاصة بالتشغيلة في ${FLEET_GNUPG_BASE} (tmpfs/‏/tmp افتراضياً).
TENANT_KEYRING_SRC="${FLEET_TENANTS_DIR}/keyrings/${FLEET_TENANT_ID}"
if [[ ! -d "${TENANT_KEYRING_SRC}" ]] \
   || [[ -z "$(ls -A "${TENANT_KEYRING_SRC}" 2>/dev/null)" ]] \
   || [[ ! -f "${TENANT_KEYRING_SRC}/pubring.kbx" && ! -f "${TENANT_KEYRING_SRC}/pubring.gpg" ]]; then
    echo "❌ [fleet_env_loader] keyring الزبون مفقود أو فارغ: ${TENANT_KEYRING_SRC}" >&2
    echo "   بدونه تُشفَّر النسخة لمفتاح خاطئ أو تفشل — رفض صريح (عزل النسخ)" >&2
    exit 2
fi
FLEET_GNUPG_BASE="${FLEET_GNUPG_BASE:-${TMPDIR:-/tmp}/fleet-gnupg}"
mkdir -p "${FLEET_GNUPG_BASE}" 2>/dev/null || true
TENANT_GNUPG_HOME="${FLEET_GNUPG_BASE}/${FLEET_TENANT_ID}"
if [[ ! -d "${TENANT_GNUPG_HOME}" ]] \
   || [[ "${TENANT_KEYRING_SRC}" -nt "${TENANT_GNUPG_HOME}" ]]; then
    rm -rf "${TENANT_GNUPG_HOME}.new.$$" 2>/dev/null
    if cp -a "${TENANT_KEYRING_SRC}" "${TENANT_GNUPG_HOME}.new.$$" 2>/dev/null; then
        chmod 700 "${TENANT_GNUPG_HOME}.new.$$" 2>/dev/null
        rm -rf "${TENANT_GNUPG_HOME}"
        mv -f "${TENANT_GNUPG_HOME}.new.$$" "${TENANT_GNUPG_HOME}"
    else
        rm -rf "${TENANT_GNUPG_HOME}.new.$$" 2>/dev/null
        echo "⚠️  [fleet_env_loader] تعذر تجسيد keyring الزبون — سيُستخدم ${BACKUP_GPG_HOME:-الافتراضي}" >&2
    fi
fi
if [[ -d "${TENANT_GNUPG_HOME}" ]]; then
    export BACKUP_GPG_HOME="${TENANT_GNUPG_HOME}"
fi

# ── 6) تأكيد بلا أسرار (R4) ─────────────────────────────────────────────────
echo "ℹ️  [fleet_env_loader] زبون '${FLEET_TENANT_ID}' (db=${POSTGRES_DB}، backup_dir=${BACKUP_DIR}، gpg=${BACKUP_GPG_RECIPIENT:0:8}…)" >&2
