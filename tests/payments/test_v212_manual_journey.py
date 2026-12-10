"""tests/payments/test_v212_manual_journey.py — [V21.2/HOTFIX] حارس رحلة
إضافة/تحرير الطريقة اليدوية **على مستوى التوجيه الحقيقي**.

جذر بلاغ الميدان ×4 (لقطة شاشة 2026-12-09):
  1. «إتمام أي طريقة دفع يدوية يظهر: انتهت صلاحية هذه العملية (فُقدت
     بياناتها)» — خطوة الإنجليزية كانت تُعيد استخدام حالة التحرير
     (waiting_for_edit_details) فيبتلعها معالج التحرير في الراوتر الأب
     (معالجات الأب تُفحص قبل الأبناء في aiogram) فيقتل الرحلة.
  2. «إذا أرسلت ستارت يعتبرها اسم طريقة الشحن» — لا مخرج أوامر داخل
     خطوات FSM: /start كان يدخل كاسم طريقة حرفياً.
  3. «عند اختيار طريقة دفع يدوية لا يوجد زر رجوع» — مطالب الإضافة بلا
     أزرار إطلاقاً.
  4. «لا يمكنني تعديل طريقة دفع يدوية أو حذفها بعد إضافتها» — نتيجة
     التراكب أعلاه + مطالب التحرير بلا زر رجوع.

الفرق عن كل حراس payments القائمة: هنا **Dispatcher حقيقي + راوتر
payments الحقيقي بشجرته** (payments → payments_code/payments_manual/
payments_auto) وذاكرة FSM حقيقية — فالتظليل بين الأب والابن، الذي لا
تراه الحراس التي تستدعي المعالجات مباشرة، يُلتقط هنا فعلياً.
"""
from __future__ import annotations

import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram import Bot
from aiogram.types import (
    CallbackQuery,
    Chat,
    Message,
    Update,
    User as TgUser,
)
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.fsm.storage.base import StorageKey
from aiogram.dispatcher.dispatcher import Dispatcher

from database.constants import UserRole
from database.models import User

# ── سجل مركزي لكل ما يُرسَّل/يُحرَّر خلال الاختبار ─────────────────────────
# التقاط على مستوى **جلسة البوت** (طبقة طلبات API الحقيقية): الرسائل
# والكولباكات كائنات aiogram حقيقية تمر الفلاتر والفهرسة، والاستجابات
# (answer/edit_text/answer-toast) تُسجَّل كائنات Method فعلية (SendMessage/
# EditMessageText/AnswerCallbackQuery) بلا أي شبكة.
REQUESTS: list = []   # كل طلب API صادر خلال الاختبار


class RecordingSession:
    """جلسة بديلة تسجل كل طلب — نفس عقد BaseSession.__call__."""

    async def __call__(self, bot, method, timeout=None):  # noqa: ANN001
        REQUESTS.append(method)
        return MagicMock()

    async def close(self):
        return None


_NOW = datetime.datetime(2026, 12, 9, 12, 0, 0)
_TG_USER = TgUser(id=991, is_bot=False, first_name="adm")
_BOT_TOKEN = "123456:TEST"
_KEY = StorageKey(bot_id=123456, chat_id=1, user_id=991)

_SEQ = [0]


def _make_message(text: str | None = None) -> Message:
    _SEQ[0] += 1
    return Message(
        message_id=_SEQ[0], date=_NOW,
        chat=Chat(id=1, type="private"),
        from_user=_TG_USER, text=text)


def _make_callback(data: str, message: Message) -> CallbackQuery:
    return CallbackQuery(
        id=str(_SEQ[0] + 1000), from_user=_TG_USER,
        chat_instance="1", data=data, message=message)


def _msg_update(text: str) -> Update:
    _SEQ[0] += 1
    return Update(update_id=_SEQ[0], message=_make_message(text))


def _cb_update(data: str, message: Message | None = None) -> Update:
    _SEQ[0] += 1
    return Update(update_id=_SEQ[0],
                  callback_query=_make_callback(data, message or _make_message()))


