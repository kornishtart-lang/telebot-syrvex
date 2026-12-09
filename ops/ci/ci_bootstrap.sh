#!/usr/bin/env bash
# ops/ci/ci_bootstrap.sh — [V4 Phase F / PLAN_V4 §Step F.2 / ADR-0021]
# ============================================================================
# Post-bring-up bootstrap for the CI staging stack. Runs ON THE RUNNER after
# `docker compose -f docker-compose.yml -f docker-compose.ci.yml -p ci_bot
# up -d --build` and before ops/db/db_setup.sh:
#
#   1. wait for db2 readiness (compose exec pg_isready — no published port)
#   2. create the pg_monitor role the postgres-exporter connects as
#      (mirrors docs/runbooks/db-monitoring.md, pg_monitor ONLY — R-D1)
#   3. create the MinIO bucket via runner-side rclone (loopback published
#      port — the ONLY published port in the merge)
#   4. generate the EPHEMERAL GPG keypair INSIDE the sidecar (named volume
#      ci_gnupg — never a host bind; R-F1: no real keys, runner sees only
#      the key ID) and record it in .env
#   5. re-create the backup service so it picks up the recipient env
#
# Environment inputs:
#   CI_MINIO_PORT   runner-side MinIO port (default 9100)
#   CI_ENV_FILE     the rendered .env      (default ./.env)
#   CI_COMPOSE_FILES / CI_COMPOSE_PROJECT  (defaults: the F.1 merge)
#
# The .env is read with the house env_get pattern (values never echoed).
# ============================================================================
set -euo pipefail

CI_MINIO_PORT="${CI_MINIO_PORT:-9100}"
CI_ENV_FILE="${CI_ENV_FILE:-.env}"
COMPOSE_FILES="${CI_COMPOSE_FILES:-docker-compose.yml docker-compose.ci.yml}"
COMPOSE_PROJECT="${CI_COMPOSE_PROJECT:-ci_bot}"

DC=(docker compose)
for f in $COMPOSE_FILES; do DC+=(-f "$f"); done
DC+=(-p "$COMPOSE_PROJECT")

# ── house .env reader (verify_bringup.sh pattern — no value is echoed) ───────
env_get() {
    [[ -f "$CI_ENV_FILE" ]] && sed -n "s/^${1}=//p" "$CI_ENV_FILE" | head -1 \
        | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//"
}

PG_USER="$(env_get POSTGRES_USER)"
PG_PASS="$(env_get POSTGRES_PASSWORD)"
PG_DB="$(env_get POSTGRES_DB)"
MON_USER="$(env_get PG_MONITOR_USER)"
MON_PASS="$(env_get PG_MONITOR_PASSWORD)"
CLOUD_PATH="$(env_get BACKUP_CLOUD_PATH)"
MINIO_USER="$(env_get RCLONE_CONFIG_OFFSITE_ACCESS_KEY_ID)"
MINIO_PASS="$(env_get RCLONE_CONFIG_OFFSITE_SECRET_ACCESS_KEY)"

for v in PG_USER PG_PASS PG_DB MON_USER MON_PASS CLOUD_PATH MINIO_USER MINIO_PASS; do
    if [[ -z "${!v:-}" ]]; then
        echo "❌ [ci-bootstrap] ${v} missing from ${CI_ENV_FILE}" >&2
        exit 1
    fi
done

echo "==> [ci-bootstrap 1/5] waiting for db2 readiness (compose exec — no ports)"
ready=""
for _ in $(seq 1 60); do
    if "${DC[@]}" exec -T db2 pg_isready -U "$PG_USER" -d "$PG_DB" >/dev/null 2>&1; then
        ready=1
        break
    fi
    sleep 2
done
[[ -n "$ready" ]] || { echo "❌ [ci-bootstrap] db2 not ready within 120s" >&2; exit 1; }
echo "    db2 ready"

echo "==> [ci-bootstrap 2/5] pg_monitor role (postgres-exporter — pg_monitor ONLY)"
"${DC[@]}" exec -T db2 psql -U "$PG_USER" -d "$PG_DB" -v ON_ERROR_STOP=1 -c \
    "DO \$\$ BEGIN
       IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '${MON_USER}') THEN
         CREATE ROLE ${MON_USER} LOGIN PASSWORD '${MON_PASS}';
       END IF;
     END \$\$;" >/dev/null
"${DC[@]}" exec -T db2 psql -U "$PG_USER" -d "$PG_DB" -v ON_ERROR_STOP=1 -c \
    "GRANT pg_monitor TO ${MON_USER};" >/dev/null
echo "    role ready (pg_monitor granted, no table access)"

echo "==> [ci-bootstrap 3/5] MinIO bucket (runner-side rclone → loopback only)"
minio_ready=""
for _ in $(seq 1 60); do
    if curl --fail --silent --show-error "http://localhost:${CI_MINIO_PORT}/minio/health/ready" >/dev/null 2>&1; then
        minio_ready=1
        break
    fi
    sleep 2
done
[[ -n "$minio_ready" ]] || { echo "❌ [ci-bootstrap] MinIO not ready within 120s" >&2; exit 1; }
BUCKET="${CLOUD_PATH#*:}"; BUCKET="${BUCKET%%/*}"
export RCLONE_CONFIG_OFFSITE_TYPE=s3
export RCLONE_CONFIG_OFFSITE_PROVIDER=Minio
export RCLONE_CONFIG_OFFSITE_ENDPOINT="http://localhost:${CI_MINIO_PORT}"
export RCLONE_CONFIG_OFFSITE_ACCESS_KEY_ID="$MINIO_USER"
export RCLONE_CONFIG_OFFSITE_SECRET_ACCESS_KEY="$MINIO_PASS"
rclone mkdir "offsite:${BUCKET}"
echo "    bucket ${BUCKET} ready"

echo "==> [ci-bootstrap 4/5] ephemeral GPG keypair (generated INSIDE the sidecar)"
KEYPARAMS='%no-protection
Key-Type: RSA
Key-Length: 3072
Subkey-Type: RSA
Subkey-Length: 3072
Name-Real: CI Staging Backup
Name-Email: ci-staging@invalid
Expire-Date: 0
%commit'
"${DC[@]}" exec -T backup sh -c "printf '%s\n' '$KEYPARAMS' > /tmp/kparams && gpg --homedir /gnupg --batch --gen-key /tmp/kparams && rm -f /tmp/kparams" >/dev/null 2>&1
KEYID="$("${DC[@]}" exec -T backup gpg --homedir /gnupg --list-keys --with-colons 2>/dev/null \
    | awk -F: '/^pub/ {print $5; exit}')"
[[ -n "$KEYID" ]] || { echo "❌ [ci-bootstrap] GPG keypair generation failed" >&2; exit 1; }
sed -i "s|^BACKUP_GPG_RECIPIENT=.*|BACKUP_GPG_RECIPIENT=${KEYID}|" "$CI_ENV_FILE"
sed -i "s|^BACKUP_SIGNING_KEYID=.*|BACKUP_SIGNING_KEYID=${KEYID}|" "$CI_ENV_FILE"
echo "    ephemeral key ${KEYID} (recorded in .env — recipient + signer)"

echo "==> [ci-bootstrap 5/5] re-create the sidecar with the recipient env"
"${DC[@]}" up -d backup >/dev/null
sleep 3
"${DC[@]}" ps backup
echo "✓ [ci-bootstrap] done (monitor role · bucket · ephemeral GPG ${KEYID})"
