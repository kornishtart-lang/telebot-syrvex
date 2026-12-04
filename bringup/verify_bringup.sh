#!/usr/bin/env bash
# bringup/verify_bringup.sh — Phase 10.7 + Phase F agent-side evidence collector.
#
# Collects the evidence PROMPT_PHASE_10.7 / PROMPT_PHASE_F require WITHOUT ever
# printing a secret value: presence/format checks only for BOT_TOKEN /
# ENCRYPTION_KEYS / passwords; full values are never echoed, logged or written
# anywhere. State files (backup_state.json / drill_state.json) are secret-free
# by design (R11) and ARE printed — they are the contract's evidence.
#
# Modes:
#   --preflight   BEFORE `up -d` — isolation contract rows, .env sanity, and the
#                 resolved compose container names (the contract's "verify the
#                 isolation in the written .env and compose invocation" step).
#                 [Phase F] now also validates the v3 backup/monitoring vars.
#   (default)     AFTER `up -d` — gates G-K (containers Up/healthy, now incl.
#                 the backup sidecar + postgres-exporter) and G-L (health probe
#                 200 via docker exec) + isolation evidence.
#   --sql         SQL evidence for checklist rows 1–3 (users row, language).
#   --after-soak  AFTER ≥15 min uptime — gate G-M (0 ERROR/traceback lines in
#                 the first 15 minutes) + final evidence block.
#   --db-subsystem [Phase F] scriptable halves of checks 13–17: sidecar health
#                 + crontab load (13), backup_state.json validity/attribution
#                 + no plaintext (14), drill_state + scratch-DB-absent (15,
#                 post-state), /metrics non-zero db_pool_* + backup gauges and
#                 the postgres-exporter Prometheus target UP (17).
#   --drill       [Phase F check 15 FOR REAL] runs restore_drill.sh inside the
#                 staging sidecar (both compose files — DEV-10.8-B correction),
#                 records exit code + the per-table row-count lines, then
#                 verifies drill_state.json ok + scratch DB dropped.
#   --backup-panel [Phase F check 16 post-verification] AFTER the [OPERATOR]
#                 pressed "Backup now" in the admin DB panel: trigger_done ack
#                 + state attribution admin:<id> + artifact/.sig + no plaintext
#                 + Telegram 200 in the sidecar log + audit rows in SQL.
#
# Exit code: number of failed checks (0 = all green).
set -uo pipefail

cd "$(dirname "$0")/.."
TS() { date -u '+%Y-%m-%d %H:%M:%S UTC'; }
FAILS=0
ok()   { printf '✅ %s\n' "$*"; }
bad()  { printf '❌ %s\n' "$*"; FAILS=$((FAILS+1)); }
info() { printf '   %s\n' "$*"; }

# ── [PHASE_7] --fleet: توجيه لفحوص الأسطول على صندوق R2G ─────────────────────
# نفس الواجهة المألوفة (--sql/--db-subsystem/--after-soak) لكن للنشر متعدد
# الزبائن: 18 فحصاً مكيّفة + dispatcher وloader الأسطول. لا تأثير إطلاقاً
# على أوضاع النشر الواحد أدناه (العلم الأول فقط هو المُوجَّه).
if [[ "${1:-}" == "--fleet" ]]; then
    shift
    exec bash "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/ops/fleet/verify_bringup_fleet.sh" "$@"
fi

# ── .env readers (value never printed for secret keys) ──────────────────────
env_get() { # env_get KEY -> value (empty if unset); strips surrounding quotes
  [[ -f .env ]] && sed -n "s/^${1}=//p" .env | head -1 | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//"
}
env_is_set() { # non-empty AND not a leftover __OPERATOR placeholder
  local v; v="$(env_get "$1")"
  [[ -n "$v" && "$v" != __OPERATOR* && "$v" != __FILL* ]]
}

COMPOSE_CMD=(docker compose -f docker-compose.yml -f docker-compose.test-bot.yml --project-name test_bot)

echo "════════════════════════════════════════════════════════════════════"
echo " Phase 10.7 verify_bringup — mode: ${1:-post-up} — $(TS)"
echo "════════════════════════════════════════════════════════════════════"

