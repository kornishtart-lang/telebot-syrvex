"""
tests/test_phase10_p3v2_f8.py — [PHASE_10.P3v2 / الموجة 7 / F8] i18n والمال
في العرض (أمر V1 §6/F8 + جدول AD-10 للملفات المفتوحة).

معايير قبول F8 المغطاة:
  زبون EN يجتاز رحلة كاملة (شراء ناجح + فاشل + طلباتي + الحساب) بلا نص
  عربي واحد (اختبار مسار e2e وهمي) + فحص parity للوكيل.

  1) أسباب فشل execute_purchase السبعة+ صارت مفاتيح purchase_fail_*
     بلغة الزبون (كانت عربية صلبة حتى لزبون EN).
  2) شاشة الحساب النصية = نفس مفتاح مسار الكولباك (my_account_summary)
     بعرض Decimal.
  3) الرحلة الكاملة لزبون EN بلا حرف عربي واحد.
  4) parity للوكيل (ar/en متطابقتان مفاتيحاً).
"""
from __future__ import annotations

import json
import re
from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy import select

from database.constants import InventoryStatus
from database.manager import db_manager
from database.models import Category, InventoryItem, Product, User

# أي حرف عربي (حروف/همزات/تطويل)
ARABIC_RE = re.compile(r"[\u0600-\u06FF]")


def _no_arabic(text: str) -> bool:
    return not ARABIC_RE.search(text or "")


# ── تجهيز ────────────────────────────────────────────────────────────────────

async def _seed_en_customer(balance_cents: int = 0) -> int:
    async with db_manager.get_session() as session:
        user = User(telegram_id=5001, balance=balance_cents, language="en",
                    first_name="John")
        session.add(user)
        await session.commit()
        return user.telegram_id


async def _seed_auto_product(price_cents: int = 250) -> int:
    async with db_manager.get_session() as session:
        cat = Category(name="Gift Cards", is_active=True)
        session.add(cat)
        await session.flush()
        product = Product(
            category_id=cat.id, name="10$ Card", price_usd=price_cents,
            stock_quantity=-1, is_active=True, has_auto_inventory=True,
            is_inventory_managed=True, inventory_item_type="TEXT")
        session.add(product)
        await session.flush()
        session.add(InventoryItem(product_id=product.id,
                                  item_data="GIFT-CODE-123",
                                  status=InventoryStatus.AVAILABLE))
        await session.commit()
        return product.id


# ═════════════════════════════════════════════════════════════════════════════
# معيار القبول — الرحلة الكاملة لزبون EN بلا نص عربي واحد
# ═════════════════════════════════════════════════════════════════════════════

