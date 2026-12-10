#!/usr/bin/env bash
# ops/fleet/verify_bringup_fleet.sh — [PHASE_7] فحوص الـ18 المكيّفة للأسطول
# على صندوق R2G الحقيقي (تكييف bringup/verify_bringup.sh للنشر متعدد الزبائن).
# ============================================================================
# التوجيه الرسمي من جذع المستودع (واجهة واحدة للأيام 17-21):
#     bash bringup/verify_bringup.sh --fleet [--tenant trial-01] [أوضاع]
#
# الأوضاع:
#   (افتراضي)     الفحوص الـ18 كاملة (PHASE_7 §17.1) بعد up -d
#   --sql          فحوص SQL إضافية (سطر مستخدم حقيقي + مفاتيح الإعدادات
#                  الأساسية + آخر طلب) — بعد شراء تجريبي فعلي من تيليجرام
#   --db-subsystem النصف السكربتي من فحوص 13-17: نسخة محققة + لا نص صريح
#                  + مقاييس /metrics للبوت + هدف postgres-exporter UP مركزياً
#   --after-soak   بعد 24 ساعة تشغيل: عمر الحاويات ≥ 24h + RestartCount=0 +
#                  مسح ERROR بنافذة كاملة + قرص < 85% + ذاكرة ضمن الحدود
#                  ثم إعادة الفحوص الـ18
#   --run-drill    يشغّل دريل استعادة حقيقياً (فحص 17) بدل قراءة آخر حالة
#   --tenant <id>  زبون الفحص (افتراضياً: الزبون الوحيد في fleet.yml)
#
# مبدأ التنفيذ: كل الأدوات الثقيلة تعمل عبر docker exec داخل حاوية fleet_backup
# (صندوق العدة: psql/rclone/gpg) — لا اعتماد على تثبيت المضيف إلا docker و
# python3 (botctl نفسه يحتاجهما). هوية كل فحص زبوني تُحمَّل عبر
# fleet_env_loader.sh داخل الحاوية (نفس مسار التشغيل الحقيقي بالضبط).
#
# Exit code: عدد الفحوص الفاشلة (0 = كلها خضراء).
#
# ملاءمات موثقة عن نص الخطة (السبب بين قوسين):
#   - فحص 4: عبر منفذ المضيف 8080+فهرس (كان localhost:8080 ثابتاً) — المنافذ
#     لكل زبون الآن. fallback: docker exec python داخل الحاوية.
#   - فحص 6: status المخطط عبر SELECT من schema_migrations بدور الزبون (كان
#     python3 ops/db/migrate.py status) — يعمل من داخل الحاوية بلا مثبتات مضيف.
#   - فحص 9/10: نافذة --since 15m بدل --tail=20 (ذيل 20 سطراً أعمى على
#     حاوية طويلة العمر؛ نفس فلسفة G-M للنشر الواحد).
# ============================================================================
set -uo pipefail

cd "$(dirname "$0")/../.."          # جذر المستودع (نفس انضباط bringup)
REPO_ROOT="$(pwd)"
FLEET_YML="${BOTCTL_FLEET_YML:-$REPO_ROOT/fleet.yml}"
BOTCTL="bash $REPO_ROOT/ops/fleet/botctl"
PG_C="fleet_postgres"
REDIS_C="fleet_redis"
BACKUP_C="fleet_backup"
LOG_SINCE="15m"

TS() { date -u '+%Y-%m-%d %H:%M:%S UTC'; }
FAILS=0
SKIPS=0
ok()   { printf '✅ %s\n' "$*"; }
bad()  { printf '❌ %s\n' "$*"; FAILS=$((FAILS+1)); }
skip() { printf '⏭️  %s (SKIPPED)\n' "$*"; SKIPS=$((SKIPS+1)); }
info() { printf '   %s\n' "$*"; }

MODE="default"
TENANT=""
RUN_DRILL=0
ARGS=()
while [[ $# -gt 0 ]]; do
    case "$1" in
        --sql) MODE="sql" ;;
        --db-subsystem) MODE="db-subsystem" ;;
        --after-soak) MODE="after-soak"; LOG_SINCE="25h" ;;
        --run-drill) RUN_DRILL=1 ;;
        --tenant) TENANT="$2"; shift ;;
        --tenant=*) TENANT="${1#--tenant=}" ;;
        *) ARGS+=("$1") ;;
    esac
    shift