class _FakeState:
    """حالة FSM خفيفة لاستدعاء المعالجات مباشرة (نمط _State القائم)."""

    def __init__(self, data=None, state=None):
        self.data = dict(data or {})
        self.state = state

    async def get_data(self):
        return dict(self.data)

    async def update_data(self, **kw):
        self.data.update(kw)

    async def get_state(self):
        return self.state.state if hasattr(self.state, "state") else self.state

    async def set_state(self, st):
        self.state = st

    async def clear(self):
        self.data = {}


def _agg_cb(data: str):
    """كولباك بمواصفات CallbackQuery — بوابة isinstance تقبله (نمط قائم)."""
    cb = MagicMock(spec=CallbackQuery)
    cb.data = data
    cb.answer = AsyncMock()
    cb.message = MagicMock()
    cb.message.edit_text = AsyncMock()
    return cb


def _admin() -> User:
    return User(telegram_id=991, username="adm", language="ar",
                role=UserRole.SUPER_ADMIN, balance=0)


def _method(mid, name, code, active=True):
    return SimpleNamespace(id=mid, name=name, code=code, is_active=active,
                           description_ar="وصف عربي", description_en="EN desc")


@pytest.fixture
async def payment_env(monkeypatch):
    """بيئة معزولة: صلاحيات مفتوحة + مستودع طرق مُحاكى + جاهزية تلقائية
    ثابتة (لا DB ولا KV حقيقي) + مستخدم أدمن في بيانات العمل."""
    REQUESTS.clear()
    dp = await _get_dp()
    await dp.storage.set_state(_KEY, None)
    await dp.storage.set_data(_KEY, {})
    admin = _admin()

    from services.permission_service import permission_service
    monkeypatch.setattr(permission_service, "has_permission",
                        lambda *a, **k: True)

    from services.payment_service import payment_service
    add_mock = AsyncMock(return_value=True)
    monkeypatch.setattr(payment_service, "add_payment_method", add_mock)
    monkeypatch.setattr(
        payment_service, "get_all_payment_methods",
        AsyncMock(return_value=[_method(7, "حوالة يدوية", None)]))
    monkeypatch.setattr(
        payment_service, "get_payment_method_by_id",
        AsyncMock(return_value=_method(7, "حوالة يدوية", None)))

    import handlers.payments_auto as payments_auto_mod
    monkeypatch.setattr(payments_auto_mod, "_auto_status",
                        AsyncMock(return_value="جاهز"))

    yield {"admin": admin, "add_mock": add_mock}


_DP: "Dispatcher | None" = None


async def _get_dp() -> Dispatcher:
    """الموجّه الحقيقي بشجرة payments كاملة — نفس ما يوصله main.py.

    مُخزَّن على مستوى الوحدة: راوتر payments مُفرد لا يُرفق بأكثر من
    موجّه واحد في العملية، فالتصفير بين الاختبارات عبر ذاكرة FSM
    (set_state/set_data للمفتاح الثابت) لا عبر إرفاق جديد."""
    global _DP
    if _DP is None:
        from handlers import payments as payments_mod
        # عرف العزل القائم (نفس tests/tsa/test_v15_ux_traps.py وحارس
        # التوصيل): الراوتر مفرد لا يُرفق بأكثر من أب — لو كان معلقاً على
        # dispatcher اختبار سابق نفكّه قبل الإلحاق (لو كان أبوه راوتراً
        # مشروعياً تركنا الاستثناء ينفجر — تسجيل مزدوج حقيقي).
        parent = payments_mod.router.parent_router
        if parent is not None and isinstance(parent, Dispatcher):
            payments_mod.router._parent_router = None  # noqa: SLF001
        _DP = Dispatcher(storage=MemoryStorage())
        _DP.include_router(payments_mod.router)
        _DP["user"] = _admin()
    return _DP


async def _feed_all(updates):
    """تغذية الموجّه الواحد بتحديثات الاختبار (رسائل/كولباكات حقيقية)."""
    dp = await _get_dp()
    bot = Bot(token=_BOT_TOKEN, session=RecordingSession())
    for upd in updates:
        await dp.feed_update(bot, upd)
    await bot.session.close()
    return dp


def _texts_of(cls) -> list:
    """نصوص كل طلبات النوع المعطى (SendMessage/EditMessageText/...)."""
    from aiogram.methods import SendMessage, EditMessageText
    _ = (SendMessage, EditMessageText)
    return [m.text for m in REQUESTS
            if type(m).__name__ == cls.__name__]