# ─────────────────────────────────────────────────────────────────────────────
# MODE: --preflight
# ─────────────────────────────────────────────────────────────────────────────
if [[ "${1:-}" == "--preflight" ]]; then
  echo "── Isolation contract (§10.7.1) — check every row BEFORE up -d ──"
  echo
  [[ -f .env ]] && ok ".env exists" || { bad ".env missing (cp bringup/env.test_bot.example .env)"; exit 1; }
  perms="$(stat -c '%a' .env)"
  [[ "$perms" == "600" ]] && ok ".env permissions 600" || bad ".env permissions are $perms (chmod 600 .env)"

  left="$(grep -c '^ *__OPERATOR' .env || true)"
  [[ "$left" -eq 0 ]] && ok "no [OPERATOR] placeholders left in .env" \
                       || bad "$left [OPERATOR] placeholder(s) still unfilled in .env"

  echo
  echo "Row 1 — Bot token: NEW BotFather token (never the prod token)"
  if env_is_set BOT_TOKEN; then ok "BOT_TOKEN is set (value hidden — never printed)"; else bad "BOT_TOKEN empty/placeholder"; fi
  if env_is_set ADMIN_IDS && env_get ADMIN_IDS | grep -qE '^[0-9]+(,[0-9]+)*$'; then
    ok "ADMIN_IDS = test account id(s) [OPERATOR attests they are NOT real-customer ids]"
  else bad "ADMIN_IDS empty/invalid"; fi

  echo
  echo "Row 2 — Postgres: separate volume via project test_bot (POSTGRES_DB differs)"
  if env_is_set POSTGRES_DB; then
    [[ "$(env_get POSTGRES_DB)" != "telegram_shop" ]] && ok "POSTGRES_DB='$(env_get POSTGRES_DB)' (≠ prod name)" \
                                                        || bad "POSTGRES_DB equals the prod name 'telegram_shop'"
  else bad "POSTGRES_DB empty"; fi
  env_is_set POSTGRES_USER && ok "POSTGRES_USER set (same username as prod — pg_dump OWNER TO compatibility)" \
                              || bad "POSTGRES_USER empty"
  env_is_set POSTGRES_PASSWORD && ok "POSTGRES_PASSWORD set (NEW test password — value hidden)" \
                                  || bad "POSTGRES_PASSWORD empty"
  [[ "$(env_get POSTGRES_CONTAINER)" == "test_bot-db2" ]] && ok "POSTGRES_CONTAINER=test_bot-db2 (restore.sh target = TEST db)" \
                                                             || bad "POSTGRES_CONTAINER must be test_bot-db2"

  echo
  echo "Row 3 — Redis: index 1 (prod uses 0)"
  [[ "$(env_get REDIS_DB)" == "1" ]] && ok "REDIS_DB=1" || bad "REDIS_DB must be 1 (got '$(env_get REDIS_DB)')"

  echo
  echo "Row 4 — Containers: test_bot_* via project-name prefix (override file)"
  if resolved="$("${COMPOSE_CMD[@]}" config 2>/dev/null)"; then
    names="$(printf '%s\n' "$resolved" | sed -n 's/^ *container_name: //p' | sort -u)"
    total="$(printf '%s\n' "$names" | wc -l)"
    prod_names="$(printf '%s\n' "$names" | grep -c '^telegram_shop_' || true)"
    test_names="$(printf '%s\n' "$names" | grep -c '^test_bot-' || true)"
    # [Phase F] 8 services now: the Phase 10.7 six + postgres-exporter (Phase D
    # mirror) + backup (Phase F mirror). NOTE: the count was stale at 6 through
    # Phases D/E (the preflight was never re-run there — docker was absent in
    # those sessions); Phase F fixes it to the real service census.
    if [[ "$total" -eq 8 && "$prod_names" -eq 0 && "$test_names" -eq 8 ]]; then
      ok "compose resolves 8/8 container names to test_bot-* (0 telegram_shop_*):"
      printf '%s\n' "$names" | sed 's/^/     /'
    else
      bad "compose container names wrong (total=$total test_bot=$test_names telegram_shop=$prod_names — need 8/8/0):"
      printf '%s\n' "$names" | sed 's/^/     /'
    fi
    vol_ok="$(printf '%s\n' "$resolved" | grep -c 'test_bot_postgres_data' || true)"
    [[ "$vol_ok" -gt 0 ]] && ok "volume resolved as project-scoped test_bot_postgres_data" \
                            || info "(volume name check: source path shown as ${vol_ok} match(es))"
  else
    bad "docker compose config failed — is the compose plugin available? (run from /opt/test_bot)"
  fi
  running="$(docker ps -a --format '{{.Names}}' | grep -c '^test_bot-' || true)"
  [[ "$running" -eq 0 ]] && info "no pre-existing test_bot-* containers (clean slate)" \
                          || info "NOTE: $running pre-existing test_bot-* container(s) — rollback first if this is a re-run"

  echo
  echo "Row 5 — ENCRYPTION_KEYS: SAME as prod (the ONE allowed shared resource)"
  if env_is_set ENCRYPTION_KEYS; then
    badfmt=0
    IFS=',' read -ra _keys <<< "$(env_get ENCRYPTION_KEYS)"
    for k in "${_keys[@]}"; do [[ "${#k}" -eq 44 ]] || badfmt=1; done
    n="${#_keys[@]}"
    if [[ "$badfmt" -eq 0 ]]; then ok "ENCRYPTION_KEYS: $n key(s) × 44 chars (values hidden) — [OPERATOR] attests they equal the CURRENT prod value"
    else bad "ENCRYPTION_KEYS malformed (every comma-separated key must be 44 chars)"; fi
  else bad "ENCRYPTION_KEYS empty/placeholder"; fi

  echo
  echo "Row 6 — Channels: throwaway test channel"
  lcid="$(env_get LOG_CHANNEL_ID)"
  if [[ "$lcid" =~ ^-?[0-9]+$ && "$lcid" != "0" ]]; then
    ok "LOG_CHANNEL_ID=$lcid [OPERATOR] attests it is the throwaway channel, bot is admin there"
  else bad "LOG_CHANNEL_ID must be a real test channel id (got '$lcid')"; fi

  echo
  echo "Hardening rows (staging must exercise the real fail-fast paths)"
  [[ "$(env_get DEBUG)" == "false" ]] && ok "DEBUG=false" || bad "DEBUG must be false"
  [[ "$(env_get ENVIRONMENT)" == "production" && "$(env_get APP_ENV)" == "production" ]] \
    && ok "ENVIRONMENT/APP_ENV=production (prod-mode fail-fast paths active)" \
    || bad "ENVIRONMENT/APP_ENV must both be production"
  [[ -z "$(env_get SENTRY_DSN)" ]] && ok "SENTRY_DSN empty (no prod error-tracking noise)" \
                                     || bad "SENTRY_DSN must stay EMPTY in staging"
  [[ -z "$(env_get WEBHOOK_HOST)" ]] && ok "WEBHOOK_HOST empty → long polling" \
                                       || bad "WEBHOOK_HOST must stay EMPTY (long polling)"
  # [Phase F POLICY CHANGE, by contract] Phase 10.7 required an empty
  # BACKUP_GPG_RECIPIENT (no sidecar existed). Phase F runs the backup
  # subsystem FOR REAL on staging: the recipient/signing key of a NEW STAGING
  # keypair are now REQUIRED — encrypted artifacts upload to the throwaway
  # channel via the TEST bot token (still zero prod contact, R-F1).
  env_is_set BACKUP_GPG_RECIPIENT && ok "BACKUP_GPG_RECIPIENT set (STAGING keypair — value hidden; Phase F requires it)" \
                                    || bad "BACKUP_GPG_RECIPIENT empty — Phase F runs the sidecar for real: set the staging key id"
  env_is_set BACKUP_SIGNING_KEYID && ok "BACKUP_SIGNING_KEYID set (staging signing subkey — value hidden)" \
                                    || bad "BACKUP_SIGNING_KEYID empty — detached .sig per artifact is fail-closed at restore time"
  ghome="$(env_get BACKUP_GPG_HOME)"
  if [[ -n "$ghome" && "$ghome" != "/opt/bot/backup-keys" ]]; then
    ok "BACKUP_GPG_HOME=$ghome (staging path — NOT prod's /opt/bot/backup-keys)"
  else
    bad "BACKUP_GPG_HOME must be the STAGING homedir (got '${ghome:-<empty>}') — sharing prod's keyring violates R-F1"
  fi
  [[ "$(env_get DRILL_DB)" != "$(env_get POSTGRES_DB)" ]] \
    && ok "DRILL_DB='$(env_get DRILL_DB)' ≠ POSTGRES_DB (drill guard satisfied)" \
    || bad "DRILL_DB ('$(env_get DRILL_DB)') equals POSTGRES_DB — restore_drill.sh refuses to run"
  [[ "$(env_get BACKUP_REDIS_ENABLED)" == "true" ]] && ok "BACKUP_REDIS_ENABLED=true (02:15 UTC redis dump armed)" \
                                                     || info "BACKUP_REDIS_ENABLED='$(env_get BACKUP_REDIS_ENABLED)' — redis dumps disabled"
  env_is_set PG_MONITOR_USER && ok "PG_MONITOR_USER set ('$(env_get PG_MONITOR_USER)' — postgres-exporter role)" \
                              || bad "PG_MONITOR_USER empty — compose fails fast (:? interpolation)"
  env_is_set PG_MONITOR_PASSWORD && ok "PG_MONITOR_PASSWORD set (fresh staging value — hidden; create the role per docs/runbooks/db-monitoring.md)" \
                                 || bad "PG_MONITOR_PASSWORD empty — compose fails fast (:? interpolation)"
  env_is_set GRAFANA_PASSWORD && ok "GRAFANA_PASSWORD set (fresh test password — value hidden)" \
                                 || bad "GRAFANA_PASSWORD empty"
  env_is_set HEALTH_API_KEY && ok "HEALTH_API_KEY set (fresh — value hidden)" \
                               || bad "HEALTH_API_KEY empty"

  echo
  echo "── preflight result: $FAILS failed check(s) — proceed to up -d ONLY at 0 ──"
  exit "$FAILS"
