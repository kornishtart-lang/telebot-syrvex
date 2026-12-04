#!/usr/bin/env bash
# bringup/verify_cutover.sh — Phase 12 production-cutover evidence collector.
#
# Collects the PROMPT_PHASE_12 Step 12.2/12.3 evidence WITHOUT ever printing a
# secret value (HEALTH_API_KEY / BOT_TOKEN / POSTGRES_PASSWORD are read inside
# the container or never echoed).
#
# Runs on the PRODUCTION host (/opt/bot) against the telegram_shop_* containers
# (base compose file only — unlike verify_soak.sh there is no test-bot overlay
# here; the isolation finding DEV-10.8-B does not apply because this IS prod).
#
# Modes:
#   --status              all prod containers Up + bot health state
#   --health              /health probe (container-internal — port 8080 is NOT
#                         published to the host, plan fact F-8) → expect 200
#   --metrics             /metrics gate (VULN-6.13): without X-Health-API-Key →
#                         expect 401/403; with the key (read INSIDE the
#                         container, never printed) → expect 200.
#                         503 = HEALTH_API_KEY unset in production (fail-closed,
#                         monitoring/health.py) → check fails with hint DEV-12-C.
#   --logs-scan [SINCE]   error/traceback scan (default --since 5m, contract
#                         verbatim) → expect count 0; saves the full scan to
#                         bringup/cutover_errs_<ts>.log for triage.
#   --iter                ONE full Step-12.2 verification iteration (the 5
#                         checks) with PASS/FAIL labels; appends a summary line
#                         to bringup/cutover_verify.log. Use standalone for the
#                         +30 min single check.
#   --loop                the Step-12.2 verification loop: --iter every 60 s ×
#                         15 (i.e. 15 minutes), every iteration recorded.
#   --smoke-sql TG_ID     Step-12.2 smoke evidence SQL for the micro-purchase
#                         user: the orders row(s), the financial_logs debit
#                         entry, wallet balance — schema-verified column names
#                         (database/models.py + database/constants.py).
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
VERIFY_LOG="bringup/cutover_verify.log"

need_docker() {
  if ! command -v docker >/dev/null 2>&1; then
    echo "❌ docker is not available — run this collector on the production host (/opt/bot)."
    exit 1
  fi
}

usage() { sed -n '2,32p' "$0" | sed 's/^# \{0,1\}//'; exit 0; }

# .env value by NAME (value never printed for anything secret-looking).
env_get() {
  local name="$1"
  sed -n "s/^${name}=//p" .env 2>/dev/null | head -1 | tr -d '"' | tr -d "'"
}

# ── /health (PUBLIC liveness — Docker HEALTHCHECK uses the same URL) ────────
probe_health() {
  local code
  code=$(docker exec "$BOT_C" \
    python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=5).status)" 2>/dev/null) || code="EXEC_FAIL"
  [[ "$code" == "200" ]] && ok "/health → 200" || bad "/health → '${code}' (expected 200)"
}

# ── /metrics (VULN-6.13 gate) ───────────────────────────────────────────────
probe_metrics() {
  local nokey withkey
  nokey=$(docker exec "$BOT_C" \
    python -c "import urllib.request, urllib.error;
try:
    print(urllib.request.urlopen('http://127.0.0.1:8080/metrics',timeout=5).status)
except urllib.error.HTTPError as e:
    print(e.code)" 2>/dev/null) || nokey="EXEC_FAIL"
  case "$nokey" in
    401|403) ok "/metrics without X-Health-API-Key → ${nokey} (VULN-6.13 gate holds)" ;;
    503)     bad "/metrics → 503: HEALTH_API_KEY is NOT set in production (fail-closed) — set it in .env and restart (DEV-12-C)" ;;
    *)       bad "/metrics without key → '${nokey}' (expected 401/403)" ;;
  esac
  # With-key leg: the key is read from the CONTAINER's own environment by the
  # probe itself — it never appears in this script's arguments, output, or the
  # host process list (docker exec -e would leak it via ps).
  withkey=$(docker exec "$BOT_C" \
    python -c "import os, urllib.request, urllib.error;
try:
    key = os.environ['HEALTH_API_KEY']
except KeyError:
    print('KEY_UNSET'); raise SystemExit
req = urllib.request.Request('http://127.0.0.1:8080/metrics',
                             headers={'X-Health-API-Key': key})
try:
    print(urllib.request.urlopen(req, timeout=5).status)
except urllib.error.HTTPError as e:
    print(e.code)" 2>/dev/null) || withkey="EXEC_FAIL"
  [[ "$withkey" == "200" ]] && ok "/metrics with X-Health-API-Key → 200" \
                              || bad "/metrics with key → '${withkey}' (expected 200; KEY_UNSET → DEV-12-C)"
}

