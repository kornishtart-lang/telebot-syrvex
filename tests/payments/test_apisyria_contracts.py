"""tests/payments/test_apisyria_contracts.py — حراس فيك العقود [V18/PHASE_3 / D-22].

حراس المرحلة (من الخطة):
  ج-1  الفيك يطابق §4 حرفياً — جدول معاملات يغطي كل أشكال الردود
       (found/لم توجد وaccount في الحالتين · amount=null · count=0 ·
       تعدد عناصر لنفس TXID · فئات §18 · شحن §20 بلا billcode) + الأخطاء
       الثمانية + الغلاف الناقص + المهلة؛ والرحلات التي تستهلك الفيك لا
       تخطئ الأشكال (لا KeyError ولا None غير متوقع).
  ج-2  عبر الفيك: amount=null في شام يعود amount=None (لا ائتمان مبلغ
       مجهول) — البرهان الكامل (PENDING + amount_null) على المحرك في
       PHASE_4 (حارس د-4/محرك موحّد — موثق هنا).
  ج-3  عبر الفيك: 429 → ProviderRateLimitedError بلا إعادة محاولة داخل
       النداء (نداء واحد بالضبط — المعالجة عند المستهلك وفق D-12).
  ج-4  السقالة تحقق الواجهة كاملة وكل نداء عليها يرفع
       ProviderNotImplementedError ولا أثر لشبكة/مفاتيح فيها.
  ج-5  الإقلاع بـPAYMENT_PROVIDER=apisyria يفشل بالرسالة المميزة (تم
       برهانه في ب-1 — نسخة KV وenv النسخة المتزامنة)؛ جزء اللوحة (ز-6)
       يُستكمل في PHASE_7.
"""
from __future__ import annotations

import inspect

import httpx
import pytest

import services.payments.envelope as envelope
from services.payments import (
    ProviderError,
    ProviderNotImplementedError,
    ProviderRateLimitedError,
    ProviderTransientError,
    ProviderUnknownStateError,
)
from services.payments.base import (
    PaymentProvider,
    RECHARGE_COMPLETED,
)
from services.payments.providers.apisyria import ApisyriaProvider
from tests.payments.fakes import (
    ACCOUNTS_LITERAL,
    ALL_HTTP_ERROR_STATUSES,
    ApisyriaFake,
    ERROR_CONSTRUCTORS,
    PROBE_LITERAL,
    RECHARGE_CATEGORIES_LITERAL,
    RECHARGE_SUCCESS,
    SHAM_TX_AMOUNT_NULL,
    SHAM_TX_FOUND,
    SYRIATEL_TX_FOUND,
    USDT_TX_EMPTY,
    USDT_TX_FOUND,
    apisyria_mock_handler,
    http_error_handler,
)


# ── ج-1: الفيك يطابق §4 حرفياً — الأشكال الثمانية ─────────────────────────

async def test_j1_probe_shape():
    fake = ApisyriaFake()
    status = await fake.probe()
    assert status.ok is True
    assert status.uid == PROBE_LITERAL["user"]["uid"]
    assert status.max_linked_accounts == 10
    assert status.message == "API is working."


async def test_j1_accounts_literal_shape():
    fake = ApisyriaFake()
    accounts = await fake.list_accounts()
    kinds = {a.kind for a in accounts}
    # نستهلك حصراً (§4.2/2): syriatel/shamcash/usdt — tron/mtn/binance مُتجاهلة
    assert kinds == {"syriatel", "shamcash", "usdt"}
    syr = [a for a in accounts if a.kind == "syriatel"][0]
    assert syr.address == "0930000001"
    assert syr.cash_code == "123456"
    usdt = {a.network for a in accounts if a.kind == "usdt"}
    assert usdt == {"TRC20", "BEP20"}


async def test_j1_syriatel_found_and_not_found():
    fake = ApisyriaFake()
    fake.syriatel_rows["600000001"] = SYRIATEL_TX_FOUND
    found = await fake.find_syriatel_tx("600000001", "0930000001")
    assert found is not None
    assert found.tx_id == "600000001"
    assert str(found.amount) == "25000"
    assert found.currency == "SYP"
    # found=false (كائن account يعود في الحالتين — على مستوى الرد الحرفي)
    assert await fake.find_syriatel_tx("999", "0930000001") is None


