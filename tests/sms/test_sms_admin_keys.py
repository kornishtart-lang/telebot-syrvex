"""tests/sms/test_sms_admin_keys.py — [PHASE_13 / §6.2] اختبارات مسار
مفاتيح SMSPool (🔑 مفاتيح API داخل لوحة القسم — SUPER_ADMIN حصراً).

بنمط tests/test_phase9_admin_providers.py (FakeCallback/FakeMessage/
FSMContext حقيقي فوق MemoryStorage — منطق مباشر بلا dispatcher):

  1) test_admin_denied_from_keys_view              — ADMIN ← تنبيه denied بلا عرض.
  2) test_admin_denied_from_rotate_start           — ADMIN ← لا set_state.
  3) test_keys_button_hidden_for_admin_in_panel    — الزر يُخفى عن ADMIN ويظهر
                                                     لـ SUPER_ADMIN بعد زر التفعيل.
  4) test_rotate_short_input_rejected_without_probe — إدخال < 8 محارف ← رفض
                                                     بلا استدعاء العميل المؤقت.
  5) test_bad_key_writes_nothing                   — فشل probe ← صفر كتابة.
  6) test_rotation_success_writes_encrypted_and_reloads — كتابة Fernet +
                                                     reload_credentials + AuditLog.
  7) test_masked_view_never_echoes_raw_key         — العرض مقنّع دائماً.
  8) test_store_keyboard_hides_button_when_disabled — زر المتجر شرطي بـ sms_enabled.
"""
from __future__ import annotations

import os
import sys
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from sqlalchemy import select

# Ensure bot root is on sys.path
BOT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if BOT_ROOT not in sys.path:
    sys.path.insert(0, BOT_ROOT)

from database.constants import UserRole  # noqa: E402
from database.manager import db_manager  # noqa: E402
from database.models import AuditLog, User  # noqa: E402
from modules.sms.handlers import sms_admin as mod  # noqa: E402
from modules.sms.services.smspool import (  # noqa: E402
    SMSPoolError,
    smspool_client,
)
from services.settings_service import settings_service  # noqa: E402
from utils.translations import get_text  # noqa: E402

# ── أحداث وسياق FSM مزيفة (نمط test_phase9_admin_providers) ────────────────

class FakeMessage:
    def __init__(self, text: str = "", user_id: int = 777):
        self.text = text
        self.from_user = SimpleNamespace(id=user_id)
        self.sent: list[tuple[str, object]] = []

    async def answer(self, text, reply_markup=None, parse_mode=None):
        self.sent.append((text, reply_markup))

    async def edit_text(self, text, reply_markup=None, parse_mode=None):
        self.sent.append((text, reply_markup))


class FakeCallback:
    def __init__(self, data: str = "sms_admin_keys", user_id: int = 777):
        self.data = data
        self.message = FakeMessage(user_id=user_id)
        self.from_user = SimpleNamespace(id=user_id)
        self.answered: list = []

    @property
    def sent(self):
        return self.message.sent

    async def answer(self, text=None, show_alert=False):
        self.answered.append(text)


def make_state() -> FSMContext:
    return FSMContext(storage=MemoryStorage(),
                      key=StorageKey(bot_id=1, chat_id=1, user_id=1))


def make_user(role: UserRole, telegram_id: int = 12345) -> User:
    """مستخدم غير مُخزَّن — كائن User بدور محدد (الدوال تقرأ .role فقط)."""
    user = User(telegram_id=telegram_id, balance=0)
    user.role = role
    return user


SUPER = make_user(UserRole.SUPER_ADMIN)
ADMIN = make_user(UserRole.ADMIN)


# ── مفتاح Fernet حقيقي لكل اختبار (نمط test_sms_refund) ───────────────────

try:
    from cryptography.fernet import Fernet
    _TEST_KEY = Fernet.generate_key().decode()
except ImportError:  # pragma: no cover
    _TEST_KEY = ""


@pytest.fixture(autouse=True)
def _setup_encryption_key(monkeypatch):
    """ENCRYPTION_KEY حقيقي + تصفير كاش security حول كل اختبار."""
    import config.settings as settings
    import utils.security as sec

    monkeypatch.setattr(settings, "ENCRYPTION_KEY", _TEST_KEY, raising=False)
    monkeypatch.setattr(settings, "ENCRYPTION_KEYS", _TEST_KEY, raising=False)
    monkeypatch.setattr(sec, "_FERNET", None)
    monkeypatch.setattr(sec, "_FERNETS", [])
    # لا fallback إلى env أثناء الاختبارات — العرض من DB حصراً هنا
    monkeypatch.delenv("SMSPOOL_API_KEY", raising=False)
    yield
    monkeypatch.setattr(sec, "_FERNET", None)
    monkeypatch.setattr(sec, "_FERNETS", [])


def _flat(kb) -> list:
    return [btn.callback_data for row in kb.inline_keyboard for btn in row]


