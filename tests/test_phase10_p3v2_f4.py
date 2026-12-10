"""
tests/test_phase10_p3v2_f4.py — [PHASE_10.P3v2 / الموجة 4 / F4] الكتالوج:
فرز طبيعي + ترقيم صفحات + رجوع صحيح (أمر V1 §6/F4 + إضافات V2 1-3).

معايير قبول F4 المغطاة:

  1) قسم فيه 130 باقة (+2 تمريرات): تُعرض في 11 صفحة من 12 بأزرار تنقل؛
     الصفحة الأولى تبدأ بأصغر الباقة الرقمية (فرز طبيعي — «86» قبل
     «172» قبل «1290») [حُدّث مع NAV-CAT v3.0 / المرحلة 2 — P-16/P-20:
     الصفحة 40→12 والتنقل صار يحمل الفرز prods:{cat}:{page}:{sort}].
  2) من قائمة باقات لعبة، زر الرجوع يفتح قسم الأب (شحن الألعاب) لا الجذور.
  3) اسم قسم فيه `<` لا يكسر الرسالة (تهريب F-13).
  4) القائمة الرئيسية للأقسام تعرض رصيد الزبون (ترويسة F4-د).

زائداً (إضافات V2): زر الرجوع من تفاصيل المنتج يعود لنفس الصفحة
(`prods:{cat}:{page}`) · سطر عدد الباقات + تلميح البحث في الرأس ·
تسجيل `prods:` في خرائط RBAC (الخط الأحمر 12 — نمط S1).
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest


# ── أحداث مزيفة (نفس عرف المستودع) ─────────────────────────────────────────

class FakeMessage:
    def __init__(self):
        self.sent: list[tuple[str, object]] = []

    @property
    def message(self):
        # بعض مسارات show_categories تتعامل مع الحدث ككولباك (edit_text عبر
        # event.message) — إرجاع الذات يجعل الكائن صالحاً للمسارين.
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


def _user(language="ar", balance=12_345):
    return SimpleNamespace(telegram_id=990, balance=balance, language=language)


# ── fixtures ────────────────────────────────────────────────────────────────

@pytest.fixture
def category():
    async def _make(name="شحن موبايل ليجندز", parent_id=None,
                    is_provider_managed=False):
        from database.manager import db_manager
        from database.models import Category
        async with db_manager.get_session() as session:
            cat = Category(name=name, parent_id=parent_id,
                           is_provider_managed=is_provider_managed)
            session.add(cat)
            await session.commit()
            return cat.id
    return _make


@pytest.fixture
def pack():
    async def _make(category_id, name, denom=None, price_usd=100,
                    is_active=True):
        from database.manager import db_manager
        from database.models import Product
        async with db_manager.get_session() as session:
            p = Product(category_id=category_id, name=name,
                        price_usd=price_usd, stock_quantity=-1,
                        is_active=is_active, external_denom=denom)
            session.add(p)
            await session.commit()
            return p.id
    return _make


async def _make_mlbb_stash(game_cat_id, pack):
    """130 باقة رقمية فريدة (تشمل 86/172/1290 لكسر الفرز المعجمي) +
    تمريرتان غير رقميتين — شروط معيار القبول 1."""
    denoms = [86, 172, 1290, 2575, 706, 2195, 12, 355, 439, 529]
    denoms += [d for d in range(1000, 1120)]          # 120 رقمية إضافية فريدة
    assert len(denoms) == len(set(denoms)) == 130
    for d in denoms:
        await pack(game_cat_id, f"{d} Diamonds", denom=str(d))
    # مختلطة بغير الرقمية (تمريرات) — يجب أن تأتي بعد كل الرقمية.
    await pack(game_cat_id, "Twilight Pass")
    await pack(game_cat_id, "Weekly Diamond Pass")


# ═════════════════════════════════════════════════════════════════════════════
# الفرز الطبيعي — وحدة (F4-ب)
# ═════════════════════════════════════════════════════════════════════════════

class TestNaturalSort:

    def test_numbers_compared_numerically_not_lexicographically(self):
        from utils.natural_sort import natural_sort_key
        order = sorted(["1290 Diamonds", "86 Diamonds", "172 Diamonds"],
                       key=natural_sort_key)
        assert [o.split()[0] for o in order] == ["86", "172", "1290"]

    def test_product_key_numeric_first_then_alphabetical(self):
        from utils.natural_sort import product_sort_key
        items = [
            SimpleNamespace(name="Twilight Pass", external_denom=""),
            SimpleNamespace(name="1290 Diamonds", external_denom="1290"),
            SimpleNamespace(name="86 Diamonds", external_denom="86"),
            SimpleNamespace(name="Weekly Diamond Pass", external_denom=""),
            SimpleNamespace(name="172 Diamonds", external_denom="172"),
        ]
        order = [p.name for p in sorted(items, key=product_sort_key)]
        # الباقات الرقمية تصاعدياً ثم غير الرقمية أبجدياً (نص V1).
        assert order == ["86 Diamonds", "172 Diamonds", "1290 Diamonds",
                         "Twilight Pass", "Weekly Diamond Pass"]

    def test_no_typeerror_between_numeric_and_text_leading(self):
        """مفتاح متجانس الأنواع: «86 …» مقابل «Twilight …» لا ينفجر."""
        from utils.natural_sort import product_sort_key
        items = [
            SimpleNamespace(name="86 Diamonds", external_denom="86"),
            SimpleNamespace(name="Twilight Pass", external_denom=""),
            SimpleNamespace(name="706 Diamonds", external_denom="706"),
        ]
        sorted(items, key=product_sort_key)  # بلا TypeError


# ═════════════════════════════════════════════════════════════════════════════
# معيار 1 — قسم 132 باقة: 11 صفحة × 12 + فرز طبيعي (F4-أ/F4-ب)
# ═════════════════════════════════════════════════════════════════════════════

class TestF4Pagination:

    async def test_130_packs_paginated_natural_order(self, category, pack):
        from modules.products.handlers.products import render_category_page
        from utils.keyboards import PRODUCTS_PAGE_SIZE

        game_id = await category("شحن موبايل ليجندز")
        await _make_mlbb_stash(game_id, pack)

        cb = FakeCallback()
        await render_category_page(cb, _user(), game_id, 0)

        kb = cb.sent[0][1]
        btns = _buttons(kb)
        product_btns = [b for b in btns if b[1].startswith("product:")]
        # 12 زر منتج في الصفحة الأولى (حد الصفحة — المرحلة 2/P-16).
        assert len(product_btns) == PRODUCTS_PAGE_SIZE == 12
        # الصفحة الأولى تبدأ بأصغر باقة رقمية (فرز طبيعي: 12 ثم 86 ثم
        # 172... والأرقام داخل النص تُقارن رقمياً لا معجمياً).
        first_names = [b[0].split(" - ")[0] for b in product_btns]
        assert first_names[0] == "12 Diamonds"
        assert first_names[1] == "86 Diamonds"
        assert first_names[2] == "172 Diamonds"
        first_nums = [int(n.split()[0]) for n in first_names]
        assert first_nums == sorted(first_nums), "الفرز الطبيعي مكسور"
        # التمريرات (غير الرقمية) ليست في الصفحة الأولى إطلاقاً.
        assert not any("Twilight" in b[0] or "Weekly" in b[0]
                       for b in product_btns)
        # صف التنقل: «التالي» فقط في الصفحة الأولى + المؤشر 1/11
        # (المرحلة 2 — P-20: التنقل يحمل الفرز المختار 'n').
        nav = [b for b in btns if b[1].startswith("prods:")]
        assert ("التالي ➡️", f"prods:{game_id}:1:n") in nav
        assert any(t == "1/11" for t, _ in nav)

    async def test_page2_has_prev_and_next(self, category, pack):
        from modules.products.handlers.products import render_category_page

        game_id = await category("شحن موبايل ليجندز")
        await _make_mlbb_stash(game_id, pack)

        cb = FakeCallback()
        await render_category_page(cb, _user(), game_id, 1)
        nav = [b for b in _buttons(cb.sent[0][1]) if b[1].startswith("prods:")]
        assert ("⬅️ السابق", f"prods:{game_id}:0:n") in nav
        assert ("التالي ➡️", f"prods:{game_id}:2:n") in nav
        assert any(t == "2/11" for t, _ in nav)

    async def test_prods_callback_handler_parses_and_renders(
            self, category, pack):
        from modules.products.handlers.products import products_page_handler

        game_id = await category("شحن موبايل ليجندز")
        await pack(game_id, "86 Diamonds", denom="86")

        cb = FakeCallback(data=f"prods:{game_id}:0")
        await products_page_handler(cb, _user())
        assert cb.sent, "الشاشة لم تُرسل — الكولباك لم يصل لمنطق العرض"
        # toast نجاح صامت (answer بلا نص) — لا رسالة خطأ.
        assert cb.answered == [None]

    async def test_last_page_has_prev_only(self, category, pack):
        from modules.products.handlers.products import render_category_page

        game_id = await category("شحن موبايل ليجندز")
        await _make_mlbb_stash(game_id, pack)

        cb = FakeCallback()
        await render_category_page(cb, _user(), game_id, 10)
        nav = [b for b in _buttons(cb.sent[0][1]) if b[1].startswith("prods:")]
        assert ("⬅️ السابق", f"prods:{game_id}:9:n") in nav
        assert all("التالي" not in t for t, _ in nav)
        # آخر صفحة تحمل التمريرات الأبجدية (بعد كل الرقمية).
        texts = [t for t, _ in _buttons(cb.sent[0][1])]
        assert any("Twilight" in t for t in texts)
        assert any("Weekly" in t for t in texts)

    async def test_oversized_page_clamped_to_last(self, category, pack):
        """صفحة فوق العدد → تُقصّ لآخر صفحة (لا IndexError ولا كسر)."""
        from modules.products.handlers.products import render_category_page

        game_id = await category("شحن موبايل ليجندز")
        await pack(game_id, "86 Diamonds", denom="86")

        cb = FakeCallback()
        await render_category_page(cb, _user(), game_id, 99)
        # صفحة واحدة فقط — بلا صف تنقل أصلاً (بقى زر المنتج وزر الرجوع).
        btns = _buttons(cb.sent[0][1])
        nav = [b for b in btns if b[1].startswith("prods:")]
        assert nav == []
        assert any(b[1].startswith("product:") for b in btns)


# ═════════════════════════════════════════════════════════════════════════════
# معيار 2 — الرجوع لقسم الأب لا للجذور (F4-ج — F-10)
# ═════════════════════════════════════════════════════════════════════════════

class TestF4BackToParent:

    async def test_pack_list_back_opens_parent_category(
            self, category, pack):
        from modules.products.handlers.products import render_category_page

        root_id = await category("شحن الألعاب")
        game_id = await category("شحن موبايل ليجندز", parent_id=root_id)
        await pack(game_id, "86 Diamonds", denom="86")

        cb = FakeCallback()
        await render_category_page(cb, _user(), game_id, 0)

        back = [b for b in _buttons(cb.sent[0][1])
                if b[1].startswith("category:")]
        # زر الرجوع الأخير = فتح القسم الأب لا جذور المتجر
        # (CategoryCallback.pack ينتهي بـ : ل category_id=None).
        assert back[-1][1] == f"category:view:{root_id}"

    async def test_root_category_back_still_browses_roots(
            self, category, pack):
        """القسم الجذري (بلا أب) يُبقي سلوك القديم: browse الجذور."""
        from modules.products.handlers.products import render_category_page

        root_id = await category("تطبيقات")
        await pack(root_id, "اشتراك شهري")

        cb = FakeCallback()
        await render_category_page(cb, _user(), root_id, 0)
        back = [b for b in _buttons(cb.sent[0][1])
                if b[1].startswith("category:")]
        assert back[-1][1].startswith("category:browse")


# ═════════════════════════════════════════════════════════════════════════════
# معيار 3 — تهريب اسم القسم (F4-د — F-13)
# ═════════════════════════════════════════════════════════════════════════════

class TestF4Escaping:

    def test_category_name_with_lt_escaped_in_button(self):
        from utils.keyboards import get_categories_keyboard

        # (الكيبورد دالة نقية — نبني كائناً بسيطاً بلا DB)
        fake = SimpleNamespace(name='Games <Top> & More',
                               description_ar=None, description_en=None, id=1)
        kb = get_categories_keyboard([fake], "ar")
        # [PHASE_13] الصفوف: البحث (CAT) ← الأرقام المؤقتة (عيب 3) ←
        # السوشيال ميديا (PHASE_14 — صف كامل بعد الأرقام) ← زر القسم —
        # الفهرس انتقل من [1] إلى [3].
        texts = [b.text for b in kb.inline_keyboard[3]]
        assert texts == ["📁 Games &lt;Top&gt; &amp; More"]

    async def test_pack_list_header_survives_lt_category_name(
            self, category, pack):
        from modules.products.handlers.products import render_category_page

        game_id = await category('MLBB <الأسطوري>')
        await pack(game_id, "86 Diamonds", denom="86")

        cb = FakeCallback()
        await render_category_page(cb, _user(), game_id, 0)
        header = cb.sent[0][0]
        assert "&lt;الأسطوري&gt;" in header   # مهرب لا خام


# ═════════════════════════════════════════════════════════════════════════════
# معيار 4 — ترويسة الرصيد (F4-د — F-12)
# ═════════════════════════════════════════════════════════════════════════════

class TestF4BalanceHeader:

    async def test_root_categories_screen_shows_balance(self, category):
        from modules.products.handlers.products import show_categories

        await category("شحن الألعاب")
        msg = FakeMessage()
        await show_categories(msg, _user(balance=12_345))
        text = msg.sent[0][0]
        assert "رصيدك" in text
        assert "123.45" in text          # Decimal(12345)/100

    async def test_balance_header_english(self, category):
        from modules.products.handlers.products import show_categories

        await category("Games")
        msg = FakeMessage()
        await show_categories(msg, _user(language="en", balance=500))
        text = msg.sent[0][0]
        assert "Your balance" in text
        assert "5.00" in text


# ═════════════════════════════════════════════════════════════════════════════
# إضافات V2 — رجوع التفاصيل لنفس الصفحة + سطر العدد + RBAC
# ═════════════════════════════════════════════════════════════════════════════

class TestF4V2Additions:

    def test_product_detail_back_returns_same_page(self):
        from utils.keyboards import get_product_detail_keyboard

        kb = get_product_detail_keyboard(
            7, 42, "ar", is_provider_product=True, from_page=2)
        # [NAV-CAT v3.0 / P0-0.2 — R3] بطاقة الباقة (عمق ≥3) أضافت صف
        # [🏠 الرئيسية] بعد صف الرجوع — الرجوع صار قبل الأخير لا آخر زر.
        back = _buttons(kb)[-2]
        assert back[1] == "prods:42:2"
        home = _buttons(kb)[-1]
        assert home[1] == "main_menu:back_to_main"

    async def test_pack_list_header_shows_count_and_search_hint(
            self, category, pack):
        from modules.products.handlers.products import render_category_page

        game_id = await category("شحن موبايل ليجندز")
        await _make_mlbb_stash(game_id, pack)

        cb = FakeCallback()
        await render_category_page(cb, _user(), game_id, 0)
        header = cb.sent[0][0]
        assert "132" in header          # 130 رقمية + تمريرتان
        assert "🔍" in header           # تلميح البحث (يرتبط بـ CAT)

    async def test_product_buttons_carry_page(self, category, pack):
        from modules.products.handlers.products import render_category_page

        game_id = await category("شحن موبايل ليجندز")
        await _make_mlbb_stash(game_id, pack)

        cb = FakeCallback()
        await render_category_page(cb, _user(), game_id, 2)
        product_btns = [b for b in _buttons(cb.sent[0][1])
                        if b[1].startswith("product:")]
        # صيغة ProductCallback: product:view:{pid}:{cid}:{page}
        assert all(b[1].endswith(":2") for b in product_btns)

    @pytest.mark.parametrize("data", ["prods:5:0", "prods:42:3"])
    def test_prods_prefix_resolves_public_not_unknown(self, data):
        from services.permission_service import permission_service
        required = permission_service.get_permission_for_callback(data)
        assert required is None, (
            f"{data!r} يجب أن يكون PUBLIC (None) — وصل {required!r}")

    def test_prods_prefix_in_browse_fast_path(self):
        from middlewares.auth import AdminMiddleware
        assert "prods:" in AdminMiddleware.USER_BROWSE_PREFIXES


# ═════════════════════════════════════════════════════════════════════════════
# parity المفاتيح الجديدة
# ═════════════════════════════════════════════════════════════════════════════

class TestF4LocaleParity:

    def test_new_keys_in_both_locales(self):
        import io
        import json
        root = __file__.rsplit("/tests/", 1)[0]
        with io.open(f"{root}/utils/locales/ar.json", encoding="utf-8") as f:
            ar = json.load(f)
        with io.open(f"{root}/utils/locales/en.json", encoding="utf-8") as f:
            en = json.load(f)
        for key in ("store_header_balance", "products_count_hint"):
            assert key in ar, key
            assert key in en, key