done

# ── قارئ .env المنصة (القيمة لا تُطبع للمفاتيح السرية) ────────────────────────
platform_env_get() {  # platform_env_get KEY
    [[ -f "$REPO_ROOT/.env" ]] && sed -n "s/^${1}=//p" "$REPO_ROOT/.env" | head -1 \
        | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//"
}

# ── تنفيذ بهوية زبون داخل حاوية العدة (loader يعزل كل شيء) ──────────────────
# fleet_exec <id> <shell…> → 0 نجاح؛ stderr الـloader يُكتم (سطر معلوماته فقط)
fleet_exec() {
    local tid="$1"; shift
    docker exec -e FLEET_MODE=true -e FLEET_TENANT_ID="$tid" \
        -e FLEET_GNUPG_BASE=/tmp/fleet-gnupg \
        "$BACKUP_C" /bin/bash -c \
        "source /ops/fleet/fleet_env_loader.sh 2>/dev/null || exit 2; $*" 2>/dev/null
}

echo "════════════════════════════════════════════════════════════════════"
echo " PHASE_7 verify_bringup (fleet) — mode: ${MODE} — $(TS)"
echo "════════════════════════════════════════════════════════════════════"

# ── المتطلبات + اكتشاف الزبون ────────────────────────────────────────────────
command -v docker >/dev/null 2>&1 || { bad "docker غير متاح على هذا المضيف"; exit 1; }
command -v python3 >/dev/null 2>&1 || { bad "python3 غير متاح (botctl يحتاجه)"; exit 1; }
[[ -f "$FLEET_YML" ]] || { bad "fleet.yml غير موجود: $FLEET_YML"; exit 1; }

if [[ -z "$TENANT" ]]; then
    TENANT="$("$BOTCTL" status --json --fleet "$FLEET_YML" 2>/dev/null \
        | python3 -c 'import json,sys; d=json.load(sys.stdin); t=[x["id"] for x in d.get("tenants",[])]; print(t[0] if len(t)==1 else "")' 2>/dev/null || true)"
    if [[ -z "$TENANT" ]]; then
        bad "لا يمكن اكتشاف زبون الفحص تلقائياً (لا زبائن أو أكثر من واحد) — مرّر --tenant <id>"
        exit 1
    fi
    info "اكتُشف زبون الفحص تلقائياً: ${TENANT}"
fi
BOT_C="bot_${TENANT}"

# خصائص الزبون (منفذ الصحة + القاعدة + الدور) من مصدر الحقيقة الواحد
T_JSON="$("$BOTCTL" status "$TENANT" --json --fleet "$FLEET_YML" 2>/dev/null || true)"
if [[ -z "$T_JSON" ]]; then
    bad "تعذر قراءة حالة الزبون ${TENANT} من fleet.yml (botctl status فشل)"
    exit 1
fi
TENANT_PORT="$(printf '%s' "$T_JSON" | python3 -c 'import json,sys; print(json.load(sys.stdin)["tenant"]["health_port"])')"
TENANT_DB="$(printf '%s' "$T_JSON" | python3 -c 'import json,sys; print(json.load(sys.stdin)["tenant"]["pg_database"])')"
TENANT_ROLE="$(printf '%s' "$T_JSON" | python3 -c 'import json,sys; print(json.load(sys.stdin)["tenant"]["pg_role"])')"

# psql بهوية الزبون داخل حاوية العدة (لا كلمة سر على سطر أوامر المضيف)
tenant_psql() {  # tenant_psql <sql> → stdout
    fleet_exec "$TENANT" \
        "export PGPASSWORD=\"\$POSTGRES_PASSWORD\"; psql -h \"\$POSTGRES_HOST\" -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -tA -c \"$1\""
}

