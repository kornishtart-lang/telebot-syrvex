"""
tests/test_phase2_navcat_catalog.py — [NAV-CAT v3.0 / المرحلة 2] الألعاب
والكتالوج العام: قوائم باقات تُقرأ + بحث يغطي كل الكتالوج.

معايير القبول المغطاة (ملف خطة المرحلة 2):

  1) شاشة باقات أي لعبة ≤ 12 زراً + صف تنقل + رقائق فرز + [🔍 بحث].
  2) البحث عن منتج يدوي (غير مزوّد) يعيد قسمه (P-26 — كان مستحيلاً).
  3) رقائق الفرز [⬆️ الأرخص][⬇️ الأغلى][🔤 الافتراضي] بترميز
     prods:{cat}:{page}:{s} (P-20) — التبديل يعيد للصفحة 0 والتنقل يحمل
     الفرز، والكولباكات القديمة ثلاثية الأجزاء تُفك بالافتراضي 'n' (R13).
  4) زر البحث في كل شاشات الأقسام — اليدوية والمُدارة معاً (2.3).
  5) ترويسة «ابتداءً من X$» — أرخص باقة في القسم وأبنائه (R7).
  6) ترقيم الأقسام الفرعية عند >12 بعدّاد الصفحة الموحّد (P-17).
  7) أسوأ حالة كولباك prods:{cat}:{page}:{s} ≤ 64 بايت + RBAC عام.
  8) parity مفاتيح المرحلة 2 الجديدة في ar/en (اختبار العدد الكلي في
     tests/smm/test_smm_integration.py حُدّث 1424→1428 في نفس التغيير).
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest


# ── أحداث مزيفة (نفس عرف المستودع — f4/cat) ────────────────────────────────

class FakeMessage:
    def __init__(self):
        self.sent: list[tuple[str, object]] = []

    @property
    def message(self):
        return self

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


def _buttons(kb) -> list[tuple[str, str]]:
    return [(b.text, b.callback_data)
            for row in kb.inline_keyboard for b in row]


def _user(language="ar", balance=0):
    return SimpleNamespace(telegram_id=992, balance=balance, language=language)


# ── fixtures ────────────────────────────────────────────────────────────────

@pytest.fixture
def category():
    async def _make(name="شحن لعبة", parent_id=None,
                    is_provider_managed=False, is_active=True):
        from database.manager import db_manager
        from database.models import Category
        async with db_manager.get_session() as session:
            cat = Category(name=name, parent_id=parent_id,
                           is_provider_managed=is_provider_managed,
                           is_active=is_active)
            session.add(cat)
            await session.commit()
            return cat.id
    return _make


@pytest.fixture
def pack():
    async def _make(category_id, name, denom=None, price_usd=100,
                    is_active=True, provider_code=None):
        from database.manager import db_manager
        from database.models import Product
        async with db_manager.get_session() as session:
            p = Product(category_id=category_id, name=name,
                        price_usd=price_usd, stock_quantity=-1,
                        is_active=is_active, external_denom=denom,
                        provider_code=provider_code)
            session.add(p)
            await session.commit()
            return p.id
    return _make


# ═════════════════════════════════════════════════════════════════════════════
# 1) عقد حجم الصفحة + شاشة الباقات (P-16)
# ═════════════════════════════════════════════════════════════════════════════

class TestPageSizeContract:

    def test_products_page_size_is_12(self):
        from utils.keyboards import PRODUCTS_PAGE_SIZE
        assert PRODUCTS_PAGE_SIZE == 12

    async def test_any_game_packs_screen_at_most_12_buttons(
            self, category, pack):
        """معيار القبول 1: 30 باقة → أول شاشة ≤ 12 زر منتج + تنقل +
        رقائق فرز + زر بحث (كل عناصر القائمة القابلة للقراءة)."""
        from modules.products.handlers.products import render_category_page

        game_id = await category("شحن لعبة")
        for i in range(30):
            await pack(game_id, f"Pack {i + 1:03d}",
                       denom=str(i + 1), price_usd=100 + i)

        cb = FakeCallback()
        await render_category_page(cb, _user(), game_id, 0)

        btns = _buttons(cb.sent[0][1])
        product_btns = [b for b in btns if b[1].startswith("product:")]
        assert len(product_btns) == 12, (
            f"الصفحة يجب أن تحمل 12 زر باقة لا {len(product_btns)}")
        assert ("🔍 بحث", "search_open") in btns
        assert any(cd == f"prods:{game_id}:0:a" for _, cd in btns)
        assert any(t == "1/3" for t, _ in btns)


# ═════════════════════════════════════════════════════════════════════════════
# 2) رقائق الفرز (P-20) — الصف والترميز وإعادة الترتيب والتنقل الحامل للفرز
# ═════════════════════════════════════════════════════════════════════════════

class TestSortChips:

    async def test_chips_row_above_packs(self, category, pack):
        """الصف الأول زر البحث والثاني الرقائق الثلاث — فوق قائمة الباقات
        وبترميز prods:{cat}:0:{s} (التبديل يعيد للصفحة 0 — نمط SMM)."""
        from modules.products.handlers.products import render_category_page

        game_id = await category("شحن موبايل ليجندز")
        await pack(game_id, "86 Diamonds", denom="86", price_usd=300)
        await pack(game_id, "172 Diamonds", denom="172", price_usd=100)

        cb = FakeCallback()
        await render_category_page(cb, _user(), game_id, 0)

        rows = cb.sent[0][1].inline_keyboard
        assert [b.callback_data for b in rows[0]] == ["search_open"]
        assert [b.text for b in rows[1]] == [
            "⬆️ الأرخص", "⬇️ الأغلى", "🔤 الافتراضي"]
        assert [b.callback_data for b in rows[1]] == [
            f"prods:{game_id}:0:a",
            f"prods:{game_id}:0:d",
            f"prods:{game_id}:0:n",
        ]

    async def test_single_pack_renders_no_chips(self, category, pack):
        """قائمة بخيار واحد — لا رقائق (نمط SMM: total > 1)."""
        from modules.products.handlers.products import render_category_page

        game_id = await category("شحن لعبة")
        await pack(game_id, "Solo Pack", denom="1")

        cb = FakeCallback()
        await render_category_page(cb, _user(), game_id, 0)
        btns = _buttons(cb.sent[0][1])
        assert not any("الأرخص" in t or "الأغلى" in t for t, _ in btns)

    async def test_cheapest_chip_reorders_the_list(self, category, pack):
        from modules.products.handlers.products import render_category_page

        game_id = await category("شحن لعبة")
        await pack(game_id, "Mid Pack", denom="2", price_usd=500)
        await pack(game_id, "Cheap Pack", denom="3", price_usd=50)
        await pack(game_id, "Pricey Pack", denom="1", price_usd=5000)

        cb = FakeCallback()
        await render_category_page(cb, _user(), game_id, 0, "a")

        product_btns = [b for b in _buttons(cb.sent[0][1])
                        if b[1].startswith("product:")]
        assert product_btns[0][0].startswith("Cheap Pack"), (
            "رقاقة «الأرخص» لا تعيد فتح الشاشة بالأرخص أولاً")

    async def test_most_expensive_chip_reorders_the_list(self, category, pack):
        from modules.products.handlers.products import render_category_page

        game_id = await category("شحن لعبة")
        await pack(game_id, "Mid Pack", denom="2", price_usd=500)
        await pack(game_id, "Cheap Pack", denom="3", price_usd=50)
        await pack(game_id, "Pricey Pack", denom="1", price_usd=5000)

        cb = FakeCallback()
        await render_category_page(cb, _user(), game_id, 0, "d")

        product_btns = [b for b in _buttons(cb.sent[0][1])
                        if b[1].startswith("product:")]
        assert product_btns[0][0].startswith("Pricey Pack")

    async def test_default_chip_keeps_natural_order(self, category, pack):
        """'n' = الفرز الطبيعي القائم (الرقم المعياري) — لا السعر."""
        from modules.products.handlers.products import render_category_page

        game_id = await category("شحن لعبة")
        await pack(game_id, "B Num 200", denom="200", price_usd=50)
        await pack(game_id, "A Num 86", denom="86", price_usd=500)

        cb = FakeCallback()
        await render_category_page(cb, _user(), game_id, 0, "n")

        product_btns = [b for b in _buttons(cb.sent[0][1])
                        if b[1].startswith("product:")]
        assert product_btns[0][0].startswith("A Num 86")

    async def test_nav_buttons_carry_sort(self, category, pack):
        """أزرار التنقل تحمل الفرز المختار كي تبقى القائمة على نفسه."""
        from modules.products.handlers.products import render_category_page

        game_id = await category("شحن لعبة")
        for i in range(15):
            await pack(game_id, f"Pack {i + 1:03d}",
                       denom=str(i + 1), price_usd=500 - i)

        cb = FakeCallback()
        await render_category_page(cb, _user(), game_id, 0, "a")
        nav = [b for b in _buttons(cb.sent[0][1])
               if b[1].startswith("prods:")]
        assert ("التالي ➡️", f"prods:{game_id}:1:a") in nav

    async def test_chips_rendered_for_direct_packs_in_subs_screen(
            self, category, pack):
        """شاشة الجذر ذي الفروع: الرقائق بين الفروع والباقات المباشرة،
        والفرز يعمل على القائمة المباشرة هناك أيضاً."""
        from modules.products.handlers.products import render_category_page

        root_id = await category("جذر ذو فروع")
        await category("لعبة", parent_id=root_id)
        await pack(root_id, "Expensive Direct", denom="2", price_usd=900)
        await pack(root_id, "Cheap Direct", denom="1", price_usd=100)

        cb = FakeCallback()
        await render_category_page(cb, _user(), root_id, 0, "a")

        btns = _buttons(cb.sent[0][1])
        idx_sub = next(i for i, (_, cd) in enumerate(btns)
                       if cd.startswith("category:view:"))
        idx_chip = next(i for i, (_, cd) in enumerate(btns)
                        if cd == f"prods:{root_id}:0:a")
        idx_pack = next(i for i, (_, cd) in enumerate(btns)
                        if cd.startswith("product:"))
        assert idx_sub < idx_chip < idx_pack, (
            "الرقائق يجب أن تكون فوق قائمة الباقات المباشرة وتحت الفروع")
        product_btns = [b for b in btns if b[1].startswith("product:")]
        # (أزرار هذا الفرع تسبق الاسم بأيقونة 📦 — عرف الشاشة المختلطة)
        assert product_btns[0][0].startswith("📦 Cheap Direct")

    async def test_equal_prices_keep_natural_order_under_price_sort(self):
        """فرز مستقر: المتساون سعراً يحافظون على ترتيبهم الطبيعي."""
        from utils.natural_sort import sort_products
        items = [
            SimpleNamespace(name="B Pass", external_denom="", price_usd=100),
            SimpleNamespace(name="A Pass", external_denom="", price_usd=100),
            SimpleNamespace(name="C Pass", external_denom="", price_usd=50),
        ]
        assert [p.name for p in sort_products(items, "a")] == [
            "C Pass", "A Pass", "B Pass"]


# ═════════════════════════════════════════════════════════════════════════════
# 3) كولباك prods: الموسع — الفك والRBAC والتوافق الخلفي (P-20/R13)
# ═════════════════════════════════════════════════════════════════════════════

class TestProdsCallbackContract:

    async def test_4part_callback_renders_sorted_page(
            self, category, pack):
        """المعالج يفك prods:{cat}:{page}:{s} ويعيد فتح الشاشة بالفرز."""
        from modules.products.handlers.products import products_page_handler

        game_id = await category("شحن لعبة")
        await pack(game_id, "Mid Pack", denom="2", price_usd=500)
        await pack(game_id, "Pricey Pack", denom="1", price_usd=5000)

        cb = FakeCallback(data=f"prods:{game_id}:0:d")
        await products_page_handler(cb, _user())
        assert cb.sent, "الشاشة لم تُرسل — الصيغة الموسعة لم تُفك"
        product_btns = [b for b in _buttons(cb.sent[0][1])
                        if b[1].startswith("product:")]
        assert product_btns[0][0].startswith("Pricey Pack")

    async def test_legacy_3part_callback_defaults_to_natural(
            self, category, pack):
        """كولباكات الرسائل القديمة prods:{cat}:{page} (بلا الفرز) تُفك
        بالافتراضي 'n' — التوافق الخلفي R13 حرفياً."""
        from modules.products.handlers.products import products_page_handler

        game_id = await category("شحن لعبة")
        await pack(game_id, "B Num 200", denom="200", price_usd=50)
        await pack(game_id, "A Num 86", denom="86", price_usd=500)

        cb = FakeCallback(data=f"prods:{game_id}:0")
        await products_page_handler(cb, _user())
        product_btns = [b for b in _buttons(cb.sent[0][1])
                        if b[1].startswith("product:")]
        # طبيعي (86 قبل 200) — لا فرز السعر (الأرخص 200 أولاً).
        assert product_btns[0][0].startswith("A Num 86")

    @pytest.mark.parametrize("data", [
        "prods:5:0:n", "prods:5:0:a", "prods:5:0:d", "prods:42:3:d"])
    def test_prods_4part_resolves_public(self, data):
        from services.permission_service import permission_service
        required = permission_service.get_permission_for_callback(data)
        assert required is None, (
            f"{data!r} يجب أن يكون PUBLIC (None) — وصل {required!r}")

    def test_prods_callback_worst_case_within_64_bytes(self):
        """أسوأ حالة واقعية (معرّفات INT32 كاملة + فرز): ≈ 29 بايتاً."""
        worst = "prods:2147483647:2147483647:d"
        assert len(worst.encode("utf-8")) <= 64
        from utils.keyboards import get_products_sort_chips
        for btn in get_products_sort_chips(2147483647, "ar"):
            assert len(btn.callback_data.encode("utf-8")) <= 64

    def test_normalize_products_sort_contract(self):
        from utils.natural_sort import normalize_products_sort
        assert normalize_products_sort("a") == "a"
        assert normalize_products_sort("d") == "d"
        assert normalize_products_sort("n") == "n"
        assert normalize_products_sort("x") == "n"
        assert normalize_products_sort(None) == "n"
        assert normalize_products_sort("") == "n"


# ═════════════════════════════════════════════════════════════════════════════
# 4) زر البحث في كل شاشات الأقسام (2.3)
# ═════════════════════════════════════════════════════════════════════════════

class TestSearchEverywhere:

    async def test_leaf_category_screen_has_search_button(
            self, category, pack):
        """شاشة باقات لعبة (ورقة) — زر البحث في رأسها (كان للمُدار فقط)."""
        from modules.products.handlers.products import render_category_page

        game_id = await category("شحن لعبة يدوية", is_provider_managed=False)
        await pack(game_id, "86 Diamonds", denom="86")

        cb = FakeCallback()
        await render_category_page(cb, _user(), game_id, 0)
        btns = _buttons(cb.sent[0][1])
        assert ("🔍 بحث", "search_open") in btns

    async def test_manual_root_with_subs_has_search_button(self, category):
        """شاشة قسم يدوي له فروع — زر البحث موجود (عكس السلوك القديم
        المثبَّت في test_phase10_p3v2_cat — حُدّث في نفس التغيير)."""
        from modules.products.handlers.products import render_category_page

        root_id = await category("جذر يدوي", is_provider_managed=False)
        await category("فرع يدوي", parent_id=root_id)

        cb = FakeCallback()
        await render_category_page(cb, _user(), root_id, 0)
        btns = _buttons(cb.sent[0][1])
        assert ("🔍 بحث", "search_open") in btns


# ═════════════════════════════════════════════════════════════════════════════
# 5) توسيع نطاق البحث — المنتجات والأقسام اليدوية (P-26)
# ═════════════════════════════════════════════════════════════════════════════

class TestSearchScope:

    async def test_manual_product_finds_its_category(self, category, pack):
        """معيار القبول 2 (P-26): منتج يدوي (بلا provider_code) في قسم
        يدوي — البحث باسم الباقة يعيد قسمه (كان مستحيلاً قبل المرحلة 2)."""
        from services.catalog_service import catalog_service

        root_id = await category("جذر يدوي")
        game_id = await category("لعبة يدوية", parent_id=root_id)
        await pack(game_id, "Golden Manual Pass", denom="1", price_usd=250)

        results = await catalog_service.search_game_categories(
            "Golden Manual")
        assert game_id in [c.id for c in results], (
            "منتج يدوي لم يُعثر عليه — شرط provider_code ما زال يقصي اليدوي")

    async def test_manual_category_name_is_searchable(self, category):
        """اسم قسم يدوي (غير مزوّد) يطابق الاستعلام — is_provider_managed
        أُسقط من جلب الأقسام (بقي is_active)."""
        from services.catalog_service import catalog_service

        root_id = await category("جذر")
        game_id = await category("لعبة الأساطير اليدوية", parent_id=root_id)

        results = await catalog_service.search_game_categories("الأساطير")
        assert game_id in [c.id for c in results]

    async def test_provider_product_still_finds_its_game(
            self, category, pack):
        """المسار القائم لا ينكسر: باقة مزوّد تعيد قسمها (CAT معيار 5)."""
        from services.catalog_service import catalog_service

        root_id = await category("شحن الألعاب", is_provider_managed=True)
        game_id = await category(
            "شحن موبايل ليجندز", parent_id=root_id,
            is_provider_managed=True)
        await pack(game_id, "Twilight Pass", denom=None, price_usd=250,
                   provider_code="aluu")

        results = await catalog_service.search_game_categories("Twilight")
        assert game_id in [c.id for c in results]

    async def test_inactive_category_name_excluded(self, category):
        """is_active باقٍ: قسم معطّل لا يظهر في نتائج الاسم."""
        from services.catalog_service import catalog_service

        root_id = await category("جذر")
        await category("لعبة معطلة وهمية", parent_id=root_id,
                       is_active=False)

        results = await catalog_service.search_game_categories("معطلة وهمية")
        assert results == []

    async def test_product_in_inactive_category_not_returned(
            self, category, pack):
        """منتج نشط داخل قسم معطّل — القسم لا يُعاد من مسار المنتجات
        (فلتر is_active في الجلب الدفعي)."""
        from services.catalog_service import catalog_service

        root_id = await category("جذر")
        dead_id = await category("قسم معطّل", parent_id=root_id,
                                 is_active=False)
        await pack(dead_id, "Zombie Pack", denom="1", is_active=True)

        results = await catalog_service.search_game_categories("Zombie")
        assert dead_id not in [c.id for c in results]

    async def test_search_results_dedup_shared_category(
            self, category, pack):
        """منتجات عدة في القسم نفسه — القسم يُعاد مرة واحدة (جلب IN
        الدفعي حافظ على إزالة التكرار)."""
        from services.catalog_service import catalog_service

        root_id = await category("جذر")
        game_id = await category("لعبة مشتركة", parent_id=root_id)
        await pack(game_id, "Shared Alpha", denom="1")
        await pack(game_id, "Shared Beta", denom="2")

        results = await catalog_service.search_game_categories("Shared")
        ids = [c.id for c in results]
        assert ids.count(game_id) == 1


# ═════════════════════════════════════════════════════════════════════════════
# 6) ترويسة «ابتداءً من X$» (R7)
# ═════════════════════════════════════════════════════════════════════════════

class TestStartingFromHeader:

    async def test_leaf_header_shows_starting_from(self, category, pack):
        from modules.products.handlers.products import render_category_page

        game_id = await category("شحن لعبة")
        await pack(game_id, "Big Pack", denom="2", price_usd=999)
        await pack(game_id, "Small Pack", denom="1", price_usd=101)

        cb = FakeCallback()
        await render_category_page(cb, _user(), game_id, 0)
        header = cb.sent[0][0]
        assert "ابتداءً من" in header
        assert "1.01$" in header, "أرخص باقة القسم (لا الأغلى) في الترويسة"

    async def test_parent_header_includes_subcategory_packs(
            self, category, pack):
        """جذر بلا باقات مباشرة: الترويسة تعرض أرخص باقة بين ألعابه."""
        from modules.products.handlers.products import render_category_page

        root_id = await category("شحن الألعاب")
        game1 = await category("لعبة غالية", parent_id=root_id)
        game2 = await category("لعبة رخيصة", parent_id=root_id)
        await pack(game1, "G1 Pack", denom="1", price_usd=700)
        await pack(game2, "G2 Pack", denom="1", price_usd=199)

        cb = FakeCallback()
        await render_category_page(cb, _user(), root_id, 0)
        header = cb.sent[0][0]
        assert "ابتداءً من" in header
        assert "1.99$" in header

    async def test_no_packs_no_starting_line(self, category):
        from modules.products.handlers.products import render_category_page

        root_id = await category("جذر فارغ")
        await category("فرع فارغ", parent_id=root_id)

        cb = FakeCallback()
        await render_category_page(cb, _user(), root_id, 0)
        assert "ابتداءً" not in cb.sent[0][0]

    async def test_starting_from_english(self, category, pack):
        from modules.products.handlers.products import render_category_page

        game_id = await category("Some Game")
        await pack(game_id, "Only Pack", denom="1", price_usd=150)

        cb = FakeCallback()
        await render_category_page(cb, _user(language="en"), game_id, 0)
        header = cb.sent[0][0]
        assert "Starting from" in header
        assert "1.50" in header


# ═════════════════════════════════════════════════════════════════════════════
# 7) ترقيم الأقسام الفرعية عند >12 (P-17) — عدّاد الصفحة الموحّد
# ═════════════════════════════════════════════════════════════════════════════

class TestSubcategoryPagination:

    async def test_13_subs_paginated_two_pages(self, category):
        """13 فرعاً → صفحتان: 12 + 1 (كانت تُبنى كلها بلا ترقيم)."""
        from modules.products.handlers.products import render_category_page

        root_id = await category("جذر 13 لعبة")
        sub_ids = [await category(f"لعبة {i:02d}", parent_id=root_id)
                   for i in range(13)]

        cb = FakeCallback()
        await render_category_page(cb, _user(), root_id, 0)
        btns = _buttons(cb.sent[0][1])
        sub_btns = [b for b in btns if b[1].startswith("category:view:")]
        assert len(sub_btns) == 12
        assert any(t == "1/2" for t, _ in btns)

        cb2 = FakeCallback()
        await render_category_page(cb2, _user(), root_id, 1)
        sub_btns2 = [b for b in _buttons(cb2.sent[0][1])
                     if b[1].startswith("category:view:")]
        assert len(sub_btns2) == 1
        assert sub_btns2[0][1] == f"category:view:{sub_ids[12]}"

    async def test_12_subs_all_on_one_screen_no_nav(self, category):
        """12 فرعاً (لا تجاوز) → كلها في شاشة واحدة بلا ترقيم — السلوك
        القائم محفوظ تحت الحد."""
        from modules.products.handlers.products import render_category_page

        root_id = await category("جذر 12 لعبة")
        for i in range(12):
            await category(f"لعبة {i:02d}", parent_id=root_id)

        cb = FakeCallback()
        await render_category_page(cb, _user(), root_id, 0)
        btns = _buttons(cb.sent[0][1])
        sub_btns = [b for b in btns if b[1].startswith("category:view:")]
        assert len(sub_btns) == 12
        assert [b for b in btns if b[1].startswith("prods:")] == []

    async def test_subs_and_packs_share_one_page_counter(
            self, category, pack):
        """عدّاد واحد للشاشة: 13 فرعاً + 26 باقة مباشرة → 3 صفحات؛
        الصفحة الأخيرة: لا فروع + آخر باقتين + مؤشر 3/3 بلا «التالي»."""
        from modules.products.handlers.products import render_category_page

        root_id = await category("جذر مختلط")
        for i in range(13):
            await category(f"لعبة {i:02d}", parent_id=root_id)
        for i in range(26):
            await pack(root_id, f"Direct {i + 1:03d}",
                       denom=str(i + 1), price_usd=100 + i)

        cb = FakeCallback()
        await render_category_page(cb, _user(), root_id, 0)
        first = _buttons(cb.sent[0][1])
        assert len([b for b in first
                    if b[1].startswith("category:view:")]) == 12
        assert len([b for b in first
                    if b[1].startswith("product:")]) == 12

        cb2 = FakeCallback()
        await render_category_page(cb2, _user(), root_id, 2)
        last = _buttons(cb2.sent[0][1])
        assert [b for b in last if b[1].startswith("category:view:")] == []
        assert len([b for b in last if b[1].startswith("product:")]) == 2
        assert any(t == "3/3" for t, _ in last)
        assert all("التالي" not in t for t, _ in last)

    async def test_sub_pagination_nav_uses_extended_prods(
            self, category):
        """تنقل ترقيم الفروع بنمط prods الموسع (يحمل حقل الفرز)."""
        from modules.products.handlers.products import render_category_page

        root_id = await category("جذر 13 لعبة")
        for i in range(13):
            await category(f"لعبة {i:02d}", parent_id=root_id)

        cb = FakeCallback()
        await render_category_page(cb, _user(), root_id, 0)
        nav = [b for b in _buttons(cb.sent[0][1])
               if b[1].startswith("prods:")]
        assert ("التالي ➡️", f"prods:{root_id}:1:n") in nav


# ═════════════════════════════════════════════════════════════════════════════
# 8) parity مفاتيح المرحلة 2
# ═════════════════════════════════════════════════════════════════════════════

class TestPhase2LocaleParity:

    def test_new_keys_in_both_locales(self):
        import io
        import json
        root = __file__.rsplit("/tests/", 1)[0]
        with io.open(f"{root}/utils/locales/ar.json", encoding="utf-8") as f:
            ar = json.load(f)
        with io.open(f"{root}/utils/locales/en.json", encoding="utf-8") as f:
            en = json.load(f)
        for key in ("category_starting_from",
                    "products_sort_cheapest_btn",
                    "products_sort_expensive_btn",
                    "products_sort_default_btn"):
            assert key in ar, key
            assert key in en, key
