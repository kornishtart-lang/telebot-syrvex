"""
tests/test_phase10_p3v2_f2.py — [PHASE_10.P3v2 / الموجة 1 / F2] الإشعارات
الصادقة (أمر V1 §6/F2 حرفياً: F2-أ/ب/ج/د + إضافات V2 1-4).

معايير قبول F2 المغطاة:

  1) شراء ينتهي refunded (رفض مزود 400): الأدمن يستلم إشعاراً واحداً يقول
     «مسترجع فوراً — فشل المزود» + تنبيه الاسترجاع المقابل مرة واحدة، ولو
     أُعيد استدعاء finalize_provider_order للطلب نفسه لا يتكرر الإشعار.
  2) طلب مكتمل فوراً (successful): الإشعار يقول «مكتمل» — لا انحراف في نص
     المسار السليم.
  3) سلة بطلبين يدويين: الأدمن يستلم إشعاراً واحداً بالسلة (لم يكن يستلم
     شيئاً — F-07) مع أسماء المنتجات (F2-و).
  4) mark_paid/إلغاء/رفض/موافقة: الزبون يتلقى إشعار الحالة (اختبار لكل حالة).
  5) زر «تحديث» من اللوحة: الزبون يتلقى إشعار الحسم (F-04).
  6) كل المفاتيح الجديدة في ar.json وen.json (parity).

زائداً: تنبيه «معلق حديث» المبكر (F2-د — 10 دقائق، dedup ساعة) وأسباب
الإلغاء بلغة الزبون (إضافة V2 رقم 4).
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.fsm.storage.base import StorageKey
from sqlalchemy import select

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# ── أحداث وسيط FSM مزيفة (نفس عرف المستودع) ────────────────────────────────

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
        self.bot = None

    @property
    def sent(self):
        return self.message.sent

    async def answer(self, text=None, show_alert=False):
        self.answered.append(text)


class FakeBotF2:
    """بوت كعب يلتقط كل الإرسالات."""

    def __init__(self):
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None):
        self.sent.append((chat_id, text))


def make_state() -> FSMContext:
    return FSMContext(storage=MemoryStorage(),
                      key=StorageKey(bot_id=1, chat_id=1, user_id=1))


def _texts(event) -> list[str]:
    return [t for t, _ in event.sent]


# ── عدة المزود الكعب ────────────────────────────────────────────────────────

class StubProvider:
    provider_id = "aluu"
    display_name = "ALU (stub)"

    def __init__(self, *, balance=Decimal("50"), create_status="pending",
                 create_raises=None, batch_result=None):
        self.balance = balance
        self.create_status = create_status
        self.create_raises = create_raises
        self.batch_result = batch_result or {}
        self.balance_calls = 0

    async def check_player(self, game_code, user_id, server_id="", charname=""):
        from services.providers.base import PlayerCheckResult
        return PlayerCheckResult(valid=True, nickname="ProGamer")

    async def create_order(self, *, game_code, denom, user_id, server_id="",
                           charname="", partner_order_id, webhook_url=None):
        from services.providers.base import ProviderOrderResult
        if self.create_raises is not None:
            raise self.create_raises
        return ProviderOrderResult(
            status=self.create_status, reference="API-F2",
            amount_usd=Decimal("0.92"),
            raw={"status": self.create_status, "reference": "API-F2"})

    async def get_balance(self):
        self.balance_calls += 1
        return self.balance

    async def get_server_options(self, game_code):
        return {"serverMode": "none"}

    async def check_status_batch(self, ids):
        return dict(self.batch_result)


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
    async def _make(telegram_id=950, balance_cents=10_000, language="ar"):
        from database.manager import db_manager
        from database.models import User
        async with db_manager.get_session() as session:
            session.add(User(telegram_id=telegram_id, balance=balance_cents,
                             language=language))
            await session.commit()
            return telegram_id
    return _make


@pytest.fixture
def provider_product():
    async def _make(**overrides):
        from database.manager import db_manager
        from database.models import Category, Product
        async with db_manager.get_session() as session:
            cat = Category(name="شحن ببجي F2", is_provider_managed=True)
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


@pytest.fixture
def manual_product():
    async def _make(**overrides):
        from database.manager import db_manager
        from database.models import Category, Product
        async with db_manager.get_session() as session:
            cat = Category(name="قسم يدوي F2")
            session.add(cat)
            await session.flush()
            product = Product(
                category_id=cat.id, name="كود يدوي A", price_usd=250,
                stock_quantity=10)
            for key, value in overrides.items():
                setattr(product, key, value)
            session.add(product)
            await session.commit()
            return product.id
    return _make


def make_admin(telegram_id: int = 9001):
    from database.constants import UserRole
    from database.models import User
    user = User(telegram_id=telegram_id, balance=0, language="ar")
    user.role = UserRole.ADMIN
    return user


async def _load_user(telegram_id: int):
    from database.manager import db_manager
    from database.models import User
    async with db_manager.get_session() as session:
        return (await session.execute(
            select(User).where(User.telegram_id == telegram_id))).scalar_one()


def _capture_notifs(monkeypatch):
    """التقاط كل إشعارات الخدمة (أدمن جديد/أدمن/قناة/زبون/حالة/رصيد)."""
    import services.notifications._service as notif_svc
    captured = {
        "new_order": [], "admins": [], "channel": [],
        "user": [], "status": [], "balance": [],
    }

    async def _new_order(bot, order_id, user_id, product_id, **kw):
        captured["new_order"].append(
            {"order_id": order_id, "user_id": user_id,
             "product_id": product_id, **kw})
    async def _admins(bot, message, parse_mode="HTML", **kw):
        captured["admins"].append(message)
    async def _channel(bot, message, parse_mode="HTML"):
        captured["channel"].append(message)
    async def _user(bot, user_id, message, parse_mode="HTML", reply_markup=None):
        captured["user"].append((user_id, message))
    async def _status(bot, user_id, order_id, status, details=None, user_lang="ar"):
        captured["status"].append(
            {"user_id": user_id, "order_id": order_id,
             "status": status, "details": details, "user_lang": user_lang})
    async def _balance(bot, user_id, delta_cents, new_balance_cents=None,
                       reason="", user_lang="ar"):
        captured["balance"].append(
            {"user_id": user_id, "delta": delta_cents, "reason": reason})

    monkeypatch.setattr(notif_svc.notification_service,
                        "notify_admins_new_order", _new_order)
    monkeypatch.setattr(notif_svc.notification_service,
                        "notify_admins", _admins)
    monkeypatch.setattr(notif_svc.notification_service,
                        "log_to_channel", _channel)
    monkeypatch.setattr(notif_svc.notification_service, "notify_user", _user)
    monkeypatch.setattr(notif_svc.notification_service,
                        "notify_order_status_change", _status)
    monkeypatch.setattr(notif_svc.notification_service,
                        "notify_balance_change", _balance)
    return captured


async def _orders():
    from database.manager import db_manager
    from database.models import Order
    async with db_manager.get_session() as session:
        return (await session.execute(select(Order))).scalars().all()


# ═════════════════════════════════════════════════════════════════════════════
# معيار 1+2 — إشعار الطلب الجديد يحمل النتيجة الحقيقية (F2-أ) + إشعار
# الاسترجاع المقابل مرة واحدة (F2-ب)
# ═════════════════════════════════════════════════════════════════════════════

class TestF2TruthfulNewOrderNotification:

    async def _run_purchase(self, uid, pid, stub, monkeypatch, captured):
        import modules.orders.handlers.purchase_handlers as ph
        import services.provider_dispatch_service as pds
        monkeypatch.setattr(ph, "get_idempotency_guard", lambda: None)
        monkeypatch.setattr(pds, "get_provider", lambda pid_: stub)
        monkeypatch.setattr(pds, "is_auto_dispatch_paused",
                            lambda *a, **kw: _fut_false())
        import services.provider_health as health_mod
        monkeypatch.setattr(health_mod, "get_provider", lambda pid_: stub)
        # بوابة الكفاية تمر (الرصيد كافٍ):
        monkeypatch.setattr(ph, "provider_purchase_gate", _gate_ok)

        state = make_state()
        await state.set_state(ph.PurchaseFSM.confirming_purchase)
        await state.update_data(product_id=pid, lang="ar",
                                player_id="800000000", server_id="2001")
        callback = FakeCallback()
        callback.bot = FakeBotF2()
        await ph.execute_purchase_handler(callback, state,
                                          await _load_user(uid))
        return callback

    async def test_refunded_purchase_truthful_notification_and_counter_notice(
            self, buyer, provider_product, monkeypatch, shared_redis):
        """شراء يُرفض فوراً من المزود (400): إشعار الأدمن يقول «مسترجع فوراً»
        + تنبيه الاسترجاع المقابل مرة واحدة — وإعادة استدعاء finalize لا
        تكرر الإشعار (idempotent)."""
        import services.provider_dispatch_service as pds
        from services.providers.exceptions import ProviderPermanentError

        uid = await buyer(telegram_id=951)
        pid = await provider_product()
        stub = StubProvider(create_raises=ProviderPermanentError(
            "ALU 400", provider_id="aluu", status_code=400))
        captured = _capture_notifs(monkeypatch)

        callback = await self._run_purchase(uid, pid, stub, monkeypatch, captured)

        # الطلب استُرجع فعلاً:
        orders = await _orders()
        assert len(orders) == 1
        from database.constants import OrderStatus
        assert orders[0].status == OrderStatus.REFUNDED
        # إشعار الطلب الجديد واحد ويحمل الحقيقة (النوع + النتيجة):
        assert len(captured["new_order"]) == 1
        notif = captured["new_order"][0]
        assert notif["execution_type"] == "provider"
        assert notif["outcome"] == "refunded"
        # إشعار الاسترجاع المقابل وصل مرة واحدة (F2-ب):
        assert len(captured["admins"]) == 1, (
            f"تنبيهات أدمن غير متوقعة: {captured['admins']}")
        assert "أُستُرجع" in captured["admins"][0]
        assert "ORD-" in captured["admins"][0]
        assert "1.01" in captured["admins"][0]  # المبلغ Decimal
        # الزبون رأى رسالة الاسترجاع في المحادثة (المعالج):
        assert any("أُعيد المبلغ" in t for t in _texts(callback))

        # إعادة استدعاء finalize للطلب نفسه = SKIPPED ولا تكرار للإشعار:
        outcome = await pds.finalize_provider_order(
            orders[0].id, "error", bot=FakeBotF2())
        assert outcome == pds.OUTCOME_SKIPPED
        assert len(captured["admins"]) == 1, "إشعار الاسترجاع تكرر"

    async def test_successful_purchase_says_completed(
            self, buyer, provider_product, monkeypatch, shared_redis):
        """المسار السليم: الإشعار يقول «مكتمل» — لا انحراف في النص."""
        uid = await buyer(telegram_id=952)
        pid = await provider_product()
        stub = StubProvider(create_status="successful")
        captured = _capture_notifs(monkeypatch)

        await self._run_purchase(uid, pid, stub, monkeypatch, captured)

        notif = captured["new_order"][0]
        assert notif["execution_type"] == "provider"
        assert notif["outcome"] == "completed"
        orders = await _orders()
        from database.constants import OrderStatus
        assert orders[0].status == OrderStatus.COMPLETED

    async def test_manual_purchase_says_paid(
            self, buyer, manual_product, monkeypatch, shared_redis):
        """منتج يدوي (بلا مزود): النوع «طلب يدوي» والحالة «مدفوعة»."""
        import modules.orders.handlers.purchase_handlers as ph
        uid = await buyer(telegram_id=953)
        pid = await manual_product()
        captured = _capture_notifs(monkeypatch)
        monkeypatch.setattr(ph, "get_idempotency_guard", lambda: None)

        state = make_state()
        await state.set_state(ph.PurchaseFSM.confirming_purchase)
        await state.update_data(product_id=pid, lang="ar")
        callback = FakeCallback()
        callback.bot = FakeBotF2()
        await ph.execute_purchase_handler(callback, state,
                                          await _load_user(uid))

        notif = captured["new_order"][0]
        assert notif["execution_type"] == "manual"
        assert notif["outcome"] == "paid"

    async def test_message_renders_type_and_state_lines(self):
        """بناء النص نفسه: سطرا النوع والحالة يظهران بالمفاتيح الصحيحة،
        وسطر السلة يعرض الأسماء حتى 5 + «وN أخرى» (F2-و)."""
        from utils.translations import get_text
        from services.settings_service import settings_service
        # لغة الأدمن الافتراضية للبناء:
        lang = await settings_service.get_bot_admin_language()
        msg_lines_type = get_text("adm_notif_order_type_provider", lang)
        msg_lines_state = get_text("adm_notif_order_state_refunded", lang)
        assert "شحن تلقائي" in msg_lines_type or "Auto" in msg_lines_type
        assert "مسترجع" in msg_lines_state or "Refunded" in msg_lines_state
        cart_line = get_text(
            "adm_notif_cart_line", lang, count=7, items="A، B، C، D، E")
        assert "7" in cart_line
        more = get_text("adm_notif_cart_more", lang, count=2)
        assert "2" in more


async def _gate_ok(provider_code, *, provider=None, required_cost_cents=None):
    return True, ""


def _fut_false():
    import asyncio
    return asyncio.sleep(0, result=False)


# ═════════════════════════════════════════════════════════════════════════════
# معيار 3 — السلة تخطر الأدمن مرة واحدة (F-07/F2-و)
# ═════════════════════════════════════════════════════════════════════════════

class TestF2CartAdminNotification:

    async def test_cart_checkout_notifies_admin_once_with_items(
            self, buyer, manual_product, monkeypatch, shared_redis):
        """سلة بطلبين يدويين: إشعار أدمن واحد بالنوع «سلة» وأسماء
        المنتجين والإجمالي (لم يكن يصل أي شيء قبل F2)."""
        import handlers.cart as cart_mod
        from services.cart_service import cart_service

        uid = await buyer(telegram_id=954)
        p1 = await manual_product(name="كود يدوي 1")
        p2 = await manual_product(name="كود يدوي 2")
        assert await cart_service.add_product_to_cart(uid, p1)
        assert await cart_service.add_product_to_cart(uid, p2)

        captured = _capture_notifs(monkeypatch)
        state = make_state()
        callback = FakeCallback()
        callback.bot = FakeBotF2()
        await cart_mod.cart_checkout(
            callback, await _load_user(uid), state, callback.bot)

        new_orders = [n for n in captured["new_order"]]
        assert len(new_orders) == 1, (
            f"إشعارات أدمن غير متوقعة للسلة: {new_orders}")
        notif = new_orders[0]
        assert notif["execution_type"] == "cart"
        assert notif["outcome"] == "paid"
        assert len(notif["items"]) == 2
        assert "كود يدوي 1" in notif["items"]
        assert "كود يدوي 2" in notif["items"]
        assert notif["order_id"] != 0  # معرف أول طلب فعلي


# ═════════════════════════════════════════════════════════════════════════════
# معيار 4 — إشعار حالة الزبون في كل مسارات الحسم (F2-ج/F-03)
# ═════════════════════════════════════════════════════════════════════════════

class TestF2CustomerStatusNotifications:

    async def _make_order(self, uid, pid, status):
        from database.manager import db_manager
        from database.models import Order
        async with db_manager.get_session() as session:
            order = Order(
                user_id=uid, product_id=pid, price_usd=250, status=status)
            session.add(order)
            await session.commit()
            return order.id

    async def test_mark_paid_notifies_customer(
            self, buyer, manual_product, monkeypatch):
        """تأكيد دفع طلب NEW: الزبون يتلقى إشعار حالة PAID بلغته."""
        import modules.admin.handlers.admin_orders as aord
        uid = await buyer(telegram_id=955, language="en")
        pid = await manual_product()
        oid = await self._make_order(uid, pid, "NEW")
        captured = _capture_notifs(monkeypatch)

        callback = FakeCallback(data=f"adm_ord_confirm_pay_{oid}")
        callback.bot = FakeBotF2()
        await aord.admin_order_confirm_payment(callback, make_admin())

        notices = [n for n in captured["status"] if n["order_id"] == oid]
        assert notices, "لم يصل الزبون أي إشعار حالة بعد تأكيد الدفع"
        assert notices[0]["status"] == "PAID"
        assert notices[0]["user_lang"] == "en"

    async def test_cancel_notifies_customer_in_customer_language(
            self, buyer, manual_product, monkeypatch):
        """إلغاء NEW: إشعار حالة CANCELED + السبب المخزَّن بلغة الزبون."""
        import modules.admin.handlers.admin_orders as aord
        from services.order_service import order_service
        uid = await buyer(telegram_id=956, language="en")
        pid = await manual_product()
        oid = await self._make_order(uid, pid, "NEW")
        captured = _capture_notifs(monkeypatch)

        admin = make_admin()  # أدمن لغته العربية
        callback = FakeCallback(data=f"adm_ord_cancel_{oid}")
        callback.bot = FakeBotF2()
        await aord.admin_order_cancel(callback, admin)

        notices = [n for n in captured["status"] if n["order_id"] == oid]
        assert notices, "لم يصل الزبون أي إشعار حالة بعد الإلغاء"
        assert notices[0]["status"] == "CANCELED"
        assert notices[0]["user_lang"] == "en"
        # [إضافة V2 رقم 4] السبب المخزَّن على الطلب بلغة الزبون لا الأدمن:
        order = await order_service.get_order_by_id(oid)
        from utils.translations import get_text
        assert order.reject_reason == get_text(
            "adm_order_admin_cancel_reason", "en")

    async def test_reject_notifies_customer_refunded(
            self, buyer, manual_product, monkeypatch):
        """رفض طلب PAID: إشعار رصيد (قائم) + إشعار حالة REFUNDED."""
        import modules.admin.handlers.admin_orders as aord
        uid = await buyer(telegram_id=957, language="ar")
        pid = await manual_product()
        oid = await self._make_order(uid, pid, "PAID")
        captured = _capture_notifs(monkeypatch)

        callback = FakeCallback(data=f"adm_ord_reject_{oid}")
        callback.bot = FakeBotF2()
        await aord.admin_order_reject(callback, make_admin(), callback.bot)

        notices = [n for n in captured["status"] if n["order_id"] == oid]
        assert notices, "لم يصل الزبون إشعار حالة REFUNDED بعد الرفض"
        assert notices[0]["status"] == "REFUNDED"
        assert captured["balance"], "إشعار الرصيد القائم اختفى (انحدار)"

    async def test_approve_notifies_completed_with_delivery(
            self, buyer, manual_product, monkeypatch):
        """الموافقة: إشعار حالة COMPLETED يحمل بيانات التسليم تفاصيلَ."""
        import modules.admin.handlers.admin_orders as aord
        uid = await buyer(telegram_id=958, language="ar")
        pid = await manual_product()
        oid = await self._make_order(uid, pid, "PAID")
        captured = _capture_notifs(monkeypatch)

        state = make_state()
        await state.update_data(order_id=oid)
        message = FakeMessage()
        message.text = "CODE-123-XYZ"
        message.bot = FakeBotF2()
        await aord.admin_order_approve_finish(
            message, state, make_admin(), message.bot)

        notices = [n for n in captured["status"] if n["order_id"] == oid]
        assert notices, "الموافقة لم ترسل إشعار الحالة (كانت بيانات فقط)"
        assert notices[0]["status"] == "COMPLETED"
        assert notices[0]["details"] == "CODE-123-XYZ"


# ═════════════════════════════════════════════════════════════════════════════
# معيار 5 — زر «تحديث» من اللوحة يخطر الزبون (F-04)
# ═════════════════════════════════════════════════════════════════════════════

class TestF2PanelUpdateButtonNotifies:

    async def test_update_button_resolves_and_notifies_customer(
            self, buyer, provider_product, monkeypatch, shared_redis):
        """زر «تحديث»: الحسم عبر العقد الموحد يخطر الزبون الآن (كان بلا
        bot= فالزبون يُحسم طلبه بصمت — F-04)."""
        import modules.admin.handlers.admin_providers as aprov
        from services.order_service import order_service
        import services.providers as provs

        uid = await buyer(telegram_id=959)
        pid = await provider_product()
        _, _, order = await order_service.execute_purchase(
            user_id=uid, product_id=pid, player_id="800000000")
        captured = _capture_notifs(monkeypatch)

        stub = StubProvider(batch_result={
            order.partner_order_id: {"status": "successful",
                                     "reference": "API-UP"}})
        monkeypatch.setattr(provs, "get_provider", lambda pid_: stub)
        monkeypatch.setattr(aprov, "_panel_bot", lambda: FakeBotF2())

        from utils.callback_factories import ProviderCallback
        cb_data = ProviderCallback(action="aluu_pending_update",
                                   order_id=order.id)
        callback = FakeCallback(data=cb_data.pack())
        callback.message = FakeMessage()
        await aprov.aluu_pending_update(callback, make_admin(), cb_data)

        # الزبون تلقى إشعار الإنجاز:
        assert captured["user"], (
            "الزبون لم يُخطر بعد حسم زر التحديث — عيب F-04 قائم")
        assert any("60 Diamonds" in msg for _, msg in captured["user"])
        # الطلب اكتمل فعلاً:
        fresh = await order_service.get_order_by_id(order.id)
        from database.constants import OrderStatus
        assert fresh.status == OrderStatus.COMPLETED


# ═════════════════════════════════════════════════════════════════════════════
# F2-د — تنبيه «معلق حديث» المبكر (10 دقائق، dedup ساعة)
# ═════════════════════════════════════════════════════════════════════════════

class TestF2EarlyPendingAlert:

    async def test_early_pending_alert_once_per_hour(
            self, buyer, provider_product, monkeypatch, shared_redis):
        """طلب IN_PROGRESS عمره ~15 دقيقة: تنبيه مبكر واحد بمفتاح
        aluu:pending_early:{id} — والدورة الثانية داخل نافذة الساعة صامتة."""
        import scheduler.aluu_jobs as jobs
        from services.order_service import order_service

        uid = await buyer(telegram_id=960)
        pid = await provider_product()
        _, _, order = await order_service.execute_purchase(
            user_id=uid, product_id=pid, player_id="800000000")

        # تقدّم العمر إلى ~15 دقيقة (بين 10 د و2 س):
        from database.manager import db_manager
        async with db_manager.get_session() as session:
            from database.models import Order as OrderModel
            row = (await session.execute(
                select(OrderModel).where(OrderModel.id == order.id)
            )).scalar_one()
            row.created_at = datetime.now(timezone.utc) - timedelta(minutes=15)
            await session.commit()

        alerts: list[tuple[str, str]] = []

        async def fake_alert(message, alert_key=None):
            alerts.append((alert_key or "", message))
        monkeypatch.setattr(jobs, "_alert_admin", fake_alert)

        stub = StubProvider(batch_result={})  # لا تسوية
        bot = FakeBotF2()
        await jobs._run_reconcile_cycle(bot, provider=stub)

        early = [a for a in alerts if "pending_early" in a[0]]
        assert len(early) == 1, f"تنبيه مبكر غير متوقع: {alerts}"
        assert "منذ" in early[0][1] and "دقيقة" in early[0][1]

        # الدورة الثانية داخل نافذة الساعة: لا تكرار.
        await jobs._run_reconcile_cycle(bot, provider=stub)
        early2 = [a for a in alerts if "pending_early" in a[0]]
        assert len(early2) == 1, "التنبيه المبكر تكرر داخل نافذة dedup"

    async def test_fresh_order_under_10min_no_early_alert(
            self, buyer, provider_product, monkeypatch, shared_redis):
        """طلب عمره دقيقتان (تحت العتبة): لا تنبيه مبكر — الفجوة الإعمائية
        تبدأ عند 10 دقائق حرفياً."""
        import scheduler.aluu_jobs as jobs
        from services.order_service import order_service

        uid = await buyer(telegram_id=961)
        pid = await provider_product()
        _, _, order = await order_service.execute_purchase(
            user_id=uid, product_id=pid, player_id="800000000")

        from database.manager import db_manager
        async with db_manager.get_session() as session:
            from database.models import Order as OrderModel
            row = (await session.execute(
                select(OrderModel).where(OrderModel.id == order.id)
            )).scalar_one()
            row.created_at = datetime.now(timezone.utc) - timedelta(minutes=2)
            await session.commit()

        alerts: list[tuple[str, str]] = []

        async def fake_alert(message, alert_key=None):
            alerts.append((alert_key or "", message))
        monkeypatch.setattr(jobs, "_alert_admin", fake_alert)
        await jobs._run_reconcile_cycle(
            FakeBotF2(), provider=StubProvider(batch_result={}))
        assert not [a for a in alerts if "pending_early" in a[0]]


# ═════════════════════════════════════════════════════════════════════════════
# معيار 6 — كل المفاتيح الجديدة في ar.json وen.json (parity)
# ═════════════════════════════════════════════════════════════════════════════

class TestF2LocaleKeys:

    NEW_KEYS = [
        "adm_notif_order_type_provider", "adm_notif_order_type_manual",
        "adm_notif_order_type_cart", "adm_notif_order_state_completed",
        "adm_notif_order_state_pending", "adm_notif_order_state_refunded",
        "adm_notif_order_state_transient", "adm_notif_order_state_paid",
        "adm_notif_cart_line", "adm_notif_cart_more",
        "adm_prov_manual_refund_reason",
    ]

    def test_new_keys_in_both_locales(self):
        ar = json.loads((PROJECT_ROOT / "utils" / "locales" / "ar.json")
                        .read_text(encoding="utf-8"))
        en = json.loads((PROJECT_ROOT / "utils" / "locales" / "en.json")
                        .read_text(encoding="utf-8"))
        for key in self.NEW_KEYS:
            assert key in ar, f"{key} غائب من ar.json"
            assert key in en, f"{key} غائب من en.json"
        assert len(ar) == len(en), "اختلال parity بين اللغتين"
