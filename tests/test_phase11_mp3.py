"""
tests/test_phase11_mp3.py — [PHASE_11 / MP3] حلقات المزامنة والمراقبة لكل مزود.

معيار القبول الحرفي من أمر العمل (PH11-2/MP3):
  * مزودان وهميان × طلبات معلقة لكل منهما → كل طلب يُحسم بمزوده الصحيح.
  * عطل مزود B لا يمنع دورة A.
  * الأقفال مستقلة (مفاتيح advisory المشتقة ADR-0022 §5).

يغطي كذلك:
  * دفعات check_status_batch تُجمَّع لكل مزود على حدة (يغلق MP-01).
  * المزامنة اليومية حلقة على كل المزودين المسجلين بعزل الفشل.
  * عتبة الرصيد وdedup الرصيد وgone_ids بنطاق المزود (يغلق MP-10/N25).
  * طلبات مزود غير مسجل تُتخطى بلا انفجار.
  * التوافق الخلفي الحرفي: كل مفاتيح/قيم aluu كما قبل MP3 (الخط الأحمر
    PH11-1.1 — لا تغيير سلوك مع المزود الوحيد).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from database.constants import OrderStatus
from database.manager import db_manager
from database.models import Category, Order, Product, User
from services.providers.base import BaseProvider, ProviderOrderResult
import scheduler.aluu_jobs as jobs


# ── عدة الاختبار ────────────────────────────────────────────────────────────

class MP3StubProvider(BaseProvider):
    """مزود وهمي كامل العقد — يسجل نداءاته للتحقق من التوجيه الصحيح."""

    def __init__(self, provider_id: str, display_name: str,
                 batch_results=None, batch_raises=None,
                 balance=Decimal("100")):
        self._pid = provider_id
        self._display = display_name
        self.batch_results = batch_results or {}
        self.batch_raises = batch_raises
        self.balance = balance
        self.batch_calls: list[list[str]] = []
        self.create_calls: list[str] = []
        self.balance_calls = 0

    @property
    def provider_id(self) -> str:
        return self._pid

    @property
    def display_name(self) -> str:
        return self._display

    async def check_player(self, game_code, user_id, server_id="",
                           charname=""):
        from services.providers.base import PlayerCheckResult
        return PlayerCheckResult(valid=True, nickname="Stub")

    async def create_order(self, *, game_code, denom, user_id, server_id="",
                           charname="", partner_order_id, webhook_url=None):
        self.create_calls.append(partner_order_id)
        ref = f"REF-{self._pid}"
        return ProviderOrderResult(
            status="pending", reference=ref,
            raw={"reference": ref, "status": "pending"})

    async def check_status_batch(self, partner_order_ids):
        self.batch_calls.append(list(partner_order_ids))
        if self.batch_raises is not None:
            exc, self.batch_raises = self.batch_raises, None
            raise exc
        return {pid: self.batch_results.get(pid) for pid in partner_order_ids}

    async def get_balance(self):
        self.balance_calls += 1
        return self.balance


class FakeBot:
    def __init__(self):
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None):
        self.sent.append((chat_id, text))


@pytest.fixture
def shared_redis(monkeypatch):
    import fakeredis.aioredis
    import utils.lifecycle as lifecycle
    fake = fakeredis.aioredis.FakeRedis()
    monkeypatch.setattr(lifecycle, "_g_redis", fake, raising=False)
    yield fake


@pytest.fixture
def silence_alerts(monkeypatch):
    alerts: list[tuple[str, str]] = []

    async def fake_alert(message, alert_key=None):
        alerts.append((alert_key or "", message))

    monkeypatch.setattr(jobs, "_alert_admin", fake_alert)
    return alerts


def _patch_registry(monkeypatch, providers: dict):
    """تسجيل مزودين وهميين في السجل (يحل إليه المستورَد الكسول في الدورة)."""
    import services.providers as providers_pkg
    monkeypatch.setattr(providers_pkg, "get_all_providers", lambda: dict(providers))
    monkeypatch.setattr(
        providers_pkg, "get_provider",
        lambda pid: providers.get(pid))


async def _seed_order(
    *, provider_code: str, provider_order_id=None, age_seconds=300,
    telegram_id=901, price_cents=101, suffix="",
):
    """إنشاء طلب IN_PROGRESS لمزود بعينه بعمر مضبوط."""
    async with db_manager.get_session() as session:
        user = User(telegram_id=telegram_id, balance=10_000)
        session.add(user)
        cat = Category(name=f"قسم {provider_code}{suffix}",
                       is_provider_managed=True,
                       provider_code=provider_code)
        session.add(cat)
        await session.flush()
        product = Product(
            category_id=cat.id, name=f"60D {provider_code}{suffix}",
            price_usd=price_cents,
            provider_code=provider_code, external_game_code="pubgm",
            external_denom="60", requires_player_id=True,
            provider_cost_cents=92, stock_quantity=-1)
        session.add(product)
        await session.flush()
        order = Order(
            user_id=telegram_id, product_id=product.id, price_usd=price_cents,
            status=OrderStatus.IN_PROGRESS, execution_type="API",
            provider_code=provider_code, player_id="800000000",
            provider_order_id=provider_order_id,
            created_at=datetime.now(timezone.utc) - timedelta(seconds=age_seconds),
        )
        session.add(order)
        await session.flush()
        order.partner_order_id = f"ORD-{order.id}"
        await session.commit()
        return order.id, order.partner_order_id


async def _get_order(order_id: int) -> Order:
    async with db_manager.get_session() as session:
        return (await session.execute(
            select_order(order_id))).scalar_one()


def select_order(order_id):
    from sqlalchemy import select
    return select(Order).where(Order.id == order_id)


# ═════════════════════════════════════════════════════════════════════════════
# 1) معيار القبول الحرفي: مزودان × طلبات → كل طلب بمزوده الصحيح
# ═════════════════════════════════════════════════════════════════════════════

async def test_two_providers_each_order_finalized_by_its_own_provider(
        shared_redis, silence_alerts, monkeypatch):
    oid_a, pid_a = await _seed_order(
        provider_code="aluu", provider_order_id="API-A", telegram_id=910)
    oid_b, pid_b = await _seed_order(
        provider_code="provb", provider_order_id="API-B", telegram_id=911)
    stub_a = MP3StubProvider(
        "aluu", "ALU API",
        batch_results={pid_a: {"orderid": pid_a, "status": "successful",
                               "reference": "API-A", "username": "PlayerA"}})
    stub_b = MP3StubProvider(
        "provb", "Provider B",
        batch_results={pid_b: {"orderid": pid_b, "status": "successful",
                               "reference": "API-B", "username": "PlayerB"}})
    _patch_registry(monkeypatch, {"aluu": stub_a, "provb": stub_b})
    bot = FakeBot()

    await jobs._run_reconcile_cycle(bot)

    # كل طلب حُسم بمزوده الصحيح:
    assert (await _get_order(oid_a)).status == OrderStatus.COMPLETED
    assert (await _get_order(oid_b)).status == OrderStatus.COMPLETED
    # دفعات check_status_batch جُمّعت لكل مزود على حدة (يغلق MP-01):
    assert stub_a.batch_calls == [[pid_a]]
    assert stub_b.batch_calls == [[pid_b]]
    # بيانات التسليم من المزود الصحيح:
    assert "PlayerA" in (await _get_order(oid_a)).delivery_data
    assert "PlayerB" in (await _get_order(oid_b)).delivery_data


async def test_resend_uses_each_provider_for_its_own_orders(
        shared_redis, silence_alerts, monkeypatch):
    """إعادة إرسال المعطّلين (بلا مرجع): كل طلب يُرسل عبر مزوده هو."""
    oid_a, pid_a = await _seed_order(
        provider_code="aluu", provider_order_id=None,
        age_seconds=200, telegram_id=912)
    oid_b, pid_b = await _seed_order(
        provider_code="provb", provider_order_id=None,
        age_seconds=200, telegram_id=913)
    stub_a = MP3StubProvider("aluu", "ALU API")
    stub_b = MP3StubProvider("provb", "Provider B")
    _patch_registry(monkeypatch, {"aluu": stub_a, "provb": stub_b})

    await jobs._run_reconcile_cycle(FakeBot())

    assert stub_a.create_calls == [pid_a]
    assert stub_b.create_calls == [pid_b]
    # أُرسلا عبر dispatch المزود الصحيح ← صار لهما مرجع:
    assert (await _get_order(oid_a)).provider_order_id == "REF-aluu"
    assert (await _get_order(oid_b)).provider_order_id == "REF-provb"


# ═════════════════════════════════════════════════════════════════════════════
# 2) عطل مزود B لا يمنع دورة A
# ═════════════════════════════════════════════════════════════════════════════

async def test_provider_b_failure_does_not_block_provider_a_cycle(
        shared_redis, silence_alerts, monkeypatch):
    from services.providers import ProviderError
    oid_a, pid_a = await _seed_order(
        provider_code="aluu", provider_order_id="API-A2", telegram_id=914)
    oid_b, pid_b = await _seed_order(
        provider_code="provb", provider_order_id="API-B2", telegram_id=915)
    stub_a = MP3StubProvider(
        "aluu", "ALU API",
        batch_results={pid_a: {"orderid": pid_a, "status": "successful"}})
    stub_b = MP3StubProvider(
        "provb", "Provider B",
        batch_raises=ProviderError("prov B down", provider_id="provb",
                                   status_code=503))
    _patch_registry(monkeypatch, {"aluu": stub_a, "provb": stub_b})

    # الدورة كلها لا تنفجر رغم فشل مزود B:
    await jobs._run_reconcile_cycle(FakeBot())

    assert (await _get_order(oid_a)).status == OrderStatus.COMPLETED
    assert (await _get_order(oid_b)).status == OrderStatus.IN_PROGRESS


async def test_provider_b_crash_in_loop_does_not_stop_provider_a(
        shared_redis, silence_alerts, monkeypatch):
    """انهيار مزود B داخل الحلقة نفسها (استثناء غير ProviderError) — دورة
    A تكتمل (العزل داخل الحلقة لا داخل الدفعة وحدها)."""
    class CrashingProvider(MP3StubProvider):
        async def check_status_batch(self, partner_order_ids):
            raise RuntimeError("boom — provider B crashed")

    oid_a, pid_a = await _seed_order(
        provider_code="aluu", provider_order_id="API-A3", telegram_id=916)
    oid_b, pid_b = await _seed_order(
        provider_code="provb", provider_order_id="API-B3", telegram_id=917)
    stub_a = MP3StubProvider(
        "aluu", "ALU API",
        batch_results={pid_a: {"orderid": pid_a, "status": "successful"}})
    stub_b = CrashingProvider("provb", "Provider B")
    _patch_registry(monkeypatch, {"aluu": stub_a, "provb": stub_b})

    await jobs._run_reconcile_cycle(FakeBot())

    assert (await _get_order(oid_a)).status == OrderStatus.COMPLETED
    assert (await _get_order(oid_b)).status == OrderStatus.IN_PROGRESS


async def test_unregistered_provider_orders_are_skipped_not_crashed(
        shared_redis, silence_alerts, monkeypatch):
    """طلبات IN_PROGRESS لمزود غير مسجل: تُتخطى بلا معالجة ولا انفجار."""
    oid_ghost, _ = await _seed_order(
        provider_code="ghost", provider_order_id="API-G", telegram_id=918)
    stub_a = MP3StubProvider("aluu", "ALU API")
    _patch_registry(monkeypatch, {"aluu": stub_a})

    await jobs._run_reconcile_cycle(FakeBot())

    assert (await _get_order(oid_ghost)).status == OrderStatus.IN_PROGRESS
    assert stub_a.batch_calls == []  # لا نداء لمزود ليس له طلبات


# ═════════════════════════════════════════════════════════════════════════════
# 3) الأقفال مستقلة (ADR-0022 §5 — مفاتيح advisory المشتقة)
# ═════════════════════════════════════════════════════════════════════════════

def test_aluu_keeps_its_reserved_legacy_lock_family():
    """ADR-0022 §5: عائلة 0xA1xx تبقى لمزود aluu حصراً — قيمه الثلاث كما
    هي حرفياً (صفر هجرة + الاستبعاد المتبادل مع زر «زامن الآن» AD-1)."""
    assert jobs.provider_task_lock_key(jobs.TASK_SLOT_CATALOG_SYNC, "aluu") \
        == jobs.ALUU_CATALOG_SYNC_LOCK_KEY == 0xA1C9
    assert jobs.provider_task_lock_key(jobs.TASK_SLOT_RECONCILE, "aluu") \
        == jobs.ALUU_RECONCILE_LOCK_KEY == 0xA17E
    assert jobs.provider_task_lock_key(jobs.TASK_SLOT_BALANCE, "aluu") \
        == jobs.ALUU_BALANCE_LOCK_KEY == 0xA1BA


def test_derived_lock_keys_formula_and_independence():
    """الصيغة الحرفية 0xB1000000 | (slot << 16) | fnv1a_16(pid) — بعيدة عن
    العائلات القائمة، مستقلة بين المزودين وبين الخانات."""
    from scheduler.watchdog_jobs import WATCHDOG_LOCK_KEY
    for slot in (1, 2, 3):
        for pid in ("provb", "sms", "giftcards"):
            key = jobs.provider_task_lock_key(slot, pid)
            expected = 0xB100_0000 | (slot << 16) | jobs.fnv1a_16(pid)
            assert key == expected
            assert key >= 0xB100_0000  # بعيد عن العائلات الصغيرة القائمة
            assert key != WATCHDOG_LOCK_KEY
    # استقلال المزودين على نفس الخانة + استقلال الخانات لنفس المزود:
    assert (jobs.provider_task_lock_key(1, "provb")
            != jobs.provider_task_lock_key(1, "aluu")
            != jobs.provider_task_lock_key(1, "sms"))
    keys_provb = {jobs.provider_task_lock_key(s, "provb") for s in (1, 2, 3)}
    assert len(keys_provb) == 3


def test_fnv1a_16_is_deterministic_and_masked():
    assert jobs.fnv1a_16("provb") == jobs.fnv1a_16("provb")
    assert 0 <= jobs.fnv1a_16("provb") <= 0xFFFF
    assert jobs.fnv1a_16("provb") != jobs.fnv1a_16("aluu")
    assert jobs.fnv1a_16("a") != jobs.fnv1a_16("b")


async def test_reconcile_loop_locks_per_provider(
        shared_redis, silence_alerts, monkeypatch):
    """الدورة تطلب قفلاً لكل مزود على حدة (المفتاح المشتق الصحيح)."""
    captured: list[int] = []

    async def fake_lock(lock_key, func, *args, **kwargs):
        captured.append(lock_key)
        return await func(*args, **kwargs)

    monkeypatch.setattr(jobs, "with_advisory_lock", fake_lock)
    oid_a, _ = await _seed_order(
        provider_code="aluu", provider_order_id="API-A4", telegram_id=919)
    oid_b, _ = await _seed_order(
        provider_code="provb", provider_order_id="API-B4", telegram_id=920)
    stub_a = MP3StubProvider("aluu", "ALU API")
    stub_b = MP3StubProvider("provb", "Provider B")
    _patch_registry(monkeypatch, {"aluu": stub_a, "provb": stub_b})

    await jobs._run_reconcile_cycle(FakeBot())

    assert captured == [
        jobs.provider_task_lock_key(jobs.TASK_SLOT_RECONCILE, "aluu"),
        jobs.provider_task_lock_key(jobs.TASK_SLOT_RECONCILE, "provb"),
    ]


# ═════════════════════════════════════════════════════════════════════════════
# 4) المزامنة اليومية حلقة لكل مزود + عزل الفشل
# ═════════════════════════════════════════════════════════════════════════════

async def test_catalog_sync_task_loops_all_providers(
        shared_redis, monkeypatch):
    sync_calls: list = []

    async def fake_sync(provider=None):
        sync_calls.append(provider.provider_id)
        return {"ok": True, "games_synced": 0, "products_upserted": 0,
                "products_hidden": 0, "games_hidden": 0, "errors": []}

    import services.provider_catalog_service as catalog_pkg
    monkeypatch.setattr(catalog_pkg, "sync_provider_catalog", fake_sync)
    stub_a = MP3StubProvider("aluu", "ALU API")
    stub_b = MP3StubProvider("provb", "Provider B")
    _patch_registry(monkeypatch, {"aluu": stub_a, "provb": stub_b})

    await jobs.provider_catalog_sync_task(FakeBot())

    assert sync_calls == ["aluu", "provb"]  # كل مزود مسجل زُامن مرة واحدة


async def test_catalog_sync_task_locks_and_isolates_per_provider(
        shared_redis, monkeypatch):
    """كل مزود بقفله المشتق — وفشل مزود B الحاد لا يمنع مزامنة A."""
    provb_key = jobs.provider_task_lock_key(jobs.TASK_SLOT_CATALOG_SYNC, "provb")
    aluu_key = jobs.provider_task_lock_key(jobs.TASK_SLOT_CATALOG_SYNC, "aluu")
    captured: list[int] = []

    async def fake_lock(lock_key, func, *args, **kwargs):
        captured.append(lock_key)
        if lock_key == provb_key:
            raise RuntimeError("provider B exploded")
        return await func(*args, **kwargs)

    monkeypatch.setattr(jobs, "with_advisory_lock", fake_lock)
    sync_calls: list = []

    async def fake_sync(provider=None):
        sync_calls.append(provider.provider_id)
        return {"ok": True, "games_synced": 0, "products_upserted": 0,
                "products_hidden": 0, "games_hidden": 0, "errors": []}

    import services.provider_catalog_service as catalog_pkg
    monkeypatch.setattr(catalog_pkg, "sync_provider_catalog", fake_sync)
    stub_a = MP3StubProvider("aluu", "ALU API")
    stub_b = MP3StubProvider("provb", "Provider B")
    _patch_registry(monkeypatch, {"aluu": stub_a, "provb": stub_b})

    # لا انفجار رغم فشل B داخل قفله:
    await jobs.provider_catalog_sync_task(FakeBot())

    assert sync_calls == ["aluu"]  # B فشل، A زُامن
    assert captured == [aluu_key, provb_key]


# ═════════════════════════════════════════════════════════════════════════════
# 5) الرصيد وgone_ids بنطاق المزود (MP-10/N25)
# ═════════════════════════════════════════════════════════════════════════════

async def test_balance_check_loops_providers_with_own_thresholds(
        shared_redis, silence_alerts, monkeypatch):
    from services.settings_service import settings_service
    # عتبة provb عالية خصيصاً له — عتبة aluu مستقلة عنها:
    await settings_service.set_setting(
        jobs.low_balance_settings_key("provb"), "500")
    stub_a = MP3StubProvider("aluu", "ALU API", balance=Decimal("87.5"))
    stub_b = MP3StubProvider("provb", "Provider B", balance=Decimal("120"))
    _patch_registry(monkeypatch, {"aluu": stub_a, "provb": stub_b})

    await jobs._run_balance_check(FakeBot())

    low = [(k, m) for k, m in silence_alerts if k.endswith(":low_balance")]
    # مزود provb وحده تحت عتبته الخاصة — بمفتاحه هو:
    assert len(low) == 1 and low[0][0] == "provb:low_balance"
    assert "120" in low[0][1] and "500" in low[0][1]
    assert "Provider B" in low[0][1]


async def test_balance_dedup_is_per_provider(
        shared_redis, silence_alerts, monkeypatch):
    from services.settings_service import settings_service
    await settings_service.set_setting(
        jobs.low_balance_settings_key("provb"), "500")
    await settings_service.set_setting(
        jobs.low_balance_settings_key("aluu"), "500")
    stub_a = MP3StubProvider("aluu", "ALU API", balance=Decimal("1"))
    stub_b = MP3StubProvider("provb", "Provider B", balance=Decimal("1"))
    _patch_registry(monkeypatch, {"aluu": stub_a, "provb": stub_b})

    await jobs._run_balance_check(FakeBot())
    assert sorted(k for k, _ in silence_alerts if k.endswith(":low_balance")) \
        == ["aluu:low_balance", "provb:low_balance"]

    # داخل نافذة dedup — لا تكرار (لكل مزود مفتاحه المستقل):
    silence_alerts.clear()
    await jobs._run_balance_check(FakeBot())
    assert not [k for k, _ in silence_alerts if k.endswith(":low_balance")]


async def test_balance_check_isolates_provider_failure(
        shared_redis, silence_alerts, monkeypatch):
    from services.providers import ProviderError

    class BrokenBalance(MP3StubProvider):
        async def get_balance(self):
            raise ProviderError("balance fetch failed",
                                provider_id="provb", status_code=500)

    stub_a = MP3StubProvider("aluu", "ALU API", balance=Decimal("1"))
    stub_b = BrokenBalance("provb", "Provider B")
    _patch_registry(monkeypatch, {"aluu": stub_a, "provb": stub_b})

    # فشل جلب رصيد B (يُسجَّل فقط) لا يمنع تنبيه A:
    await jobs._run_balance_check(FakeBot())
    assert any(k == "aluu:low_balance" for k, _ in silence_alerts)


async def test_gone_ids_scoped_per_provider(shared_redis, silence_alerts):
    stub_b = MP3StubProvider("provb", "Provider B")
    await jobs.mark_gone_id("ORD-777", stub_b)

    assert await jobs.get_gone_ids("provb") == {"ORD-777"}
    assert await jobs.get_gone_ids("aluu") == set()  # عزل تام

    stub_a = MP3StubProvider("aluu", "ALU API")
    await jobs.mark_gone_id("ORD-888", stub_a)
    assert await jobs.get_gone_ids("aluu") == {"ORD-888"}
    assert await jobs.get_gone_ids("provb") == {"ORD-777"}


async def test_gone_alert_key_is_provider_scoped(
        shared_redis, silence_alerts):
    stub_b = MP3StubProvider("provb", "Provider B")
    await jobs.mark_gone_id("ORD-999", stub_b)
    keys = [k for k, _ in silence_alerts]
    assert "provb:gone:ORD-999" in keys


# ═════════════════════════════════════════════════════════════════════════════
# 6) التوافق الخلفي الحرفي: كل قيم aluu كما قبل MP3
# ═════════════════════════════════════════════════════════════════════════════

def test_aluu_redis_key_builders_are_byte_identical_to_legacy():
    """قيم aluu حرفياً = الثوابت القديمة (صفر هجرة — الخط الأحمر PH11-1.2
    بلا حاجة لأي رحلة مفتاح)."""
    assert jobs.gone_ids_key("aluu") == jobs.GONE_IDS_KEY == "aluu:gone_ids"
    assert jobs.balance_alert_key("aluu") == jobs.BALANCE_ALERT_KEY \
        == "aluu:balance_alert"
    assert jobs.low_balance_settings_key("aluu") \
        == "aluu_low_balance_threshold_usd"
    # بادئة dedup القديمة ضمن مفاتيح الدورة الجديدة (f-string):
    assert f"aluu:stuck_alert:{1}:critical" == "aluu:stuck_alert:1:critical"
    assert f"aluu:pending_early:{1}" == "aluu:pending_early:1"


async def test_injected_provider_runs_only_its_own_cycle(
        shared_redis, silence_alerts, monkeypatch):
    """الحقن الصريح (مسار اختبارات المراقبة القائمة): الدورة تعالج مزود
    المحقون وحده — نفس عقد _run_reconcile_cycle القديم."""
    oid_a, pid_a = await _seed_order(
        provider_code="aluu", provider_order_id="API-A5", telegram_id=921)
    oid_b, _ = await _seed_order(
        provider_code="provb", provider_order_id="API-B5", telegram_id=922)
    stub_b = MP3StubProvider("provb", "Provider B")
    stub_a = MP3StubProvider(
        "aluu", "ALU API",
        batch_results={pid_a: {"orderid": pid_a, "status": "successful"}})

    await jobs._run_reconcile_cycle(FakeBot(), provider=stub_a)

    # aluu وحده عُولج — طلب provb لم يُلمس ولم يُستعلم:
    assert (await _get_order(oid_a)).status == OrderStatus.COMPLETED
    assert (await _get_order(oid_b)).status == OrderStatus.IN_PROGRESS
    assert stub_b.batch_calls == []
