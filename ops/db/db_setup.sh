#!/usr/bin/env bash
# ops/db/db_setup.sh — fresh-install database flow (Phase B, PLAN_V3 §Step B.3)
# [V4 Phase B] relocated scripts/db_setup.sh → ops/db/db_setup.sh (git mv;
# OPS_ENV seam + path references only — the flow itself is unchanged).
#
# What it does (idempotent-safe to re-run):
#   1. docker compose up -d db2            (and waits until healthy)
#   2. init_db inside the bot container    (Base.metadata.create_all — the boot
#      path; creates the 14 ORM tables. NOT modified by the migration layer)
#   3. python3 ops/db/migrate.py up        (applies ALL pending migrations
#      up the chain — currently 0001→0017, each in ONE transaction,
#      checksum-verified; [V18.1/F7-4] was previously mis-documented as
#      "0001–0004" while it actually applies everything pending)
#   4. python3 ops/db/migrate.py verify    (drift gate — must exit 0)
#
# Existing production databases do NOT use this script — they use:
#   python3 ops/db/migrate.py baseline && python3 ops/db/migrate.py verify
# (0004 stays PENDING until Phase H). Documented in DEPLOYMENT_GUIDE.md.
#
# Env: POSTGRES_* read from the environment or the repo-root .env (via the
#      OPS_ENV seam) by migrate.py itself; this script only needs docker
#      compose + python3 (stdlib runner).
#
# [Phase F / PLAN_V3 §Step F.2 — DEV-F-C] STAGING invocation (test_bot stack):
#   COMPOSE="docker compose -f docker-compose.yml -f docker-compose.test-bot.yml \
#     --project-name test_bot" bash ops/db/db_setup.sh
# WHY the override is REQUIRED on staging: with no -f flags compose loads only
# docker-compose.yml, whose hardcoded container_name telegram_shop_db2 /
# telegram_shop_bot address PRODUCTION containers (same finding class as
# DEV-10.8-B). The default below stays the bare `docker compose` (cwd files +
# project from the directory name) — the production fresh-install path is
# byte-identical in behavior; staging callers pass COMPOSE explicitly.
#
# [V4 Phase F / PLAN_V4 §Step F.2 — ADR-0021] INIT_DB_SERVICE seam: the CI
# staging merge REMOVES the bot service (fake-token polling noise poisons the
# log gates), so step [2/4] cannot `compose run --rm bot`. The CI override
# provides a one-shot app-image helper (`db-init` — same image, same boot
# path, never runs main.py); CI invokes:
#   COMPOSE="docker compose -f docker-compose.yml -f docker-compose.ci.yml \
#     -p ci_bot" INIT_DB_SERVICE=db-init bash ops/db/db_setup.sh
# Production/test-bot keep the default `bot` — behavior unchanged.
set -euo pipefail

# [phase-0.T0.5] COMPOSE may be a multi-word command (e.g. "docker compose -f
# docker-compose.yml -f docker-compose.ci.yml -p ci_bot"). Use a read -a array
# so each word becomes a separate argv element — splitting on the space was
# breaking CI invocations that pass compose flags via the COMPOSE env var.
read -r -a COMPOSE_BIN <<< "${COMPOSE:-docker compose}"
INIT_DB_SERVICE="${INIT_DB_SERVICE:-bot}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# [Phase B / PLAN_V4 §Step B.2] OPS_ENV seam: an explicit OPS_ENV wins; the
# default resolves to the repo-root .env — two levels above ops/db/ —
# byte-identical to the pre-move scripts/ default.
ENV_FILE="${OPS_ENV:-$(cd "${SCRIPT_DIR}/../.." && pwd)/.env}"

