"""tests/tsa/test_v9_fin_integrity.py — [V9-FIN] حارس السلامة المالية للسحب.

أول تغطية اختبارية لمسار السحب (payout_service كان بلا أي اختبار رغم أنه
المسار المالي الوحيد الذي يُرسل المال خروجاً). البطارية تثبت بالإثبات:

  V9-FIN-1  مطالبة ذرية قبل التحويل: نداءان متزامنان (زر الأدمن × مهمة
            المجدول) = transfer واحد حصراً — المال لا يخرج مرتين.
  V9-FIN-1b نداء ثانٍ متتالٍ (PENDING منتهية) → PO_ALREADY بلا نداء خارجي.
  V9-FIN-2  استرداد idempotent: مطالبة ذرية قبل قيد الرصيد — سباق
            استردادين لا يضاعف الرصيد المعاد.
  V9-FIN-2b رفض الأدمن يسترد مرة واحدة (pre_claimed).
  V9-FIN-3  ضغطة مزدوجة على زر تأكيد السحب = رحلة واحدة (المسح قبل التنفيذ).
  V9-FIN-4  عقد E5 محفوظ: فشل غير معلوم → PROCESSING بلا retry آلي.
  V9-FIN-5  فشل معلوم → استرداد فوري + الصف FAILED + الرصيد عاد.
  V9-FIN-6  نافذة الموافقة اليدوية: الصف يبقى PENDING ولا transfer.
"""
from __future__ import annotations

import asyncio
from decimal import Decimal


from database.manager import db_manager
from database.models import FinancialLog, User, WithdrawalRequest
from services import payout_service as ps
from services.payout_service import (
    PO_ALREADY,
    PO_COMPLETED,
    PO_FAILED_REFUNDED,
    PO_PENDING_APPROVAL,
    PO_PROCESSING,
    PayoutResult,
)
from services.tsa_transfers import TsaTransferResult


class StubTransfers:
    """عميل صادر وهمي يعدّ النداءات المالية ويرفض/ينجح تحت الطلب."""

    def __init__(self, mode: str = "ok"):
        self.mode = mode
        self.transfer_calls: list[tuple[str, Decimal]] = []
        self.outgoing_calls = 0

    async def resolve_sham_recipient(self, to_address: str):
        return type("R", (), {"address": to_address, "name": "مستلم",
                              "account_number": "1"})()

    async def sham_transfer(self, to_address, amount, **kw):
        self.transfer_calls.append((to_address, amount))
        if self.mode == "netfail":
            raise ps.TsaTransientError("انقطاع بعد الإرسال")
        if self.mode == "knownfail":
            raise RuntimeError("فشل معلوم من البوابة")
        return TsaTransferResult(tran_id=f"TR{len(self.transfer_calls)}",
                                 amount=amount, currency="SYP",
                                 destination=to_address)

    async def syriatel_transfer_cash(self, to_gsm, amount, **kw):
        return await self.sham_transfer(to_gsm, amount)

    async def find_outgoing_tx(self, provider, tx):
        self.outgoing_calls += 1
        return None


class FakeBot:
    async def send_message(self, *a, **kw):
        return type("M", (), {"message_id": 1})()


async def make_user(uid: int = 601, balance: int = 95000) -> User:
    """المستخدم يُنشأ برصيد ما بعد الخصم — hold-at-request (E3): خصم السحب
    يقع عند الطلب في _deduct_and_insert لا عند التنفيذ (execute_withdrawal
    لا يلمس الرصيد). الاسترداد يعيد المبلغ (95000+5000=100000)."""
    async with db_manager.get_session() as session:
        user = User(telegram_id=uid, username=f"fin{uid}", balance=balance)
        session.add(user)
        await session.commit()
        return user


async def get_balance(uid: int) -> int:
    from sqlalchemy import select
    async with db_manager.get_session() as session:
        row = (await session.execute(
            select(User).where(User.telegram_id == uid))).scalar_one()
        return int(row.balance)


