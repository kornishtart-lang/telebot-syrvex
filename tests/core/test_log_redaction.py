"""
tests/core/test_log_redaction.py — utils.log_redaction tests (cross-cutting).

[Phase 3 / Section C / Split] Extracted from ``tests/proxy/test_phase5_provider.py``.

What was moved (12 tests):
  - VULN-5.1 redact_sensitive (6 tests) — utils.log_redaction.redact_sensitive
  - VULN-5.7 redact_pii       (6 tests) — utils.log_redaction.redact_pii +
                                          services.notification_service._log_to_channel_impl (PII integration)

What was kept in tests/proxy/test_phase5_provider.py (39 tests):
  - VULN-5.1 httpx_loggers_pinned_to_warning (1 test)  — imports proxy provider-client domain (deleted Phase 7)
  - VULN-5.2 bandwidth semantics          (2 tests)   — proxy provider-integration domain (deleted Phase 7)
  - VULN-5.3 _parse_provider_datetime      (8 tests)   — proxy provider-integration domain (deleted Phase 7)
  - VULN-5.4 webhook handler              (6 tests, all skipped) — monitoring.webhook (proxycheap webhook)
  - VULN-5.5 extend_period retry          (4 tests)   — proxy provider-client domain (deleted Phase 7)
  - VULN-5.6 admin alert rate limiting     (4 tests)   — services.notification_admin_alerts (kept here because
                                                          the tests patch ``proxy shared admin-notifier (deleted Phase 7)``)
  - VULN-5.8 Sentry before_send scrubber   (6 tests)   — utils.observability._sentry_before_send (could be moved
                                                          later, but the brief only mentioned utils.log_redaction)
  - VULN-5.9 requirements.txt pins          (5 tests)  — tests requirements.txt directly (could be moved later)
  - VULN-5.10 validation_uses_temp_client  (2 tests)   — proxy provider-client domain (deleted Phase 7)
  - test_phase5_all_modified_files_compile (1 test)    — proxy-specific module imports

The moved tests import only from ``utils.log_redaction`` and
``services.notification_service`` — no ``proxy module (deleted Phase 7)`` / ``sms module (deleted Phase 7)`` imports.
"""
from __future__ import annotations

import os
import sys
from unittest.mock import MagicMock, patch

import pytest

BOT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if BOT_ROOT not in sys.path:
    sys.path.insert(0, BOT_ROOT)


# ─── VULN-5.1: redact_sensitive ────────────────────────────────────────────

def test_vuln_5_1_redact_sensitive_strips_api_keys():
    from utils.log_redaction import redact_sensitive
    text = "X-Api-Key: mysecret123\nX-Api-Secret: topsecret456"
    out = redact_sensitive(text)
    assert "[REDACTED]" in out
    assert "mysecret123" not in out
    assert "topsecret456" not in out


def test_vuln_5_1_redact_sensitive_strips_bearer_tokens():
    from utils.log_redaction import redact_sensitive
    text = "Authorization: Bearer abc.def.ghi-token"
    out = redact_sensitive(text)
    assert "[REDACTED]" in out
    assert "abc.def.ghi-token" not in out


def test_vuln_5_1_redact_sensitive_strips_json_secrets():
    from utils.log_redaction import redact_sensitive
    text = '{"api_key": "sk_live_xyz", "password": "p@ss"}'
    out = redact_sensitive(text)
    assert "[REDACTED]" in out
    assert "sk_live_xyz" not in out
    assert "p@ss" not in out


def test_vuln_5_1_redact_sensitive_strips_bot_token_pattern():
    from utils.log_redaction import redact_sensitive
    text = "Bot token leaked: 1234567890:AAHf_xxxxxxxxxxxxxxxxxxxxxxxxxxx"
    out = redact_sensitive(text)
    assert "AAHf_xxxxxxxxxxxxxxxxxxxxxxxxxxx" not in out
    assert "[REDACTED]" in out


def test_vuln_5_1_redact_sensitive_truncates_long_input():
    from utils.log_redaction import redact_sensitive
    text = "x" * 5000
    out = redact_sensitive(text, max_len=200)
    assert len(out) <= 200


def test_vuln_5_1_redact_sensitive_handles_non_string():
    from utils.log_redaction import redact_sensitive
    assert redact_sensitive(None) == ""
    assert redact_sensitive(12345) == "12345"
    assert redact_sensitive(b"bytes-input") == "bytes-input"


# ─── VULN-5.7: PII redaction in LOG_CHANNEL ────────────────────────────────

def test_vuln_5_7_redact_pii_telegram_id():
    from utils.log_redaction import redact_pii
    text = "user 123456789 purchased proxy X"
    out = redact_pii(text)
    assert "123456789" not in out
    assert "[TELEGRAM_ID]" in out


def test_vuln_5_7_redact_pii_email():
    from utils.log_redaction import redact_pii
    text = "contact: john.doe@example.com"
    out = redact_pii(text)
    assert "john.doe@example.com" not in out
    assert "[EMAIL]" in out


def test_vuln_5_7_redact_pii_phone():
    from utils.log_redaction import redact_pii
    text = "phone: +14155551234"
    out = redact_pii(text)
    assert "+14155551234" not in out
    assert "[PHONE]" in out


def test_vuln_5_7_redact_pii_ip():
    from utils.log_redaction import redact_pii
    text = "from ip 8.8.8.8"
    out = redact_pii(text)
    assert "8.8.8.8" not in out
    assert "[IP]" in out


def test_vuln_5_7_redact_pii_preserves_short_ids():
    """6-digit order IDs (not PII) should NOT be redacted."""
    from utils.log_redaction import redact_pii
    text = "order #123456 confirmed"
    out = redact_pii(text)
    assert "123456" in out  # 6 digits = order id, kept


@pytest.mark.asyncio
async def test_vuln_5_7_log_to_channel_impl_redacts_pii():
    """log_to_channel_impl applies redact_pii — [FIX log-channel] مع تحديث
    VULN-5.7: معرف التيليجرام (9-10 خانات) يبقى مرئياً في قناة سجلات التاجر
    (بيانات تشغيلية ضرورية لمعرفة صاحب الطلب)، بينما تبقى بقية أنماط PII
    (إيميل/هاتف/IP/بطاقة) منقّاة دائماً."""
    from services.notification_service import NotificationService
    captured = []
    bot = MagicMock()
    async def fake_send(chat_id, text, parse_mode="HTML"):
        captured.append(text)
    bot.send_message = fake_send
    with patch("services.notification_service.LOG_CHANNEL_ID", 999):
        await NotificationService._log_to_channel_impl(
            bot, "user 123456789 bought proxy — email: john@example.com"
        )
    assert len(captured) == 1
    # [FIX log-channel] المعرف التيليجرامي يبقى مرئياً للتاجر في قناته
    assert "123456789" in captured[0]
    assert "[TELEGRAM_ID]" not in captured[0]
    # بقية PII تبقى منقّاة كما هي
    assert "john@example.com" not in captured[0]
    assert "[EMAIL]" in captured[0]
