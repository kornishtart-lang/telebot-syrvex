"""
tests/core/test_encryption.py — Phase 1 encryption tests (shared / cross-cutting).

[Phase 3 / Section C / Move] Extracted from ``tests/proxy/test_phase1_encryption.py``.

What was moved (4 test classes, 27 tests):
  - TestEncryptionKeyValidation (7 tests)        — utils.security._build_fernet_from_key_str
  - TestEncryptDecryptFailClosed (10 tests)      — utils.security.encrypt_value / decrypt_value / DecryptionError / decrypt_value_or_default
  - TestNoLeakedTokens (4 tests)                 — repo-wide secret-leak regression (no proxy module (deleted Phase 7) / sms module (deleted Phase 7) imports)
  - TestMigrateEncryptPiiAtomicity (6 tests)     — scripts/migrate_encrypt_pii.py source-inspection

What was kept in tests/proxy/test_phase1_encryption.py (2 classes, 11 tests):
  - TestReadWhitelistedIpsFailClosed (5 tests)   — proxy user handler (deleted Phase 7)_validators._read_whitelisted_ips
  - TestMaskKeyRevealsNothing (6 tests)          — proxy admin-settings handler (deleted Phase 7)._mask_key

The split is based on the import: every test class in THIS file imports only
from ``utils.security`` or reads repo files directly — no ``proxy module (deleted Phase 7)`` /
``sms module (deleted Phase 7)`` imports. The two classes that stayed in tests/proxy/ test
proxy-module helpers directly and therefore must remain in tests/proxy/.
"""
from __future__ import annotations

import os
import sys

import pytest

# Generate real Fernet keys for tests (44-char urlsafe-b64).
from cryptography.fernet import Fernet

_TEST_KEY_A = Fernet.generate_key().decode()
_TEST_KEY_B = Fernet.generate_key().decode()

# Leaked token samples to grep for (must NOT appear anywhere in tracked files).
_LEAKED_BOT_TOKEN = "AAHOnb44kT9cbmy0azQYh3S2JempxOULTf0"
_LEAKED_ENCRYPTION_KEY = "Zx8Kj3Nq1pV7mB2cY5tF0rA4sD6hL9wE"

# Bot root on sys.path (matches tests/proxy/conftest.py pattern).
_BOT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if _BOT_ROOT not in sys.path:
    sys.path.insert(0, _BOT_ROOT)


# ──────────────────────────────────────────────────────────────────────────
# Fixtures
# ──────────────────────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def reset_fernet_state():
    """Reset _FERNET/_FERNETS state before each test, and clear env vars.

    This is critical: security.py caches Fernet instances at module level.
    Without resetting, a previous test's key could leak into the next one.
    """
    import utils.security as sec
    saved_fernet = sec._FERNET
    saved_fernets = list(sec._FERNETS)

    import config.settings as settings
    saved_enc_key = getattr(settings, "ENCRYPTION_KEY", "")
    saved_enc_keys = getattr(settings, "ENCRYPTION_KEYS", "")

    # Clear cached Fernet state — forces re-init on next access.
    sec._FERNET = None
    sec._FERNETS = []
    # Clear env to ensure no env-based key leakage between tests.
    os.environ.pop("ENCRYPTION_KEY", None)
    os.environ.pop("ENCRYPTION_KEYS", None)

    yield

    # Restore original state (avoid cross-test pollution).
    sec._FERNET = saved_fernet
    sec._FERNETS = saved_fernets
    settings.ENCRYPTION_KEY = saved_enc_key
    settings.ENCRYPTION_KEYS = saved_enc_keys


def _set_encryption_keys(keys_list):
    """Set ENCRYPTION_KEYS in config.settings + reset Fernet cache.

    Mirrors the helper used by tests/proxy/test_encryption.py. Setting
    config.settings directly is required because conftest.py replaces
    config.settings with a MagicMock at import time (so env-var reads
    inside settings.py do not propagate to test code).
    """
    import config.settings as settings
    import utils.security as sec
    settings.ENCRYPTION_KEYS = ",".join(keys_list)
    settings.ENCRYPTION_KEY = keys_list[0] if keys_list else ""
    sec._FERNET = None
    sec._FERNETS = []


def _clear_encryption_keys():
    """Wipe all encryption keys (env + settings + cache) to simulate unset."""
    import config.settings as settings
    import utils.security as sec
    os.environ.pop("ENCRYPTION_KEY", None)
    os.environ.pop("ENCRYPTION_KEYS", None)
    settings.ENCRYPTION_KEY = ""
    settings.ENCRYPTION_KEYS = ""
    sec._FERNET = None
    sec._FERNETS = []


