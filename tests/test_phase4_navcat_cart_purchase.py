"""
tests/test_phase4_navcat_cart_purchase.py — [NAV-CAT v3.0 / المرحلة 4]
السلة ورحلة الشراء: رحلة تُدار بالرجوع + سلة بلا أزرار معطوبة ولا أقفال
عالقة ولا إدخالات تفجّر المسار.

يغطي معايير القبول حرفياً (خطة المرحلة 4 §معايير القبول):

  1. خطأ في خطوة الاسم → [رجوع] يعيد لخطوة السيرفر والمعرف محفوظ (4.2).
  2. إلغاء من خطوة التأكيد → بطاقة المنتج تُفتح بنفس الصفحة (4.1).
  3. بعد خطوة الكوبون تبقى رسالة سلة واحدة حية فقط (4.7).
  4. الضغط المزدوج على «إتمام الشراء» يعرض «قيد المعالجة» (4.8).
  5. استثناء أثناء checkout لا يحجب إعادة المحاولة 10 دقائق (4.9).
  6. ملصق أثناء إدخال الكوبون يُرفض بلطف (4.10-أ).
  7. كوبون منتهٍ بسباق عند التأكيد يعرض رسالة مترجمة (4.10-ب).
  8. منتج باسم طويل في السلة: السلة تُعرض وزر الحذف مقصوص (4.10-د).
  9. تفريغ السلة خلف تأكيد + شاشة نهاية بأزرار (4.11).
  10. مفاتيح i18n الجديدة بparity + لا نصوص صلبة متبقية (4.11/4.6).

زائداً: أزرار الكمية (4.4)، جذور المتجر (4.4)، إزالة الكوبون (4.10-ج)،
شاشة السلة الفارغة بأزرار (4.5)، أزرار نجاح checkout/الشراء (4.3/4.6)،
وتسجيل بادئات RBAC الجديدة (purchase_back:/cart:).
"""
from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.fsm.storage.base import StorageKey
from sqlalchemy import select

PROJECT_ROOT = Path(__file__).resolve().parents[1]

import modules.orders.handlers.purchase_handlers as ph  # noqa: E402
import handlers.cart as cart_mod  # noqa: E402


# ── أحداث وسيط FSM مزيفة (نفس عرف المستودع) ────────────────────────────────

class FakeMessage:
    def __init__(self, text: str | None = "x", *, chat_id=77, message_id=501,
                 bot=None):
        self.text = text
        self.sent: list[tuple[str, object]] = []
        self.edited: list[tuple[str, object]] = []
        self.chat = type("Chat", (), {"id": chat_id})()
        self.message_id = message_id
        self.bot = bot if bot is not None else FakeBot()

    async def answer(self, text, reply_markup=None, parse_mode=None):
        self.sent.append((text, reply_markup))

    async def edit_text(self, text, reply_markup=None, parse_mode=None):
        self.edited.append((text, reply_markup))


class FakeCallback:
    def __init__(self, data: str = "", *, message=None, bot=None):
        self.data = data
        self.message = message if message is not None else FakeMessage(bot=bot)
        self.answered: list = []

    @property
    def sent(self):
        return self.message.sent

    @property
    def edited(self):
        return self.message.edited

    async def answer(self, text=None, show_alert=False):
        self.answered.append(text)


class FakeBot:
    """يلتقط edit_message_text (تحرير رسالة السلة القائمة بعد الكوبون)."""

    def __init__(self):
        self.edited: list[dict] = []
        self.sent: list[tuple[int, str]] = []

    async def edit_message_text(self, chat_id, message_id, text,
                                parse_mode=None, reply_markup=None):
        self.edited.append({
            "chat_id": chat_id, "message_id": message_id,
            "text": text, "reply_markup": reply_markup})

    async def send_message(self, chat_id, text, parse_mode=None,
                           reply_markup=None):
        self.sent.append((chat_id, text))


def make_state() -> FSMContext:
    return FSMContext(storage=MemoryStorage(),
                      key=StorageKey(bot_id=1, chat_id=1, user_id=1))


def _texts(event) -> list[str]:
    return [t for t, _ in getattr(event, "sent", [])]


def _pairs(event) -> list[tuple[str, object]]:
    return list(getattr(event, "sent", [])) or list(getattr(event, "edited", []))


def _buttons_of(markup) -> list[tuple[str, str]]:
    if markup is None:
        return []
    return [(b.text, b.callback_data)
            for row in markup.inline_keyboard for b in row]


def _buttons(event) -> list[tuple[str, str]]:
    pairs = _pairs(event)
    assert pairs, "لم تُرسل/تُحرَّر أي رسالة"
    return _buttons_of(pairs[0][1])


def _all_buttons(event) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for _, markup in _pairs(event):
        out.extend(_buttons_of(markup))
    return out


# ── عدة المزود الكعب (نمط test_phase10_critical_fixes) ─────────────────────

class StubProvider:
    provider_id = "aluu"
    display_name = "ALU (stub)"

    def __init__(self, *, server_options=None):
        from services.providers.base import PlayerCheckResult
        self.check_result = PlayerCheckResult(valid=True, nickname="ProGamer")
        self.server_options = server_options or {"serverMode": "none"}
        self.check_calls: list[dict] = []

    async def check_player(self, game_code, user_id, server_id="", charname=""):
        self.check_calls.append({"game": game_code, "user_id": user_id,
                                 "server_id": server_id, "charname": charname})
        return self.check_result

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
    async def _make(telegram_id=990, balance_cents=10_000, language="ar"):
        from database.manager import db_manager
        from database.models import User
        async with db_manager.get_session() as session:
            session.add(User(telegram_id=telegram_id, balance=balance_cents,
                             language=language))
            await session.commit()
            return telegram_id
    return _make


@pytest.fixture
def manual_product():
    async def _make(**overrides):
        from database.manager import db_manager
        from database.models import Category, Product
        async with db_manager.get_session() as session:
            cat = Category(name="قسم يدوي م4")
            session.add(cat)
            await session.flush()
            product = Product(
                category_id=cat.id, name="كود يدوي م4", price_usd=250,
                stock_quantity=10)
            for key, value in overrides.items():
                setattr(product, key, value)
            session.add(product)
            await session.commit()
            return product.id, cat.id
    return _make


@pytest.fixture
def provider_product():
    async def _make(**overrides):
        from database.manager import db_manager
        from database.models import Category, Product
        async with db_manager.get_session() as session:
            cat = Category(name="شحن مزود م4", is_provider_managed=True)
            session.add(cat)
            await session.flush()
            product = Product(
                category_id=cat.id, name="60 UC", price_usd=101,
                provider_code="aluu", external_game_code="pubgm",
                external_denom="60", requires_player_id=True,
                provider_cost_cents=92, stock_quantity=-1)
            for key, value in overrides.items():
                setattr(product, key, value)
            session.add(product)
            await session.commit()
            return product.id, cat.id
    return _make


