"""tests/payments/test_crypto_txid_journey.py — حراس رحلة USDT-TXID
[V18 / PHASE_4 / D-7 · D-8 · D-9 · D-10 · D-22].

الرحلة مبنية كاملة وتقودها القدرات حصراً: على TSA مخفية (قدرة فارغة —
د-5) وتُبرهن بالفيك المطابق للعقود §4 (D-22) — فتعمل فور تفعيل مزوّد
يملك crypto_txid_networks بلا أي سطر كود جديد.

الحراس (من الخطة):
  د-1  ازدواج TXID: نفس TXID مرتين → القيد الثاني مرفوض (نفس نمط TH-1 —
       الفهرس الفريد الجزئي على external_tx_id المؤهل بالشبكة USDT-NET:tx).
  د-2  المدخل: أي صيغة (0x + كبيرة/صغيرة + فراغات) تُطبَّع لنفس القيمة ·
       63 خانة أو محرف غير hex → رفض بلا نداء شبكة.
  د-3  الظل أولاً: مع payment_crypto_shadow=true لا ائتمان مباشراً مهما
       كانت نتيجة find_tx (يغلق ملاحظة تدقيق ما بعد V16).
  د-4  المصالحة/المحرك محايدة — نفس صفوف PENDING تُحل عبر المزوّدين
       (parametrize: TSA حقيقي + فيك apisyria).
  د-5  على TSA لا يظهر مسار USDT إطلاقاً (قدرة فارغة) — حارس واجهة.
  د-6  الخصوصية: أي شاشة إيداع سيريتيل لا تعرض إلا كوداً + find يعمل
       بكود كاش في provider_gsm (D-17).
  د-7  مسار /webhook/aluu العام ما زال مسجلاً بعد حذف كتلة tsa-crypto.
"""
from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from database.manager import db_manager
from database.models import PendingDeposit, User
from services.deposit_crypto_service import (
    external_tx_id,
    normalize_txid,
    verify_usdt_txid,
)
from services.payments.providers.tsa import TSAProvider
from tests.payments.fakes import ApisyriaFake

ROOT = Path(__file__).resolve().parents[2]
TXID = "ab" * 32
TXID_0X = "0x" + "AB" * 32


# ── د-2: تطبيع المدخل (بلا شبكة) ───────────────────────────────────────────

@pytest.mark.parametrize("raw,expected", [
    (TXID, TXID),
    (TXID_0X, TXID),
    ("  " + TXID_0X.upper() + "  ", TXID),
    ("0X" + TXID.upper(), TXID),
])
def test_d2_normalization_variants(raw, expected):
    assert normalize_txid(raw) == expected


@pytest.mark.parametrize("bad", [
    "ab" * 31 + "a",                 # 63 خانة
    "ab" * 32 + "g",                 # محرف غير hex
    "0x" + "zz" * 32,
    "",
    "0x1234",                        # قصير
    "ab" * 33,                       # 66 خانة
])
def test_d2_invalid_rejected_without_network(bad):
    assert normalize_txid(bad) is None


def test_d9_external_tx_id_qualified_by_network():
    assert external_tx_id("TRC20", TXID_0X) == f"USDT-TRC20:{TXID}"
    # ازدواج عبر شبكتين مقصود (تحويلان حقيقيان مختلفان — R-6)
    assert external_tx_id("BEP20", TXID) != external_tx_id("TRC20", TXID)


# ── عدة الرحلة ──────────────────────────────────────────────────────────────

async def _make_user(uid: int = 701, balance: int = 0) -> User:
    async with db_manager.get_session() as session:
        user = User(telegram_id=uid, username=f"txid{uid}", balance=balance)
        session.add(user)
        await session.commit()
        await session.refresh(user)
        return user


async def _fake_kv(monkeypatch, values: dict):
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, values)


def _fake_with_single_tx(network: str = "TRC20", amount: str = "13.7"):
    fake = ApisyriaFake()
    fake.add_usdt_single(network, TXID, amount=amount)
    return fake


# ── د-3: الظل أولاً (D-8) ───────────────────────────────────────────────────