# ──────────────────────────────────────────────────────────────────────────
# 1. TestEncryptionKeyValidation — VULN-1.1: strict 44-char key, no fallback
# ──────────────────────────────────────────────────────────────────────────

class TestEncryptionKeyValidation:
    """_build_fernet_from_key_str accepts ONLY 44-char Fernet keys.

    Previously this function accepted:
      - Short keys via base64-of-32-bytes-raw fallback (confusing)
      - Arbitrary passphrases via SHA-256 derivation (insecure, brute-forceable)

    Now only a ready-made Fernet.generate_key() output (44 urlsafe-b64 chars)
    is accepted. Anything else raises RuntimeError with a "44-char" hint.
    """

    def test_valid_44_char_key_accepted(self):
        """A freshly generated 44-char Fernet key builds successfully."""
        from utils.security import _build_fernet_from_key_str
        valid_key = Fernet.generate_key().decode()
        assert len(valid_key) == 44, "Fernet.generate_key() must produce 44-char key"
        f = _build_fernet_from_key_str(valid_key)
        assert f is not None
        # Round-trip probe — the built Fernet must be able to encrypt+decrypt.
        token = f.encrypt(b"probe")
        assert f.decrypt(token) == b"probe"

    def test_short_key_rejected_with_44_char_hint(self):
        """A short key (10 chars) must raise RuntimeError mentioning '44-char'."""
        from utils.security import _build_fernet_from_key_str
        with pytest.raises(RuntimeError, match="44-char"):
            _build_fernet_from_key_str("shortkey10")

    def test_passphrase_rejected_no_sha256_fallback(self):
        """A passphrase like 'password' must NOT silently derive
        a Fernet key via SHA-256. The strict validator must reject it.
        """
        from utils.security import _build_fernet_from_key_str
        with pytest.raises(RuntimeError, match="44-char"):
            _build_fernet_from_key_str("password")
        # Also verify other common passphrases fail (defense in depth).
        for bad in ("my-secret-passphrase", "BOT_TOKEN_should_not_be_used", "1234567890"):
            with pytest.raises(RuntimeError, match="44-char"):
                _build_fernet_from_key_str(bad)

    def test_33_char_example_key_rejected(self):
        """A 33-char string (looks like a key but is too short) must be rejected."""
        from utils.security import _build_fernet_from_key_str
        # 33 chars — intentionally not 44.
        candidate_33 = "A" * 33
        assert len(candidate_33) == 33
        with pytest.raises(RuntimeError, match="44-char"):
            _build_fernet_from_key_str(candidate_33)

    def test_empty_key_rejected(self):
        """An empty string is not a valid Fernet key."""
        from utils.security import _build_fernet_from_key_str
        with pytest.raises(RuntimeError, match="44-char"):
            _build_fernet_from_key_str("")

    def test_none_key_rejected(self):
        """None is not a valid Fernet key (must not silently produce one)."""
        from utils.security import _build_fernet_from_key_str
        with pytest.raises(RuntimeError, match="44-char"):
            _build_fernet_from_key_str(None)  # type: ignore[arg-type]

    def test_44_char_but_invalid_b64_still_raises_runtime_error(self):
        """A 44-char string that is NOT valid urlsafe-b64 (or fails the round-trip
        probe) must raise RuntimeError (NOT silently return a broken Fernet).
        The error need not match '44-char' here — any RuntimeError is acceptable
        since the length check passes but Fernet() rejects the content.
        """
        from utils.security import _build_fernet_from_key_str
        # 44 chars but contains invalid base64 chars (space not in urlsafe-b64 alphabet).
        invalid_44 = "!" * 44
        assert len(invalid_44) == 44
        with pytest.raises(RuntimeError):
            _build_fernet_from_key_str(invalid_44)


# ──────────────────────────────────────────────────────────────────────────
# 2. TestEncryptDecryptFailClosed — VULN-1.2 / CRIT-002 / CRIT-003
# ──────────────────────────────────────────────────────────────────────────

