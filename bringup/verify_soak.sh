#!/usr/bin/env bash
# bringup/verify_soak.sh — Phase 10.8 soak evidence collector.
#
# Collects the PROMPT_PHASE_10.8 evidence WITHOUT ever printing a secret
# value (tokens/keys are read inside the container or never echoed).
#
# Modes:
#   --status                 stack status + uptime + 24h-clock state
#                            (reads bringup/soak_state.txt written by --restart-check)
#   --logs-scan [SINCE]      §10.8.2 error/warning scan (default --since 1h):
#                            saves bringup/errs_<HH>.log, prints counts + first
#                            hits for triage + the scheduler/job grep (tail -50)
#                            + the [Phase F] [WATCHDOG] line counter (gate F-3:
#                            expected 0 while the backup subsystem is healthy)
#   --db-health              [Phase F] backup/drill state ages from the sidecar
#                            (🟠 > 25 h backup / 🟡 > 192 h drill thresholds —
#                            parity with scheduler/watchdog_jobs.py) + check-14
#                            scheduled-backup attribution + [WATCHDOG] counter
#   --mem-sample             one `docker stats --no-stream` sample (contract
#                            verbatim), stamped UTC, appended to
#                            bringup/soak_mem_samples.log; prints the drift
#                            table (gate G-Q: ≤10% vs sample 2, post-warm-up)
#   --perf                   §10.8.3: log volume (bytes/MB), boot-to-ready
#                            (StartedAt → last "[LOCK] Acquired" line), the
#                            contract's 4-table row-count SQL, /ready probe
#                            (key read INSIDE the container, never printed)
#   --restart-check          check 12: `restart` (BOTH compose files — see
#                            DEV-10.8-B note below), wait for healthy, verify
#                            the lock is RE-acquired + /health 200, stamp T0
#                            (the 24h clock STARTS here; a later restart resets)
#
# DEV-10.8-B: the contract's literal `docker compose --project-name test_bot
# restart` loads only the base compose file, whose hardcoded
# `container_name: telegram_shop_*` values address PRODUCTION containers —
# the Phase-10.7 isolation finding applies to `restart` too. This collector
# always passes BOTH files, so only `test_bot-*` is ever touched.
#
# Exit code: number of failed checks (0 = all green).
set -uo pipefail

cd "$(dirname "$0")/.."
TS() { date -u '+%Y-%m-%d %H:%M:%S UTC'; }
FAILS=0
ok()   { printf '✅ %s\n' "$*"; }
bad()  { printf '❌ %s\n' "$*"; FAILS=$((FAILS+1)); }
info() { printf '   %s\n' "$*"; }

COMPOSE_CMD=(docker compose -f docker-compose.yml -f docker-compose.test-bot.yml --project-name test_bot)
BOT_C="test_bot-bot"
DB_C="test_bot-db2"
BK_C="test_bot-backup"
STATE_FILE="bringup/soak_state.txt"
MEM_LOG="bringup/soak_mem_samples.log"

# [Phase F] watchdog_counter — gate F-3 half of check 18: [WATCHDOG] lines in
# the bot logs must total 0 while the backup subsystem is healthy (the
# negative-test alert lines appear ONLY during check 18's staged manipulation
# — they are grep-able evidence then, a gate failure during the soak).
watchdog_counter() {
  echo "── [WATCHDOG] line counter (Phase F gate F-3 / check 18 healthy half) ──"
  echo "\$ docker logs $BOT_C 2>&1 | grep -c '\[WATCHDOG\]'"
  local w=0
  w="$(docker logs "$BOT_C" 2>&1 | grep -c '\[WATCHDOG\]' || true)"
  echo "   count = $w"
  if [[ "$w" -eq 0 ]]; then
    ok "0 [WATCHDOG] lines — backup/drill state healthy (or watchdog never ran)"
  else
    bad "$w [WATCHDOG] line(s) — first 5 for triage (expected 0 while healthy; non-zero during check 18's staged negative test only):"
    docker logs "$BOT_C" 2>&1 | grep '\[WATCHDOG\]' | head -5 | sed 's/^/     /'
  fi
}