fi

# ─────────────────────────────────────────────────────────────────────────────
# helpers for live checks
# ─────────────────────────────────────────────────────────────────────────────
BOT_C="$(docker ps -q --filter 'name=test_bot-bot')"
DB_C="$(docker ps -q --filter 'name=test_bot-db2')"
RD_C="$(docker ps -q --filter 'name=test_bot-redis2')"

gate_k() {
  echo "── G-K: docker ps --filter name=test_bot ──"
  docker ps --filter 'name=test_bot' --format '{{.Names}}: {{.Status}}' | sed 's/^/   /'
  # [Phase F] 8 containers; healthy REQUIRED for bot/db2/redis2/backup
  # (backup gained a compose healthcheck in Phase F — check 13); the exporters
  # and dashboards carry no healthcheck by design → Up is their correct state.
  local must_healthy=("test_bot-bot" "test_bot-db2" "test_bot-redis2" "test_bot-backup")
  local must_up=("test_bot-pg_exporter" "test_bot-node-exporter" "test_bot-prometheus" "test_bot-grafana")
  local up=0 c st
  for c in "${must_healthy[@]}" "${must_up[@]}"; do
    [[ -n "$(docker ps -q --filter "name=^${c}$")" ]] && up=$((up+1))
  done
  [[ "$up" -eq 8 ]] && ok "all 8 test_bot containers exist (bot, db2, redis2, backup, pg_exporter, node-exporter, prometheus, grafana)" \
                       || bad "missing test_bot container(s) (found $up/8)"
  for c in "${must_healthy[@]}"; do
    st="$(docker inspect --format '{{.State.Health.Status}}' "$c" 2>/dev/null || echo 'no-healthcheck')"
    [[ "$st" == "healthy" ]] && ok "$c health=$st" \
                              || bad "$c health=$st (expected healthy)"
  done
}

