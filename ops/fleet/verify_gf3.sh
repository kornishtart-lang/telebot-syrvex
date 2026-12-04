#!/usr/bin/env bash
# ops/fleet/verify_gf3.sh — [PHASE_8] بوابة G-F3: المعايير الثمانية النهائية
# (اليوم 31) آلياً بضغطة واحدة، بتمييز R2G/R4G وقرار «الذاكرة تحكم».
# ============================================================================
# معايير القبول (نص الخطة §G-F3 + القرار المسجل: العتبة تحكم والعدد يُقاس):
#   1) زبائن نشطون ≥ --min-active (افتراضي 3 = بوابة R2G؛ على R4G مرّر 5)
#   2) هامش ذاكرة: أخضر < 70% · مقبول «كحد أدنى قابع» < 85% · أحمر ≥ 85%
#      (النسب تُحسب من إجمالي الصندوق الفعلي — تعمل R2G وR4G بالسواء)
#   3) لا ملاحظة HIGH خلال نافذة الـsoak (--soak-days، افتراضي 7)
#      ولا HIGH «مفتوحة» من أي عمر (الخط الأحمر 4: لا تجاهل HIGH)
#   4) الفحوص الـ18 خضراء لكل زبون نشط (حلقة verify_bringup --fleet --tenant)
#   5) دريل استعادة لكل زبون نشط عمره ≤ 30 يوماً
#   6) نسخ hourly وصلت MinIO المركزي لكل نشط — أحدث عنصر ≤ 25 ساعة
#   7) Prometheus المركزي: أهداف UP ≥ عدد النشطين + 2 (node + pg)
#   8) لا حاوية فوق حد خطتها (over-plan / limit-mismatch = أحمر؛
#      near-limit أصفر تحذيري لا يُسقط البوابة)
#
# الاستخدام (على الصندوق، من جذع المستودع — اليوم 31):
#     bash ops/fleet/verify_gf3.sh                    # بوابة R2G (≥ 3 نشطين)
#     bash ops/fleet/verify_gf3.sh --min-active 5     # سيناريو R4G
#     bash ops/fleet/verify_gf3.sh --prometheus-url http://<minio>:9090
#
# المخرجات: جدول البنود الثمانية + كتلة أدلة جاهزة للصق في
# docs/incidents/fleet-issues.md (جدول «سجل بوابة G-F3»).
#
# Exit code: عدد البنود الحمراء (0 = G-F3 مكتملة).
# ============================================================================
set -uo pipefail

cd "$(dirname "$0")/../.."              # جذر المستودع
REPO_ROOT="$(pwd)"
FLEET_YML="${BOTCTL_FLEET_YML:-$REPO_ROOT/fleet.yml}"
BOTCTL="bash $REPO_ROOT/ops/fleet/botctl"
DENSITY="python3 $REPO_ROOT/ops/fleet/scripts/density_check.py"
ISSUES_MD="$REPO_ROOT/docs/incidents/fleet-issues.md"
BACKUP_C="fleet_backup"

MIN_ACTIVE=3
SOAK_DAYS=7
PROM_URL="${PROMETHEUS_URL:-}"
while [[ $# -gt 0 ]]; do
    case "$1" in
        --min-active) MIN_ACTIVE="$2"; shift ;;
        --min-active=*) MIN_ACTIVE="${1#--min-active=}" ;;
        --soak-days) SOAK_DAYS="$2"; shift ;;
        --soak-days=*) SOAK_DAYS="${1#--soak-days=}" ;;
        --prometheus-url) PROM_URL="$2"; shift ;;
        --prometheus-url=*) PROM_URL="${1#--prometheus-url=}" ;;
        *) echo "✗ علم غير معروف: $1" >&2; exit 1 ;;
    esac
    shift
done

TS() { date -u '+%Y-%m-%d %H:%M:%S UTC'; }
FAILS=0
ok()   { printf '✅ %s\n' "$*"; }
bad()  { printf '❌ %s\n' "$*"; FAILS=$((FAILS+1)); }
info() { printf '   %s\n' "$*"; }

# مصفوفة أدلة البوابة (تُملأ مع كل بند ثم تُطبع كتلة قابلة للصق)
declare -a EV_N EV_R EV_E
ev() {  # ev <رقم> <نتيجة ✓/✗> <دليل>
    EV_N+=("$1"); EV_R+=("$2"); EV_E+=("$3")
}

