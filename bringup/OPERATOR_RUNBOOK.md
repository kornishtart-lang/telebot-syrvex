# Phase G — [OPERATOR] Runbook: First Deployment / Launch (v4)

> **Binding contract:** PLAN_V4 §Phase G (PROMPT_PHASE_G). **You (the
> operator) run every step marked [OPERATOR]** — the agent prepared every
> file and exact command below; **the agent verifies every outcome itself**
> from the outputs you paste back (docker ps / health probes / logs / SQL)
> — nothing is "confirmed" without independent evidence (R6/R14).
>
> **This runbook replaces the v3 staging bring-up story.** The automated
> path is the Phase-G provisioning kit (`ops/provision/new_deployment.sh`):
> it installs pinned Docker, creates the `deploy` user + restricted
> sudoers, verifies + unpacks the release zip, **generates every secret
> fresh on the VPS** (incl. the backup GPG keypair), renders `.env` (600),
> brings up the infrastructure stack, and leaves exactly TWO to-dos for
> you (the BotFather token + starting the bot). The old manual flow lives
> on as `DEPLOYMENT_GUIDE.md` (reference only — do NOT follow it for a
> kit deployment).
>
> **Scope of this runbook:** bring-up → the **18 checks** (v4 paths) → the
> **smoke-purchase E2E with SQL evidence** → the **24 h soak** → tag
> `v4.0.0` → the **first-customer checklist**. Soak thresholds match the
> CI nightly soak (ADR-0021): memory drift ≤ 10 %, zero unresolved ERROR.

---

## What was prepared for you (in the release archive)

| File | Purpose |
|---|---|
| `ops/provision/new_deployment.sh` | the provisioning kit — preflight (OS 64-bit, ≥ 2 GB RAM, ≥ 10 GB disk, ports 3000/9090 free, internet), pinned Docker install, `deploy` user + restricted sudoers, zip verify + unpack, ALL secrets generated fresh (incl. GPG keypair, batch/no-passphrase/700 — the documented tradeoff), `.env` render (600), infra stack up, `db_setup.sh` + `pg_monitor` role + `migrate.py verify`, health probes, deployment card |
| `ops/provision/ROLLBACK.sh` | undo it all: `down` (keep volumes) · `--purge` (typed-confirm destruction) · `--restore <artifact>` (R11-verified restore) |
| `bringup/verify_bringup.sh` | evidence collector: `--preflight` / default (G-K/G-L) / `--sql` / `--after-soak` / `--db-subsystem` / `--drill` / `--backup-panel` — v4 paths throughout |
| `docs/qa/TEST_CHECKLIST.md` | the 18 checks (rows 1–18) with their evidence commands |
| `docs/runbooks/offsite-cloud.md` | the least-privilege cloud key setup (launch precondition) |
| `docs/history/SECURITY_ROTATION_Advisory.md` | CLOSED — fresh secrets by construction; never reuse a leaked-era value |

Bring-up directory on the VPS: **`/opt/<DEPLOYMENT_ID>`** (created by the
kit). `DEPLOYMENT_ID` charset `[a-z0-9-]{1,32}` — one per customer.

---

## Step 0 — [OPERATOR] launch preconditions (G.2, all hard, all evidenced)

1. **A 64-bit Ubuntu/Debian VPS you own** (≥ 2 GB RAM, ≥ 10 GB disk), SSH
   access as root, and (recommended) your SSH public key ready for the
   `deploy` user.
2. **Phases A–F green** — `phase-f-done` needs the first green GitHub
   Actions staging run (paste the run URL to the agent; see
   `docs/runbooks/ci-staging.md` §[OPERATOR] First run). If business
   pressure forces launching before that, the §0.6 escape hatch (A+B
   minimum) must be an explicit recorded decision — the agent never takes
   it silently.
3. **Cloud bucket + least-privilege key** per `docs/runbooks/offsite-cloud.md`
   (one bucket per deployment or per-customer prefixes; the key writes the
   backups prefix only). Have the access key / secret / endpoint ready for
   Step 3 — or launch with cloud deferred (to-do 3 on the card) and enable
   it in the first days.
