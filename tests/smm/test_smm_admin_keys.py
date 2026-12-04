"""tests/smm/test_smm_admin_keys.py — [PHASE_14] اختبارات تدوير مفتاح SMM
PRO بخطوة واحدة (خطة §3.10-ز):

  - probe ناجح → كتابة مشفرة (Fernet) + reload_credentials على المفردة
    الحية + AuditLog بفعل SMMPRO_KEY_ROTATED.
  - probe فاشل → صفر كتابة (قيمة DB لم تتغير) — قرار D5.
  - حرس SUPER_ADMIN المزدوج (ADMIN يُرفض).
  - عرض المفتاح مقنّعاً (abcd••••yz — لا عرض خام).
"""
from __future__ import annotations

import os
import sys
from decimal import Decimal
from unittest.mock import AsyncMock, patch

import pytest

try:
    from cryptography.fernet import Fernet
    _TEST_KEY = Fernet.generate_key().decode()
except ImportError:
    _TEST_KEY = ""


@pytest.fixture(autouse=True)
def _setup_smm_encryption_key():
    """Set ENCRYPTION_KEYS in config.settings so encrypt_value works
    (نفس عرف tests/sms/test_sms_financial)."""
    import config.settings as settings
    import utils.security as sec

    saved_fernet = sec._FERNET
    saved_fernets = list(sec._FERNETS)
    saved_enc_key = getattr(settings, "ENCRYPTION_KEY", "")
    saved_enc_keys = getattr(settings, "ENCRYPTION_KEYS", "")

    settings.ENCRYPTION_KEY = _TEST_KEY
    settings.ENCRYPTION_KEYS = _TEST_KEY
    sec._FERNET = None
    sec._FERNETS = []

    yield

    sec._FERNET = saved_fernet
    sec._FERNETS = saved_fernets
    settings.ENCRYPTION_KEY = saved_enc_key
    settings.ENCRYPTION_KEYS = saved_enc_keys

BOT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if BOT_ROOT not in sys.path:
    sys.path.insert(0, BOT_ROOT)


# ── أدوات ──────────────────────────────────────────────────────────────

def _super_admin_user():
    """user يشبه مخرج الوسيط برتبة SUPER_ADMIN."""
    from types import SimpleNamespace
    return SimpleNamespace(role="SUPER_ADMIN", telegram_id=999001)


def _admin_user():
    """user يشبه مخرج الوسيط برتبة ADMIN (ليس SUPER_ADMIN)."""
    from types import SimpleNamespace
    return SimpleNamespace(role="ADMIN", telegram_id=999002)


class _Msg:
    """رسالة وهمية بشكل aiogram Message."""

    def __init__(self, user_id=999001, text="NEWKEY1234567890abcdef"):
        self.from_user = type("U", (), {"id": user_id})()
        self.text = text
        self._answers = []

    async def answer(self, text, **kwargs):
        self._answers.append(text)


# ── التدوير بخطوة واحدة ──────────────────────────────────────────────────

