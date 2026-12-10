"""
tests/test_phase10_critical_fixes.py — [PHASE_10 / المرحلة الأولى] الإصلاحات
الحرجة لرحلة الشراء (خطة التطوير الاحترافية — المهام 1-1 إلى 1-4).

معايير إنجاز المرحلة كما وردت في الخطة، مغطاة هنا:

  المهمة 1-1 (E-01 — خطوة اسم اللاعب):
    1) باقة requiresCharName ← خطوة اسم في FSM بعد السيرفر وقبل الفحص، بلا
       زر تخطٍّ، والاسم يُمرَّر لنداء الفحص (game-check?...&charname=).
    2) اسم غير صالح ← إعادة الطلب بلا تقدم.
    3) دفاع العمق: execute_purchase لباقة requiresCharName بلا اسم ← رفض قبل
       أي خصم (فشل مغلق — لا طلب ولا FinancialLog).
    4) dispatch يمرر charname حرفياً لنداء إنشاء الطلب.
    5) رحلة كاملة (سيرفر + اسم + فحص) — موجّه المسار لا يتخطى خطوة.

  المهمة 1-2 (E-02 — بوابة صحة المزود قبل الخصم):
    6) محاكاة عطل مزود برمز 403 (فحص الرصيد) لا تنتج أي طلب مخصوم.
    7) علم إيقاف الإرسال الآلي ← البوابة تمنع الخصم.
    8) كاش الصحة (نافذة 60 ث): نداء رصيد واحد مهما تكررت المحاولات.
    9) فشل تقني في الفحص (403-IP/401/مهلة) ← منع البيع نهائياً (لا احتياط
       كتابي) + إيقاف الإرسال الآلي + تنبيه الأدمن.
   10) نفاد الحصة (403 برمز حصة) وحده ← الاحتياط الكتابي المزدوج.
   11) is_quota_exhaustion_error: مصفوفة الحالات (IP/بلا رمز/401/429 = تقني).

  المهمة 1-3 (E-03 — اللقب الموثّق على الطلب):
   12) execute_purchase يخزن verified_nickname على الطلب.
   13) الإنهاء عبر المسار الدفعي (رد status/batch بلا username) ← إشعار
       الإنجاز يحمل اللقب المحفوظ + بيانات التسليم تحمله.
   14) رد الإنشاء المباشر يحمل username ← username يظل الأولوية.

  المهمة 1-4 (E-04/E-05/E-06 — الحزمة السريعة):
   15) rubolx في القائمة البيضاء وroblox خارجها.
   16) رد فوري «قيد التنفيذ» قبل نداء الإرسال (لا صمت حتى انتهاء المهلة).
   17) ترقيم صفحات قائمة السيرفرات: 40 زراً بالصفحة + تنقل، والاختيار
       بمؤشر القائمة الكاملة — لا كسر حد الأزرار.
   18) كل مفاتيح i18n الجديدة موجودة بلغتين.
"""
from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.fsm.storage.base import StorageKey
from sqlalchemy import select

from database.constants import OrderStatus
from database.manager import db_manager
from database.models import Category, FinancialLog, Order, Product, User
from services.order_service import order_service
from services.providers.base import PlayerCheckResult, ProviderOrderResult
from services.providers.exceptions import (
    ProviderAuthError,
    ProviderForbiddenError,
    ProviderRateLimited,
    ProviderTransientError,
)
import modules.orders.handlers.purchase_handlers as ph
import services.provider_dispatch_service as pds
import services.provider_health as health_mod

# ── أحداث وسياق FSM مزيفة (نفس عرف المستودع) ───────────────────────────────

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


class FakeBot:
    def __init__(self):
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None):
        self.sent.append((chat_id, text))


def make_state() -> FSMContext:
    return FSMContext(storage=MemoryStorage(),
                      key=StorageKey(bot_id=1, chat_id=1, user_id=1))


def _fake_msg(text: str) -> FakeMessage:
    msg = FakeMessage()
    msg.text = text
    return msg


def _texts(event) -> list[str]:
    return [t for t, _ in event.sent]


def _buttons(event) -> list[str]:
    return [b.text for row in event.sent[0][1].inline_keyboard for b in row]


# ── عدة المزود الكعب: فحص + إنشاء + رصيد + سيرفرات ─────────────────────────

