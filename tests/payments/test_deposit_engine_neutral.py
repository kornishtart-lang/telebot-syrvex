"""tests/payments/test_deposit_engine_neutral.py — محرك الإيداع الموحّد
محايد المزوّد [V18 / PHASE_9 / D-3 · D-4 · D-17 — ملف خطة PHASE_9].

parametrize على المزوّدَين (TSA حقيقي بعميل بحقن نقل + فيك العقود §4)
— نفس الحراس تعمل على الاثنين بلا كود خاص (أهم إثبات لمرونة O-3):

  ن-1  إيداع سيريتيل عبر provider_gsm **رقماً حقيقياً** (TH-4)
  ن-2  إيداع سيريتيل عبر provider_gsm **كود كاش** (D-17: «رقم الموبايل أو
       كود الكاش» — كلا الشكلين مقبول في balance/history/find_tx)
  ن-3  المصالحة (reconcile) تحسم صف TXTRY عبر الواجهة على المزوّدَين
  ن-4  وضع الظل: لا قيد مباشر — طابور قرار الأدمن (TSAV|shadow)
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import MagicMock

import httpx
import pytest

from database.constants import DepositStatus
from database.manager import db_manager
from database.models import PendingDeposit, User
from services.payments.providers.tsa import TSAProvider
from tests.payments.fakes import ApisyriaFake

KINDS = ["tsa_real", "fake_apisyria"]


# ── عدة ─────────────────────────────────────────────────────────────────────

async def _make_user(uid: int, balance: int = 0) -> User:
    async with db_manager.get_session() as session:
        user = User(telegram_id=uid, username=f"ne{uid}", balance=balance)
        session.add(user)
        await session.commit()
        await session.refresh(user)
        return user


async def _kv(monkeypatch, values: dict):
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, values)


async def _balance(uid: int) -> int:
    from sqlalchemy import select
    async with db_manager.get_session() as session:
        row = (await session.execute(
            select(User).where(User.telegram_id == uid))).scalar_one()
        return int(row.balance or 0)


def _syriatel_provider(kind: str, tx: str, amount: str):
    """مزوّد يجد عملية سيريتيل واردة موجبة (found + status=1 + incoming)."""
    if kind == "tsa_real":
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={
                "found": True, "history_type": "incoming", "status": "1",
                "tran_id": tx, "amount": amount, "currency": "SYP",
                "datetime": datetime.now(timezone.utc).isoformat(),
                "from_name": "x"})
        from tests.tsa.conftest import make_client
        provider = TSAProvider()
        provider._client = lambda c=make_client(handler): c
        return provider
    fake = ApisyriaFake()
    fake.add_syriatel_found(tx, amount=amount)
    return fake


async def _deposit(uid: int, *, provider: str = "tsa_syriatel",
                   amount_cents: int = 3860, marker: str | None = None,
                   age_hours: float = 0.0, gsm: str | None = None):
    dep = await db_manager.get_or_create_auto_deposit(
        user_id=uid, provider=provider, amount_cents=amount_cents,
        method_name="سيريتيل كاش", currency="SYP", raw_amount_text="482500")
    from sqlalchemy import update
    values = {}
    if marker is not None:
        values["admin_message"] = marker
    if gsm is not None:
        values["provider_gsm"] = gsm
    if age_hours:
        values["created_at"] = (datetime.now(timezone.utc)
                                - timedelta(hours=age_hours))
    if values:
        async with db_manager.get_session() as session:
            await session.execute(
                update(PendingDeposit).where(PendingDeposit.id == dep.id)
                .values(**values))
            await session.commit()
    return dep


# ── ن-1/ن-2: provider_gsm بالرقم وبالكود (D-17) — على المزوّدَين ────────────

@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("gsm_label,gsm", [
    ("real_number", "0991112223"),      # ن-1: رقم حقيقي (TH-4)
    ("cash_code", "778899"),            # ن-2: كود كاش (D-17)
])
async def test_ne_1_2_syriatel_deposit_via_gsm_forms(
        monkeypatch, kind, gsm_label, gsm):
    """إيداع سيريتيل يُحل عبر الواجهة على المزوّدَين — ``provider_gsm``
    بالشكلين (رقم/كود) مقبول حرفياً (§4.3: «رقم الموبايل أو كود الكاش») —
    القيد الذري مرة واحدة بالمكافئ الصحيح (C-3: 482500 ل.س → 3860 سنتاً
    بسعر 12500 ل.س/$)."""
    await _kv(monkeypatch, {"tsa_shadow_mode": "false",
                            "dollar_rate": "1250000"})
    uid = {"tsa_real": 830, "fake_apisyria": 831}[kind] \
        + (0 if gsm_label == "real_number" else 10)
    user = await _make_user(uid)
    provider_obj = _syriatel_provider(kind, "NE1", "482500")
    dep = await _deposit(uid, gsm=gsm)

    from services import deposit_auto_service as das
    res = await das.verify_and_credit(dep, "NE1", user, bot=None,
                                      client=provider_obj, gsm=gsm)
    assert res.outcome == "COMPLETED", (kind, gsm_label, res.outcome)
    assert res.final_cents == 3860
    assert await _balance(uid) == 3860
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, dep.id)
        assert row.status == DepositStatus.COMPLETED
        assert row.external_tx_id == "NE1"
        assert str(row.provider_gsm) == gsm


# ── ن-3: المصالحة تحسم TXTRY عبر الواجهة — على المزوّدَين ──────────────────

@pytest.mark.parametrize("kind", KINDS)
async def test_ne_3_reconcile_resolves_txtry_via_interface(
        monkeypatch, kind):
    """صف PENDING عمره >2د بعلامة TXTRY → دورة المصالحة تعيد find_tx عبر
    **الواجهة** (get_payment_provider) وتقيّد ذرياً — على المزوّدَين (نفس
    حارس test_reconcile_picks_old_pending_and_credits بغلاف TSA الحقيقي،
    وهنا بالفيك المطابق للعقود أيضاً)."""
    from scheduler.tsa_jobs import reconcile_pending_tsa_deposits
    await _kv(monkeypatch, {"tsa_shadow_mode": "false",
                            "dollar_rate": "1250000"})
    uid = 840 if kind == "tsa_real" else 841
    await _make_user(uid)
    provider_obj = _syriatel_provider(kind, "NE3", "482500")
    dep = await _deposit(uid, marker="TXTRY|NE3", age_hours=1.0,
                         gsm="0994445566")

    import services.payments as _pp

    async def _fake_get():
        return provider_obj
    monkeypatch.setattr(_pp, "get_payment_provider", _fake_get)

    await reconcile_pending_tsa_deposits(MagicMock())
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, dep.id)
        assert row.status == DepositStatus.COMPLETED, (kind, row.status)
        assert row.external_tx_id == "NE3"
    assert await _balance(uid) == 3860


# ── ن-4: وضع الظل — لا قيد مباشر، طابور قرار الأدمن — على المزوّدَين ───────

@pytest.mark.parametrize("kind", KINDS)
async def test_ne_4_shadow_mode_no_direct_credit(monkeypatch, kind):
    """الظل مفعّل: نتيجة موجبة موجبة → **لا قيد** — الصف طابور قرار أدمن
    بعلامة TSAV|shadow (نفس عرف V16 القائم) — على المزوّدَين."""
    await _kv(monkeypatch, {"tsa_shadow_mode": "true",
                            "dollar_rate": "1250000"})
    uid = 850 if kind == "tsa_real" else 851
    user = await _make_user(uid)
    provider_obj = _syriatel_provider(kind, "NE4", "482500")
    dep = await _deposit(uid, gsm="0997778899")

    from services import deposit_auto_service as das
    res = await das.verify_and_credit(dep, "NE4", user, bot=None,
                                      client=provider_obj,
                                      gsm="0997778899")
    assert res.outcome != "COMPLETED", (kind, res.outcome)
    assert await _balance(uid) == 0, "لا قيد مباشر في وضع الظل"
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, dep.id)
        assert str(row.admin_message or "").startswith("TSAV|shadow")
        assert row.status == DepositStatus.PENDING


_ = Decimal  # (عرف المشروع: Decimal حصراً — إبقاء الاستيراد مقصوداً)
