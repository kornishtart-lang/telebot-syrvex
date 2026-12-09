#!/usr/bin/env bash
# ops/provision/harness/run_harness.sh — [V4 Phase G / PLAN_V4 §Step G.1]
# ============================================================================
# The agent-side provisioning harness (gate G-1): runs the REAL
# ops/provision/new_deployment.sh and ops/provision/ROLLBACK.sh against the
# stub bin/ (fake docker/apt/systemctl/useradd/… — REAL gpg, REAL unzip,
# REAL verify_release.sh) in:
#
#   1. CLEAN sandboxes (install path + already-installed shortcut) → the kit
#      must exit 0 with the DEPLOYMENT READY card, a 600-perms .env holding
#      fresh 44-char Fernet keys + placeholder token, a 700-perms GPG
#      keyring, a 440 sudoers drop-in — and NO secret value in the log.
#   2. one sandbox per PLANTED FAILURE → the kit must exit non-zero at
#      exactly the expected PROVISION step (R-G/R-F3 discipline: a green
#      run that swallowed an expected failure is a blocker).
#   3. ROLLBACK.sh: clean down / typed-confirm purge / verified restore /
#      refusal outside a deployment dir.
#
# Usage: bash ops/provision/harness/run_harness.sh
# The pytest wrapper (ops/tests/test_phase_g_provision.py) invokes this.
# ============================================================================
set -uo pipefail

HARNESS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$HARNESS_DIR/../../.." && pwd)"
HBIN="$HARNESS_DIR/bin"
KIT="$REPO_ROOT/ops/provision/new_deployment.sh"
RB="$REPO_ROOT/ops/provision/ROLLBACK.sh"

DEPID="customer-07"
LOGCH="-1001234567890"
ADMINS="123456789"

# ── sandbox construction ─────────────────────────────────────────────────────
new_sandbox() { # <name>
    local H
    H="$(mktemp -d "${TMPDIR:-/tmp}/g-harness-${1}.XXXXXX")"
    mkdir -p "$H/fakeroot/opt" "$H/fakeroot/etc/sudoers.d" "$H/planted" \
             "$H/scratch/scripts" "$H/out"
    printf 'ID=debian\nVERSION_ID=13\nVERSION_CODENAME=trixie\n' > "$H/fakeroot/etc/os-release"
    cp "$REPO_ROOT/scripts/verify_release.sh" "$H/scratch/scripts/"
    # db_setup / migrate / restore seams (documented harness-only seams)
    cat > "$H/db_setup_stub.sh" <<EOF
#!/usr/bin/env bash
echo "==> [1/4] starting db2 and waiting for readiness (up to 120s)"
echo "    db2 ready"
echo "==> [2/4] init_db (create_all — the untouched boot path, service: bot)"
echo "    tables created"
echo "==> [3/4] migrate.py up (versioned baseline 0001-0004)"
echo "==> [4/4] migrate.py verify (drift gate)"
echo "✓ database ready: 14 ORM tables + baseline migrations applied + drift check clean"
[[ -f "$H/planted/db_setup_fail" ]] && exit 1
exit 0
EOF
    cat > "$H/migrate_stub.sh" <<EOF
#!/usr/bin/env bash
echo "schema_migrations | applied (harness stub)"
[[ -f "$H/planted/migrate_fail" ]] && exit 1
exit 0
EOF
    cat > "$H/restore_stub.sh" <<EOF
#!/usr/bin/env bash
echo "==> signature verified BEFORE decrypt (harness stub)"
echo "==> restore complete"
touch "$H/.restore-ran"
[[ -f "$H/planted/restore_fail" ]] && exit 1
exit 0
EOF
    chmod +x "$H/db_setup_stub.sh" "$H/migrate_stub.sh" "$H/restore_stub.sh"
    printf '%s\n' "$H"
}

build_release_zip() { # <sandbox> <variant: clean|dirty|missingkey>
    local H="$1" variant="$2" staging
    staging="$(mktemp -d "${TMPDIR:-/tmp}/g-harness-zip.XXXXXX")"
    mkdir -p "$staging/scripts" "$staging/ops/db" "$staging/ops/provision" "$staging/ops/cloud"
    cp "$REPO_ROOT/docker-compose.yml" "$staging/"
    if [[ "$variant" == "missingkey" ]]; then
        grep -v '^GRAFANA_PASSWORD=' "$REPO_ROOT/.env.example" > "$staging/.env.example"
    else
        cp "$REPO_ROOT/.env.example" "$staging/"
    fi
    cp "$REPO_ROOT/scripts/verify_release.sh" "$staging/scripts/"
    cp "$REPO_ROOT/ops/db/db_setup.sh" "$staging/ops/db/"
    cp "$KIT" "$staging/ops/provision/"
    cp "$RB" "$staging/ops/provision/"
    # [PHASE_2 / G0fix7 lesson] the cloud layer ships in the release zip
    # alongside the kit: the real make_release.sh ships ops/ whole, and the
    # kit's [escrow] step depends on ops/cloud/key_escrow.sh being there.
    # central_sync.sh + cloud_sync.sh are staged for parity with the real
    # archive layout (the sidecar mounts ./ops:/ops from the unpacked tree).
    cp "$REPO_ROOT/ops/cloud/cloud_sync.sh" "$staging/ops/cloud/"
    cp "$REPO_ROOT/ops/cloud/central_sync.sh" "$staging/ops/cloud/"
    cp "$REPO_ROOT/ops/cloud/key_escrow.sh" "$staging/ops/cloud/"
    # [G0fix6] the kit renders __HEALTH_API_KEY__ into monitoring/prometheus.yml
    # before the stack starts (and rule_files references prometheus-rules.yml).
    # A real release ships both monitoring config files; without them the kit
    # trips at prometheus-render on every case that reaches the monitoring step.
    mkdir -p "$staging/monitoring"
    cp "$REPO_ROOT/monitoring/prometheus.yml" "$staging/monitoring/"
    cp "$REPO_ROOT/monitoring/prometheus-rules.yml" "$staging/monitoring/"
    if [[ "$variant" == "dirty" ]]; then
        printf 'BOT_TOKEN=123456:FAKE-LEAKED-VALUE\n' > "$staging/.env"
    fi
    ( cd "$staging" && zip -qr "$H/release.zip" . ) >/dev/null
    rm -rf "$staging"
}

