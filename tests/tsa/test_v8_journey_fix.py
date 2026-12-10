"""tests/tsa/test_v8_journey_fix.py — [V8-JOURNEY-FIX] حرّاس بلاغات المالك.

البلاغات الثلاثة المعالجة هنا:
1. «أدخلت رقم عملية التحويل فرفضها البوت بأن الحد الأقصى للشحن 10000$» —
   رقم العملية كان يُقرأ مبلغاً (شاشة S-2 القديمة لم تطلب المبلغ صراحة).
2. «لا رجوع/إلغاء/إعادة محاولة سلسة عند إدخال خاطئ» — خطوة الإيصال كانت
   تتجاهل أي رسالة غير صورة صمتاً.
3. «يجب ألا يرى الزبون رقم سيريتيل الحقيقي — كود عرض فقط» — خصوصية
   التاجر عند تعدد الحسابات (حد إيداع لقصى لكل حساب لدى سيريتيل).

كل الموكابة عبر httpx.MockTransport (لا شبكة) ونمط FakeCb/Msg المعتمد.
"""
from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import httpx

from database.constants import UserRole
from database.models import User
from services.settings_service import SettingsService


async def set_kv(monkeypatch, values: dict):
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, values)


def make_admin(uid: int = 777):
    return User(telegram_id=uid, username="adm", language="ar",
                role=UserRole.SUPER_ADMIN, balance=0)


def make_customer(uid: int = 911):
    return User(telegram_id=uid, username="cust", language="ar",
                role=UserRole.USER, balance=0)


class FakeCb:
    def __init__(self, data: str):
        self.data = data
        self.answered: list[str] = []
        self.message = MagicMock()
        self.message.edit_text = AsyncMock()

    async def answer(self, text=None, show_alert=False):
        self.answered.append(text or "")


class FakeMsg:
    def __init__(self, text=None):
        self.text = text
        self.answer = AsyncMock()
        # [V19/PHASE_5/D-8] بطاقة الرحلة تصل message.bot — الرسالة الحقيقية
        # (aiogram.Message) تحمله دائماً؛ None هنا = مسار البطاقة البديلة
        # (answer) الذي تختبره هذه العدة.
        self.bot = None


class FakeState:
    def __init__(self, data=None, st=None):
        self.data = dict(data or {})
        self._st = st
        self.states: list = []

    async def get_data(self):
        return self.data

    async def update_data(self, **kw):
        self.data.update(kw)

    async def set_state(self, st):
        self._st = st
        self.states.append(st)

    async def clear(self):
        self._st = None
        self.data = {}


# ── 1: اختيار حساب سيريتيل للتناوب (خصوصية + توزيع) ────────────────────────

async def test_v8_1_pick_syriatel_account_rotation(monkeypatch):
    """الرئيسي + الإضافية في التناوب؛ حساب بلا كود يُستبعد (لا كشف رقم).

    [V21.3 — التناوب تقاعد من الاستهلاك (عرض كل الأكواد) لكن الدالة نفسها
    بقت حية كـ Facade في services/deposit_account_search — الرقعة تتبعها]."""
    from services import deposit_account_search as dsearch
    await set_kv(monkeypatch, {
        "tsa_syriatel_gsm": "0992601782",
        "tsa_syriatel_cash_code": "00293687",
        "tsa_syriatel_accounts": json.dumps([
            {"gsm": "0995556677", "code": "11336699"},
            {"gsm": "0993344556"}])})  # بلا كود → يُستبعد
    seen = set()
    for tick in (0, 1):
        monkeypatch.setattr(dsearch, "time",
                            type("T", (), {"time": staticmethod(
                                lambda t=tick: 1_700_000_000.0 + t * 60)}))
        gsm, code = await dsearch.pick_syriatel_account()
        seen.add((gsm, code))
    assert seen == {("0992601782", "00293687"), ("0995556677", "11336699")}


