"""tests/tsa/test_v213_field_fixes.py — [V21.3] حراس بلاغ الميدان.

بلاغ المالك 2026-12-09 (بلقطتي شاشة من محادثة الزبون):
  1. «عند قبول دفع شحن تلقائي من قبل المزود البوت يصبح عشوائي و ترسل
     العديد من الازرار كما هو موضح بالصور المرفقة» — اللقطتان تثبتان:
     بطاقة رحلة عالقة عند «⏳ جارٍ التحقق…» بأزرار الرحلة + رسالة «تحديث
     الرصيد» + إيصال ثالث بلوحة رئيسية من 5 صفوف.
  2. «عند اضافة مثلا اكثر من رقم سرتيل كاش عند المزود … يجب ان يظهر له
     اكثر من رقم وانحول لاي رقم كان كل ما عليه ارسال رقم عملية التحويل
     فقط و البوت بنفسه يجب ان يعرف لاي كود تابع ويتحقق من العملية».

الحراس:
  * K-1 جذر الفوضى: journey_card_edit يستدعي bot.edit_message_text بوسائط
    كلمات مفتاحية **حصراً** (كان موضعياً — text أول توقيع aiogram — فكان
    يرمي في كل تحرير ويسقط لفرع «بطاقة بديلة» = رسالة جديدة بكل خطوة).
  * K-2 سطر «الاعتماد التلقائي» مرة واحدة في بطاقة «جارٍ التحقق» (كان
    مضاعفاً حرفياً في لقطة الميدان).
  * K-3 المسار الحي بلا إشعار «تحديث الرصيد» منفصل (الإيصال الموحّد هو
    إخطار الزبون) — المصالحة (system=True) تحتفظ به (لا إيصال هناك).
  * K-4 التحقق المروح (وحدة نقية): المفضل أولاً ثم البقية · العثور في
    الحساب الثاني · صادر على أي حساب = توقف فوري · بلا حسابات موجهة =
    نداء واحد على الوجهة الرئيسية.
  * K-5 تكامل: verify_and_credit يعثر على المال في الحساب الثاني (الزبون
    حوّل لغير كود الرحلة) ويسجّل الحساب القابض على الصف.
  * K-6 صادر على الحساب الأول → REJECTED_CHECK (لا ائتمان سحب أبداً).
  * K-7 المصالحة تستهلك المروحة نفسها (عقد نصي — نمط test_v181_text_contract).
  * K-8 i18n: مفتاح الافتتاحية المتعددة + نص الملاحظة الجديد بالعربية
    والإنجليزية معاً.

العدة: نمط test_v21_nova_journey.py الحرفي (FakeCb/FakeMsg/FakeState +
patch_settings_store) + نداءات httpx.MockTransport الحقيقية لمحرك
verify_and_credit (نمط test_deposit_auto.py) — بلا شبكة إطلاقاً.
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx

from database.constants import DepositStatus
from database.models import PendingDeposit, User
from services import deposit_auto_service as das
from services.deposit_auto_service import (
    OUTCOME_COMPLETED,
    OUTCOME_REJECTED_CHECK,
)
from tests.tsa.conftest import make_client


async def set_kv(monkeypatch, values: dict):
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, values)


def make_customer(uid: int = 911):
    from database.constants import UserRole
    return User(telegram_id=uid, username="cust", language="ar",
                role=UserRole.USER, balance=0)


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


# ══ K-1: جذر الفوضى — وسائط كلمات مفتاحية حصراً ═══════════════════════════

async def test_k1_journey_card_edit_keyword_args_only():
    """[V21.3-F1 — جذر بلاغ الميدان] التحرير في المكان يجب أن يستدعي
    ``bot.edit_message_text`` بوسائط كلمات مفتاحية (text/chat_id/message_id)
    — صفر وسائط موضعية. النداء القديم كان موضعياً: توقيع aiogram 3.x يضع
    ``text`` أولاً فكانت الرحلة تسقط لفرع «بطاقة بديلة» عند كل خطوة (رسالة
    جديدة بكيبورد خاص) — كومة الأزرار في اللقطات حرفياً. كذلك: نجاح
    التحرير = صفر ``answer`` (لا رسائل جديدة)."""
    from modules.wallet.handlers.deposit_auto_parse import journey_card_edit

    bot = MagicMock()
    bot.edit_message_text = AsyncMock(return_value=True)
    msg = FakeMsg("288100001")
    st = FakeState({"journey_card_chat_id": 555, "journey_card_msg_id": 999})

    ok = await journey_card_edit(bot, st, msg, "نص البطاقة",
                                 reply_markup=None)
    assert ok is True
    call = bot.edit_message_text.await_args
    assert call.args == ()                      # صفر وسائط موضعية (جذر الفوضى)
    assert call.kwargs["text"] == "نص البطاقة"
    assert call.kwargs["chat_id"] == 555 and call.kwargs["message_id"] == 999
    assert msg.answer.await_args_list == []     # لا بطاقة بديلة أبداً


# ══ K-2: سطر الاعتماد مرة واحدة في «جارٍ التحقق» ═══════════════════════════

async def test_k2_verifying_card_auto_note_once(monkeypatch):
    """[V21.3-F2 — لقطة الميدان] بطاقة «جارٍ التحقق» كانت تحمل سطر «⏱️
    الاعتماد التلقائي عادةً خلال أقل من دقيقة» **مكرراً حرفياً** (قالب
    tsa_dep_enter_tx يحمله أصلاً + كان يُلحق tsa_dep_card_auto_note ثانية).
    الآن: مرة واحدة بالضبط."""
    from modules.wallet.handlers import deposit_auto as da
    from database.manager import db_manager as _dbm

    async def _fake_dep(**kw):
        return SimpleNamespace(id=77, **kw)

    monkeypatch.setattr(_dbm, "get_or_create_auto_deposit",
                        lambda *a, **kw: _fake_dep(**kw))
    monkeypatch.setattr(_dbm, "mark_deposit_txtry",
                        AsyncMock(return_value=None))
    monkeypatch.setattr(_dbm, "bump_txtry_not_found",
                        AsyncMock(return_value=1))

    async def _fake_verify(deposit, raw, user, bot=None, attempt=1,
                           gsm=None):
        return das.AutoVerifyResult(outcome="NOT_FOUND", attempt=attempt)

    monkeypatch.setattr(das, "verify_and_credit", _fake_verify)

    bot = MagicMock()
    bot.edit_message_text = AsyncMock()
    st = FakeState({"tsa_path": "auto", "tsa_provider": "tsa_syriatel",
                    "method_name": "سيريتيل كاش", "tsa_gsm": "0992601782",
                    "tsa_currency": "SYP", "tsa_nf_attempt": 0,
                    "journey_card_chat_id": 555, "journey_card_msg_id": 999})
    await da.tsa_auto_tx_step(FakeMsg("288100001"), st, make_customer(),
                              bot=bot)
    edits = bot.edit_message_text.await_args_list
    assert edits
    verifying = edits[0].kwargs["text"]
    assert "جارٍ التحقق" in verifying
    assert verifying.count("الاعتماد التلقائي") == 1     # مرة واحدة بالضبط


# ══ K-3: المسار الحي بلا «تحديث رصيد» منفصل ═══════════════════════════════

async def test_k3_after_commit_live_vs_system_balance_notice(monkeypatch):
    """[V21.3-F3] الإيصال الموحّد من المعالج هو إخطار الزبون الوحيد في
    المسار الحي (يحمل الرصيد الحي أصلاً — D-9)؛ المصالحة بلا معالج حي
    تحتفظ بإشعار «تحديث الرصيد» (إخطارها الوحيد). كان الزبون يتلقى
    رسالتين متتاليتين بنفس الأرقام فوق بطاقة ثالثة عالقة."""
    import config.settings as settings_mod
    monkeypatch.setattr(settings_mod, "LOG_CHANNEL_ID", None)

    from services import deposit_auto_notify as dan
    from services.notification_service import notification_service as ns
    from services.referral_service import referral_service as ref_inst

    calls: list[int] = []

    async def _fake_balance(bot, uid, cents, *a, **kw):
        calls.append(uid)

    monkeypatch.setattr(ns, "notify_balance_change", _fake_balance)
    monkeypatch.setattr(ref_inst, "distribute_commission_on_deposit",
                        AsyncMock())

    dep = SimpleNamespace(id=9, user_id=501, provider="tsa_syriatel",
                          amount_cents=0, currency="SYP",
                          raw_amount_text="")
    res = das.AutoVerifyResult(outcome="COMPLETED", final_cents=100,
                               currency="SYP")
    bot = MagicMock()

    await dan._after_commit(dep, "TX9", res, bot, system=False)
    assert calls == []                  # المسار الحي: الإيصال هو الإخطار

    await dan._after_commit(dep, "TX9", res, bot, system=True)
    assert calls == [501]               # المصالحة: الإخطار الوحيد للزبون


# ══ K-4: التحقق المروح (وحدة نقية) ═════════════════════════════════════════

class _FakeProvider:
    """مزوّد وهمي: found_map = gsm → tx (None = غير موجودة)."""

    def __init__(self, found_map: dict, rejects: dict | None = None):
        self.found_map = found_map
        self.rejects = rejects or {}
        self.calls: list[str] = []
        self.last_reject_reason = None

    async def find_syriatel_tx(self, tx_id: str, gsm: str):
        self.calls.append(gsm)
        self.last_reject_reason = self.rejects.get(gsm)
        return self.found_map.get(gsm)


async def _patch_eligible(monkeypatch, entries):
    from services import deposit_readiness as dr

    async def _entries():
        return list(entries)

    monkeypatch.setattr(dr, "syriatel_eligible_accounts", _entries)


async def test_k4_fanout_order_preferred_first_then_all(monkeypatch):
    """[V21.3/D-1] ترتيب البحث: حساب الرحلة المفضل أولاً ثم كل المؤهلة
    بلا تكرار — والعملية تُعثر في الحساب الثاني (الزبون حوّل لغير كود
    رحلته) فيُعاد مع رقم الحساب القابض."""
    await _patch_eligible(monkeypatch, [
        ("0991111111", "CODE1"), ("0992222222", "CODE2")])
    from services.deposit_account_search import find_syriatel_tx_any_account

    provider = _FakeProvider({"0992222222": "TX"})
    tx, matched, reject = await find_syriatel_tx_any_account(
        provider, "SY9", "0991111111")
    assert tx == "TX" and matched == "0992222222" and reject is None
    assert provider.calls == ["0991111111", "0992222222"]   # المفضل أولاً


async def test_k4_fanout_outgoing_stops_immediately(monkeypatch):
    """[V21.3/D-1 · D12] صادر على أي حساب = إشارة احتيال حتمية (سحب قُدّم
    إيداعاً) → توقف فوري بعد أول حساب (لا مزيد من النداءات)."""
    await _patch_eligible(monkeypatch, [
        ("0991111111", "CODE1"), ("0992222222", "CODE2")])
    from services.deposit_account_search import find_syriatel_tx_any_account

    provider = _FakeProvider({}, rejects={"0991111111": "outgoing"})
    tx, matched, reject = await find_syriatel_tx_any_account(
        provider, "SY9", "0991111111")
    assert (tx, matched, reject) == (None, None, "outgoing")
    assert provider.calls == ["0991111111"]          # نداء واحد فقط


async def test_k4_fanout_no_accounts_single_main_destination_call(monkeypatch):
    """[V21.3/D-1 — توافق ما قبل V8] بلا حسابات موجهة إطلاقاً (لا رئيسي
    مكتمل ولا إضافية): نداء واحد بوجهة المزوّد الرئيسية (gsm="") كما كان
    دائماً — الرحلات القديمة والاختبارات القائمة لا تتغير."""
    await _patch_eligible(monkeypatch, [])
    from services.deposit_account_search import find_syriatel_tx_any_account

    provider = _FakeProvider({"": "TX"})
    tx, matched, reject = await find_syriatel_tx_any_account(
        provider, "SY9", "")
    assert tx == "TX"
    assert provider.calls == [""]                     # نداء واحد (الرئيسية)


# ══ K-5: تكامل المحرك — المال في الحساب الثاني ═════════════════════════════

async def _make_user_row(uid: int) -> User:
    from database.manager import db_manager
    async with db_manager.get_session() as session:
        user = User(telegram_id=uid, username=f"u{uid}", balance=0)
        session.add(user)
        await session.commit()
        return user


async def test_k5_verify_finds_money_on_second_account(monkeypatch):
    """[V21.3/D-1 — عقد الميدان الحرفي] زبون حوّل إلى الحساب الثاني (كود
    CODE2) بينما رحلته عُرضت بالكود الأول: رقم العملية يُعثر عليه عبر
    البحث المروح، الإيداع يُقيّد COMPLETED، والحساب القابض يُسجَّل على
    الصف (الأدمن يرى أي رقم من أرقام المتجر قبض)."""
    await set_kv(monkeypatch, {
        "tsa_shadow_mode": "false", "dollar_rate": "1250000",
        "tsa_syriatel_gsm": "0991111111",
        "tsa_syriatel_cash_code": "CODE1",
        "tsa_syriatel_accounts": json.dumps(
            [{"gsm": "0992222222", "code": "CODE2"}]),
    })
    from datetime import datetime, timezone

    user = await _make_user_row(507)
    from database.manager import db_manager
    dep = await db_manager.get_or_create_auto_deposit(
        user_id=user.telegram_id, provider="tsa_syriatel",
        amount_cents=0, method_name="سيريتيل كاش",
        currency="SYP", raw_amount_text="")

    seen_gsms: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        gsm = str(request.url.params.get("gsm") or "")   # QUERY (لا جسم)
        seen_gsms.append(gsm)
        if gsm == "0992222222":
            return httpx.Response(200, json={
                "found": True, "history_type": "incoming", "status": "1",
                "tran_id": "SY9", "amount": "482500", "currency": "SYP",
                "datetime": datetime.now(timezone.utc).isoformat(),
                "from_name": "x"})
        return httpx.Response(200, json={"found": False})

    class _Bot:
        async def send_message(self, *a, **kw):
            return SimpleNamespace(message_id=1)

    res = await das.verify_and_credit(dep, "SY9", user, bot=_Bot(),
                                      client=make_client(handler))
    assert res.outcome == OUTCOME_COMPLETED
    assert res.final_cents == 3860            # 482500/12500 → 3860 سنتاً (C-3)
    # البحث مروح: الحساب الأول (not found) ثم الثاني (found)
    assert seen_gsms == ["0991111111", "0992222222"]
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, dep.id)
        assert row.status == DepositStatus.COMPLETED
        assert row.provider_gsm == "0992222222"     # الحساب القابض مسجَّل


# ══ K-6: صادر على الحساب الأول → رفض صادر ══════════════════════════════════

async def test_k6_outgoing_on_first_account_rejected(monkeypatch):
    """[V21.3/D-1 · D12] عملية صادرة على الحساب الأول: رفض صادر فوري
    (REJECTED_CHECK) — سحب قُدّم إيداعاً لا يُقيَّد أبداً مهما تعددت
    الحسابات."""
    await set_kv(monkeypatch, {
        "tsa_shadow_mode": "false", "dollar_rate": "1250000",
        "tsa_syriatel_gsm": "0991111111",
        "tsa_syriatel_cash_code": "CODE1",
        "tsa_syriatel_accounts": json.dumps(
            [{"gsm": "0992222222", "code": "CODE2"}]),
    })
    user = await _make_user_row(508)
    from database.manager import db_manager
    dep = await db_manager.get_or_create_auto_deposit(
        user_id=user.telegram_id, provider="tsa_syriatel",
        amount_cents=0, method_name="سيريتيل كاش",
        currency="SYP", raw_amount_text="")

    def handler(request: httpx.Request) -> httpx.Response:
        gsm = str(request.url.params.get("gsm") or "")   # QUERY (لا جسم)
        if gsm == "0991111111":
            return httpx.Response(200, json={
                "found": True, "history_type": "outgoing", "status": "1",
                "tran_id": "SY6", "amount": "1000", "currency": "SYP"})
        return httpx.Response(200, json={"found": False})

    res = await das.verify_and_credit(dep, "SY6", user, bot=None,
                                      client=make_client(handler))
    assert res.outcome == OUTCOME_REJECTED_CHECK
    assert res.reject_reason == "outgoing"


# ══ K-7: المصالحة تستهلك المروحة نفسها (عقد نصي) ════════════════════════════

def test_k7_reconcile_consumes_fanout_text_contract():
    """[V21.3/D-1 — نمط test_v181_text_contract] المصالحة (tsa_jobs) تستهلك
    find_syriatel_tx_any_account (المقياس نفسه للمسارين) — الاستدعاء
    الأحادي القديم find_syriatel_tx(tx_id, row_gsm) سقط من المصدر."""
    from pathlib import Path

    src = (Path(__file__).resolve().parents[2] / "scheduler" / "tsa_jobs.py"
           ).read_text(encoding="utf-8")
    assert "find_syriatel_tx_any_account" in src
    assert "find_syriatel_tx(tx_id, row_gsm" not in src   # الأحادي سقط


# ══ K-8: i18n — الافتتاحية المتعددة بالعربية والإنجليزية ══════════════════

def test_k8_i18n_multi_intro_and_note_texts():
    """[V21.3/D-1 — التعادل الصارم] tsa_dep_intro_syriatel_multi موجود
    بالعربية والإنجليزية بنفس المعاملات (codes/rate/min_usd/min_syp)،
    ونص tsa_dep_cards_note صار عهد «أي كود» في اللغتين (عبار التناوب
    القديم «قد يختلف كود المتجر» سقط)."""
    import json as _json
    from pathlib import Path

    root = (Path(__file__).resolve().parents[2] / "utils" / "locales")
    ar = _json.loads((root / "ar.json").read_text(encoding="utf-8"))
    en = _json.loads((root / "en.json").read_text(encoding="utf-8"))
    assert set(ar) == set(en)                       # تعادل كامل
    for data in (ar, en):
        assert "{codes}" in data["tsa_dep_intro_syriatel_multi"]
        assert "{rate}" in data["tsa_dep_intro_syriatel_multi"]
        assert "{min_usd}" in data["tsa_dep_intro_syriatel_multi"]
        assert "{min_syp}" in data["tsa_dep_intro_syriatel_multi"]
    assert "أي" in ar["tsa_dep_intro_syriatel_multi"]
    assert "أي" in ar["tsa_dep_cards_note"]
    assert "قد يختلف" not in ar["tsa_dep_cards_note"]
    assert "any" in en["tsa_dep_cards_note"].lower()
    assert "differ between visits" not in en["tsa_dep_cards_note"].lower()