4. **A fresh BotFather token per deployment** (`/newbot`) — created now or
   at Step 4; NEVER a token from any earlier era (the advisory is closed
   *because* new deployments start from fresh secrets).
5. **The release zip**, built from the `v4.0/phase-g` tree (or later):
   ```bash
   git clone <your-private-repo> shopbot-release && cd shopbot-release
   git checkout v4.0/phase-g        # or the tag once v4.0.0 exists
   bash scripts/make_release.sh v4.0.0
   bash scripts/verify_release.sh ../release_v4.0.0.zip   # MUST print "is clean"
   scp ../release_v4.0.0.zip root@<VPS-IP>:/tmp/
   ```
6. **Rollback runbook printed** (G-5): `ops/provision/ROLLBACK.sh` usage is
   §Step 8 below; read it BEFORE Step 3.

## Step 1 — [OPERATOR] unpack the release on the VPS (scratch dir)

```bash
ssh root@<VPS-IP>
mkdir -p /root/provision && cd /root/provision
unzip -q /tmp/release_v4.0.0.zip
bash scripts/verify_release.sh /tmp/release_v4.0.0.zip    # re-verify on the VPS
```

The kit itself re-runs the verifier before unpacking — defense in depth.

## Step 2 — [OPERATOR] decide the docker version pin

The kit pins `docker-ce=5:27.3.1-1…` and `apt-mark hold`s it (R7). If your
distro needs the distro-suffixed version, pick it and pass it through:

```bash
apt-cache madison docker-ce | head    # note the exact version string for YOUR distro
# then add to Step 3:  --docker-version '5:27.3.1-1~ubuntu.24.04~noble'
```

## Step 3 — [OPERATOR] run the provisioning kit

```bash
cd /root/provision
bash ops/provision/new_deployment.sh \
  --deployment-id customer-07 \
  --customer-label "متجر الشام" \
  --release-zip /tmp/release_v4.0.0.zip \
  --admin-ids <YOUR-TELEGRAM-ID> \
  --log-channel-id <YOUR-LOG-CHANNEL-ID> \
  --report-channel-id <YOUR-REPORT-CHANNEL-ID> \
  --cloud-access-key <AK> --cloud-secret-key <SK> \
  --cloud-endpoint https://<account>.r2.cloudflarestorage.com \
  --cloud-provider Cloudflare --cloud-bucket shopbot-customer-07
#   (omit the --cloud-* flags to defer cloud — the card will say so)
```

**Expected end state:** `DEPLOYMENT READY (infra): customer-07 — 7/8
containers, DB verified, [OPERATOR] to-dos pending` — with 7 containers Up
(db2, redis2, backup "(healthy)", node-exporter, prometheus, grafana,
postgres-exporter), the DB migrated (0004 applied as a no-op → Phase H
path N), and the deployment card printed. **The bot is intentionally NOT
started** — its `BOT_TOKEN` is a placeholder until Step 4.

If any step fails: the kit prints `PROVISION-FAIL: <step>` and stops —
paste the full output to the agent (R9: two failures → `BLOCKER_REPORT.md`).
A half-installed deployment is never "ready"; `ROLLBACK.sh --purge` and
re-run after fixing.

## Step 4 — [OPERATOR] the three to-dos (token + BotFather settings + bot)

1. Create the fresh bot at **@BotFather** (`/newbot`), then:
   ```bash
   cd /opt/customer-07
   sudo sed -i "s|^BOT_TOKEN=.*|BOT_TOKEN=<paste-the-NEW-token>|" .env
   sudo chmod 600 .env && sudo chown deploy:deploy .env
   # verify (token read from the file, never echoed):
   set -a && source .env && set +a
   curl -s "https://api.telegram.org/bot${BOT_TOKEN}/getMe" | head -c 200
   #   EXPECTED: {"ok":true,"result":{"username":"<your-new-bot>",...}}
   ```
2. **[SMS feature — required, else service selection does nothing]**
   In @BotFather enable inline mode and full inline feedback for the new bot:
   - `/setinline` → select the bot → send a short placeholder (e.g. `search...`).
   - `/setinlinefeedback` → select the bot → slide to **100%**.
   Without the 100% setting Telegram never delivers `chosen_inline_result`
   updates (the default is 0%): the inline search shows services, but when a
   customer taps one the bot receives nothing and the country picker never
   appears. This mirrors the deployment guide's "ما ستحتاجه قبل البدء" table.
