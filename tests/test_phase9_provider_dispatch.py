"""
tests/test_phase9_provider_dispatch.py — [PHASE_9 / T5 + T8] التنفيذ ثنائي
الطور والاسترجاع الموحد والإشعارات.

معايير القبول مغطاة:
  T5:
  * حارس CORE-020: create_order لا يُستدعى أبداً داخل معاملة مفتوحة (أحداث
    Session بعدّاد معاملات متوازن — يرفع الحارس إن كذّب).
  * الانهيار بين أ وب: dispatch يفشل مرة (transient) ← الطلب يبقى IN_PROGRESS
    ← إرسال ثانٍ (كما يفعل المراقب) بنفس partner_order_id يشفّه.
  * 409 يمزامن ولا يخصم مرتياً (نفس partner_order_id دائماً).
  * رفض السلة من النقطتين: زر العرض غائب + دفاع المعالج + دفاع
    execute_cart_purchase.
  T8:
  * الاسترجاع الموحد idempotent: FinancialLog REFUND مرة واحدة + سحب عمولة
    الإحالة مرة واحدة حتى عند استدعاء finalize مزدوج.
  * كل مفاتيح i18n الجديدة بلغتين.
  +) المرحلة أ: أعمدة الطلب الحرفية (IN_PROGRESS/API/ORD-{id}/server_id/
     provider_cost_cents) مع بقاء منطق الخصم/الحد اليومي كما هو.
"""
from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from database.constants import OrderStatus
from database.manager import db_manager
from database.models import Category, FinancialLog, Order, Product, User
from services.order_service import order_service
from services.providers.base import ProviderOrderResult
from services.providers.exceptions import (
    ProviderAuthError,
    ProviderPermanentError,
    ProviderTransientError,
)
import services.provider_dispatch_service as pds


# ── عدة الاختبار ────────────────────────────────────────────────────────────

class StubProvider:
    provider_id = "aluu"
    display_name = "ALU (stub)"

    def __init__(self, results=None, raise_exc=None):
        """results: قائمة نتائج تُعاد بالترتيب (كل نداء يأخذ التالي)؛
        raise_exc: استثناء يُرفع في النداء الأول."""
        self.results = results or []
        self.raise_exc = raise_exc
        self.create_calls: list[dict] = []

    async def create_order(self, *, game_code, denom, user_id, server_id="",
                           charname="", partner_order_id, webhook_url=None):
        self.create_calls.append({
            "game": game_code, "denom": denom, "user_id": user_id,
            "server_id": server_id, "partner_order_id": partner_order_id,
        })
        if self.raise_exc is not None:
            exc, self.raise_exc = self.raise_exc, None
            raise exc
        if self.results:
            return self.results.pop(0)
        return ProviderOrderResult(
            status="pending", reference="API-REF-1", amount_usd=Decimal("0.92"),
            raw={"orderid": "ORD-X", "reference": "API-REF-1", "status": "pending",
                 "amount": 0.92, "username": "PlayerName"})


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
def buyer():
    async def _make(telegram_id=701, balance_cents=10_000):
        async with db_manager.get_session() as session:
            user = User(telegram_id=telegram_id, balance=balance_cents)
            session.add(user)
            await session.commit()
            return telegram_id
    return _make


@pytest.fixture
def provider_product():
    async def _make(price_cents=101, cost_cents=92, **overrides):
        async with db_manager.get_session() as session:
            cat = Category(name="شحن ببجي موبايل", is_provider_managed=True)
            session.add(cat)
            await session.flush()
            product = Product(
                category_id=cat.id, name="60 Diamonds", price_usd=price_cents,
                provider_code="aluu", external_game_code="pubgm",
                external_denom="60", requires_player_id=True,
                provider_cost_cents=cost_cents, stock_quantity=-1)
            for key, value in overrides.items():
                setattr(product, key, value)
            session.add(product)
            await session.commit()
            return product.id
    return _make