gate_l() {
  echo "── G-L: /health probe (via docker exec — port 8080 is NOT published to the host) ──"
  if [[ -n "$BOT_C" ]]; then
    out="$(docker exec "$BOT_C" python -c "import urllib.request,sys; r=urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=5); print(r.status, r.read()[:120])" 2>&1 || true)"
    printf '   %s\n' "$out"
    [[ "$out" == 200* ]] && ok "health endpoint returned HTTP 200" || bad "health probe did not return 200"
  else
    bad "test_bot-bot container not running — cannot probe"
  fi
  info "note: a host-side 'curl 127.0.0.1:8080' failing is EXPECTED (port not published); docker exec is the correct probe"
}

log_scan() { # $1 = label
  echo "── $1: docker logs test_bot-bot | grep -iE 'error|traceback' | wc -l ──"
  if [[ -n "$BOT_C" ]]; then
    n="$(docker logs "$BOT_C" 2>&1 | grep -icE 'error|traceback' || true)"
    echo "   count = $n"
    if [[ "$n" -eq 0 ]]; then ok "0 ERROR/traceback lines"; else
      bad "$n ERROR/traceback line(s) — first 10 for triage:"
      docker logs "$BOT_C" 2>&1 | grep -iE 'error|traceback' | head -10 | sed 's/^/     /'
    fi
  else
    bad "test_bot-bot not running — cannot scan logs"
  fi
}

isolation_evidence() {
  echo "── Isolation evidence (live stack) ──"
  echo "   containers (project test_bot):"
  docker ps --filter 'name=test_bot' --format '     {{.Names}}' | sort
  echo "   volumes (project test_bot):"
  docker volume ls --format '{{.Name}}' | grep '^test_bot_' | sed 's/^/     /'
  echo "   network:"
  docker network ls --format '{{.Name}}' | grep '^test_bot_' | sed 's/^/     /'
  local clash
  clash="$(docker ps --format '{{.Names}}' | grep -c '^telegram_shop_' || true)"
  info "production containers still running under their own names: $clash (untouched by design)"
}

# ─────────────────────────────────────────────────────────────────────────────
# MODE: --after-soak
# ─────────────────────────────────────────────────────────────────────────────
if [[ "${1:-}" == "--after-soak" ]]; then
  if [[ -n "$BOT_C" ]]; then
    started="$(docker inspect --format '{{.State.StartedAt}}' "$BOT_C")"
    now="$(date -u '+%Y-%m-%dT%H:%M:%S')"
    upsecs=$(( $(date -u -d "$now" +%s) - $(date -u -d "$started" +%s) ))
    echo "── uptime: ${upsecs}s (need ≥ 900s for gate G-M) ──"
    [[ "$upsecs" -ge 900 ]] && ok "≥15 minutes of uptime (started $started)" \
                              || bad "only ${upsecs}s up — wait until 900s, then re-run"
  fi
  gate_k
  gate_l
  log_scan "G-M: first-15-minutes log scan"
  isolation_evidence
  echo
  echo "── after-soak result: $FAILS failed check(s) — paste this whole block as rows 1–4 evidence ──"
  exit "$FAILS"
fi

# ─────────────────────────────────────────────────────────────────────────────
# MODE: --sql (checklist rows 1–3 evidence)
# ─────────────────────────────────────────────────────────────────────────────
if [[ "${1:-}" == "--sql" ]]; then
  PGU="$(env_get POSTGRES_USER)"; PGD="$(env_get POSTGRES_DB)"
  echo "── SQL evidence (rows 1–3: /start user row + language switch) ──"
  echo "\$ docker exec test_bot-db2 psql -U *** -d $PGD -c 'SELECT telegram_id, language, created_at FROM users ORDER BY created_at DESC LIMIT 5;'"
  docker exec test_bot-db2 psql -U "$PGU" -d "$PGD" -c 'SELECT telegram_id, language, created_at FROM users ORDER BY created_at DESC LIMIT 5;' 2>&1 | sed 's/^/   /'
  echo "\$ … -c 'SELECT language, COUNT(*) FROM users GROUP BY language;'"
  docker exec test_bot-db2 psql -U "$PGU" -d "$PGD" -c 'SELECT language, COUNT(*) FROM users GROUP BY language;' 2>&1 | sed 's/^/   /'
  echo "   row 2 evidence: your test telegram_id present + language='ar' after /start"
  echo "   row 3 evidence: same id switched to language='en' after the language button"
  exit 0
fi

# ─────────────────────────────────────────────────────────────────────────────
# MODE: --db-subsystem (Phase F checks 13–17, scriptable halves)
# ─────────────────────────────────────────────────────────────────────────────
BK_C="test_bot-backup"   # container_name from docker-compose.test-bot.yml mirror

