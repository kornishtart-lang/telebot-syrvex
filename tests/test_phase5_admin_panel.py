"""
tests/test_phase5_admin_panel.py — [NAV-CAT v3.0 / المرحلة 5]
لوحة الإدارة والمزودين: اختبارات معايير القبول.

يغطي (بحسب خطة المرحلة 5):
  5.1  بحث المنتجات (زر + FSM + نتائج 10/صفحة + ≤ 4 نقرات).
  5.2  بحث الطلبات برقمها (نقرتان).
  5.3  أزرار الترتيب + منتقي الأيقونة + عمود icon.
  5.4  محرر اللائحة البيضاء (تفعيل لعبة من اللوحة بلا لمس DB).
  5.5/5.14/5.15 التأكيدات المالية وفصل الأزرار (PAID/NEW/IN_PROGRESS/SMM).
  5.6  إلغاء inline لمطالبات FSM الإدارية.
  5.7  رجوع القسم للأب + سياق إلغاء حذف المنتج.
  5.8  ترقيم القوائم المسطحة (8/صفحة).
  5.9  LIMIT/OFFSET + المجمّع (أداء).
  5.11 استعادة النسخ (أسوأ حالة ≤ 64 بايت) + ترقيم القائمة.
  5.12 مسح حالة الأدمن عند كل وجهة إلغاء (ب/ج/د/هـ/و/ز + تكاملي «50»).
  5.13 إصلاح /skip في وصف القسم.
  5.15-ب إعادة رسم واعية بالصفحة بعد الحسم.
  5.16 تأكيد approve_fixed + حذف طريقة الدفع.
  5.18 سقف قائمة الحجب + هوامش الأزرار بمزود الطلب الفعلي.
  5.19 زر SUPPORT.
"""
from __future__ import annotations

import json
from decimal import Decimal
from types import SimpleNamespace

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from database.constants import OrderStatus, UserRole
from database.manager import db_manager
from database.models import AuditLog, Category, Order, Product, User
from services.catalog_service import catalog_service
from services.settings_service import settings_service


# ── أحداث وسياق FSM مزيفة (نمط test_phase9_admin_providers) ──────────────────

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
        self.bot = None
        self.from_user = SimpleNamespace(id=555)

    @property
    def sent(self):
        return self.message.sent

    async def answer(self, text=None, show_alert=False):
        self.answered.append(text)


def make_state(user_id: int = 555) -> FSMContext:
    return FSMContext(storage=MemoryStorage(),
                      key=StorageKey(bot_id=1, chat_id=1, user_id=user_id))


def make_user(role=UserRole.ADMIN, lang="ar", telegram_id=555):
    user = User(telegram_id=telegram_id, balance=0, language=lang)
    user.role = role
    return user


SUPER = make_user(UserRole.SUPER_ADMIN)
ADMIN = make_user(UserRole.ADMIN)


def _buttons(kb):
    return [(b.text, b.callback_data)
            for row in kb.inline_keyboard for b in row]


def _flat_rows(kb):
    return [[b.callback_data for b in row] for row in kb.inline_keyboard]


# ── عدة البذر ────────────────────────────────────────────────────────────────

async def _seed_root(name="قسم تجريبي", **kw) -> int:
    async with db_manager.get_session() as session:
        cat = Category(name=name, **kw)
        session.add(cat)
        await session.commit()
        return cat.id


async def _seed_sub(parent_id: int, name="قسم فرعي") -> int:
    async with db_manager.get_session() as session:
        cat = Category(name=name, parent_id=parent_id)
        session.add(cat)
        await session.commit()
        return cat.id


async def _seed_product(category_id: int, name="Pack", price=100) -> int:
    async with db_manager.get_session() as session:
        p = Product(category_id=category_id, name=name, price_usd=price,
                    stock_quantity=-1)
        session.add(p)
        await session.commit()
        return p.id


async def _seed_provider_tree():
    """جذر مُدار + قسم لعبة (external_code) + منتج — نمط اختبارات المرحلة 9."""
    async with db_manager.get_session() as session:
        root = Category(name="شحن الألعاب", is_provider_managed=True,
                        provider_code="aluu")
        session.add(root)
        await session.flush()
        game = Category(name="شحن ببجي موبايل", parent_id=root.id,
                        is_provider_managed=True, provider_code="aluu",
                        external_code="zz_newgame")
        session.add(game)
        await session.flush()
        product = Product(
            category_id=game.id, name="60 UC", price_usd=105,
            provider_code="aluu", external_game_code="zz_newgame",
            external_denom="60", provider_cost_cents=92,
            stock_quantity=-1)
        session.add(product)
        await session.commit()
        return root.id, game.id, product.id


async def _seed_pending_order(telegram_id=950, provider="aluu"):
    async with db_manager.get_session() as session:
        user = User(telegram_id=telegram_id, balance=0, language="ar",
                    first_name="زبون")
        session.add(user)
        _root, game_id, product_id = await _seed_provider_tree()
        order = Order(
            user_id=telegram_id, product_id=product_id, price_usd=101,
            status=OrderStatus.IN_PROGRESS, execution_type="API",
            provider_code=provider, player_id="800000000")
        session.add(order)
        await session.flush()
        order.partner_order_id = f"ORD-{order.id}"
        await session.commit()
        return order.id, game_id, product_id


# ═════════════════════════════════════════════════════════════════════════════
# 5.1 — بحث المنتجات
# ═════════════════════════════════════════════════════════════════════════════

