"""
tests/test_phase10_p3v2_f5.py — [PHASE_10.P3v2 / الموجة 5 / F5] لوحة الأدمن
لا تنكسر والحسم في مكانه (أمر V1 §6/F5 — F-11/F-16/F-17).

معايير قبول F5 المغطاة:

  1) 400 منتج وهمي: شاشة منتجات الأدمن تفتح وتقلّب صفحاتها بلا خطأ
     edit_text (كانت تجلب الكل في رسالة واحدة فوق حد 4096).
  2) طلب IN_PROGRESS مزود من شاشة «الطلبات» → أزرار الحسم موجودة بإعادة
     استخدام معالجات لوحة المزودين نفسها (نفس callback_data — العقد الموحد).
  3) التنقل: من شاشة مفاتيح المزود يعود المستخدم إلى قائمة ALU بنقرة.
  4) اختبار صلاحيات: مستخدم بلا manage_orders يُمنع من شاشة التفاصيل
     (وأزرار الحسم الجديدة داخلها).
  5) تصحيح التسميتين المعكوستين (F-17) + أسطر رحلة المزود في التفاصيل.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest


# ── أحداث مزيفة ─────────────────────────────────────────────────────────────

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


def _buttons(kb):
    return [(b.text, b.callback_data)
            for row in kb.inline_keyboard for b in row]


def _admin(role="ADMIN"):
    return SimpleNamespace(telegram_id=555, role=role, language="ar")


# ── fixtures ────────────────────────────────────────────────────────────────

@pytest.fixture
def category():
    async def _make(name="شحن الألعاب"):
        from database.manager import db_manager
        from database.models import Category
        async with db_manager.get_session() as session:
            cat = Category(name=name)
            session.add(cat)
            await session.commit()
            return cat.id
    return _make


@pytest.fixture
def product():
    async def _make(category_id, name, denom=None, price_usd=100):
        from database.manager import db_manager
        from database.models import Product
        async with db_manager.get_session() as session:
            p = Product(category_id=category_id, name=name,
                        price_usd=price_usd, stock_quantity=-1,
                        external_denom=denom)
            session.add(p)
            await session.commit()
            return p.id
    return _make


@pytest.fixture
def provider_order():
    async def _make(status="IN_PROGRESS"):
        from database.constants import OrderStatus
        from database.manager import db_manager
        from database.models import Category, Product, Order, User
        async with db_manager.get_session() as session:
            user = User(telegram_id=990, balance=0, language="ar",
                        first_name="مشتري تجريبي")
            session.add(user)
            cat = Category(name="شحن موبايل ليجندز",
                           is_provider_managed=True)
            session.add(cat)
            await session.flush()
            prod = Product(category_id=cat.id, name="86 Diamonds",
                           price_usd=101, stock_quantity=-1,
                           provider_code="aluu", external_game_code="mlbb")
            session.add(prod)
            await session.flush()
            order = Order(
                user_id=990, product_id=prod.id, price_usd=101,
                status=getattr(OrderStatus, status),
                player_id="800000000", server_id="2001",
                charname="Hero", verified_nickname="ProPlayer",
                provider_code="aluu", provider_order_id="ALU-777",
                partner_order_id="ORD-777")
            session.add(order)
            await session.commit()
            return order.id
    return _make


# ═════════════════════════════════════════════════════════════════════════════
# معيار 1 — 400 منتج: الشاشة تفتح وتتصفح (F5-أ — F-11)
# ═════════════════════════════════════════════════════════════════════════════

class TestF5AdminProductsPagination:

    async def test_400_products_screen_opens_and_pages(self, category, product):
        from modules.admin.handlers.admin import (
            ADM_PRODUCTS_PAGE_SIZE, _render_admin_products_page)

        cat_id = await category()
        for i in range(400):
            await product(cat_id, f"Pack {i:03d}", denom=str(i))

        cb = FakeCallback()
        await _render_admin_products_page(cb, _admin(), 0)
        assert cb.sent, "الشاشة لم تفتح — عين شكوى F-11"
        text, kb = cb.sent[0]
        # 20 زر منتج فقط + حد النص مختصر (أول 40 حرفاً) — دون حد 4096.
        product_btns = [b for b in _buttons(kb) if b[1].startswith("product:")]
        assert len(product_btns) == ADM_PRODUCTS_PAGE_SIZE == 20
        assert len(text) < 4096
        nav = [b for b in _buttons(kb) if b[1].startswith("adm_prods_")]
        assert ("التالي ➡️", "adm_prods_1") in nav
        assert any(t == "1/20" for t, _ in nav)   # 400/20 = 20 صفحة

        # الصفحة 19 (الأخيرة): سابق فقط.
        cb2 = FakeCallback()
        await _render_admin_products_page(cb2, _admin(), 19)
        nav2 = [b for b in _buttons(cb2.sent[0][1])
                if b[1].startswith("adm_prods_")]
        assert ("⬅️ السابق", "adm_prods_18") in nav2
        assert all("التالي" not in t for t, _ in nav2)

    async def test_sql_ordering_applies_to_admin_too(self, category, product):
        """[NAV-CAT v3.0 / المرحلة 5 — 5.9/P-34] الشاشة تعمل LIMIT/OFFSET في
        SQL بترتيب حتمي (name, id) — الفرز الطبيعي في بايثون انتقل مع
        تحميل الكل في الذاكرة (الشاشة كانت تجلب كل المنتجات لتفرزها)."""
        from modules.admin.handlers.admin import _render_admin_products_page

        cat_id = await category()
        await product(cat_id, "1290 Diamonds", denom="1290")
        await product(cat_id, "86 Diamonds", denom="86")
        await product(cat_id, "172 Diamonds", denom="172")
        await product(cat_id, "Twilight Pass")

        cb = FakeCallback()
        await _render_admin_products_page(cb, _admin(), 0)
        names = [t.removeprefix("⚙️ ")
                 for t, cd in _buttons(cb.sent[0][1])
                 if cd.startswith("product:")]
        # ترتيب SQL الحتمي (name, id) — "1…" قبل "8…" ألفبائياً.
        assert names == ["1290 Diamonds", "172 Diamonds",
                         "86 Diamonds", "Twilight Pass"]

    async def test_category_products_paginated(self, category, product):
        from modules.admin.handlers.admin import (
            _render_admin_category_products)

        cat_id = await category("شحن موبايل ليجندز")
        for i in range(45):
            await product(cat_id, f"{i+86} Diamonds", denom=str(i + 86))

        cb = FakeCallback()
        await _render_admin_category_products(cb, _admin(), cat_id, 0)
        text, kb = cb.sent[0]
        product_btns = [b for b in _buttons(kb) if b[1].startswith("product:")]
        assert len(product_btns) == 20
        assert len(text) < 4096
        nav = [b for b in _buttons(kb) if b[1].startswith("adm_cat_prods_")]
        assert ("التالي ➡️", f"adm_cat_prods_{cat_id}_1") in nav

    async def test_permission_denied_without_manage_products(
            self, category, product):
        from database.constants import UserRole
        from modules.admin.handlers.admin import _render_admin_products_page

        cat_id = await category()
        await product(cat_id, "86 Diamonds", denom="86")

        cb = FakeCallback()
        # مستخدم عادي — الصلاحية تُرفض (حارس المعالج كما كان).
        await _render_admin_products_page(
            cb, SimpleNamespace(telegram_id=1,
                                role=UserRole.USER, language="ar"), 0)
        assert not cb.sent
        assert cb.answered     # رسالة رفض الصلاحية


# ═════════════════════════════════════════════════════════════════════════════
# معيار 2 + 5 — حسم IN_PROGRESS في شاشة الطلب + أسطر المزود (F5-ب — F-17)
# ═════════════════════════════════════════════════════════════════════════════

class TestF5InProgressResolution:

    async def test_inprogress_provider_order_has_resolution_buttons(
            self, provider_order):
        from aiogram.fsm.context import FSMContext
        from aiogram.fsm.storage.memory import MemoryStorage
        from aiogram.fsm.storage.base import StorageKey
        from modules.admin.handlers.admin_orders import admin_order_detail

        order_id = await provider_order("IN_PROGRESS")
        cb = FakeCallback(
            data=f"adm_ord_detail_{order_id}_adm_ords_inprogress_0")
        state = FSMContext(storage=MemoryStorage(),
                            key=StorageKey(bot_id=1, chat_id=1, user_id=555))
        await admin_order_detail(cb, state, _admin())

        text, kb = cb.sent[0]
        btns = _buttons(kb)
        from utils.callback_factories import ProviderCallback
        # [NAV-CAT v3.0 / المرحلة 5 — 5.15/5.18] أزرار الحسم تحمل مزود
        # الطلب الفعلي (aluu هنا) وتقود لتأكيد اللوحة (الاسترجاع خلف
        # شاشة تأكيد، والإكمال عبر خطوة الإثبات).
        refund_cb = ProviderCallback(
            action="aluu_pending_refund", order_id=order_id,
            provider_id="aluu").pack()
        complete_cb = ProviderCallback(
            action="aluu_pending_complete", order_id=order_id,
            provider_id="aluu").pack()
        pending_cb = ProviderCallback(
            action="aluu_pending", provider_id="aluu").pack()
        # إعادة استخدام معالجات اللوحة نفسها: نفس callback_data حرفياً.
        assert any(cd == refund_cb for _, cd in btns), "زر الاسترجاع اليدوي غائب"
        assert any(cd == complete_cb for _, cd in btns), "زر الإكمال اليدوي غائب"
        # [5.15/P-71] الاسترجاع لا يجاور الإكمال — صفان مستقلان.
        for row in kb.inline_keyboard:
            cds = [b.callback_data for b in row]
            has_refund = any(c == refund_cb for c in cds)
            has_complete = any(c == complete_cb for c in cds)
            assert not (has_refund and has_complete), (
                "الاسترجاع لا يجاور الإكمال في صف واحد (P-71)")
        # توجيه بسيط لشاشة المعلقين.
        assert any(cd == pending_cb for _, cd in btns)
        # أسطر رحلة المزود الغائبة صارت ظاهرة (F5-ب).
        assert "2001" in text                    # server_id
        assert "Hero" in text                    # charname
        assert "ProPlayer" in text               # verified_nickname
        assert "ALU-777" in text                 # provider_order_id
        assert "ORD-777" in text                 # partner_order_id

    async def test_paid_order_buttons_unchanged(self, provider_order):
        """انحدار: طلب PAID يحتفظ بزرَّي الموافقة/الرفض القائمين.

        [NAV-CAT v3.0 / المرحلة 5 — 5.5/P-31/P-45] الرفض صار خلف شاشة
        تأكيد (adm_ord_rejask_*) وفي صف مستقل لا يجاور زر الموافقة."""
        from aiogram.fsm.context import FSMContext
        from aiogram.fsm.storage.memory import MemoryStorage
        from aiogram.fsm.storage.base import StorageKey
        from modules.admin.handlers.admin_orders import admin_order_detail

        order_id = await provider_order("PAID")
        cb = FakeCallback(
            data=f"adm_ord_detail_{order_id}_adm_ords_pending_0")
        state = FSMContext(storage=MemoryStorage(),
                            key=StorageKey(bot_id=1, chat_id=1, user_id=555))
        await admin_order_detail(cb, state, _admin())
        btns = _buttons(cb.sent[0][1])
        assert any(cd == f"adm_ord_approve_{order_id}" for _, cd in btns)
        # [5.5] زر الرفض يقود لشاشة التأكيد ويحمل سياق الرجوع.
        assert any(cd.startswith(f"adm_ord_rejask_{order_id}_")
                   for _, cd in btns)
        # [5.5] الرفض لا يجاور الموافقة — كل زر في صف مستقل.
        for row in cb.sent[0][1].inline_keyboard:
            cds = [b.callback_data for b in row]
            approve = any(c == f"adm_ord_approve_{order_id}" for c in cds)
            reject = any(c.startswith(f"adm_ord_rejask_{order_id}_")
                         for c in cds)
            assert not (approve and reject), "الرفض لا يجاور الموافقة (P-45)"
        # لا أزرار حسم مزود على طلب PAID.
        assert not any("aluu_pending" in cd for _, cd in btns)

    async def test_no_manage_orders_denied_detail(self, provider_order):
        from aiogram.fsm.context import FSMContext
        from aiogram.fsm.storage.memory import MemoryStorage
        from aiogram.fsm.storage.base import StorageKey
        from database.constants import UserRole
        from modules.admin.handlers.admin_orders import admin_order_detail

        order_id = await provider_order("IN_PROGRESS")
        cb = FakeCallback(
            data=f"adm_ord_detail_{order_id}_adm_ords_inprogress_0")
        state = FSMContext(storage=MemoryStorage(),
                            key=StorageKey(bot_id=1, chat_id=1, user_id=1))
        await admin_order_detail(
            cb, state,
            SimpleNamespace(telegram_id=1, role=UserRole.USER, language="ar"))
        assert not cb.sent          # ممنوع من الشاشة (ومن أزرارها)

    async def test_swapped_labels_fixed(self):
        """F-17: الزر إلى PENDING يسمى «غير مدفوعة» وإلى PAID «مدفوعة —
        قيد التسليم» (تحدَّث القيم لا المفاتيح)."""
        from utils.translations import get_text
        assert "غير مدفوعة" in get_text("adm_orders_unpaid_btn", "ar")
        assert "قيد التسليم" in get_text("adm_orders_pending_btn", "ar")
        assert "Unpaid" in get_text("adm_orders_unpaid_btn", "en")
        assert "Paid" in get_text("adm_orders_pending_btn", "en")


# ═════════════════════════════════════════════════════════════════════════════
# معيار 3 — عمق التنقل في لوحة المزودين (F5-ج — F-16)
# ═════════════════════════════════════════════════════════════════════════════

class TestF5ProviderPanelNavDepth:

    def test_keys_screen_back_goes_to_aluu_menu(self):
        """من شاشة المفاتيح يعود الأدمن لقائمة ALU بنقرة (معيار القبول 3)."""
        from utils.callback_factories import ProviderCallback
        from modules.admin.handlers.admin_providers import _keys_keyboard
        kb = _keys_keyboard("ar")
        back = _buttons(kb)[-1]
        assert back[1] == ProviderCallback(action="aluu_menu").pack()

    def test_sub_screens_back_to_aluu_menu_not_root(self):
        """كل الشاشات الفرعية تعود لقائمة ALU — لا لجذر اللوحة (نمط
        _back_to_aluu_menu الموحد)."""
        from utils.callback_factories import ProviderCallback
        from modules.admin.handlers.admin_providers import (
            _back_to_aluu_menu, _keys_keyboard)
        expected = ProviderCallback(action="aluu_menu").pack()
        assert _buttons(_back_to_aluu_menu("ar", "ADMIN", False))[-1][1] \
            == expected
        assert _buttons(_keys_keyboard("ar"))[-1][1] == expected

    def test_margin_category_drill_returns_to_its_level(self):
        """شاشات الحفر الثانية تعود لمستواها (margin_cat ← قائمة الأقسام)."""
        from utils.callback_factories import ProviderCallback
        from modules.admin.handlers.admin_providers import (
            _category_margin_keyboard)
        kb = _category_margin_keyboard(42, "ar")
        assert _buttons(kb)[-1][1] == ProviderCallback(
            action="aluu_margin_categories").pack()


# ═════════════════════════════════════════════════════════════════════════════
# RBAC للبادئتين الجديدتين (الخط الأحمر 12) + parity
# ═════════════════════════════════════════════════════════════════════════════

class TestF5RbacAndLocale:

    @pytest.mark.parametrize("data,expected", [
        ("adm_prods_3", "manage_products"),
        ("adm_cat_prods_7_1", "manage_products"),
    ])
    def test_new_admin_prefixes_resolve(self, data, expected):
        from services.permission_service import permission_service
        assert permission_service.get_permission_for_callback(data) == expected

    def test_new_keys_in_both_locales(self):
        import io
        import json
        root = __file__.rsplit("/tests/", 1)[0]
        with io.open(f"{root}/utils/locales/ar.json", encoding="utf-8") as f:
            ar = json.load(f)
        with io.open(f"{root}/utils/locales/en.json", encoding="utf-8") as f:
            en = json.load(f)
        for key in ("adm_products_page_title", "adm_order_server",
                    "adm_order_charname", "adm_order_nickname",
                    "adm_order_provider_refs", "adm_order_provider_panel_btn"):
            assert key in ar, key
            assert key in en, key
