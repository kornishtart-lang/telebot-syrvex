"""Startup validation for ENCRYPTION_KEY / ENCRYPTION_KEYS.

Run this BEFORE the bot starts accepting updates. Exits with code 1 if the
key is missing or invalid, so it can be used as a pre-start step in a systemd
unit, Dockerfile CMD, or CI pipeline:

    # Dockerfile
    CMD ["python", "scripts/verify_encryption_key.py", "&&", "python", "main.py"]

    # systemd unit
    ExecStartPre=/app/bot/scripts/verify_encryption_key.py
    ExecStart=/app/bot/main.py

    # CI
    - run: python bot/scripts/verify_encryption_key.py

Spec: phase_1_encryption_keys.md §4 VULN-1.8.

Note on main.py integration: main.py is in the Phase 1 PROTECTED list
(spec §1.2) and therefore was NOT modified to call this script. Instead,
config/settings.py runs equivalent validation at import time (VULN-1.10),
which main.py triggers via `from config import settings` at line 10. This
standalone script is provided for operators who want a separate pre-start
sanity check or for CI pipelines that don't import the bot.
"""
import os
import sys


def validate_encryption_key() -> None:
    """Validate ENCRYPTION_KEYS/ENCRYPTION_KEY env vars. sys.exit(1) on failure."""
    keys_str = os.getenv("ENCRYPTION_KEYS", "").strip() or os.getenv("ENCRYPTION_KEY", "").strip()
    if not keys_str:
        print(
            "FATAL: ENCRYPTION_KEYS/ENCRYPTION_KEY is not set. "
            "Generate with: "
            "python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\"",
            file=sys.stderr,
        )
        sys.exit(1)

    keys = [k.strip() for k in keys_str.split(",") if k.strip()]
    if not keys:
        print("FATAL: ENCRYPTION_KEYS parsed to empty list.", file=sys.stderr)
        sys.exit(1)

    try:
        from cryptography.fernet import Fernet
    except ImportError:
        print(
            "FATAL: cryptography package is not installed. "
            "Install with: pip install cryptography",
            file=sys.stderr,
        )
        sys.exit(1)

    for i, key in enumerate(keys):
        if len(key) != 44:
            print(
                f"FATAL: ENCRYPTION_KEYS[{i}] is {len(key)} chars, expected 44. "
                f"Generate a new key with Fernet.generate_key().",
                file=sys.stderr,
            )
            sys.exit(1)
        try:
            f = Fernet(key.encode("utf-8"))
            f.decrypt(f.encrypt(b"__probe__"))  # round-trip probe
        except Exception as e:
            print(
                f"FATAL: ENCRYPTION_KEYS[{i}] is not a valid Fernet key: {e}",
                file=sys.stderr,
            )
            sys.exit(1)

    print(f"OK: {len(keys)} Fernet key(s) validated.")


if __name__ == "__main__":
    validate_encryption_key()
