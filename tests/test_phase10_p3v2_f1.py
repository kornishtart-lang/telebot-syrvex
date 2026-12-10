"""
tests/test_phase10_p3v2_f1.py — [PHASE_10.P3v2 / الموجة 1 / F1] بوابة كفاية
رصيد المزود قبل الخصم (أمر V1 §6/F1 حرفياً + إضافات V2/الموجة 1).

معايير قبول F1 (V1) المغطاة هنا:

  1) رصيد مزود 0$ وباقة تكلفتها 92 سنتاً → صفر طلبات، صفر سجلات PURCHASE،
     رسالة توقف مؤقت، تنبيه أدمن واحد (لا يتكرر داخل نافذة dedup ربع ساعة).
  2) رصيد 5$ والباقة 0.92$ → البوابة تمر والشراء يستقيم كالمعتاد.
  3) فشل نداء الرصيد (401/شبكة) → منع فشل مغلق — يغطيه اختبار الانحدار
     القائم test_unhealthy_balance_cached_and_blocks_gate و
     test_provider_403_failure_produces_no_deducted_order (يبقيان خضرين
     بالبوابة الكاملة — لا اختبار جديد مطلوب).
  4) البوابة بلا وسيط required_cost_cents لا تغير سلوكها القديم (توافق
     خلفي — رصيد صفري صحي تقنياً يمر كما قبل).

إضافات V2: السبب الرابع insufficient_balance في ثوابت provider_health ·
get_provider_health تعيد الرصيد Decimal جاهزاً (حياً ومن الكاش) · تنبيه
الأدمن بمفتاح dedup ربع ساعة aluu:balance_insufficient_alert · لا تغيير
لواجهة البوابة الخارجية.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.fsm.storage.base import StorageKey
from sqlalchemy import select


# ── أحداث وسيط FSM مزيفة (نفس عرف tests/test_phase10_p3v2_wave0.py) ────────

class FakeMessage:
    def __init__(self):
        self.sent: list[tuple[str, object]] = []

    async def answer(self, text, reply_markup=None, parse_mode=None):
        self.sent.append((text, reply_markup))

    async def edit_text(self, text, reply_markup=None, parse_mode=None):
        self.sent.append((text, reply_markup))


class FakeCallback:
    def __init__(self, data: str = ""):
        self.data = data
        self.message = FakeMessage()
        self.answered: list = []

    @property
    def sent(self):
        return self.message.sent

    async def answer(self, text=None, show_alert=False):
        self.answered.append(text)


class FakeBotF1:
    """بوت كعب لاتمام مسار dispatch في اختبار المسار السليم."""

    def __init__(self):
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None):
        self.sent.append((chat_id, text))


def make_state() -> FSMContext:
    return FSMContext(storage=MemoryStorage(),
                      key=StorageKey(bot_id=1, chat_id=1, user_id=1))


def _texts(event) -> list[str]:
    return [t for t, _ in event.sent]


# ── عدة المزود الكعب (نفس عرف test_phase10_critical_fixes) ─────────────────

class StubProvider:
    provider_id = "aluu"
    display_name = "ALU (stub)"

    def __init__(self, *, balance=Decimal("50"), create_status="pending"):
        self.balance = balance
        self.create_status = create_status
        self.balance_calls = 0
        self.create_calls: list[dict] = []

    async def check_player(self, game_code, user_id, server_id="", charname=""):
        from services.providers.base import PlayerCheckResult
        return PlayerCheckResult(valid=True, nickname="ProGamer")

    async def create_order(self, *, game_code, denom, user_id, server_id="",
                           charname="", partner_order_id, webhook_url=None):
        from services.providers.base import ProviderOrderResult
        self.create_calls.append({"partner_order_id": partner_order_id})
        return ProviderOrderResult(
            status=self.create_status, reference="API-F1",
            amount_usd=Decimal("0.92"),
            raw={"status": self.create_status, "reference": "API-F1"})

    async def get_balance(self):
        self.balance_calls += 1
        return self.balance

    async def get_server_options(self, game_code):
        return {"serverMode": "none"}


# ── fixtures ────────────────────────────────────────────────────────────────

@pytest.fixture
def shared_redis(monkeypatch):
    import fakeredis.aioredis
    import utils.lifecycle as lifecycle
    fake = fakeredis.aioredis.FakeRedis()
    monkeypatch.setattr(lifecycle, "_g_redis", fake, raising=False)
    yield fake


@pytest.fixture
def buyer():
    async def _make(telegram_id=940, balance_cents=10_000):
        from database.manager import db_manager
        from database.models import User
        async with db_manager.get_session() as session:
            session.add(User(telegram_id=telegram_id, balance=balance_cents))
            await session.commit()
            return telegram_id
    return _make


@pytest.fixture
def provider_product():
    """منتج مزود بتكلفة مزود معروفة (92 سنتاً) وسعر 1.01$."""
    async def _make(**overrides):
        from database.manager import db_manager
        from database.models import Category, Product
        async with db_manager.get_session() as session:
            cat = Category(name="شحن ببجي F1", is_provider_managed=True)
            session.add(cat)
            await session.flush()
            product = Product(
                category_id=cat.id, name="60 Diamonds", price_usd=101,
                provider_code="aluu", external_game_code="pubgm",
                external_denom="60", requires_player_id=True,
                provider_cost_cents=92, stock_quantity=-1)
            for key, value in overrides.items():
                setattr(product, key, value)
            session.add(product)
            await session.commit()
            return product.id
    return _make


async def _load_user(telegram_id: int):
    from database.manager import db_manager
    from database.models import User
    async with db_manager.get_session() as session:
        return (await session.execute(
            select(User).where(User.telegram_id == telegram_id))).scalar_one()


async def _orders() -> list:
    from database.manager import db_manager
    from database.models import Order
    async with db_manager.get_session() as session:
        return (await session.execute(select(Order))).scalars().all()


async def _purchase_logs(telegram_id: int) -> list:
    from database.manager import db_manager
    from database.models import FinancialLog
    async with db_manager.get_session() as session:
        rows = (await session.execute(
            select(FinancialLog).where(
                FinancialLog.user_id == telegram_id))).scalars().all()
    return [r for r in rows
            if "PURCHASE" in str(getattr(r, "type", "")).upper()]


def _patch_gate_provider(monkeypatch, stub: StubProvider):
    """توجيه get_provider داخل وحدة الصحة — البوابة الحقيقية تعمل بكاملها."""
    import services.provider_health as health_mod
    monkeypatch.setattr(health_mod, "get_provider", lambda pid: stub)


def _capture_alerts(monkeypatch) -> list[tuple[str, str]]:
    """التقاط تنبيهات الأدمن الحرجة (مفتاح، رسالة) — لا إرسال حقيقي."""
    captured: list[tuple[str, str]] = []

    async def _fake_notify(message, alert_key=None):
        captured.append((alert_key or "", message))

    import services.notification_admin_alerts as alerts_mod
    monkeypatch.setattr(alerts_mod, "_notify_admins_critical_failure", _fake_notify)
    return captured


# ═════════════════════════════════════════════════════════════════════════════
# معيار القبول 1 — رصيد صفري + باقة بتكلفة: منع كامل قبل الخصم + تنبيه واحد
# ═════════════════════════════════════════════════════════════════════════════

class TestF1ZeroBalanceBlocksBeforeDeduction:

    async def test_zero_balance_no_order_no_purchase_log_one_alert(
            self, buyer, provider_product, monkeypatch, shared_redis):
        """السيناريو الحرفي لشكوى المالك رقم 5 (F-01): رصيد مزود 0$ وباقة
        تكلفتها 92 سنتاً → صفر طلبات، صفر سجلات PURCHASE، رسالة توقف مؤقت،
        تنبيه أدمن واحد لا يتكرر داخل نافذة dedup ربع الساعة."""
        import modules.orders.handlers.purchase_handlers as ph
        import services.provider_health as health_mod

        uid = await buyer(telegram_id=941)
        pid = await provider_product()
        stub = StubProvider(balance=Decimal("0"))
        _patch_gate_provider(monkeypatch, stub)
        monkeypatch.setattr(ph, "get_idempotency_guard", lambda: None)
        alerts = _capture_alerts(monkeypatch)

        state = make_state()
        await state.set_state(ph.PurchaseFSM.confirming_purchase)
        await state.update_data(product_id=pid, lang="ar",
                                player_id="800000000", server_id="2001")
        callback = FakeCallback()
        await ph.execute_purchase_handler(callback, state, await _load_user(uid))

        # صفر طلبات وصفر سجلات شراء ولا نقص رصيد:
        assert await _orders() == [], "أُنشئ طلب رغم عدم كفاية رصيد المزود"
        assert await _purchase_logs(uid) == [], "سجل PURCHASE رغم منع البوابة"
        user = await _load_user(uid)
        assert user.balance == 10_000, "خُصم رصيد الزبون قبل كفاية المزود"
        # رسالة التوقف المؤقت (purchase_provider_unavailable):
        assert callback.message.sent, "لم تُعرض أي رسالة"
        assert any(("متوقفة مؤقتاً" in t or "temporarily unavailable" in t)
                   for t in _texts(callback)), "رسالة غير رسالة التوقف المؤقت"
        # الرحلة طُويت:
        assert await state.get_state() is None
        # تنبيه أدمن واحد مكرَّس بمفتاح الكفاية:
        assert len(alerts) == 1, f"تنبيهات غير متوقعة: {alerts}"
        assert alerts[0][0] == "aluu:balance_insufficient"
        assert "0.92" in alerts[0][1] and "الشحن" in alerts[0][1]
        # مفتاح dedup ربع الساعة مكتوب فعلاً في Redis:
        assert await shared_redis.exists(
            health_mod.balance_insufficient_alert_key("aluu"))

        # ── المحاولة الثانية داخل نافذة dedup: تنبيه لا يتكرر ──────────
        state2 = make_state()
        await state2.set_state(ph.PurchaseFSM.confirming_purchase)
        await state2.update_data(product_id=pid, lang="ar",
                                 player_id="800000000", server_id="2001")
        callback2 = FakeCallback()
        await ph.execute_purchase_handler(
            callback2, state2, await _load_user(uid))
        assert await _orders() == []
        assert len(alerts) == 1, (
            f"التنبيه تكرر داخل نافذة dedup ربع الساعة: {alerts}")

    async def test_gate_returns_insufficient_balance_reason(
            self, monkeypatch, shared_redis):
        """السبب الرابع المسجل في الثوابت يعاد من البوابة الحقيقية."""
        import services.provider_health as health_mod
        stub = StubProvider(balance=Decimal("0.5"))  # أقل من 0.92
        _patch_gate_provider(monkeypatch, stub)
        _capture_alerts(monkeypatch)

        ok, reason = await health_mod.provider_purchase_gate(
            "aluu", required_cost_cents=92)
        assert ok is False
        assert reason == health_mod.REASON_INSUFFICIENT_BALANCE


# ═════════════════════════════════════════════════════════════════════════════
# معيار القبول 2 — رصيد كافٍ: البوابة تمر والشراء يستقيم
# ═════════════════════════════════════════════════════════════════════════════

class TestF1SufficientBalancePasses:

    async def test_five_dollar_balance_purchase_completes(
            self, buyer, provider_product, monkeypatch, shared_redis):
        """رصيد 5$ والباقة 0.92$ → البوابة تمر والشراء يستقيم كالمعتاد
        (طلب + خصم + إرسال للمزود — لا كسر للمسار السليم)."""
        import modules.orders.handlers.purchase_handlers as ph
        import services.provider_dispatch_service as pds
        import services.notifications._service as notif_svc

        uid = await buyer(telegram_id=942)
        pid = await provider_product()
        stub = StubProvider(balance=Decimal("5"), create_status="pending")
        _patch_gate_provider(monkeypatch, stub)
        monkeypatch.setattr(ph, "get_idempotency_guard", lambda: None)
        monkeypatch.setattr(pds, "get_provider", lambda pid_: stub)
        monkeypatch.setattr(pds, "is_auto_dispatch_paused",
                            lambda *a, **kw: _not_paused())
        _capture_alerts(monkeypatch)

        async def _no_admins(**_kw):
            return None
        monkeypatch.setattr(notif_svc.notification_service,
                            "notify_admins_new_order", _no_admins)

        state = make_state()
        await state.set_state(ph.PurchaseFSM.confirming_purchase)
        await state.update_data(product_id=pid, lang="ar",
                                player_id="800000000", server_id="2001")

        callback = FakeCallback()
        callback.bot = FakeBotF1()
        await ph.execute_purchase_handler(callback, state, await _load_user(uid))

        orders = await _orders()
        assert len(orders) == 1, "المسار السليم انكسر — الطلب لم يُنشأ"
        user = await _load_user(uid)
        assert user.balance == 10_000 - 101, "الخصم لم يتم كالمعتاد"
        # الإرسال للمزود تم فعلاً (dispatch مكتمل بالكعب):
        assert stub.create_calls, "لم يُرسل الطلب للمزود"

    async def test_exact_cost_balance_passes(self, monkeypatch, shared_redis):
        """رصيد يساوي التكلفة بالضبط (0.92$) → كفاية (الحد inclusive)."""
        import services.provider_health as health_mod
        stub = StubProvider(balance=Decimal("0.92"))
        _patch_gate_provider(monkeypatch, stub)
        _capture_alerts(monkeypatch)

        ok, reason = await health_mod.provider_purchase_gate(
            "aluu", required_cost_cents=92)
        assert ok is True and reason == ""


async def _not_paused():
    return False


# ═════════════════════════════════════════════════════════════════════════════
# معيار القبول 4 — توافق خلفي: بلا required_cost_cents سلوك اليوم حرفياً
# ═════════════════════════════════════════════════════════════════════════════

class TestF1BackwardCompatibility:

    async def test_gate_without_cost_arg_zero_balance_still_passes(
            self, monkeypatch, shared_redis):
        """البوابة كما يستدعيها كل مستدعٍ قائم (بلا الوسيط الجديد): رصيد
        صفري صحي تقنياً يمر — سلوك ما قبل F1 حرفياً (لا فحص كفاية)."""
        import services.provider_health as health_mod
        stub = StubProvider(balance=Decimal("0"))
        _patch_gate_provider(monkeypatch, stub)
        alerts = _capture_alerts(monkeypatch)

        ok, reason = await health_mod.provider_purchase_gate("aluu")
        assert ok is True and reason == ""
        assert alerts == [], "تنبيه كفاية بلا فحص كفاية — تسريب منطق"

    async def test_none_cost_skips_sufficiency(
            self, monkeypatch, shared_redis):
        """required_cost_cents=None صراحةً = نفس عدم التمرير (منتج مزود بلا
        تكلفة معروفة بعد — provider_cost_cents عمود قابل للفراغ)."""
        import services.provider_health as health_mod
        stub = StubProvider(balance=Decimal("0.10"))
        _patch_gate_provider(monkeypatch, stub)
        _capture_alerts(monkeypatch)

        ok, reason = await health_mod.provider_purchase_gate(
            "aluu", required_cost_cents=None)
        assert ok is True and reason == ""


# ═════════════════════════════════════════════════════════════════════════════
# إضافة V2 — الرصيد Decimal جاهزاً (حياً ومن الكاش) + واجهة dict كما هي
# ═════════════════════════════════════════════════════════════════════════════

class TestF1DecimalBalance:

    async def test_live_and_cached_balance_are_decimal(self, monkeypatch,
                                                       shared_redis):
        """get_provider_health تعيد الرصيد Decimal جاهزاً في المسارين:
        الفحص الحي والقراءة من الكاش (السلسلة تُحلَّل عند الاستخدام)."""
        import services.provider_health as health_mod
        stub = StubProvider(balance=Decimal("12.34"))
        _patch_gate_provider(monkeypatch, stub)

        live = await health_mod.get_provider_health(stub)
        assert live["ok"] is True
        assert isinstance(live["balance"], Decimal)
        assert live["balance"] == Decimal("12.34")

        cached = await health_mod.get_provider_health(stub)
        assert isinstance(cached["balance"], Decimal), (
            "الرصيد من الكاش عاد سلسلة — الحل عند القراءة واجب (نص V1)")
        assert cached["balance"] == Decimal("12.34")
        assert stub.balance_calls == 1  # الثاني من الكاش

    async def test_reason_registered_in_constants(self):
        """السبب الرابع مسجل في ثوابت provider_health مع بقية الأسباب
        (إضافة V2 الحرفية) ومعروض في __all__."""
        import services.provider_health as health_mod
        assert health_mod.REASON_INSUFFICIENT_BALANCE == "insufficient_balance"
        assert "REASON_INSUFFICIENT_BALANCE" in health_mod.__all__
        assert health_mod.balance_insufficient_alert_key("aluu") == \
            "aluu:balance_insufficient_alert"
        assert health_mod.BALANCE_INSUFFICIENT_ALERT_TTL == 15 * 60