state_summary() { # $1 = json → prints "FIELD=…" summary lines; never raises
  python3 - "$1" <<'PY'
import json, sys, datetime
raw = sys.argv[1]
try:
    d = json.loads(raw)
except Exception as exc:
    print(f"PARSE_FAIL={exc}")
    raise SystemExit(0)
now = datetime.datetime.now(datetime.timezone.utc)
def age_h(iso):
    if not iso:
        return ""
    try:
        t = datetime.datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        return f"{(now - t).total_seconds() / 3600:.1f}"
    except Exception:
        return "unparseable"
print(f"last_status={d.get('last_status', '')}")
print(f"triggered_by={d.get('triggered_by', '')}")
print(f"last_success={d.get('last_success', '')} age_hours={age_h(d.get('last_success'))}")
if d.get('last_run'):
    print(f"last_run={d.get('last_run')} age_hours={age_h(d.get('last_run'))}")
print(f"last_artifact={d.get('last_artifact', d.get('artifact', ''))}")
PY
}

no_plaintext_check() { # /backups must hold only .gpg/.sig/state/redis/
  local plain
  plain="$(docker exec "$BK_C" sh -c "ls -1 /backups 2>/dev/null | grep -vE '\\.gpg\$|\\.sig\$|^backup_state\\.json\$|^drill_state\\.json\$|^redis\$'" || true)"
  if [[ -z "$plain" ]]; then
    ok "no plaintext residue in /backups (only .gpg / .sig / state JSONs / redis/)"
  else
    bad "plaintext residue in /backups: $(printf '%s' "$plain" | tr '\n' ' ')"
  fi
}

if [[ "${1:-}" == "--db-subsystem" ]]; then
  echo "── Check 13 — backup sidecar healthy + crontab loaded ──"
  st="$(docker inspect --format '{{.State.Health.Status}}' "$BK_C" 2>/dev/null || echo missing)"
  [[ "$st" == "healthy" ]] && ok "test_bot-backup health=healthy (compose healthcheck: crontab readable + supercronic alive)" \
                            || bad "test_bot-backup health=$st (expected healthy)"
  docker ps --filter "name=^${BK_C}$" --format '{{.Names}}: {{.Status}}' | sed 's/^/   /'
  cron_line="$(docker logs "$BK_C" 2>&1 | grep -m1 "read crontab" || true)"
  if [[ -n "$cron_line" ]]; then
    ok "supercronic loaded the crontab: $cron_line"
  else
    bad "no 'read crontab' line in test_bot-backup logs (supercronic startup evidence missing)"
  fi

  echo
  echo "── Check 14 — backup_state.json: valid JSON + last_success + attribution ──"
  state="$(docker exec "$BK_C" cat /backups/backup_state.json 2>/dev/null || true)"
  if [[ -z "$state" ]]; then
    bad "/backups/backup_state.json missing/empty — run a backup first (check 16 press, the 02:00 UTC schedule, or --drill)"
  else
    printf '   state: %s\n' "$state"
    summary="$(state_summary "$state")"
    if printf '%s' "$summary" | grep -q '^PARSE_FAIL='; then
      bad "backup_state.json is NOT valid JSON ($(printf '%s' "$summary" | head -1))"
    else
      ok "backup_state.json is valid JSON"
      lstatus="$(printf '%s' "$summary" | sed -n 's/^last_status=//p')"
      tby="$(printf '%s' "$summary" | sed -n 's/^triggered_by=//p')"
      lsuccess="$(printf '%s' "$summary" | sed -n 's/^last_success=//p' | awk '{print $1}')"
      ageh="$(printf '%s' "$summary" | sed -n 's/.*age_hours=//p')"
      [[ "$lstatus" == "ok" ]] && ok "last_status=ok" || bad "last_status='$lstatus' (expected ok)"
      if [[ "$tby" == "schedule" ]]; then
        ok "triggered_by=schedule (check 14 attribution: the 02:00 cron fired on its own)"
      elif [[ "$tby" == admin:* ]]; then
        info "triggered_by=$tby (an admin-triggered run — for check 14, re-run after the next 02:00 UTC window)"
      else
        info "triggered_by='$tby'"
      fi
      if [[ -n "$lsuccess" && "$lsuccess" != "None" ]]; then
        if [[ "$ageh" =~ ^[0-9]+\.?[0-9]*$ ]]; then
          info "last_success age = ${ageh} h (watchdog alert threshold: 25 h)"
          awk -v a="$ageh" 'BEGIN{exit !(a > 25)}' && bad "last_success is ${ageh} h old — the watchdog SHOULD already have alerted (🟠)" \
                                                      || ok "last_success age ${ageh} h ≤ 25 h (watchdog silent)"
        fi
      else
        bad "last_success empty — no successful backup on record yet"
      fi
    fi
  fi
  echo "   newest artifacts (ls -lt /backups | head -5):"
  docker exec "$BK_C" sh -c 'ls -lt /backups 2>/dev/null | head -5' | sed 's/^/     /'
  no_plaintext_check

  echo
  echo "── Check 15 (post-state) — drill_state.json + scratch DB absent ──"
  drill_state="$(docker exec "$BK_C" cat /backups/drill_state.json 2>/dev/null || true)"
  DRILL_DB_NAME="$(env_get DRILL_DB)"; [[ -z "$DRILL_DB_NAME" ]] && DRILL_DB_NAME="shopbot_drill"
  if [[ -n "$drill_state" ]]; then
    printf '   drill state: %s\n' "$drill_state"
    dsum="$(state_summary "$drill_state")"
    if printf '%s' "$dsum" | grep -q '^PARSE_FAIL='; then
      bad "drill_state.json is NOT valid JSON"
    else
      ok "drill_state.json is valid JSON"
      dstatus="$(printf '%s' "$dsum" | sed -n 's/^last_status=//p')"
      [[ "$dstatus" == "ok" ]] && ok "drill status=ok" || bad "drill status='$dstatus' (expected ok)"
      drun_age="$(printf '%s' "$dsum" | sed -n 's/^last_run=.*age_hours=//p')"
      if [[ "$drun_age" =~ ^[0-9]+\.?[0-9]*$ ]]; then
        info "drill last_run age = ${drun_age} h (🟡 drill-stale threshold: 192 h = 8 d)"
        awk -v a="$drun_age" 'BEGIN{exit !(a > 192)}' && bad "drill is ${drun_age} h old — past the 192 h watchdog threshold" \
                                                            || ok "drill age ${drun_age} h ≤ 192 h"
      fi
    fi
  else
    info "drill_state.json not present yet — run 'bash bringup/verify_bringup.sh --drill' (check 15) or wait for Sunday 05:30 UTC"
  fi
  PGU="$(env_get POSTGRES_USER)"; PGD="$(env_get POSTGRES_DB)"
  if [[ -n "$PGU" && -n "$PGD" && -n "$(docker ps -q --filter 'name=test_bot-db2')" ]]; then
    scratch="$(docker exec test_bot-db2 psql -U "$PGU" -d "$PGD" -t -A -c "SELECT count(*) FROM pg_database WHERE datname='${DRILL_DB_NAME}';" 2>/dev/null || echo ERR)"
    echo "   pg_database rows for '${DRILL_DB_NAME}' = ${scratch} (expect 0)"
    [[ "$scratch" == "0" ]] && ok "scratch DB '${DRILL_DB_NAME}' ABSENT (dropped in all exit paths)" \
                              || bad "scratch DB '${DRILL_DB_NAME}' still present (count=${scratch})"
  else
    info "scratch-DB check skipped (no .env / test_bot-db2 not running)"
  fi

  echo
  echo "── Check 17 — /metrics non-zero db_pool_* + live backup gauges ──"
  echo "   (X-Health-API-Key is read INSIDE the container — value never printed)"
  mout="$(docker exec "$BOT_C" python -c "
