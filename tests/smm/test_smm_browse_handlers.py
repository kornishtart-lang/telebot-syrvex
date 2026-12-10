"""tests/smm/test_smm_browse_handlers.py — [HOTFIX-3] اختبارات معالجات التصفّح
والبحث النصي داخل البوت وشراء من بطاقة الخدمة وأزرار الكميات الجاهزة.

تثبيت سلوك «المسار الرئيسي المنظَّم» الذي كان مفقوداً كلياً (البحث inline كان
المسار الوحيد) + عقد «سعر البيع فقط في كل شاشة يراها العميل».
"""
from __future__ import annotations

import sys
import os
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

BOT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if BOT_ROOT not in sys.path:
    sys.path.insert(0, BOT_ROOT)


# ── عينة خدمات غنية (3 منصات × فئات متعددة) ───────────────────────────────

RICH_SERVICES = [
    {"service": "10", "name": "Instagram Followers [Real]", "category": "Instagram Followers",
     "rate": "1.25", "min": "100", "max": "100000", "refill": True, "cancel": False},
    {"service": "11", "name": "Instagram Likes [Fast]", "category": "Instagram Likes",
     "rate": "0.20", "min": "50", "max": "50000", "refill": False, "cancel": True},
    {"service": "25", "name": "TikTok Followers HQ", "category": "TikTok Followers",
     "rate": "1.10", "min": "50", "max": "20000", "refill": True, "cancel": False},
    {"service": "30", "name": "TikTok Views Instant", "category": "TikTok Views",
     "rate": "0.05", "min": "100", "max": "10000000", "refill": False, "cancel": False},
    {"service": "42", "name": "YouTube Views HQ", "category": "YouTube Views",
     "rate": "0.80", "min": "500", "max": "500000", "refill": False, "cancel": False},
]


def _service_info(service_id: str = "10", rate: str = "1.25"):
    from modules.smm.services.smm_types import SmmServiceInfo
    return SmmServiceInfo(
        service_id=service_id,
        name="Instagram Followers [Real]" if service_id == "10" else "SVC",
        category="Instagram Followers" if service_id == "10" else "Cat",
        rate=Decimal(rate),
        min_quantity=100,
        max_quantity=100000,
        refill=True, cancel=False, dripfeed=False,
    )


@pytest.fixture
def browse_provider():
    """مزوّد وهمي بخدمات RICH_SERVICES + بطاقات خدمات صارمة."""
    p = AsyncMock()
    p.provider_id = "smmpro"
    p.display_name = "SMM PRO"
    p.get_services = AsyncMock(return_value=list(RICH_SERVICES))
    p.get_service = AsyncMock(side_effect=lambda sid: _service_info(sid))
    return p


@pytest_asyncio.fixture
async def browse_env(smm_mock_db, browse_provider, smm_mock_callback,
                     smm_mock_state, monkeypatch):
    """تسجيل المزوّد الوهمي كسجل الافتراضي + مستخدم حقيقي في DB."""
    from modules.smm.services import provider_registry
    monkeypatch.setitem(provider_registry._registry, "smmpro", browse_provider)
    await smm_mock_db.add_user(telegram_id=111222, language="ar")
    return browse_provider, smm_mock_callback, smm_mock_state


# ══════════════════════════════════════════════════════════════════════════════
# 1 — شاشة المنصات (جذر التصفّح المنظَّم)
# ══════════════════════════════════════════════════════════════════════════════

