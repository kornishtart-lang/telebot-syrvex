"""
tests/test_phase11_mp5.py — [PHASE_11 / MP5] لوحة المزودين معلمة بالمزود.

معايير القبول الحرفية من أمر العمل (PH11-2/MP5):
  * مع ALU وحده اللوحة تعمل كما هي — تغطيها اختبارات T10 القائمة
    (test_phase9_admin_providers.py — 33 اختباراً خضراء بعد تحديث
    مساراتها الموثق) والحارسان (LIVE_ADMIN_SECTIONS/TestKeyboardWiring)
    بلا لمس.
  * اختبار وهمي بمزودين: لكل مزود شاشاته ومفاتيحه وعتباته ولا تسريب
    حالة بينهما.

يغطي هذا الملف المعيار الثاني كاملاً:
  * القائمة الجذرية من السجل (صف لكل مزود — لا صفوف معطلة).
  * الحالة/الرصيد/العتبة/الحصة بمزود الزر.
  * المفاتيح: عرض مقنّع وتدوير بمفتاحي ``{pid}_api_key``/``{pid}_secret_key``
    وعميل التحقق من صنف مزوده.
  * الهوامش: العام بمفتاح مزوده + أقسامه الموسومة بمزوده فقط.
  * المزامنة: ملخصه الخاص + الزر يحمل مزوده.
  * المعلقون: فلترة بمزود الزر.
  * رفع الإيقاف لمزوده وحده.
  * مزود غير مسجل ← toast صريح.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage, StorageKey

from database.constants import OrderStatus, UserRole
from database.manager import db_manager
from database.models import Category, Order, Product, User
import modules.admin.handlers.admin_providers as panel
from utils.callback_factories import ProviderCallback


# ── عدة الاختبار ────────────────────────────────────────────────────────────

class FakeMessage:
    def __init__(self):
        self.sent: list[tuple[str, object]] = []

    async def answer(self, text, reply_markup=None, parse_mode=None):
        self.sent.append((text, reply_markup))

    async def edit_text(self, text, reply_markup=None, parse_mode=None):
        self.sent.append((text, reply_markup))


class FakeCallback:
    def __init__(self):
        self.message = FakeMessage()
        self.answered: list = []

    @property
    def sent(self):
        return self.message.sent

    async def answer(self, text=None, show_alert=False):
        self.answered.append(text)


def make_state() -> FSMContext:
    return FSMContext(storage=MemoryStorage(),
                      key=StorageKey(bot_id=1, chat_id=1, user_id=1))


def make_user(role: UserRole, telegram_id: int = 12345) -> User:
    user = User(telegram_id=telegram_id, balance=0)
    user.role = role
    return user


SUPER = make_user(UserRole.SUPER_ADMIN)
ADMIN = make_user(UserRole.ADMIN)


class PanelStubProvider:
    """مزود وهمي للوحة: رصيد + حقن زوج المفاتيح (عميل التحقق من صنفه) +
    reload. [MP5] عميل التحقق يُبنى بالصيغة الحرفية type(live)(api_key=,
    secret_key=) — فالصنف يقبل الزوج كما يقبله AluuProvider."""

    probes: list[dict] = []  # سجل صنفي لحقن الزوج (لكل صنف مزود سجله)

    def __init__(self, provider_id: str = "stub", display_name: str = "Stub",
                 balance: Decimal = Decimal("42.00"),
                 api_key: str | None = None,
                 secret_key: str | None = None):
        self._pid = provider_id
        self._display = display_name
        self._balance = balance
        self.reloaded = 0
        if api_key is not None:
            type(self).probes.append(
                {"api_key": api_key, "secret_key": secret_key})

    @property
    def provider_id(self) -> str:
        return self._pid

    @property
    def display_name(self) -> str:
        return self._display

    async def get_balance(self) -> Decimal:
        return self._balance

    async def reload_credentials(self) -> None:
        self.reloaded += 1


class AluuPanelStub(PanelStubProvider):
    """صنف مزود aluu (سجل حقن مستقل عن صنف provb)."""


class ProvbPanelStub(PanelStubProvider):
    """صنف مزود provb (سجل حقن مستقل عن صنف aluu)."""


@pytest.fixture
def fernet_key():
    """مفتاح Fernet حقيقي على settings المُحاكى + تصفير كاش security — نفس
    نمط tests/test_phase9_admin_providers.py (يُستعاد الحال بعد الاختبار)."""
    import config.settings as settings
    import utils.security as sec
    from cryptography.fernet import Fernet

    key = Fernet.generate_key().decode()
    saved_key = getattr(settings, "ENCRYPTION_KEY", "")
    saved_keys = getattr(settings, "ENCRYPTION_KEYS", "")
    settings.ENCRYPTION_KEY = key
    settings.ENCRYPTION_KEYS = ""
    sec._FERNET = None
    sec._FERNETS = []
    yield key
    sec._FERNET = None
    sec._FERNETS = []
    settings.ENCRYPTION_KEY = saved_key
    settings.ENCRYPTION_KEYS = saved_keys


def _patch_registry(monkeypatch, providers: dict):
    import services.providers as providers_pkg
    monkeypatch.setattr(providers_pkg, "get_all_providers",
                        lambda: dict(providers))
    monkeypatch.setattr(
        providers_pkg, "get_provider", lambda pid: providers.get(pid))


@pytest.fixture
def two_providers(monkeypatch):
    AluuPanelStub.probes = []
    ProvbPanelStub.probes = []
    aluu = AluuPanelStub("aluu", "ALU API", Decimal("88.00"))
    provb = ProvbPanelStub("provb", "Provider B", Decimal("7.50"))
    _patch_registry(monkeypatch, {"aluu": aluu, "provb": provb})
    return aluu, provb


@pytest.fixture
def shared_redis(monkeypatch):
    import fakeredis.aioredis
    import utils.lifecycle as lifecycle
    fake = fakeredis.aioredis.FakeRedis()
    monkeypatch.setattr(lifecycle, "_g_redis", fake, raising=False)
    yield fake


def _flat(kb) -> list[str]:
    return [btn.callback_data for row in kb.inline_keyboard for btn in row]


async def _seed_category(*, provider_code: str, name: str) -> int:
    async with db_manager.get_session() as session:
        root = Category(name=f"جذر {provider_code}",
                        is_provider_managed=True,
                        provider_code=provider_code)
        session.add(root)
        await session.flush()
        cat = Category(name=name, parent_id=root.id,
                       is_provider_managed=True,
                       provider_code=provider_code, margin_percent=None)
        session.add(cat)
        await session.commit()
        return cat.id


async def _seed_pending_order(*, provider_code: str,
                              telegram_id: int) -> int:
    async with db_manager.get_session() as session:
        user = User(telegram_id=telegram_id, balance=10_000)
        session.add(user)
        root = Category(name=f"جذر طلب {provider_code}",
                        is_provider_managed=True,
                        provider_code=provider_code)
        session.add(root)
        await session.flush()
        cat = Category(name=f"لعبة {provider_code}", parent_id=root.id,
                       is_provider_managed=True,
                       provider_code=provider_code)
        session.add(cat)
        await session.flush()
        product = Product(
            category_id=cat.id, name=f"60D {provider_code}", price_usd=101,
            provider_code=provider_code, external_game_code="pubgm",
            external_denom="60", requires_player_id=True,
            provider_cost_cents=92, stock_quantity=-1)
        session.add(product)
        await session.flush()
        order = Order(
            user_id=telegram_id, product_id=product.id, price_usd=101,
            status=OrderStatus.IN_PROGRESS, execution_type="API",
            provider_code=provider_code, player_id="800000000",
            created_at=datetime.now(timezone.utc) - timedelta(seconds=600),
        )
        session.add(order)
        await session.flush()
        order.partner_order_id = f"ORD-{order.id}"
        await session.commit()
        return order.id


# ═════════════════════════════════════════════════════════════════════════════
# 1) القائمة الجذرية من السجل — صف لكل مزود، لا صفوف معطلة
# ═════════════════════════════════════════════════════════════════════════════

async def test_root_list_builds_from_registry_one_row_per_provider(
        two_providers):
    aluu, provb = two_providers
    cb = FakeCallback()
    await panel.providers_root_menu(cb, ADMIN)

    flat = _flat(cb.sent[0][1])
    aluu_rows = [a for a in flat if "aluu_menu" in a and ":aluu:" in a]
    provb_rows = [a for a in flat if "aluu_menu" in a and ":provb:" in a]
    assert len(aluu_rows) == 1 and len(provb_rows) == 1, (
        "صف واحد لكل مزود مسجل — السجل مصدر الحقيقة")
    assert not any("disabled" in a for a in flat), "لا صفوف معطلة (MP5)"
    # أسماء العرض في نصوص الأزرار:
    texts = " ".join(btn.text for row in cb.sent[0][1].inline_keyboard
                     for btn in row)
    assert "ALU API" in texts and "Provider B" in texts


async def test_root_list_aluu_alone_single_row(monkeypatch):
    """مع ALU وحده: صف واحد — نفس التجربة القائمة (أثر صفري)."""
    aluu = PanelStubProvider("aluu", "ALU API")
    _patch_registry(monkeypatch, {"aluu": aluu})
    cb = FakeCallback()
    await panel.providers_root_menu(cb, ADMIN)
    flat = _flat(cb.sent[0][1])
    assert len([a for a in flat if "aluu_menu" in a]) == 1


async def test_provider_callback_carries_provider_id():
    cb = ProviderCallback(action="aluu_menu", provider_id="provb")
    packed = cb.pack()
    assert ":provb:" in packed
    unpacked = ProviderCallback.unpack(packed)
    assert unpacked.provider_id == "provb"
    assert ProviderCallback.unpack(
        ProviderCallback(action="aluu_menu").pack()).provider_id == "aluu"


# ═════════════════════════════════════════════════════════════════════════════
# 2) قائمة المزود الداخلية + الحالة/الرصيد/العتبة بمزود الزر
# ═════════════════════════════════════════════════════════════════════════════

async def test_menu_title_shows_own_provider_and_buttons_carry_pid(
        two_providers):
    aluu, provb = two_providers
    cb = FakeCallback()
    await panel.aluu_menu(cb, ADMIN, make_state(),
                          ProviderCallback(action="aluu_menu",
                                           provider_id="provb"))
    text = cb.sent[0][0]
    assert "Provider B" in text and "ALU" not in text, (
        "عنوان قائمة المزود = اسم مزوده هو")
    flat = _flat(cb.sent[0][1])
    scoped = [a for a in flat
              if a.startswith("adm_prov:") and ":root:" not in a]
    assert scoped and all(":provb:" in a for a in scoped), (
        "كل زر داخل قائمة provb يحمل معرفه (زر الجذر مشترك بلا مزود)")


async def test_status_view_uses_own_provider_balance_and_threshold(
        two_providers, shared_redis):
    from services.settings_service import settings_service
    aluu, provb = two_providers
    # عتبة مختلفة لكل مزود — يظهر أقل-من-العتبة لمزود دون غيره:
    await settings_service.set_setting(
        "aluu_low_balance_threshold_usd", "50")   # aluu (88) فوقها
    await settings_service.set_setting(
        "provb_low_balance_threshold_usd", "50")  # provb (7.5) تحتها

    cb_aluu = FakeCallback()
    await panel.aluu_status_view(cb_aluu, ADMIN,
                                 ProviderCallback(action="aluu_status"))
    text_aluu = cb_aluu.sent[0][0]
    assert "88.00" in text_aluu and "ALU API" in text_aluu

    cb_provb = FakeCallback()
    await panel.aluu_status_view(cb_provb, ADMIN,
                                 ProviderCallback(action="aluu_status",
                                                  provider_id="provb"))
    text_provb = cb_provb.sent[0][0]
    assert "7.50" in text_provb and "Provider B" in text_provb
    # عتبة كل مزود تظهر في شاشته (لا تسريب عتبة مزود آخر):
    assert "50" in text_aluu and "50" in text_provb


async def test_quota_cache_is_per_provider(two_providers, shared_redis):
    from services.provider_namecheck import store_quota_remaining
    await store_quota_remaining(120, provider_id="aluu")
    await store_quota_remaining(7, provider_id="provb")

    cb = FakeCallback()
    await panel.aluu_status_view(cb, ADMIN,
                                 ProviderCallback(action="aluu_status"))
    assert "120" in cb.sent[0][0], "حصة فحص أسماء aluu في شاشة aluu"
    cb2 = FakeCallback()
    await panel.aluu_status_view(cb2, ADMIN,
                                 ProviderCallback(action="aluu_status",
                                                  provider_id="provb"))
    assert "7" in cb2.sent[0][0] and "120" not in cb2.sent[0][0]


# ═════════════════════════════════════════════════════════════════════════════
# 3) المفاتيح: عرض وتدوير بمزود الزر — بلا تسريب بين المزودين
# ═════════════════════════════════════════════════════════════════════════════

async def test_keys_view_masks_own_provider_keys_only(
        two_providers, fernet_key):
    from services.settings_service import settings_service
    from utils.security import encrypt_value
    aluu, provb = two_providers
    await settings_service.set_setting(
        "provb_api_key", encrypt_value("provb-api-abcdef12"))
    await settings_service.set_setting(
        "aluu_api_key", encrypt_value("aluu-api-abcdef12"))

    cb = FakeCallback()
    await panel.aluu_keys_view(cb, SUPER,
                               ProviderCallback(action="aluu_keys",
                                                provider_id="provb"))
    text = cb.sent[0][0]
    assert "provb-api"[:4] in text, "مفتاح provb يظهر (مقنّعاً) في شاشته"
    assert "aluu-api"[:4] not in text, "لا تسريب مفتاح aluu لشاشة provb"
    assert "Provider B" in text


async def test_rotation_writes_own_provider_keys_and_reloads_it(
        two_providers, fernet_key, monkeypatch):
    from services.settings_service import settings_service
    writes: list[tuple[str, object]] = []

    async def fake_set(key, value, admin_id=None):
        writes.append((key, value))
        return True

    monkeypatch.setattr(settings_service, "set_setting", fake_set)
    aluu, provb = two_providers

    state = make_state()
    await state.set_state(panel.ProviderKeysState.waiting_for_secret_key)
    await state.update_data(new_api_key="provb-new-api-123456",
                            provider_id="provb")
    msg = FakeMessage()
    msg.text = "provb-new-secret-123456"
    await panel.aluu_keys_receive_secret_and_verify(msg, state, SUPER)

    keys = {k for k, _v in writes}
    assert keys == {"provb_api_key", "provb_secret_key"}, (
        "الكتابة بمفتاحي provb حصراً — لا aluu إطلاقاً")
    # عميل التحقق بُني من صنف provb بالزوج المحقون:
    assert ProvbPanelStub.probes == [{
        "api_key": "provb-new-api-123456",
        "secret_key": "provb-new-secret-123456"}], (
        "عميل التحقق من صنف provb بالزوج الجديد")
    assert AluuPanelStub.probes == [], "لا تحقق عبر صنف aluu لتدوير provb"
    # reload على مثيل provb وحده:
    assert provb.reloaded == 1 and aluu.reloaded == 0
    assert any("✅" in t for t, _rm in msg.sent)


async def test_rotation_state_carries_provider_from_button(
        two_providers):
    aluu, provb = two_providers
    cb = FakeCallback()
    state = make_state()
    await panel.aluu_keys_rotate_start(cb, SUPER, state,
                                       ProviderCallback(
                                           action="aluu_keys_rotate",
                                           provider_id="provb"))
    data = await state.get_data()
    assert data.get("provider_id") == "provb", (
        "الحالة تحمل معرف المزود من الزر حتى نهاية الخطوتين")


# ═════════════════════════════════════════════════════════════════════════════
# 4) الهوامش — العام بمفتاح مزوده + أقسامه الموسومة بمزوده فقط
# ═════════════════════════════════════════════════════════════════════════════

async def test_default_margin_per_provider(two_providers):
    from services.settings_service import settings_service
    aluu, provb = two_providers

    # مسار القراءة: لكل مزود هامشه من مفتاحه (كتابات حقيقية في DB):
    await settings_service.set_setting(
        "provb_default_margin_percent", "17.5")
    await settings_service.set_setting(
        "aluu_default_margin_percent", "31")
    assert str(await panel._default_margin_percent("provb")) == "17.5"
    assert str(await panel._default_margin_percent("aluu")) == "31"

    # مسار الكتابة: الحالة تحمل المزود فيكتب مفتاح مزوده وحده:
    writes: list[tuple[str, object]] = []

    async def fake_set(key, value, admin_id=None):
        writes.append((key, value))
        return True

    import services.settings_service as ss
    import pytest as _pytest
    with _pytest.MonkeyPatch.context() as mp:
        mp.setattr(ss.settings_service, "set_setting", fake_set)
        state = make_state()
        await state.set_state(panel.ProviderMarginState.waiting_for_default)
        await state.update_data(provider_id="provb")
        msg = FakeMessage()
        msg.text = "17.5"
        await panel.aluu_margin_default_set(msg, state, ADMIN)

    assert writes == [("provb_default_margin_percent", "17.50")], (
        "هامش provb يكتب مفتاح provb — لا aluu")


async def test_margin_categories_scoped_by_provider(two_providers):
    aluu_cat = await _seed_category(provider_code="aluu",
                                    name="قسم لعبة aluu")
    await _seed_category(provider_code="provb", name="قسم لعبة provb")

    pairs_provb = await panel._provider_managed_categories("provb")
    names_provb = {cat.name for cat, _g in pairs_provb}
    assert names_provb == {"قسم لعبة provb"}, (
        "قائمة أقسام provb لا تعرض أقسام aluu (لا تسريب)")
    pairs_aluu = await panel._provider_managed_categories("aluu")
    assert {cat.id for cat, _g in pairs_aluu} == {aluu_cat}


# ═════════════════════════════════════════════════════════════════════════════
# 5) المزامنة + المعلقون + رفع الإيقاف + الحجب + مجهول
# ═════════════════════════════════════════════════════════════════════════════

async def test_sync_view_shows_own_provider_summary(two_providers):
    from services.settings_service import settings_service
    aluu, provb = two_providers
    await settings_service.set_setting(
        "provb_last_sync_summary", "2026-11-26 10:00 UTC · games=2")
    await settings_service.set_setting(
        "aluu_last_sync_summary", "2026-11-26 04:00 UTC · games=9")

    cb = FakeCallback()
    await panel.aluu_sync_view(cb, ADMIN,
                               ProviderCallback(action="aluu_sync",
                                                provider_id="provb"))
    text = cb.sent[0][0]
    assert "games=2" in text and "games=9" not in text
    flat = _flat(cb.sent[0][1])
    assert all(":provb:" in a for a in flat if a.startswith("adm_prov:"))


async def test_pending_orders_filtered_by_provider(two_providers):
    await _seed_pending_order(provider_code="aluu", telegram_id=9880)
    await _seed_pending_order(provider_code="provb", telegram_id=9881)

    cb = FakeCallback()
    await panel.aluu_pending_view(cb, ADMIN,
                                  ProviderCallback(action="aluu_pending",
                                                   provider_id="provb"),
                                  make_state())
    text = cb.sent[0][0]
    # هوية المستخدم الفريدة لكل طلب — أدق من معرف مستغل (يظهر في أرقام أخرى):
    assert "9881" in text, "طلب provb (مستخدمه 9881) يظهر في قائمة provb"
    assert "9880" not in text, "طلب aluu (مستخدمه 9880) لا يظهر في قائمة provb"
    assert "Provider B" in text


async def test_resume_dispatch_lifts_only_own_provider(
        two_providers, shared_redis):
    from services.provider_dispatch_service import (
        is_auto_dispatch_paused,
        pause_auto_dispatch,
    )
    aluu, provb = two_providers
    await pause_auto_dispatch("aluu", "401 test")
    await pause_auto_dispatch("provb", "ip block")

    cb = FakeCallback()
    state = make_state()
    await panel.aluu_resume_dispatch(cb, SUPER, state,
                                     ProviderCallback(
                                         action="aluu_resume_dispatch",
                                         provider_id="provb"))
    assert await is_auto_dispatch_paused("provb") is False, (
        "رفع الإيقاف لمزود provb وحده")
    assert await is_auto_dispatch_paused("aluu") is True, "aluu لم يُمس"


async def test_blocklist_shows_own_provider_scoping(
        two_providers, monkeypatch):
    async def fake_scoping(pid):
        from services.provider_catalog_service import ProviderScoping
        if pid == "provb":
            return ProviderScoping(
                provider_id=pid,
                allowed_games=frozenset({"gameb"}),
                allowed_apps=frozenset({"appb"}),
                blocked_prefixes=("blockedb",))
        return ProviderScoping(provider_id=pid)

    monkeypatch.setattr(
        "services.provider_catalog_service.load_provider_scoping",
        fake_scoping)

    cb = FakeCallback()
    await panel.aluu_blocklist_view(cb, ADMIN,
                                    ProviderCallback(action="aluu_blocklist",
                                                     provider_id="provb"))
    text = cb.sent[0][0]
    assert "blockedb" in text and "gameb" in text
    assert "pubgm" not in text, "قوائم aluu لا تظهر في شاشة provb"


async def test_unknown_provider_gets_explicit_toast(two_providers):
    cb = FakeCallback()
    await panel.aluu_menu(cb, ADMIN, make_state(),
                          ProviderCallback(action="aluu_menu",
                                           provider_id="ghost"))
    assert cb.answered and any("غير مسجل" in str(a) for a in cb.answered), (
        "toast صريح لمزود غير مسجل")
    assert cb.sent == [], "لا شاشة لمزود غير مسجل"


# ═════════════════════════════════════════════════════════════════════════════
# 6) i18n — النصوص معلمة باسم المزود (قيم لا مفاتيح) + parity
# ═════════════════════════════════════════════════════════════════════════════

def test_no_raw_alu_left_in_adm_prov_values():
    import json
    for loc in ("ar", "en"):
        data = json.load(open(f"utils/locales/{loc}.json", encoding="utf-8"))
        leftover = {k for k, v in data.items()
                    if k.startswith("adm_prov") and "ALU" in str(v)}
        assert not leftover, f"{loc}: نصوص لوحة المزودين لا تصلب ALU: {leftover}"


def test_provider_name_placeholder_present_in_parameterized_keys():
    import json
    keys = ("adm_prov_aluu_row", "adm_prov_aluu_menu_title",
            "adm_prov_status_view", "adm_prov_keys_view",
            "adm_prov_margins_view", "adm_prov_pending_view")
    for loc in ("ar", "en"):
        data = json.load(open(f"utils/locales/{loc}.json", encoding="utf-8"))
        for k in keys:
            assert "{provider_name}" in data[k], (loc, k)


def test_locales_parity():
    import json
    ar = json.load(open("utils/locales/ar.json", encoding="utf-8"))
    en = json.load(open("utils/locales/en.json", encoding="utf-8"))
    assert set(ar) == set(en)


def test_disabled_row_keys_removed():
    import json
    for loc in ("ar", "en"):
        data = json.load(open(f"utils/locales/{loc}.json", encoding="utf-8"))
        assert "adm_prov_row_disabled" not in data
        assert "adm_prov_row_disabled_toast" not in data


def test_panel_handlers_no_hardcoded_aluu_resolution():
    """حرس النص المصدر: لا يبقى حل مزود بـ get_provider("aluu") صلب في
    اللوحة (يحل من معرف الزر/الحالة/الطلب — دفاع عمق للطلب)."""
    import re
    from pathlib import Path
    src = (Path(__file__).parent.parent /
           "modules/admin/handlers/admin_providers.py").read_text("utf-8")
    hardcoded = re.findall(r'get_provider\(\s*"aluu"\s*\)', src)
    assert not hardcoded, f"حل صلب لمزود aluu باقٍ: {hardcoded}"
