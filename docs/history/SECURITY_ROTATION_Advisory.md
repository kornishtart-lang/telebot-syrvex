# Security Rotation Advisory — Secrets Circulated in `phase-9-done.zip`

> **Status:** **CLOSED for all new deployments** (V4 Phase G — see §6 at the
> end). Still MANDATORY for any pre-v4-era deployment running on leaked-era
> secrets (original Phase 10.6, Step 10.6.1 text below).
> **Audience:** the operator (sole holder of the real secrets)
> **Tone:** a finding of fact and a remediation plan — not an accusation. Manual
> packaging slipped a real `.env` into an archive; this phase removes the causes
> (see `scripts/make_release.sh` + `scripts/verify_release.sh`).

---

## 1. Finding of fact (names only — no values are ever reproduced here)

The `phase-9-done.zip` archive — built by hand, outside `git` — shipped a **real
`.env`** alongside the source tree, plus a `.ruff_cache/` directory. The file
defined the following variable **names** (values deliberately never quoted):

| Variable name | Classification | Exposure impact |
|---|---|---|
| `BOT_TOKEN` | LIVE secret — Telegram bot token | Full control of the bot API account until revoked |
| `ADMIN_IDS` | LIVE sensitive — operator Telegram IDs | Targeting information for phishing/harassment |
| `DATABASE_URL` | LIVE secret — DB credentials in the URL | Direct DB access if the DB port is reachable |
| `ENCRYPTION_KEYS` | LIVE secret — Fernet key(s) for PII at-rest | Decryption of every encrypted PII column |
| `SMSPOOL_API_KEY` | STALE — service deleted in v2.0 (Phase 7) | None today; must be dropped from the real `.env` |
| `PROXYCHEAP_API_KEY` | STALE — service deleted in v2.0 (Phase 7) | None today; must be dropped from the real `.env` |
| `PROXYCHEAP_API_SECRET` | STALE — service deleted in v2.0 (Phase 7) | None today; must be dropped from the real `.env` |

Anyone who received that archive holds a full copy of the live secrets. Treat all
four LIVE values as **compromised from the archive's distribution date**, regardless
of whether misuse has been observed.

Current state of the repo working tree (this phase, gate G-H):
`.env` is **absent** from the tree — verified with `test ! -f .env` → `NO_ENV_IN_REPO`.
`.gitignore` and `.dockerignore` already exclude it (`!.env.example` is the only
whitelisted template). The leak vector was manual `zip` packaging, not git; the
canonical packager now refuses to include it (`scripts/make_release.sh` excludes
`.env` / `.env.*`, and `scripts/verify_release.sh` FAILS if one ever appears).

---

## 2. Action A — Regenerate the BotFather token (do first, ~2 minutes)

`BOT_TOKEN` cannot be "rotated" incrementally; BotFather replaces it outright.

1. In Telegram, open **@BotFather** → send `/mybots` → select the bot → **API Token**
   → **Revoke current token**. (Equivalently `/revoke` on older clients.)
   BotFather issues a **new token** and **kills the old one immediately**.
2. Edit the real `.env` (kept OUTSIDE the repo, e.g. `/opt/bot/.env`):
   `BOT_TOKEN=<paste the NEW token>`
3. Restart the bot so it picks up the new token:
   `docker compose restart bot` (or `systemctl restart telegram-bot`).
4. **Verify:** old token dead, new token live:
   `curl -s "https://api.telegram.org/bot<OLD_TOKEN>/getMe"` → must return
   `{"ok":false,"error_code":401,...}` — NEVER paste the token in a shell that
   logs; prefer reading it from the file:
   `source /opt/bot/.env && curl -s -H "Authorization: Bot $BOT_TOKEN" https://api.telegram.org/getMe` → `{"ok":true,...}`.
5. If the bot runs behind a webhook, re-register it with the new token (the token
   is part of the webhook URL).

## 3. Action B — Rotate the database credentials

The DB URL (user + password) circulated inside the archive.

1. Generate a new strong password (never reuse): e.g.
   `python3 -c "import secrets; print(secrets.token_urlsafe(24))"`.
2. Apply it inside the DB container (single transaction-free statement):
   `docker exec -it telegram_shop_db2 psql -U postgres -d postgres -c "ALTER USER botuser WITH PASSWORD '<NEW_PASSWORD>';"`
3. Update the real `.env`: `POSTGRES_PASSWORD=<NEW_PASSWORD>` (and the password
   part of `DATABASE_URL=` if it is set explicitly instead of being composed
   from the `POSTGRES_*` vars).
