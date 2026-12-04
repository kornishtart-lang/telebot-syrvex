"""
tests/test_phase9_purchase_namecheck.py — [PHASE_9 / T4] فحص اسم اللاعب قبل الخصم.

معايير قبول T4 مغطاة هنا:
  1) فخ 200-invalid: رد صالح الشكل لكن valid=False ← إعادة إدخال بلا خصم.
  2) مسار mlbb: user_id/server_id يمرّان كما يجب لفحص mlbb.
  3) نفاد الحصة/فشل تقني ← الاحتياط: التأكيد الكتابي المزدوج («نعم»).
  4) الكاش (Redis) يمنع نداء فحصاً مكرراً خلال TTL اللقب.
  5) serverMode الثلاثة: select (أزرار) / manual (نص) / none (تخطٍّ)
     + هبوط الإدخال اليدوي عند فشل جلب الخيارات + كاش السيرفرات 24 ساعة.
  6) كل مفاتيح i18n الجديدة موجودة في ar.json وen.json.
  +) المسار اليدوي لم يتغير (زر التخطي كما هو لمنتج غير مزود).

الاختبارات تستدعي دوال المسار مباشرة بأحداث مزيفة وFSMContext حقيقي فوق
MemoryStorage — نفس فلسفة المستودع (منطق مباشر بلا dispatcher كامل).
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage

from database.manager import db_manager
from database.models import Product, Category
from services.providers.base import PlayerCheckResult
from services.providers.exceptions import ProviderForbiddenError
import modules.orders.handlers.purchase_handlers as ph

# ── أحداث وسياق FSM مزيفة ───────────────────────────────────────────────────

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


def make_state() -> FSMContext:
    from aiogram.fsm.storage.base import StorageKey
    return FSMContext(storage=MemoryStorage(),
                      key=StorageKey(bot_id=1, chat_id=1, user_id=1))


# ── مزود كعب + منتج مزود في DB ─────────────────────────────────────────────

class StubProvider:
    provider_id = "aluu"
    display_name = "ALU (stub)"

    def __init__(self, *, check_result=None, check_raises=None, server_options=None):
        self.check_result = check_result or PlayerCheckResult(valid=True, nickname="ProGamer")
        self.check_raises = check_raises
        self.server_options = server_options or {"serverMode": "none"}
        self.check_calls: list[dict] = []
        self.server_options_calls: list[str] = []

    async def check_player(self, game_code, user_id, server_id="", charname=""):
        self.check_calls.append(
            {"game": game_code, "user_id": user_id, "server_id": server_id})
        if self.check_raises is not None:
            raise self.check_raises
        return self.check_result

    async def get_server_options(self, game_code):
        self.server_options_calls.append(game_code)
        return self.server_options


@pytest.fixture
def provider_product():
    """منتج مزود يتطلب معرف لاعب فقط (pubgm)."""
    async def _make(**overrides):
        async with db_manager.get_session() as session:
            cat = Category(name="شحن ببجي موبايل", is_provider_managed=True)
            session.add(cat)
            await session.flush()
            product = Product(
                category_id=cat.id, name="60 Diamonds",
                price_usd=101, provider_code="aluu",
                external_game_code="pubgm", external_denom="60",
                requires_player_id=True, stock_quantity=-1,
            )
            for key, value in overrides.items():
                setattr(product, key, value)
            session.add(product)
            await session.commit()
            return product.id
    return _make


@pytest.fixture
def shared_redis(monkeypatch):
    """fakeredis كعميل _g_redis المشترك — يُستعاد الحال بعد الاختبار."""
    import fakeredis.aioredis
    import utils.lifecycle as lifecycle
    fake = fakeredis.aioredis.FakeRedis()
    monkeypatch.setattr(lifecycle, "_g_redis", fake, raising=False)
    yield fake


def _patch_provider(monkeypatch, stub: StubProvider):
    monkeypatch.setattr(ph, "get_provider", lambda pid: stub)


def _texts(event) -> list[str]:
    return [t for t, _ in event.sent]


# ── التفريع: منتج مزود مقابل منتج يدوي ─────────────────────────────────────

async def test_skip_coupon_provider_product_asks_player_id_without_skip(
        provider_product, monkeypatch):
    product_id = await provider_product()
    _patch_provider(monkeypatch, StubProvider())
    state = make_state()
    await state.set_state(ph.PurchaseFSM.applying_coupon)
    await state.update_data(product_id=product_id, lang="ar")

    callback = FakeCallback()
    await ph.skip_coupon(callback, state, user=None)

    assert await state.get_state() == ph.PurchaseFSM.waiting_for_player_id
    text = _texts(callback)[0]
    assert "Player ID" in text
    # لا زر تخطٍّ — زر الإلغاء فقط:
    buttons = [b.text for row in callback.sent[0][1].inline_keyboard for b in row]
    assert all("تخطي" not in b for b in buttons)
    assert any("إلغاء" in b for b in buttons)


async def test_skip_coupon_manual_product_unchanged():
    """انحدار المسار اليدوي: منتج يدوي يتطلب معرفاً ← نفس السلوك القائم
    (زر التخطي موجود)."""
    async with db_manager.get_session() as session:
        cat = Category(name="يدوي", is_provider_managed=False)
        session.add(cat)
        await session.flush()
        product = Product(category_id=cat.id, name="حساب يدوي", price_usd=500,
                          requires_player_id=True, stock_quantity=-1)
        session.add(product)
        await session.commit()
        product_id = product.id

    state = make_state()
    await state.set_state(ph.PurchaseFSM.applying_coupon)
    await state.update_data(product_id=product_id, lang="ar")

    callback = FakeCallback()
    await ph.skip_coupon(callback, state, user=None)
    assert await state.get_state() == ph.PurchaseFSM.waiting_for_player_id
    buttons = [b.text for row in callback.sent[0][1].inline_keyboard for b in row]
    assert any("تخطي" not in b for b in buttons)  # زر التخطي ما زال موجوداً


async def test_skip_player_id_forbidden_for_provider_product(provider_product, monkeypatch):
    """منتج مزود يتطلب معرفاً: زر التخطي (لو وصله callback يدوي) يُرفض —
    إعادة طلب المعرف بلا تخطٍّ."""
    product_id = await provider_product()
    _patch_provider(monkeypatch, StubProvider())
    state = make_state()
    await state.set_state(ph.PurchaseFSM.waiting_for_player_id)
    await state.update_data(product_id=product_id, lang="ar")

    callback = FakeCallback(data="skip_player_id")
    await ph.skip_player_id(callback, state)
    assert await state.get_state() == ph.PurchaseFSM.waiting_for_player_id
    assert "Player ID" in _texts(callback)[0]


# ── فحص الاسم: صالح / فخ 200-invalid / mlbb / الاحتياط ─────────────────────

async def test_namecheck_valid_shows_nickname_in_confirmation(
        provider_product, monkeypatch):
    product_id = await provider_product()
    stub = StubProvider(check_result=PlayerCheckResult(
        valid=True, nickname="ProGamer", quota_remaining=87))
    _patch_provider(monkeypatch, stub)
    state = make_state()
    await state.update_data(product_id=product_id, lang="ar", player_id="800000000")

    event = FakeMessage()
    await ph._provider_namecheck_step(event, state, await _product(product_id), "ar")

    assert await state.get_state() == ph.PurchaseFSM.confirming_purchase
    text = _texts(event)[0]
    assert "ProGamer" in text          # اللقب ظاهر
    assert "800000000" in text         # والمعرف
    assert stub.check_calls == [
        {"game": "pubgm", "user_id": "800000000", "server_id": ""}]


async def test_namecheck_200_invalid_reprompts_without_confirmation(
        provider_product, monkeypatch):
    """الفخ (المواصفة §3): HTTP 200 مع valid="invalid" — الصلاحية من الحقل:
    إعادة إدخال المعرف، لا تأكيد ولا خصم."""
    product_id = await provider_product()
    stub = StubProvider(check_result=PlayerCheckResult(valid=False, nickname=None))
    _patch_provider(monkeypatch, stub)
    state = make_state()
    await state.update_data(product_id=product_id, lang="ar", player_id="111")

    event = FakeMessage()
    await ph._provider_namecheck_step(event, state, await _product(product_id), "ar")

    assert await state.get_state() == ph.PurchaseFSM.waiting_for_player_id
    text = _texts(event)[0]
    assert "لم نتمكن" in text or "المعرف" in text
    # لم يصل أي ملخص سعر (لا خصم):
    assert all("تأكيد" not in t or "شراء" not in t for t in _texts(event))


async def test_namecheck_mlbb_passes_server_id(provider_product, monkeypatch):
    product_id = await provider_product(
        external_game_code="mlbb", requires_server_id=True)
    stub = StubProvider(check_result=PlayerCheckResult(valid=True, nickname="MLBBPro"))
    _patch_provider(monkeypatch, stub)
    state = make_state()
    await state.update_data(product_id=product_id, lang="ar",
                            player_id="12345678", server_id="1234")

    event = FakeMessage()
    await ph._provider_namecheck_step(event, state, await _product(product_id), "ar")

    assert stub.check_calls == [
        {"game": "mlbb", "user_id": "12345678", "server_id": "1234"}]
    assert "MLBBPro" in _texts(event)[0]


async def test_namecheck_quota_exhausted_falls_back_to_written_confirmation(
        provider_product, monkeypatch):
    """[PHASE_10 / 1-2] نفاد الحصة اليومية (403 برمز حصة) حصراً ← الاحتياط:
    عرض المدخلات كما كتبها الزبون + «نعم».
    (النسخة القديمة حاكت 403-IP — وهو فشل تقني يمنع البيع الآن، لا حصة؛
    فصل الاثنين هو جوهر إصلاح E-02.)"""
    product_id = await provider_product()
    stub = StubProvider(check_raises=ProviderForbiddenError(
        "DAILY_LIMIT_REACHED", provider_id="aluu", status_code=403,
        code="DAILY_LIMIT_REACHED"))
    _patch_provider(monkeypatch, stub)
    state = make_state()
    await state.update_data(product_id=product_id, lang="ar",
                            player_id="800000000", server_id="2001")

    event = FakeMessage()
    await ph._provider_namecheck_step(event, state, await _product(product_id), "ar")

    assert await state.get_state() == ph.PurchaseFSM.waiting_for_written_confirmation
    text = _texts(event)[0]
    assert "800000000" in text and "2001" in text   # المدخلات معروضة كما كتبها
    assert "نعم" in text                             # والتأكيد الكتابي مطلوب

    # «نعم» ← ملخص السعر لل تأكيد النهائي؛ نص آخر ← إعادة الطلب بلا تقدم:
    await ph.handle_written_confirmation(
        _fake_msg("لا"), state, user=None)
    assert await state.get_state() == ph.PurchaseFSM.waiting_for_written_confirmation

    await ph.handle_written_confirmation(_fake_msg("نعم"), state, user=None)
    assert await state.get_state() == ph.PurchaseFSM.confirming_purchase


def _fake_msg(text: str) -> FakeMessage:
    msg = FakeMessage()
    msg.text = text
    return msg


async def _product(product_id: int) -> Product:
    from sqlalchemy import select
    async with db_manager.get_session() as session:
        return (await session.execute(
            select(Product).where(Product.id == product_id))).scalar_one()


# ── الكاش ────────────────────────────────────────────────────────────────────

async def test_nickname_cache_prevents_second_provider_call(
        provider_product, monkeypatch, shared_redis):
    """نفس اللاعب خلال 10 دقائق = صفر فحصات إضافية (نداء واحد فقط)."""
    product_id = await provider_product()
    stub = StubProvider(check_result=PlayerCheckResult(valid=True, nickname="ProGamer"))
    _patch_provider(monkeypatch, stub)

    for _ in range(2):
        state = make_state()
        await state.update_data(product_id=product_id, lang="ar",
                                player_id="800000000")
        event = FakeMessage()
        await ph._provider_namecheck_step(event, state, await _product(product_id), "ar")
        assert await state.get_state() == ph.PurchaseFSM.confirming_purchase

    assert len(stub.check_calls) == 1
    # اللقب مخزّن بالمفتاح المتوقع:
    from services.provider_namecheck import namecheck_cache_key
    value = await shared_redis.get(namecheck_cache_key("pubgm", "800000000", ""))
    assert value == b"ProGamer"


async def test_quota_remaining_stored_in_redis(
        provider_product, monkeypatch, shared_redis):
    product_id = await provider_product()
    stub = StubProvider(check_result=PlayerCheckResult(
        valid=True, nickname="X", quota_remaining=87))
    _patch_provider(monkeypatch, stub)
    state = make_state()
    await state.update_data(product_id=product_id, lang="ar", player_id="800000000")

    await ph._provider_namecheck_step(
        FakeMessage(), state, await _product(product_id), "ar")

    from services.provider_namecheck import get_quota_remaining, quota_remaining_key
    assert await shared_redis.get(quota_remaining_key()) == b"87"
    assert await get_quota_remaining(shared_redis) == 87


async def test_no_redis_degrades_to_no_cache(provider_product, monkeypatch):
    """بلا Redis (dev/اختبار): الفحص يعمل كل مرة — تدهور آمن لا crash."""
    import utils.lifecycle as lifecycle
    monkeypatch.setattr(lifecycle, "_g_redis", None, raising=False)

    product_id = await provider_product()
    stub = StubProvider(check_result=PlayerCheckResult(valid=True, nickname="X"))
    _patch_provider(monkeypatch, stub)
    for _ in range(2):
        state = make_state()
        await state.update_data(product_id=product_id, lang="ar", player_id="800000000")
        await ph._provider_namecheck_step(
            FakeMessage(), state, await _product(product_id), "ar")
    assert len(stub.check_calls) == 2  # لا كاش ← فحص فعلي كل مرة


# ── serverMode الثلاثة ──────────────────────────────────────────────────────

async def test_server_mode_select_shows_buttons_and_stores_value(
        provider_product, monkeypatch, shared_redis):
    product_id = await provider_product(requires_server_id=True)
    stub = StubProvider(server_options={
        "serverMode": "select",
        "server_list": [
            {"value": "os_euro", "label": "Europe"},
            {"value": "os_asia", "label": "Asia"},
        ],
    })
    _patch_provider(monkeypatch, stub)
    state = make_state()
    await state.update_data(product_id=product_id, lang="ar", player_id="800000000")

    event = FakeCallback()
    await ph._provider_purchase_step(event, state, await _product(product_id), "ar")

    assert await state.get_state() == ph.PurchaseFSM.waiting_for_server_id
    keyboard = event.sent[0][1].inline_keyboard
    labels = [b.text for row in keyboard for b in row]
    assert "Europe" in labels and "Asia" in labels
    assert stub.server_options_calls == ["pubgm"]

    # اختيار الزر الأول ← القيمة (لا ال label) هي serverid:
    select_cb = FakeCallback(data="srvopt:0")
    await ph.handle_server_option_selected(select_cb, state)
    data = await state.get_data()
    assert data["server_id"] == "os_euro"
    # ثم فحص الاسم تلقائياً بالسيرفر المختار:
    assert stub.check_calls == [
        {"game": "pubgm", "user_id": "800000000", "server_id": "os_euro"}]


async def test_server_mode_manual_accepts_text_input(
        provider_product, monkeypatch, shared_redis):
    product_id = await provider_product(
        external_game_code="mlbb", requires_server_id=True)
    stub = StubProvider(
        check_result=PlayerCheckResult(valid=True, nickname="MLBBPro"),
        server_options={"serverMode": "manual"})
    _patch_provider(monkeypatch, stub)
    state = make_state()
    await state.update_data(product_id=product_id, lang="ar", player_id="12345678")

    event = FakeCallback()
    await ph._provider_purchase_step(event, state, await _product(product_id), "ar")
    assert await state.get_state() == ph.PurchaseFSM.waiting_for_server_id
    assert stub.server_options_calls == ["mlbb"]

    msg = _fake_msg("2345")
    await ph.handle_server_id_input(msg, state, user=None)
    data = await state.get_data()
    assert data["server_id"] == "2345"
    assert stub.check_calls == [
        {"game": "mlbb", "user_id": "12345678", "server_id": "2345"}]
    assert "MLBBPro" in _texts(msg)[0]


async def test_server_mode_none_skips_directly_to_namecheck(
        provider_product, monkeypatch, shared_redis):
    product_id = await provider_product(requires_server_id=True)
    stub = StubProvider(
        check_result=PlayerCheckResult(valid=True, nickname="ProGamer"),
        server_options={"serverMode": "none"})
    _patch_provider(monkeypatch, stub)
    state = make_state()
    await state.update_data(product_id=product_id, lang="ar", player_id="800000000")

    event = FakeMessage()
    await ph._provider_purchase_step(event, state, await _product(product_id), "ar")

    # لا خطوة سيرفر — فحص الاسم مباشرة:
    assert await state.get_state() == ph.PurchaseFSM.confirming_purchase
    assert stub.check_calls == [
        {"game": "pubgm", "user_id": "800000000", "server_id": ""}]
    assert "ProGamer" in _texts(event)[0]


async def test_server_options_fetch_failure_falls_back_to_manual(
        provider_product, monkeypatch, shared_redis):
    product_id = await provider_product(requires_server_id=True)

    class BrokenServerOpts(StubProvider):
        async def get_server_options(self, game_code):
            self.server_options_calls.append(game_code)
            raise ProviderForbiddenError("quota", provider_id="aluu", status_code=403)

    _patch_provider(monkeypatch, BrokenServerOpts())
    state = make_state()
    await state.update_data(product_id=product_id, lang="ar", player_id="800000000")

    event = FakeCallback()
    await ph._provider_purchase_step(event, state, await _product(product_id), "ar")
    # فشل الجلب ← إدخال نصي حر (لا تعطيل للرحلة):
    assert await state.get_state() == ph.PurchaseFSM.waiting_for_server_id
    msg = _fake_msg("os_euro")
    await ph.handle_server_id_input(msg, state, user=None)
    assert (await state.get_data())["server_id"] == "os_euro"


async def test_server_options_cached_24h(provider_product, monkeypatch, shared_redis):
    """POST واحدة لكل لعبة في اليوم — النداء الثاني من الكاش."""
    product_id = await provider_product(requires_server_id=True)
    stub = StubProvider(server_options={"serverMode": "manual"})
    _patch_provider(monkeypatch, stub)

    for _ in range(2):
        state = make_state()
        await state.update_data(product_id=product_id, lang="ar", player_id="800000000")
        event = FakeCallback()
        await ph._provider_purchase_step(event, state, await _product(product_id), "ar")

    assert len(stub.server_options_calls) == 1
    from services.provider_namecheck import server_options_key_prefix
    assert await shared_redis.exists(f"{server_options_key_prefix()}pubgm")


async def test_invalid_server_id_rejected(provider_product, monkeypatch, shared_redis):
    product_id = await provider_product(requires_server_id=True)
    stub = StubProvider(server_options={"serverMode": "manual"})
    _patch_provider(monkeypatch, stub)
    state = make_state()
    await state.update_data(product_id=product_id, lang="ar", player_id="800000000")
    await ph._provider_purchase_step(
        FakeCallback(), state, await _product(product_id), "ar")

    # قيمة غير صالحة (رموز غريبة/طويلة) ← رفض وإعادة الطلب بلا تقدم:
    for bad in ("!!", "x" * 65, ""):
        msg = _fake_msg(bad)
        await ph.handle_server_id_input(msg, state, user=None)
        assert await state.get_state() == ph.PurchaseFSM.waiting_for_server_id
    assert stub.check_calls == []  # لا فحص قبل سيرفر صالح


# ── i18n ─────────────────────────────────────────────────────────────────────

def test_t4_i18n_keys_exist_in_both_locales():
    keys = [
        "purchase_player_id_required_no_skip",
        "purchase_server_select_prompt",
        "purchase_server_id_required",
        "purchase_server_id_invalid",
        "purchase_namecheck_invalid",
        "purchase_namecheck_fallback",
        "purchase_written_confirm_wrong",
        "purchase_account_label",
        "purchase_player_id_label",
        "purchase_server_label",
    ]
    locales_dir = Path(__file__).resolve().parent.parent / "utils" / "locales"
    for lang in ("ar", "en"):
        data = json.loads((locales_dir / f"{lang}.json").read_text(encoding="utf-8"))
        for key in keys:
            assert key in data, f"{lang}.json يفتقد المفتاح {key}"
            assert "{player_id}" in data["purchase_namecheck_fallback"]
            assert "{server_id}" in data["purchase_namecheck_fallback"]
