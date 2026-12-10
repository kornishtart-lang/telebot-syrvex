"""tests/smm/test_smm_margin_admin.py — [HOTFIX-3] اختبارات زر هامش الربح.

جذر «نسبة الأرباح لا تُطبّق»: زر الهامش كان يطلب صيغة معامل خام (1.5 0.25)
بلا نسبة مئوية — الآن الصيغة الأساسية نسبة مئوية بسيطة:
  • ``30`` / ``30%`` / ``30.5`` → معامل ×1.30 / ×1.305 (ربح 30%)
  • ``1.5`` (عشري بين 1.0 و10) → معامل ×1.5 (توافق خلفي مع الصيغة القديمة)
  • ``1.5 0.25`` → معامل ×1.5 + رسوم ثابتة 0.25$ (متقدم)

كل الاختبارات على DB الاختبارية الحقيقية (smm_mock_db) — التأكيد بقراءة
الإعدادات فعلياً (get_setting) لا بمحاكاة الحفظ.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest


# ── مساعدات ────────────────────────────────────────────────────────────────

class _Store(dict):
    """متجر بيانات FSM وهمي بسيط."""


def _make_state(store: _Store):
    """state وهمي بأسلوب aiogram (get_data/update_data/set_state/clear)."""
    state = AsyncMock()

    async def _get_data():
        return dict(store)

    async def _update_data(**kwargs):
        store.update(kwargs)

    state.get_data = AsyncMock(side_effect=_get_data)
    state.update_data = AsyncMock(side_effect=_update_data)
    state.set_state = AsyncMock()
    state.clear = AsyncMock()
    return state


def _make_message(text: str):
    message = MagicMock()
    message.text = text
    message.answer = AsyncMock()
    message.from_user = MagicMock(id=1)
    return message


async def _run_save_markup(text: str, smm_mock_db):
    """تشغيل smm_admin_save_markup بمدخل نصي على DB حقيقية — يعيد
    (message, saved_multiplier, saved_fee_cents) بالقراءة الفعلية."""
    from modules.smm.handlers import smm_admin as admin_mod
    from services.settings_service import settings_service

    state = _make_state(_Store())
    message = _make_message(text)
    user = MagicMock()
    user.role = "ADMIN"
    await admin_mod.smm_admin_save_markup(message, state, user=user)
    mult = await settings_service.get_setting("smm_profit_multiplier")
    fee = await settings_service.get_setting("smm_fixed_fee_cents")
    return message, mult, fee


def _sent_text(message) -> str:
    assert message.answer.called, "handler must answer the admin"
    return str(message.answer.call_args_list[0].args[0])


# ══════════════════════════════════════════════════════════════════════════════
# 1 — الصيغة الأساسية: نسبة مئوية بسيطة
# ══════════════════════════════════════════════════════════════════════════════

class TestPercentInput:

    @pytest.mark.asyncio
    async def test_integer_30_means_30_percent(self, smm_mock_db):
        """``30`` → ×1.30 — الصيغة الأساسية بلغة صاحب المتجر («نسبة ربح 30%»)."""
        message, mult, fee = await _run_save_markup("30", smm_mock_db)
        assert mult == "1.3", f"'30' must save multiplier 1.3, got {mult!r}"
        assert fee == "0"

    @pytest.mark.asyncio
    async def test_percent_sign_accepted(self, smm_mock_db):
        message, mult, fee = await _run_save_markup("30%", smm_mock_db)
        assert mult == "1.3"

    @pytest.mark.asyncio
    async def test_percent_sign_arabic_accepted(self, smm_mock_db):
        message, mult, fee = await _run_save_markup("30٪", smm_mock_db)
        assert mult == "1.3"

    @pytest.mark.asyncio
    async def test_decimal_percent_over_10(self, smm_mock_db):
        """``30.5`` → ×1.305 (عشرية > 10 = نسبة مئوية لا معامل)."""
        message, mult, fee = await _run_save_markup("30.5", smm_mock_db)
        assert mult == "1.305"

    @pytest.mark.asyncio
    async def test_large_percent(self, smm_mock_db):
        """``150`` → ربح 150% → ×2.5."""
        message, mult, fee = await _run_save_markup("150", smm_mock_db)
        assert mult == "2.5"

    @pytest.mark.asyncio
    async def test_saved_message_shows_percent_and_example(self, smm_mock_db):
        """رسالة التأكيد تعرض النسبة المئوية ومثال سعر بيع فعلي."""
        message, _, _ = await _run_save_markup("30", smm_mock_db)
        sent = _sent_text(message)
        assert "+30%" in sent, f"must show +30%, got: {sent}"
        assert "1.30$" in sent, \
            "must show the sell example (a $1.00 service → $1.30)"


# ══════════════════════════════════════════════════════════════════════════════
# 2 — التوافق الخلفي: المعامل العشري والصيغة المتقدمة
# ══════════════════════════════════════════════════════════════════════════════

class TestBackCompatInput:

    @pytest.mark.asyncio
    async def test_decimal_multiplier_1_5(self, smm_mock_db):
        """``1.5`` → ×1.5 — الصيغة القديمة حرفياً (عشري بين 1.0 و10)."""
        message, mult, fee = await _run_save_markup("1.5", smm_mock_db)
        assert mult == "1.5", f"'1.5' must stay multiplier 1.5, got {mult!r}"
        assert fee == "0"

    @pytest.mark.asyncio
    async def test_advanced_multiplier_plus_fee(self, smm_mock_db):
        """``1.5 0.25`` → ×1.5 + رسوم ثابتة 25 سنتاً."""
        message, mult, fee = await _run_save_markup("1.5 0.25", smm_mock_db)
        assert mult == "1.5"
        assert fee == "25"

    @pytest.mark.asyncio
    async def test_advanced_integer_multiplier_with_fee(self, smm_mock_db):
        """``2 0.10`` → معامل ×2 (عدد صحيح مع رسوم = صيغة متقدمة) + 10س."""
        message, mult, fee = await _run_save_markup("2 0.10", smm_mock_db)
        assert mult == "2"
        assert fee == "10"


# ══════════════════════════════════════════════════════════════════════════════
# 3 — المدخلات غير الصالحة تُرفض (لا تُحفظ أبداً)
# ══════════════════════════════════════════════════════════════════════════════

class TestInvalidInput:

    @pytest.mark.asyncio
    async def test_zero_percent_rejected(self, smm_mock_db):
        """``0`` = صفر ربح — يُرفض (هامش > 0 إلزامي)."""
        message, mult, fee = await _run_save_markup("0", smm_mock_db)
        assert mult is None, "zero margin must be rejected (nothing saved)"
        assert message.answer.called

    @pytest.mark.asyncio
    async def test_negative_rejected(self, smm_mock_db):
        message, mult, fee = await _run_save_markup("-5", smm_mock_db)
        assert mult is None

    @pytest.mark.asyncio
    async def test_garbage_rejected(self, smm_mock_db):
        message, mult, fee = await _run_save_markup("abc", smm_mock_db)
        assert mult is None
        assert fee is None

    @pytest.mark.asyncio
    async def test_sub_1_decimal_rejected(self, smm_mock_db):
        """``0.5`` (أقل من 1.0) — يُرفض (بيع تحت الكلفة ممنوع)."""
        message, mult, fee = await _run_save_markup("0.5", smm_mock_db)
        assert mult is None

    @pytest.mark.asyncio
    async def test_error_message_shows_all_formats(self, smm_mock_db):
        """رسالة الرفض تشرح كل الصيغ (30 / 1.5 / 1.5 0.25)."""
        message, _, _ = await _run_save_markup("abc", smm_mock_db)
        sent = _sent_text(message)
        assert "30" in sent and "1.5" in sent


# ══════════════════════════════════════════════════════════════════════════════
# 4 — العرض في اللوحة: النسبة المئوية المكافئة + مثال بيع
# ══════════════════════════════════════════════════════════════════════════════

class TestAdminMainDisplay:

    @pytest.mark.asyncio
    async def test_admin_main_shows_percent_and_example(self, smm_mock_db,
                                                        smm_mock_callback,
                                                        smm_mock_state):
        """الشاشة الرئيسية للوحة تعرض ×{mult} (+{pct}%) ومثال سعر البيع."""
        from services.settings_service import settings_service
        from modules.smm.handlers import smm_admin as admin_mod

        await settings_service.set_setting("smm_profit_multiplier", "1.3",
                                            admin_id=1)
        callback = smm_mock_callback
        user = MagicMock()
        user.role = "ADMIN"
        await admin_mod.smm_admin_main(callback, user=user)
        assert callback.message.edit_text.called
        text = str(callback.message.edit_text.call_args_list[0].args[0])
        assert "+30%" in text, f"admin main must show +30%, got: {text}"
        assert "1.30$" in text, \
            "admin main must show sell example (1.00$ cost → 1.30$)"
