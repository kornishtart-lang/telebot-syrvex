"""
tests/test_phase9_aluu_monitor.py — [PHASE_9 / T7] المراقب الدوري.

معايير قبول T7 مغطاة (محاكاة دورة كاملة):
  1) إنهاء successful عبر الدفعة ← COMPLETED + إشعار الزبون.
  2) استرجاع error/cancelled عبر الدفعة ← REFUNDED + محفظة.
  3) إيقاف 410: المعرف المذنب يُعزل (بحث ثنائي داخل الدفعة) ويُستثنى من
     الاستعلامات التالية + تنبيه أدمن.
  4) إعادة إرسال المعطّل (انهيار بين أ وب): بلا مرجع وعمر > 120 ث ← dispatch.
  5) احترام chunk=50 (120 طلباً ← دفعات 50/50/20).
  6) لا استدعاء للاستعلام المفرد إطلاقاً — الكعب لا يملك أصلاً أي دالة
     استعلام مفرد/track؛ أي محاولة تكسر الاختبار (AttributeError).
  7) عدّاد إعادة الإرسال: 5 محاولات ثم توقف + تنبيه حرج.
  8) تعتيم الزمن (2 س تحذير / 24 س حرج) بـ dedup.
  9) مراقب الرصيد: تحت العتبة ← تنبيه مكرَّس بـ dedup 6 ساعات.
 10) التسجيل بنمط البيت + advisory locks مستقلة عن 0x0DBA.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from sqlalchemy import select

from database.constants import OrderStatus
from database.manager import db_manager
from database.models import Category, FinancialLog, Order, Product, User
from services.providers.base import ProviderOrderResult
from services.providers.exceptions import ProviderGoneError, ProviderTransientError
import scheduler.aluu_jobs as jobs


# ── عدة الاختبار ────────────────────────────────────────────────────────────

class MonitorStubProvider:
    """كعب المراقب: create_order + check_status_batch + get_balance حصراً —
    لا وجود لأي دالة استعلام مفرد أو track (أي محاولة = AttributeError يفشل
    بها الاختبار — إثبات بنيوي أن المراقب لا يستخدمها)."""

    provider_id = "aluu"
    display_name = "ALU (monitor stub)"

    def __init__(self, *, batch_results=None, batch_raises=None,
                 create_results=None, balance=Decimal("100")):
        self.batch_results = batch_results or {}
        self.batch_raises = batch_raises
        self.create_results = create_results or []
        self.balance = balance
        self.batch_calls: list[list[str]] = []
        self.create_calls: list[str] = []
        self.balance_calls = 0

    async def create_order(self, *, game_code, denom, user_id, server_id="",
                           charname="", partner_order_id, webhook_url=None):
        self.create_calls.append(partner_order_id)
        if self.create_results:
            result = self.create_results.pop(0)
            if isinstance(result, Exception):
                raise result
            return result
        return ProviderOrderResult(status="pending", reference="API-R", raw={})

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
    """التقاط التنبيهات بدل إرسالها فعلياً (كشف المفاتيح للتحقق)."""
    alerts: list[tuple[str, str]] = []

    async def fake_alert(message, alert_key=None):
        alerts.append((alert_key or "", message))
    monkeypatch.setattr(jobs, "_alert_admin", fake_alert)
    return alerts


async def _seed_provider_order(
    *, order_id=None, provider_order_id=None, age_seconds=300,
    partner_order_id=None, telegram_id=801, price_cents=101,
):
    """إنشاء طلب IN_PROGRESS للمزود بعمر مضبوط (تمثيل حالة ما بعد المرحلة أ)."""
    async with db_manager.get_session() as session:
        user = User(telegram_id=telegram_id, balance=10_000)
        session.add(user)
        cat = Category(name="شحن ببجي موبايل", is_provider_managed=True)
        session.add(cat)
        await session.flush()
        product = Product(
            category_id=cat.id, name="60 Diamonds", price_usd=price_cents,
            provider_code="aluu", external_game_code="pubgm",
            external_denom="60", requires_player_id=True,
            provider_cost_cents=92, stock_quantity=-1)
        session.add(product)
        await session.flush()
        order = Order(
            user_id=telegram_id, product_id=product.id, price_usd=price_cents,
            status=OrderStatus.IN_PROGRESS, execution_type="API",
            provider_code="aluu", player_id="800000000",
            provider_order_id=provider_order_id,
            created_at=datetime.now(timezone.utc) - timedelta(seconds=age_seconds),
        )
        session.add(order)
        await session.flush()
        order.partner_order_id = partner_order_id or f"ORD-{order.id}"
        await session.commit()
        return order.id, order.partner_order_id


async def _get_order(order_id: int) -> Order:
    async with db_manager.get_session() as session:
        return (await session.execute(
            select(Order).where(Order.id == order_id))).scalar_one()


# ── الدورة الكاملة ──────────────────────────────────────────────────────────

async def test_cycle_successful_batch_finalizes_and_notifies(
        shared_redis, silence_alerts):
    oid, pid = await _seed_provider_order(provider_order_id="API-OK")
    provider = MonitorStubProvider(batch_results={
        pid: {"orderid": pid, "status": "successful", "amount": 0.92,
              "reference": "API-OK", "username": "ProGamer"},
    })
    bot = FakeBot()

    await jobs._run_reconcile_cycle(bot, provider=provider)

    fetched = await _get_order(oid)
    assert fetched.status == OrderStatus.COMPLETED
    assert fetched.delivery_data and "ProGamer" in fetched.delivery_data
    # إشعار الزبون أُرسل (خارج الجلسة) — عبر دالة الإنهاء الموحدة:
    assert len(bot.sent) == 1 and "ProGamer" in bot.sent[0][1]
    # لا إعادة إرسال (لديه مرجع):
    assert provider.create_calls == []


async def test_cycle_error_batch_refunds(shared_redis, silence_alerts):
    oid, pid = await _seed_provider_order(
        provider_order_id="API-E", telegram_id=802)
    provider = MonitorStubProvider(batch_results={
        pid: {"orderid": pid, "status": "error"},
    })
    bot = FakeBot()

    await jobs._run_reconcile_cycle(bot, provider=provider)

    fetched = await _get_order(oid)
    assert fetched.status == OrderStatus.REFUNDED
    # الاسترجاع الموحد: REFUND مالية كاملة + إشعار زبون:
    async with db_manager.get_session() as session:
        refund_logs = (await session.execute(
            select(FinancialLog).where(
                FinancialLog.user_id == 802,
                FinancialLog.type == "REFUND"))).scalars().all()
    assert [int(r.amount) for r in refund_logs] == [101]
    # [PHASE_10.P3 / F2-ب — تحديث مقصود موثَّق] إشعار الزبون واحد +
    # الإشعار الإداري المقابل للاسترجاع (كان المسار لا يخطر الأدمن إطلاقاً):
    user_msgs = [m for cid, m in bot.sent if cid == 802]
    admin_msgs = [m for cid, m in bot.sent if cid != 802]
    assert len(user_msgs) == 1 and "محفظتك" in user_msgs[0]
    assert len(admin_msgs) == 1 and "أُستُرجع" in admin_msgs[0]


async def test_cycle_pending_stays_and_cancelled_refunds(shared_redis, silence_alerts):
    oid1, pid1 = await _seed_provider_order(
        provider_order_id="API-P", telegram_id=803)
    oid2, pid2 = await _seed_provider_order(
        provider_order_id="API-C", telegram_id=804)
    provider = MonitorStubProvider(batch_results={
        pid1: {"orderid": pid1, "status": "pending"},   # ليست نهائية — انتظر
        pid2: {"orderid": pid2, "status": "cancelled"},
    })

    await jobs._run_reconcile_cycle(FakeBot(), provider=provider)

    assert (await _get_order(oid1)).status == OrderStatus.IN_PROGRESS
    assert (await _get_order(oid2)).status == OrderStatus.REFUNDED


async def test_cycle_ignores_fresh_orders(shared_redis, silence_alerts):
    """عمر < 30 ثانية (الإرسال المباشر في منتصفه) — الدورة لا تلمسه إطلاقاً."""
    oid, pid = await _seed_provider_order(
        provider_order_id=None, age_seconds=10, telegram_id=805)
    provider = MonitorStubProvider()

    await jobs._run_reconcile_cycle(FakeBot(), provider=provider)

    assert provider.batch_calls == [] and provider.create_calls == []
    assert (await _get_order(oid)).status == OrderStatus.IN_PROGRESS


# ── 410 Gone ─────────────────────────────────────────────────────────────────

async def test_cycle_410_isolates_culprit_and_excludes_next_cycles(
        shared_redis, silence_alerts):
    """دفعة كاملة ترفع 410: البحث الثنائي يعزل المعرف المذنب — يُسجَّل gone
    + تنبيه، والدورة التالية تستثنيه من الاستعلامات."""
    oid1, pid1 = await _seed_provider_order(
        provider_order_id="API-1", telegram_id=806)
    oid2, pid2 = await _seed_provider_order(
        provider_order_id="API-2", telegram_id=807)
    oid3, pid3 = await _seed_provider_order(
        provider_order_id="API-3", telegram_id=808)

    class GoneOnceProvider(MonitorStubProvider):
        """النداء الجماعي يرفع 410؛ نداءات المعرف المذنب وحده ترفع 410 دائماً."""
        gone_ids = {pid2}

        async def check_status_batch(self, partner_order_ids):
            self.batch_calls.append(list(partner_order_ids))
            if set(partner_order_ids) & self.gone_ids:
                raise ProviderGoneError(
                    "410 gone", provider_id="aluu", status_code=410)
            return {pid: None for pid in partner_order_ids}

    provider = GoneOnceProvider()
    await jobs._run_reconcile_cycle(FakeBot(), provider=provider)

    # عُزل المعرف المذنب وسُجِّل + تنبيه أدمن:
    assert await jobs.get_gone_ids() == {pid2}
    assert any("aluu:gone" in key for key, _ in silence_alerts)

    # الدورة التالية: pid2 مستثنى (لا نداء له) — والطلبان الآخران يُسألان:
    provider2 = MonitorStubProvider(batch_results={})
    await jobs._run_reconcile_cycle(FakeBot(), provider=provider2)
    queried = {p for call in provider2.batch_calls for p in call}
    assert pid2 not in queried
    assert pid1 in queried and pid3 in queried


# ── إعادة إرسال المعطّلين (الانهيار بين أ وب) ──────────────────────────────

async def test_cycle_resends_stuck_order_and_heals(shared_redis, silence_alerts):
    """لا مرجع + عمر > 120 ث ← إعادة إرسال بنفس partner_orderid (آمن) —
    إنجاز فوري عند successful."""
    oid, pid = await _seed_provider_order(
        provider_order_id=None, age_seconds=200, telegram_id=809)
    provider = MonitorStubProvider(create_results=[
        ProviderOrderResult(
            status="successful", reference="API-HEALED",
            raw={"reference": "API-HEALED", "status": "successful",
                 "username": "ProGamer"})])

    await jobs._run_reconcile_cycle(FakeBot(), provider=provider)

    assert provider.create_calls == [pid]  # نفس المفتاح المقدس
    fetched = await _get_order(oid)
    assert fetched.status == OrderStatus.COMPLETED
    assert fetched.provider_order_id == "API-HEALED"


async def test_cycle_resend_waits_120_seconds(shared_redis, silence_alerts):
    """لا مرجع لكن عمره 60 ث فقط — لن يُعاد الإرسال قبل 120 ث."""
    oid, pid = await _seed_provider_order(
        provider_order_id=None, age_seconds=60, telegram_id=810)
    provider = MonitorStubProvider()

    await jobs._run_reconcile_cycle(FakeBot(), provider=provider)
    assert provider.create_calls == []
    assert (await _get_order(oid)).status == OrderStatus.IN_PROGRESS


async def test_cycle_resend_retry_limit_five(shared_redis, silence_alerts):
    """5 محاولات فاشلة (مهلة متكررة) ← تنبيه حرج + توقف إعادة الإرسال."""
    oid, pid = await _seed_provider_order(
        provider_order_id=None, age_seconds=300, telegram_id=811)
    transient = ProviderTransientError("timeout", provider_id="aluu", status_code=504)

    for cycle in range(6):
        provider = MonitorStubProvider(create_results=[transient])
        await jobs._run_reconcile_cycle(FakeBot(), provider=provider)

    # 5 محاولات فقط — السادسة توقفت (لا create سادس):
    from services.provider_dispatch_service import get_dispatch_retries
    assert await get_dispatch_retries(oid) == 5
    assert any("aluu:resend_exhausted" in key for key, _ in silence_alerts)
    # والطلب بقي IN_PROGRESS (لا استرجاع عند الفشل المؤقت):
    assert (await _get_order(oid)).status == OrderStatus.IN_PROGRESS


# ── الدفعات: chunk=50 ولا استعلام مفرد ──────────────────────────────────────

async def test_cycle_chunks_batch_at_50(shared_redis, silence_alerts):
    """120 طلباً مُرسَلاً ← 3 دفعات: 50/50/20 — نداء واحد في الدقيقة عندنا."""
    for i in range(120):
        await _seed_provider_order(
            provider_order_id=f"API-{i}", telegram_id=9000 + i)
    provider = MonitorStubProvider(batch_results={})

    await jobs._run_reconcile_cycle(FakeBot(), provider=provider)

    assert [len(c) for c in provider.batch_calls] == [50, 50, 20]
    # الكعب لا يملك أصلاً أي دالة استعلام مفرد/track — الدورة لم تلمس إلا
    # check_status_batch وcreate_order (الأخير صفر هنا):
    assert provider.create_calls == []


# ── تعتيم الزمن ──────────────────────────────────────────────────────────────

async def test_cycle_time_dimming_warn_and_critical(shared_redis, silence_alerts):
    oid_w, _ = await _seed_provider_order(
        provider_order_id="API-W", age_seconds=3 * 3600, telegram_id=830)
    oid_c, _ = await _seed_provider_order(
        provider_order_id="API-C", age_seconds=25 * 3600, telegram_id=831)

    await jobs._run_reconcile_cycle(FakeBot(), provider=MonitorStubProvider())

    warn_keys = [k for k, _ in silence_alerts if "aluu:stuck_warn" in k]
    critical_keys = [k for k, _ in silence_alerts if "aluu:stuck_critical" in k]
    assert len(warn_keys) == 1 and str(oid_w) in warn_keys[0]
    assert len(critical_keys) == 1 and str(oid_c) in critical_keys[0]

    # الدورة الثانية داخل نافذة dedup — لا تكرار:
    silence_alerts.clear()
    await jobs._run_reconcile_cycle(FakeBot(), provider=MonitorStubProvider())
    assert not [k for k, _ in silence_alerts if "aluu_stuck" in k]


# ── مراقب الرصيد ─────────────────────────────────────────────────────────────

async def test_balance_monitor_low_balance_alerts_with_dedup(
        shared_redis, silence_alerts):
    provider = MonitorStubProvider(balance=Decimal("3.20"))
    await jobs._run_balance_check(FakeBot(), provider=provider)
    low = [(k, m) for k, m in silence_alerts if k == "aluu:low_balance"]
    assert len(low) == 1
    assert "3.20" in low[0][1] and "5" in low[0][1]  # الرصيد + العتبة

    # خلال نافذة dedup — لا تكرار:
    silence_alerts.clear()
    await jobs._run_balance_check(FakeBot(), provider=provider)
    assert not [k for k, _ in silence_alerts if k == "aluu:low_balance"]


async def test_balance_monitor_healthy_balance_silent(
        shared_redis, silence_alerts):
    provider = MonitorStubProvider(balance=Decimal("87.5"))
    await jobs._run_balance_check(FakeBot(), provider=provider)
    assert not [k for k, _ in silence_alerts if k == "aluu:low_balance"]


async def test_balance_monitor_fetch_failure_is_silent(
        shared_redis, silence_alerts):
    class Broken(MonitorStubProvider):
        async def get_balance(self):
            raise ProviderTransientError("boom", provider_id="aluu", status_code=503)
    await jobs._run_balance_check(FakeBot(), provider=Broken())
    assert silence_alerts == []  # فشل تقني مؤقت — الدورة القادمة


# ── التسجيل بنمط البيت + advisory locks ─────────────────────────────────────

def test_registration_house_pattern_and_independent_locks():
    from scheduler.registration import register_all_jobs
    from scheduler.watchdog_jobs import WATCHDOG_LOCK_KEY

    scheduler = MagicMock()
    register_all_jobs(scheduler, object())

    by_id = {c.kwargs.get("id"): c for c in scheduler.add_job.call_args_list}
    # مهام ALU الثلاث مسجلة بالنمط الحرفي:
    for job_id, trigger, timing in (
        ("aluu_catalog_sync", "cron", None),
        ("aluu_reconcile", "interval", {"seconds": 60}),
        ("aluu_balance_monitor", "interval", {"minutes": 60}),
    ):
        call = by_id.get(job_id)
        assert call is not None, f"missing job {job_id}"
        assert call.args[1] == trigger
        assert call.kwargs.get("max_instances") == 1
        assert call.kwargs.get("coalesce") is True
        assert call.kwargs.get("misfire_grace_time") in (300, 3600)
        if timing:
            for key, value in timing.items():
                assert call.kwargs.get(key) == value
    # مفاتيح القفل مستقلة وموثقة — مختلفة عن watchdog وعن بعضها:
    keys = {jobs.ALUU_CATALOG_SYNC_LOCK_KEY, jobs.ALUU_RECONCILE_LOCK_KEY,
            jobs.ALUU_BALANCE_LOCK_KEY}
    assert len(keys) == 3
    assert WATCHDOG_LOCK_KEY not in keys


def test_advisory_locks_differ_from_watchdog_key():
    """القيم الحرفية الموثقة (مفاتيح ثابتة مستقلة): 0xA1C9/0xA17E/0xA1BA."""
    assert jobs.ALUU_CATALOG_SYNC_LOCK_KEY == 0xA1C9
    assert jobs.ALUU_RECONCILE_LOCK_KEY == 0xA17E
    assert jobs.ALUU_BALANCE_LOCK_KEY == 0xA1BA
    assert all(k != 0x0DBA for k in (
        jobs.ALUU_CATALOG_SYNC_LOCK_KEY,
        jobs.ALUU_RECONCILE_LOCK_KEY,
        jobs.ALUU_BALANCE_LOCK_KEY,
    ))
