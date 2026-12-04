# QA — Test Bot Setup (Staging Bring-up)

> **Living template** — Phase 10.7 (staging bring-up) per PLAN_V2.1 §10.7.1/§10.7.2.
> Fill the "Observed" column while bringing the test bot up; keep this file in the
> repo afterwards as the reference for every future staging cycle.
> **Rule R2 applies:** no production cutover happens from this checklist — that is
> Phase 12 (gate G-W), which additionally requires the completed
> `docs/history/SECURITY_ROTATION_Advisory.md` actions (now CLOSED — superseded for new deployments by the Phase-G fresh-secrets provisioning kit).

---

## ⚠️ Phase 10.7 binding addendum (supersedes three rows below for THIS cycle)

The Phase 10.7 contract (`PROMPT_PHASE_10.7.md`) differs from the template below in
three points. **For the Phase 10.7 bring-up, the contract wins** — the authoritative
step-by-step is now `bringup/OPERATOR_RUNBOOK.md`:

1. **Encryption row — CHANGED:** the 10.7 staging DB is a **restored production
   snapshot**, therefore `ENCRYPTION_KEYS` must be the **SAME value as production**
   (the one explicitly-allowed shared resource) so the restored encrypted PII stays
   decryptable. The "freshly generated TEST keys" row below applies only to the
   fresh-empty-DB path, where nothing prod-encrypted is ever loaded.
2. **Project name — CHANGED:** use `--project-name test_bot` (not
   `telegram-bot-staging`), per the 10.7 verification commands
   (`docker ps --filter "name=test_bot"`).
3. **Container names — NEW FILE:** the base `docker-compose.yml` hardcodes
   `container_name: telegram_shop_*`; `--project-name` does NOT re-prefix an
   explicit `container_name`, so without the override the test stack would collide
   with the running production containers. Bring-up therefore uses
   `docker-compose.test-bot.yml` (shipped in the release) which re-homes all six
   services onto `test_bot-*`:
   `docker compose -f docker-compose.yml -f docker-compose.test-bot.yml --project-name test_bot up -d --build`
4. **Snapshot-restore ordering:** infrastructure first
   (`up -d db2 redis2`) → `ops/backup/restore.sh` (targets `POSTGRES_CONTAINER=test_bot-db2`
   from `.env`) → only then boot the bot — avoids stale pooled connections to the
   dropped-and-restored schema. The 4 hardening migrations in step (e) below are for
   a FRESH database only; a prod snapshot already carries them.

---

## 1. Isolation table (§10.7.1)

The staging bot MUST be isolated from production on every axis below.
**A staging instance that shares ANY row with production is a red flag — fix it
before continuing.**

| Axis | Production value | Required staging value | Observed (fill in 10.7) |
|---|---|---|---|
| Bot identity | production `BOT_TOKEN` | **new bot** created via @BotFather `/newbot` (e.g. `myshop_test_bot`) — never reuse the prod token | ___ |
| Bot admins | real `ADMIN_IDS` | test Telegram account ID **only** (no real customers) | ___ |
| Log channel | real `LOG_CHANNEL_ID` | private test channel (bot is admin there) | ___ |
| Reports channel | real `ADMIN_REPORT_CHANNEL_ID` | same private test channel is acceptable | ___ |
| PostgreSQL DB | production database | **separate DB name** (e.g. `telegram_shop_staging`) — separate volume or container; never point at prod `DATABASE_URL` | ___ |
| Redis | production `REDIS_DB` / host | separate `REDIS_DB` index (e.g. `1`) or separate instance — the single-instance lock and IdempotencyGuard keys MUST NOT collide with prod | ___ |
| Encryption | production `ENCRYPTION_KEYS` | freshly generated TEST Fernet key(s) — never copy prod keys into staging | ___ |
| Sentry | production DSN | leave `SENTRY_DSN` empty in staging (no noise in prod error tracking) | ___ |
| Webhook | prod webhook (if used) | leave `WEBHOOK_HOST` empty → long-polling | ___ |
| Mode | `APP_ENV=production`, `DEBUG=false` | same hardening (`production` + `DEBUG=false`) so staging exercises the real fail-fast paths | ___ |

## 2. Bring-up commands (§10.7.2)

```bash
# (a) Get the tree — from a release archive built by the canonical packager:
bash scripts/make_release.sh v2.1.0-staging        # on the source machine
# transfer release_v2.1.0-staging.zip to the staging host, then:
unzip release_v2.1.0-staging.zip -d /opt/bot-test && cd /opt/bot-test
bash scripts/verify_release.sh release_v2.1.0-staging.zip   # must print "clean"

# (b) Python environment
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt

# (c) Environment — from the ONLY shipped template:
cp .env.example .env && chmod 600 .env
# edit .env: fill the staging column of the isolation table above
# (new BOT_TOKEN, test ADMIN_IDS, test channels, staging DB/Redis, TEST keys)

# (d) Infrastructure (staging project name so containers/volumes never collide):
docker compose -p telegram-bot-staging up -d db2 redis2

# (e) Tables are created automatically on first boot (Base.metadata.create_all
#     via database/manager.py::init_db). Boot once, then apply the versioned
#     migration baseline (Phase B: 0001–0004, checksum-verified, transactional):
docker compose -p telegram-bot-staging up -d --build bot
python3 ops/db/migrate.py up
python3 ops/db/migrate.py verify   # must exit 0 (drift gate)

# (f) Full stack (Prometheus/Grafana included) and follow the logs:
docker compose -p telegram-bot-staging up -d
docker compose -p telegram-bot-staging logs -f bot
```

## 3. Verification commands

| What | Command | Expected |
|---|---|---|
| Containers healthy | `docker compose -p telegram-bot-staging ps` | all services `Up` / `healthy` |
| Liveness (public) | `curl -s http://127.0.0.1:8080/health` | `{"status":"ok"}`-style JSON |
| Readiness (auth) | `curl -s -H "X-Health-API-Key: $HEALTH_API_KEY" http://127.0.0.1:8080/ready` | DB + Redis both reachable |
| Metrics (auth) | `curl -s -H "X-Health-API-Key: $HEALTH_API_KEY" http://127.0.0.1:8080/metrics \| head` | Prometheus text output |
| Single-instance lock | `docker compose logs bot \| grep "\[LOCK\] Acquired"` | one `Acquired single-instance lock` line |
| Scheduler up | `docker compose logs bot \| grep -i "scheduler"` | scheduler started, jobs registered |
| DB tables | `docker exec -i telegram_shop_db2 psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "\dt"` | the 14 v2.0 tables (README list) |
| Bot answers | send `/start` from the **test** account | Arabic welcome message |

## 4. Failure triage pointers

| Symptom | Go to |
|---|---|
| `Redis connection refused` / IdempotencyGuard dead / lock lost | `docs/runbooks/redis-failure-recovery.md` |
| `[FENCING] Rejected stale write` / two instances alive | `docs/runbooks/split-brain-detection.md` |
| Bot starts but does not answer | `DEPLOYMENT_GUIDE.md` → «استكشاف الأخطاء» (token check, logs, connectivity) |
| `ENCRYPTION_KEYS/ENCRYPTION_KEY is not set` | generate a key (see `.env.example` header) — the bot refuses to start without one by design |
| Migration failures | `README.md` → «الترحيلات على قاعدة بيانات v2.0 جديدة» (tables are created on first boot — run migrations after it) |
