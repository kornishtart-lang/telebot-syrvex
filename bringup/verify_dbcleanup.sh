#!/usr/bin/env bash
# bringup/verify_dbcleanup.sh — Phase 13 legacy-DB-cleanup evidence collector.
#
# Collects the PROMPT_PHASE_13 Step 13.1 / 13.3 evidence on the PRODUCTION host
# (/opt/bot) against the telegram_shop_* containers. Never prints a secret
# (POSTGRES_* values are read from .env by NAME and used, never echoed; there
# are no token/key values in any output of this script).
#
# Modes:
#   --inventory     Step 13.1 pre-drop inventory: legacy row counts, indexes,
#                   ENUM types + the CORRECTED money guards (the contract's
#                   verbatim lowercase guard ERRORS on the native ENUMs —
#                   finding DEV-13-A; the collector runs the corrected queries
#                   and also demonstrates the verbatim one's error honestly).
#                   Exit code: number of failed checks (guard > 0 = FAIL).
#   --verify-gone   Step 13.3 post-drop probes: pg_tables → 0 rows,
#                   pg_type → 0 rows, live tables = 14.
#   --live-counts   row counts of the 14 live tables (before/after comparison
#                   evidence — the drop must not change a single one).
#   --health        the contract's bot-health commands, verbatim:
#                   logs error|traceback → 0 + docker inspect health → healthy.
#   --all           inventory + verify-gone + live-counts + health.
#
# Exit code: number of failed checks (0 = all green).
set -uo pipefail

cd "$(dirname "$0")/.."
TS() { date -u '+%Y-%m-%d %H:%M:%S UTC'; }
FAILS=0
ok()   { printf '✅ %s\n' "$*"; }
bad()  { printf '❌ %s\n' "$*"; FAILS=$((FAILS+1)); }
info() { printf '   %s\n' "$*"; }

BOT_C="telegram_shop_bot"
DB_C="telegram_shop_db2"

need_docker() {
  if ! command -v docker >/dev/null 2>&1; then
    echo "❌ docker is not available — run this collector on the production host (/opt/bot)."
    exit 1
  fi
}

# .env value by NAME (never echoed for anything secret-looking).
env_get() {
  sed -n "s/^${1}=//p" .env 2>/dev/null | head -1 | tr -d '"' | tr -d "'"
}

pgu="$(env_get POSTGRES_USER)"; pgu="${pgu:-postgres}"
pdb="$(env_get POSTGRES_DB)";   pdb="${pdb:-telegram_shop}"
PSQL=(docker exec "$DB_C" psql -U "$pgu" -d "$pdb" -tAc)

q() { "${PSQL[@]}" "$1"; }

# ── Step 13.1 pre-drop inventory ────────────────────────────────────────────
run_inventory() {
  echo "── Step 13.1 pre-drop inventory · $(TS) · DB: ${pdb} ──"
  echo "— legacy row counts:"
  q "SELECT 'sms_orders', count(*) FROM sms_orders
      UNION ALL SELECT 'proxy_orders', count(*) FROM proxy_orders;" \
    || bad "cannot count legacy tables (already dropped?)"
  echo "— legacy indexes:"
  q "SELECT indexname FROM pg_indexes WHERE tablename IN ('sms_orders','proxy_orders') ORDER BY 1;" \
    || true
  echo "— ENUM types:"
  q "SELECT typname FROM pg_type WHERE typname IN ('smsorderstatus','proxyorderstatus');" \
    || true

  echo "— money guard (contract-verbatim, for the record):"
  verbatim=$(q "SELECT count(*) FROM sms_orders WHERE status NOT IN ('completed','refunded','cancelled');" 2>&1) \
    || true
  case "$verbatim" in
    ERROR:*|*"invalid input value"*)
      info "verbatim guard errors on the native ENUM (expected — DEV-13-A): $(echo "$verbatim" | head -1)" ;;
    *) info "verbatim guard returned: ${verbatim}" ;;
  esac

  echo "— money guard (CORRECTED — these are the gate):"
  sms=$(q "SELECT count(*) FROM sms_orders WHERE status NOT IN ('COMPLETED','REFUNDED','CANCELLED');")
  px=$(q "SELECT count(*) FROM proxy_orders WHERE status NOT IN ('CANCELED','EXPIRED') AND is_refunded = FALSE;")
  pxs=$(q "SELECT count(*) FROM proxy_orders WHERE status NOT IN ('CANCELED','EXPIRED','ACTIVE') AND is_refunded = FALSE;")
  [[ "$sms" == "0" ]] && ok "sms_orders unresolved → 0" \
                       || bad "sms_orders unresolved → ${sms} — DROP FORBIDDEN (reconcile/refund, then re-run)"
  [[ "$px" == "0" ]]  && ok "proxy_orders unresolved (delivered-lifecycle mapping) → 0" \
                       || bad "proxy_orders unresolved → ${px} — DROP FORBIDDEN (reconcile/refund, then re-run)"
  [[ "$pxs" == "0" ]] && ok "proxy_orders unresolved (strict variant, ACTIVE counts too) → 0" \
                       || bad "strict guard → ${pxs} (decide explicitly whether ACTIVE rows are resolved; document in BLOCKER_REPORT.md)"
  info "status distribution (transparency):"
  q "SELECT 'sms', status::text, count(*) FROM sms_orders GROUP BY status
      UNION ALL SELECT 'proxy', status::text, count(*) FROM proxy_orders GROUP BY status ORDER BY 1,3 DESC;" || true
}

