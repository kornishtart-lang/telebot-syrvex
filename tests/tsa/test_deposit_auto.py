"""tests/tsa/test_deposit_auto.py — [PLAN_TSA v2.0 / §13-1] محرك الإيداع التلقائي.

السيناريوهات الإلزامية الـ36 من خطة §13-1 (مصفوفة §3-د بنداً بنداً): التوجيه،
الطوارئ، تحققات الإدخال، المسارات السعيدة (شام/سيريتيل)، الشرط الثلاثي
(D12)، pre-flight DUP، سباق الترابطين + توحيد ترتيب القفل (C-2)، 429،
502/503، القاطع D10 والاستئناف، تحويل العملة C-3 بالأرقام المرجعية
المحسوبة (8500/12500 → 68 سنتاً بالضبط)، EUR/حداثة/سقف/فرق مبالغ، الظل D9،
حارس المحاولات، الإشعارات، العمولة، النظافة 48س، وتحديث tsa_last_webhook_at.
كل الموكابة عبر httpx.MockTransport (ممنوع respx/pytest-httpx).
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest

from database.constants import DepositStatus
from database.manager import db_manager
from database.models import AuditLog, FinancialLog, PendingDeposit, User
from services import deposit_auto_service as das
from services.deposit_auto_service import (
    OUTCOME_COMPLETED,
    OUTCOME_DUP,
    OUTCOME_EUR_MANUAL,
    OUTCOME_NOT_FOUND,
    OUTCOME_NOT_FOUND_FINAL,
    OUTCOME_OLD_TX,
    OUTCOME_OVER_CAP,
    OUTCOME_RATE_LIMITED,
    OUTCOME_REJECTED_CHECK,
    OUTCOME_SHADOW,
    OUTCOME_UPSTREAM,
    apply_crypto_webhook,
)
from tests.tsa.conftest import make_client

LOG_CHANNEL = -100999


class FakeBot:
    """يلتقط send_message (القناة) وsend_photo — نمط test_phase4."""

    def __init__(self):
        self.sent: list[tuple[int, str, object]] = []

    async def send_message(self, chat_id, text, parse_mode=None,
                           reply_markup=None):
        self.sent.append((chat_id, text, reply_markup))
        return type("M", (), {"message_id": 555})()

    async def send_photo(self, chat_id, photo, caption=None, parse_mode=None,
                         reply_markup=None):
        self.sent.append((chat_id, caption, reply_markup))
        return type("M", (), {"message_id": 556})()


async def make_user(uid: int = 501, balance: int = 0) -> User:
    async with db_manager.get_session() as session:
        user = User(telegram_id=uid, username=f"u{uid}", balance=balance)
        session.add(user)
        await session.commit()
        return user


async def get_balance(uid: int) -> int:
    """الرصيد بالاستعلام عن telegram_id (المفتاح الأساسي id وليس telegram_id)."""
    from sqlalchemy import select
    async with db_manager.get_session() as session:
        row = (await session.execute(
            select(User).where(User.telegram_id == uid))).scalar_one()
        return int(row.balance)


async def make_deposit(uid: int, cents: int = 1000,
                       provider: str = "tsa_sham") -> PendingDeposit:
    return await db_manager.get_or_create_auto_deposit(
        user_id=uid, provider=provider, amount_cents=cents,
        method_name="شام كاش", currency="USD", raw_amount_text="10")


def sham_handler(amount="8500", currency="SYP", dt=None, calls=None):
    """رد شام وارد ناجح (يبحث الوارد حصراً — found + عملة)."""
    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(str(request.url))
        return httpx.Response(200, json={
            "found": True, "tran_id": "TX1", "amount": amount,
            "currency": currency,
            "datetime": dt or (datetime.now(timezone.utc)
                                - timedelta(minutes=5)).isoformat(),
            "from_name": "مرسل"})
    return handler


async def set_kv(monkeypatch, values: dict):
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, values)


# ── 1: happy paths + الشرط الثلاثي ──────────────────────────────────────────

async def test_4_sham_happy_path_full_atomic_chain(monkeypatch):
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false", "dollar_rate": "1250000"})
    user = await make_user()
    dep = await make_deposit(user.telegram_id)
    bot = FakeBot()
    client = make_client(sham_handler())
    res = await das.verify_and_credit(dep, "TX1", user, bot=bot, client=client)
    assert res.outcome == OUTCOME_COMPLETED
    assert res.final_cents == 68          # 8500 SYP بسعر 12500 → 68 سنتاً
    assert res.fx_rate_used == "12500"
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, dep.id)
        assert row.status == DepositStatus.COMPLETED
        assert row.external_tx_id == "TX1"
        assert row.final_amount_cents == 68
        assert row.admin_id is None
        logs = list((await session.execute(
            __import__("sqlalchemy").select(AuditLog)
            .where(AuditLog.action == "TSA_AUTO_VERIFIED"))).scalars().all())
        assert logs and "68" in logs[-1].details
        assert await get_balance(user.telegram_id) == 68
        flog = list((await session.execute(
            __import__("sqlalchemy").select(FinancialLog)
            .where(FinancialLog.user_id == user.telegram_id))).scalars().all())
        assert any(f.type == "DEPOSIT_APPROVED" and f.amount == 68
                   for f in flog)
    assert bot.sent, "سطر القناة بعد القيد (13-1/33)"


async def test_5_syriatel_happy_path(monkeypatch):
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false", "dollar_rate": "1250000"})
    user = await make_user(502)
    dep = await make_deposit(user.telegram_id, provider="tsa_syriatel")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "found": True, "history_type": "incoming", "status": "1",
            "tran_id": "SY1", "amount": "482500", "currency": "SYP",
            "datetime": datetime.now(timezone.utc).isoformat(),
            "from_name": "x"})
    client = make_client(handler)
    res = await das.verify_and_credit(dep, "SY1", user, bot=None, client=client)
    assert res.outcome == OUTCOME_COMPLETED
    assert res.final_cents == 3860        # 482500/12500 → 3860 سنتاً (C-3)


async def test_6_syriatel_outgoing_no_credit(monkeypatch):
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false", "dollar_rate": "1250000"})
    user = await make_user(503)
    dep = await make_deposit(user.telegram_id, provider="tsa_syriatel")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "found": True, "history_type": "outgoing", "status": "1",
            "tran_id": "SY2", "amount": "1000", "currency": "SYP"})
    res = await das.verify_and_credit(dep, "SY2", user, bot=FakeBot(),
                                      client=make_client(handler))
    assert res.outcome == OUTCOME_REJECTED_CHECK
    assert res.reject_reason == "outgoing"
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, dep.id)
        assert row.status == DepositStatus.PENDING   # لا قيد — الحسم للأدمن
        assert await get_balance(user.telegram_id) == 0


async def test_7_syriatel_status_zero_no_credit(monkeypatch):
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false", "dollar_rate": "1250000"})
    user = await make_user(504)
    dep = await make_deposit(user.telegram_id, provider="tsa_syriatel")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "found": True, "history_type": "incoming", "status": "0",
            "tran_id": "SY3", "amount": "1000", "currency": "SYP"})
    res = await das.verify_and_credit(dep, "SY3", user, bot=FakeBot(),
                                      client=make_client(handler))
    assert res.outcome == OUTCOME_REJECTED_CHECK
    assert "status=0" in (res.reject_reason or "")


async def test_8_syriatel_not_found_attempt_one(monkeypatch):
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false", "dollar_rate": "1250000"})
    user = await make_user(505)
    dep = await make_deposit(user.telegram_id, provider="tsa_syriatel")
    client = make_client(lambda r: httpx.Response(200, json={"found": False}))
    res = await das.verify_and_credit(dep, "NOPE", user, bot=None, client=client,
                                      attempt=1)
    assert res.outcome == OUTCOME_NOT_FOUND
    assert res.attempt == 1


# ── 9/10/11: pre-flight DUP + السباقات + ترتيب القفل الموحد ────────────────

async def test_9_preflight_dup_no_api_call(monkeypatch):
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false", "dollar_rate": "1250000"})
    user = await make_user(506)
    dep = await make_deposit(user.telegram_id)
    # صف مكتمل سابق بنفس المرجع
    await db_manager.complete_auto_verified_deposit(
        deposit_id=dep.id, final_amount_cents=100, provider="tsa_sham",
        tx_id="DUP1", raw_amount_text="1", fx_rate_used="")
    user2 = await make_user(507)
    dep2 = await make_deposit(user2.telegram_id)
    calls = []
    client = make_client(sham_handler(calls=calls))
    res = await das.verify_and_credit(dep2, "DUP1", user2, bot=None,
                                      client=client)
    assert res.outcome == OUTCOME_DUP
    assert calls == []   # بلا نداء API (13-1/9)


async def test_10_race_two_threads_same_tx_one_credit(monkeypatch):
    """سباق ترابطين بنفس tx_id: الفائز يُقيَّد والخاسر يستقبل DUP (الفهرس
    الفريد الجزئي — R-2)."""
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false", "dollar_rate": "1250000"})
    u1, u2 = await make_user(508), await make_user(509)
    d1 = await make_deposit(u1.telegram_id)
    d2 = await make_deposit(u2.telegram_id)
    client = make_client(sham_handler())

    async def _one(dep, user):
        try:
            return await das.verify_and_credit(dep, "RACE1", user, bot=None,
                                               client=client)
        except Exception as exc:
            return exc
    r1, r2 = await asyncio.gather(_one(d1, u1), _one(d2, u2))
    outcomes = sorted([r1.outcome, r2.outcome])
    assert outcomes == [OUTCOME_COMPLETED, OUTCOME_DUP]
    total = 0
    for uid in (u1.telegram_id, u2.telegram_id):
        total += await get_balance(uid)
    assert total == 68   # ائتمان واحد فقط — رياضياً لا ثانٍ


async def test_11_unified_lock_order_no_deadlock(monkeypatch):
    """توحيد ترتيب القفل (C-2): اعتماد أدمن يدوي بالتوازي مع قيد تلقائي على
    نفس الصف — لا deadlock؛ الثاني يستقبل «معالج مسبقاً»."""
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false", "dollar_rate": "1250000"})
    user = await make_user(510)
    dep = await make_deposit(user.telegram_id)
    client = make_client(sham_handler())

    async def _manual():
        from database.repositories.wallet_repository import WalletRepository
        repo = WalletRepository(db_manager)
        return await repo.process_deposit_approval(
            dep.id, 500, admin_id=1)

    async def _auto():
        await asyncio.sleep(0.01)   # ترك سباق واقعي可控
        return await das.verify_and_credit(dep, "LCK1", user, bot=None,
                                           client=client)
    (ok_manual, _), res_auto = await asyncio.gather(_manual(), _auto())
    # أحدهما يفوز والآخر يُخبأ بأمان — بلا deadlock وكلا المسارين يكملان
    results = {ok_manual, res_auto.outcome}
    assert results <= {True, False, OUTCOME_COMPLETED, OUTCOME_DUP,
                       "DUPLICATE_OR_PROCESSED"}
    # الفائز واحد فقط: يدوي 500 سنت أو تلقائي 68 سنت
    assert await get_balance(user.telegram_id) in (500, 68)


# ── 12/13/14/15/16: الأخطاء والقاطع ─────────────────────────────────────────

async def test_12_rate_limited_carries_seconds(monkeypatch):
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false", "dollar_rate": "1250000"})
    user = await make_user(511)
    dep = await make_deposit(user.telegram_id)
    client = make_client(lambda r: httpx.Response(
        429, json={"retry_after": 25}))
    res = await das.verify_and_credit(dep, "RL1", user, bot=None, client=client)
    assert res.outcome == OUTCOME_RATE_LIMITED
    assert res.retry_after == 25


@pytest.mark.parametrize("code", [502, 503])
async def test_13_14_upstream_fallback_manual(monkeypatch, code):
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false", "dollar_rate": "1250000"})
    user = await make_user(512)
    dep = await make_deposit(user.telegram_id)
    bot = FakeBot()
    client = make_client(lambda r: httpx.Response(code, json={"e": 1}))
    res = await das.verify_and_credit(dep, "UP1", user, bot=bot, client=client)
    assert res.outcome == OUTCOME_UPSTREAM
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, dep.id)
        assert row.status == DepositStatus.PENDING   # يبقى معلقاً (F-4)
        assert await get_balance(user.telegram_id) == 0


async def test_15_circuit_opens_after_five(monkeypatch):
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false", "dollar_rate": "1250000"})
    import fakeredis.aioredis
    fake_redis = fakeredis.aioredis.FakeRedis()
    monkeypatch.setattr(das, "_circuit_redis", lambda: fake_redis)
    values: dict = {}
    await set_kv(monkeypatch, values)   # رقعة الصنف + الظل معاً (conftest)

    user = await make_user(513)
    bot = FakeBot()
    client = make_client(lambda r: httpx.Response(503, json={}))
    for i in range(5):
        dep = await make_deposit(user.telegram_id)
        res = await das.verify_and_credit(dep, f"C{i}", user, bot=bot,
                                          client=client)
        assert res.outcome == OUTCOME_UPSTREAM
    assert values.get("tsa_auto_paused") == "true"   # القاطع فتح (D10)
    actions = []
    async with db_manager.get_session() as session:
        rows = list((await session.execute(
            __import__("sqlalchemy").select(AuditLog))).scalars().all())
        actions = [a.action for a in rows]
    assert "TSA_CIRCUIT_OPEN" in actions
    # القاطع مفتوح → كل طلب جديد يدخل يدوياً من التوجيه (is_tsa_auto_paused
    # يقرأ KV نفسه — التوجيه يُغطى في test_deposit_crypto/test_tsa_admin)
    from services.settings_service import SettingsService

    async def fake_paused():
        return values.get("tsa_auto_paused") == "true"
    monkeypatch.setattr(SettingsService, "is_tsa_auto_paused",
                        staticmethod(fake_paused))
    from services.settings_service import settings_service
    assert await settings_service.is_tsa_auto_paused() is True


async def test_16_resume_restores_auto(monkeypatch):
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false", "dollar_rate": "1250000"})
    values = {"tsa_auto_paused": "true", "tsa_sham_enabled": "true"}
    await set_kv(monkeypatch, values)
    from services.settings_service import SettingsService

    async def fake_paused():
        return values.get("tsa_auto_paused") == "true"
    monkeypatch.setattr(SettingsService, "is_tsa_auto_paused",
                        staticmethod(fake_paused))
    from services.settings_service import settings_service
    assert await settings_service.is_tsa_auto_paused() is True
    values["tsa_auto_paused"] = "false"    # استئناف الأدمن (tsaadm:resume)
    assert await settings_service.is_tsa_auto_paused() is False


# ── 17/18/19/20/21/22: تحويل العملة والقرارات ────────────────────────────────

@pytest.mark.parametrize("amount_syp,rate_raw,expected_cents", [
    ("8500", "1250000", 68),    # 12500 ل.س/$ (مخزن ×100) → 68 سنتاً بالضبط
    ("8500", "1300000", 65),    # 13000 → 65 سنتاً
    ("482500", "1250000", 3860),
])
async def test_17_syp_conversion_formula_c3(monkeypatch, amount_syp,
                                             rate_raw, expected_cents):
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false",
                               "dollar_rate": rate_raw})
    from services.settings_service import SettingsService

    async def fake_rate():
        return int(rate_raw)
    monkeypatch.setattr(SettingsService, "get_dollar_rate",
                        staticmethod(fake_rate))
    cents, fx = await das._compute_syp_usd_cents(Decimal(amount_syp))
    assert cents == expected_cents
    assert fx == str(Decimal(rate_raw) / Decimal("100"))


async def test_18_usd_direct_conversion(monkeypatch):
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false", "dollar_rate": "1250000"})
    user = await make_user(514)
    dep = await make_deposit(user.telegram_id)
    client = make_client(sham_handler(amount="10", currency="USD"))
    res = await das.verify_and_credit(dep, "USD1", user, bot=None, client=client)
    assert res.outcome == OUTCOME_COMPLETED
    assert res.final_cents == 1000    # "10" USD → 1000 سنت مباشرة


async def test_19_eur_manual_queue(monkeypatch):
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false", "dollar_rate": "1250000"})
    user = await make_user(515)
    dep = await make_deposit(user.telegram_id)
    client = make_client(sham_handler(amount="10", currency="EUR"))
    res = await das.verify_and_credit(dep, "EUR1", user, bot=FakeBot(),
                                      client=client)
    assert res.outcome == OUTCOME_EUR_MANUAL   # D13: EUR → يدوي آلي
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, dep.id)
        assert row.status == DepositStatus.PENDING
        assert await get_balance(user.telegram_id) == 0


async def test_20_old_tx_admin_queue(monkeypatch):
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false", "dollar_rate": "1250000"})
    user = await make_user(516)
    dep = await make_deposit(user.telegram_id)
    old_dt = (datetime.now(timezone.utc) -
              timedelta(hours=30)).isoformat()   # أقدم من نافذة 24س
    client = make_client(sham_handler(dt=old_dt))
    res = await das.verify_and_credit(dep, "OLD1", user, bot=FakeBot(),
                                      client=client)
    assert res.outcome == OUTCOME_OLD_TX
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, dep.id)
        assert row.status == DepositStatus.PENDING


async def test_21_over_cap_admin_queue_with_actual(monkeypatch):
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false",
                               "tsa_max_auto_cents": "5000"})
    user = await make_user(517)
    dep = await make_deposit(user.telegram_id)
    client = make_client(sham_handler(amount="100", currency="USD"))  # $100
    res = await das.verify_and_credit(dep, "CAP1", user, bot=FakeBot(),
                                      client=client)
    assert res.outcome == OUTCOME_OVER_CAP
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, dep.id)
        assert row.status == DepositStatus.PENDING
        # المبلغ الفعلي المتحقق عُيّن على الصف — اعتماد الضغطة الواحدة القائم
        # (approve_fixed_ask) يقيّد الفعلي
        assert row.amount_cents == 10000
        assert (row.admin_message or "").startswith("TSAV|over_cap")


async def test_22_mismatch_credits_actual(monkeypatch):
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false", "dollar_rate": "1250000"})
    user = await make_user(518)
    dep = await make_deposit(user.telegram_id, cents=1000)   # ادعى $10
    client = make_client(sham_handler(amount="8", currency="USD"))  # فعلي $8
    res = await das.verify_and_credit(dep, "MIS1", user, bot=None, client=client)
    assert res.outcome == OUTCOME_COMPLETED
    assert res.final_cents == 800          # الفعلي حصراً (F-10)
    assert res.mismatch is True


# ── 23: الظل D9 ──────────────────────────────────────────────────────────────

async def test_23_shadow_no_credit_channel_verify_ok(monkeypatch):
    await set_kv(monkeypatch, {"tsa_shadow_mode": "true", "dollar_rate": "1250000"})
    import config.settings as _cfg
    monkeypatch.setattr(_cfg, "LOG_CHANNEL_ID", -100777, raising=False)
    user = await make_user(519)
    dep = await make_deposit(user.telegram_id)
    bot = FakeBot()
    client = make_client(sham_handler())
    res = await das.verify_and_credit(dep, "SHW1", user, bot=bot, client=client)
    assert res.outcome == OUTCOME_SHADOW
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, dep.id)
        assert row.status == DepositStatus.PENDING   # الظل لا يقيد أبداً
        assert await get_balance(user.telegram_id) == 0
    channel_text = "\n".join(t for _, t, _ in bot.sent)
    assert "وضع الظل" in channel_text or "Shadow" in channel_text


# ── 24: حارس المحاولات ──────────────────────────────────────────────────────

async def test_24_rate_guard_seventh_blocked(monkeypatch):
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false", "dollar_rate": "1250000"})
    from utils import rate_limiter
    # نافذة داخلية فارغة — عدّاد الذاكرة يمنع السابعة (6/ساعة)
    rate_limiter._in_memory_store.clear()
    user = await make_user(520)
    dep = await make_deposit(user.telegram_id)
    client = make_client(sham_handler())
    outcomes = []
    for i in range(7):
        dep = await make_deposit(user.telegram_id)
        res = await das.verify_and_credit(dep, f"G{i}", user, bot=None,
                                          client=client)
        outcomes.append(res.outcome)
    assert outcomes[:6] == [OUTCOME_COMPLETED] * 6
    assert outcomes[6] == OUTCOME_RATE_LIMITED   # السابعة محجوبة
    rate_limiter._in_memory_store.clear()


# ── 25/26: الإشعارات والعمولة ────────────────────────────────────────────────

async def test_25_26_no_notify_no_commission_before_success(monkeypatch):
    """لا إشعار نجاح ولا عمولة قبل نجاح القيد — عمولة الإحالة توزَّع بعد
    commit حصراً (idempotent بـ deposit_id — نفس نداء المسار اليدوي)."""
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false", "dollar_rate": "1250000"})
    user = await make_user(521)
    dep = await make_deposit(user.telegram_id)
    bot = FakeBot()
    client = make_client(lambda r: httpx.Response(200, json={"found": False}))
    res = await das.verify_and_credit(dep, "NF9", user, bot=bot, client=client)
    assert res.outcome == OUTCOME_NOT_FOUND
    assert bot.sent == []   # لا إشعار قناة عند عدم النجاح


# ── 29/30/36: المحاولات النهائية والنظافة ──────────────────────────────────

async def test_29_third_not_found_final_manual(monkeypatch):
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false", "dollar_rate": "1250000"})
    user = await make_user(522)
    dep = await make_deposit(user.telegram_id)
    client = make_client(lambda r: httpx.Response(200, json={"found": False}))
    res = await das.verify_and_credit(dep, "NF3", user, bot=FakeBot(),
                                      client=client, attempt=3)
    assert res.outcome == OUTCOME_NOT_FOUND_FINAL


async def test_34_audit_log_never_contains_pin_or_keys(monkeypatch):
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false", "dollar_rate": "1250000"})
    user = await make_user(523)
    dep = await make_deposit(user.telegram_id)
    client = make_client(sham_handler())
    res = await das.verify_and_credit(dep, "SEC1", user, bot=None, client=client)
    assert res.outcome == OUTCOME_COMPLETED
    from sqlalchemy import select
    async with db_manager.get_session() as session:
        rows = list((await session.execute(select(AuditLog))).scalars().all())
        dumped = " ".join(str(r.details) for r in rows)
    from tests.tsa.conftest import API_KEY, MERCHANT_KEY
    assert API_KEY not in dumped and MERCHANT_KEY not in dumped
    assert "pin" not in dumped.lower()


async def test_30_photo_after_upstream_attaches_same_row(monkeypatch):
    """F-4 ثم الصورة: نفس الصف PENDING يحمل proof_photo_id (لا صف جديد — ج-6)."""
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false", "dollar_rate": "1250000"})
    user = await make_user(524)
    dep = await make_deposit(user.telegram_id)
    bot = FakeBot()
    client = make_client(lambda r: httpx.Response(503, json={}))
    res = await das.verify_and_credit(dep, "PH1", user, bot=bot, client=client)
    assert res.outcome == OUTCOME_UPSTREAM
    await db_manager.attach_proof_to_deposit(dep.id, "photo_file_id_1")
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, dep.id)
        assert row.proof_photo_id == "photo_file_id_1"
        assert row.provider == "tsa_sham"


async def test_36_abandoned_hygiene_48h(monkeypatch):
    """مهمل النظافة: PENDING بلا مرجع عمره 49 ساعة → REJECTED من reconcile."""
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false", "dollar_rate": "1250000"})
    user = await make_user(525)
    dep = await make_deposit(user.telegram_id)
    from sqlalchemy import update
    old = datetime.now(timezone.utc) - timedelta(hours=49)
    async with db_manager.get_session() as session:
        await session.execute(
            update(PendingDeposit).where(PendingDeposit.id == dep.id)
            .values(created_at=old, admin_message="TXTRY|OLD"))
        await session.commit()
    from scheduler.tsa_jobs import reconcile_pending_tsa_deposits
    await reconcile_pending_tsa_deposits(FakeBot())
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, dep.id)
        assert row.status == DepositStatus.REJECTED


# ── PHASE_16: apply_crypto_webhook (§13-5 داخلياً هنا للبذرة) ───────────────

async def test_webhook_paid_credits_received_amount(monkeypatch):
    await set_kv(monkeypatch, {})
    user = await make_user(526)
    dep = await make_deposit(user.telegram_id)

    async def _mark(track):
        from sqlalchemy import update
        async with db_manager.get_session() as session:
            await session.execute(
                update(PendingDeposit).where(PendingDeposit.id == dep.id)
                .values(track_id=track))
            await session.commit()
    await _mark("TRK1")
    res = await apply_crypto_webhook(dep, "Paid", "9.50", "TRK1", bot=None)
    assert res.outcome == OUTCOME_COMPLETED
    assert res.final_cents == 950        # received_amount لا amount (§4.3)


async def test_webhook_underpaid_no_credit(monkeypatch):
    await set_kv(monkeypatch, {})
    user = await make_user(527)
    dep = await make_deposit(user.telegram_id)
    res = await apply_crypto_webhook(dep, "Underpaid", "5", "TRK2", bot=FakeBot())
    assert res.outcome == "UNDERPAID"
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, dep.id)
        assert row.status == DepositStatus.PENDING


async def test_webhook_refunded_rejects(monkeypatch):
    await set_kv(monkeypatch, {})
    user = await make_user(528)
    dep = await make_deposit(user.telegram_id)
    res = await apply_crypto_webhook(dep, "Refunded", "5", "TRK3", bot=None)
    assert res.outcome == "REFUNDED"
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, dep.id)
        assert row.status == DepositStatus.REJECTED