async def _logs(telegram_id: int) -> dict[str, list[int]]:
    """مبالغ FinancialLog للمستخدم مجمّعة بالنوع."""
    async with db_manager.get_session() as session:
        rows = (await session.execute(
            select(FinancialLog).where(FinancialLog.user_id == telegram_id)
        )).scalars().all()
    out: dict[str, list[int]] = {}
    for row in rows:
        out.setdefault(row.type.value if hasattr(row.type, "value") else str(row.type),
                       []).append(int(row.amount))
    return out


async def _get_order(order_id: int) -> Order:
    async with db_manager.get_session() as session:
        return (await session.execute(
            select(Order).where(Order.id == order_id))).scalar_one()


# ── المرحلة أ: execute_purchase لمنتج مزود ─────────────────────────────────

async def test_execute_purchase_provider_order_fields(buyer, provider_product):
    uid = await buyer()
    pid = await provider_product()
    success, msg, order = await order_service.execute_purchase(
        user_id=uid, product_id=pid, player_id="800000000", server_id="2001")
    assert success, msg

    fetched = await _get_order(order.id)
    assert fetched.status == OrderStatus.IN_PROGRESS      # ليست PAID
    assert fetched.execution_type == "API"
    assert fetched.provider_code == "aluu"
    assert fetched.server_id == "2001"
    assert fetched.provider_cost_cents == 92
    assert fetched.partner_order_id == f"ORD-{fetched.id}"  # المقدس
    assert fetched.inventory_item_id is None               # لا حجز مخزون
    # الخصم حدث مرة واحدة بالسعر الكامل:
    logs = await _logs(uid)
    assert logs.get("PURCHASE") == [-101]
    assert "REFUND" not in logs


async def test_execute_purchase_manual_product_unchanged(buyer):
    """انحدار المسار اليدوي: منتج بلا مزود ← PAID كما هو وبلا أعمدة مزود."""
    async with db_manager.get_session() as session:
        cat = Category(name="يدوي")
        session.add(cat)
        await session.flush()
        product = Product(category_id=cat.id, name="كود يدوي", price_usd=500,
                          stock_quantity=-1)
        session.add(product)
        await session.commit()
        pid = product.id
    uid = await buyer()

    success, msg, order = await order_service.execute_purchase(user_id=uid, product_id=pid)
    assert success, msg
    fetched = await _get_order(order.id)
    assert fetched.status == OrderStatus.PAID
    assert fetched.execution_type == "MANUAL"
    assert fetched.provider_code is None
    assert fetched.partner_order_id is None
    assert fetched.provider_cost_cents is None


# ── حارس CORE-020 ───────────────────────────────────────────────────────────

async def test_core020_create_order_never_inside_open_transaction(
        buyer, provider_product):
    """create_order لا يُستدعى أبداً داخل معاملة مفتوحة: عدّاد معاملات
    Session (after_transaction_create/end — متوازن حتى عند close بلا commit)
    يُفحص داخل create_order نفسه ويرفع AssertionError إن كذّب."""
    counter = {"n": 0}

    def _txn_started(session, transaction):
        counter["n"] += 1

    def _txn_ended(session, transaction):
        counter["n"] -= 1

    event.listen(Session, "after_transaction_create", _txn_started)
    event.listen(Session, "after_transaction_end", _txn_ended)
    try:
        uid = await buyer()
        pid = await provider_product()

        class GuardProvider(StubProvider):
            async def create_order(self, **kwargs):
                assert counter["n"] == 0, (
                    f"CORE-020 خرق: HTTP داخل معاملة مفتوحة "
                    f"(active={counter['n']})")
                return await super().create_order(**kwargs)

        stub = GuardProvider(results=[ProviderOrderResult(
            status="successful", reference="API-OK", amount_usd=Decimal("0.92"),
            raw={"reference": "API-OK", "status": "successful", "amount": 0.92,
                 "username": "ProGamer"})])

        # الرحلة الكاملة: مرحلة أ (معاملة مغلقة) ثم مرحلة ب (HTTP ثم جلسة):
        success, msg, order = await order_service.execute_purchase(
            user_id=uid, product_id=pid, player_id="800000000")
        assert success, msg
        outcome = await pds.dispatch(order.id, provider=stub)
        assert outcome == pds.OUTCOME_COMPLETED
        # العداد متوازن بعد الرحلة كلها (لا تسريب):
        assert counter["n"] == 0
    finally:
        event.remove(Session, "after_transaction_create", _txn_started)
        event.remove(Session, "after_transaction_end", _txn_ended)