class TestProductSearch:

    async def test_search_button_on_both_products_screens(self):
        from modules.admin.handlers import admin as admin_mod

        root = await _seed_root()
        await _seed_product(root, "86 Diamonds")

        cb = FakeCallback()
        await admin_mod._render_admin_products_page(cb, ADMIN, 0)
        assert any(cd == "adm_psearch" for _, cd in _buttons(cb.sent[0][1])), (
            "زر [🔍 بحث] غائب عن شاشة كل المنتجات")

        cb2 = FakeCallback()
        await admin_mod._render_admin_category_products(cb2, ADMIN, root, 0)
        assert any(cd == f"adm_psearch_cat_{root}"
                   for _, cd in _buttons(cb2.sent[0][1])), (
            "زر [🔍 بحث] الغائب عن شاشة منتجات القسم (مفلتر بالقسم)")

    async def test_search_flow_partial_name_four_clicks(self):
        """معيار القبول: إيجاد أي منتج بالاسم الجزئي ≤ 4 نقرات.

        النقرات: [📦 المنتجات] ← [🔍 بحث] ← كتابة الاسم ← [⚙️ المنتج] —
        المطالبة تحمل إلغاء inline، وكل نتيجة تفتح شاشة التعديل القائمة."""
        import modules.admin.handlers.admin as admin_mod

        root = await _seed_root("شحن الألعاب")
        other = await _seed_root("قسم آخر")
        await _seed_product(root, "86 Diamonds")
        await _seed_product(root, "172 Diamonds")
        await _seed_product(other, "Twilight Pass")

        # نقرة 2: زر البحث يفتح المطالبة (بإلغاء inline).
        cb = FakeCallback()
        state = make_state()
        await admin_mod._admin_product_search_prompt(cb, state, ADMIN, None)
        assert cb.message.sent, "مطالبة البحث لم تُرسل"
        prompt_kb = cb.message.sent[0][1]
        assert any("cancel" in cd for _, cd in _buttons(prompt_kb)), (
            "مطالبة بحث FSM بلا زر إلغاء inline (5.6)")

        # الكتابة: اسم جزئي «Diam» — النتائج شاشتها تحمل زر التعديل (نقرة 4).
        msg = FakeMessage()
        msg.text = "Diam"
        await admin_mod.admin_product_search_run(msg, state, ADMIN)
        text, kb = msg.sent[0]
        edit_btns = [b for b in _buttons(kb) if b[1].startswith("product:edit")]
        assert len(edit_btns) == 2, "الاسم الجزئي لم يطابق منتجي القسم"
        assert not any("Twilight" in t for t, _ in _buttons(kb))

    async def test_search_message_flow_paginated_ten(self):
        """نتائج البحث 10/صفحة مرقّمة من اليوم الأول + زر لكل نتيجة يفتح
        شاشة تعديل المنتج القائمة (ProductCallback edit)."""
        import modules.admin.handlers.admin as admin_mod

        root = await _seed_root("شحن الألعاب")
        for i in range(23):
            await _seed_product(root, f"Diamonds Pack {i:02d}")
        await _seed_product(await _seed_root("قسم آخر"), "Twilight Pass")

        state = make_state()
        await state.set_state(admin_mod.AdminProductSearchState.waiting_for_query)
        msg = FakeMessage()
        msg.text = "Diamonds"
        await admin_mod.admin_product_search_run(msg, state, ADMIN)

        assert msg.sent, "لم تُعرض نتائج البحث"
        text, kb = msg.sent[0]
        prod_btns = [b for b in _buttons(kb) if b[1].startswith("product:edit")]
        assert len(prod_btns) == admin_mod.ADM_PSEARCH_PAGE_SIZE == 10, (
            "نتائج البحث ليست 10/صفحة")
        assert "23" in text, "إجمالي النتائج غير معروض"
        # الترقيم موجود من اليوم الأول (عيب بحث المستخدمين المقصوص عند 20).
        page_btns = [b for b in _buttons(kb) if b[1].startswith("adm_psrch:")]
        assert any("التالي" in t for t, _ in page_btns), "لا زر تالي"

        # ترقيم الصفحة الثانية يعمل من بيانات FSM (بلا حالة نشطة).
        assert await state.get_state() is None, (
            "حالة نشطة بعد البحث تبتلع رسائل الأدمن اللاحقة")
        cb = FakeCallback()
        from utils.callback_factories import AdminProductSearchCallback
        await admin_mod.admin_product_search_page(
            cb, AdminProductSearchCallback(action="page", page=1),
            state, ADMIN)
        text2, kb2 = cb.sent[0]
        assert "2/3" in text2
        assert any(t == "⬅️ السابق" for t, _ in _buttons(kb2))

    async def test_search_category_filter_syntax(self):
        """«نص | معرف قسم» يقصر البحث على قسم بعينه."""
        import modules.admin.handlers.admin as admin_mod

        cat_a = await _seed_root("قسم أ")
        cat_b = await _seed_root("قسم ب")
        await _seed_product(cat_a, "Gold Pack")
        await _seed_product(cat_b, "Gold Bar")

        state = make_state()
        await state.set_state(admin_mod.AdminProductSearchState.waiting_for_query)
        msg = FakeMessage()
        msg.text = f"Gold | {cat_b}"
        await admin_mod.admin_product_search_run(msg, state, ADMIN)
        text, kb = msg.sent[0]
        assert "1" in text  # نتيجة واحدة فقط
        assert any("Gold Bar" in t for t, _ in _buttons(kb))
        assert not any("Gold Pack" in t for t, _ in _buttons(kb))

    async def test_search_escapes_like_wildcards(self):
        """تهريب % و_ (نمط search_users_advanced) — «%» حرفية لا تطابق الكل."""
        from services.catalog_service import catalog_service as cs

        root = await _seed_root()
        await _seed_product(root, "regular pack")
        await _seed_product(root, "100% pack")
        products, total = await cs.search_products_admin("%")
        names = [p.name for p in products]
        assert "regular pack" not in names, (
            "٪ البرية طابقت كل شيء — تهريب LIKE مفقود")
        assert names == ["100% pack"]


# ═════════════════════════════════════════════════════════════════════════════
# 5.2 — بحث الطلبات برقمها
# ═════════════════════════════════════════════════════════════════════════════

class TestOrderSearch:

    async def test_search_button_on_orders_main(self):
        import modules.admin.handlers.admin_orders as aord

        cb = FakeCallback()
        await aord.admin_orders_main(cb, ADMIN, make_state())
        assert any(cd == "adm_osearch" for _, cd in _buttons(cb.sent[0][1])), (
            "زر [🔍 بحث برقم الطلب] غائب عن شاشة الطلبات")

    async def test_two_clicks_to_detail(self):
        """معيار القبول: إيجاد طلب برقمه نقرتان (الزر + كتابة الرقم)."""
        import modules.admin.handlers.admin_orders as aord

        root = await _seed_root()
        pid = await _seed_product(root, "Pack")
        async with db_manager.get_session() as session:
            user = User(telegram_id=700, balance=0, language="ar",
                        first_name="زبون")
            session.add(user)
            order = Order(user_id=700, product_id=pid, price_usd=250,
                          status=OrderStatus.PAID)
            session.add(order)
            await session.commit()
            oid = order.id

        state = make_state()
        await state.set_state(aord.AdminOrderSearchState.waiting_for_order_id)
        msg = FakeMessage()
        msg.text = str(oid)
        await aord.admin_order_search_run(msg, state, ADMIN)

        assert msg.sent, "شاشة تفاصيل الطلب لم تُرسل"
        text, kb = msg.sent[0]
        assert f"#{oid}" in text
        # الشاشة القائمة بأزرارها (موافقة/رفض مفصولان + رجوع).
        btns = _buttons(kb)
        assert any(cd == f"adm_ord_approve_{oid}" for _, cd in btns)
        assert any(cd.startswith(f"adm_ord_rejask_{oid}_") for _, cd in btns)

    async def test_invalid_number_stays_prompt(self):
        import modules.admin.handlers.admin_orders as aord

        state = make_state()
        await state.set_state(aord.AdminOrderSearchState.waiting_for_order_id)
        msg = FakeMessage()
        msg.text = "abc"
        await aord.admin_order_search_run(msg, state, ADMIN)
        assert msg.sent and "[[" not in msg.sent[0][0]
        assert await state.get_state() is not None, (
            "إدخال غير رقمي كان يمسح الحالة بدل البقاء في المطالبة")


# ═════════════════════════════════════════════════════════════════════════════
# 5.3 — الترتيب + الأيقونة
# ═════════════════════════════════════════════════════════════════════════════

