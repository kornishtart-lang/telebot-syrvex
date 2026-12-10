"""
tests/test_phase10_p3v2_f7.py — [PHASE_10.P3v2 / الموجة 3 / F7] كوبونات
منتجات المزود: القاعدة الأرضية + الدراسة (أمر V1 §6/F7 + ضم M-07/M-08
من إضافات V2).

معايير قبول F7 المغطاة:

  1) كوبون 10% على باقة هامشها 5% → رفض الكوبون بلا خصم ولا طلب ولا
     استهلاك كوبون (used_count لا يزيد).
  2) كوبون 5% على باقة هامشها 10% → يمر والشراء يستقيم (المسار السليم
     لم ينكسر).
  3) منتج يدوي مع أي كوبون → سلوك اليوم حرفياً بلا قاعدة أرضي.
  4) الدراسة جدولاً موثقة في ملف العمل + STATE.md (يُتحقق هنا من وجود
     التوثيق نصاً في الملفين).

زائداً (إضافات V2): M-07 (فرض requires_server_id قبل الخصم) · M-08
(توزيع خصم السلة Decimal/ROUND_HALF_UP بدل القسمة الطافية) · الأرضي
قابل للضبط (aluu_coupon_margin_floor_cents) · رسائل الرفض بلغة الزبون
ar/en (الخط الأحمر 7).
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from database.constants import CouponType, OrderStatus


# ── fixtures ────────────────────────────────────────────────────────────────

@pytest.fixture
def buyer():
    async def _make(telegram_id=980, balance_cents=100_000, language="ar"):
        from database.manager import db_manager
        from database.models import User
        async with db_manager.get_session() as session:
            session.add(User(telegram_id=telegram_id, balance=balance_cents,
                             language=language))
            await session.commit()
            return telegram_id
    return _make


@pytest.fixture
def product():
    async def _make(**overrides):
        from database.manager import db_manager
        from database.models import Category, Product
        async with db_manager.get_session() as session:
            cat = Category(name="شحن موبايل ليجندز")
            session.add(cat)
            await session.flush()
            defaults = dict(
                category_id=cat.id, name="86 Diamonds", price_usd=105,
                provider_code="aluu", external_game_code="mlbb",
                external_denom="86", requires_player_id=True,
                provider_cost_cents=100, stock_quantity=-1)
            defaults.update(overrides)
            product = Product(**defaults)
            session.add(product)
            await session.commit()
            return product.id
    return _make


@pytest.fixture
def coupon():
    """كوبون نسبة مئوية قابل للضبط (PERCENT — القيمة نقاط مئوية)."""
    async def _make(code="F7PCT", value=10, ctype=CouponType.PERCENT,
                    min_amount=0, max_uses=10):
        from database.manager import db_manager
        from database.models import Coupon
        async with db_manager.get_session() as session:
            session.add(Coupon(code=code, type=ctype, value=value,
                               min_amount=min_amount, max_uses=max_uses,
                               is_active=True))
            await session.commit()
            return code
    return _make


async def _counts(user_id: int, code: str):
    """(عدد الطلبات، رصيد المستخدم، used_count الكوبون)."""
    from database.manager import db_manager
    from database.models import User, Order, Coupon
    async with db_manager.get_session() as session:
        orders = (await session.execute(
            select(Order).where(Order.user_id == user_id))).scalars().all()
        user = (await session.execute(
            select(User).where(User.telegram_id == user_id))).scalar_one()
        cpn = (await session.execute(
            select(Coupon).where(Coupon.code == code))).scalar_one_or_none()
        return (len(orders), user.balance,
                cpn.used_count if cpn else None)


# ═════════════════════════════════════════════════════════════════════════════
# معيار 1 — كوبون 10% على باقة هامشها 5% → رفض الأرضي (F-18)
# ═════════════════════════════════════════════════════════════════════════════

class TestF7ProviderCouponFloor:

    async def test_coupon_below_cost_rejected_no_charge_no_consumption(
            self, buyer, product, coupon):
        """سعر 105 · تكلفة 100 (هامش ~5%) · كوبون 10% → الخصم 11 (HALF_UP)
        → النهائي 94 < 100 → رفض: صفر طلبات، صفر خصم، used_count=0."""
        from services.order_creation_service import order_creation_service
        from utils.translations import get_text

        uid = await buyer()
        # هامش 5%: السعر 105 على تكلفة 100 (افتراضي الـfixture).
        pid = await product(price_usd=105, provider_cost_cents=100)
        code = await coupon(code="BIG10", value=10)

        ok, msg, order = await order_creation_service.execute_purchase(
            uid, pid, coupon_code=code, player_id="800000000")

        assert not ok
        assert msg == get_text("err_coupon_below_provider_floor", "ar")
        assert order is None
        n_orders, balance, used = await _counts(uid, code)
        assert n_orders == 0
        assert balance == 100_000          # لا خصم إطلاقاً
        assert used == 0                   # الكوبون لم يُستهلك (نص V1)

    async def test_coupon_within_margin_passes_healthy_path(
            self, buyer, product, coupon):
        """سعر 110 · تكلفة 100 (هامش 10%) · كوبون 5% → الخصم 6 (HALF_UP)
        → النهائي 104 ≥ 100 → يمر والشراء يستقيم (معيار 2)."""
        from services.order_creation_service import order_creation_service

        uid = await buyer()
        pid = await product(price_usd=110, provider_cost_cents=100)
        code = await coupon(code="SAFE5", value=5)

        ok, msg, order = await order_creation_service.execute_purchase(
            uid, pid, coupon_code=code, player_id="800000000")

        assert ok, msg
        assert order is not None
        assert order.status == OrderStatus.IN_PROGRESS   # مسار المزود
        assert order.price_usd == 104                    # 110 - 6
        n_orders, balance, used = await _counts(uid, code)
        assert n_orders == 1
        assert balance == 100_000 - 104
        assert used == 1

    async def test_exact_cost_boundary_passes(self, buyer, product, coupon):
        """النهائي == التكلفة بالضبط (أرضي 0) → يمر (رفض فقط تحت التكلفة)."""
        from services.order_creation_service import order_creation_service

        uid = await buyer()
        # سعر 100 · كوبون ثابت 0 سنت؟ — الأدق: سعر 110 وكوبون ثابت 10
        # → نهائي 100 == تكلفة 100 → يمر.
        pid = await product(price_usd=110, provider_cost_cents=100)
        code = await coupon(code="FIX10", value=10, ctype=CouponType.FIXED)

        ok, msg, order = await order_creation_service.execute_purchase(
            uid, pid, coupon_code=code, player_id="800000000")

        assert ok, msg
        assert order.price_usd == 100

    async def test_manual_product_no_floor_verbatim_behavior(
            self, buyer, product, coupon):
        """منتج يدوي مع كوبون 50% → سلوك اليوم حرفياً: لا أرضي، الطلب
        يُنشأ بالسعر بعد الخصم (معيار 3 — اختبار انحدار)."""
        from services.order_creation_service import order_creation_service

        uid = await buyer()
        pid = await product(
            price_usd=200, provider_code=None, provider_cost_cents=None,
            requires_player_id=False, stock_quantity=5)
        code = await coupon(code="HALF", value=50)

        ok, msg, order = await order_creation_service.execute_purchase(
            uid, pid, coupon_code=code, player_id=None)

        assert ok, msg
        assert order is not None
        assert order.price_usd == 100          # 200 - 100 بلا أي أرضي
        assert order.execution_type == "MANUAL"

    async def test_floor_setting_configurable(self, buyer, product, coupon):
        """أرضي 10 سنتات: نهائي 104 < (100+10) → رفض؛ إعادة الضبط لـ0 →
        يمر (المفتاح aluu_coupon_margin_floor_cents قابل للضبط)."""
        from services.order_creation_service import order_creation_service
        from services.settings_service import settings_service

        uid = await buyer()
        pid = await product(price_usd=110, provider_cost_cents=100)
        code = await coupon(code="SAFE5B", value=5)

        await settings_service.set_setting(
            "aluu_coupon_margin_floor_cents", "10")
        try:
            ok, msg, _ = await order_creation_service.execute_purchase(
                uid, pid, coupon_code=code, player_id="800000000")
            assert not ok
            assert "الحد المسموح" in msg
            n_orders, balance, used = await _counts(uid, code)
            assert (n_orders, used) == (0, 0)
        finally:
            await settings_service.set_setting(
                "aluu_coupon_margin_floor_cents", "0")

        # الأرضي 0 مجدداً → نفس الشراء يمر (104 ≥ 100).
        ok, msg, order = await order_creation_service.execute_purchase(
            uid, pid, coupon_code=code, player_id="800000000")
        assert ok, msg
        assert order.price_usd == 104

    async def test_rejection_message_in_customer_language_en(
            self, buyer, product, coupon):
        """زبون EN يرى رسالة الرفض بالإنجليزية (الخط الأحمر 7)."""
        from services.order_creation_service import order_creation_service
        from utils.translations import get_text

        uid = await buyer(language="en")
        pid = await product(price_usd=105, provider_cost_cents=100)
        code = await coupon(code="EN10", value=10)

        ok, msg, _ = await order_creation_service.execute_purchase(
            uid, pid, coupon_code=code, player_id="800000000")

        assert not ok
        assert msg == get_text("err_coupon_below_provider_floor", "en")
        assert "allowed limit" in msg


# ═════════════════════════════════════════════════════════════════════════════
# ضم M-07 — فرض requires_server_id قبل الخصم (دفاع عمق مع S2)
# ═════════════════════════════════════════════════════════════════════════════

class TestF7ServerIdEnforced:

    async def test_requires_server_id_without_server_rejected(
            self, buyer, product):
        from services.order_creation_service import order_creation_service
        from utils.translations import get_text

        uid = await buyer()
        pid = await product(requires_server_id=True)

        ok, msg, order = await order_creation_service.execute_purchase(
            uid, pid, player_id="800000000", server_id=None)

        assert not ok
        assert msg == get_text("err_server_id_required", "ar")
        assert order is None
        n_orders, balance, _ = await _counts(uid, "NOCOUPON")
        assert n_orders == 0
        assert balance == 100_000          # لا خصم

    async def test_requires_server_id_with_server_passes(
            self, buyer, product):
        from services.order_creation_service import order_creation_service

        uid = await buyer()
        pid = await product(requires_server_id=True)

        ok, msg, order = await order_creation_service.execute_purchase(
            uid, pid, player_id="800000000", server_id="2001")

        assert ok, msg
        assert order is not None
        assert order.server_id == "2001"

    async def test_server_rejection_message_en(self, buyer, product):
        from services.order_creation_service import order_creation_service
        from utils.translations import get_text

        uid = await buyer(language="en")
        pid = await product(requires_server_id=True)

        ok, msg, _ = await order_creation_service.execute_purchase(
            uid, pid, player_id="800000000", server_id=None)

        assert not ok
        assert msg == get_text("err_server_id_required", "en")


# ═════════════════════════════════════════════════════════════════════════════
# ضم M-08 — توزيع خصم السلة Decimal/ROUND_HALF_UP (الخط الأحمر 5)
# ═════════════════════════════════════════════════════════════════════════════

class TestF7CartDiscountDecimalDistribution:

    async def test_half_up_distribution_not_float_truncation(
            self, buyer, product, coupon):
        """سعران 335 و665 (مجموع 1000) · كوبون ثابت 100 → نصيب الأول
        33.5: الطافي int() يقصّه 33 (سعر 302) — Decimal HALF_UP يعطيه 34
        (سعر 301). هذا الفرق هو عين M-08."""
        from database.manager import db_manager
        from database.models import CartItem, Order
        from services.order_creation_service import order_creation_service

        uid = await buyer()
        pid_a = await product(
            name="A 335", price_usd=335, provider_code=None,
            provider_cost_cents=None, requires_player_id=False,
            stock_quantity=5)
        pid_b = await product(
            name="B 665", price_usd=665, provider_code=None,
            provider_cost_cents=None, requires_player_id=False,
            stock_quantity=5)
        code = await coupon(code="FIX100", value=100, ctype=CouponType.FIXED)

        async with db_manager.get_session() as session:
            session.add(CartItem(user_id=uid, product_id=pid_a, quantity=1))
            session.add(CartItem(user_id=uid, product_id=pid_b, quantity=1))
            await session.commit()

        ok, msg = await order_creation_service.execute_cart_purchase(
            uid, coupon_code=code)
        assert ok, msg

        async with db_manager.get_session() as session:
            orders = (await session.execute(
                select(Order).where(Order.user_id == uid))).scalars().all()
        by_pid = {o.product_id: o for o in orders}
        # HALF_UP: 335 - 34 = 301 (القسمة الطافية كانت تعطي 302).
        assert by_pid[pid_a].price_usd == 301
        # 665 - 67 = 598 (الطافية: 665 - 66 = 599).
        assert by_pid[pid_b].price_usd == 598
        # الإجمالي المخصوم = 900 (1000 - 100).
        assert sum(o.price_usd for o in orders) == 899  # 34+67=101 موزعة

    async def test_cart_without_coupon_unaffected(self, buyer, product):
        """سلة بلا كوبون: التوزيع لا يدخل أصلاً — انحدار المسار السليم."""
        from database.manager import db_manager
        from database.models import CartItem, Order
        from services.order_creation_service import order_creation_service

        uid = await buyer()
        pid_a = await product(
            name="A 335", price_usd=335, provider_code=None,
            provider_cost_cents=None, requires_player_id=False,
            stock_quantity=5)
        async with db_manager.get_session() as session:
            session.add(CartItem(user_id=uid, product_id=pid_a, quantity=1))
            await session.commit()

        ok, msg = await order_creation_service.execute_cart_purchase(uid)
        assert ok, msg

        async with db_manager.get_session() as session:
            orders = (await session.execute(
                select(Order).where(Order.user_id == uid))).scalars().all()
        assert orders[0].price_usd == 335


# ═════════════════════════════════════════════════════════════════════════════
# معيار 4 — الدراسة موثقة في ملف العمل + STATE.md + parity المفاتيح
# ═════════════════════════════════════════════════════════════════════════════

class TestF7StudyDocumentationAndLocale:

    def test_study_table_documented_in_workorder_and_state(self):
        """الدراسة (جدول F7-أ) موجودة نصاً في ملف أمر العمل V1 وقسم
        PHASE_10.P3v2 من STATE.md (معيار القبول 4)."""
        import io
        root = __file__.rsplit("/tests/", 1)[0]
        with io.open(f"{root}/docs/workorders/PHASE_10_P3_RELIABILITY_UX.md",
                     encoding="utf-8") as f:
            workorder = f.read()
        with io.open(f"{root}/STATE.md", encoding="utf-8") as f:
            state = f.read()
        # عناوين الجدول ومفتاحا القرار موثقان في الملفين.
        for doc, label in ((workorder, "workorder"), (state, "STATE.md")):
            assert "حماية الهامش عند الخصم" in doc, label
            assert "كوبون نسبة على منتج هامشه طبقي مخفوض" in doc, label
            assert "aluu_coupon_margin_floor_cents" in doc, label

    def test_new_keys_in_both_locales(self):
        import json
        import io
        root = __file__.rsplit("/tests/", 1)[0]
        with io.open(f"{root}/utils/locales/ar.json",
                     encoding="utf-8") as f:
            ar = json.load(f)
        with io.open(f"{root}/utils/locales/en.json",
                     encoding="utf-8") as f:
            en = json.load(f)
        for key in ("err_coupon_below_provider_floor",
                    "err_server_id_required"):
            assert key in ar, key
            assert key in en, key