# ─────────────────────────────────────────────────────────────────────────────
# الفحوص الأساسية 1-3 + 9-10 (حاويات المنصة والزبون)
# ─────────────────────────────────────────────────────────────────────────────
check_containers() {
    echo
    echo "── [1] الحاويات: كلها Up (+healthy لمن له healthcheck) ──"
    local expected="$PG_C $REDIS_C $BACKUP_C fleet_node_exporter fleet_pg_exporter"
    # كل زبون نشط يجب أن تكون حاويته Up
    local active
    active="$("$BOTCTL" status --json --fleet "$FLEET_YML" 2>/dev/null \
        | python3 -c 'import json,sys; d=json.load(sys.stdin); print(" ".join("bot_"+x["id"] for x in d.get("tenants",[]) if x["state"]=="active"))')"
    [[ -n "$active" ]] && expected="$expected $active"
    local missing=0
    # كل الحاويات دفعة واحدة ثم مطابقة تامة في bash (لا افتراض دلالة
    # --filter name= بين substring/regex عبر إصدارات docker)
    local ps_all
    ps_all="$(docker ps -a --format '{{.Names}}\t{{.Status}}' 2>/dev/null || true)"
    for c in $expected; do
        local status
        status="$(printf '%s\n' "$ps_all" | awk -F'\t' -v n="$c" '$1 == n {print $2; exit}')"
        if [[ -z "$status" ]]; then
            bad "الحاوية ${c} غير موجودة إطلاقاً"
            missing=1
        elif [[ "$status" != Up* ]]; then
            bad "الحاوية ${c} ليست Up: ${status}"
        elif [[ "$status" == *"unhealthy"* ]]; then
            bad "الحاوية ${c} Up لكن UNHEALTHY: ${status}"
        else
            ok "${c}: ${status}"
        fi
    done
    [[ "$missing" -eq 0 ]] && info "الحاويات المتوقعة: ${expected}"
}

check_platform_services() {
    echo
    echo "── [2] PostgreSQL: pg_isready ──"
    local pg_admin
    pg_admin="$(platform_env_get PLATFORM_PG_ADMIN_USER)"
    if docker exec "$PG_C" pg_isready -U "${pg_admin:-postgres}" >/dev/null 2>&1; then
        ok "pg_isready ناجح (من داخل fleet_postgres)"
    else
        bad "pg_isready فشل داخل fleet_postgres"
    fi

    echo
    echo "── [3] Redis: PING ──"
    local rpw
    rpw="$(platform_env_get REDIS_PASSWORD)"
    local ping_args=(redis-cli)
    [[ -n "$rpw" ]] && ping_args+=(-a "$rpw")
    if docker exec "$REDIS_C" "${ping_args[@]}" ping 2>/dev/null | grep -q PONG; then
        ok "redis-cli PING → PONG"
    else
        bad "redis-cli PING لم يُرجع PONG"
    fi
}

check_logs() {
    echo
    echo "── [9] سجل postgres بلا ERROR/FATAL (نافذة ${LOG_SINCE}) ──"
    local errs
    errs="$(docker logs "$PG_C" --since "$LOG_SINCE" 2>&1 | grep -cE 'ERROR|FATAL' || true)"
    if [[ "$errs" -eq 0 ]]; then
        ok "0 سطر ERROR/FATAL خلال ${LOG_SINCE}"
    else
        bad "${errs} سطر ERROR/FATAL في سجل postgres خلال ${LOG_SINCE}:"
        docker logs "$PG_C" --since "$LOG_SINCE" 2>&1 | grep -E 'ERROR|FATAL' | head -5 | sed 's/^/     /'
    fi

    echo
    echo "── [10] سجل redis بلا ERROR/FATAL (نافذة ${LOG_SINCE}) ──"
    errs="$(docker logs "$REDIS_C" --since "$LOG_SINCE" 2>&1 | grep -cE 'ERROR|FATAL' || true)"
    if [[ "$errs" -eq 0 ]]; then
        ok "0 سطر ERROR/FATAL خلال ${LOG_SINCE}"
    else
        bad "${errs} سطر ERROR/FATAL في سجل redis خلال ${LOG_SINCE}"
    fi
}