class StubProvider:
    """مزود كعب كامل العقد: check_player/create_order/get_balance/server-options."""
    provider_id = "aluu"
    display_name = "ALU (stub)"

    def __init__(self, *, check_result=None, check_raises=None,
                 create_result=None, balance=Decimal("50"),
                 balance_raises=None, server_options=None):
        self.check_result = check_result or PlayerCheckResult(
            valid=True, nickname="ProGamer")
        self.check_raises = check_raises
        self.create_result = create_result
        self.balance = balance
        self.balance_raises = balance_raises
        self.server_options = server_options or {"serverMode": "none"}
        self.check_calls: list[dict] = []
        self.create_calls: list[dict] = []
        self.balance_calls = 0

    async def check_player(self, game_code, user_id, server_id="", charname=""):
        self.check_calls.append(
            {"game": game_code, "user_id": user_id,
             "server_id": server_id, "charname": charname})
        if self.check_raises is not None:
            raise self.check_raises
        return self.check_result

    async def create_order(self, *, game_code, denom, user_id, server_id="",
                           charname="", partner_order_id, webhook_url=None):
        self.create_calls.append({
            "game": game_code, "denom": denom, "user_id": user_id,
            "server_id": server_id, "charname": charname,
            "partner_order_id": partner_order_id,
        })
        if self.create_result is not None:
            return self.create_result
        return ProviderOrderResult(
            status="pending", reference="API-REF-1",
            amount_usd=Decimal("0.92"),
            raw={"orderid": "ORD-X", "reference": "API-REF-1",
                 "status": "pending", "amount": 0.92})

    async def get_balance(self):
        self.balance_calls += 1
        if self.balance_raises is not None:
            raise self.balance_raises
        return self.balance

    async def get_server_options(self, game_code):
        return self.server_options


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
    async def _make(telegram_id=810, balance_cents=10_000):
        async with db_manager.get_session() as session:
            session.add(User(telegram_id=telegram_id, balance=balance_cents))
            await session.commit()
            return telegram_id
    return _make


@pytest.fixture
def provider_product():
    async def _make(**overrides):
        async with db_manager.get_session() as session:
            cat = Category(name="شحن ببجي موبايل", is_provider_managed=True)
            session.add(cat)
            await session.flush()
            product = Product(
                category_id=cat.id, name="60 Diamonds", price_usd=101,
                provider_code="aluu", external_game_code="pubgm",
                external_denom="60", requires_player_id=True,
                stock_quantity=-1)
            for key, value in overrides.items():
                setattr(product, key, value)
            session.add(product)
            await session.commit()
            return product.id
    return _make


def _patch_provider(monkeypatch, stub: StubProvider):
    monkeypatch.setattr(ph, "get_provider", lambda pid: stub)


def _patch_gate_provider(monkeypatch, stub: StubProvider):
    """توجيه get_provider داخل وحدة الصحة نفسها (البوابة الحقيقية تعمل)."""
    monkeypatch.setattr(health_mod, "get_provider", lambda pid: stub)


async def _product(product_id: int) -> Product:
    async with db_manager.get_session() as session:
        return (await session.execute(
            select(Product).where(Product.id == product_id))).scalar_one()


async def _load_user(telegram_id: int) -> User:
    async with db_manager.get_session() as session:
        return (await session.execute(
            select(User).where(User.telegram_id == telegram_id))).scalar_one()


async def _orders() -> list[Order]:
    async with db_manager.get_session() as session:
        return (await session.execute(select(Order))).scalars().all()


async def _logs(telegram_id: int) -> dict[str, list[int]]:
    async with db_manager.get_session() as session:
        rows = (await session.execute(
            select(FinancialLog).where(FinancialLog.user_id == telegram_id)
        )).scalars().all()
    out: dict[str, list[int]] = {}
    for row in rows:
        key = row.type.value if hasattr(row.type, "value") else str(row.type)
        out.setdefault(key, []).append(row.amount)
    return out


# ═════════════════════════════════════════════════════════════════════════════
# المهمة 1-1 (E-01) — خطوة اسم اللاعب
# ═════════════════════════════════════════════════════════════════════════════

