#!/usr/bin/env bash
# ops/fleet/scripts/soak_daily.sh — [PHASE_8] فحص اليوم الواحد خلال soak الـ7
# أيام (المهمة 29.1) — كل الزبائن دفعة واحدة بضغطة واحدة.
# ============================================================================
# يجمع في تشغيلة واحدة كل ما تطلبه المهمة 29.1 يومياً:
#   1) docker stats لكل حاوية + free الإجمالي     ← density_check.py (يُسجَّل)
#   2) botctl status (جدول الجميع مع bk/dr)
#   3) botctl doctor --all (كل النشطين — 18 فحصاً لكل زبون)
#   4) نسخ hourly وصلت MinIO المركزي لكل زبون نشط (عمر أحدث عنصر ≤ 25 ساعة)
#   5) دريل الاستعادة لكل زبون نشط عمره ≤ 30 يوماً (من fleet.yml)
#   6) قرص الجذر < 85%
#
# الاستخدام (على الصندوق، من جذع المستودع):
#     bash ops/fleet/scripts/soak_daily.sh --day 3/7 [--note "نص حر"]
#
# القرار: أي بند أحمر = سجّل ملاحظة في docs/incidents/fleet-issues.md فوراً
# (قاعدة المرحلة: كل ملاحظة تُسجَّل — حتى التافهة) وقرر: حل + إعادة soak أم
# توقف عند العدد الحالي (الخط الأحمر 3/4).
#
# Exit codes: 0 يوم نظيف · 1 بند/بنود حمراء (البطاقة أدناه تفصّل أيها).
# ============================================================================
set -uo pipefail

cd "$(dirname "$0")/../../.."          # جذر المستودع
REPO_ROOT="$(pwd)"
FLEET_YML="${BOTCTL_FLEET_YML:-$REPO_ROOT/fleet.yml}"
BOTCTL="bash $REPO_ROOT/ops/fleet/botctl"
BACKUP_C="fleet_backup"
DENSITY="python3 $REPO_ROOT/ops/fleet/scripts/density_check.py"

DAY_LABEL=""
NOTE=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --day) DAY_LABEL="$2"; shift ;;
        --day=*) DAY_LABEL="${1#--day=}" ;;
        --note) NOTE="$2"; shift ;;
        --note=*) NOTE="${1#--note=}" ;;
        *) echo "✗ علم غير معروف: $1 (جرّب --day N/7)" >&2; exit 1 ;;
    esac
    shift
done
[ -n "$DAY_LABEL" ] || { echo "✗ مرّر --day N/7 (مثال: --day 3/7)" >&2; exit 1; }

TS() { date -u '+%Y-%m-%d %H:%M:%S UTC'; }
FAILS=0
ok()   { printf '✅ %s\n' "$*"; }
bad()  { printf '❌ %s\n' "$*"; FAILS=$((FAILS+1)); }
info() { printf '   %s\n' "$*"; }

# نفس عدة verify_bringup_fleet.sh (لا مثبتات مضيف سوى docker+python3)
fleet_exec() {  # fleet_exec <id> <shell…>
    local tid="$1"; shift
    docker exec -e FLEET_MODE=true -e FLEET_TENANT_ID="$tid" \
        -e FLEET_GNUPG_BASE=/tmp/fleet-gnupg \
        "$BACKUP_C" /bin/bash -c \
        "source /ops/fleet/fleet_env_loader.sh 2>/dev/null || exit 2; $*" 2>/dev/null
}

echo "════════════════════════════════════════════════════════════════════"
echo " soak_daily — اليوم ${DAY_LABEL} — $(TS)"
echo "════════════════════════════════════════════════════════════════════"

# ── 1) الكثافة (ذاكرة + حاويات) — تُسجَّل في launch-log.md.density ─────────────
echo
echo "── [1] قياس الكثافة (يُسجَّل في سجل الكثافة) ──"
DENSITY_ARGS=(--append)
NOTE_FULL="soak day ${DAY_LABEL}"
[ -n "$NOTE" ] && NOTE_FULL="soak day ${DAY_LABEL} — ${NOTE}"
DENSITY_ARGS+=(--note "$NOTE_FULL")
"$DENSITY" "${DENSITY_ARGS[@]}"
DENSITY_RC=$?
if [[ $DENSITY_RC -eq 0 ]]; then
    ok "الكثافة ضمن الأخضر (GO)"
elif [[ $DENSITY_RC -eq 3 ]]; then
    ok "الكثافة ضمن الأصفر (PROCEED-WATCH) — هامش 15-30%: راقب عن قرب"
    info "التفاصيل أعلاه — لو ظهر أي تحذير إضافي سجّله في fleet-issues.md"
else
    bad "الكثافة حمراء (STOP) — الهامش < 15% أو تجاوز حدود حاوية"
fi

# ── 2) جدول الزبائن ──────────────────────────────────────────────────────────
echo
echo "── [2] botctl status (الجدول يتضمن bk/dr = آخر نسخة/دريل) ──"
if "$BOTCTL" status --fleet "$FLEET_YML"; then
    ok "status عُرض"
else
    bad "botctl status فشل"
fi

# ── 3) doctor --all ──────────────────────────────────────────────────────────
echo
echo "── [3] botctl doctor --all (18 فحصاً لكل زبون نشط) ──"
if "$BOTCTL" doctor --all --fleet "$FLEET_YML"; then
    ok "doctor --all: كل النشطين خضر"
