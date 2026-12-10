# ops/ — Backup & DB-Management Subsystem · نظام النسخ الاحتياطي وإدارة قاعدة البيانات

> [V4 Phase B / PLAN_V4 / ADR-0020] A **self-contained, portable subsystem**:
> backup automation (sidecar), encrypted restore + weekly drill, versioned SQL
> migrations, and DB maintenance — graftable into a sibling project by copying
> this folder and following the graft checklist (§graft-checklist below).
> **النسخة الاحتياطية المشفَّرة، الاستعادة المتحقَّق منها، الترحيلات المرقَّمة،
> والصيانة — مجلد واحد مستقل قابل للنقل إلى مشروع شقيق.**
>
> Portability is machine-enforced: `bash ops/verify_portability.sh` must exit 0
> — in this repo AND on a bare copy of `ops/` alone (R13).

---

## What's inside · ماذا يوجد هنا

| Path | Role |
|------|------|
| `ops/backup/backup.sh` | GPG-encrypt → detached-sign → Telegram upload → **cloud upload** (Phase C / ADR-0018); per-tier retention; atomic secret-free state registry with targets matrix (R11) |
| `ops/backup/restore.sh` | Hardened restore: signature verify **before** decrypt, decrypt-to-pipe (no plaintext on disk), DROP SCHEMA, fail-closed unsigned policy |
| `ops/backup/restore_drill.sh` | Weekly automated drill into a scratch DB (row counts, audit chain, settings keys) — `--source cloud\|local` (Phase C: drills from the cloud when enabled); can NEVER touch the live DB (R-C2) |
| `ops/backup/redis_backup.sh` | Daily encrypted Redis RDB dump (fail-closed without a GPG recipient) |
| `ops/backup/backup_trigger_poll.sh` | Per-minute trigger-file consumer (data-only JSON protocol) |
| `ops/backup/cron/backup.crontab` | The sidecar schedule (supercronic format) |
| `ops/backup/Dockerfile` | The sidecar image: alpine:3.20 toolbox (pg-client + GPG + curl + rclone + redis), non-root, tini + supercronic — **no application code baked in** |
| `ops/cloud/cloud_sync.sh` | **[Phase C]** Cloud off-site uploader: rclone copyto the encrypted `.gpg` + `.sig` to `<remote>:<bucket>/backups/<tier>/`, per-tier retention, `cloud_state.json` (names/sizes/modtimes only — R11-cloud) |
| `ops/db/migrate.py` + `migrate_schema.py` + `migrate_verify.py` | Versioned SQL migration runner (ADR-0014): checksums, tamper refusal, drift verify — stdlib-only |
| `ops/db/migrations/` | 0001–0004 (0004 = legacy-table drop, irreversible by policy) |
| `ops/db/db_setup.sh` | Fresh-install flow: compose up db2 → init_db → `migrate.py up` → `verify` |
| `ops/db/maintenance_analyze_vacuum.sh` | Host-manual ANALYZE/VACUUM tool (DATABASE_URL-based) |
| `ops/db/ops_sql/cleanup_stuck_orders.sql` | The stuck-orders cleanup SQL (semantics mirrored by the host admin panel) |
| `ops/ops.env.example` | **The complete env contract** — every variable the subsystem reads |
| `ops/provision/new_deployment.sh` | **[Phase G]** The first-deployment kit: preflight → pinned docker install → `deploy` user + restricted sudoers → verify + unpack the release zip → **generate every secret fresh on the target host** (incl. the batch GPG keypair, homedir 700) → render `.env` (600) → compose up infra → `db_setup.sh` + pg_monitor role + `migrate.py verify` → health probes → the deployment card with the [OPERATOR] to-dos. Harness-verified: `ops/provision/harness/run_harness.sh` (29 cases) |
| `ops/provision/ROLLBACK.sh` | **[Phase G]** Undo a kit deployment: `down` (keep volumes) / `--purge` (typed-confirm destruction) / `--restore <artifact>` (delegates to the R11 restore path) |
| `ops/tests/` | The subsystem's own tests (collected together with the host battery) |
| `ops/verify_portability.sh` | The R13 portability gate |
| `ops/ci/` | **[V4 Phase F / ADR-0021] repo-CI tooling, NOT part of the graft contract**: the GitHub-Actions staging scripts (`staging_run.sh` assert chain, `soak_run.sh`, `render_ci_env.sh`, `ci_bootstrap.sh`, `assert_ci_merge.py`, `metrics_bridge.py`) + the fake-docker harness (`harness/`). A sibling project grafting `ops/` does not need it (it builds its own CI). One sanctioned host import exists here by design: `metrics_bridge.py` imports `monitoring.backup_metrics` (the REAL render path) because the CI bridge exists precisely to replace the excluded bot's metrics surface — see ADR-0021. |