@pytest.fixture
def valid_coupon():
    async def _make(code="SAVE4M", **overrides):
        from database.manager import db_manager
        from database.models import Coupon
        from database.constants import CouponType
        async with db_manager.get_session() as session:
            coupon = Coupon(code=code, type=CouponType.FIXED, value=50,
                            min_amount=0, max_uses=100, is_active=True)
            for key, value in overrides.items():
                setattr(coupon, key, value)
            session.add(coupon)
            await session.commit()
            return code
    return _make


async def _load_user(telegram_id: int):
    from database.manager import db_manager
    from database.models import User
    async with db_manager.get_session() as session:
        return (await session.execute(
            select(User).where(User.telegram_id == telegram_id))).scalar_one()


async def _product(product_id: int):
    from database.manager import db_manager
    from database.models import Product
    async with db_manager.get_session() as session:
        return (await session.execute(
            select(Product).where(Product.id == product_id))).scalar_one()


def _patch_provider(monkeypatch, stub: StubProvider):
    monkeypatch.setattr(ph, "get_provider", lambda pid: stub)


def _packs(event) -> list[str]:
    return [cd for _, cd in _buttons(event)]


# ═════════════════════════════════════════════════════════════════════════════
# 4.1 — شاشة إلغاء ترمّم: [⬅️ العودة للمنتج] + [🏠 الرئيسية]
# ═════════════════════════════════════════════════════════════════════════════

class TestCancelScreenRepairs:

    async def test_cancel_shows_back_to_product_with_same_context(
            self, buyer, manual_product):
        """معيار القبول: إلغاء من خطوة التأكيد → بطاقة المنتج بنفس القسم
        والصفحة (ProductCallback view يحمل product_id/category_id/page)."""
        from utils.callback_factories import ProductCallback

        await buyer()
        pid, cat_id = await manual_product()
        state = make_state()
        await state.set_state(ph.PurchaseFSM.confirming_purchase)
        await state.update_data(product_id=pid, lang="ar",
                                category_id=cat_id, page=3)

        cb = FakeCallback("cancel_purchase")
        await ph.cancel_purchase(cb, state)

        buttons = _buttons(cb)
        # [⬅️ العودة للمنتج] يحمل بطاقة المنتج كاملة (P-06):
        back = [cd for text, cd in buttons
                if cd.startswith("product:view")]
        assert back, f"زر العودة للمنتج غائب: {buttons}"
        parsed = ProductCallback.unpack(back[0])
        assert parsed.product_id == pid
        assert parsed.category_id == cat_id
        assert parsed.page == 3, "الصفحة لم تُحفظ في زر العودة"
        # + [🏠 الرئيسية]:
        assert any(cd == "main_menu:back_to_main" for _, cd in buttons)
        # الرحلة أُغلقت:
        assert await state.get_state() is None

    async def test_start_purchase_saves_card_context(self, buyer,
                                                     manual_product):
        """سياق البطاقة (category_id/page) يُحفظ في state عند بدء الشراء —
        يُستهلك لاحقاً بشاشات الإلغاء/النهاية."""
        from utils.callback_factories import ProductCallback

        uid = await buyer()
        pid, cat_id = await manual_product()
        user = await _load_user(uid)
        state = make_state()
        cb = FakeCallback()
        cb_data = ProductCallback(action="buy_now", product_id=pid,
                                  category_id=cat_id, page=2)
        await ph.start_purchase(cb, cb_data, state, user)

        data = await state.get_data()
        assert data.get("category_id") == cat_id
        assert data.get("page") == 2

    async def test_cancel_without_context_keeps_general_screen(self):
        """زر إلغاء عتيق بعد رحلة منتهية (state فارغ) → الشاشة العامة
        القائمة (رئيسية + متجر) — لا انحدار سلوك."""
        state = make_state()
        cb = FakeCallback("cancel_purchase")
        await ph.cancel_purchase(cb, state)
        buttons = _buttons(cb)
        assert any(cd == "main_menu:back_to_main" for _, cd in buttons)
        assert any(cd.startswith("category:browse") for _, cd in buttons)
        assert not any(cd.startswith("product:") for _, cd in buttons)


# ═════════════════════════════════════════════════════════════════════════════
# 4.2 — رجوع خطوة بخطوة داخل PurchaseFSM بلا مسح البيانات
# ═════════════════════════════════════════════════════════════════════════════