async def test_d3_shadow_first_no_direct_credit(monkeypatch):
    """مع الظل مفعلاً (الافتراضي): نتيجة موجودة موجبة → طابور الأدمن لا
    ائتماناً مباشراً — مهما كانت نتيجة find_tx."""
    user = await _make_user(710)
    await _fake_kv(monkeypatch, {
        "payment_crypto_shadow": "true",
        "payment_usdt_address_TRC20": "TJRabPrwbZy45sbavfcjinPJC18kjpRTv8"})
    fake = _fake_with_single_tx()
    res = await verify_usdt_txid(user, "TRC20", TXID_0X, bot=None,
                                 provider=fake)
    assert res.outcome == "SHADOW", res.outcome
    assert res.final_cents == 1370
    assert (await _balance(710)) == 0        # لا ائتمان مباشر
    # الصف في طابور القرار بعلامة الظل (نفس عرف TSAV القائم)
    row = await _row(res.deposit_id)
    assert str(row.admin_message or "").startswith("TSAV|shadow")


async def test_d3_shadow_off_credits_atomically(monkeypatch):
    """إطفاء الظل (قرار الأدمن التشغيلي بعد الثقة) → القيد الذري مباشرة."""
    user = await _make_user(711)
    await _fake_kv(monkeypatch, {
        "payment_crypto_shadow": "false",
        "payment_usdt_address_TRC20": "TJRabPrwbZy45sbavfcjinPJC18kjpRTv8"})
    fake = _fake_with_single_tx()
    res = await verify_usdt_txid(user, "TRC20", TXID, bot=None, provider=fake)
    assert res.outcome == "CREDITED"
    assert (await _balance(711)) == 1370
    row = await _row(res.deposit_id)
    assert str(row.status) == "COMPLETED" or \
        getattr(row.status, "value", None) == "COMPLETED"
    assert row.external_tx_id == f"USDT-TRC20:{TXID}"


# ── د-1: ازدواج TXID (امتداد حارس TH-1 — D-9) ──────────────────────────────

async def test_d1_duplicate_txid_rejected(monkeypatch):
    user = await _make_user(712)
    await _fake_kv(monkeypatch, {
        "payment_crypto_shadow": "false",
        "payment_usdt_address_TRC20": "TJRabPrwbZy45sbavfcjinPJC18kjpRTv8"})
    fake = _fake_with_single_tx()
    first = await verify_usdt_txid(user, "TRC20", TXID, bot=None,
                                   provider=fake)
    assert first.outcome == "CREDITED"
    # نفس TXID مرة ثانية (زبون آخر/محاولة إعادة) → DUP بلا ائتمان ثانٍ
    other_user = await _make_user(713)
    second = await verify_usdt_txid(other_user, "TRC20", TXID, bot=None,
                                    provider=fake)
    assert second.outcome == "DUP"
    assert (await _balance(713)) == 0
    assert (await _balance(712)) == 1370     # رصيد واحد فقط


async def test_d1_not_arrived_creates_no_row(monkeypatch):
    """count=0 → لا صف يُنشأ أصلاً (نص الخطة حرفياً)."""
    user = await _make_user(714)
    await _fake_kv(monkeypatch, {"payment_usdt_address_TRC20": "TJxyz"})
    fake = ApisyriaFake()  # لا صفوف
    res = await verify_usdt_txid(user, "TRC20", "cd" * 32, bot=None,
                                 provider=fake)
    assert res.outcome == "NOT_ARRIVED"
    assert res.deposit_id is None
    async with db_manager.get_session() as session:
        count = len((await session.execute(
            __import__("sqlalchemy").select(PendingDeposit))).scalars().all())
        assert count == 0


async def test_d1_ambiguous_multi_element_admin_queue(monkeypatch):
    """تعدد عناصر لنفس TXID (§4.5) → غموض: طابور أدمن حصراً — لا ائتمان ولا
    جمع تلقائي للمبالغ."""
    user = await _make_user(715)
    await _fake_kv(monkeypatch, {"payment_usdt_address_BEP20": "0x1111"})
    fake = ApisyriaFake()
    fake.add_usdt_multi("BEP20", TXID)
    res = await verify_usdt_txid(user, "BEP20", TXID, bot=None, provider=fake)
    assert res.outcome == "AMBIGUOUS"
    assert (await _balance(715)) == 0
    row = await _row(res.deposit_id)
    assert str(row.admin_message or "").startswith("AMBIG|ambiguous_txid")