# ── المرحلة ب: dispatch بخريطة الحالات ──────────────────────────────────────

async def test_dispatch_successful_completes_and_notifies(buyer, provider_product):
    uid = await buyer()
    pid = await provider_product()
    _, _, order = await order_service.execute_purchase(
        user_id=uid, product_id=pid, player_id="800000000")

    stub = StubProvider(results=[ProviderOrderResult(
        status="successful", reference="API-OK", amount_usd=Decimal("0.92"),
        raw={"reference": "API-OK", "status": "successful", "amount": 0.92,
             "username": "ProGamer", "voucher_codes": None})])
    bot = FakeBot()
    outcome = await pds.dispatch(order.id, provider=stub, bot=bot, notify=True)

    assert outcome == pds.OUTCOME_COMPLETED
    fetched = await _get_order(order.id)
    assert fetched.status == OrderStatus.COMPLETED
    assert fetched.provider_order_id == "API-OK"
    delivery = json.loads(fetched.delivery_data)
    assert delivery["reference"] == "API-OK"
    assert delivery["nickname"] == "ProGamer"
    assert delivery["amount"] == 0.92
    # إشعار الزبون أُرسل (خارج الجلسة) بلغته وبلغته حصراً:
    assert len(bot.sent) == 1 and bot.sent[0][0] == uid
    assert "ProGamer" in bot.sent[0][1] and "60 Diamonds" in bot.sent[0][1]
    # لا خصم إضافي ولا استرجاع:
    logs = await _logs(uid)
    assert logs.get("PURCHASE") == [-101]
    assert "REFUND" not in logs


async def test_dispatch_pending_saves_reference_and_waits(buyer, provider_product):
    uid = await buyer()
    pid = await provider_product()
    _, _, order = await order_service.execute_purchase(
        user_id=uid, product_id=pid, player_id="800000000")

    outcome = await pds.dispatch(order.id, provider=StubProvider())
    assert outcome == pds.OUTCOME_PENDING
    fetched = await _get_order(order.id)
    assert fetched.status == OrderStatus.IN_PROGRESS   # pending ليست نهائية
    assert fetched.provider_order_id == "API-REF-1"
    logs = await _logs(uid)
    assert "REFUND" not in logs


async def test_dispatch_error_status_refunds_atomically_idempotent(
        buyer, provider_product):
    uid = await buyer()
    pid = await provider_product()
    _, _, order = await order_service.execute_purchase(
        user_id=uid, product_id=pid, player_id="800000000")

    stub = StubProvider(results=[ProviderOrderResult(
        status="error", reference="API-E1", raw={"status": "error"})])
    bot = FakeBot()
    outcome = await pds.dispatch(order.id, provider=stub, bot=bot, notify=True)
    assert outcome == pds.OUTCOME_REFUNDED

    fetched = await _get_order(order.id)
    assert fetched.status == OrderStatus.REFUNDED
    assert fetched.admin_notes  # سبب الاسترجاع موثق
    logs = await _logs(uid)
    assert logs.get("REFUND") == [101]        # استرجاع كامل مرة واحدة
    assert logs.get("PURCHASE") == [-101]     # الخصم الأصلي لم يتكرر
    # إشعار الاسترجاع للزبون + [PHASE_10.P3 / F2-ب — تحديث مقصود موثَّق]
    # الإشعار الإداري المقابل للاسترجاع (كان المسار لا يخطر الأدمن إطلاقاً):
    user_msgs = [m for cid, m in bot.sent if cid == uid]
    admin_msgs = [m for cid, m in bot.sent if cid != uid]
    assert len(user_msgs) == 1 and "محفظتك" in user_msgs[0]
    assert len(admin_msgs) == 1 and "أُستُرجع" in admin_msgs[0]

    # Idempotent: استدعاء مزدوج (webhook مكرر/مراقب) لا يسترجع مرتين:
    outcome2 = await pds.finalize_provider_order(order.id, "error")
    assert outcome2 == pds.OUTCOME_SKIPPED
    logs2 = await _logs(uid)
    assert logs2.get("REFUND") == [101]
    sent_after_reinvoke = len(bot.sent)
    assert sent_after_reinvoke == len(user_msgs) + len(admin_msgs)