class TestStepByStepBack:

    async def _reach_name_step(self, provider_product, monkeypatch,
                               state) -> tuple:
        """رحلة كاملة حتى خطوة الاسم: كوبون ← معرف ← سيرفر (select) ← اسم.

        يعيد (product_id, event) — event هو حدث شاشة الاسم المعروضة.
        """
        pid, _cat = await provider_product(requires_server_id=True,
                                           requires_charname=True)
        big_list = [{"value": f"srv{i}", "label": f"Server {i}"}
                    for i in range(3)]
        stub = StubProvider(server_options={
            "serverMode": "select", "server_list": big_list})
        _patch_provider(monkeypatch, stub)

        await state.update_data(product_id=pid, lang="ar",
                                player_id="800000111")
        product = await _product(pid)
        event = FakeCallback()
        await ph._provider_purchase_step(event, state, product, "ar")
        # خطوة السيرفر (select) معروضة — اختيار سيرفر يقود لخطوة الاسم
        # (requires_charname=True ولم يُدخل اسم بعد):
        srv_cb = FakeCallback("srvopt:0")
        await ph.handle_server_option_selected(srv_cb, state)
        return pid, srv_cb

    async def test_back_from_name_returns_to_server_and_keeps_player_id(
            self, provider_product, monkeypatch):
        """معيار القبول 1: خطأ في خطوة الاسم → [رجوع] يعيد لخطوة السيرفر
        **والمعرف محفوظ** (انتقال خلفي بلا مسح البيانات)."""
        state = make_state()
        pid, name_event = await self._reach_name_step(
            provider_product, monkeypatch, state)

        # خطوة الاسم معروضة وزر الرجوع يشير للسيرفر (الخطوة السابقة الفعلية):
        assert await state.get_state() == ph.PurchaseFSM.waiting_for_player_name
        name_buttons = _buttons(name_event)
        back_cbs = [cd for _, cd in name_buttons
                    if cd.startswith("purchase_back:")]
        assert back_cbs == ["purchase_back:server"], \
            f"وجهة الرجوع من خطوة الاسم يجب أن تكون السيرفر: {back_cbs}"

        # الضغط على [⬅️ رجوع]:
        cb = FakeCallback("purchase_back:server")
        await ph.purchase_step_back(cb, state)

        assert await state.get_state() == ph.PurchaseFSM.waiting_for_server_id
        data = await state.get_data()
        assert data.get("player_id") == "800000111", "المعرف مُسح بالرجوع!"
        assert data.get("server_choices"), "قائمة السيرفرات مُسحت بالرجوع!"
        # شاشة السيرفر أُعيد عرضها من المخزن (بلا نداء مزود جديد):
        screen = _buttons(cb)
        assert any("Server 0" in t for t, _ in screen)
        assert any(cd.startswith("srvopt:") for _, cd in screen)
        # وزر الرجوع من السيرفر يشير للمعرف:
        assert ("purchase_back:player_id"
                in [cd for _, cd in screen])

    async def test_back_from_server_returns_to_player_id(
            self, provider_product, monkeypatch):
        """الرجوع من خطوة السيرفر (manual) → خطوة المعرف مع بقاء القيمة."""
        pid, _cat = await provider_product(requires_server_id=True)
        stub = StubProvider(server_options={"serverMode": "manual"})
        _patch_provider(monkeypatch, stub)

        state = make_state()
        await state.update_data(product_id=pid, lang="ar",
                                player_id="800000222")
        event = FakeCallback()
        await ph._provider_purchase_step(event, state, await _product(pid), "ar")

        assert await state.get_state() == ph.PurchaseFSM.waiting_for_server_id
        screen = _buttons(event)
        assert any(cd == "purchase_back:player_id" for _, cd in screen)

        cb = FakeCallback("purchase_back:player_id")
        await ph.purchase_step_back(cb, state)
        assert await state.get_state() == ph.PurchaseFSM.waiting_for_player_id
        assert (await state.get_data()).get("player_id") == "800000222"
        # مطالبة المعرف معروضة مجدداً (نص الرسالة المحرَّرة):
        assert cb.message.edited, "شاشة المعرف لم تُعرض"
        prompt_text = cb.message.edited[-1][0]
        assert "Player ID" in prompt_text or "معرف اللاعب" in prompt_text

    async def test_back_from_player_id_returns_to_coupon(
            self, provider_product, monkeypatch):
        """الرجوع من خطوة المعرف → خطوة الكوبون (نفس شاشة البداية:
        اسم المنتج + السعر + [تخطي] + [إلغاء]) مع بقاء البيانات."""
        pid, _cat = await provider_product()
        stub = StubProvider()
        _patch_provider(monkeypatch, stub)

        state = make_state()
        await state.update_data(product_id=pid, lang="ar",
                                player_id="800000333")
        await state.set_state(ph.PurchaseFSM.waiting_for_player_id)
        product = await _product(pid)
        event = FakeCallback()
        await ph._provider_purchase_step(event, state, product, "ar")

        cb = FakeCallback("purchase_back:coupon")
        await ph.purchase_step_back(cb, state)
        assert await state.get_state() == ph.PurchaseFSM.applying_coupon
        text = _pairs(cb)[0][0]
        assert "60 UC" in text, "شاشة الكوبون لا تعرض المنتج"
        assert "1.01" in text, "شاشة الكوبون لا تعرض السعر"
        buttons = _buttons(cb)
        assert any(cd == "skip_coupon" for _, cd in buttons)
        assert any(cd == "cancel_purchase" for _, cd in buttons)
        # بيانات الرحلة لم تُمس:
        data = await state.get_data()
        assert data.get("player_id") == "800000333"

    async def test_back_on_dead_journey_exits_cleanly(self, buyer):
        """زر رجوع عتيق بعد رحلة منتهية → خروج نظيف (لا استثناء)."""
        await buyer()
        state = make_state()  # لا بيانات — الرحلة انتهت
        cb = FakeCallback("purchase_back:server")
        await ph.purchase_step_back(cb, state)
        assert cb.edited, "شاشة الخروج النظيف لم تُعرض"
        assert any(cd == "main_menu:back_to_main"
                   for _, cd in _buttons(cb))

    async def test_back_buttons_registered_in_rbac_maps(self):
        """درس S-01: purchase_back:* تُحل عبر خرائط RBAC (لا UNKNOWN)."""
        from middlewares.auth import AdminMiddleware
        from services.permission_service import permission_service

        for data in ("purchase_back:coupon", "purchase_back:player_id",
                     "purchase_back:server"):
            assert permission_service.get_permission_for_callback(data) is None
        assert "purchase_back:" in AdminMiddleware.USER_BROWSE_PREFIXES


# ═════════════════════════════════════════════════════════════════════════════
# 4.3 — شاشات النهاية الذكية
# ═════════════════════════════════════════════════════════════════════════════