# ─────────────────────────────────────────────────────────────────────────────
# الفحوص الزبونية 4-6 (الصحة + المخطط)
# ─────────────────────────────────────────────────────────────────────────────
check_tenant_health() {
    echo
    echo "── [4] بوت ${TENANT}: /health عبر منفذ المضيف ${TENANT_PORT} ──"
    local body=""
    if command -v curl >/dev/null 2>&1; then
        body="$(curl -sf --max-time 10 "http://localhost:${TENANT_PORT}/health" 2>/dev/null || true)"
    fi
    if [[ -n "$body" ]]; then
        ok "/health ردّ 200: ${body:0:100}"
    elif docker exec "$BOT_C" python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=5)" >/dev/null 2>&1; then
        ok "/health 200 من داخل الحاوية (منفذ المضيف لم يُفحص — curl غائب أو المنفذ محجوب)"
    else
        bad "/health لا يستجيب (منفذ المضيف ${TENANT_PORT} وداخل الحاوية كلاهما)"
    fi
}

check_tenant_schema() {
    echo
    echo "── [5] قاعدة الزبون ${TENANT_DB}: جداول المخطط (\\dt عبر دور الزبون) ──"
    local tables
    tables="$(tenant_psql "SELECT count(*) FROM information_schema.tables WHERE table_schema='public'")"
    if [[ "$tables" =~ ^[0-9]+$ ]] && [[ "$tables" -ge 14 ]]; then
        ok "${tables} جدولاً في public (المطلوب ≥ 14 — مجموعة ORM الكاملة)"
    else
        bad "جداول public = '${tables}' (المطلوب ≥ 14) — هل اكتمل migrate الأول؟"
    fi

    echo
    echo "── [6] حالة المخطط (schema_migrations) ──"
    local ver n
    ver="$(tenant_psql "SELECT version FROM schema_migrations ORDER BY version DESC LIMIT 1")"
    n="$(tenant_psql "SELECT count(*) FROM schema_migrations")"
    if [[ -n "$ver" && "${ver:-ERR}" != "ERR" ]]; then
        ok "آخر نسخة مخطط: ${ver} (${n} هجرة مطبقة)"
    else
        bad "تعذر قراءة schema_migrations (ربما الجدول غير موجود)"
    fi
}

# ─────────────────────────────────────────────────────────────────────────────
# فحوص botctl 7-8 + 18
# ─────────────────────────────────────────────────────────────────────────────
check_botctl() {
    echo
    echo "── [7] botctl doctor ${TENANT} ──"
    if "$BOTCTL" doctor "$TENANT" --fleet "$FLEET_YML" >/tmp/f7_doctor.txt 2>&1; then
        ok "doctor ${TENANT}: كل الفحوص خضراء"
    else
        bad "doctor ${TENANT} فشل (رمز $?):"
        grep '✗' /tmp/f7_doctor.txt | head -5 | sed 's/^/     /'
    fi

    echo
    echo "── [8] botctl status (كل الزبائن) ──"
    if "$BOTCTL" status --fleet "$FLEET_YML" >/tmp/f7_status.txt 2>&1 \
        && grep -qE 'active|pending' /tmp/f7_status.txt; then
        ok "status يعرض الزبائن:"
        sed 's/^/     /' /tmp/f7_status.txt | head -8
    else
        bad "botctl status فشل أو لا يعرض زبائن"
    fi
}

check_doctor_sql() {
    echo
    echo "── [18] botctl doctor ${TENANT} --sql (فحص SQL كامل) ──"
    if "$BOTCTL" doctor "$TENANT" --sql --fleet "$FLEET_YML" >/tmp/f7_dsql.txt 2>&1; then
        ok "doctor --sql: الجداول + اتصال الدور كلها خضراء"
    else
        bad "doctor --sql فشل:"
        grep '✗' /tmp/f7_dsql.txt | head -5 | sed 's/^/     /'
    fi
}

