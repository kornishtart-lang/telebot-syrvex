"""SMS test fixtures — shared mocks for tests/sms/.

[PHASE_12] منقول من bot_phase25_clean/tests/sms/conftest.py (خطة النقل
§7.1) مع التكييف الوحيد المطلوب: تنظيف الاستيرادات غير المستخدمة
(uuid/annotations) ليبقى بواب ruff نظيفة (F401) — نفس المنطق حرفياً.

Provides:
- sms_mock_db: in-memory DB wrapper for SmsOrder / User.
- sms_mock_provider: AsyncMock SmsProviderBase.
- sms_mock_bot / sms_mock_callback / sms_mock_state: aiogram-shaped mocks.
"""
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from typing import Any, Dict, Optional
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio


# ─── sms_mock_provider ───────────────────────────────────────────────────
@pytest.fixture
def sms_mock_provider():
    """AsyncMock SmsProviderBase."""
    p = AsyncMock()
    p.provider_id = "smspool"
    p.get_balance = AsyncMock(return_value=Decimal("50.00"))
    p.get_number = AsyncMock(return_value=MagicMock(
        phone_number="+1234567890",
        external_order_id="sms_ext_123",
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
        expires_in=600,
    ))
    p.check_sms = AsyncMock(return_value=MagicMock(
        status=3,
        sms_code="123456",
        full_sms="Your code is 123456",
    ))
    p.resend_sms = AsyncMock(return_value=True)
    p.cancel_order = AsyncMock(return_value=True)
    return p


# ─── sms_mock_db ─────────────────────────────────────────────────────────
class SmsMockDB:
    """In-memory DB wrapper for SMS tests."""

    async def add_user(self, *, telegram_id: int = 111222, balance: int = 10000,
                        role: str = "USER", is_blocked: bool = False):
        from database.models import User
        from database.manager import db_manager
        async with db_manager.get_session() as session:
            user = User(
                telegram_id=telegram_id,
                username=f"u{telegram_id}",
                first_name="SMS",
                last_name="User",
                balance=balance,
                language="ar",
                role=role,
                is_blocked=is_blocked,
            )
            session.add(user)
            await session.commit()
            return user

    async def add_sms_order(self, *, id: int, user_id: int,
                             status: str = "WAITING_SMS",
                             price_cents: int = 100,
                             cost_cents: int = 50,
                             service_id: str = "service_1",
                             service_name: str = "Service 1",
                             country_id: str = "US",
                             country_name: str = "United States",
                             provider_id: str = "smspool",
                             provider_order_id: Optional[str] = None,
                             smspool_order_id: Optional[str] = None,
                             phone_number: Optional[str] = None,
                             sms_code: Optional[str] = None,
                             full_sms: Optional[str] = None,
                             is_refunded: bool = False,
                             expires_at: Optional[datetime] = None,
                             created_at: Optional[datetime] = None):
        from database.models import SmsOrder
        from database.manager import db_manager
        async with db_manager.get_session() as session:
            order = SmsOrder(
                id=id,
                user_id=user_id,
                service_id=service_id,
                service_name=service_name,
                country_id=country_id,
                country_name=country_name,
                price_cents=price_cents,
                cost_cents=cost_cents,
                status=status,
                provider_id=provider_id,
                provider_order_id=provider_order_id,
                smspool_order_id=smspool_order_id,
                phone_number=phone_number,
                sms_code=sms_code,
                full_sms=full_sms,
                is_refunded=is_refunded,
                expires_at=expires_at or (datetime.now(timezone.utc) + timedelta(minutes=10)),
                created_at=created_at or datetime.now(timezone.utc),
            )
            session.add(order)
            await session.commit()
            return order

    async def get_balance(self, user_id: int) -> int:
        from database.models import User
        from database.manager import db_manager
        from sqlalchemy import select
        async with db_manager.get_session() as session:
            result = await session.execute(
                select(User.balance).where(User.telegram_id == user_id)
            )
            row = result.scalar_one_or_none()
            return int(row) if row is not None else 0

    async def get_sms_order(self, order_id: int):
        from database.models import SmsOrder
        from database.manager import db_manager
        from sqlalchemy import select
        async with db_manager.get_session() as session:
            result = await session.execute(
                select(SmsOrder).where(SmsOrder.id == order_id)
            )
            return result.scalar_one_or_none()

    async def count_refund_logs(self, user_id: int) -> int:
        """Count FinancialLog REFUND rows for a user."""
        from database.models import FinancialLog
        from database.manager import db_manager
        from sqlalchemy import select, func
        async with db_manager.get_session() as session:
            result = await session.execute(
                select(func.count(FinancialLog.id)).where(
                    FinancialLog.user_id == user_id,
                    FinancialLog.type == "REFUND",
                )
            )
            return int(result.scalar_one())


@pytest_asyncio.fixture
async def sms_mock_db(setup_test_env):
    db = SmsMockDB()
    yield db


# ─── sms_mock_bot / sms_mock_callback / sms_mock_state ───────────────────
@pytest.fixture
def sms_mock_bot():
    bot = AsyncMock()
    bot.send_message = AsyncMock(return_value=MagicMock(message_id=1))
    return bot


@pytest.fixture
def sms_mock_callback():
    cb = AsyncMock()
    cb.answer = AsyncMock()
    cb.message = MagicMock()
    cb.message.edit_reply_markup = AsyncMock()
    cb.from_user = MagicMock(id=111222, username="sms_user", language_code="ar")
    return cb


@pytest.fixture
def sms_mock_state():
    state = AsyncMock()
    store: Dict[str, Any] = {}

    async def _get_data():
        return dict(store)
    async def _update_data(**kwargs):
        store.update(kwargs)
    async def _clear():
        store.clear()
    state.get_data = AsyncMock(side_effect=_get_data)
    state.update_data = AsyncMock(side_effect=_update_data)
    state.clear = AsyncMock(side_effect=_clear)
    return state


# ─── reset rate limiter / idempotency guards before each test ─────────────
@pytest.fixture(autouse=True)
def sms_reset_global_state():
    """Reset any module-level rate limiters / alert histories before each SMS test."""
    try:
        from services.notification_admin_alerts import reset_alert_rate_limiter
        reset_alert_rate_limiter()
    except Exception:
        pass
    try:
        from utils.rate_limiter import reset_in_memory_store
        reset_in_memory_store()
    except Exception:
        pass
    yield