class TestSmartEndScreens:

    async def test_success_screen_buttons_orders_and_continue_shopping(
            self, buyer, manual_product, monkeypatch, shared_redis):
        """معيار النجاح: [📦 طلباتي] + [🛍 متابعة التسوق] — العودة لقسم
        المنتج **بنفس الصفحة** (prods:{cat}:{page})."""
        from services.notification_service import notification_service

        uid = await buyer(telegram_id=991)
        pid, cat_id = await manual_product()
        user = await _load_user(uid)

        async def _no_notify(**_kw):
            return None
        monkeypatch.setattr(notification_service, "notify_admins_new_order",
                            _no_notify)
        monkeypatch.setattr(ph, "get_idempotency_guard", lambda: None)

        state = make_state()
        await state.set_state(ph.PurchaseFSM.confirming_purchase)
        await state.update_data(product_id=pid, lang="ar",
                                category_id=cat_id, page=2)
        cb = FakeCallback("confirm_final_purchase")
        await ph.execute_purchase_handler(cb, state, user)

        buttons = _buttons(cb)
        assert any(cd == "main_menu:my_orders" for _, cd in buttons), \
            "زر [📦 طلباتي] غائب عن شاشة النجاح"
        continue_cb = [cd for _, cd in buttons if cd.startswith("prods:")]
        assert continue_cb == [f"prods:{cat_id}:2"], \
            f"متابعة التسوق يجب أن تعيد لقسم المنتج بنفس الصفحة: {continue_cb}"

    async def test_balance_failure_shows_charge_and_back_to_product(
            self, buyer, manual_product, monkeypatch, shared_redis):
        """فشل بالرصيد → [💳 اشحن رصيدك] (wallet:deposit) + [⬅️ العودة
        للمنتج] — والسبب يظهر مترجماً."""
        from utils.translations import get_text

        uid = await buyer(telegram_id=992, balance_cents=10)
        pid, cat_id = await manual_product()
        user = await _load_user(uid)

        async def _fail_balance(**_kw):
            return False, get_text(
                "purchase_fail_insufficient_balance", "ar",
                required=Decimal(250) / 100, balance=Decimal(10) / 100), None
        monkeypatch.setattr(ph.order_service, "execute_purchase",
                            _fail_balance)
        monkeypatch.setattr(ph, "get_idempotency_guard", lambda: None)

        state = make_state()
        await state.set_state(ph.PurchaseFSM.confirming_purchase)
        await state.update_data(product_id=pid, lang="ar",
                                category_id=cat_id, page=0)
        cb = FakeCallback("confirm_final_purchase")
        await ph.execute_purchase_handler(cb, state, user)

        buttons = _buttons(cb)
        assert any(cd == "wallet:deposit" for _, cd in buttons), \
            "زر [💳 اشحن رصيدك] غائب عن فشل الرصيد"
        back = [cd for _, cd in buttons if cd.startswith("product:view")]
        assert back, "زر العودة للمنتج غائب عن فشل الرصيد"
        text = _pairs(cb)[0][0]
        assert "رصيدك غير كافٍ" in text

    async def test_other_failure_shows_back_to_product_and_home(
            self, buyer, manual_product, monkeypatch, shared_redis):
        """فشل آخر (نفاد مخزون) → [⬅️ العودة للمنتج] + [🏠 الرئيسية] —
        لا زر شحن رصيد غريب عن السياق."""
        uid = await buyer(telegram_id=993)
        pid, cat_id = await manual_product()
        user = await _load_user(uid)

        async def _fail_stock(**_kw):
            from utils.translations import get_text
            return False, get_text("purchase_fail_out_of_stock", "ar"), None
        monkeypatch.setattr(ph.order_service, "execute_purchase",
                            _fail_stock)
        monkeypatch.setattr(ph, "get_idempotency_guard", lambda: None)

        state = make_state()
        await state.set_state(ph.PurchaseFSM.confirming_purchase)
        await state.update_data(product_id=pid, lang="ar",
                                category_id=cat_id, page=0)
        cb = FakeCallback("confirm_final_purchase")
        await ph.execute_purchase_handler(cb, state, user)

        buttons = _buttons(cb)
        assert any(cd.startswith("product:view") for _, cd in buttons)
        assert any(cd == "main_menu:back_to_main" for _, cd in buttons)
        assert not any(cd == "wallet:deposit" for _, cd in buttons), \
            "زر الشحن لا معنى له لفشل غير الرصيد"

    async def test_critical_exception_screen_has_exit_buttons(
            self, buyer, manual_product, monkeypatch, shared_redis):
        """الاستثناء الحرج (4.3 — :564-567): شاشة الدعم تحصل على
        [⬅️ العودة للمنتج] + [🏠 الرئيسية] والقفل حُرِّر."""
        from utils.idempotency import IdempotencyGuard
        import fakeredis.aioredis

        uid = await buyer(telegram_id=994)
        pid, cat_id = await manual_product()
        user = await _load_user(uid)

        guard = IdempotencyGuard(fakeredis.aioredis.FakeRedis())
        monkeypatch.setattr(ph, "get_idempotency_guard", lambda: guard)

        async def _boom(**_kw):
            raise RuntimeError("DB exploded mid-purchase")
        monkeypatch.setattr(ph.order_service, "execute_purchase", _boom)

        state = make_state()
        await state.set_state(ph.PurchaseFSM.confirming_purchase)
        await state.update_data(product_id=pid, lang="ar",
                                category_id=cat_id, page=0)
        cb = FakeCallback("confirm_final_purchase")
        await ph.execute_purchase_handler(cb, state, user)

        buttons = _buttons(cb)
        assert any(cd.startswith("product:view") for _, cd in buttons)
        assert any(cd == "main_menu:back_to_main" for _, cd in buttons)
        # القفل حُرِّر (إعادة المحاولة متاحة فوراً):
        assert await guard.acquire(order_id=pid, user_id=user.telegram_id,
                                   action="purchase_confirm") is True
        await guard.release(order_id=pid, user_id=user.telegram_id,
                            action="purchase_confirm")


# ═════════════════════════════════════════════════════════════════════════════
# 4.4/4.5/4.7/4.10 — السلة: رجوع للجذور + كوبون بلا تكرار + كمية + قص
# ═════════════════════════════════════════════════════════════════════════════