need_docker() {
  if ! command -v docker >/dev/null 2>&1; then
    echo "❌ docker is not available in this environment — run this collector on the staging host (/opt/test_bot)."
    exit 1
  fi
}

usage() {
  sed -n '2,30p' "$0" | sed 's/^# \{0,1\}//'
  exit 0
}

env_get() { # from .env, values never printed for secrets
  [[ -f .env ]] && sed -n "s/^${1}=//p" .env | head -1 | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//"
}

echo "════════════════════════════════════════════════════════════════════"
echo " Phase 10.8 verify_soak — mode: ${1:---status} — $(TS)"
echo "════════════════════════════════════════════════════════════════════"

case "${1:-}" in
  --help|-h) usage ;;
esac

# ─────────────────────────────────────────────────────────────────────────────
# MODE: --status
# ─────────────────────────────────────────────────────────────────────────────
if [[ "${1:-}" == "--status" || -z "${1:-}" ]]; then
  need_docker
  echo "── Stack status (project test_bot) ──"
  docker ps --filter 'name=test_bot' --format '{{.Names}}: {{.Status}}' | sed 's/^/   /'
  if [[ -n "$(docker ps -q --filter "name=${BOT_C}")" ]]; then
    started="$(docker inspect --format '{{.State.StartedAt}}' "$BOT_C")"
    upsecs=$(( $(date -u +%s) - $(date -u -d "$started" +%s) ))
    ok "bot Up since $started (${upsecs}s = $((upsecs/3600))h$(( (upsecs%3600)/60 ))m)"
  else
    bad "test_bot-bot is not running"
  fi
  echo
  echo "── 24h clock state (from $STATE_FILE) ──"
  if [[ -f "$STATE_FILE" ]]; then
    cat "$STATE_FILE" | sed 's/^/   /'
    t0="$(sed -n 's/^T0=//p' "$STATE_FILE" | tail -1)"
    if [[ -n "$t0" ]]; then
      elapsed=$(( $(date -u +%s) - $(date -u -d "$t0" +%s) ))
      info "elapsed since last T0: ${elapsed}s = $((elapsed/3600))h$(( (elapsed%3600)/60 ))m of the 24h window"
      if   (( elapsed >= 86400 )); then ok "24h window COMPLETE — run the +24h scans (--logs-scan 24h, --mem-sample, --perf) and fill the QA docs"
      elif (( elapsed >=    0 )); then info "window in progress — next stops: +1h/+6h/+12h/+24h scans; memory sample every 4h"
      fi
    else
      info "no T0 recorded yet — run --restart-check (check 12) to stamp T0"
    fi
  else
    info "no state file yet — run --restart-check (check 12) to stamp T0"
  fi
  exit "$FAILS"
fi

# ─────────────────────────────────────────────────────────────────────────────
# MODE: --logs-scan [SINCE]
# ─────────────────────────────────────────────────────────────────────────────
if [[ "${1:-}" == "--logs-scan" ]]; then
  need_docker
  SINCE="${2:-1h}"
  OUT="bringup/errs_$(date -u +%H).log"
  echo "── §10.8.2 scan: docker logs test_bot-bot --since $SINCE | grep -iE 'error|exception|traceback|critical' ──"
  docker logs "$BOT_C" --since "$SINCE" 2>&1 | grep -iE "error|exception|traceback|critical" > "$OUT" || true
  n="$(wc -l < "$OUT")"
  echo "   hits = $n (saved to $OUT — attach/paste as the scan evidence)"
  if [[ "$n" -eq 0 ]]; then
    ok "0 ERROR/exception/traceback/critical lines in the last $SINCE"
  else
    bad "$n hit(s) — first 10 for triage (every line needs a LOGS_REVIEW §4 row):"
    head -10 "$OUT" | sed 's/^/     /'
  fi
  echo
  echo "── WARN count (same window) ──"
  w="$(docker logs "$BOT_C" --since "$SINCE" 2>&1 | grep -icE "warn" || true)"
  echo "   warn hits = $w"
  echo
  echo "── Scheduler behavior: docker logs test_bot-bot | grep -iE 'scheduler|job' | tail -50 ──"
  docker logs "$BOT_C" 2>&1 | grep -iE "scheduler|job" | tail -50 | sed 's/^/   /'
  echo "   (confirm each registered job fired at its cadence — LOGS_REVIEW §2 table)"
  echo
  watchdog_counter
  exit "$FAILS"