def _all_texts() -> list:
    from aiogram.methods import SendMessage, EditMessageText
    return _texts_of(SendMessage) + _texts_of(EditMessageText)


def _kb_callback_datas(update_index: int, edited: bool = True) -> list:
    """كل callback_data في كيبورد الطلب رقم update_index من نوعه."""
    from aiogram.methods import EditMessageText, SendMessage
    cls = EditMessageText if edited else SendMessage
    same = [m for m in REQUESTS if type(m).__name__ == cls.__name__]
    if update_index >= len(same):
        return []
    markup = getattr(same[update_index], "reply_markup", None)
    if markup is None:
        return []
    return [btn.callback_data
            for row in markup.inline_keyboard
            for btn in row]


# ═══ (1) الرحلة الكاملة نصاً — حارس جذر «انتهت صلاحية العملية» ═════════════

async def test_manual_add_journey_completes_via_text(payment_env):
    """الرحلة: ap_kind_manual → اسم «بيب» → عربية «بحجب» → إنجليزية «bib»
    تنتهي **بحفظ فعلي** (add_payment_method مُستدعى باسم «بيب») — لا
    «انتهت صلاحية العملية» بعد اليوم (كانت الرحلة تموت عند أول نص
    إنجليزي لأن معالج التحرير الأب يبتلع الخطوة)."""
    await _feed_all([
        _cb_update("ap_kind_manual"),
        _msg_update("بيب"),
        _msg_update("بحجب"),
        _msg_update("bib"),
    ])
    # (أ) الحفظ حصل فعلاً بالبيانات الصحيحة
    add_mock = payment_env["add_mock"]
    assert add_mock.await_count == 1
    _, kwargs = add_mock.await_args
    assert kwargs == {} or kwargs.get("code", None) is None
    args = add_mock.await_args.args
    assert args[0] == "بيب" and args[1] == "بحجب" \
        and kwargs.get("description_en") == "bib" \
        and kwargs.get("code") is None
    # (ب) رسالة النجاح ظهرت — لا رسالة انتهاء صلاحية في أي مكان
    texts = "\n".join(str(t) for t in _all_texts())
    assert "أُضيفت الطريقة اليدوية" in texts
    assert "انتهت صلاحية" not in texts
    # (ج) المطالب بالترتيب الصحيح (اليدوية الصريحة — لا «أدخل تفاصيل الدفع»
    #     القديمة التي كان يبعثها معالج الأب المظلِّل)
    assert any("اسم الطريقة اليدوية" in str(t) for t in _all_texts())
    assert any("تعليمات الدفع بالعربية" in str(t) for t in _all_texts())
    assert any("الإنجليزية" in str(t) for t in _all_texts())
    assert "أدخل تفاصيل الدفع" not in texts


async def test_manual_add_journey_step_keyboards(payment_env):
    """كل خطوة من مطالب الرحلة تحمل مخرجاً: 🔙 رجوع + ❌ إلغاء (و⏭ تخطٍّ
    على خطوة الإنجليزية) — لا مطالبة بلا أزرار بعد اليوم."""
    await _feed_all([
        _cb_update("ap_kind_manual"),
        _msg_update("بيب"),
        _msg_update("بحجب"),
    ])
    # خطوة الاسم: تحرير الرسالة الأصلية (EditMessageText #0) بأزرار رجوع/إلغاء
    assert "ap_add_back" in _kb_callback_datas(0)
    assert "ap_add_cancel" in _kb_callback_datas(0)
    # خطوة العربية: أول إرسال (SendMessage #0) — كيبورد الرجوع/الإلغاء نفسه
    assert "ap_add_back" in _kb_callback_datas(0, edited=False)
    assert "ap_add_cancel" in _kb_callback_datas(0, edited=False)
    # خطوة الإنجليزية (SendMessage #1): تخطٍّ + رجوع + إلغاء
    en_datas = _kb_callback_datas(1, edited=False)
    assert "apm_skip_en" in en_datas and "ap_add_back" in en_datas \
        and "ap_add_cancel" in en_datas


# ═══ (2) /start لا يصبح اسم طريقة — مخرج الأوامر ══════════════════════════