class TestCartNavigationAndCoupon:

    async def test_cart_back_button_goes_to_store_roots(
            self, buyer, manual_product):
        """[رجوع] في السلة → جذور المتجر (category:browse) لا الرئيسية."""
        from services.cart_service import cart_service

        uid = await buyer()
        pid, _cat = await manual_product()
        user = await _load_user(uid)
        assert await cart_service.add_product_to_cart(uid, pid)

        cb = FakeCallback("cart")
        state = make_state()
        await cart_mod.show_cart(cb, user, state)

        buttons = _buttons(cb)
        back = [cd for text, cd in buttons if text == "🔙 عودة"]
        assert back and back[0].startswith("category:browse"), \
            f"[رجوع] يجب أن يذهب لجذور المتجر: {back}"

    async def test_coupon_prompt_edits_cart_message_with_cancel(
            self, buyer, manual_product):
        """المطالبة تُحرِّر رسالة السلة القائمة (لا رسالة جديدة) + [❌ إلغاء]
        يعيد عرض السلة (تحرير الرسالة نفسها)."""
        from services.cart_service import cart_service

        uid = await buyer()
        pid, _cat = await manual_product()
        user = await _load_user(uid)
        await cart_service.add_product_to_cart(uid, pid)

        state = make_state()
        cart_cb = FakeCallback("cart")
        await cart_mod.show_cart(cart_cb, user, state)

        # فتح خطوة الكوبون — تحرير لا إرسال:
        prompt_cb = FakeCallback("cart_coupon", message=cart_cb.message)
        await cart_mod.ask_coupon(prompt_cb, state, user)
        assert cart_cb.message.edited, "المطالبة أرسلت رسالة جديدة بدل التحرير"
        assert not cart_cb.message.sent, "رسالة جديدة أُرسلت (P-44)"
        assert await state.get_state() == "CartStates:waiting_for_coupon"
        prompt_buttons = _buttons_of(cart_cb.message.edited[-1][1])
        assert any(cd == "cart_coupon_cancel" for _, cd in prompt_buttons)

        # الإلغاء يعيد عرض السلة على الرسالة نفسها:
        cancel_cb = FakeCallback("cart_coupon_cancel",
                                 message=cart_cb.message)
        await cart_mod.cancel_coupon_entry(cancel_cb, user, state)
        assert await state.get_state() is None
        assert len(cart_cb.message.edited) >= 2, "الإلغاء لم يُحرِّر السلة"
        assert not cart_cb.message.sent, "الإلغاء أرسل رسالة جديدة"
        cart_text = cart_cb.message.edited[-1][0]
        assert "محتويات السلة" in cart_text

    async def test_apply_coupon_edits_single_live_cart_message(
            self, buyer, manual_product, valid_coupon):
        """معيار القبول: بعد خطوة الكوبون تبقى رسالة سلة واحدة حية —
        bot.edit_message_text على مرجع الرسالة المخزن، لا answer جديدة."""
        from services.cart_service import cart_service

        uid = await buyer()
        pid, _cat = await manual_product()
        user = await _load_user(uid)
        await cart_service.add_product_to_cart(uid, pid)
        code = await valid_coupon()

        state = make_state()
        bot = FakeBot()
        cart_msg = FakeMessage(bot=bot)
        cart_cb = FakeCallback("cart", message=cart_msg)
        await cart_mod.show_cart(cart_cb, user, state)

        prompt_cb = FakeCallback("cart_coupon", message=cart_msg)
        await cart_mod.ask_coupon(prompt_cb, state, user)

        coupon_input = FakeMessage(text=code, bot=bot)
        await cart_mod.apply_coupon(coupon_input, state, user)

        # تحرير رسالة السلة القائمة عبر bot.edit_message_text:
        assert bot.edited, "رسالة السلة القائمة لم تُحرَّر بعد الكوبون"
        edited = bot.edited[-1]
        assert "تم تطبيق الكوبون" in edited["text"], \
            "سطر نتيجة الكوبون غائب عن الرسالة المحرَّرة"
        assert "محتويات السلة" in edited["text"]
        # لا رسالة سلة جديدة أُرسلت إطلاقاً (رسالة واحدة حية):
        assert not coupon_input.sent, (
            f"أُرسلت رسائل جديدة بعد الكوبون: {[t for t, _ in coupon_input.sent]}")
        # الكوبون مخزون والخصم ظاهر:
        data = await state.get_data()
        assert data.get("applied_coupon") == code
        assert "الخصم" in edited["text"]

    async def test_invalid_coupon_shows_reason_in_edited_message(
            self, buyer, manual_product):
        """كوبون غير صالح → سبب مترجم فوق السلة المحرَّرة (رسالة واحدة)."""
        from services.cart_service import cart_service

        uid = await buyer()
        pid, _cat = await manual_product()
        user = await _load_user(uid)
        await cart_service.add_product_to_cart(uid, pid)

        state = make_state()
        bot = FakeBot()
        cart_msg = FakeMessage(bot=bot)
        cart_cb = FakeCallback("cart", message=cart_msg)
        await cart_mod.show_cart(cart_cb, user, state)
        prompt_cb = FakeCallback("cart_coupon", message=cart_msg)
        await cart_mod.ask_coupon(prompt_cb, state, user)

        coupon_input = FakeMessage(text="NOPE404", bot=bot)
        await cart_mod.apply_coupon(coupon_input, state, user)

        assert bot.edited, "السلة لم تُحرَّر بعد كوبون فاشل"
        text = bot.edited[-1]["text"]
        assert "غير صالح" in text
        assert "err_coupon" not in text, "مفتاح i18n خام ظهر للزبون"
        assert "محتويات السلة" in text, "السلة غائبة عن الرسالة"
        assert not coupon_input.sent, "رسالة جديدة أُرسلت بعد كوبون فاشل"
        assert (await state.get_data()).get("applied_coupon") is None

    async def test_sticker_during_coupon_rejected_gently(
            self, buyer, manual_product):
        """معيار القبول: ملصق أثناء إدخال الكوبون يُرفض بلطف — الرحلة
        (CartStates.waiting_for_coupon) تبقى حية ولا استثناء."""
        from services.cart_service import cart_service
        from modules.users.handlers.user_states import CartStates

        uid = await buyer()
        pid, _cat = await manual_product()
        user = await _load_user(uid)
        await cart_service.add_product_to_cart(uid, pid)

        state = make_state()
        await state.set_state(CartStates.waiting_for_coupon)

        sticker = FakeMessage(text=None)  # ملصق: message.text=None
        await cart_mod.apply_coupon(sticker, state, user)

        assert sticker.sent, "لم يُجب على الملصق بشيء"
        assert "نصاً فقط" in sticker.sent[0][0], \
            "رسالة «أرسل نصاً» القائمة لم تُستعمل"
        # الرحلة حية — ما زال ينتظر نصاً:
        assert await state.get_state() == "CartStates:waiting_for_coupon"

    async def test_remove_coupon_button_and_handler(
            self, buyer, manual_product, valid_coupon):
        """[🗑 إزالة الكوبون]: يظهر عند وجود كوبون مطبَّق ويزيله ويعيد
        عرض السلة بلا سطر الخصم (P — 4.10-ج)."""
        from services.cart_service import cart_service

        uid = await buyer()
        pid, _cat = await manual_product()
        user = await _load_user(uid)
        await cart_service.add_product_to_cart(uid, pid)
        code = await valid_coupon()

        state = make_state()
        await state.update_data(applied_coupon=code)
        cb = FakeCallback("cart")
        await cart_mod.show_cart(cb, user, state)

        # زر الإزالة موجود (بدل زر الإضافة):
        buttons = _buttons(cb)
        assert any(cd == "cart_coupon_remove" for _, cd in buttons)
        assert not any(cd == "cart_coupon" for _, cd in buttons), \
            "زر الإضافة يجب أن يُستبدل بالإزالة عند وجود كوبون"

        remove_cb = FakeCallback("cart_coupon_remove", message=cb.message)
        await cart_mod.remove_applied_coupon(remove_cb, user, state)
        assert (await state.get_data()).get("applied_coupon") is None
        assert remove_cb.answered, "توست تأكيد الإزالة غائب"
        text = remove_cb.message.edited[-1][0]
        assert "الخصم" not in text, "سطر الخصم ما زال بعد الإزالة"

    async def test_qty_buttons_and_handlers(
            self, buyer, manual_product):
        """أزرار [-]/[+] لكل عنصر عبر CartCallback(qty_inc/qty_dec):
        الزيادة تعمل والإنقاص يعمل ولا ينزل تحت 1."""
        from services.cart_service import cart_service
        from utils.callback_factories import CartCallback

        uid = await buyer()
        pid, _cat = await manual_product()
        user = await _load_user(uid)
        await cart_service.add_product_to_cart(uid, pid)

        cb = FakeCallback("cart")
        state = make_state()
        await cart_mod.show_cart(cb, user, state)

        buttons = _buttons(cb)
        inc = [cd for _, cd in buttons if cd.startswith("cart:qty_inc:")]
        dec = [cd for _, cd in buttons if cd.startswith("cart:qty_dec:")]
        assert inc and dec, f"أزرار الكمية غائبة: {buttons}"

        # [+] → الكمية 2 وتحديث السلة بالتحرير:
        inc_cb = FakeCallback(inc[0], message=cb.message)
        await cart_mod.cart_qty_increase(
            inc_cb, CartCallback.unpack(inc[0]), user, state)
        assert await cart_service.get_product_quantity_in_cart(uid, pid) == 2
        assert "x2" in inc_cb.message.edited[-1][0]

        # [-] → الكمية 1:
        dec_cb = FakeCallback(dec[0], message=cb.message)
        await cart_mod.cart_qty_decrease(
            dec_cb, CartCallback.unpack(dec[0]), user, state)
        assert await cart_service.get_product_quantity_in_cart(uid, pid) == 1
        assert "x1" in dec_cb.message.edited[-1][0]

        # [-] عند 1 → توست الحد الأدنى والعنصر باقٍ:
        dec2_cb = FakeCallback(dec[0], message=cb.message)
        await cart_mod.cart_qty_decrease(
            dec2_cb, CartCallback.unpack(dec[0]), user, state)
        assert dec2_cb.answered and "الحد الأدنى" in (dec2_cb.answered[0] or "")
        assert await cart_service.get_product_quantity_in_cart(uid, pid) == 1

    async def test_qty_inc_respects_stock_limit(
            self, buyer, manual_product):
        """[+] فوق المخزون → رفض بلطف برسالة المخزون (لا كسر)."""
        from services.cart_service import cart_service
        from utils.callback_factories import CartCallback

        uid = await buyer()
        pid, _cat = await manual_product(stock_quantity=1)
        user = await _load_user(uid)
        await cart_service.add_product_to_cart(uid, pid)

        state = make_state()
        cb = FakeCallback("cart")
        await cart_mod.show_cart(cb, user, state)
        inc_cd = [cd for _, cd in _buttons(cb)
                  if cd.startswith("cart:qty_inc:")][0]

        inc_cb = FakeCallback(inc_cd, message=cb.message)
        await cart_mod.cart_qty_increase(
            inc_cb, CartCallback.unpack(inc_cd), user, state)
        assert inc_cb.answered and "المتوفرة" in (inc_cb.answered[0] or "")
        assert await cart_service.get_product_quantity_in_cart(uid, pid) == 1

    async def test_long_product_name_delete_button_truncated(
            self, buyer):
        """معيار القبول: منتج باسم ≥64 حرفاً — السلة تُعرض وزر الحذف
        مقصوص (~30 حرفاً) لا يفجر edit_text."""
        from database.manager import db_manager
        from database.models import Category, Product
        from services.cart_service import cart_service

        long_name = "كود شحن طويل جداً " + "م" * 70  # ~87 حرفاً
        async with db_manager.get_session() as session:
            cat = Category(name="قسم الاسم الطويل م4")
            session.add(cat)
            await session.flush()
            product = Product(category_id=cat.id, name=long_name,
                              price_usd=250, stock_quantity=5)
            session.add(product)
            await session.commit()
            pid = product.id

        uid = await buyer()
        user = await _load_user(uid)
        await cart_service.add_product_to_cart(uid, pid)

        cb = FakeCallback("cart")
        state = make_state()
        await cart_mod.show_cart(cb, user, state)

        assert cb.message.edited, "السلة لم تُعرض إطلاقاً (فشل edit_text)"
        buttons = _buttons(cb)
        delete = [text for text, cd in buttons
                  if cd.startswith("cart_rem_")]
        assert delete, "زر الحذف غائب"
        # مقصوص: الطول الإجمالي (❌ + اسم + …) قريب من الحد لا 87 حرفاً:
        assert len(delete[0]) <= ph.CART_ITEM_NAME_LIMIT + 4, \
            f"زر الحذف غير مقصوص: {len(delete[0])} حرفاً"
        assert delete[0].endswith("…"), "علامة القص غائبة"
        # والاسم الكامل ما زال ظاهراً في نص السلة نفسه:
        assert "م" * 70 in cb.message.edited[-1][0]

    async def test_empty_cart_screen_shows_browse_button(
            self, buyer):
        """شاشة السلة الفارغة (داخل show_cart) → [🛍 تصفح المتجر] بدل
        النص الميت."""
        uid = await buyer()
        user = await _load_user(uid)

        cb = FakeCallback("cart")
        state = make_state()
        await cart_mod.show_cart(cb, user, state)

        assert cb.answered, "توست الفراغ غائب"
        assert cb.message.edited, "شاشة الفراغ لم تُعرض"
        buttons = _buttons_of(cb.message.edited[-1][1])
        assert any(cd.startswith("category:browse") for _, cd in buttons), \
            f"زر تصفح المتجر غائب عن السلة الفارغة: {buttons}"

    async def test_cart_clear_behind_confirmation_with_end_screen(
            self, buyer, manual_product):
        """معيار القبول: تفريغ السلة خلف تأكيد — الضغطة الأولى تعرض شاشة
        التأكيد فقط (السلة لم تُمسح)، والتنفيذ يعرض شاشة نهاية بأزرار."""
        from services.cart_service import cart_service

        uid = await buyer()
        pid, _cat = await manual_product()
        user = await _load_user(uid)
        await cart_service.add_product_to_cart(uid, pid)

        state = make_state()
        await state.update_data(applied_coupon="X")

        # الضغطة الأولى: تأكيد فقط — لا مسح:
        cb = FakeCallback("cart_clear")
        await cart_mod.clear_cart_handler(cb, user, state)
        assert cb.message.edited, "شاشة التأكيد لم تُعرض"
        text, markup = cb.message.edited[-1]
        assert "تأكيد تفريغ" in text
        buttons = _buttons_of(markup)
        assert any(cd == "cart_clear_yes" for _, cd in buttons)
        assert any(cd == "cart" for _, cd in buttons), "زر الإلغاء غائب"
        assert await cart_service.get_cart_details(uid), \
            "السلة مُسحت قبل التأكيد!"

        # التنفيذ: مسح + شاشة نهاية بأزرار:
        yes_cb = FakeCallback("cart_clear_yes", message=cb.message)
        await cart_mod.clear_cart_confirmed(yes_cb, user, state)
        assert yes_cb.answered, "توست نجاح التفريغ غائب"
        assert not (await cart_service.get_cart_details(uid)).items
        end_buttons = _buttons_of(yes_cb.message.edited[-1][1])
        assert any(cd.startswith("category:browse") for _, cd in end_buttons), \
            "زر تصفح المتجر غائب عن شاشة النهاية"
        assert (await state.get_data()).get("applied_coupon") is None, \
            "الكوبون لم يُمسح مع التفريغ"