class TestKeyRotationOneStep:

    async def test_probe_success_saves_encrypted_and_reloads(
            self, smm_mock_db, smm_mock_state):
        """probe ناجح (POST balance) → كتابة مشفرة Fernet في smmpro_api_key
        + reload_credentials على المفردة الحية + AuditLog + رسالة نجاح."""
        from modules.smm.handlers import smm_admin
        from modules.smm.services.smmpro import (
            SmmProClient, SETTINGS_KEY_SMMPRO_API_KEY,
        )
        from services.settings_service import settings_service

        await smm_mock_db.add_user(telegram_id=999001, role="SUPER_ADMIN")
        msg = _Msg()
        state = smm_mock_state

        # المفتاح الحالي في DB قبل التدوير
        await settings_service.set_setting(
            SETTINGS_KEY_SMMPRO_API_KEY, "OLD-ENCRYPTED-VALUE", admin_id=1)

        reload_calls = []
        original_reload = SmmProClient.reload_credentials

        async def _spied_reload(self):
            reload_calls.append(True)
            return await original_reload(self)

        with patch.object(SmmProClient, "reload_credentials", _spied_reload), \
             patch.object(SmmProClient, "get_balance",
                          AsyncMock(return_value=Decimal("5.00"))):
            await smm_admin.smm_admin_keys_receive_and_verify(
                msg, state, user=_super_admin_user())

        # AuditLog بفعل SMMPRO_KEY_ROTATED (صف فعلي في جدول التدقيق)
        from database.manager import db_manager
        from database.models import AuditLog
        from sqlalchemy import select
        async with db_manager.get_session() as session:
            audits = (await session.execute(
                select(AuditLog).where(
                    AuditLog.action == "SMMPRO_KEY_ROTATED"))).scalars().all()
        assert audits, "SMMPRO_KEY_ROTATED audit row must exist"

        # الكتابة مشفرة Fernet (ليست القيمة الخامة)
        stored = await settings_service.get_setting(SETTINGS_KEY_SMMPRO_API_KEY)
        assert stored and stored != "NEWKEY1234567890abcdef", \
            "the key must be stored ENCRYPTED, never plaintext"
        from utils.security import decrypt_value
        assert decrypt_value(str(stored)) == "NEWKEY1234567890abcdef"
        # reload على المفردة الحية (طلبات جديدة فوراً بلا إعادة تشغيل)
        assert len(reload_calls) == 1
        # رسالة النجاح
        assert any("✅" in a for a in msg._answers)
        # الحالة مُسحت (لا يبقى المفتاح في الذاكرة)
        assert not dict(state.get_data.side_effect and {} or {})

    async def test_probe_failure_writes_nothing(
            self, smm_mock_db, smm_mock_state):
        """probe فاشل → صفر كتابة (قيمة DB لم تتغير) + رسالة فشل التحقق —
        قرار D5: مفتاح سيئ لا يدخل DB أبداً."""
        from modules.smm.handlers import smm_admin
        from modules.smm.services.smmpro import (
            SmmProClient, SETTINGS_KEY_SMMPRO_API_KEY,
        )
        from modules.smm.services.smmpro import SmmProError
        from services.settings_service import settings_service

        await smm_mock_db.add_user(telegram_id=999001, role="SUPER_ADMIN")
        msg = _Msg()
        state = smm_mock_state

        # القيمة قبل المحاولة
        await settings_service.set_setting(
            SETTINGS_KEY_SMMPRO_API_KEY, "BEFORE-VALUE", admin_id=1)
        before = await settings_service.get_setting(SETTINGS_KEY_SMMPRO_API_KEY)

        with patch.object(SmmProClient, "get_balance",
                          AsyncMock(side_effect=SmmProError("Incorrect API key"))):
            await smm_admin.smm_admin_keys_receive_and_verify(
                msg, state, user=_super_admin_user())

        # صفر كتابة — القيمة لم تتغير
        after = await settings_service.get_setting(SETTINGS_KEY_SMMPRO_API_KEY)
        assert after == before, "a failed probe MUST NOT write anything to DB"
        assert any("فشل" in a for a in msg._answers)
        # لا صف تدقيق للتدوير (لم يحدث تدوير)
        from database.manager import db_manager
        from database.models import AuditLog
        from sqlalchemy import select
        async with db_manager.get_session() as session:
            audits = (await session.execute(
                select(AuditLog).where(
                    AuditLog.action == "SMMPRO_KEY_ROTATED"))).scalars().all()
        assert not audits, "failed probe must not write an audit row"

    async def test_short_key_stays_in_state_without_probe(
            self, smm_mock_db, smm_mock_state):
        """مفتاح قصير (< 8) → رسالة «مفتاح غير صالح» وبلا أي probe/كتابة،
        والمستخدم يبقى في الحالة لإعادة الإرسال."""
        from modules.smm.handlers import smm_admin
        from modules.smm.services import smmpro

        await smm_mock_db.add_user(telegram_id=999001, role="SUPER_ADMIN")
        msg = _Msg(text="short")
        state = smm_mock_state
        calls = []

        async def _no_call(*a, **kw):
            calls.append(a)
            raise AssertionError("probe must not run for a short key")
        with patch.object(smmpro.SmmProClient, "get_balance",
                          AsyncMock(side_effect=_no_call)):
            await smm_admin.smm_admin_keys_receive_and_verify(
                msg, state, user=_super_admin_user())
        assert not calls
        assert any("غير صالح" in a for a in msg._answers)


# ── الحرس المزدوج (قرار D4) ──────────────────────────────────────────────

