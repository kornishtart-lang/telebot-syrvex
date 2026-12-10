"""log_redaction — PII / secret redaction utility.



This module provides two complementary redaction primitives that are
applied BEFORE any text is written to logs, sent to shared channels,
or forwarded to external error-tracking services (Sentry):

* ``redact_sensitive`` — strips API keys, bearer tokens, passwords and
  other credentials that may appear in HTTP error bodies, header
  echoes, or response payloads returned by upstream providers.
* ``redact_pii`` — masks personally identifiable information such as
  Telegram IDs, phone numbers, email addresses, IPv4/IPv6 addresses,
  and credit-card-like digit runs before content is broadcast to a
  shared Telegram log channel.

The two helpers are intentionally kept dependency-free (stdlib ``re``
only) so they can be safely imported from any layer of the bot without
risking circular imports.

Usage::

    from utils.log_redaction import redact_sensitive, redact_pii

    logger.warning(f"upstream error: {redact_sensitive(error_body)}")
    await bot.send_message(LOG_CHANNEL_ID, redact_pii(log_text))
"""
from __future__ import annotations

import re
from typing import Any, Optional

__all__ = [
    "redact_sensitive",
    "redact_pii",
    "redact_all",
    "SENSITIVE_PATTERNS",
    "PII_PATTERNS",
    "REDACTED_PLACEHOLDER",
]

REDACTED_PLACEHOLDER = "[REDACTED]"


# ---------------------------------------------------------------------------
# Sensitive credential patterns
# ---------------------------------------------------------------------------
# These target the surface area documented in VULN-5.1 §"Expected fix":
# HTTP header lines, JSON fields that commonly carry secrets, and bearer
# tokens. Patterns are compiled once at import time.
SENSITIVE_PATTERNS: list[tuple[re.Pattern, str]] = [
    # HTTP-style header lines: "X-Api-Key: <value>", "Authorization: Bearer <tok>"
    (re.compile(r"(X-Api-Key:\s*)([^\s,;]+)", re.IGNORECASE), rf"\1{REDACTED_PLACEHOLDER}"),
    (re.compile(r"(X-Api-Secret:\s*)([^\s,;]+)", re.IGNORECASE), rf"\1{REDACTED_PLACEHOLDER}"),
    (re.compile(r"(Authorization:\s*Bearer\s+)([^\s,;]+)", re.IGNORECASE), rf"\1{REDACTED_PLACEHOLDER}"),
    (re.compile(r"(Authorization:\s*Basic\s+)([^\s,;]+)", re.IGNORECASE), rf"\1{REDACTED_PLACEHOLDER}"),
    # Cookie headers
    (re.compile(r"(Cookie:\s*)([^\r\n]+)", re.IGNORECASE), rf"\1{REDACTED_PLACEHOLDER}"),
    # JSON-style string fields: "api_key": "...", "api-key": "...", "apiSecret": "..."
    (re.compile(r'(["\'](?:api[_-]?key|api[_-]?secret|x-api-key|x-api-secret|access[_-]?token|refresh[_-]?token|client[_-]?secret|secret[_-]?key)["\']\s*:\s*["\'])([^"\']+)(["\'])', re.IGNORECASE),
     rf"\1{REDACTED_PLACEHOLDER}\3"),
    # Generic password field in JSON
    (re.compile(r'(["\']password["\']\s*:\s*["\'])([^"\']+)(["\'])', re.IGNORECASE),
     rf"\1{REDACTED_PLACEHOLDER}\3"),
    # BOT_TOKEN pattern (Telegram tokens look like 123456:ABC-DEF...)
    (re.compile(r"\b(\d{8,12}:[A-Za-z0-9_-]{30,})\b"), REDACTED_PLACEHOLDER),
    # Connection strings: postgres://user:pass@host
    (re.compile(r"(://[^:/\s]+:)([^@/\s]+)(@)", re.IGNORECASE), rf"\1{REDACTED_PLACEHOLDER}\3"),
    # Query-string style: api_key=value & api_secret=value (no quotes)
    # Captures the value up to the next & or end-of-string.
    (re.compile(r"((?:api[_-]?key|api[_-]?secret|x-api-key|x-api-secret|access[_-]?token|refresh[_-]?token|client[_-]?secret|secret[_-]?key|password)=)([^&\s]+)", re.IGNORECASE),
     rf"\1{REDACTED_PLACEHOLDER}"),
]