# ─────────────────────────────────────────────────────────────────────────────
# فحوص السحابة والمفاتيح 11-12 + 16
# ─────────────────────────────────────────────────────────────────────────────
check_cloud_backup() {
    echo
    echo "── [11] آخر نسخة في المسار السحابي المعزول (offsite) ──"
    local latest
    latest="$(fleet_exec "$TENANT" 'rclone lsf "$BACKUP_CLOUD_PATH" 2>/dev/null | sort | tail -1')"
    if [[ -n "$latest" ]]; then
        ok "أحدث عنصر بعيد: ${latest}"
    else
        bad "المسار السحابي فارغ أو تعذر الوصول (rclone lsf \$BACKUP_CLOUD_PATH)"
    fi

    echo
    echo "── [16] وصول النسخ إلى MinIO المركزي (central) ──"
    local central_latest
    central_latest="$(fleet_exec "$TENANT" \
        'rclone lsf "central:${BACKUP_CENTRAL_BUCKET}/${DEPLOYMENT_ID}/backups/" 2>/dev/null | sort | tail -1')"
    if [[ -n "$central_latest" ]]; then
        ok "مركزياً آخر عنصر: ${central_latest}"
    else
        bad "المسار المركزي فارغ (central_sync لم ينسخ بعد؟) — عد بعد ساعة من التشغيل"
    fi
}

check_gpg() {
    echo
    echo "── [12] زوج مفاتيح GPG للزبون (داخل حاوية العدة) ──"
    local fpr
    fpr="$(fleet_exec "$TENANT" \
        'GNUPGHOME="${BACKUP_GPG_HOME}" gpg --list-keys --with-colons 2>/dev/null | grep -c "^fpr:"')"
    if [[ "$fpr" =~ ^[0-9]+$ ]] && [[ "$fpr" -ge 1 ]]; then
        ok "keyring الزبون يعمل داخل الحاوية (${fpr} بصمة)"
    else
        bad "لا مفاتيح في keyring الزبون داخل الحاوية (تمت التهيئة بواسطة loader؟)"
    fi
}

# ─────────────────────────────────────────────────────────────────────────────
# فحوص المراقبة 13-15
# ─────────────────────────────────────────────────────────────────────────────
scrape() {  # scrape <url> → body على stdout (curl ثم wget داخل الحاوية)
    local url="$1"
    if command -v curl >/dev/null 2>&1; then
        curl -sf --max-time 10 "$url" 2>/dev/null || true
    else
        docker exec "$PG_C" wget -qO- -T 10 "$url" 2>/dev/null | head -200 || true
    fi
}

check_exporters() {
    echo
    echo "── [13] node-exporter metrics (منفذ 9100) ──"
    local body
    body="$(scrape "http://localhost:9100/metrics")"
    if [[ -n "$body" ]] && printf '%s' "$body" | grep -q '^node_'; then
        ok "مقاييس node_* تصل (المضيف يُرى فعلاً — ليس مقاييس الحاوية)"
    else
        bad "لا مقاييس node_* على :9100 (تركيب /host في compose.platform.yml؟)"
    fi

    echo
    echo "── [14] postgres-exporter metrics (منفذ 9187) ──"
    body="$(scrape "http://localhost:9187/metrics")"
    if [[ -n "$body" ]] && printf '%s' "$body" | grep -q '^pg_'; then
        ok "مقاييس pg_* تصل"
    else
        bad "لا مقاييس pg_* على :9187 (DATA_SOURCE_NAME في .env المنصة؟)"
    fi
}

check_prometheus() {
    echo
    echo "── [15] Prometheus المركزي يرى أهداف الصندوق ──"
    local prom_url="${PROMETHEUS_URL:-}"
    if [[ -z "$prom_url" ]]; then
        local ep
        ep="$(python3 - "$FLEET_YML" <<'PY'
import sys
sys.path.insert(0, "ops/fleet")
from botctl_lib import state
s = state.load(sys.argv[1])
ep = s.platform.get("central_minio_endpoint", "")
# https://minio.example.com:9000 → http://<host>:9090
host = ep.split("//")[-1].split("/")[0] if ep else ""
print(f"http://{host}:9090" if host else "")
PY
)"
        prom_url="$ep"
    fi
    if [[ -z "$prom_url" ]]; then
        skip "لا PROMETHEUS_URL ولا central_minio_endpoint قابل للاشتقاق في fleet.yml"
        return
    fi
    info "الاستعلام: ${prom_url}/api/v1/targets"
    local body
    body="$(scrape "${prom_url}/api/v1/targets")"
    if [[ -z "$body" ]]; then
        bad "لا استجابة من Prometheus المركزي (${prom_url}) — راجع صندوق MinIO"
        return
    fi
    local up_count
    up_count="$(printf '%s' "$body" | python3 -c 'import json,sys