`scripts/` (in the host repo) keeps **project tooling only** — release/CI/i18n
helpers, drill seeding, key-rotation tools. Nothing there is needed by `ops/`.

---

## The env contract · عقد المتغيرات

Every tunable lives in **`ops/ops.env.example`** (grouped, commented, with
defaults). Completeness is enforced by `verify_portability.sh` check 2.

**The `OPS_ENV` seam:** each script resolves
`ENV_FILE="${OPS_ENV:-<repo-root>/.env}"` — the default is byte-identical to
the pre-move layout; set `OPS_ENV` to point at a dedicated env file (600
perms) for host-manual runs. In compose, the sidecar gets its env from
`env_file:` + scoped `environment:` pins (see the block below).

Security invariants (R11) that hold no matter where you graft this:
encrypt + sign **before** any upload; umask 077 everywhere; state files carry
no secrets; tokens travel in Authorization headers; passwords travel in child
env (`PGPASSWORD` / `REDISCLI_AUTH`), never argv.

---

## The three file protocols · بروتوكولات الملفات الثلاثة

All bot↔sidecar integration is **data-only files on tiny volumes** — never
network, never shared code (R12/R-C2).

### 1. `backup_cmds/trigger_backup` + `trigger_done` (bot → sidecar → bot)

```text
/backup_cmds/trigger_backup   ← bot writes (0600):
    {"admin_id":123,"tier":"manual"}
/backup_cmds/trigger_done     ← poller writes (atomic, 0600), then removes
                                 the trigger file:
    {"status":"ok|failed","tier":"manual","admin_id":123,
     "ts":"2026-11-02T02:00:31Z","artifact":"db_backup_manual_...sql.gz.gpg",
     "error":""}
```

The poller reads the payload as **DATA ONLY** — never eval'd/sourced/executed;
exactly two fields are extracted with restrictive character-class greps
(`admin_id`: digits ≤15; `tier`: the closed whitelist daily|weekly|monthly|
manual; anything else → safe defaults).

### 2. `backup_cmds/restore_cmd` + `paused_ack` + `restore_state.json` — **[Phase D / ADR-0019]**

The guarded in-bot restore protocol. The bot writes a data-only `restore_cmd`
file; the sidecar's poller (`backup_trigger_poll.sh` v2) consumes it, hands
off to `restore_guarded.sh` which runs the closed-loop protocol: pause
handshake → safety backup → verified restore → sanity → auto-rollback.