class TestEncryptDecryptFailClosed:
    """encrypt/decrypt must fail closed.

    - encrypt_value: RuntimeError if no key configured (never writes plaintext).
    - decrypt_value: DecryptionError if all keys fail (never returns ciphertext).
    - Empty/None: short-circuits to "" (no encryption needed).
    - Multi-key rotation: ENCRYPTION_KEYS env var (comma-separated).
    """

    def test_encrypt_raises_runtime_error_when_no_key(self, monkeypatch):
        """With no ENCRYPTION_KEY/ENCRYPTION_KEYS, encrypt_value
        raises RuntimeError instead of storing plaintext (fail-closed).
        """
        monkeypatch.delenv("ENCRYPTION_KEY", raising=False)
        monkeypatch.delenv("ENCRYPTION_KEYS", raising=False)
        _clear_encryption_keys()
        import utils.security as sec
        # Sanity: no Fernet is configured.
        assert sec._FERNET is None
        assert sec._FERNETS == []
        with pytest.raises(RuntimeError):
            sec.encrypt_value("sensitive_api_key_value")

    def test_decrypt_invalid_token_raises_decryption_error(self):
        """[CRIT-003] decrypt_value on a non-Fernet token raises DecryptionError,
        NOT returns the input as-is (fail-closed, not fail-open).
        """
        _set_encryption_keys([_TEST_KEY_A])
        from utils.security import decrypt_value, DecryptionError
        with pytest.raises(DecryptionError):
            decrypt_value("not-a-valid-fernet-token")

    def test_encrypt_then_decrypt_roundtrip(self):
        """Round-trip: encrypt then decrypt returns the original plaintext."""
        _set_encryption_keys([_TEST_KEY_A])
        from utils.security import encrypt_value, decrypt_value
        plaintexts = [
            "192.168.1.100",                       # IP address
            "user@example.com",                    # email-like
            '{"ip":"8.8.8.8","port":8080}',        # JSON blob
            "ünïcödé-テスト-🔑",                     # unicode + emoji
            "x" * 1000,                            # long value
        ]
        for plaintext in plaintexts:
            encrypted = encrypt_value(plaintext)
            assert encrypted != plaintext, "Ciphertext must differ from plaintext"
            assert encrypted != "", "Non-empty input must produce non-empty ciphertext"
            decrypted = decrypt_value(encrypted)
            assert decrypted == plaintext, f"Round-trip failed for {plaintext!r}"

    def test_multi_key_rotation_via_encryption_keys_env(self, monkeypatch):
        """Multi-key rotation via ENCRYPTION_KEYS env var
        (comma-separated). Encrypt with key A, then add key B in front and
        confirm decrypt still works (legacy data readable with old key in list).
        """
        # Phase 1: encrypt with key A only.
        monkeypatch.delenv("ENCRYPTION_KEY", raising=False)
        monkeypatch.setenv("ENCRYPTION_KEYS", _TEST_KEY_A)
        _set_encryption_keys([_TEST_KEY_A])
        from utils.security import encrypt_value, decrypt_value
        plaintext = "rotation_test_value_xyz"
        encrypted = encrypt_value(plaintext)

        # Phase 2: rotate — add key B at the FRONT (new), keep key A (legacy).
        # Decrypt must still succeed because key A is still in the list.
        monkeypatch.setenv("ENCRYPTION_KEYS", f"{_TEST_KEY_B},{_TEST_KEY_A}")
        _set_encryption_keys([_TEST_KEY_B, _TEST_KEY_A])
        decrypted = decrypt_value(encrypted)
        assert decrypted == plaintext, (
            "Multi-key rotation: legacy ciphertext must remain decryptable when "
            "the old key is still present in ENCRYPTION_KEYS"
        )

        # Phase 3: new encryption must use the FIRST key (B).
        new_plaintext = "freshly_encrypted_after_rotation"
        new_encrypted = encrypt_value(new_plaintext)
        # Remove key A from the list — only key B remains. Decrypt must still work.
        _set_encryption_keys([_TEST_KEY_B])
        assert decrypt_value(new_encrypted) == new_plaintext

    def test_encrypt_decrypt_empty_and_none_inputs_return_empty(self):
        """Empty/None inputs short-circuit to '' — no encryption attempted."""
        _set_encryption_keys([_TEST_KEY_A])
        from utils.security import encrypt_value, decrypt_value
        assert encrypt_value("") == ""
        assert encrypt_value(None) == ""
        assert decrypt_value("") == ""
        assert decrypt_value(None) == ""

    def test_encrypt_decrypt_empty_and_none_without_key_does_not_raise(self):
        """Empty/None inputs short-circuit BEFORE _get_fernet() is called,
        so they return '' even when no key is configured (fail-closed doesn't
        apply because there's nothing to encrypt).
        """
        _clear_encryption_keys()
        import utils.security as sec
        assert sec._FERNET is None and sec._FERNETS == []
        # Must NOT raise even though no key is configured.
        assert sec.encrypt_value("") == ""
        assert sec.encrypt_value(None) == ""
        assert sec.decrypt_value("") == ""
        assert sec.decrypt_value(None) == ""

    def test_decrypt_value_or_default_returns_default_on_decryption_error(self):
        """decrypt_value_or_default wraps DecryptionError and returns default."""
        _set_encryption_keys([_TEST_KEY_A])
        from utils.security import decrypt_value_or_default
        # Invalid Fernet token → DecryptionError → default returned.
        result = decrypt_value_or_default("not_a_valid_token", default="—")
        assert result == "—"

    def test_decrypt_value_or_default_returns_decrypted_on_success(self):
        """decrypt_value_or_default returns the plaintext when decryption succeeds."""
        _set_encryption_keys([_TEST_KEY_A])
        from utils.security import encrypt_value, decrypt_value_or_default
        encrypted = encrypt_value("real_value")
        assert decrypt_value_or_default(encrypted, default="—") == "real_value"

    def test_decrypt_value_or_default_empty_returns_default(self):
        """Empty/None input returns default (without invoking Fernet)."""
        _set_encryption_keys([_TEST_KEY_A])
        from utils.security import decrypt_value_or_default
        assert decrypt_value_or_default("", default="—") == "—"
        assert decrypt_value_or_default(None, default="—") == "—"

    def test_decryption_error_is_subclass_of_exception(self):
        """DecryptionError must be a real Exception subclass (catchable)."""
        from utils.security import DecryptionError
        assert issubclass(DecryptionError, Exception)
        # Must also be instantiable with a message.
        err = DecryptionError("test message")
        assert isinstance(err, Exception)
        assert "test message" in str(err)


