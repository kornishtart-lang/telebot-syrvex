#!/usr/bin/env bash
# ops/provision/new_deployment.sh — [V4 Phase G / PLAN_V4 §Step G.1]
# ============================================================================
# The first-deployment provisioning kit. Run ON THE TARGET VPS (as root, from
# the unpacked release tree — see bringup/OPERATOR_RUNBOOK.md §Step 2):
#
#   bash ops/provision/new_deployment.sh \
#     --deployment-id customer-07 --customer-label "متجر الشام" \
#     --release-zip <path-to>/release_v4.0.0.zip \
#     --admin-ids 123456789 --log-channel-id -1001234567890 \
#     [--cloud-access-key ... --cloud-secret-key ... --cloud-endpoint ... \
#      --cloud-provider Cloudflare --cloud-bucket shopbot-backups \
#      --cloud-path <remote>:<bucket>/<deployment-id>/backups]
#     (--cloud-path overrides the rendered per-deployment default verbatim)
#     [--central-endpoint https://minio.example.com:9000 \
#      --central-access-key ... --central-secret-key ... \
#      --central-bucket shopbot-central]        [PHASE_2 / P2.1]
#     (central = the operator's self-hosted MinIO: hourly replication via
#      ops/cloud/central_sync.sh + the key vault via ops/cloud/key_escrow.sh.
#      ALL FOUR or NONE — partial input fails preflight; omitting them defers
#      central (the card says so). TLS required: https:// endpoints only.)
#
# What it does (each step is a named PROVISION step — failures print
# "PROVISION-FAIL: <step>" and abort; nothing half-installed is ever called
# ready):
#   [preflight]     root · OS ubuntu/debian · 64-bit · RAM >= 2 GB · disk
#                   >= 10 GB · published ports 3000/9090 free · internet ·
#                   release zip present + CLEAN (scripts/verify_release.sh)
#   [docker]        Docker Engine + compose plugin, VERSION-PINNED (R7) and
#                   apt-mark held; skipped when a working compose is present
#   [user]          `deploy` user (NO docker-group membership — VULN-6.5) +
#                   restricted sudoers drop-in (validated with visudo -cf)
#   [unpack]        the verified zip → TARGET (refuses a non-empty target)
#   [secrets]       ALL secrets generated FRESH on this host (retires the
#                   phase-9 leak by construction — see
#                   docs/history/SECURITY_ROTATION_Advisory.md closing note):
#                   POSTGRES/REDIS/GRAFANA/HEALTH/PG_MONITOR/WEBHOOK tokens,
#                   fresh Fernet ENCRYPTION_KEYS (2, stdlib-only keygen), and
#                   the dedicated backup GPG keypair (batch, %no-protection,
#                   homedir 700 — the documented ADR-0015-era tradeoff).
#                   Secret VALUES are never echoed/logged — lengths only.
#   [env]           .env: an EXISTING bootstrap-init .env (found in the
#                   target dir or in the CWD staging tree where
#                   bootstrap.sh init ran) is used AS-IS — chmod 600 + chown
#                   deploy + sanity gates on its values; NO secret in it is
#                   ever replaced or regenerated. Fresh render from
#                   .env.example happens ONLY when no .env exists at all
#                   (deployment without bootstrap) [phase-1.T1.2]
#   [escrow]        [PHASE_2 / P2.4] the backup GPG keypair is exported
#                   PROTECTED (symmetric AES256) to the host escrow copy
#                   (/root/key-escrow/backup-key-<id>.gpg) + the central
#                   vault when --central-* was given. The passphrase is
#                   generated HERE and printed ONCE on the card (the
#                   operator saves it off-server); with central configured
#                   a failed vault upload fails the provisioning (fail-
#                   closed — better now than at G1)
#   [compose]       infrastructure stack up (db2 redis2 backup node-exporter
#                   prometheus grafana). The bot service joins the SAME up
#                   command ONLY when .env carries a REAL token (the
#                   bootstrap-init path); with the placeholder it stays down
#                   until the operator step [phase-1.T1.2]
#   [db]            ops/db/db_setup.sh (init_db + migrate up) → pg_monitor
#                   role (pg_monitor ONLY — R-D1) → migrate.py verify →
#                   postgres-exporter up → health probes via docker exec
#   [card]          summary card + the [OPERATOR] to-dos (BotFather token,
#                   start the bot, optionally enable cloud) + next steps
#
# Rollback of everything this script did: ops/provision/ROLLBACK.sh.
#
# HARNESS SEAMS (documented in ops/ops.env.example — test-only, never set on
# a real deployment):
#   PROVISION_ROOT          prefix every host path (the fake-root sandbox)
#   PROVISION_DB_SETUP      replaces the db_setup invocation
#   PROVISION_MIGRATE_VERIFY replaces the migrate.py verify invocation
#
# House rules honored here: R6 (agent verifies from outputs), R7 (pinned
# versions), R11 (secrets never echoed; GPG material never leaves the host),
# R12 (no docker socket anywhere), R14 (real-hardware claims stay
# [OPERATOR]-pending with pasted evidence).
# ============================================================================
set -euo pipefail
umask 022

# ── tunables (pinned — R7) ───────────────────────────────────────────────────
DOCKER_CE_VERSION_DEFAULT="5:27.3.1-1"     # apt-mark held after install;
# override with --docker-version for the distro suffix (runbook §Step 1 table)
# [T3.1-fix] DOCKER_PIN_APPLIED records whether THIS run actually installed
# docker (false when a functional docker already exists — the pin is then
# NOT applied and the card must not claim it; cosmetic honesty fix from
# docs/AGENT_CONTEXT.md §الملاحظات المعلقة)
DOCKER_PIN_APPLIED=0
REQUIRED_RAM_MB=2000
REQUIRED_DISK_MB=10000
GPG_KEY_BITS=3072                          # the CI-proven batch recipe size
BOT_TOKEN_PLACEHOLDER="000000:PROVISIONING-PLACEHOLDER-replace-via-BotFather"

# ── harness seams (ops/ops.env.example §provisioning) ────────────────────────
ROOT_PREFIX="${PROVISION_ROOT:-}"
DB_SETUP_CMD="${PROVISION_DB_SETUP:-bash ops/db/db_setup.sh}"
MIGRATE_VERIFY_CMD="${PROVISION_MIGRATE_VERIFY:-python3 ops/db/migrate.py verify}"

fail() { echo "PROVISION-FAIL: $1${2:+ — $2}" >&2; exit 1; }
step() { echo "==> $*"; }
sub()  { echo "    $*"; }

# ══ [flags] argument parsing ═════════════════════════════════════════════════
DEPLOYMENT_ID="" CUSTOMER_LABEL="" RELEASE_ZIP="" ADMIN_IDS=""
LOG_CHANNEL_ID="" REPORT_CHANNEL_ID="" DEPLOY_USER="deploy" TARGET_BASE="/opt"
CLOUD_AK="" CLOUD_SK="" CLOUD_EP="" CLOUD_PROVIDER="" CLOUD_BUCKET="" CLOUD_REGION="auto"
CLOUD_PATH_OVERRIDE=""
# [PHASE_2 / P2.1] central-server coordinates (all four or none)
CENTRAL_EP="" CENTRAL_AK="" CENTRAL_SK="" CENTRAL_BUCKET="" CENTRAL_REGION="us-east-1"
DOCKER_CE_VERSION="$DOCKER_CE_VERSION_DEFAULT"