else
    bad "doctor --all: زبون واحد أحمر على الأقل — التفاصيل أعلاه"
fi

# قائمة النشطين (تستهلكها البنود 4-5)
ACTIVE_JSON="$("$BOTCTL" status --json --fleet "$FLEET_YML" 2>/dev/null || true)"
ACTIVE_IDS="$(printf '%s' "$ACTIVE_JSON" | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
    print(" ".join(t["id"] for t in d.get("tenants", [])
                   if t.get("state") == "active"))
except Exception:
    pass' 2>/dev/null || true)"
if [[ -z "$ACTIVE_IDS" ]]; then
    bad "لا زبائن نشطين قابلين للاكتشاف من fleet.yml"
fi

# ── 4) نسخ hourly وصلت المركزي لكل نشط (عمر أحدث عنصر ≤ 25 ساعة) ─────────────
echo
echo "── [4] نسخ hourly في MinIO المركزي (أحدث عنصر لكل زبون ≤ 25 ساعة) ──"
for tid in $ACTIVE_IDS; do
    raw="$(fleet_exec "$tid" \
        'rclone lsjson "central:${BACKUP_CENTRAL_BUCKET}/${DEPLOYMENT_ID}/backups/" 2>/dev/null')"
    if [[ -z "$raw" ]]; then
        bad "${tid}: المسار المركزي فارغ أو تعذر الوصول (central_sync لم يعمل؟)"
        continue
    fi
    age="$(printf '%s' "$raw" | python3 -c '
import json, sys
from datetime import datetime, timezone
try:
    es = [e for e in json.load(sys.stdin) if not e.get("IsDir")]
    if not es:
        raise ValueError("empty")
    newest = max(e["ModTime"] for e in es)
    mt = datetime.fromisoformat(newest.replace("Z", "+00:00"))
    print(int((datetime.now(timezone.utc) - mt).total_seconds() / 3600))
except Exception:
    print(-1)')"
    if [[ "$age" -eq -1 ]]; then
        bad "${tid}: لا عناصر في المسار المركزي"
    elif [[ "$age" -le 25 ]]; then
        ok "${tid}: أحدث نسخة مركزية عمرها ${age} ساعة"
    else
        bad "${tid}: أحدث نسخة مركزية عمرها ${age} ساعة (> 25) — راجع المُرسِل وcentral_sync"
    fi
done

# ── 5) دريل الاستعادة لكل نشط (≤ 30 يوماً) ───────────────────────────────────
echo
echo "── [5] دريل الاستعادة لكل زبون نشط (عمر ≤ 30 يوماً) ──"
printf '%s' "$ACTIVE_JSON" | python3 -c '
import json, sys
from datetime import datetime, timezone
d = json.load(sys.stdin)
now = datetime.now(timezone.utc)
bad = 0
for t in d.get("tenants", []):
    if t.get("state") != "active":
        continue
    tid = t["id"]
    dr = t.get("last_drill_at") or ""
    if not dr or dr == "never":
        print("NO_DRILL " + tid)
        bad += 1
        continue
    try:
        age = (now - datetime.fromisoformat(dr.replace("Z", "+00:00"))).days
    except ValueError:
        print("BAD_DATE " + tid + " " + dr)
        bad += 1
        continue
    if age > 30:
        print("STALE " + tid + " " + str(age) + "d")
        bad += 1
    else:
        print("OK " + tid + " " + str(age) + "d")
sys.exit(1 if bad else 0)' > /tmp/p8_drill.txt
rc=$?
sed 's/^/     /' /tmp/p8_drill.txt
if [[ $rc -eq 0 ]]; then
    ok "كل النشطين لديهم دريل حديث (≤ 30 يوماً)"
else
    bad "زبون واحد على الأقل بلا دريل حديث — التفاصيل أعلاه"
fi

# ── 6) القرص ─────────────────────────────────────────────────────────────────
echo
echo "── [6] قرص الجذر < 85% ──"
DISK_PCT="$(df -P / | awk 'NR==2 {gsub("%",""); print $5}')"
if [[ "$DISK_PCT" =~ ^[0-9]+$ ]] && [[ "$DISK_PCT" -lt 85 ]]; then
    ok "قرص الجذر ${DISK_PCT}%"
else
    bad "قرص الجذر ${DISK_PCT}% (≥ 85%) — نظّف أو وسّع قبل أن تفشل النسخ"
fi

# ── الحصيلة ─────────────────────────────────────────────────────────────────
echo
echo "════ حصيلة اليوم ${DAY_LABEL}: ${FAILS} بند/بنود حمراء ════"
if [[ "$FAILS" -eq 0 ]]; then
    echo "✅ يوم نظيف — سجّل سطراً في docs/launch-log.md:"
    echo "   echo \"[\$(date -Iseconds)] soak day ${DAY_LABEL}: clean (\${ACTIVE_IDS:+كل الزبائن خضر})\" >> docs/launch-log.md"
else
    echo "❌ سجّل كل بند أحمر الآن في docs/incidents/fleet-issues.md (قالب الملاحظة"
    echo "   جاهز فيه) ثم قرر: حل + إعادة soak من أول يوم أم توقف عند العدد الحالي."
fi
exit $(( FAILS > 0 ? 1 : 0 ))