class TestPlatformsScreen:

    async def test_platforms_screen_renders_organized_buttons(self, browse_env):
        """زر «تصفّح الخدمات» يفتح شاشة منصات منظَّمة (لا بحث inline وحيد)."""
        from modules.smm.handlers import smm_catalog_handlers as cat

        _, cb, state = browse_env
        await cat.smm_browse(cb, state)
        assert cb.message.edit_text.called
        text = str(cb.message.edit_text.call_args_list[-1].args[0])
        assert "اختر المنصة" in text, f"platforms screen must render, got: {text}"
        markup = cb.message.edit_text.call_args_list[-1].kwargs.get("reply_markup")
        assert markup is not None
        buttons = [b for row in markup.inline_keyboard for b in row]
        plat_buttons = [b for b in buttons if b.callback_data.startswith("smm_cat:cat:")]
        assert len(plat_buttons) == 3, \
            f"3 platforms (Instagram/TikTok/YouTube), got {len(plat_buttons)}"
        texts = [b.text for b in plat_buttons]
        assert any("Instagram" in t for t in texts)
        assert any("TikTok" in t for t in texts), "platform names must be visible"
        assert any("(2)" in t for t in texts), "platform service counts shown"

    async def test_platforms_alphabetical_with_counts(self, browse_env):
        from modules.smm.services.catalog import build_catalog
        catalog = build_catalog(RICH_SERVICES)
        platforms = [node["platform"] for node in catalog]
        assert platforms == ["Instagram", "TikTok", "YouTube"]


# ══════════════════════════════════════════════════════════════════════════════
# 2 — شاشة الفئات ثم الخدمات
# ══════════════════════════════════════════════════════════════════════════════

class TestCategoryAndServicesScreens:

    async def test_categories_screen(self, browse_env):
        from modules.smm.handlers import smm_catalog_handlers as cat
        from utils.callback_factories import SmmCatalogCallback

        _, cb, state = browse_env
        # Instagram = الفهرس 0 بعد الفرز الأبجدي
        await cat.smm_browse_categories(
            cb, SmmCatalogCallback(action="cat", plat=0), state)
        assert cb.message.edit_text.called
        markup = cb.message.edit_text.call_args_list[-1].kwargs["reply_markup"]
        buttons = [b for row in markup.inline_keyboard for b in row]
        svc_buttons = [b for b in buttons if b.callback_data.startswith("smm_cat:svc:")]
        assert len(svc_buttons) == 2, \
            f"Instagram has 2 categories (Followers/Likes), got {len(svc_buttons)}"

    async def test_services_screen_shows_service_names(self, browse_env):
        from modules.smm.handlers import smm_catalog_handlers as cat
        from utils.callback_factories import SmmCatalogCallback

        _, cb, state = browse_env
        await cat.smm_browse_services(
            cb, SmmCatalogCallback(action="svc", plat=0, cat=0), state)
        assert cb.message.edit_text.called
        markup = cb.message.edit_text.call_args_list[-1].kwargs["reply_markup"]
        assert any("Instagram Followers" in b.text for row in markup.inline_keyboard
                   for b in row), "service names must be on the buttons"


# ══════════════════════════════════════════════════════════════════════════════
# 3 — بطاقة الخدمة: سعر البيع فقط (لا سعر المزوّد)
# ══════════════════════════════════════════════════════════════════════════════

class TestServiceCardSellPrice:

    async def test_card_shows_sell_price_not_provider_rate(self, browse_env, smm_mock_db):
        """rate=1.25 (سعر المزوّد) → البطاقة تعرض 2.50$ (بالافتراضي ×2.0) —
        سعر المزوّد الخام لا يظهر للعميل."""
        from modules.smm.handlers import smm_catalog_handlers as cat
        from utils.callback_factories import SmmCatalogCallback

        _, cb, state = browse_env
        await cat.smm_service_view(
            cb, SmmCatalogCallback(action="view", plat=0, cat=0, svc=0), state)
        assert cb.message.edit_text.called
        text = str(cb.message.edit_text.call_args_list[-1].args[0])
        assert "2.50$" in text, \
            f"sell price must be 2.50$ (1.25 × 2.0), got: {text}"
        assert "1.25$" not in text, \
            "raw provider rate must NEVER be shown to the customer"
        markup = cb.message.edit_text.call_args_list[-1].kwargs["reply_markup"]
        # [NAV-CAT v3.0 / P0-0.8] زر الشراء من بطاقة الكتالوج صار يحمل
        # إحداثيات البطاقة (action="buy") — كي تحمل مطالبة الرابط إلغاءاً
        # يعود لنفس البطاقة (smm_buy:{id} يبقى لمساري البحث/legacy).
        buy = [b for row in markup.inline_keyboard for b in row
               if b.callback_data.startswith("smm_cat:buy:")]
        assert buy, "service card must carry a catalog Buy button (smm_cat:buy:...)"
        # صف [🏠 الرئيسية] على بطاقة العمق ≥4 (R3)
        assert any(b.callback_data == "main_menu:back_to_main"
                   for row in markup.inline_keyboard for b in row), \
            "service card must carry the home row"

    async def test_card_respects_custom_margin(self, browse_env, smm_mock_db):
        """هامش ×1.3 من اللوحة → البطاقة تعرض 1.63$ (ceil(125×1.3)=163س)."""
        from services.settings_service import settings_service
        from modules.smm.handlers import smm_catalog_handlers as cat
        from utils.callback_factories import SmmCatalogCallback

        await settings_service.set_setting("smm_profit_multiplier", "1.3", admin_id=1)
        _, cb, state = browse_env
        await cat.smm_service_view(
            cb, SmmCatalogCallback(action="view", plat=0, cat=0, svc=0), state)
        text = str(cb.message.edit_text.call_args_list[-1].args[0])
        assert "1.63$" in text, f"1.25 × 1.3 → 1.63$, got: {text}"


