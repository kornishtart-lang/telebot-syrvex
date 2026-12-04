"""
tests/test_phase10_p3v2_ad8.py — [PHASE_10.P3v2 / الموجة 5 / AD-8] منتج
مجاني/مخزون سالب (أمر V2 §6/AD-8 — يغلق AD-08).

معيار القبول المغطى حرفياً:
  محاولة إنشاء منتج بسعر 0 ← رفض برسالة واضحة.

  1) خطوة السعر في FSM الإضافة ترفض 0/سالباً برسالة التعديل نفسها
     (كان مسار الإضافة يقبل ما يرفضه التعديل — خسارة هامش بخطأ مطبعي).
  2) خطوة المخزون ترفض < ‎-1 (نفس قاعدة التعديل؛ ‎-1 غير المحدود يبقى).
  3) دفاع العمق: create_product نفسه يرفض القيمتين (يحرس أي مستدعٍ
     مستقبلي) ويعيد None.
"""
from __future__ import annotations

from types import SimpleNamespace

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from sqlalchemy import select

from database.manager import db_manager
from database.models import Category, Product


class _FakeMessage:
    def __init__(self, text=None):
        self.text = text
        self.sent: list = []

    async def answer(self, text, reply_markup=None, parse_mode=None):
        self.sent.append((text, reply_markup))


def _admin(role="ADMIN"):
    return SimpleNamespace(telegram_id=555, role=role, language="ar")


def make_state() -> FSMContext:
    return FSMContext(storage=MemoryStorage(),
                      key=StorageKey(bot_id=1, chat_id=1, user_id=1))


class TestAddPriceZeroRejected:

    async def test_zero_price_rejected_with_clear_message(self):
        """معيار القبول الحرفي: سعر 0 ← رفض برسالة واضحة والخطوة تبقى."""
        from modules.admin.handlers import admin_products_fsm as fsm

        state = make_state()
        await state.set_state(fsm.ProductAddState.waiting_for_price)
        msg = _FakeMessage("0")
        await fsm.admin_product_add_price(msg, state, _admin())

        assert msg.sent and "أكبر من صفر" in msg.sent[0][0], (
            f"رسالة الرفض غير واضحة: {msg.sent}")
        # الخطوة لم تتقدم (لم تُضبط حالة نوع المخزون):
        assert await state.get_state() != fsm.ProductAddState.waiting_for_inventory_type

    async def test_negative_price_rejected(self):
        from modules.admin.handlers import admin_products_fsm as fsm

        state = make_state()
        await state.set_state(fsm.ProductAddState.waiting_for_price)
        msg = _FakeMessage("-5")
        await fsm.admin_product_add_price(msg, state, _admin())
        # سالب: إما رافض السعر الصحيح العام (المحلل يرفضه) أو رسالة
        # «أكبر من صفر» — المهم: رفض واضح ولا تقدم للخطوة التالية.
        assert msg.sent, "السعر السالب مر بصمت"
        assert "أكبر من صفر" in msg.sent[0][0] or "سعر صحيح" in msg.sent[0][0]
        assert await state.get_state() != \
            fsm.ProductAddState.waiting_for_inventory_type

    async def test_valid_price_still_passes(self):
        from modules.admin.handlers import admin_products_fsm as fsm

        state = make_state()
        await state.set_state(fsm.ProductAddState.waiting_for_price)
        msg = _FakeMessage("2.50")
        await fsm.admin_product_add_price(msg, state, _admin())
        # تقدمت الخطوة لسؤال نوع المخزون:
        assert await state.get_state() == \
            fsm.ProductAddState.waiting_for_inventory_type


class TestAddStockRange:

    async def test_negative_stock_below_minus_one_rejected(self):
        from modules.admin.handlers import admin_products_fsm as fsm

        state = make_state()
        await state.set_state(fsm.ProductAddState.waiting_for_stock)
        msg = _FakeMessage("-5")
        await fsm.admin_product_add_stock(msg, state, _admin())
        assert msg.sent and "غير محدود" in msg.sent[0][0]

    async def test_minus_one_unlimited_still_accepted(self):
        from modules.admin.handlers import admin_products_fsm as fsm

        state = make_state()
        await state.set_state(fsm.ProductAddState.waiting_for_stock)
        msg = _FakeMessage("-1")
        await fsm.admin_product_add_stock(msg, state, _admin())
        assert await state.get_state() == \
            fsm.ProductAddState.waiting_for_player_id_flag


class TestCreateProductDefenseInDepth:

    async def test_service_rejects_zero_price_and_negative_stock(self):
        from services.catalog_service import catalog_service

        async with db_manager.get_session() as session:
            cat = Category(name="قسم")
            session.add(cat)
            await session.commit()
            cat_id = cat.id

        # سعر 0 ← None:
        result = await catalog_service.create_product(
            category_id=cat_id, name="مجاني", description="",
            price_usd=0, stock_quantity=-1, has_auto_inventory=False,
            admin_id=555)
        assert result is None, "create_product أنشأ منتجاً مجانياً"

        # مخزون سالب (غير -1) ← None:
        result2 = await catalog_service.create_product(
            category_id=cat_id, name="سالب", description="",
            price_usd=100, stock_quantity=-7, has_auto_inventory=False,
            admin_id=555)
        assert result2 is None, "create_product أنشأ منتجاً بمخزون سالب"

        # ولا صف واحد كُتب:
        async with db_manager.get_session() as session:
            products = (await session.execute(
                select(Product).where(Product.category_id == cat_id))
            ).scalars().all()
        assert products == []

        # والقيم السليمة تعمل (انحدار):
        ok = await catalog_service.create_product(
            category_id=cat_id, name="سليم", description="",
            price_usd=100, stock_quantity=-1, has_auto_inventory=False,
            admin_id=555)
        assert ok is not None and int(ok.price_usd) == 100