fleet_exec() {  # fleet_exec <id> <shell…> — نفس عدة verify_bringup_fleet.sh
    local tid="$1"; shift
    docker exec -e FLEET_MODE=true -e FLEET_TENANT_ID="$tid" \
        -e FLEET_GNUPG_BASE=/tmp/fleet-gnupg \
        "$BACKUP_C" /bin/bash -c \
        "source /ops/fleet/fleet_env_loader.sh 2>/dev/null || exit 2; $*" 2>/dev/null
}

echo "════════════════════════════════════════════════════════════════════"
echo " بوابة G-F3 — min-active=${MIN_ACTIVE} · soak=${SOAK_DAYS} أيام — $(TS)"
echo "════════════════════════════════════════════════════════════════════"

[[ -f "$FLEET_YML" ]] || { bad "fleet.yml غير موجود: $FLEET_YML"; exit 1; }

# حالة الأسطول (تُقرأ مرة واحدة — مصدر الحقيقة الواحد)
FLEET_JSON="$("$BOTCTL" status --json --fleet "$FLEET_YML" 2>/dev/null || true)"
[[ -n "$FLEET_JSON" ]] || { bad "تعذر قراءة fleet.yml عبر botctl status"; exit 1; }
ACTIVE_COUNT="$(printf '%s' "$FLEET_JSON" | python3 -c '
import json, sys
d = json.load(sys.stdin)
print(len([t for t in d.get("tenants", []) if t.get("state") == "active"]))')"
ACTIVE_IDS="$(printf '%s' "$FLEET_JSON" | python3 -c '
import json, sys
d = json.load(sys.stdin)
print(" ".join(t["id"] for t in d.get("tenants", [])
               if t.get("state") == "active"))')"
ACTIVE_LIST="$(printf '%s' "$FLEET_JSON" | python3 -c '
import json, sys
d = json.load(sys.stdin)
print(", ".join(t["id"] + "(" + t.get("plan", "?") + ")"
                for t in d.get("tenants", []) if t.get("state") == "active"))')"
info "النشطون (${ACTIVE_COUNT}): ${ACTIVE_LIST:-لا أحد}"

# قياس الكثافة مرة واحدة (يستهلكه البندان 2 و8)
DENSITY_JSON="$("$DENSITY" --json 2>/dev/null || true)"

# ── البند 1: عدد النشطين ─────────────────────────────────────────────────────
echo
echo "── [1] زبائن نشطون ≥ ${MIN_ACTIVE} (R2G؛ R4G: --min-active 5) ──"
if [[ "$ACTIVE_COUNT" =~ ^[0-9]+$ ]] && [[ "$ACTIVE_COUNT" -ge "$MIN_ACTIVE" ]]; then
    ok "active=${ACTIVE_COUNT} ≥ ${MIN_ACTIVE}: ${ACTIVE_LIST}"
    ev 1 "✓" "active=${ACTIVE_COUNT} (${ACTIVE_LIST})"
else
    bad "active=${ACTIVE_COUNT} < ${MIN_ACTIVE} — أضف زبائن أو راجع قرار السقف"
    ev 1 "✗" "active=${ACTIVE_COUNT} < ${MIN_ACTIVE}"
fi

# ── البند 2: هامش الذاكرة ────────────────────────────────────────────────────
echo
echo "── [2] هامش الذاكرة (أخضر <70% · مقبول <85% · أحمر ≥85%) ──"
MEM_LINE="$(printf '%s' "$DENSITY_JSON" | python3 -c '
import json, sys
try:
    m = json.load(sys.stdin)["mem"]
    print(f"{m[\"used_mb\"]:.0f}/{m[\"total_mb\"]:.0f} MB ({m[\"used_pct\"]}%) هامش {m[\"margin_pct\"]}%")
except Exception:
    print("")')"
MEM_PCT="$(printf '%s' "$DENSITY_JSON" | python3 -c '
import json, sys
try:
    print(json.load(sys.stdin)["mem"]["used_pct"])
except Exception:
    print("")')"
if [[ -z "$MEM_PCT" ]]; then
    bad "تعذر قياس الذاكرة (density_check.py --json فشل) — شغّله يدوياً للتشخيص"
    ev 2 "✗" "قياس الذاكرة فشل"
elif python3 -c "import sys; sys.exit(0 if float('$MEM_PCT') < 70 else 1)"; then
    ok "المستخدم ${MEM_LINE} — هامش ≥ 30% (الأخضر الموصى به)"
    ev 2 "✓" "${MEM_LINE} — هامش ≥30%"