import os, urllib.request
req = urllib.request.Request('http://127.0.0.1:8080/metrics',
      headers={'X-Health-API-Key': os.environ.get('HEALTH_API_KEY', '')})
body = urllib.request.urlopen(req, timeout=5).read().decode(errors='replace')
for line in body.splitlines():
    if line.startswith(('db_pool_', 'backup_')) and not line.startswith('#'):
        print(line)
" 2>&1 || true)"
  if [[ -z "$mout" ]]; then
    bad "/metrics returned no db_pool_*/backup_* lines (probe output: $(printf '%s' "$mout" | head -2))"
  else
    printf '%s\n' "$mout" | sed 's/^/     /'
    pool_size="$(printf '%s\n' "$mout" | sed -n 's/^db_pool_size \([0-9.e+-]*\)$/\1/p' | head -1)"
    bts="$(printf '%s\n' "$mout" | sed -n 's/^backup_last_success_timestamp \([0-9.e+-]*\)$/\1/p' | head -1)"
    bsz="$(printf '%s\n' "$mout" | sed -n 's/^backup_artifact_size_bytes \([0-9.e+-]*\)$/\1/p' | head -1)"
    awk -v v="$pool_size" 'BEGIN{exit !(v > 0)}' && ok "db_pool_size=${pool_size} (non-zero — the Phase D G-12 fix proven on hardware)" \
                                                    || bad "db_pool_size='${pool_size}' — zero/absent (pool gauges still dead)"
    awk -v v="$bts" 'BEGIN{exit !(v > 0)}' && ok "backup_last_success_timestamp=${bts} (live backup gauge)" \
                                              || bad "backup_last_success_timestamp='${bts}' — zero/absent (no successful backup recorded yet)"
    awk -v v="$bsz" 'BEGIN{exit !(v > 0)}' && ok "backup_artifact_size_bytes=${bsz} (non-zero)" \
                                               || bad "backup_artifact_size_bytes='${bsz}' — zero/absent"
  fi

  echo
  echo "── Check 17b — Prometheus target postgres-exporter UP (host-side, 127.0.0.1:9090) ──"
  tg="$(curl -s --max-time 10 http://127.0.0.1:9090/api/v1/targets || true)"
  if [[ -z "$tg" ]]; then
    bad "no answer from Prometheus on 127.0.0.1:9090 (published to localhost only — run on the staging host)"
  else
    # NOTE: the JSON is multi-line — it travels via a TEMP FILE, not stdin
    # (a pipe AND a heredoc cannot share python's stdin).
    tgt_tmp="$(mktemp)"
    printf '%s' "$tg" > "$tgt_tmp"
    tgt_lines="$(python3 - "$tgt_tmp" <<'PY'
import json, sys
try:
    with open(sys.argv[1], encoding="utf-8") as fh:
        d = json.load(fh)
except Exception:
    print("PARSE_FAIL")
    raise SystemExit(0)
for t in d.get("data", {}).get("activeTargets", []):
    job = t.get("labels", {}).get("job", "?")
    print(f"{job}\t{t.get('health', '?')}\t{t.get('scrapeUrl', '')}")