# ── safe .env reader (same pattern as the backup.sh .env parser) ───────────────
if [[ -f "$ENV_FILE" ]]; then
    while IFS= read -r line || [[ -n "$line" ]]; do
        [[ "$line" =~ ^[[:space:]]*# ]] && continue
        [[ -z "${line// }"           ]] && continue
        key="${line%%=*}"
        value="${line#*=}"
        if   [[ "$value" =~ ^\"(.*)\"$ ]]; then value="${BASH_REMATCH[1]}"
        elif [[ "$value" =~ ^\'(.*)\'$ ]]; then value="${BASH_REMATCH[1]}"
        fi
        [[ "$key" =~ ^[A-Z_][A-Z0-9_]*$ ]] && export "$key=$value"
    done < "$ENV_FILE"
fi

: "${POSTGRES_DB:?POSTGRES_DB must be set (env or .env) — refusing to run}"
POSTGRES_USER="${POSTGRES_USER:-postgres}"
export POSTGRES_USER POSTGRES_DB

echo "==> [1/4] starting db2 and waiting for readiness (up to 120s)"
"${COMPOSE_BIN[@]}" up -d db2

healthy=""
for _ in $(seq 1 60); do
    if "${COMPOSE_BIN[@]}" exec -T db2 pg_isready -U "${POSTGRES_USER}" \
        -d "${POSTGRES_DB}" >/dev/null 2>&1; then
        healthy=1
        break
    fi
    sleep 2
done
if [[ -z "$healthy" ]]; then
    echo "ERROR: db2 did not become ready within 120s — check 'docker compose logs db2'" >&2
    exit 1
fi
echo "    db2 ready"

echo "==> [2/4] init_db (create_all — the untouched boot path, service: ${INIT_DB_SERVICE})"
# The production/test-bot literal stays `run --rm bot` (the V3 lock); the
# INIT_DB_SERVICE seam engages only when a caller overrides it (CI staging:
# db-init — the bot service is absent from the ci merge, ADR-0021).
if [[ "$INIT_DB_SERVICE" == "bot" ]]; then
    "${COMPOSE_BIN[@]}" run --rm bot python -c \
        "import asyncio; from database.manager import db_manager; asyncio.run(db_manager.init_db())"
else
    "${COMPOSE_BIN[@]}" run --rm "${INIT_DB_SERVICE}" python -c \
        "import asyncio; from database.manager import db_manager; asyncio.run(db_manager.init_db())"
fi
echo "    tables created"

echo "==> [3/4] migrate.py up (versioned baseline 0001-0004)"
# --- Phase H drop-gate: fresh-install opt-in (G0fix4) ---------------------
# migrate.py REFUSES a bare `up` while 0004_drop_legacy_tables is pending:
# the drop is PERMANENT. Prod preconditions are "stable >= 7 days + verified
# backup < 24h" (PLAN_V3). db_setup.sh is the FRESH-INSTALL-ONLY path
# (existing databases use `migrate.py baseline && verify`, see header) and a
# fresh install has zero data to lose, so the documented clean-environment
# invocation is: up --confirm-drop-legacy --force --yes.
# GUARD: classify the DB first with a dry-run probe; pass the opt-in flags
# ONLY when the probe says this database is brand new (or already complete).
# Anything else (e.g. a prod-baseline DB with only 0004 pending) is the
# wrong database for this script - refuse loudly, apply nothing.
PROBE="$(python3 "${SCRIPT_DIR}/migrate.py" up --dry-run --json </dev/null)" || {
    echo "FAIL: migrate.py dry-run probe exited nonzero - see error above"
    exit 1
}
STATE="$(printf '%s' "$PROBE" | python3 -c '
import sys, json
def pending_keys(o):
    if isinstance(o, dict):
        v = o.get("applied")
        if isinstance(v, list):
            return v
        for x in o.values():
            r = pending_keys(x)
            if r is not None:
                return r
    if isinstance(o, list):
        for x in o:
            r = pending_keys(x)
            if r is not None:
                return r
    return None
try:
    keys = pending_keys(json.load(sys.stdin))
except Exception:
    keys = None
if keys is None:
    print("BADJSON")
elif not keys:
    print("COMPLETE")
elif any(str(k).startswith("0001") for k in keys):
    print("FRESH")
else:
    print("EXISTING")
')"
case "$STATE" in
    FRESH|COMPLETE)
        python3 "${SCRIPT_DIR}/migrate.py" up --confirm-drop-legacy --force --yes </dev/null
        ;;
    BADJSON|"")
        echo "REFUSAL (db_setup.sh): cannot classify this database - migrate.py" >&2
        echo "dry-run output not understood. NOTHING was applied. Raw output:" >&2
        printf '%s\n' "$PROBE" >&2
        exit 1
        ;;
    EXISTING)
        echo "REFUSAL (db_setup.sh): this database already has migrations applied" >&2
        echo "- it is NOT a fresh install. db_setup.sh is the fresh-install path" >&2
        echo "only; existing databases: baseline + verify (0004 needs" >&2
        echo "--confirm-drop-legacy + a verified backup on record)." >&2
        exit 1
        ;;
    *)
        echo "REFUSAL (db_setup.sh): unexpected probe state '${STATE}'." >&2
        exit 1
        ;;
esac

echo "==> [4/4] migrate.py verify (drift gate)"
python3 "${SCRIPT_DIR}/migrate.py" verify

echo "✓ database ready: 14 ORM tables + baseline migrations applied + drift check clean"