# ---------------------------------------------------------------------------
# PII patterns
# ---------------------------------------------------------------------------
# Calibrated for the bot's surface area: Telegram IDs (numeric, 7-10 digits),
# international phone numbers, email addresses, IPv4/IPv6, and credit-card-like
# digit runs (12-19 digits, optional spaces/dashes).
PII_PATTERNS: list[tuple[re.Pattern, str]] = [
    # Email addresses (must come before phone/ip patterns to avoid partial masking)
    (re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b"), "[EMAIL]"),
    # IPv4 addresses
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "[IP]"),
    # IPv6 addresses (simplified — matches the common compressed forms)
    (re.compile(r"\b(?:[A-Fa-f0-9]{1,4}:){2,7}[A-Fa-f0-9]{1,4}\b"), "[IP]"),
    # International phone numbers (+CC followed by 7-15 digits, spaces/dashes allowed)
    (re.compile(r"\+\d[\d\s-]{8,15}\d"), "[PHONE]"),
    # Telegram IDs: 7-10 digit standalone numbers (we keep 6-digit IDs visible
    # because they are typically product/order IDs in our DB schema, not PII).
    (re.compile(r"\b(\d{9,10})\b"), "[TELEGRAM_ID]"),
    # Credit-card-like digit runs (12-19 digits, optional separators)
    (re.compile(r"\b(?:\d[ -]?){12,19}\b"), "[CARD]"),
]


def _to_text(value: Any, max_len: Optional[int]) -> str:
    """Coerce arbitrary values to a bounded string for redaction."""
    if value is None:
        return ""
    if isinstance(value, str):
        text = value
    elif isinstance(value, (bytes, bytearray)):
        try:
            text = value.decode("utf-8", errors="replace")
        except Exception:
            text = repr(value)
    else:
        try:
            text = str(value)
        except Exception:
            text = repr(value)
    if max_len is not None and len(text) > max_len:
        text = text[:max_len]
    return text


def redact_sensitive(text: Any, max_len: int = 500) -> str:
    """Redact API keys, bearer tokens, passwords and other secrets.

    Args:
        text: Anything that can be ``str()``-ed — exception messages,
            response bodies, header echoes, etc.
        max_len: Hard cap on the returned string.  ``None`` disables the cap.

    Returns:
        A string with all sensitive patterns replaced by ``[REDACTED]``.
        Empty input returns ``""``.
    """
    out = _to_text(text, max_len)
    if not out:
        return ""
    for pattern, replacement in SENSITIVE_PATTERNS:
        out = pattern.sub(replacement, out)
    return out


def redact_pii(text: Any, max_len: int = 2000, keep_telegram_ids: bool = False) -> str:
    """Redact personally identifiable information (Telegram IDs, phones, emails, IPs).

    Args:
        text: Anything that can be ``str()``-ed — admin DM bodies, log-channel
            messages, Sentry breadcrumbs.
        max_len: Hard cap on the returned string.  ``None`` disables the cap.
        keep_telegram_ids: [FIX log-channel] True يُتخطى نمط [TELEGRAM_ID] فقط (تبقى الهواتف/الإيميلات/الآيبيات/البطاقات منقّاة). يُستخدم لقناة سجلات المتجر التي يملكها التاجر نفسه — معرف المستخدم التيليجرامي فيها بيانات تشغيلية ضرورية لتتبع الطلبات والشحن، وليس PII نحو جهة ثالثة. الافتراضي False يُبقي السلوك السابق لكل بقية الاستدعاءات.

    Returns:
        A string with all PII patterns replaced by their placeholders
        (``[TELEGRAM_ID]``, ``[PHONE]``, ``[EMAIL]``, ``[IP]``, ``[CARD]``).
        Empty input returns ``""``.
    """
    out = _to_text(text, max_len)
    if not out:
        return ""
    for pattern, replacement in PII_PATTERNS:
        # [FIX log-channel] تجاوز نمط معرف التيليجرام عند الطلب الصريح —
        # بدل أن تظهر في قناة السجلات كلمة [TELEGRAM_ID] مكان رقم المستخدم
        # فلا يستطيع التاجر معرفة صاحب الطلب أو إتمامه. بقية الأنماط
        # (هاتف/إيميل/IP/بطاقة) تبقى منقّاة دائماً.
        if keep_telegram_ids and replacement == "[TELEGRAM_ID]":
            continue
        out = pattern.sub(replacement, out)
    return out


def redact_all(text: Any, max_len: int = 1000) -> str:
    """Convenience: apply ``redact_sensitive`` then ``redact_pii``.

    Useful for Sentry ``before_send`` hooks where the same payload may
    contain both credential echoes (from upstream responses) and PII
    (from end-user context).  Sensitive patterns are applied first so
    that masked tokens don't accidentally match the Telegram ID pattern.
    """
    return redact_pii(redact_sensitive(text, max_len=max_len), max_len=max_len)