# ══════════════════════════════════════════════════════════════════════════════
# 4 — بدء الشراء من بطاقة الخدمة (رحلة الرابط)
# ══════════════════════════════════════════════════════════════════════════════

class TestBeginPurchase:

    async def test_buy_button_starts_link_journey(self, browse_env):
        from modules.smm.handlers import smm_catalog_handlers as cat
        from modules.smm.handlers.smm_states import SmmState

        _, cb, state = browse_env
        cb.data = "smm_buy:10"
        await cat.smm_service_buy(cb, state)
        # FSM: بيانات الخدمة + حالة انتظار الرابط (نفس رحلة الinline الحرفية)
        stored = await state.get_data()
        assert stored.get("service_id") == "10"
        assert stored.get("service_rate") == "1.25"
        assert stored.get("service_min") == 100 and stored.get("service_max") == 100000
        state.set_state.assert_any_call(SmmState.waiting_link)
        assert cb.message.edit_text.called
        prompt = str(cb.message.edit_text.call_args_list[-1].args[0])
        assert "Instagram Followers" in prompt, \
            "link prompt must remind which service is being purchased"


# ══════════════════════════════════════════════════════════════════════════════
# 5 — البحث النصي داخل البوت (مرادفات عربية)
# ══════════════════════════════════════════════════════════════════════════════

class TestInBotSearch:

    async def _run_search(self, browse_env, query: str):
        from modules.smm.handlers import smm_catalog_handlers as cat
        from aiogram.types import Message, Chat, User as AiogramUser

        _, cb, state = browse_env
        # رسالة aiogram حقيقية (حارس isinstance داخل المعالج) بأساليب وهمية
        message = Message.model_construct(
            message_id=7,
            date=None,
            chat=Chat.model_construct(id=111222, type="private"),
            from_user=AiogramUser.model_construct(
                id=111222, is_bot=False, first_name="SMM"),
            text=query,
        )
        object.__setattr__(message, "answer", AsyncMock())
        object.__setattr__(message, "edit_text", AsyncMock())
        await cat.smm_search_receive(message, state)
        return message, state

    async def test_arabic_search_finds_service(self, browse_env):
        """«متابعين انستغرام» → Instagram Followers — بحث داخل البوت بلغة
        العميل بلا كتابة اسم البوت أو أي بادئة."""
        message, state = await self._run_search(browse_env, "متابعين انستغرام")
        stored = await state.get_data()
        assert stored.get("smm_search_ids") == ["10"], \
            f"Arabic search must find service 10, got {stored.get('smm_search_ids')}"
        assert message.edit_text.called
        text = str(message.edit_text.call_args_list[-1].args[0])
        assert "متابعين انستغرام" in text, "results title echoes the query"
        markup = message.edit_text.call_args_list[-1].kwargs["reply_markup"]
        assert any(b.callback_data.startswith("smm_search:view:")
                   for row in markup.inline_keyboard for b in row), \
            "result buttons must navigate to the service card"

    async def test_english_search_finds_service(self, browse_env):
        message, state = await self._run_search(browse_env, "tiktok views")
        stored = await state.get_data()
        assert stored.get("smm_search_ids") == ["30"]

    async def test_no_results_renders_friendly_message(self, browse_env):
        message, state = await self._run_search(browse_env, "zzzz-nothing")
        stored = await state.get_data()
        assert stored.get("smm_search_ids") == []
        assert message.answer.called  # رسالة «لا نتائج» بأزرار بحث جديد/رجوع

    async def test_search_state_cleared_after_results(self, browse_env):
        """بعد عرض النتائج لا تُبتلع رسائل المستخدم التالية (الحالة None)."""
        message, state = await self._run_search(browse_env, "followers")
        state.set_state.assert_any_call(None)