# ═════════════════════════════════════════════════════════════════════════════
# 4.6/4.8/4.9 — checkout: lang + أقفال الاستثناء + أزرار النجاح + الترجمة
# ═════════════════════════════════════════════════════════════════════════════

class TestCheckoutHardening:

    async def test_double_click_shows_processing_not_internal_error(
            self, buyer, manual_product, monkeypatch, shared_redis):
        """معيار القبول: الضغط المزدوج على «إتمام الشراء» يعرض «قيد
        المعالجة» لا «خطأ داخلي» (إصلاح UnboundLocalError على lang)."""

        class _BusyGuard:
            """حارس مشغول — acquire يعيد False (ضغطة ثانية)."""

            async def acquire(self, **_kw):
                return False

            async def release(self, **_kw):
                return None

        import utils.idempotency as idem_mod
        monkeypatch.setattr(idem_mod, "get_idempotency_guard",
                            lambda: _BusyGuard())

        uid = await buyer(telegram_id=995)
        user = await _load_user(uid)

        state = make_state()
        cb = FakeCallback("cart_checkout")
        await cart_mod.cart_checkout(cb, user, state, FakeBot())

        assert cb.answered, "لم يُجب الزر بشيء"
        answered = cb.answered[0] or ""
        assert "قيد المعالجة" in answered, (
            f"الضغطة الثانية يجب أن ترى «قيد المعالجة»: {answered!r}")
        assert "خطأ داخلي" not in answered, (
            "الضغطة الثانية ما زالت ترى «خطأ داخلي» — UnboundLocalError حي")

    async def test_checkout_exception_releases_lock_for_retry(
            self, buyer, monkeypatch, shared_redis):
        """معيار القبول: استثناء أثناء checkout لا يحجب إعادة المحاولة —
        القفل يُحرَّر في except (نمط 552-563) فينجح acquire تالٍ فوراً."""
        from utils.idempotency import IdempotencyGuard
        import fakeredis.aioredis

        uid = await buyer(telegram_id=996)
        user = await _load_user(uid)

        guard = IdempotencyGuard(fakeredis.aioredis.FakeRedis())
        import utils.idempotency as idem_mod
        monkeypatch.setattr(idem_mod, "get_idempotency_guard",
                            lambda: guard)

        calls = {"n": 0}

        async def _boom(**_kw):
            calls["n"] += 1
            raise RuntimeError("cart service exploded")

        monkeypatch.setattr(cart_mod.order_service, "execute_cart_purchase",
                            _boom)

        state = make_state()
        cb = FakeCallback("cart_checkout")
        await cart_mod.cart_checkout(cb, user, state, FakeBot())

        assert calls["n"] == 1
        assert cb.answered and "خطأ داخلي أثناء إتمام" in (cb.answered[0] or "")
        # القفل حُرِّر — إعادة المحاولة متاحة فوراً (لا انتظار TTL 600 ث):
        assert await guard.acquire(order_id=0, user_id=user.telegram_id,
                                   action="cart_checkout") is True
        await guard.release(order_id=0, user_id=user.telegram_id,
                            action="cart_checkout")

        # إعادة المحاولة فعلاً تصل للخدمة:
        async def _fail_clean(**_kw):
            calls["n"] += 1
            return False, "منتهية"
        monkeypatch.setattr(cart_mod.order_service, "execute_cart_purchase",
                            _fail_clean)
        cb2 = FakeCallback("cart_checkout")
        await cart_mod.cart_checkout(cb2, user, state, FakeBot())
        assert calls["n"] == 2, "إعادة المحاولة محجوبة بعد الاستثناء"

    async def test_start_purchase_exception_releases_lock(
            self, buyer, manual_product, monkeypatch):
        """[4.9] استثناء داخل start_purchase يحرر قفل purchase_start
        (كان يبقى محتجزاً 600 ثانية)."""
        from utils.idempotency import IdempotencyGuard
        import fakeredis.aioredis
        from utils.callback_factories import ProductCallback

        uid = await buyer(telegram_id=997)
        pid, _cat = await manual_product()
        user = await _load_user(uid)

        guard = IdempotencyGuard(fakeredis.aioredis.FakeRedis())
        monkeypatch.setattr(ph, "get_idempotency_guard", lambda: guard)

        async def _boom(product_id):
            raise RuntimeError("catalog exploded")
        monkeypatch.setattr(ph.catalog_service, "get_product_details", _boom)

        state = make_state()
        cb = FakeCallback()
        await ph.start_purchase(
            cb, ProductCallback(action="buy_now", product_id=pid),
            state, user)

        # القفل حُرِّر في except — محاولة بدء جديدة تنجح فوراً:
        assert await guard.acquire(order_id=pid, user_id=user.telegram_id,
                                   action="purchase_start") is True

    async def test_checkout_success_has_orders_and_store_buttons(
            self, buyer, manual_product, monkeypatch, shared_redis):
        """[4.6] نجاح checkout → [📦 طلباتي] + [🛍 المتجر] بدل رسالة ميتة."""
        from services.cart_service import cart_service
        from services.notification_service import notification_service

        uid = await buyer(telegram_id=998)
        pid, _cat = await manual_product()
        user = await _load_user(uid)
        assert await cart_service.add_product_to_cart(uid, pid)

        async def _no_notify(*_a, **_kw):
            return None
        monkeypatch.setattr(notification_service, "log_to_channel", _no_notify)
        monkeypatch.setattr(notification_service, "notify_admins_new_order",
                            _no_notify)

        state = make_state()
        bot = FakeBot()
        cb = FakeCallback("cart_checkout")
        await cart_mod.cart_checkout(cb, user, state, bot)

        assert cb.message.edited, "شاشة النجاح لم تُعرض"
        buttons = _buttons_of(cb.message.edited[-1][1])
        assert any(cd == "main_menu:my_orders" for _, cd in buttons), \
            "زر [طلباتي] غائب عن نجاح checkout"
        assert any(cd.startswith("category:browse") for _, cd in buttons), \
            "زر [المتجر] غائب عن نجاح checkout"

    async def test_service_balance_failure_translated_without_balance_leak(
            self, buyer, manual_product):
        """[4.6/P-43] فشل الرصيد من execute_cart_purchase → نص مترجم من
        المفتاح ولا يكشف رصيد المستخدم في أي رقم."""
        from services.order_service import order_service
        from services.cart_service import cart_service
        from utils.translations import get_text

        uid = await buyer(telegram_id=999, balance_cents=10)
        pid, _cat = await manual_product()  # 2.50$ > رصيد 0.10$
        await _load_user(uid)
        await cart_service.add_product_to_cart(uid, pid)

        success, result = await order_service.execute_cart_purchase(
            user_id=uid, coupon_code=None)
        assert success is False
        expected = get_text("cart_fail_insufficient_balance", "ar")
        assert result == expected, "رسالة الرصيد ليست من المفتاح المترجم"
        # لا كشف رصيد: لا أرقام أرصدة في النص:
        assert "0.10" not in result and "2.50" not in result, \
            f"الرسالة تكشف أرقاماً مالية: {result!r}"

    async def test_service_provider_product_in_cart_translated(
            self, buyer, manual_product, provider_product):
        """[4.6] رفض سلة تحوي منتج مزود → مفتاح i18n (لا نص عربي خام
        مكرر عبر اللغات)."""
        from services.order_service import order_service
        from services.cart_service import cart_service
        from utils.translations import get_text

        uid = await buyer(telegram_id=1000)
        manual_pid, _ = await manual_product()
        provider_pid, _ = await provider_product()
        await _load_user(uid)
        await cart_service.add_product_to_cart(uid, manual_pid)
        await cart_service.add_product_to_cart(uid, provider_pid)

        success, result = await order_service.execute_cart_purchase(
            user_id=uid, coupon_code=None)
        assert success is False
        assert result == get_text("cart_fail_provider_product", "ar")

    async def test_coupon_race_raw_key_translated_in_purchase_screen(
            self, buyer, manual_product, monkeypatch, shared_redis):
        """معيار القبول: كوبون منتهٍ بسباق عند التأكيد النهائي → شاشة
        الفشل تعرض السبب مترجماً لا المفتاح الخام err_coupon_expired."""
        uid = await buyer(telegram_id=1001)
        pid, cat_id = await manual_product()
        user = await _load_user(uid)

        async def _race_expired(**_kw):
            return False, "err_coupon_expired", None
        monkeypatch.setattr(ph.order_service, "execute_purchase",
                            _race_expired)
        monkeypatch.setattr(ph, "get_idempotency_guard", lambda: None)

        state = make_state()
        await state.set_state(ph.PurchaseFSM.confirming_purchase)
        await state.update_data(product_id=pid, lang="ar",
                                category_id=cat_id, page=0)
        cb = FakeCallback("confirm_final_purchase")
        await ph.execute_purchase_handler(cb, state, user)

        text = _pairs(cb)[0][0]
        assert "err_coupon_expired" not in text, "المفتاح الخام ظهر للزبون"
        assert "منتهي الصلاحية" in text, "السبب المترجم غائب"

    async def test_coupon_race_raw_key_translated_in_cart_toast(
            self, buyer, monkeypatch, shared_redis):
        """نفس سباق الكوبون في مسار السلة: toast يعرض السبب المترجم."""
        uid = await buyer(telegram_id=1002)
        user = await _load_user(uid)

        async def _race_expired(**_kw):
            return False, "err_coupon_expired"
        monkeypatch.setattr(cart_mod.order_service,
                            "execute_cart_purchase", _race_expired)

        state = make_state()
        cb = FakeCallback("cart_checkout")
        await cart_mod.cart_checkout(cb, user, state, FakeBot())

        assert cb.answered, "توست الفشل غائب"
        answered = cb.answered[0] or ""
        assert "err_coupon_expired" not in answered
        assert "منتهي الصلاحية" in answered


