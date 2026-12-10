"""
tests/test_phase10_p3v2_ad2.py — [PHASE_10.P3v2 / الموجة 5 / AD-2] احترام
قرارات الأدمن + حراسة الكتالوج المُدار (أمر V2 §6/AD-2 — يغلق AD-02/AD-03
وبند STATE §7.4 المعروف).

معايير قبول AD-2 المغطاة:

  1) تعطيل باقة إدارياً → مزامنة وهمية (الباقة متوفرة عند المزود) →
     تبقى معطلة (قرار الأدمن فوق المزامنة حرفية الصيغة
     is_active = (لا نفاد) AND (لا تعطيل إداري)).
  2) نفادها عند المزود → تبقى معطلة (والعكس: تفعيل الأدمن + نفاد = إخفاء).
  3) حذف قسم مُدار → رفض صريح؛ حذف قسم له فرعيات → رفض مع العدد؛
     القسم اليدوي الفارغ يُحذف كالعادة (انحدار).
  4) تعيين سعر يدوي → مزامنة لا تلغيه (price_override_cents) وإعادة
     التسعير الجماعية تمسحه عائدةً للهوامش (الأداة الصريحة).
  +) الأقسام: تعطيل قسم مُدار إدارياً → المزامنة لا تفعّله؛ المقارنة قبل
     الكتابة للاسم/الوصف؛ الشارات في واجهات التحرير/الحذف.
"""
from __future__ import annotations

from types import SimpleNamespace

from sqlalchemy import select

from database.manager import db_manager
from database.models import Category, Product
from services.catalog_service import catalog_service
from services.provider_catalog_service import sync_provider_catalog


# ── مزود كعب (نمط اختبارات المزامنة — بلا شبكة) ────────────────────────────

class StubProvider:
    provider_id = "aluu"
    display_name = "ALU API (stub)"

    def __init__(self, packs=None, stock="in_stock", pack_name="60 Diamonds",
                 games=None):
        self._packs = packs or [{
            "name": pack_name, "gamecode": "pubgm", "Pack": "60",
            "requiresUserId": True, "requiresServerId": False,
            "requiresCharname": False, "price": 0.92,
            "stockStatus": stock,
        }]
        self._games = games or [{"gamecode": "pubgm", "Name": "PUBG Mobile",
                                 "totalProducts": 1}]

    async def get_games(self):
        return self._games

    async def get_products(self, game_code):
        return [p for p in self._packs if p["gamecode"] == game_code]

    async def aclose(self):
        return None


class _FakeState:
    """حالة FSM مزيفة — clear() فقط كما تحتاج معالجات اللوحة."""

    async def clear(self):
        return None


async def _seed_provider_pack() -> tuple[int, Product]:
    """مزامنة أولى تنشئ شجرة المزود وباقة واحدة — تعيد (منتج_id, كائن)."""
    summary = await sync_provider_catalog(StubProvider())
    assert summary["ok"] is True
    async with db_manager.get_session() as session:
        product = (await session.execute(
            select(Product).where(Product.provider_code == "aluu")
        )).scalar_one()
        return product.id, product


# ═════════════════════════════════════════════════════════════════════════════
# معيار 1+2 — تعطيل إداري فوق المزامنة (الصيغة المركبة)
# ═════════════════════════════════════════════════════════════════════════════

