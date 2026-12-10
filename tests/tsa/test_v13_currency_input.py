"""tests/tsa/test_v13_currency_input.py — [V13-CURRENCY-NATIVE] حرّاس العملة.

بلاغ المالك (2026-12-04): «العملات!!» — رحلة الإيداع التلقائي كانت تطلب
المبلغ بالدولار حصراً بينما:
  * سيريتيل كاش محفظته ل.س حصراً → الزبون كان يجري القسمة العكسية بنفسه
    (500 ل.س ÷ 155 = 3.2258$!) — الآن يُدخل 50000 ويحوّل البوت داخلياً.
  * شام كاش يقبل ل.س/$ (مواصفة TSA §3.3) → خطوة اختيار عملة صريحة.

العقد المالي المحفوظ حرفياً: القيد يقع على المبلغ **الفعلي** من find_tx
(verify_and_credit — لم يُمس)؛ الادعاء (amount_cents) يبقى مكافئه بالدولار
والمقارنة F-10 كما كانت. صف PENDING يسجّل الآن العملة الحقيقية للادعاء.

كذلك: [V13-FIN-SCALE] القيمة الافتراضية لسعر الصرف كانت بمقياس مغاير
عن عقد لوحة الأدمن (مخزَّن ×100) — خطأ 100× عند أي تثبيت جديد.
"""
from __future__ import annotations

from decimal import Decimal
from unittest.mock import AsyncMock

from tests.tsa.test_v8_journey_fix import (
    FakeCb,
    FakeMsg,
    FakeState,
    make_customer,
    set_kv,
)


# ── 1: سيريتيل — الشاشة تطلب ل.س وتثبّت عملة الرحلة ──────────────────────

async def test_v13_1_syriatel_intro_asks_syp_and_sets_currency(monkeypatch):
    """[V13] شاشة سيريتيل: العملة معلنة بعملة الزبون (ل.س) + tsa_currency=SYP.

    [V21-NOVA — تحديث التوقع بإسناد قرار المالك 2026-12-09 («هكذا يجب أن
    يكون عنا السيريتيل كاش» بلقطة بوت نوفا المنافس)، لا تمرير فشل]: لا
    طلب مبلغ نصي بعد اليوم — العملة تُعلن بسطر السعر («1 دولار = X ليرة
    سورية») وسطر الحد الأدنى بالليرة، وتبقى tsa_currency=SYP (محفظة
    سيريتيل ل.س حصراً — عقد V13 نفسه) والحالة تقفز لخطوة الرقم."""
    from modules.wallet.handlers import deposit_auto
    from modules.wallet.handlers.states import DepositState
    await set_kv(monkeypatch, {
        "tsa_syriatel_gsm": "0992601782",
        "tsa_syriatel_cash_code": "00293687",
        "dollar_rate": "1250000"})
    cb = FakeCb("depmethod:5")
    st = FakeState()

    class Method:
        id, name, code = 5, "سيريتيل كاش", "syriatel_cash"

    await deposit_auto.show_auto_intro(
        "tsa_syriatel", Method(), cb, st, make_customer())
    text = cb.message.edit_text.await_args.args[0]
    # العملة معلنة بسطر السعر وبسطر الحد الأدنى (نمط نوفا)
    assert "1 دولار = 12,500 ليرة سورية" in text
    assert "الحد الأدنى للإرسال: 0.10 دولار = 1,250.00 ل.س" in text
    assert "تحقق من الدفعة" in text                 # توجيه زر نوفا
    assert "00293687" in text                    # الكود يظهر (خصوصية V8)
    assert "0992601782" not in text              # الرقم محجوب دوماً
    assert st.data["tsa_currency"] == "SYP"     # العملة مثبتة في الرحلة
    assert st.data["fx_rate_pinned"] == "12500" # السعر المثبّت (V21)
    # [V21-NOVA] لا خطوة مبلغ — القفز لخطوة الرقم مباشرة
    assert st.states == [DepositState.waiting_for_tx_id]


