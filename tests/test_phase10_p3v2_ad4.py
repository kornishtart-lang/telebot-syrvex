"""
tests/test_phase10_p3v2_ad4.py — [PHASE_10.P3v2 / الموجة 5 / AD-4] إشعار
تعديل الرصيد بالفارق الصحيح ولغة المستهدف (أمر V2 §6/AD-4 — يغلق AD-05).

معيار قبول AD-4 المغطى حرفياً:
  تعديل 50$ → 10$ ← إشعار «−40.00$» (ولغة المستهدف الصحيحة).

  1) الفارق الحقيقي: actual_diff_cents الثالثة تُستهلك وتمرَّر delta_cents
     (كان الرصيد الجديد يُعرض كأنه «التغيير» — 50$→10$ أشعرت «+10.00$»).
  2) علامة الفارق: السالب يحمل «−» (كان يُعرض بلا أي علامة — «40.00$»).
  3) لغة المستهدف: السبب والقالب بلغة المستهدف لا لغة الأدمن
     (أدمن عربي + مستهدف إنجليزي ← الإشعار كله إنجليزي).
  4) الانحدار: المسار الموجب «+40.00$» كما كان.
"""
from __future__ import annotations

from types import SimpleNamespace

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from database.manager import db_manager
from database.models import User


# ── أدوات ────────────────────────────────────────────────────────────────────

def make_state(data: dict | None = None) -> FSMContext:
    state = FSMContext(storage=MemoryStorage(),
                       key=StorageKey(bot_id=1, chat_id=1, user_id=1))
    if data:
        import asyncio
        asyncio.get_event_loop().run_until_complete(state.set_data(data))
    return state


class _FakeMessage:
    def __init__(self, text: str):
        self.text = text
        self.bot = SimpleNamespace(name="FakeBot")
        self.sent: list = []

    async def answer(self, text, reply_markup=None, parse_mode=None):
        self.sent.append(text)


async def _seed_target(telegram_id: int, balance_cents: int, lang: str) -> None:
    async with db_manager.get_session() as session:
        session.add(User(telegram_id=telegram_id, balance=balance_cents,
                         language=lang, first_name="هدف"))
        await session.commit()


def _admin(role="ADMIN", lang="ar"):
    return SimpleNamespace(telegram_id=555, role=role, language=lang)


# ═════════════════════════════════════════════════════════════════════════════
# معيار القبول — 50$ → 10$ = «−40.00$» بلغة المستهدف
# ═════════════════════════════════════════════════════════════════════════════