class TestAdminDisableSurvivesSync:

    async def test_admin_disabled_pack_stays_disabled_after_instock_sync(self):
        """معيار القبول 1: تعطيل إداري ثم مزامنة (الباقة متوفرة عند
        المزود) ← تبقى معطلة — قبل AD-02 كانت تعود فوراً."""
        prod_id, _ = await _seed_provider_pack()
        ok, msg = await catalog_service.toggle_product(prod_id, admin_id=555)
        assert ok and "إدارياً" in msg

        summary = await sync_provider_catalog(StubProvider(stock="in_stock"))
        assert summary["ok"] is True

        async with db_manager.get_session() as session:
            product = (await session.execute(
                select(Product).where(Product.id == prod_id))).scalar_one()
            assert product.admin_disabled is True
            assert product.is_active is False, (
                "قرار الأدمن أُلغي بالمزامنة — AD-02 ما زال قائماً")

    async def test_admin_disabled_pack_stays_disabled_when_out_of_stock(self):
        """معيار القبول 2: نفاد عند المزود + تعطيل إداري ← معطلة (AND)."""
        prod_id, _ = await _seed_provider_pack()
        await catalog_service.toggle_product(prod_id, admin_id=555)  # تعطيل

        await sync_provider_catalog(StubProvider(stock="out_of_stock"))

        async with db_manager.get_session() as session:
            product = (await session.execute(
                select(Product).where(Product.id == prod_id))).scalar_one()
            assert product.admin_disabled is True and product.is_active is False

    async def test_admin_reenable_then_out_of_stock_hides(self):
        """العكس الصحيح للصيغة: تفعيل الأدمن + نفاد المزود ← إخفاء (النفاد
        يظل يحجب — التعطيل الإداري ليس استثناءً للبيع المفقود)."""
        prod_id, _ = await _seed_provider_pack()
        await catalog_service.toggle_product(prod_id, admin_id=555)  # تعطيل
        await catalog_service.toggle_product(prod_id, admin_id=555)  # تفعيل

        await sync_provider_catalog(StubProvider(stock="out_of_stock"))

        async with db_manager.get_session() as session:
            product = (await session.execute(
                select(Product).where(Product.id == prod_id))).scalar_one()
            assert product.admin_disabled is False
            assert product.is_active is False, "النفاد يجب أن يخفي رغم التفعيل الإداري"

    async def test_admin_reenable_then_instock_shows(self):
        """تفعيل الأدمن + توفر المزود ← ظاهرة (المسار السعيد للصيغة)."""
        prod_id, _ = await _seed_provider_pack()
        await catalog_service.toggle_product(prod_id, admin_id=555)
        await catalog_service.toggle_product(prod_id, admin_id=555)

        await sync_provider_catalog(StubProvider(stock="in_stock"))

        async with db_manager.get_session() as session:
            product = (await session.execute(
                select(Product).where(Product.id == prod_id))).scalar_one()
            assert product.admin_disabled is False and product.is_active is True

    async def test_manual_product_toggle_unchanged(self):
        """انحدار: منتج يدوي — toggle كما كان حرفياً (is_active فقط،
        admin_disabled لا يُرفع أصلاً)."""
        async with db_manager.get_session() as session:
            cat = Category(name="قسم يدوي")
            session.add(cat)
            await session.flush()
            manual = Product(category_id=cat.id, name="بطاقة يدوية",
                             price_usd=100, stock_quantity=-1)
            session.add(manual)
            await session.commit()
            manual_id = manual.id

        ok, msg = await catalog_service.toggle_product(manual_id, admin_id=555)
        assert ok and "إدارياً" not in msg

        async with db_manager.get_session() as session:
            product = (await session.execute(
                select(Product).where(Product.id == manual_id))).scalar_one()
            assert product.is_active is False and product.admin_disabled is False


# ═════════════════════════════════════════════════════════════════════════════
# معيار 4 — السعر اليدوي محفوظ (price_override_cents)
# ═════════════════════════════════════════════════════════════════════════════