def _fake_sms_provider() -> SimpleNamespace:
    """مزود SMS مزيف — get_balance بلا شبكة (يمنع ضرب SMSPool في اللوحة)."""
    return SimpleNamespace(display_name="SMSPool",
                           get_balance=AsyncMock(return_value=Decimal("12.34")))


# ════════════════════════════════════════════════════════════════════════════
# 1-2) الحرس المزدوج — ADMIN ممنوع من المفاتيح كلياً
# ════════════════════════════════════════════════════════════════════════════

async def test_admin_denied_from_keys_view():
    """[§6.2/1] ADMIN يضغط sms_admin_keys ← تنبيه adm_prov_keys_denied
    وبلا أي تعديل رسالة (لا عرض للمفتاح إطلاقاً)."""
    cb = FakeCallback()
    await mod.sms_admin_keys_view(cb, user=ADMIN)
    assert cb.answered, "denied alert must fire for ADMIN"
    assert get_text("adm_prov_keys_denied", "ar") in cb.answered
    assert not cb.sent, "no message edit for non-SUPER_ADMIN"


async def test_admin_denied_from_rotate_start():
    """[§6.2/2] ADMIN يضغط sms_admin_keys_rotate ← لا حالة FSM ولا prompt."""
    cb = FakeCallback()
    state = make_state()
    await mod.sms_admin_keys_rotate_start(cb, state, user=ADMIN)
    assert not cb.sent, "no rotation prompt for non-SUPER_ADMIN"
    assert await state.get_state() is None, "FSM state must NOT be set for ADMIN"


# ════════════════════════════════════════════════════════════════════════════
# 3) ظهور/إخفاء زر المفاتيح في لوحة القسم
# ════════════════════════════════════════════════════════════════════════════

async def test_keys_button_hidden_for_admin_in_panel():
    """[§6.2/3] لوحة sms_admin_main: بلا sms_admin_keys لمستخدم ADMIN،
    وموجودة لـ SUPER_ADMIN مباشرة بعد زر الحالة/التفعيل (ترتيب ALUU)،
    وزر الرجوع يذهب لجذر المزودين (ProviderCallback root)."""
    from utils.callback_factories import ProviderCallback

    with patch.object(mod, "get_all_providers",
                      return_value={"smspool": _fake_sms_provider()}):
        cb_admin = FakeCallback("sms_admin_main")
        await mod.sms_admin_main(cb_admin, user=ADMIN)
        flat_admin = _flat(cb_admin.sent[0][1])
        assert "sms_admin_keys" not in flat_admin, (
            "ADMIN must NOT see the keys button"
        )

        cb_super = FakeCallback("sms_admin_main")
        await mod.sms_admin_main(cb_super, user=SUPER)
        flat_super = _flat(cb_super.sent[0][1])
        assert "sms_admin_keys" in flat_super, (
            "SUPER_ADMIN must see the keys button"
        )
        # الموضع: الصف الثاني (بعد زر الحالة/التفعيل مباشرة)
        assert cb_super.sent[0][1].inline_keyboard[1][0].callback_data == (
            "sms_admin_keys"
        ), "keys row must sit right after the toggle row (ALUU order)"
        # الرجوع → جذر المزودين (U3)
        assert ProviderCallback(action="root").pack() in flat_super, (
            "section back button must lead to the providers root"
        )


# ════════════════════════════════════════════════════════════════════════════
# 4-6) تدفق التدوير: رفض قصير / صفر كتابة عند فشل التحقق / نجاح كامل
# ════════════════════════════════════════════════════════════════════════════

async def test_rotate_short_input_rejected_without_probe():
    """[§6.2/4] إدخال أقصر من 8 محارف ← adm_prov_keys_invalid، العميل
    المؤقت لم يُستدعَ (tripwire)، والحالة باقية لإعادة الإرسال."""
    msg = FakeMessage("short")
    state = make_state()
    await state.set_state(mod.SmsAdminState.waiting_api_key)

    tripwire = AsyncMock(side_effect=AssertionError(
        "probe must NOT be invoked for short input"))
    with patch.object(mod.SMSPoolClient, "get_balance", new=tripwire):
        await mod.sms_admin_keys_receive_and_verify(msg, state, user=SUPER)

    texts = [t for t, _ in msg.sent]
    assert get_text("adm_prov_keys_invalid", "ar") in texts
    assert await state.get_state() is not None, "state must SURVIVE short input"


async def test_bad_key_writes_nothing():
    """[§6.2/5] probe يرفع SMSPoolError ← adm_sms_keys_verify_failed
    وصفر كتابة في settings (tripwire على set_setting)."""
    msg = FakeMessage("definitely-bad-key-1234")
    state = make_state()
    await state.set_state(mod.SmsAdminState.waiting_api_key)

    tripwire = AsyncMock(side_effect=AssertionError(
        "set_setting must NOT be called when the probe fails"))
    with patch.object(mod.SMSPoolClient, "get_balance",
                      new=AsyncMock(side_effect=SMSPoolError("HTTP 401"))), \
         patch.object(mod.settings_service, "set_setting", new=tripwire):
        await mod.sms_admin_keys_receive_and_verify(msg, state, user=SUPER)

    texts = [t for t, _ in msg.sent]
    assert get_text("adm_sms_keys_verify_failed", "ar") in texts
    assert await state.get_state() is None, "state cleared right after reception"
    # لا أثر في المخزن إطلاقاً
    stored = await settings_service.get_setting(
        mod.SETTINGS_KEY_SMSPOOL_API_KEY)
    assert stored is None, "nothing must be written on failed verification"