PY
)"
    rm -f "$tgt_tmp"
    if [[ "$tgt_lines" == PARSE_FAIL* ]]; then
      bad "Prometheus /api/v1/targets returned unparseable JSON"
    else
      printf '%s\n' "$tgt_lines" | sed 's/^\([^\t]*\)\t\([^\t]*\)\t/\1  \2  /' | sed 's/^/     /'
      pg_line="$(printf '%s\n' "$tgt_lines" | grep -m1 '^postgres-exporter\b' || true)"
      if [[ "$pg_line" == *$'\t'up* || "$pg_line" == *" up"* ]]; then
        ok "postgres-exporter target is UP: $pg_line"
      elif [[ -n "$pg_line" ]]; then
        bad "postgres-exporter target is NOT up: $pg_line"
      else
        bad "no 'postgres-exporter' job in Prometheus active targets (monitoring/prometheus.yml scrape job missing?)"
      fi
    fi
  fi

  echo
  echo "── db-subsystem result: $FAILS failed check(s) — checks 13–17 evidence above (16 needs --backup-panel after the [OPERATOR] press; 18's negative half is manual) ──"
  exit "$FAILS"
fi

# ─────────────────────────────────────────────────────────────────────────────
# MODE: --drill (Phase F check 15 — runs restore_drill.sh FOR REAL)
# ─────────────────────────────────────────────────────────────────────────────
if [[ "${1:-}" == "--drill" ]]; then
  echo "── Check 15: restore drill (REAL run on the staging stack) ──"
  # [phase-3.T3.1-C] unified /ops tree: the whole ./ops tree is mounted at
  # /ops (docker-compose.yml `backup` service) — the drill script lives at
  # /ops/backup/restore_drill.sh, NOT the pre-relocation /ops/restore_drill.sh.
  echo "\$ docker compose -f docker-compose.yml -f docker-compose.test-bot.yml --project-name test_bot exec -T backup /ops/backup/restore_drill.sh"
  echo "   (DEV-F-A, same class as DEV-10.8-B: the contract's literal 'docker compose"
  echo "    --project-name test_bot exec backup …' loads only the base file — BOTH files"
  echo "    are passed so the exec unambiguously targets the test_bot sidecar, never prod's)"
  drill_out="$("${COMPOSE_CMD[@]}" exec -T backup /ops/backup/restore_drill.sh 2>&1)"
  drill_rc=$?
  printf '%s\n' "$drill_out" | sed 's/^/   /'
  echo
  [[ $drill_rc -eq 0 ]] && ok "restore_drill.sh exited 0" || bad "restore_drill.sh exited $drill_rc"
  rowlines="$(printf '%s\n' "$drill_out" | grep -c '\[drill\] .*src=.* dst=' || true)"
  if [[ "$rowlines" -ge 14 ]]; then
    ok "row-count table present: ${rowlines} table lines (src/dst/diff/tol per table)"
  else
    bad "row-count table incomplete: only ${rowlines} '[drill] … src=… dst=…' line(s) (expect 14)"
  fi
  printf '%s\n' "$drill_out" | grep -q 'signature' && info "signature verification evidenced in the drill output above" \
                                                        || info "(signature-verify line not matched literally — check the output above)"
  printf '%s\n' "$drill_out" | grep '\[drill\]' | grep -E 'scratch|dropped' | sed 's/^/     /'

  echo
  echo "── post-state: drill_state.json + scratch DB absence ──"
  dstate="$(docker exec "$BK_C" cat /backups/drill_state.json 2>/dev/null || true)"
  if [[ -n "$dstate" ]]; then
    printf '   drill state: %s\n' "$dstate"
    dstat="$(printf '%s' "$dstate" | python3 -c 'import json,sys; d=json.loads(sys.stdin.read()); print(d.get("last_status", d.get("status","")))' 2>/dev/null || true)"
    [[ "$dstat" == "ok" ]] && ok "drill_state.json status=ok" || bad "drill_state.json status='$dstat'"
  else
    bad "drill_state.json missing after the run"
  fi
  PGU="$(env_get POSTGRES_USER)"; PGD="$(env_get POSTGRES_DB)"
  DRILL_DB_NAME="$(env_get DRILL_DB)"; [[ -z "$DRILL_DB_NAME" ]] && DRILL_DB_NAME="shopbot_drill"
  if [[ -n "$PGU" && -n "$PGD" && -n "$(docker ps -q --filter 'name=test_bot-db2')" ]]; then
    scratch="$(docker exec test_bot-db2 psql -U "$PGU" -d "$PGD" -t -A -c "SELECT count(*) FROM pg_database WHERE datname='${DRILL_DB_NAME}';" 2>/dev/null || echo ERR)"
    echo "   pg_database rows for '${DRILL_DB_NAME}' = ${scratch} (expect 0)"
    [[ "$scratch" == "0" ]] && ok "scratch DB dropped in ALL exit paths (cleanup trap proven)" \
                                || bad "scratch DB '${DRILL_DB_NAME}' still present (count=${scratch})"
  else
    info "scratch-DB check skipped (no .env / test_bot-db2 not running)"
  fi

  echo
  echo "── drill result: $FAILS failed check(s) — paste this whole block as check-15 evidence ──"
  exit "$FAILS"
fi