async def test_charname_step_asked_after_server_before_check(
        provider_product, monkeypatch):
    """باقة تتطلب اسماً: بعد المعرف والسيرفر ← خطوة الاسم (بلا زر تخطٍّ)
    قبل أي فحص اسم أو خصم."""
    product_id = await provider_product(
        requires_server_id=True, requires_charname=True)
    stub = StubProvider(server_options={"serverMode": "none"})
    _patch_provider(monkeypatch, stub)
    state = make_state()
    await state.update_data(product_id=product_id, lang="ar",
                            player_id="800000000")

    event = FakeCallback()
    await ph._provider_purchase_step(event, state, await _product(product_id), "ar")

    assert await state.get_state() == ph.PurchaseFSM.waiting_for_player_name
    text = _texts(event)[0]
    assert "Player Name" in text or "اسم اللاعب" in text
    buttons = _buttons(event)
    assert all("تخطي" not in b for b in buttons)      # لا تخطٍّ — إلزامي
    assert any("إلغاء" in b for b in buttons)
    assert stub.check_calls == []                     # لا فحص قبل الاسم


async def test_charname_input_stored_and_sent_to_namecheck(
        provider_product, monkeypatch):
    """إدخال اسم صالح ← يُخزّن في state ويُمرَّر حرفياً لنداء الفحص."""
    product_id = await provider_product(requires_charname=True)
    stub = StubProvider(check_result=PlayerCheckResult(
        valid=True, nickname="ProGamer"))
    _patch_provider(monkeypatch, stub)
    state = make_state()
    await state.update_data(product_id=product_id, lang="ar",
                            player_id="800000000")

    msg = _fake_msg("Syrian Pro")
    await ph.handle_player_name_input(msg, state, user=None)

    data = await state.get_data()
    assert data["charname"] == "Syrian Pro"
    # الاسم وصل لنداء الفحص (game-check?...&charname=):
    assert stub.check_calls == [{
        "game": "pubgm", "user_id": "800000000",
        "server_id": "", "charname": "Syrian Pro"}]
    # اللقب الموثّق صار في state والرحلة بلغت التأكيد:
    assert data.get("verified_nickname") == "ProGamer"
    assert await state.get_state() == ph.PurchaseFSM.confirming_purchase
    # الاسم ظاهر في ملخص التأكيد:
    assert "Syrian Pro" in _texts(msg)[-1]


async def test_charname_invalid_input_rejected(provider_product, monkeypatch):
    """اسم غير صالح (فارغ/طويل/رموز غريبة/كوماند) ← إعادة الطلب بلا تقدم."""
    product_id = await provider_product(requires_charname=True)
    stub = StubProvider()
    _patch_provider(monkeypatch, stub)
    state = make_state()
    await state.update_data(product_id=product_id, lang="ar",
                            player_id="800000000")
    await state.set_state(ph.PurchaseFSM.waiting_for_player_name)

    for bad in ("", "x" * 65, "///start", "!!@#$"):
        msg = _fake_msg(bad)
        await ph.handle_player_name_input(msg, state, user=None)
        assert await state.get_state() == ph.PurchaseFSM.waiting_for_player_name
    assert stub.check_calls == []
    assert "charname" not in (await state.get_data())


async def test_execute_purchase_rejects_missing_charname_before_deduction(
        buyer, provider_product):
    """دفاع العمق (فشل مغلق): باقة requiresCharName بلا اسم ← رفض قبل أي
    خصم — لا طلب ولا FinancialLog ولا نقص رصيد."""
    uid = await buyer(telegram_id=811)
    pid = await provider_product(requires_charname=True)

    success, message, order = await order_service.execute_purchase(
        user_id=uid, product_id=pid, player_id="800000000",
        server_id=None, charname=None)

    assert success is False
    assert "اسم اللاعب" in message
    assert await _orders() == []
    assert await _logs(uid) == {}


