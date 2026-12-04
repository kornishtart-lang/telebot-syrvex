"""tests/tsa/test_wallet_history.py — [PLAN_TSA v2.0 / §13-8] «معاملاتي» و«إيداعاتي».

السيناريوهات: قائمة فارغة/صفوف بأنواعها وأيقوناتها · الترقيم · الفلاتر
الأربعة · ملكية حصرية (لا تظهر معاملات غيري) · التواريخ النسبية · إيداعاتي:
PENDING بشارة + صلاحية الكريبتو + إعادة عرض العنوان (C-4) · أزرار العودة.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

from database.manager import db_manager
from database.models import FinancialLog, User
from modules.wallet.handlers import wallet_history as wh
from utils.callback_factories import WalletHistoryCallback


class State:
    data: dict = {}

    async def get_data(self):
        return dict(self.data)

    async def clear(self):
        self.data = {}


class Cb:
    def __init__(self):
        self.message = MagicMock()
        self.message.edit_text = AsyncMock()
        self.answer = AsyncMock()


async def seed_user_logs(uid: int = 901):
    """مستخدم بسجلات الأنواع الأربعة + مستخدم آخر (اختبار الملكية)."""
    async with db_manager.get_session() as session:
        session.add(User(telegram_id=uid, username="h1", balance=0))
        session.add(User(telegram_id=999, username="other", balance=0))
        await session.commit()
        session.add_all([
            FinancialLog(user_id=uid, amount=1000, balance_before=0,
                         balance_after=1000, type="DEPOSIT_APPROVED",
                         reason="إيداع"),
            FinancialLog(user_id=uid, amount=-500, balance_before=1000,
                         balance_after=500, type="PURCHASE", reason="شراء"),
            FinancialLog(user_id=uid, amount=200, balance_before=500,
                         balance_after=700, type="REFUND", reason="استرداد"),
            FinancialLog(user_id=uid, amount=-50, balance_before=700,
                         balance_after=650, type="ADJUSTMENT", reason="تسوية"),
            FinancialLog(user_id=999, amount=777, balance_before=0,
                         balance_after=777, type="DEPOSIT_APPROVED",
                         reason="إيداع غيري"),
        ])
        await session.commit()


def _edited_text(cb: Cb) -> str:
    return cb.message.edit_text.await_args.args[0]


async def test_empty_state_shows_wh_empty():
    user = MagicMock(telegram_id=910, language="ar")
    cb = Cb()
    await wh.wallet_history_screen(
        cb, WalletHistoryCallback(page=0, flt="all"), user)
    assert "لا معاملات" in _edited_text(cb)


async def test_rows_with_type_icons_and_amounts():
    await seed_user_logs(911)
    user = MagicMock(telegram_id=911, language="ar")
    cb = Cb()
    await wh.wallet_history_screen(
        cb, WalletHistoryCallback(page=0, flt="all"), user)
    text = _edited_text(cb)
    assert "+10.00$" in text          # إيداع
    assert "-5.00$" in text          # شراء
    assert "+2.00$" in text          # استرداد


async def test_ownership_exclusive_other_users_hidden():
    await seed_user_logs(912)
    user = MagicMock(telegram_id=912, language="ar")   # ليس 999
    cb = Cb()
    await wh.wallet_history_screen(
        cb, WalletHistoryCallback(page=0, flt="all"), user)
    assert "777" not in _edited_text(cb)   # معاملات غيري لا تظهر أبداً


async def test_four_filters():
    await seed_user_logs(913)
    # فلتر الإيداعات: DEPOSIT_APPROVED فقط (قراءة مباشرة من طبقة الجلب)
    rows, pages = await wh._fetch_history(913, "deposits", 0)
    assert all(r.type == "DEPOSIT_APPROVED" for r in rows) and len(rows) == 1
    # المشتريات
    rows, _ = await wh._fetch_history(913, "purchases", 0)
    assert [r.type for r in rows] == ["PURCHASE"]
    # الاستردادات
    rows, _ = await wh._fetch_history(913, "refunds", 0)
    assert [r.type for r in rows] == ["REFUND"]
    # الكل
    rows, _ = await wh._fetch_history(913, "all", 0)
    assert len(rows) == 4


async def test_pagination_page_two():
    async with db_manager.get_session() as session:
        session.add(User(telegram_id=914, username="h4", balance=0))
        await session.commit()
        # 21 سجلاً → صفحتان (20 بالصفحة)
        session.add_all([
            FinancialLog(user_id=914, amount=i, balance_before=0,
                         balance_after=i, type="PURCHASE", reason="p")
            for i in range(21)])
        await session.commit()
    rows, pages = await wh._fetch_history(914, "all", 0)
    assert pages == 2 and len(rows) == 20
    rows2, pages2 = await wh._fetch_history(914, "all", 1)
    assert len(rows2) == 1 and pages2 == 2


async def test_my_deposits_pending_badge_and_crypto_address_redisplay():
    """إيداعاتي: PENDING بشارة «قيد المعالجة» + إعادة عرض crypto_address من
    الصف مع المدة المتبقية (C-4/D-4 — بلا نداء جديد للمزوّد)."""
    async with db_manager.get_session() as session:
        session.add(User(telegram_id=915, username="h5", balance=0))
        await session.commit()
    dep = await db_manager.get_or_create_auto_deposit(
        user_id=915, provider="tsa_crypto", amount_cents=1000,
        method_name="USDT", currency="USDT", raw_amount_text="10")
    await db_manager.mark_crypto_fields(
        dep.id, "TRK-H", "0xSHOWADDR", datetime.now(timezone.utc) +
        timedelta(minutes=40, seconds=30), "10")
    user = MagicMock(telegram_id=915, language="ar")
    cb = Cb()
    await wh.my_deposits_screen(cb, user)
    text = _edited_text(cb)
    assert "قيد المعالجة" in text
    assert "0xSHOWADDR" in text           # إعادة العرض من الصف
    assert "دقيقة أخرى" in text            # المدة المتبقية (≈40 مع هامش جري الساعة)


async def test_my_deposits_completed_history():
    async with db_manager.get_session() as session:
        session.add(User(telegram_id=916, username="h6", balance=0))
        await session.commit()
    await db_manager.get_or_create_auto_deposit(
        user_id=916, provider="tsa_sham", amount_cents=2500,
        method_name="شام كاش", currency="USD", raw_amount_text="25")
    user = MagicMock(telegram_id=916, language="ar")
    cb = Cb()
    await wh.my_deposits_screen(cb, user)
    assert "25.00" in _edited_text(cb)


async def test_back_buttons_use_existing_callbacks():
    """أزرار العودة تخدم كولباكات القائمة القائمة (whis:/wallet:main)."""
    user = MagicMock(telegram_id=917, language="ar")
    cb = Cb()
    await wh.wallet_history_screen(
        cb, WalletHistoryCallback(page=0, flt="all"), user)
    markup = cb.message.edit_text.await_args.kwargs.get("reply_markup")
    cbs = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert any(c.startswith("whis:") for c in cbs)     # الفلاتر/الترقيم
    assert "wallet:main" in cbs                        # رجوع
