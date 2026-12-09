#!/usr/bin/env python3
"""
migrate_encryption_key.py — Re-encrypts all encrypted columns with the current
first Fernet key.

This script is part of the encryption key rotation
procedure (see docs/runbooks/encryption-key-rotation.md). After adding a new
key to ENCRYPTION_KEYS (at the front) and restarting the bot, run this script
to re-encrypt all existing data with the new key.

Idempotent: rows already encrypted with the first key are skipped.
Resumable: if interrupted, re-running continues from where it stopped.

Usage:
    python scripts/migrate_encryption_key.py                 # migrate
    python scripts/migrate_encryption_key.py --verify-only   # verify only
    python scripts/migrate_encryption_key.py --batch-size 500

Affected tables/columns (extend TARGETS list below if more encrypted columns
are added in the future):
    users: (any encrypted PII fields)

Note: Tables from retired services (deleted in v2.0 / October 2026) were
removed from the TARGETS list. Their data will be dropped when the tables
themselves are dropped in a future phase.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path
from typing import List, Optional, Tuple

# Add the bot root to sys.path so we can import bot modules.
BOT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BOT_ROOT))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("migrate_encryption_key")


# (table, primary_key_column, [encrypted_columns_to_migrate])
# Note: extend this list when new encrypted columns are added to the schema.
# Tables from retired services were removed in v2.0 (October 2026) and will
# be dropped entirely in a later phase.
TARGETS: List[Tuple[str, str, List[str]]] = [
    # Add user-table encrypted columns here when they exist.
]


async def _get_first_key_fingerprint() -> str:
    """Returns a short fingerprint of the first Fernet key (for logging).

    Previously this function reached into a Fernet
    private attribute (the internal signing-key half) to compute the
    fingerprint. Private attributes can change between cryptography
    versions without warning, breaking the script silently. Now we hash
    the raw key STRING read directly from `config.settings.ENCRYPTION_KEYS`
    (or `ENCRYPTION_KEY`) — the very same string the operator typed into
    the env var. This is more faithful (hashes the full 44-char key
    material, not just the 16-byte signing half) and uses only the
    public config API.

    We never log the key itself. The fingerprint is the first 8 chars of
    the SHA-256 hash of the key — enough to identify which key is
    "current" without exposing it.
    """
    import hashlib
    from config.settings import ENCRYPTION_KEY
    try:
        from config.settings import ENCRYPTION_KEYS  # type: ignore
    except ImportError:
        ENCRYPTION_KEYS = ""
    keys_str = (ENCRYPTION_KEYS or "").strip() or (ENCRYPTION_KEY or "").strip()
    if not keys_str:
        raise RuntimeError("No ENCRYPTION_KEYS/ENCRYPTION_KEY configured")
    first_key_str = [k.strip() for k in keys_str.split(",") if k.strip()][0]
    return hashlib.sha256(first_key_str.encode("utf-8")).hexdigest()[:8]


async def _is_encrypted_with_first_key(ciphertext: str) -> bool:
    """Returns True if `ciphertext` can be decrypted with the first Fernet key.

    We use this to skip rows that are already migrated (idempotency check).
    """
    if not ciphertext:
        return True  # empty values are trivially "current"
    from utils.security import _get_all_fernets
    fernets = _get_all_fernets()
    if not fernets:
        return False
    first = fernets[0]
    try:
        first.decrypt(ciphertext.encode("utf-8"))
        return True
    except Exception:
        return False


async def _reencrypt_value(value: Optional[str]) -> Optional[str]:
    """Decrypts with any key, re-encrypts with the first key.

    Returns None if value is None or empty.
    Returns the original value if already encrypted with the first key (no-op).
    """
    if not value:
        return value
    if await _is_encrypted_with_first_key(value):
        return value  # already current — skip
    # Decrypt with any key, then re-encrypt with the first.
    from utils.security import decrypt_value, encrypt_value
    plaintext = decrypt_value(value)  # raises DecryptionError if all keys fail
    return encrypt_value(plaintext)


async def migrate_table(table: str, pk_col: str, columns: List[str],
                        batch_size: int, verify_only: bool) -> Tuple[int, int]:
    """Migrates one table. Returns (reencrypted_count, skipped_count)."""
    from sqlalchemy import select, update
    from database.manager import db_manager
    from database.models import Base

    reencrypted = 0
    skipped = 0
    failed = 0

    # Resolve identifiers only through the application's ORM metadata; all
    # values in TARGETS must correspond to mapped columns.
    model_table = Base.metadata.tables.get(table)
    if model_table is None or pk_col not in model_table.c:
        raise ValueError(f"invalid migration target: {table}.{pk_col}")
    try:
        encrypted_columns = [model_table.c[col] for col in columns]
    except KeyError as exc:
        raise ValueError(f"invalid encrypted column for {table}") from exc
    selected_columns = [model_table.c[pk_col], *encrypted_columns]

    async with db_manager.get_session() as session:
        rows = (await session.execute(select(*selected_columns))).fetchall()

    logger.info(f"[{table}] Found {len(rows)} rows to check (columns: {columns})")

    for row in rows:
        row_pk = row[0]
        updates = {}
        for i, col in enumerate(columns, start=1):
            old_val = row[i]
            if not old_val:
                continue
            try:
                if verify_only:
                    # Just check if it can be decrypted with the first key.
                    if await _is_encrypted_with_first_key(old_val):
                        skipped += 1
                    else:
                        # Try to decrypt with any key to verify it's valid.
                        from utils.security import decrypt_value
                        try:
                            decrypt_value(old_val)
                            logger.warning(
                                f"[{table}] row {row_pk} col {col}: decryptable "
                                f"but not with first key — needs migration"
                            )
                            reencrypted += 1
                        except Exception as e:
                            logger.error(
                                f"[{table}] row {row_pk} col {col}: UNDECRYPTABLE — {e}"
                            )
                            failed += 1
                else:
                    new_val = await _reencrypt_value(old_val)
                    if new_val != old_val:
                        updates[col] = new_val
            except Exception as e:
                logger.error(
                    f"[{table}] row {row_pk} col {col}: failed to re-encrypt — {e}"
                )
                failed += 1
                continue

        if updates and not verify_only:
            async with db_manager.get_session() as session:
                await session.execute(
                    update(model_table)
                    .where(model_table.c[pk_col] == row_pk)
                    .values(**updates)
                )
                await session.commit()
            reencrypted += len(updates)
            logger.info(f"[{table}] row {row_pk}: re-encrypted {len(updates)} columns")
        elif not updates and not verify_only:
            skipped += 1

    return reencrypted, skipped


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch-size", type=int, default=1000,
                        help="Number of rows to process per batch (default: 1000)")
    parser.add_argument("--verify-only", action="store_true",
                        help="Only verify; do not modify any data")
    args = parser.parse_args()

    logger.info("=" * 70)
    logger.info("Encryption Key Migration (TASK-1.2)")
    logger.info("=" * 70)

    fingerprint = await _get_first_key_fingerprint()
    logger.info(f"First key fingerprint: {fingerprint}...")
    logger.info(f"Mode: {'VERIFY ONLY' if args.verify_only else 'MIGRATE'}")
    logger.info(f"Batch size: {args.batch_size}")
    logger.info("")

    total_reencrypted = 0
    total_skipped = 0
    for table, pk_col, columns in TARGETS:
        logger.info("-" * 70)
        logger.info(f"Processing table: {table}")
        r, s = await migrate_table(table, pk_col, columns,
                                   args.batch_size, args.verify_only)
        total_reencrypted += r
        total_skipped += s
        logger.info(f"[{table}] Done: re-encrypted={r}, skipped={s}")

    logger.info("=" * 70)
    logger.info(f"TOTAL: re-encrypted={total_reencrypted}, skipped={total_skipped}")
    if args.verify_only:
        logger.info("Verify-only mode — no data was modified.")
        logger.info("If any rows were flagged as 'needs migration', run without --verify-only.")
    else:
        logger.info("Migration complete. To confirm, run again with --verify-only:")
        logger.info("  python scripts/migrate_encryption_key.py --verify-only")
    logger.info("=" * 70)


if __name__ == "__main__":
    asyncio.run(main())