async def test_v8_2_pick_syriatel_account_empty(monkeypatch):
    """لا رقم ولا كود → (None, None) — الرحلة تبقى يدوية (لا وعد ⚡)."""
    from services import deposit_auto_service as das
    await set_kv(monkeypatch, {})
    assert await das.pick_syriatel_account() == (None, None)
    await set_kv(monkeypatch, {"tsa_syriatel_gsm": "0992601782"})  # رقم بلا كود
    assert await das.pick_syriatel_account() == (None, None)


async def test_v8_3_accounts_kv_defensive(monkeypatch):
    """JSON تالف أو صفوف ناقصة تُتجاهل فلا تتعطل رحلة الإيداع كلها."""
    await set_kv(monkeypatch, {
        "tsa_syriatel_accounts": "not-json{{"})
    assert await SettingsService.get_tsa_syriatel_accounts() == []
    await set_kv(monkeypatch, {
        "tsa_syriatel_accounts": json.dumps([{"gsm": "09"}, "junk", 5])})
    assert await SettingsService.get_tsa_syriatel_accounts() == []


# ── 2: عقد الخصوصية — الكود يظهر، الرقم لا يظهر أبداً ──────────────────────

async def test_v8_4_show_auto_intro_shows_code_not_number(monkeypatch):
    """شاشة تعليمات سيريتيل: الكود فقط — الرقم الحقيقي محجوب دوماً."""
    from modules.wallet.handlers import deposit_auto
    await set_kv(monkeypatch, {
        "tsa_syriatel_gsm": "0992601782",
        "tsa_syriatel_cash_code": "00293687",
        "dollar_rate": "1250000"})
    cb = FakeCb("depmethod:5")
    st = FakeState()

    class Method:
        id, name, code = 5, "سيريتيل كاش", "syriatel_cash"

    await deposit_auto.show_auto_intro("tsa_syriatel", Method(), cb, st,
                                       make_customer())
    text = cb.message.edit_text.await_args.args[0]
    assert "00293687" in text
    assert "0992601782" not in text          # الرقم لا يصل الزبون أبداً
    assert st.data["tsa_gsm"] == "0992601782"  # داخلي للتحقق حصراً
    assert st.data["tsa_path"] == "auto"
    # أزرار الإبحار: تغيير الطريقة + إلغاء (V8 — لا زبون عالق)
    kb = cb.message.edit_text.await_args.kwargs["reply_markup"]
    cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
    assert "wallet:deposit" in cbs and "wallet:main" in cbs


async def test_v8_5_show_auto_intro_race_falls_back_manual(monkeypatch):
    """فراغ الكود لحظة العرض (سباق مع اللوحة) → مسار يدوي بإشعار صريح."""
    from modules.wallet.handlers import deposit_auto
    await set_kv(monkeypatch, {"tsa_syriatel_gsm": "0992601782"})
    cb = FakeCb("depmethod:5")
    st = FakeState()

    class Method:
        id, name, code = 5, "سيريتيل كاش", "syriatel_cash"
        description_ar = description_en = ""

    await deposit_auto.show_auto_intro("tsa_syriatel", Method(), cb, st,
                                       make_customer())
    text = cb.message.edit_text.await_args.args[0]
    assert "غير متاح" in text                  # wallet_manual_notice
    assert "0992601782" not in text            # ولا حتى في اليدوي


# ── 3: بلاغ «الحد الأقصى 10000$» عند إدخال رقم العملية ─────────────────────

async def test_v8_6_tx_number_as_amount_gets_guidance(monkeypatch):
    """رقم عملية (9 خانات) في خطوة المبلغ → «أرسل المبلغ أولاً» لا رسالة السقف."""
    from modules.wallet.handlers import deposit_auto
    await set_kv(monkeypatch, {})
    st = FakeState({"tsa_path": "auto", "tsa_provider": "tsa_syriatel",
                    "tsa_currency": "USD"})  # [V13] حارس رقم العملية: دولار حصراً
    msg = FakeMsg("288100001")
    await deposit_auto.tsa_auto_amount_step(msg, st, make_customer())
    answered = " ".join(str(a) for a in msg.answer.await_args_list)
    assert "أولاً" in answered                 # tsa_dep_amount_first
    assert "الحد الأقصى" not in answered       # لم يُقرأ رقمَ العملية مبلغاً
    assert st.states == []                     # بقينا في خطوة المبلغ (إعادة)