# ─────────────────────────────────────────────────────────────────────────────
# MODE: --backup-panel (Phase F check 16 — post-verification after the press)
# ─────────────────────────────────────────────────────────────────────────────
if [[ "${1:-}" == "--backup-panel" ]]; then
  echo "── Check 16 post-verification: admin 'Backup now' round-trip evidence ──"
  echo "   (run this AFTER the [OPERATOR] pressed Backup now → confirm in the panel"
  echo "    and the result card arrived; screenshots remain the [OPERATOR]'s evidence)"

  echo
  echo "── trigger_done ack (sidecar ← poller; DATA-only JSON) ──"
  ack="$(docker exec "$BK_C" cat /backup_cmds/trigger_done 2>/dev/null || true)"
  if [[ -n "$ack" ]]; then
    printf '   ack: %s\n' "$ack"
    ack_ok="$(printf '%s' "$ack" | python3 -c '
import json, sys
try:
    d = json.loads(sys.stdin.read())
except Exception:
    raise SystemExit(1)
ok = d.get("status") == "ok" and d.get("tier") == "manual" and str(d.get("admin_id", "0")).isdigit()
raise SystemExit(0 if ok else 2)
' 2>/dev/null; echo $?)"
    if [[ "$ack_ok" == "0" ]]; then
      ok "trigger_done ack: status=ok, tier=manual, admin_id recorded"
    else
      bad "trigger_done ack present but not (status=ok, tier=manual, admin_id) — see above"
    fi
  else
    bad "/backup_cmds/trigger_done missing — the sidecar poller never acked (press Backup now first, wait ≤ 90 s)"
  fi

  echo
  echo "── backup_state.json attribution admin:<id> + ok ──"
  state="$(docker exec "$BK_C" cat /backups/backup_state.json 2>/dev/null || true)"
  if [[ -n "$state" ]]; then
    printf '   state: %s\n' "$state"
    summary="$(state_summary "$state")"
    if printf '%s' "$summary" | grep -q '^PARSE_FAIL='; then
      bad "backup_state.json is NOT valid JSON"
    else
      ok "backup_state.json is valid JSON"
      tby="$(printf '%s' "$summary" | sed -n 's/^triggered_by=//p')"
      lstatus="$(printf '%s' "$summary" | sed -n 's/^last_status=//p')"
      [[ "$tby" == admin:* ]] && ok "triggered_by=$tby (admin-attributed run — check 16)" \
                                || info "triggered_by='$tby' (not admin-attributed — press Backup now and re-run)"
      [[ "$lstatus" == "ok" ]] && ok "last_status=ok" || bad "last_status='$lstatus'"
    fi
  else
    bad "backup_state.json missing"
  fi
  no_plaintext_check
  echo "   newest artifacts:"
  docker exec "$BK_C" sh -c 'ls -lt /backups 2>/dev/null | head -5' | sed 's/^/     /'

  echo
  echo "── Telegram upload evidence (sidecar log, last 15 min) ──"
  tgm="$(docker logs "$BK_C" --since 15m 2>&1 | grep -E "HTTP 200|sendDocument|send_to_telegram|إرسال" | tail -5 || true)"
  if [[ -n "$tgm" ]]; then
    printf '%s\n' "$tgm" | sed 's/^/     /'
    printf '%s\n' "$tgm" | grep -q "200" && ok "Telegram upload HTTP 200 evidenced in the sidecar log" \
                                            || info "upload lines found — verify the 200 code in the lines above"
  else
    info "no Telegram upload lines in the last 15 min (upload skipped if > 50 MB — check the result card text)"
  fi

  echo
  echo "── audit rows (db_backup_triggered / db_backup_downloaded) ──"
  PGU="$(env_get POSTGRES_USER)"; PGD="$(env_get POSTGRES_DB)"
  if [[ -n "$PGU" && -n "$PGD" && -n "$(docker ps -q --filter 'name=test_bot-db2')" ]]; then
    docker exec test_bot-db2 psql -U "$PGU" -d "$PGD" -c "SELECT id, action, created_at FROM audit_logs WHERE action IN ('db_backup_triggered','db_backup_downloaded') ORDER BY id DESC LIMIT 5;" 2>&1 | sed 's/^/   /'
    n_aud="$(docker exec test_bot-db2 psql -U "$PGU" -d "$PGD" -t -A -c "SELECT count(*) FROM audit_logs WHERE action='db_backup_triggered';" 2>/dev/null || echo 0)"
    awk -v v="$n_aud" 'BEGIN{exit !(v > 0)}' && ok "audit row db_backup_triggered present (count=${n_aud})" \
                                                || bad "no db_backup_triggered audit row"
  else
    info "audit SQL skipped (no .env / test_bot-db2 not running)"
  fi

  echo
  echo "── backup-panel result: $FAILS failed check(s) — combine with the [OPERATOR]'s screenshots for the full check-16 verdict ──"
  exit "$FAILS"
fi

# ─────────────────────────────────────────────────────────────────────────────
# MODE: default (post-up)
# ─────────────────────────────────────────────────────────────────────────────
gate_k
gate_l
log_scan "current log scan (G-M is the ≥15-min re-run: --after-soak)"
isolation_evidence
echo
echo "── post-up result: $FAILS failed check(s) ──"
echo "   next: /start + language switch from the TEST account, then bringup/verify_bringup.sh --sql,"
echo "   then after ≥15 min: bringup/verify_bringup.sh --after-soak   (gate G-M + final evidence)"
exit "$FAILS"