async def make_wd(uid: int, cents: int = 5000,
                  provider: str = "tsa_sham") -> WithdrawalRequest:
    """إنشاء صف سحب PENDING مباشرة (تخطي رحلة المستخدم)."""
    session = db_manager.AsyncSessionLocal()
    try:
        wd = WithdrawalRequest(
            user_id=uid, amount_cents=cents, provider=provider,
            destination="DEST12345678", status="PENDING")
        session.add(wd)
        await session.commit()
        await session.refresh(wd)
        return wd
    finally:
        await session.close()


async def get_wd_status(wd_id: int) -> str:
    from sqlalchemy import select
    async with db_manager.get_session() as session:
        row = (await session.execute(
            select(WithdrawalRequest)
            .where(WithdrawalRequest.id == wd_id))).scalar_one()
        return str(row.status)


async def set_kv(monkeypatch, values: dict):
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, values)


def guards_on(monkeypatch):
    """تعطيل فحوص الرحلة الطويلة (الطوارئ/الحدود/التبريد) — عزز التنفيذ.
    المزيفة تعيد PO_OK (فحوص الرحلة ناجحة) لا PO_COMPLETED — وإلا رجعت
    request_withdrawal فوراً بالنتيجة الخاطئة."""
    monkeypatch.setattr(ps, "check_journey_guards",
                        staticmethod(lambda *a, **k: asyncio.sleep(
                            0, result=PayoutResult(ps.PO_OK))))
    monkeypatch.setattr(ps, "in_manual_window",
                        staticmethod(lambda: asyncio.sleep(0, result=False)))


# ── V9-FIN-1: المطالبة الذرية تمنع التحويل المزدوج ───────────────────────────

async def test_fin1_concurrent_execution_single_transfer(monkeypatch):
    """نداءان متزامنان على نفس الصف (زر أدمن × مهمة المجدول) — بالضبط
    transfer واحد: المال لا يخرج مرتين مهما كان السباق."""
    await set_kv(monkeypatch, {"dollar_rate": "1250000"})
    guards_on(monkeypatch)
    user = await make_user()
    wd = await make_wd(user.telegram_id)
    stub = StubTransfers("ok")

    results = await asyncio.gather(
        ps.execute_withdrawal(wd.id, bot=FakeBot(), client=stub),
        ps.execute_withdrawal(wd.id, bot=FakeBot(), client=stub),
    )
    outcomes = sorted(r.outcome for r in results)
    assert outcomes.count(PO_COMPLETED) == 1, outcomes
    assert PO_ALREADY in outcomes, outcomes
    assert len(stub.transfer_calls) == 1, (
        f"تحويل مزدوج! transfer_calls={len(stub.transfer_calls)}")
    assert await get_wd_status(wd.id) == "COMPLETED"
    assert await get_balance(user.telegram_id) == 95000, (
        "execute_withdrawal لا يلمس الرصيد — الخصم وقع عند الطلب (E3)")


async def test_fin1b_sequential_second_execution_is_noop(monkeypatch):
    await set_kv(monkeypatch, {"dollar_rate": "1250000"})
    guards_on(monkeypatch)
    user = await make_user()
    wd = await make_wd(user.telegram_id)
    stub = StubTransfers("ok")
    first = await ps.execute_withdrawal(wd.id, bot=FakeBot(), client=stub)
    second = await ps.execute_withdrawal(wd.id, bot=FakeBot(), client=stub)
    assert first.outcome == PO_COMPLETED
    assert second.outcome == PO_ALREADY
    assert len(stub.transfer_calls) == 1
    assert await get_balance(user.telegram_id) == 95000


# ── V9-FIN-2: استرداد idempotent ─────────────────────────────────────────────

async def test_fin2_double_refund_single_credit(monkeypatch):
    """سباق استردادين على نفس الصف — قيد استرداد واحد حصراً في الرصيد."""
    await set_kv(monkeypatch, {"dollar_rate": "1250000"})
    guards_on(monkeypatch)
    user = await make_user(balance=95000)
    wd = await make_wd(user.telegram_id)
    stub = StubTransfers("netfail")
    # netfail → E5 (PROCESSING) ثم استردادان (المسار الجديد يحسم العالق)
    await ps.execute_withdrawal(wd.id, bot=FakeBot(), client=stub)
    assert await get_wd_status(wd.id) == "PROCESSING"
    await ps._refund_withdrawal(wd, "stale_no_trace")
    balance_after_first = await get_balance(user.telegram_id)
    assert balance_after_first == 100000, "الاسترداد الأول أعاد الرصيد"
    await ps._refund_withdrawal(wd, "stale_no_trace_raced")
    balance_after_second = await get_balance(user.telegram_id)
    assert balance_after_second == balance_after_first, (
        "استرداد مزدوج! الرصيد تضاعف")
    assert await get_wd_status(wd.id) == "FAILED"


