"""
tests/test_phase10_p3v2_f6.py — [PHASE_10.P3v2 / الموجة 6 / F6] البدء
والتنقل (أمر V1 §6/F6 + إضافات V2: M-02/M-04/M-05).

معايير قبول F6 المغطاة:
  1) مستخدم محفوظ اللغة ar يعمل /start فيصل للقائمة الرئيسية بلا شاشة
     لغة (واختبار انحدار: الجديد الأول يظل يرى اللغة).
  2) grep: لا مستدعين لـget_main_menu/get_cart_keyboard بعد الحذف —
     والمستودع يستورد بلا كسر (البطارية كلها تثبت الاستيراد).
  3) نص رسالة شاشة المتجر = نص القائمة (categories_available) لا نص الزر.

إضافات V2:
  4) M-02: الحارس الأخير يجيب الكولباك اليتيم بـ«انتهت صلاحية العملية»
     (مسجل بعد كل الراوترات — لا يبتلع كولباكات مسجلة).
  5) M-04: NaN/Infinity مرفوضان في مبلغ الإيداع + حارس معدل 1/دقيقة.
  6) M-05: حالة «المبلغ النهائي» — زر إلغاء + مهلة 5 دقائق + حارس رقمي.
"""
from __future__ import annotations

import time
from types import SimpleNamespace

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from database.manager import db_manager
from database.models import Category


# ── أدوات ────────────────────────────────────────────────────────────────────

class _FakeMessage:
    def __init__(self, text=None, photo=None, from_user_id=777):
        self.text = text
        self.photo = photo
        self.from_user = SimpleNamespace(id=from_user_id,
                                         username="u", first_name="زبون")
        self.bot = SimpleNamespace(name="FakeBot")
        self.sent: list = []

    async def answer(self, text, reply_markup=None, parse_mode=None):
        self.sent.append((text, reply_markup))

    async def edit_text(self, text, reply_markup=None, parse_mode=None):
        self.sent.append((text, reply_markup))


class _FakeCallback:
    def __init__(self, data: str = ""):
        self.data = data
        self.message = _FakeMessage()
        self.answered: list = []
        self.from_user = SimpleNamespace(id=4242)

    async def answer(self, text=None, show_alert=False):
        self.answered.append(text)


def make_state() -> FSMContext:
    return FSMContext(storage=MemoryStorage(),
                      key=StorageKey(bot_id=1, chat_id=1, user_id=1))


def _user(language="ar", tid=777):
    return SimpleNamespace(telegram_id=tid, role="USER", language=language,
                           first_name="زبون", balance=0)


def _admin(role="ADMIN", tid=4242):
    return SimpleNamespace(telegram_id=tid, role=role, language="ar",
                           first_name="أدمن")


# ═════════════════════════════════════════════════════════════════════════════
# معيار 1 — /start بلغة محفوظة
# ═════════════════════════════════════════════════════════════════════════════

class TestStartSavedLanguage:

    async def test_returning_user_gets_main_menu_directly(self):
        """معيار القبول 1: ar محفوظة ← ترحيب + القائمة الرئيسية مباشرة
        (بلا شاشة لغة)."""
        from modules.users.handlers.user import cmd_start

        msg = _FakeMessage("/start")
        state = make_state()
        await cmd_start(msg, state, user=_user("ar"), is_new_user=False)

        assert msg.sent, "لا رسالة إطلاقاً"
        text, kb = msg.sent[0]
        # ترحيب القائمة لا شاشة اللغة:
        assert "أهلاً بك" in text
        assert "اختيار اللغة" not in text
        # كيبورد القائمة الرئيسية (زر المتجر/السلة) لا كيبورد اللغة:
        assert kb is not None

    async def test_new_user_still_sees_language_selection(self):
        """انحدار: المستخدم الجديد الأول يظل يرى شاشة اللغة."""
        from modules.users.handlers.user import cmd_start

        msg = _FakeMessage("/start")
        state = make_state()
        await cmd_start(msg, state, user=_user(None), is_new_user=True)

        assert msg.sent
        text, kb = msg.sent[0]
        assert "اختيار اللغة" in text or "choose your language" in text

    async def test_unset_language_user_sees_selection(self):
        """غير المضبوط (قيمة فارغة/غير صالحة) ← شاشة اللغة (لا قائمة)."""
        from modules.users.handlers.user import cmd_start

        msg = _FakeMessage("/start")
        state = make_state()
        await cmd_start(msg, state, user=_user(""), is_new_user=False)
        assert msg.sent
        assert "اختيار اللغة" in msg.sent[0][0] or \
            "choose your language" in msg.sent[0][0]