# ── 2: مبلغ ل.س → تحويل داخلي + صدى بالمكافئ + صف PENDING بعملته ────────

async def test_v13_2_syp_amount_converted_and_echoed(monkeypatch):
    """«50000» بسعر 12500 ل.س/$ → مكافئ 4.00$ — الصدى «50,000 ل.س (≈ 4.00$)»
    والصف PENDING يسجّل currency=ل.س + النص الخام (شفافية القناة)."""
    from modules.wallet.handlers import deposit_auto
    from modules.wallet.handlers.states import DepositState
    from database.manager import db_manager
    await set_kv(monkeypatch, {"min_deposit": "100", "dollar_rate": "1250000"})
    user = make_customer(951)
    async with db_manager.get_session() as s:
        s.add(user)
        await s.commit()
    st = FakeState({"tsa_path": "auto", "tsa_provider": "tsa_syriatel",
                    "method_name": "سيريتيل كاش", "tsa_currency": "SYP",
                    "tsa_nf_attempt": 0})
    msg = FakeMsg("50000")
    await deposit_auto.tsa_auto_amount_step(msg, st, user)
    answered = " ".join(str(a) for a in msg.answer.await_args_list)
    assert "50,000 ل.س" in answered             # صدى المبلغ بعملة الزبون
    assert "4.00$" in answered                  # + المكافئ بالدولار
    assert "أولاً" not in answered               # حارس رقم العملة لا يُطبق على ل.س
    assert st.states == [DepositState.waiting_for_tx_id]
    assert st.data["amount_usd"] == "4"          # المكافئ بالسنتات: 400
    assert st.data["amount_syp"] == "50000.00"
    dep = await db_manager.get_or_create_auto_deposit(
        user_id=user.telegram_id, provider="tsa_syriatel",
        amount_cents=400, method_name="سيريتيل كاش",
        currency="SYP", raw_amount_text="50000.00")
    assert dep.amount_cents == 400
    assert dep.currency == "SYP"                 # العملة الحقيقية للادعاء
    assert dep.raw_amount_text == "50000.00"


# ── 3: الحدود (الأدنى/الأقصى) معروضة بالليرة ─────────────────────────────

async def test_v13_3_syp_min_and_max_bounds(monkeypatch):
    """«5000 ل.س» → 40 سنتاً < الحد الأدنى → رسالة الأدنى **بالليرة**
    («12,500 ل.س») · بسعر 155 (مثال المالك الحرفي) مبلغ 2,000,000 ل.س
    (7 خانات — دون عتبة الحارس) فوق السقف → رسالة الأقصى (1,550,000 ل.س).

    [V15-MIN-AUTO] الحد الأدنى التلقائي صار منفصلاً (``tsa_min_auto_cents``)
    عن ``min_deposit`` اليدوي — يُضبط هنا صراحة إلى 100 سنت فيستقيم مقياس
    الرسالة (12,500 ل.س) كما كان؛ الانفصال نفسه يحرسه test_v15_ux_traps."""
    from modules.wallet.handlers import deposit_auto
    await set_kv(monkeypatch, {"min_deposit": "100", "dollar_rate": "1250000",
                               "tsa_min_auto_cents": "100"})
    st = FakeState({"tsa_path": "auto", "tsa_provider": "tsa_syriatel",
                    "tsa_currency": "SYP"})
    msg = FakeMsg("5000")
    await deposit_auto.tsa_auto_amount_step(msg, st, make_customer())
    answered = " ".join(str(a) for a in msg.answer.await_args_list)
    assert "الحد الأدنى" in answered
    assert "12,500" in answered                 # 100 سنت × 125 ل.س/سنت
    assert st.states == []                       # بقينا في خطوة المبلغ

    # [مثال المالك الحرفي: 155 ل.س/$] — السقف 1,550,000 ل.س (7 خانات)
    await set_kv(monkeypatch, {"min_deposit": "100", "dollar_rate": "15500",
                               "tsa_min_auto_cents": "100"})
    st2 = FakeState({"tsa_path": "auto", "tsa_provider": "tsa_syriatel",
                     "tsa_currency": "SYP"})
    msg2 = FakeMsg("2000000")                   # ≈ 12,903$ > 10,000$
    await deposit_auto.tsa_auto_amount_step(msg2, st2, make_customer())
    answered2 = " ".join(str(a) for a in msg2.answer.await_args_list)
    assert "الحد الأقصى" in answered2
    assert "1,550,000" in answered2             # 10000$ × 155 ل.س/$
    # [V18.1/A-6] تلميح الحارس حُذف من رسالة السقف (تقليم عام F5-4 —
    # تلميح واحد في الرحلة لا في كل شاشة)