async def test_dispatch_passes_charname_to_create_order(
        buyer, provider_product, monkeypatch):
    """[E-01] المرحلة ب: charname يصل حرفياً لنداء إنشاء الطلب."""
    uid = await buyer(telegram_id=812)
    pid = await provider_product(requires_charname=True)

    success, _, order = await order_service.execute_purchase(
        user_id=uid, product_id=pid, player_id="800000000",
        server_id="2001", charname="Syrian Pro",
        verified_nickname="ProGamer")
    assert success is True

    stub = StubProvider()

    async def _not_paused(*args, **kwargs):
        return False
    monkeypatch.setattr(pds, "is_auto_dispatch_paused", _not_paused)
    outcome = await pds.dispatch(order.id, bot=FakeBot(),
                                 provider=stub, notify=False)

    assert outcome == pds.OUTCOME_PENDING
    assert stub.create_calls == [{
        "game": "pubgm", "denom": "60", "user_id": "800000000",
        "server_id": "2001", "charname": "Syrian Pro",
        "partner_order_id": f"ORD-{order.id}"}]

    async with db_manager.get_session() as session:
        stored = (await session.execute(
            select(Order).where(Order.id == order.id))).scalar_one()
    assert stored.charname == "Syrian Pro"
    assert stored.verified_nickname == "ProGamer"


async def test_full_journey_server_then_name_then_check(
        provider_product, monkeypatch, shared_redis):
    """رحلة كاملة لباقة تتطلب سيرفراً واسماً معاً: السيرفر أولاً ثم الاسم
    (الموجّه لا يتخطى خطوة بعد إعادة التوجيه من معالج السيرفر)."""
    product_id = await provider_product(
        requires_server_id=True, requires_charname=True)
    stub = StubProvider(server_options={
        "serverMode": "select",
        "server_list": [{"value": "os_euro", "label": "Europe"}],
    })
    _patch_provider(monkeypatch, stub)
    state = make_state()
    await state.update_data(product_id=product_id, lang="ar",
                            player_id="800000000")

    event = FakeCallback()
    await ph._provider_purchase_step(event, state, await _product(product_id), "ar")
    assert await state.get_state() == ph.PurchaseFSM.waiting_for_server_id

    # اختيار السيرفر ← العودة للموجّه ← خطوة الاسم (لا قفز للفحص):
    select_cb = FakeCallback(data="srvopt:0")
    await ph.handle_server_option_selected(select_cb, state)
    assert await state.get_state() == ph.PurchaseFSM.waiting_for_player_name
    assert stub.check_calls == []

    # إدخال الاسم ← الفحص بالسيرفر والاسم معاً:
    msg = _fake_msg("Syrian Pro")
    await ph.handle_player_name_input(msg, state, user=None)
    assert stub.check_calls == [{
        "game": "pubgm", "user_id": "800000000",
        "server_id": "os_euro", "charname": "Syrian Pro"}]


# ═════════════════════════════════════════════════════════════════════════════
# المهمة 1-2 (E-02) — بوابة صحة المزود قبل الخصم
# ═════════════════════════════════════════════════════════════════════════════

async def _run_confirm_handler(uid: int, pid: int, monkeypatch,
                               *, gate_stub=None, patch_gate_module=True):
    """تشغيل execute_purchase_handler كاملاً فوق أحداث مزيفة — يعيد
    (callback, state)."""
    state = make_state()
    await state.set_state(ph.PurchaseFSM.confirming_purchase)
    await state.update_data(product_id=pid, lang="ar",
                            player_id="800000000", server_id="2001")

    monkeypatch.setattr(ph, "get_idempotency_guard", lambda: None)
    if gate_stub is not None:
        # [PHASE_10.P3 / F1] required_cost_cents وسيط البوابة الجديد —
        # الكعب يقبل التوقيع الموسع (تحديث مقصود موثَّق).
        async def _gate(provider_code, *, provider=None,
                        required_cost_cents=None):
            return await health_mod.provider_purchase_gate(
                provider_code, provider=gate_stub)
        monkeypatch.setattr(ph, "provider_purchase_gate", _gate)
    elif patch_gate_module:
        pass  # البوابة الحقيقية مع get_provider المُوجَّه عبر health_mod

    class _Msg:
        def __init__(self):
            self.sent = []
        async def edit_text(self, text, reply_markup=None, parse_mode=None):
            self.sent.append(text)

    class _Callback:
        def __init__(self):
            self.message = _Msg()
        async def answer(self, text=None, show_alert=False):
            pass

    callback = _Callback()
    user = await _load_user(uid)
    await ph.execute_purchase_handler(callback, state, user)
    return callback, state