elif python3 -c "import sys; sys.exit(0 if float('$MEM_PCT') < 85 else 1)"; then
    ok "المستخدم ${MEM_LINE} — هامش ≥ 15% (الحد الأدنى القابع: البوابة تمر، "
    info "سجّل السقف المُقاس في launch-log ووثّق القرار — الموصى به 30%"
    ev 2 "✓ (حد أدنى)" "${MEM_LINE} — هامش 15-30%"
else
    bad "المستخدم ${MEM_LINE} — هامش < 15%: لا عبور (عتبة 1.7GB/2GB في الخطة)"
    ev 2 "✗" "${MEM_LINE} — هامش <15%"
fi

# ── البند 3: لا HIGH خلال نافذة soak (ولا HIGH مفتوحة إطلاقاً) ───────────────
echo
echo "── [3] لا ملاحظة HIGH خلال آخر ${SOAK_DAYS} أيام (ولا HIGH مفتوحة) ──"
HIGH_REPORT="$(python3 - "$ISSUES_MD" "$SOAK_DAYS" <<'PY'
import re, sys
from datetime import datetime, timezone, timedelta
path, window = sys.argv[1], int(sys.argv[2])
cutoff = datetime.now(timezone.utc) - timedelta(days=window)
try:
    text = open(path, encoding="utf-8").read()
except OSError:
    print("MISSING_FILE"); sys.exit(0)
blocks = re.split(r"\n## ", "\n" + text)[1:]
recent_high, open_high, parsed = 0, 0, 0
for b in blocks:
    mdate = re.search(r"\*\*التاريخ\*\*:\s*【?(\d{4}-\d{2}-\d{2})", b)
    mprio = re.search(r"\*\*الأولوية\*\*:\s*【?\s*(HIGH|MED|LOW)", b)
    mopen = re.search(r"\*\*الحالة\*\*:\s*【?\s*(مفتوحة|حُلَّت|لن تُحل)", b)
    if not (mdate and mprio):
        continue  # قالب فارغ أو ملاحظة غير معبأة — ليست حادثة
    parsed += 1
    prio = mprio.group(1)
    status = mopen.group(1) if mopen else "؟"
    try:
        when = datetime.strptime(mdate.group(1), "%Y-%m-%d").replace(
            tzinfo=timezone.utc)
    except ValueError:
        continue
    if prio == "HIGH" and when >= cutoff:
        recent_high += 1
    if prio == "HIGH" and status == "مفتوحة":
        open_high += 1
print(f"RECENT_HIGH={recent_high} OPEN_HIGH={open_high} PARSED={parsed}")
PY
)"
if [[ "$HIGH_REPORT" == "MISSING_FILE" ]]; then
    bad "docs/incidents/fleet-issues.md غير موجود — سجل الملاحظات جزء من البوابة"
    ev 3 "✗" "الملف غير موجود"
elif [[ "$HIGH_REPORT" =~ RECENT_HIGH=0 ]] && [[ "$HIGH_REPORT" =~ OPEN_HIGH=0 ]]; then
    ok "صفر HIGH خلال النافذة وصفر HIGH مفتوحة (${HIGH_REPORT})"
    ev 3 "✓" "${HIGH_REPORT}"
else
    bad "يوجد HIGH: ${HIGH_REPORT} — الخط الأحمر 4: حل قبل العبور"
    ev 3 "✗" "${HIGH_REPORT}"
fi

# ── البند 4: الفحوص الـ18 لكل زبون نشط ──────────────────────────────────────
echo
echo "── [4] الفحوص الـ18 لكل زبون نشط (أطول بند — دقائق) ──"
CHECK18_FAILS=""
for tid in $ACTIVE_IDS; do
    echo "     … verify_bringup --fleet --tenant ${tid}"
    if bash bringup/verify_bringup.sh --fleet --tenant "$tid" \
            > "/tmp/p8_gf3_18_${tid}.log" 2>&1; then
        ok "18/18 لـ ${tid}"
    else
        bad "فحوص ${tid} حمراء — آخر الأسطر:"
        tail -6 "/tmp/p8_gf3_18_${tid}.log" | sed 's/^/       /'
        CHECK18_FAILS="${CHECK18_FAILS} ${tid}"
    fi