async def test_dispatch_immediate_reject_400_refunds(buyer, provider_product):
    uid = await buyer()
    pid = await provider_product()
    _, _, order = await order_service.execute_purchase(
        user_id=uid, product_id=pid, player_id="800000000")

    stub = StubProvider(raise_exc=ProviderPermanentError(
        "400 invalid player", provider_id="aluu", status_code=400))
    outcome = await pds.dispatch(order.id, provider=stub)
    assert outcome == pds.OUTCOME_REFUNDED
    fetched = await _get_order(order.id)
    assert fetched.status == OrderStatus.REFUNDED
    assert "400" in fetched.admin_notes
    assert (await _logs(uid)).get("REFUND") == [101]


async def test_crash_between_phases_healed_by_resend(buyer, provider_product):
    """الانهيار بين أ وب: dispatch يفشل مرة (transient) ← IN_PROGRESS بلا
    مرجع ← إرسال ثانٍ بنفس partner_order_id (كما يفعل المراقب T7) يُنجز."""
    uid = await buyer()
    pid = await provider_product()
    success, _, order = await order_service.execute_purchase(
        user_id=uid, product_id=pid, player_id="800000000")
    assert success

    # المحاولة الأولى: مهلة شبكة — يبقى IN_PROGRESS ولا استرجاع:
    stub = StubProvider(raise_exc=ProviderTransientError(
        "timeout", provider_id="aluu", status_code=504))
    assert await pds.dispatch(order.id, provider=stub) == pds.OUTCOME_TRANSIENT
    fetched = await _get_order(order.id)
    assert fetched.status == OrderStatus.IN_PROGRESS
    assert (await _logs(uid)).get("REFUND") is None

    # المحاولة الثانية (المراقب): نفس المفتاح المقدس ← إنجاز بلا خصم مزدوج:
    stub2 = StubProvider(results=[ProviderOrderResult(
        status="successful", reference="API-OK",
        raw={"reference": "API-OK", "status": "successful",
             "username": "ProGamer"})])
    assert await pds.dispatch(order.id, provider=stub2) == pds.OUTCOME_COMPLETED
    fetched = await _get_order(order.id)
    assert fetched.status == OrderStatus.COMPLETED
    # المفتاح واحد في المحاولتين:
    assert stub.create_calls[0]["partner_order_id"] == f"ORD-{order.id}"
    assert stub2.create_calls[0]["partner_order_id"] == f"ORD-{order.id}"
    logs = await _logs(uid)
    assert logs.get("PURCHASE") == [-101]
    assert "REFUND" not in logs


async def test_dispatch_409_syncs_without_double_charge(buyer, provider_product):
    """409 ليس خطأ: الجسم يحمل الطلب الموجود — مزامنة فقط، ولا خصم مرتين."""
    uid = await buyer()
    pid = await provider_product()
    _, _, order = await order_service.execute_purchase(
        user_id=uid, product_id=pid, player_id="800000000")

    # نداء أول: pending (حُفظ المرجع)
    stub1 = StubProvider(results=[ProviderOrderResult(
        status="pending", reference="API-R1",
        raw={"reference": "API-R1", "status": "pending"})])
    assert await pds.dispatch(order.id, provider=stub1) == pds.OUTCOME_PENDING

    # نداء ثانٍ (مكرر — 409 يعيد الطلب القائم بجسمه): successful ← مزامنة
    stub2 = StubProvider(results=[ProviderOrderResult(
        status="successful", reference="API-R1",
        raw={"reference": "API-R1", "status": "successful",
             "username": "ProGamer"})])
    assert await pds.dispatch(order.id, provider=stub2) == pds.OUTCOME_COMPLETED

    fetched = await _get_order(order.id)
    assert fetched.status == OrderStatus.COMPLETED
    # نفس المفتاح في النداءين — الشحن المزدوج مستحيل بالتصميم:
    assert stub1.create_calls[0]["partner_order_id"] == stub2.create_calls[0]["partner_order_id"]
    logs = await _logs(uid)
    assert logs.get("PURCHASE") == [-101]
    assert "REFUND" not in logs


