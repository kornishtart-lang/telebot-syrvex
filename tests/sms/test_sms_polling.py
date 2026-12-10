"""tests/sms/test_sms_polling.py — SMS Polling TOCTOU, Terminal Refund, Resend Cooldown.

[PHASE_12] منقول من المصدر مع تكييف واحد: مسار polling يشفّر الآن
sms_code/full_sms (الانحراف الموثق 1 / §4.4) — فتأكيد الكود المخزّن يفك
التشفير قبل المقارنة (decrypt_value_or_default).

Tests:
  TestSMSPollingTOCTOU:
    - test_completed_status_rechecks_before_commit: status=3 sets sms_code, notifies
    - test_toctou_race_detected: order already CANCELLED → no overwrite, no double notify
    - test_source_has_toctou_recheck: source inspection for with_for_update + WAITING_SMS

  TestSMSPollingTerminalRefund:
    - test_terminal_status_refunds: status=4 → refund + status='CANCELLED'
    - test_terminal_status_idempotent: second poll does NOT double-refund

  TestSMSResendCooldown:
    - test_resend_cooldown_enforced: real IdempotencyGuard with FakeRedis blocks 2nd resend
    - test_resend_no_cooldown_when_redis_uninit: get_idempotency_guard→None bypasses cooldown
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


# ── Encryption key setup ─────────────────────────────────────────────────
try:
    from cryptography.fernet import Fernet
    _TEST_KEY = Fernet.generate_key().decode()
except ImportError:
    _TEST_KEY = ""


@pytest.fixture(autouse=True)
def _setup_sms_encryption_key():
    """Set ENCRYPTION_KEYS/ENCRYPTION_KEY in config.settings for any encrypt_value calls."""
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


# ── FakeRedis for IdempotencyGuard cooldown tests ────────────────────────
class _FakeRedis:
    """Minimal in-memory async Redis for IdempotencyGuard.acquire/release."""

    def __init__(self):
        self._store: dict[str, str] = {}

    async def set(self, key, value, nx=False, ex=None):
        if nx and key in self._store:
            return None  # Key exists → SETNX returns None (not set)
        self._store[key] = value
        return True

    async def delete(self, key):
        return self._store.pop(key, None) is not None


def _make_order_summary(*, order_id=1, status="WAITING_SMS", price_cents=100,
                        provider_id="smspool", provider_order_id="ext_1",
                        phone_number="+1234567890", sms_code=None):
    from modules.sms.services.sms_types import SmsOrderSummary
    return SmsOrderSummary(
        id=order_id, service_name="WhatsApp",
        phone_number=phone_number, sms_code=sms_code, status=status,
        price_cents=price_cents, created_at=datetime.now(timezone.utc),
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
        smspool_order_id=provider_order_id, is_refunded=False,
        provider_order_id=provider_order_id, provider_id=provider_id,
    )


def _build_callback(user_id: int = 111222):
    cb = AsyncMock()
    cb.answer = AsyncMock()
    cb.from_user = MagicMock(id=user_id, username="sms_user", language_code="ar")
    cb.message = MagicMock()
    cb.message.edit_text = AsyncMock()
    cb.message.edit_reply_markup = AsyncMock()
    cb.message.answer = AsyncMock()
    return cb


def _build_order_dict(*, order_id: int, user_id: int, price_cents: int = 100,
                      provider_order_id: str = "ext_1",
                      provider_id: str = "smspool",
                      service_name: str = "WhatsApp",
                      phone_number: str = "+1234567890",
                      user_lang: str = "ar"):
    """Build the `o` dict that _poll_single_order expects."""
    return {
        "id": order_id,
        "user_id": user_id,
        "user_lang": user_lang,
        "smspool_id": provider_order_id,
        "provider_order_id": provider_order_id,
        "price_cents": price_cents,
        "service_name": service_name,
        "phone_number": phone_number,
        "provider_id": provider_id,
    }


# ═══════════════════════════════════════════════════════════════════════
# TestSMSPollingTOCTOU
# ═══════════════════════════════════════════════════════════════════════
class TestSMSPollingTOCTOU:
    """Polling TOCTOU re-check inside the locked transaction."""

    @pytest.mark.asyncio
    async def test_completed_status_rechecks_before_commit(
        self, sms_mock_db, sms_mock_provider, sms_mock_bot
    ):
        """status=3 + sms_code → order COMPLETED, sms_code set, user notified."""
        from modules.sms.tasks import cleanup as cl

        user_id = 111222
        await sms_mock_db.add_user(telegram_id=user_id, balance=10000)
        await sms_mock_db.add_sms_order(
            id=10, user_id=user_id, status="WAITING_SMS", price_cents=100,
            provider_order_id="ext_10", phone_number="+1234567890",
        )

        # check_sms returns dict with status=3 + sms_code
        sms_mock_provider.check_sms = AsyncMock(return_value={
            "status": 3, "sms": "123456", "full_sms": "Your code is 123456",
        })

        o = _build_order_dict(order_id=10, user_id=user_id,
                              provider_order_id="ext_10")

        with patch.object(cl, "_provider_for_order", return_value=sms_mock_provider):
            await cl._poll_single_order(sms_mock_bot, o)

        # Order must be COMPLETED with sms_code set
        # [PHASE_12 / انحراف موثق 1] الكود يُخزَّن مشفَّراً في مسار polling
        # أيضاً — فالتحقق يفك التشفير (decrypt_value_or_default).
        from database.models import SmsOrder
        from database.manager import db_manager
        from sqlalchemy import select
        from utils.security import decrypt_value_or_default
        async with db_manager.get_session() as session:
            res = await session.execute(
                select(SmsOrder.id, SmsOrder.status, SmsOrder.sms_code)
                .where(SmsOrder.id == 10)
            )
            row = res.one()
        assert row.status == "COMPLETED", \
            f"Order status should be COMPLETED, got {row.status}"
        stored_code = decrypt_value_or_default(row.sms_code, default="")
        assert stored_code == "123456", \
            f"sms_code should decrypt to '123456', got {stored_code!r}"

        # User notified via _safe_send → bot.send_message
        sms_mock_bot.send_message.assert_called_once()

    @pytest.mark.asyncio
    async def test_toctou_race_detected(
        self, sms_mock_db, sms_mock_provider, sms_mock_bot
    ):
        """Order already CANCELLED by concurrent flow → polling must NOT overwrite.

        Simulates the TOCTOU race: polling sees status=3 from provider, but
        between provider call and commit, another flow (e.g., sms_cancel)
        flipped the order to CANCELLED. The polling code re-checks
        `order.status == 'WAITING_SMS'` inside the locked transaction
        (VULN NEW-B3-2 fix) and skips the update.
        """
        from modules.sms.tasks import cleanup as cl

        user_id = 111222
        await sms_mock_db.add_user(telegram_id=user_id, balance=10100)
        # Pre-set order to CANCELLED + is_refunded=True (already processed)
        await sms_mock_db.add_sms_order(
            id=11, user_id=user_id, status="CANCELLED", price_cents=100,
            provider_order_id="ext_11", phone_number="+1234567890",
            is_refunded=True,
        )

        sms_mock_provider.check_sms = AsyncMock(return_value={
            "status": 3, "sms": "999999", "full_sms": "should not overwrite",
        })

        o = _build_order_dict(order_id=11, user_id=user_id,
                              provider_order_id="ext_11")

        with patch.object(cl, "_provider_for_order", return_value=sms_mock_provider):
            await cl._poll_single_order(sms_mock_bot, o)

        # Order must remain CANCELLED — polling did NOT overwrite it
        from database.models import SmsOrder
        from database.manager import db_manager
        from sqlalchemy import select
        async with db_manager.get_session() as session:
            res = await session.execute(
                select(SmsOrder.id, SmsOrder.status, SmsOrder.sms_code)
                .where(SmsOrder.id == 11)
            )
            row = res.one()
        assert row.status == "CANCELLED", \
            f"Polling must NOT overwrite CANCELLED status. Got {row.status}"
        assert row.sms_code is None or row.sms_code != "999999", \
            f"Polling must NOT set sms_code on CANCELLED order. Got {row.sms_code!r}"

        # User must NOT be notified (no double-notification)
        sms_mock_bot.send_message.assert_not_called()

    def test_source_has_toctou_recheck(self):
        """Source inspection: _poll_single_order must re-check WAITING_SMS after lock."""
        from modules.sms.tasks.cleanup import _poll_single_order
        src = inspect.getsource(_poll_single_order)
        assert "with_for_update" in src, \
            "_poll_single_order must use with_for_update (VULN NEW-B3-2 TOCTOU fix)"
        assert "WAITING_SMS" in src, \
            "_poll_single_order must re-check order.status == 'WAITING_SMS' after lock"
        # The re-check must happen inside the session (after SELECT FOR UPDATE)
        assert "order.status == 'WAITING_SMS'" in src, \
            "_poll_single_order must have an explicit status re-check guard"


# ═══════════════════════════════════════════════════════════════════════
# TestSMSPollingTerminalRefund
# ═══════════════════════════════════════════════════════════════════════
class TestSMSPollingTerminalRefund:
    """Polling terminal-status refund (status 4/5/6/7 → refund + CANCELLED)."""

    @pytest.mark.asyncio
    async def test_terminal_status_refunds(
        self, sms_mock_db, sms_mock_provider, sms_mock_bot
    ):
        """status=4 (REFUNDED at provider) → refund + status='CANCELLED'."""
        from modules.sms.tasks import cleanup as cl

        user_id = 111222
        await sms_mock_db.add_user(telegram_id=user_id, balance=10000)
        await sms_mock_db.add_sms_order(
            id=20, user_id=user_id, status="WAITING_SMS", price_cents=100,
            provider_order_id="ext_20", phone_number="+1234567890",
        )

        # status=4 → terminal failure path
        sms_mock_provider.check_sms = AsyncMock(return_value={
            "status": 4, "sms": "", "full_sms": "",
        })

        o = _build_order_dict(order_id=20, user_id=user_id,
                              provider_order_id="ext_20")

        with patch.object(cl, "_provider_for_order", return_value=sms_mock_provider):
            await cl._poll_single_order(sms_mock_bot, o)

        # Order must be CANCELLED + is_refunded=True
        from database.models import SmsOrder
        from database.manager import db_manager
        from sqlalchemy import select
        async with db_manager.get_session() as session:
            res = await session.execute(
                select(SmsOrder.id, SmsOrder.status, SmsOrder.is_refunded)
                .where(SmsOrder.id == 20)
            )
            row = res.one()
        assert row.status == "CANCELLED", \
            f"Order status should be CANCELLED, got {row.status}"
        assert row.is_refunded is True, \
            f"is_refunded should be True after refund, got {row.is_refunded}"

        # Wallet must be 10100 (refunded +100)
        balance = await sms_mock_db.get_balance(user_id)
        assert balance == 10100, \
            f"Balance should be 10100 after refund, got {balance}"

        # REFUND FinancialLog must exist
        refund_count = await sms_mock_db.count_refund_logs(user_id)
        assert refund_count == 1, \
            f"Exactly one REFUND FinancialLog expected, got {refund_count}"

    @pytest.mark.asyncio
    async def test_terminal_status_idempotent(
        self, sms_mock_db, sms_mock_provider, sms_mock_bot
    ):
        """Calling _poll_single_order twice on terminal status refunds ONCE."""
        from modules.sms.tasks import cleanup as cl

        user_id = 111222
        await sms_mock_db.add_user(telegram_id=user_id, balance=10000)
        await sms_mock_db.add_sms_order(
            id=21, user_id=user_id, status="WAITING_SMS", price_cents=100,
            provider_order_id="ext_21", phone_number="+1234567890",
        )

        sms_mock_provider.check_sms = AsyncMock(return_value={
            "status": 4, "sms": "", "full_sms": "",
        })

        o = _build_order_dict(order_id=21, user_id=user_id,
                              provider_order_id="ext_21")

        with patch.object(cl, "_provider_for_order", return_value=sms_mock_provider):
            await cl._poll_single_order(sms_mock_bot, o)
            # Second poll — order is now CANCELLED + is_refunded=True
            await cl._poll_single_order(sms_mock_bot, o)

        # Wallet must be 10100 (only one refund of 100)
        balance = await sms_mock_db.get_balance(user_id)
        assert balance == 10100, \
            f"Second poll must NOT refund again. Expected 10100, got {balance}"

        # Exactly one REFUND FinancialLog
        refund_count = await sms_mock_db.count_refund_logs(user_id)
        assert refund_count == 1, \
            f"Exactly one REFUND FinancialLog expected after double-poll, got {refund_count}"


# ═══════════════════════════════════════════════════════════════════════
# TestSMSResendCooldown
# ═══════════════════════════════════════════════════════════════════════
class TestSMSResendCooldown:
    """sms_resend handler cooldown via IdempotencyGuard.

    Documents:
      - RESEND_COOLDOWN_SECONDS = 30 shown to user, but actual Redis TTL is
        DEFAULT_TTL_SECONDS = 180 (mismatch — documented gap).
      - If get_idempotency_guard() returns None (Redis not init), cooldown
        is BYPASSED — second resend is allowed through.
    """

    @pytest.mark.asyncio
    async def test_resend_cooldown_enforced(
        self, sms_mock_db, sms_mock_provider
    ):
        """Real IdempotencyGuard with FakeRedis blocks second resend."""
        from modules.sms.handlers import sms_user_input as sui
        from utils.idempotency import IdempotencyGuard
        from utils.callback_factories import SmsOrderCallback

        user_id = 111222
        await sms_mock_db.add_user(telegram_id=user_id, balance=10000)
        await sms_mock_db.add_sms_order(
            id=30, user_id=user_id, status="WAITING_SMS", price_cents=100,
            provider_order_id="ext_30",
        )

        # Real IdempotencyGuard backed by FakeRedis
        fake_redis = _FakeRedis()
        real_guard = IdempotencyGuard(fake_redis, ttl=180)

        cb = _build_callback(user_id=user_id)
        cb_data = SmsOrderCallback(action="resend", order_id=30)

        # _get_user_order returns WAITING_SMS summary (so resend proceeds)
        summary = _make_order_summary(order_id=30, status="WAITING_SMS",
                                      provider_order_id="ext_30")

        with patch.object(sui, "fetch_user_language", AsyncMock(return_value="ar")), \
             patch.object(sui, "get_idempotency_guard", return_value=real_guard), \
             patch.object(sui, "_get_user_order", AsyncMock(return_value=summary)), \
             patch.object(sui, "_provider_for_order", return_value=sms_mock_provider):
            await sui.sms_resend(cb, cb_data)
            # Second call — guard.acquire should return False (key exists)
            await sui.sms_resend(cb, cb_data)

        # provider.resend_sms should be called exactly ONCE (second blocked)
        assert sms_mock_provider.resend_sms.call_count == 1, \
            f"resend_sms should be called once (second blocked by guard), " \
            f"got {sms_mock_provider.resend_sms.call_count}"

    @pytest.mark.asyncio
    async def test_resend_no_cooldown_when_redis_uninit(
        self, sms_mock_db, sms_mock_provider
    ):
        """When get_idempotency_guard() returns None, cooldown is BYPASSED.

        Documents the gap: if Redis is not initialized, the guard is None,
        and the `if guard and not await guard.acquire(...)` check short-
        circuits on the falsy `guard`. Both resends proceed to the provider.
        """
        from modules.sms.handlers import sms_user_input as sui
        from utils.callback_factories import SmsOrderCallback

        user_id = 111222
        await sms_mock_db.add_user(telegram_id=user_id, balance=10000)
        await sms_mock_db.add_sms_order(
            id=31, user_id=user_id, status="WAITING_SMS", price_cents=100,
            provider_order_id="ext_31",
        )

        cb = _build_callback(user_id=user_id)
        cb_data = SmsOrderCallback(action="resend", order_id=31)

        summary = _make_order_summary(order_id=31, status="WAITING_SMS",
                                      provider_order_id="ext_31")

        # get_idempotency_guard returns None — simulates Redis not initialized
        with patch.object(sui, "fetch_user_language", AsyncMock(return_value="ar")), \
             patch.object(sui, "get_idempotency_guard", return_value=None), \
             patch.object(sui, "_get_user_order", AsyncMock(return_value=summary)), \
             patch.object(sui, "_provider_for_order", return_value=sms_mock_provider):
            await sui.sms_resend(cb, cb_data)
            await sui.sms_resend(cb, cb_data)

        # provider.resend_sms called TWICE — cooldown bypassed (gap)
        assert sms_mock_provider.resend_sms.call_count == 2, \
            f"resend_sms should be called twice (cooldown bypassed when " \
            f"guard is None), got {sms_mock_provider.resend_sms.call_count}"