try:
    d = json.load(sys.stdin)
    ts = [t for t in d.get("data", {}).get("activeTargets", [])
          if t.get("health") == "up"]
    print(len(ts))
except Exception:
    print(0)')"
    if [[ "$up_count" =~ ^[0-9]+$ ]] && [[ "$up_count" -ge 3 ]]; then
        ok "${up_count} هدف/أهداف UP مركزياً (المطلوب ≥ 3: node + pg + بوت الزبون)"
    else
        bad "الأهداف UP = ${up_count} (المطلوب ≥ 3) — شغّل update_prometheus_targets.py على صندوق MinIO"
    fi
}

# ─────────────────────────────────────────────────────────────────────────────
# فحص 17: دريل الاستعادة
# ─────────────────────────────────────────────────────────────────────────────
check_drill() {
    echo
    echo "── [17] دريل الاستعادة (آخر حالة أو تشغيل حقيقي بـ --run-drill) ──"
    if [[ "$RUN_DRILL" -eq 1 ]]; then
        info "تشغيل دريل حقيقي لـ ${TENANT} (قد يستغرق دقائق)…"
        if fleet_exec "$TENANT" '/bin/bash /ops/backup/restore_drill.sh --deployment "$FLEET_TENANT_ID"'; then
            ok "دريل الاستعادة نجح فعلياً (قاعدة scratch أُنشئت واستُعيدت ثم أُسقطت)"
        else
            bad "دريل الاستعادة الحقيقي فشل — راجع drill_state.json وسجل fleet_backup"
        fi
        return
    fi
    local ds
    ds="$(fleet_exec "$TENANT" 'cat "${BACKUP_DIR}/drill_state.json" 2>/dev/null || echo MISSING')"
    if [[ "$ds" == "MISSING" || -z "$ds" ]]; then
        bad "لا drill_state.json للزبون — شغّل الدرايل أولاً: bash bringup/verify_bringup.sh --fleet --run-drill --tenant ${TENANT}"
        return
    fi
    local st
    st="$(printf '%s' "$ds" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("status","?"))' 2>/dev/null || echo "?")"
    if [[ "$st" == "ok" ]]; then
        ok "آخر دريل: ok ($(printf '%s' "$ds" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("finished_at","?"), d.get("tables_ok","?"), "/", d.get("tables_checked","?"))' 2>/dev/null))"
    else
        bad "آخر دريل حالته: ${st} — أعد التشغيل بـ --run-drill بعد معرفة السبب"
    fi
}

# ─────────────────────────────────────────────────────────────────────────────
# الأوضاع
# ─────────────────────────────────────────────────────────────────────────────
run_core_18() {
    check_containers
    check_platform_services
    check_tenant_health
    check_tenant_schema
    check_botctl
    check_logs
    check_cloud_backup
    check_gpg
    check_exporters
    check_prometheus
    check_drill
    check_doctor_sql
}

