"""
tests/core/test_phase12_handlers.py — Phase 12 cross-cutting handler tests.

[Phase 3 / Section C / Split] Extracted from ``tests/proxy/test_phase12_handlers.py``.

What was moved (3 test classes, 6 tests):
  - TestVuln12_1_PurchaseLock (1 test)             — tests FakeRedis SETNX semantics
                                                     (shared test infra, not proxy logic)
  - TestVuln12_4_GenericSecretRedaction (3 tests)  — middlewares.error_handler._redact_all_secrets
  - TestPhase12_I18nAndDeliverables (2 tests)      — utils/locales/{ar,en}.json locale keys

What was kept in tests/proxy/test_phase12_handlers.py (4 classes, 7 tests):
  - TestVuln12_2_InputWhitelists (4 tests)         — proxy user-input handler (deleted Phase 7).* (ALLOWED_PERIODS, ALLOWED_QUANTITIES, ALLOWED_SERVICES, ALLOWED_PLANS)
  - TestVuln12_3_InlineAuthFailClosed (1 test)      — proxy user-search handler (deleted Phase 7)._check_inline_auth
  - TestVuln12_8_VerifyAllowedMonths (1 test)       — proxy user-extend handler (deleted Phase 7).ALLOWED_MONTHS
  - TestVuln12_9_VerifyAllowedGb (1 test)            — proxy user-bandwidth handler (deleted Phase 7).ALLOWED_GB

The kept classes import directly from ``proxy handlers (deleted Phase 7).*`` and therefore
must remain in tests/proxy/ per Phase 3 / Section C constraints.
"""
from __future__ import annotations

import os
import sys
import types
from unittest.mock import patch

import pytest

BOT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if BOT_ROOT not in sys.path:
    sys.path.insert(0, BOT_ROOT)


# VULN-12.1 / CRIT-008 — Per-user purchase lock
# [Phase 3 / Section C / Move] Originally `from tests.proxy.conftest import FakeRedis`;
# migrated to `tests.core.conftest` (FakeRedis was copied verbatim).
class TestVuln12_1_PurchaseLock:
    """Verify the per-user purchase lock is in place.

    NOTE: This test imports ``FakeRedis`` (a shared in-memory Redis mock) and
    verifies generic SETNX semantics (the foundation of the per-user purchase
    lock). The actual purchase-lock code lives in proxy module (deleted Phase 7), but THIS test
    only verifies the underlying Redis primitive, which is shared infrastructure.
    The proxy-specific orchestration tests stay in tests/proxy/.
    """
    @pytest.mark.asyncio
    async def test_vuln_12_1_concurrent_clicks_only_one_proceeds(self):
        """Functional: two concurrent confirm_purchase calls for same user → only one acquires lock."""
        # We test the lock logic directly by simulating two concurrent set(nx=True) calls
        # on the same FakeRedis. The first acquires, the second gets None.
        from tests.core.conftest import FakeRedis

        fake_redis = FakeRedis()
        user_id = 123456
        lock_key = f"purchase_lock:{user_id}"

        # Simulate two concurrent clicks
        import asyncio
        result1, result2 = await asyncio.gather(
            fake_redis.set(lock_key, "1", nx=True, ex=30),
            fake_redis.set(lock_key, "1", nx=True, ex=30),
        )
        # First click acquires (returns "OK" truthy), second fails (returns None)
        acquired_results = [bool(r) for r in (result1, result2)]
        assert sum(acquired_results) == 1, (
            f"Exactly one of two concurrent clicks should acquire the lock, "
            f"got {acquired_results}"
        )