async def test_dispatch_auth_error_pauses_auto_dispatch(buyer, provider_product,
                                                        shared_redis, monkeypatch):
    uid = await buyer()
    pid = await provider_product()
    _, _, order = await order_service.execute_purchase(
        user_id=uid, product_id=pid, player_id="800000000")

    alerts: list[str] = []
    async def fake_alert(message, alert_key=None):
        alerts.append(alert_key or message)
    monkeypatch.setattr(pds, "_alert_admin", fake_alert)

    stub = StubProvider(raise_exc=ProviderAuthError(
        "401 bad key", provider_id="aluu", status_code=401))
    assert await pds.dispatch(order.id, provider=stub) == pds.OUTCOME_PAUSED
    fetched = await _get_order(order.id)
    assert fetched.status == OrderStatus.IN_PROGRESS   # يبقى قيد التنفيذ
    assert await pds.is_auto_dispatch_paused("aluu", shared_redis) is True
    assert "aluu:auth_forbidden" in alerts

    # بعد الإيقاف: dispatch لا يصل للمزود أصلاً:
    stub2 = StubProvider()
    assert await pds.dispatch(order.id, provider=stub2) == pds.OUTCOME_PAUSED
    assert stub2.create_calls == []

    # إزالة الإيقاف (أداة الجزء 3) تعيد الإرسال:
    await pds.resume_auto_dispatch("aluu", shared_redis)
    assert await pds.dispatch(order.id, provider=stub2) == pds.OUTCOME_PENDING


# ── T8: الاسترجاع + العمولة + الفشل ─────────────────────────────────────────

async def test_refund_clawback_once_with_financial_logs(buyer, provider_product):
    """الاسترجاع يسحب عمولة الإحالة (VULN-2.10) مرة واحدة فقط — والمسار
    القائم نفسه (لا مسار موازٍ)."""
    uid = await buyer(telegram_id=702)
    referrer = await buyer(telegram_id=703, balance_cents=0)

    # إحالة: المُحيل 703 ← المشتري 702.
    from database.models import Referral, ReferralCommission
    async with db_manager.get_session() as session:
        session.add(Referral(referrer_id=referrer, referred_id=uid))
        await session.commit()

    pid = await provider_product()
    _, _, order = await order_service.execute_purchase(
        user_id=uid, product_id=pid, player_id="800000000")
    # توزيع العمولة كما يفعل execute_purchase (فشلها لا يكسر الشراء — نوزّع
    # يدوياً هنا لإثبات السحب):
    from services.referral_service import referral_service
    await referral_service.distribute_commission_on_purchase(await _get_order(order.id))
    async with db_manager.get_session() as session:
        commissions = (await session.execute(select(ReferralCommission))).scalars().all()
    assert len(commissions) == 1
    referrer_logs_before = await _logs(referrer)
    assert referrer_logs_before.get("REFERRAL_COMMISSION")

    # الاسترجاع:
    stub = StubProvider(results=[ProviderOrderResult(
        status="cancelled", reference="API-C1", raw={"status": "cancelled"})])
    assert await pds.dispatch(order.id, provider=stub) == pds.OUTCOME_REFUNDED

    # سحب العمولة مرة واحدة (COMMISSION_CLAWBACK) + REFUND للمشتري مرة:
    referrer_logs = await _logs(referrer)
    assert len(referrer_logs.get("COMMISSION_CLAWBACK", [])) == 1
    buyer_logs = await _logs(uid)
    assert buyer_logs.get("REFUND") == [101]

    # استدعاء مزدوج — لا سحب ثانٍ:
    assert await pds.finalize_provider_order(order.id, "cancelled") == pds.OUTCOME_SKIPPED
    assert len((await _logs(referrer)).get("COMMISSION_CLAWBACK", [])) == 1