async def test_fin2b_admin_reject_refunds_once(monkeypatch):
    await set_kv(monkeypatch, {"dollar_rate": "1250000"})
    guards_on(monkeypatch)
    user = await make_user(balance=95000)
    wd = await make_wd(user.telegram_id)
    res = await ps.admin_reject_withdrawal(
        wd.id, admin_id=999, bot=FakeBot())
    assert res.outcome == "REJECTED"
    assert await get_balance(user.telegram_id) == 100000
    assert await get_wd_status(wd.id) == "REJECTED"
    # رفض ثانٍ = ALREADY بلا استرداد إضافي
    res2 = await ps.admin_reject_withdrawal(wd.id, admin_id=999, bot=FakeBot())
    assert res2.outcome == PO_ALREADY
    assert await get_balance(user.telegram_id) == 100000


# ── V9-FIN-3: ضغطة مزدوجة على زر التأكيد ────────────────────────────────────

async def test_fin3_double_tap_confirm_single_withdrawal(monkeypatch):
    """كولباكا تأكيد متتاليان: المسح قبل التنفيذ يجعل الثاني بلا حالة —
    request_withdrawal يُستدعى مرة واحدة (لا خصم مزدوج ولا طلبين)."""
    from modules.wallet.handlers import withdraw_user as wu
    from aiogram.fsm.storage.memory import MemoryStorage, StorageKey
    from aiogram.fsm.context import FSMContext
    from aiogram.types import CallbackQuery, Chat, Message
    from aiogram.types import User as AiogramUser
    from datetime import datetime, timezone

    calls: list[int] = []

    # لقط استجابات البوت (edit_text/answer تحتاج بوتاً مثبتاً — نرقعهما)
    async def _edit(self, text, reply_markup=None, parse_mode=None, **kw):
        return type("M", (), {"message_id": 1})()

    async def _cb_answer(self, text=None, show_alert=None, **kw):
        return True

    from aiogram.types import CallbackQuery as _CB, Message as _MSG
    monkeypatch.setattr(_MSG, "edit_text", _edit)
    monkeypatch.setattr(_CB, "answer", _cb_answer)

    async def fake_request(user, provider, destination, cents, bot=None,
                           client=None):
        calls.append(cents)
        # خصم حقيقي: 100000 - 5000
        await ps._deduct_and_insert(
            user, cents, provider, destination, "")
        return PayoutResult(PO_PENDING_APPROVAL, wd_id=1)

    monkeypatch.setattr(wu.payout_service, "request_withdrawal",
                        fake_request)
    monkeypatch.setattr(wu.settings_service, "is_payout_enabled",
                        staticmethod(lambda: asyncio.sleep(0, result=True)))

    storage = MemoryStorage()
    key = StorageKey(bot_id=1, chat_id=601, user_id=601)
    ctx = FSMContext(storage=storage, key=key)
    await ctx.set_state(wu.WithdrawState.waiting_for_confirm)
    await ctx.set_data({"wd_provider": "tsa_sham",
                        "wd_destination": "DEST12345678",
                        "wd_amount_cents": 5000})

    def make_cb():
        msg = Message.model_construct(
            message_id=1, date=datetime.now(timezone.utc),
            chat=Chat.model_construct(id=601, type="private"),
            from_user=AiogramUser.model_construct(id=601, is_bot=False,
                                                  first_name="T"),
            text="x")
        return CallbackQuery.model_construct(
            id="1", chat_instance="c1", data="wd:confirm",
            message=msg,
            from_user=AiogramUser.model_construct(id=601, is_bot=False,
                                                  first_name="T"))

    user = await make_user(balance=95000)

    class _U:
        telegram_id = user.telegram_id
        language = "ar"
        role = "user"
        first_name = "T"

    await wu.wd_confirm_execute(make_cb(), ctx, _U(), FakeBot())
    # الضغطة الثانية: الحالة مُسحت قبل التنفيذ — المعالج يرفض بهدوء
    state_after = await ctx.get_state()
    assert state_after is None, "الحالة مُسحت قبل التنفيذ (V9-FIN-3)"
    await wu.wd_confirm_execute(make_cb(), ctx, _U(), FakeBot())
    assert len(calls) == 1, f"رحلة مزدوجة! calls={calls}"
    assert await get_balance(user.telegram_id) == 95000 - 5000