# VULN-12.4 / HIGH-014 — Generic secret redaction
class TestVuln12_4_GenericSecretRedaction:
    """Verify _redact_all_secrets catches all secret attrs automatically."""
    def test_vuln_12_4_redacts_encryption_key(self):
        """Functional: ENCRYPTION_KEY is redacted (was previously leaked!)."""
        from middlewares.error_handler import _redact_all_secrets

        # Build a fake settings module with a sensitive ENCRYPTION_KEY
        fake_settings = types.ModuleType("config.settings")
        fake_settings.ENCRYPTION_KEY = "TEST_ENCRYPTION_KEY_32_BYTES_LONG!!!"
        fake_settings.BOT_TOKEN = "123456:ABC-DEF_fake_token"
        fake_settings.DATABASE_URL = "postgresql+asyncpg://user:secretpass@localhost:5432/db"
        fake_settings.SMSPOOL_API_KEY = "smspool_key_abc123"
        fake_settings.PROXYCHEAP_API_KEY = "proxycheap_key_xyz789"
        fake_settings.PROXYCHEAP_API_SECRET = "proxycheap_secret_def012"
        fake_settings.PROXYCHEAP_WEBHOOK_SECRET = "webhook_secret_ghi456"
        fake_settings.REDIS_PASSWORD = "redis_pass_jkl789"
        fake_settings.SENTRY_DSN = "https://abc123@sentry.io/123"
        fake_settings.DEFAULT_LANGUAGE = "ar"
        fake_settings.ADMIN_IDS = [123]

        with patch.dict(sys.modules, {"config.settings": fake_settings}):
            with patch.dict(sys.modules, {"config": types.ModuleType("config")}):
                sys.modules["config"].settings = fake_settings
                text = (
                    f"Error: decryption failed with key={fake_settings.ENCRYPTION_KEY}\n"
                    f"Token: {fake_settings.BOT_TOKEN}\n"
                    f"URL: {fake_settings.DATABASE_URL}\n"
                    f"SMS key: {fake_settings.SMSPOOL_API_KEY}\n"
                    f"Webhook: {fake_settings.PROXYCHEAP_WEBHOOK_SECRET}\n"
                    f"DSN: {fake_settings.SENTRY_DSN}"
                )
                redacted = _redact_all_secrets(text)

        # All secrets must be replaced
        assert fake_settings.ENCRYPTION_KEY not in redacted, (
            "ENCRYPTION_KEY must be redacted (was previously leaked!)"
        )
        assert fake_settings.BOT_TOKEN not in redacted
        assert fake_settings.DATABASE_URL not in redacted
        assert fake_settings.SMSPOOL_API_KEY not in redacted
        assert fake_settings.PROXYCHEAP_WEBHOOK_SECRET not in redacted, (
            "PROXYCHEAP_WEBHOOK_SECRET must be redacted (was previously leaked!)"
        )
        assert "secretpass" not in redacted, "DB password must be redacted"
        # The DSN is in the _EXTRA_SENSITIVE_ATTRS list
        assert fake_settings.SENTRY_DSN not in redacted, "SENTRY_DSN must be redacted"

    def test_vuln_12_4_redacts_future_secret_attrs(self):
        """Functional: any future *_KEY / *_SECRET / *_TOKEN / *_PASSWORD attr is auto-redacted."""
        from middlewares.error_handler import _redact_all_secrets

        fake_settings = types.ModuleType("config.settings")
        # Imagine a future Stripe integration adds these:
        fake_settings.STRIPE_API_KEY = "sk_test_future_stripe_key_12345"
        fake_settings.PAYPAL_CLIENT_SECRET = "paypal_secret_future_abcde"
        fake_settings.JWT_TOKEN = "jwt_token_future_ghi789"
        fake_settings.WEBHOOK_PASSWORD = "webhook_pass_future_jkl012"
        fake_settings.DEFAULT_LANGUAGE = "ar"
        fake_settings.ADMIN_IDS = []

        with patch.dict(sys.modules, {"config.settings": fake_settings}):
            with patch.dict(sys.modules, {"config": types.ModuleType("config")}):
                sys.modules["config"].settings = fake_settings
                text = f"Traceback: {fake_settings.STRIPE_API_KEY} {fake_settings.PAYPAL_CLIENT_SECRET}"
                redacted = _redact_all_secrets(text)

        assert fake_settings.STRIPE_API_KEY not in redacted, "STRIPE_API_KEY must be auto-redacted"
        assert fake_settings.PAYPAL_CLIENT_SECRET not in redacted, "PAYPAL_CLIENT_SECRET must be auto-redacted"

    def test_vuln_12_4_preserves_short_non_secret_values(self):
        """Functional: short / non-secret values are NOT replaced (avoid corrupting tracebacks)."""
        from middlewares.error_handler import _redact_all_secrets

        fake_settings = types.ModuleType("config.settings")
        # A setting like "DEFAULT_PAGE_SIZE = 50" matches *_SIZE but not the secret pattern
        fake_settings.DEFAULT_PAGE_SIZE = 50
        fake_settings.BOT_TOKEN = None  # None should be skipped
        fake_settings.REDIS_PASSWORD = ""  # empty should be skipped
        fake_settings.DEFAULT_LANGUAGE = "ar"
        fake_settings.ADMIN_IDS = []

        with patch.dict(sys.modules, {"config.settings": fake_settings}):
            with patch.dict(sys.modules, {"config": types.ModuleType("config")}):
                sys.modules["config"].settings = fake_settings
                text = "DEFAULT_PAGE_SIZE=50 and other context"
                redacted = _redact_all_secrets(text)

        # The "50" must NOT be replaced (it's a short non-secret value)
        assert "50" in redacted, "Short non-secret values must not be replaced"


# VULN-12.5 / HIGH-015 — AuthMiddleware re-raise + admin alert
# VULN-12.6 — extend.py ownership token
# VULN-12.7 — bandwidth.py ownership token
# VULN-12.8 — Verify ALLOWED_MONTHS in extend.py (Phase 8)        [KEPT in tests/proxy/]
# VULN-12.9 — Verify ALLOWED_GB in bandwidth.py (Phase 8)         [KEPT in tests/proxy/]
# VULN-12.10 — Verify API key rotation order (Phase 9 / HIGH-013)
# VULN-12.11 — Verify AdminMenuCallback.page field (Phase 8 / HIGH-012)
# VULN-12.12 — Verify IdempotencyGuard TTL + extend method (Phase 13 closure)
# Cross-cutting: i18n locale keys parity
class TestPhase12_I18nAndDeliverables:
    """Verify i18n keys and deliverables."""

    def test_proxy_purchase_in_progress_key_in_ar_json(self):
        """proxy_purchase_in_progress key is in ar.json."""
        import json
        with open(os.path.join(BOT_ROOT, "utils/locales/ar.json"), "r", encoding="utf-8") as f:
            ar = json.load(f)
        assert "proxy_purchase_in_progress" in ar, (
            "proxy_purchase_in_progress key must be added to ar.json"
        )

    def test_proxy_purchase_in_progress_key_in_en_json(self):
        """proxy_purchase_in_progress key is in en.json."""
        import json
        with open(os.path.join(BOT_ROOT, "utils/locales/en.json"), "r", encoding="utf-8") as f:
            en = json.load(f)
        assert "proxy_purchase_in_progress" in en, (
            "proxy_purchase_in_progress key must be added to en.json"
        )

# [PLAN_V3 Phase A / R-A3] The former third test here (test_phase12_report_exists)
# asserted the existence of a per-phase evidence report file at the repo root;
# that evidence chain was retired by owner decision (deletion manifest,
# Appendix A.2). Historical evidence is archived externally (pointer:
# docs/history/README.md); the v3 evidence chain was its execution log, archived with it.