need_value() { [[ "${2:-}" != "" && "${2:0:2}" != "--" ]] || fail "flags" "missing value for $1"; }
while [[ "$#" -gt 0 ]]; do
    case "$1" in
        --deployment-id)   need_value "$@"; DEPLOYMENT_ID="$2"; shift 2 ;;
        --customer-label)  need_value "$@"; CUSTOMER_LABEL="$2"; shift 2 ;;
        --release-zip)     need_value "$@"; RELEASE_ZIP="$2"; shift 2 ;;
        --admin-ids)       need_value "$@"; ADMIN_IDS="$2"; shift 2 ;;
        --log-channel-id)  need_value "$@"; LOG_CHANNEL_ID="$2"; shift 2 ;;
        --report-channel-id) need_value "$@"; REPORT_CHANNEL_ID="$2"; shift 2 ;;
        --deploy-user)     need_value "$@"; DEPLOY_USER="$2"; shift 2 ;;
        --target-base)     need_value "$@"; TARGET_BASE="$2"; shift 2 ;;
        --docker-version)  need_value "$@"; DOCKER_CE_VERSION="$2"; shift 2 ;;
        --cloud-access-key)  need_value "$@"; CLOUD_AK="$2"; shift 2 ;;
        --cloud-secret-key)  need_value "$@"; CLOUD_SK="$2"; shift 2 ;;
        --cloud-endpoint)    need_value "$@"; CLOUD_EP="$2"; shift 2 ;;
        --cloud-provider)    need_value "$@"; CLOUD_PROVIDER="$2"; shift 2 ;;
        --cloud-bucket)      need_value "$@"; CLOUD_BUCKET="$2"; shift 2 ;;
        --cloud-path)        need_value "$@"; CLOUD_PATH_OVERRIDE="$2"; shift 2 ;;
        --cloud-region)      need_value "$@"; CLOUD_REGION="$2"; shift 2 ;;
        # [PHASE_2 / P2.1] central-server flags — same pattern as --cloud-*
        --central-endpoint)  need_value "$@"; CENTRAL_EP="$2"; shift 2 ;;
        --central-access-key) need_value "$@"; CENTRAL_AK="$2"; shift 2 ;;
        --central-secret-key) need_value "$@"; CENTRAL_SK="$2"; shift 2 ;;
        --central-bucket)    need_value "$@"; CENTRAL_BUCKET="$2"; shift 2 ;;
        --central-region)    need_value "$@"; CENTRAL_REGION="$2"; shift 2 ;;
        -h|--help) sed -n '2,60p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) fail "flags" "unknown argument: $1 (see --help)" ;;
    esac
done

# ══ [preflight] hard gates, every one checked BEFORE any mutation ═════════════
[[ -n "$ROOT_PREFIX" ]] && echo "[harness mode] PROVISION_ROOT=$ROOT_PREFIX (host paths sandboxed)"
if [[ -z "$ROOT_PREFIX" ]]; then
    [[ "${EUID:-$(id -u)}" -eq 0 ]] || fail "preflight-root" "must run as root (sudo) — this script installs packages and creates the deployment user"
fi
[[ "$DEPLOYMENT_ID" =~ ^[a-z0-9-]{1,32}$ ]] || fail "preflight-flags" "--deployment-id charset is [a-z0-9-]{1,32}"
[[ -n "$RELEASE_ZIP" ]] || fail "preflight-flags" "--release-zip is required"
[[ -n "$ADMIN_IDS" && "$ADMIN_IDS" =~ ^[0-9]+(,[0-9]+)*$ ]] || fail "preflight-flags" "--admin-ids must be comma-separated numeric Telegram ids"
[[ -n "$LOG_CHANNEL_ID" && "$LOG_CHANNEL_ID" =~ ^-?[0-9]+$ && "$LOG_CHANNEL_ID" != "0" ]] \
    || fail "preflight-flags" "--log-channel-id is required and non-zero (production refuses LOG_CHANNEL_ID=0)"
[[ -z "$REPORT_CHANNEL_ID" ]] && REPORT_CHANNEL_ID="$LOG_CHANNEL_ID"
# [phase-2.T2.3] an explicit --cloud-path is respected VERBATIM (custom
# layouts are the operator's call) but must be remote:bucket/path shaped.
[[ -z "$CLOUD_PATH_OVERRIDE" ]] || [[ "$CLOUD_PATH_OVERRIDE" =~ ^[A-Za-z0-9_-]+:[A-Za-z0-9_.-]+/.+$ ]] \
    || fail "preflight-flags" "--cloud-path must look like <remote>:<bucket>/<path> — refusing a malformed value"
# [PHASE_2 / P2.1] central flags: ALL FOUR or NONE (a partial set is a typo,
# not a deferral); the endpoint must be https:// (TLS is required for any
# endpoint outside the local network — an operator-controlled central server
# is by definition remote).
CENTRAL_GIVEN=0
for _cv in "$CENTRAL_EP" "$CENTRAL_AK" "$CENTRAL_SK" "$CENTRAL_BUCKET"; do
    [[ -n "$_cv" ]] && CENTRAL_GIVEN=$((CENTRAL_GIVEN + 1))
done
if (( CENTRAL_GIVEN > 0 && CENTRAL_GIVEN < 4 )); then
    fail "preflight-flags" "--central-* requires ALL FOUR flags (endpoint/access-key/secret-key/bucket) — got ${CENTRAL_GIVEN}/4; omit them all to defer central replication"