async def test_refund_failure_keeps_in_progress_and_alerts(
        buyer, provider_product, monkeypatch):
    """فشل الاسترجاع نفسه (تحديث المحفظة يفشل): يبقى IN_PROGRESS + تنبيه
    حرج + النتيجة refund_failed (الدورة القادمة تعيد)."""
    uid = await buyer()
    pid = await provider_product()
    _, _, order = await order_service.execute_purchase(
        user_id=uid, product_id=pid, player_id="800000000")

    alerts: list[str] = []
    async def fake_alert(message, alert_key=None):
        alerts.append(alert_key or message)
    monkeypatch.setattr(pds, "_alert_admin", fake_alert)

    from services.wallet_service import wallet_service
    async def failing_update(*args, **kwargs):
        return False, "boom"
    monkeypatch.setattr(wallet_service, "update_balance", failing_update)

    stub = StubProvider(results=[ProviderOrderResult(
        status="error", reference="API-E1", raw={"status": "error"})])
    assert await pds.dispatch(order.id, provider=stub) == pds.OUTCOME_REFUND_FAILED
    fetched = await _get_order(order.id)
    assert fetched.status == OrderStatus.IN_PROGRESS
    assert any("aluu:refund_fail" in a for a in alerts)


async def test_finalize_unknown_status_keeps_in_progress(buyer, provider_product):
    """حالة مجهولة لا تُبنى من message — يبقى IN_PROGRESS للمراقب."""
    uid = await buyer()
    pid = await provider_product()
    _, _, order = await order_service.execute_purchase(
        user_id=uid, product_id=pid, player_id="800000000")
    assert await pds.finalize_provider_order(order.id, "weird_status") == pds.OUTCOME_TRANSIENT
    fetched = await _get_order(order.id)
    assert fetched.status == OrderStatus.IN_PROGRESS
    assert "REFUND" not in await _logs(uid)


# ── T5.4: عزل السلة من النقاط الثلاث ────────────────────────────────────────

async def test_cart_isolation_keyboard_hides_add_to_cart(provider_product):
    from utils.keyboards import get_product_detail_keyboard
    pid = await provider_product()

    keyboard = get_product_detail_keyboard(pid, 1, "ar", is_provider_product=True)
    callbacks = [b.callback_data for row in keyboard.inline_keyboard for b in row]
    assert all("add_to_cart" not in c for c in callbacks)
    assert any("buy_now" in c for c in callbacks)

    # منتج يدوي: الزر موجود كما هو (انحدار):
    manual = get_product_detail_keyboard(pid, 1, "ar", is_provider_product=False)
    manual_callbacks = [b.callback_data for row in manual.inline_keyboard for b in row]
    assert any("add_to_cart" in c for c in manual_callbacks)


async def test_cart_isolation_add_handler_rejects(provider_product, monkeypatch):
    """دفاع المعالج: callback يدوي إلى add_to_cart لمنتج مزود ← رفض واضح
    ولا يُضاف شيء للسلة."""
    from modules.products.handlers.products import add_to_cart_handler
    from utils.callback_factories import ProductCallback

    pid = await provider_product()

    class FakeCallback:
        data = ProductCallback(action="add_to_cart", product_id=pid, category_id=1).pack()
        message = type("M", (), {"edit_text": lambda self, *a, **k: None,
                                 "answer": lambda self, *a, **k: None})()
        async def answer(self, text=None, show_alert=False):
            self.answered = text

    callback = FakeCallback()
    user = type("U", (), {"telegram_id": 704, "language": "ar", "role": "USER"})()
    await add_to_cart_handler(callback, ProductCallback(
        action="add_to_cart", product_id=pid, category_id=1), user)

    assert "السلة" in callback.answered
    from database.models import CartItem
    async with db_manager.get_session() as session:
        assert (await session.execute(select(CartItem))).scalars().all() == []


async def test_cart_isolation_execute_cart_purchase_rejects(buyer, provider_product):
    """دفاع العمق الأخير: execute_cart_purchase يرفض السلة كلها إن وصلته
    منتجات مزود — برسالة «أفرغ السلة من منتجات الشحن التلقائي»."""
    from database.models import CartItem
    uid = await buyer(telegram_id=705)
    pid = await provider_product()

    async with db_manager.get_session() as session:
        session.add(CartItem(user_id=uid, product_id=pid, quantity=1))
        await session.commit()

    success, result = await order_service.execute_cart_purchase(user_id=uid)
    assert success is False
    assert "الشحن التلقائي" in result
    # لم يُخصم شيء ولم يُنشأ طلب:
    assert await _logs(uid) == {}
    async with db_manager.get_session() as session:
        assert (await session.execute(select(Order))).scalars().all() == []


