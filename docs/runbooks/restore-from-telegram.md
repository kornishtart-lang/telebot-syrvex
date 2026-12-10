# Runbook: Guarded In-Bot Restore (Phase D / ADR-0019)

> الاستعادة المُتحَصِّنة من تيليجرام — بروتوكول الدائرة المغلقة. كل استعادة
> قابلة للتراجع بالتصميم: pause-handshake → safety backup → verified restore →
> sanity → auto-rollback. البوت يطلب ويُبلِّغ؛ الـ sidecar ينفّذ.

## 1. When to use this runbook

Use the **in-bot guarded restore** when:

- You have an emergency need to restore a verified backup and SSH access is
  slower than the Telegram admin chat.
- The artifact is a signed, encrypted `db_backup_<tier>_<YYYYMMDD>T<...>.sql.gz.gpg`
  with an adjacent `.sig` file (both must be on `/backups` — local or already
  synced from the cloud).
- You are SUPER_ADMIN (the only role with `manage_settings`).

Prefer the **host runbook** (`bash ops/backup/restore.sh <artifact>`) when:

- The bot is down or the admin panel is unreachable.
- You want to restore an unsigned or plaintext artifact (the guarded protocol
  refuses both — R11).
- You need to restore into a scratch DB for verification (use
  `ops/backup/restore_drill.sh`).

## 2. The protocol (what each phase means)

```
   bot (admin chat)              sidecar (backup_trigger_poll.sh)
   ────────────────              ─────────────────────────────────
1. admin_db_restore              (every-minute poll)
   → artifact list
2. admin_db_restore_card:<name>  →
   → preflight button            →
3. verify_cmd written            →
                                 → gpg --verify ONLY (no decrypt)
   ← verify_done {ok, reason}    ←
4. confirm1 (red warning)        →
5. confirm2 → FSM state          →
   admin TYPES YYYYMMDD          →
   match → set MAINTENANCE       →
   write paused_ack              →
   write restore_cmd             →
                                 → restore_guarded.sh:
                                   phase: received
                                   wait ≤ 90s for paused_ack ──┐
   ← (paused_ack already written)←                              │ timeout → failed
                                   phase: paused ◄──────────────┘ (DB untouched)
                                   safety backup:
                                     backup.sh --tier manual
                                     --triggered-by restore:<id>
                                     → Telegram + cloud (both targets)
                                   phase: safety_backup_done
                                   phase: verifying
                                     gpg --verify .sig .gpg (R11: BEFORE decrypt)
                                   phase: restoring
                                     restore.sh --guarded <artifact>
                                       DROP SCHEMA public CASCADE
                                       CREATE SCHEMA public
                                       gpg --decrypt | gunzip | psql
                                       (no plaintext on disk)
                                   phase: sanity
                                     14 ORM tables in information_schema
                                     schema_migrations latest version intact
                                     users ≥ 1
                                     settings non-empty
                                   PASS → phase: done → Telegram success card
                                   FAIL → AUTO-ROLLBACK:
                                     re-verify safety artifact .sig
                                     RESTORE_ROLLBACK=1 restore.sh --guarded <safety>
                                     re-run sanity (no recursion)
                                     phase: rolled_back + CRITICAL alert
6. poll restore_state.json       ←
   (≤ 10 min, progress card)     ←
   edit per phase transition     ←
7. terminal phase:               ←
   done | failed | rolled_back   ←
   bot-side post-check:          ←
     SELECT 1 + table count      ←
   clear MAINTENANCE             ←
   final card + audit rows
```

**Phase vocabulary** (in `restore_state.json`):

| Phase | Meaning |
|-------|---------|
| `received` | sidecar consumed `restore_cmd`, about to wait for `paused_ack` |
| `paused` | bot wrote `paused_ack`; store is in MAINTENANCE |
| `safety_backup_done` | `backup.sh --tier manual` succeeded (both targets) |
| `verifying` | GPG signature verification in progress (BEFORE decrypt — R11) |
| `restoring` | `restore.sh --guarded` executing (DROP SCHEMA + decrypt-to-pipe + psql) |
| `sanity` | post-restore SQL checks (14 tables + schema_migrations + users + settings) |
| `done` | sanity PASS — restore complete, DB is consistent |
| `failed` | safe-direction abort (pause timeout, safety backup failure, signature failure, sanity failure without rollback success) — DB may be untouched OR in the post-restore state; check the reason field |
| `rolled_back` | sanity FAIL → auto-rollback to the safety artifact succeeded; DB is back to pre-restore state; the original artifact is suspect |
| `rate_limited` | a restore was consumed < 10 min ago; retry later |

## 3. Stuck-restore triage (the 30-minute watchdog)

The watchdog (`scheduler/watchdog_jobs.py::_check_restore_staleness`) reads
`/backup_cmds/restore_state.json` every 15 minutes. If the `phase` is
`restoring` or `sanity` AND its `ts` is older than 30 minutes → CRITICAL
alert with a pointer to this runbook. The watchdog **NEVER aborts a restore**
(R-D3) — it only alerts.

### What "stuck" means

- `restoring` > 30 min: `restore.sh --guarded` is hung at `psql` (very large
  backup, DB under heavy load, or the sidecar process died mid-pipe).
- `sanity` > 30 min: the sanity SQL is hung (unlikely — the queries are
  millisecond-class), OR the sidecar died between restoring and sanity
  (the DB may be in a partial state).

### Triage steps