class TestBalanceEditNotification:

    async def test_50_to_10_notifies_minus_40_in_target_language(self, monkeypatch):
        """معيار القبول الحرفي: أدمن عربي يعدّل رصيد مستهدف إنجليزي من
        50$ إلى 10$ ← إشعار إنجليزي كامل يحمل «−40.00$» والرصيد 10.00$."""
        from modules.admin.handlers import admin_users_handler as handlers

        target_id = 9001
        await _seed_target(target_id, 5000, "en")

        captured: list[tuple[int, str]] = []

        async def fake_notify_user(bot, user_id, message, **kwargs):
            captured.append((user_id, message))

        monkeypatch.setattr(
            "services.notifications._service.NotificationService.notify_user",
            staticmethod(fake_notify_user))

        state = FSMContext(storage=MemoryStorage(),
                           key=StorageKey(bot_id=1, chat_id=1, user_id=1))
        await state.set_data({"target_user_id": target_id})
        message = _FakeMessage("10")
        await handlers.process_edit_balance(message, state, _admin(lang="ar"))

        assert captured, "لم يُرسل أي إشعار"
        user_id, text = captured[0]
        assert user_id == target_id
        # الفارق الصحيح بعلامته: −40.00$ (وليس +10.00$ ولا 40.00$ عارية).
        assert "−40.00$" in text, f"الفارق الحقيقي غائب: {text}"
        assert "+10.00$" not in text
        # الرصيد الجديد يظهر أيضاً:
        assert "10.00$" in text
        # لغة المستهدف (إنجليزي) — لا نص عربي واحد للقالب والسبب:
        assert "Balance Update" in text
        assert "Manual adjustment by admin" in text
        assert "تحديث الرصيد" not in text
        assert "تعديل يدوي من الإدارة" not in text

        # الرصيد في القاعدة فعلًا 10$:
        async with db_manager.get_session() as session:
            row = (await session.execute(
                __import__("sqlalchemy").select(User).where(
                    User.telegram_id == target_id))).scalar_one()
            assert row.balance == 1000

    async def test_arabic_target_gets_arabic_notification(self, monkeypatch):
        """العكس: مستهدف عربي ← إشعار عربي كامل (السبب بالعربية)."""
        from modules.admin.handlers import admin_users_handler as handlers

        target_id = 9002
        await _seed_target(target_id, 2000, "ar")

        captured: list[tuple[int, str]] = []

        async def fake_notify_user(bot, user_id, message, **kwargs):
            captured.append((user_id, message))

        monkeypatch.setattr(
            "services.notifications._service.NotificationService.notify_user",
            staticmethod(fake_notify_user))

        state = FSMContext(storage=MemoryStorage(),
                           key=StorageKey(bot_id=1, chat_id=1, user_id=1))
        await state.set_data({"target_user_id": target_id})
        message = _FakeMessage("30")
        await handlers.process_edit_balance(message, state, _admin(lang="en"))

        assert captured
        text = captured[0][1]
        assert "تحديث الرصيد" in text
        assert "تعديل يدوي من الإدارة" in text
        # زيادة 10$ (20$→30$) بعلامتها الموجبة:
        assert "+10.00$" in text
        assert "30.00$" in text  # الرصيد الجديد

    async def test_positive_adjustment_keeps_plus_sign(self, monkeypatch):
        """انحدار المسار الموجب: 10$ → 50$ ← «+40.00$» كما كان."""
        from modules.admin.handlers import admin_users_handler as handlers

        target_id = 9003
        await _seed_target(target_id, 1000, "ar")

        captured: list[str] = []

        async def fake_notify_user(bot, user_id, message, **kwargs):
            captured.append(message)

        monkeypatch.setattr(
            "services.notifications._service.NotificationService.notify_user",
            staticmethod(fake_notify_user))

        state = FSMContext(storage=MemoryStorage(),
                           key=StorageKey(bot_id=1, chat_id=1, user_id=1))
        await state.set_data({"target_user_id": target_id})
        message = _FakeMessage("50")
        await handlers.process_edit_balance(message, state, _admin())

        assert captured
        assert "+40.00$" in captured[0]
        assert "−" not in captured[0]

    async def test_zero_diff_renders_without_sign(self, monkeypatch):
        """فارق صفري ← بلا علامة (لا «+0.00$» ولا «−0.00$»)."""
        from services.notifications._service import NotificationService

        captured: list[str] = []

        async def fake_notify_user(bot, user_id, message, **kwargs):
            captured.append(message)

        # monkeypatch يحفظ/يستعيد واصف staticmethod كما هو — الاستعادة اليدوية
        # كدالة عادية كانت تحوله method descriptor يفسد كل الإشعارات لاحقاً.
        monkeypatch.setattr(NotificationService, "notify_user",
                            staticmethod(fake_notify_user))
        await NotificationService.notify_balance_change(
            bot=None, user_id=1, delta_cents=0,
            new_balance_cents=5000, reason="x", user_lang="ar")
        assert captured
        assert "+0.00$" not in captured[0] and "−0.00$" not in captured[0]
        assert "0.00$" in captured[0]

    async def test_negative_delta_direct_call_renders_minus(self, monkeypatch):
        """العلامة السالبة داخل notify_balance_change نفسها — تخدم كل
        المستدعين (استرجاع الطلبات/خصم الشراء كانا يعرضان بلا علامة)."""
        from services.notifications._service import NotificationService

        captured: list[str] = []

        async def fake_notify_user(bot, user_id, message, **kwargs):
            captured.append(message)

        monkeypatch.setattr(NotificationService, "notify_user",
                            staticmethod(fake_notify_user))
        await NotificationService.notify_balance_change(
            bot=None, user_id=1, delta_cents=-335,
            new_balance_cents=120, reason="refund", user_lang="en")
        assert captured
        assert "−3.35$" in captured[0]
