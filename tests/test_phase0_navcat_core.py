"""tests/test_phase0_navcat_core.py — [NAV-CAT v3.0 / المرحلة 0] اختبارات
النواة العرضية (utils + إلغاء + سلة + جذور SMS + حرس الموت).

تغطي:
  - get_nav_footer: بنية الصفوف الثابتة (R1/R2/R3) وأصغر عناصرها.
  - answer_once: عقد «الإجابة الواحدة» (R14) — الأولى تجيب والثانية تُبتلع.
  - _clear_journey_state / admin_cancel_clear: مسح بحفظ صريح (R12/P-37).
  - SmsState.waiting_search الميتة حُذفت فعلاً (P0-0.12).
  - وجهة إلغاء الطاقم = لوحة الأدمن (P0-0.6/P-66) والمستخدم العادي
    يبقى على القائمة الرئيسية (لا انحدار سلوك).
  - جذر السلة (show_cart) يمسح الرحلة ويحمي الكوبون الحي (P0-0.3).
  - جذر SMS (sms_main) يمسح الرحلة ويحمي selected_provider_id.
"""
from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.fsm.storage.base import StorageKey


def make_state(user_id: int = 1) -> FSMContext:
    return FSMContext(storage=MemoryStorage(),
                      key=StorageKey(bot_id=1, chat_id=1, user_id=user_id))


class FakeMessage:
    def __init__(self):
        self.answered: list = []
        self.edited: list = []
        self.chat = type("Chat", (), {"id": 1})()
        self.message_id = 11

    async def answer(self, text, reply_markup=None, parse_mode=None):
        self.answered.append((text, reply_markup))

    async def edit_text(self, text, reply_markup=None, parse_mode=None):
        self.edited.append((text, reply_markup))

    async def delete(self):
        pass


class FakeCallback:
    def __init__(self, data: str = ""):
        self.data = data
        self.message = FakeMessage()
        self.from_user = type("U", (), {"id": 1, "language_code": "ar"})()
        self.answer_calls: list = []

    async def answer(self, text=None, show_alert=False):
        self.answer_calls.append((text, show_alert))


def _buttons(markup) -> list:
    if markup is None:
        return []
    return [(b.text, b.callback_data)
            for row in markup.inline_keyboard for b in row]


# ════════════════════════════════════════════════════════════════════════════
# 1 — get_nav_footer: بنية التذييل الموحَّد (R1/R2/R3)
# ════════════════════════════════════════════════════════════════════════════

class TestNavFooter:

    def test_input_mode_footer_structure(self):
        """نمط الإدخال: [❌ إلغاء] ثم الصف الأخير [⬅️ رجوع][🏠 الرئيسية]."""
        from utils.keyboards import get_nav_footer
        from utils.callback_factories import SmmCatalogCallback

        rows = get_nav_footer(
            lang="ar",
            back_callback=SmmCatalogCallback(action="view", plat=1, cat=2,
                                              svc=3),
            include_cancel=True)
        assert len(rows) == 2
        cancel_row = rows[0]
        assert len(cancel_row) == 1 and "إلغاء" in cancel_row[0].text
        last_row = rows[1]
        assert len(last_row) == 2, "last row = [back][home]"
        assert last_row[1].callback_data == "main_menu:back_to_main"

    def test_display_mode_footer_structure(self):
        """نمط العرض: الصف الأخير [رجوع][رئيسية] بلا صف إلغاء."""
        from utils.keyboards import get_nav_footer

        rows = get_nav_footer(lang="ar", back_callback="smm_main")
        assert len(rows) == 1
        assert rows[0][0].callback_data == "smm_main"
        assert rows[0][1].callback_data == "main_menu:back_to_main"

    def test_home_row_only(self):
        from utils.keyboards import append_home_row
        from aiogram.utils.keyboard import InlineKeyboardBuilder

        builder = InlineKeyboardBuilder()
        append_home_row(builder, "ar")
        buttons = _buttons(builder.as_markup())
        assert buttons == [("🏠 الرئيسية", "main_menu:back_to_main")]

    def test_footer_texts_are_i18n_not_hardcoded(self):
        """النصوص من مفاتيحي btn_nav_back/btn_nav_home الجديدين (en/ar)."""
        from utils.keyboards import get_nav_footer

        rows_ar = get_nav_footer(lang="ar", back_callback="smm_main")
        rows_en = get_nav_footer(lang="en", back_callback="smm_main")
        assert rows_ar[0][0].text == "⬅️ رجوع"
        assert rows_en[0][0].text == "⬅️ Back"