1. **Check the sidecar**:
   ```bash
   docker ps | grep telegram_shop_backup
   docker logs --tail 100 telegram_shop_backup
   ```
   If the sidecar is dead → restart it (`docker compose up -d backup`) and
   let the next poll cycle resume (the `restore_cmd` file is still on
   `/backup_cmds`; the poller will re-consume it). If `restore_state.json`
   shows `restoring` or `sanity` after the restart, the sidecar will NOT
   resume execution (R-D3: the sidecar owns it; a fresh start re-runs the
   protocol from `received`).

2. **Read the state + the sidecar log**:
   ```bash
   cat /backup_cmds/restore_state.json
   docker logs telegram_shop_backup 2>&1 | grep -A 5 restore-guarded
   ```
   The `reason` field (when present) tells you exactly which step failed.

3. **Check the DB** — is it actually responsive?
   ```bash
   docker exec telegram_shop_db2 psql -U postgres -d telegram_shop \
     -c "SELECT count(*) FROM information_schema.tables \
         WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
   ```
   - 14–15 tables → the restore likely completed; the sidecar just died
     before writing `done`. Treat as `done` (manually clear MAINTENANCE).
   - < 14 tables → the DB is in a partial state. INITIATE MANUAL ROLLBACK
     (next section).

4. **Check the safety artifact** exists and is verified:
   ```bash
   ls -la /backups/db_backup_manual_*.sql.gz.gpg
   # the most recent manual-tier artifact is the safety backup
   gpg --verify /backups/<safety>.sig /backups/<safety>.gpg
   ```

## 4. Manual recovery (rollback by runbook)

If the auto-rollback failed (state is `failed` with reason
"rollback sanity FAILED" or "rollback restore.sh failed") OR the DB is
clearly in a partial state:

1. **Restore the safety artifact from the host** (NOT via the bot — the bot
   rate-limits and the sidecar may be in a bad state):
   ```bash
   # Identify the safety artifact: the most recent manual-tier artifact
   # referenced in restore_state.json's "safety_artifact" field, OR the
   # newest db_backup_manual_* on /backups.
   SAFETY=/backups/db_backup_manual_<ts>.sql.gz.gpg
   bash ops/backup/restore.sh "$SAFETY"
   # type CONFIRM at the prompt (host-mode flow, not --guarded)
   ```

2. **Verify the DB is consistent**:
   ```bash
   docker exec telegram_shop_db2 psql -U postgres -d telegram_shop -c \
     "SELECT count(*) FROM information_schema.tables \
      WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
   # expect 14 or 15 (14 ORM + schema_migrations)
   docker exec telegram_shop_db2 psql -U postgres -d telegram_shop -c \
     "SELECT count(*) FROM users"  # expect ≥ 1
   docker exec telegram_shop_db2 psql -U postgres -d telegram_shop -c \
     "SELECT count(*) FROM settings"  # expect ≥ 1
   docker exec telegram_shop_db2 psql -U postgres -d telegram_shop -c \
     "SELECT version FROM schema_migrations ORDER BY version DESC LIMIT 1"
   # expect the latest applied version (matches pre-restore)
   ```

3. **Clear MAINTENANCE** (the bot may have failed to clear it):
   - Via the admin chat: `adm_mode` → `MANUAL`.
   - Or via SQL: `UPDATE settings SET value = 'MANUAL' WHERE key = 'store_mode';`

4. **Clear the stuck state** so the watchdog stops alerting:
   ```bash
   rm /backup_cmds/restore_state.json /backup_cmds/restore_cmd /backup_cmds/paused_ack
   ```

5. **Investigate the original artifact** — it is suspect. Do not re-attempt
   a restore from it without checking:
   - Its `.sig` (re-run `gpg --verify`).
   - Its size vs. the expected size in `backup_state.json`.
   - The sidecar log for the exact sanity failure reason.

## 5. When to prefer the host runbook

- **Unsigned artifacts** — the guarded protocol refuses them (R11). Use
  `bash ops/backup/restore.sh <file> --allow-unsigned` on the host with
  explicit operator opt-in.
- **Plaintext legacy backups** — the guarded protocol refuses them. Use
  `bash ops/backup/restore.sh <file> --allow-plaintext` on the host.
- **Restore into a scratch DB for verification** — use
  `ops/backup/restore_drill.sh` (it has its own state file and never
  touches the live DB).
- **The bot is down / admin panel unreachable** — the host runbook is the
  only path.

## 6. Audit trail

Every guarded restore writes 5 audit event types (visible in the admin
Audit panel and `audit_log` table):

- `db_restore_requested` — admin_id + artifact + code (when restore_cmd is written)
- `db_restore_safety_backup_done` — admin_id + artifact + safety_artifact name
- `db_restore_completed` — admin_id + artifact + duration_s (sanity PASS)
- `db_restore_failed` — admin_id + artifact + outcome + reason + duration_s
- `db_restore_rolled_back` — admin_id + artifact + rollback_artifact + reason

Never secrets in the audit details — only names/admin_ids/durations.

## 7. Rate limit

One restore per `RESTORE_RATE_LIMIT_MINUTES` (default 10) per deployment,
enforced in BOTH the bot service layer (`db_admin_service.check_restore_rate_limit`)
AND the sidecar poller (`backup_trigger_poll.sh::handle_restore_cmd`). The
state is the mtime of `/backup_cmds/.restore_last_run` (written by the
sidecar when it consumes a `restore_cmd`).