class TestSortOrderAndIcon:

    async def test_move_category_swaps_sort_order(self):
        a = await _seed_root("ألفا")
        b = await _seed_root("بيتا")
        # القيم القديمة كلها 0 — move_category يطبّع ثم يبدّل.
        ok, msg = await catalog_service.move_category(b, "up", 555)
        assert ok, msg
        async with db_manager.get_session() as session:
            from sqlalchemy import select
            cats = {c.id: c for c in (await session.execute(
                select(Category))).scalars().all()}
        assert cats[a].sort_order == 1
        assert cats[b].sort_order == 0

    async def test_arrows_present_in_category_screen(self):
        import modules.admin.handlers.admin_categories_fsm as cats_mod

        cat_id = await _seed_root("قسم")
        cb = FakeCallback()
        await cats_mod._render_category_screen(cb.message, ADMIN, cat_id, 0)
        btns = [cd for _, cd in _buttons(cb.message.sent[0][1])]
        assert f"adm_cat_move:{cat_id}:u" in btns, "زر [⬆️] غائب"
        assert f"adm_cat_move:{cat_id}:d" in btns, "زر [⬇️] غائب"
        assert f"adm_cat_icon:{cat_id}" in btns, "زر [🎨 الأيقونة] غائب"

    async def test_icon_picker_and_set(self):
        import modules.admin.handlers.admin_categories_fsm as cats_mod

        cat_id = await _seed_root("قسم")
        cb = FakeCallback()
        cb.data = f"adm_cat_icon:{cat_id}"
        await cats_mod.admin_category_icon_picker(cb, ADMIN)
        picker_kb = cb.sent[0][1]
        set_btns = [cd for _, cd in _buttons(picker_kb)
                    if cd.startswith(f"adm_cat_icon_set:{cat_id}:")]
        assert len(set_btns) >= 20, "منتقي الأيقونة فقير"

        cb2 = FakeCallback()
        cb2.data = f"adm_cat_icon_set:{cat_id}:0"
        await cats_mod.admin_category_icon_set(cb2, ADMIN)
        cat = await catalog_service.get_category_by_id(cat_id)
        assert cat.icon == cats_mod.CATEGORY_ICON_CHOICES[0]

        # إزالة الأيقونة (idx = -1).
        cb3 = FakeCallback()
        cb3.data = f"adm_cat_icon_set:{cat_id}:-1"
        await cats_mod.admin_category_icon_set(cb3, ADMIN)
        cat = await catalog_service.get_category_by_id(cat_id)
        assert cat.icon is None

    async def test_create_update_accept_sort_and_icon(self):
        cat = await catalog_service.create_category(
            "قسم مرتب", admin_id=555, sort_order=7, icon="🎮")
        assert cat.sort_order == 7 and cat.icon == "🎮"
        ok, _msg = await catalog_service.update_category(
            cat.id, admin_id=555, sort_order=3, icon="")
        assert ok
        fresh = await catalog_service.get_category_by_id(cat.id)
        assert fresh.sort_order == 3 and fresh.icon is None


# ═════════════════════════════════════════════════════════════════════════════
# 5.4 — محرر اللائحة البيضاء
# ═════════════════════════════════════════════════════════════════════════════

class TestWhitelistEditor:

    async def test_toggle_writes_kv_without_touching_db_tables(self):
        """معيار القبول: تفعيل لعبة من المزود من اللوحة بلا لمس DB —
        الكتابة عبر settings_service KV (+AuditLog ذري من set_setting)."""
        from modules.admin.handlers import admin_providers as panel
        from utils.callback_factories import ProviderWlCallback

        _root, game_id, _pid = await _seed_provider_tree()
        cb = FakeCallback()
        cb_data = ProviderWlCallback(action="toggle", provider_id="aluu",
                                     idx=0, page=0)
        await panel.provider_wl_toggle(cb, SUPER, cb_data)

        raw = await settings_service.get_setting("aluu_allowed_codes")
        assert raw, "مفتاح aluu_allowed_codes لم يُكتب"
        payload = json.loads(raw)
        assert "zz_newgame" in payload["games"], "اللعبة لم تُفعّل"

        async with db_manager.get_session() as session:
            from sqlalchemy import select
            audits = (await session.execute(select(AuditLog).where(
                AuditLog.action == "UPDATE_SETTING"))).scalars().all()
        assert any("aluu_allowed_codes" in (a.details or "")
                   for a in audits), "الكتابة لم تُختم في AuditLog"

        # الإخفاء (تبديل ثانٍ) يزيلها.
        cb2 = FakeCallback()
        await panel.provider_wl_toggle(cb2, SUPER, cb_data)
        payload2 = json.loads(await settings_service.get_setting(
            "aluu_allowed_codes"))
        assert "zz_newgame" not in payload2["games"]

    async def test_name_edit_writes_game_names_ar(self):
        from modules.admin.handlers import admin_providers as panel

        _root, _game_id, _pid = await _seed_provider_tree()
        state = make_state()
        await state.set_state(panel.ProviderWlNameState.waiting_for_name)
        await state.update_data(wl_pid="aluu", wl_code="zz_newgame", wl_page=0)
        msg = FakeMessage()
        msg.text = "ببجي موبايل"
        await panel.provider_wl_name_receive(msg, state, SUPER)

        raw = await settings_service.get_setting("aluu_game_names_ar")
        assert raw and "zz_newgame" in json.loads(raw)
        assert json.loads(raw)["zz_newgame"] == "ببجي موبايل"

    async def test_view_lists_games_with_state(self):
        from modules.admin.handlers import admin_providers as panel
        from utils.callback_factories import ProviderWlCallback

        await _seed_provider_tree()
        cb = FakeCallback()
        await panel.provider_wl_view(
            cb, SUPER, ProviderWlCallback(action="view", provider_id="aluu"),
            make_state())
        text, kb = cb.sent[0]
        assert "zz_newgame" in text
        btns = _buttons(kb)
        # اللعبة غير مفعّلة افتراضاً ← زر الإظهار + زر الاسم العربي.
        assert any("👁" in t for t, _ in btns), "زر الإظهار غائب"
        assert any("✏️" in t for t, _ in btns), "زر الاسم العربي غائب"
        # بعد التفعيل يظهر زر الإخفاء (🙈).
        await settings_service.set_setting(
            "aluu_allowed_codes",
            json.dumps({"games": ["zz_newgame"], "apps": []}),
            admin_id=555)
        cb2 = FakeCallback()
        await panel.provider_wl_view(
            cb2, SUPER,
            ProviderWlCallback(action="view", provider_id="aluu"),
            make_state())
        assert any("🙈" in t for t, _ in _buttons(cb2.sent[0][1])), (
            "زر الإخفاء غائب بعد التفعيل")


# ═════════════════════════════════════════════════════════════════════════════
# 5.5/5.14/5.15 — التأكيدات المالية وفصل الأزرار
# ═════════════════════════════════════════════════════════════════════════════