# ── 4: تحليل الإدخال البشري المتسامح (وحدة نقية) ──────────────────────────

def test_v13_4_syp_input_tolerance():
    """فواصل آلاف (50,000 و 50.000) وأرقام هندية وألفاظ — والعلمي مرفوض."""
    from modules.wallet.handlers.deposit_auto import _parse_syp_amount
    assert _parse_syp_amount("50000") == Decimal("50000")
    assert _parse_syp_amount("50,000") == Decimal("50000")
    assert _parse_syp_amount("50.000") == Decimal("50000")   # فاصل آلاف لا 50
    assert _parse_syp_amount("٥٠٠٠٠") == Decimal("50000")    # أرقام هندية
    assert _parse_syp_amount("50000 ليرة سورية") == Decimal("50000")
    assert _parse_syp_amount("50000 ل.س") == Decimal("50000")
    assert _parse_syp_amount("50.5") == Decimal("50.5")      # كسر حقيقي يبقى
    assert _parse_syp_amount("1e5") is None                  # علمي مرفوض
    assert _parse_syp_amount("abc") is None
    assert _parse_syp_amount("") is None
    assert _parse_syp_amount(None) is None


# ── 5: مبلغ ل.س بـ8 خانات مشروع — حارس رقم العملة لا يصطاده ───────────────

async def test_v13_5_eight_digit_syp_amount_is_legitimate(monkeypatch):
    """«15000000» (15 مليون ل.س ≈ 1200$) مبلغ مشروع — الحارس (8 خانات+)
    الذي صُمم لمسار الدولار لا يمنعه (جذر بلاغ V8 لا يعود معطلاً لل.س)."""
    from modules.wallet.handlers import deposit_auto
    from modules.wallet.handlers.states import DepositState
    from database.manager import db_manager
    await set_kv(monkeypatch, {"min_deposit": "100", "dollar_rate": "1250000"})
    user = make_customer(953)
    async with db_manager.get_session() as s:
        s.add(user)
        await s.commit()
    st = FakeState({"tsa_path": "auto", "tsa_provider": "tsa_syriatel",
                    "method_name": "سيريتيل كاش", "tsa_currency": "SYP"})
    msg = FakeMsg("15000000")
    await deposit_auto.tsa_auto_amount_step(msg, st, user)
    answered = " ".join(str(a) for a in msg.answer.await_args_list)
    assert "15,000,000 ل.س" in answered
    assert "1200.00$" in answered              # 15M ل.س × 100 / 12500
    assert st.states == [DepositState.waiting_for_tx_id]


# ── 6: شام — شاشة اختيار العملة بذرّين ───────────────────────────────────

