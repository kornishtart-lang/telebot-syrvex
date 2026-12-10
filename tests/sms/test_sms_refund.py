"""tests/sms/test_sms_refund.py — SMS Refund Idempotency & Guard Tests.

Documents the VULN NEW-B3-1 gap: `SmsService._refund_and_cancel` has NO
`is_refunded` guard (unlike proxy's `_refund_and_cancel`). Calling it twice
on the same order credits the wallet twice. We mark these as xfail to
document the bug without breaking the suite.

Also tests:
  - sms_cancel handler idempotency (HAS guard — second call does not refund)
  - sms_refresh handler terminal-status idempotency (HAS guard)
  - sms_cancel with is_refunded=True pre-set (no refund)
  - sms_admin.py has NO admin refund handler (gap documentation)
"""
from __future__ import annotations

import inspect
import os
import sys
from datetime import datetime, timezone, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# Ensure bot root is on sys.path
BOT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if BOT_ROOT not in sys.path:
    sys.path.insert(0, BOT_ROOT)


# ── Encryption key setup (needed for sms_refresh on COMPLETED path) ──────
try:
    from cryptography.fernet import Fernet
    _TEST_KEY = Fernet.generate_key().decode()
except ImportError:
    _TEST_KEY = ""


@pytest.fixture(autouse=True)
def _setup_sms_encryption_key():
    """Set ENCRYPTION_KEYS/ENCRYPTION_KEY in config.settings for sms_refresh path."""
    import config.settings as settings
    import utils.security as sec

    saved_fernet = sec._FERNET
    saved_fernets = list(sec._FERNETS)
    saved_enc_key = getattr(settings, "ENCRYPTION_KEY", "")
    saved_enc_keys = getattr(settings, "ENCRYPTION_KEYS", "")

    settings.ENCRYPTION_KEY = _TEST_KEY
    settings.ENCRYPTION_KEYS = _TEST_KEY
    sec._FERNET = None
    sec._FERNETS = []

    yield

    sec._FERNET = saved_fernet
    sec._FERNETS = saved_fernets
    settings.ENCRYPTION_KEY = saved_enc_key
    settings.ENCRYPTION_KEYS = saved_enc_keys


# ── Helper to build a SmsOrderSummary-shaped mock ────────────────────────
def _make_order_summary(
    *, order_id: int = 1, status: str = "WAITING_SMS",
    price_cents: int = 100, provider_id: str = "smspool",
    provider_order_id: str = "ext_1", smspool_order_id: str = "ext_1",
    phone_number: str = "+1234567890", sms_code: str = None,
    service_name: str = "WhatsApp",
):
    """Build a SmsOrderSummary dataclass instance for handler tests."""
    from modules.sms.services.sms_types import SmsOrderSummary
    return SmsOrderSummary(
        id=order_id,
        service_name=service_name,
        phone_number=phone_number,
        sms_code=sms_code,
        status=status,
        price_cents=price_cents,
        created_at=datetime.now(timezone.utc),
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
        smspool_order_id=smspool_order_id,
        is_refunded=False,
        provider_order_id=provider_order_id,
        provider_id=provider_id,
    )


def _build_callback(user_id: int = 111222):
    """Build a CallbackQuery mock with all methods used by sms_cancel/refresh."""
    cb = AsyncMock()
    cb.answer = AsyncMock()
    cb.from_user = MagicMock(id=user_id, username="sms_user", language_code="ar")
    cb.message = MagicMock()
    cb.message.edit_text = AsyncMock()
    cb.message.edit_reply_markup = AsyncMock()
    cb.message.answer = AsyncMock()
    return cb


