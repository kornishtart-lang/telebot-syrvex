"""tests/tsa/test_tsa_client.py — [PLAN_TSA v2.0 / 7-ب-7] اختبارات عميل TSA.

كل السيناريوهات الإلزامية العشرة من ب-7:
  (1) هيدر X-Api-Key صحيح على المحلي وmerchant_api_key على الكريبتو ولا
      مفتاح في URL أبداً
  (2) خريطة الحالة كاملة 400/401/403/404/405/429/502/503
  (3) 429 يحمل retry_after
  (4) find_tx شام غير موجودة = 200+found=false → None
  (5) سيريتيل: صادر outgoing → رفض بسببه، status="0" → رفض بسببه، ثلاثي
      صحيح → TsaTx
  (6) Decimal على النصوص "482500" وعلى الأرقام 0.05 (D18)
  (7) HMAC صحيح/خاطئ/حالة محرفية
  (8) مفاتيح تُقرأ من DB المشفرة أولاً ثم env + reload_credentials يلتقط
  (9) redact_sensitive يخفي المفاتيح في سجلات debug
  (10) التبريد الداخلي ب-6 (نتيجة مخزنة ≥30ث للرصيد)
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
from decimal import Decimal

import httpx
import pytest

from services.tsa_client import (
    SETTINGS_KEY_TSA_API_KEY,
    TsaClient,
    get_tsa_client,
    reload_tsa_credentials,
)
from services.tsa_errors import (
    TsaAuthError,
    TsaForbiddenError,
    TsaNotFoundError,
    TsaPermanentError,
    TsaRateLimitedError,
    TsaTransientError,
    TsaUpstreamError,
)
from tests.tsa.conftest import API_KEY, MERCHANT_KEY, make_client


# ── (1)+(2): الهيدرات ومصفوفة الأخطاء ───────────────────────────────────────

async def test_1_local_header_and_no_key_in_url():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        return httpx.Response(200, json={"found": False})

    client = make_client(handler)
    assert await client.find_sham_tx("288100001") is None
    # httpx يخزّن أسماء الهيدرات بأحرف صغيرة — الالتقاط غير حساس لحالة الأحرف
    assert captured["headers"].get("x-api-key", captured["headers"].get("X-Api-Key")) == API_KEY
    # لا مفتاح في الروابط أبداً (الخط الأحمر 5)
    assert API_KEY not in captured["url"]
    assert MERCHANT_KEY not in captured["url"]


async def test_1_crypto_uses_merchant_api_key_header_exactly():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content.decode())
        return httpx.Response(200, json={
            "track_id": "tr_1", "crypto_address": "0xabc", "pay_amount": "10"})

    client = make_client(handler)
    wl = await client.create_crypto_white_label(
        Decimal("10"), network="BEP20", order_id="DEP-1",
        lifetime_minutes=60, under_paid_coverage=2)
    # هيدر merchant_api_key حرفياً (D2) — ليس Authorization ولا X-Api-Key
    assert captured["headers"]["merchant_api_key"] == MERCHANT_KEY
    assert "Authorization" not in captured["headers"]
    assert "X-Api-Key" not in captured["headers"]
    assert wl["track_id"] == "tr_1"


@pytest.mark.parametrize("code,exc", [
    (400, TsaPermanentError), (404, TsaNotFoundError), (405, TsaPermanentError),
    (401, TsaAuthError), (403, TsaForbiddenError),
    (429, TsaRateLimitedError), (502, TsaUpstreamError), (503, TsaUpstreamError),
    (500, TsaTransientError),
])
async def test_2_error_matrix(code, exc):
    client = make_client(lambda r: httpx.Response(code, json={"error": "x"}))
    with pytest.raises(exc):
        await client.health_check()


async def test_3_rate_limit_carries_retry_after():
    client = make_client(lambda r: httpx.Response(
        429, json={"retry_after": 37}))
    with pytest.raises(TsaRateLimitedError) as ei:
        await client.health_check()
    assert ei.value.retry_after == 37


# ── (4)+(5): find_tx شام/سيريتيل + الشرط الثلاثي D12 ─────────────────────────

async def test_4_sham_not_found_is_200_found_false_then_none():
    """HTTP 200 رغم عدم الوجود (تأكيد حي) → None بلا استثناء."""
    client = make_client(lambda r: httpx.Response(200, json={"found": False}))
    assert await client.find_sham_tx("288100001") is None


async def test_4_sham_found_returns_tsatx():
    def handler(request: httpx.Request) -> httpx.Response:
        assert "action=find_tx" in str(request.url)
        return httpx.Response(200, json={
            "found": True,
            "tran_id": "288100001", "amount": "8500", "currency": "SYP",
            "datetime": "2026-12-01T10:00:00+00:00", "from_name": "زبون"})

    client = make_client(handler)
    tx = await client.find_sham_tx("288100001")
    assert tx is not None
    assert tx.tran_id == "288100001"
    assert tx.amount == Decimal("8500")
    assert tx.currency == "SYP"


async def test_5_syriatel_outgoing_rejected_with_reason():
    client = make_client(lambda r: httpx.Response(200, json={
        "found": True, "history_type": "outgoing", "status": "1",
        "tran_id": "t1", "amount": "1000", "currency": "SYP"}))
    assert await client.find_syriatel_tx("t1") is None
    assert client.last_reject_reason == "outgoing"


async def test_5_syriatel_status_zero_rejected_with_reason():
    client = make_client(lambda r: httpx.Response(200, json={
        "found": True, "history_type": "incoming", "status": "0",
        "tran_id": "t2", "amount": "1000", "currency": "SYP"}))
    assert await client.find_syriatel_tx("t2") is None
    assert client.last_reject_reason == "status=0"


async def test_5_syriatel_triple_condition_ok_returns_tsatx():
    client = make_client(lambda r: httpx.Response(200, json={
        "found": True, "history_type": "incoming", "status": "1",
        "tran_id": "t3", "amount": "482500", "currency": "SYP",
        "datetime": "2026-12-01T10:00:00Z", "from_name": "x"}))
    tx = await client.find_syriatel_tx("t3")
    assert tx is not None and tx.amount == Decimal("482500")


# ── (6): Decimal على الأنواع المختلطة (D18) ─────────────────────────────────

async def test_6_decimal_on_syriatel_text_balance_and_sham_json_number():
    """رصيد شام يعود رقماً JSON (0.05) ورصيد سيريتيل نصاً ("482500")."""
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if "shamcash" in str(request.url):
            return httpx.Response(200, json={"balance": 0.05})
        return httpx.Response(200, json={"balance": "482500"})

    client = make_client(handler)
    assert await client.sham_balance() == Decimal("0.05")
    assert await client.syriatel_balance() == Decimal("482500")


# ── (7): توقيع webhook الكريبتو HMAC-SHA512 ──────────────────────────────────

async def test_7_webhook_signature_ok_uppercase_and_garbage():
    raw = b'{"track_id":"tr_1","status":"Paid"}'
    digest = hmac.new(MERCHANT_KEY.encode(), raw, hashlib.sha512).hexdigest()
    client = make_client(lambda r: httpx.Response(200, json={}))
    # هيدر بأحرف كبيرة ومسافة بيضاء — يُطبَّع ويقارن
    assert await client.verify_crypto_webhook(raw, digest.upper() + "  ") is True
    # توقيع خاطئ
    assert await client.verify_crypto_webhook(raw, "deadbeef" * 16) is False
    # جسم معدّل
    assert await client.verify_crypto_webhook(b"tampered", digest) is False


async def test_7_webhook_without_merchant_key_rejected():
    client = make_client(lambda r: httpx.Response(200, json={}),
                         merchant_api_key=None)
    # لا مفتاح في المنشئ ولا DB ولا env → رفض (لا 500)
    assert await client.verify_crypto_webhook(b"x", "y") is False


# ── (8): المفاتيح DB المشفرة أولاً ثم env + reload_credentials ─────────────

async def test_8_keys_from_db_encrypted_first(monkeypatch, fernet_key):
    from utils.security import encrypt_value
    import tests.tsa.conftest as cf

    store = {SETTINGS_KEY_TSA_API_KEY: encrypt_value("db-key-1")}
    cf.patch_settings_store(monkeypatch, store)
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["k"] = request.headers.get("X-Api-Key")
        return httpx.Response(200, json={"found": False})

    client = TsaClient(transport=httpx.MockTransport(handler),
                       sham_address="a", syriatel_gsm="09")
    assert await client.find_sham_tx("12345") is None
    assert captured["k"] == "db-key-1"   # DB المشفرة تتقدم


async def test_8_reload_credentials_picks_new_key(monkeypatch, fernet_key):
    from utils.security import encrypt_value
    from tests.tsa.conftest import patch_settings_store

    store = {}
    patch_settings_store(monkeypatch, store)
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["k"] = request.headers.get("X-Api-Key")
        return httpx.Response(200, json={"found": False})

    client = TsaClient(transport=httpx.MockTransport(handler),
                       sham_address="a", syriatel_gsm="09")
    # لا مفتاح لا في DB ولا في env (config.settings مُحاكى) → TsaAuthError واضح
    with pytest.raises(TsaAuthError):
        await client.find_sham_tx("12345")
    assert "k" not in captured

    store[SETTINGS_KEY_TSA_API_KEY] = encrypt_value("rotated-key")
    await client.reload_credentials()   # قراءة طازجة بلا إعادة تشغيل
    assert await client.find_sham_tx("12345") is None
    assert captured["k"] == "rotated-key"


# ── (9): redact_sensitive يخفي المفاتيح في السجلات ──────────────────────────

async def test_9_keys_never_in_debug_logs(caplog):
    """جسم خطأ يردد المفتاح بصيغة "api_key": "..." (نمط حقل JSON الحساس) —
    redact_sensitive يخفيه في كل سجلات debug (ب-8)."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"api_key": API_KEY, "detail": "boom"})

    client = make_client(handler)
    with caplog.at_level(logging.DEBUG, logger="services.tsa_client"):
        with pytest.raises(TsaTransientError):
            await client.health_check()
    dumped = "\n".join(r.getMessage() for r in caplog.records)
    assert API_KEY not in dumped
    assert MERCHANT_KEY not in dumped
    assert "[REDACTED]" in dumped


