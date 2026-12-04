"""tests/smm/test_phase1_navcat.py — [NAV-CAT v3.0 / المرحلة 1] اختبارات
قبول «المرحلة 1 — كتالوج SMM».

معايير القبول المغطاة (الأمر الحاكم):

  1) كل زر خدمة/نتيجة بحث يعرض **سعر البيع** (أسوأ حالة اسم 56 حرفاً +
     السعر كاملاً) — service_button_label (P-21/P-22).
  2) derive_service_icon: جدول الأنواع + شارات [Real]⭐/[HQ]💎/[Fast]⚡ (P-20).
  3) رقائق الفرز أعلى قائمة الخدمات + الفرز على القائمة المجمّعة (P-23)
     + توافق خلفي R13 (كولباكات قديمة بلا sort).
  4) أسوأ حالة كولباك معدَّل ≤ 64 بايت (smm_cat مع الفرز + smm_ord مع page
     + smm_search buy).
  5) خدمة بمعرف طويل (>56 حرفاً) تُشترى من بطاقتها — نتائج البحث عبر
     إحداثيات idx لا معرف مقصوص (P-38).
  6) refill يظهر ويعمل لطلب مكتمل لخدمة تدعمه ولا يظهر لغيرها — القدرات
     من بيانات الطلب (عمودا 0012) لا من قيمة يدوية (P-56).
  7) زر الإلغاء لا يظهر لخدمة لا تدعمه (P-56 جزء الإلغاء).
  8) [رجوع] بطاقة الطلب يعود للسجل بنفس الصفحة (P-15) وأزرار السجل تفتح
     البطاقة (P-14/P-53) + شارة «آخر 50 طلباً».
  9) شاشات الفشل السياقية: رصيد → [💳 اشحن المحفظة]+[رجوع للخدمة]؛ فشل
     مزوّد → [🔄 إعادة المحاولة]+[🏠 الرئيسية] مع استرجاع الرحلة (P-10)؛
     toast بلا استبدال لوحة الكميات (P-39).
  10) قفل السعر موحَّد SMM/SMS عبر KV smm_price_lock_seconds (افتراضي 300
      قابل للإرجاع إلى 600) (P-47).
  11) مسار inline بمزوّد الحالة نفسه (P-61) + فشل get_service يحرَّر رسالة
      الinline الوسيطة + لا مطالبة مزدوجة (P-78).
  12) انقطاع المزوّد الصادق: كاش فارغ + فشل تحديث = إشارة فشل (P-62).
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio

from aiogram.types import InlineQuery, ChosenInlineResult, User as AiogramUser

BOT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if BOT_ROOT not in sys.path:
    sys.path.insert(0, BOT_ROOT)

# ── عينة خدمات (أسوأ حالات: أسماء طويلة + معرفات طويلة) ──────────────────────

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

# معرف أطول من حد الكولباك القديم (63 - len("smm_buy:") = 56): 60 حرفاً
LONG_ID = "svc-" + "9" * 56

# فئة واحدة × ثلاث خدمات بأسعار مختلفة — لاختبار فرز القائمة المجمّعة
ONE_CATEGORY_SERVICES = [
    {"service": "1", "name": "Alpha Followers", "category": "Instagram Followers",
     "rate": "2.00", "min": "100", "max": "100000", "refill": True, "cancel": False},
    {"service": "2", "name": "Beta Followers", "category": "Instagram Followers",
     "rate": "0.50", "min": "100", "max": "100000", "refill": True, "cancel": False},
    {"service": "3", "name": "Gamma Followers", "category": "Instagram Followers",
     "rate": "1.00", "min": "100", "max": "100000", "refill": True, "cancel": False},
]
LONG_ID_SERVICES = [
    {"service": LONG_ID, "name": "Instagram Followers Premium Edition",
     "category": "Instagram Followers", "rate": "1.25", "min": "100",
     "max": "100000", "refill": True, "cancel": True},
]

NAME_56 = "Instagram Followers Super Premium Quality Turbo Max Edition"


def _service_info(service_id: str = "10", rate: str = "1.25",
                  name: str = None):
    from modules.smm.services.smm_types import SmmServiceInfo
    return SmmServiceInfo(
        service_id=service_id,
        name=name or ("Instagram Followers [Real]"
                      if service_id == "10" else "SVC"),
        category="Instagram Followers" if service_id == "10" else "Cat",
        rate=Decimal(rate),
        min_quantity=100, max_quantity=100000,
        refill=True, cancel=True, dripfeed=False,
    )


def make_state(user_id: int = 111222):
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.storage.memory import MemoryStorage
    from aiogram.fsm.storage.base import StorageKey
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
    """كولباك صارم — الإجابة الثانية ترفع (محاكاة R14 الحرفية)."""

    def __init__(self, data: str = ""):
        self.data = data
        self.message = FakeMessage()
        self.from_user = MagicMock(id=111222, language_code="ar")
        self.answer_calls: list = []

    async def answer(self, text=None, show_alert=False):
        self.answer_calls.append((text, show_alert))
        if len(self.answer_calls) > 1:
            from aiogram.exceptions import TelegramBadRequest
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


def _buttons_of(markup) -> list:
    return [(b.text, b.callback_data)
            for row in markup.inline_keyboard for b in row]


def _make_provider(provider_id: str = "smmpro", services=None,
                   service_infos=None):
    p = AsyncMock()
    p.provider_id = provider_id
    p.display_name = provider_id.upper()
    p.get_balance = AsyncMock(return_value=Decimal("50.00"))
    p.get_services = AsyncMock(return_value=list(
        services if services is not None else RICH_SERVICES))
    infos = service_infos or {}
    p.get_service = AsyncMock(
        side_effect=lambda sid: infos.get(sid, _service_info(sid)))
    return p


@pytest.fixture
def browse_provider():
    return _make_provider()


@pytest_asyncio.fixture
async def navcat_env(smm_mock_db, browse_provider, monkeypatch):
    from modules.smm.services import provider_registry
    monkeypatch.setitem(provider_registry._registry, "smmpro", browse_provider)
    await smm_mock_db.add_user(telegram_id=111222, language="ar")
    return browse_provider


# ══════════════════════════════════════════════════════════════════════════════
# 1 — زر الخدمة بالسعر دائماً + الأيقونات والشارات (P-20/P-21/P-22)
# ══════════════════════════════════════════════════════════════════════════════

class TestServiceButtonLabel:

    def test_icon_type_table(self):
        from modules.smm.services.catalog import derive_service_icon
        cases = [
            ({"name": "IG Followers", "category": "Instagram Followers"}, "👥"),
            ({"name": "IG Likes", "category": "Instagram Likes"}, "❤️"),
            ({"name": "YT Views", "category": "YouTube Views"}, "👀"),
            ({"name": "Post Comments", "category": "Comments"}, "💬"),
            ({"name": "Channel Subscribers", "category": "Subscribers"}, "📣"),
            ({"name": "Post Share", "category": "Share"}, "🔁"),
            ({"name": "Story Repost", "category": "Repost"}, "🔁"),
            ({"name": "Mystery Pack", "category": "Other"}, "📦"),
        ]
        for svc, want in cases:
            assert derive_service_icon(svc) == want, (svc, want)

    def test_icon_quality_badges(self):
        from modules.smm.services.catalog import derive_service_icon
        assert derive_service_icon(
            {"name": "Followers [Real]", "category": "Followers"}) == "👥⭐"
        assert derive_service_icon(
            {"name": "Likes [HQ]", "category": "Likes"}) == "❤️💎"
        assert derive_service_icon(
            {"name": "Views [Fast]", "category": "Views"}) == "👀⚡"
        # بلا شارة في الاسم — أيقونة النوع فقط
        assert derive_service_icon(
            {"name": "Views", "category": "Views"}) == "👀"

    def test_label_shows_sell_price_not_provider_rate(self):
        from modules.smm.services.catalog import service_button_label
        svc = {"service": "10", "name": "Followers",
               "category": "Instagram", "rate": "1.25"}
        label = service_button_label(svc, Decimal("2.0"), 0)
        assert "2.50" in label, f"sell price must show: {label}"
        assert "1.25" not in label, "raw provider rate must NEVER show"

    def test_label_worst_case_56char_name_full_price_visible(self):
        """أسوأ حالة: اسم 56 حرفاً + السعر كاملاً — السعر يبقى ظاهراً
        والطول الكلي ≤ 64 محرفاً (حد نص زر تيليجرام)."""
        from modules.smm.services.catalog import service_button_label
        svc = {"service": "10", "name": NAME_56,
               "category": "Instagram Followers", "rate": "1.25"}
        label = service_button_label(svc, Decimal("2.0"), 0)
        assert "2.50" in label and label.endswith("— 2.50$/1k"), label
        assert len(label) <= 64, f"button text must fit 64: {len(label)}"
        assert "…" in label, "56-char name must be truncated"

    def test_label_name_budget_24_28(self):
        """بند 24–28: الاسم يُقص إلى 28 مع السعر القصير و24 مع السعر
        الطويل — السعر لا يُقص أبداً."""
        from modules.smm.services.catalog import service_button_label
        svc = {"service": "10", "name": NAME_56,
               "category": "Instagram", "rate": "1.25"}
        label = service_button_label(svc, Decimal("2.0"), 0)
        shown = label.split(" ", 1)[1].rsplit(" — ", 1)[0]
        assert len(shown) <= 28, f"name budget is 24-28: {shown!r}"
        # سعر طويل (100000.00 — 9 محارف > 8) — الميزانية تتراجع إلى 24
        # ويبقى السعر كاملاً دائماً
        svc["rate"] = "50000.00"
        label2 = service_button_label(svc, Decimal("2.0"), 0)
        assert "— 100000.00$/1k" in label2, label2
        shown2 = label2.split(" ", 1)[1].rsplit(" — ", 1)[0]
        assert len(shown2) <= 24, f"long price shrinks budget to 24: {shown2!r}"

    async def test_services_screen_buttons_show_price(self, smm_mock_db,
                                                        monkeypatch):
        from modules.smm.services import provider_registry
        from modules.smm.handlers import smm_catalog_handlers as cat
        from utils.callback_factories import SmmCatalogCallback

        provider = _make_provider(services=ONE_CATEGORY_SERVICES)
        monkeypatch.setitem(provider_registry._registry, "smmpro", provider)
        await smm_mock_db.add_user(telegram_id=111222, language="ar")

        cb = StrictCallback()
        await cat.smm_browse_services(
            cb, SmmCatalogCallback(action="svc", plat=0, cat=0), make_state())
        priced = [(t, d) for t, d in cb.buttons()
                  if d.startswith("smm_cat:view:") and "$/1k" in t]
        assert len(priced) == 3, \
            f"every service button must show the price: {cb.buttons()}"
        # سعر بيع بالهامش الافتراضي ×2.0: 2.00→4.00 · 0.50→1.00 · 1.00→2.00
        texts = " | ".join(t for t, _ in priced)
        for sell_price in ("4.00", "1.00", "2.00"):
            assert sell_price in texts, f"sell price {sell_price} missing: {texts}"
        # سعر المزوّد الخام لا يظهر أبداً (نسب الخام 2.00/0.50/1.00 مع ×2.0
        # تتصادم مع أسعار البيع — نفحص باللاحقة الكاملة)
        assert all(t.endswith("$/1k") for t, _ in priced)

    async def test_search_results_buttons_show_price(self, navcat_env):
        from modules.smm.handlers import smm_catalog_handlers as cat
        from aiogram.types import Message, Chat

        message = Message.model_construct(
            message_id=7, date=None,
            chat=Chat.model_construct(id=111222, type="private"),
            from_user=AiogramUser.model_construct(
                id=111222, is_bot=False, first_name="SMM"),
            text="followers",
        )
        object.__setattr__(message, "answer", AsyncMock())
        object.__setattr__(message, "edit_text", AsyncMock())
        await cat.smm_search_receive(message, make_state())
        markup = message.edit_text.call_args_list[-1].kwargs["reply_markup"]
        results = [b for b in _buttons_of(markup)
                   if b[1].startswith("smm_search:view:")]
        assert results, "search results must render result buttons"
        assert all("$/1k" in t for t, _ in results), \
            f"every search result button must show the price: {results}"


# ══════════════════════════════════════════════════════════════════════════════
# 2 — رقائق الفرز (P-23)
# ══════════════════════════════════════════════════════════════════════════════

class TestSortChips:

    def test_sort_services_by_sell_price(self):
        from modules.smm.services.catalog import sort_services
        svcs = [
            {"service": "1", "name": "A", "rate": "2.0"},
            {"service": "2", "name": "B", "rate": "0.5"},
            {"service": "3", "name": "C", "rate": "1.0"},
        ]
        asc = [s["service"] for s in sort_services(svcs, "a", Decimal("2.0"), 0)]
        desc = [s["service"] for s in sort_services(svcs, "d", Decimal("2.0"), 0)]
        default = [s["service"] for s in sort_services(svcs, "n", Decimal("2.0"), 0)]
        assert asc == ["2", "3", "1"]
        assert desc == ["1", "3", "2"]
        assert default == ["1", "2", "3"], "default keeps natural order"

    async def test_chips_row_on_top_with_three_options(self, smm_mock_db,
                                                        monkeypatch):
        from modules.smm.services import provider_registry
        from modules.smm.handlers import smm_catalog_handlers as cat
        from utils.callback_factories import SmmCatalogCallback

        provider = _make_provider(services=ONE_CATEGORY_SERVICES)
        monkeypatch.setitem(provider_registry._registry, "smmpro", provider)
        await smm_mock_db.add_user(telegram_id=111222, language="ar")

        cb = StrictCallback()
        await cat.smm_browse_services(
            cb, SmmCatalogCallback(action="svc", plat=0, cat=0), make_state())
        buttons = cb.buttons()
        first_row = buttons[:3]
        chips = [(t, SmmCatalogCallback.unpack(d)) for t, d in first_row
                 if d.startswith("smm_cat:svc:")]
        assert len(chips) == 3, f"three sort chips on top: {first_row}"
        sorts = {parsed.sort for _, parsed in chips}
        assert sorts == {"a", "d", "n"}
        # الرقائق تحمل ppage (فئة الأب) وplat/cat للشاشة نفسها
        for _, parsed in chips:
            assert (parsed.action, parsed.plat, parsed.cat) == ("svc", 0, 0)

    def test_single_service_category_renders_no_chips(self):
        from modules.smm.handlers import smm_catalog_handlers as cat
        from modules.smm.services.catalog import (
            build_catalog, find_category_services,
        )
        single = [
            {"service": "x1", "name": "Only One", "category": "X",
             "rate": "1.0", "min": "1", "max": "10"},
        ]
        node = find_category_services(build_catalog(single), 0, 0)
        text, markup = cat._render_services(
            node, 0, "ar", 0, 0, cat_page=0, sort="n",
            mult=Decimal("2.0"), fee=0)
        chips = [d for _, d in _buttons_of(markup)
                 if d.startswith("smm_cat:svc:0:0:0:0:")
                 and d.endswith((":a", ":d"))]
        assert not chips, "single-service category renders no sort chips"

    async def test_cheapest_chip_reorders_the_list(self, smm_mock_db,
                                                    monkeypatch):
        from modules.smm.services import provider_registry
        from modules.smm.handlers import smm_catalog_handlers as cat
        from utils.callback_factories import SmmCatalogCallback

        provider = _make_provider(services=ONE_CATEGORY_SERVICES)
        monkeypatch.setitem(provider_registry._registry, "smmpro", provider)
        await smm_mock_db.add_user(telegram_id=111222, language="ar")

        # أسعار البيع بالهامش الافتراضي ×2.0: Beta 0.50→1.00 · Gamma
        # 1.00→2.00 · Alpha 2.00→4.00 (الفرز بسعر البيع لا الخام)؛
        # sort=n: الفرز الطبيعي القائم بالاسم (Alpha ثم Beta ثم Gamma)
        for sort, want_first, want_last in (("a", "1.00", "4.00"),
                                            ("d", "4.00", "1.00"),
                                            ("n", "4.00", "2.00")):
            cb = StrictCallback()
            await cat.smm_browse_services(
                cb, SmmCatalogCallback(action="svc", plat=0, cat=0, sort=sort),
                make_state())
            views = [t for t, d in cb.buttons()
                     if d.startswith("smm_cat:view:")]
            assert len(views) == 3, f"3 services under sort={sort}: {views}"
            assert want_first in views[0], \
                f"sort={sort} first must be {want_first}: {views}"
            assert want_last in views[2], \
                f"sort={sort} last must be {want_last}: {views}"

    async def test_view_and_back_carry_sort(self, smm_mock_db, monkeypatch):
        """الفرز يُحفَظ عبر الرحلة: بطاقة الخدمة → شراء/رجوع بنفس الفرز
        والفهرسة تُطبَّق على القائمة المرتَّبة نفسها."""
        from modules.smm.services import provider_registry
        from modules.smm.handlers import smm_catalog_handlers as cat
        from utils.callback_factories import SmmCatalogCallback

        provider = _make_provider(
            services=ONE_CATEGORY_SERVICES,
            service_infos={
                "1": _service_info("1", "2.00", "Alpha Followers"),
                "2": _service_info("2", "0.50", "Beta Followers"),
                "3": _service_info("3", "1.00", "Gamma Followers"),
            })
        monkeypatch.setitem(provider_registry._registry, "smmpro", provider)
        await smm_mock_db.add_user(telegram_id=111222, language="ar")

        state = make_state()
        cb = StrictCallback()
        await cat.smm_service_view(
            cb, SmmCatalogCallback(action="view", plat=0, cat=0, svc=0,
                                   page=0, sort="a"), state)
        parsed = [SmmCatalogCallback.unpack(d) for t, d in cb.buttons()
                  if d.startswith(("smm_cat:svc:", "smm_cat:buy:"))]
        assert parsed, "view screen must carry back/buy buttons"
        assert all(p.sort == "a" for p in parsed), \
            "view screen must carry sort through back/buy buttons"
        # الفهرسة على القائمة المرتَّبة نفسها: svc=0 تحت sort=a = الأرخص
        # (Beta 0.50 — طبيعي: Alpha 2.00 < Beta؟ لا: الفرز بالسعر لا بالاسم)
        info_title = str(cb.edited[-1][0])
        assert "Beta Followers" in info_title, \
            f"svc=0 under sort=a must resolve to the CHEAPEST service: {info_title}"

    async def test_legacy_callbacks_default_sort(self):
        """R13: القيمة الافتراضية "n" — أي كولباك يُبنى بلا sort يُفك
        بالافتراضي، ورسالة قديمة (بلا الحقل) لا تُفجّر الفلتر (aiogram
        يبتلع unpack الناقص بلا تطابق — زر قديم خامل لا انهيار)."""
        from utils.callback_factories import SmmCatalogCallback
        assert SmmCatalogCallback(action="view", plat=0, cat=0,
                                  svc=0).sort == "n"
        assert SmmCatalogCallback(action="svc", plat=0, cat=0,
                                  page=0).sort == "n"
        from aiogram.types import CallbackQuery
        old_query = CallbackQuery.model_construct(
            id="q1", data="smm_cat:view:0:0:0:0")
        flt = SmmCatalogCallback.filter()
        assert await flt(old_query) is False, \
            "old-format callback must be inert (no crash, no match)"


# ══════════════════════════════════════════════════════════════════════════════
# 3 — أسوأ حالة الكولباكات المعدَّلة ≤ 64 بايت
# ══════════════════════════════════════════════════════════════════════════════

class TestCallbackPackLimits:

    def test_worst_case_catalog_callbacks_with_sort(self):
        from utils.callback_factories import SmmCatalogCallback
        for action in ("view", "buy", "svc", "cat", "plat"):
            data = SmmCatalogCallback(
                action=action, plat=999999, cat=999999, svc=999999,
                page=999999, ppage=999999, sort="d").pack()
            assert len(data) <= 64, f"{action}: {len(data)} bytes — {data}"

    def test_realistic_catalog_callback_with_sort_is_short(self):
        from utils.callback_factories import SmmCatalogCallback
        data = SmmCatalogCallback(
            action="view", plat=12, cat=3, svc=45, page=0, ppage=1,
            sort="d").pack()
        assert len(data) <= 30, f"realistic worst case ~30 chars: {data}"

    def test_worst_case_order_callback_with_page(self):
        from utils.callback_factories import SmmOrderCallback
        for action in ("view", "refresh", "cancel", "refill"):
            data = SmmOrderCallback(
                action=action, order_id=999999, page=999999).pack()
            assert len(data) <= 64, f"{action}: {len(data)} bytes — {data}"

    def test_worst_case_search_buy_callback(self):
        from utils.callback_factories import SmmSearchCallback
        data = SmmSearchCallback(
            action="buy", idx=999999, page=999999).pack()
        assert len(data) <= 64, f"{len(data)} bytes — {data}"
        parsed = SmmSearchCallback.unpack(data)
        assert parsed.action == "buy"
        # R13: كولباكات نتائج قديمة بلا حقول جديدة تُفك كما هي
        legacy = SmmSearchCallback.unpack("smm_search:view:0:0")
        assert (legacy.idx, legacy.page) == (0, 0)

    async def test_legacy_order_callback_default_page(self):
        from utils.callback_factories import SmmOrderCallback
        assert SmmOrderCallback(action="view", order_id=92).page == 0, \
            "R13: constructed order callbacks default to history page 0"
        from aiogram.types import CallbackQuery
        old_query = CallbackQuery.model_construct(
            id="q2", data="smm_ord:view:92")
        flt = SmmOrderCallback.filter()
        assert await flt(old_query) is False, \
            "old-format order callback must be inert (no crash, no match)"


# ══════════════════════════════════════════════════════════════════════════════
# 4 — الشراء بمعرف طويل من بطاقة البحث (P-38)
# ══════════════════════════════════════════════════════════════════════════════

class TestLongServiceIdBuy:

    async def test_search_card_buy_button_is_coords_not_id(
            self, smm_mock_db, monkeypatch):
        from modules.smm.handlers import smm_catalog_handlers as cat
        from modules.smm.services import provider_registry
        from utils.callback_factories import SmmSearchCallback

        provider = _make_provider(
            services=LONG_ID_SERVICES,
            service_infos={LONG_ID: _service_info(LONG_ID,
                                                 name="Long-ID Service")})
        monkeypatch.setitem(provider_registry._registry, "smmpro", provider)
        await smm_mock_db.add_user(telegram_id=111222, language="ar")

        state = make_state()
        await state.update_data(
            smm_search_ids=[LONG_ID],
            smm_search_names={LONG_ID: "Long-ID Service"},
            smm_search_svcs=[dict(s) for s in LONG_ID_SERVICES])
        cb = StrictCallback()
        await cat.smm_search_service_view(
            cb, SmmSearchCallback(action="view", idx=0, page=0), state)
        buy = [(t, d) for t, d in cb.buttons()
               if d.startswith("smm_search:buy:")]
        assert buy, "search card must carry a coords-encoded Buy button"
        assert LONG_ID not in buy[0][1], \
            "long id must NEVER travel inside callback_data"
        parsed = SmmSearchCallback.unpack(buy[0][1])
        assert (parsed.action, parsed.idx, parsed.page) == ("buy", 0, 0)

    async def test_long_id_purchasable_from_its_card(
            self, smm_mock_db, monkeypatch):
        """معرف 60 حرفاً (>56 حد القص القديم) يُشترى من بطاقة نتيجة
        البحث: الزر يحل المعرف الكامل من FSM لا من callback_data."""
        from modules.smm.handlers import smm_catalog_handlers as cat
        from modules.smm.services import provider_registry

        provider = _make_provider(
            services=LONG_ID_SERVICES,
            service_infos={LONG_ID: _service_info(LONG_ID,
                                                 name="Long-ID Service")})
        monkeypatch.setitem(provider_registry._registry, "smmpro", provider)
        await smm_mock_db.add_user(telegram_id=111222, language="ar")

        state = make_state()
        await state.update_data(
            smm_search_ids=[LONG_ID],
            smm_search_names={LONG_ID: "Long-ID Service"},
            smm_search_svcs=[dict(s) for s in LONG_ID_SERVICES])
        cb = StrictCallback("smm_search:buy:0:0")
        from utils.callback_factories import SmmSearchCallback
        await cat.smm_search_service_buy(
            cb, SmmSearchCallback(action="buy", idx=0, page=0), state)
        data = await state.get_data()
        assert data.get("service_id") == LONG_ID, \
            f"full untruncated id must reach the journey: {data.get('service_id')!r}"
        from modules.smm.handlers.smm_states import SmmState
        assert await state.get_state() == SmmState.waiting_link

    def test_render_service_card_requires_buy_callback(self):
        """صيغة ``smm_buy:{id}`` القاصّة أُسقطت كلياً من بنّاء البطاقة — فحص
        AST (لا f-string بادئتها smm_buy: في أي كود الملف)."""
        import ast
        import inspect
        from modules.smm.handlers import smm_catalog_handlers as cat

        tree = ast.parse(inspect.getsource(cat))
        fstring_prefixes = [
            node.values[0].value for node in ast.walk(tree)
            if isinstance(node, ast.JoinedStr) and node.values
            and isinstance(node.values[0], ast.Constant)
            and isinstance(node.values[0].value, str)]
        assert not any(p.startswith("smm_buy:") for p in fstring_prefixes), \
            "the truncating smm_buy: f-string must be gone from card building"
        # legacy handler يبقى لخدمة الرسائل القديمة القائمة (R13)
        assert inspect.isfunction(cat.smm_service_buy), \
            "the legacy smm_buy: handler must stay for old messages"


# ══════════════════════════════════════════════════════════════════════════════
# 5 — إحياء التعبئة refill من بيانات الطلب (P-56)
# ══════════════════════════════════════════════════════════════════════════════

class TestRefillRevival:

    async def test_execute_purchase_stores_capabilities(self, smm_mock_db,
                                                        monkeypatch):
        from modules.smm.services import provider_registry
        from modules.smm.services.smm_service import smm_service

        provider = _make_provider()
        provider.create_order = AsyncMock(return_value=MagicMock(
            provider_order_id="ext-777"))
        monkeypatch.setitem(provider_registry._registry, "smmpro", provider)
        await smm_mock_db.add_user(telegram_id=111222, balance=10000)
        result = await smm_service.execute_purchase(
            user_id=111222, service_id="10",
            service_name="IG", service_category="IG",
            link="https://instagram.com/x", quantity=1000,
            cost_cents=125, price_cents=250,
            service_refill=True, service_cancel=False,
        )
        assert result.status.value == "success"
        order = await smm_mock_db.get_smm_order(result.order_id)
        assert order.service_refill is True
        assert order.service_cancel is False

    async def test_summary_carries_capabilities(self, smm_mock_db):
        await smm_mock_db.add_smm_order(
            id=700, user_id=111222, status="COMPLETED",
            service_name="IG Followers")
        from database.models import SmmOrder
        from database.manager import db_manager
        from sqlalchemy import select
        async with db_manager.get_session() as session:
            result = await session.execute(
                select(SmmOrder).where(SmmOrder.id == 700))
            o = result.scalar_one()
            o.service_refill = True
            o.service_cancel = False
            await session.commit()
        from modules.smm.services.smm_service import smm_service
        summary = await smm_service.get_user_order(700, 111222)
        assert summary.service_refill is True
        assert summary.service_cancel is False

    async def test_refill_button_shows_only_for_capable_completed(
            self, smm_mock_db):
        from modules.smm.handlers.smm_user_keyboards import (
            build_active_order_keyboard,
        )
        capable = MagicMock(status="COMPLETED", id=1,
                            service_refill=True, service_cancel=True)
        markup = build_active_order_keyboard("ar", capable, cancel_enabled=True)
        buttons = _buttons_of(markup)
        assert any(d.startswith("smm_ord:refill:") for _, d in buttons), \
            "refill button must show for completed refill-capable order"
        assert any(d.startswith("smm_ord:refresh:") for _, d in buttons) is False

        # طلب مكتمل لخدمة لا تدعم refill (طلب أقدم من 0012) — لا زر تعبئة
        not_capable = MagicMock(status="COMPLETED", id=2,
                                service_refill=False, service_cancel=True)
        markup2 = build_active_order_keyboard("ar", not_capable,
                                              cancel_enabled=True)
        assert not any(d.startswith("smm_ord:refill:")
                       for _, d in _buttons_of(markup2)), \
            "refill button must NOT show when the order data says no"

    async def test_refill_button_works_for_capable_order(
            self, smm_mock_db, monkeypatch):
        """زر التعبئة يعمل: المعالج الميت يستدعي المزوّد ويحدّث العدّاد."""
        from modules.smm.services import provider_registry
        provider = _make_provider()
        provider.request_refill = AsyncMock(return_value=True)
        monkeypatch.setitem(provider_registry._registry, "smmpro", provider)
        await smm_mock_db.add_user(telegram_id=111222, balance=0)
        await smm_mock_db.add_smm_order(
            id=701, user_id=111222, status="COMPLETED",
            provider_order_id="ext-900", service_refill=True)

        from modules.smm.handlers import smm_user_input as inp
        from utils.callback_factories import SmmOrderCallback
        cb = StrictCallback()
        await inp.smm_refill(cb, SmmOrderCallback(action="refill", order_id=701))
        assert provider.request_refill.await_count == 1, \
            "the refill handler must reach the provider (was dead code)"
        order = await smm_mock_db.get_smm_order(701)
        assert order.refill_count == 1
        assert order.last_refill_at is not None
        assert cb.answer_calls, "user must get a refill answer"

    async def test_cancel_button_hidden_for_non_capable_service(
            self, smm_mock_db):
        from modules.smm.handlers.smm_user_keyboards import (
            build_active_order_keyboard,
        )
        # خدمة لا تدعم الإلغاء (service_cancel=False) + علم مفعّل + حالة
        # حية — كان الزر يظهر بغض النظر عن قدرة الخدمة
        order = MagicMock(status="IN_PROGRESS", id=3,
                           service_refill=False, service_cancel=False)
        markup = build_active_order_keyboard("ar", order, cancel_enabled=True)
        assert not any(d.startswith("smm_ord:cancel:")
                       for _, d in _buttons_of(markup)), \
            "cancel button must NOT show when the service lacks cancel"
        capable = MagicMock(status="IN_PROGRESS", id=4,
                            service_refill=False, service_cancel=True)
        markup2 = build_active_order_keyboard("ar", capable,
                                              cancel_enabled=True)
        assert any(d.startswith("smm_ord:cancel:")
                  for _, d in _buttons_of(markup2))

    async def test_order_view_no_longer_disables_refill(self, smm_mock_db):
        """القيمة اليدوية order.refill_capable = False أُسقطت — بطاقة
        الطلب تُبنى من بيانات الطلب مباشرة."""
        import inspect
        from modules.smm.handlers import smm_user_input as inp
        src = inspect.getsource(inp.smm_order_view)
        code_only = "".join(ln for ln in src.splitlines()
                            if not ln.strip().startswith("#"))
        assert "refill_capable" not in code_only, \
            "the manual refill_capable=False kill-switch must be gone"
        await smm_mock_db.add_user(telegram_id=111222, balance=0)
        await smm_mock_db.add_smm_order(
            id=702, user_id=111222, status="COMPLETED",
            provider_order_id="ext-901", service_refill=True)
        from modules.smm.handlers import smm_user_input as inp
        from utils.callback_factories import SmmOrderCallback
        cb = StrictCallback()
        await inp.smm_order_view(
            cb, SmmOrderCallback(action="view", order_id=702, page=2))
        assert any(d.startswith("smm_ord:refill:")
                   for _, d in cb.buttons()), \
            "completed refill-capable order card must show the refill button"


# ══════════════════════════════════════════════════════════════════════════════
# 6 — السجل: أزرار تفتح البطاقة + شارة آخر 50 + سطر i18n (P-14/P-53/P-75)
# ══════════════════════════════════════════════════════════════════════════════

class TestHistoryButtonsAndI18n:

    async def test_history_renders_order_buttons_with_page(self, smm_mock_db):
        await smm_mock_db.add_user(telegram_id=111222, balance=0)
        for oid in (91, 92):
            await smm_mock_db.add_smm_order(id=oid, user_id=111222,
                                            status="IN_PROGRESS")
        from modules.smm.handlers.smm_user_handlers import _render_history
        text, markup, page, pages = await _render_history(111222, 0, "ar")
        buttons = _buttons_of(markup)
        opens = [(t, d) for t, d in buttons
                 if d.startswith("smm_ord:view:")]
        assert len(opens) == 2, f"a button per order: {buttons}"
        for _, d in opens:
            assert d.endswith(":0"), "page 0 encoded on the view buttons"

    async def test_history_badge_last_50(self, smm_mock_db):
        await smm_mock_db.add_user(telegram_id=111222, balance=0)
        await smm_mock_db.add_smm_order(id=93, user_id=111222)
        from modules.smm.handlers.smm_user_handlers import _render_history
        text, _, _, _ = await _render_history(111222, 0, "ar")
        assert "50" in text and "آخر" in text, \
            f"the honest «last 50» badge must render: {text}"

    async def test_history_line_via_i18n_template(self, smm_mock_db):
        """سطر السجل يُبنى من مفتاح smm_history_line — نفس صيغة السطر
        القديمة حرفياً (أيقونة | خدمة ×كمية | سعر$)."""
        await smm_mock_db.add_user(telegram_id=111222, balance=0)
        await smm_mock_db.add_smm_order(id=94, user_id=111222,
                                        status="IN_PROGRESS",
                                        service_name="IG & Followers <HQ>",
                                        quantity=1000, price_cents=250)
        from modules.smm.handlers.smm_user_handlers import _render_history
        text, _, _, _ = await _render_history(111222, 0, "ar")
        assert "⏳ #94 | IG &amp; Followers &lt;HQ&gt; ×1000 | 2.50$" in text, \
            f"history line must match the i18n template (escaped): {text}"

    async def test_order_card_back_returns_to_same_history_page(
            self, smm_mock_db):
        from modules.smm.handlers.smm_user_keyboards import (
            build_active_order_keyboard,
        )
        order = MagicMock(status="IN_PROGRESS", id=95,
                          service_refill=False, service_cancel=True)
        markup = build_active_order_keyboard("ar", order, cancel_enabled=False,
                                             hist_page=3)
        buttons = _buttons_of(markup)
        backs = [d for t, d in buttons if d.startswith("smm_hist:")]
        assert backs == ["smm_hist:3"], \
            f"[رجوع] must return to the SAME history page: {buttons}"
        # [طلب جديد] وحده يذهب لـ smm_main
        assert any(d == "smm_main" for _, d in buttons)
        news = [d for t, d in buttons if d == "smm_main"]
        assert len(news) == 1, "exactly one new-order button"


# ══════════════════════════════════════════════════════════════════════════════
# 7 — شاشات الفشل السياقية (P-10/P-39)
# ══════════════════════════════════════════════════════════════════════════════

class TestContextualFailureScreens:

    async def _prepare_confirm_state(self, state, view_cb=None):
        from modules.smm.handlers.smm_states import SmmState
        await state.update_data(
            service_id="10",
            service_name="Instagram Followers [Real]",
            service_category="Instagram Followers",
            service_rate="1.25",
            service_min=100, service_max=100000,
            service_refill=True, service_cancel=False,
            target_link="https://instagram.com/x",
            quantity=1000, cost_cents=125, price_cents=250,
            price_lock_ts=datetime.now(timezone.utc).isoformat(),
            **({"smm_view_cb": view_cb} if view_cb else {}),
        )
        await state.set_state(SmmState.waiting_confirm)

    async def test_insufficient_balance_shows_wallet_and_back_to_service(
            self, smm_mock_db, monkeypatch):
        from modules.smm.services import provider_registry
        from modules.smm.services.smm_service import PurchaseStatus
        from modules.smm.handlers import smm_user_input as inp

        provider = _make_provider()
        monkeypatch.setitem(provider_registry._registry, "smmpro", provider)
        await smm_mock_db.add_user(telegram_id=111222, balance=100)

        guard = MagicMock()
        guard.acquire = AsyncMock(return_value=True)
        guard.release = AsyncMock()
        monkeypatch.setattr(inp, "get_idempotency_guard", lambda: guard)

        result = MagicMock(status=PurchaseStatus.INSUFFICIENT_USER_BALANCE,
                           error_i18n_key="smm_no_balance",
                           extra={"price": 250, "balance": 100})

        async def _fake_execute(**kwargs):
            return result
        from modules.smm.services import smm_service as svc_mod
        monkeypatch.setattr(svc_mod.smm_service, "execute_purchase",
                            _fake_execute)

        view_cb = "smm_cat:view:0:0:0:0:n"
        state = make_state()
        await self._prepare_confirm_state(state, view_cb=view_cb)
        cb = StrictCallback("smm_confirm_purchase")
        await inp.smm_confirm_purchase(cb, state, AsyncMock())
        buttons = cb.buttons()
        deposit = [d for t, d in buttons if d.startswith("wallet:deposit")]
        assert deposit, f"balance screen must carry [💳 charge wallet]: {buttons}"
        back = [d for t, d in buttons if d == view_cb]
        assert back, "balance screen must carry [رجوع للخدمة] to the service card"
        # استرجاع وجهة العرض — [رجوع للخدمة] يعمل بعد مسح الرحلة
        data = await state.get_data()
        assert data.get("smm_view_cb") == view_cb

    async def test_provider_error_shows_retry_and_restores_journey(
            self, smm_mock_db, monkeypatch):
        from modules.smm.services import provider_registry
        from modules.smm.services.smm_service import PurchaseStatus
        from modules.smm.handlers import smm_user_input as inp
        from modules.smm.handlers.smm_states import SmmState

        provider = _make_provider()
        monkeypatch.setitem(provider_registry._registry, "smmpro", provider)
        await smm_mock_db.add_user(telegram_id=111222, balance=10000)

        guard = MagicMock()
        guard.acquire = AsyncMock(return_value=True)
        guard.release = AsyncMock()
        monkeypatch.setattr(inp, "get_idempotency_guard", lambda: guard)

        result = MagicMock(status=PurchaseStatus.PROVIDER_ERROR,
                           error_i18n_key="smm_purchase_error", extra={})

        async def _fake_execute(**kwargs):
            return result
        from modules.smm.services import smm_service as svc_mod
        monkeypatch.setattr(svc_mod.smm_service, "execute_purchase",
                            _fake_execute)

        state = make_state()
        await self._prepare_confirm_state(state, view_cb="smm_cat:view:0:0:0:0:n")
        cb = StrictCallback("smm_confirm_purchase")
        await inp.smm_confirm_purchase(cb, state, AsyncMock())
        buttons = cb.buttons()
        retry = [d for t, d in buttons if d == "smm_confirm_purchase"]
        assert retry, f"provider-failure screen must carry a retry button: {buttons}"
        assert any(d.startswith("main_menu:") for _, d in buttons), \
            "provider-failure screen must carry the home row"
        # الرحلة استُرجعت لإعادة المحاولة — الحجز مُحرَّر والحالة تأكيد
        assert guard.release.await_count == 1, "guard released on failure"
        assert await state.get_state() == SmmState.waiting_confirm
        data = await state.get_data()
        assert data.get("service_id") == "10"
        assert data.get("quantity") == 1000

    async def test_provider_balance_failure_shows_retry(
            self, smm_mock_db, monkeypatch):
        from modules.smm.services import provider_registry
        from modules.smm.services.smm_service import PurchaseStatus
        from modules.smm.handlers import smm_user_input as inp

        provider = _make_provider()
        monkeypatch.setitem(provider_registry._registry, "smmpro", provider)
        await smm_mock_db.add_user(telegram_id=111222, balance=10000)

        guard = MagicMock()
        guard.acquire = AsyncMock(return_value=True)
        guard.release = AsyncMock()
        monkeypatch.setattr(inp, "get_idempotency_guard", lambda: guard)

        result = MagicMock(
            status=PurchaseStatus.INSUFFICIENT_PROVIDER_BALANCE,
            error_i18n_key="smm_service_unavailable",
            extra={"provider_balance": 0, "required": 2.5})

        async def _fake_execute(**kwargs):
            return result
        from modules.smm.services import smm_service as svc_mod
        monkeypatch.setattr(svc_mod.smm_service, "execute_purchase",
                            _fake_execute)

        state = make_state()
        await self._prepare_confirm_state(state)
        cb = StrictCallback("smm_confirm_purchase")
        await inp.smm_confirm_purchase(cb, state, AsyncMock())
        buttons = cb.buttons()
        assert any(d == "smm_confirm_purchase" for _, d in buttons), \
            f"provider-balance failure must offer retry: {buttons}"

    async def test_quantity_preset_failure_is_a_toast_not_replacement(
            self, smm_mock_db, monkeypatch):
        """P-39: فشل سعر الكمية الجاهزة = toast واحدة + لوحة الكميات
        الحية تبقى (لا edit_text يستبدلها)."""
        from modules.smm.handlers import smm_catalog_handlers as cat
        from modules.smm.handlers import smm_user_handlers as uh
        from utils.callback_factories import SmmQtyCallback
        from utils.translations import get_text

        async def _failing_finalize(message, state, quantity, lang):
            return False
        monkeypatch.setattr(uh, "_finalize_quantity", _failing_finalize)

        state = make_state()
        await self._prepare_confirm_state(state)
        from modules.smm.handlers.smm_states import SmmState
        await state.set_state(SmmState.waiting_quantity)
        cb = StrictCallback()
        await cat.smm_quantity_preset(cb, SmmQtyCallback(quantity=1000), state)
        # toast واحدة فقط (R14) بنص فشل السعر — لا استبدال للوحة الكميات
        assert cb.answer_calls == \
            [(get_text("smm_fetch_price_error", "ar"), False)], \
            f"failure must surface as a single toast: {cb.answer_calls}"
        assert not cb.edited, \
            "the live quantity panel must NOT be replaced on failure"


# ══════════════════════════════════════════════════════════════════════════════
# 8 — رجوع الكمية/التأكيد لبطاقة الخدمة (P-03)
# ══════════════════════════════════════════════════════════════════════════════

class TestQuantityConfirmBackToService:

    def test_confirm_keyboard_back_is_view_cb(self):
        from modules.smm.handlers.smm_user_keyboards import (
            build_confirm_keyboard,
        )
        view_cb = "smm_cat:view:0:0:0:0:n"
        markup = build_confirm_keyboard("ar", view_cb=view_cb)
        buttons = _buttons_of(markup)
        assert (None, view_cb) in [(None, d) for _, d in buttons]
        assert any(d == view_cb for _, d in buttons), \
            f"confirm back button must return to the service card: {buttons}"
        # بلا view_cb (رحلة inline) — السلوك القائم smm_main
        markup2 = build_confirm_keyboard("ar")
        assert any(d == "smm_main" for _, d in _buttons_of(markup2))

    def test_presets_keyboard_back_is_view_cb(self):
        from modules.smm.handlers.smm_user_keyboards import (
            build_quantity_presets_keyboard,
        )
        view_cb = "smm_search:view:2:0"
        markup = build_quantity_presets_keyboard(
            "ar", 100, 100000, view_cb=view_cb)
        assert any(d == view_cb for _, d in _buttons_of(markup))
        markup2 = build_quantity_presets_keyboard("ar", 100, 100000)
        assert any(d == "smm_main" for _, d in _buttons_of(markup2))

    async def test_finalize_passes_view_cb_to_confirm_keyboard(self):
        from modules.smm.handlers.smm_user_handlers import _finalize_quantity
        state = make_state()
        await state.update_data(
            service_id="10", service_name="SVC", service_rate="1.25",
            service_min=100, service_max=100000,
            target_link="https://instagram.com/x",
            smm_view_cb="smm_cat:view:0:0:0:0:n")
        message = FakeMessage()
        ok = await _finalize_quantity(message, state, 1000, "ar")
        assert ok
        markup = message.edited[-1][1]
        assert any(d == "smm_cat:view:0:0:0:0:n"
                   for _, d in _buttons_of(markup)), \
            "confirm screen back button must carry the service-card view_cb"


# ══════════════════════════════════════════════════════════════════════════════
# 9 — قفل السعر الموحَّد عبر KV (P-47 / المهمة 1.8)
# ══════════════════════════════════════════════════════════════════════════════

class TestUnifiedPriceLock:

    async def test_reader_default_and_override(self, smm_mock_db):
        from utils.price_lock import read_price_lock_seconds
        # الافتراضي الموحَّد 300 (لا إعداد مضبوط)
        assert await read_price_lock_seconds() == 300
        from services.settings_service import settings_service
        await settings_service.set_setting("smm_price_lock_seconds", "600",
                                           admin_id=1)
        # قابلية الإرجاع إلى 600 من الإعدادات
        assert await read_price_lock_seconds() == 600
        await settings_service.set_setting("smm_price_lock_seconds", "99999",
                                           admin_id=1)
        # السقف 3600
        assert await read_price_lock_seconds() == 3600

    async def test_sms_reads_the_unified_kv_key(self):
        """وحدة SMS تقرأ القيمة الفعلية من القارئ الموحَّد — لا الثابت."""
        import inspect
        from modules.sms.handlers import sms_user_input
        src = inspect.getsource(sms_user_input.sms_confirm_purchase)
        assert "read_price_lock_seconds()" in src, \
            "SMS confirm must read the unified KV reader (not the constant)"
        assert "PRICE_LOCK_SECONDS" not in src, \
            "the local constant must not drive the SMS lock anymore"

    async def test_smm_reader_delegates_to_shared_reader(self):
        from modules.smm.handlers.smm_user_handlers import (
            _read_price_lock_seconds,
        )
        from utils import price_lock as pl
        assert await _read_price_lock_seconds() == \
            await pl.read_price_lock_seconds() == 300


# ══════════════════════════════════════════════════════════════════════════════
# 10 — اتساق المزوّد في مسار inline + المطالبة المفردة (P-61/P-78)
# ══════════════════════════════════════════════════════════════════════════════

def _inline_query(query: str, uid: int = 111222) -> InlineQuery:
    inline = InlineQuery.model_construct(
        id="iq1", from_user=AiogramUser.model_construct(
            id=uid, is_bot=False, first_name="SMM"),
        query=query)
    object.__setattr__(inline, "answer", AsyncMock())
    return inline


def _chosen(result_id: str, uid: int = 111222,
            inline_message_id: str = "inline-msg-1") -> ChosenInlineResult:
    return ChosenInlineResult.model_construct(
        result_id=result_id,
        from_user=AiogramUser.model_construct(
            id=uid, is_bot=False, first_name="SMM"),
        query="smm:insta", inline_message_id=inline_message_id)


class TestInlineProviderConsistency:

    async def test_inline_search_uses_selected_provider(self, smm_mock_db,
                                                        monkeypatch):
        from modules.smm.services import provider_registry
        from modules.smm.handlers import smm_user_handlers as uh

        prov2_services = [
            {"service": "77", "name": "Prov2 Followers",
             "category": "Instagram Followers", "rate": "9.99",
             "min": "100", "max": "10000"},
        ]
        provider2 = _make_provider("prov2", services=prov2_services)
        default = _make_provider("smmpro")
        monkeypatch.setitem(provider_registry._registry, "smmpro", default)
        monkeypatch.setitem(provider_registry._registry, "prov2", provider2)
        await smm_mock_db.add_user(telegram_id=111222, language="ar")

        state = make_state()
        await state.update_data(selected_provider_id="prov2")
        inline = _inline_query("smm:followers")
        await uh.smm_inline_search(inline, state)
        assert provider2.get_services.await_count >= 1, \
            "inline search must use the SELECTED provider's catalog"
        assert default.get_services.await_count == 0, \
            "inline search must NOT fall back to the default provider"
        results = inline.answer.call_args.args[0]
        assert any(r.id == "77" for r in results), \
            f"results must come from prov2: {[r.id for r in results]}"

    async def test_chosen_service_uses_selected_provider(self, smm_mock_db,
                                                         monkeypatch):
        from modules.smm.services import provider_registry
        from modules.smm.handlers import smm_user_handlers as uh

        provider2 = _make_provider("prov2", services=[dict(RICH_SERVICES[0])])
        provider2.get_service = AsyncMock(
            side_effect=lambda sid: _service_info(sid))
        default = _make_provider("smmpro")
        monkeypatch.setitem(provider_registry._registry, "smmpro", default)
        monkeypatch.setitem(provider_registry._registry, "prov2", provider2)
        await smm_mock_db.add_user(telegram_id=111222, language="ar")

        state = make_state()
        await state.update_data(selected_provider_id="prov2")
        bot = AsyncMock()
        await uh.smm_chosen_service(_chosen("10"), state, bot)
        assert provider2.get_service.await_count == 1, \
            "chosen inline service must resolve via the SELECTED provider"
        assert default.get_service.await_count == 0
        data = await state.get_data()
        assert data.get("service_id") == "10"

    async def test_chosen_failure_releases_intermediate_inline_message(
            self, smm_mock_db, monkeypatch):
        from modules.smm.services import provider_registry
        from modules.smm.handlers import smm_user_handlers as uh

        broken = _make_provider("smmbroken")
        broken.get_service = AsyncMock(side_effect=RuntimeError("boom"))
        monkeypatch.setitem(provider_registry._registry,
                            "smmbroken", broken)
        await smm_mock_db.add_user(telegram_id=111222, language="ar")

        state = make_state()
        await state.update_data(selected_provider_id="smmbroken")
        bot = AsyncMock()
        await uh.smm_chosen_service(_chosen("10"), state, bot)
        # الرسالة الوسيطة «⏳ ...» حُرِّرت إلى رسالة خطأ واضحة
        assert bot.edit_message_text.await_count == 1
        kwargs = bot.edit_message_text.call_args.kwargs
        assert kwargs.get("inline_message_id") == "inline-msg-1"
        assert "تعذر" in str(kwargs.get("text")), \
            f"intermediate inline message must be released to a clear error: {kwargs}"

    async def test_no_duplicate_link_prompt_on_origin(self, smm_mock_db,
                                                      monkeypatch):
        """P-78: نجاح تعديل رسالة الinline يكفي — رسالة الأصل (قائمة
        smm_main) لا تُعدَّل بنفس النص."""
        from modules.smm.services import provider_registry
        from modules.smm.handlers import smm_user_handlers as uh

        provider = _make_provider()
        monkeypatch.setitem(provider_registry._registry, "smmpro", provider)
        await smm_mock_db.add_user(telegram_id=111222, language="ar")

        state = make_state()
        await state.update_data(selected_provider_id="smmpro",
                                smm_origin_chat_id=111222,
                                smm_origin_msg_id=42)
        bot = AsyncMock()
        await uh.smm_chosen_service(_chosen("10"), state, bot)
        # تعديل واحد فقط — رسالة الinline (الأقرب للاختيار)
        assert bot.edit_message_text.await_count == 1
        assert "inline_message_id" in bot.edit_message_text.call_args.kwargs
        # رسالة الأصل لم تُمس + لا إرسال جديد
        assert bot.send_message.await_count == 0


# ══════════════════════════════════════════════════════════════════════════════
# 11 — انقطاع المزوّد الصادق على مستوى الشاشات (P-62)
# ══════════════════════════════════════════════════════════════════════════════

class TestHonestOutageScreens:

    async def test_browse_outage_shows_retry_not_empty_catalog(
            self, smm_mock_db, monkeypatch):
        from modules.smm.services import provider_registry
        from modules.smm.handlers import smm_catalog_handlers as cat

        down = _make_provider("smmdown")
        down.get_services = AsyncMock(side_effect=RuntimeError("connection"))
        monkeypatch.setitem(provider_registry._registry, "smmdown", down)
        await smm_mock_db.add_user(telegram_id=111222, language="ar")

        state = make_state()
        await state.update_data(selected_provider_id="smmdown")
        cb = StrictCallback("smm_browse")
        await cat.smm_browse(cb, state)
        text = str(cb.edited[-1][0])
        assert "غير متاحة" in text, \
            f"outage must surface the unavailability message: {text}"
        assert "0 منصة" not in text, "must never show an empty «0 platforms» catalog"
        buttons = cb.buttons()
        assert any(d == "smm_browse" for _, d in buttons), \
            f"outage screen must carry a retry button: {buttons}"
        assert any(d.startswith("main_menu:") for _, d in buttons)


# ══════════════════════════════════════════════════════════════════════════════
# 12 — أزرار نهاية مسار الإلغاء (P-74)
# ══════════════════════════════════════════════════════════════════════════════

class TestCancelEndScreens:

    async def test_cancel_api_failed_screen_has_buttons(self, smm_mock_db,
                                                        monkeypatch):
        from modules.smm.services import provider_registry
        from modules.smm.handlers import smm_user_input as inp

        provider = _make_provider()
        provider.try_cancel = AsyncMock(return_value=False)
        provider.get_order_status = AsyncMock(side_effect=RuntimeError("x"))
        monkeypatch.setitem(provider_registry._registry, "smmpro", provider)
        await smm_mock_db.add_user(telegram_id=111222, balance=0)
        await smm_mock_db.add_smm_order(id=801, user_id=111222,
                                        status="IN_PROGRESS",
                                        provider_order_id="ext-801")

        from utils.callback_factories import SmmOrderCallback
        cb = StrictCallback()
        await inp.smm_cancel(cb, SmmOrderCallback(action="cancel", order_id=801))
        buttons = cb.buttons()
        assert any(d == "smm_history" for _, d in buttons), \
            f"cancel-failure screen must carry [📦 طلباتي]: {buttons}"
        assert any(d.startswith("main_menu:") for _, d in buttons)

    async def test_cancel_success_screen_has_buttons(self, smm_mock_db,
                                                     monkeypatch):
        from modules.smm.services import provider_registry
        from modules.smm.handlers import smm_user_input as inp

        provider = _make_provider()
        provider.try_cancel = AsyncMock(return_value=True)
        monkeypatch.setitem(provider_registry._registry, "smmpro", provider)
        await smm_mock_db.add_user(telegram_id=111222, balance=0)
        await smm_mock_db.add_smm_order(id=802, user_id=111222,
                                        status="IN_PROGRESS",
                                        provider_order_id="ext-802")

        from utils.callback_factories import SmmOrderCallback
        cb = StrictCallback()
        await inp.smm_cancel(cb, SmmOrderCallback(action="cancel", order_id=802))
        buttons = cb.buttons()
        assert any(d == "smm_history" for _, d in buttons), \
            f"cancel-success screen must carry [📦 طلباتي]: {buttons}"
        assert any(d.startswith("main_menu:") for _, d in buttons)
        # الاسترداد تم فعلاً (استرداد كامل)
        from modules.smm.services.smm_service import smm_service
        order = await smm_service.get_user_order(802, 111222)
        assert order.status == "CANCELLED"
