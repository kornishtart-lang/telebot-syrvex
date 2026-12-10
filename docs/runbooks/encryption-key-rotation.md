# Encryption Key Rotation Runbook

> **TASK-1.2 / N-P0-4** — Fernet Multi-Key support enables safe key rotation
> without data loss. This runbook describes the operational procedure.

## Overview

`utils/security.py` supports a comma-separated list of Fernet keys via the
`ENCRYPTION_KEYS` environment variable. The first key is used for **encryption**
of new values; all keys are tried in order for **decryption** of existing values.
This allows rotating the encryption key without:

- Decrypting and re-encrypting all data in one atomic operation.
- Downtime during the rotation.
- Risk of losing access to old data if the rotation is interrupted.

## Rotation Procedure (5 steps)

### Step 1 — Generate a new key

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

This prints a 44-character urlsafe-base64 string. Treat it as a secret — never
commit to git, never log.

### Step 2 — Add the new key to `ENCRYPTION_KEYS` (at the FRONT)

In your `.env` (or secret manager):

```bash
# Before (single key):
ENCRYPTION_KEY=AAA...old_key...AAA
ENCRYPTION_KEYS=

# After (new key added at front, old key kept at back):
ENCRYPTION_KEY=AAA...old_key...AAA           # kept for backward compat
ENCRYPTION_KEYS=BBB...new_key...BBB,AAA...old_key...AAA
```

The new key MUST be first — that's the one used for encrypting new values.

### Step 3 — Restart the bot

```bash
systemctl restart telegram-bot
```

On startup, `utils/security.py::_init_fernets()` will load both keys. New
`encrypt_value()` calls will use the new key. Old encrypted values will still
decrypt successfully because both keys are tried.

Verify in the logs:

```
[TASK-1.2] Initialized 2 Fernet key(s). First key is used for encryption; all keys are tried for decryption.
```

### Step 4 — Re-encrypt existing data with the new key

Run the migration script (idempotent — safe to run multiple times):

```bash
python scripts/migrate_encryption_key.py
```

This script:
- Reads all encrypted columns from `users` (and any other tables listed in
  its TARGETS list).
- Decrypts each value (succeeds with any of the configured keys).
- Re-encrypts with the first key (the new one).
- Commits in batches of 1000 rows.
- Skips rows that are already encrypted with the first key (idempotent).

For 100k rows, expect 1–3 hours depending on DB load. The bot stays online
during migration — reads succeed (any key works), writes use the new key.

### Step 5 — Remove the old key

After confirming all data is re-encrypted (the migration script reports
"re-encrypted N rows, skipped M already-current rows" with N=0 on a second
run), remove the old key:

```bash
# Before:
ENCRYPTION_KEYS=BBB...new_key...BBB,AAA...old_key...AAA

# After:
ENCRYPTION_KEYS=BBB...new_key...BBB
```

Restart the bot. Only the new key is now configured.

## Verification

After rotation, run:

```bash
python scripts/migrate_encryption_key.py --verify-only
```

This iterates all encrypted columns and tries to decrypt with the current key
set. Any failure indicates a row that wasn't migrated — investigate before
removing the old key.

## Rollback Procedure

If something goes wrong after Step 5 (old key removed):

1. **Do NOT panic** — the data is still there, just encrypted.
2. Re-add the old key to `ENCRYPTION_KEYS` (it's still in your secrets manager,
   right?).
3. Restart the bot.
4. Run `migrate_encryption_key.py` again to re-encrypt with the current first key.

## Emergency: Lost All Keys

If all keys are lost:
- Encrypted data (PII, API secrets, whitelisted IPs) is **unrecoverable**.
- The bot will refuse to start (`_init_fernets` raises `RuntimeError`).
- Restore from DB backup taken before the rotation (Step 0 below).

## Step 0 — Pre-rotation backup (mandatory)

Before Step 1, take a full DB backup:

```bash
pg_dump -Fc $DATABASE_URL > backup_pre_rotation_$(date +%Y%m%d).dump
```

Verify the backup can be restored in a staging environment.

## Affected Tables

| Table | Columns encrypted |
|-------|-------------------|
| `users` | (depends on migration state — see scripts/migrate_encryption_key.py) |

Note: Tables from retired services (deleted in v2.0 / October 2026) were
removed from this list. Their data will be dropped in a later phase.

## Audit Log

After rotation, record in your ops log:
- Date and time of rotation.
- Who performed it.
- Hash of the new key (NOT the key itself).
- Output of `migrate_encryption_key.py --verify-only`.
