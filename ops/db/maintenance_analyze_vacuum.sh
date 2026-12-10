#!/usr/bin/env bash
# =====================================================================
# [TASK-4.15 + TASK-4.18 / DOC 04 / P2-39 + P2-42] maintenance_analyze_vacuum.sh
# [V4 Phase B] relocated scripts/maintenance_analyze_vacuum.sh → ops/db/
# maintenance_analyze_vacuum.sh (git mv). Sanctioned edits ONLY: the OPS_ENV
# seam + comment paths.
# cron يومي لـ ANALYZE + VACUUM (PostgreSQL) على الجداول الحية عالية التحديث.
#
# [TASK-4.15 / P2-39] ANALYZE يُحدِّث إحصائيات الـ planner فيختار الـ indexes
# الصحيحة. بدون ANALYZE، PostgreSQL قد يستخدم Seq Scan بدل Index Scan بعد
# إضافة indexes جديدة.
#
# [TASK-4.18 / P2-42] VACUUM يُعيد تدوير الـ dead tuples من UPDATEs المتكررة.
# بدون VACUUM المنتظم، الـ table تنتفخ (bloat) ويُبطِّئ كل الاستعلامات.
#
# [phase-0.T0.11] الجداول المحذوفة (proxy_orders, sms_orders) أُزيلت من القائمة
# واستُبدلت بالجداول الحية عالية التحديث: financial_logs + users + orders +
# inventory_items. مع `set -euo pipefail` كان السكربت القديم يتوقف عند أول
# جدول مفقود (proxy_orders) فلا تُصان بقية الجداول — الآن كل جدول يُحمى
# بفحص information_schema.tables قبل أمر SQL: الجدول المفقود يُسجَّل ويُتخطى
# لا يوقف السكربت. هذا يضمن صيانة الجداول الحية حتى لو أُضيف/حُذف جدول
# مستقبلاً دون تحديث هذا السكربت.
#
# الجداول الحرجة (تحديث متكرر):
#   - financial_logs: INSERT متكرر مع كل معاملة مالية.
#   - users: تحديث balance مع كل عملية.
#   - orders: INSERT + UPDATE حالة مع كل طلب.
#   - inventory_items: UPDATE الكميات مع كل بيع/تزويد.
#
# الاستخدام:
#   ضع هذا السكربت في cron يومي (مثلاً 4 صباحاً UTC، بعد process_auto_extend
#   الذي يعمل 3 صباحاً UTC):
#     0 4 * * * cd <repo-root> && /usr/bin/bash ops/db/maintenance_analyze_vacuum.sh >> /var/log/bot_maintenance.log 2>&1
#
# ملاحظات:
#   - VACUUM (بدل VACUUM FULL) لا يحجب الكتابة لكنه لا يُعيد المساحة للـ OS.
#   - VACUUM FULL يحجب لكنه يُعيد المساحة. نُفضِّل VACUUM العادي لتفادي downtime.
#   - VACUUM ANALYZE يجمع两者 (يُحدِّث الإحصائيات أيضاً).
#   - نستخدم psql من الـ container الـ DB عبر DATABASE_URL env var.
# =====================================================================

set -euo pipefail

# [Phase B / PLAN_V4 §Step B.2] OPS_ENV seam: an explicit OPS_ENV wins; the
# default resolves to the repo-root .env — two levels above ops/db/. (Was a
# hardcoded in-image .env path from the retired in-bot-container cron era.)
ENV_FILE="${OPS_ENV:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/.env}"

# تحميل DATABASE_URL من ملف البيئة لو موجود.
if [ -f "$ENV_FILE" ]; then
    set -a
    # shellcheck disable=SC1090
    source "$ENV_FILE"
    set +a
fi

DATABASE_URL="${DATABASE_URL:?DATABASE_URL not set}"

# استخراج host/port/dbname من DATABASE_URL.
# نُفضِّل psql عبر docker exec لتفادي exposing PostgreSQL.
PSQL_CMD="${PSQL_CMD:-psql}"

# [phase-0.T0.11] الجداول الحية عالية التحديث (تم التحقق من وجودها في
# database/models.py: financial_logs, users, orders, inventory_items).
# proxy_orders و sms_orders محذوفان (الوحدات التي كانت تخدمهما أُزيلت في v2.0).
MAINTENANCE_TABLES=(
    "financial_logs"
    "users"
    "orders"
    "inventory_items"
)

# [phase-0.T0.11] فحص وجود الجدول قبل تنفيذ أمر SQL عليه.
# يُرجع 0 (موجود) أو 1 (مفقود). الجدول المفقود يُسجَّل ولا يُوقف السكربت.
table_exists() {
    local table="$1"
    local count
    count=$(${PSQL_CMD} "${DATABASE_URL}" -tAX -c "
        SELECT COUNT(*) FROM information_schema.tables
        WHERE table_schema = 'public' AND table_name = '${table}';
    " 2>/dev/null || echo "0")
    [[ "$count" == "1" ]]
}

# [phase-0.T0.11] تشغيل ANALYZE أو VACUUM على جدول واحد مع حماية الفحص.
# الاستخدام: run_maintenance <ANALYZE|VACUUM> <table_name>
run_maintenance() {
    local op="$1"
    local table="$2"
    if ! table_exists "$table"; then
        echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] ⚠️  SKIP ${op} ${table}: table not found in information_schema (logged + skipped, not fatal — phase-0.T0.11 guard)."
        return 0
    fi
    echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] ${op} ${table}..."
    ${PSQL_CMD} "${DATABASE_URL}" -c "${op} ${table};"
}

echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] [TASK-4.15+4.18] Starting ANALYZE + VACUUM maintenance..."

# [TASK-4.15] ANALYZE الجداول الحرجة (تحديث إحصائيات الـ planner).
# سريع (ثوانٍ) ويُحسِّن اختيار الـ indexes.
for table in "${MAINTENANCE_TABLES[@]}"; do
    run_maintenance "ANALYZE" "$table"
done

# [TASK-4.18] VACUUM الجداول الحرجة (إعادة تدوير dead tuples).
# VACUUM العادي لا يحجب الكتابة.
for table in "${MAINTENANCE_TABLES[@]}"; do
    run_maintenance "VACUUM" "$table"
done

# [TASK-4.16 / DOC 04 / P2-40] اعرض إحصائيات الـ connection pool + bloat.
echo ""
echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Connection pool stats:"
${PSQL_CMD} "${DATABASE_URL}" -c "
SELECT state, COUNT(*) AS count
FROM pg_stat_activity
WHERE datname = current_database()
GROUP BY state
ORDER BY count DESC;
"

# [phase-0.T0.11] قائمة relname محدّثة بالجداول الحية فقط (لا proxy_orders/sms_orders).
echo ""
echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Table bloat (n_dead_tup / n_live_tup):"
${PSQL_CMD} "${DATABASE_URL}" -c "
SELECT relname, n_live_tup, n_dead_tup,
       ROUND(n_dead_tup::numeric / NULLIF(n_live_tup, 0) * 100, 2) AS dead_pct,
       last_autovacuum, last_autoanalyze
FROM pg_stat_user_tables
WHERE relname IN ('financial_logs', 'users', 'orders', 'inventory_items')
ORDER BY dead_pct DESC NULLS LAST;
"

echo ""
echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] [TASK-4.15+4.18] Maintenance completed."