fi

# ─────────────────────────────────────────────────────────────────────────────
# MODE: --db-health (Phase F — backup/drill state ages + scheduled attribution)
# ─────────────────────────────────────────────────────────────────────────────
if [[ "${1:-}" == "--db-health" ]]; then
  need_docker
  echo "── [Phase F] DB-subsystem soak health: backup/drill state ages ──"
  echo "   (thresholds parity-tested with scheduler/watchdog_jobs.py: backup 🟠 > 25 h, drill 🟡 > 192 h)"

  bstate="$(docker exec "$BK_C" cat /backups/backup_state.json 2>/dev/null || true)"
  if [[ -z "$bstate" ]]; then
    bad "backup_state.json missing — no backup on record (watchdog MISSING/never-succeeded case)"
  else
    printf '   backup state: %s\n' "$bstate"
    # multi-line-safe: the JSON travels via a TEMP FILE (a pipe AND a heredoc
    # cannot share python's stdin).
    bs_tmp="$(mktemp)"
    printf '%s' "$bstate" > "$bs_tmp"
    bsum="$(python3 - "$bs_tmp" <<'PY'
import json, sys, datetime
try:
    with open(sys.argv[1], encoding="utf-8") as fh:
        d = json.loads(fh.read())
except Exception:
    print("PARSE_FAIL")
    raise SystemExit(0)
now = datetime.datetime.now(datetime.timezone.utc)
ls = d.get("last_success") or ""
age = ""
if ls:
    try:
        age = f"{(now - datetime.datetime.fromisoformat(str(ls).replace('Z','+00:00'))).total_seconds()/3600:.1f}"
    except Exception:
        age = "unparseable"
print(f"last_status={d.get('last_status','')}")
print(f"triggered_by={d.get('triggered_by','')}")
print(f"last_success={ls} age_hours={age}")
PY
)"
    rm -f "$bs_tmp"
    if printf '%s' "$bsum" | grep -q PARSE_FAIL; then
      bad "backup_state.json is not valid JSON"
    else
      bage="$(printf '%s' "$bsum" | sed -n 's/.*age_hours=//p')"
      echo "   last_success age = ${bage} h"
      if [[ "$bage" =~ ^[0-9]+\.?[0-9]*$ ]]; then
        awk -v a="$bage" 'BEGIN{exit !(a > 32)}' && bad "backup age ${bage} h — past the 🔴 32 h CRITICAL threshold" \
          || { awk -v a="$bage" 'BEGIN{exit !(a > 25)}' && bad "backup age ${bage} h — past the 🟠 25 h alert threshold (watchdog must have alerted)" \
                                          || ok "backup age ${bage} h ≤ 25 h (🟢)"; }
      fi
      tby="$(printf '%s' "$bsum" | sed -n 's/^triggered_by=//p')"
      if [[ "$tby" == "schedule" ]]; then
        ok "check 14 attribution: last run triggered_by=schedule (the 02:00 UTC cron fired on its own)"
      else
        info "last run triggered_by='$tby' (check 14 needs a schedule-attributed run after the next 02:00 UTC window)"
      fi
    fi
  fi

  echo
  dstate="$(docker exec "$BK_C" cat /backups/drill_state.json 2>/dev/null || true)"
  if [[ -z "$dstate" ]]; then
    info "drill_state.json not present yet (first drill pending — check 15 / Sunday 05:30 UTC)"
  else
    printf '   drill state: %s\n' "$dstate"
    dage="$(printf '%s' "$dstate" | python3 -c '