3. Start the bot + probe `/health` (via docker exec — port 8080 is not
   published to the host):
   ```bash
   docker compose up -d bot
   docker exec telegram_shop_bot python -c "import urllib.request as u; print(u.urlopen('http://127.0.0.1:8080/health', timeout=5).status)"
   #   EXPECTED: 200
   docker compose ps        # EXPECTED: 8 services, db2/redis2/backup healthy
   ```

Paste back: the `getMe` line, the `/health` status, and full
`docker compose ps`.

## Step 5 — agent verification round 1 (paste FULL outputs)

```bash
bash bringup/verify_bringup.sh                 # G-K (8 containers) + G-L (/health 200)
bash bringup/verify_bringup.sh --db-subsystem  # checks 13–17 (sidecar, state, metrics, exporter)
python3 ops/db/migrate.py verify               # EXPECTED: exit 0 (targets telegram_shop_db2)
docker logs telegram_shop_bot 2>&1 | grep -icE "error|traceback"   # EXPECTED: 0 in the first 15 min
grep -c "DEPLOYMENT_ID" /opt/customer-07/.env  # identity wired (E-1 surfaces)
```

Also grab the deployment identity from the health JSON:

```bash
docker exec telegram_shop_bot python -c "import urllib.request as u, json; print(json.loads(u.urlopen('http://127.0.0.1:8080/health', timeout=5).read()).get('deployment_id'))"
#   EXPECTED: customer-07
```

## Step 6 — the 18 checks (G-3, v4 paths)

Work through `docs/qa/TEST_CHECKLIST.md` rows 1–18 exactly (12 functional +
6 DB-subsystem). The scripted halves:

```bash
bash bringup/verify_bringup.sh --sql           # rows 1–3 SQL evidence (users + language)
bash bringup/verify_bringup.sh --drill         # check 15: real restore drill in the sidecar
bash bringup/verify_bringup.sh --backup-panel  # check 16: after pressing "Backup now" in the admin panel
```

Functional rows (welcome message, language switch, admin panel renders with
the deployment identity in the DB-status footer, the 🩺 صحة التشغيل /
Ops Health daily-report section, guarded-restore surface) you do from YOUR
Telegram account — screenshot each for the checklist evidence column.
**18/18 green is a hard gate; a red row stops the launch.**

## Step 7 — smoke purchase E2E with SQL evidence (G-4)

From your Telegram account, as the sole SUPER_ADMIN: pick a product, go
through checkout to a manual-payment confirmation, then hand the agent BOTH
the conversation screenshots AND this SQL block:

```bash
cd /opt/customer-07 && set -a && source .env && set +a
docker exec telegram_shop_db2 psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c \
  "SELECT id, user_id, total_price, status, created_at FROM orders ORDER BY id DESC LIMIT 3;"
docker exec telegram_shop_db2 psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c \
  "SELECT id, user_id, amount, type, created_at FROM wallet_transactions ORDER BY id DESC LIMIT 3;"
```

The agent verifies the wallet debit math against the order total and the
product price (the same arithmetic the test battery locks).

## Step 8 — first backup + drill + cloud (the R11 chain, for real)

```bash
# [phase-3.T3.1-C] unified /ops tree paths: the whole ./ops tree is mounted
# read-only at /ops in the sidecar — every script lives under /ops/backup/.
docker compose exec backup /ops/backup/backup.sh --tier manual   # manual first backup
docker compose exec backup ls -l /backups | tail            # .gpg + .sig only, 600
docker compose exec backup /ops/backup/restore_drill.sh            # local drill
docker compose exec backup /ops/backup/restore_drill.sh --source cloud   # cloud drill (if cloud enabled)
docker compose exec backup cat /backups/backup_state.json   # targets: telegram + cloud
```

**Expected:** artifact + detached signature, no plaintext residue, drill
`ok` (14 tables), cloud `ok` when enabled, state JSON secret-free.
Paste all four outputs.

## Step 9 — the 24 h soak (G-3)