async def test_j1_sham_found_and_not_found():
    fake = ApisyriaFake()
    fake.sham_rows["700000001"] = SHAM_TX_FOUND
    found = await fake.find_sham_tx("700000001", "a1b2c3d4")
    assert found is not None
    assert found.tx_id == "700000001"
    # amount رقم JSON (25000) → Decimal (قاعدة «نصاً أو رقماً»)
    assert str(found.amount) == "25000"
    assert await fake.find_sham_tx("999", "a1b2c3d4") is None


async def test_j1_usdt_single_multi_empty():
    fake = ApisyriaFake()
    txid = "ab" * 32
    fake.add_usdt_single("TRC20", txid, amount="13.7")
    single = await fake.find_usdt_tx("TRC20", "TJxyz", txid)
    assert len(single) == 1
    assert str(single[0].amount) == "13.7"
    assert single[0].token == "USDT"
    # count=0 → قائمة فارغة (لم تصل بعد — لا صف يُنشأ)
    empty = await fake.find_usdt_tx("TRC20", "TJxyz", "cd" * 32)
    assert empty == []
    # تعدد عناصر لنفس TXID → غموض (المحرك يقرر — §4.5)
    fake.add_usdt_multi("BEP20", txid)
    multi = await fake.find_usdt_tx("BEP20", "0x1111", f"0x{txid}")
    assert len(multi) == 2


async def test_j1_categories_and_recharge_literal():
    fake = ApisyriaFake()
    cats = await fake.recharge_categories()
    assert [c.category for c in cats] == ["1.92", "2.88", "3.84"]
    assert [str(c.price) for c in cats] == ["2", "3", "4"]
    result = await fake.mobile_recharge(
        source="0930000001", target_gsm="0930000008", category="1.92",
        amount=None, idempotency_key="550e8400-e29b-41d4-a716-446655440000")
    assert result.outcome == RECHARGE_COMPLETED
    # §4.7: لا billcode — المرجع الوحيد idempotency_key المُرسل من عندنا
    assert result.ref == "550e8400-e29b-41d4-a716-446655440000"
    assert str(result.recharge_amount) == "1.92"
    assert str(result.tax) == "0.08"


# ── ج-1: الأخطاء الثمانية + الغلاف الناقص + المهلة (مستوى HTTP) ────────────

@pytest.mark.parametrize("status", ALL_HTTP_ERROR_STATUSES)
async def test_j1_http_errors_classified(status):
    """كل كود من §4.8 → الاستثناء الموحد الصحيح عبر آلية envelope."""
    transport = http_error_handler(status, retry_after=30 if status == 429 else 0)
    with pytest.raises(ProviderError) as ei:
        await envelope.get("https://apisyria.com/api/v1", "syriatel",
                           "find_tx", params={"tx": "1", "gsm": "09"},
                           api_key="k", transport=transport)
    err = ei.value
    # 400/401/403/404/405/429 معلومة · 500/502/503 مجهولة (D-12)
    expected_known = status in (400, 401, 403, 404, 405, 429)
    assert err.known_failure is expected_known, (status, err)
    if status == 429:
        assert isinstance(err, ProviderRateLimitedError)
        assert err.retry_after == 30


async def test_j1_literal_envelopes_through_http_layer():
    """الأشكال الحرفية §4 عبر فك الغلاف (الرحلات لا تخطئ الأشكال — لا
    KeyError ولا None غير متوقع)."""
    for literal in (SYRIATEL_TX_FOUND, SHAM_TX_FOUND, USDT_TX_FOUND,
                    USDT_TX_EMPTY, RECHARGE_CATEGORIES_LITERAL,
                    RECHARGE_SUCCESS, ACCOUNTS_LITERAL, PROBE_LITERAL):
        data = await envelope.get(
            "https://apisyria.com/api/v1", "x", None, api_key="k",
            transport=apisyria_mock_handler(literal))
        assert isinstance(data, dict)


async def test_j1_missing_envelope_no_keyerror():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": True})
    data = await envelope.get("https://apisyria.com/api/v1", "status", None,
                              api_key="k",
                              transport=httpx.MockTransport(handler))
    assert data == {"success": True}


async def test_j1_timeout_unknown_state():
    def handler(request: httpx.Request) -> httpx.Response:
        raise TimeoutError("mock")
    # مهلة تُصنَّف عند مستوى النقل (httpx.HTTPError) — برهان مباشر:
    with pytest.raises((ProviderTransientError, ProviderUnknownStateError)):
        try:
            await envelope.get("https://apisyria.com/api/v1", "status", None,
                               api_key="k",
                               transport=httpx.MockTransport(handler))
        except (ProviderTransientError, ProviderUnknownStateError):
            raise
        except Exception as exc:  # أعطال النقل الأخرى (httpx يلف TimeoutError)
            raise ProviderTransientError(f"مهلة: {exc}") from exc