# ── [phase-1.T1.2] the pre-made "bootstrap init" .env ─────────────────────
# Synthetic content: a shape-valid BOT_TOKEN generated at runtime (the harness
# never calls Telegram), generated secrets, .env.example's development defaults
# (the kit must normalize APP_ENV/ENVIRONMENT/DEBUG to production), and NO
# GPG values (bootstrap init does not create GPG material) unless asked.
make_existing_env() { # <dest> <with_gpg:0|1>
    local dest="$1" with_gpg="$2" f1 f2 bot_token
    bot_token="123456789:$(printf '%36s' '' | tr ' ' 'A')"
    f1="$(python3 -c 'import base64,os;print(base64.urlsafe_b64encode(os.urandom(32)).decode())')"
    f2="$(python3 -c 'import base64,os;print(base64.urlsafe_b64encode(os.urandom(32)).decode())')"
    {
        echo "# .env — كتبه bootstrap.sh (harness planting)"
        echo "BOT_TOKEN=${bot_token}"
        echo "ADMIN_IDS=998877665"
        echo "APP_ENV=development"
        echo "ENVIRONMENT=development"
        echo "DEBUG=false"
        echo "DEFAULT_LANGUAGE=ar"
        echo "DEPLOYMENT_ID=${DEPID}"
        echo "CUSTOMER_LABEL=متجر الهارنس"
        echo "POSTGRES_USER=shopbot"
        echo "POSTGRES_PASSWORD=existing-env-pw-$(openssl rand -hex 12)"
        echo "POSTGRES_DB=shopbot"
        echo "POSTGRES_HOST=db2"
        echo "POSTGRES_PORT=5432"
        echo "POSTGRES_CONTAINER=telegram_shop_db2"
        echo "REDIS_HOST=redis2"
        echo "REDIS_PORT=6379"
        echo "REDIS_DB=0"
        echo "REDIS_PASSWORD=existing-env-redis-$(openssl rand -hex 12)"
        echo "LOG_CHANNEL_ID=${LOGCH}"
        echo "ADMIN_REPORT_CHANNEL_ID=${LOGCH}"
        echo "ENCRYPTION_KEY=${f1}"
        echo "ENCRYPTION_KEYS=${f1},${f2}"
        echo "HEALTH_API_KEY=$(openssl rand -hex 24)"
        if (( with_gpg )); then
            echo "BACKUP_GPG_RECIPIENT=${GPG_REUSE_KEYID}"
            echo "BACKUP_SIGNING_KEYID=${GPG_REUSE_KEYID}"
        else
            echo "BACKUP_GPG_RECIPIENT="
            echo "BACKUP_SIGNING_KEYID="
        fi
        echo "BACKUP_GPG_HOME=/opt/bot/backup-keys"
        echo "DRILL_DB=shopbot_drill"
        echo "BACKUP_REDIS_ENABLED=true"
        echo "BACKUP_CLOUD_ENABLED=false"
        echo "BACKUP_CLOUD_PATH=offsite:shopbot-backups/${DEPID}/backups"
        # [PHASE_2 / P2.1] a post-PHASE_2 bootstrap-init .env carries the
        # central block too (rendered from .env.example); deferred by default.
        echo "BACKUP_CENTRAL_ENABLED=false"
        echo "BACKUP_CENTRAL_REMOTE=central"
        echo "BACKUP_CENTRAL_BUCKET=shopbot-central"
        echo "BACKUP_CENTRAL_RETENTION_DAYS=30"
        echo "PG_MONITOR_USER=bot_monitor"
        echo "PG_MONITOR_PASSWORD=$(openssl rand -hex 16)"
        echo "GRAFANA_PASSWORD=existing-env-grafana-$(openssl rand -hex 10)"
    } > "$dest"
    chmod 600 "$dest"
}