# ══════════════════════════════════════════════════════════════════════════════
# 6 — أزرار الكميات الجاهزة (بضغطة واحدة)
# ══════════════════════════════════════════════════════════════════════════════

class TestQuantityPreset:

    async def _prepare_state(self, state):
        await state.update_data(
            service_id="10",
            service_name="Instagram Followers [Real]",
            service_category="Instagram Followers",
            service_rate="1.25",
            service_min=100,
            service_max=100000,
            service_refill=True,
            service_cancel=False,
            target_link="https://instagram.com/test",
        )

    async def test_preset_sets_price_and_confirm(self, browse_env):
        """زر 1000 → سعر = ceil(125س × 2.0) = 250س = 2.50$ وبطاقة تأكيد."""
        from modules.smm.handlers import smm_catalog_handlers as cat
        from modules.smm.handlers.smm_states import SmmState
        from utils.callback_factories import SmmQtyCallback

        _, cb, state = browse_env
        await self._prepare_state(state)
        await cat.smm_quantity_preset(cb, SmmQtyCallback(quantity=1000), state)
        stored = await state.get_data()
        assert stored.get("quantity") == 1000
        assert stored.get("cost_cents") == 125
        assert stored.get("price_cents") == 250, \
            f"price must apply the margin (125×2.0), got {stored.get('price_cents')}"
        state.set_state.assert_any_call(SmmState.waiting_confirm)
        assert cb.message.edit_text.called
        text = str(cb.message.edit_text.call_args_list[-1].args[0])
        assert "2.50$" in text, f"confirm card must show 2.50$, got: {text}"

    async def test_preset_out_of_range_rejected(self, browse_env):
        """زر كمية خارج حدود الخدمة (100–100000) → رفض بلا تغيير حالة."""
        from modules.smm.handlers import smm_catalog_handlers as cat
        from utils.callback_factories import SmmQtyCallback

        _, cb, state = browse_env
        await self._prepare_state(state)
        await cat.smm_quantity_preset(cb, SmmQtyCallback(quantity=999999), state)
        stored = await state.get_data()
        assert "quantity" not in stored, "out-of-range preset must be rejected"
        assert cb.answer.called  # تنبيه للمستخدم


# ══════════════════════════════════════════════════════════════════════════════
# 7 — الاستعلام الفارغ للinline: منظَّم بترتيب المنصات الشائعة
# ══════════════════════════════════════════════════════════════════════════════

class TestInlinePopularOrganized:

    async def test_empty_query_popular_organized(self, browse_provider):
        from modules.smm.handlers.smm_user_handlers import _inline_popular

        picked = await _inline_popular(RICH_SERVICES)
        assert picked, "empty query must show organized popular services"
        assert len(picked) <= 15
        # أول ثلاث من Instagram (المنصة الأشهر أولاً)
        assert all("Instagram" in str(s.get("category")) for s in picked[:2])
        # لا تكرار
        ids = [str(s.get("service")) for s in picked]
        assert len(ids) == len(set(ids)), "no duplicate services in popular list"