async def test_provider_403_failure_produces_no_deducted_order(
        buyer, provider_product, monkeypatch, shared_redis):
    """معيار إنجاز المهمة 1-2 حرفياً: محاكاة عطل مزود برمز 403 (فحص
    الرصيد في البوابة) لا تنتج أي طلب مخصوم — رسالة توقف مؤقت بلا خصم."""
    uid = await buyer(telegram_id=813)
    pid = await provider_product()

    # فحص الرصيد يرفع 403 (IP_NOT_ALLOWED) — البوابة الحقيقية عبر وحدة الصحة:
    stub = StubProvider(balance_raises=ProviderForbiddenError(
        "ALU 403 (IP_NOT_ALLOWED)", provider_id="aluu",
        status_code=403, code="IP_NOT_ALLOWED"))
    _patch_provider(monkeypatch, stub)
    _patch_gate_provider(monkeypatch, stub)

    callback, state = await _run_confirm_handler(uid, pid, monkeypatch)

    # لا طلب إطلاقاً — ولا سجل مالي ولا نقص رصيد:
    assert await _orders() == []
    assert await _logs(uid) == {}
    async with db_manager.get_session() as session:
        user = (await session.execute(select(User).where(
            User.telegram_id == uid))).scalar_one()
        assert user.balance == 10_000
    # رسالة توقف مؤقت ظاهرة (purchase_provider_unavailable):
    assert callback.message.sent, "لم تُعرض أي رسالة"
    assert any(("متوقفة مؤقتاً" in t or "temporarily unavailable" in t)
               for t in callback.message.sent)
    # الرحلة طُويت:
    assert await state.get_state() is None


async def test_auto_dispatch_pause_blocks_purchase(
        buyer, provider_product, monkeypatch, shared_redis):
    """علم إيقاف الإرسال الآلي (401/403 سابقاً) ← البوابة تمنع الخصم."""
    uid = await buyer(telegram_id=814)
    pid = await provider_product()
    await pds.pause_auto_dispatch("aluu", "403 سابقاً")

    stub = StubProvider()
    _patch_provider(monkeypatch, stub)
    _patch_gate_provider(monkeypatch, stub)

    callback, state = await _run_confirm_handler(uid, pid, monkeypatch)

    assert await _orders() == []
    assert await _logs(uid) == {}
    assert callback.message.sent
    await pds.resume_auto_dispatch("aluu")


async def test_health_cache_single_balance_call(
        provider_product, monkeypatch, shared_redis):
    """كاش الصحة (نافذة ~60 ث): ثلاث محاولات شراء ← نداء رصيد واحد."""
    stub = StubProvider()
    _patch_gate_provider(monkeypatch, stub)

    for _ in range(3):
        ok, reason = await health_mod.provider_purchase_gate("aluu")
        assert ok is True and reason == ""
    assert stub.balance_calls == 1
    assert await shared_redis.exists(health_mod.health_cache_key("aluu"))


async def test_unhealthy_balance_cached_and_blocks_gate(
        provider_product, monkeypatch, shared_redis):
    """فشل الرصيد يُخزَّن في الكاش أيضاً — المحاولات التالية داخل النافذة
    لا تضرب المزود المعطل، والبوابة تمنع كل مرة."""
    stub = StubProvider(balance_raises=ProviderAuthError(
        "ALU 401", provider_id="aluu", status_code=401))
    _patch_gate_provider(monkeypatch, stub)

    for _ in range(2):
        ok, reason = await health_mod.provider_purchase_gate("aluu")
        assert ok is False
        assert reason == health_mod.REASON_UNHEALTHY
    assert stub.balance_calls == 1  # الثاني من الكاش

    # محو الكاش (زر رفع الإيقاف/تدوير المفاتيح) ← فحص حي جديد:
    await health_mod.invalidate_provider_health("aluu")
    ok, _ = await health_mod.provider_purchase_gate("aluu")
    assert ok is False
    assert stub.balance_calls == 2


