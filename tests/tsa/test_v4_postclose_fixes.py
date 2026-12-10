"""tests/tsa/test_v4_postclose_fixes.py — اختبارات حارسة لجولة V4-POSTCLOSE-FIX.

**الأصل (الصنف):** F821 — أسماء غير معرّفة في مسارات معالجات لم يكن
يغطيها أي اختبار (اختبارات §13 غطت **المحرك** لا المعالج، فنجح
``test_29`` بينما كان فرع F-2 في المعالج ينهار بـ NameError):

1. ``deposit_auto.py`` فرع F-2 (OUTCOME_NOT_FOUND_FINAL): نداء
   ``_switch_to_manual_proof`` — والمعرّف الفعلي ``_switch_to_manual_photo``
   (السطر 277). عند المحاولة الثالثة الفاشلة كان المعالج ينهار بـ
   NameError ويبتلعه except العام → ``err_generic_short`` والمستخدم
   **لا يُحوَّل** أبداً لمراجعة الصورة اليدوية waiting_for_proof.
2. ``wallet.py`` المسار اليدوي في ``deposit_step2``: ``IKB()`` بلا
   استيراد بهذا الاسم (التعليق قال as IKB والاستيراد الحقيقي بلا
   alias) → NameError عند أول طريقة إيداع يدوية، والمستخدم يرى
   ``err_generic_short`` بدل شاشة إدخال المبلغ.

**الحارس:** كل اختبار يستدعي المعالج مباشرة (نمط test_wallet_history)
ويعالج الفرع المنهار حرفياً — أي عودة للصنف تفشل فوراً.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from modules.wallet.handlers import deposit_auto as da
from modules.wallet.handlers import wallet as wallet_mod
from modules.wallet.handlers.states import DepositState
from services.deposit_auto_service import (
    OUTCOME_NOT_FOUND_FINAL,
    AutoVerifyResult,
)
from utils.callback_factories import DepositMethodCallback
from utils.translations import get_text


class TxState:
    """FSMContext مزيّف يتتبع update_data/set_state — نمط test_wallet_history."""

    def __init__(self, data: dict):
        self._data = dict(data)
        self.updates: list[dict] = []
        self.states: list = []

    async def get_data(self):
        return dict(self._data)

    async def update_data(self, **kw):
        self.updates.append(kw)
        self._data.update(kw)

    async def set_state(self, st):
        self.states.append(st)

    async def clear(self):
        self._data.clear()


class TxMessage:
    """Message مزيّف: نص ثابت + answer مُتتبَّع."""

    def __init__(self, text: str):
        self.text = text
        self.answer = AsyncMock()


def _user(uid: int = 777, lang: str = "ar") -> MagicMock:
    return MagicMock(telegram_id=uid, language=lang, role="user",
                     username="guard")


async def test_01_f2_not_found_final_switches_to_manual_photo(monkeypatch):
    """[F-2 → V14-UNMIX] المحاولة الثالثة النهائية → **إغلاق الرحلة** لا
    تحويل يدوي: state.clear + رسالة الإغلاق والدعم — انظر tsa_dep_not_found_final_closed.
    (التاريخ: في V4 كان الفرع ينهار بـ NameError فحوّلناه لمراجعة الصورة؛
    بلاغ المالك 2026-12-05: «لا نعد نخلط الدفع اليدوي بالتلقائي» ألغى
    التحويل ذاته — الفشل النهائي يُغلق نظامياً بلا أي طلب يدوي للأدمن.)"""
    from database.manager import db_manager
    from services import deposit_auto_service

    async def fake_get_or_create(**kw):
        return SimpleNamespace(id=1, **kw)

    async def fake_mark(*a, **kw):
        return None

    async def fake_verify(deposit, raw, user, bot=None, attempt=1,
                          client=None, gsm=None):  # [V8] gsm حساب التناوب
        return AutoVerifyResult(
            outcome=OUTCOME_NOT_FOUND_FINAL, attempt=attempt)

    monkeypatch.setattr(db_manager, "get_or_create_auto_deposit",
                        lambda *a, **kw: fake_get_or_create(**kw))
    monkeypatch.setattr(db_manager, "mark_deposit_queue_reason", fake_mark)
    monkeypatch.setattr(deposit_auto_service, "verify_and_credit", fake_verify)

    msg = TxMessage("TX12345")
    state = TxState({"tsa_provider": "tsa_sham", "amount_usd": "10",
                     "method_name": "شام كاش", "tsa_nf_attempt": 2})
    user = _user()

    await da.tsa_auto_tx_step(msg, state, user, bot=MagicMock())

    # [V14] الرحلة أُغلقت (clear) ولم تتحول يداً لأي waiting_for_proof
    assert state.states == [], "لم تُمسح الحالة — الرحلة لم تُغلق"
    assert not state._data, "بيانات FSM لم تُمسح — الرحلة لم تُغلق"

    texts = [c.args[0] for c in msg.answer.await_args_list]
    closure = get_text("tsa_dep_not_found_final_closed", "ar",
                       id=1, tx_id="TX12345", tries=3)
    # [V20-P3/O-5 · D-1 — تحديث التوقع بإسناد بطاقة واحدة للخطأ، لا تمرير
    # فشل]: الإغلاق لم يعد رسالة مستقلة بل **سطر حالة داخل بطاقة الرحلة**
    # (صفر رسائل جديدة في خطوة الرقم — بلاغ الميدان C5) — البطاقة الختامية
    # تحمل الإغلاق محتوىً وسطر تذكير الرقم مُسقط (الرحلة أُغلقت).
    assert any(closure in t for t in texts), (
        "إغلاق الرحلة النهائية غائب عن بطاقة الرحلة — عاد التحويل اليدوي؟")
    final_cards = [t for t in texts if closure in t]
    assert "رقم العملية» من رسالة تأكيد" not in final_cards[-1], (
        "تذكير إرسال الرقم بعد الإغلاق — البطاقة الختامية تقفل الرحلة")
    assert not any(get_text("err_generic_short", "ar") == t for t in texts), (
        "err_generic_short ظهر — المعالج انهار داخلياً")
    assert not any("إيصال" in t or "wallet_send_proof" in t for t in texts), (
        "تلميح إيصال ظهر — خلط اليدوي بالتلقائي عاد؟")


async def test_02_manual_deposit_renders_amount_entry(monkeypatch):
    """المسار اليدوي (بلا كود) في deposit_step2 → شاشة إدخال المبلغ
    بلوحة الإلغاء — لا NameError لـ IKB."""
    from services.payment_service import payment_service

    manual_method = SimpleNamespace(
        id=7, name="حوالة يدوية", code=None,
        description_ar=None, description_en=None)

    async def fake_get_method(method_id):
        return manual_method

    monkeypatch.setattr(payment_service, "get_payment_method_by_id",
                        fake_get_method)

    callback = MagicMock()
    callback.message.edit_text = AsyncMock()
    callback.answer = AsyncMock()
    state = TxState({})
    user = _user(778)

    await wallet_mod.deposit_step2(
        callback, DepositMethodCallback(method_id=7), state, user)

    # قبل الإصلاح: NameError(IKB) → except → callback.answer(err_generic)
    # والمستخدم لا يرى شاشة المبلغ أبداً
    assert state.states == [DepositState.waiting_for_amount], (
        "لم تدخل حالة إدخال المبلغ — عاد صنف NameError(IKB)؟")
    callback.message.edit_text.assert_awaited_once()
    text = callback.message.edit_text.await_args.args[0]
    assert get_text("wallet_enter_amount", "ar") in text
    assert callback.message.edit_text.await_args.kwargs.get(
        "reply_markup") is not None, "لوحة زر الإلغاء غائبة"
    callback.answer.assert_awaited_once()