**Files** (all on the same `backup_cmds` volume, data-only JSON, never
eval'd/sourced/executed — R-D1):

```
/backup_cmds/restore_cmd       ← bot writes (0600, atomic):
                                  {"admin_id":123,
                                   "artifact":"db_backup_daily_20260915T021500.sql.gz.gpg",
                                   "code":"20260915"}
                                  (artifact = basename only; code = YYYYMMDD
                                  typed by the admin at confirm-2 — R-D4)
/backup_cmds/paused_ack        ← bot writes {} AFTER setting StoreMode.MAINTENANCE
                                  (the sidecar waits ≤ 90 s for this; timeout
                                  → safe abort, DB untouched — R-D3)
/backup_cmds/restore_state.json ← sidecar writes (atomic, 0600, secret-free):
                                  {"phase":"received|paused|safety_backup_done|
                                            verifying|restoring|sanity|done|
                                            failed|rolled_back|rate_limited",
                                   "ts":"<ISO>",
                                   "admin_id":123,
                                   "artifact":"...",
                                   "reason":"...",          (optional)
                                   "safety_artifact":"...",  (safety_backup_done)
                                   "rollback_artifact":"..."}(rolled_back)
/backup_cmds/verify_cmd        ← bot writes {"admin_id":123,"artifact":"..."}
                                  for a signature-only preflight (no DB touch,
                                  no decrypt — R11: verify BEFORE decrypt)
/backup_cmds/verify_done       ← poller writes {"ok":true/false,"reason":"...",
                                  "admin_id":123,"ts":"<ISO>"} (atomic, 0600)
/backup_cmds/.restore_last_run ← sentinel file (mtime = last consumed
                                  restore_cmd) — the rate-limit state for BOTH
                                  the sidecar and the bot service layer.
                                  Default: one restore per 10 min per deployment.
```

**Restrictive parsing** (R-D1 — same discipline as `trigger_backup`):

- `admin_id` — digits only, ≤ 15 chars.
- `artifact` — must match `^db_backup_[a-z]+_[0-9A-Za-zTZ.-]+\.sql\.gz\.gpg$`
  (basename; reject any `/`, `..`, or shell metachar).
- `code` — exactly 8 digits (`YYYYMMDD`).
- Anything else → file ignored + failure alert line + state `failed`.

**State machine** (`restore_guarded.sh`):

```
received → (wait ≤ 90s for paused_ack)
  ├─ timeout → failed (DB untouched, R-D3) + alert + remove cmd
  └─ paused → safety_backup_done (backup.sh --tier manual
              --triggered-by restore:<id>; both targets Telegram + cloud;
              failure → failed + alert, DB untouched — R-D2)
              → verifying (gpg --verify .sig .gpg; R11: BEFORE decrypt;
                          failure → failed + alert, DB untouched)
              → restoring (restore.sh --guarded <artifact>;
                          DROP SCHEMA + decrypt-to-pipe + psql;
                          no plaintext on disk)
              → sanity (14 ORM tables + schema_migrations latest intact +
                        users ≥ 1 + settings non-empty)
              ├─ PASS → done + Telegram success card
              └─ FAIL → rolled_back (auto-rollback:
                          re-verify safety .sig
                          RESTORE_ROLLBACK=1 restore.sh --guarded <safety>
                          re-run sanity (NO recursion)
                          PASS → rolled_back + CRITICAL alert
                          FAIL → failed + CRITICAL alert + runbook pointer)
```

All state writes atomic (tmp+mv), 0600, secret-free, with phase timestamps.
The bot reads `restore_state.json` read-only and renders a progress card;
it NEVER executes SQL, NEVER decrypts, NEVER touches GPG material, NEVER
gets the docker socket (R-D1 / R11 / R12).

**Watchdog** (`scheduler/watchdog_jobs.py::_check_restore_staleness`):
`restore_state.json` phase ∈ {`restoring`, `sanity`} older than 30 min →
CRITICAL alert with the runbook pointer (`docs/runbooks/restore-from-telegram.md`).
The watchdog NEVER aborts a restore (R-D3) — it only alerts.

**Operator runbook**: `docs/runbooks/restore-from-telegram.md` (the protocol
diagram, the stuck-restore triage, the manual rollback procedure, when to
prefer the host runbook).

### 3. `backups/*_state.json` (sidecar → host, read-only for the bot)

Written atomically (tmp+mv, 600) after **every** run — success AND failure.
No secret material (R11). Schemas, verbatim:

```json
{"last_attempt":"2026-11-02T02:00:31Z","last_success":"2026-11-02T02:00:34Z",
 "last_status":"ok","last_error":"","last_artifact":"db_backup_daily_20261102_020000.sql.gz.gpg",
 "last_size_bytes":1048576,"sha256":"<64 hex>","triggered_by":"schedule",
 "tier_counts":{"daily":7,"weekly":4,"monthly":1},
 "history":[{"ts":"2026-11-02T02:00:31Z","tier":"daily","status":"ok","bytes":1048576}]}
```

(`redis_backup.sh` appends `"last_redis_success":"<ISO>"` and history entries
with `"tier":"redis"` — it never touches `last_success` so a healthy redis job
cannot mask a dead DB backup.)

```json
{"last_run":"2026-11-01T05:30:44Z","last_status":"ok","last_error":"",
 "artifact":"db_backup_daily_20261101_020000.sql.gz.gpg","drill_db":"shopbot_drill",
 "tables_checked":14,"tables_ok":14,"audit_chain_ok":true,"settings_ok":true,
 "duration_seconds":37}
```

The host reads these read-only (`backups:/backups:ro` in the bot container)
for the admin DB panel, `/metrics` gauges, and the watchdog.

### 4. `backups/cloud_state.json` — **[Phase C / ADR-0018]**

Written atomically (tmp+mv, 600) by `ops/cloud/cloud_sync.sh` after every
cloud upload. Names/sizes/modtimes ONLY — no secrets (R11-cloud). Schema:

```json
{"last_sync":"2026-11-02T02:00:35Z","last_upload_status":"ok",
 "last_retention_status":"ok","last_error":"",
 "tiers":{"daily":[{"name":"db_backup_daily_...sql.gz.gpg","size":12345,
                     "modtime":"2026-11-02T02:00:34Z"}],
          "weekly":[...],"monthly":[...]}}
```

Each tier list is capped at 10 entries (newest first). The host reads this
read-only for: the admin DB panel's "Off-site" card, the
`backup_cloud_last_success_*` /metrics gauges, and the watchdog's cloud
staleness check (age > 25 h → alert; mirrors the local backup threshold).

**Status matrix** (backup_state.json `targets` field, ADR-0018):

| Telegram | Cloud | final `last_status` |
|----------|-------|---------------------|
| ok | ok | `ok` |
| ok | failed | `failed` (cloud is authoritative) |
| failed | ok | `ok-with-warning` |
| failed | failed | `failed` |
| any | skipped | follows Telegram (v3 behavior; `BACKUP_CLOUD_ENABLED=false`) |

**Fail-closed**: `BACKUP_CLOUD_ENABLED=true` with a broken config (missing
rclone, missing `BACKUP_CLOUD_PATH`, missing `RCLONE_CONFIG_<REMOTE>_*`)
→ `backup.sh` exits 1 at startup BEFORE `pg_dump` (R-C6: the authoritative
target must never be silently skipped).

---

## The compose service block · كتلة الخدمة (انسخها كما هي)

```yaml
  backup:
    build:
      context: .
      dockerfile: ops/backup/Dockerfile
    container_name: telegram_shop_backup
    restart: unless-stopped
    depends_on:
      db2:
        condition: service_healthy
    volumes:
      - ./ops/backup:/ops:ro
      - ./ops/cloud:/ops/cloud:ro   # [Phase C] cloud_sync.sh — rclone uploader
      - ./ops/backup/cron/backup.crontab:/etc/cron.d/backup:ro
      - backups:/backups
      - backup_cmds:/backup_cmds
      - ${BACKUP_GPG_HOME:-/opt/bot/backup-keys}:/gnupg
    env_file:
      - .env
    environment:
      POSTGRES_HOST: ${POSTGRES_HOST:-db2}
      POSTGRES_PORT: ${POSTGRES_PORT:-5432}
      REDIS_HOST: ${REDIS_HOST:-redis2}
      REDIS_PORT: ${REDIS_PORT:-6379}
      BACKUP_DIR: /backups
      BACKUP_GPG_HOME: /gnupg
      DRILL_DB: ${DRILL_DB:-shopbot_drill}
    networks:
      - shop_network
    deploy:
      resources:
        limits:
          memory: 512M
          cpus: '0.5'
          pids: 100
    healthcheck:
      test: ["CMD-SHELL", "test -r /etc/cron.d/backup && pgrep -x supercronic"]
      interval: 30s
      timeout: 10s
      retries: 3
      start_period: 20s
    logging:
      driver: json-file
      options:
        max-size: "10m"
        max-file: "3"

# and the shared volumes + the bot-side read-only mounts:
# volumes:  backups:  backup_cmds:
#   bot:     - backups:/backups:ro        # observe only (R12)
#            - backup_cmds:/backup_cmds   # the ONLY backup-related write surface
```

No docker socket anywhere (R12); the sidecar is a peer of `db2`/`redis2` on
the compose network.

---

## Graft checklist · قائمة الترقيع (the portability contract)

To graft this subsystem into a sibling project:

1. **Copy `ops/` whole** into the sibling repo (it is self-contained — proven
   by the scratch-graft run: `verify_portability.sh` exits 0 on a bare copy).
2. **Add the compose `backup` service block** above (verbatim) + the
   `backups` / `backup_cmds` volumes + the bot-side read-only mounts.
3. **Provide the env contract**: every variable in `ops/ops.env.example`
   (`POSTGRES_*`, `BACKUP_*`, GPG ids, `BOT_TOKEN`,
   `ADMIN_REPORT_CHANNEL_ID`, …) in the sibling's env mechanism.
4. **Run `ops/db/db_setup.sh`** on a fresh DB (init_db → migrate up →
   verify).
5. **Wire the host's admin surface** to the three file protocols above
   (trigger + ack; state JSONs read-only).
6. **Run `bash ops/verify_portability.sh`** (must exit 0) and include
   `ops/tests/` in the sibling's pytest/CI run.

**Graft-gap note — what a sibling project must still provide (10 lines):**

1. A PostgreSQL service (name it `db2` or set `POSTGRES_HOST`) + credentials.
2. A Redis service — or set `BACKUP_REDIS_ENABLED=false` to skip that job.
3. The two compose volumes (`backups`, `backup_cmds`) and the GPG homedir
   bind-mount on the host (provision per the host's key runbook).
4. A `.env` (or `OPS_ENV` file) carrying the full env contract.
5. The host bot's **boot path** (`init_db` / `Base.metadata.create_all`) —
   `db_setup.sh` invokes it through `docker compose run --rm bot python -c
   "from database.manager import db_manager; …"`, i.e. the sibling's own
   container command (compose-mediated integration, R13-a).
6. An **admin surface** implementing the file protocols — either re-implement
   the thin UI, or copy the host pair `modules/admin/handlers/admin_database.py`
   + `services/db_admin_service.py` and adapt the i18n/permission seams.
7. **State-file consumers** on the host side (metrics endpoint, watchdog,
   daily report) reading the `/backups` JSONs read-only.
8. `migrate_schema.py` synced to the sibling's ORM — and
   `ops/tests/test_migrations.py::TestSchemaSync` re-pointed at the
   sibling's models (it imports `database.models` — the ONE documented
   host-package reference in `ops/tests/`).
9. Its own drill seeder if it wants the seeder gate
   (`scripts/seed_drill_data.py` is host project tooling, not part of ops/).
10. A CI migrations job (the `.github/workflows/ci.yml` pattern) so
    `ops/tests/test_migrations.py`'s CI gate has its counterpart.
11. **[Phase G]** If the sibling wants the first-deployment kit too: the kit
    expects a release archive containing the compose file + `.env.example`
    (the host's `scripts/make_release.sh` / `verify_release.sh` pattern —
    provide your own packager, or provision manually per the graft list
    above). `ops/provision/harness/` runs against stubs only — it travels
    with the folder and needs no docker.

---

## Integration notes for the host · ملاحظات التكامل

* **Host→ops coupling is exactly three things** (R13): compose wiring, env
  vars, and the documented file protocols. Nothing under `ops/` imports or
  paths into `database/`, `services/`, `modules/`, `utils/`, `config/` —
  except the two **documented allowlist** references
  (`verify_portability.sh` prints them): the compose-mediated `database.
  manager` invocation in `db_setup.sh`, and the `database.models` import in
  the schema-sync test.
* **[V4 Phase E] Deployment identity is host-provided** (R-E2): the host
  bot reads `DEPLOYMENT_ID` (`[a-z0-9-]{1,32}`, default `main`) +
  `CUSTOMER_LABEL` (≤ 64 chars, default empty) and surfaces them in `/health`
  JSON, the daily report header + its 🩺 Ops Health section, and the admin
  DB-status footer. The subsystem NEVER reads them — a sibling project
  grafting `ops/` keeps its own identity scheme (the future fleet
  master-bot aggregation keys on the host side; ADR-0022 placeholder).
* **Tests**: one pytest invocation collects `tests/` + `ops/tests/`
  (`pytest.ini: testpaths`). Docker-marked tests auto-skip without docker.
* **Release**: `scripts/make_release.sh` ships `ops/` whole;
  `scripts/verify_release.sh` refuses a real `ops.env` (template allowed).
* **The bot image never ships the subsystem** (`.dockerignore: ops/`) — the
  sidecar receives it via the read-only `./ops/backup` bind mount.

## ADR index · فهرس القرارات

* **ADR-0014** — versioned SQL migration runner (stdlib-only, checksums,
  tamper refusal, baseline/verify semantics).
* **ADR-0015** — Telegram as the (former sole) off-site copy; encryption before
  upload. *[V4 Phase C] the Telegram-only clause is superseded by ADR-0018;
  ADR-0015 stays in force for the encryption/signing invariants (R11).*
* **ADR-0017** — sidecar over in-bot scheduler (backups never depend on bot
  uptime; no docker socket).
* **ADR-0018** — **[Phase C]** S3-compatible cloud as the authoritative off-site
  (rclone, env-only config); Telegram demoted to immediate secondary + notify;
  encrypt + sign BEFORE upload (R11-cloud); status matrix; fail-closed config.
* **ADR-0019** — **[Phase D]** guarded in-bot restore (amends R-E4): bot
  requests, sidecar executes; pause-handshake; safety backup; signature
  verify BEFORE decrypt (R11); sanity; auto-rollback; SUPER_ADMIN + typed
  YYYYMMDD code; rate limit 10 min; watchdog 30-min stuck-restore alert.
* **ADR-0020** — the `ops/` portability contract itself (this folder,
  `ops.env` seam, `verify_portability.sh` gate, graft checklist).
* **Phase G, no new ADR** — the provisioning kit
  (`ops/provision/new_deployment.sh`) reuses standing decisions: ADR-0015's
  documented passphrase-less GPG tradeoff (batch `%no-protection`, homedir
  700), ADR-0017/0018's sidecar + cloud wiring, R7 version pinning, and
  VULN-6.5's no-docker-group sudoers pattern. Fresh-secrets-by-construction
  retires the phase-9 leak advisory (see
  `docs/history/SECURITY_ROTATION_Advisory.md` closing note).