async def test_namecheck_technical_403_ip_blocks_sale_and_pauses(
        provider_product, monkeypatch, shared_redis):
    """فشل تقني في الفحص (403-IP): منع البيع نهائياً (لا احتياط كتابي) +
    إيقاف الإرسال الآلي + تنبيه الأدمن."""
    product_id = await provider_product()
    stub = StubProvider(check_raises=ProviderForbiddenError(
        "ALU 403 (IP_NOT_ALLOWED)", provider_id="aluu",
        status_code=403, code="IP_NOT_ALLOWED"))
    _patch_provider(monkeypatch, stub)

    alerted: list[str] = []
    async def _fake_alert(message, alert_key=None):
        alerted.append(message)
    import services.notification_admin_alerts as alerts_mod
    monkeypatch.setattr(alerts_mod, "_notify_admins_critical_failure", _fake_alert)

    state = make_state()
    await state.update_data(product_id=product_id, lang="ar",
                            player_id="800000000")
    event = FakeMessage()
    await ph._provider_namecheck_step(
        event, state, await _product(product_id), "ar")

    # لا احتياط كتابي — الرحلة طُويت برسالة توقف:
    assert await state.get_state() is None
    assert any("متوقفة مؤقتاً" in t for t in _texts(event))
    # الإرسال الآلي موقوف + الأدمن نُبِّه:
    assert await pds.is_auto_dispatch_paused("aluu") is True
    assert alerted and "IP" not in alerted[0][:0]  # نُبِّه فعلاً
    await pds.resume_auto_dispatch("aluu")


async def test_namecheck_auth_and_transient_block_without_pause(
        provider_product, monkeypatch, shared_redis):
    """401 ← منع البيع. مهلة/5xx و429 ← منع البيع بدون إيقاف (مؤقت)."""
    for exc, should_pause in (
        (ProviderAuthError("ALU 401", provider_id="aluu", status_code=401), True),
        (ProviderTransientError("timeout", provider_id="aluu"), False),
        (ProviderRateLimited("429", provider_id="aluu", status_code=429), False),
    ):
        product_id = await provider_product()
        stub = StubProvider(check_raises=exc)
        _patch_provider(monkeypatch, stub)
        state = make_state()
        await state.update_data(product_id=product_id, lang="ar",
                                player_id="800000000")
        event = FakeMessage()
        await ph._provider_namecheck_step(
            event, state, await _product(product_id), "ar")

        assert await state.get_state() is None, "يجب منع البيع وطي الرحلة"
        assert any("متوقفة مؤقتاً" in t for t in _texts(event))
        assert await pds.is_auto_dispatch_paused("aluu") is should_pause
        await pds.resume_auto_dispatch("aluu")


def test_is_quota_exhaustion_error_matrix():
    """مصفوفة التمييز (فشل مغلق): حصة فقط ← True؛ كل ما عداها ← False."""
    quota = ProviderForbiddenError("quota", provider_id="aluu",
                                    status_code=403, code="DAILY_LIMIT_REACHED")
    assert health_mod.is_quota_exhaustion_error(quota) is True
    for tech in (
        ProviderForbiddenError("ip", provider_id="aluu", status_code=403,
                              code="IP_NOT_ALLOWED"),
        ProviderForbiddenError("wl", provider_id="aluu", status_code=403,
                              code="IP_WHITELIST_REQUIRED"),
        ProviderForbiddenError("b64", provider_id="aluu", status_code=403),  # بلا رمز
        ProviderAuthError("401", provider_id="aluu", status_code=401),
        ProviderTransientError("502", provider_id="aluu"),
        ProviderRateLimited("429", provider_id="aluu", status_code=429),
    ):
        assert health_mod.is_quota_exhaustion_error(tech) is False


# ═════════════════════════════════════════════════════════════════════════════
# المهمة 1-3 (E-03) — اللقب الموثّق على الطلب
# ═════════════════════════════════════════════════════════════════════════════

async def test_execute_purchase_stores_verified_nickname(buyer, provider_product):
    """اللقب الموثّق يُخزَّن حقلاً على الطلب وقت الشراء (0006)."""
    uid = await buyer(telegram_id=815)
    pid = await provider_product()

    success, _, order = await order_service.execute_purchase(
        user_id=uid, product_id=pid, player_id="800000000",
        verified_nickname="ProGamer")
    assert success is True

    async with db_manager.get_session() as session:
        stored = (await session.execute(
            select(Order).where(Order.id == order.id))).scalar_one()
    assert stored.verified_nickname == "ProGamer"