async def test_v13_6_sham_intro_shows_currency_choice(monkeypatch):
    """شاشة شام: الحساب + دعوة اختيار العملة بزرّين (ل.س/$) + الإبحار."""
    from modules.wallet.handlers import deposit_auto
    from modules.wallet.handlers.states import DepositState
    await set_kv(monkeypatch, {
        "tsa_sham_address": "0xShamAddr",
        "dollar_rate": "1250000"})
    cb = FakeCb("depmethod:6")
    st = FakeState()

    class Method:
        id, name, code = 6, "شام كاش", "sham_cash"

    await deposit_auto.show_auto_intro(
        "tsa_sham", Method(), cb, st, make_customer())
    text = cb.message.edit_text.await_args.args[0]
    assert "0xShamAddr" in text
    assert "عملة التحويل" in text
    # [V18.1/A-6] صياغة مضغوطة: «يُقبل ل.س و$» (≤4 أسطر — عقد النصوص)
    assert "يُقبل ل.س و$" in text               # شام يقبل العملتين
    kb = cb.message.edit_text.await_args.kwargs["reply_markup"]
    cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
    assert "tsa_curr_syp" in cbs and "tsa_curr_usd" in cbs
    assert "wallet:deposit" in cbs and "wallet:main" in cbs
    assert st.states == [DepositState.waiting_for_currency]
    assert st.data["tsa_currency"] is None        # لم تُختر عملة بعد


# ── 7: زرّا العملة يثبتان العملة ويفتحان شاشة المبلغ ──────────────────────

async def test_v13_7_currency_buttons_set_currency(monkeypatch):
    """tsa_curr_syp → tsa_currency=SYP + شاشة المبلغ بالليرة · زر عابر بلا
    سياق شام يُجاب بلطف ولا يفتح شاشة غامضة."""
    from modules.wallet.handlers import deposit_auto
    from modules.wallet.handlers.states import DepositState
    await set_kv(monkeypatch, {"dollar_rate": "1250000"})
    st = FakeState({"tsa_path": "auto", "tsa_provider": "tsa_sham",
                    "method_name": "شام كاش"})
    cb = FakeCb("tsa_curr_syp")
    await deposit_auto.tsa_currency_chosen(cb, st, make_customer())
    text = cb.message.edit_text.await_args.args[0]
    # [V18.1/A-6] الصياغة الجديدة: «الليرة السورية» في العنوان و«بالليرة»
    # في السطر — نفس المعنى بعقد ≤4 أسطر
    assert "الليرة السورية" in text and "بالليرة" in text  # tsa_dep_amount_prompt_syp
    assert st.data["tsa_currency"] == "SYP"
    assert st.states == [DepositState.waiting_for_amount]

    st2 = FakeState({"tsa_path": "auto", "tsa_provider": "tsa_sham",
                     "method_name": "شام كاش"})
    cb2 = FakeCb("tsa_curr_usd")
    await deposit_auto.tsa_currency_chosen(cb2, st2, make_customer())
    text2 = cb2.message.edit_text.await_args.args[0]
    assert "بالدولار" in text2                    # tsa_dep_amount_prompt_usd
    assert st2.data["tsa_currency"] == "USD"

    # زر عابر من رحلة انتهت (سياق سيريتيل لا شام) → إجابة لطيفة بلا شاشة
    st3 = FakeState({"tsa_path": "auto", "tsa_provider": "tsa_syriatel"})
    cb3 = FakeCb("tsa_curr_usd")
    await deposit_auto.tsa_currency_chosen(cb3, st3, make_customer())
    assert cb3.message.edit_text.await_args_list == []
    assert cb3.answered                       # تُوهب إجابة لا تجاهلاً صامتاً


# ── 8: نص في خطوة العملة → إرشاد بإعادة عرض الزرّين ──────────────────────

async def test_v13_8_currency_text_fallback():
    """«20 دولار» مكتوبة مكان الضغط → تلميح + زرّا العملة (لا صمت)."""
    from modules.wallet.handlers import deposit_auto
    msg = FakeMsg("20 دولار")
    await deposit_auto.tsa_currency_text_fallback(msg, FakeState(), make_customer())
    answered = " ".join(str(a) for a in msg.answer.await_args_list)
    assert "عملة التحويل" in answered
    kb = msg.answer.await_args.kwargs["reply_markup"]
    cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
    assert "tsa_curr_syp" in cbs and "tsa_curr_usd" in cbs


# ── 9: شام بعد اختيار الدولار → مسار الدولار كاملاً ──────────────────────

