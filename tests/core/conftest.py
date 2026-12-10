"""
tests/core/conftest.py — Shared fixtures for tests/core/ (Phase 3 / Section C).

This conftest provides the shared infrastructure (FakeRedis, FakeProvider,
IdempotencyGuard fixtures, global-state reset) that the migrated "core"
tests rely on. These fixtures were originally defined in
``tests/proxy/conftest.py`` and ``tests/sms/conftest.py``; they are
copied here verbatim (with no logic change) so that tests/core/ is
self-contained and does not need to import from tests.proxy or tests.sms.

[Phase 3 / Section C / Move] — copied from:
  - tests/proxy/conftest.py: FakeRedis, fake_redis, FakeProvider,
    fake_provider, FakeDBSession, FakeDBManager, fake_db_manager,
    sample_user_data, sample_proxy_order_data, mock_settings,
    initialized_guard, uninitialized_guard, pytest_collection_modifyitems.
  - tests/sms/conftest.py: sms_reset_global_state (renamed to
    core_reset_global_state, autouse=True).
"""
from __future__ import annotations

import asyncio
import os
import sys
import uuid
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from typing import Optional, List, Dict, Any
from unittest.mock import MagicMock

import pytest

# Ensure bot root is on sys.path so we can import bot modules.
BOT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if BOT_ROOT not in sys.path:
    sys.path.insert(0, BOT_ROOT)


# ─── Fake Redis (in-memory) ──────────────────────────────────────────────
class FakeRedis:
    """Redis وهمي في الذاكرة للاختبارات.

    يدعم SET NX EX + DELETE + PING + EVAL (Lua scripts) — وهي كل ما يحتاجه
    IdempotencyGuard و lifecycle.py (single-instance lock).

    أضفنا دعم EVAL للـ Lua scripts المستخدمة في lifecycle.py:
    - _RENEW_LOCK_LUA: check-and-extend (GET → EXPIRE لو matches token).
    - _RELEASE_LOCK_LUA: check-and-del (GET → DEL لو matches token).

    كل instance له مخزن مستقل (لا حالة مشتركة بين الاختبارات).
    """
    def __init__(self):
        self._store: Dict[str, str] = {}
        self._ttls: Dict[str, datetime] = {}
        self._closed = False
        # علامة لتعطيل Redis (لاختبار IdempotencyError).
        self._broken = False

    async def set(self, key: str, value: str, nx: bool = False, ex: Optional[int] = None) -> Optional[str]:
        if self._broken:
            raise ConnectionError("FakeRedis is in broken state")
        # فحص TTL المنتهي
        self._check_ttl(key)
        if nx and key in self._store:
            return None  # المفتاح موجود — NX يفشل
        self._store[key] = value
        if ex is not None:
            self._ttls[key] = datetime.now(timezone.utc) + timedelta(seconds=ex)
        return "OK"

    async def delete(self, key: str) -> int:
        if self._broken:
            raise ConnectionError("FakeRedis is in broken state")
        if key in self._store:
            del self._store[key]
            self._ttls.pop(key, None)
            return 1
        return 0

    async def ping(self) -> bool:
        if self._broken:
            raise ConnectionError("FakeRedis is in broken state")
        return True

    async def get(self, key: str) -> Optional[str]:
        """GET للـ Lua scripts."""
        if self._broken:
            raise ConnectionError("FakeRedis is in broken state")
        self._check_ttl(key)
        return self._store.get(key)

    async def expire(self, key: str, seconds: int) -> bool:
        """EXPIRE للـ Lua scripts."""
        if self._broken:
            raise ConnectionError("FakeRedis is in broken state")
        self._check_ttl(key)
        if key in self._store:
            self._ttls[key] = datetime.now(timezone.utc) + timedelta(seconds=seconds)
            return True
        return False

    async def eval(self, script: str, numkeys: int, *args) -> int:
        """EVAL للـ Lua scripts المستخدمة في lifecycle.py.

        يدعم سكربتات check-and-extend (RENEW) و check-and-del (RELEASE).
        الـ script نفسه يُتجاهل — نطبِّق المنطق بناءً على الـ args.

        Args:
            script: الـ Lua script (يُتجاهل — نطبِّق المنطق مباشرة).
            numkeys: عدد الـ keys (دائماً 1 في lifecycle.py).
            args: [key, token, ttl?] — الـ ttl اختياري (لـ RENEW فقط).

        Returns:
            1 لو العملية نجحت (token matches), 0 لو فشلت.
        """
        if self._broken:
            raise ConnectionError("FakeRedis is in broken state")
        if numkeys < 1:
            return 0
        key = args[0]
        token = args[1] if len(args) > 1 else ""
        ttl = args[2] if len(args) > 2 else None

        self._check_ttl(key)
        stored = self._store.get(key)
        if stored != token:
            return 0  # token لا يطابق — فشل CAS

        # token يطابق — نفذ العملية
        if ttl is not None:
            # RENEW (check-and-extend): اضبط TTL جديد
            self._ttls[key] = datetime.now(timezone.utc) + timedelta(seconds=int(ttl))
        else:
            # RELEASE (check-and-del): احذف المفتاح
            del self._store[key]
            self._ttls.pop(key, None)
        return 1

    def _check_ttl(self, key: str) -> None:
        if key in self._ttls:
            if datetime.now(timezone.utc) > self._ttls[key]:
                del self._store[key]
                del self._ttls[key]

    def break_redis(self) -> None:
        """يجعل كل العمليات ترفع ConnectionError — لاختبار IdempotencyError."""
        self._broken = True

    def fix_redis(self) -> None:
        self._broken = False

    def clear(self) -> None:
        self._store.clear()
        self._ttls.clear()
        self._broken = False