# fingerprint the SECRET lines of a planted/existing .env (sha256, order kept)
fingerprint_env_secrets() { # <env-file>
    grep -E '^(BOT_TOKEN|POSTGRES_PASSWORD|ENCRYPTION_KEYS|REDIS_PASSWORD|GRAFANA_PASSWORD|HEALTH_API_KEY|PG_MONITOR_PASSWORD)=' "$1" \
        | sha256sum | cut -d' ' -f1
}

# [phase-1.T1.2] shared pre-generated keyring for the GPG-reuse case (real
# gpg, generated ONCE per harness run — copying a homedir is fine for the
# kit's --list-keys validity check)
GPG_REUSE_HOME="$(mktemp -d "${TMPDIR:-/tmp}/g-harness-gpg-reuse.XXXXXX")"
printf '%%no-protection\nKey-Type: RSA\nKey-Length: 2048\nName-Real: Harness Reuse Key\nName-Email: reuse@harness.invalid\nExpire-Date: 0\n%%commit\n' \
    | gpg --homedir "$GPG_REUSE_HOME" --batch --gen-key - >/dev/null 2>&1
GPG_REUSE_KEYID="$(gpg --homedir "$GPG_REUSE_HOME" --batch --list-keys --with-colons 2>/dev/null \
    | awk -F: '/^pub/{print $5; exit}')"
[[ -n "$GPG_REUSE_KEYID" ]] || { echo "HARNESS SETUP FAIL: could not pre-generate the reuse keyring"; exit 1; }

# ── kit case runner ──────────────────────────────────────────────────────────
run_kit_case() { # <name> <expect pass|fail> <want_step> <plants...>
    local name="$1" expect="$2" want_step="$3"
    shift 3
    local plants=("$@") H zip_variant="clean" zip_missing="" omit_root_seam=""

    # DIRECTIVES (driver behavior, not planted files): zip_dirty, env_missing_key
    # (zip variant), zip_missing (bogus zip path), not_root (omit the sandbox seam),
    # env_target / env_cwd / env_gpg / env_bad ([phase-1.T1.2] plant a pre-made
    # "bootstrap init" .env — in the TARGET dir, in the staging CWD, with a
    # valid pre-existing keyring, or with an empty critical secret),
    # central ([PHASE_2 / P2.1] pass the four --central-* flags to the kit).
    local real_plants=() p central=0
    for p in "${plants[@]:-}"; do
        [[ -z "$p" ]] && continue
        case "$p" in
            zip_dirty)       zip_variant="dirty" ;;
            env_missing_key) zip_variant="missingkey" ;;
            zip_missing)     zip_missing=1 ;;
            not_root)        omit_root_seam=1 ;;
            central)         central=1 ;;
            *)               real_plants+=("$p") ;;
        esac
    done

    H="$(new_sandbox "$name")"
    for p in "${real_plants[@]:-}"; do
        [[ -n "$p" ]] && touch "$H/planted/$p"
    done
    build_release_zip "$H" "$zip_variant"
    # [phase-1.T1.2] the existing-env directives — plant the bootstrap-init
    # artifact (target dir / staging CWD), remembering the secret fingerprints
    # so post_asserts can prove nothing was regenerated.
    local env_directive=""
    for p in "${plants[@]:-}"; do
        case "$p" in env_target|env_cwd|env_gpg|env_bad) env_directive="$p" ;; esac
    done
    if [[ -n "$env_directive" ]]; then
        local env_dst="" with_gpg=0
        case "$env_directive" in
            env_target|env_bad) env_dst="$H/fakeroot/opt/$DEPID/.env"; mkdir -p "$H/fakeroot/opt/$DEPID" ;;
            env_cwd)            env_dst="$H/scratch/.env" ;;
            env_gpg)            env_dst="$H/fakeroot/opt/$DEPID/.env"; mkdir -p "$H/fakeroot/opt/$DEPID"; with_gpg=1 ;;
        esac
        make_existing_env "$env_dst" "$with_gpg"
        if [[ "$env_directive" == "env_bad" ]]; then
            # an empty critical secret — the sanity gate must refuse it
            sed -i 's|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=|' "$env_dst"
        fi
        if [[ "$env_directive" == "env_gpg" ]]; then
            # a REAL pre-existing keyring at the .env's BACKUP_GPG_HOME
            mkdir -p "$H/fakeroot/opt/bot"
            cp -r "$GPG_REUSE_HOME" "$H/fakeroot/opt/bot/backup-keys"
            chmod 700 "$H/fakeroot/opt/bot/backup-keys"
        fi
        fingerprint_env_secrets "$env_dst" > "$H/env_before.sha256"
    fi
    local ZIPARG="$H/release.zip"
    [[ -n "$zip_missing" ]] && ZIPARG="$H/no-such-release.zip"
    if [[ "$name" == "target_exists" ]]; then
        mkdir -p "$H/fakeroot/opt/$DEPID" && touch "$H/fakeroot/opt/$DEPID/stray"
    fi

    local ROOTENV=( PROVISION_ROOT="$H/fakeroot"
                    PROVISION_DB_SETUP="bash $H/db_setup_stub.sh"
                    PROVISION_MIGRATE_VERIFY="bash $H/migrate_stub.sh" )
    if [[ -n "$omit_root_seam" ]]; then ROOTENV=(); fi

    local extra_flags=()
    if (( central )); then
        extra_flags=(--central-endpoint https://minio.harness.invalid:9000
                     --central-access-key harness-ak
                     --central-secret-key harness-sk
                     --central-bucket shopbot-central)
    fi

    ( cd "$H/scratch" && env -i \
        PATH="$HBIN:/usr/bin:/bin" \
        HOME="$H" HARNESS_ROOT="$H" "${ROOTENV[@]}" \
        bash "$KIT" \
          --deployment-id "$DEPID" \
          --customer-label "متجر الهارنس" \
          --release-zip "$ZIPARG" \
          --admin-ids "$ADMINS" \
          --log-channel-id "$LOGCH" \
          "${extra_flags[@]}" \
        > "$H/out.log" 2>&1 )
    local rc=$?

    # [phase-1.T1.2] the ready line is dynamic: (full) when the bot is up
    local ready_marker="DEPLOYMENT READY (infra): $DEPID"
    case "$env_directive" in
        env_target|env_cwd|env_gpg) ready_marker="DEPLOYMENT READY (full): $DEPID" ;;
    esac

    local verdict="" detail=""
    if [[ "$expect" == "pass" ]]; then
        if [[ "$rc" -eq 0 ]] && grep -qF "$ready_marker" "$H/out.log"; then
            verdict="PASS"
        else
            verdict="FAIL"; detail="expected clean green run, got rc=$rc"
        fi
    else
        local first_fail
        first_fail="$(grep -m1 'PROVISION-FAIL' "$H/out.log" || true)"
        if [[ "$rc" -ne 0 ]] && printf '%s\n' "$first_fail" | grep -qF "PROVISION-FAIL: $want_step"; then
            verdict="PASS"
        else
            verdict="FAIL"
            detail="expected failure at [$want_step] (rc=$rc); first_fail='${first_fail:0:140}'"
        fi
    fi

    # ── post-run asserts (positive locks on the security-critical surface) ──
    if [[ "$verdict" == "PASS" ]]; then
        local aret
        aret="$(post_asserts "$name" "$H")" || { verdict="FAIL"; detail="$aret"; }
    fi

    printf '%s  %-24s %s%s\n' "$verdict" "$name" \
        "$([ "$expect" == pass ] && echo 'clean-run' || echo "fail-at: $want_step")" \
        "$([[ -n "$detail" ]] && printf '  ← %s' "$detail")"
    if [[ "$verdict" == "FAIL" ]]; then
        echo "──── output tail ────"
        tail -25 "$H/out.log" | sed 's/^/    /'
        echo "─────────────────────"
        rm -rf "$H"
        return 1
    fi
    rm -rf "$H"
    return 0
}