class TestManualPriceSurvivesSync:

    async def test_manual_price_not_reverted_by_sync(self):
        """معيار القبول 4: تعيين سعر يدوي ← مزامنة (نفس الكلفة/الهامش
        كان سيكتب سعراً آخر) ← السعر اليدوي باقٍ (بند STATE §7.4 يُغلق)."""
        prod_id, _ = await _seed_provider_pack()
        async with db_manager.get_session() as session:
            orig = (await session.execute(
                select(Product).where(Product.id == prod_id))).scalar_one()
            orig_price = int(orig.price_usd)

        # تحرير يدوي لسعر مختلف جذرياً عن سعر الهامش:
        manual_price = orig_price + 5000
        ok, _msg = await catalog_service.update_product(
            prod_id, admin_id=555, price_usd=manual_price)
        assert ok

        # مزامنة كانت ستعيد سعر الهامش (نفس الكلفة والهامش العام 10%):
        await sync_provider_catalog(StubProvider())

        async with db_manager.get_session() as session:
            product = (await session.execute(
                select(Product).where(Product.id == prod_id))).scalar_one()
            assert int(product.price_usd) == manual_price, (
                f"السعر اليدوي أُلغي بالمزامنة: {product.price_usd} ≠ {manual_price}")
            assert product.price_override_cents == manual_price

    async def test_sync_price_applies_without_override(self):
        """بلا override: سعر الهامش يُطبَّق كالعادة (كلفة 92 سنتاً + هامش
        10% عام افتراضي ← 101)."""
        prod_id, _ = await _seed_provider_pack()
        async with db_manager.get_session() as session:
            product = (await session.execute(
                select(Product).where(Product.id == prod_id))).scalar_one()
            assert int(product.price_usd) == 101  # 92 × 1.10 = 101.2 → 101
            assert product.price_override_cents is None

    async def test_bulk_reprice_clears_override_back_to_margin(self):
        """إعادة التسعير الجماعية = أداة المشغل الصريحة: تعيد حساب كل
        الأسعار من الهوامش وتمسح override (التحذير ينص على ذلك)."""
        from modules.admin.handlers import admin_providers as panel

        prod_id, _ = await _seed_provider_pack()
        await catalog_service.update_product(
            prod_id, admin_id=555, price_usd=9999)

        cb = _FakeCallback()
        await panel.aluu_reprice_run(cb, _admin())

        async with db_manager.get_session() as session:
            product = (await session.execute(
                select(Product).where(Product.id == prod_id))).scalar_one()
            assert product.price_override_cents is None
            assert int(product.price_usd) == 101  # عاد لسعر الهامش


# ═════════════════════════════════════════════════════════════════════════════
# معيار 3 — حوارس الحذف (AD-03)
# ═════════════════════════════════════════════════════════════════════════════

class TestDeleteCategoryGuards:

    async def test_managed_category_delete_rejected(self):
        """معيار القبول 3: حذف قسم مُدار ← رفض صريح برسالة الأمر."""
        await _seed_provider_pack()
        async with db_manager.get_session() as session:
            managed_root = (await session.execute(
                select(Category).where(
                    Category.is_provider_managed.is_(True),
                    Category.parent_id.is_(None))
            )).scalars().first()
            root_id = managed_root.id

        ok, msg = await db_manager.delete_category(root_id, admin_id=555)
        assert ok is False
        assert "مُدار بمزامنة المزود" in msg and "عطّله بدل الحذف" in msg

        # القسم باقٍ فعلاً:
        async with db_manager.get_session() as session:
            still = (await session.execute(
                select(Category).where(Category.id == root_id))).scalar_one()
            assert still is not None

    async def test_category_with_children_delete_rejected_with_count(self):
        """حذف أب له فرعيات ← رفض مع عددها (كان ييتم الأبناء — AD-03)."""
        async with db_manager.get_session() as session:
            parent = Category(name="أب يدوي")
            session.add(parent)
            await session.flush()
            session.add(Category(name="فرع 1", parent_id=parent.id))
            session.add(Category(name="فرع 2", parent_id=parent.id))
            await session.commit()
            parent_id = parent.id

        ok, msg = await db_manager.delete_category(parent_id, admin_id=555)
        assert ok is False
        assert "2 قسم فرعي" in msg

    async def test_plain_empty_category_deletes_as_before(self):
        """انحدار: قسم يدوي فارغ بلا فرعيات ← الحذف يعمل كما كان."""
        async with db_manager.get_session() as session:
            cat = Category(name="قسم فارغ")
            session.add(cat)
            await session.commit()
            cat_id = cat.id

        ok, msg = await db_manager.delete_category(cat_id, admin_id=555)
        assert ok is True, f"حذف القسم الفارغ انكسر: {msg}"