async def test_v8_7_normal_amount_opens_tx_step_with_echo(monkeypatch):
    """مبلغ صحيح → S-4 يردد المبلغ + أزرار تغيير المبلغ/الطريقة/الإلغاء."""
    from modules.wallet.handlers import deposit_auto
    from modules.wallet.handlers.states import DepositState
    from database.manager import db_manager
    await set_kv(monkeypatch, {"min_deposit": "100", "dollar_rate": "1250000"})
    user = make_customer(921)
    async with db_manager.get_session() as s:
        s.add(user)
        await s.commit()
    st = FakeState({"tsa_path": "auto", "tsa_provider": "tsa_syriatel",
                    "method_name": "سيريتيل كاش", "tsa_gsm": "0992601782",
                    "tsa_currency": "USD", "tsa_nf_attempt": 0})
    msg = FakeMsg("20")
    await deposit_auto.tsa_auto_amount_step(msg, st, user)
    answered = " ".join(str(a) for a in msg.answer.await_args_list)
    assert "20.00" in answered                 # صدى المبلغ في tsa_dep_enter_tx
    assert st.states == [DepositState.waiting_for_tx_id]
    kb = msg.answer.await_args.kwargs["reply_markup"]
    cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
    assert "wallet:amount" in cbs             # ✏️ تغيير المبلغ
    assert "wallet:deposit" in cbs            # 💳 تغيير الطريقة
    assert "wallet:main" in cbs               # ❌ إلغاء


# ── 4: بلاغ «لا رجوع/إلغاء/إعادة محاولة سلسة» ────────────────────────────

async def test_v8_8_proof_step_answers_non_photo_input(monkeypatch):
    """نص/ملصق في خطوة الإيصال → تلميح + أزرار (كان يتجاهل صمتاً)."""
    from modules.wallet.handlers import deposit_manual
    msg = FakeMsg("رقم غير موجود 12345")
    await deposit_manual.deposit_proof_nontext_fallback(
        msg, FakeState(), make_customer())
    answered = " ".join(str(a) for a in msg.answer.await_args_list)
    assert "صورة" in answered                 # wallet_proof_text_hint
    kb = msg.answer.await_args.kwargs["reply_markup"]
    cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
    assert "wallet:amount" in cbs and "wallet:deposit" in cbs \
        and "wallet:main" in cbs


async def test_v8_9_manual_step3_proof_message_has_hint_and_kb(monkeypatch):
    """رسالة طلب الإيصال تحمل التلميح + أزرار الإبحار من أول مرة."""
    from modules.wallet.handlers import deposit_manual
    from modules.wallet.handlers.states import DepositState
    await set_kv(monkeypatch, {"min_deposit": "100", "dollar_rate": "1250000"})
    st = FakeState({"method_name": "شام كاش يدوي"})
    msg = FakeMsg("20")
    await deposit_manual.deposit_step3(msg, st, make_customer(931))
    answered = " ".join(str(a) for a in msg.answer.await_args_list)
    assert "صورة" in answered and "الإيصال" in answered
    assert st.states == [DepositState.waiting_for_proof]
    kb = msg.answer.await_args.kwargs["reply_markup"]
    cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
    assert "wallet:amount" in cbs and "wallet:main" in cbs


# ── 5: فصل المسارات: إشعار اليدوي + دليل الشارة ───────────────────────────