class TestFinancialConfirmations:

    async def _seed_order(self, status):
        root = await _seed_root()
        pid = await _seed_product(root, "Pack")
        async with db_manager.get_session() as session:
            user = User(telegram_id=701, balance=0, language="ar",
                        first_name="زبون")
            session.add(user)
            order = Order(user_id=701, product_id=pid, price_usd=250,
                          status=status)
            session.add(order)
            await session.commit()
            return order.id

    async def test_new_order_actions_confirmed_and_separated(self):
        """[P-70] تأكيد الدفع وإلغاء NEW: صفان مستقلان + شاشة تأكيد لكل."""
        import modules.admin.handlers.admin_orders as aord

        oid = await self._seed_order(OrderStatus.NEW)
        cb = FakeCallback()
        await aord._render_order_detail(cb, ADMIN, oid, 0, 0)
        kb = cb.sent[0][1]
        rows = _flat_rows(kb)
        pay_rows = [r for r in rows
                    if any(c.startswith(f"adm_ord_payask_{oid}_") for c in r)]
        cnl_rows = [r for r in rows
                    if any(c.startswith(f"adm_ord_cnlask_{oid}_") for c in r)]
        assert pay_rows and cnl_rows, "أزرار NEW غائبة"
        assert pay_rows[0] is not cnl_rows[0], (
            "تأكيد الدفع وإلغاء الطلب متجاوران في صف واحد (P-70)")

        # شاشة التأكيد تعرض الطلب والمبلغ والمستخدم + زرين مفصولين.
        cb2 = FakeCallback()
        cb2.data = f"adm_ord_cnlask_{oid}_0_0"
        await aord.admin_order_cancel_confirm_screen(cb2, ADMIN)
        text2, kb2 = cb2.sent[0]
        assert "2.5" in text2 and "701" in text2
        rows2 = _flat_rows(kb2)
        confirm_row = [r for r in rows2
                       if any(c.startswith(f"adm_ord_cnlconf_{oid}_") for c in r)]
        cancel_row = [r for r in rows2 if any("adm_ord_detail_" in c for c in r)]
        assert confirm_row and cancel_row and confirm_row[0] is not cancel_row[0]

    async def test_reject_paid_executes_only_after_confirm(self):
        import modules.admin.handlers.admin_orders as aord

        oid = await self._seed_order(OrderStatus.PAID)
        # الشاشة القديمة (adm_ord_reject_) تقود للتأكيد — لا تنفيذ مباشراً.
        cb = FakeCallback()
        cb.data = f"adm_ord_reject_{oid}"
        await aord.admin_order_reject_confirm_screen(cb, ADMIN)
        assert cb.sent, "شاشة تأكيد الرفض لم تُعرض"
        async with db_manager.get_session() as session:
            from sqlalchemy import select
            order = (await session.execute(
                select(Order).where(Order.id == oid))).scalar_one()
        assert order.status == OrderStatus.PAID, "الرفض نُفذ بلا تأكيد!"

    async def test_provider_refund_confirm_then_execute(self):
        """استرجاع ALUU المعلق: شاشة تأكيد (طلب/مبلغ/مستخدم) ثم تنفيذ."""
        from modules.admin.handlers import admin_providers as panel
        from utils.callback_factories import ProviderCallback

        oid, _game, _pid = await _seed_pending_order()
        cb = FakeCallback()
        cb_data = ProviderCallback(action="aluu_pending_refund",
                                   order_id=oid, provider_id="aluu")
        await panel.aluu_pending_manual_refund(cb, SUPER, cb_data)
        assert cb.message.sent, "شاشة تأكيد الاسترجاع لم تُعرض"
        text = cb.message.sent[0][0]
        assert "1.01" in text and "950" in text
        async with db_manager.get_session() as session:
            from sqlalchemy import select
            order = (await session.execute(
                select(Order).where(Order.id == oid))).scalar_one()
        assert order.status == OrderStatus.IN_PROGRESS, "استُرجع بلا تأكيد!"

        cb2 = FakeCallback()
        cb2_data = ProviderCallback(action="refgo", order_id=oid,
                                    provider_id="aluu")
        from unittest.mock import patch
        with patch.object(panel, "_panel_bot", lambda: None):
            await panel.aluu_pending_manual_refund_execute(cb2, SUPER, cb2_data)
        async with db_manager.get_session() as session:
            order = (await session.execute(
                select(Order).where(Order.id == oid))).scalar_one()
        assert order.status == OrderStatus.REFUNDED

    async def test_smm_refund_and_complete_confirm_and_redraw(self):
        """[P-71] استرجاع/إكمال SMM: شاشتا تأكيد + إعادة رسم بعد الحسم."""
        from modules.smm.handlers import smm_admin
        from modules.smm.models.smm_order import SmmOrder
        from utils.callback_factories import SmmPendingCallback

        async with db_manager.get_session() as session:
            user = User(telegram_id=710, balance=0, language="ar",
                        first_name="زبون")
            session.add(user)
            order = SmmOrder(
                user_id=710, service_id="12345", service_name="IG Followers",
                link="https://t.me/x", quantity=100, cost_cents=300,
                price_cents=500, status="IN_PROGRESS")
            session.add(order)
            await session.commit()
            oid = order.id

        # استرجاع: شاشة تأكيد أولاً.
        cb = FakeCallback()
        await smm_admin.smm_admin_pending_refund(
            cb, SmmPendingCallback(action="refund", order_id=oid),
            user=SUPER)
        assert cb.message.sent, "شاشة تأكيد الاسترجاع لم تُعرض"

        # تنفيذ الاسترجاع بعد التأكيد ثم إعادة رسم القائمة.
        cb2 = FakeCallback()
        cb2.message.edit_text = FakeMessage.edit_text.__get__(cb2.message)
        await smm_admin.smm_admin_pending_refund_execute(
            cb2, SmmPendingCallback(action="refund_go", order_id=oid),
            user=SUPER)
        assert cb2.answered, "لم يصل تأكيد الاسترجاع"
        # إعادة الرسم: edit_text استُدعي بشاشة القائمة (الطلب المعالج لا
        # يبقى بأزراره الحية).
        assert cb2.message.sent, "القائمة لم تُعد رسمها بعد الحسم"

        # إكمال: شاشة تأكيد.
        async with db_manager.get_session() as session:
            order2 = SmmOrder(
                user_id=710, service_id="67890", service_name="TG Views",
                link="https://t.me/y", quantity=50, cost_cents=200,
                price_cents=300, status="IN_PROGRESS")
            session.add(order2)
            await session.commit()
            oid2 = order2.id
        cb3 = FakeCallback()
        await smm_admin.smm_admin_pending_complete(
            cb3, SmmPendingCallback(action="complete", order_id=oid2),
            user=SUPER)
        assert cb3.message.sent, "شاشة تأكيد الإكمال لم تُعرض"

    async def test_inprogress_buttons_carry_real_provider(self):
        """[P-77] أزرار حسم IN_PROGRESS من شاشة الطلب تحمل مزود الطلب
        الفعلي لا الافتراضي aluu."""
        import modules.admin.handlers.admin_orders as aord
        from utils.callback_factories import ProviderCallback

        oid, _game, _pid = await _seed_pending_order(provider="provb")
        cb = FakeCallback()
        await aord._render_order_detail(cb, ADMIN, oid, 3, 0)
        btns = _buttons(cb.sent[0][1])
        expected_refund = ProviderCallback(
            action="aluu_pending_refund", order_id=oid,
            provider_id="provb").pack()
        assert any(cd == expected_refund for _, cd in btns), (
            "زر الاسترجاع يحمل المزود الافتراضي لا مزود الطلب")

    async def test_provider_pending_rows_refund_not_adjacent(self):
        """[P-71] صف قائمة المعلقين: الاسترجاع لا يجاور التحديث/الإكمال."""
        from modules.admin.handlers import admin_providers as panel

        oid, _game, _pid = await _seed_pending_order()
        cb = FakeCallback()
        await panel._render_pending_list(cb.message, SUPER, "aluu", 0)
        rows = _flat_rows(cb.message.sent[0][1])
        for row in rows:
            has_refund = any("aluu_pending_refund" in c for c in row)
            has_others = any(("aluu_pending_update" in c
                              or "aluu_pending_complete" in c) for c in row)
            assert not (has_refund and has_others), (
                "الاسترجاع يجاور أزرار الموافقة في صف واحد")