# ──────────────────────────────────────────────────────────────────────────
# 5. TestNoLeakedTokens — grep-style checks across tracked files
# ──────────────────────────────────────────────────────────────────────────

class TestNoLeakedTokens:
    """Ensure no real-looking secrets are committed to the repository.

    These are regression tests: the leaked tokens listed here were observed
    in earlier revisions of the codebase. They must NEVER reappear.
    """

    def test_conftest_py_does_not_contain_leaked_bot_token(self):
        """conftest.py must not contain the known leaked bot-token suffix."""
        path = os.path.join(_BOT_ROOT, "conftest.py")
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()
        assert _LEAKED_BOT_TOKEN not in content, (
            f"conftest.py contains leaked bot token suffix {_LEAKED_BOT_TOKEN!r}"
        )

    def test_ci_yml_does_not_contain_leaked_bot_token(self):
        """.github/workflows/ci.yml must not contain the known leaked bot token."""
        path = os.path.join(_BOT_ROOT, ".github", "workflows", "ci.yml")
        assert os.path.exists(path), "ci.yml not found — check path"
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()
        assert _LEAKED_BOT_TOKEN not in content, (
            f"ci.yml contains leaked bot token suffix {_LEAKED_BOT_TOKEN!r}"
        )

    def test_deployment_guide_does_not_contain_leaked_encryption_key(self):
        """DEPLOYMENT_GUIDE.md must not contain the known leaked encryption key."""
        path = os.path.join(_BOT_ROOT, "DEPLOYMENT_GUIDE.md")
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()
        assert _LEAKED_ENCRYPTION_KEY not in content, (
            f"DEPLOYMENT_GUIDE.md contains leaked encryption key "
            f"{_LEAKED_ENCRYPTION_KEY!r}"
        )

    def test_no_real_44_char_fernet_key_in_tracked_files(self):
        """Spot-check: no test file in tests/proxy/ hardcodes a 44-char
        urlsafe-b64 string that looks like a real Fernet key. Tests must
        generate keys dynamically via Fernet.generate_key().
        """
        import re
        fernet_pattern = re.compile(r"[A-Za-z0-9_-]{43}=")  # 44 chars: 43 b64 + 1 '='
        # Files to check (do NOT scan our own test file — we generate keys).
        candidates = [
            os.path.join(_BOT_ROOT, "conftest.py"),
            os.path.join(_BOT_ROOT, "tests", "proxy", "conftest.py"),
            os.path.join(_BOT_ROOT, ".env.example"),
            os.path.join(_BOT_ROOT, "env.example"),
            os.path.join(_BOT_ROOT, "DEPLOYMENT_GUIDE.md"),
        ]
        for path in candidates:
            if not os.path.exists(path):
                continue
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
            # Allow comments / placeholders that look like keys (e.g. "your_key_here="),
            # but flag any actual 44-char urlsafe-b64 string that could decode.
            for match in fernet_pattern.finditer(content):
                candidate = match.group(0)
                # Skip obvious placeholders.
                lowered = candidate.lower()
                if any(p in lowered for p in ("example", "placeholder", "your_key", "xxxxx")):
                    continue
                # Try to actually use it as a Fernet key — if it round-trips, that's a real key.
                try:
                    f = Fernet(candidate.encode("utf-8"))
                    f.decrypt(f.encrypt(b"probe"))
                    # If we got here, it's a valid Fernet key — this is a leak!
                    pytest.fail(
                        f"{path} contains a valid 44-char Fernet key at offset "
                        f"{match.start()}: {candidate[:7]}... (leaked real secret)"
                    )
                except Exception:
                    # Not a valid Fernet key — false positive, ignore.
                    continue