async def test_start_escapes_fsm_and_shows_main_menu(payment_env, monkeypatch):
    """/start أثناء خطوة الاسم = قائمة البداية الحقيقية (cmd_start) — لا
    «اسم طريقة» (بلاغ الميدان حرفياً)."""
    import modules.users.handlers.user as user_mod

    seen = {}

    async def fake_cmd_start(message, state, user=None, **kw):
        seen["text"] = message.text
        await message.answer("MAIN-MENU-STUB")
        return None

    monkeypatch.setattr(user_mod, "cmd_start", fake_cmd_start)
    await _feed_all([
        _cb_update("ap_kind_manual"),
        _msg_update("/start"),
    ])
    assert seen.get("text") == "/start"
    texts = "\n".join(str(t) for t in _all_texts())
    assert "MAIN-MENU-STUB" in texts
    # لم يُلتقط الاسم ولم تتقدم الرحلة لمطالبة العربية
    assert "تعليمات الدفع بالعربية" not in texts
    assert "أدخل تفاصيل الدفع" not in texts


async def test_other_command_cancels_and_returns_to_list(payment_env):
    """أمر آخر (مثال /wallet) أثناء الخطوة: إشعار إلغاء + الشاشة المجمّعة
    (💳 طرق الدفع) — لا التهام نصياً."""
    await _feed_all([
        _cb_update("ap_kind_manual"),
        _msg_update("/wallet"),
    ])
    texts = "\n".join(str(t) for t in _all_texts())
    assert "أُلغيت عملية طريقة الدفع" in texts      # apm_fsm_cancelled
    assert "💳 طرق الدفع" in texts                   # الشاشة المجمّعة
    assert "تعليمات الدفع بالعربية" not in texts     # الرحلة لم تتقدم


async def test_start_escape_deep_in_flow_en_step(payment_env, monkeypatch):
    """المخرج يعمل من عمق الرحلة أيضاً (خطوة الإنجليزية) — لا يصبح الأمر
    نص تعليمات إنجليزية محفوظاً."""
    import modules.users.handlers.user as user_mod
    monkeypatch.setattr(user_mod, "cmd_start",
                        AsyncMock(return_value=None))
    await _feed_all([
        _cb_update("ap_kind_manual"),
        _msg_update("بيب"),
        _msg_update("بحجب"),
        _msg_update("/start"),
    ])
    add_mock = payment_env["add_mock"]
    assert add_mock.await_count == 0   # لم يُحفظ شيء من أمر
    texts = "\n".join(str(t) for t in _all_texts())
    assert "انتهت صلاحية" not in texts


# ═══ (3) تحقق الاسم — /start وحده لا يكفي: طول غير معقول مرفوض ═══════════

async def test_name_too_long_stays_in_step(payment_env):
    """اسم 70 حرفاً: رسالة صريحة + البقاء في خطوة الاسم (لا قتل الرحلة)."""
    await _feed_all([
        _cb_update("ap_kind_manual"),
        _msg_update("ح" * 70),
    ])
    texts = "\n".join(str(t) for t in _all_texts())
    assert "أطول من 64" in texts                       # adm_paym_name_too_long
    assert "تعليمات الدفع بالعربية" not in texts       # لم تتقدم


# ═══ (4) زر 🔙 رجوع خطوة-خطوة (ap_add_back) ═══════════════════════════════

async def test_ap_add_back_from_details_to_name(payment_env):
    from handlers.payments import PaymentMethodStates
    from handlers.payments_manual import manual_add_back

    st = _FakeState({"ap_mode": "manual", "name": "بيب"},
                    PaymentMethodStates.waiting_for_details)
    cb = _agg_cb("ap_add_back")
    await manual_add_back(cb, st, payment_env["admin"])
    assert st.state == PaymentMethodStates.waiting_for_name
    edited_text = cb.message.edit_text.call_args[0][0]
    assert "اسم الطريقة اليدوية" in edited_text


async def test_ap_add_back_from_en_to_arabic(payment_env):
    from handlers.payments import PaymentMethodStates
    from handlers.payments_manual import manual_add_back

    st = _FakeState({"ap_mode": "manual", "name": "بيب",
                     "description_ar": "بحجب"},
                    PaymentMethodStates.waiting_for_en)
    cb = _agg_cb("ap_add_back")
    await manual_add_back(cb, st, payment_env["admin"])
    assert st.state == PaymentMethodStates.waiting_for_details
    edited_text = cb.message.edit_text.call_args[0][0]
    assert "تعليمات الدفع بالعربية" in edited_text