Keep the stack running 24 hours. Then:

```bash
bash bringup/verify_bringup.sh --after-soak        # 0 ERROR/traceback + final block
docker inspect telegram_shop_bot --format '{{.Name}} rss={{.MemoryStats.MaxUsage}}'
docker logs telegram_shop_bot --since 24h 2>&1 | grep -icE "error|traceback"    # EXPECTED: 0 unresolved
```

Soak pass criteria (mirroring the CI nightly soak, ADR-0021):
- log scans at **+1 h / +6 h / +12 h / +24 h** — zero unresolved ERROR lines;
- memory drift ≤ 10 % (sample `docker stats --no-stream telegram_shop_bot`
  at each scan; paste all four numbers);
- the **scheduled 02:00 backup fired on its own** — check
  `/backups/backup_state.json` (a daily-tier artifact you did NOT trigger);
- the **seeker layer** stays alive: `ops/backup/backup_trigger_poll.sh`
  runs **every minute** on the sidecar (supercronic) and consumes the
  admin-panel command files (`trigger_backup` / `restore_cmd` / `verify_cmd`)
  from the `backup_cmds` volume — evidence it is ticking: `trigger_done`
  ack files appear within a minute of any panel press, and no stale
  `trigger_backup` file accumulates in `backup_cmds`;
- the **weekly drill + cloud upload** ran per the crontab (first weekly
  slot) or is verified green from Step 8's manual drill;
- the **watchdog stayed silent** (no `[WATCHDOG]` alert lines);
- the **daily ops-health digest arrived** in the report channel with the
  `customer-07` identity header.

## Step 10 — tag v4.0.0 (G-6, after ALL of the above is green)

```bash
cd shopbot-release && git tag -a v4.0.0 -m "first deployment launched (customer-07): 18/18 + soak + smoke E2E" && git push origin v4.0.0
```

Then Phase H path N closes the legacy-data question (0004 already applied
as a no-op on the fresh install — one log note, no work).

## Step 11 — first-customer checklist (the human/role model)

- **You (the operator) are the sole SUPER_ADMIN** — you hold
  `ADMIN_IDS` in `.env`, the BotFather account, the VPS root, the GPG
  keyring, and the cloud credentials. Never hand these to customer staff.
  **SUPER_ADMIN owns the infrastructure**: the DB panel, backup/restore,
  migrations — infrastructure surfaces are SUPER_ADMIN-only.