# ═══════════════════════════════════════════════════════════════════════
# TestSMSRefundIdempotency
# ═══════════════════════════════════════════════════════════════════════
class TestSMSRefundIdempotency:
    """Idempotency of SMS refund paths."""

    @pytest.mark.xfail(
        reason="VULN NEW-B3-1: SMS _refund_and_cancel has no is_refunded guard — known bug",
        strict=False,
    )
    @pytest.mark.asyncio
    async def test_double_refund_call_does_not_double_credit(
        self, sms_mock_db, sms_mock_provider
    ):
        """Calling `_refund_and_cancel` twice should NOT credit the wallet twice.

        VULN NEW-B3-1: The SMS `_refund_and_cancel` lacks the `is_refunded`
        guard that exists in the proxy equivalent. This xfail test documents
        the bug: the second call WILL credit again (balance += 2*price).

        If a future phase fixes this (adds the guard), the assertion
        `balance == 10100` will pass and the test will XPASS — strict=False
        ensures that does not break the suite.
        """
        from modules.sms.services.sms_service import sms_service

        user_id = 111222
        await sms_mock_db.add_user(telegram_id=user_id, balance=10000)
        # Pre-existing order in WAITING_SMS state (already paid for).
        # Balance is 10000 (no deduct — simulates post-purchase state).
        await sms_mock_db.add_sms_order(
            id=1, user_id=user_id, status="WAITING_SMS", price_cents=100,
            provider_order_id="ext_1",
        )

        # Call _refund_and_cancel twice on the same order
        await sms_service._refund_and_cancel(
            user_id=user_id, order_id=1, price_cents=100,
            reason="test refund 1",
        )
        await sms_service._refund_and_cancel(
            user_id=user_id, order_id=1, price_cents=100,
            reason="test refund 2",
        )

        balance = await sms_mock_db.get_balance(user_id)
        # EXPECTED IF GUARD EXISTED: balance == 10100 (only one refund).
        # ACTUAL (bug): balance == 10200 (two refunds — no guard).
        assert balance == 10100, \
            f"Double-refund guard missing: balance should be 10100 (one refund), got {balance}"

    @pytest.mark.asyncio
    async def test_sms_cancel_idempotent(
        self, sms_mock_db, sms_mock_provider
    ):
        """sms_cancel handler guards on `not is_refunded` — second call no refund."""
        from modules.sms.handlers import sms_user_input as sui
        from utils.callback_factories import SmsOrderCallback

        user_id = 111222
        await sms_mock_db.add_user(telegram_id=user_id, balance=10000)
        await sms_mock_db.add_sms_order(
            id=1, user_id=user_id, status="WAITING_SMS", price_cents=100,
            provider_order_id="ext_1",
        )

        cb = _build_callback(user_id=user_id)
        cb_data = SmsOrderCallback(action="cancel", order_id=1)

        # Always return WAITING_SMS summary (simulates stale UI / rapid double-tap)
        summary = _make_order_summary(order_id=1, status="WAITING_SMS")

        with patch.object(sui, "fetch_user_language", AsyncMock(return_value="ar")), \
             patch.object(sui, "_get_user_order", AsyncMock(return_value=summary)), \
             patch.object(sui, "_provider_for_order", return_value=sms_mock_provider):
            await sui.sms_cancel(cb, cb_data)
            # Reset mock call counts but keep provider state
            sms_mock_provider.cancel_order = AsyncMock(return_value=True)
            await sui.sms_cancel(cb, cb_data)

        # Wallet should be 10100 (only one refund of 100)
        balance = await sms_mock_db.get_balance(user_id)
        assert balance == 10100, \
            f"Second sms_cancel must NOT refund again. Expected 10100, got {balance}"

        # Exactly one REFUND FinancialLog
        refund_count = await sms_mock_db.count_refund_logs(user_id)
        assert refund_count == 1, \
            f"Exactly one REFUND FinancialLog expected, got {refund_count}"

    @pytest.mark.asyncio
    async def test_sms_refresh_terminal_status_idempotent(
        self, sms_mock_db, sms_mock_provider
    ):
        """sms_refresh on terminal status (4=REFUNDED) refunds once, not twice."""
        from modules.sms.handlers import sms_user_input as sui
        from utils.callback_factories import SmsOrderCallback

        user_id = 111222
        await sms_mock_db.add_user(telegram_id=user_id, balance=10000)
        await sms_mock_db.add_sms_order(
            id=2, user_id=user_id, status="WAITING_SMS", price_cents=100,
            provider_order_id="ext_2",
        )

        # check_sms returns terminal status=4 (REFUNDED at provider)
        sms_mock_provider.check_sms = AsyncMock(return_value={
            "status": 4, "sms": "", "full_sms": "",
        })

        cb = _build_callback(user_id=user_id)
        cb_data = SmsOrderCallback(action="refresh", order_id=2)

        # _get_user_order always returns WAITING_SMS summary (stale)
        summary = _make_order_summary(order_id=2, status="WAITING_SMS")

        with patch.object(sui, "fetch_user_language", AsyncMock(return_value="ar")), \
             patch.object(sui, "_get_user_order", AsyncMock(return_value=summary)), \
             patch.object(sui, "_provider_for_order", return_value=sms_mock_provider):
            await sui.sms_refresh(cb, cb_data)
            await sui.sms_refresh(cb, cb_data)

        # Wallet should be 10100 (only one refund)
        balance = await sms_mock_db.get_balance(user_id)
        assert balance == 10100, \
            f"Second sms_refresh must NOT refund again. Expected 10100, got {balance}"

        refund_count = await sms_mock_db.count_refund_logs(user_id)
        assert refund_count == 1, \
            f"Exactly one REFUND FinancialLog expected, got {refund_count}"


