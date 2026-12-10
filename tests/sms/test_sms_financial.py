"""tests/sms/test_sms_financial.py — CRIT-004 SMS Purchase Financial Atomicity.

Tests the financial integrity of `SmsService.execute_purchase`:
  - Happy-path deduct + order create + provider call → SUCCESS with phone_number
  - Insufficient user balance → no deduct, no order
  - Provider failure → atomic refund (balance restored)
  - TOCTOU on active-order count → blocked inside the locked transaction
  - `with_for_update()` used on User row (source inspection)
  - Wallet deduct + order create atomicity (flush failure → rollback)
  - FinancialLog PURCHASE row created on successful purchase
"""
from __future__ import annotations

import inspect
import os
import sys
from unittest.mock import AsyncMock, patch

import pytest

# Ensure bot root is on sys.path
BOT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if BOT_ROOT not in sys.path:
    sys.path.insert(0, BOT_ROOT)


# ── Encryption key setup (needed for encrypt_value on phone_number) ──────
# Generate a real Fernet key once per module load.
try:
    from cryptography.fernet import Fernet
    _TEST_KEY = Fernet.generate_key().decode()
except ImportError:
    _TEST_KEY = ""


@pytest.fixture(autouse=True)
def _setup_sms_encryption_key():
    """Set ENCRYPTION_KEYS/ENCRYPTION_KEY in config.settings so encrypt_value works.

    execute_purchase calls `encrypt_value(phone_number)` on the happy path.
    Without a key, this raises RuntimeError and the purchase is misclassified
    as PROVIDER_ERROR.
    """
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