# ── Step 13.3 post-drop probes ──────────────────────────────────────────────
run_verify_gone() {
  echo "── Step 13.3 post-drop probes · $(TS) ──"
  # fail-closed gate: if the DB container/psql is unreachable, NOTHING is green
  if ! q "SELECT 1;" >/dev/null 2>&1; then
    bad "cannot query the DB container '${DB_C}' (is it Up?) — probes NOT run"
    return
  fi
  t=$(q "SELECT tablename FROM pg_tables WHERE tablename IN ('sms_orders','proxy_orders');" | grep -c . || true)
  [[ "$t" == "0" ]] && ok "pg_tables legacy query → 0 rows" \
                     || bad "pg_tables legacy query → ${t} rows (still present!)"
  y=$(q "SELECT typname FROM pg_type WHERE typname IN ('smsorderstatus','proxyorderstatus');" | grep -c . || true)
  [[ "$y" == "0" ]] && ok "pg_type legacy ENUM query → 0 rows" \
                     || bad "pg_type legacy ENUM query → ${y} rows (still present!)"
  n=$(q "SELECT count(*) FROM pg_tables WHERE schemaname='public';")
  [[ "$n" == "14" ]] && ok "live tables → 14 (the v2.1 set)" \
                      || bad "live tables → ${n} (expected 14)"
}

# ── live-table row counts (must be identical before/after the drop) ─────────
run_live_counts() {
  echo "── 14 live tables row counts · $(TS) ──"
  for t in users categories products inventory_items orders cart_items coupons \
           financial_logs audit_logs referrals referral_commissions settings \
           pending_deposits payment_methods; do
    printf '   %-22s %s\n' "$t" "$(q "SELECT count(*) FROM $t;")"
  done
}

# ── bot health (contract verbatim) ──────────────────────────────────────────
run_health() {
  echo "── bot health (contract verbatim) · $(TS) ──"
  # fail-closed: a FAILED docker command must not look like "0 errors found"
  logs_out=$(docker logs "$BOT_C" --since 5m 2>&1); logs_rc=$?
  if [[ $logs_rc -ne 0 ]]; then
    bad "docker logs failed (rc=${logs_rc}) — is the bot container running?"
  else
    err_count=$(grep -icE "error|traceback" <<<"$logs_out" || true)
    if [[ "$err_count" == "0" ]]; then
      ok "docker logs --since 5m error|traceback → 0"
    else
      bad "logs error|traceback → ${err_count} — TRIAGE:"
      grep -iE "error|traceback" <<<"$logs_out" | head -5 | sed 's/^/     /'
    fi
  fi
  health_state=$(docker inspect --format '{{.State.Health.Status}}' "$BOT_C" 2>/dev/null) || health_state="INSPECT_FAIL"
  [[ "$health_state" == "healthy" ]] && ok "${BOT_C} health → healthy" \
                                    || bad "${BOT_C} health → '${health_state}' (expected healthy)"
}

# ── dispatch ────────────────────────────────────────────────────────────────
MODE="${1:---inventory}"; shift || true
need_docker
case "$MODE" in
  --inventory)    run_inventory ;;
  --verify-gone)  run_verify_gone ;;
  --live-counts)  run_live_counts ;;
  --health)       run_health ;;
  --all)
    run_inventory
    echo ""
    run_verify_gone
    echo ""
    run_live_counts
    echo ""
    run_health
    ;;
  -h|--help|*)
    sed -n '2,26p' "$0" | sed 's/^# \{0,1\}//' ;;
esac
exit "$FAILS"