# ════════════════════════════════════════════════════════════════════════════
# 2 — answer_once: عقد الإجابة الواحدة (R14)
# ════════════════════════════════════════════════════════════════════════════

class TestAnswerOnce:

    async def test_first_answers_second_swallowed(self):
        from utils.callback_answers import answer_once

        cb = FakeCallback()
        await answer_once(cb, "first", show_alert=False)
        assert cb.answer_calls == [("first", False)]
        # الثانية على نفس الاستعلام = no-op آمن (لا استثناء)
        await answer_once(cb, "second", show_alert=True)
        assert cb.answer_calls == [("first", False)], \
            "second answer must be suppressed"

    async def test_none_callback_is_noop(self):
        from utils.callback_answers import answer_once
        await answer_once(None, text="x")  # لا يرفع شيئاً

    async def test_marking_survives_answer_failure(self):
        """فشل الإجابة الأولى (استعلام عتيق) يعلّم الكائن أيضاً — إجابة
        ثانية على استعلام ميت بلا معنى."""
        from utils.callback_answers import answer_once
        from aiogram.exceptions import TelegramBadRequest

        cb = FakeCallback()

        async def _raise(text=None, show_alert=False):
            raise TelegramBadRequest(method="answer", message="too old")
        cb.answer = _raise
        with pytest.raises(TelegramBadRequest):
            await answer_once(cb, "x")
        # التعليم حصل: محاولة ثانية تُبتلع بلا استثناء
        await answer_once(cb, "y")


# ════════════════════════════════════════════════════════════════════════════
# 3 — _clear_journey_state / admin_cancel_clear (R12 / P-37)
# ════════════════════════════════════════════════════════════════════════════

class TestClearJourneyState:

    async def test_keeps_explicit_keys_drops_the_rest(self):
        from utils.state_hygiene import _clear_journey_state

        state = make_state()
        await state.update_data(
            selected_provider_id="smmpro", applied_coupon="SAVE10",
            service_id="10", smm_search_ids=["1"], target_link="https://x")
        await state.set_state("SomeStaleState")

        await _clear_journey_state(
            state, keep=("selected_provider_id", "applied_coupon"))
        data = await state.get_data()
        assert data == {"selected_provider_id": "smmpro",
                        "applied_coupon": "SAVE10"}
        assert await state.get_state() is None

    async def test_default_keep_is_selected_provider_id(self):
        from utils.state_hygiene import (
            _clear_journey_state, DEFAULT_USER_KEEP)

        assert DEFAULT_USER_KEEP == ("selected_provider_id",)
        state = make_state()
        await state.update_data(selected_provider_id="smspool",
                                service_id="9")
        await _clear_journey_state(state)
        assert await state.get_data() == {"selected_provider_id": "smspool"}

    async def test_none_state_is_safe_noop(self):
        from utils.state_hygiene import _clear_journey_state
        await _clear_journey_state(None)  # معالجات مستقبلية بلا FSM

    async def test_admin_cancel_clear_wipes_everything(self):
        """P-66: إلغاء الأدمن يوقف التدفق كلياً — لا حفظ افتراضي (آلية
        المرحلة 0؛ التطبيق الشامل في المرحلة 5)."""
        from utils.state_hygiene import admin_cancel_clear

        state = make_state()
        await state.update_data(selected_provider_id="x", anything=1)
        await state.set_state("Stale")
        await admin_cancel_clear(state)
        assert await state.get_data() == {}
        assert await state.get_state() is None


# ════════════════════════════════════════════════════════════════════════════
# 4 — SmsState.waiting_search الميتة (P0-0.12)
# ════════════════════════════════════════════════════════════════════════════

class TestSmsStateDeadField:

    def test_waiting_search_deleted(self):
        from modules.sms.handlers.sms_states import SmsState

        assert not hasattr(SmsState, "waiting_search"), \
            "dead state SmsState.waiting_search must stay deleted"
        assert hasattr(SmsState, "waiting_confirm")


# ════════════════════════════════════════════════════════════════════════════
# 5 — وجهة إلغاء الطاقم = لوحة الأدمن (P0-0.6 / P-66)
# ════════════════════════════════════════════════════════════════════════════