# ── one full Step-12.2 iteration ────────────────────────────────────────────
run_iter() {
  local n="$1" total_up err_count health_state
  echo "── iteration ${n} · $(TS) ───────────────────────────────────"
  # 1. all containers Up
  total_up=$(docker ps --format '{{.Names}}: {{.Status}}' | tee /tmp/cutover_ps_$$.txt | wc -l)
  local stopped
  stopped=$(docker ps -a --filter "name=telegram_shop" --format '{{.Names}} {{.Status}}' | grep -cv "Up" || true)
  if [[ "$stopped" -eq 0 && "$total_up" -ge 5 ]]; then
    ok "docker ps: ${total_up} containers, all Up (none stopped)"
  else
    bad "docker ps: ${total_up} Up, ${stopped} telegram_shop_* NOT Up:"
    docker ps -a --filter "name=telegram_shop" --format '   {{.Names}}: {{.Status}}'
  fi
  # 2. container health (Dockerfile HEALTHCHECK — valid because the image defines it)
  health_state=$(docker inspect --format '{{.State.Health.Status}}' "$BOT_C" 2>/dev/null) || health_state="INSPECT_FAIL"
  [[ "$health_state" == "healthy" ]] && ok "${BOT_C} health → healthy" \
                                        || bad "${BOT_C} health → '${health_state}' (expected healthy)"
  # 3. /health 200
  probe_health
  # 4. /metrics gate
  if [[ -z "$(docker exec "$BOT_C" printenv HEALTH_API_KEY 2>/dev/null)" ]]; then
    bad "HEALTH_API_KEY not set in the bot container (DEV-12-C) — /metrics legs skipped"
  else
    probe_metrics
  fi
  # 5. clean logs (contract verbatim: grep -icE "error|traceback" → 0)
  err_count=$(docker logs "$BOT_C" --since 5m 2>&1 | grep -icE "error|traceback" || true)
  if [[ "$err_count" -eq 0 ]]; then
    ok "logs --since 5m error|traceback count → 0"
  else
    bad "logs error|traceback count → ${err_count} (first hits below — TRIAGE NOW)"
    docker logs "$BOT_C" --since 5m 2>&1 | grep -iE "error|traceback" | head -5 | sed 's/^/     /'
  fi
  rm -f /tmp/cutover_ps_$$.txt
  echo "   [$(TS)] iteration ${n}: FAILS=${FAILS}" >> "$VERIFY_LOG"
}

# ── smoke SQL (schema-verified: users.balance, orders.status, financial_logs) ─
run_smoke_sql() {
  local tg="$1" pgu pdb
  pgu="$(env_get POSTGRES_USER)"; pgu="${pgu:-postgres}"
  pdb="$(env_get POSTGRES_DB)";   pdb="${pdb:-telegram_shop}"
  echo "── smoke evidence for telegram_id=${tg} (DB: ${pdb}) ──"
  docker exec "$DB_C" psql -U "$pgu" -d "$pdb" -P pager=off <<SQL
-- (a) the orders row(s) for the micro-purchase round-trip:
SELECT id, user_id, product_id, price_usd, discount_amount, coupon_code, status,
       operator_id, created_at, updated_at
FROM orders WHERE user_id = ${tg} ORDER BY id DESC LIMIT 5;
-- (b) the financial_logs debit entry (amount NEGATIVE = debit, cents):
SELECT id, user_id, amount, balance_before, balance_after, type, reason, admin_id, created_at
FROM financial_logs WHERE user_id = ${tg} ORDER BY id DESC LIMIT 5;
-- (c) wallet balance (users.balance — the v2.1 wallet; cents):
SELECT telegram_id, balance FROM users WHERE telegram_id = ${tg};
-- (d) arithmetic invariant: balance_after = balance_before + amount on the debit row
SELECT id, amount, balance_before, balance_after,
       (balance_before + amount = balance_after) AS arithmetic_ok
FROM financial_logs WHERE user_id = ${tg} ORDER BY id DESC LIMIT 1;
SQL
  info "Expected: order status COMPLETED (post admin-approve) · financial_logs amount = −price_usd"
  info "           · type PURCHASE (or CART_PURCHASE) · arithmetic_ok = t"
}

# ── dispatch ────────────────────────────────────────────────────────────────
MODE="${1:---status}"; shift || true
need_docker
mkdir -p bringup
case "$MODE" in
  --status)
    docker ps --format "{{.Names}}: {{.Status}}"
    echo ""
    docker inspect --format '{{.State.Health.Status}}' "$BOT_C" 2>/dev/null \
      && info "(bot health state above — expect healthy)" \
      || bad "cannot inspect ${BOT_C} health"
    ;;
  --health)   probe_health ;;
  --metrics)  probe_metrics ;;
  --logs-scan)
    since="${1:-5m}"
    scan_file="bringup/cutover_errs_$(date -u '+%Y%m%d_%H%M%S').log"
    docker logs "$BOT_C" --since "$since" > "$scan_file" 2>&1
    err_count=$(grep -icE "error|traceback" "$scan_file" || true)
    echo "scan saved: ${scan_file} ($(wc -l < "$scan_file") lines, --since ${since})"
    if [[ "$err_count" -eq 0 ]]; then
      ok "error|traceback count → 0"
    else
      bad "error|traceback count → ${err_count} — first hits:"
      grep -inE "error|traceback" "$scan_file" | head -10 | sed 's/^/     /'
      info "FINANCIAL-PATH RULE: any ERROR touching orders/financial_logs/wallet/referral → Step 12.4 rollback IMMEDIATELY."
    fi
    ;;
  --iter)  run_iter "manual" ;;
  --loop)
    echo "Step 12.2 verification loop: every 60 s × 15 (then ONE more at +30 min via --iter)."
    for i in $(seq 1 15); do
      FAILS=0
      run_iter "$i"
      [[ $i -lt 15 ]] && sleep 60
    done
    info "Loop complete. Run exactly ONE more --iter at +30 min from cutover and paste both logs."
    ;;
  --smoke-sql)
    [[ -n "${1:-}" ]] || { echo "usage: verify_cutover.sh --smoke-sql <telegram_id>"; exit 1; }
    run_smoke_sql "$1" ;;
  -h|--help|*) usage ;;
esac
exit "$FAILS"