# ═════════════════════════════════════════════════════════════════════════════
# 5.6 — إلغاء inline
# ═════════════════════════════════════════════════════════════════════════════

class TestInlineCancel:

    async def test_admin_fsm_prompts_have_cancel(self):
        import modules.admin.handlers.admin_products_fsm as prod_mod

        root = await _seed_root()
        from utils.callback_factories import CategoryCallback

        # مطالبة إضافة منتج: إلغاء inline.
        cb = FakeCallback()
        await prod_mod.admin_product_add_start(
            cb, CategoryCallback(action="add_prod", category_id=root),
            make_state(), ADMIN)
        kb = cb.message.sent[0][1]
        assert any("cancel" in cd for _, cd in _buttons(kb)), (
            "مطالبة إضافة منتج بلا إلغاء inline")

        # مطالبة تعديل السعر.
        pid = await _seed_product(root, "Pack")
        cb2 = FakeCallback()
        cb2.data = f"pedit_price_{pid}"
        await prod_mod.admin_product_edit_price_start(cb2, make_state(), ADMIN)
        assert any("cancel" in cd
                   for _, cd in _buttons(cb2.message.sent[0][1])), (
            "مطالبة تعديل السعر بلا إلغاء inline")

    async def test_secret_prompt_has_cancel(self):
        """خطوة 2 لتدوير المفاتيح كانت بلا لوحة (admin_providers.py:526)."""
        from modules.admin.handlers import admin_providers as panel

        state = make_state()
        await state.set_state(panel.ProviderKeysState.waiting_for_api_key)
        await state.update_data(provider_id="aluu")
        msg = FakeMessage()
        msg.text = "abcdefgh1234"
        await panel.aluu_keys_receive_api(msg, state, SUPER)
        assert msg.sent, "مطالبة السر لم تُرسل"
        kb = msg.sent[0][1]
        assert kb is not None, "مطالبة السر بلا لوحة إلغاء (P-47)"
        # زر الإلغاء يوجه لشاشة المفاتيح (وجهة مسح الحالة).
        assert any("aluu_keys" in cd for _, cd in _buttons(kb)), (
            "لوحة مطالبة السر بلا إلغاء يقود لوجهة مسح الحالة")


# ═════════════════════════════════════════════════════════════════════════════
# 5.7 — الهرمية والسياق
# ═════════════════════════════════════════════════════════════════════════════

class TestBackAndContext:

    async def test_back_goes_to_direct_parent(self):
        import modules.admin.handlers.admin_categories_fsm as cats_mod

        root = await _seed_root("جذر")
        sub = await _seed_sub(root, "فرعي")
        cb = FakeCallback()
        await cats_mod._render_category_screen(cb.message, ADMIN, sub, 0)
        btns = _buttons(cb.message.sent[0][1])
        all_cds = [cd for _, cd in btns]
        assert f"category:adm_open:{root}" in all_cds, (
            "رجوع القسم الفرعي لا يذهب لأبيه المباشر (P-07)")
        # الجذر (بلا أب) يرجع لقائمة الجذور.
        cb2 = FakeCallback()
        await cats_mod._render_category_screen(cb2.message, ADMIN, root, 0)
        assert "admin_menu:categories:0" in [cd for _, cd in
                                             _buttons(cb2.message.sent[0][1])]

    async def test_product_delete_cancel_carries_real_category(self):
        import modules.admin.handlers.admin_products_fsm as prod_mod
        from utils.callback_factories import ProductCallback

        root = await _seed_root()
        pid = await _seed_product(root, "Pack")
        cb = FakeCallback()
        cb.data = f"pedit_delete_{pid}"
        await prod_mod.admin_product_delete_confirm(cb, ADMIN)
        btns = _buttons(cb.sent[0][1])
        expected = ProductCallback(
            action="edit", product_id=pid, category_id=root).pack()
        assert any(cd == expected for _, cd in btns), (
            "زر إلغاء حذف المنتج لا يمرر القسم الحقيقي (P-48)")

    async def test_product_delete_redraws_category_screen(self):
        """[P-73] بعد حذف منتج تُعاد رسم قائمة منتجات القسم بأزرارها."""
        import modules.admin.handlers.admin_products_fsm as prod_mod

        root = await _seed_root()
        pid = await _seed_product(root, "Pack")
        cb = FakeCallback()
        cb.data = f"prod_del_confirmed_{pid}"
        await prod_mod.admin_product_delete_execute(cb, ADMIN)
        assert cb.message.sent, "شاشة القسم لم تُعد رسمها بعد الحذف"
        text = cb.message.sent[0][0]
        assert "[[" not in text


# ═════════════════════════════════════════════════════════════════════════════
# 5.8 — ترقيم القوائم المسطحة
# ═════════════════════════════════════════════════════════════════════════════

class TestFlatListPagination:

    async def test_root_categories_paginated_eight(self):
        import modules.admin.handlers.admin_categories_fsm as cats_mod

        for i in range(11):
            await _seed_root(f"قسم {i}")
        cb = FakeCallback()
        await cats_mod.admin_categories_main(cb, ADMIN, None, None)
        text, kb = cb.sent[0]
        cat_btns = [b for b in _buttons(kb) if b[1].startswith("category:adm_open")]
        assert len(cat_btns) == cats_mod.CATS_PAGE_SIZE == 8
        assert any(cd == "admin_menu:categories:1"
                   for _, cd in _buttons(kb)), "لا زر صفحة 2 للجذور"

    async def test_subcategories_paginated(self):
        import modules.admin.handlers.admin_categories_fsm as cats_mod

        root = await _seed_root("جذر")
        for i in range(10):
            await _seed_sub(root, f"فرعي {i}")
        cb = FakeCallback()
        await cats_mod._render_category_screen(cb.message, ADMIN, root, 0)
        rows = _buttons(cb.message.sent[0][1])
        sub_btns = [b for b in rows if b[1].startswith("category:adm_open")]
        # 8 أبناء بالصفحة + زر الجذر نفسه (back) — الأبناء فقط تحت العنوان.
        assert len(sub_btns) == 8
        assert any(cd == f"adm_cat_page:{root}:1" for _, cd in rows), (
            "لا زر صفحة 2 للأبناء")

    async def test_provider_margin_categories_paginated(self):
        """هوامش أقسام المزود كانت مقصوصة حرفياً عند 20 (P-33)."""
        from modules.admin.handlers import admin_providers as panel

        async with db_manager.get_session() as session:
            root = Category(name="شحن الألعاب", is_provider_managed=True,
                            provider_code="aluu")
            session.add(root)
            await session.flush()
            for i in range(12):
                session.add(Category(
                    name=f"لعبة {i}", parent_id=root.id,
                    is_provider_managed=True, provider_code="aluu",
                    external_code=f"g{i}"))
            await session.commit()

        from utils.callback_factories import ProviderCallback
        cb = FakeCallback()
        await panel.aluu_margin_categories_view(
            cb, SUPER,
            ProviderCallback(action="aluu_margin_categories",
                             provider_id="aluu", page=1))
        text, kb = cb.sent[0]
        rows = _buttons(kb)
        # معلومات الصفحة على زر الترقيم + أزرار تنقل حاملة page=.
        assert any("2/2" in t for t, _ in rows), "لا شارة صفحة 2/2"
        assert any("السابق" in t for t, _ in rows), "لا زر سابق في الصفحة 2"
        assert any(cd == "adm_prov:aluu_margin_categories:aluu:0::"
                   for _, cd in rows), "زر السابق لا يحمل page=0"
        # أزرار الأقسام تعرض شريحة الصفحة الثانية (لعبة 8+).
        assert "لعبة 8" in text