async def test_v13_9_sham_usd_amount_flow(monkeypatch):
    """شام/$: «20» → صدى «20.00$» + صف PENDING بعملة USD كما كان."""
    from modules.wallet.handlers import deposit_auto
    from modules.wallet.handlers.states import DepositState
    from database.manager import db_manager
    await set_kv(monkeypatch, {"min_deposit": "100", "dollar_rate": "1250000"})
    user = make_customer(961)
    async with db_manager.get_session() as s:
        s.add(user)
        await s.commit()
    st = FakeState({"tsa_path": "auto", "tsa_provider": "tsa_sham",
                    "method_name": "شام كاش", "tsa_currency": "USD"})
    msg = FakeMsg("20")
    await deposit_auto.tsa_auto_amount_step(msg, st, user)
    answered = " ".join(str(a) for a in msg.answer.await_args_list)
    assert "20.00$" in answered
    assert st.states == [DepositState.waiting_for_tx_id]
    dep = await db_manager.get_or_create_auto_deposit(
        user_id=user.telegram_id, provider="tsa_sham",
        amount_cents=2000, method_name="شام كاش",
        currency="USD", raw_amount_text="20.00")
    assert dep.currency == "USD"


# ── 10: توافق قديم — رحلة V12 جارية بلا tsa_currency → دولار ─────────────

async def test_v13_10_legacy_journey_defaults_to_usd(monkeypatch):
    """رحلة بدأت قبل الترقية (بلا tsa_currency في FSM) → تُعامل دولاراً
    كما كان — الترقية لا تكسر رحلة زبون جارية."""
    from modules.wallet.handlers import deposit_auto
    from modules.wallet.handlers.states import DepositState
    from database.manager import db_manager
    await set_kv(monkeypatch, {"min_deposit": "100", "dollar_rate": "1250000"})
    user = make_customer(963)
    async with db_manager.get_session() as s:
        s.add(user)
        await s.commit()
    st = FakeState({"tsa_path": "auto", "tsa_provider": "tsa_sham",
                    "method_name": "شام كاش"})    # بلا tsa_currency (قيدي V12)
    msg = FakeMsg("20")
    await deposit_auto.tsa_auto_amount_step(msg, st, user)
    answered = " ".join(str(a) for a in msg.answer.await_args_list)
    assert "20.00$" in answered
    assert st.states == [DepositState.waiting_for_tx_id]


# ── 11: خطوة رقم العملية تمزج عملة الادعاء الحقيقية في الصف ──────────────

async def test_v13_11_tx_step_passes_claim_currency(monkeypatch):
    """رقم العملية بعد رحلة ل.س → الصف يُحدَّث بـ currency=ل.س +
    raw_amount_text=النص الخام (لا «USD» مقنّعة) — والتحقق كما كان."""
    from modules.wallet.handlers import deposit_auto
    from services import deposit_auto_service
    from database.manager import db_manager
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false",
                               "dollar_rate": "1250000"})
    user = make_customer(971)
    async with db_manager.get_session() as s:
        s.add(user)
        await s.commit()
    st = FakeState({"tsa_path": "auto", "tsa_provider": "tsa_syriatel",
                    "method_name": "سيريتيل كاش", "tsa_currency": "SYP",
                    "amount_usd": "4", "amount_syp": "50000.00",
                    "tsa_nf_attempt": 0, "tsa_gsm": "0992601782"})

    async def fake_verify(deposit, tx_id, user, bot=None, attempt=1,
                          gsm=None, client=None):
        assert gsm == "0992601782"              # حساب التناوب كما كان (V8)
        return deposit_auto_service.AutoVerifyResult(
            outcome="COMPLETED", deposit_id=deposit.id, final_cents=400,
            currency="SYP", tx_id=tx_id, mismatch=False, claimed_cents=400)

    monkeypatch.setattr(deposit_auto_service, "verify_and_credit", fake_verify)
    msg = FakeMsg("288100001")
    bot = AsyncMock()
    await deposit_auto.tsa_auto_tx_step(msg, st, user, bot=bot)
    # [V23-G1 — تحديث التوقع بإسناد بلاغ المالك «أرقامي الحقيقية كأمثلة»]:
    # كان الاختبار يمر **صدفةً** — مثال قالب البطاقة كان يحمل الرقم نفسه
    # (288100001) فتمر مطابقة النص على مجرد مثال القالب لا على الإيصال.
    # المثال صار 123456789 (لا رقم حقيقي في أي نص) — والإيصال الحقيقي
    # يصل عبر تحرير بطاقة الرحلة (bot.edit_message_text على البطاقة
    # المخزنة) أو بطاقة بديلة (msg.answer) — يُفحص المساران معاً.
    answered = " ".join(str(a) for a in msg.answer.await_args_list)
    edited = " ".join(str(a) for a in bot.edit_message_text.await_args_list)
    assert "288100001" in (answered + edited)   # الإيصال برقم العملية
    dep = await db_manager.get_or_create_auto_deposit(
        user_id=user.telegram_id, provider="tsa_syriatel",
        amount_cents=400, method_name="سيريتيل كاش",
        currency="SYP", raw_amount_text="50000.00")
    assert dep.currency == "SYP"                 # عملة الادعاء الحقيقية
    assert dep.raw_amount_text == "50000.00"
    assert dep.amount_cents == 400


