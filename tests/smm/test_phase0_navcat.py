"""tests/smm/test_phase0_navcat.py — [NAV-CAT v3.0 / المرحلة 0] اختبارات
قبول نواة التنقل الموحَّدة لموديول SMM.

معايير القبول المغطاة (الأمر الحاكم للمرحلة 0):

  1) ترقيم الصفحات: ذهاب/رجوع يعيد لنفس الصفحة (ppage) لا للصفحة 0.
  2) إلغاء مطالبة الرابط يعود **لنفس بطاقة الخدمة** (إحداثيات view في
     الزر نفسه — R2 عديم الحالة).
  3) الجذور (smm_main) وشاشات العرض تسقط حالة FSM — مدخل عشوائي بعد
     التنقل لا يُستهلك بأي انتظار سابق، وselected_provider_id محمي (P-37).
  4) انتهاء صلاحية السعر/الفشل النهائي: تحرير حاجز idempotency عبر
     release() القائم + زر [🔄 إعادة حساب السعر] بنفس الرحلة.
  5) لا مسار إجابة مزدوجة في modules/smm — StrictCallback يرفع
     TelegramBadRequest عند الإجابة الثانية (R14).
  +) أسوأ حالة كولباك جديد/مُغيَّر ≤ 64 بايت.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio

from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.fsm.storage.base import StorageKey

BOT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if BOT_ROOT not in sys.path:
    sys.path.insert(0, BOT_ROOT)

# ── عينة خدمات غنية (نفس بنية tests/smm/test_smm_browse_handlers) ──────────
RICH_SERVICES = [
    {"service": "10", "name": "Instagram Followers [Real]",
     "category": "Instagram Followers", "rate": "1.25", "min": "100",
     "max": "100000", "refill": True, "cancel": False},
    {"service": "11", "name": "Instagram Likes [Fast]",
     "category": "Instagram Likes", "rate": "0.20", "min": "50",
     "max": "50000", "refill": False, "cancel": True},
    {"service": "25", "name": "TikTok Followers HQ",
     "category": "TikTok Followers", "rate": "1.10", "min": "50",
     "max": "20000", "refill": True, "cancel": False},
]


def _service_info(service_id: str = "10", rate: str = "1.25"):
    from modules.smm.services.smm_types import SmmServiceInfo
    return SmmServiceInfo(
        service_id=service_id,
        name="Instagram Followers [Real]" if service_id == "10" else "SVC",
        category="Instagram Followers" if service_id == "10" else "Cat",
        rate=Decimal(rate),
        min_quantity=100, max_quantity=100000,
        refill=True, cancel=False, dripfeed=False,
    )


def make_state(user_id: int = 111222) -> FSMContext:
    """حالة FSM حقيقية (MemoryStorage) — للتحقق الفعلي من مسح/حفظ المفاتيح."""
    return FSMContext(storage=MemoryStorage(),
                      key=StorageKey(bot_id=1, chat_id=1, user_id=user_id))


class FakeMessage:
    def __init__(self):
        self.sent: list = []
        self.edited: list = []
        self.chat = MagicMock(id=111222)
        self.message_id = 42

    async def answer(self, text, reply_markup=None, parse_mode=None):
        self.sent.append((text, reply_markup))

    async def edit_text(self, text, reply_markup=None, parse_mode=None):
        self.edited.append((text, reply_markup))

    async def delete(self):
        pass


class StrictCallback:
    """كولباك صارم — الإجابة الثانية ترفع TelegramBadRequest (محاكاة R14
    الحرفية لتيليجرام؛ أي مسار إجابة مزدوجة في المعالج يفشل الاختبار)."""

    def __init__(self, data: str = ""):
        self.data = data
        self.message = FakeMessage()
        self.from_user = MagicMock(id=111222, language_code="ar")
        self.answer_calls: list = []

    async def answer(self, text=None, show_alert=False):
        self.answer_calls.append((text, show_alert))
        if len(self.answer_calls) > 1:
            raise TelegramBadRequest(
                method="answer",
                message="query is too old and answer query timeout expired")

    @property
    def sent(self):
        return self.message.sent

    @property
    def edited(self):
        return self.message.edited

    def buttons(self, which: str = "edited"):
        rows = getattr(self.message, which)
        if not rows:
            return []
        kb = rows[-1][1]
        if kb is None:
            return []
        return [(b.text, b.callback_data)
                for row in kb.inline_keyboard for b in row]


@pytest.fixture
def browse_provider():
    p = AsyncMock()
    p.provider_id = "smmpro"
    p.display_name = "SMM PRO"
    p.get_services = AsyncMock(return_value=list(RICH_SERVICES))
    p.get_service = AsyncMock(side_effect=lambda sid: _service_info(sid))
    return p


@pytest_asyncio.fixture
async def navcat_env(smm_mock_db, browse_provider, monkeypatch):
    """تسجيل المزوّد الوهمي + مستخدم حقيقي في DB."""
    from modules.smm.services import provider_registry
    monkeypatch.setitem(provider_registry._registry, "smmpro", browse_provider)
    await smm_mock_db.add_user(telegram_id=111222, language="ar")
    return browse_provider


def _buttons_of(markup) -> list:
    return [(b.text, b.callback_data)
            for row in markup.inline_keyboard for b in row]


# ════════════════════════════════════════════════════════════════════════════
# 1 — ترقيم الصفحات: الرجوع الواعي بالصفحة (ppage — R4)
# ════════════════════════════════════════════════════════════════════════════

class TestPaginationRoundTrip:

    async def test_categories_back_returns_to_same_platforms_page(
            self, navcat_env):
        """دخول فئة من صفحة المنصات P=1 → زر الرجوع يحمل plat page=1
        (لا "smm_browse" الجامد الذي كان يعيد للصفحة 0)."""
        from modules.smm.handlers import smm_catalog_handlers as cat
        from utils.callback_factories import SmmCatalogCallback

        cb = StrictCallback()
        state = make_state()
        await cat.smm_browse_categories(
            cb, SmmCatalogCallback(action="cat", plat=0, ppage=1), state)
        back = [d for t, d in cb.buttons()
                if d.startswith("smm_cat:plat:")]
        assert back, "categories screen must carry a back-to-platforms button"
        parsed = SmmCatalogCallback.unpack(back[0])
        assert parsed.action == "plat" and parsed.page == 1, \
            f"back must target the SAME platforms page (got {back[0]!r})"

        # الذهاب فعلياً: فتح صفحة المنصات عبر زر الرجوع نفسه — شاشة
        # المنصات تُعرض مجدداً (قيمة ppage هلبا العقد الأساس أعلاه).
        cb2 = StrictCallback()
        await cat.smm_browse_platforms_page(cb2, parsed, state)
        header = str(cb2.edited[-1][0])
        assert "اختر المنصة" in header or "المنصة" in header, \
            f"platforms screen re-rendered, got: {header}"

    async def test_services_back_returns_to_same_categories_page(
            self, navcat_env):
        from modules.smm.handlers import smm_catalog_handlers as cat
        from utils.callback_factories import SmmCatalogCallback

        cb = StrictCallback()
        state = make_state()
        await cat.smm_browse_services(
            cb, SmmCatalogCallback(action="svc", plat=0, cat=0, ppage=0),
            state)
        back = [d for t, d in cb.buttons()
                if d.startswith("smm_cat:cat:")]
        assert back
        parsed = SmmCatalogCallback.unpack(back[0])
        assert parsed.action == "cat" and parsed.plat == 0 \
            and parsed.page == 0, \
            f"back must target the SAME categories page: {back[0]!r}"

    async def test_cat_button_encodes_parent_platforms_page(
            self, navcat_env):
        """أزرار الفئات تحمل ppage=صفحة المنصات الحالية (P-01)."""
        from modules.smm.handlers import smm_catalog_handlers as cat
        from utils.callback_factories import SmmCatalogCallback

        cb = StrictCallback()
        state = make_state()
        await cat.smm_browse_platforms_page(
            cb, SmmCatalogCallback(action="plat", page=0), state)
        cat_btns = [d for t, d in cb.buttons()
                    if d.startswith("smm_cat:cat:")]
        assert cat_btns, "platform rows must exist"
        parsed = SmmCatalogCallback.unpack(cat_btns[0])
        assert parsed.ppage == 0

    async def test_view_back_returns_to_same_services_page(
            self, navcat_env):
        from modules.smm.handlers import smm_catalog_handlers as cat
        from utils.callback_factories import SmmCatalogCallback

        cb = StrictCallback()
        state = make_state()
        await cat.smm_service_view(
            cb, SmmCatalogCallback(action="view", plat=0, cat=0, svc=0,
                                    page=0), state)
        back = [d for t, d in cb.buttons()
                if d.startswith("smm_cat:svc:")]
        assert back
        parsed = SmmCatalogCallback.unpack(back[0])
        assert parsed.action == "svc" and parsed.page == 0


# ════════════════════════════════════════════════════════════════════════════
# 2 — إلغاء مطالبة الرابط يعود لنفس بطاقة الخدمة (R2)
# ════════════════════════════════════════════════════════════════════════════

class TestLinkScreenCancelSameCard:

    async def test_buy_button_carries_view_coords(self, navcat_env):
        from modules.smm.handlers import smm_catalog_handlers as cat
        from utils.callback_factories import SmmCatalogCallback

        cb = StrictCallback()
        state = make_state()
        await cat.smm_service_view(
            cb, SmmCatalogCallback(action="view", plat=0, cat=0, svc=0,
                                    page=0), state)
        buy = [d for t, d in cb.buttons()
               if d.startswith("smm_cat:buy:")]
        assert buy, "card must carry a coords-encoded Buy button"
        parsed = SmmCatalogCallback.unpack(buy[0])
        assert (parsed.plat, parsed.cat, parsed.svc, parsed.page) == (0, 0, 0, 0)

    async def test_cancel_returns_to_same_service_card(self, navcat_env):
        """الشراء → مطالبة الرابط تحمل [❌ إلغاء] بوجهة view المشفّرة →
        ضغطها يعيد **نفس البطاقة** ويسقط حالة waiting_link."""
        from modules.smm.handlers import smm_catalog_handlers as cat
        from modules.smm.handlers.smm_states import SmmState
        from utils.callback_factories import SmmCatalogCallback

        coords = SmmCatalogCallback(action="view", plat=0, cat=0, svc=0,
                                    page=0)
        cb = StrictCallback(coords.pack())
        state = make_state()
        await cat.smm_catalog_buy(cb, coords, state)

        # الرحلة دخلت انتظار الرابط + بيانات view محفوظة
        assert await state.get_state() == SmmState.waiting_link
        data = await state.get_data()
        assert data.get("service_id") == "10"

        cancel = [(t, d) for t, d in cb.buttons() if "إلغاء" in t]
        assert cancel, "link prompt must carry [❌ إلغاء]"
        assert cancel[0][1] == coords.pack(), \
            "cancel destination must be the SAME service card (view coords)"

        # ضغط الإلغاء: نفس البطاقة تعاد + الحالة تسقط
        cb2 = StrictCallback(cancel[0][1])
        await cat.smm_service_view(cb2, coords, state)
        assert await state.get_state() is None, \
            "cancel via view must drop waiting_link"
        assert "Instagram Followers" in str(cb2.edited[-1][0])

    async def test_legacy_buy_format_still_works(self, navcat_env):
        """R13 — رسائل smm_buy:{id} القديمة (بلا إحداثيات) تعمل: إلغاؤها
        عام عبر CancelCallback، لا كولباك مكسور."""
        from modules.smm.handlers import smm_catalog_handlers as cat
        from utils.callback_factories import CancelCallback

        cb = StrictCallback("smm_buy:10")
        state = make_state()
        await cat.smm_service_buy(cb, state)
        cancel = [(t, d) for t, d in cb.buttons() if "إلغاء" in t]
        assert cancel
        assert cancel[0][1] == CancelCallback(action="purchase").pack()

    async def test_quantity_prompt_cancel_uses_journey_view_cb(
            self, navcat_env):
        """مطالبة الكمية تستهلك smm_view_cb من بيانات الرحلة (كتالوج) أو
        الإلغاء العام (inline)."""
        from modules.smm.handlers import smm_user_handlers as uh
        from utils.callback_factories import CancelCallback, SmmCatalogCallback

        # مسار الكتالوج: view_cb مخزّن → إلغاء الكمية = نفس البطاقة
        coords = SmmCatalogCallback(action="view", plat=0, cat=0, svc=0,
                                     page=0)
        state = make_state()
        await state.update_data(
            service_id="10", service_name="Instagram Followers [Real]",
            service_rate="1.25", service_min=100, service_max=100000,
            smm_view_cb=coords.pack())
        msg = FakeMessage()
        await uh._send_quantity_prompt(msg, state, "ar")
        cancel = [d for t, d in _buttons_of_markup(msg.edited[-1][1])
                  if "إلغاء" in t]
        assert cancel and cancel[0] == coords.pack()

        # مسار الinline: لا view_cb → الإلغاء العام
        state2 = make_state()
        await state2.update_data(
            service_id="10", service_name="S", service_rate="1.25",
            service_min=100, service_max=100000)
        msg2 = FakeMessage()
        await uh._send_quantity_prompt(msg2, state2, "ar")
        cancel2 = [d for t, d in _buttons_of_markup(msg2.edited[-1][1])
                    if "إلغاء" in t]
        assert cancel2 and cancel2[0] == \
            CancelCallback(action="purchase").pack()


def _buttons_of_markup(markup) -> list:
    return [(b.text, b.callback_data)
            for row in markup.inline_keyboard for b in row]


# ════════════════════════════════════════════════════════════════════════════
# 3 — الجذور وشاشات العرض تسقط حالة FSM (P-37 + P0-0.12)
# ════════════════════════════════════════════════════════════════════════════

async def _seed_stale_journey(state: FSMContext):
    from modules.smm.handlers.smm_states import SmmState
    await state.update_data(
        selected_provider_id="smmpro",
        service_id="10", target_link="https://x.com/a", quantity=100,
        smm_search_ids=["10", "11"], smm_search_query="old",
    )
    await state.set_state(SmmState.waiting_link)


class TestRootAndDisplayGuards:

    async def test_smm_main_clears_journey_keeps_provider(self, navcat_env):
        from modules.smm.handlers import smm_user_handlers as uh

        state = make_state()
        await _seed_stale_journey(state)
        cb = StrictCallback("smm_main")
        await uh.smm_main(cb, state)

        data = await state.get_data()
        assert await state.get_state() is None
        assert data.get("selected_provider_id") == "smmpro", \
            "P-37: selected_provider_id must survive the root clear"
        assert "service_id" not in data and "smm_search_ids" not in data, \
            "stale journey data must be wiped at the root"

    async def test_smm_history_drops_fsm_state(self, navcat_env,
                                                smm_mock_db):
        from modules.smm.handlers import smm_user_handlers as uh

        await smm_mock_db.add_smm_order(id=91, user_id=111222)
        state = make_state()
        await _seed_stale_journey(state)
        cb = StrictCallback("smm_history")
        await uh.smm_history(cb, state)
        assert await state.get_state() is None

    async def test_smm_browse_drops_fsm_state(self, navcat_env):
        from modules.smm.handlers import smm_catalog_handlers as cat

        state = make_state()
        await _seed_stale_journey(state)
        cb = StrictCallback("smm_browse")
        await cat.smm_browse(cb, state)
        assert await state.get_state() is None

    async def test_smm_select_provider_drops_fsm_state(self, navcat_env):
        from modules.smm.handlers import smm_user_handlers as uh
        from utils.callback_factories import SmmProviderCallback

        state = make_state()
        await _seed_stale_journey(state)
        cb = StrictCallback()
        await uh.smm_select_provider(
            cb, SmmProviderCallback(provider_id="smmpro"), state)
        assert await state.get_state() is None
        data = await state.get_data()
        assert data.get("selected_provider_id") == "smmpro"

    async def test_catalog_display_screens_drop_fsm_state(self, navcat_env):
        """كل شاشات الكتالوج (فئات/خدمات/بطاقة/بحث) تسقط الحالة العتيقة —
        «بعد التصفّح مدخل عشوائي لا يُستهلك بانتظار سابق»."""
        from modules.smm.handlers import smm_catalog_handlers as cat
        from utils.callback_factories import SmmCatalogCallback

        state = make_state()
        await _seed_stale_journey(state)

        cb = StrictCallback()
        await cat.smm_browse_categories(
            cb, SmmCatalogCallback(action="cat", plat=0), state)
        assert await state.get_state() is None

        await _seed_stale_journey(state)
        await cat.smm_browse_services(
            cb, SmmCatalogCallback(action="svc", plat=0, cat=0), state)
        assert await state.get_state() is None

        await _seed_stale_journey(state)
        await cat.smm_service_view(
            cb, SmmCatalogCallback(action="view", plat=0, cat=0, svc=0), state)
        assert await state.get_state() is None

    async def test_search_provider_failure_drops_waiting_state(
            self, smm_mock_db, monkeypatch):
        """P-58: فشل مزوّد البحث يُسقط waiting_search_query (P0-0.4)."""
        from modules.smm.handlers import smm_catalog_handlers as cat
        from modules.smm.handlers.smm_states import SmmState
        from modules.smm.services import provider_registry

        broken = AsyncMock()
        broken.provider_id = "smmbroken"
        broken.get_services = AsyncMock(side_effect=RuntimeError("boom"))
        monkeypatch.setitem(provider_registry._registry, "smmbroken", broken)
        await smm_mock_db.add_user(telegram_id=111222, language="ar")

        from aiogram.types import Message, Chat, User as AiogramUser
        message = Message.model_construct(
            message_id=7, date=None,
            chat=Chat.model_construct(id=111222, type="private"),
            from_user=AiogramUser.model_construct(
                id=111222, is_bot=False, first_name="S"),
            text="followers")
        object.__setattr__(message, "answer", AsyncMock())
        state = make_state()
        await state.update_data(selected_provider_id="smmbroken")
        await state.set_state(SmmState.waiting_search_query)

        await cat.smm_search_receive(message, state)
        assert await state.get_state() is None, \
            "provider failure must drop waiting_search_query (P-58)"


# ════════════════════════════════════════════════════════════════════════════
# 4 — انتهاء صلاحية السعر + تحرير الحاجز + إعادة الحساب (P0-0.7)
# ════════════════════════════════════════════════════════════════════════════

class _FakeGuard:
    def __init__(self, acquire_result=True):
        self.acquired: list = []
        self.released: list = []
        self._acquire_result = acquire_result

    async def acquire(self, order_id, user_id, action):
        self.acquired.append((order_id, user_id, action))
        return self._acquire_result

    async def release(self, order_id, user_id, action):
        self.released.append((order_id, user_id, action))


def _confirm_payload() -> dict:
    return dict(
        service_id="10", service_name="Instagram Followers [Real]",
        service_rate="1.25", service_min=100, service_max=100000,
        target_link="https://instagram.com/x", quantity=1000,
        price_cents=250, cost_cents=125,
        price_lock_ts=(datetime.now(timezone.utc) - timedelta(hours=2)
                       ).isoformat(),
        selected_provider_id="smmpro",
    )


class TestPriceLockAndGuardRelease:

    async def test_expired_price_shows_recalc_and_releases_guard(
            self, navcat_env, monkeypatch):
        from modules.smm.handlers import smm_user_input as inp
        from modules.smm.handlers.smm_states import SmmState

        guard = _FakeGuard()
        monkeypatch.setattr(inp, "get_idempotency_guard", lambda: guard)

        state = make_state()
        await state.update_data(_confirm_payload())
        await state.set_state(SmmState.waiting_confirm)
        cb = StrictCallback("smm_confirm_purchase")
        await inp.smm_confirm_purchase(cb, state, bot=AsyncMock())

        assert guard.released, "expired price must RELEASE the guard (retry)"
        data = await state.get_data()
        assert data.get("service_id") == "10", \
            "journey data must survive expiry for recalc (clear AFTER check)"
        # البطاقة تعرض رسالة الانتهاء + زر إعادة الحساب
        assert cb.edited, "expiry must edit the card"
        text, markup = cb.edited[-1]
        buttons = _buttons_of_markup(markup) if markup else []
        assert any(d == "smm_recalc_price" for t, d in buttons), \
            "expiry card must carry [🔄 Recalculate Price]"

    async def test_recalc_rebuilds_confirm_card_with_fresh_lock(
            self, navcat_env, monkeypatch):
        from modules.smm.handlers import smm_user_input as inp
        from modules.smm.handlers.smm_states import SmmState

        fresh_ts = datetime.now(timezone.utc).isoformat()
        state = make_state()
        payload = _confirm_payload()
        payload["price_lock_ts"] = fresh_ts
        await state.update_data(payload)
        await state.set_state(SmmState.waiting_confirm)
        cb = StrictCallback("smm_recalc_price")
        await inp.smm_recalc_price(cb, state)

        data = await state.get_data()
        assert await state.get_state() == SmmState.waiting_confirm
        assert data["price_lock_ts"] != fresh_ts, \
            "recalc must refresh the price lock timestamp"
        assert cb.edited and "2.50$" in str(cb.edited[-1][0]), \
            "recalc must render the fresh confirm card"

    async def _run_final_failure(self, status, error_key, navcat_env,
                                 monkeypatch):
        from modules.smm.handlers import smm_user_input as inp
        from modules.smm.services import smm_service as svc_mod
        from modules.smm.services import provider_registry
        from modules.smm.handlers.smm_states import SmmState

        # بيئة مزوّدين اثنين: فرع إعادة smm_main لا يعيد انتقاء مزوّد
        # تلقائياً (المفرد كان سيسمّي selected_provider_id من جديد).
        second = AsyncMock()
        second.provider_id = "smmpro2"
        second.display_name = "SMM TWO"
        monkeypatch.setitem(provider_registry._registry, "smmpro2", second)

        guard = _FakeGuard()
        monkeypatch.setattr(inp, "get_idempotency_guard", lambda: guard)

        result = MagicMock()
        result.status = status
        result.error_i18n_key = error_key
        result.extra = {"price": 250, "balance": 10,
                        "provider_balance": 1, "required": 9}

        async def _fake_execute(**kwargs):
            return result
        # execute_purchase طريقة على النسخة smm_service — الترقيع على النسخة.
        monkeypatch.setattr(svc_mod.smm_service, "execute_purchase",
                            _fake_execute)

        state = make_state()
        payload = _confirm_payload()
        payload["price_lock_ts"] = datetime.now(
            timezone.utc).isoformat()
        await state.update_data(payload)
        await state.set_state(SmmState.waiting_confirm)
        cb = StrictCallback("smm_confirm_purchase")
        await inp.smm_confirm_purchase(cb, state, bot=AsyncMock())
        return guard, state, cb

    async def test_insufficient_balance_releases_guard(self, navcat_env,
                                                       monkeypatch):
        from modules.smm.services.smm_service import PurchaseStatus
        guard, state, cb = await self._run_final_failure(
            PurchaseStatus.INSUFFICIENT_USER_BALANCE,
            "smm_no_balance", navcat_env, monkeypatch)
        assert guard.released, "final failure must release the guard (P-60)"
        assert len(guard.released) == 1
        assert guard.released[0][2] == "smm_purchase"

    async def test_provider_unavailable_restores_state_no_double_answer(
            self, navcat_env, monkeypatch):
        """10a: الفرع كان يرفع TelegramBadRequest في الإجابة الثانية فلا
        يُنفَّذ استئناف selected_provider_id=None ولا إعادة smm_main أبداً.
        الآن: لا استثناء + المزوّد يسقط + الشاشة الرئيسية للميزة تُعرض."""
        from modules.smm.services.smm_service import PurchaseStatus

        guard, state, cb = await self._run_final_failure(
            PurchaseStatus.PROVIDER_ERROR, "err_provider_unavailable",
            navcat_env, monkeypatch)
        data = await state.get_data()
        assert guard.released, "provider-unavailable must release the guard"
        assert data.get("selected_provider_id") is None, \
            "stale provider selection must be restored to None"
        assert cb.edited, "smm_main must be re-rendered (state restoration)"

    async def test_generic_error_releases_guard(self, navcat_env,
                                                monkeypatch):
        from modules.smm.services.smm_service import PurchaseStatus
        guard, state, cb = await self._run_final_failure(
            PurchaseStatus.PROVIDER_ERROR, "smm_purchase_error",
            navcat_env, monkeypatch)
        assert guard.released


# ════════════════════════════════════════════════════════════════════════════
# 5 — لا مسار إجابة مزدوجة في modules/smm (R14 عبر StrictCallback)
# ════════════════════════════════════════════════════════════════════════════

class TestNoDoubleAnswerPaths:
    """StrictCallback يرفع TelegramBadRequest عند أي إجابة ثانية — هذه هي
    العقد الحرفية لتيليجرام. المسارات المصلَّحة (10a/10b/10c) يجب أن تعبر
    بلا استثناء."""

    async def test_browse_categories_invalid_plat(self, navcat_env):
        from modules.smm.handlers import smm_catalog_handlers as cat
        from utils.callback_factories import SmmCatalogCallback

        cb = StrictCallback()
        await cat.smm_browse_categories(
            cb, SmmCatalogCallback(action="cat", plat=99), make_state())
        assert cb.edited, "unavailable notice must be edit_text (post-slow)"

    async def test_browse_services_invalid_node(self, navcat_env):
        from modules.smm.handlers import smm_catalog_handlers as cat
        from utils.callback_factories import SmmCatalogCallback

        cb = StrictCallback()
        await cat.smm_browse_services(
            cb, SmmCatalogCallback(action="svc", plat=99, cat=99),
            make_state())
        assert cb.edited

    async def test_service_view_invalid_svc(self, navcat_env):
        from modules.smm.handlers import smm_catalog_handlers as cat
        from utils.callback_factories import SmmCatalogCallback

        cb = StrictCallback()
        await cat.smm_service_view(
            cb, SmmCatalogCallback(action="view", plat=0, cat=0, svc=99),
            make_state())
        assert cb.edited

    async def test_search_service_view_card_failure(self, smm_mock_db,
                                                    monkeypatch):
        from modules.smm.handlers import smm_catalog_handlers as cat
        from modules.smm.services import provider_registry
        from utils.callback_factories import SmmSearchCallback

        broken = AsyncMock()
        broken.provider_id = "smmbroken"
        broken.get_services = AsyncMock(return_value=list(RICH_SERVICES))
        broken.get_service = AsyncMock(side_effect=RuntimeError("boom"))
        monkeypatch.setitem(provider_registry._registry, "smmbroken", broken)
        await smm_mock_db.add_user(telegram_id=111222, language="ar")

        cb = StrictCallback()
        state = make_state()
        await state.update_data(
            selected_provider_id="smmbroken",
            smm_search_ids=["10"], smm_search_names={"10": "SVC"})
        await cat.smm_search_service_view(
            cb, SmmSearchCallback(action="view", idx=0, page=0), state)
        # [NAV-CAT v3.0 / المرحلة 1 — P-39] فشل جلب البطاقة = toast واحدة
        # فقط (R14) والشاشة الحية (قائمة نتائج البحث) تبقى — لا edit_text
        # يستبدلها (كان الاستبدال يقتل الرحلة والقائمة معاً).
        from utils.translations import get_text
        assert not cb.edited, \
            "card failure must NOT replace the live results screen"
        assert cb.answer_calls == [(get_text("smm_fetch_price_error", "ar"), False)], \
            cb.answer_calls

    async def test_confirm_purchase_all_paths_single_answer(
            self, navcat_env, monkeypatch):
        """10a: تأكيد الشراء — مسار النجاح بلا إجابة ثانية والحاجز يبقى
        محتجزاً (منع ضغطة ثانية على زر تأكيد قديم)."""
        from modules.smm.handlers import smm_user_input as inp
        from modules.smm.handlers.smm_states import SmmState
        from modules.smm.services import smm_service as svc_mod
        from modules.smm.services.smm_service import PurchaseStatus

        guard = _FakeGuard()
        monkeypatch.setattr(inp, "get_idempotency_guard", lambda: guard)

        result = MagicMock()
        result.status = PurchaseStatus.SUCCESS
        result.order_id = 55

        async def _fake_execute(**kwargs):
            return result
        monkeypatch.setattr(svc_mod.smm_service, "execute_purchase",
                            _fake_execute)
        async def _fake_show(message, order_id, user_id):
            pass
        monkeypatch.setattr(inp, "_show_active_order", _fake_show)

        state = make_state()
        payload = _confirm_payload()
        payload["price_lock_ts"] = datetime.now(timezone.utc).isoformat()
        await state.update_data(payload)
        await state.set_state(SmmState.waiting_confirm)
        cb = StrictCallback("smm_confirm_purchase")
        await inp.smm_confirm_purchase(cb, state, bot=AsyncMock())
        assert not guard.released, "SUCCESS keeps the guard (no double-click)"

    async def test_cancel_exception_path_single_answer(self, navcat_env,
                                                        smm_mock_db):
        """10b: مسار smm_cancel الاستثنائي — كان يجيب ثانية بعد النداءات
        البطيئة. مزوّد شبحي يرفع الاستثناء داخل المسار."""
        from modules.smm.handlers import smm_user_input as inp
        from utils.callback_factories import SmmOrderCallback

        await smm_mock_db.add_smm_order(id=92, user_id=111222,
                                        provider_id="ghost")
        cb = StrictCallback()
        await inp.smm_cancel(cb, SmmOrderCallback(action="cancel", order_id=92))
        assert len(cb.answer_calls) >= 1, "cancelling ack answered once"


# ════════════════════════════════════════════════════════════════════════════
# 6 — أسوأ حالة كولباك جديد/مُغيَّر ≤ 64 بايت
# ════════════════════════════════════════════════════════════════════════════

class TestCallbackDataLimits:

    def test_worst_case_catalog_callbacks(self):
        from utils.callback_factories import SmmCatalogCallback
        for action in ("view", "buy", "svc", "cat"):
            data = SmmCatalogCallback(
                action=action, plat=999999, cat=999999, svc=999999,
                page=999999, ppage=999999).pack()
            assert len(data) <= 64, f"{action}: {len(data)} bytes"

    def test_worst_case_catalog_callbacks_with_sort(self):
        """[NAV-CAT v3.0 / المرحلة 1 — P-23] أسوأ حالة مع حقل الفرز."""
        from utils.callback_factories import SmmCatalogCallback
        for action in ("view", "buy", "svc", "cat", "plat"):
            data = SmmCatalogCallback(
                action=action, plat=999999, cat=999999, svc=999999,
                page=999999, ppage=999999, sort="d").pack()
            assert len(data) <= 64, f"{action}+sort: {len(data)} bytes"

    def test_worst_case_footer_and_cancel_callbacks(self):
        from utils.callback_factories import CancelCallback, MainMenuCallback
        assert len(CancelCallback(action="purchase").pack()) <= 64
        assert len(MainMenuCallback(action="back_to_main").pack()) <= 64
        legacy = f"smm_buy:{'9' * 20}"
        assert len(legacy) <= 64

    def test_cancel_button_truncates_view_cb(self):
        from modules.smm.handlers.smm_user_keyboards import input_cancel_button
        long_cb = "smm_cat:view:" + "9" * 90
        btn = input_cancel_button("ar", long_cb)
        assert len(btn.callback_data) <= 64

    def test_nav_footer_callbacks_within_limits(self):
        from utils.keyboards import get_nav_footer
        from utils.callback_factories import SmmCatalogCallback
        rows = get_nav_footer(
            lang="ar",
            back_callback=SmmCatalogCallback(
                action="svc", plat=999999, cat=999999, page=999999),
            include_cancel=True)
        for row in rows:
            for b in row:
                assert len(b.callback_data) <= 64
