"""tests/tsa/test_v21_nova_journey.py — [V21-NOVA-PARITY] الحراس N-1→N-8.

قرار المالك الحاكم (2026-12-09، رسالة الميدان مع لقطة بوت نوفا المنافس):
«اغلب المشاكل لم تحل … ارفقت لك لقطة من بوت نوفا منافس لكيف يجب ان بكون
عنا السريتيل كاش» — رحلة سيريتيل كاش تُعاد هيكلتها **بنمط البطاقة
المرجعية**: بطاقة واحدة (كود المتجر + سطر سعر الصرف + سطر الحد الأدنى
دولار+ل.س + ملاحظة) ثم زر «✅ تحقق من الدفعة» — **بلا خطوة إدخال مبلغ
نصية**: المبلغ يُستخلص من عملية التحويل نفسها عند التحقق.

الحراس (عقد V21 — كل عقد له إسناد قرار المالك):
  * N-1 افتتاحية نوفا: بنية البطاقة + الأزرار + القفز لخطوة الرقم.
  * N-2 زر «✅ تحقق من الدفعة»: صف PENDING قبل أي نداء API (D6) بمبلغ
    صفر + السعر المثبّت، والبطاقة تُحرَّر «بانتظار رقم العملية».
  * N-3 زر عابر (بلا سياق) → إجابة لطيفة، صفر أثر.
  * N-4 عرض المبلغ بلا ادعاء: «يُحدَّد تلقائياً» لا «0.00$».
  * N-5 سطر الادعاء في قناة الأدمن: بلا ادعاء = لا سطر.
  * N-6 خطوة الرقم بلا ادعاء: البطاقة تحمل البديل + الصف يُنشأ بالسعر
    المثبّت من الرحلة.
  * N-7 RBAC: tsa_verify_payment مسجل في الموضعين (صفر DENIED).
  * N-8 تعادل i18n للمفاتيح الجديدة (ar/en).

العدة: نمط test_v20_clean_journey.py الحرفي (FakeCb/FakeState/FakeMsg +
patch_settings_store + _patch_tx_engine) — بلا شبكة إطلاقاً.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from database.constants import UserRole
from database.models import User


async def set_kv(monkeypatch, values: dict):
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, values)


def make_customer(uid: int = 911):
    return User(telegram_id=uid, username="cust", language="ar",
                role=UserRole.USER, balance=0)


class FakeCb:
    def __init__(self, data: str):
        self.data = data
        self.answered: list[str] = []
        self.message = MagicMock()
        self.message.edit_text = AsyncMock()
        self.message.chat = MagicMock()
        self.message.chat.id = 50
        self.message.message_id = 700
        self.bot = MagicMock()

    async def answer(self, text=None, show_alert=False):
        self.answered.append(text or "")


class FakeMsg:
    def __init__(self, text=None):
        self.text = text
        self.answer = AsyncMock()
        self.bot = MagicMock()
        self.chat = MagicMock()
        self.chat.id = 50
        self.message_id = 700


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


class _Method:
    def __init__(self, mid, name, code):
        self.id, self.name, self.code = mid, name, code
        self.description_ar = self.description_en = ""


# ══ N-1: افتتاحية نوفا — البنية والأزرار والقفز ═══════════════════════════

async def test_n1_nova_intro_card_structure_and_jump(monkeypatch):
    """[V21 — قرار المالك (لقطة نوفا)] بطاقة الافتتاح تحمل عناصر نوفا
    حرفياً: تعليمات التحويل إلى كود المتجر + سطر السعر + سطر الحد الأدنى
    (دولار + مكافئ ل.س) + ملاحظة زر «✅ تحقق من الدفعة» — والحالة تقفز
    لخطوة رقم العملية مباشرة (لا خطوة مبلغ). الأزرار: التحقق في صف أول
    + إبحار V8 (تغيير الطريقة/العودة للقائمة)."""
    from modules.wallet.handlers import deposit_auto_intro as intro
    from modules.wallet.handlers.states import DepositState
    from services import deposit_auto_service as das

    async def _fake_pick():
        return ("0992601782", "00293687")
    monkeypatch.setattr(das, "pick_syriatel_account", _fake_pick)

    from services import deposit_readiness as dr

    async def _one_account():
        return [("0992601782", "00293687")]
    monkeypatch.setattr(dr, "syriatel_eligible_accounts", _one_account)

    await set_kv(monkeypatch, {"dollar_rate": "15500"})   # المخزّن ×100 → 155 ل.س/$

    cb = FakeCb("dep_method:5")
    st = FakeState()
    await intro.show_auto_intro("tsa_syriatel", _Method(5, "سيريتيل كاش", "syriatel_cash"),
                                cb, st, make_customer())
    text = cb.message.edit_text.await_args.args[0]
    # بنية نوفا: الكود + السعر + الحد الأدنى + توجيه زر التحقق
    assert "00293687" in text and "0992601782" not in text
    assert "1 دولار = 155 ليرة سورية" in text            # سطر السعر (نوفا)
    assert "الحد الأدنى للإرسال: 0.10 دولار = 15.50 ل.س" in text
    assert "تحقق من الدفعة" in text                       # توجيه الزر (نوفا)
    assert "تحويل يدوي حصراً" in text and "بطاقة" not in text
    # لا خطوة مبلغ: القفز مباشرة لخطوة الرقم (نوفا — بلا إدخال مبلغ)
    assert st.states == [DepositState.waiting_for_tx_id]
    assert st.data["amount_usd"] is None and st.data["amount_syp"] is None
    assert st.data["fx_rate_pinned"] == "155"             # السعر المثبّت للرحلة
    # الأزرار: التحقق أولاً ثم الإبحار (لا زبون عالق — V8 محفوظ)
    kb = cb.message.edit_text.await_args.kwargs["reply_markup"]
    rows = [tuple(b.callback_data for b in row) for row in kb.inline_keyboard]
    assert rows[0] == ("tsa_verify_payment",)             # زر نوفا وحده أولاً
    flat = [c for row in rows for c in row]
    assert "wallet:deposit" in flat and "wallet:main" in flat
    texts = [b.text for row in kb.inline_keyboard for b in row]
    assert any("تحقق من الدفعة" in t for t in texts)
    assert any("العودة للقائمة الرئيسية" in t for t in texts)


async def test_n1b_sham_currency_flow_untouched(monkeypatch):
    """[V21 — نطاق القرار: سيريتيل حصراً] شام كاش تبقى برحلتها القائمة
    (اختيار العملة ← المبلغ ← الرقم) — زرّا العملة والقفز لخطوة المبلغ
    كما في V13."""
    from modules.wallet.handlers import deposit_auto_intro as intro
    from modules.wallet.handlers.states import DepositState
    await set_kv(monkeypatch, {"dollar_rate": "1250000"})
    cb = FakeCb("dep_method:6")
    st = FakeState()
    await intro.show_auto_intro("tsa_sham", _Method(6, "شام كاش", "sham_cash"),
                                cb, st, make_customer())
    assert st.states == [DepositState.waiting_for_currency]  # شام كما كانت
    kb = cb.message.edit_text.await_args.kwargs["reply_markup"]
    cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
    assert "tsa_curr_syp" in cbs and "tsa_curr_usd" in cbs


# ══ N-2: زر «✅ تحقق من الدفعة» ════════════════════════════════════════════

async def test_n2_verify_button_creates_pending_row_and_card(monkeypatch):
    """[V21 — عقد D6 المحفوظ] الضغط على «✅ تحقق من الدفعة»: صف PENDING
    يُنشأ **قبل أي نداء API** بمبلغ صفر (بلا ادعاء — الفعلي من عملية
    التحويل) + العملة ل.س + حساب التناوب + السعر المثبّت على الصف،
    والبطاقة (تحرير في المكان — D-8) تصير «بانتظار رقم العملية» ببديل
    المبلغ «يُحدَّد تلقائياً»، والحالة خطوة الرقم، مع toast إرشادي."""
    from types import SimpleNamespace

    from modules.wallet.handlers import deposit_auto_intro as intro
    from modules.wallet.handlers.states import DepositState
    from database.manager import db_manager as _dbm

    created: dict = {}

    async def _fake_get_or_create(**kw):
        created.update(kw)
        return SimpleNamespace(id=312)

    monkeypatch.setattr(_dbm, "get_or_create_auto_deposit",
                        lambda *a, **kw: _fake_get_or_create(**kw))

    st = FakeState({"tsa_path": "auto", "tsa_provider": "tsa_syriatel",
                    "method_name": "سيريتيل كاش", "tsa_gsm": "0992601782",
                    "fx_rate_pinned": "155", "tsa_code": "00293687"})
    cb = FakeCb("tsa_verify_payment")
    await intro.tsa_verify_payment_clicked(cb, st, make_customer())

    # الصف: مبلغ صفر + ل.س + التناوب + السعر المثبّت (قبل أي نداء API)
    assert created["amount_cents"] == 0
    assert created["currency"] == "SYP" and created["raw_amount_text"] == ""
    assert created["provider"] == "tsa_syriatel"
    assert created["provider_gsm"] == "0992601782"
    assert created["fx_rate_pinned"] == "155"
    # البطاقة: «بانتظار رقم العملية» + بديل المبلغ + هوية الصف
    text = cb.message.edit_text.await_args.args[0]
    assert "إيداع #312" in text
    assert "يُحدَّد تلقائياً من عملية التحويل" in text
    assert "بانتظار رقم العملية" in text
    assert st.data["tsa_deposit_id"] == 312
    assert st.states[-1] == DepositState.waiting_for_tx_id
    # كيبورد الرحلة (بلا «تغيير المبلغ» — لا مبلغ أصلاً) + toast
    kb = cb.message.edit_text.await_args.kwargs["reply_markup"]
    cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
    assert "wallet:amount" not in cbs
    assert "wallet:deposit" in cbs and "wallet:main" in cbs
    assert cb.answered and "رقم العملية" in cb.answered[0]


async def test_n2b_verify_button_double_click_tolerated(monkeypatch):
    """[V21] الضغطة المزدوجة: الصف نفسه يُعاد استخدامه وتحرير البطاقة
    نفسها → «not modified» يُحتمل بصمت (لا انفجار ولا صف ثانٍ)."""
    from types import SimpleNamespace

    from modules.wallet.handlers import deposit_auto_intro as intro
    from database.manager import db_manager as _dbm

    calls = {"n": 0}

    async def _fake_get_or_create(**kw):
        calls["n"] += 1
        return SimpleNamespace(id=312)

    monkeypatch.setattr(_dbm, "get_or_create_auto_deposit",
                        lambda *a, **kw: _fake_get_or_create(**kw))

    st = FakeState({"tsa_path": "auto", "tsa_provider": "tsa_syriatel",
                    "method_name": "سيريتيل كاش", "tsa_gsm": "0992601782",
                    "fx_rate_pinned": "155", "tsa_code": "00293687",
                    "tsa_currency": "SYP"})
    cb = FakeCb("tsa_verify_payment")

    async def _boom(*a, **kw):
        raise RuntimeError("Telegram server says: message is not modified")
    cb.message.edit_text = AsyncMock(side_effect=_boom)
    await intro.tsa_verify_payment_clicked(cb, st, make_customer())
    assert cb.answered                       # toast صامت — لا استثناء للزبون
    assert calls["n"] == 1                   # صف واحد لا اثنان


# ══ N-3: زر عابر من رحلة انتهت ════════════════════════════════════════════

async def test_n3_stale_button_gentle_no_side_effects(monkeypatch):
    """[V21 — عرف tsa_curr_* نفسه] زر «تحقق من الدفعة» من رسالة قديمة
    (بلا سياق سيريتيل في FSM) → إجابة لطيفة (stale) بلا تحويل غامض
    وبلا إنشاء صف (صفر أثر)."""
    from modules.wallet.handlers import deposit_auto_intro as intro
    from database.manager import db_manager as _dbm

    async def _forbidden(**kw):
        raise AssertionError("لا يجوز إنشاء صف من زر عابر")
    monkeypatch.setattr(_dbm, "get_or_create_auto_deposit",
                        lambda *a, **kw: _forbidden(**kw))

    st = FakeState({"tsa_path": None})       # بلا رحلة (انتهت/صُفِّرت)
    cb = FakeCb("tsa_verify_payment")
    await intro.tsa_verify_payment_clicked(cb, st, make_customer())
    assert cb.answered                       # إجابة لطيفة
    assert cb.message.edit_text.await_args_list == []   # صفر تحرير


# ══ N-4: عرض المبلغ بلا ادعاء ══════════════════════════════════════════════

async def test_n4_no_claim_display_placeholder():
    """[V21] رحلة بلا ادعاء → «يُحدَّد تلقائياً من عملية التحويل» في
    بطاقة الرحلة — لا «0.00$» مضلل. الادعاء القائم يبقى بصداه الحرفي
    (توافق خلفي مع رحلات شام $/ل.س)."""
    from decimal import Decimal
    from modules.wallet.handlers.deposit_auto_parse import _claim_display

    # بلا ادعاء (رحلة نوفا): currency SYP بلا amount_syp/amount_usd
    assert _claim_display({"tsa_currency": "SYP"}, Decimal("0"), "ar") == \
        "يُحدَّد تلقائياً من عملية التحويل"
    assert _claim_display({"tsa_currency": "USD"}, Decimal("0"), "ar") == \
        "يُحدَّد تلقائياً من عملية التحويل"
    # بديل en
    assert _claim_display({"tsa_currency": "SYP"}, Decimal("0"), "en") == \
        "determined automatically from your transfer"
    # ادعاء قائم (شام $ / سيريتيل سابقة) — الصدى الحرفي كما كان
    assert _claim_display({"tsa_currency": "USD"}, Decimal("20"), "ar") == \
        "20.00$"
    assert _claim_display(
        {"tsa_currency": "SYP", "amount_syp": "50000"}, Decimal("4"), "ar") == \
        "50,000 ل.س (≈ 4.00$)"


# ══ N-5: سطر الادعاء في قناة الأدمن ════════════════════════════════════════

def test_n5_channel_claim_note_empty_without_claim():
    """[V21] صف بلا ادعاء (amount_cents=0 — رحلة نوفا): سطر القناة للأدمن
    **بلا** «ادّعى 0.00$» (هراء بصري) — الصفوف ذات الادعاء تبقى بنصها."""
    from types import SimpleNamespace

    from services.deposit_auto_notify import _claimed_note_of

    dep_no_claim = SimpleNamespace(amount_cents=0, currency="SYP",
                                   raw_amount_text="")
    assert _claimed_note_of(dep_no_claim, 0, 5000) == ""
    assert _claimed_note_of(dep_no_claim, None, 5000) == ""
    # ادعاء قائم (توافق خلفي) — السطر كما كان
    dep_claim = SimpleNamespace(amount_cents=400, currency="SYP",
                                raw_amount_text="50000")
    assert "ادّعى 50000 ل.س" in _claimed_note_of(dep_claim, 400, 410)


# ══ N-6: خطوة الرقم بلا ادعاء ═════════════════════════════════════════════

async def test_n6_tx_step_no_claim_card_and_pinned_rate(monkeypatch):
    """[V21] إرسال رقم العملية من رحلة نوفا (بلا amount_usd): بطاقة
    «جارٍ التحقق» تحمل بديل المبلغ «يُحدَّد تلقائياً»، والصف يُنشأ
    **بالسعر المثبّت من الرحلة** (fx_rate_pinned يُمرَّر — ائتمان بسعر
    البطاقة المعروضة داخل نافذة ساعتين، عقد V19/D-4 نفسه)."""
    from types import SimpleNamespace

    from modules.wallet.handlers import deposit_auto as da
    from services import deposit_auto_service as das

    created: dict = {}

    async def _fake_dep(**kw):
        created.update(kw)
        return SimpleNamespace(id=312, **kw)

    monkeypatch.setattr(
        da.db_manager if hasattr(da, "db_manager") else _dbm_mod(),
        "get_or_create_auto_deposit", lambda *a, **kw: _fake_dep(**kw))

    from database.manager import db_manager as _dbm
    monkeypatch.setattr(_dbm, "get_or_create_auto_deposit",
                        lambda *a, **kw: _fake_dep(**kw))
    monkeypatch.setattr(_dbm, "mark_deposit_txtry",
                        AsyncMock(return_value=None))

    async def _fake_verify(deposit, raw, user, bot=None, attempt=1,
                           gsm=None):
        return das.AutoVerifyResult(outcome="NOT_FOUND", attempt=attempt)

    monkeypatch.setattr(das, "verify_and_credit", _fake_verify)

    bot = MagicMock()
    bot.edit_message_text = AsyncMock()
    msg = FakeMsg("288100001")
    st = FakeState({"tsa_path": "auto", "tsa_provider": "tsa_syriatel",
                    "method_name": "سيريتيل كاش", "tsa_gsm": "0992601782",
                    "tsa_currency": "SYP", "tsa_nf_attempt": 0,
                    "fx_rate_pinned": "155",
                    "journey_card_chat_id": 555, "journey_card_msg_id": 999})
    await da.tsa_auto_tx_step(msg, st, make_customer(), bot=bot)

    # الصف: مبلغ صفر + ل.س + التناوب + السعر المثبّت المُمرَّر
    assert created["amount_cents"] == 0
    assert created["currency"] == "SYP"
    assert created["provider_gsm"] == "0992601782"
    assert created["fx_rate_pinned"] == "155"
    # البطاقة: بديل المبلغ (لا 0.00$)
    edits = bot.edit_message_text.await_args_list
    assert edits
    verifying_text = edits[0].kwargs["text"]
    assert "يُحدَّد تلقائياً من عملية التحويل" in verifying_text
    assert "0.00$" not in verifying_text


# ══ N-7: RBAC — تسجيل الكولباك الجديد في الموضعين ═════════════════════════

def test_n7_rbac_tsa_verify_payment_registered():
    """[V21 — عرف RBAC-SYNC] tsa_verify_payment مسجل في PREFIX_PERMISSION_MAP
    (None = عام داخل FSM المستخدم) وفي USER_BROWSE_PREFIXES بالميدلوير —
    صفر DENIED للمستخدم العادي."""
    import importlib.util
    import sys
    from pathlib import Path

    # Some middleware tests temporarily install a test-only package at this
    # import name. Load the production package by path, independent of order.
    production_path = (Path(__file__).resolve().parents[2] / "middlewares").resolve()
    for name in tuple(sys.modules):
        if name == "middlewares" or name.startswith("middlewares."):
            sys.modules.pop(name, None)
    spec = importlib.util.spec_from_file_location(
        "middlewares", production_path / "__init__.py",
        submodule_search_locations=[str(production_path)])
    package = importlib.util.module_from_spec(spec)
    sys.modules["middlewares"] = package
    spec.loader.exec_module(package)

    from services.permission_service import permission_service
    from middlewares.auth import AdminMiddleware

    assert "tsa_verify_payment" in permission_service.PREFIX_PERMISSION_MAP
    assert permission_service.PREFIX_PERMISSION_MAP["tsa_verify_payment"] is None
    assert permission_service.get_permission_for_callback(
        "tsa_verify_payment") is None        # PUBLIC لا UNKNOWN_CALLBACK
    assert "tsa_verify_payment" in AdminMiddleware.USER_BROWSE_PREFIXES


# ══ N-8: تعادل i18n للمفاتيح الجديدة ══════════════════════════════════════

def test_n8_new_keys_parity_ar_en():
    """[V21 — التعادل الصارم] مفاتيح نوفا الأربعة موجودة بنفس العدد في
    ar/en (يحرسها عدّاد التعادل العام — هنا وجوداً وقيمة غير فارغة)."""
    import json
    from pathlib import Path
    root = Path(__file__).resolve().parents[2] / "utils" / "locales"
    ar = json.loads((root / "ar.json").read_text(encoding="utf-8"))
    en = json.loads((root / "en.json").read_text(encoding="utf-8"))
    for k in ("btn_tsa_verify_payment", "btn_back_main_menu",
              "tsa_dep_amount_auto", "tsa_verify_toast"):
        assert ar[k].strip(), f"ar/{k} فارغ"
        assert en[k].strip(), f"en/{k} فارغ"
    assert set(ar) == set(en)                 # تعادل كامل بعد الحذف/الإضافة


def _dbm_mod():
    from database import manager
    return manager.db_manager
