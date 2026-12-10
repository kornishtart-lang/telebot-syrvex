#!/usr/bin/env bash
# ops/fleet/fleet-compose.sh — [PHASE_7] غلاف docker compose لصندوق الأسطول.
# ============================================================================
# يحل مشكلتين واقعتين على الـR2G:
#   1. تكرار مسارات الملفات الطويلة في كل أمر (PHASE_7 §15.2/§19.3):
#        docker compose -f ops/fleet/templates/compose.platform.yml …
#   2. تسريب أوامر مكتوبة يدوياً بترتيب ملفات خاطئ (overlay بلا منصة) أو
#      اسم ملف خاطئ — overlay الزبون هو docker-compose.overlay.yml (يكتبه
#      botctl deploy حصراً؛ القاعدة 2: لا كتابة يدوية).
#
# يُشغَّل من جذر المستودع دائماً (يقرأ .env المنصة من هناك تلقائياً —
# نفس دليل compose الافتراضي)، والمنصة دائماً أول ملف (-f) والزبون فوقها.
#
# Usage:
#   ops/fleet/fleet-compose.sh up -d                     # المنصة فقط
#   ops/fleet/fleet-compose.sh ps
#   ops/fleet/fleet-compose.sh logs --tail=50 postgres
#   ops/fleet/fleet-compose.sh --tenant trial-01 up -d bot_trial-01
#   ops/fleet/fleet-compose.sh --tenant trial-01 config  # حل merge كاملاً
#   ops/fleet/fleet-compose.sh --dry-run up -d           # يطبع الأمر فقط
#   ops/fleet/fleet-compose.sh --env-file /path/.env up -d
#
# Exit codes: نفس docker compose (0 نجاح، غير صفر فشل). غلق ${VAR:?}
# في compose.platform.yml يُفشل up فوراً عند غياب متغيرات المنصة الحرجة.
# ============================================================================
set -euo pipefail

SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SELF_DIR/../.." && pwd)"
PLATFORM_YML="$REPO_ROOT/ops/fleet/templates/compose.platform.yml"
PROJECT_NAME="fleet"

TENANT=""
DRY_RUN=0
ENV_FILE="$REPO_ROOT/.env"
COMPOSE_ARGS=()

# ── تفكيك الحجج: أعلام الغلاف أولاً ثم كل البقية لأمر compose ────────────────
while [[ $# -gt 0 ]]; do
    case "$1" in
        --tenant)
            [[ $# -ge 2 ]] || { echo "❌ [fleet-compose] --tenant يتطلب قيمة" >&2; exit 1; }
            TENANT="$2"; shift 2 ;;
        --tenant=*)
            TENANT="${1#--tenant=}"; shift ;;
        --dry-run)
            DRY_RUN=1; shift ;;
        --env-file)
            [[ $# -ge 2 ]] || { echo "❌ [fleet-compose] --env-file يتطلب قيمة" >&2; exit 1; }
            ENV_FILE="$2"; shift 2 ;;
        --env-file=*)
            ENV_FILE="${1#--env-file=}"; shift ;;
        -h|--help)
            sed -n '2,30p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
            exit 0 ;;
        --)
            shift; COMPOSE_ARGS+=("$@"); break ;;
        *)
            COMPOSE_ARGS+=("$1"); shift ;;
    esac
done

if [[ ${#COMPOSE_ARGS[@]} -eq 0 ]]; then
    echo "❌ [fleet-compose] لا أمر compose (مثال: ops/fleet/fleet-compose.sh up -d)" >&2
    exit 1
fi

# ── فحوص سريعة قبل بناء الأمر (رسائل واضحة بدل أخطاء compose الغامضة) ─────
if [[ ! -f "$PLATFORM_YML" ]]; then
    echo "❌ [fleet-compose] ملف المنصة مفقود: $PLATFORM_YML" >&2
    exit 1
fi
if [[ ! -f "$ENV_FILE" ]]; then
    echo "❌ [fleet-compose] .env المنصة مفقود: $ENV_FILE" >&2
    echo "   ولّده أولاً: bash ops/fleet/scripts/make_platform_env.sh" >&2
    exit 1
fi
if [[ "$(stat -c %a "$ENV_FILE" 2>/dev/null || echo 000)" != "600" ]]; then
    echo "⚠️  [fleet-compose] ${ENV_FILE} chmod != 600 (يُنصح chmod 600)" >&2
fi

FILES=(-f "$PLATFORM_YML")
if [[ -n "$TENANT" ]]; then
    if ! [[ "$TENANT" =~ ^[a-z0-9][a-z0-9-]{0,31}$ ]]; then
        echo "❌ [fleet-compose] معرف زبون غير صالح: '$TENANT'" >&2
        exit 1
    fi
    OVERLAY="$REPO_ROOT/tenants/$TENANT/docker-compose.overlay.yml"
    if [[ ! -f "$OVERLAY" ]]; then
        echo "❌ [fleet-compose] overlay الزبون مفقود: $OVERLAY" >&2
        echo "   يكتبه botctl deploy حصراً: ops/fleet/botctl deploy $TENANT" >&2
        exit 1
    fi
    FILES+=(-f "$OVERLAY")
fi

CMD=(docker compose -p "$PROJECT_NAME" --env-file "$ENV_FILE" "${FILES[@]}" "${COMPOSE_ARGS[@]}")

if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "[fleet-compose] WOULD: ${CMD[*]}"
    exit 0
fi

cd "$REPO_ROOT"
exec "${CMD[@]}"