class TestEnglishCustomerJourney:

    async def test_full_en_journey_without_arabic(self):
        """شراء ناجح + فاشل + طلباتي + الحساب — كل رسالة تصل الزبون EN
        خالية من أي حرف عربي."""
        from services.order_service import order_service
        from handlers.navigation import render_my_orders_screen
        from utils.translations import get_text

        # ── زبون EN برصيد كافٍ + منتج مخزون تلقائي ──
        uid = await _seed_en_customer(balance_cents=10_000)
        pid = await _seed_auto_product(price_cents=250)

        # ── 1) الشراء الناجح ──
        success, result, order = await order_service.execute_purchase(
            user_id=uid, product_id=pid, player_id=None)
        assert success is True, f"فشل الشراء الناجح المتوقع: {result}"
        # رسالة نجاح المسار التلقائي (التي يعرضها المعالج لزبون EN):
        success_msg = get_text(
            "purchase_success_auto", "en",
            order_id=order.id, delivery_data="GIFT-CODE-123")
        assert _no_arabic(success_msg)

        # ── 2) الشراء الفاشل (رصيد غير كافٍ) ──
        # رصيده بعد الشراء الأول: 10000-250 = 9750 سنتاً — منتج أغلى بكثير:
        async with db_manager.get_session() as session:
            expensive = Product(
                category_id=(await session.execute(
                    select(Category.id))).scalar_one(),
                name="Huge Pack", price_usd=1_000_000,
                stock_quantity=-1, is_active=True, has_auto_inventory=False)
            session.add(expensive)
            await session.commit()
            expensive_id = expensive.id

        fail_success, fail_msg, _none = await order_service.execute_purchase(
            user_id=uid, product_id=expensive_id, player_id=None)
        assert fail_success is False
        assert isinstance(fail_msg, str) and "Required" in fail_msg, (
            f"رسالة الفشل ليست إنجليزية: {fail_msg!r}")
        assert _no_arabic(fail_msg), f"نص عربي في رسالة فشل لزبون EN: {fail_msg!r}"
        # والقيم Decimal منزلتين: رصيد 9750 سنتاً = 97.50$ والمطلوب 10000$:
        assert "97.50" in fail_msg and "10000.00" in fail_msg, fail_msg

        # ── 3) طلباتي ──
        from utils.user_lang import fetch_user_language
        user_obj = SimpleNamespace(
            telegram_id=uid, role="USER", language="en",
            first_name="John", balance=9_750)
        lang = await fetch_user_language(uid)
        assert lang == "en"
        screen = await render_my_orders_screen(user_obj, lang, 0)
        assert screen is not None, "لا شاشة طلبات رغم الطلب الناجح"
        orders_text, _kb = screen
        assert _no_arabic(orders_text), (
            f"نص عربي في شاشة طلباتي لزبون EN: {orders_text!r}")

        # ── 4) الحساب ──
        account_text = get_text(
            "my_account_summary", lang,
            name="John", user_id=uid,
            balance=f"{Decimal(9750) / Decimal(100):,.2f}",
            orders_count=1)
        assert _no_arabic(account_text)

    async def test_each_purchase_fail_key_is_english(self):
        """كل مفاتيح purchase_fail_* الجديدة نظيفة عربياً في EN."""
        from utils.translations import get_text

        keys = [
            "purchase_fail_maintenance", "purchase_fail_user_not_found",
            "purchase_fail_daily_limit", "purchase_fail_product_not_found",
            "purchase_fail_product_unavailable",
            "purchase_fail_player_id_required",
            "purchase_fail_charname_required",
            "purchase_fail_out_of_stock",
            "purchase_fail_insufficient_balance",
        ]
        for key in keys:
            text = get_text(key, "en", required=Decimal("1"),
                            balance=Decimal("2"))
            assert _no_arabic(text), f"{key} يحمل عربية في EN: {text!r}"

    async def test_maintenance_and_stock_rejections_english(self):
        """حارسا الصيانة ونفاد المخزون يعيدان إنجليزية لزبون EN."""
        from services.order_service import order_service

        uid = await _seed_en_customer(balance_cents=1000)
        pid = await _seed_auto_product(price_cents=250)

        # الصيانة:
        from services.settings_service import settings_service
        await settings_service.set_setting("store_mode", "MAINTENANCE")
        try:
            ok, msg, _ = await order_service.execute_purchase(
                user_id=uid, product_id=pid, player_id=None)
            assert ok is False and _no_arabic(msg), (
                f"رسالة صيانة بعربية لزبون EN: {msg!r}")
            assert "maintenance" in msg.lower()
        finally:
            await settings_service.set_setting("store_mode", "MANUAL")

        # نفاد المخزون (منتج تلقائي بلا عناصر):
        async with db_manager.get_session() as session:
            cat_id = (await session.execute(
                select(Category.id))).scalar_one()
            empty = Product(
                category_id=cat_id, name="Empty", price_usd=100,
                stock_quantity=-1, is_active=True, has_auto_inventory=True,
                is_inventory_managed=True)
            session.add(empty)
            await session.commit()
            empty_id = empty.id
        ok2, msg2, _ = await order_service.execute_purchase(
            user_id=uid, product_id=empty_id, player_id=None)
        assert ok2 is False and _no_arabic(msg2), (
            f"رسالة نفاد بعربية لزبون EN: {msg2!r}")
        assert "out of stock" in msg2.lower()


