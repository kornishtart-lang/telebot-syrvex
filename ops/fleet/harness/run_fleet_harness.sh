#!/usr/bin/env bash
# ops/fleet/harness/run_fleet_harness.sh — عصبة اختبار الأسطول (PHASE_6).
# ============================================================================
# يشغّل 48 حالة سيناريو كاملة عبر CLI (bash ops/fleet/botctl) ببيئة sim —
# لا docker ولا شبكة: stubs محلية (sim-state.json) كما تشترط المرحلة.
# لو docker متاح فالطبقة الحقيقية تُختبر في PHASE_7 على الصندوق، وهنا
# sim دائماً كي يكون التقرير قابلاً للتكرار على أي جهاز (CI/local).
#
# الاستخدام:
#   bash ops/fleet/harness/run_fleet_harness.sh [--full]          # الافتراضي
#   bash ops/fleet/harness/run_fleet_harness.sh --scenario <name> # سيناريو واحد
#   bash ops/fleet/harness/run_fleet_harness.sh --setup-clean [--full]
#   bash ops/fleet/harness/run_fleet_harness.sh --full --clean-slate  # boomerang
#
# السيناريوهات: three_tenants_lifecycle (12) · tenant_interactions (8) ·
#   isolation_deep (6) · disasters (8) · provisioning (8) ·
#   state-machine (4) · upgrade-restore (2) — المجموع 48.
#
# المخرجات:
#   - تقرير JSON: ops/fleet/harness/harness-report.json
#     (timestamp / mode / total / passed / failed / scenarios{name→حالات})
#   - سجل التشغيل: ops/fleet/harness/harness-run.log (للفحص: لا أسرار إطلاقاً)
#   - HARNESS RESULT: PASS (48/48) أو PASS (N/N) للسيناريو الواحد، أو FAIL
#   - exit 0 عند نجاح كل الحالات المختارة، و1 عند أي فشل
#
# قبل الحالات: تشغيل pytest الكامل لملفات اختبارات الأسطول كلها (بوابة أولية).
# [PHASE_8 pre-flight] كانت "الملفات السبعة" — test_fleet_phase8.py ثامنها.
# التكرار: كل تشغيل في mktemp نظيف — لا حالة متبقية بين تشغيلين.
# ============================================================================
set -euo pipefail

SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FLEET_ROOT="$(cd "$SELF_DIR/.." && pwd)"
REPORT="$SELF_DIR/harness-report.json"
RUN_LOG="$SELF_DIR/harness-run.log"

MODE="full"
SCENARIO=""
CLEAN_SLATE="0"

usage() {
    cat <<USAGE
run_fleet_harness.sh — عصبة الأسطول (48 حالة، PHASE_6)

الأعلام:
  --full                 كل الحالات الـ48 (الافتراضي بلا وسائط)
  --scenario <name>      سيناريو واحد فقط:
                         three_tenants_lifecycle | tenant_interactions |
                         isolation_deep | disasters | provisioning |
                         state-machine | upgrade-restore
  --setup-clean          بيئة نظيفة: احذف التقرير/السجل/بقايا /tmp أولاً
  --clean-slate          boomerang: بيئة نظيفة كلياً + تعقيم متغيرات
                         BOTCTL_* + تشغيل كامل (كأن المرسى جديد)
  --help                 هذه القائمة
USAGE
}

# ── تحليل الوسائط ──────────────────────────────────────────────────────────
while [ $# -gt 0 ]; do
    case "$1" in
        --full) MODE="full" ;;
        --scenario) shift; SCENARIO="${1:-}"; [ -n "$SCENARIO" ] || {
            echo "✗ --scenario يتطلب اسم السيناريو" >&2; exit 1; }
            MODE="scenario" ;;
        --setup-clean) CLEAN_SLATE="setup" ;;
        --clean-slate) CLEAN_SLATE="full" ;;
        --help|-h) usage; exit 0 ;;
        *) echo "✗ علم غير معروف: $1 (جرّب --help)" >&2; exit 1 ;;
    esac
    shift
done
if [ "$MODE" = "scenario" ] && [ "$CLEAN_SLATE" = "full" ]; then
    echo "✗ --clean-slate تشغيل كامل — لا تجمعها مع --scenario" >&2; exit 1
fi

# ── الألوان (✓/✗/!) — نفس أسلوب bootstrap.sh ────────────────────────────────
if [ -t 1 ]; then
    C_G=$'\e[32m'; C_R=$'\e[31m'; C_Y=$'\e[33m'; C_B=$'\e[1m'; C_0=$'\e[0m'
else
    C_G=""; C_R=""; C_Y=""; C_B=""; C_0=""
fi
ok()   { printf '%s\n' "${C_G}✓${C_0} $*"; }
fail() { printf '%s\n' "${C_R}✗${C_0} $*" >&2; }
info() { printf '%s\n' "${C_B}[harness]${C_0} $*"; }