4. Restart the stack: `docker compose up -d --force-recreate db2 bot`
   (db2 keeps its volume; only credentials change).
5. **Verify:** `docker compose exec bot python -c "import asyncio; from database.manager import db_manager; asyncio.run(db_manager.connect()); print('DB OK')"`
   → prints `DB OK`; and an intentional wrong-password attempt from the host fails.
6. If the old password was reused anywhere else (Grafana datasource, backup
   scripts, notes) — replace it there too.

## 4. Action C — Plan `ENCRYPTION_KEYS` rotation BEFORE production cutover

`ENCRYPTION_KEYS` is the Fernet key set protecting PII at-rest. Rotation is NOT
an emergency button — it is a **planned, online, 5-step procedure** with a
mandatory pre-rotation backup. **Phase 12 gate G-W (production cutover) depends
on this rotation being completed**, because any data encrypted with a key that
circulated in the archive must be re-encrypted with a fresh key before cutover.

Follow `docs/runbooks/encryption-key-rotation.md` exactly, in order:

- **Step 0 (mandatory):** full DB backup before anything else —
  use the hardened `ops/backup/backup.sh` (GPG-encrypted + signed), and verify a
  test restore in staging with `ops/backup/restore.sh`.
- **Step 1:** generate the new key.
- **Step 2:** put the NEW key FIRST in `ENCRYPTION_KEYS`, keep the old key(s) after it.
- **Step 3:** restart the bot; confirm the log line
  `[TASK-1.2] Initialized 2 Fernet key(s)...`.
- **Step 4:** run `python scripts/migrate_encryption_key.py` (online, batched,
  idempotent) until a second run reports 0 re-encrypted rows.
- **Step 5:** only then drop the old key from `ENCRYPTION_KEYS` and restart.
- **Verify:** `python scripts/migrate_encryption_key.py --verify-only` → 0 failures.

Record the rotation in the ops log (date, executor, key HASH — never the key).

## 5. Operator checklist (all three actions)

```
☐ A1 /revoke at BotFather → new token issued
☐ A2 BOT_TOKEN updated in the real .env (outside the repo) + bot restarted
☐ A3 old token returns 401, new token returns ok:true
☐ B1 new DB password generated and applied (ALTER USER)
☐ B2 POSTGRES_PASSWORD / DATABASE_URL updated + stack recreated
☐ B3 'DB OK' smoke passes with the new credentials
☐ C0 pre-rotation encrypted backup taken + test-restored
☐ C1..C5 rotation runbook executed; --verify-only clean; old key removed
☐ D  stale keys dropped from the real .env: SMSPOOL_API_KEY,
     PROXYCHEAP_API_KEY, PROXYCHEAP_API_SECRET (see Step 10.6.1.2)
☐ E  confirm no .env anywhere in the repo tree: test ! -f .env && echo NO_ENV_IN_REPO
```

**Order matters:** A (minutes) → B (minutes) → C (planned window). D and E are
hygiene and take seconds. Keep the real `.env` outside the repository tree at all
times; the only file that may live in the repo is the `.env.example` template.

---

## 6. CLOSING NOTE — [V4 Phase G / PLAN_V4 §Step G.2] · Status: **CLOSED for all new deployments**

> Archived from the repo root to `docs/history/` by Phase G. The actions below
> remain historically accurate (and remain MANDATORY for any pre-v4-era
> deployment still running on secrets from the leaked archive era). For every
> deployment provisioned by `ops/provision/new_deployment.sh` the advisory is
> **retired by construction**:

- **Every secret is generated FRESH on the target host at provisioning time**
  (POSTGRES/REDIS/GRAFANA/HEALTH/PG_MONITOR/WEBHOOK tokens, two fresh Fernet
  `ENCRYPTION_KEYS`, and a dedicated GPG backup keypair — batch, no passphrase,
  homedir 700). Nothing from any earlier era is copied, typed, or reused.
- **The bot token is created per-deployment via BotFather `/newbot`** — never
  a rotation of the leaked-era token (Action A's premise no longer applies:
  there is nothing to revoke-and-replace, only something new to create).
- The packaging failure that caused the leak cannot recur through the
  sanctioned path: `scripts/make_release.sh` excludes secrets and
  `scripts/verify_release.sh` (v3) refuses a dirty archive — and the Phase-G
  provisioning kit re-runs that verifier on the VPS **before** unpacking.

**Rule for the operator:** if a value from the leaked era is ever typed into
a NEW deployment's `.env`, the advisory re-opens for that deployment — run
Actions A–C above immediately. Otherwise: closed.