# ═════════════════════════════════════════════════════════════════════════════
# معيار 2 — الطبقة الميتة زالت
# ═════════════════════════════════════════════════════════════════════════════

class TestDeadKeyboardLayerGone:

    def test_no_definitions_and_no_callers(self):
        from pathlib import Path

        root = Path(__file__).resolve().parent.parent
        kb_src = (root / "utils/keyboards.py").read_text(encoding="utf-8")
        assert "def get_main_menu" not in kb_src
        assert "def get_cart_keyboard" not in kb_src

        # لا مستدعين في أي ملف كود (الاختبارات والوثائق مستثناة):
        offenders = []
        for path in root.rglob("*.py"):
            rel = str(path.relative_to(root))
            # [NAV-CAT v3.0] "repo/" نسخة أساس مجمّدة لأداة الجلسة (ليست
            # شجرة حية — مستدعوها لا يُحسبون على الكود الحي).
            if rel.startswith(("tests/", "docs/", "repo/")) \
                    or ".venv" in rel:
                continue
            src = path.read_text(encoding="utf-8")
            if "get_main_menu(" in src or "get_cart_keyboard(" in src:
                offenders.append(rel)
        assert not offenders, f"مستدعون أحياء بعد الحذف: {offenders}"


# ═════════════════════════════════════════════════════════════════════════════
# معيار 3 — نص شاشة المتجر
# ═════════════════════════════════════════════════════════════════════════════

class TestStoreScreenText:

    async def test_store_screen_uses_categories_available(self):
        """معيار القبول 3: نص القائمة (categories_available) لا نص الزر."""
        from modules.users.handlers.user import show_store
        from utils.translations import get_text

        async with db_manager.get_session() as session:
            session.add(Category(name="قسم متاح", is_active=True))
            await session.commit()

        msg = _FakeMessage("🛍 المتجر")
        # [NAV-CAT v3.0 / P0-0.11] توقيع show_store يقبل state وينظف FSM
        # قبل العرض (نظير navigation.py حُذف — هذا المعالج المصدر الوحيد).
        await show_store(msg, make_state(), _user("ar"))
        assert msg.sent
        text, _kb = msg.sent[0]
        expected = get_text("categories_available", "ar")
        assert expected.split("\n")[0] in text, (
            f"نص الشاشة ليس نص القائمة: {text!r}")
        assert text.strip() != "🛍 المتجر", "ما زال نص الزر يُرسل كعنوان"

    async def test_empty_categories_message(self):
        from modules.users.handlers.user import show_store

        msg = _FakeMessage("🛍 المتجر")
        # [NAV-CAT v3.0 / P0-0.11] نفس تحديث التوقيع أعلاه.
        await show_store(msg, make_state(), _user("ar"))
        assert msg.sent
        assert "لا توجد أقسام" in msg.sent[0][0]


# ═════════════════════════════════════════════════════════════════════════════
# M-02 — الحارس الأخير للكولباكات اليتيمة
# ═════════════════════════════════════════════════════════════════════════════

class TestFallbackHandler:

    async def test_orphan_callback_gets_expiry_toast(self):
        from handlers.fallback_buttons import handle_orphan_callback
        from utils.translations import get_text

        cb = _FakeCallback("confirm_final_purchase")  # زر رحلة قديم بلا حالة
        await handle_orphan_callback(cb, _user("ar"))
        assert cb.answered
        assert cb.answered[0] == get_text("operation_expired_retry", "ar")

    async def test_english_user_gets_english_toast(self):
        from handlers.fallback_buttons import handle_orphan_callback
        from utils.translations import get_text

        cb = _FakeCallback("skip_coupon")
        await handle_orphan_callback(cb, _user("en"))
        assert cb.answered[0] == get_text("operation_expired_retry", "en")

    def test_fallback_registered_after_legacy_router(self):
        """الترتيب الحرفي: الحارس الأخير بعد كل الراوترات (وبعد
        legacy_buttons) — وإلا ابتلع كولباكات مسجلة."""
        from pathlib import Path
        import re

        root = Path(__file__).resolve().parent.parent
        src = (root / "main.py").read_text(encoding="utf-8")
        legacy_pos = src.index("dp.include_router(legacy_router)")
        fallback_pos = src.index("dp.include_router(fallback_router)")
        assert fallback_pos > legacy_pos, (
            "الحارس الأخير يجب أن يُسجَّل بعد legacy_router")
        # وهو آخر include_router في الملف:
        all_includes = [m.start() for m in
                        re.finditer(r"dp\.include_router\(", src)]
        assert fallback_pos == all_includes[-1], (
            "الحارس الأخير ليس آخر راوتر مسجل")