command -v python3 >/dev/null 2>&1 || { fail "python3 مطلوب"; exit 1; }

# ── 0) بيئة نظيفة (setup-clean / clean-slate) ──────────────────────────────
if [ "$CLEAN_SLATE" != "0" ]; then
    info "تنظيف البيئة قبل التشغيل (لا حالة متبقية)"
    rm -f "$REPORT" "$RUN_LOG" /tmp/fleet-harness-pytest.log /tmp/fleet-harness-cases.log
    rm -rf /tmp/fleet-harness-* 2>/dev/null || true
    if [ "$CLEAN_SLATE" = "full" ]; then
        # boomerang: لا إرث من بيئة الاستدعاء إطلاقاً — متغيرات BOTCTL_* معقّمة
        unset BOTCTL_SIM BOTCTL_FLEET_YML BOTCTL_SIM_ROOT 2>/dev/null || true
        MODE="full"
    fi
    ok "بيئة نظيفة جاهزة (تقرير وسجل وبقايا /tmp محذوفة)"
fi

# ── 1) بوابة pytest (كل ملفات الاختبار) ─────────────────────────────────────
info "المرحلة 1/3: pytest — كل ملفات اختبارات الأسطول"
if (cd "$FLEET_ROOT" && python3 -m pytest tests/ -q \
        > /tmp/fleet-harness-pytest.log 2>&1); then
    ok "pytest: $(grep -o '[0-9]* passed' /tmp/fleet-harness-pytest.log | tail -1)"
else
    fail "pytest فشل — التفاصيل:"
    tail -20 /tmp/fleet-harness-pytest.log >&2 || true
    exit 1
fi

# ── 2) الحالات (سيناريوهات CLI كاملة عبر sim) ──────────────────────────────
info "المرحلة 2/3: حالات الأسطول (${SCENARIO:-48 حالة})"
SCENARIO_ARGS=""
[ -n "$SCENARIO" ] && SCENARIO_ARGS="--scenario $SCENARIO"
if (cd "$FLEET_ROOT" && python3 harness/fleet_cases.py $SCENARIO_ARGS "$REPORT" \
        2>&1 | tee "$RUN_LOG" >/tmp/fleet-harness-cases.log); then
    ok "حالات الأسطول: كلها خضراء"
else
    fail "حالات فاشلة — آخر الأسطر:"
    tail -25 /tmp/fleet-harness-cases.log >&2 || true
fi

# ── 3) التقرير المقروء (jq) + الحكم النهائي ────────────────────────────────
info "المرحلة 3/3: تقرير JSON"
if command -v jq >/dev/null 2>&1 && [ -s "$REPORT" ]; then
    jq -r '"تقرير الأسطول: \(.passed)/\(.total) ناجحة، \(.failed) فاشلة — \(.timestamp)"' "$REPORT"
    jq -r '.scenarios | to_entries[] | "  \(.key): \(.value.passed)/\(.value.total)"' "$REPORT"
    jq -r '.cases[] | select(.passed | not) | "  ✗ \(.group)/\(.name): \(.detail)"' "$REPORT" || true
else
    fail "jq غير متاح أو التقرير فارغ — اطبع الملف يدوياً: $REPORT"
fi

grep -E "HARNESS RESULT" "$RUN_LOG" || true

# الحكم النهائي من التقرير نفسه (لا من الذاكرة)
if [ -s "$REPORT" ] && command -v jq >/dev/null 2>&1; then
    FAILED=$(jq '.failed' "$REPORT")
    TOTAL=$(jq '.total' "$REPORT")
    PASSED=$(jq '.passed' "$REPORT")
else
    # بلا jq: اقرأ سطر النتيجة من ملف السجل
    PASSED=$(grep -oE 'HARNESS RESULT: (PASS|FAIL) \([0-9]+/[0-9]+\)' \
        "$RUN_LOG" | grep -oE '[0-9]+/[0-9]+' | tail -1 | cut -d/ -f1 || echo 0)
    TOTAL=$(grep -oE 'HARNESS RESULT: (PASS|FAIL) \([0-9]+/[0-9]+\)' \
        "$RUN_LOG" | grep -oE '[0-9]+/[0-9]+' | tail -1 | cut -d/ -f2 || echo 0)
    [ -z "$TOTAL" ] && TOTAL=0
    FAILED=$((TOTAL - PASSED))
fi

if [ "$FAILED" = "0" ] && [ "${PASSED:-0}" = "$TOTAL" ] && [ "$TOTAL" -gt 0 ]; then
    printf '%s\n' "${C_G}HARNESS RESULT: PASS (${PASSED}/${TOTAL})${C_0}"
    exit 0
else
    printf '%s\n' "${C_R}HARNESS RESULT: FAIL (${PASSED:-0}/${TOTAL:-0})${C_0}" >&2
    exit 1
fi
