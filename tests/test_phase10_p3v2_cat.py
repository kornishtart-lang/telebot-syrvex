"""
tests/test_phase10_p3v2_cat.py — [PHASE_10.P3v2 / الموجة 4 / CAT] بحث
الألعاب (مهمة جديدة في V2 — استجابة لبند المنافس «زر بحث عن اللعبة»).

معايير قبول CAT المغطاة:

  1) «موبايل» يجد موبايل ليجندز (اسم عربي جزئي).
  2) «mlbb» يجدها (كود اللعبة عبر GAME_NAMES_AR).
  3) «zzz» تعرض لا-نتائج مهذبة.
  4) زر البحث يعمل من كل الشاشات (الأقسام الجذرية + كل شاشات الأقسام
     — [NAV-CAT v3.0 / المرحلة 2 — 2.3] عُمّم على اليدوية أيضاً).
  5) أسماء الباقات تجد لعبتها («Twilight» ← قسم MLBB).
  6) الأمان: الوسم مهرب في الصدى، الاستعلام محدود، الرسائل غير النصية
     لا تقتل الحالة، وزر الإلغاء يمسحها.
  7) RBAC: search_open/search_cancel مسجلان في الخريطتين (الخط الأحمر 12).
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.fsm.storage.base import StorageKey


# ── أحداث مزيفة ─────────────────────────────────────────────────────────────

class FakeMessage:
    def __init__(self, text=None):
        self.text = text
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
    return FSMContext(storage=MemoryStorage(),
                      key=StorageKey(bot_id=1, chat_id=1, user_id=1))


def _user(language="ar"):
    return SimpleNamespace(telegram_id=991, balance=0, language=language)


def _buttons(kb):
    return [(b.text, b.callback_data)
            for row in kb.inline_keyboard for b in row]


# ── fixtures ────────────────────────────────────────────────────────────────

@pytest.fixture
def store():
    """جذر مُدار + لعبتان (أسماء عربية من المزامنة) + باقات إنجليزية."""
    async def _make():
        from database.manager import db_manager
        from database.models import Category, Product
        async with db_manager.get_session() as session:
            root = Category(name="شحن الألعاب", is_provider_managed=True)
            session.add(root)
            await session.flush()
            mlbb = Category(name="شحن موبايل ليجندز", parent_id=root.id,
                            is_provider_managed=True)
            pubg = Category(name="شحن ببجي موبايل", parent_id=root.id,
                            is_provider_managed=True)
            session.add_all([mlbb, pubg])
            await session.flush()
            session.add_all([
                Product(category_id=mlbb.id, name="86 Diamonds",
                        price_usd=101, stock_quantity=-1,
                        provider_code="aluu", external_game_code="mlbb"),
                Product(category_id=mlbb.id, name="Twilight Pass",
                        price_usd=250, stock_quantity=-1,
                        provider_code="aluu", external_game_code="mlbb"),
                Product(category_id=pubg.id, name="60 UC",
                        price_usd=90, stock_quantity=-1,
                        provider_code="aluu", external_game_code="pubgm"),
            ])
            await session.commit()
            return root.id, mlbb.id, pubg.id
    return _make


# ═════════════════════════════════════════════════════════════════════════════
# البحث نفسه (catalog_service.search_game_categories)
# ═════════════════════════════════════════════════════════════════════════════

class TestSearchService:

    async def test_arabic_partial_finds_mlbb(self, store):
        from services.catalog_service import catalog_service
        _, mlbb_id, _ = await store()
        results = await catalog_service.search_game_categories("موبايل")
        ids = [c.id for c in results]
        assert mlbb_id in ids

    async def test_game_code_finds_mlbb(self, store):
        """«mlbb» يطابق الكود → الاسم العربي «شحن موبايل ليجندز»."""
        from services.catalog_service import catalog_service
        _, mlbb_id, _ = await store()
        results = await catalog_service.search_game_categories("mlbb")
        assert mlbb_id in [c.id for c in results]

    async def test_zzz_no_results(self, store):
        from services.catalog_service import catalog_service
        await store()
        assert await catalog_service.search_game_categories("zzz") == []

    async def test_product_name_finds_its_game(self, store):
        """«Twilight» (اسم باقة إنجليزي) ← قسم لعبتها MLBB."""
        from services.catalog_service import catalog_service
        _, mlbb_id, _ = await store()
        results = await catalog_service.search_game_categories("Twilight")
        assert mlbb_id in [c.id for c in results]

    async def test_results_limited_to_20(self, store):
        from database.manager import db_manager
        from database.models import Category
        from services.catalog_service import catalog_service
        root_id, _, _ = await store()
        async with db_manager.get_session() as session:
            for i in range(30):
                session.add(Category(name=f"لعبة وهمية {i}",
                                     parent_id=root_id,
                                     is_provider_managed=True))
            await session.commit()
        results = await catalog_service.search_game_categories("وهمية")
        assert len(results) == 20


# ═════════════════════════════════════════════════════════════════════════════
# المعالجات (فتح/استعلام/إلغاء)
# ═════════════════════════════════════════════════════════════════════════════

class TestSearchHandlers:

    async def test_search_open_sets_state_and_prompts(self):
        from modules.products.handlers.products import (
            SearchFSM, search_open_handler)

        cb = FakeCallback(data="search_open")
        state = make_state()
        await search_open_handler(cb, state, _user())
        assert cb.sent, "لم تُرسل مطالبة البحث"
        assert "اسم اللعبة" in cb.sent[0][0]
        assert await state.get_state() == SearchFSM.waiting_for_query
        # زر الإلغاء موجود في المطالبة.
        assert any(cd == "search_cancel"
                   for _, cd in _buttons(cb.sent[0][1]))

    async def test_query_arabic_returns_game_buttons(self, store):
        from modules.products.handlers.products import search_query_handler

        _, mlbb_id, pubg_id = await store()
        msg = FakeMessage(text="موبايل")
        state = make_state()
        await search_query_handler(msg, state, _user())
        text, kb = msg.sent[0]
        # «موبايل» جزء من اسمَي اللعبتين معاً.
        assert "2 نتيجة" in text
        cds = [cd for _, cd in _buttons(kb)]
        assert f"category:view:{mlbb_id}" in cds
        assert f"category:view:{pubg_id}" in cds

    async def test_query_code_finds_mlbb(self, store):
        from modules.products.handlers.products import search_query_handler

        _, mlbb_id, _ = await store()
        msg = FakeMessage(text="mlbb")
        await search_query_handler(msg, make_state(), _user())
        _, kb = msg.sent[0]
        assert any(cd == f"category:view:{mlbb_id}"
                   for _, cd in _buttons(kb))

    async def test_query_zzz_polite_no_results(self, store):
        from modules.products.handlers.products import search_query_handler

        await store()
        msg = FakeMessage(text="zzz")
        state = make_state()
        await search_query_handler(msg, state, _user())
        text = msg.sent[0][0]
        assert "لا نتائج" in text
        assert await state.get_state() is None   # الحالة أُغلقت

    async def test_non_text_message_keeps_prompting(self, store):
        """ملصق/صورة أثناء المطالبة: رسالة «أرسل نصاً» والحالة تبقى."""
        from modules.products.handlers.products import (
            SearchFSM, search_query_handler)

        await store()
        msg = FakeMessage(text=None)
        state = make_state()
        await state.set_state(SearchFSM.waiting_for_query)
        await search_query_handler(msg, state, _user())
        assert "نصاً فقط" in msg.sent[0][0]
        assert await state.get_state() == SearchFSM.waiting_for_query

    async def test_query_escaped_in_echo(self, store):
        from modules.products.handlers.products import search_query_handler

        await store()
        msg = FakeMessage(text="<b>موبايل</b>")
        await search_query_handler(msg, make_state(), _user())
        text = msg.sent[0][0]
        assert "&lt;b&gt;" in text      # مهرب — لا حقن HTML
        assert "<b>موبايل" not in text

    async def test_cancel_clears_state_and_returns_to_categories(self, store):
        from modules.products.handlers.products import (
            SearchFSM, search_cancel_handler)

        root_id, _, _ = await store()
        cb = FakeCallback(data="search_cancel")
        state = make_state()
        await state.set_state(SearchFSM.waiting_for_query)
        await search_cancel_handler(cb, state, _user())
        assert await state.get_state() is None
        # عاد لشاشة الأقسام الجذرية: النص شاشة الأقسام والجذر زر فيها.
        assert "الأقسام المتاحة" in cb.sent[0][0]
        assert any(cd == f"category:view:{root_id}"
                   for _, cd in _buttons(cb.sent[0][1]))


# ═════════════════════════════════════════════════════════════════════════════
# زر البحث في القائمتين (معيار 4) + RBAC + parity
# ═════════════════════════════════════════════════════════════════════════════

class TestSearchButtonPlacement:

    def test_root_categories_keyboard_has_search_button(self):
        from utils.keyboards import get_categories_keyboard
        kb = get_categories_keyboard([], "ar")
        first_row = _buttons(kb)[0]
        assert first_row == ("🔍 بحث", "search_open")

    async def test_managed_root_screen_has_search_button(self, store):
        from modules.products.handlers.products import render_category_page

        root_id, _, _ = await store()
        cb = FakeCallback()
        await render_category_page(cb, _user(), root_id, 0)
        btns = _buttons(cb.sent[0][1])
        assert ("🔍 بحث", "search_open") in btns

    async def test_non_managed_root_has_search_button_too(self, store):
        """[NAV-CAT v3.0 / المرحلة 2 — 2.3] قسم يدوي عادي — زر البحث موجود
        أيضاً: عُمّم على كل شاشات الأقسام (كان الجذور المُدارة فقط —
        الاختبار القديم كان يثبّت العكس وحُدّث في نفس التغيير)."""
        from database.manager import db_manager
        from database.models import Category
        from modules.products.handlers.products import render_category_page

        async with db_manager.get_session() as session:
            manual = Category(name="قسم يدوي", is_provider_managed=False)
            manual_sub = Category(name="فرع يدوي", parent_id=None)
            session.add_all([manual, manual_sub])
            await session.flush()
            manual_sub.parent_id = manual.id
            await session.commit()
            manual_id = manual.id

        cb = FakeCallback()
        await render_category_page(cb, _user(), manual_id, 0)
        btns = _buttons(cb.sent[0][1])
        assert ("🔍 بحث", "search_open") in btns

    @pytest.mark.parametrize("data", ["search_open", "search_cancel"])
    def test_search_callbacks_resolve_public(self, data):
        from services.permission_service import permission_service
        assert permission_service.get_permission_for_callback(data) is None

    def test_search_callbacks_in_browse_fast_path(self):
        from middlewares.auth import AdminMiddleware
        prefixes = AdminMiddleware.USER_BROWSE_PREFIXES
        assert "search_open" in prefixes
        assert "search_cancel" in prefixes

    def test_search_keys_in_both_locales(self):
        import io
        import json
        root = __file__.rsplit("/tests/", 1)[0]
        with io.open(f"{root}/utils/locales/ar.json", encoding="utf-8") as f:
            ar = json.load(f)
        with io.open(f"{root}/utils/locales/en.json", encoding="utf-8") as f:
            en = json.load(f)
        for key in ("btn_search", "search_prompt", "search_no_results",
                    "search_results_title"):
            assert key in ar, key
            assert key in en, key