async def test_ap_add_back_from_name_returns_to_list(payment_env, monkeypatch):
    from handlers.payments import PaymentMethodStates
    import handlers.payments as payments_mod
    from handlers.payments_manual import manual_add_back

    list_mock = AsyncMock()
    monkeypatch.setattr(payments_mod, "_display_payment_methods_list",
                        list_mock)
    st = _FakeState({"ap_mode": "manual"},
                    PaymentMethodStates.waiting_for_name)
    cb = _agg_cb("ap_add_back")
    await manual_add_back(cb, st, payment_env["admin"])
    assert st.data == {}                       # الرحلة أُغلقت
    assert list_mock.await_count == 1          # وعاد للشاشة المجمّعة


# ═══ (5) مطالب التحرير بلا فخ: زر 🔙 لشاشة التحرير ════════════════════════

async def test_edit_name_prompt_has_back_button(payment_env):
    from handlers.payments import admin_edit_pay_name_prompt

    cb = _agg_cb("ap_edit_name")
    st = _FakeState({"method_id": 7}, None)
    await admin_edit_pay_name_prompt(cb, st, payment_env["admin"])
    assert cb.message.edit_text.await_count == 1
    _, kw = cb.message.edit_text.call_args
    datas = [b.callback_data for row in kw["reply_markup"].inline_keyboard
              for b in row]
    assert "ap_edit_back" in datas


async def test_ap_edit_back_rerenders_edit_screen(payment_env):
    from handlers.payments import admin_edit_pay_back

    cb = _agg_cb("ap_edit_back")
    st = _FakeState({"method_id": 7}, None)
    await admin_edit_pay_back(cb, st, payment_env["admin"])
    assert cb.message.edit_text.await_count == 1
    edited_text = cb.message.edit_text.call_args[0][0]
    assert "تعديل طريقة الدفع" in edited_text     # adm_paym_edit_title
    datas = [b.callback_data
             for row in cb.message.edit_text.call_args[1]
             ["reply_markup"].inline_keyboard
             for b in row]
    assert "ap_edit_name" in datas and "ap_edit_details" in datas


async def test_ap_edit_back_routes_to_dedicated_handler(payment_env, monkeypatch):
    """ap_edit_back يلتقطها المعالج المخصص (الرئيسي = القائمة المجمّعة عند
    فقدان الحالة) — لا معالج البادئة العامة ap_edit_ الذي يعتبرها معرفاً
    غير رقمي ويعطي «طريقة الدفع غير موجودة»."""
    from services.payment_service import payment_service
    monkeypatch.setattr(
        payment_service, "get_payment_method_by_id",
        AsyncMock(side_effect=lambda mid: _method(7, "حوالة يدوية", None)
                  if mid == 7 else None))
    # بلا method_id في الحالة: المخصص → الشاشة المجمّعة بلطف؛
    # العام → alert «غير موجودة». نثبت أن المخصص هو من رَدّ.
    await _feed_all([_cb_update("ap_edit_back")])
    texts = "\n".join(str(t) for t in _all_texts())
    assert "💳 طرق الدفع" in texts
    assert "غير موجودة" not in texts


# ═══ (6) شاشة مبلغ المسار اليدوي: زر تغيير الطريقة (رجوع لقائمة الطرق) ═══

async def test_manual_amount_screen_has_method_back_button(payment_env):
    from modules.wallet.handlers.wallet import render_manual_journey

    cb = _agg_cb("dep_method_7")
    st = _FakeState({}, None)
    method = SimpleNamespace(name="حوالة يدوية", code=None,
                              description_ar="حول على الرقم", description_en="")
    await render_manual_journey(cb, st, payment_env["admin"], method)
    assert cb.message.edit_text.await_count == 1
    kw = cb.message.edit_text.call_args[1]
    datas = [b.callback_data for row in kw["reply_markup"].inline_keyboard
             for b in row]
    assert "wallet:deposit" in datas   # 💳 تغيير الطريقة = رجوع لقائمة الطرق
    assert "wallet:main" in datas      # ❌ الإلغاء باقٍ