class TestCancelStaffDestination:

    async def _run_cancel_callback(self, role: str):
        from handlers.cancel import cancel_callback
        from utils.callback_factories import CancelCallback
        from database.models import User

        user = User(telegram_id=7, role=role, language="ar",
                    first_name="S", username="s")
        cb = FakeCallback()
        state = make_state()
        await state.update_data(selected_provider_id="smmpro",
                                service_id="10")
        await state.set_state("Stale")
        await cancel_callback(cb, CancelCallback(action="general"), state,
                              user)
        return user, cb, state

    async def test_admin_gets_admin_panel_and_provider_kept(self):
        user, cb, state = await self._run_cancel_callback("ADMIN")
        markup = cb.message.answered[0][1]
        buttons = _buttons(markup)
        assert any(d.startswith("admin_menu:") for t, d in buttons), \
            "staff cancel destination must be the ADMIN panel (P-66)"
        assert await state.get_state() is None
        assert await state.get_data() == {"selected_provider_id": "smmpro"}

    async def test_support_role_gets_admin_panel(self):
        _, cb, _ = await self._run_cancel_callback("SUPPORT")
        buttons = _buttons(cb.message.answered[0][1])
        assert any(d.startswith("admin_menu:") for t, d in buttons)

    async def test_regular_user_gets_main_menu_no_regression(self):
        user, cb, _ = await self._run_cancel_callback("USER")
        buttons = _buttons(cb.message.answered[0][1])
        assert all(not d.startswith("admin_menu:") for t, d in buttons)
        assert any(d.startswith("main_menu:") for t, d in buttons), \
            "regular user keeps the user main menu (no behavior change)"

    async def test_global_text_cancel_admin_panel(self):
        from handlers.cancel import global_cancel_handler
        from database.models import User

        user = User(telegram_id=8, role="SUPER_ADMIN", language="ar",
                    first_name="A")
        message = FakeMessage()
        state = make_state()
        await state.set_state("Stale")
        await global_cancel_handler(message, state, user)
        assert message.answered, "global cancel must answer"
        assert any(d.startswith("admin_menu:")
                   for t, d in _buttons(message.answered[0][1]))
        assert await state.get_state() is None


# ════════════════════════════════════════════════════════════════════════════
# 6 — جذر السلة يمسح الرحلة ويحمي الكوبون الحي (P0-0.3)
# ════════════════════════════════════════════════════════════════════════════

class TestCartRootGuard:

    async def test_show_cart_keeps_coupon_and_provider(self, setup_test_env):
        from handlers.cart import show_cart
        from database.models import User

        user = User(telegram_id=111222, role="USER", language="ar",
                    first_name="C", balance=0)
        cb = FakeCallback("cart")
        state = make_state()
        await state.update_data(
            selected_provider_id="smmpro", applied_coupon="SAVE10",
            service_id="10", smm_search_ids=["9"])
        await state.set_state("StaleJourney")

        # سلة فارغة → المسار المبكر — لكن الحرس نُفِّذ قبله
        await show_cart(cb, user, state)
        data = await state.get_data()
        assert data == {"selected_provider_id": "smmpro",
                        "applied_coupon": "SAVE10"}, \
            "cart root must keep the live coupon + provider selection (P-37)"
        assert await state.get_state() is None
        assert cb.answer_calls, "empty-cart early path answered (path taken)"


# ════════════════════════════════════════════════════════════════════════════
# 7 — جذر SMS يمسح الرحلة ويحمي selected_provider_id (P0-0.3)
# ════════════════════════════════════════════════════════════════════════════

class TestSmsMainRootGuard:

    async def test_sms_main_clears_journey_keeps_provider(self,
                                                          setup_test_env,
                                                          monkeypatch):
        from modules.sms.handlers import sms_user_handlers as sh
        from modules.sms.services import provider_registry

        fake = AsyncMock()
        fake.provider_id = "smspool"
        fake.display_name = "SMSPOOL"
        monkeypatch.setitem(provider_registry._registry, "smspool", fake)

        state = make_state()
        await state.update_data(
            selected_provider_id="smspool", service_id="9",
            country_id="1", price_cents=100)
        await state.set_state("Stale")

        cb = FakeCallback("sms_main")
        await sh.sms_main(cb, state)

        data = await state.get_data()
        assert await state.get_state() is None
        assert data.get("selected_provider_id") == "smspool"
        assert "service_id" not in data and "country_id" not in data

    async def test_sms_back_to_countries_drops_fsm(self, setup_test_env,
                                                    monkeypatch):
        from modules.sms.handlers import sms_user_handlers as sh

        async def _fake_picker(srv_id, srv_name, lang):
            return "title", None
        monkeypatch.setattr(sh, "_build_country_picker_content",
                            _fake_picker)

        state = make_state()
        await state.set_state("Stale")
        cb = FakeCallback("sms_back_to_countries|123")
        await sh.sms_back_to_countries(cb, state)
        assert await state.get_state() is None