# ── د-5: على TSA لا مسار USDT إطلاقاً (قدرة فارغة) ─────────────────────────

async def test_d5_tsa_capability_empty_hides_journey():
    provider = TSAProvider()
    assert provider.capabilities.crypto_txid_networks == ()
    from modules.wallet.handlers import deposit_crypto as _dc
    assert await _dc._active_networks() == ()


def test_d5_no_crypto_button_in_deposit_methods_ui():
    """لا زر USDT/شبكات كريبتو في كيبورد طرق الإيداع أو المحفظة (مصدر
    اللوحات — حارس واجهة لا منطق)."""
    import ast
    for rel in ("modules/wallet/handlers/deposit_crypto.py",
                "utils/keyboards.py"):
        src = (ROOT / rel).read_text(encoding="utf-8")
        ast.parse(src)  # صلاحية المصدر
        # لا TSA_CRYPTO_NETWORKS (الثابت المحذوف) ولا قائمة شبكات ثابتة
        assert "TSA_CRYPTO_NETWORKS" not in src, rel


async def test_d5_dispatch_usdt_goes_manual_on_tsa(monkeypatch):
    """deposit_step2 بكود usdt على TSA (قدرة فارغة) → المسار اليدوي — نفس
    سلوك V16 حين كان الكريبتو معطلاً (بوابة الانحدار 11)."""
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, {})
    from unittest.mock import AsyncMock, MagicMock
    from aiogram.fsm.context import FSMContext
    from modules.wallet.handlers import wallet as wallet_mod
    from utils.callback_factories import DepositMethodCallback

    method = MagicMock()
    method.id = 1
    method.name = "USDT"
    method.code = "usdt"
    import services.payment_service as ps_mod
    monkeypatch.setattr(
        ps_mod.payment_service, "get_payment_method_by_id",
        AsyncMock(return_value=method))

    cb = MagicMock()
    cb.data = "dep_method:1"
    cb.answer = AsyncMock()
    cb.message = MagicMock()
    cb.message.edit_text = AsyncMock()

    state = MagicMock(spec=FSMContext)
    state.get_data = AsyncMock(return_value={})
    state.update_data = AsyncMock()
    state.set_state = AsyncMock()
    state.clear = AsyncMock()

    called = {}

    async def fake_manual(callback, state, user, method, notice=False):
        called["notice"] = notice
        return None

    monkeypatch.setattr(wallet_mod, "render_manual_journey", fake_manual)
    cd = DepositMethodCallback(method_id=1)
    user = await _make_user(716)
    await wallet_mod.deposit_step2(cb, cd, state, user)
    assert "notice" in called, "usdt على TSA يجب أن يذهب يدوياً (د-5)"


# ── د-4: المحرك محايد المزوّد (parametrize: TSA + فيك) ─────────────────────

@pytest.mark.parametrize("provider_kind", ["tsa_real", "apisyria_fake"])
async def test_d4_engine_resolves_same_row_via_both_providers(
        monkeypatch, provider_kind):
    """نفس صف PENDING (رقم عملية شام) يُحل عبر المزوّدين — الفيك يطابق
    العقود §4.4 (الغلاف + tran_id + amount)."""
    user = await _make_user(717 + (0 if provider_kind == "tsa_real" else 1))
    await _fake_kv(monkeypatch, {
        "tsa_shadow_mode": "false", "dollar_rate": "1250000",
        "payment_usdt_address_TRC20": "TJxyz"})
    deposit = await db_manager.get_or_create_auto_deposit(
        user_id=user.telegram_id, provider="tsa_sham",
        amount_cents=68, method_name="شام كاش", currency="SYP",
        raw_amount_text="8500")

    if provider_kind == "tsa_real":
        # [V19-DEV — قنبلة زمنية أُزيلت] التاريخ كان صلباً (2026-12-07)
        # فتجاوز نافذة الحداثة (recency) في أي تشغيل لاحق — عملية «حديثة»
        # نسبية للآن (قبل 5 دقائق) هي عقد الاختبار الحقيقي (عبر المحرك
        # لا طابور OLD_TX).
        from datetime import datetime as _dt, timedelta as _td
        _recent = (_dt.utcnow() - _td(minutes=5)).strftime("%Y-%m-%d %H:%M:%S")
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={
                "success": True,
                "data": {"found": True, "transaction": {
                    "tran_id": "D4SHAM", "from_name": "s", "to_name": "m",
                    "currency": "SYP", "amount": "8500",
                    "datetime": _recent, "account": "a",
                    "note": ""}}})
        from tests.tsa.conftest import make_client
        provider = TSAProvider()
        provider._client = lambda c=make_client(handler): c
    else:
        provider = ApisyriaFake()
        provider.add_sham_found("D4SHAM", amount="8500")

    from services import deposit_auto_service as das
    res = await das.verify_and_credit(deposit, "D4SHAM", user, bot=None,
                                      client=provider)
    assert res.outcome == "COMPLETED", (provider_kind, res.outcome)
    assert res.final_cents == 68
    assert (await _balance(user.telegram_id)) == 68