@pytest.fixture
def fake_redis():
    """Redis وهمي في الذاكرة. ينظّف تلقائياً بعد كل اختبار."""
    r = FakeRedis()
    yield r
    r.clear()


# ─── Fake Provider ───────────────────────────────────────────────────────
class FakeProvider:
    """مزود وهمي للاختبار دون اتصال حقيقي بـ ProxyCheap.

    جميع الدوال async وتُرجع قيم ثابتة قابلة للتخصيص عبر attributes.
    """
    def __init__(self):
        self.provider_id = "fake"
        self._balance = Decimal("100.0")
        self._price = Decimal("1.50")
        self._execute_should_fail = False
        self._execute_order_id = f"test_{uuid.uuid4().hex[:8]}"
        self._proxies_list: List[Any] = []
        self._call_count = 0

    async def get_balance(self) -> Decimal:
        return self._balance

    async def get_price(self, service_id: str, config) -> Any:
        result = MagicMock()
        result.final_price = self._price
        return result

    async def execute_order(self, service_id: str, config, idempotency_key: str = "") -> Any:
        self._call_count += 1
        if self._execute_should_fail:
            raise RuntimeError("FakeProvider: execute_order forced failure")
        result = MagicMock()
        result.order_id = self._execute_order_id
        return result

    async def get_order_proxies(self, order_id: str) -> List[Any]:
        return list(self._proxies_list)

    async def calculate_extend_price(self, proxy_id: int, months: int) -> Any:
        result = MagicMock()
        result.final_price = Decimal("0.50") * months
        return result

    async def extend_period(self, proxy_id: int, months: int) -> Any:
        if self._execute_should_fail:
            raise RuntimeError("FakeProvider: extend_period forced failure")
        result = MagicMock()
        result.new_expires_at = datetime.now(timezone.utc) + timedelta(days=30 * months)
        return result

    async def calculate_bandwidth_price(self, proxy_id: int, gb: int) -> Any:
        result = MagicMock()
        result.final_price = Decimal("0.10") * gb
        return result

    async def buy_bandwidth(self, proxy_id: int, gb: int) -> Any:
        if self._execute_should_fail:
            raise RuntimeError("FakeProvider: buy_bandwidth forced failure")
        result = MagicMock()
        result.new_total_bandwidth = gb
        return result


@pytest.fixture
def fake_provider():
    """مزود وهمي للاختبار."""
    return FakeProvider()