import json, sys, datetime
try:
    d = json.loads(sys.stdin.read())
except Exception:
    print(""); raise SystemExit(0)
now = datetime.datetime.now(datetime.timezone.utc)
lr = d.get("last_run") or ""
try:
    print(f"{(now - datetime.datetime.fromisoformat(lr.replace("Z","+00:00"))).total_seconds()/3600:.1f}")
except Exception:
    print("")
' 2>/dev/null || true)"
    if [[ "$dage" =~ ^[0-9]+\.?[0-9]*$ ]]; then
      echo "   drill last_run age = ${dage} h"
      awk -v a="$dage" 'BEGIN{exit !(a > 192)}' && bad "drill age ${dage} h — past the 🟡 192 h (8 d) threshold" \
                                                  || ok "drill age ${dage} h ≤ 192 h (🟢)"
    fi
  fi

  echo
  plain="$(docker exec "$BK_C" sh -c "ls -1 /backups 2>/dev/null | grep -vE '\\.gpg$|\\.sig$|^backup_state\\.json$|^drill_state\\.json$|^redis$'" || true)"
  [[ -z "$plain" ]] && ok "no plaintext residue in /backups" || bad "plaintext residue: $(printf '%s' "$plain" | tr '\n' ' ')"

  echo
  tgm="$(docker logs "$BK_C" --since 26h 2>&1 | grep -E 'HTTP 200|sendDocument' | tail -3 || true)"
  if [[ -n "$tgm" ]]; then
    printf '%s\n' "$tgm" | sed 's/^/     /' | head -3
    info "Telegram upload evidence within the last 26 h shown above (check 14)"
  else
    info "no Telegram upload lines in the last 26 h — check after the next 02:00 UTC window"
  fi

  echo
  watchdog_counter
  echo
  echo "── db-health result: $FAILS failed check(s) — record with each soak scan (+1h/+6h/+12h/+24h) ──"
  exit "$FAILS"
fi

# ─────────────────────────────────────────────────────────────────────────────
# MODE: --mem-sample
# ─────────────────────────────────────────────────────────────────────────────
if [[ "${1:-}" == "--mem-sample" ]]; then
  need_docker
  echo "── §10.8.2 memory sample: docker stats --no-stream --format '{{.Name}}: {{.MemUsage}}' | grep test_bot ──"
  sample="$(docker stats --no-stream --format "{{.Name}}: {{.MemUsage}}" | grep test_bot || true)"
  if [[ -z "$sample" ]]; then
    bad "no test_bot containers found in docker stats"
    exit 1
  fi
  echo "$sample" | sed 's/^/   /'
  stamp="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
  bot_line="$(printf '%s\n' "$sample" | grep -E "^${BOT_C}: " | head -1)"
  printf '%s|%s\n' "$stamp" "$bot_line" >> "$MEM_LOG"
  ok "sample #$(wc -l < "$MEM_LOG") appended to $MEM_LOG (stamped $stamp)"
  echo
  echo "── Drift table (gate G-Q: |drift| ≤ 10% for samples 3+ vs sample 2) ──"
  awk -F'|' '
    { m=$2; sub(/^.*: /, "", m); sub(/MiB.*/, "", m); sub(/GiB.*/, "", m);
      if ($2 ~ /GiB/) m=m*1024;
      n++; ts[n]=$1; mem[n]=m+0 }
    END {
      if (n < 1) { print "   (no samples)"; exit }
      printf "   %-3s %-22s %10s %12s\n", "#", "timestamp(UTC)", "MiB", "drift vs #2"
      for (i=1; i<=n; i++) {
        d = (i>=3 && mem[2]>0) ? sprintf("%+.1f%%", (mem[i]-mem[2])/mem[2]*100) : (i==2 ? "(baseline)" : "(warm-up)")
        printf "   %-3d %-22s %10.1f %12s\n", i, ts[i], mem[i], d
      }
      if (n >= 3 && mem[2] > 0) {
        worst = 0
        for (i=3; i<=n; i++) { dd = (mem[i]-mem[2])/mem[2]*100; if (dd < 0) dd = -dd; if (dd > worst) worst = dd }
        printf "   max |drift| samples 3..%d vs #2 = %.1f%% → %s\n", n, worst, (worst <= 10) ? "PASS (≤10%)" : "FAIL (>10% — triage)"
      } else if (n >= 1) {
        print "   (need 3+ samples for the drift gate — samples 1–2 are warm-up)"
      }
    }' "$MEM_LOG"
  exit 0