# ═════════════════════════════════════════════════════════════════════════════
# 4.11 — الترجمة: لا نصوص صلبة ولا "ar" مثبتة
# ═════════════════════════════════════════════════════════════════════════════

class TestI18nHardening:

    def test_no_hardcoded_texts_in_purchase_handlers(self):
        """«قيد المعالجة» و«حسابك موقوف» لم يعودا نصين صلبين في
        الاستدعاءات — كلها عبر get_text (مفاتيح i18n بمرور lang الفعلي).
        (الظهور الوحيد المسموح: داخل تعليقات توثيقية.)"""
        src = (PROJECT_ROOT / "modules" / "orders" / "handlers"
               / "purchase_handlers.py").read_text(encoding="utf-8")
        code_only = "\n".join(
            line for line in src.splitlines()
            if not line.strip().startswith("#"))
        for pattern in ('answer("⏳', 'answer("⛔', 'answer(f"⛔',
                        '"⛔ حسابك موقوف', '"⏳ طلبك قيد المعالجة'):
            assert pattern not in code_only, f"نص صلب متبقٍ: {pattern!r}"

    def test_no_fixed_ar_lang_in_get_text_calls(self):
        """get_text(..., "ar") المثبتة في مسار الشراء صارت تمرر lang
        الفعلي (الاستثناءات تستعمل lang الآمنة المعرفة قبل try)."""
        src = (PROJECT_ROOT / "modules" / "orders" / "handlers"
               / "purchase_handlers.py").read_text(encoding="utf-8")
        offending = re.findall(r'get_text\(\s*"[^"]+"\s*,\s*"ar"\s*\)', src)
        assert not offending, f"استدعاءات lang مثبتة متبقية: {offending}"

    async def test_blocked_account_message_translated(self, buyer,
                                                      manual_product):
        """حساب موقوف أثناء خطوة المعرف → مفتاح purchase_account_blocked
        بلغة المستخدم الفعلية (EN زبون يرى إنجليزية)."""
        from database.manager import db_manager
        from database.models import User
        from utils.translations import get_text

        uid = await buyer(telegram_id=1003, language="en")
        pid, _cat = await manual_product()
        async with db_manager.get_session() as session:
            db_user = (await session.execute(
                select(User).where(User.telegram_id == uid))).scalar_one()
            db_user.is_blocked = True
            await session.commit()

        state = make_state()
        await state.set_state(ph.PurchaseFSM.waiting_for_player_id)
        await state.update_data(product_id=pid, lang="en")

        msg = FakeMessage(text="12345")
        await ph.handle_player_id_input(msg, state, db_user)

        assert msg.sent, "رسالة الحظر غائبة"
        assert msg.sent[0][0] == get_text("purchase_account_blocked", "en")

    def test_new_i18n_keys_exist_in_both_locales(self):
        """كل مفاتيح المرحلة 4 موجودة في ar وen معاً (parity)."""
        keys = [
            "purchase_btn_back_to_product", "purchase_continue_shopping",
            "purchase_btn_charge_balance", "purchase_account_blocked",
            "cart_btn_browse_store", "cart_btn_remove_coupon",
            "cart_coupon_removed", "cart_qty_min",
            "cart_clear_confirm_title", "cart_clear_confirm_btn",
            "cart_fail_provider_product", "cart_fail_product_inactive",
            "cart_fail_insufficient_balance", "cart_fail_daily_limit",
        ]
        for lang in ("ar", "en"):
            data = json.loads(
                (PROJECT_ROOT / "utils" / "locales" / f"{lang}.json")
                .read_text(encoding="utf-8"))
            missing = [k for k in keys if k not in data]
            assert not missing, f"{lang}.json ينقصه: {missing}"

    def test_service_raw_arabic_failure_strings_gone(self):
        """النصوص العربية الخام الأربعة (375/380/384/452 + توأمها 499
        والمتحدة النوع 408) لم تعد في execute_cart_purchase."""
        src = (PROJECT_ROOT / "services" / "order_creation_service.py") \
            .read_text(encoding="utf-8")
        for raw in ("السلة تحتوي على منتجات شحن تلقائي تُشترى",
                    "غير متاح حالياً — يرجى إزالته من السلة",
                    "نفذت الكمية المتوفرة من منتج:",
                    "رصيدك غير كافٍ. المطلوب:",
                    "لا يمكن إتمام الشراء: سلتك تحتوي"):
            assert raw not in src, f"نص خام متبقٍ في الخدمة: {raw!r}"

    def test_translate_if_key_helper_contract(self):
        """المساعد المشترك: مفتاح → مترجم؛ نص جاهز → كما هو؛ قالب بمعامل
        ناقص → بلا عنصر نائب خام."""
        from utils.translations import translate_if_key, get_text

        assert translate_if_key("err_coupon_expired", "ar") == get_text(
            "err_coupon_expired", "ar")
        assert translate_if_key("نص جاهز مترجم أصلاً", "ar") == "نص جاهز مترجم أصلاً"
        assert translate_if_key("", "ar") == ""
        # قالب بمعامل غير متاح — لا {amount} خام يصل الزبون:
        out = translate_if_key("err_coupon_min_amount", "ar")
        assert "{amount}" not in out