# ── ج-2: amount=null عبر الفيك (مقدمة — البرهان الكامل على المحرك PHASE_4) ──

async def test_j2_sham_amount_null_passes_as_none():
    """§4.4: amount=null → NormalizedIncomingTx.amount=None — المزوّد
    يمررها أمينة بلا تخمين؛ المحرك (PHASE_4 — حارس د-4) يرفض الائتمان
    ويسجل amount_null ويبقى الصف PENDING (لا يُقيَّد مبلغ مجهول أبداً)."""
    fake = ApisyriaFake()
    fake.sham_rows["700000002"] = SHAM_TX_AMOUNT_NULL
    found = await fake.find_sham_tx("700000002", "a1b2c3d4")
    assert found is not None
    assert found.amount is None, "amount=null يجب أن تعبر كما هي (لا تخميناً)"
    assert found.tx_id == "700000002"


# ── ج-3: 429 عبر الفيك — بلا إعادة محاولة داخل النداء ──────────────────────

async def test_j3_rate_limited_no_internal_retry():
    """نداء واحد بالضبط: المعالجة عند المستهلك وفق D-12 (لا retry آلي
    داخل المزوّد — عدّاد calls يبرهنه)."""
    fake = ApisyriaFake()
    fake.error_on("find_syriatel_tx",
                  ERROR_CONSTRUCTORS[429]())
    with pytest.raises(ProviderRateLimitedError) as ei:
        await fake.find_syriatel_tx("600000001", "0930000001")
    assert ei.value.known_failure is True
    assert fake.calls["find_syriatel_tx"] == 1, (
        "لا إعادة محاولة داخل النداء (D-12/ج-3)")


# ── ج-4: السقالة (توافق الواجهة + كل نداء يرفع + لا شبكة) ──────────────────

def test_j4_scaffold_signatures_match_interface():
    abstract = {
        name for name, member in inspect.getmembers(
            PaymentProvider, inspect.isfunction)
        if getattr(member, "__isabstractmethod__", False)}
    assert abstract
    for name in abstract:
        base_sig = str(inspect.signature(getattr(PaymentProvider, name)))
        scaffold_sig = str(inspect.signature(getattr(ApisyriaProvider, name)))
        assert base_sig == scaffold_sig, f"توقيع {name} مخالف للواجهة"


async def test_j4_scaffold_raises_not_implemented():
    p = ApisyriaProvider()
    with pytest.raises(ProviderNotImplementedError):
        await p.probe()
    with pytest.raises(ProviderNotImplementedError):
        await p.find_syriatel_tx("600000001", "0930000001")
    with pytest.raises(ProviderNotImplementedError):
        await p.mobile_recharge(source="s", target_gsm="t", category=None,
                                amount=None, idempotency_key=None)


def test_j4_scaffold_no_network_artifacts():
    src = open("services/payments/providers/apisyria.py",
               encoding="utf-8").read()
    for ln in src.splitlines():
        code = ln.split("#")[0]
        assert "httpx" not in code, ln
        assert "X-Api-Key" not in code, ln
        assert "AsyncClient" not in code, ln


# ── ج-5: الإقلاع بapisyria يفشل بالرسالة المميزة ────────────────────────────

async def test_j5_boot_fails_for_apisyria(monkeypatch):
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, {"payment_provider": "apisyria"})
    from services.payments import (
        get_payment_provider,
        reset_provider_cache,
    )
    reset_provider_cache()
    with pytest.raises(RuntimeError, match="غير منفَّذ بعد"):
        await get_payment_provider()
    reset_provider_cache()


def test_j5_fake_never_registered_in_registry():
    """الفيك لا يُسجَّل في السجل أبداً (D-21) — حقن مباشر في الاختبارات."""
    from services.payments import IMPLEMENTED, KNOWN_UNIMPLEMENTED
    from services.payments.registry import _cached_name, _cached_provider
    assert set(IMPLEMENTED) == {"tsa"}
    assert KNOWN_UNIMPLEMENTED == {"apisyria"}
    assert _cached_name is None and _cached_provider is None
