#!/usr/bin/env python3
"""scripts/verify_drill_pii.py — Phase 11 Step 11.3 item 4: PII decryptability.

Proves that the encrypted PII probe seeded before the backup (see
scripts/seed_drill_data.py) still decrypts through the BOT CODE PATH
(utils.security — the same ENCRYPTION_KEYS machinery main.py fail-fasts on at
startup) after the backup → restore round-trip into the drill database.

PROMPT_PHASE_11.md asks for "startup + /start for that telegram_id"; the live
stack (bot container answering /start) is [OPERATOR]-pending in the agent
drill environment, so this script drives the maximal agent-executable slice:
the exact `_get_fernet()` startup check main.py performs (main.py:148-149) and
the exact `decrypt_value()` path the handlers/services use. The /start leg is
re-verified by the operator on the live stack (per the archived backup-drill
report §PII — v2.1 evidence chain retired by owner decision, recoverable from
git history at tag ``pre-phase-a``).

Usage (repo root, with the drill .env):
    python scripts/verify_drill_pii.py <database>      # e.g. shopbot_drill
"""
import asyncio
import sys
from pathlib import Path

BOT_ROOT = Path(__file__).resolve().parent.parent
if str(BOT_ROOT) not in sys.path:
    sys.path.insert(0, str(BOT_ROOT))

from sqlalchemy import select  # noqa: E402

from database.manager import db_manager  # noqa: E402
from database.models import Setting  # noqa: E402
from utils.security import _get_fernet, decrypt_value  # noqa: E402

PROBE_KEY = "drill_pii_probe_phone"
EXPECTED = "+963-991-234-567"


async def main(db_name: str) -> int:
    _get_fernet()  # startup fail-fast check — the exact call main.py makes

    # Point the shared engine at the requested database (drill/scratch copy).
    url = db_manager.engine.url.set(database=db_name)
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
    engine = create_async_engine(url, echo=False)
    Session = async_sessionmaker(engine, expire_on_commit=False)

    async with Session() as session:
        ct = (await session.execute(
            select(Setting.value).where(Setting.key == PROBE_KEY)
        )).scalar()
        if ct is None:
            print(f"❌ no PII probe row found in {db_name} (seed first)")
            return 1
        pt = decrypt_value(ct)  # the bot's decryption code path
        print(f"ciphertext ({db_name}): {ct[:32]}… (len={len(ct)})")
        print(f"decrypted          : {pt}")
        if pt != EXPECTED:
            print(f"❌ MISMATCH — expected {EXPECTED}")
            return 1
        print(f"✅ PII probe in {db_name} decrypts via the bot code path "
              f"(ENCRYPTION_KEYS valid on restored ciphertext)")
    await engine.dispose()
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(2)
    sys.exit(asyncio.run(main(sys.argv[1])))
