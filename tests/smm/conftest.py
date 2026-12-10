"""SMM test fixtures — shared mocks for tests/smm/.

[PHASE_14] ميزة «خدمات السوشيال ميديا» — نمط حرفياً بنية tests/sms/
conftest.py (خطة §3.10-ز): قاعدة اختبارية (SmmMockDB) + مستخدمون + بوت
وهمي + مزوّد SMM وهمي (stub يرث SmmProviderBase) + عميل httpx بـ
httpx.MockTransport.
"""
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, Optional
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio


# ─── smm_stub_provider — stub حقيقي يرث SmmProviderBase ──────────────────

class SmmStubProvider:
    """Stub مزوّد SMM للأدوار العامة (AsyncMock يغطي أغلب الحالات؛ هذا
    الـ stub يوفر provider_id/display_name كخصائص حقيقية عند الحاجة)."""

    def __init__(self, provider_id: str = "smmstub", display_name: str = "SMM Stub"):
        self.provider_id = provider_id
        self.display_name = display_name
        self.get_balance = AsyncMock(return_value=Decimal("50.00"))


@pytest.fixture
def smm_stub_provider():
    """Stub مزوّد SMM بمعرف قابل للتسجيل في السجل (tests للـ registry)."""
    return SmmStubProvider()


@pytest.fixture
def smm_mock_provider():
    """AsyncMock SmmProviderBase كامل (نمط sms_mock_provider)."""
    p = AsyncMock()
    p.provider_id = "smmpro"
    p.display_name = "SMM PRO"
    p.get_balance = AsyncMock(return_value=Decimal("50.00"))
    p.get_services = AsyncMock(return_value=[
        {"service": "10", "name": "Instagram Followers", "category": "Instagram",
         "rate": "1.25", "min": "100", "max": "100000",
         "refill": True, "cancel": False, "dripfeed": False},
    ])
    p.search_services = AsyncMock(return_value=[])
    p.get_service = AsyncMock(return_value=MagicMock(
        service_id="10", name="Instagram Followers", category="Instagram",
        rate=Decimal("1.25"), min_quantity=100, max_quantity=100000,
        refill=True, cancel=False, dripfeed=False,
    ))
    p.create_order = AsyncMock(return_value=MagicMock(
        provider_order_id="smm_ext_123", raw_response={},
    ))
    p.get_order_status = AsyncMock(return_value={
        "status": "IN_PROGRESS", "charge": Decimal("0.50"),
        "start_count": 1000, "remains": 500, "currency": "USD",
    })
    p.get_orders_status_bulk = AsyncMock(return_value={})
    p.request_refill = AsyncMock(return_value=True)
    p.try_cancel = AsyncMock(return_value=True)
    p.aclose = AsyncMock(return_value=None)
    return p


# ─── smm_mock_db ─────────────────────────────────────────────────────────

class SmmMockDB:
    """In-memory DB wrapper for SMM tests (نمط SmsMockDB)."""

    async def add_user(self, *, telegram_id: int = 111222, balance: int = 10000,
                        role: str = "USER", is_blocked: bool = False,
                        language: str = "ar"):
        from database.models import User
        from database.manager import db_manager
        async with db_manager.get_session() as session:
            user = User(
                telegram_id=telegram_id,
                username=f"u{telegram_id}",
                first_name="SMM",
                last_name="User",
                balance=balance,
                language=language,
                role=role,
                is_blocked=is_blocked,
            )
            session.add(user)
            await session.commit()
            return user

    async def add_smm_order(self, *, id: int, user_id: int,
                             status: str = "IN_PROGRESS",
                             price_cents: int = 100,
                             cost_cents: int = 50,
                             service_id: str = "10",
                             service_name: str = "Instagram Followers",
                             service_category: Optional[str] = "Instagram",
                             provider_id: str = "smmpro",
                             provider_order_id: Optional[str] = None,
                             link: str = "https://instagram.com/test",
                             quantity: int = 1000,
                             provider_charge_cents: Optional[int] = None,
                             refunded_cents: int = 0,
                             is_refunded: bool = False,
                             start_count: Optional[int] = None,
                             remains: Optional[int] = None,
                             refill_count: int = 0,
                             # [NAV-CAT v3.0 / المرحلة 1 — عمودا 0012]
                             service_refill: bool = False,
                             service_cancel: bool = False,
                             stuck_alerted: bool = False,
                             created_at: Optional[datetime] = None,
                             completed_at: Optional[datetime] = None):
        from database.models import SmmOrder
        from database.manager import db_manager
        async with db_manager.get_session() as session:
            order = SmmOrder(
                id=id,
                user_id=user_id,
                provider_id=provider_id,
                provider_order_id=provider_order_id,
                service_id=service_id,
                service_name=service_name,
                service_category=service_category,
                link=link,
                quantity=quantity,
                cost_cents=cost_cents,
                price_cents=price_cents,
                provider_charge_cents=provider_charge_cents,
                refunded_cents=refunded_cents,
                status=status,
                is_refunded=is_refunded,
                start_count=start_count,
                remains=remains,
                refill_count=refill_count,
                service_refill=service_refill,
                service_cancel=service_cancel,
                stuck_alerted=stuck_alerted,
                created_at=created_at or datetime.now(timezone.utc),
                completed_at=completed_at,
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

    async def get_smm_order(self, order_id: int):
        from database.models import SmmOrder
        from database.manager import db_manager
        from sqlalchemy import select
        async with db_manager.get_session() as session:
            result = await session.execute(
                select(SmmOrder).where(SmmOrder.id == order_id)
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
async def smm_mock_db(setup_test_env):
    db = SmmMockDB()
    yield db


# ─── smm_mock_bot / smm_mock_callback / smm_mock_state ───────────────────
@pytest.fixture
def smm_mock_bot():
    bot = AsyncMock()
    bot.send_message = AsyncMock(return_value=MagicMock(message_id=1))
    return bot


@pytest.fixture
def smm_mock_callback():
    cb = AsyncMock()
    cb.answer = AsyncMock()
    cb.message = MagicMock()
    cb.message.edit_text = AsyncMock()
    cb.message.answer = AsyncMock()
    cb.message.chat = MagicMock(id=111222)
    cb.message.message_id = 42
    cb.from_user = MagicMock(id=111222, username="smm_user", language_code="ar")
    return cb


@pytest.fixture
def smm_mock_state():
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
    state.set_state = AsyncMock()
    return state


# ─── reset rate limiter / idempotency guards before each test ─────────────
@pytest.fixture(autouse=True)
def smm_reset_global_state():
    """Reset any module-level rate limiters / alert histories before each SMM test."""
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