async def test_rotation_success_writes_encrypted_and_reloads():
    """[§6.2/6] probe ينجح ← كتابة Fernet في settings (فكها == المفتاح)
    + reload_credentials على المفردة الحية + AuditLog SMSPOOL_KEY_ROTATED
    + رسالة نجاح لا تكرر المفتاح الخام."""
    from utils.security import decrypt_value

    raw = "live_smspool_key_9f3ab2cd"
    # المرسل موجود في DB (سلامة FK لسجل التدقيق)
    async with db_manager.get_session() as session:
        session.add(User(telegram_id=777, balance=0, role="SUPER_ADMIN",
                         language="ar"))
        await session.commit()

    msg = FakeMessage(raw, user_id=777)
    state = make_state()
    await state.set_state(mod.SmsAdminState.waiting_api_key)

    reload_mock = AsyncMock()
    with patch.object(mod.SMSPoolClient, "get_balance",
                      new=AsyncMock(return_value=Decimal("7.50"))), \
         patch.object(smspool_client, "reload_credentials", new=reload_mock):
        await mod.sms_admin_keys_receive_and_verify(msg, state, user=SUPER)

    # 1) الكتابة المشفرة — لا نص خام في المخزن
    stored = await settings_service.get_setting(
        mod.SETTINGS_KEY_SMSPOOL_API_KEY)
    assert stored, "encrypted key must be written to settings"
    assert str(stored) != raw, "raw key must NEVER be stored"
    assert decrypt_value(str(stored)) == raw, "ciphertext must decrypt to the key"

    # 2) إعادة تحميل المفردة الحية
    assert reload_mock.await_count >= 1, (
        "reload_credentials must run on the live singleton"
    )

    # 3) سجل التدقيق
    async with db_manager.get_session() as session:
        audits = (await session.execute(
            select(AuditLog).where(
                AuditLog.action == "SMSPOOL_KEY_ROTATED"))).scalars().all()
    assert audits, "SMSPOOL_KEY_ROTATED audit row must exist"

    # 4) رسالة النجاح — لا تكرر المفتاح
    texts = [t for t, _ in msg.sent]
    assert get_text("adm_sms_keys_rotated", "ar") in texts
    assert raw not in " ".join(texts), "success message must not echo the raw key"


# ════════════════════════════════════════════════════════════════════════════
# 7) العرض المقنّع
# ════════════════════════════════════════════════════════════════════════════

async def test_masked_view_never_echoes_raw_key():
    """[§6.2/7] زرع مفتاح مشفّراً في DB ← العرض يحوي •••• ولا يحوي الخام."""
    from utils.security import encrypt_value

    raw = "secret_smspool_key_aa11bb22"
    await settings_service.set_setting(
        mod.SETTINGS_KEY_SMSPOOL_API_KEY, encrypt_value(raw))

    cb = FakeCallback()
    await mod.sms_admin_keys_view(cb, user=SUPER)

    assert cb.sent, "keys view must render for SUPER_ADMIN"
    text = cb.sent[0][0]
    assert "••••" in text, "masked view must show the masking bullets"
    assert raw not in text, "raw key must NEVER appear in the view"
    assert raw[:4] in text, "mask keeps the first 4 chars (abcd••••yz pattern)"
    # لوحة العرض: تدوير + رجوع للوحة القسم
    flat = _flat(cb.sent[0][1])
    assert "sms_admin_keys_rotate" in flat
    assert "sms_admin_main" in flat


# ════════════════════════════════════════════════════════════════════════════
# 8) زر المتجر الشرطي
# ════════════════════════════════════════════════════════════════════════════

def test_store_keyboard_hides_button_when_disabled():
    """[§6.2/8] sms_enabled=False ← لا sms_main في كيبورد المتجر؛
    True ← موجود (صف كامل العرض بعد البحث)."""
    from utils.keyboards import get_categories_keyboard

    fake = SimpleNamespace(name="Games", description_ar=None,
                           description_en=None, id=1)

    kb_off = get_categories_keyboard([fake], "ar", sms_enabled=False)
    assert "sms_main" not in _flat(kb_off), (
        "disabled section must hide the store button"
    )

    kb_on = get_categories_keyboard([fake], "ar", sms_enabled=True)
    flat_on = _flat(kb_on)
    assert "sms_main" in flat_on, "enabled section must show the store button"
    # الموضع: الصف الثاني بعد البحث وقبل صفوف الأقسام
    assert kb_on.inline_keyboard[1][0].callback_data == "sms_main"
