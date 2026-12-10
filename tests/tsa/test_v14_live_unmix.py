"""tests/tsa/test_v14_live_unmix.py — [V14-LIVE-UNMIX] بطارية الجولة.

الجذور التي أثبتها الفحص (بلاغ المالك 2026-12-05) وتُحرس هنا:
  1. **غلاف الردود الحية**: الوثائق الحية (tsa-api.com/api/docs، عاينت
     2026-12-05) تُغلِّف ``{success, data: {found, transaction: {...}}}``
     بينما القارئ القديم فحص ``found`` في **جذر** الرد — فكان **كل** تحقق
     يُقرأ «غير موجودة» → 3 محاولات → تحويل يدوي مبهم (بلاغ المالك
     حرفياً). هنا: الغلاف الحي يُفك ويُقرأ بنجاح لشام وسيريتيل.
  2. **فصل اليدوي عن التلقائي [V14-UNMIX]**: الثالثة تُغلق الرحلة نظامياً
     (REJECTED + إشعار قناة **بلا أزرار** ودود kontekst كامل) — لا تحويل
     لمسار الصورة؛ 502/503 يبقي PENDING مع TXTRY تعيده المصالحة.
  3. **علامة TXTRY يكتبها المعالج** — كانت المهمة المجدولة ميتة بلا كاتب.
  4. **طوابير الأدمن**: صف الرحلة الجارية بلا أزرار حسم؛ صف TXTRY يعرض
     رقم العملية الحقيقي لزر إعادة التحقق.
  5. **كريبتو**: جسم white-label يحمل ``pay_currency`` الحية + قراءة
     أسماء حقول الرد المتسامحة.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx

from database.constants import DepositStatus
from database.manager import db_manager
from database.models import PendingDeposit, User
from services import deposit_auto_service as das
from services.deposit_auto_service import (
    OUTCOME_ERROR,
    OUTCOME_NOT_FOUND_FINAL,
    OUTCOME_UPSTREAM,
)
from tests.tsa.conftest import make_client

# ── عدة الغلاف الحي (توثيق tsa-api.com/api/docs الحرفي) ─────────────────────


def live_sham_found(amount="8500", currency="SYP") -> dict:
    """رد شام الحي: found + transaction تحت data (الوثائق الحية حرفياً)."""
    return {
        "success": True,
        "data": {
            "found": True,
            "transaction": {
                "tran_id": "288100001",
                "from_name": "Sender",
                "to_name": "Receiver",
                "currency": currency,
                "amount": amount,
                "datetime": (datetime.now(timezone.utc)
                             - timedelta(minutes=5)).strftime(
                                 "%Y-%m-%d %H:%M:%S"),
                "account": "b7c2d1e0f9a84b5632109876fedcba98",
                "note": "",
            },
            "account": {"account_address": "a8f3e2b1c9d04f5678901234abcdef01"},
        },
    }


def live_sham_not_found() -> dict:
    return {"success": True, "data": {"found": False}}


def live_syriatel_found(amount="482500", history_type="incoming",
                        status="1") -> dict:
    """رد سيريتيل الحي: أسماء الحقول مختلفة (transaction_no/date/from)."""
    return {
        "success": True,
        "data": {
            "found": True,
            "transaction": {
                "transaction_no": "600100002",
                "date": (datetime.now(timezone.utc)
                         - timedelta(minutes=5)).strftime(
                             "%Y-%m-%d %H:%M:%S"),
                "from": "09440000002",
                "to": "09330000001",
                "amount": amount,
                "fee": "0",
                "channel": "أقرب إليك",
                "status": status,
                "history_type": history_type,
            },
            "account": {"gsm": "09330000001"},
        },
    }


def live_sham_balances() -> dict:
    """رصيد شام الحي: مصفوفة balances بعملات متعددة (SYP/USD/EUR)."""
    return {
        "success": True,
        "data": {
            "account_address": "a8f3e2b1c9d04f5678901234abcdef01",
            "balances": [
                {"currency": "USD", "balance": 0.05},
                {"currency": "SYP", "balance": 6880},
                {"currency": "EUR", "balance": 0},
            ],
        },
    }


async def set_kv(monkeypatch, values: dict):
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, values)


async def make_user(uid: int) -> User:
    async with db_manager.get_session() as session:
        user = User(telegram_id=uid, username=f"v14_{uid}", balance=0)
        session.add(user)
        await session.commit()
        return user


async def make_deposit(uid: int, cents: int = 1000,
                       provider: str = "tsa_sham") -> PendingDeposit:
    return await db_manager.get_or_create_auto_deposit(
        user_id=uid, provider=provider, amount_cents=cents,
        method_name="شام كاش", currency="USD", raw_amount_text="10")


class FakeBot:
    def __init__(self):
        self.sent: list[tuple[int, str, object]] = []

    async def send_message(self, chat_id, text, parse_mode=None,
                           reply_markup=None):
        self.sent.append((chat_id, text, reply_markup))
        return type("M", (), {"message_id": 777})()


# ── (1) الغلاف الحي: شام ────────────────────────────────────────────────────

async def test_v14_sham_live_envelope_found_and_fields():
    """الرد الحي (data.found + data.transaction) يُقرأ نجاحاً — القارئ
    القديم كان يعيد None دائماً (found من الجذر) فيسقط كل رحلة شام يدوية."""
    client = make_client(
        lambda r: httpx.Response(200, json=live_sham_found()))
    tx = await client.find_sham_tx("288100001")
    assert tx is not None, "الغلاف الحي لم يُفك — علة الجذر عائدة!"
    assert tx.tran_id == "288100001"
    assert tx.amount == Decimal("8500")
    assert tx.currency == "SYP"
    assert tx.from_name == "Sender"


async def test_v14_sham_live_envelope_not_found():
    client = make_client(lambda r: httpx.Response(
        200, json=live_sham_not_found()))
    assert await client.find_sham_tx("288100001") is None


async def test_v14_sham_flat_compat_still_works():
    """توافق الشكل المسطح القديم (الاختبارات التاريخية) يبقى سليماً."""
    client = make_client(lambda r: httpx.Response(200, json={
        "found": True, "tran_id": "TX9", "amount": "100",
        "currency": "SYP", "datetime": "2026-12-01T10:00:00+00:00",
        "from_name": "x"}))
    tx = await client.find_sham_tx("TX9")
    assert tx is not None and tx.amount == Decimal("100")


# ── (2) الغلاف الحي: سيريتيل (أسماء حروف مختلفة + الشرط الثلاثي) ───────────

async def test_v14_syriatel_live_envelope_field_names():
    """الحي يستخدم transaction_no/date/from — الخريطة المتسامحة تقرأها."""
    client = make_client(lambda r: httpx.Response(
        200, json=live_syriatel_found()))
    tx = await client.find_syriatel_tx("600100002")
    assert tx is not None
    assert tx.amount == Decimal("482500")
    assert tx.currency == "SYP"
    assert tx.from_name == "09440000002"
    assert client.last_reject_reason is None


async def test_v14_syriatel_live_envelope_outgoing_rejected():
    client = make_client(lambda r: httpx.Response(200, json=live_syriatel_found(
        history_type="outgoing")))
    assert await client.find_syriatel_tx("600100002") is None
    assert client.last_reject_reason == "outgoing"


async def test_v14_syriatel_live_envelope_status_zero():
    client = make_client(lambda r: httpx.Response(200, json=live_syriatel_found(
        status="0")))
    assert await client.find_syriatel_tx("600100002") is None
    assert client.last_reject_reason == "status=0"


# ── (3) رصيد شام الحي: مصفوفة عملات ────────────────────────────────────────

async def test_v14_sham_balances_live_envelope():
    client = make_client(lambda r: httpx.Response(
        200, json=live_sham_balances()))
    balances = await client.sham_balances()
    assert balances == {"USD": Decimal("0.05"), "SYP": Decimal("6880"),
                        "EUR": Decimal("0")}
    # التوافق: sham_balance() يعيد جزء الليرة
    assert await client.sham_balance() == Decimal("6880")


async def test_v14_sham_balance_flat_compat():
    client = make_client(lambda r: httpx.Response(200, json={"balance": 0.05}))
    assert await client.sham_balance() == Decimal("0.05")


# ── (4) كريبتو: pay_currency الحية في جسم white-label ──────────────────────

# [V18/PHASE_4/D-7] حارس pay_currency لwhite-label حُذف مع البوابة.
async def test_v14_not_found_final_closes_row_and_no_buttons(monkeypatch):
    """الثالثة: صف REJECTED (tsa_not_found_final) + إشعار قناة معلوماتي
    **بلا أي زر قبول** يحمل السياق كاملاً (مستخدم/مزوّد/عملية/سبب معبّىء)."""
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false",
                               "dollar_rate": "1250000"})
    import config.settings as _cfg
    monkeypatch.setattr(_cfg, "LOG_CHANNEL_ID", -100999, raising=False)
    user = await make_user(1410)
    dep = await make_deposit(user.telegram_id)
    client = make_client(lambda r: httpx.Response(
        200, json=live_sham_not_found()))
    bot = FakeBot()
    res = await das.verify_and_credit(dep, "NFX", user, bot=bot,
                                       client=client, attempt=3)
    assert res.outcome == OUTCOME_NOT_FOUND_FINAL
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, dep.id)
        assert row.status == DepositStatus.REJECTED
        assert "tsa_not_found_final" in str(row.admin_message)
    # إشعار القناة معلوماتي بلا أزرار وبسياق كامل
    assert bot.sent, "لم يصل إشعار للقناة"
    _, text, markup = bot.sent[0]
    assert markup is None, "الإشعار يحمل أزراراً — عاد القرار المالي بلا تحقق!"
    assert str(user.telegram_id) in text and "tsa_sham" in text
    assert "NFX" in text and "{reason}" not in text
    assert "لا يوجد إجراء مطلوب" in text or "No action required" in text


async def test_v14_upstream_keeps_pending_and_audits(monkeypatch):
    """502/503: الصف يبقى PENDING (تعيده المصالحة) — لا تحويل يدوي ولا
    أزرار قبول؛ التوثيق يُسجل للأدمن."""
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false",
                               "dollar_rate": "1250000"})
    user = await make_user(1411)
    dep = await make_deposit(user.telegram_id)
    await db_manager.mark_deposit_queue_reason(dep.id, "TXTRY|UP1")
    client = make_client(lambda r: httpx.Response(503, json={}))
    bot = FakeBot()
    res = await das.verify_and_credit(dep, "UP1", user, bot=bot, client=client)
    assert res.outcome == OUTCOME_UPSTREAM
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, dep.id)
        assert row.status == DepositStatus.PENDING, (
            "502/503 أغلق الصف — المصالحة لن تجد ما تعيده")
    assert bot.sent == [], "رسالة قناة عند عابر واحد — سبام لا داعي له"


async def test_v14_fx_invalid_queues_verified_row_not_vague_buttons(monkeypatch):
    """سعر صرف غير صالح والمال متحقق فعلاً → طابور «مُتحقَّق مسبقاً»
    (TSAV|fx_invalid|...|tx) مع سطر قناة **بأزرار الحسم** (المال حقيقي)
    — لا رسالة مبهمة بلا سياق."""
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false",
                               "dollar_rate": "0"})
    import config.settings as _cfg
    monkeypatch.setattr(_cfg, "LOG_CHANNEL_ID", -100999, raising=False)
    user = await make_user(1412)
    dep = await make_deposit(user.telegram_id)
    client = make_client(lambda r: httpx.Response(
        200, json=live_sham_found()))
    bot = FakeBot()
    res = await das.verify_and_credit(dep, "FX1", user, bot=bot, client=client)
    assert res.outcome == OUTCOME_ERROR
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, dep.id)
        assert row.status == DepositStatus.PENDING
        assert str(row.admin_message).startswith("TSAV|fx_invalid|")
        assert "FX1" in str(row.admin_message), (
            "العلامة بلا رقم العملية — زر إعادة التحقق سيفشل")
    assert bot.sent and bot.sent[0][2] is not None, (
        "المال متحقق — أزرار الحسم مطلوبة هنا")
    assert str(user.telegram_id) in bot.sent[0][1]


# ── (6) TXTRY يُكتب قبل النداء — المصالحة تعمل فعلاً ──────────────────────

async def test_v14_handler_writes_txtry_before_verify(monkeypatch):
    """المعالج يكتب TXTRY|{tx} قبل verify_and_credit — بدلها كانت مهمة
    المصالحة (60ث) ميتة فعلياً بلا كاتب واحد للعلامة."""
    from modules.wallet.handlers import deposit_auto as da

    written = {}

    # [V20-P5/D-5] الفيك يحاكي دلالة mark_deposit_txtry (يبني TXTRY|{tx}
    # كما يفعل المستودع — الوسم القبلي للعدّاد الموحّد).
    async def fake_mark(deposit_id, tx):
        written[deposit_id] = f"TXTRY|{tx}"

    async def fake_get_or_create(**kw):
        return SimpleNamespace(id=4242, **kw)

    async def fake_verify(deposit, raw, user, bot=None, attempt=1,
                          client=None, gsm=None):
        return SimpleNamespace(outcome="NOT_FOUND", tx_id=raw)

    from database.manager import db_manager as _dbm
    monkeypatch.setattr(_dbm, "get_or_create_auto_deposit",
                        lambda *a, **kw: fake_get_or_create(**kw))
    # [V20-P5/D-5 — تحديث التوقع بإسناد العدّاد الموحّد، لا تمرير فشل]:
    # الوسم القبلي صار عبر mark_deposit_txtry (يحفظ عدّاد NF للرقم نفسه —
    # لا تصفير عند إعادة التقديم) — نفس العلامة TXTRY|{tx} للعلامة الجديدة.
    monkeypatch.setattr(_dbm, "mark_deposit_txtry", fake_mark)
    monkeypatch.setattr(das, "verify_and_credit", fake_verify)

    class _Msg:
        text = "288100001"
        answer = AsyncMock()

    class _State:
        def __init__(self):
            self.data = {"tsa_provider": "tsa_sham", "amount_usd": "10",
                         "method_name": "شام كاش", "tsa_nf_attempt": 0}

        async def get_data(self):
            return dict(self.data)

        async def update_data(self, **kw):
            self.data.update(kw)

        async def set_state(self, st):
            pass

        async def clear(self):
            self.data.clear()

    await da.tsa_auto_tx_step(_Msg(), _State(),
                              MagicMock(telegram_id=1413, language="ar"),
                              bot=MagicMock())
    assert written.get(4242) == "TXTRY|288100001", (
        "علامة TXTRY لم تُكتب قبل النداء — المصالحة ما زالت ميتة")


# ── (7) نظافة الرحلات المتروكة (المصالحة تُغلقها بعد 30 د) ─────────────────

async def test_v14_reconcile_closes_stale_journey_rows(monkeypatch):
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false",
                               "dollar_rate": "1250000"})
    from scheduler.tsa_jobs import reconcile_pending_tsa_deposits
    user = await make_user(1414)
    journey_dep = await make_deposit(user.telegram_id)      # بلا علامة
    waiting_dep = await make_deposit(user.telegram_id, provider="tsa_syriatel")
    await db_manager.mark_deposit_queue_reason(waiting_dep.id,
                                               "TXTRY|LATE1")
    from sqlalchemy import update
    old = datetime.now(timezone.utc) - timedelta(minutes=45)
    async with db_manager.get_session() as session:
        await session.execute(
            update(PendingDeposit).where(PendingDeposit.id == journey_dep.id)
            .values(created_at=old))
        await session.execute(
            update(PendingDeposit).where(PendingDeposit.id == waiting_dep.id)
            .values(created_at=old))
        await session.commit()
    # المزوّد يرد دائماً غير موجودة — waiting يبقى للإعادة التلقائية
    monkeypatch.setattr(
        "services.tsa_client.get_tsa_client",
        lambda: make_client(lambda r: httpx.Response(
            200, json=live_sham_not_found())))
    await reconcile_pending_tsa_deposits(FakeBot())
    async with db_manager.get_session() as session:
        row_j = await session.get(PendingDeposit, journey_dep.id)
        row_w = await session.get(PendingDeposit, waiting_dep.id)
        assert row_j.status == DepositStatus.REJECTED, (
            "رحلة متروكة 45 د لم تُغلق — «قيد الانتظار الوهمية» يعود")
        assert "tsa_journey_stale" in str(row_j.admin_message)
        assert row_w.status == DepositStatus.PENDING, (
            "صف TXTRY أُغلق — المصالحة فقدت صفوفها المنتظرة")


# ── (8) تصنيف الطوابير وزر إعادة التحقق بالرقم الحقيقي ─────────────────────

async def test_v14_row_category_and_tx_of_marker():
    from modules.admin.handlers import admin_pay_queues as q
    journey = SimpleNamespace(provider="tsa_sham", admin_message=None)
    waiting = SimpleNamespace(provider="tsa_sham",
                              admin_message="TXTRY|288100001")
    review = SimpleNamespace(provider="tsa_sham",
                              admin_message="TSAV|over_cap|5000|888100001")
    underpaid = SimpleNamespace(provider="tsa_crypto",
                                admin_message="UNDERPAID|r=5|t=TRK9")
    crypto = SimpleNamespace(provider="tsa_crypto", admin_message=None)
    assert q._row_category(journey) == "journey"
    assert q._row_category(waiting) == "waiting"
    assert q._row_category(review) == "review"
    assert q._row_category(underpaid) == "review"
    assert q._row_category(crypto) == "crypto"
    # زر إعادة التحقق يستخرج الرقم الحقيقي لا نص العلامة كاملاً
    assert q._tx_of_marker(waiting) == "288100001"
    assert q._tx_of_marker(review) == "888100001", (
        "علامة TSAV بلا رقم العملية — الإصلاح ناقص")
    assert q._tx_of_marker(journey) == ""


# ── (9) خلط مسار الصورة اليدوية أُزيل من رحلة التلقائي ─────────────────────

async def test_v14_no_waiting_for_proof_after_final_failure(monkeypatch):
    """بعد الثالثة: لا تحويل إلى waiting_for_proof إطلاقاً — المسار اليدوي
    يبدأ حصراً باختيار الزبون طريقة يدوية من قائمة الإيداع."""
    from modules.wallet.handlers import deposit_auto as da
    from database.manager import db_manager as _dbm

    async def fake_get_or_create(**kw):
        return SimpleNamespace(id=1, **kw)

    async def fake_verify(deposit, raw, user, bot=None, attempt=1,
                          client=None, gsm=None):
        return SimpleNamespace(
            outcome=OUTCOME_NOT_FOUND_FINAL, tx_id=raw)

    monkeypatch.setattr(_dbm, "get_or_create_auto_deposit",
                        lambda *a, **kw: fake_get_or_create(**kw))

    async def fake_mark(*a, **kw):
        return None

    monkeypatch.setattr(_dbm, "mark_deposit_queue_reason", fake_mark)
    monkeypatch.setattr(das, "verify_and_credit", fake_verify)

    class _Msg:
        text = "288100001"
        answer = AsyncMock()

    class _State:
        def __init__(self):
            self.data = {"tsa_provider": "tsa_sham", "amount_usd": "10",
                         "method_name": "شام كاش", "tsa_nf_attempt": 2,
                         # [V20-P3/D-1] بطاقة الرحلة مخزَّنة — التحرير لا رسالة
                         "journey_card_chat_id": 555,
                         "journey_card_msg_id": 999}
            self.set_states = []

        async def get_data(self):
            return dict(self.data)

        async def update_data(self, **kw):
            self.data.update(kw)

        async def set_state(self, st):
            self.set_states.append(st)

        async def clear(self):
            self.data.clear()

    state = _State()
    bot = MagicMock()
    bot.edit_message_text = AsyncMock()
    msg = _Msg()
    await da.tsa_auto_tx_step(msg, state,
                              MagicMock(telegram_id=1415, language="ar"),
                              bot=bot)
    assert state.set_states == [], "تحول FSM بعد الإغلاق — خلط المسارات عاد"
    assert not state.data
    # [V20-P3/O-5 · D-1 — تحديث التوقع بإسناد بطاقة واحدة للخطأ، لا تمرير
    # فشل]: الثالثة تُغلق الرحلة عبر **تحرير البطاقة الختامية** — صفر
    # رسائل جديدة (بلاغ الميدان C5) — توقع answer القديم يسقط ويحل محله
    # التأكيد على تحرير البطاقة بنص الإغلاق (أُغلق/الدعم) وسطر التذكير
    # مُسقط (الرحلة أُغلقت — لا طلب رقم بعد الآن).
    assert msg.answer.await_args_list == [], "رسالة جديدة بعد الإغلاق — O-5 انكسر"
    edits = bot.edit_message_text.await_args_list
    assert edits, "لم يُحرَّر أي بطاقة"
    final_text = edits[-1].kwargs["text"]
    assert "أُغلق" in final_text and "الدعم" in final_text, (
        "تلميح الدعم غائب عن البطاقة الختامية")
    assert "أرسل «رقم العملية»" not in final_text, (
        "سطر التذكير بقي بعد الإغلاق — البطاقة الختامية تقفل الرحلة")
    kb = edits[-1].kwargs["reply_markup"]
    cbs = [b.callback_data for r in kb.inline_keyboard for b in r]
    assert "wallet:amount" not in cbs, "زر تغيير المبلغ بعد الإغلاق — رحلة انتهت"
    assert "wallet:main" in cbs


async def test_v14_error_outcome_keeps_pending_with_txtry(monkeypatch):
    """استثناء غير متوقع: الصف يبقى PENDING مع TXTRY — المصالحة تعيده،
    بلا تحويل يدوي (كان queue_manual_fallback بأزرار قبول)."""
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false",
                               "dollar_rate": "1250000"})
    user = await make_user(1416)
    dep = await make_deposit(user.telegram_id)
    await db_manager.mark_deposit_queue_reason(dep.id, "TXTRY|ERR1")

    def boom(request):
        raise RuntimeError("فشل شبكة مفاجئ")

    client = make_client(boom)
    bot = FakeBot()
    res = await das.verify_and_credit(dep, "ERR1", user, bot=bot,
                                      client=client)
    assert res.outcome == OUTCOME_ERROR
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, dep.id)
        assert row.status == DepositStatus.PENDING
    assert bot.sent == [], "أزرار/رسائل قناة عند استثناء — عاد الخلط"