# ═══════════════════════════════════════════════════════════════════════
# TestSMSRefundGuard
# ═══════════════════════════════════════════════════════════════════════
class TestSMSRefundGuard:
    """Guard tests: skip refund if is_refunded=True."""

    @pytest.mark.xfail(
        reason="VULN NEW-B3-1: SMS _refund_and_cancel has no is_refunded guard — known bug",
        strict=False,
    )
    @pytest.mark.asyncio
    async def test_refund_skipped_if_already_refunded(
        self, sms_mock_db, sms_mock_provider
    ):
        """`_refund_and_cancel` SHOULD skip refund if is_refunded=True.

        VULN NEW-B3-1: The SMS `_refund_and_cancel` does NOT check
        `is_refunded` before crediting. This xfail test documents the bug:
        the refund WILL still happen (balance += price).

        If a future phase adds the guard, the assertion `balance == 10000`
        will pass and the test will XPASS — strict=False ensures that does
        not break the suite.
        """
        from modules.sms.services.sms_service import sms_service

        user_id = 111222
        await sms_mock_db.add_user(telegram_id=user_id, balance=10000)
        # Pre-set is_refunded=True (already refunded by another flow)
        await sms_mock_db.add_sms_order(
            id=3, user_id=user_id, status="WAITING_SMS", price_cents=100,
            provider_order_id="ext_3", is_refunded=True,
        )

        await sms_service._refund_and_cancel(
            user_id=user_id, order_id=3, price_cents=100,
            reason="should be skipped",
        )

        balance = await sms_mock_db.get_balance(user_id)
        # EXPECTED IF GUARD EXISTED: balance == 10000 (refund skipped).
        # ACTUAL (bug): balance == 10100 (refund still happens).
        assert balance == 10000, \
            f"is_refunded guard missing: balance should be 10000 (skipped), got {balance}"

    @pytest.mark.asyncio
    async def test_cancel_skipped_if_already_refunded(
        self, sms_mock_db, sms_mock_provider
    ):
        """sms_cancel handler guards on `not is_refunded` — no refund if already True."""
        from modules.sms.handlers import sms_user_input as sui
        from utils.callback_factories import SmsOrderCallback

        user_id = 111222
        await sms_mock_db.add_user(telegram_id=user_id, balance=10000)
        # SmsOrder in WAITING_SMS state but with is_refunded=True (race scenario:
        # another flow refunded but didn't change status yet)
        await sms_mock_db.add_sms_order(
            id=4, user_id=user_id, status="WAITING_SMS", price_cents=100,
            provider_order_id="ext_4", is_refunded=True,
        )

        cb = _build_callback(user_id=user_id)
        cb_data = SmsOrderCallback(action="cancel", order_id=4)

        # _get_user_order returns WAITING_SMS (UI is stale)
        summary = _make_order_summary(order_id=4, status="WAITING_SMS")

        with patch.object(sui, "fetch_user_language", AsyncMock(return_value="ar")), \
             patch.object(sui, "_get_user_order", AsyncMock(return_value=summary)), \
             patch.object(sui, "_provider_for_order", return_value=sms_mock_provider):
            await sui.sms_cancel(cb, cb_data)

        # Wallet must NOT be increased (guard on `not is_refunded` blocked refund)
        balance = await sms_mock_db.get_balance(user_id)
        assert balance == 10000, \
            f"sms_cancel must NOT refund when is_refunded=True. Expected 10000, got {balance}"

        # No REFUND FinancialLog
        refund_count = await sms_mock_db.count_refund_logs(user_id)
        assert refund_count == 0, \
            f"No REFUND FinancialLog expected when is_refunded=True, got {refund_count}"


# ═══════════════════════════════════════════════════════════════════════
# TestSMSAdminRefund
# ═══════════════════════════════════════════════════════════════════════
class TestSMSAdminRefund:
    """Document the gap: no admin refund handler exists in sms_admin.py."""

    def test_no_admin_refund_handler_exists(self):
        """sms_admin.py source must NOT contain any callback action with 'refund'.

        Documents the gap: there is no admin-side refund handler for SMS
        orders, so an admin cannot manually refund a stuck order from the
        UI. Only the automatic flows (polling, cleanup) and user-initiated
        cancel/refresh can refund.
        """
        import re
        from modules.sms.handlers import sms_admin as mod

        src = inspect.getsource(mod)

        # Find all callback_data string literals in the source
        # (e.g., callback_data="sms_admin_main", callback_data=toggle_cb)
        callback_data_strings = re.findall(r'callback_data=["\']([^"\']+)["\']', src)

        # Filter to action-like names (those containing "refund" should not exist)
        refund_callbacks = [c for c in callback_data_strings if "refund" in c.lower()]

        assert len(refund_callbacks) == 0, \
            f"sms_admin.py should NOT define any refund callback action. " \
            f"Found: {refund_callbacks}"

        # Also confirm no async def function name contains "refund"
        refund_funcs = re.findall(r'async def (\w*[Rr]efund\w*)\s*\(', src)
        assert len(refund_funcs) == 0, \
            f"sms_admin.py should NOT define any refund handler. Found: {refund_funcs}"

        # Document the gap explicitly: source has no 'refund' word in callback actions
        # (the word 'refund' may appear in comments — that's OK, we only care about
        #  callback_data strings and function names, both checked above).