async def test_v8_10_deposit_step2_manual_notice_for_unready_coded(monkeypatch):
    """طريقة ذات كود لكن غير جاهزة (بلا كود عرض) → إشعار يدوي صريح (F-5)."""
    from modules.wallet.handlers import wallet as wallet_mod
    from utils.callback_factories import DepositMethodCallback
    await set_kv(monkeypatch, {
        "tsa_auto_deposit_enabled": "true", "tsa_syriatel_enabled": "true",
        "tsa_syriatel_gsm": "0992601782"})  # رقم بلا كود → يدوي
    monkeypatch.setattr(wallet_mod.payment_service, "get_payment_method_by_id",
                        staticmethod(_fake_method))
    cb = FakeCb("dep_method:5")
    await wallet_mod.deposit_step2(
        cb, DepositMethodCallback(method_id=5), FakeState(), make_customer())
    text = cb.message.edit_text.await_args.args[0]
    assert "غير متاح" in text                  # wallet_manual_notice
    assert "المبلغ" in text                   # ثم خطوة المبلغ كما هي


async def test_v8_11_deposit_step1_shows_legend(monkeypatch):
    """قائمة الطرق تحمل دليل شارة ⚡ (يفك اختلاط التلقائي/اليدوي).

    [V19/PHASE_4/D-7 — تحديث التوقع بإسناد O-7/O-8، لا تمرير فشل]:
    الشارة انتقلت من نهاية اسم الطريقة إلى ترويسة المجموعة.

    [V20-P1/O-4/D-4 — تحديث التوقع بإسناد المالك O-4 (العناوين نصية)،
    لا تمرير فشل]: الترويستان صارتا **نصاً في رسالة الشاشة** (بلاغ
    الميدان C1: زر ترويسة كامل العرض يبدو زر طريقة قابلاً للنقر بلا فعل)
    والشارة ⚡ عادت على **زر الطريقة التلقائية الجاهزة حقيقةً** فقط
    (بلاغ C2: الاسم الخام بلا شارة كان يقول «يدوي» لطريقة فورية) والدليل
    المُعرض يطابق الشكل النهائي حرفياً («الأزرار بشارة ⚡ = …»)."""
    from modules.wallet.handlers import wallet as wallet_mod
    monkeypatch.setattr(wallet_mod.payment_service, "get_all_payment_methods",
                        staticmethod(_fake_methods))
    # الجاهزية الحقيقية: نفس مقياس deposit_step2 (لا وعد كاذب)
    from services import deposit_auto_service
    async def _ready(provider):
        return provider == "tsa_syriatel"
    monkeypatch.setattr(deposit_auto_service, "is_auto_journey_ready", _ready)
    cb = FakeCb("wallet:deposit")
    await wallet_mod.deposit_step1(cb, FakeState(), make_customer())
    text = cb.message.edit_text.await_args.args[0]
    # الترويستان نصيان في الرسالة (مجموعة ⚡ أولاً ثم اليدوية)
    assert "⚡" in text and "اعتماد الإدارة" in text
    assert "دفع فوري تلقائي" in text and "دفع يدوي" in text
    # الدليل يطابق الشكل النهائي (الشارة على الزر — O-4)
    assert "الأزرار بشارة" in text
    # الأزرار: صفر أزرار ترويسة noop + الشارة على زر الجاهز حقيقةً فقط
    kb = cb.message.edit_text.await_args.kwargs["reply_markup"]
    texts = [b.text for row in kb.inline_keyboard for b in row]
    cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
    assert "dep_method_group_none" not in cbs          # لا زر ترويسة (C1)
    assert "سيريتيل كاش ⚡" in texts                   # الجاهز بشارته (O-4)
    assert "حوالة يدوية" in texts and "حوالية" not in "".join(texts)
    assert not any(t == "⚡ دفع فوري تلقائي" for t in texts)  # لا ترويسة زراً


class _M:
    def __init__(self, mid, name, code):
        self.id, self.name, self.code = mid, name, code
        self.description_ar = self.description_en = ""