# ─── Fake DB Session ─────────────────────────────────────────────────────
class FakeDBSession:
    """Session وهمية للـ DB — تحاكي async context manager.

    NOTE: لاختبارات السباق الحقيقية، استخدم PostgreSQL test container.
    هذه الـ session الوهمية لاختبارات الوحدة فقط.
    """
    def __init__(self):
        self.committed = False
        self.rolled_back = False
        self._data: Dict[str, List[Any]] = {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if exc_type is None:
            self.committed = True
        else:
            self.rolled_back = True
        return False

    async def execute(self, *args, **kwargs):
        # يُرجع MagicMock قابل لـ scalar_one_or_none / scalars / all
        result = MagicMock()
        result.scalar_one_or_none.return_value = None
        result.scalars.return_value.all.return_value = []
        result.fetchone.return_value = None
        result.fetchall.return_value = []
        return result

    async def commit(self):
        self.committed = True

    async def rollback(self):
        self.rolled_back = True

    def add(self, obj):
        pass


class FakeDBManager:
    """يحاكي db_manager.get_session() للوحدة."""
    def __init__(self):
        self._last_session: Optional[FakeDBSession] = None

    def get_session(self):
        session = FakeDBSession()
        self._last_session = session
        return session


@pytest.fixture
def fake_db_manager():
    return FakeDBManager()


# ─── Sample Data ─────────────────────────────────────────────────────────
@pytest.fixture
def sample_user_data():
    """بيانات مستخدم اختبار."""
    return {
        "telegram_id": 123456789,
        "username": "test_user",
        "balance": 100000,  # $1000.00 in cents
        "language": "ar",
    }


@pytest.fixture
def sample_proxy_order_data():
    """بيانات طلب بروكسي اختبار."""
    return {
        "id": 1,
        "user_id": 123456789,
        "service_id": "static-residential-ipv4",
        "plan_id": "basic",
        "country_code": "US",
        "country_name": "الولايات المتحدة",
        "isp_id": "comcast",
        "quantity": 1,
        "period_months": 1,
        "price_cents": 200,
        "cost_cents": 150,
        "profit_cents": 50,
        "status": "PENDING",
        "provider_id": "proxycheap",
        "idempotency_key": str(uuid.uuid4()),
        "activation_in_progress": False,
    }


@pytest.fixture
def mock_settings():
    """يحاكي settings_service.get_setting برجوع قيم افتراضية معقولة."""
    settings = {
        "proxy_profit_multiplier": "1.5",
        "proxy_fixed_fee_cents": "0",
        "proxy_enabled": "true",
        "proxy_max_quantity_per_order": "10",
        "proxy_expiry_notification_days": "3",
    }

    async def _get_setting(key: str, default: str = "") -> str:
        return settings.get(key, default)

    mock = MagicMock()
    mock.get_setting = _get_setting
    return mock


# ─── Idempotency Guard Fixtures ──────────────────────────────────────────
@pytest.fixture
async def initialized_guard(fake_redis):
    """يُرجع IdempotencyGuard مُهيَّأ بـ FakeRedis.

    [Phase 13] TTL الافتراضي أصبح 600s (VULN-13.5). لا نمرّر ttl= صراحةً
    لكي نستخدم DEFAULT_TTL_SECONDS الحالي.
    """
    from utils.idempotency import init_idempotency_guard
    guard = init_idempotency_guard(fake_redis)  # يستخدم DEFAULT_TTL_SECONDS=600
    yield guard
    # تنظيف بعد كل اختبار
    fake_redis.clear()
    # إعادة تعيين الـ global guard
    import utils.idempotency as idem_mod
    idem_mod._guard_instance = None


@pytest.fixture
async def uninitialized_guard():
    """يضمن أن الـ global guard is None (لاختبار TASK-1.7 fail-closed)."""
    import utils.idempotency as idem_mod
    saved = idem_mod._guard_instance
    idem_mod._guard_instance = None
    yield
    idem_mod._guard_instance = saved


# ─── Reset rate limiter / idempotency guards before each test ─────────────
# Copied (verbatim) from tests/sms/conftest.py:sms_reset_global_state so
# tests/core/ tests get the same reset behaviour. The fixture is autouse
# and function-scoped.
@pytest.fixture(autouse=True)
def core_reset_global_state():
    """Reset any module-level rate limiters / alert histories before each test.

    Copied verbatim from tests/sms/conftest.py:sms_reset_global_state
    (renamed to avoid fixture-name collision when both conftests apply).
    """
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
    try:
        import utils.idempotency as _idem
        # Don't blow away a real initialized guard — only if None already
        if _idem._guard_instance is None:
            pass
    except Exception:
        pass
    yield


# ─── Event Loop Configuration ────────────────────────────────────────────
# pytest-asyncio mode='auto' makes async test functions work without decorators.
# But we set it explicitly here for clarity.
def pytest_collection_modifyitems(items):
    """يضيف asyncio marker تلقائياً لكل async test."""
    for item in items:
        if asyncio.iscoroutinefunction(getattr(item, "function", None)):
            item.add_marker(pytest.mark.asyncio)