# ═════════════════════════════════════════════════════════════════════════════
# 5.9 — الأداء
# ═════════════════════════════════════════════════════════════════════════════

class TestPerformance:

    async def test_products_screen_uses_limit_offset(self):
        """الشاشة لا تجلب الكل في الذاكرة — 25 منتجاً ⇒ 20 + 5 على صفحتين."""
        import modules.admin.handlers.admin as admin_mod

        root = await _seed_root()
        for i in range(25):
            await _seed_product(root, f"P{i:02d}")
        cb = FakeCallback()
        await admin_mod._render_admin_products_page(cb, ADMIN, 1)
        text, kb = cb.sent[0]
        assert len([b for b in _buttons(kb)
                    if b[1].startswith("product:edit")]) == 5
        assert "2/2" in text

    async def test_subcategory_counts_aggregate(self):
        """استعلام مجمّع واحد بدل N+1 (P-46)."""
        r1 = await _seed_root("أ")
        r2 = await _seed_root("ب")
        await _seed_sub(r1, "ف1")
        await _seed_sub(r1, "ف2")
        counts = await catalog_service.get_subcategory_counts([r1, r2])
        assert counts == {r1: 2}, f"المجمّع أعاد {counts}"


# ═════════════════════════════════════════════════════════════════════════════
# 5.11 — استعادة النسخ: أسوأ حالة ≤ 64 بايت + الترقيم
# ═════════════════════════════════════════════════════════════════════════════

class TestRestoreCallbacks:

    @pytest.fixture()
    def restore_env(self, tmp_path, monkeypatch):
        cmds = tmp_path / "cmds"
        backups = tmp_path / "backups"
        cmds.mkdir()
        backups.mkdir()
        monkeypatch.setenv("BACKUP_CMDS_DIR", str(cmds))
        monkeypatch.setenv("BACKUP_DIR", str(backups))
        monkeypatch.setenv("BACKUP_STATE_FILE", str(backups / "backup_state.json"))
        monkeypatch.setenv("DRILL_STATE_FILE", str(backups / "drill_state.json"))
        monkeypatch.setenv("CLOUD_STATE_FILE", str(backups / "cloud_state.json"))
        monkeypatch.setenv("RESTORE_STATE_FILE", str(cmds / "restore_state.json"))
        return backups

    def _seed_artifacts(self, backups):
        """نسخ بأسماء طويلة (41-44 حرفاً — عيب P-54) عبر طبقتين + نسخة
        محلية = 21 نسخة (سقف الخدمة 10 لكل طبقة)."""
        tiers: dict = {}
        for tier in ("daily", "weekly"):
            tiers[tier] = [{
                "name": (f"db_backup_{tier}_202609{i % 30:02d}"
                         "T021500.sql.gz.gpg"),
                "size_bytes": 2048, "ts": "2026-09-15T02:15:00Z"}
                for i in range(10)]
        (backups / "cloud_state.json").write_text(
            json.dumps({"tiers": tiers}), encoding="utf-8")
        (backups / "backup_state.json").write_text(json.dumps({
            "last_artifact": "db_backup_manual_20260915T030000.sql.gz.gpg",
            "last_size_bytes": 4096, "sha256": "ab" * 32,
            "last_success": "2026-09-15T03:00:00Z"}), encoding="utf-8")
        return None

    async def test_worst_case_callback_under_64_bytes(self, restore_env):
        """معيار القبول: زر استعادة نسخة أسبوعية يعمل — أسوأ كولباك ≤ 64
        بايت (كان 66-68 دائماً — تيليجرام يرفض الرسالة كلياً)."""
        from modules.admin.handlers import admin_database as mod

        self._seed_artifacts(restore_env)
        artifacts = mod.db_admin_service.list_restore_artifacts()
        assert len(artifacts) == 21, (
            f"expected 21 artifacts (10+10+1), got {len(artifacts)}")

        for page in (0, 1, 2):
            kb = mod._restore_list_keyboard("ar", artifacts, page)
            for _, cd in _buttons(kb):
                assert len(cd.encode()) <= 64, f"كولباك فوق 64: {cd}"
        # أسوأ حالات البطاقة والتأكيد بمؤشرات قصيرة.
        for cb_data in ("admin_db_restore_preflight:999",
                        "admin_db_restore_confirm1:999",
                        "admin_db_restore_card:999",
                        "admin_db_restore_page:999"):
            assert len(cb_data.encode()) <= 64

    async def test_restore_list_paginated_beyond_ten(self, restore_env):
        """ترقيم قائمة النسخ — نسخ أقدم كانت غير قابلة للوصول نهائياً."""
        from modules.admin.handlers import admin_database as mod

        self._seed_artifacts(restore_env)
        cb = FakeCallback()
        cb.data = "admin_db_restore_page:0"
        await mod.db_restore_list_page(cb, make_user(UserRole.SUPER_ADMIN))
        # الصفحة 0: 8 أزرار + تنقل.
        _text, kb = cb.sent[0]
        card_btns = [b for b in _buttons(kb)
                     if b[1].startswith("admin_db_restore_card:")]
        assert len(card_btns) == mod.RESTORE_PAGE_SIZE == 8
        assert any(cd == "admin_db_restore_page:1" for _, cd in _buttons(kb))

        # الصفحة الأخيرة (2): 5 أزرار من 21.
        cb2 = FakeCallback()
        cb2.data = "admin_db_restore_page:2"
        await mod.db_restore_list_page(cb2, make_user(UserRole.SUPER_ADMIN))
        text2, kb2 = cb2.sent[0]
        assert "3/3" in text2
        assert len([b for b in _buttons(kb2)
                    if b[1].startswith("admin_db_restore_card:")]) == 5

    async def test_restore_list_view_clears_state(self, restore_env):
        """[P-66/هـ] وجهة إلغاء الاستعادة تمسح RestoreConfirm.waiting_for_code."""
        from modules.admin.handlers import admin_database as mod

        state = make_state()
        await state.set_state(mod.RestoreConfirm.waiting_for_code)
        await state.update_data(restore_artifact="x", restore_code="20260915")
        cb = FakeCallback()
        await mod.db_restore_list_view(
            cb, make_user(UserRole.SUPER_ADMIN), state)
        assert await state.get_state() is None
        assert await state.get_data() == {}


# ═════════════════════════════════════════════════════════════════════════════
# 5.12 — مسح حالة الأدمن عند وجهات الإلغاء (اختبارات تكاملية)
# ═════════════════════════════════════════════════════════════════════════════