# ── (10): التبريد الداخلي ب-6 ────────────────────────────────────────────────

async def test_10_balance_cooldown_returns_cached_result():
    """sham balance/logs وسيريتيل balance نداء واحد كل ≥30ث — إعادة النتيجة
    المخزنة بدل النداء (مهم لمراقب الرصيد + زر تحديث الأدمن)."""
    calls = {"sham": 0, "syr": 0}
    t = {"now": 1000.0}

    def handler(request: httpx.Request) -> httpx.Response:
        if "shamcash" in str(request.url):
            calls["sham"] += 1
            return httpx.Response(200, json={"balance": 1})
        calls["syr"] += 1
        return httpx.Response(200, json={"balance": "2"})

    client = make_client(handler, clock=lambda: t["now"])
    assert await client.sham_balance() == Decimal("1")
    assert await client.sham_balance() == Decimal("1")   # مخزنة — لا نداء ثان
    assert calls["sham"] == 1
    assert await client.syriatel_balance() == Decimal("2")
    t["now"] += 31.0                                     # انقضى التبريد
    await client.sham_balance()
    assert calls["sham"] == 2


async def test_10_find_tx_has_no_cooldown():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json={"found": False})

    client = make_client(handler)
    await client.find_sham_tx("x1")
    await client.find_sham_tx("x2")
    await client.find_sham_tx("x3")
    assert calls["n"] == 3   # find_tx بلا تبريد حسب الوثائق


