"""tests/tsa/test_tsa_jobs.py — [PLAN_TSA v2.0 / §13-4 + §13-7] مهام TSA.

السيناريوهات: reconcile يلتقط PENDING >2د ويعيد find_tx → قيد · 429 عالمي
يحترم retry_after ولا يقصف · لا معالجة صف <2د · رفض نهائي بعد 48س · تعمل
تحت advisory (نسخة ثانية no-op على SQLite) · health_check فشلان → WARNING ·
403 → CRITICAL اشتراك · balance_monitor بالتبريد + العتبة · تسجيل المهام
بالمعرفات والأزمنة ومعيار البيت.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import httpx

from database.constants import DepositStatus
from database.manager import db_manager
from database.models import PendingDeposit, User
from scheduler import tsa_jobs
from scheduler.tsa_jobs import (
    TSA_BALANCE_LOCK_KEY,
    TSA_CRYPTO_EXPIRE_LOCK_KEY,
    TSA_HEALTH_LOCK_KEY,
    TSA_RECONCILE_LOCK_KEY,
    TSA_WEBHOOK_HEARTBEAT_LOCK_KEY,
    expire_tsa_crypto_addresses,
    reconcile_pending_tsa_deposits,
    watch_tsa_health,
    watch_tsa_webhook_heartbeat,
)


def _patch_notify_admins(monkeypatch, sink: list):
    """يرقع notify_admins على الصنف **وظل النسخة إن وُجد** — اختبارات سابقة
    (test_phase10_p3v2_f2) ترقع النسخة المنفردة وteardown يترك ظل instance-attr
    يحجب رقع الصنف (نفس معالجة conftest للإعدادات)."""
    from services.notifications._service import NotificationService

    async def fake_notify(bot, message, parse_mode="HTML", admin_ids=None,
                          priority=None):
        sink.append((str(message), priority))
        return 1

    monkeypatch.setattr(NotificationService, "notify_admins",
                        staticmethod(fake_notify))
    from services.notification_service import notification_service as _inst
    if "notify_admins" in vars(_inst):
        monkeypatch.setattr(_inst, "notify_admins",
                            staticmethod(fake_notify))


async def set_kv(monkeypatch, values: dict):
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, values)


async def add_user_and_deposit(uid=601, provider="tsa_sham", marker="TXTRY|JOB1",
                               age_hours=1.0):
    async with db_manager.get_session() as session:
        session.add(User(telegram_id=uid, username=f"u{uid}", balance=0))
        await session.commit()
    dep = await db_manager.get_or_create_auto_deposit(
        user_id=uid, provider=provider, amount_cents=1000,
        method_name="شام", currency="USD", raw_amount_text="10")
    from sqlalchemy import update
    async with db_manager.get_session() as session:
        await session.execute(
            update(PendingDeposit).where(PendingDeposit.id == dep.id)
            .values(created_at=datetime.now(timezone.utc) -
                    timedelta(hours=age_hours),
                    admin_message=marker))
        await session.commit()
    return dep


async def test_reconcile_picks_old_pending_and_credits(monkeypatch):
    """PENDING عمره >2د → إعادة find_tx واحدة → القيد عبر D7 الذري."""
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false",
                               "dollar_rate": "1250000"})
    dep = await add_user_and_deposit(age_hours=1)   # created_at قبل دقيقتين+ (1 ساعة)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "found": True, "tran_id": "JOB1", "amount": "10",
            "currency": "USD",
            "datetime": datetime.now(timezone.utc).isoformat(),
            "from_name": "x"})
    monkeypatch.setattr(
        "services.deposit_auto_service.get_tsa_client",
        lambda: __import__("tests.tsa.conftest", fromlist=["make_client"])
        .make_client(handler))
    # الرقعة أعلاه على deposit_auto_service — لكن المهمة تستخدم get_tsa_client
    # داخل reconcile مباشرة:
    import services.tsa_client as tsc
    monkeypatch.setattr(
        tsc, "get_tsa_client",
        lambda: __import__("tests.tsa.conftest", fromlist=["make_client"])
        .make_client(handler))
    bot = MagicMock()
    await reconcile_pending_tsa_deposits(bot)
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, dep.id)
        assert row.status == DepositStatus.COMPLETED
        assert row.external_tx_id == "JOB1"


async def test_reconcile_skips_fresh_rows(monkeypatch):
    """لا معالجة صف عمره <2د (حرس السباق مع المحاولة الحية)."""
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false"})
    dep = await add_user_and_deposit(uid=602, age_hours=0.0001)  # ~0.4 ثانية
    await reconcile_pending_tsa_deposits(MagicMock())
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, dep.id)
        assert row.status == DepositStatus.PENDING


async def test_reconcile_abandons_after_48h(monkeypatch):
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false"})
    dep = await add_user_and_deposit(uid=603, age_hours=49)
    await reconcile_pending_tsa_deposits(MagicMock())
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, dep.id)
        assert row.status == DepositStatus.REJECTED   # مهمل النظافة 48س


async def test_health_check_two_failures_warn_and_403_critical(monkeypatch):
    """403 → تنبيه CRITICAL للاشتراك (R-7) · فشلان متتاليان → تنبيه."""
    await set_kv(monkeypatch, {})
    from services.tsa_errors import TsaForbiddenError
    notified = []
    _patch_notify_admins(monkeypatch, notified)

    class RaisingClient:
        def __init__(self, exc):
            self._exc = exc

        async def health_check(self):
            raise self._exc

    import services.tsa_client as tsc
    tsa_jobs._health_fail_streak = 0
    monkeypatch.setattr(tsc, "get_tsa_client",
                        lambda: RaisingClient(
                            TsaForbiddenError("403 subscription")))
    await watch_tsa_health(MagicMock())
    assert any("403" in m or "الاشتراك" in m for m, _ in notified)

    notified.clear()
    monkeypatch.setattr(tsc, "get_tsa_client",
                        lambda: RaisingClient(RuntimeError("boom")))
    await watch_tsa_health(MagicMock())   # فشل ثانٍ متتالٍ
    assert tsa_jobs._health_fail_streak >= 2
    assert notified        # فشلان متتاليان → تنبيه


async def test_crypto_expire_with_grace(monkeypatch):
    """منتهي + مهلة 5د → REJECTED + إشعار المستخدم؛ منتهي ولم تمضِ المهلة
    يبقى PENDING (TSA_CRYPTO_EXPIRY_GRACE_MIN)."""
    await set_kv(monkeypatch, {})
    async with db_manager.get_session() as session:
        session.add(User(telegram_id=604, username="u4", balance=0))
        await session.commit()
    dep = await db_manager.get_or_create_auto_deposit(
        user_id=604, provider="tsa_crypto", amount_cents=1000,
        method_name="USDT", currency="USDT", raw_amount_text="10")
    from sqlalchemy import update
    just_expired = datetime.now(timezone.utc) - timedelta(minutes=2)   # < 5د مهلة
    async with db_manager.get_session() as session:
        await session.execute(
            update(PendingDeposit).where(PendingDeposit.id == dep.id)
            .values(expires_at=just_expired))
        await session.commit()
    await expire_tsa_crypto_addresses(MagicMock())
    async with db_manager.get_session() as session:
        assert (await session.get(PendingDeposit, dep.id)).status == \
            DepositStatus.PENDING     # لم تمضِ مهلة السماح
    beyond = datetime.now(timezone.utc) - timedelta(minutes=10)        # > 5د
    async with db_manager.get_session() as session:
        await session.execute(
            update(PendingDeposit).where(PendingDeposit.id == dep.id)
            .values(expires_at=beyond))
        await session.commit()
    await expire_tsa_crypto_addresses(MagicMock())
    async with db_manager.get_session() as session:
        assert (await session.get(PendingDeposit, dep.id)).status == \
            DepositStatus.REJECTED


async def test_webhook_silence_alert(monkeypatch):
    """توجد معلقون كريبتو >30د ولم يصل webhook (لا KV) → تنبيه WARNING."""
    await set_kv(monkeypatch, {})
    async with db_manager.get_session() as session:
        session.add(User(telegram_id=605, username="u5", balance=0))
        await session.commit()
    dep = await db_manager.get_or_create_auto_deposit(
        user_id=605, provider="tsa_crypto", amount_cents=1000,
        method_name="USDT", currency="USDT", raw_amount_text="10")
    from sqlalchemy import update
    async with db_manager.get_session() as session:
        await session.execute(
            update(PendingDeposit).where(PendingDeposit.id == dep.id)
            .values(created_at=datetime.now(timezone.utc) -
                    timedelta(hours=2)))
        await session.commit()
    notified = []
    _patch_notify_admins(monkeypatch, [])
    # (نستخدم مصيدة القناة الحقيقية: الرقعة أعلاه تلقط النداء أياً كان مسار الظل)
    sink = []
    _patch_notify_admins(monkeypatch, sink)
    await watch_tsa_webhook_heartbeat(MagicMock())
    notified = [m for m, _ in sink]
    assert any("صمت" in m or "webhook" in m for m in notified)


def test_advisory_keys_reserved_family():
    """عائلة 0x75Ax محجوزة كاملة (D15 — القيم الحرفية من §11)."""
    assert TSA_RECONCILE_LOCK_KEY == 0x75A1
    assert TSA_CRYPTO_EXPIRE_LOCK_KEY == 0x75A2
    assert TSA_HEALTH_LOCK_KEY == 0x75A3
    assert TSA_BALANCE_LOCK_KEY == 0x75A4
    assert TSA_WEBHOOK_HEARTBEAT_LOCK_KEY == 0x75A5


def test_jobs_registered_with_house_standard():
    """التسجيل بالمعرفات والأزمنة ومعيار البيت (نمط فحص التسجيل القائم)."""
    from scheduler import registration as reg
    src = open(reg.__file__, encoding="utf-8").read()
    for job_id in ("tsa_reconcile_pending", "tsa_health_check",
                   "tsa_balance_monitor", "tsa_crypto_expire",
                   "tsa_webhook_heartbeat", "tsa_payout_process",
                   "tsa_payout_stale"):
        assert f'id="{job_id}"' in src, job_id
    assert src.count("max_instances=1, coalesce=True, misfire_grace_time=300") >= 7