fi
if [[ -n "$CENTRAL_EP" ]]; then
    [[ "$CENTRAL_EP" =~ ^https:// ]] \
        || fail "preflight-flags" "--central-endpoint must start with https:// (TLS required — plaintext endpoints are refused)"
fi

step "[preflight 1/8] OS + architecture"
OS_ID="$(. "${ROOT_PREFIX}/etc/os-release" 2>/dev/null && echo "$ID" || echo "")"
OS_VER="$(. "${ROOT_PREFIX}/etc/os-release" 2>/dev/null && echo "$VERSION_ID" || echo "")"
[[ "$OS_ID" == "ubuntu" || "$OS_ID" == "debian" ]] || fail "preflight-os" "supported: ubuntu/debian (got '${OS_ID:-unknown}')"
ARCH="$(uname -m)"
[[ "$ARCH" == "x86_64" || "$ARCH" == "aarch64" ]] || fail "preflight-arch" "64-bit required (got $ARCH)"
sub "OS: $OS_ID $OS_VER · arch: $ARCH"

step "[preflight 2/8] RAM >= ${REQUIRED_RAM_MB} MB"
RAM_MB="$(free -m | awk '/^Mem:/{print $2}')"
[[ "${RAM_MB:-0}" -ge "$REQUIRED_RAM_MB" ]] || fail "preflight-ram" "found ${RAM_MB} MB, need >= ${REQUIRED_RAM_MB} MB"
sub "RAM: ${RAM_MB} MB"

step "[preflight 3/8] disk >= ${REQUIRED_DISK_MB} MB"
DISK_MB="$(df -Pm "${ROOT_PREFIX:-/}" 2>/dev/null | awk 'NR==2{print $4}')"
[[ "${DISK_MB:-0}" -ge "$REQUIRED_DISK_MB" ]] || fail "preflight-disk" "found ${DISK_MB} MB free, need >= ${REQUIRED_DISK_MB} MB"
sub "free disk: ${DISK_MB} MB"

step "[preflight 4/8] published ports free (127.0.0.1:3000 grafana, 127.0.0.1:9090 prometheus)"
PORTS_LISTEN="$(ss -ltn 2>/dev/null | awk '{print $4}' | grep -oE ':[0-9]+$' | tr -d ':' | sort -u || true)"
for p in 3000 9090; do
    if printf '%s\n' "$PORTS_LISTEN" | grep -qx "$p"; then
        fail "preflight-ports" "port $p is already LISTENING — stop the conflicting service or move it"
    fi
done
sub "ports 3000/9090 free"

step "[preflight 5/8] internet reachability"
curl -fsS --max-time 10 -o /dev/null https://download.docker.com/ \
    || fail "preflight-net" "cannot reach https://download.docker.com/ — check DNS/egress"
sub "internet OK"

step "[preflight 6/8] release archive present + CLEAN (verify_release.sh)"
[[ -f "$RELEASE_ZIP" ]] || fail "preflight-zip" "release zip not found: $RELEASE_ZIP"
[[ -f "scripts/verify_release.sh" ]] || fail "preflight-zip" "run this script from the unpacked release tree (scripts/verify_release.sh not found in cwd)"
bash scripts/verify_release.sh "$RELEASE_ZIP" >/dev/null \
    || fail "preflight-zip" "verify_release.sh REFUSED the archive — rebuild it with scripts/make_release.sh"
sub "archive clean: $RELEASE_ZIP"

TARGET="${ROOT_PREFIX}${TARGET_BASE}/${DEPLOYMENT_ID}"
SUDOERS_FILE="${ROOT_PREFIX}/etc/sudoers.d/${DEPLOYMENT_ID}-compose"
step "[preflight 7/8] target directory"
if [[ -e "$TARGET" ]]; then
    # [phase-1.T1.2] a target holding ONLY a .env is the pre-staged
    # bootstrap-init artifact of the unified path (DEPLOYMENT_GUIDE
    # §مسار النشر الموحد) — allowed through. Anything else non-empty is an
    # existing deployment and is still refused as before.
    _target_contents="$(ls -A "$TARGET" 2>/dev/null || true)"
    if [[ -n "$_target_contents" ]]; then
        if [[ "$_target_contents" == ".env" && -f "$TARGET/.env" ]]; then
            sub "target holds only .env (pre-staged bootstrap init artifact) — allowed"
        else
            fail "preflight-target" "$TARGET exists and is not empty — refusing to overwrite (ROLLBACK.sh --purge it first)"
        fi
    fi
fi
sub "target: $TARGET"

step "[preflight 8/8] tooling"
for t in unzip curl gpg python3 openssl awk; do
    command -v "$t" >/dev/null 2>&1 || fail "preflight-tools" "required command missing: $t"
done
sub "unzip curl gpg python3 openssl awk present"

# ══ [docker] pinned install (R7) ════════════════════════════════════════════
step "[docker] Docker Engine + compose plugin (pin: ${DOCKER_CE_VERSION})"
if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
    sub "docker already functional: $(docker --version 2>/dev/null || echo present) — skipping install"
else
    APT_BASE="${ROOT_PREFIX}/etc/apt"
    install -m 0755 -d "${APT_BASE}/keyrings" "${APT_BASE}/sources.list.d" 2>/dev/null || true
    curl -fsSL https://download.docker.com/linux/"$OS_ID"/gpg -o "${APT_BASE}/keyrings/docker.asc" \
        || fail "docker-install" "could not fetch the docker apt signing key"
    chmod a+r "${APT_BASE}/keyrings/docker.asc"
    printf 'deb [arch=%s signed-by=%s/keyrings/docker.asc] https://download.docker.com/linux/%s %s stable\n' \
        "$ARCH" "${APT_BASE}" "$OS_ID" \
        "$(. "${ROOT_PREFIX}/etc/os-release" && echo "$VERSION_CODENAME")" \
        > "${APT_BASE}/sources.list.d/docker.list" \
        || fail "docker-install" "could not write the apt source"
    apt-get update -qq || fail "docker-install" "apt-get update failed"
    apt-get install -y -qq docker-ce="${DOCKER_CE_VERSION}" docker-ce-cli="${DOCKER_CE_VERSION}" \
        containerd.io docker-buildx-plugin docker-compose-plugin \
        || fail "docker-install" "apt-get install failed (check --docker-version against 'apt-cache madison docker-ce')"
    apt-mark hold docker-ce docker-ce-cli >/dev/null 2>&1 || true
    DOCKER_PIN_APPLIED=1
    systemctl enable --now docker || fail "docker-install" "systemctl enable --now docker failed"
fi
docker compose version >/dev/null 2>&1 \
    || fail "docker-install" "docker compose plugin still not answering after install — investigate before continuing"
sub "compose: $(docker compose version 2>/dev/null | head -1)"
docker info >/dev/null 2>&1 || true

# ══ [user] deploy user + restricted sudoers (VULN-6.5 — never docker group) ══
step "[user] ${DEPLOY_USER} user + restricted sudoers (no docker-group membership)"
if id "$DEPLOY_USER" >/dev/null 2>&1; then
    sub "user ${DEPLOY_USER} already exists"
else
    useradd --create-home --shell /bin/bash "$DEPLOY_USER" \
        || fail "deploy-user" "useradd ${DEPLOY_USER} failed"
    passwd -l "$DEPLOY_USER" >/dev/null 2>&1 || true   # key-based SSH only
    sub "user ${DEPLOY_USER} created (password locked — SSH keys only)"
fi
if id "$DEPLOY_USER" | grep -q "docker"; then
    fail "deploy-user" "${DEPLOY_USER} is in the docker group — root-equivalent (VULN-6.5). Remove it before proceeding"
fi
SUDOERS_DIR="$(dirname "$SUDOERS_FILE")"
[[ -d "$SUDOERS_DIR" && -w "$SUDOERS_DIR" ]] || fail "sudoers" "cannot write into $SUDOERS_DIR"
cat > "$SUDOERS_FILE" <<EOF
${DEPLOY_USER} ALL=(root) NOPASSWD: /usr/bin/docker compose up -d *
${DEPLOY_USER} ALL=(root) NOPASSWD: /usr/bin/docker compose down *
${DEPLOY_USER} ALL=(root) NOPASSWD: /usr/bin/docker compose restart *
${DEPLOY_USER} ALL=(root) NOPASSWD: /usr/bin/docker compose logs *
${DEPLOY_USER} ALL=(root) NOPASSWD: /usr/bin/docker compose ps
${DEPLOY_USER} ALL=(root) NOPASSWD: /usr/bin/docker ps
${DEPLOY_USER} ALL=(root) NOPASSWD: /usr/bin/docker logs *
${DEPLOY_USER} ALL=(root) NOPASSWD: /usr/bin/docker inspect *
EOF
chmod 0440 "$SUDOERS_FILE"
visudo -cf "$SUDOERS_FILE" >/dev/null 2>&1 \
    || { rm -f "$SUDOERS_FILE"; fail "sudoers" "visudo refused $SUDOERS_FILE — not installed"; }
sub "sudoers: $SUDOERS_FILE (440, visudo-validated)"

# ══ [unpack] the verified archive → TARGET ══════════════════════════════════
step "[unpack] release tree → $TARGET"
mkdir -p "$TARGET"
unzip -q "$RELEASE_ZIP" -d "$TARGET" || fail "unpack" "unzip failed"
chown -R "$DEPLOY_USER:$DEPLOY_USER" "$TARGET"
[[ -f "$TARGET/docker-compose.yml" && -f "$TARGET/.env.example" ]] \
    || fail "unpack" "archive layout unexpected (docker-compose.yml / .env.example missing)"
sub "unpacked + chown ${DEPLOY_USER}"

# ══ [env-src] [phase-1.T1.2] detect a bootstrap-written .env BEFORE secrets ═
# The unified path (DEPLOYMENT_GUIDE §مسار النشر الموحد) runs
# `bootstrap.sh init` in the staging tree FIRST — it writes a complete .env
# (live-verified token + generated secrets). The kit must respect it instead
# of stomping it with a fresh placeholder render. Detection order:
#   1. $TARGET/.env — pre-staged into the target (bootstrap init ran in it)
#   2. $PWD/.env   — the staging tree where the kit is being run from (the
#                    documented Step-1 scratch dir holds the unpacked release
#                    tree, so a .env there IS the bootstrap init artifact)
ENV_SRC=""
if [[ -f "$TARGET/.env" ]]; then
    ENV_SRC="$TARGET/.env"
elif [[ -f "$PWD/.env" ]]; then
    ENV_SRC="$PWD/.env"
fi
if [[ -n "$ENV_SRC" ]]; then
    step "[env-src] existing .env detected (bootstrap init) — its secrets are authoritative"
    sub "source: $ENV_SRC"
fi

# ══ [secrets] everything fresh, generated ON THIS HOST ═══════════════════════
# [phase-1.T1.2] with an existing .env (bootstrap init) the kit generates
# NOTHING below — the .env's secrets are authoritative; the sanity gates
# verify them (check, not generate). Only the GPG keypair may still be
# generated, and ONLY when the .env lacks valid GPG values.
gen_hex() { openssl rand -hex "$1" 2>/dev/null; }
gen_fernet() { python3 -c "import base64,os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())" 2>/dev/null; }

if [[ -z "$ENV_SRC" ]]; then
    step "[secrets] generating ALL secrets fresh (values never echoed)"
    POSTGRES_USER_VAL="botuser"
    POSTGRES_DB_VAL="telegram_shop"
    POSTGRES_PASSWORD_VAL="$(gen_hex 24)" || fail "secrets-gen" "POSTGRES_PASSWORD generation failed"
    REDIS_PASSWORD_VAL="$(gen_hex 24)"    || fail "secrets-gen" "REDIS_PASSWORD generation failed"
    GRAFANA_PASSWORD_VAL="$(gen_hex 20)"  || fail "secrets-gen" "GRAFANA_PASSWORD generation failed"
    HEALTH_API_KEY_VAL="$(gen_hex 32)"    || fail "secrets-gen" "HEALTH_API_KEY generation failed"
    PG_MONITOR_PASSWORD_VAL="$(gen_hex 24)" || fail "secrets-gen" "PG_MONITOR_PASSWORD generation failed"
    WEBHOOK_SECRET_VAL="$(gen_hex 32)"    || fail "secrets-gen" "WEBHOOK_SECRET generation failed"
    FERNET_1="$(gen_fernet)" || fail "secrets-gen" "Fernet key generation failed (python3 stdlib)"
    FERNET_2="$(gen_fernet)" || fail "secrets-gen" "Fernet key generation failed (python3 stdlib)"
    # a Fernet key is 32 bytes → urlsafe base64 = exactly 43 chars + '=' padding
    [[ "$FERNET_1" =~ ^[A-Za-z0-9_-]{43}=$ && "$FERNET_2" =~ ^[A-Za-z0-9_-]{43}=$ ]] \
        || fail "secrets-gen" "generated Fernet keys are not 44-char urlsafe base64 — refusing"
    sub "tokens + 2 fresh Fernet keys generated"
else
    step "[secrets] generation SKIPPED — the existing .env (bootstrap init) owns every secret"
    sub "its values are verified by the [env] sanity gates below; nothing is regenerated"
fi

# ══ [secrets] backup GPG keypair — [phase-1.T1.2] GPG interaction ══════════
# With an existing .env: when BACKUP_GPG_RECIPIENT (and the homedir) are
# VALID — the key lists inside that homedir — the existing keyring is REUSED:
# no new key, nothing existing touched. When the .env lacks valid GPG values
# (bootstrap init does not create GPG material), the keypair is generated
# here and ONLY the recipient/signing/homedir values are injected into the
# .env afterwards. Without an existing .env: generate as always (render).
GPG_REUSE=0
GPG_INJECT=0
if [[ -n "$ENV_SRC" ]]; then
    _gpg_rec="$(grep -m1 -E '^BACKUP_GPG_RECIPIENT=' "$ENV_SRC" | cut -d= -f2- | tr -d '\r')"
    _gpg_home="$(grep -m1 -E '^BACKUP_GPG_HOME=' "$ENV_SRC" | cut -d= -f2- | tr -d '\r')"
    if [[ -n "$_gpg_rec" && -n "$_gpg_home" ]] \
       && gpg --homedir "${ROOT_PREFIX}${_gpg_home}" --batch --list-keys "$_gpg_rec" >/dev/null 2>&1; then
        GPG_REUSE=1
        GPG_KEYID="$_gpg_rec"
        GPG_HOME="${ROOT_PREFIX}${_gpg_home}"
        step "[secrets] GPG keypair: REUSING the existing keyring (nothing generated, nothing touched)"
        sub "key ${GPG_KEYID} · homedir ${_gpg_home} (from the existing .env — verified listable)"
    fi
fi
if (( ! GPG_REUSE )); then
    step "[secrets] dedicated backup GPG keypair (batch, %no-protection, homedir 700)"
    GPG_HOME="$TARGET/backup-keys"
    mkdir -p "$GPG_HOME"
    chmod 700 "$GPG_HOME"
    KEYPARAMS="%no-protection
Key-Type: RSA
Key-Length: ${GPG_KEY_BITS}
Subkey-Type: RSA
Subkey-Length: ${GPG_KEY_BITS}
Name-Real: ShopBot Backup ${DEPLOYMENT_ID}
Name-Email: backup@${DEPLOYMENT_ID}.invalid
Expire-Date: 0
%commit"
    printf '%s\n' "$KEYPARAMS" | gpg --homedir "$GPG_HOME" --batch --gen-key - 2>/dev/null \
        || fail "gpg-keygen" "GPG batch keypair generation failed"
    GPG_KEYID="$(gpg --homedir "$GPG_HOME" --batch --list-keys --with-colons 2>/dev/null \
        | awk -F: '/^pub/{print $5; exit}')"
    [[ -n "$GPG_KEYID" ]] || fail "gpg-keygen" "could not read the generated key id"
    # G0fix: GnuPG 2.4.4 كجذر قد يترك setgid (2700) على homedir بعد genkey (تقرير
    # G0 الحي على Ubuntu 24.04). نُطبّع إلى 700 قبل الفحص الصارم أدناه — دون أي
    # تخفيف للفحص. ملاحظة جوهرية: chmod 700 الرقمي لا يُسقط setgid على الأدلة في
    # GNU coreutils (تحقّق تجريبي: يبقى 2700)؛ لذا نُتبعه بـ g-s ليسلب setgid فعلياً.
    chmod 700 "$GPG_HOME" && chmod g-s "$GPG_HOME"
    [[ "$(stat -c %a "$GPG_HOME")" == "700" ]] || fail "gpg-keygen" "GPG homedir perms are $(stat -c %a "$GPG_HOME"), expected 700"
    gpg --homedir "$GPG_HOME" --armor --export "$GPG_KEYID" > "$TARGET/backup_public_key.asc" 2>/dev/null \
        || fail "gpg-keygen" "public key export failed"
    sub "GPG key ${GPG_KEYID} · homedir 700 · public half exported to backup_public_key.asc"
    # [phase-1.T1.2] generated for an existing .env → the recipient/signing/
    # homedir values are injected into THAT .env (and nothing else).
    [[ -n "$ENV_SRC" ]] && GPG_INJECT=1
fi

# ══ [env] .env: existing (bootstrap init) used AS-IS, else fresh render ═══
ENV_DST="$TARGET/.env"
# [phase-1.T1.2] read one KEY=VALUE from the deployed .env (first match,
# CR-stripped; values are never echoed)
env_val() { grep -m1 -E "^$1=" "$ENV_DST" | cut -d= -f2- | tr -d '\r'; }
# [phase-1.T1.2] force a deployment-owned NON-secret flag (never a secret):
# set-or-append — bootstrap renders .env.example's development defaults, the
# bot must boot production on the VPS.
env_force() { # <KEY> <VALUE>
    if grep -qE "^$1=" "$ENV_DST"; then
        sed -i "s|^$1=.*|$1=$2|" "$ENV_DST"
    else
        printf '%s=%s\n' "$1" "$2" >> "$ENV_DST"
    fi
}

if [[ -n "$ENV_SRC" ]]; then
    # ── [phase-1.T1.2] existing .env — no secret replaced, none regenerated ──
    step "[env] existing .env (bootstrap init) — used AS-IS (chmod 600 + chown only)"
    if [[ "$(cd "$(dirname "$ENV_SRC")" && pwd)" != "$(cd "$TARGET" && pwd)" ]]; then
        install -m 600 "$ENV_SRC" "$ENV_DST" || fail "env-install" "could not stage the existing .env into $ENV_DST"
    fi
    chmod 600 "$ENV_DST"
    chown "$DEPLOY_USER:$DEPLOY_USER" "$ENV_DST" || true
    echo "استُخدم .env الموجود (bootstrap init)"
    if (( GPG_INJECT )); then
        # ONLY the three GPG wiring values — nothing else is written.
        sed -i "s|^BACKUP_GPG_RECIPIENT=.*|BACKUP_GPG_RECIPIENT=${GPG_KEYID}|" "$ENV_DST"
        sed -i "s|^BACKUP_SIGNING_KEYID=.*|BACKUP_SIGNING_KEYID=${GPG_KEYID}|" "$ENV_DST"
        sed -i "s|^BACKUP_GPG_HOME=.*|BACKUP_GPG_HOME=${TARGET_BASE}/${DEPLOYMENT_ID}/backup-keys|" "$ENV_DST"
        sub "GPG key ${GPG_KEYID} generated + wired into the existing .env (recipient/signing/homedir ONLY)"
    fi
    env_force APP_ENV production
    env_force ENVIRONMENT production
    env_force DEBUG false
    if [[ -n "$CLOUD_AK$CLOUD_SK$CLOUD_EP$CLOUD_BUCKET" ]]; then
        sub "--cloud-* flags present but IGNORED — the existing .env's cloud config (bootstrap init) wins"
    fi
    # [PHASE_2 / P2.1] same precedence for the central coordinates: the
    # existing .env owns them; flags are ignored with a note (the card says
    # what the .env actually carries).
    if [[ -n "$CENTRAL_EP$CENTRAL_AK$CENTRAL_SK$CENTRAL_BUCKET" ]]; then
        sub "--central-* flags present but IGNORED — the existing .env's central config wins"
    fi
    CLOUD_ENABLED_VAL="$(env_val BACKUP_CLOUD_ENABLED)"
    # [PHASE_2 / P2.1] central: the existing .env owns the coordinates; an
    # absent/empty value is a plain deferral (the card says which).
    # `|| true` is LOAD-BEARING: the kit runs set -euo pipefail and env_val's
    # grep|cut|tr pipeline returns 1 under pipefail when the key is absent
    # (a pre-PHASE_2 bootstrap-init .env has no BACKUP_CENTRAL_* at all) —
    # without it the kit dies silently mid-[env] (harness existing_env_*).
    CENTRAL_ENABLED_VAL="$(env_val BACKUP_CENTRAL_ENABLED || true)"
    [[ -z "$CENTRAL_ENABLED_VAL" ]] && CENTRAL_ENABLED_VAL="false"
    # [phase-1.T1.2] operational values come from the .env (never echoed)
    POSTGRES_USER_VAL="$(env_val POSTGRES_USER)"
    POSTGRES_DB_VAL="$(env_val POSTGRES_DB)"
    HEALTH_API_KEY_VAL="$(env_val HEALTH_API_KEY)"
    PG_MONITOR_PASSWORD_VAL="$(env_val PG_MONITOR_PASSWORD)"
else
    step "[env] rendering .env (chmod 600)"
    CLOUD_ENABLED_VAL="false"
    if [[ -n "$CLOUD_AK" && -n "$CLOUD_SK" && -n "$CLOUD_EP" && -n "$CLOUD_BUCKET" ]]; then
        CLOUD_ENABLED_VAL="true"
    fi
    # [PHASE_2 / P2.1] central enabled iff ALL FOUR --central-* flags were
    # given (preflight already refused a partial set).
    CENTRAL_ENABLED_VAL="false"
    if [[ -n "$CENTRAL_EP" && -n "$CENTRAL_AK" && -n "$CENTRAL_SK" && -n "$CENTRAL_BUCKET" ]]; then
        CENTRAL_ENABLED_VAL="true"
    fi
    declare -A RENDER=(
    [BOT_TOKEN]="$BOT_TOKEN_PLACEHOLDER"
    [ADMIN_IDS]="$ADMIN_IDS"
    [APP_ENV]="production" [ENVIRONMENT]="production" [DEBUG]="false" [DEFAULT_LANGUAGE]="ar"
    [DEPLOYMENT_ID]="$DEPLOYMENT_ID" [CUSTOMER_LABEL]="$CUSTOMER_LABEL"
    [POSTGRES_USER]="$POSTGRES_USER_VAL" [POSTGRES_PASSWORD]="$POSTGRES_PASSWORD_VAL"
    [POSTGRES_DB]="$POSTGRES_DB_VAL" [POSTGRES_HOST]="db2" [POSTGRES_PORT]="5432"
    [POSTGRES_CONTAINER]="telegram_shop_db2"
    [REDIS_HOST]="redis2" [REDIS_PASSWORD]="$REDIS_PASSWORD_VAL"
    [LOG_CHANNEL_ID]="$LOG_CHANNEL_ID" [ADMIN_REPORT_CHANNEL_ID]="$REPORT_CHANNEL_ID"
    [ENCRYPTION_KEY]="$FERNET_1" [ENCRYPTION_KEYS]="$FERNET_1,$FERNET_2"
    [HEALTH_API_KEY]="$HEALTH_API_KEY_VAL"
    [WEBHOOK_SECRET]="$WEBHOOK_SECRET_VAL"
    [BACKUP_GPG_RECIPIENT]="$GPG_KEYID" [BACKUP_SIGNING_KEYID]="$GPG_KEYID"
    [BACKUP_GPG_HOME]="${TARGET_BASE}/${DEPLOYMENT_ID}/backup-keys"
    [DRILL_DB]="shopbot_drill" [BACKUP_REDIS_ENABLED]="true"
    [PG_MONITOR_USER]="bot_monitor" [PG_MONITOR_PASSWORD]="$PG_MONITOR_PASSWORD_VAL"
    [GRAFANA_PASSWORD]="$GRAFANA_PASSWORD_VAL"
    [BACKUP_CLOUD_ENABLED]="$CLOUD_ENABLED_VAL" [BACKUP_CLOUD_REMOTE]="offsite"
    # [phase-2.T2.3] isolation rule: the rendered path ALWAYS carries the
    # deployment-id segment — on a central multi-customer server the
    # per-customer prefix policy (shopbot-backups/<deployment>/* only)
    # would REFUSE a shared path outright. An explicit --cloud-path wins
    # verbatim (the operator owns custom layouts).
    [BACKUP_CLOUD_PATH]="${CLOUD_PATH_OVERRIDE:-offsite:${CLOUD_BUCKET:-shopbot-backups}/${DEPLOYMENT_ID}/backups}"
    [RCLONE_CONFIG_OFFSITE_TYPE]="s3"
    [RCLONE_CONFIG_OFFSITE_PROVIDER]="${CLOUD_PROVIDER}"
    [RCLONE_CONFIG_OFFSITE_ACCESS_KEY_ID]="${CLOUD_AK}"
    [RCLONE_CONFIG_OFFSITE_SECRET_ACCESS_KEY]="${CLOUD_SK}"
    [RCLONE_CONFIG_OFFSITE_ENDPOINT]="${CLOUD_EP}"
    [RCLONE_CONFIG_OFFSITE_REGION]="${CLOUD_REGION}"
    # [PHASE_2 / P2.1] the central remote — same env-only pattern (R-C3).
    # The replication/vault path is ALWAYS scoped by ${DEPLOYMENT_ID}
    # (isolation by construction; the per-deployment central access key is
    # prefix-scoped and would refuse a shared path).
    [BACKUP_CENTRAL_ENABLED]="$CENTRAL_ENABLED_VAL"
    [BACKUP_CENTRAL_REMOTE]="central"
    [BACKUP_CENTRAL_BUCKET]="${CENTRAL_BUCKET:-shopbot-central}"
    [BACKUP_CENTRAL_RETENTION_DAYS]="30"
    [RCLONE_CONFIG_CENTRAL_TYPE]="s3"
    [RCLONE_CONFIG_CENTRAL_PROVIDER]="Minio"
    [RCLONE_CONFIG_CENTRAL_ACCESS_KEY_ID]="${CENTRAL_AK}"
    [RCLONE_CONFIG_CENTRAL_SECRET_ACCESS_KEY]="${CENTRAL_SK}"
    [RCLONE_CONFIG_CENTRAL_ENDPOINT]="${CENTRAL_EP}"
    [RCLONE_CONFIG_CENTRAL_REGION]="${CENTRAL_REGION}"
)
ENV_DST="$TARGET/.env"
while IFS= read -r line || [[ -n "$line" ]]; do
    key="${line%%=*}"
    if [[ "$line" =~ ^[A-Za-z_][A-Za-z0-9_]*= ]] && [[ -n "${RENDER[$key]:-}" ]]; then
        printf '%s=%s\n' "$key" "${RENDER[$key]}"
    else
        printf '%s\n' "$line"
    fi
done < "$TARGET/.env.example" > "$ENV_DST"
chmod 600 "$ENV_DST"
chown "$DEPLOY_USER:$DEPLOY_USER" "$ENV_DST"
fi

step "[env] sanity gates (600 + critical keys)"
[[ "$(stat -c %a "$ENV_DST")" == "600" ]] || fail "env-sanity" ".env perms are $(stat -c %a "$ENV_DST"), expected 600"
for k in POSTGRES_PASSWORD GRAFANA_PASSWORD HEALTH_API_KEY PG_MONITOR_PASSWORD \
         ENCRYPTION_KEYS BACKUP_GPG_RECIPIENT BACKUP_SIGNING_KEYID BACKUP_GPG_HOME \
         LOG_CHANNEL_ID DEPLOYMENT_ID ADMIN_IDS; do
    grep -qE "^${k}=..+" "$ENV_DST" || fail "env-sanity" "critical key missing or empty: $k"
done
grep -qE "^REDIS_PASSWORD=..+" "$ENV_DST" || fail "env-sanity" "REDIS_PASSWORD missing"
# [phase-1.T1.3] DRILL_DB: non-empty and NEVER the production DB (the drill
# must not restore over production — hard guard R-C2, checked early here so
# the failure is explicit instead of surfacing inside the sidecar).
DRILL_DB_VAL="$(env_val DRILL_DB)"
[[ -n "$DRILL_DB_VAL" ]] || fail "env-sanity" "DRILL_DB missing or empty (expected default: shopbot_drill)"
[[ "$DRILL_DB_VAL" != "$POSTGRES_DB_VAL" ]] \
    || fail "env-sanity" "DRILL_DB (${DRILL_DB_VAL}) equals POSTGRES_DB — the drill would restore over production (R-C2)"
# compose network targets: the stack resolves service names, not localhost
grep -qE '^POSTGRES_HOST=db2$' "$ENV_DST" \
    || fail "env-sanity" "POSTGRES_HOST must be db2 (compose service name) — got '$(env_val POSTGRES_HOST)'"
grep -qE '^REDIS_HOST=redis2$' "$ENV_DST" \
    || fail "env-sanity" "REDIS_HOST must be redis2 (compose service name) — got '$(env_val REDIS_HOST)'"
BOT_REAL=0
if [[ -z "$ENV_SRC" ]]; then
    # fresh render: two FRESH keys + the placeholder token (operator step later)
    grep -qE "^ENCRYPTION_KEYS=[A-Za-z0-9_-]{43}=,[A-Za-z0-9_-]{43}=$" "$ENV_DST" \
        || fail "env-sanity" "ENCRYPTION_KEYS is not two fresh 44-char Fernet keys"
    grep -qE "^BOT_TOKEN=${BOT_TOKEN_PLACEHOLDER}$" "$ENV_DST" \
        || fail "env-sanity" "BOT_TOKEN must be the placeholder until the [OPERATOR] step"
    sub ".env rendered: 600, all critical keys non-empty, fresh Fernet pair"
else
    # [phase-1.T1.2] existing .env: bootstrap init live-verified its token —
    # accept a Fernet key LIST (rotation may carry 1+ keys) and a real token.
    grep -qE "^ENCRYPTION_KEYS=[A-Za-z0-9_-]{43}=(,[A-Za-z0-9_-]{43}=)*$" "$ENV_DST" \
        || fail "env-sanity" "ENCRYPTION_KEYS in the existing .env is not a comma-separated list of 44-char Fernet keys"
    if grep -qE "^BOT_TOKEN=${BOT_TOKEN_PLACEHOLDER}$" "$ENV_DST"; then
        sub "BOT_TOKEN is still the placeholder — the bot stays down (bootstrap.sh init pending)"
    elif grep -qE "^BOT_TOKEN=[0-9]{6,12}:[A-Za-z0-9_-]{30,}$" "$ENV_DST"; then
        BOT_REAL=1
        sub "BOT_TOKEN is a real token (bootstrap init verified it live) — the bot will start with the stack"
    else
        fail "env-sanity" "BOT_TOKEN in the existing .env is neither the placeholder nor a well-formed token (shape: 123456789:AA…)"
    fi
    grep -qE '^ADMIN_IDS=123456789$' "$ENV_DST" \
        && fail "env-sanity" "ADMIN_IDS is the forbidden template default 123456789"
    # the deployment identity in .env must match --deployment-id (the target
    # dir name) — mixing two deployments' configs must fail loudly
    _env_depl_id="$(env_val DEPLOYMENT_ID)"
    [[ "$_env_depl_id" == "$DEPLOYMENT_ID" ]] \
        || fail "env-sanity" "DEPLOYMENT_ID in the existing .env ('${_env_depl_id}') does not match --deployment-id '${DEPLOYMENT_ID}' — refusing to mix configs"
    sub "existing .env verified: 600, all critical keys non-empty (nothing was regenerated)"
fi

# ══ [escrow] [PHASE_2 / P2.4] protected key-escrow export ═══════════════════
# The keypair generated (or reused) above is exported symmetric-encrypted
# (AES256) by ops/cloud/key_escrow.sh to the host escrow copy + the central
# vault (when --central-* configured). The passphrase is generated HERE and
# printed ONCE on the card below — a deliberate one-time exception to the
# "values never echoed" rule (R11): without printing it once, the operator
# cannot save it off-server, and an unprintable escrow is no escrow. It is
# never written to any file. Central enabled + failed vault upload = the
# provisioning FAILS (fail-closed — a broken central config must surface now,
# not at G1); central deferred = host copy only, green.
step "[escrow] key escrow export (host copy + central vault when configured)"
ESCROW_SCRIPT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/cloud/key_escrow.sh"
[[ -f "$ESCROW_SCRIPT" ]] || fail "escrow" "ops/cloud/key_escrow.sh not found next to the kit (${ESCROW_SCRIPT}) — run this script from the unpacked release tree"
ESCROW_PASS="$(openssl rand -base64 24 2>/dev/null)" \
    || fail "escrow" "escrow passphrase generation failed (openssl rand)"
ESCROW_RC=0
ESCROW_PASSPHRASE="$ESCROW_PASS" \
KEY_ESCROW_HINT="${ROOT_PREFIX}/root/key-escrow/backup-key-${DEPLOYMENT_ID}.gpg" \
PROVISION_ROOT="$ROOT_PREFIX" \
OPS_ENV="$ENV_DST" bash "$ESCROW_SCRIPT" || ESCROW_RC=$?
if (( ESCROW_RC != 0 )); then
    fail "escrow" "key escrow export failed (key_escrow.sh exit ${ESCROW_RC}) — without an escrow copy the deployment's backups are unrestoreable if this server is lost (G1 impossible)"
fi
if [[ "$CENTRAL_ENABLED_VAL" == "true" ]]; then
    ESCROW_CARD_STATUS="✓ host copy + central vault (bucket ${CENTRAL_BUCKET})"
else
    ESCROW_CARD_STATUS="✓ host copy /root/key-escrow/backup-key-${DEPLOYMENT_ID}.gpg (central deferred — upload the vault later with ops/cloud/key_escrow.sh)"
fi
sub "escrow exported; passphrase printed ONCE on the card below"

# ══ [monitoring] G0fix6: render scrape auth into prometheus.yml ═════════════
# VULN-6.13: the bot's /metrics requires HEALTH_API_KEY, but pinned
# prom/prometheus:v2.54.0 cannot send custom scrape headers (http_headers
# arrived only in 3.x) — it authenticates with standard Bearer, which
# monitoring/health.py accepts for the same key. The kit ships a
# __HEALTH_API_KEY__ placeholder; substitute the real key BEFORE the
# monitoring stack starts. File stays world-readable on purpose: the
# prometheus container runs as nobody and must read it (secrets live in
# the 600 .env; dir-level perms gate access).
step "[monitoring] render HEALTH_API_KEY into prometheus.yml (G0fix6)"
PROM_CFG="$TARGET/monitoring/prometheus.yml"
[[ -f "$PROM_CFG" ]] || fail "prometheus-render" "missing $PROM_CFG (archive layout unexpected)"
[[ -n "${HEALTH_API_KEY_VAL:-}" ]] || fail "prometheus-render" "HEALTH_API_KEY_VAL unset — cannot render scrape auth"
sed -i "s|__HEALTH_API_KEY__|${HEALTH_API_KEY_VAL}|g" "$PROM_CFG"
if grep -q '__HEALTH_API_KEY__' "$PROM_CFG"; then
    fail "prometheus-render" "placeholder survived sed — refusing to continue"
fi
if ! grep -q '^    authorization:' "$PROM_CFG"; then
    fail "prometheus-render" "authorization block missing from telegram_bot job"
fi
sub "prometheus.yml scrape auth rendered (bearer; placeholder consumed)"

# ══ [compose] the stack — bot INCLUDED only with a real token [T1.2] ═════
cd "$TARGET"
# [phase-1.T1.2] with the placeholder token (fresh render / init pending)
# the bot stays down — first up excludes it exactly as before. With a REAL
# token from bootstrap init the bot joins the SAME up command (no pending
# handover step).
if (( ! BOT_REAL )); then
    step "[compose] building + starting the infrastructure stack (bot deliberately excluded — placeholder token)"
    docker compose up -d --build db2 redis2 backup node-exporter prometheus grafana \
        || fail "compose-up" "docker compose up (infrastructure) failed — see the compose output above"
else
    step "[compose] building + starting the full stack (bot included — real token from bootstrap init)"
    docker compose up -d --build db2 redis2 backup node-exporter prometheus grafana bot \
        || fail "compose-up" "docker compose up (full stack) failed — see the compose output above"
fi
DB_READY=""
for _ in $(seq 1 60); do
    if docker compose exec -T db2 pg_isready -U "$POSTGRES_USER_VAL" -d "$POSTGRES_DB_VAL" >/dev/null 2>&1; then
        DB_READY=1; break
    fi
    sleep 2
done
[[ -n "$DB_READY" ]] || fail "compose-health" "db2 did not become ready within 120 s (docker compose logs db2)"

step "[compose] handing the GPG keyring to the sidecar user (runbook §backup-gpg-keys step 5)"
SIDECAR_ID="$(docker compose exec -T backup id | grep -oE 'uid=[0-9]+\(.*\) gid=[0-9]+' | head -1 || true)"
SIDECAR_UID="$(printf '%s' "$SIDECAR_ID" | grep -oE 'uid=[0-9]+' | grep -oE '[0-9]+' || true)"
SIDECAR_GID="$(printf '%s' "$SIDECAR_ID" | grep -oE 'gid=[0-9]+' | grep -oE '[0-9]+' || true)"
if [[ -z "$SIDECAR_UID" || -z "$SIDECAR_GID" ]]; then
    fail "compose-health" "could not discover the sidecar uid (docker compose exec -T backup id)"
fi
chown -R "$SIDECAR_UID:$SIDECAR_GID" "$GPG_HOME"
chmod 700 "$GPG_HOME"
docker compose restart backup >/dev/null 2>&1 || true
sub "keyring chown ${SIDECAR_UID}:${SIDECAR_GID} + sidecar restarted"

# ══ [db] schema + migrations + monitor role ═════════════════════════════════
step "[db] ops/db/db_setup.sh (init_db + migrate up — the one-shot bot image builds here)"
( bash -c "$DB_SETUP_CMD" ) || fail "db-setup" "db_setup.sh failed"
sub "14 ORM tables + migrations 0001-0004 applied"

step "[db] pg_monitor role (pg_monitor ONLY — R-D1)"
docker compose exec -T db2 psql -U "$POSTGRES_USER_VAL" -d "$POSTGRES_DB_VAL" -v ON_ERROR_STOP=1 -c \
    "DO \$\$ BEGIN
       IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bot_monitor') THEN
         CREATE ROLE bot_monitor LOGIN PASSWORD '${PG_MONITOR_PASSWORD_VAL}';
       END IF;
     END \$\$;" >/dev/null 2>&1 || fail "monitor-role" "CREATE ROLE bot_monitor failed"
docker compose exec -T db2 psql -U "$POSTGRES_USER_VAL" -d "$POSTGRES_DB_VAL" -v ON_ERROR_STOP=1 -c \
    "GRANT pg_monitor TO bot_monitor;" >/dev/null 2>&1 || fail "monitor-role" "GRANT pg_monitor failed"
sub "bot_monitor: pg_monitor only — no application rows, no writes"

step "[db] migrate.py verify (drift gate)"
( bash -c "$MIGRATE_VERIFY_CMD" ) || fail "migrate-verify" "migrate.py verify did NOT pass"
sub "migrations verified (0004 applied as a no-op on a fresh install → Phase H path N)"

step "[compose] postgres-exporter (needs the role above to connect)"
docker compose up -d postgres-exporter >/dev/null 2>&1 \
    || fail "compose-up" "postgres-exporter failed to start"

# ══ [final-health] probes via docker exec ═══════════════════════════════════
step "[health] final probes (docker exec / inspect)"
docker compose exec -T db2 pg_isready -U "$POSTGRES_USER_VAL" -d "$POSTGRES_DB_VAL" >/dev/null 2>&1 \
    || fail "final-health" "db2 pg_isready failed at the final probe"
# [G0fix5] final-health: poll up to 120s instead of a single instant check —
# after the GPG keyring handover restart, the first probe arrives at ~30s.
BACKUP_HEALTH="unknown"
for _attempt in $(seq 1 12); do
    BACKUP_HEALTH="$(docker inspect --format '{{.State.Health.Status}}' telegram_shop_backup 2>/dev/null || echo unknown)"
    if [[ "$BACKUP_HEALTH" == "healthy" ]]; then break; fi
    sleep 10
done
[[ "$BACKUP_HEALTH" == "healthy" ]] || fail "final-health" "backup sidecar health is '$BACKUP_HEALTH' after waiting up to 120s (docker compose logs backup)"
UP_SERVICES="$(docker compose ps --services --filter status=running 2>/dev/null | wc -l)"
# [phase-1.T1.2] the expected count is dynamic: 8 with the bot (real token
# from bootstrap init), 7 without it (placeholder — operator step pending).
if (( BOT_REAL )); then
    [[ "${UP_SERVICES:-0}" -ge 8 ]] \
        || fail "final-health" "only ${UP_SERVICES} services running (expected 8 — the bot was started with the stack because .env carries a real token)"
else
    [[ "${UP_SERVICES:-0}" -ge 7 ]] \
        || fail "final-health" "only ${UP_SERVICES} infrastructure services running (expected 7; the bot is intentionally pending — placeholder token, see the card)"
fi

# ══ [first-drill] أول دريل استعادة — شرط تسليم، لا تثبيت نصفي [phase-1.T1.3]
# Runs INSIDE the backup sidecar via the same exec pattern as
# bringup/verify_bringup.sh check 15 (docker compose exec -T backup
# /ops/backup/restore_drill.sh). Success = the card carries a green first-
# drill line and drill_state.json exists from minute one (completing the
# DRILL_FIRST_DEPLOYMENT_GRACE_HOURS=48 watchdog grace). Failure = the whole
# provisioning aborts — a deployment whose backups cannot be restored is
# NEVER called ready.
step "[first-drill] first restore drill inside the backup sidecar (delivery condition)"
if ! docker compose exec -T backup /ops/backup/restore_drill.sh; then
    fail "first-drill" "restore_drill.sh failed inside the backup sidecar — the deployment is NOT ready (docker compose logs backup / drill_state.json)"
fi
sub "first drill green — drill_state.json exists from minute one (complements the DRILL_FIRST_DEPLOYMENT_GRACE_HOURS=48 watchdog grace)"

# ══ [card] summary + [OPERATOR] to-dos ══════════════════════════════════════
echo ""
echo "══════════════════════════════════════════════════════════════════"
echo "  DEPLOYMENT CARD — ${DEPLOYMENT_ID}"
echo "══════════════════════════════════════════════════════════════════"
echo "  customer label   : ${CUSTOMER_LABEL:-(none)}"
echo "  target directory : ${TARGET}"
echo "  deployment user  : ${DEPLOY_USER} (sudo: docker compose only)"
if (( DOCKER_PIN_APPLIED )); then
    echo "  docker pin       : ${DOCKER_CE_VERSION} (apt-mark held)"
else
    echo "  docker           : preexisting $(docker --version 2>/dev/null || echo functional) — pin not applied (install skipped)"
fi
# [phase-1.T1.2] the GPG line is honest about reuse vs generation
if (( GPG_REUSE )); then
    echo "  GPG backup key   : ${GPG_KEYID} (EXISTING keyring reused — nothing generated, nothing touched)"
else
    echo "  GPG backup key   : ${GPG_KEYID} (homedir 700, batch/no-passphrase)"
fi
# [PHASE_2 / P2.4] the escrow status + the ONE-TIME passphrase
if [[ "$CENTRAL_ENABLED_VAL" == "true" ]]; then
    echo "  key escrow       : ✓ host copy /root/key-escrow/backup-key-${DEPLOYMENT_ID}.gpg + central vault (bucket ${CENTRAL_BUCKET})"
else
    echo "  key escrow       : ✓ host copy /root/key-escrow/backup-key-${DEPLOYMENT_ID}.gpg (central deferred — ops/cloud/key_escrow.sh uploads the vault later)"
fi
echo "  escrow passphrase: ${ESCROW_PASS}   ← printed ONCE — store it in your password manager OFF this server NOW"
# [PHASE_2 / P2.1] the central-server status line
if [[ "$CENTRAL_ENABLED_VAL" == "true" ]]; then
    echo "  central server   : ${CENTRAL_BUCKET} — hourly replication + key vault ON (doctor [11/12] verifies the escrow)"
else
    echo "  central server   : DEFERRED (no --central-* flags) — G1 needs it: build it"
    echo "     (docs/runbooks/offsite-cloud.md §10), then set BACKUP_CENTRAL_* +"
    echo "     RCLONE_CONFIG_CENTRAL_* in ${TARGET}/.env and re-run ops/cloud/key_escrow.sh"
fi
# [phase-1.T1.2] the bot line reflects the token reality in .env
if (( BOT_REAL )); then
    echo "  containers       : ${UP_SERVICES}/8 up — bot UP (real token from bootstrap init)"
else
    echo "  containers       : ${UP_SERVICES}/8 up — bot PENDING (placeholder token — bootstrap.sh init pending)"
fi
echo "  database         : ${POSTGRES_DB_VAL} ready · migrations verified"
# [phase-1.T1.3] the first drill is a delivery condition — always green here
# (a failure aborted the whole provisioning before the card was printed).
echo "  first drill      : ✓ green — drill_state.json from minute one (DRILL_FIRST_DEPLOYMENT_GRACE_HOURS=48 grace complements it)"
if [[ -z "$ENV_SRC" ]]; then
    echo "  secrets generated (fresh on this host — values never printed):"
    printf '    %-22s %s\n' "POSTGRES_PASSWORD" "48 hex chars" \
                            "REDIS_PASSWORD" "48 hex chars" \
                            "GRAFANA_PASSWORD" "40 hex chars" \
                            "HEALTH_API_KEY" "64 hex chars" \
                            "PG_MONITOR_PASSWORD" "48 hex chars" \
                            "WEBHOOK_SECRET" "64 hex chars" \
                            "ENCRYPTION_KEYS" "2 × 44-char Fernet keys"
else
    echo "  secrets          : existing .env (bootstrap init) used AS-IS — nothing regenerated (values never printed)"
fi
echo ""
# [phase-1.T1.2] the to-dos are conditional: with a real token the bot is
# already up (verification hints only); with the placeholder the card keeps
# calling for bootstrap.sh init / the BotFather step as before.
if (( BOT_REAL )); then
    echo "  ── [OPERATOR] verify (the bot is already up) ────────────────────"
    echo "  1. Token sanity (never echoed):"
    echo "       cd ${TARGET} && set -a && source .env && set +a \\"
    echo "         && curl -s \"https://api.telegram.org/bot\${BOT_TOKEN}/getMe\" | head -c 200"
    echo "  2. Health probe (via docker exec — port 8080 is not published):"
    echo "       docker exec telegram_shop_bot python -c \"import urllib.request as u; print(u.urlopen('http://127.0.0.1:8080/health', timeout=5).status)\""
    echo "  3. Full state:  docker compose ps   (8 services, db2/redis2/backup/bot healthy)"
else
    echo "  ── [OPERATOR] to-dos BEFORE the bot goes live ──────────────────"
    echo "  1. Run the unified setup interview (live-verifies token + channels):"
    echo "       bash bootstrap.sh init"
    echo "     (or create a FRESH BotFather token for THIS deployment"
    echo "      /newbot — never reuse a token from any earlier era; the"
    echo "      phase-9 leak advisory is closed by fresh secrets:"
    echo "      docs/history/SECURITY_ROTATION_Advisory.md)."
    echo "     Then edit ${TARGET}/.env and set BOT_TOKEN=<new token>,"
    echo "     and verify it never appears in any log:"
    echo "       cd ${TARGET} && set -a && source .env && set +a \\"
    echo "         && curl -s \"https://api.telegram.org/bot\${BOT_TOKEN}/getMe\" | head -c 200"
    echo "  2. Start the bot:"
    echo "       cd ${TARGET} && docker compose up -d bot   # (or: docker compose restart bot)"
    echo "     then the /health probe (via docker exec — port 8080 is not published):"
    echo "       docker exec telegram_shop_bot python -c \"import urllib.request as u; print(u.urlopen('http://127.0.0.1:8080/health', timeout=5).status)\""
fi
# [phase-1.T1.2] the optional cloud to-do — item 3 with the placeholder flow,
# item 4 when the bot is already up (its verify list has 3 items).
if [[ "$CLOUD_ENABLED_VAL" != "true" ]]; then
    _cloud_todo_n=3
    (( BOT_REAL )) && _cloud_todo_n=4
    echo "  ${_cloud_todo_n}. Cloud off-site is DISABLED (not configured${ENV_SRC:+ in the existing .env}${ENV_SRC:- via --cloud-* flags})."
    echo "     Backups go to Telegram ONLY (the documented gap: 50 MB ceiling,"
    echo "     no authoritative off-site copy). Enable it per"
    echo "     docs/runbooks/offsite-cloud.md (or re-run bootstrap.sh init with"
    echo "     cloud enabled), then set in ${TARGET}/.env:"
    echo "       RCLONE_CONFIG_OFFSITE_ACCESS_KEY_ID / SECRET / ENDPOINT"
    echo "       BACKUP_CLOUD_ENABLED=true"
    echo "     and:  docker compose up -d --force-recreate backup"
fi
echo ""
echo "  next steps (bringup/OPERATOR_RUNBOOK.md): the 18 checks, the"
echo "  smoke-purchase E2E with SQL evidence, and the 24 h soak."
echo "  rollback of this whole deployment: ops/provision/ROLLBACK.sh"
echo "══════════════════════════════════════════════════════════════════"
if (( BOT_REAL )); then
    echo "DEPLOYMENT READY (full): ${DEPLOYMENT_ID} — ${UP_SERVICES}/8 containers (bot up), DB verified, first drill green"
else
    echo "DEPLOYMENT READY (infra): ${DEPLOYMENT_ID} — ${UP_SERVICES}/8 containers, DB verified, first drill green, [OPERATOR] to-dos pending"
fi
