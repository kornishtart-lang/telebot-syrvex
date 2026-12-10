"""tests/tsa/test_v16_surgical_fixes.py — حراس الإصلاحات الجراحية [V16].

كل ثغرة أثبتها تقرير التدقيق المستقل (2026-12-06) لها هنا حارس يثبت أن
الإصلاح حقيقي في الكود لا دعوى في التوثيق — نفس منهجية البراهين التنفيذية.
[V18/PHASE_1] حراس السحب (TH-2 · M-2 · M-3) حُذفت مع مسار السحب (O-1) ·
[V18/PHASE_4] حراس الويبهوك (H-2 · H-3 · F2 · F3) حُذفت مع white-label
للتقرير (قاعدة بيانات معزولة مؤقتة لكل اختبار عبر conftest الجذر):

  TH-1/F1   اعتماد الأدمن لصف TSAV يسجل external_tx_id → إعادة تقديم
            العملية = DUP بلا ائتمان ثانٍ (برهان F1 مقلوباً إلى سليم).
  TH-1b/D   الرفض يسجل المرجع أيضاً → إعادة التقديم بعد الرفض = DUP
            (تجاوز قرار الأدمن مستحيل).
  TH-1/A    سباق اعتمادَي أدمن متزامنين = فائز واحد وقيد واحد.
  TH-3/F    30 تحديث رصيد متزامناً = صفر تحديثات مفقودة (كان 2/3 تُفقد).
  TH-3/B    ائتمانان متزامنان بنفس العملية = قيد واحد ورصيد واحد.
  TH-3      APP_ENV=production + DATABASE_URL=sqlite → رفض إقلاع فادح.
  TH-4/E    المصالحة تتحقق على حساب التناوب المحفوظ على الصف (provider_gsm)
            وتستدعي المحرك بـ system=True.
  H-1       إشعار القناة: إعادة محاولة محدودة + توثيق الفشل النهائي.
  M-1       الشحن: مهلة = PROCESSING بلا استرداد · فشل معلوم = FAILED.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock

from database.manager import db_manager
from database.models import AuditLog, FinancialLog, PendingDeposit, User
from database.constants import DepositStatus
from database.repositories.tsa_deposits_repository import extract_tx_from_marker
from services.tsa_client import TsaTx
from services.tsa_errors import TsaPermanentError, TsaTransientError



# ── عدة مشتركة (نفس عرف test_v9_fin_integrity) ──────────────────────────────

async def make_user(uid: int, balance: int = 100000) -> User:
    async with db_manager.get_session() as session:
        user = User(telegram_id=uid, username=f"v16_{uid}", balance=balance)
        session.add(user)
        await session.commit()
        return user


async def get_balance(uid: int) -> int:
    from sqlalchemy import select
    async with db_manager.get_session() as session:
        row = (await session.execute(
            select(User).where(User.telegram_id == uid))).scalar_one()
        return int(row.balance)


async def make_pending(uid: int, amount_cents: int = 50000,
                       marker: str = "", provider: str = "tsa_syriatel",
                       gsm: str | None = None) -> PendingDeposit:
    session = db_manager.AsyncSessionLocal()
    try:
        d = PendingDeposit(
            user_id=uid, amount_cents=amount_cents, method_name="سيريتيل كاش",
            status=DepositStatus.PENDING, provider=provider,
            admin_message=(marker or None), provider_gsm=gsm)
        session.add(d)
        await session.commit()
        await session.refresh(d)
        return d
    finally:
        await session.close()


async def get_deposit(dep_id: int) -> PendingDeposit:
    from sqlalchemy import select
    async with db_manager.get_session() as session:
        return (await session.execute(
            select(PendingDeposit).where(PendingDeposit.id == dep_id)
        )).scalar_one()


async def count_financial(uid: int, log_type: str) -> int:
    from sqlalchemy import func as _f, select
    async with db_manager.get_session() as session:
        return int((await session.execute(
            select(_f.count(FinancialLog.id)).where(
                FinancialLog.user_id == uid,
                FinancialLog.type == log_type))).scalar() or 0)


def set_kv(monkeypatch, values: dict):
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, values)


# ── TH-1: المسار الإداري يسجل المرجع → حماية الازدواج تبصره ────────────────

def test_extract_tx_from_marker_formats():
    assert extract_tx_from_marker("TXTRY|TX-777") == "TX-777"
    assert extract_tx_from_marker("TSAV|over_cap|5000|TX-900") == "TX-900"
    assert extract_tx_from_marker("TSAV|shadow||123456") == "123456"
    assert extract_tx_from_marker("") == ""
    assert extract_tx_from_marker("إيداع يدوي بلا علامة") == ""
    assert extract_tx_from_marker("UNDERPAID|received=10|track=TRK") == ""


async def test_th1_admin_approval_records_tx_and_blocks_resubmit(monkeypatch):
    """[F1] اعتماد TSAV ثم إعادة تقديم نفس العملية → DUP (رصيد واحد)."""
    set_kv(monkeypatch, {"tsa_shadow_mode": "false", "dollar_rate": "1250000"})
    uid = 401
    await make_user(uid, balance=0)
    dep = await make_pending(uid, 500, marker="TSAV|shadow|None|TX-777")

    ok, msg = await db_manager.process_deposit_approval(dep.id, 500, 77)
    assert ok, f"الاعتماد فشل: {msg}"
    after = await get_deposit(dep.id)
    assert after.status == DepositStatus.COMPLETED
    assert after.external_tx_id == "TX-777"      # ← الثغرة المسدودة
    assert await get_balance(uid) == 500

    # المستخدم يعيد تقديم نفس العملية → صف جديد → pre-flight DUP بلا نداء API
    class _NoApi:
        async def find_syriatel_tx(self, *a, **kw):  # pragma: no cover — يُفترض ألا يستدعى
            raise AssertionError("pre-flight DUP كان يجب أن يمنع نداء API")

    dep2 = await db_manager.get_or_create_auto_deposit(
        user_id=uid, provider="tsa_syriatel", amount_cents=500,
        method_name="سيريتيل", currency="SYP", raw_amount_text="8500",
        provider_gsm="0991112223")
    from services.deposit_auto_service import verify_and_credit, OUTCOME_DUP
    result = await verify_and_credit(
        dep2, "TX-777", await db_manager.get_user(uid), bot=None,
        client=_NoApi())
    assert result.outcome == OUTCOME_DUP
    assert await get_balance(uid) == 500          # لا ائتمان ثانٍ
    assert await count_financial(uid, "DEPOSIT_APPROVED") == 1


async def test_th1b_admin_rejection_blocks_resubmit(monkeypatch):
    """[برهان D] رفض الأدمن ثم إعادة تقديم نفس العملية → DUP (الرفض غير قابل للتجاوز)."""
    set_kv(monkeypatch, {"tsa_shadow_mode": "false", "dollar_rate": "1250000"})
    uid = 402
    await make_user(uid, balance=0)
    dep = await make_pending(uid, 500, marker="TXTRY|TX-900")

    ok, _ = await db_manager.process_deposit_rejection(dep.id, 77, "اشتباه احتيال")
    assert ok
    after = await get_deposit(dep.id)
    assert after.status == DepositStatus.REJECTED
    assert after.external_tx_id == "TX-900"       # ← المرجع مسجل رغم الرفض

    dep2 = await db_manager.get_or_create_auto_deposit(
        user_id=uid, provider="tsa_syriatel", amount_cents=500,
        method_name="سيريتيل", currency="SYP", raw_amount_text="8500",
        provider_gsm="0991112223")
    from services.deposit_auto_service import verify_and_credit, OUTCOME_DUP
    result = await verify_and_credit(
        dep2, "TX-900", await db_manager.get_user(uid), bot=None,
        client=_NoApiStub())
    assert result.outcome == OUTCOME_DUP
    assert await get_balance(uid) == 0


class _NoApiStub:
    async def find_syriatel_tx(self, *a, **kw):  # pragma: no cover
        raise AssertionError("pre-flight DUP كان يجب أن يمنع نداء API")


async def test_th1_concurrent_admin_approvals_single_credit(monkeypatch):
    """[برهان A] أدمنان يعتمدان الصف نفسه لحظياً = فائز واحد وقيد واحد."""
    set_kv(monkeypatch, {"tsa_shadow_mode": "false", "dollar_rate": "1250000"})
    uid = 403
    await make_user(uid, balance=0)
    dep = await make_pending(uid, 700, marker="TSAV|over_cap|700|TX-707")

    r1, r2 = await asyncio.gather(
        db_manager.process_deposit_approval(dep.id, 700, 11),
        db_manager.process_deposit_approval(dep.id, 700, 22))
    outcomes = sorted([r1[0], r2[0]])
    assert outcomes == [False, True], f"فائز واحد فقط — حصلنا: {r1} {r2}"
    assert await get_balance(uid) == 700           # قيد واحد
    assert await count_financial(uid, "DEPOSIT_APPROVED") == 1


# [V18 / PHASE_1 / O-1] حراس TH-2 (التحقق الصادر والعالق في السحب) حُذفت
# مع مسار السحب كاملاً — المسار لم يعد موجوداً فلا سلوك يُحرَس.

# ── TH-3: ذرية الرصيد والإقلاع ─────────────────────────────────────────────

async def test_th3_thirty_concurrent_updates_no_lost_update():
    """[برهان F] 30 تحديثاً متزامناً (10 مستخدمين × 3 × +100) = صفر فقد."""
    from services.wallet_service import wallet_service
    uids = list(range(420, 430))
    for uid in uids:
        await make_user(uid, balance=100000)
    jobs = []
    for uid in uids:
        for _ in range(3):
            jobs.append(wallet_service.update_balance(
                target_uid=uid, delta_cents=100, log_type="ADJUSTMENT",
                reason="concurrency-guard"))
    await asyncio.gather(*jobs)
    for uid in uids:
        assert await get_balance(uid) == 100300, (
            f"فقد تحديثات على المستخدم {uid} — TH-3 غير مسدود")


async def test_th3_concurrent_auto_credit_single_entry(monkeypatch):
    """[برهان B] ائتمانان متزامنان بنفس العملية على الصف نفسه = قيد واحد."""
    set_kv(monkeypatch, {"tsa_shadow_mode": "false", "dollar_rate": "1250000"})
    uid = 431
    await make_user(uid, balance=0)
    dep = await make_pending(uid, 500)

    async def credit():
        return await db_manager.complete_auto_verified_deposit(
            deposit_id=dep.id, final_amount_cents=500,
            provider="tsa_syriatel", tx_id="TX-331",
            raw_amount_text="8500", fx_rate_used="12500")

    (s1, _), (s2, _) = await asyncio.gather(credit(), credit())
    assert sorted([s1, s2]) == [False, True]
    assert await get_balance(uid) == 500
    assert await count_financial(uid, "DEPOSIT_APPROVED") == 1


def test_th3_production_refuses_sqlite_url(tmp_path):
    """APP_ENV=production + DATABASE_URL=sqlite → رفض إقلاع (لا صمت مالياً)."""
    env = os.environ.copy()
    env.update({
        "BOT_TOKEN": "1:test", "ADMIN_IDS": "1",
        "APP_ENV": "production",
        "DATABASE_URL": f"sqlite+aiosqlite:///{tmp_path}/prod_guard.db",
    })
    for pg in ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB",
               "POSTGRES_HOST"):
        env.pop(pg, None)
    r = subprocess.run(
        [sys.executable, "-c",
         "import sys; sys.path.insert(0, '.'); import config.settings"],
        env=env, capture_output=True, text=True, cwd=".", timeout=60)
    assert r.returncode != 0, "الإقلاع على SQLite في الإنتاج كان يجب أن يُرفض"
    assert "SQLite" in r.stderr, r.stderr[-400:]


# ── TH-4: المصالحة على حساب التناوب المحفوظ على الصف ────────────────────────

async def test_th4_reconcile_verifies_on_row_gsm(monkeypatch):
    """[برهان E] المصالحة تمرر حساب التناوب من الصف وتستدعي المحرك system=True."""
    uid = 441
    await make_user(uid)
    dep = await make_pending(uid, 500, marker="TXTRY|TX-555",
                             gsm="0991112223")
    # عمر الصف أكبر من نافذة المصالحة (120ث)
    past = datetime.now(timezone.utc) - timedelta(minutes=10)
    from sqlalchemy import update as _u
    async with db_manager.get_session() as session:
        await session.execute(
            _u(PendingDeposit).where(PendingDeposit.id == dep.id)
            .values(created_at=past))
        await session.commit()

    captured: dict = {}

    class StubClient:
        last_reject_reason = None

        async def find_syriatel_tx(self, tx_id, gsm=None):
            captured["find_gsm"] = gsm
            captured["find_tx"] = tx_id
            return TsaTx(tran_id=tx_id, amount=Decimal("8500"),
                        currency="SYP", datetime_text="",
                        from_name="", dt=datetime.now(timezone.utc))

    async def fake_verify(deposit, tx_id, user, bot=None, attempt=1,
                          client=None, gsm=None, system=False):
        captured["engine_gsm"] = gsm
        captured["engine_system"] = system
        captured["engine_tx"] = tx_id
        from services.deposit_auto_service import AutoVerifyResult
        return AutoVerifyResult(outcome="COMPLETED", deposit_id=deposit.id)

    from services import deposit_auto_service
    from services import tsa_client as tsa_client_mod
    monkeypatch.setattr(tsa_client_mod, "get_tsa_client",
                        lambda: StubClient())
    monkeypatch.setattr(deposit_auto_service, "verify_and_credit", fake_verify)

    from scheduler.tsa_jobs import reconcile_pending_tsa_deposits

    class _Bot:
        pass

    await reconcile_pending_tsa_deposits(_Bot())

    assert captured.get("find_gsm") == "0991112223", (
        f"المصالحة بحثت بـ gsm={captured.get('find_gsm')!r} (الحساب الرئيسي) "
        "لا حساب التناوب المحفوظ — TH-4 مفتوح")
    assert captured.get("engine_gsm") == "0991112223"
    assert captured.get("engine_system") is True   # [H-4] بلا حارس المستخدم
    assert captured.get("find_tx") == "TX-555"


async def test_th4_get_or_create_saves_gsm():
    uid = 442
    await make_user(uid)
    d = await db_manager.get_or_create_auto_deposit(
        user_id=uid, provider="tsa_syriatel", amount_cents=500,
        method_name="سيريتيل", currency="SYP", raw_amount_text="8500",
        provider_gsm="0993334445")
    row = await get_deposit(d.id)
    assert row.provider_gsm == "0993334445"


# ── H-1: إشعار القناة بإعادة محاولة + توثيق الفشل ──────────────────────────

async def test_h1_channel_send_retries_then_succeeds(monkeypatch):
    from services import deposit_auto_notify as notify_mod
    monkeypatch.setattr(notify_mod.asyncio, "sleep", AsyncMock())
    calls = {"n": 0}

    class FlakyBot:
        async def send_message(self, *a, **kw):
            calls["n"] += 1
            if calls["n"] <= 2:
                raise RuntimeError("channel 429")
            return type("M", (), {"message_id": 7})()

    msg = await notify_mod._send_channel_with_retry(
        FlakyBot(), -100123, "نص قرار مالي")
    assert msg is not None and msg.message_id == 7
    assert calls["n"] == 3                       # محاولتان فاشلتان ثم نجاح


async def test_h1_channel_final_failure_is_audited_not_silent(monkeypatch):
    import config.settings as _cfg
    monkeypatch.setattr(_cfg, "LOG_CHANNEL_ID", -100777, raising=False)
    from services import deposit_auto_notify as notify_mod
    monkeypatch.setattr(notify_mod.asyncio, "sleep", AsyncMock())

    class DeadBot:
        async def send_message(self, *a, **kw):
            raise RuntimeError("channel down")

    dep = await make_pending(451, 500, marker="TXTRY|TX-451")
    await notify_mod.notify_auto_failed(dep, DeadBot(),
                                        tx_id="TX-451")
    from sqlalchemy import select
    async with db_manager.get_session() as session:
        rows = (await session.execute(
            select(AuditLog).where(AuditLog.action == "TSA_NOTIFY_FAILED")
        )).scalars().all()
    assert rows, "فشل إشعار القرار المالي ضاع صمتاً — H-1 مفتوح"
    assert any("TX-451" in str(r.target_id) or r.target_id == str(dep.id)
               for r in rows)


# [V18 / PHASE_4 / D-7] حراس H-2 (نبض الويبهوك) حُذفت مع الويبهوك.

# ── M-1: الشحن — حالة مجهولة بلا استرداد ──────────────────────────────────

async def test_m1_recharge_transient_is_processing(monkeypatch):
    from services import recharge_service as rs
    set_kv(monkeypatch, {"recharge_enabled": "true"})

    class NetFail:
        async def mobile_recharge(self, *a, **kw):
            raise TsaTransientError("مهلة بعد وصول الطلب للبوابة")

    user = type("U", (), {"telegram_id": 471})()
    res = await rs.execute_recharge(user, "0991112223", 500, client=NetFail())
    assert res.outcome == "PROCESSING", (
        f"الحالة المجهولة يجب أن تبقى PROCESSING — حصلنا {res.outcome}")


async def test_m1_recharge_known_failure_is_failed(monkeypatch):
    from services import recharge_service as rs
    set_kv(monkeypatch, {"recharge_enabled": "true"})

    class KnownFail:
        async def mobile_recharge(self, *a, **kw):
            raise TsaPermanentError("400 — رقم غير صالح")

    user = type("U", (), {"telegram_id": 472})()
    res = await rs.execute_recharge(user, "0991112223", 500, client=KnownFail())
    assert res.outcome == "FAILED"       # فشل معلوم → الاسترداد آمن


# [V18 / PHASE_1 / O-1] حراس M-2/M-3 (السقف اليومي وعقب اليوم للسحب)
# حُذفا مع ميزة السحب (كانا يحرسان payout_guards.check_journey_guards).

# [V18 / PHASE_4 / D-7] حراس H-3 (جاهزية الكريبتو العامة) وF2 (تنبيه
# الدفعة المتأخرة) وF3 (الحد الأدنى لمسار الكريبتو القديم) حُذفت مع
# الويبهوك وwhite-label — رحلة TXID الجديدة لها حراسها في
# tests/payments/test_crypto_txid_journey.py (د-1..د-5).