# ═════════════════════════════════════════════════════════════════════════════
# شاشة الحساب النصية — نفس مفتاح الكولباك
# ═════════════════════════════════════════════════════════════════════════════

class TestAccountScreenUnified:

    async def test_text_account_screen_uses_unified_key(self):
        """مسار زر النص يبني نفس نص مسار الكولباك (my_account_summary) —
        لا تنفيذ عربي صلب منفصل."""
        from modules.users.handlers.user import show_account

        async with db_manager.get_session() as session:
            session.add(User(telegram_id=5002, balance=12345,
                             language="en", first_name="Jane"))
            await session.commit()

        user_obj = SimpleNamespace(
            telegram_id=5002, role="USER", language="en",
            first_name="Jane", balance=12345)

        from types import SimpleNamespace as NS
        msg = NS(text="Account", sent=[], bot=None)

        async def _answer(text, reply_markup=None, parse_mode=None):
            msg.sent.append(text)

        msg.answer = _answer
        # [NAV-CAT v3.0 / P0-0.11] توقيع show_account يقبل state وينظف FSM
        # قبل العرض (كان نظير navigation.py يحجبه) — نفس عرف make_state
        # في test_phase10_p3v2_f3.
        from aiogram.fsm.context import FSMContext
        from aiogram.fsm.storage.memory import MemoryStorage
        from aiogram.fsm.storage.base import StorageKey
        state = FSMContext(storage=MemoryStorage(),
                           key=StorageKey(bot_id=1, chat_id=1, user_id=1))
        await show_account(msg, state, user_obj)

        assert msg.sent
        text = msg.sent[0]
        assert _no_arabic(text), f"نص عربي في حساب زبون EN: {text!r}"
        assert "123.45" in text, f"الرصيد Decimal منزلتين: {text!r}"


# ═════════════════════════════════════════════════════════════════════════════
# parity للوكيل + جرد انعدام العربية في مسارات الزبون المهاجرة
# ═════════════════════════════════════════════════════════════════════════════

class TestLocaleParityAndInventory:

    def test_locale_parity(self):
        ar = json.load(open("utils/locales/ar.json", encoding="utf-8"))
        en = json.load(open("utils/locales/en.json", encoding="utf-8"))
        assert set(ar) == set(en), (
            f"انحراف مفاتيح اللوكيل: {set(ar) ^ set(en)}")
        assert len(ar) == len(en)

    def test_customer_files_have_no_hardcoded_arabic_answers(self):
        """جرد آلي: لا نصوص عربية صلبة تصل الزبون في الملفات المهاجرة
        (الأسطر غير التعليقية فقط؛ السجلات logger مستثناة)."""
        from pathlib import Path

        root = Path(__file__).resolve().parent.parent
        # cancel.py: النصوص الثلاثة صارت مفاتيح:
        src = (root / "handlers/cancel.py").read_text(encoding="utf-8")
        for line in src.splitlines():
            stripped = line.strip()
            if stripped.startswith("#") or "logger" in line:
                continue
            assert not re.search(
                r'["\']✅[^"\']*[\u0600-\u06FF]', line), (
                f"نص إلغاء عربي صلب باقٍ: {stripped}")

        # order_creation_service: لا رسائل فشل عربية صلبة متبقية:
        src = (root / "services/order_creation_service.py").read_text(
            encoding="utf-8")
        for line in src.splitlines():
            stripped = line.strip()
            if stripped.startswith("#") or "logger" in line:
                continue
            assert not re.search(
                r'return False, "[^"]*[\u0600-\u06FF]', line), (
                f"سبب فشل عربي صلب باقٍ: {stripped}")