fi

# ─────────────────────────────────────────────────────────────────────────────
# MODE: --perf
# ─────────────────────────────────────────────────────────────────────────────
if [[ "${1:-}" == "--perf" ]]; then
  need_docker
  PGU="$(env_get POSTGRES_USER)"; PGD="$(env_get POSTGRES_DB)"
  [[ -z "$PGD" ]] && PGD="telegram_shop_staging"

  echo "── §10.8.3 (1) log volume: docker logs test_bot-bot 2>&1 | wc -c ──"
  bytes="$(docker logs "$BOT_C" 2>&1 | wc -c)"
  mb="$(awk -v b="$bytes" 'BEGIN{printf "%.2f", b/1048576}')"
  echo "   bytes = $bytes  →  $mb MB"
  ok "log volume captured (fill PERFORMANCE_REPORT §4)"

  echo
  echo "── §10.8.3 (2) boot-to-ready: StartedAt → last '[LOCK] Acquired' line ──"
  started="$(docker inspect --format '{{.State.StartedAt}}' "$BOT_C" 2>/dev/null || echo '')"
  lock_line="$(docker logs --timestamps "$BOT_C" 2>&1 | grep '\[LOCK\] Acquired' | tail -1 || true)"
  if [[ -n "$started" && -n "$lock_line" ]]; then
    lock_ts="$(printf '%s' "$lock_line" | awk '{print $1}')"
    lock_secs="$(date -u -d "$lock_ts" +%s)"
    start_secs="$(date -u -d "$started" +%s)"
    b2r=$(( lock_secs - start_secs ))
    [[ "$b2r" -lt 0 ]] && b2r=0
    echo "   container start : $started"
    echo "   lock acquired   : $lock_ts"
    ok "boot-to-ready ≈ ${b2r}s (fill PERFORMANCE_REPORT §3; cross-check /ready below)"
  else
    bad "could not compute boot-to-ready (started='$started', lock line found: $([[ -n "$lock_line" ]] && echo yes || echo no))"
  fi

  echo
  echo "── §10.8.3 (3) /ready cross-check (API key read INSIDE the container — never printed) ──"
  ready_out="$(docker exec "$BOT_C" python -c "
import os, urllib.request
req = urllib.request.Request('http://127.0.0.1:8080/ready',
      headers={'X-Health-API-Key': os.environ.get('HEALTH_API_KEY', '')})
r = urllib.request.urlopen(req, timeout=5)
print(r.status, r.read()[:120].decode(errors='replace'))
" 2>&1 || true)"
  printf '   %s\n' "$ready_out"
  [[ "$ready_out" == 200* ]] && ok "/ready returned 200" || bad "/ready probe failed (or endpoint disabled — record the output as-is)"

  echo
  echo "── §10.8.3 (4) DB row counts (contract-verbatim 4-table query) ──"
  echo "\$ docker exec $DB_C psql -U *** -d $PGD -c \"SELECT 'users', count(*) FROM users UNION ALL SELECT 'products', count(*) FROM products UNION ALL SELECT 'orders', count(*) FROM orders UNION ALL SELECT 'cart_items', count(*) FROM cart_items;\""
  docker exec "$DB_C" psql -U "$PGU" -d "$PGD" -c "SELECT 'users', count(*) FROM users UNION ALL SELECT 'products', count(*) FROM products UNION ALL SELECT 'orders', count(*) FROM orders UNION ALL SELECT 'cart_items', count(*) FROM cart_items;" 2>&1 | sed 's/^/   /'
  echo "   (fill PERFORMANCE_REPORT §5; run the 14-table census there too)"
  exit "$FAILS"