run_sql_extra() {
    echo
    echo "═══ فحوص SQL إضافية (--sql) — بعد شراء تجريبي فعلي من تيليجرام ═══"
    echo
    echo "── [S1] سطر مستخدم حقيقي في users ──"
    local users
    users="$(tenant_psql "SELECT count(*) FROM users")"
    if [[ "$users" =~ ^[0-9]+$ ]] && [[ "$users" -ge 1 ]]; then
        ok "${users} مستخدم (بدأ المشغل /start فعلاً)"
    else
        bad "جدول users فارغ — نفّذ /start من حساب أدمن البوت التجريبي أولاً"
    fi

    echo
    echo "── [S2] مفاتيح الإعدادات الأساسية ──"
    local keys
    keys="$(tenant_psql "SELECT count(*) FROM settings WHERE key IN ('dollar_rate','emergency_stop','store_mode','min_deposit')")"
    if [[ "$keys" =~ ^[0-9]+$ ]] && [[ "$keys" -ge 4 ]]; then
        ok "المفاتيح الأساسية الأربعة موجودة (${keys}/4)"
    else
        bad "مفاتيح أساسية ناقصة (${keys}/4) — الإعدادات الافتراضية لم تُزرع؟"
    fi

    echo
    echo "── [S3] آخر طلب (إن وُجد) ──"
    local last_order
    last_order="$(tenant_psql "SELECT id || '|' || user_id || '|' || total || '|' || status FROM orders ORDER BY id DESC LIMIT 1")"
    if [[ -n "$last_order" ]]; then
        ok "آخر طلب (id|user|total|status): ${last_order}"
    else
        info "لا طلبات بعد (لم يُنفّذ الشراء التجريبي) — ليس فشلاً بحد ذاته"
    fi

    echo
    echo "── [S4] عزل الاتصال: دور الزبون يُرفض من قواعد الآخرين ──"
    local others
    others="$(python3 - "$FLEET_YML" "$TENANT" <<'PY'
import sys
sys.path.insert(0, "ops/fleet")
from botctl_lib import state
s = state.load(sys.argv[1])
me = sys.argv[2]
print(" ".join(t.pg_database for t in s.tenants
              if t.pg_database and t.id != me))
PY
)"
    if [[ -z "$others" ]]; then
        info "زبون واحد فقط على الصندوق — لا قواعد جيران لفحص الرفض (يُفحص تلقائياً في doctor عند تعدد الزبائن)"
    else
        local leaked=0
        for db in $others; do
            if fleet_exec "$TENANT" "export PGPASSWORD=\"\$POSTGRES_PASSWORD\"; psql -h \"\$POSTGRES_HOST\" -U \"\$POSTGRES_USER\" -d '$db' -tAc 'SELECT 1' >/dev/null 2>&1"; then
                bad "عزل مكسور: دور ${TENANT_ROLE} اتصل بقاعدة الجار ${db}"
                leaked=1
            fi
        done
        [[ "$leaked" -eq 0 ]] && ok "رُفض الاتصال بكل قواعد الجيران (${others})"
    fi
}

run_db_subsystem() {
    echo
    echo "═══ نصف فحوص نظام القاعدة/النسخ (--db-subsystem) ═══"
    echo
    echo "── [B1] آخر نسخة موقّعة تُفك وتُتحقق (backup.sh --verify-last) ──"
    if fleet_exec "$TENANT" '/bin/bash /ops/backup/backup.sh --verify-last --deployment "$FLEET_TENANT_ID"'; then
        ok "آخر نسخة: VERIFIED (توقيع + فك تسفير إلى عدّاد — لا نص صريح على القرص)"
    else
        bad "التحقق من آخر نسخة فشل"
    fi

    echo
    echo "── [B2] لا نص صريح على القرص (لا .sql/.sql.gz خارج gpg) ──"
    local plain
    plain="$(fleet_exec "$TENANT" 'find "${BACKUP_DIR}" -maxdepth 2 -name "*.sql" -o -name "*.sql.gz" 2>/dev/null | head -3')"
    if [[ -z "$plain" ]]; then
        ok "لا ملفات SQL صريحة تحت BACKUP_DIR (R11)"
    else
        bad "ملفات صريحة موجودة:"
        printf '%s\n' "$plain" | sed 's/^/     /'
    fi

    echo
    echo "── [B3] مقاييس البوت /metrics (db_pool_* + مفاتيح Bearer) ──"
    local hkey body
    hkey="$(sed -n 's/^HEALTH_API_KEY=//p' "$REPO_ROOT/tenants/${TENANT}/.env" 2>/dev/null | head -1)"
    if [[ -z "$hkey" ]]; then
        skip "لا HEALTH_API_KEY في .env الزبون"
    else
        body="$(curl -sf --max-time 10 -H "Authorization: Bearer ${hkey}" \
            "http://localhost:${TENANT_PORT}/metrics" 2>/dev/null || true)"
        if [[ -n "$body" ]] && printf '%s' "$body" | grep -q '^db_pool_'; then
            ok "مقاييس db_pool_* تُصدَّر من بوت ${TENANT}"
        else
            bad "لا db_pool_* على :${TENANT_PORT}/metrics (curl غائب على المضيف أو البوت لا يصدّر)"
        fi
    fi

    check_prometheus   # [B4] هدف postgres-exporter UP مركزياً
    check_cloud_backup # [B5] offsite + central وصلوا
}