# ═══════════════════════════════════════════════════════════════════════
# TestSMSPurchaseAtomicity
# ═══════════════════════════════════════════════════════════════════════
class TestSMSPurchaseAtomicity:
    """CRIT-004: Atomicity of SMS purchase (wallet deduct + order create)."""

    @pytest.mark.asyncio
    async def test_happy_path_purchase(
        self, sms_mock_db, sms_mock_provider
    ):
        """User balance=10000, price=100 → SUCCESS, deducted by 100, order WAITING_SMS."""
        from modules.sms.services.sms_service import sms_service, PurchaseStatus
        from modules.sms.services import provider_registry as preg

        user_id = 111222
        await sms_mock_db.add_user(telegram_id=user_id, balance=10000)

        # Patch provider registry to use our mock provider
        with patch.object(preg, "get_default_provider", return_value=sms_mock_provider), \
             patch.object(preg, "get_provider", return_value=sms_mock_provider):
            result = await sms_service.execute_purchase(
                user_id=user_id,
                service_id="1",
                service_name="WhatsApp",
                country_id="US",
                country_name="United States",
                price_cents=100,
                cost_cents=50,
            )

        # 1) Status SUCCESS
        assert result.status == PurchaseStatus.SUCCESS, \
            f"Expected SUCCESS, got {result.status} (error={result.error_i18n_key})"
        assert result.order_id is not None
        assert result.phone_number == "+1234567890"
        assert result.smspool_order_id == "sms_ext_123"

        # 2) Wallet deducted by 100
        balance = await sms_mock_db.get_balance(user_id)
        assert balance == 9900, f"Balance should be 9900 after deduct 100, got {balance}"

        # 3) SmsOrder created with status=WAITING_SMS, phone_number encrypted (not None)
        order = await sms_mock_db.get_sms_order(result.order_id)
        assert order is not None, "SmsOrder must be created"
        assert order.status == "WAITING_SMS", \
            f"SmsOrder.status should be WAITING_SMS, got {order.status}"
        assert order.phone_number is not None, \
            "phone_number must be set (encrypted) — should not be None"
        # Encrypted phone_number should NOT equal the raw phone (PII protection)
        assert order.phone_number != "+1234567890", \
            "phone_number must be encrypted in DB — raw value stored!"
        assert order.is_refunded is False

    @pytest.mark.asyncio
    async def test_insufficient_balance_no_deduct(
        self, sms_mock_db, sms_mock_provider
    ):
        """User balance=50 < price=100 → INSUFFICIENT_USER_BALANCE, no deduct, no order."""
        from modules.sms.services.sms_service import sms_service, PurchaseStatus
        from modules.sms.services import provider_registry as preg

        user_id = 111222
        await sms_mock_db.add_user(telegram_id=user_id, balance=50)

        with patch.object(preg, "get_default_provider", return_value=sms_mock_provider), \
             patch.object(preg, "get_provider", return_value=sms_mock_provider):
            result = await sms_service.execute_purchase(
                user_id=user_id,
                service_id="1",
                service_name="WhatsApp",
                country_id="US",
                country_name="United States",
                price_cents=100,
                cost_cents=50,
            )

        assert result.status == PurchaseStatus.INSUFFICIENT_USER_BALANCE, \
            f"Expected INSUFFICIENT_USER_BALANCE, got {result.status}"

        # Wallet unchanged
        balance = await sms_mock_db.get_balance(user_id)
        assert balance == 50, f"Balance must be unchanged (50), got {balance}"

        # No SmsOrder row created
        from database.models import SmsOrder
        from database.manager import db_manager
        from sqlalchemy import select
        async with db_manager.get_session() as session:
            res = await session.execute(select(SmsOrder).where(SmsOrder.user_id == user_id))
            orders = res.scalars().all()
        assert len(orders) == 0, f"No SmsOrder should exist, got {len(orders)}"

    @pytest.mark.asyncio
    async def test_provider_failure_refunds(
        self, sms_mock_db, sms_mock_provider
    ):
        """Provider.get_number raises → PROVIDER_ERROR + wallet restored.

        Documents VULN NEW-B3-1: `_refund_and_cancel` sets `order.status = "FAILED"`
        which is NOT in `SmsOrderStatus` enum. On SQLite the commit succeeds
        (no enum constraint), but subsequent ORM reads of the row raise
        LookupError. We verify is_refunded via a column-scoped query that
        bypasses the status coercion.
        """
        from modules.sms.services.sms_service import sms_service, PurchaseStatus
        from modules.sms.services import provider_registry as preg
        from database.models import SmsOrder
        from database.manager import db_manager
        from sqlalchemy import select

        user_id = 111222
        await sms_mock_db.add_user(telegram_id=user_id, balance=10000)

        # Make provider.get_number raise
        sms_mock_provider.get_number = AsyncMock(side_effect=RuntimeError("provider down"))

        with patch.object(preg, "get_default_provider", return_value=sms_mock_provider), \
             patch.object(preg, "get_provider", return_value=sms_mock_provider):
            result = await sms_service.execute_purchase(
                user_id=user_id,
                service_id="1",
                service_name="WhatsApp",
                country_id="US",
                country_name="United States",
                price_cents=100,
                cost_cents=50,
            )

        assert result.status == PurchaseStatus.PROVIDER_ERROR, \
            f"Expected PROVIDER_ERROR, got {result.status}"

        # Wallet restored to 10000 (refund committed despite the invalid status string)
        balance = await sms_mock_db.get_balance(user_id)
        assert balance == 10000, \
            f"Balance must be restored to 10000 after refund, got {balance}"

        # SmsOrder row exists with is_refunded=True. We select only the
        # is_refunded column to bypass the enum coercion on status (which
        # would raise LookupError because status='FAILED' is not in the enum).
        async with db_manager.get_session() as session:
            res = await session.execute(
                select(SmsOrder.id, SmsOrder.is_refunded).where(SmsOrder.user_id == user_id)
            )
            rows = res.all()
        assert len(rows) == 1, \
            f"SmsOrder should exist (created in step 2, then refunded), got {len(rows)}"
        order_id, is_refunded = rows[0]
        assert is_refunded is True, \
            f"is_refunded must be True after _refund_and_cancel runs, got {is_refunded}"

        # REFUND FinancialLog row should exist
        refund_count = await sms_mock_db.count_refund_logs(user_id)
        assert refund_count == 1, \
            f"Exactly one REFUND FinancialLog must exist, got {refund_count}"

    @pytest.mark.asyncio
    async def test_active_order_count_toctou_blocked(
        self, sms_mock_db, sms_mock_provider
    ):
        """User already has 1 WAITING_SMS order → second purchase returns DB_ERROR.

        This validates the TOCTOU re-check inside the
        locked transaction (User row locked via with_for_update, then
        active_count re-checked).
        """
        from modules.sms.services.sms_service import sms_service, PurchaseStatus
        from modules.sms.services import provider_registry as preg

        user_id = 111222
        await sms_mock_db.add_user(telegram_id=user_id, balance=10000)

        # Pre-existing WAITING_SMS order
        await sms_mock_db.add_sms_order(
            id=100, user_id=user_id, status="WAITING_SMS", price_cents=100,
            provider_order_id="ext_existing_1",
        )

        with patch.object(preg, "get_default_provider", return_value=sms_mock_provider), \
             patch.object(preg, "get_provider", return_value=sms_mock_provider):
            result = await sms_service.execute_purchase(
                user_id=user_id,
                service_id="1",
                service_name="WhatsApp",
                country_id="US",
                country_name="United States",
                price_cents=100,
                cost_cents=50,
            )

        assert result.status == PurchaseStatus.DB_ERROR, \
            f"Second purchase must be blocked (DB_ERROR), got {result.status}"
        assert result.error_i18n_key == "sms_active_order_exists", \
            f"Expected sms_active_order_exists i18n key, got {result.error_i18n_key}"

        # Wallet must NOT be deducted
        balance = await sms_mock_db.get_balance(user_id)
        assert balance == 10000, \
            f"Balance must be unchanged (10000) — TOCTOU block happened before deduct, got {balance}"

    def test_with_for_update_used(self):
        """Source inspection: execute_purchase must use with_for_update on User row."""
        from modules.sms.services.sms_service import SmsService
        src = inspect.getsource(SmsService.execute_purchase)
        assert "with_for_update" in src, \
            "execute_purchase must use with_for_update on User (VULN NEW-B3-1 fix)"


