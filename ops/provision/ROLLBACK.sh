#!/usr/bin/env bash
# ops/provision/ROLLBACK.sh — [V4 Phase G / PLAN_V4 §Step G.1 / gate G-5]
# ============================================================================
# Undo a deployment made by ops/provision/new_deployment.sh. Run FROM THE
# DEPLOYMENT DIRECTORY (the one holding docker-compose.yml + .env), as the
# deployment user or root:
#
#   bash ops/provision/ROLLBACK.sh                 # stack DOWN, volumes+data KEPT
#   bash ops/provision/ROLLBACK.sh --purge         # + wipe volumes + delete the
#                                                  #   directory (typed confirm)
#   bash ops/provision/ROLLBACK.sh --restore /path/to/db_backup_*.sql.gz.gpg
#                                                  # verified restore (R11: sig
#                                                  #   checked BEFORE decrypt)
#
# Safety rails:
#   * refuses to run outside a deployment directory (docker-compose.yml +
#     .env with DEPLOYMENT_ID must be present)
#   * --purge demands the deployment id TYPED back (the restore-protocol
#     confirmation pattern — an Enter key is not consent)
#   * --purge refuses directories not under the deployment base (/opt or
#     the harness sandbox root) — an rm -rf aimed at / must never happen
#   * --restore never decrypts anything itself: it delegates to
#     ops/backup/restore.sh, which verifies the detached signature before
#     decryption and refuses unsigned/tampered artifacts (R11)
#
# HARNESS SEAMS (documented in ops/ops.env.example — test-only):
#   PROVISION_ROOT           fake-root sandbox prefix
#   PROVISION_RESTORE_CMD    replaces the restore.sh invocation
#   PROVISION_MIGRATE_VERIFY replaces the migrate.py verify invocation
# ============================================================================
set -euo pipefail

ROOT_PREFIX="${PROVISION_ROOT:-}"
RESTORE_CMD="${PROVISION_RESTORE_CMD:-bash ops/backup/restore.sh}"
MIGRATE_VERIFY_CMD="${PROVISION_MIGRATE_VERIFY:-python3 ops/db/migrate.py verify}"

fail() { echo "ROLLBACK-FAIL: $1" >&2; exit 1; }
step() { echo "==> $*"; }
sub()  { echo "    $*"; }

MODE="down"; RESTORE_ARTIFACT=""
while [[ "$#" -gt 0 ]]; do
    case "$1" in
        --purge)   MODE="purge"; shift ;;
        --restore) [[ -n "${2:-}" ]] || fail "flags" "--restore needs an artifact path"; MODE="restore"; RESTORE_ARTIFACT="$2"; shift 2 ;;
        -h|--help) sed -n '2,30p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) fail "flags" "unknown argument: $1" ;;
    esac
done

# ── we must be standing in a deployment directory ────────────────────────────
step "[rollback] verifying this is a deployment directory"
[[ -f "docker-compose.yml" && -f ".env" ]] || fail "not-deploy-dir" "run from the deployment directory (docker-compose.yml + .env missing)"
DEPLOYMENT_ID="$(sed -n 's/^DEPLOYMENT_ID=//p' .env | head -1)"
[[ "$DEPLOYMENT_ID" =~ ^[a-z0-9-]{1,32}$ ]] || fail "not-deploy-dir" "DEPLOYMENT_ID missing/invalid in .env"
TARGET="$(pwd -P)"
case "$TARGET" in
    "${ROOT_PREFIX}/opt"/*) : ;;
    *) fail "not-deploy-dir" "refusing: $TARGET is not under ${ROOT_PREFIX}/opt — ROLLBACK only manages kit deployments" ;;
esac
sub "deployment: ${DEPLOYMENT_ID} (${TARGET})"

if [[ "$MODE" == "restore" ]]; then
    step "[rollback] restore mode — signature is verified BEFORE decrypt (R11)"
    [[ -f "$RESTORE_ARTIFACT" ]] || fail "restore" "artifact not found: $RESTORE_ARTIFACT"
    printf 'This will REPLACE the current database content with:\n  %s\nProceed? type YES: ' "$RESTORE_ARTIFACT"
    read -r CONFIRM
    [[ "$CONFIRM" == "YES" ]] || fail "restore" "aborted (nothing touched)"
    docker compose down || fail "restore" "docker compose down failed"
    ( bash -c "$RESTORE_CMD '$RESTORE_ARTIFACT'" ) || fail "restore" "restore.sh failed — the DB volume is UNTOUCHED (down only); re-run after fixing"
    step "[rollback] bringing the infrastructure back up"
    docker compose up -d db2 redis2 backup node-exporter prometheus grafana postgres-exporter >/dev/null 2>&1 \
        || fail "restore" "compose up after restore failed"
    ( bash -c "$MIGRATE_VERIFY_CMD" ) || fail "migrate-verify" "migrate.py verify failed after restore — check schema drift before restarting the bot"
    echo ""
    echo "ROLLBACK COMPLETE (restored): ${DEPLOYMENT_ID} — infra up; start the bot with: docker compose up -d bot"
    exit 0
fi

if [[ "$MODE" == "purge" ]]; then
    step "[rollback] PURGE — this destroys volumes + the deployment directory"
    printf 'Type the deployment id (%s) to confirm permanent destruction: ' "$DEPLOYMENT_ID"
    read -r CONFIRM
    [[ "$CONFIRM" == "$DEPLOYMENT_ID" ]] || fail "purge" "confirmation mismatch — NOTHING was touched (stack still up, volumes kept)"
    docker compose down -v || fail "purge" "docker compose down -v failed"
    SUDOERS_FILE="${ROOT_PREFIX}/etc/sudoers.d/${DEPLOYMENT_ID}-compose"
    rm -f "$SUDOERS_FILE"
    sub "volumes wiped · sudoers removed"
    cd "${ROOT_PREFIX:-/}"   # leave before deleting the tree (and the script inside it)
    echo ""
    echo "ROLLBACK COMPLETE (purged): ${DEPLOYMENT_ID} — volumes + ${TARGET} destroyed; the deploy user was kept"
    rm -rf "$TARGET"   # last action: this deletes the tree holding this very script
    exit 0
fi

step "[rollback] docker compose down (volumes and data KEPT)"
docker compose down || fail "down" "docker compose down failed"

echo ""
echo "ROLLBACK COMPLETE (down): ${DEPLOYMENT_ID} — stack stopped; volumes + ${TARGET} kept"
echo "  restart with:  docker compose up -d db2 redis2 backup node-exporter prometheus grafana postgres-exporter && docker compose up -d bot"
echo "  full purge :   bash ops/provision/ROLLBACK.sh --purge"