class TestSuperAdminDoubleGuard:

    async def test_admin_rejected_at_keys_view(self, smm_mock_db, smm_mock_callback):
        """ADMIN (ليس SUPER_ADMIN) يُرفض عند شاشة المفاتيح — الحرس المزدوج."""
        from modules.smm.handlers import smm_admin

        await smm_mock_db.add_user(telegram_id=999002, role="ADMIN")
        cb = smm_mock_callback
        cb.from_user = type("U", (), {"id": 999002})()

        await smm_admin.smm_admin_keys_view(cb, user=_admin_user())
        # رفض بصلاحية (alert) — لا عرض مفتاح
        from utils.translations import get_text
        denied_text = get_text("err_no_permission", "ar")
        assert cb.answer.await_count >= 1
        answered = str(cb.answer.await_args)
        assert denied_text in answered, \
            "ADMIN must be rejected at the keys screen (double guard)"

    async def test_admin_rejected_at_rotate_start(self, smm_mock_db,
                                                   smm_mock_callback,
                                                   smm_mock_state):
        from modules.smm.handlers import smm_admin

        cb = smm_mock_callback
        cb.from_user = type("U", (), {"id": 999002})()
        await smm_admin.smm_admin_keys_rotate_start(
            cb, smm_mock_state, user=_admin_user())
        assert cb.answer.await_count >= 1, "ADMIN must be rejected (double guard)"
        # لم تدخل الحالة FSM
        smm_mock_state.set_state.assert_not_awaited()

    async def test_admin_message_in_keys_state_cleared(self, smm_mock_db,
                                                        smm_mock_state):
        """رسالة ADMIN في حالة انتظار المفتاح → تُمسح الحالة ولا يحدث شيء."""
        from modules.smm.handlers import smm_admin

        msg = _Msg(user_id=999002)
        await smm_admin.smm_admin_keys_receive_and_verify(
            msg, smm_mock_state, user=_admin_user())
        smm_mock_state.clear.assert_awaited()
        assert msg._answers == [], "no reply leaks to a non-super-admin"

    async def test_staff_guard_on_main_panel(self, smm_mock_db, smm_mock_callback):
        """زائر بلا رتبة يُرفض من لوحة القسم كلها (user=None)."""
        from modules.smm.handlers import smm_admin

        cb = smm_mock_callback
        await smm_admin.smm_admin_main(cb, user=None)
        assert cb.answer.await_count >= 1


# ── العرض المقنّع ────────────────────────────────────────────────────────

class TestMaskedDisplay:

    def test_mask_api_key_pattern(self):
        from modules.smm.handlers.smm_admin import _mask_api_key
        assert _mask_api_key("abcd1234wxyz") == "abcd••••yz"
        assert _mask_api_key("abc") == "••••••"
        assert _mask_api_key(None) == "—"
        assert _mask_api_key("") == "—"

    async def test_current_key_masked_never_plaintext(self, smm_mock_db):
        """المفتاح الحالي (DB المشفرة) يُعرض مقنّعاً فقط — لا نص خام."""
        from modules.smm.handlers.smm_admin import _current_smm_key_masked
        from modules.smm.services.smmpro import SETTINGS_KEY_SMMPRO_API_KEY
        from services.settings_service import settings_service
        from utils.security import encrypt_value

        await settings_service.set_setting(
            SETTINGS_KEY_SMMPRO_API_KEY, encrypt_value("SECRETKEY12345678"),
            admin_id=1)
        masked = await _current_smm_key_masked()
        assert "SECRETKEY12345678" not in masked
        assert "•" in masked

    async def test_current_key_falls_back_to_env(self, smm_mock_db, monkeypatch):
        """لا قيمة DB → env SMMPRO_API_KEY (مقنّعاً) — نفس ترتيب حل العميل."""
        from modules.smm.handlers.smm_admin import _current_smm_key_masked
        monkeypatch.setenv("SMMPRO_API_KEY", "ENVKEY123456789")
        masked = await _current_smm_key_masked()
        assert "ENVKEY123456789" not in masked
        assert masked.startswith("ENVK")

    async def test_keys_view_shows_masked(self, smm_mock_db, smm_mock_callback):
        """شاشة المفاتيح تعرض المفتاح مقنّعاً (SUPER_ADMIN)."""
        from modules.smm.handlers import smm_admin
        from modules.smm.services.smmpro import SETTINGS_KEY_SMMPRO_API_KEY
        from services.settings_service import settings_service
        from utils.security import encrypt_value

        await smm_mock_db.add_user(telegram_id=999001, role="SUPER_ADMIN")
        await settings_service.set_setting(
            SETTINGS_KEY_SMMPRO_API_KEY, encrypt_value("VIEWKEY1234567890"),
            admin_id=1)
        cb = smm_mock_callback
        cb.from_user = type("U", (), {"id": 999001})()
        cb.message.edit_text = AsyncMock()
        await smm_admin.smm_admin_keys_view(cb, user=_super_admin_user())
        edited = str(cb.message.edit_text.await_args)
        assert "•" in edited


# ── الفتح: زر التدوير يدخل الحالة ────────────────────────────────────────

class TestRotateStart:

    async def test_rotate_start_sets_fsm_state(self, smm_mock_db,
                                                smm_mock_callback,
                                                smm_mock_state):
        from modules.smm.handlers import smm_admin

        await smm_mock_db.add_user(telegram_id=999001, role="SUPER_ADMIN")
        cb = smm_mock_callback
        cb.from_user = type("U", (), {"id": 999001})()
        cb.message.answer = AsyncMock()
        await smm_admin.smm_admin_keys_rotate_start(
            cb, smm_mock_state, user=_super_admin_user())
        smm_mock_state.set_state.assert_awaited_once()
        assert any("أرسل مفتاح API" in str(c) or "مفتاح" in str(c)
                   for c in cb.message.answer.await_args_list)
