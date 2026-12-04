#!/usr/bin/env bash
# ops/fleet/fleet_backup_dispatcher.sh — [PHASE_7] مُرسِل مهام الأسطول لكل زبون.
# ============================================================================
# يعمل داخل حاوية fleet_backup (supercronic عبر templates/fleet-backup.crontab)
# أو يدوياً عبر docker exec. يدور على زبائن الصندوق (كل دليل تحت $FLEET_TENANTS_DIR
# فيه .env — أي كل زبون أنشأه botctl new) وينفّذ المهمة المطلوبة لكل زبون على
# حدة بهويته المعزولة (backup.sh --deployment <id>):
#
#   hourly | daily | weekly | monthly → backup.sh --deployment <id> --tier <tier>
#   sync   → central_sync.sh          (نسخة مركزية ثانية لكل زبون)
#   drill  → restore_drill.sh         (تدريب استعادة أسبوعي لكل زبون)
#
# مبادئ التصميم:
#   - عزل الفشل: فشل زبون واحد لا يوقف البقية (نُسجّل ونتابع)؛ رمز الخروج
#     = عدد الزبائن الفاشلين (supercronic يسجله؛ لا أثر على البقية).
#   - قفل تشغيلة واحدة: flock — لا تداخل مهام فوق بعضها (نسخة سابقة بطيئة
#     + التالية = ضغط مضاعف على R2G الصغير).
#   - بلا أسرار في المخرجات (R4): المُرسِل يطبع أسماء الزبائن والرموز فقط؛
#     كل الأسرار يعالجها loader داخل السكربت الهدف.
#   - FLEET_MODE/FLEET_TENANTS_DIR تضبطها compose على الحاوية؛ على المضيف
#     للاختبار اليدوي: FLEET_MODE=true FLEET_TENANTS_DIR=<repo>/tenants.
#
# غير مُجدوَلة هنا بوعي (موثقة في docs/workorders/PHASE_7_FLEET_PROVE.md):
#   - backup_trigger_poll.sh: زناد لوحة الأدمن فردي النشر؛ في الأسطول يحتاج
#     إسناد الزبون صاحب الزناد (فهرس Redis لكل زبون) — خارج نطاق الزبون
#     التجريبي؛ لو احتجتها تُسجَّل ملاحظة في fleet-issues.md لجولة الإصلاح.
#   - redis_backup.sh: تفريغ RDB مستوى المنصة (ليس لكل زبون) — الصندوق
#     التجريبي يعتمد نسخ pg_dump الموقعة لكل زبون.
# ============================================================================
set -uo pipefail

MODE="${1:-}"
case "$MODE" in
    hourly|daily|weekly|monthly) ;;
    sync|drill) ;;
    *)
        echo "❌ [fleet-dispatch] وضع غير معروف: '${MODE}' (hourly|daily|weekly|monthly|sync|drill)" >&2
        exit 1
        ;;
esac

TENANTS_DIR="${FLEET_TENANTS_DIR:-/tenants}"
# داخل الحاوية: /ops (تركيب compose). على المضيف: مسار المستودع النسبي
# (تشغيل يدوي/اختبارات بلا حاوية).
if [[ -z "${OPS_DIR:-}" ]]; then
    _self_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    if [[ -f /ops/backup/backup.sh ]]; then
        OPS_DIR="/ops"
    else
        OPS_DIR="${_self_dir}/.."
    fi
fi
export FLEET_MODE="${FLEET_MODE:-true}"

if [[ ! -d "$TENANTS_DIR" ]]; then
    echo "❌ [fleet-dispatch] دليل الزبائن غير موجود: ${TENANTS_DIR}" >&2
    exit 1
fi
# السكربتات الهدف تقرأ نفس الدليل عبر loader (اتساق تشغيل يدوي/حاوية)
export FLEET_TENANTS_DIR="$TENANTS_DIR"

TS() { date -u '+%Y-%m-%dT%H:%M:%SZ'; }
log() { echo "[$(TS)] [fleet-dispatch:${MODE}] $*"; }

# ── قفل تشغيلة واحدة (لا تداخل مهام فوق بعضها) ──────────────────────────────
LOCK_FILE="${TMPDIR:-/tmp}/fleet-dispatch.lock"
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
    log "⚠️  مشغّلة سابقة ما تزال تعمل — تخطي هذه الجولة (لا تداخل)"
    exit 0
fi

# ── حصر الزبائن: كل دليل فيه .env (botctl new هو من يكتبه) ──────────────────
tenants=()
for env_path in "$TENANTS_DIR"/*/.env; do
    [[ -f "$env_path" ]] || continue
    tid="$(basename "$(dirname "$env_path")")"
    # keyrings ليس زبوناً (لا يحوي .env أصلاً — حرس دفاعي)
    [[ "$tid" == "keyrings" ]] && continue
    tenants+=("$tid")
done

if [[ ${#tenants[@]} -eq 0 ]]; then
    log "لا زبائن بعد (لا .env تحت ${TENANTS_DIR}) — لا شيء لتشغيله"
    exit 0
fi
log "بدء '${MODE}' لـ ${#tenants[@]} زبون/زبائن: ${tenants[*]}"

# ── تنفيذ معزول الفشل لكل زبون ──────────────────────────────────────────────
FAILURES=0
for tid in "${tenants[@]}"; do
    export FLEET_TENANT_ID="$tid"
    case "$MODE" in
        hourly|daily|weekly|monthly)
            log "→ backup ${tid} (tier=${MODE})"
            if ! /bin/bash "$OPS_DIR/backup/backup.sh" --deployment "$tid" \
                    --tier "$MODE"; then
                log "❌ فشل backup (${MODE}) للزبون ${tid}"
                FAILURES=$((FAILURES + 1))
            fi
            ;;
        sync)
            log "→ central_sync ${tid}"
            if ! /bin/bash "$OPS_DIR/cloud/central_sync.sh"; then
                log "❌ فشل central_sync للزبون ${tid}"
                FAILURES=$((FAILURES + 1))
            fi
            ;;
        drill)
            log "→ restore_drill ${tid}"
            if ! /bin/bash "$OPS_DIR/backup/restore_drill.sh" \
                    --deployment "$tid"; then
                log "❌ فشل restore_drill للزبون ${tid}"
                FAILURES=$((FAILURES + 1))
            fi
            ;;
    esac
done

if [[ "$FAILURES" -gt 0 ]]; then
    log "انتهى '${MODE}': ${FAILURES} فشل من ${#tenants[@]} زبون"
    exit "$FAILURES"
fi
log "انتهى '${MODE}': كل الزبائن (${#tenants[@]}) OK"
exit 0