run_after_soak() {
    echo
    echo "═══ فحوص ما بعد الـsoak (--after-soak — نافذة 24 ساعة) ═══"
    echo
    echo "── [A1] عمر حاويات المنصة ≥ 24h ──"
    local now_ts
    now_ts="$(date +%s)"
    local bad_uptime=0
    for c in "$PG_C" "$REDIS_C" "$BACKUP_C" "$BOT_C"; do
        local started_ts age_h
        # StartedAt بصيغة ISO 8601 UTC — GNU date يفكها مباشرة
        started_ts="$(date -d "$(docker inspect -f '{{.State.StartedAt}}' "$c" 2>/dev/null)" +%s 2>/dev/null || echo 0)"
        if [[ -z "$started_ts" || "$started_ts" -eq 0 ]]; then
            bad "تعذر قراءة عمر ${c}"
            bad_uptime=1
            continue
        fi
        age_h=$(( (now_ts - started_ts) / 3600 ))
        if [[ "$age_h" -ge 24 ]]; then
            ok "${c}: ${age_h} ساعة تشغيل متصل"
        else
            bad "${c}: عمره ${age_h} ساعة فقط (< 24h — أُعيد تشغيله خلال الـsoak؟)"
            bad_uptime=1
        fi
    done

    echo
    echo "── [A2] RestartCount == 0 (لا انهيارات خلف إعادة التشغيل التلقائية) ──"
    local rc
    for c in "$PG_C" "$REDIS_C" "$BACKUP_C" "$BOT_C"; do
        rc="$(docker inspect -f '{{.RestartCount}}' "$c" 2>/dev/null || echo '?')"
        if [[ "$rc" == "0" ]]; then
            ok "${c}: 0 إعادة تشغيل"
        else
            bad "${c}: RestartCount=${rc}"
        fi
    done

    echo
    echo "── [A3] سجل بوت الزبون بلا ERROR/traceback (نافذة ${LOG_SINCE}) ──"
    local errs
    errs="$(docker logs "$BOT_C" --since "$LOG_SINCE" 2>&1 | grep -cE 'ERROR|Traceback' || true)"
    if [[ "$errs" -eq 0 ]]; then
        ok "0 سطر ERROR/Traceback في سجل البوت"
    else
        bad "${errs} سطر ERROR/Traceback في سجل البوت:"
        docker logs "$BOT_C" --since "$LOG_SINCE" 2>&1 | grep -E 'ERROR|Traceback' | head -5 | sed 's/^/     /'
    fi

    echo
    echo "── [A4] القرص < 85% على / ──"
    local pct
    pct="$(df -P / | awk 'NR==2 {gsub("%",""); print $5}')"
    if [[ "$pct" -lt 85 ]]; then
        ok "استخدام /: ${pct}%"
    else
        bad "استخدام /: ${pct}% (≥ 85%) — نظّف docker system prune أو وسّع القرص"
    fi

    echo
    echo "── [A5] ذاكرة الحاويات ضمن الحدود (docker stats) ──"
    docker stats --no-stream --format '{{.Name}}\t{{.MemUsage}}' 2>/dev/null | sed 's/^/     /'
    info "(المراجعة البصرية — الحدود مفروضة بـ mem_limit؛ تجاوزها يعني OOM-kill ظاهر في [A2])"

    # ثم إعادة الفحوص الـ18 الأساسية
    echo
    echo "═══ إعادة الفحوص الـ18 بعد الـsoak ═══"
    run_core_18
}

case "$MODE" in
    default)        run_core_18 ;;
    sql)            run_core_18; run_sql_extra ;;
    db-subsystem)   run_db_subsystem ;;
    after-soak)     run_after_soak ;;
esac

echo
echo "════════════════════════════════════════════════════════════════════"
if [[ "$FAILS" -eq 0 ]]; then
    echo " ✅ النتيجة: كل الفحوص خضراء (SKIPPED=${SKIPS}) — $(TS)"
else
    echo " ❌ النتيجة: ${FAILS} فحص/فحوص حمراء (SKIPPED=${SKIPS}) — $(TS)"
    echo "    سجّل كل بند أحمر في docs/incidents/fleet-issues.md (لا إصلاح فوري)"
fi
echo "════════════════════════════════════════════════════════════════════"
exit "$FAILS"