done
if [[ -z "$CHECK18_FAILS" ]]; then
    ev 4 "✓" "18/18 لكل النشطين (${ACTIVE_COUNT})"
else
    ev 4 "✗" "فشل في:${CHECK18_FAILS}"
fi

# ── البند 5: دريل ≤ 30 يوماً لكل نشط ─────────────────────────────────────────
echo
echo "── [5] دريل الاستعادة لكل نشط ≤ 30 يوماً ──"
DRILL_REPORT="$(printf '%s' "$FLEET_JSON" | python3 -c '
import json, sys
from datetime import datetime, timezone
d = json.load(sys.stdin)
now = datetime.now(timezone.utc)
stale = []
for t in d.get("tenants", []):
    if t.get("state") != "active":
        continue
    dr = t.get("last_drill_at") or ""
    if not dr or dr == "never":
        stale.append(t["id"] + "(لا دريل)")
        continue
    try:
        age = (now - datetime.fromisoformat(dr.replace("Z", "+00:00"))).days
    except ValueError:
        age = 999
    if age > 30:
        stale.append(t["id"] + "(" + str(age) + "d)")
print("STALE=" + (",".join(stale) if stale else "none"))')"
if [[ "$DRILL_REPORT" == "STALE=none" ]]; then
    ok "كل النشطين لديهم دريل حديث (≤ 30 يوماً)"
    ev 5 "✓" "الدريل حديث للجميع"
else
    bad "دريل متقادم أو غائب: ${DRILL_REPORT#STALE=}"
    ev 5 "✗" "${DRILL_REPORT#STALE=}"
fi

# ── البند 6: نسخ hourly مركزية طازجة لكل نشط ────────────────────────────────
echo
echo "── [6] نسخ hourly في MinIO المركزي (أحدث عنصر لكل نشط ≤ 25 ساعة) ──"
BACKUP_AGES=""
for tid in $ACTIVE_IDS; do
    raw="$(fleet_exec "$tid" \
        'rclone lsjson "central:${BACKUP_CENTRAL_BUCKET}/${DEPLOYMENT_ID}/backups/" 2>/dev/null')"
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
        bad "${tid}: المسار المركزي فارغ — نسخ hourly لا تصل MinIO"
        BACKUP_AGES="${BACKUP_AGES} ${tid}=EMPTY"
    elif [[ "$age" -le 25 ]]; then
        ok "${tid}: أحدث نسخة مركزية عمرها ${age} ساعة"
        BACKUP_AGES="${BACKUP_AGES} ${tid}=${age}h"
    else
        bad "${tid}: أحدث نسخة مركزية عمرها ${age} ساعة (> 25)"
        BACKUP_AGES="${BACKUP_AGES} ${tid}=${age}h!"
    fi
done
if ! grep -q '!' <<<"$BACKUP_AGES" && ! grep -q 'EMPTY' <<<"$BACKUP_AGES"; then
    ev 6 "✓" "طازجة للجميع:${BACKUP_AGES}"
else
    ev 6 "✗" "${BACKUP_AGES}"
fi

# ── البند 7: المراقبة المركزية ترى الجميع ───────────────────────────────────
echo
echo "── [7] Prometheus المركزي: أهداف UP ≥ ${ACTIVE_COUNT} + 2 (node + pg) ──"
if [[ -z "$PROM_URL" ]]; then
    PROM_URL="$(python3 - "$FLEET_YML" <<'PY'
import sys
sys.path.insert(0, "ops/fleet")
from botctl_lib import state
s = state.load(sys.argv[1])
ep = s.platform.get("central_minio_endpoint", "")
host = ep.split("//")[-1].split("/")[0] if ep else ""
print(f"http://{host}:9090" if host else "")
PY
)"
fi
if [[ -z "$PROM_URL" ]]; then
    bad "لا PROMETHEUS_URL ولا central_minio_endpoint قابل للاشتقاق في fleet.yml"
    ev 7 "✗" "عنوان Prometheus مجهول"
else
    EXPECTED=$((ACTIVE_COUNT + 2))
    if command -v curl >/dev/null 2>&1; then
        body="$(curl -sf --max-time 10 "${PROM_URL}/api/v1/targets" 2>/dev/null || true)"
    else
        body="$(docker exec "$BACKUP_C" wget -qO- -T 10 \
            "${PROM_URL}/api/v1/targets" 2>/dev/null | head -200 || true)"
    fi
    UP_COUNT="$(printf '%s' "$body" | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
    print(len([t for t in d.get("data", {}).get("activeTargets", [])
               if t.get("health") == "up"]))