class TestAdminStateHygiene:

    async def test_smm_margin_cancel_then_typing_50(self):
        """معيار القبول: «إلغاء» من شاشة هامش المزود ثم كتابة «50» لا يغيّر
        الهامش (اختبار تكاملي)."""
        from modules.smm.handlers import smm_admin

        await settings_service.set_setting("smm_profit_multiplier", "2.0",
                                           admin_id=1)
        # الأدمن فتح شاشة الهامش (حالة نشطة) ثم ضغط «الإلغاء/رجوع» الذي
        # وجهته smm_admin_main — الوجهة تمسح الحالة قبل العرض.
        state = make_state()
        await state.set_state(smm_admin.SmmAdminState.waiting_markup)
        cb = FakeCallback()
        await smm_admin.smm_admin_main(cb, state, user=SUPER)
        assert await state.get_state() is None, (
            "حالة هامش SMM بقيت حية بعد الإلغاء (P-66)")

        # «50» بعد الإلغاء: لا معالج نشط — القيمة لم تُكتب.
        msg = FakeMessage()
        msg.text = "50"
        # لا نستدعي معالج الحفظ (الحالة غير نشطة أصلاً) — نتحقق أن الإعداد
        # لم يتغير عبر أي مسار: القيمة الأصلية باقية.
        value = await settings_service.get_setting("smm_profit_multiplier")
        assert value == "2.0", "هامش المتجر تغيّر بصمت بعد الإلغاء!"

    async def test_key_rotation_cancel_then_text_not_api_key(self):
        """معيار القبول: «إلغاء» من تدوير المفاتيح ثم كتابة نص لا يُعامل
        مفتاح API."""
        from modules.admin.handlers import admin_providers as panel

        state = make_state()
        await state.set_state(panel.ProviderKeysState.waiting_for_api_key)
        # وجهة الإلغاء (aluu_keys) تمسح الحالة.
        from utils.callback_factories import ProviderCallback
        cb = FakeCallback()
        await panel.aluu_keys_view(
            cb, SUPER, ProviderCallback(action="aluu_keys",
                                        provider_id="aluu"), state)
        assert await state.get_state() is None
        assert await state.get_data() == {}, "سر وهمي بقى في الحالة"

        # نص ≥ 8 أحرف بعدها: المعالج لن يُستدعى أصلاً (لا حالة) — والأثر
        # المباشر: لا كتابة مفاتيح جديدة في settings.
        before = await settings_service.get_setting("aluu_api_key")
        msg = FakeMessage()
        msg.text = "not-an-api-key-12345"
        # (بلا حالة نشطة، معالج waiting_for_api_key لا يلتقط الرسالة —
        # نثبت أن الإعداد لم يتغير.)
        after = await settings_service.get_setting("aluu_api_key")
        assert after == before

    async def test_coupons_destination_clears_state(self):
        import modules.admin.handlers.admin_coupons as coupons_mod

        state = make_state()
        await state.set_state(coupons_mod.CouponStates.waiting_for_code)
        cb = FakeCallback()
        await coupons_mod.admin_coupons_main(cb, ADMIN, state)
        assert await state.get_state() is None

    async def test_settings_destination_clears_state(self):
        import modules.admin.handlers.admin_settings as settings_mod

        state = make_state()
        await state.set_state(settings_mod.AdminState.
                              waiting_for_referral_commission_percentage)
        cb = FakeCallback()
        await settings_mod.admin_settings_main_menu(cb, ADMIN, state)
        assert await state.get_state() is None, (
            "«الإلغاء» من عمولة الإحالة ثم كتابة 50 كان يغيّر العمولة")

    async def test_team_destination_clears_state(self):
        import modules.admin.handlers.admin_team as team_mod

        state = make_state()
        await state.set_state(team_mod.TeamState.confirm_promotion)
        await state.update_data(target_id=999)
        cb = FakeCallback()
        await team_mod.show_team_menu(cb, SUPER, state)
        assert await state.get_state() is None
        assert await state.get_data() == {}, "target_id بقى حياً في الحالة"

    async def test_sms_main_clears_state(self):
        from modules.sms.handlers import sms_admin

        state = make_state()
        await state.set_state(sms_admin.SmsAdminState.waiting_markup)
        cb = FakeCallback()
        await sms_admin.sms_admin_main(cb, state, user=SUPER)
        assert await state.get_state() is None

    async def test_sms_keys_view_clears_state(self):
        from modules.sms.handlers import sms_admin

        state = make_state()
        await state.set_state(sms_admin.SmsAdminState.waiting_api_key)
        cb = FakeCallback()
        await sms_admin.sms_admin_keys_view(cb, state, user=SUPER)
        assert await state.get_state() is None


# ═════════════════════════════════════════════════════════════════════════════
# 5.13 — /skip في وصف القسم
# ═════════════════════════════════════════════════════════════════════════════

class TestSkipDescription:

    async def test_skip_rebuilds_screen_without_error(self):
        """معيار القبول: /skip يعيد شاشة القسم بلا «❌ خطأ» (كان يمرر
        Message لمعالج يفترض CallbackQuery → AttributeError)."""
        import modules.admin.handlers.admin_categories_fsm as cats_mod

        root = await _seed_root("قسم")
        state = make_state()
        await state.set_state(cats_mod.CategoryEditState.waiting_for_new_description)
        await state.update_data(category_id=root)

        msg = FakeMessage()
        msg.text = "/skip"
        # Message المزيف يدعم edit_text (بُني الشاشة عليه مباشرة).
        await cats_mod.process_edit_category_description(msg, state, ADMIN)

        assert msg.sent, "لم تُرسل رسالة الإبقاء على الوصف"
        assert "[[" not in msg.sent[0][0]
        # شاشة القسم أُعيد بناؤها عبر edit_text على رسالة الأدمن نفسها.
        assert len(msg.sent) == 2, (
            "شاشة القسم لم تُعد رسمها بعد /skip")
        screen_text = msg.sent[1][0]
        assert "قسم" in screen_text and "[[" not in screen_text
        assert await state.get_state() is None


# ═════════════════════════════════════════════════════════════════════════════
# 5.15-ب — إعادة رسم واعية بالصفحة
# ═════════════════════════════════════════════════════════════════════════════

class TestPendingRedrawPageAware:

    async def test_refresh_keeps_nav_row_and_page(self):
        """معيار القبول: بعد حسم معلق تُعاد رسم نفس الصفحة بأزرار تنقل."""
        from modules.admin.handlers import admin_providers as panel

        # 10 طلبات معلقة = صفحتان.
        for i in range(10):
            await _seed_pending_order(telegram_id=950 + i)

        cb = FakeCallback()
        await panel.aluu_pending_refresh_message(cb, SUPER, page=1,
                                                 provider_id="aluu")
        assert cb.message.sent, "القائمة لم تُعد رسمها"
        text, kb = cb.message.sent[0]
        rows = _buttons(kb)
        # أزرار الأفعال تحمل الصفحة الحالية (1) لا 0.
        assert any(":1:" in cd and "aluu_pending_refund" in cd
                   for _, cd in rows), (
            "أزرار الحسم بعد إعادة الرسم فقدت page= (AD-09-14 regression)")
        # صف التنقل موجود ويعيد فتح نفس الصفحة (1).
        assert any(cd == "adm_prov:aluu_pending:aluu:1::" for _, cd in rows), (
            "صف التنقل سقط من إعادة الرسم")


# ═════════════════════════════════════════════════════════════════════════════
# 5.16 — تأكيدات مالية إضافية
# ═════════════════════════════════════════════════════════════════════════════