# ═════════════════════════════════════════════════════════════════════════════
# M-04 — إيداع: NaN/Infinity + معدل الطلبات
# ═════════════════════════════════════════════════════════════════════════════

class TestDepositNaNAndRate:

    async def test_nan_amount_rejected(self):
        """NaN يجتاز كل المقارنات (فخ V2-10) — يُرفض صراحة."""
        from modules.wallet.handlers.wallet import deposit_step3

        msg = _FakeMessage("NaN")
        state = make_state()
        await state.set_state(_DepositState("waiting_for_amount"))
        await deposit_step3(msg, state, _user("ar"))
        assert msg.sent, "NaN مر بصمت"
        assert "غير صالح" in msg.sent[0][0] or "صحيح" in msg.sent[0][0]

    async def test_infinity_amount_rejected(self):
        from modules.wallet.handlers.wallet import deposit_step3

        msg = _FakeMessage("Infinity")
        state = make_state()
        await state.set_state(_DepositState("waiting_for_amount"))
        await deposit_step3(msg, state, _user("ar"))
        assert msg.sent

    async def test_deposit_rate_limit_one_per_minute(self, monkeypatch):
        """الضغط المزدوج على إرسال الإيصال ← الطلب الثاني مرفوض بدقيقة."""
        from modules.wallet.handlers import wallet as wallet_mod

        class _FakeRedis:
            def __init__(self):
                self.store = {}

            async def set(self, key, value, nx=False, ex=None):
                if nx and key in self.store:
                    return None
                self.store[key] = value
                return "OK"

            async def delete(self, key):
                return self.store.pop(key, None) and 1 or 0

            async def ping(self):
                return True

        fake_redis = _FakeRedis()
        monkeypatch.setattr(
            "utils.idempotency.get_idempotency_redis",
            lambda: fake_redis)

        # طلب أول يمر:
        ok1 = await self._submit_deposit(wallet_mod)
        assert ok1 is True
        # الثاني خلال الدقيقة ← مرفوض برسالة المعدل:
        ok2 = await self._submit_deposit(wallet_mod)
        assert ok2 == "rate_limited"

    async def _submit_deposit(self, wallet_mod):
        """محاكاة إرسال إيصال (deposit_step4) — يعيد True أو 'rate_limited'."""
        from database.constants import DepositStatus

        # تجهيز إيداع وهمي في الخدمة لتجاوز الإنشاء:
        created = []

        async def fake_create(**kw):
            dep = SimpleNamespace(id=len(created) + 1,
                                  status=DepositStatus.PENDING)
            created.append(dep)
            return dep

        async def fake_update(deposit_id, message_id):
            return None

        wallet_mod.wallet_service.create_deposit_request = fake_create
        wallet_mod.wallet_service.update_deposit_admin_msg = fake_update

        photo = SimpleNamespace(
            file_id="photo1",
            file_size=100,
        )
        msg = _FakeMessage(photo=[photo])
        state = make_state()
        await state.set_data({"amount_usd": "10.00",
                              "method_name": "طريقة"})
        # LOG_CHANNEL_ID محايد في بيئة الاختبار (0).
        await wallet_mod.deposit_step4(msg, state, _user("ar"),
                                        SimpleNamespace())
        if any("دقيقة" in (t or "") for t, _ in msg.sent):
            return "rate_limited"
        return len(created) == 1