# ── 12: [V13-FIN-SCALE] القيمة الافتراضية بمقياس ×100 ────────────────────

async def test_v13_12_dollar_rate_default_scale(monkeypatch):
    """بلا قيمة مخزنة → 1300000 (13000 ل.س/$ × 100) — مطابقة لعقد لوحة
    الأدمن (المُخزَّن ÷100 = ل.س/$). القيمة القديمة 13000 كانت خطأ 100×."""
    from services.settings_service import SettingsService
    await set_kv(monkeypatch, {})
    assert await SettingsService.get_dollar_rate() == 1300000


# ── 13: المكافئ المتسق مع محرك القيد (D13/C-3 نفس الصيغة) ────────────────

async def test_v13_13_claim_matches_engine_formula(monkeypatch):
    """50000 ل.س بسعر 12500 → 400 سنتاً — نفس ناتج _compute_syp_usd_cents
    (محرك القيد الفعلي) — الادعاء والمقيد بصيغة واحدة لا فرق بينهما."""
    from services.deposit_auto_service import _compute_syp_usd_cents
    await set_kv(monkeypatch, {"dollar_rate": "1250000"})
    cents, fx = await _compute_syp_usd_cents(Decimal("50000"))
    assert cents == 400 and fx == "12500"


# ── 14: حارس رقم العملة بعتبة 9 خانات حصراً (ل.س) ────────────────────────

async def test_v13_14_nine_digit_tx_number_gets_syp_guidance(monkeypatch):
    """«288100001» (9 خانات — رقم العملية الكلاسيكي) في خطوة مبلغ ل.س →
    إرشاد «أرسل المبلغ بالليرة أولاً» لا رسالة السقف (جذر بلاغ V8 محفوظ
    بلغة العملة الجديدة) — بينما 8 خانات مبلغ ل.س مشروع يمر (الاختبار 5)."""
    from modules.wallet.handlers import deposit_auto
    await set_kv(monkeypatch, {"min_deposit": "100", "dollar_rate": "1250000"})
    st = FakeState({"tsa_path": "auto", "tsa_provider": "tsa_syriatel",
                    "tsa_currency": "SYP"})
    msg = FakeMsg("288100001")
    await deposit_auto.tsa_auto_amount_step(msg, st, make_customer())
    answered = " ".join(str(a) for a in msg.answer.await_args_list)
    assert "المبلغ بالليرة السورية أولاً" in answered   # tsa_dep_amount_first_syp
    assert "الحد الأقصى" not in answered              # لا رسالة سقف مضللة
    assert st.states == []                            # بقينا في خطوة المبلغ