post_asserts() { # <case> <sandbox> — returns nonzero + message on violation
    local name="$1" H="$2" envf="$2/fakeroot/opt/$DEPID/.env"
    # [PHASE_2 / P2.4] shared escrow locks — apply to every case that
    # reaches the [escrow] step (all the pass cases below do).
    _escrow_locks() {
        local esc="$H/fakeroot/root/key-escrow/backup-key-$DEPID.gpg"
        [[ -s "$esc" ]] || { echo "host escrow copy missing/empty: $esc"; return 1; }
        # the escrow blob is the SYMMETRIC-encrypted export (binary), never a
        # plaintext armored one (an armored export would start with ----)
        head -c 4 "$esc" | grep -q -- '-----' && { echo "escrow copy looks like a PLAINTEXT armored export (not symmetric-encrypted)"; return 1; }
        # the passphrase is printed EXACTLY once on the card and never lands
        # in the .env (or anywhere else in the sandbox)
        local pass
        pass="$(sed -n 's/^  escrow passphrase: \([^ ]*\).*/\1/p' "$H/out.log" | head -1)"
        [[ -n "$pass" ]] || { echo "the one-time escrow passphrase line missing from the card"; return 1; }
        local n
        n="$(grep -cF "$pass" "$H/out.log" || true)"
        [[ "$n" == "1" ]] || { echo "escrow passphrase appears ${n}× in the log (expected exactly 1)"; return 1; }
        if grep -qF "$pass" "$envf" 2>/dev/null; then
            { echo "escrow passphrase LEAKED into the .env"; return 1; }
        fi
        return 0
    }
    case "$name" in
    clean|clean_preinstalled)
        # 1. .env perms + fresh keys + placeholder token
        [[ "$(stat -c %a "$envf")" == "600" ]] || { echo ".env perms $(stat -c %a "$envf")"; return 1; }
        grep -qE '^ENCRYPTION_KEYS=[A-Za-z0-9_-]{43}=,[A-Za-z0-9_-]{43}=$' "$envf" || { echo "ENCRYPTION_KEYS not a fresh pair"; return 1; }
        grep -q '^BOT_TOKEN=000000:PROVISIONING-PLACEHOLDER' "$envf" || { echo "BOT_TOKEN not the placeholder"; return 1; }
        grep -q '^APP_ENV=production' "$envf" || { echo "APP_ENV not production"; return 1; }
        grep -q "^DEPLOYMENT_ID=$DEPID" "$envf" || { echo "DEPLOYMENT_ID missing"; return 1; }
        grep -q '^BACKUP_CLOUD_ENABLED=false' "$envf" || { echo "cloud should be disabled (no credentials given)"; return 1; }
        # [phase-2.T2.3] isolation: the rendered cloud path carries the
        # deployment-id segment
        grep -q "^BACKUP_CLOUD_PATH=offsite:shopbot-backups/${DEPID}/backups$" "$envf" \
            || { echo "rendered BACKUP_CLOUD_PATH lacks the deployment-id segment"; return 1; }
        # 2. GPG keyring: 700 + real key material + exported public half
        [[ "$(stat -c %a "$H/fakeroot/opt/$DEPID/backup-keys")" == "700" ]] || { echo "backup-keys perms wrong"; return 1; }
        [[ -f "$H/fakeroot/opt/$DEPID/backup-keys/pubring.kbx" ]] || { echo "no pubring.kbx (real gpg keygen)"; return 1; }
        [[ -s "$H/fakeroot/opt/$DEPID/backup_public_key.asc" ]] || { echo "public key export empty"; return 1; }
        grep -q '^BACKUP_GPG_RECIPIENT=[0-9A-F]\{16\}$' "$envf" || { echo "recipient key id not wired"; return 1; }
        # 2b. [G0fix6] prometheus.yml scrape auth rendered (placeholder consumed)
        local prom="$H/fakeroot/opt/$DEPID/monitoring/prometheus.yml"
        [[ -f "$prom" ]] || { echo "prometheus.yml missing from deployment"; return 1; }
        grep -q '^    authorization:' "$prom" || { echo "prometheus authorization block missing"; return 1; }
        ! grep -q '__HEALTH_API_KEY__' "$prom" || { echo "prometheus __HEALTH_API_KEY__ placeholder not consumed"; return 1; }
        # 3. sudoers 440 + restricted content
        local sf="$H/fakeroot/etc/sudoers.d/$DEPID-compose"
        [[ "$(stat -c %a "$sf")" == "440" ]] || { echo "sudoers perms $(stat -c %a "$sf")"; return 1; }
        grep -q 'NOPASSWD: /usr/bin/docker compose up -d' "$sf" || { echo "sudoers content wrong"; return 1; }
        # 4. compose brought up infra (6 services + postgres-exporter), bot NEVER
        grep -q '^up .*db2 redis2 backup node-exporter prometheus grafana$' "$H/compose-up.log" || { echo "infra up list wrong"; return 1; }
        grep -q '^up postgres-exporter$' "$H/compose-up.log" || { echo "exporter not brought up"; return 1; }
        if grep -qE '(^|[[:space:]])bot([[:space:]]|$)' "$H/compose-up.log"; then
            { echo "bot service was started"; return 1; }
        fi
        # 5. the two [OPERATOR] to-dos on the card
        grep -q 'FRESH BotFather token' "$H/out.log" || { echo "to-do 1 (token) missing from card"; return 1; }
        grep -q 'docker compose up -d bot' "$H/out.log" || { echo "to-do 2 (start bot) missing from card"; return 1; }
        # 6. NO secret VALUE ever reaches the log (R11) — grep each rendered value
        local v leaked=""
        for v in POSTGRES_PASSWORD REDIS_PASSWORD GRAFANA_PASSWORD HEALTH_API_KEY \
                 PG_MONITOR_PASSWORD WEBHOOK_SECRET; do
            val="$(sed -n "s/^${v}=//p" "$envf" | head -1)"
            if [[ -n "$val" ]] && grep -qF "$val" "$H/out.log"; then leaked="$leaked $v"; fi
        done
        [[ -z "$leaked" ]] || { echo "secret values leaked to the log:$leaked"; return 1; }
        # 7. apt path evidence (clean) vs shortcut (clean_preinstalled)
        if [[ "$name" == "clean" ]]; then
            grep -q 'docker-ce' "$H/apt.log" || { echo "pinned docker-ce install not exercised"; return 1; }
        else
            [[ -f "$H/.docker-installed" ]] && { echo "shortcut case installed docker"; return 1; } || true
        fi
        # 8. [PHASE_2 / P2.4] the escrow locks (host copy + one-time pass)
        _escrow_locks || return 1
        # 9. [PHASE_2 / P2.1] central deferred by default → the card says so
        grep -q 'central server   : DEFERRED' "$H/out.log" \
            || { echo "the deferred-central card line missing"; return 1; }
        ;;
    clean_central)
        # [PHASE_2 / P2.1+P2.4] the four --central-* flags render the central
        # remote + the escrow vault upload fires + the card carries the
        # configured line + the escrow locks hold.
        [[ "$(stat -c %a "$envf")" == "600" ]] || { echo ".env perms $(stat -c %a "$envf")"; return 1; }
        grep -q '^BACKUP_CENTRAL_ENABLED=true$' "$envf" || { echo "central not enabled in .env"; return 1; }
        grep -q '^BACKUP_CENTRAL_BUCKET=shopbot-central$' "$envf" || { echo "central bucket not rendered"; return 1; }
        grep -q '^RCLONE_CONFIG_CENTRAL_ENDPOINT=https://minio.harness.invalid:9000$' "$envf" \
            || { echo "central endpoint not rendered"; return 1; }
        grep -q '^RCLONE_CONFIG_CENTRAL_ACCESS_KEY_ID=harness-ak$' "$envf" \
            || { echo "central access key not rendered"; return 1; }
        grep -q '^RCLONE_CONFIG_CENTRAL_PROVIDER=Minio$' "$envf" \
            || { echo "central provider not rendered"; return 1; }
        # isolation: the vault path the stub saw carries the deployment id
        grep -q "central:shopbot-central/$DEPID/vault/backup-key-$DEPID.gpg" "$H/rclone-stub.log" \
            || { echo "the escrow vault copyto never reached the scoped vault path"; return 1; }
        grep -q 'central server   : shopbot-central — hourly replication + key vault ON' "$H/out.log" \
            || { echo "the configured-central card line missing"; return 1; }
        _escrow_locks || return 1
        ;;
    escrow_vault_fail)
        # [PHASE_2 / P2.4] central configured + the vault upload failed → the
        # provisioning ABORTS at [escrow] (fail-closed) — but the HOST escrow
        # copy was already written (partial progress is inspectable, not lost)
        [[ -s "$H/fakeroot/root/key-escrow/backup-key-$DEPID.gpg" ]] \
            || { echo "host escrow copy missing despite the vault failure"; return 1; }
        ;;
    gpg_2700)
        # regression (G0fix): the planted stub left setgid 2700 on the homedir
        # after a real genkey; the kit's post-genkey normalization must end at
        # exactly 700 (GNU chmod 700 alone does NOT strip setgid on dirs).
        local gmode
        gmode="$(stat -c %a "$H/fakeroot/opt/$DEPID/backup-keys")"
        [[ "$gmode" == "700" ]] \
            || { echo "gpg_2700: homedir ended at ${gmode}, expected 700"; return 1; }
        ;;
    # ── [phase-1.T1.2] the kit respects an existing bootstrap-init .env ──
    existing_env_target|existing_env_cwd|existing_env_gpg)
        local envf="$H/fakeroot/opt/$DEPID/.env"
        grep -q "استُخدم .env الموجود (bootstrap init)" "$H/out.log" \
            || { echo "the 'استُخدم .env الموجود (bootstrap init)' line is missing"; return 1; }
        # (ب) secret fingerprints before/after IDENTICAL (sha256 of the
        # BOT_TOKEN/POSTGRES_PASSWORD/ENCRYPTION_KEYS/... lines)
        fingerprint_env_secrets "$envf" > "$H/env_after.sha256"
        cmp -s "$H/env_before.sha256" "$H/env_after.sha256" \
            || { echo "secret fingerprints changed — a secret was replaced/regenerated"; return 1; }
        [[ "$(stat -c %a "$envf")" == "600" ]] || { echo ".env perms $(stat -c %a "$envf")"; return 1; }
        grep -q '^APP_ENV=production' "$envf" || { echo "APP_ENV not normalized to production"; return 1; }
        # [phase-1.T1.2] no NEW secrets file: exactly .env + .env.example in the target
        local envfiles
        envfiles="$(ls -A "$(dirname "$envf")" | grep '^\.env' | sort | tr '\n' ' ')"
        [[ "$envfiles" == ".env .env.example " ]] || { echo "unexpected .env* set: ${envfiles}"; return 1; }
        # the bot came up with the stack (real token) + READY (full)
        grep -q '^up db2 redis2 backup node-exporter prometheus grafana bot$' "$H/compose-up.log" \
            || { echo "bot not in the compose up list"; return 1; }
        grep -qF "DEPLOYMENT READY (full): $DEPID" "$H/out.log" \
            || { echo "READY (full) line missing"; return 1; }
        # [phase-1.T1.3] the first drill ran as a delivery condition
        [[ -f "$H/.first-drill-ran" ]] || { echo "first drill was not invoked"; return 1; }
        # R11: none of the .env's secret VALUES may appear in the log
        local v val leaked=""
        for v in POSTGRES_PASSWORD REDIS_PASSWORD GRAFANA_PASSWORD HEALTH_API_KEY PG_MONITOR_PASSWORD; do
            val="$(sed -n "s/^${v}=//p" "$envf" | head -1)"
            if [[ -n "$val" ]] && grep -qF "$val" "$H/out.log"; then leaked="$leaked $v"; fi
        done
        [[ -z "$leaked" ]] || { echo "secret values leaked to the log:${leaked}"; return 1; }
        if [[ "$name" == "existing_env_gpg" ]]; then
            # valid GPG values in .env → NO keyring generated, nothing touched
            [[ -d "$H/fakeroot/opt/$DEPID/backup-keys" ]] && { echo "reuse case GENERATED a keyring in the target"; return 1; } || true
            grep -q "REUSING the existing keyring" "$H/out.log" \
                || { echo "the reuse log line is missing"; return 1; }
            grep -q "^BACKUP_GPG_RECIPIENT=$GPG_REUSE_KEYID$" "$envf" \
                || { echo ".env GPG values were touched in the reuse case"; return 1; }
        else
            # no GPG values in .env → generated + wired into the existing .env
            [[ -f "$H/fakeroot/opt/$DEPID/backup-keys/pubring.kbx" ]] \
                || { echo "no generated keyring (the .env had no GPG values)"; return 1; }
            grep -qE '^BACKUP_GPG_RECIPIENT=[0-9A-F]{16}$' "$envf" \
                || { echo "the generated key is not wired into the existing .env"; return 1; }
        fi
        # [PHASE_2 / P2.4] the escrow locks hold on the existing-.env path too
        _escrow_locks || return 1
        ;;
    first_drill_fail)
        # [phase-1.T1.3] the drill must have been INVOKED (and its failure
        # aborted the provisioning at exactly [first-drill])
        [[ -f "$H/.first-drill-ran" ]] || { echo "the drill was not invoked"; return 1; }
        ;;
    rb_down)
        [[ -d "$H/fakeroot/opt/$DEPID" ]] || { echo "deployment dir should survive"; return 1; }
        grep -qx 'down' "$H/compose-down.log" || { echo "expected plain down"; return 1; }
        ;;
    rb_purge_ok)
        [[ -d "$H/fakeroot/opt/$DEPID" ]] && { echo "deployment dir should be gone"; return 1; } || true
        [[ -f "$H/fakeroot/etc/sudoers.d/$DEPID-compose" ]] && { echo "sudoers should be gone"; return 1; } || true
        grep -qx 'down -v' "$H/compose-down.log" || { echo "expected down -v"; return 1; }
        ;;
    rb_purge_wrong)
        [[ -d "$H/fakeroot/opt/$DEPID" ]] || { echo "wrong confirm must NOT delete the dir"; return 1; }
        [[ -s "$H/compose-down.log" ]] && { echo "wrong confirm must not touch the stack"; return 1; } || true
        ;;
    rb_restore_ok)
        [[ -f "$H/.restore-ran" ]] || { echo "restore seam not invoked"; return 1; }
        grep -q '^up db2 redis2 backup' "$H/compose-up.log" || { echo "infra not restarted after restore"; return 1; }
        ;;
    esac
    return 0
}