fi

# ─────────────────────────────────────────────────────────────────────────────
# MODE: --restart-check  (check 12 — run LAST of the 12; stamps T0)
# ─────────────────────────────────────────────────────────────────────────────
if [[ "${1:-}" == "--restart-check" ]]; then
  need_docker
  echo "── Check 12: restart resilience (DEV-10.8-B corrected command — BOTH compose files) ──"
  echo "\$ docker compose -f docker-compose.yml -f docker-compose.test-bot.yml --project-name test_bot restart"
  echo "   NOTE: this restart RESETS the 24-hour clock — T0 is stamped below."
  "${COMPOSE_CMD[@]}" restart 2>&1 | sed 's/^/   /'

  echo
  echo "── waiting for the bot to re-boot (health + lock re-acquisition) ──"
  ready=0
  for i in $(seq 1 60); do
    health="$(docker inspect --format '{{.State.Health.Status}}' "$BOT_C" 2>/dev/null || echo 'unknown')"
    lock_new="$(docker logs --timestamps --since 30s "$BOT_C" 2>&1 | grep '\[LOCK\] Acquired' | tail -1 || true)"
    if [[ "$health" == "healthy" && -n "$lock_new" ]]; then ready=1; break; fi
    sleep 5
  done
  if [[ "$ready" -eq 1 ]]; then
    started="$(docker inspect --format '{{.State.StartedAt}}' "$BOT_C")"
    lock_ts="$(printf '%s' "$(docker logs --timestamps --since 60s "$BOT_C" 2>&1 | grep '\[LOCK\] Acquired' | tail -1)" | awk '{print $1}')"
    ok "container healthy after restart (started $started)"
    ok "singleton lock RE-acquired at $lock_ts"
  else
    bad "bot did not become healthy + lock-acquired within 300s — capture docker logs $BOT_C fully → BLOCKER_REPORT.md (R9)"
  fi

  echo
  echo "── /health probe (docker exec — port 8080 not published to the host) ──"
  out="$(docker exec "$BOT_C" python -c "import urllib.request; r=urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=5); print(r.status, r.read()[:120])" 2>&1 || true)"
  printf '   %s\n' "$out"
  [[ "$out" == 200* ]] && ok "health endpoint returned HTTP 200" || bad "health probe did not return 200"

  # stamp T0 (the 24h clock) — a LATER restart appends a reset line instead
  now_iso="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
  if [[ ! -f "$STATE_FILE" ]] || [[ -z "$(sed -n 's/^T0=//p' "$STATE_FILE" | tail -1)" ]]; then
    echo "T0=$now_iso" >> "$STATE_FILE"
    ok "T0 stamped: $now_iso (24h window starts NOW — scans at +1h/+6h/+12h/+24h; memory sample every 4h)"
  else
    resets="$(grep -c '^RESET_' "$STATE_FILE" || true)"
    echo "RESET_$((resets+1))=$now_iso reason=check-12-restart" >> "$STATE_FILE"
    echo "T0=$now_iso" >> "$STATE_FILE"
    ok "clock RESET recorded (#$((resets+1))) and new T0 stamped: $now_iso"
  fi
  echo
  echo "── restart-check result: $FAILS failed check(s) — paste this block as row-12 evidence ──"
  exit "$FAILS"
fi

echo "Unknown mode: ${1:-} (try --help)"
exit 1