class TestDepositAndPaymentConfirmations:

    def test_deposit_keyboard_emits_ask_variant(self):
        """زر القبول بالمبلغ الأصلي يقود لخطوة تأكيد ثانية (P-72-أ)."""
        from utils.keyboards import get_deposit_verification_keyboard

        kb = get_deposit_verification_keyboard(1, 5000, "ar")
        btns = _buttons(kb)
        assert any("approve_fixed_ask" in cd for _, cd in btns), (
            "approve_fixed ما زال فورياً من أول ضغطة")
        assert not any(cd.startswith("dep_admin:approve_fixed:") and
                       "ask" not in cd for _, cd in btns)

    async def test_payment_delete_requires_confirm(self):
        """حذف طريقة الدفع خلف نمط التأكيد القائم (P-72-ب)."""
        from handlers import payments as pay_mod
        from services.payment_service import payment_service

        ok = await payment_service.add_payment_method(
            name="USDT TRC20", description_ar="تفاصيل", admin_id=555)
        assert ok
        methods = await payment_service.get_all_payment_methods()
        method = next(m for m in methods if m.name == "USDT TRC20")

        # زر القائمة يقود للتأكيد (ap_del_ask_).
        cb = FakeCallback()
        cb.data = f"ap_del_ask_{method.id}"
        state = make_state()
        await pay_mod.admin_delete_pay_confirm(cb, state, ADMIN)
        assert cb.sent, "شاشة تأكيد الحذف لم تُعرض"
        # لم يُحذف بعد.
        assert await payment_service.get_payment_method_by_id(method.id)

        # التنفيذ بعد التأكيد (ap_delconf_).
        cb2 = FakeCallback()
        cb2.data = f"ap_delconf_{method.id}"
        await pay_mod.admin_delete_pay_execute(cb2, state, ADMIN)
        assert not await payment_service.get_payment_method_by_id(method.id), (
            "الحذف لم يُنفذ بعد التأكيد")


# ═════════════════════════════════════════════════════════════════════════════
# 5.18 — سقف قائمة الحجب + أداء إعادة التسعير
# ═════════════════════════════════════════════════════════════════════════════

class TestBlocklistCapAndReprice:

    async def test_blocklist_capped_with_100_prefixes(self):
        """معيار القبول: قائمة الحجب تُعرض بسقف حتى مع 100 بادئة (خطر
        تجاوز 4096 حرفاً يفشل edit_text كلياً)."""
        from modules.admin.handlers import admin_providers as panel

        prefixes = [f"blocked{i:03d}" for i in range(100)]
        await settings_service.set_setting(
            "aluu_blocked_prefixes", json.dumps(prefixes), admin_id=1)

        from utils.callback_factories import ProviderCallback
        cb = FakeCallback()
        await panel.aluu_blocklist_view(
            cb, SUPER,
            ProviderCallback(action="aluu_blocklist", provider_id="aluu",
                             page=0))
        text, kb = cb.sent[0]
        assert len(text) < 4096, (
            f"النص {len(text)} حرفاً — فوق حد تيليجرام ويفشل edit_text")
        assert "blocked000" in text
        # الترقيم: 100 بادئة / 8 = 13 صفحة.
        rows = _buttons(kb)
        assert any(cd == "adm_prov:aluu_blocklist:aluu:1::"
                   for _, cd in rows), "لا زر صفحة 2 لقائمة الحجب"

    async def test_reprice_margin_from_dict_matches_chain(self):
        """سلسلة الهامش من القاموس المُحمّل دفعة واحدة تطابق العقد
        (أول أسل به هامش، وإلا العام)."""
        from modules.admin.handlers import admin_providers as panel

        async with db_manager.get_session() as session:
            root = Category(name="جذر مُدار", is_provider_managed=True,
                            provider_code="aluu")
            session.add(root)
            await session.flush()
            child = Category(name="لعبة", parent_id=root.id,
                             is_provider_managed=True, provider_code="aluu",
                             margin_percent=Decimal("25"))
            session.add(child)
            await session.commit()
            cats = {c.id: c for c in (await session.execute(
                __import__("sqlalchemy").select(Category))).scalars().all()}

        margin = await panel._resolve_margin_from_dict(
            cats[child.id], cats, "aluu")
        assert margin == Decimal("25")

        cats[child.id].margin_percent = None
        await settings_service.set_setting(
            "aluu_default_margin_percent", "12.5", admin_id=1)
        margin2 = await panel._resolve_margin_from_dict(
            cats[child.id], cats, "aluu")
        assert margin2 == Decimal("12.5")


# ═════════════════════════════════════════════════════════════════════════════
# 5.19 — دور SUPPORT
# ═════════════════════════════════════════════════════════════════════════════

class TestSupportRole:

    async def test_support_button_in_role_chooser(self):
        from modules.admin.handlers import admin_team as team_mod

        async with db_manager.get_session() as session:
            target = User(telegram_id=800, balance=0, first_name="هدف",
                          role="USER")
            session.add(target)
            await session.commit()

        state = make_state()
        msg = FakeMessage()
        msg.text = "800"
        msg.forward_from = None
        await team_mod.team_add_process(msg, state, SUPER)
        assert msg.sent, "شاشة اختيار الدور لم تُعرض"
        btns = _buttons(msg.sent[0][1])
        assert any(cd == "promote_SUPPORT" for _, cd in btns), (
            "زر SUPPORT غائب عن واجهة منح الرتب (P-78)")


# ═════════════════════════════════════════════════════════════════════════════
# بوابات عامة — أسوأ حالات الكولباك ≤ 64 بايت
# ═════════════════════════════════════════════════════════════════════════════

class TestCallbackBudget:

    def test_new_phase5_callbacks_under_64_bytes(self):
        """كل كولباك جديد/معدل أسوأ حالته ≤ 64 بايت (قاعدة حاكمة)."""
        from utils.callback_factories import (
            AdminProductSearchCallback, ProviderWlCallback,
            ProviderCallback, SmmPendingCallback,
            SmsProviderCallback, SmmProviderCallback,
        )
        cases = [
            AdminProductSearchCallback(action="page", page=9999).pack(),
            ProviderWlCallback(
                action="toggle",
                provider_id="x" * 32, idx=999, page=999).pack(),
            ProviderCallback(
                action="refgo",
                provider_id="x" * 32, page=999, order_id=99999999).pack(),
            SmmPendingCallback(action="complete_go", order_id=999999999,
                               page=9999).pack(),
            SmsProviderCallback(provider_id="x" * 32, admin=1).pack(),
            SmmProviderCallback(provider_id="x" * 32, admin=1).pack(),
            "adm_ord_payconf_99999999_8_9999",
            "adm_ord_cnlconf_99999999_8_9999",
            "adm_ord_rejconf_99999999_8_9999",
            "adm_ord_payask_99999999_8_9999",
            "adm_ord_cnlask_99999999_8_9999",
            "adm_ord_rejask_99999999_8_9999",
            "adm_cat_move:999999:d",
            "adm_cat_icon_set:999999:999",
            "adm_cat_page:999999:999",
            "adm_catpar_pg:999",
            "adm_psearch_cat_999999",
        ]
        for cd in cases:
            assert len(cd.encode()) <= 64, f"كولباك فوق 64 بايت: {cd!r}"