except Exception:
    print(0)')"
    if [[ "$UP_COUNT" =~ ^[0-9]+$ ]] && [[ "$UP_COUNT" -ge "$EXPECTED" ]]; then
        ok "${UP_COUNT} هدف UP ≥ ${EXPECTED} (${ACTIVE_COUNT} بوت + node + pg)"
        ev 7 "✓" "UP=${UP_COUNT} ≥ ${EXPECTED}"
    else
        bad "الأهداف UP = ${UP_COUNT} < ${EXPECTED} — أعد توليد الكتلة:"
        info "python3 ops/fleet/scripts/update_prometheus_targets.py --box-host <ip> --prometheus <path>"
        ev 7 "✗" "UP=${UP_COUNT} < ${EXPECTED}"
    fi
fi

# ── البند 8: لا حاوية فوق حد خطتها ──────────────────────────────────────────
echo
echo "── [8] لا حاوية فوق حد خطتها (384M basic / 768M pro) ──"
VIOL_RED="$(printf '%s' "$DENSITY_JSON" | python3 -c '
import json, sys
try:
    vs = json.load(sys.stdin).get("violations", [])
    reds = [v for v in vs if v.get("severity") == "RED"]
    print("\n".join(v["container"] + ": " + v["type"] for v in reds))
except Exception:
    print("MEASURE_FAILED")')"
VIOL_YELLOW="$(printf '%s' "$DENSITY_JSON" | python3 -c '
import json, sys
try:
    vs = json.load(sys.stdin).get("violations", [])
    print(len([v for v in vs if v.get("severity") == "YELLOW"]))
except Exception:
    print(0)')"
if [[ "$VIOL_RED" == "MEASURE_FAILED" ]]; then
    bad "تعذر فحص حدود الحاويات (density_check.py --json فشل)"
    ev 8 "✗" "القياس فشل"
elif [[ -z "$VIOL_RED" ]]; then
    if [[ "$VIOL_YELLOW" -gt 0 ]]; then
        ok "لا حاوية فوق حد خطتها (${VIOL_YELLOW} قرب الحد > 90% — تحذير أصفر)"
        ev 8 "✓" "لا تجاوز؛ ${VIOL_YELLOW} near-limit"
    else
        ok "لا حاوية فوق حد خطتها ولا قرب الحد"
        ev 8 "✓" "كل بوت ≤ حد خطته"
    fi
else
    bad "تجاوزات حمراء (حدود وهمية أو استهلاك فوق الخطة):"
    printf '%s\n' "$VIOL_RED" | sed 's/^/       /'
    ev 8 "✗" "$(printf '%s' "$VIOL_RED" | tr '\n' '; ')"
fi

# ── الحصيلة + كتلة الأدلة ────────────────────────────────────────────────────
echo
echo "════════════════════════════════════════════════════════════════════"
if [[ "$FAILS" -eq 0 ]]; then
    echo " G-F3: PASS — المعايير الثمانية كلها خضراء (البطاقة أدناه للسجل)"
else
    echo " G-F3: FAIL — ${FAILS} بند/بنود حمراء (لا عبور — الخط الأحمر: لا"
    echo " بوابة قبل خضرتها، ولا تخفيف معيار لتمريرها)"
fi
echo "════════════════════════════════════════════════════════════════════"
echo
echo "── كتلة الأدلة (الصقها في جدول «سجل بوابة G-F3» بـ fleet-issues.md) ──"
echo
CRIT_NAMES=("زبائن نشطون ≥ الحد الأدنى" "هامش الذاكرة" "لا HIGH خلال soak"
            "الفحوص الـ18 لكل نشط" "دريل ≤ 30 يوماً" "نسخ hourly مركزية"
            "مراقبة مركزية UP" "حدود الحاويات")
echo "| البند | النتيجة | الدليل |"
echo "|---|---|---|"
for i in "${!EV_N[@]}"; do
    n="${EV_N[$i]}"
    echo "| ${n}. ${CRIT_NAMES[$((n - 1))]} | ${EV_R[$i]} | ${EV_E[$i]} |"
done
echo
echo "فُحصت بوابة G-F3 بتاريخ $(TS) — الحد الأدنى ${MIN_ACTIVE} نشطاً ونافذة soak ${SOAK_DAYS} أيام."
exit "$FAILS"