# ── إضافات العقد: health_check + list_accounts + singleton ─────────────────

async def test_health_check_returns_user_and_limits():
    client = make_client(lambda r: httpx.Response(200, json={
        "user": "shop@example.com", "limits": 10}))
    body = await client.health_check()
    assert body["user"] == "shop@example.com" and body["limits"] == 10


async def test_list_accounts_returns_list():
    client = make_client(lambda r: httpx.Response(200, json={
        "data": [{"type": "shamcash", "address": "0x1"},
                 {"type": "syriatel", "gsm": "09"}]}))
    accounts = await client.list_accounts()
    assert len(accounts) == 2 and accounts[0]["address"] == "0x1"


async def test_create_white_label_payload_and_response():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content.decode())
        return httpx.Response(200, json={
            "track_id": "tr_9", "crypto_address": "0xADDR",
            "pay_amount": "9.99", "expires_at": "2026-12-02T10:00:00Z"})

    client = make_client(handler)
    wl = await client.create_crypto_white_label(
        Decimal("10"), network="SOL", order_id="DEP-42",
        lifetime_minutes=120, under_paid_coverage=3)
    # هيدر merchant_api_key حرفياً (D2) — لا Authorization ولا X-Api-Key
    assert captured["headers"]["merchant_api_key"] == MERCHANT_KEY
    assert "Authorization" not in captured["headers"]
    assert captured["body"]["order_id"] == "DEP-42"
    assert captured["body"]["lifetime"] == 120
    assert captured["body"]["under_paid_coverage"] == 3
    assert captured["body"]["network"] == "SOL"
    assert captured["body"]["amount"] == "10"
    assert wl["track_id"] == "tr_9" and wl["crypto_address"] == "0xADDR"


def test_singleton_lazy_and_reload():
    c1 = get_tsa_client()
    assert get_tsa_client() is c1
    import asyncio
    asyncio.get_event_loop().run_until_complete(reload_tsa_credentials())
    assert get_tsa_client() is c1  # نفس الكائن — القراءة طازجة داخلياً