# ── ROLLBACK case runner ─────────────────────────────────────────────────────
run_rb_case() { # <name> <expect> <want: marker or ROLLBACK-FAIL step> <stdin> <plants...>
    local name="$1" expect="$2" want="$3" stdin_data="$4"
    shift 4
    local plants=("$@") H RB_DIR
    H="$(new_sandbox "rb-$name")"
    local p
    for p in "${plants[@]:-}"; do
        [[ -n "$p" ]] && touch "$H/planted/$p"
    done
    RB_DIR="$H/fakeroot/opt/$DEPID"
    mkdir -p "$RB_DIR"
    cp "$REPO_ROOT/docker-compose.yml" "$RB_DIR/"
    printf 'DEPLOYMENT_ID=%s\nBACKUP_GPG_HOME=%s\n' "$DEPID" "$RB_DIR/backup-keys" > "$RB_DIR/.env"
    touch "$H/fakeroot/etc/sudoers.d/$DEPID-compose" "$H/.docker-installed"
    touch "$H/db_backup_daily_20260101_000000.sql.gz.gpg"
    local extra=()
    [[ "$name" == "rb_restore_ok" || "$name" == "rb_restore_fail" ]] && extra=(--restore "$H/db_backup_daily_20260101_000000.sql.gz.gpg")
    [[ "$name" == "rb_purge_ok" || "$name" == "rb_purge_wrong" ]] && extra=(--purge)
    local cwd="$RB_DIR"
    [[ "$name" == "rb_not_deploy_dir" ]] && { cwd="$(mktemp -d "${TMPDIR:-/tmp}/g-empty.XXXXXX")"; extra=(); }
    ( cd "$cwd" && printf '%s\n' "$stdin_data" | env -i \
        PATH="$HBIN:/usr/bin:/bin" \
        HOME="$H" HARNESS_ROOT="$H" \
        PROVISION_ROOT="$H/fakeroot" \
        PROVISION_RESTORE_CMD="bash $H/restore_stub.sh" \
        PROVISION_MIGRATE_VERIFY="bash $H/migrate_stub.sh" \
        bash "$RB" "${extra[@]}" > "$H/out.log" 2>&1 )
    local rc=$?

    local verdict="" detail=""
    if [[ "$expect" == "pass" ]]; then
        if [[ "$rc" -eq 0 ]] && grep -qF "$want" "$H/out.log"; then
            verdict="PASS"
        else
            verdict="FAIL"; detail="expected '$want' with rc=0, got rc=$rc"
        fi
    else
        local first_fail
        first_fail="$(grep -m1 'ROLLBACK-FAIL' "$H/out.log" || true)"
        if [[ "$rc" -ne 0 ]] && printf '%s\n' "$first_fail" | grep -qF "ROLLBACK-FAIL: $want"; then
            verdict="PASS"
        else
            verdict="FAIL"; detail="expected ROLLBACK-FAIL: $want (rc=$rc); got '${first_fail:0:140}'"
        fi
    fi
    if [[ "$verdict" == "PASS" ]]; then
        local aret
        aret="$(post_asserts "$name" "$H")" || { verdict="FAIL"; detail="$aret"; }
    fi
    printf '%s  %-24s %s%s\n' "$verdict" "$name" "$([ "$expect" == pass ] && echo 'clean-run' || echo "fail-at: $want")" \
        "$([[ -n "$detail" ]] && printf '  ← %s' "$detail")"
    if [[ "$verdict" == "FAIL" ]]; then
        echo "──── output tail ────"
        tail -15 "$H/out.log" | sed 's/^/    /'
        echo "─────────────────────"
        rm -rf "$H"
        return 1
    fi
    rm -rf "$H"
    return 0
}