async def _fake_method(mid):
    return _M(5, "سيريتيل كاش", "syriatel_cash")


async def _fake_methods(only_active=True):
    return [_M(5, "سيريتيل كاش", "syriatel_cash"), _M(6, "حوالة يدوية", None)]


async def test_v8_12_back_to_amount_button_re_renders_intro(monkeypatch):
    """زر «✏️ تغيير المبلغ» في المسار التلقائي → إعادة شاشة S-2 بالكود."""
    from modules.wallet.handlers import wallet as wallet_mod
    from modules.wallet.handlers.states import DepositState
    await set_kv(monkeypatch, {
        "tsa_syriatel_gsm": "0992601782",
        "tsa_syriatel_cash_code": "00293687",
        "dollar_rate": "1250000"})
    st = FakeState({"tsa_path": "auto", "tsa_provider": "tsa_syriatel",
                    "method_id": 5, "method_name": "سيريتيل كاش",
                    "tsa_nf_attempt": 0})
    cb = FakeCb("wallet:amount")
    await wallet_mod.deposit_back_to_amount(
        cb, st, make_customer())
    text = cb.message.edit_text.await_args.args[0]
    assert "00293687" in text                 # الكود ظهر من جديد
    assert "0992601782" not in text
    # [V21-NOVA-PARITY — تحديث التوقع بإسناد قرار المالك 2026-12-09
    # («هكذا يجب أن يكون عنا السيريتيل كاش» بلقطة نوفا)، لا تمرير فشل]:
    # إعادة العرض لرحلة سيريتيل تفتح على خطوة **رقم العملية** مباشرة —
    # خطوة المبلغ النصية أُلغيت لسيريتيل (المبلغ من عملية التحويل نفسها).
    assert st.states == [DepositState.waiting_for_tx_id]


# ── 6: المحرك — التحقق على حساب التناوب المختار لا الرئيسي حصراً ──────────

async def test_v8_13_client_find_tx_gsm_override():
    """find_syriatel_tx يرسل gsm التناوب إن مُرِّر، وإلا وجهة المشيد."""
    from services.tsa_client import TsaClient
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["params"] = dict(request.url.params)
        return httpx.Response(200, json={
            "found": False})

    client = TsaClient(api_key="k", syriatel_gsm="0999999999",
                       transport=httpx.MockTransport(handler))
    await client.find_syriatel_tx("T7")
    assert captured["params"]["gsm"] == "0999999999"
    await client.find_syriatel_tx("T8", gsm="0991112223")
    assert captured["params"]["gsm"] == "0991112223"
    await client.aclose()


async def test_v8_14_engine_passes_rotation_gsm_to_client(monkeypatch):
    """verify_and_credit يمرر gsm المحسوب للعميل (حساب التناوب)."""
    from services import deposit_auto_service as das
    from database.manager import db_manager
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false"})
    user = make_customer(941)
    async with db_manager.get_session() as s:
        s.add(user)
        await s.commit()
    dep = await db_manager.get_or_create_auto_deposit(
        user_id=user.telegram_id, provider="tsa_syriatel",
        amount_cents=2000, method_name="سيريتيل كاش",
        currency="USD", raw_amount_text="20")

    class Recorder:
        last_reject_reason = None

        async def find_syriatel_tx(self, tx_id, gsm=None):
            self.seen = (tx_id, gsm)
            from services.tsa_client import TsaTx
            from datetime import datetime, timezone
            return TsaTx(tran_id=tx_id, amount=__import__("decimal").Decimal(
                "20"), currency="USD",
                datetime_text="", from_name="x",
                dt=datetime.now(timezone.utc))

    rec = Recorder()
    res = await das.verify_and_credit(dep, "SYV8", user, bot=None,
                                      client=rec, gsm="0995556677")
    assert res.outcome == das.OUTCOME_COMPLETED
    assert rec.seen == ("SYV8", "0995556677")   # حساب التناوب هو المستعلم