# ═════════════════════════════════════════════════════════════════════════════
# الأقسام المُدارة — التعطيل الإداري فوق تفعيل المزامنة
# ═════════════════════════════════════════════════════════════════════════════

class TestManagedCategoryAdminDisable:

    async def test_sync_does_not_reactivate_admin_disabled_category(self):
        """تعطيل قسم لعبة مُدار إدارياً → مزامنة (اللعبة موجودة بالرد) →
        القسم لا يُفعَّل (كانت المزامنة ترفع is_active=True كل دورة)."""
        await _seed_provider_pack()
        async with db_manager.get_session() as session:
            game_cat = (await session.execute(
                select(Category).where(
                    Category.is_provider_managed.is_(True),
                    Category.parent_id.isnot(None))
            )).scalar_one()
            game_cat_id = game_cat.id

        ok, _ = await catalog_service.toggle_category(game_cat_id, admin_id=555)
        assert ok

        await sync_provider_catalog(StubProvider())  # اللعبة موجودة بالرد

        async with db_manager.get_session() as session:
            game_cat = (await session.execute(
                select(Category).where(Category.id == game_cat_id))).scalar_one()
            assert game_cat.admin_disabled is True
            assert game_cat.is_active is False, (
                "المزامنة فعّلت قسماً عطّله الأدمن — AD-02 للأقسام ما زال قائماً")

        # وإعادة التفعيل الإداري تعيده:
        await catalog_service.toggle_category(game_cat_id, admin_id=555)
        async with db_manager.get_session() as session:
            game_cat = (await session.execute(
                select(Category).where(Category.id == game_cat_id))).scalar_one()
            assert game_cat.admin_disabled is False and game_cat.is_active is True

    async def test_sync_still_reactivates_transiently_hidden_category(self):
        """انحدار: قسم أخفته المزامنة سابقاً (لعبة غابت ثم عادت) وليس
        تعطيلاً إدارياً ← المزامنة تعيد تفعيله (سلوك الإخفاء العابر سليم)."""
        # دورة 1: اللعبة موجودة.
        await sync_provider_catalog(StubProvider())
        async with db_manager.get_session() as session:
            game_cat = (await session.execute(
                select(Category).where(
                    Category.is_provider_managed.is_(True),
                    Category.parent_id.isnot(None))
            )).scalar_one()
            game_cat_id = game_cat.id

        # دورة 2: لعبة pubgm غابت من الرد وتلغرام باقية ← إخفاء عابر
        # (حارس «لا ألعاب مسموحة» يتطلب لعبة أخرى حاضرة كي تُمس البيانات).
        class _PartialProvider(StubProvider):
            def __init__(self):
                super().__init__(games=[
                    {"gamecode": "telegram", "Name": "Telegram",
                     "totalProducts": 1}], packs=[{
                        "name": "1m Premium", "gamecode": "telegram",
                        "Pack": "1m", "requiresUserId": True,
                        "requiresServerId": False, "requiresCharname": False,
                        "price": 3.99, "stockStatus": "in_stock"}])

        await sync_provider_catalog(_PartialProvider())
        async with db_manager.get_session() as session:
            game_cat = (await session.execute(
                select(Category).where(Category.id == game_cat_id))).scalar_one()
            assert game_cat.is_active is False

        # دورة 3: اللعبة عادت ← إعادة التفعيل (ليس قراراً إدارياً).
        await sync_provider_catalog(StubProvider())
        async with db_manager.get_session() as session:
            game_cat = (await session.execute(
                select(Category).where(Category.id == game_cat_id))).scalar_one()
            assert game_cat.is_active is True


# ═════════════════════════════════════════════════════════════════════════════
# الاسم/الوصف — مقارنة قبل الكتابة (لا كتابة عمياء)
# ═════════════════════════════════════════════════════════════════════════════