echo "════════════════════════════════════════════════════════════════════"
echo " Phase G provisioning harness — new_deployment.sh + ROLLBACK.sh"
echo " (real gpg keygen · real verify_release.sh · stub docker/apt/etc)"
echo "════════════════════════════════════════════════════════════════════"

FAILURES=0
h() { run_kit_case "$@" || FAILURES=$((FAILURES + 1)); }
r() { run_rb_case "$@" || FAILURES=$((FAILURES + 1)); }

# ── the clean runs (full install path + the docker-present shortcut) ────────
h clean               pass ""
h clean_preinstalled  pass ""  docker_preinstalled

# ── preflight planted failures ───────────────────────────────────────────────
h not_root      fail "preflight-root"   not_root
h bad_arch      fail "preflight-arch"   bad_arch
h low_ram       fail "preflight-ram"    low_ram
h low_disk      fail "preflight-disk"   low_disk
h port_busy     fail "preflight-ports"  port_busy
h no_internet   fail "preflight-net"    no_internet
h zip_missing   fail "preflight-zip"    zip_missing
h zip_dirty     fail "preflight-zip"    zip_dirty
h target_exists fail "preflight-target" target_exists

# ── docker install / user / sudoers ──────────────────────────────────────────
h apt_fail        fail "docker-install" apt_fail
h docker_absent   fail "docker-install" docker_absent
h useradd_fail    fail "deploy-user"    useradd_fail
h visudo_fail     fail "sudoers"        visudo_fail