async def test_batch_path_success_notification_carries_stored_nickname(
        buyer, provider_product, monkeypatch, shared_redis):
    """[E-03] المسار الدفعي (رد status/batch بلا username) ← إشعار الإنجاز
    يحمل اللقب المحفوظ + بيانات التسليم تحمله."""
    uid = await buyer(telegram_id=816)
    pid = await provider_product()

    success, _, order = await order_service.execute_purchase(
        user_id=uid, product_id=pid, player_id="800000000",
        verified_nickname="ProGamer")
    assert success is True

    bot = FakeBot()
    # رد المراقب الدفعي: entry من status/batch — لا username فيه أصلاً:
    outcome = await pds.finalize_provider_order(
        order.id, "successful",
        provider_payload={"status": "successful", "reference": "API-9",
                          "amount": 0.92},
        bot=bot, notify=True)

    assert outcome == pds.OUTCOME_COMPLETED
    assert bot.sent, "لم يصل إشعار إنجاز"
    message = bot.sent[0][1]
    assert "ProGamer" in message          # اللقب من الطلب لا من رد الدفعة
    assert "800000000" in message

    async with db_manager.get_session() as session:
        stored = (await session.execute(
            select(Order).where(Order.id == order.id))).scalar_one()
    assert stored.status == OrderStatus.COMPLETED
    delivery = json.loads(stored.delivery_data)
    assert delivery["nickname"] == "ProGamer"


async def test_direct_response_username_takes_priority(
        buyer, provider_product, monkeypatch, shared_redis):
    """رد الإنشاء المباشر الذي يحمل username ← يظل الأولوية على المحفوظ."""
    uid = await buyer(telegram_id=817)
    pid = await provider_product()

    success, _, order = await order_service.execute_purchase(
        user_id=uid, product_id=pid, player_id="800000000",
        verified_nickname="OldNick")
    assert success is True

    bot = FakeBot()
    outcome = await pds.finalize_provider_order(
        order.id, "successful",
        provider_payload={"status": "successful", "reference": "API-8",
                          "username": "FreshNick", "amount": 0.92},
        bot=bot, notify=True)

    assert outcome == pds.OUTCOME_COMPLETED
    assert "FreshNick" in bot.sent[0][1]
    async with db_manager.get_session() as session:
        stored = (await session.execute(
            select(Order).where(Order.id == order.id))).scalar_one()
    assert json.loads(stored.delivery_data)["nickname"] == "FreshNick"


# ═════════════════════════════════════════════════════════════════════════════
# المهمة 1-4 (E-04 / E-05 / E-06) — الحزمة السريعة
# ═════════════════════════════════════════════════════════════════════════════

def test_rubolx_allowlist_fix():
    """[E-04] الكود المصحح rubolx في القائمة البيضاء — roblox القديم خارجها."""
    from services.provider_catalog_service import (
        ALLOWED_GAME_CODES, GAME_NAMES_AR, is_game_allowed)

    assert "rubolx" in ALLOWED_GAME_CODES
    assert is_game_allowed("rubolx")
    assert not is_game_allowed("roblox")
    assert GAME_NAMES_AR["rubolx"] == "شحن روبلوكس"


async def test_immediate_processing_reply_before_dispatch(
        buyer, provider_product, monkeypatch, shared_redis):
    """[E-05] رد فوري «قيد التنفيذ» قبل نداء الإرسال — لا صمت حتى انتهاء
    مهلة HTTP للمزود (كان الصمت حتى 30 ثانية)."""
    uid = await buyer(telegram_id=818)
    pid = await provider_product()

    stub = StubProvider()
    _patch_provider(monkeypatch, stub)
    _patch_gate_provider(monkeypatch, stub)

    events: list[tuple[str, object]] = []

    real_dispatch = pds.dispatch

    async def spy_dispatch(order_id, **kwargs):
        events.append(("dispatch", order_id))
        return await real_dispatch(order_id, provider=stub, **kwargs)
    monkeypatch.setattr(pds, "dispatch", spy_dispatch)

    state = make_state()
    await state.set_state(ph.PurchaseFSM.confirming_purchase)
    await state.update_data(product_id=pid, lang="ar",
                            player_id="800000000", server_id="2001")

    class _Msg:
        def __init__(self):
            self.sent = []
        async def edit_text(self, text, reply_markup=None, parse_mode=None):
            events.append(("edit", text))
    class _Callback:
        def __init__(self):
            self.message = _Msg()
            self.bot = FakeBot()
        async def answer(self, text=None, show_alert=False):
            pass

    callback = _Callback()
    user = await _load_user(uid)
    await ph.execute_purchase_handler(callback, state, user)

    # الرد الفوري وقع قبل نداء الإرسال (أول حدث edit قبل أول dispatch):
    dispatch_idx = [i for i, e in enumerate(events) if e[0] == "dispatch"]
    assert dispatch_idx, "لم يُستدعَ الإرسال"
    first_dispatch = dispatch_idx[0]
    edits_before = [e[1] for e in events[:first_dispatch] if e[0] == "edit"]
    assert edits_before, "لم يصل أي رد قبل الإرسال"
    assert any(("قيد التنفيذ" in t and "سيصلك إشعار" in t)
               for t in edits_before), (
        f"الرد الفوري (purchase_provider_processing) لم يظهر قبل الإرسال: {edits_before}")