# ── V9-FIN-4: عقد E5 محفوظ (حالة مجهولة بلا retry) ──────────────────────────

async def test_fin4_unknown_failure_stays_processing_no_retry(monkeypatch):
    await set_kv(monkeypatch, {"dollar_rate": "1250000"})
    guards_on(monkeypatch)
    user = await make_user(balance=95000)
    wd = await make_wd(user.telegram_id)
    stub = StubTransfers("netfail")
    res = await ps.execute_withdrawal(wd.id, bot=FakeBot(), client=stub)
    assert res.outcome == PO_PROCESSING
    assert await get_wd_status(wd.id) == "PROCESSING"
    # الرصيد لا يتغير أثناء الحالة المجهولة (الخصم وقع عند الطلب)
    assert await get_balance(user.telegram_id) == 95000
    # المهمة لا تعيد التنفيذ تلقائياً — execute ثانية = ALREADY
    res2 = await ps.execute_withdrawal(wd.id, bot=FakeBot(), client=stub)
    assert res2.outcome == PO_ALREADY
    assert len(stub.transfer_calls) == 1


# ── V9-FIN-5: فشل معلوم → استرداد فوري ──────────────────────────────────────

async def test_fin5_known_failure_refunds_immediately(monkeypatch):
    await set_kv(monkeypatch, {"dollar_rate": "1250000"})
    guards_on(monkeypatch)
    user = await make_user(balance=95000)
    wd = await make_wd(user.telegram_id)
    stub = StubTransfers("knownfail")
    res = await ps.execute_withdrawal(wd.id, bot=FakeBot(), client=stub)
    assert res.outcome == PO_FAILED_REFUNDED
    assert await get_wd_status(wd.id) == "FAILED"
    assert await get_balance(user.telegram_id) == 100000, "الرصيد عاد كاملاً"
    from sqlalchemy import select
    async with db_manager.get_session() as session:
        adj = list((await session.execute(
            select(FinancialLog).where(
                FinancialLog.user_id == user.telegram_id,
                FinancialLog.type == "ADJUSTMENT"))).scalars().all())
        assert len(adj) == 1 and adj[0].amount == 5000, (
            f"قيد استرداد واحد بالمبلغ الصحيح: {[(a.type, a.amount) for a in adj]}")


# ── V9-FIN-6: نافذة الموافقة اليدوية ─────────────────────────────────────────

async def test_fin6_manual_window_no_transfer(monkeypatch):
    await set_kv(monkeypatch, {"dollar_rate": "1250000",
                               "payout_manual_approve_until":
                               "2099-01-01T00:00:00+00:00"})
    monkeypatch.setattr(ps, "check_journey_guards",
                        staticmethod(lambda *a, **k: asyncio.sleep(
                            0, result=PayoutResult(ps.PO_OK))))
    # in_manual_window يقرأ KV الحقيقي (لا يُرقع هنا — العكس من guards_on)
    user = await make_user(balance=100000)
    stub = StubTransfers("ok")
    monkeypatch.setattr(ps, "_transfers_client", lambda: stub)
    res = await ps.request_withdrawal(
        user, "tsa_sham", "DEST12345678", 5000, bot=FakeBot())
    assert res.outcome == PO_PENDING_APPROVAL
    assert len(stub.transfer_calls) == 0, "لا transfer داخل نافذة الموافقة"
    assert await get_balance(user.telegram_id) == 100000 - 5000
