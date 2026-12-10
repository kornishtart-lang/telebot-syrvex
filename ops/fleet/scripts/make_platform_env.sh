#!/usr/bin/env bash
# ops/fleet/scripts/make_platform_env.sh — [PHASE_7] مولّد .env المنصة لصندوق R2G.
# ============================================================================
# بديل bootstrap.sh على صندوق الأسطول (انسحراف موثق عن نص الخطة §15.2:
# bootstrap.sh يولّد .env تطبيق النشر الواحد — توكن بوت المتجر وقنواته؛
# صندوق الأسطول لا يشغّل بوت متجر خاصاً به إطلاقاً — بوتات الزبائن فقط.
# ما يحتاجه الصندوق هو متغيرات المنصة: مدير PG وكلمة سر redis وMinIO
# المركزية — هذا ما يولّده هذا السكربت، ولا شيء آخر).

# ما يكتبه (chmod 600):
#   .env          : متغيرات المنصة التي يستهلكها compose.platform.yml
#                   (PLATFORM_PG_ADMIN_USER/PASSWORD بترميز ${VAR:?} — فشل
#                   صريح عند الغياب) + حاوية النسخ + botctl على المضيف
#                   (بعد `set -a; source .env` — راجع دليل المشغل)
#   fleet.yml     : إن غاب — من fleet.yml.example مع تعبئة box_id و
#                   central_minio_endpoint/bucket (لا أسرار فيه إطلاقاً)
#
# الأسرار: تُولَّد محلياً (python3 secrets — stdlib) ولا تُطبع؛ مفاتيح
# MinIO المركزية (AK/SK من PHASE_2) تُطلب مخفية أو عبر الأعلام — لا تُسجَّل.
#
# Usage:
#   bash ops/fleet/scripts/make_platform_env.sh            # تفاعلي
#   bash ops/fleet/scripts/make_platform_env.sh \
#        --box-id fleet-box-01 \
#        --central-endpoint https://minio.example.com:9000 \
#        --central-ak <AK> --central-sk <SK> [--central-bucket shopbot-central]
#   --force : overwrite an existing .env (احترس على صندوق حي)
# ============================================================================
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
cd "$REPO_ROOT"          # مكتبة botctl تُستورد من جذر المستودع (مسار نسبي)
ENV_PATH="$REPO_ROOT/.env"
FLEET_YML="$REPO_ROOT/fleet.yml"

ok()   { printf '✓ %s\n' "$*"; }
fail() { printf '✗ %s\n' "$*" >&2; exit 1; }

BOX_ID=""
CENTRAL_ENDPOINT=""
CENTRAL_AK=""
CENTRAL_SK=""
CENTRAL_BUCKET="shopbot-central"
FORCE=0
while [[ $# -gt 0 ]]; do
    case "$1" in
        --box-id) BOX_ID="$2"; shift 2 ;;
        --central-endpoint) CENTRAL_ENDPOINT="$2"; shift 2 ;;
        --central-ak) CENTRAL_AK="$2"; shift 2 ;;
        --central-sk) CENTRAL_SK="$2"; shift 2 ;;
        --central-bucket) CENTRAL_BUCKET="$2"; shift 2 ;;
        --force) FORCE=1; shift ;;
        -h|--help) sed -n '2,32p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) fail "علم غير معروف: $1" ;;
    esac
done

command -v python3 >/dev/null 2>&1 || fail "python3 مطلوب (توليد الأسرار — نفس متطلب botctl)"

if [[ -f "$ENV_PATH" && "$FORCE" -ne 1 ]]; then
    fail ".env موجود أصلاً: $ENV_PATH — أعد التوليد بـ --force فقط بعد تأكيد أن الصندوق جديد"
fi

# ── الأسئلة التفاعلية (ما لم يُمرَّر علم) ─────────────────────────────────────
if [[ -t 0 ]]; then
    [[ -z "$BOX_ID" ]] && read -r -p "معرف الصندوق (box_id، افتراضي fleet-box-01): " BOX_ID
    [[ -z "$CENTRAL_ENDPOINT" ]] && read -r -p "عنوان MinIO المركزي (https://host:9000): " CENTRAL_ENDPOINT
    [[ -z "$CENTRAL_AK" ]] && read -r -s -p "مفتاح الوصول المركزي AK (من PHASE_2 — لن يظهر): " CENTRAL_AK; echo >&2
    [[ -z "$CENTRAL_SK" ]] && read -r -s -p "المفتاح السري المركزي SK (لن يظهر): " CENTRAL_SK; echo >&2
    [[ "$CENTRAL_BUCKET" == "shopbot-central" ]] && read -r -p "الحاوية المركزية (افتراضي shopbot-central): " CENTRAL_BUCKET