# ── secrets / env rendering ──────────────────────────────────────────────────
h gpg_fail       fail "gpg-keygen"   gpg_fail
# G0fix regression: the planted stub leaves setgid 2700 on the homedir AFTER a
# real genkey (GnuPG 2.4.4-as-root, live G0 run) — the kit must normalize to
# exactly 700 and still finish green (replaces the gpg_bad_perms slot).
h gpg_2700       pass ""             gpg_2700
h env_missing_key fail "env-sanity"  env_missing_key

# ── [phase-1.T1.2] the kit respects an existing bootstrap-init .env ──────
# (target pre-staged / staging CWD / valid pre-existing keyring reused /
# an empty critical secret refused by the sanity gates)
h existing_env_target pass "" env_target
h existing_env_cwd    pass "" env_cwd
h existing_env_gpg    pass "" env_gpg
h existing_env_bad    fail "env-sanity" env_bad

# ── [phase-1.T1.3] the first restore drill is a delivery condition ───────
h first_drill_fail    fail "first-drill" first_drill_fail

# ── [PHASE_2 / P2.1+P2.4] central server + key escrow ────────────────────
h clean_central       pass ""                central
h escrow_vault_fail   fail "escrow"          central central_upload_fail

# ── compose / db / health ────────────────────────────────────────────────────
h compose_up_fail fail "compose-up"     compose_up_fail
h db_setup_fail   fail "db-setup"       db_setup_fail
h migrate_fail    fail "migrate-verify" migrate_fail
h db_unhealthy    fail "compose-health" db_unhealthy
h backup_unhealthy fail "final-health"  backup_unhealthy

# ── ROLLBACK.sh ──────────────────────────────────────────────────────────────
r rb_down            pass "ROLLBACK COMPLETE (down)"     ""
r rb_purge_ok        pass "ROLLBACK COMPLETE (purged)"   "$DEPID"
r rb_purge_wrong     fail "purge"                        "not-the-id"
r rb_restore_ok      pass "ROLLBACK COMPLETE (restored)" "YES"
r rb_restore_fail    fail "restore"                      "YES" restore_fail
r rb_not_deploy_dir  fail "not-deploy-dir"               ""

TOTAL=36
echo "──────────────────────────────────────────────────────────────────"
if (( FAILURES == 0 )); then
    echo "HARNESS RESULT: PASS (${TOTAL}/${TOTAL} — 2 clean runs + every planted failure trips its gate + 3 existing-.env runs + the first-drill gate + the central/escrow pair + 6 rollback cases)"
    exit 0
else
    echo "HARNESS RESULT: FAIL (${FAILURES} case(s) misbehaved — R-G blocker)"
    exit 1
fi