# ── 7: لوحة الأدمن — ضبط الكود وإدارة الحسابات ────────────────────────────

async def test_v8_15_admin_setup_code_flow(monkeypatch):
    """بعد الرقم يُطلب الكود: خطأ يُرفض بلا حفظ؛ الصحيح يُحفظ في KV."""
    from modules.admin.handlers import admin_pay_setup as setup
    values = {"tsa_syriatel_gsm": "0992601782"}
    await set_kv(monkeypatch, values)

    bad = FakeMsg("AB!")  # محارف غير صالحة
    await setup.tsa_setup_code_save(
        bad, FakeState(st=setup.TsaSetupState.waiting_syriatel_code),
        make_admin())
    assert "tsa_syriatel_cash_code" not in values
    assert bad.answer.await_count == 1         # رسالة الخطأ وحدها

    good = FakeMsg("00293687")
    await setup.tsa_setup_code_save(
        good, FakeState(st=setup.TsaSetupState.waiting_syriatel_code),
        make_admin())
    assert values["tsa_syriatel_cash_code"] == "00293687"


async def test_v8_16_admin_skip_code_keeps_current(monkeypatch):
    """زر «⏭ تخطي» يحافظ على الكود الحالي ويعيد شاشة المزوّد."""
    from modules.admin.handlers import admin_pay_setup as setup
    from utils.callback_factories import TsaAdminCallback
    values = {"tsa_syriatel_gsm": "0992601782",
              "tsa_syriatel_cash_code": "OLDCODE1"}
    await set_kv(monkeypatch, values)
    cb = FakeCb("tsaadm:skip_code")
    st = FakeState(st=setup.TsaSetupState.waiting_syriatel_code)
    await setup.tsa_setup_code_skip(
        cb, TsaAdminCallback(action="skip_code"), make_admin(), st)
    assert values["tsa_syriatel_cash_code"] == "OLDCODE1"
    text = cb.message.edit_text.await_args.args[0]
    assert "OLDCODE1" in text                 # شاشة المزوّد تعرض الكود الحالي


async def test_v8_17_admin_provider_screen_code_and_accounts(monkeypatch):
    """شاشة مزوّد سيريتيل.

    [V23-HUB — تحديث التوقع بإسناد قرار المالك 2026-12-10 «اللوحة عشوائية
    ومربكة»]: provider:syriatel يفتح **لوحة الحسابات الموحّدة** مباشرة
    (لا شاشة مزوّد وسيطة): الكود + الحساب الإضافي معروضان، وأزرار الإضافة
    والتفعيل داخل اللوحة (كان زر 🗂 إدارة الحسابات يقود لشاشة ثانية)."""
    from modules.admin.handlers import admin_pay_setup as setup
    from utils.callback_factories import TsaAdminCallback
    await set_kv(monkeypatch, {
        "tsa_syriatel_gsm": "0992601782",
        "tsa_syriatel_cash_code": "00293687",
        "tsa_syriatel_accounts": json.dumps([{"gsm": "0995556677",
                                              "code": "11336699"}])})
    cb = FakeCb("tsaadm:provider:syriatel")
    await setup.tsa_provider_screen(
        cb, TsaAdminCallback(action="provider", value="syriatel"),
        make_admin(), None)
    text = cb.message.edit_text.await_args.args[0]
    assert "00293687" in text                # كود العرض للأدمن
    assert "11336699" in text                 # كود الحساب الإضافي في اللوحة
    assert "0995556677" in text               # الرقم الداخلي (أدمن حصراً)
    kb = cb.message.edit_text.await_args.kwargs["reply_markup"]
    cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
    # [V23] أزرار اللوحة نفسها — لا وسيط
    assert any(c.startswith("tsaadm:acc_add") for c in cbs)
    assert any(c.startswith("tsaadm:toggle_syriatel") for c in cbs)
    assert any(c.startswith("tsaadm:acc_sync") for c in cbs)