async def test_server_list_pagination_under_button_limit(
        provider_product, monkeypatch, shared_redis):
    """[E-06] قائمة سيرفرات ضخمة (65 مدخلاً) ← صفحات من 40 زر مع تنقل؛
    الاختيار بمؤشر القائمة الكاملة يعمل عبر الصفحات؛ لا كسر حد الأزرار."""
    product_id = await provider_product(requires_server_id=True)
    big_list = [{"value": f"srv{i}", "label": f"Server {i}"} for i in range(65)]
    stub = StubProvider(
        check_result=PlayerCheckResult(valid=True, nickname="ProGamer"),
        server_options={"serverMode": "select", "server_list": big_list})
    _patch_provider(monkeypatch, stub)
    state = make_state()
    await state.update_data(product_id=product_id, lang="ar",
                            player_id="800000000")

    event = FakeCallback()
    await ph._provider_purchase_step(event, state, await _product(product_id), "ar")

    assert await state.get_state() == ph.PurchaseFSM.waiting_for_server_id
    page1_buttons = _buttons(event)
    # [NAV-CAT v3.0 / المرحلة 4 — 4.2] 40 اختيار + التالي + [رجوع][إلغاء]
    # (صف واحد) = 43 زراً (تحت حد ~100 بمريح):
    assert len(page1_buttons) == ph.SERVER_PAGE_SIZE + 3
    assert any("التالي" in b for b in page1_buttons)
    assert not any("السابق" in b for b in page1_buttons)
    assert any(b == "⬅️ رجوع" for b in page1_buttons), \
        "زر الرجوع للمسار الخلفي (المرحلة 4) غائب عن صفحة السيرفرات"

    # صفحة 2 ← 25 زراً + السابق + [رجوع][إلغاء]:
    cb = FakeCallback(data="srvpage:1")
    await ph.handle_server_page(cb, state)
    page2_buttons = _buttons(cb)
    assert len(page2_buttons) == 25 + 3
    assert any("السابق" in b for b in page2_buttons)

    # اختيار من الصفحة الثانية بمؤشر القائمة الكاملة (srvopt:42):
    select_cb = FakeCallback(data="srvopt:42")
    await ph.handle_server_option_selected(select_cb, state)
    data = await state.get_data()
    assert data["server_id"] == "srv42"
    assert stub.check_calls == [{
        "game": "pubgm", "user_id": "800000000",
        "server_id": "srv42", "charname": ""}]


def test_phase10_i18n_keys_exist_in_both_locales():
    keys = [
        "purchase_player_name_required",
        "purchase_player_name_invalid",
        "purchase_player_name_label",
        "purchase_provider_unavailable",
        "purchase_provider_processing",
        "purchase_server_page_prev",
        "purchase_server_page_next",
        "purchase_server_page_indicator",
    ]
    locales_dir = Path(__file__).resolve().parent.parent / "utils" / "locales"
    for lang in ("ar", "en"):
        data = json.loads((locales_dir / f"{lang}.json").read_text(encoding="utf-8"))
        for key in keys:
            assert key in data, f"{lang}.json يفتقد المفتاح {key}"
        # نص الاحتياط الكتابي صار لحصة الفحص حصراً + يحمل سطر الاسم:
        assert "{charname}" in data["purchase_namecheck_fallback"]
        assert "quota" in data["purchase_namecheck_fallback"].lower() or \
               "الحصة" in data["purchase_namecheck_fallback"]