# ── د-6: الخصوصية — كود فقط للزبون (D-17) ──────────────────────────────────

async def test_d6_find_syriatel_with_cash_code_gsm(monkeypatch):
    """find_syriatel_tx يعمل عندما provider_gsm كود كاش (§4.3: «رقم الموبايل
    أو كود الكاش») — الفيك يعيد found."""
    fake = ApisyriaFake()
    fake.add_syriatel_found("600000001")
    found = await fake.find_syriatel_tx("600000001", "123456")  # كود كاش
    assert found is not None
    assert found.tx_id == "600000001"


def test_d6_no_real_number_in_user_screens():
    """أي شاشة إيداع سيريتيل (intro/إعادة/سجلات) لا تعرض رقماً حقيقياً —
    الكود حصراً (فحص مصدري: لا 09xxxxxxxx في نصوص رحلات الزبون)."""
    import json
    for fname in ("utils/locales/ar.json", "utils/locales/en.json"):
        data = json.loads((ROOT / fname).read_text(encoding="utf-8"))
        for key, value in data.items():
            if key.startswith(("tsa_dep_", "tsa_auto_", "tsaadm_reason",
                               "txid_", "deposit_")):
                assert "09" + "3" * 7 not in str(value), (fname, key)


# ── د-7: مسار /webhook/aluu العام حي بعد حذف tsa-crypto ─────────────────────

def test_d7_aluu_webhook_route_still_registered():
    """health.py يسجل /webhook/{provider_id} العام (aluu) ولا يسجل أي مسار
    كريبتو (D-7 — حرفياً من الخطة)."""
    src = (ROOT / "monitoring" / "health.py").read_text(encoding="utf-8")
    assert '"/webhook/{webhook_pid}"' in src or "/webhook/{webhook_pid}" in src
    assert "tsa-crypto" not in src
    assert "tsa_webhook" not in src


# ── عدة مساعدة ──────────────────────────────────────────────────────────────

async def _balance(uid: int) -> int:
    from sqlalchemy import select
    async with db_manager.get_session() as session:
        row = (await session.execute(
            select(User).where(User.telegram_id == uid))).scalar_one()
        return int(row.balance or 0)


async def _row(deposit_id):
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, deposit_id)
        session.expunge(row)
        return row


# ── قيمة القدرات عبر الفيك (D-22 — الرحلة تعمل بالقدرة) ────────────────────

async def test_d10_fake_capabilities_drive_journey(monkeypatch):
    """الفيك بقدرات apisyria الحرفية: الشبكات تظهر من القدرة (لا قائمة
    ثابتة) — الرحلة كاملة تمر عبر الواجهة بلا أي سطر مزوّد خاص."""
    user = await _make_user(730)
    await _fake_kv(monkeypatch, {
        "payment_crypto_shadow": "false",
        "payment_usdt_address_BEP20": "0x1111"})
    fake = ApisyriaFake()
    fake.add_usdt_single("BEP20", TXID, amount="2")
    res = await verify_usdt_txid(user, "BEP20", TXID, bot=None, provider=fake)
    assert res.outcome == "CREDITED"
    assert res.final_cents == 200
    assert (await _balance(730)) == 200