class TestNameDescCompareBeforeWrite:

    async def test_provider_rename_updates_product_name(self):
        """تغيّر مصدر الاسم عند المزود ← الاسم يتحدث (قيمة واردة ≠ مخزنة)."""
        await sync_provider_catalog(
            StubProvider(pack_name="60 Diamonds"))
        await sync_provider_catalog(
            StubProvider(pack_name="60 Diamonds New"))

        async with db_manager.get_session() as session:
            product = (await session.execute(
                select(Product).where(Product.provider_code == "aluu")
            )).scalar_one()
            assert product.name == "60 Diamonds New"


# ═════════════════════════════════════════════════════════════════════════════
# الشارات — واجهات التحرير/الحذف تعلّم المنتجات/الأقسام المُدارة
# ═════════════════════════════════════════════════════════════════════════════

class _FakeMessage:
    def __init__(self):
        self.sent: list = []

    async def answer(self, text, reply_markup=None, parse_mode=None):
        self.sent.append((text, reply_markup))

    async def edit_text(self, text, reply_markup=None, parse_mode=None):
        self.sent.append((text, reply_markup))


class _FakeCallback:
    def __init__(self):
        self.message = _FakeMessage()
        self.answered: list = []

    async def answer(self, text=None, show_alert=False):
        self.answered.append(text)


def _admin(role="ADMIN"):
    return SimpleNamespace(telegram_id=555, role=role, language="ar")


class TestManagedBadges:

    async def test_product_edit_menu_shows_badge_for_provider_product(self):
        from modules.admin.handlers.admin_products_fsm import (
            admin_product_edit_menu)
        from utils.callback_factories import ProductCallback

        prod_id, _ = await _seed_provider_pack()
        cb = _FakeCallback()
        await admin_product_edit_menu(
            cb, ProductCallback(action="edit", product_id=prod_id,
                                category_id=0), _FakeState(), _admin())
        assert cb.message.sent
        assert "مُدار بمزامنة المزود" in cb.message.sent[0][0]

    async def test_product_delete_confirm_shows_sticky_warning(self):
        from modules.admin.handlers.admin_products_fsm import (
            admin_product_delete_confirm)

        prod_id, _ = await _seed_provider_pack()
        cb = _FakeCallback()
        cb.data = f"pedit_delete_{prod_id}"
        await admin_product_delete_confirm(cb, _admin())
        assert cb.message.sent
        assert "الحذف لا يلتصق" in cb.message.sent[0][0]

    async def test_manual_product_screens_have_no_badge(self):
        from modules.admin.handlers.admin_products_fsm import (
            admin_product_edit_menu, admin_product_delete_confirm)
        from utils.callback_factories import ProductCallback

        async with db_manager.get_session() as session:
            cat = Category(name="قسم يدوي")
            session.add(cat)
            await session.flush()
            manual = Product(category_id=cat.id, name="بطاقة يدوية",
                             price_usd=100, stock_quantity=-1)
            session.add(manual)
            await session.commit()
            manual_id = manual.id

        cb = _FakeCallback()
        await admin_product_edit_menu(
            cb, ProductCallback(action="edit", product_id=manual_id,
                                category_id=0), _FakeState(), _admin())
        assert "مُدار بمزامنة المزود" not in cb.message.sent[0][0]

        cb2 = _FakeCallback()
        cb2.data = f"pedit_delete_{manual_id}"
        await admin_product_delete_confirm(cb2, _admin())
        assert "الحذف لا يلتصق" not in cb2.message.sent[0][0]

    async def test_category_open_shows_badge_for_managed(self):
        from modules.admin.handlers.admin_categories_fsm import (
            admin_category_open)
        from utils.callback_factories import CategoryCallback

        await _seed_provider_pack()
        async with db_manager.get_session() as session:
            game_cat = (await session.execute(
                select(Category).where(
                    Category.is_provider_managed.is_(True),
                    Category.parent_id.isnot(None))
            )).scalar_one()
            game_cat_id = game_cat.id

        cb = _FakeCallback()
        await admin_category_open(
            cb, CategoryCallback(action="adm_open", category_id=game_cat_id),
            _admin(), _FakeState())
        assert cb.message.sent
        assert "مُدار بمزامنة المزود" in cb.message.sent[0][0]