# ═══════════════════════════════════════════════════════════════════════
# TestSMSWalletAtomicity
# ═══════════════════════════════════════════════════════════════════════
class TestSMSWalletAtomicity:
    """CRIT-004: Wallet deduct + SmsOrder create must be atomic (rollback on flush fail)."""

    @pytest.mark.asyncio
    async def test_wallet_deduct_and_order_create_atomic(
        self, sms_mock_db, sms_mock_provider
    ):
        """If session.flush raises after wallet deduct, the deduct must roll back.

        We patch AsyncSession.flush to raise during execute_purchase's step 2
        (after update_balance modifies user.balance in-session). The async-with
        context manager will rollback, leaving wallet unchanged.
        """
        from sqlalchemy.ext.asyncio import AsyncSession
        from modules.sms.services.sms_service import sms_service, PurchaseStatus
        from modules.sms.services import provider_registry as preg

        user_id = 111222
        await sms_mock_db.add_user(telegram_id=user_id, balance=10000)


        async def failing_flush(self, *args, **kwargs):
            # Simulate a DB error during flush — triggers rollback
            raise RuntimeError("simulated flush failure")

        with patch.object(preg, "get_default_provider", return_value=sms_mock_provider), \
             patch.object(preg, "get_provider", return_value=sms_mock_provider), \
             patch.object(AsyncSession, "flush", failing_flush):
            result = await sms_service.execute_purchase(
                user_id=user_id,
                service_id="1",
                service_name="WhatsApp",
                country_id="US",
                country_name="United States",
                price_cents=100,
                cost_cents=50,
            )

        # execute_purchase catches Exception in step 2 and returns DB_ERROR
        assert result.status == PurchaseStatus.DB_ERROR, \
            f"Flush failure should yield DB_ERROR, got {result.status}"

        # Wallet must NOT be deducted (rollback)
        balance = await sms_mock_db.get_balance(user_id)
        assert balance == 10000, \
            f"Wallet must be unchanged after rollback (10000), got {balance}"

        # No SmsOrder row should exist
        from database.models import SmsOrder
        from database.manager import db_manager
        from sqlalchemy import select
        async with db_manager.get_session() as session:
            res = await session.execute(select(SmsOrder).where(SmsOrder.user_id == user_id))
            orders = res.scalars().all()
        assert len(orders) == 0, \
            f"No SmsOrder should persist after rollback, got {len(orders)}"

    @pytest.mark.asyncio
    async def test_financial_log_created_on_purchase(
        self, sms_mock_db, sms_mock_provider
    ):
        """After successful purchase, a FinancialLog row with type=PURCHASE must exist."""
        from modules.sms.services.sms_service import sms_service, PurchaseStatus
        from modules.sms.services import provider_registry as preg
        from database.models import FinancialLog
        from database.manager import db_manager
        from sqlalchemy import select

        user_id = 111222
        await sms_mock_db.add_user(telegram_id=user_id, balance=10000)

        with patch.object(preg, "get_default_provider", return_value=sms_mock_provider), \
             patch.object(preg, "get_provider", return_value=sms_mock_provider):
            result = await sms_service.execute_purchase(
                user_id=user_id,
                service_id="1",
                service_name="WhatsApp",
                country_id="US",
                country_name="United States",
                price_cents=100,
                cost_cents=50,
            )

        assert result.status == PurchaseStatus.SUCCESS

        # Query FinancialLog rows for the user
        async with db_manager.get_session() as session:
            res = await session.execute(
                select(FinancialLog).where(
                    FinancialLog.user_id == user_id,
                    FinancialLog.type == "PURCHASE",
                )
            )
            logs = res.scalars().all()

        assert len(logs) >= 1, \
            f"At least one PURCHASE FinancialLog must exist, got {len(logs)}"
        log = logs[0]
        assert log.amount == -100, \
            f"FinancialLog.amount must be -100 (deduct), got {log.amount}"
        assert log.balance_before == 10000
        assert log.balance_after == 9900