fi
BOX_ID="${BOX_ID:-fleet-box-01}"
[[ -z "$CENTRAL_ENDPOINT" ]] && fail "عنوان MinIO المركزي مطلوب (--central-endpoint أو إدخال تفاعلي)"
[[ -z "$CENTRAL_AK" || -z "$CENTRAL_SK" ]] && fail "مفتاحا MinIO المركزيان مطلوبان (--central-ak/--central-sk أو إدخال تفاعلي)"
[[ "$CENTRAL_BUCKET" == "" ]] && CENTRAL_BUCKET="shopbot-central"
[[ "$CENTRAL_ENDPOINT" =~ ^https?:// ]] || fail "CENTRAL_ENDPOINT يجب أن يبدأ بـ http:// أو https://"

# ── توليد أسرار المنصة محلياً ─────────────────────────────────────────────────
PG_ADMIN_USER="fleet_admin"
PG_ADMIN_PASSWORD="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
REDIS_PASSWORD="$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')"

# ── كتابة .env (مؤقت ثم chmod ثم وضع نهائي — لا نافذة 644) ──────────────────
TMP_ENV="$ENV_PATH.tmp.$$"
{
    echo "# .env — منصة الأسطول (PHASE_7) — وُلّد بواسطة ops/fleet/scripts/make_platform_env.sh"
    echo "# لا يحتوي توكنات بوتات زبائن إطلاقاً — تلك في tenants/<id>/.env (botctl new)."
    echo "# chmod 600 إلزامي؛ لا يُرفع للمستودع أبداً (.gitignore)."
    echo
    echo "# === PostgreSQL المشترك (compose.platform.yml — فشل صريح عند الغياب) ==="
    echo "PLATFORM_PG_ADMIN_USER=${PG_ADMIN_USER}"
    echo "PLATFORM_PG_ADMIN_PASSWORD=${PG_ADMIN_PASSWORD}"
    echo
    echo "# === Redis المشترك (اختياري الاستخدام؛ داخل شبكة الأسطول فقط) ==="
    echo "REDIS_PASSWORD=${REDIS_PASSWORD}"
    echo
    echo "# === MinIO المركزي (PHASE_2) — نفسها التي تستعملها النسخ المركزية ==="
    echo "CENTRAL_ENDPOINT=${CENTRAL_ENDPOINT}"
    echo "CENTRAL_AK=${CENTRAL_AK}"
    echo "CENTRAL_SK=${CENTRAL_SK}"
    echo "CENTRAL_BUCKET=${CENTRAL_BUCKET}"
    echo
    echo "# === وضع الأسطول لحاوية النسخ (يلتقطها compose) ==="
    echo "FLEET_MODE=true"
    echo "FLEET_TENANTS_DIR=/tenants"
} > "$TMP_ENV"
chmod 600 "$TMP_ENV"
mv -f "$TMP_ENV" "$ENV_PATH"
ok "وُلّد .env المنصة: $ENV_PATH (chmod 600 — القيم السرية لا تُطبع)"

# ── fleet.yml إن غاب (لا أسرار فيه — box_id + إحداثيات المركزية) ─────────────
if [[ ! -f "$FLEET_YML" ]]; then
    python3 - "$FLEET_YML" "$BOX_ID" "$CENTRAL_ENDPOINT" "$CENTRAL_BUCKET" <<'PY'
import sys
sys.path.insert(0, "ops/fleet")
from botctl_lib import state as st

path, box_id, endpoint, bucket = sys.argv[1:5]
s = st.fresh_state(path, box_id=box_id)
s.platform["central_minio_endpoint"] = endpoint
s.platform["central_minio_bucket"] = bucket
s.save()
PY
    ok "أُنشئ fleet.yml عبر مكتبة botctl نفسها (box_id=${BOX_ID}) — زبائن صفر"
else
    ok "fleet.yml موجود — لم يُمس (المصدر الوحيد للحقيقة)"
fi

echo
echo "الخطوات التالية (دليل المشغل — اليوم 15):"
echo "  1. راجع fleet.yml ثم شغّل المنصة:"
echo "       ops/fleet/fleet-compose.sh up -d"
echo "  2. قبل أي أمر botctl على المضيف (يولّد .env الزبائن من متغيرات المنصة):"
echo "       set -a; source .env; set +a"
echo "  3. أول زبون تجريبي (اليوم 16):"
echo "       ops/fleet/botctl new trial-01 --bot-token <من BotFather> \\"
echo "            --admin-ids <معرفك> --customer-label 'Trial 01'"
echo "       ops/fleet/botctl deploy trial-01"