async def test_v8_18_admin_accounts_add_and_delete(monkeypatch):
    """إضافة حساب (رقم→كود) ثم حذفه — القائمة JSON في KV تتحدث سليمة."""
    from modules.admin.handlers import admin_pay_accounts as setup
    from utils.callback_factories import TsaAdminCallback
    values = {"tsa_syriatel_gsm": "0992601782",
              "tsa_syriatel_cash_code": "00293687"}
    await set_kv(monkeypatch, values)

    st = FakeState()
    await setup.tsa_accounts_gsm_save(
        FakeMsg("0995556677"), st, make_admin())
    assert st.data["acc_gsm"] == "0995556677"
    await setup.tsa_accounts_code_save(
        FakeMsg("11336699"), st, make_admin())
    stored = json.loads(values["tsa_syriatel_accounts"])
    assert stored == [{"gsm": "0995556677", "code": "11336699"}]

    # نفس الرقم مجدداً → تحديث الكود لا تكرار
    st2 = FakeState()
    await setup.tsa_accounts_gsm_save(FakeMsg("0995556677"), st2, make_admin())
    await setup.tsa_accounts_code_save(FakeMsg("NEWCODE1"), st2, make_admin())
    stored = json.loads(values["tsa_syriatel_accounts"])
    assert stored == [{"gsm": "0995556677", "code": "NEWCODE1"}]

    cb = FakeCb("tsaadm:acc_del:1")
    await setup.tsa_accounts_del(
        cb, TsaAdminCallback(action="acc_del", value="1"), make_admin())
    assert json.loads(values["tsa_syriatel_accounts"]) == []
    text = cb.message.edit_text.await_args.args[0]
    # [V22-CAP] شاشة الحسابات الكاملة: الرئيسي باقٍ وحده (بلا «إضافي» بعد
    # الحذف) — كان نص «لا حسابات إضافية» القديم.
    assert "الحساب الرئيسي" in text
    assert "0995556677" not in text


async def test_v8_19_admin_accounts_bad_gsm_rejected(monkeypatch):
    """رقم غير سوري (لا يبدأ بـ09) يُرفض وتبقى الخطوة قائمة لإعادة المحاولة."""
    from modules.admin.handlers import admin_pay_accounts as setup
    await set_kv(monkeypatch, {})
    st = FakeState(st=setup.TsaSetupState.waiting_acc_gsm)
    bad = FakeMsg("0123456789")
    await setup.tsa_accounts_gsm_save(bad, st, make_admin())
    answered = " ".join(str(a) for a in bad.answer.await_args_list)
    assert "غير صالح" in answered
    assert st.data.get("acc_gsm") is None


# ── 8: بوابة i18n — مفاتيح V8 بالعربية والإنجليزية معاً ──────────────────

def test_v8_20_i18n_keys_present():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent.parent
    ar = json.loads((root / "utils/locales/ar.json").read_text(encoding="utf-8"))
    en = json.loads((root / "utils/locales/en.json").read_text(encoding="utf-8"))
    # [V23-HUB] tsaadm_provider_code_line وbtn_tsa_accounts حُذفا مع تقاعد
    # شاشة مزوّد سيريتيل (اللوحة الموحّدة تعرض الكود والحسابات) — انحراف
    # موثَّق في STATE.md بند V23، لا تمرير فشل صامت.
    for key in ("tsa_dep_amount_first", "wallet_manual_notice",
                "wallet_method_legend", "wallet_proof_text_hint",
                "btn_dep_change_amount", "btn_dep_change_method",
                "tsaadm_accounts_saved_primary",
                "tsaadm_accounts_saved_primary_update",
                "tsaadm_setup_code_prompt", "tsaadm_accounts_title",
                "btn_tsa_acc_add", "btn_tsa_acc_del"):
        assert key in ar and key in en, f"{key} مفقود في إحدى اللغتين"