class _DepositState:
    """محاكي حالة للاختبار المباشر (الفلاتر تتجاوز في الاستدعاء المباشر)."""

    def __init__(self, name):
        self.name = name


# ═════════════════════════════════════════════════════════════════════════════
# M-05 — حالة «المبلغ النهائي» للأدمن
# ═════════════════════════════════════════════════════════════════════════════

class TestAdminFinalAmountState:

    async def test_cancel_button_exits_state(self):
        """زر الإلغاء يمسح الحالة ويعلن ذلك (كان لا مخرج إطلاقاً)."""
        from modules.wallet.handlers.wallet import (
            admin_deposit_amount_cancel)

        cb = _FakeCallback("adm_dep_cancel")
        state = make_state()
        await state.set_data({"pending_deposit_id": 5})
        await admin_deposit_amount_cancel(cb, state, _admin())
        assert cb.message.sent and "أُلغيت" in cb.message.sent[0][0]
        assert await state.get_state() is None

    async def test_prompt_has_cancel_button_and_timeout_note(self, monkeypatch):
        from modules.wallet.handlers import wallet as wallet_mod
        from database.constants import DepositStatus

        deposit = SimpleNamespace(id=9, status=DepositStatus.PENDING,
                                  amount_cents=1000)
        async def fake_get(deposit_id):
            return deposit
        monkeypatch.setattr(
            wallet_mod.wallet_service, "get_pending_deposit", fake_get)

        cb = _FakeCallback("")
        cb.message = _FakeMessage()
        cb.message.chat = SimpleNamespace(type="private")
        from utils.callback_factories import DepositAdminCallback
        cd = DepositAdminCallback(action="approve", deposit_id=9)
        state = make_state()
        await wallet_mod.admin_approve_start(cb, cd, _admin(), state)

        assert cb.message.sent
        text, kb = cb.message.sent[0]
        assert "5 دقائق" in text, "ملاحظة المهلة غائبة عن الشاشة"
        btns = [(b.text, b.callback_data)
                for row in kb.inline_keyboard for b in row]
        assert any(cd == "adm_dep_cancel" for _, cd in btns), (
            "زر الإلغاء غائب عن شاشة المبلغ النهائي")

    async def test_timeout_expires_state(self, monkeypatch):
        """رقم يصل بعد 5 دقائق من فتح الحالة ← انتهاء صريح لا تطبيق."""
        from modules.wallet.handlers import wallet as wallet_mod

        async def noop_approve(**kw):
            return False, "should not be called"

        monkeypatch.setattr(wallet_mod.wallet_service, "approve_deposit",
                            noop_approve)

        state = make_state()
        await state.set_data({
            "pending_deposit_id": 9,
            "pending_deposit_started_at": time.monotonic() - 400})
        msg = _FakeMessage("5")
        await wallet_mod.admin_approve_custom_amount(
            msg, state, _admin(), SimpleNamespace())
        assert msg.sent and "انتهت مهلة" in msg.sent[0][0]
        assert await state.get_state() is None

    async def test_non_numeric_message_rejected_politely(self, monkeypatch):
        """ملصق بدل الرقم ← رسالة مهذبة لا AttributeError."""
        from modules.wallet.handlers import wallet as wallet_mod

        state = make_state()
        await state.set_data({
            "pending_deposit_id": 9,
            "pending_deposit_started_at": time.monotonic()})
        msg = _FakeMessage(None)  # ملصق
        await wallet_mod.admin_approve_custom_amount(
            msg, state, _admin(), SimpleNamespace())
        assert msg.sent, "الملصق مر بصمت"

    async def test_nan_final_amount_rejected(self, monkeypatch):
        from modules.wallet.handlers import wallet as wallet_mod

        called = []

        async def fake_approve(**kw):
            called.append(kw)
            return True, "ok"

        monkeypatch.setattr(wallet_mod.wallet_service, "approve_deposit",
                            fake_approve)

        state = make_state()
        await state.set_data({
            "pending_deposit_id": 9,
            "pending_deposit_started_at": time.monotonic()})
        msg = _FakeMessage("NaN")
        await wallet_mod.admin_approve_custom_amount(
            msg, state, _admin(), SimpleNamespace())
        assert msg.sent and not called, (
            "NaN مر إلى الموافقة — فخ V2-10 في مسار الأدمن")