- **Customer staff get scoped ADMIN roles through the bot's own role
  model** (`role` column on admin users — the existing permission tiers;
  see `docs/adr/` + the admin panel's user management). **ADMIN owns the
  store**: store settings + team management are ADMIN territory; the DB
  panel and every infrastructure surface stay invisible to them. No new
  code, no shell access, no `.env` access for them.
- Per-customer isolation: **one `DEPLOYMENT_ID` + one bot + one VPS** —
  [phase-3.T3.1-C] the fixed `telegram_shop_*` container names make
  anything else impossible on a shared host; one customer per VPS is the
  architecture, not a limitation to promise around. The fleet digest
  (E-1/E-2) tells deployments apart by identity across VPSes.
- Billing/ownership: the customer never receives `backup_public_key.asc`
  or any secret — backups stay YOUR trust domain; the customer's data
  export is their orders, not your keyring.

## Rollback (G-5) — `ops/provision/ROLLBACK.sh`

Run **from the deployment directory** (`/opt/<DEPLOYMENT_ID>`):

```bash
bash ops/provision/ROLLBACK.sh                    # stack DOWN, volumes + data KEPT
bash ops/provision/ROLLBACK.sh --purge            # + wipe volumes + delete the dir
                                                  #   (types the deployment id to confirm)
bash ops/provision/ROLLBACK.sh --restore /path/to/db_backup_<ts>.sql.gz.gpg
                                                  # R11 restore: signature verified
                                                  #   BEFORE decrypt; infra re-up after
```

Safety rails: refuses outside `/opt/<id>` deployments, typed confirmation
for `--purge`, `--restore` aborts cleanly on signature failure. The
`deploy` user is kept (other deployments may share the host).

## Failure triage

| Symptom | Go to |
|---|---|
| `PROVISION-FAIL: preflight-*` | the kit names the exact gate — fix the host (RAM/disk/ports/net/zip), re-run |
| `PROVISION-FAIL: docker-install` | check `--docker-version` against `apt-cache madison docker-ce` (Step 2) |
| `PROVISION-FAIL: gpg-keygen` | entropy starvation (`haveged`) or a stale `backup-keys/` dir — purge and re-run |
| Bot up but not answering | `docker compose logs bot` — capture FULLY and hand to the agent (R9) |
| `ENCRYPTION_KEYS/ENCRYPTION_KEY is not set` | impossible via the kit (render sanity) — someone edited `.env` by hand; re-run the kit |
| backup sidecar `unhealthy` | `docker compose logs backup` — no `read crontab` line = crontab mount broken; GPG errors = keyring ownership (kit hands it to the sidecar uid automatically) |
| `postgres-exporter` target DOWN | the kit created `bot_monitor` — re-check `docker compose logs postgres-exporter` |
| Restore fails at `OWNER TO <role>` | the artifact came from a deployment with a different `POSTGRES_USER` |
| **Any gate red twice** | R9: capture everything → `BLOCKER_REPORT.md`; launch is forbidden until resolved |

---

## Appendix — staging bring-up (`test_bot`), the Phase F story (unchanged by G)

The launch flow above provisions a PRODUCTION deployment. For a throwaway
staging stack (future QA cycles), the Phase F procedure still applies:

1. **One-time prerequisites** [OPERATOR]: a staging GPG backup keypair per
   `docs/runbooks/backup-gpg-keys.md` (throwaway — NEVER the production
   keyring; note the recipient id and the signing subkey id), and the
   `bot_monitor` role per `docs/runbooks/db-monitoring.md` (pg_monitor
   ONLY, fresh password — created AFTER db2 is up).
2. **The staging `.env`** from `bringup/env.test_bot.example` — fill ONLY
   the 9 `[OPERATOR]` values (token, admin id, POSTGRES_* , log/report
   channel ids, ENCRYPTION_KEYS copied verbatim from prod, the two staging
   GPG ids, the staging monitor password) + generate `HEALTH_API_KEY` and
   `GRAFANA_PASSWORD`; everything else is pre-set by the isolation table.
3. **Preflight + isolation**: `bash bringup/verify_bringup.sh --preflight`
   — every row ✅ before `up -d` (isolation is absolute: the only value
   shared with production is `ENCRYPTION_KEYS`).
4. **Bring-up** — ALWAYS both compose files + the project name:
   ```bash
   docker compose -f docker-compose.yml -f docker-compose.test-bot.yml \
     --project-name test_bot up -d db2 redis2
   # create bot_monitor now (db2 is up), then:
   COMPOSE="docker compose -f docker-compose.yml -f docker-compose.test-bot.yml --project-name test_bot" \
     bash ops/db/db_setup.sh
   docker compose -f docker-compose.yml -f docker-compose.test-bot.yml \
     --project-name test_bot up -d --build
   ```
   **DEV-F-B**: the override file alone carries nothing but
   `container_name` — BOTH files are mandatory or compose cannot build.
   **DEV-F-C**: a bare `docker compose` (no `COMPOSE=` override) addresses
   the PRODUCTION `telegram_shop_*` containers — never do that on a host
   that also runs production.
   Expected: 8 containers Up — bot, db2, redis2, backup "(healthy)",
   pg_exporter, node-exporter, prometheus, grafana; container names are
   `test_bot-*` (e.g. `test_bot-backup`, `test_bot-pg_exporter`).
5. **Evidence rounds**: `verify_bringup.sh` (default) → `--db-subsystem`
   (checks 13–17) → `--drill` (check 15 for real) → `--backup-panel`
   (check 16, after pressing "Backup now" in the admin panel) → the 18
   checks in `docs/qa/TEST_CHECKLIST.md` → ≥ 15 min → `--after-soak`.
6. **Rollback of the test stack**:
   ```bash
   docker compose -f docker-compose.yml -f docker-compose.test-bot.yml \
     --project-name test_bot down -v     # removes test_bot_* volumes only
   ```