# ── نقطة الاستدعاء في معالج الشراء ──────────────────────────────────────────

async def test_purchase_handler_calls_dispatch_and_shows_progress(
        buyer, provider_product, monkeypatch):
    """المرحلة ب تُستدعى مباشرة بعد نجاح execute_purchase قبل الرد — والرد
    «قيد التنفيذ» عند pending (لا تفاصيل مزود داخلية)."""
    from modules.orders.handlers import purchase_handlers as ph
    from aiogram.fsm.storage.memory import MemoryStorage
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.context import FSMContext

    uid = await buyer(telegram_id=706)
    pid = await provider_product()
    state = FSMContext(storage=MemoryStorage(),
                       key=StorageKey(bot_id=1, chat_id=1, user_id=1))
    await state.set_state(ph.PurchaseFSM.confirming_purchase)
    await state.update_data(product_id=pid, lang="ar", player_id="800000000",
                            server_id="2001")

    stub = StubProvider()  # pending
    monkeypatch.setattr(ph, "get_idempotency_guard", lambda: None)
    # [PHASE_10 / 1-2] بوابة صحة المزود قبل الخصم: هذا الاختبار يغطي المرحلة
    # ب (dispatch) فيتخطى البوابة بمزود صحي كعبد — البوابة نفسها مغطاة
    # بمحاكاة 403 في test_phase10_critical_fixes.py (لا طلب مخصوم).
    # [PHASE_10.P3 / F1] التوقيع يقبل required_cost_cents (وسيط البوابة
    # الجديد — تحديث مقصود موثَّق، لا كسر للسلوك المختبر: المرحلة ب فقط).
    async def _healthy_gate(provider_code, *, provider=None,
                            required_cost_cents=None):
        return True, ""
    monkeypatch.setattr(ph, "provider_purchase_gate", _healthy_gate)

    dispatched: list[int] = []
    real_dispatch = pds.dispatch

    async def spy_dispatch(order_id, **kwargs):
        dispatched.append(order_id)
        return await real_dispatch(order_id, provider=stub, **kwargs)
    monkeypatch.setattr(pds, "dispatch", spy_dispatch)

    class FakeCallback:
        class _Msg:
            sent = []
            async def edit_text(self, text, reply_markup=None, parse_mode=None):
                self.sent.append(text)
        class _Bot:
            async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None):
                pass
        message = _Msg()
        bot = _Bot()
        async def answer(self, text=None, show_alert=False):
            pass

    callback = FakeCallback()
    user = await _load_user(uid)

    await ph.execute_purchase_handler(callback, state, user)

    assert dispatched  # المرحلة ب استُدعيت فعلاً
    assert callback.message.sent  # رُدّ على الزبون
    assert any("قيد التنفيذ" in t for t in callback.message.sent)
    async with db_manager.get_session() as session:
        order = (await session.execute(select(Order))).scalar_one()
    assert order.status == OrderStatus.IN_PROGRESS
    assert order.provider_order_id == "API-REF-1"


async def _load_user(telegram_id: int) -> User:
    async with db_manager.get_session() as session:
        return (await session.execute(
            select(User).where(User.telegram_id == telegram_id))).scalar_one()


# ── i18n ─────────────────────────────────────────────────────────────────────

def test_t5_t8_i18n_keys_exist_in_both_locales():
    keys = [
        "purchase_provider_in_progress",
        "purchase_provider_completed",
        "purchase_provider_completed_no_nickname",
        "purchase_provider_refunded",
        "cart_provider_not_allowed",
    ]
    locales_dir = Path(__file__).resolve().parent.parent / "utils" / "locales"
    for lang in ("ar", "en"):
        data = json.loads((locales_dir / f"{lang}.json").read_text(encoding="utf-8"))
        for key in keys:
            assert key in data, f"{lang}.json يفتقد المفتاح {key}"
