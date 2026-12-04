"""tests/sms/test_smspool_client.py — [PHASE_12 / المرحلة 2] اختبارات وحدة
عميل SMSPool (httpx) — إلزامية بخطة النقل §5 - المرحلة 2.

يغطي عبر httpx.MockTransport: نجاح الشراء، فشل success الصارم ("false"
نصي)، استجابة ناقصة، رصيد Decimal، سعر dict/list/≤0، retry على 503 ثم
نجاح، non-JSON ثم نجاح، فشل الإلغاء → False، صلاحية الكاش (TTL) وسباق
القفل، وهيدر Bearer (المفتاح لا يوضع في URL أبداً).
"""
from __future__ import annotations

import asyncio

from decimal import Decimal
from unittest.mock import patch

import httpx
import pytest

from modules.sms.services.smspool import SMSPoolClient, SMSPoolError


# ── أدوات مساعدة ──────────────────────────────────────────────────────────

def _make_client(handler) -> SMSPoolClient:
    """عميل حقيقي محقون بموصل MockTransport (بدون أي نداء شبكي)."""
    c = SMSPoolClient()
    # مفتاح محلول مسبقاً — لا DB ولا env في اختبار الوحدة
    c._api_key = "test-secret-key"
    c._creds_resolved = True
    mock_client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        timeout=httpx.Timeout(SMSPoolClient.REQUEST_TIMEOUT),
    )
    c._client = mock_client
    return c


@pytest.fixture(autouse=True)
def _fast_retries(monkeypatch):
    """إلغاء الانتظار الفعلي بين المحاولات (2^attempt ث) — منطق التراجع
    نفسه يُختبر، بلا إبطاء البطارية."""
    async def _no_sleep(seconds):
        return None
    monkeypatch.setattr(asyncio, "sleep", _no_sleep)


def _json_response(payload, status=200):
    return httpx.Response(
        status, json=payload,
        headers={"Content-Type": "application/json"})


# ── شراء الرقم ─────────────────────────────────────────────────────────────

async def test_purchase_number_success():
    """نجاح الشراء: التحقق الصارم من success=True + وجود order_id/number."""
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["auth"] = request.headers.get("Authorization")
        seen["content_type"] = request.headers.get("Content-Type")
        return _json_response({
            "success": 1, "order_id": 555123, "number": "+15550001111",
            "expires_in": 600, "country": "US", "service": "telegram",
        })

    client = _make_client(handler)
    result = await client.purchase_number("1", "4")
    assert result == {
        "order_id": "555123", "phone": "+15550001111",
        "expires_in": 600, "country": "US", "service": "telegram",
    }
    # POST /purchase/sms — مصادقة Bearer في الهيدر (لا query param) + جسم
    # form-urlencoded (data= وليس json=) — عقد §4.1
    assert seen["path"] == "/purchase/sms"
    assert seen["auth"] == "Bearer test-secret-key"
    assert "telegram" not in seen.get("auth", "")


async def test_purchase_strict_success_string_false():
    """success="false" (نصي) يجب أن يُرفض — التحقق الصارم (falsy string)."""
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response({"success": "false", "message": "no stock"})

    client = _make_client(handler)
    with pytest.raises(SMSPoolError, match="فشل شراء الرقم"):
        await client.purchase_number("1", "4")


async def test_purchase_missing_fields():
    """نجاح لكن بلا order_id/number → استجابة ناقصة ترفض صراحة."""
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response({"success": 1})

    client = _make_client(handler)
    with pytest.raises(SMSPoolError, match="استجابة ناقصة"):
        await client.purchase_number("1", "4")


# ── الرصيد والسعر ──────────────────────────────────────────────────────────

async def test_balance_decimal():
    """الرصيد يُعاد Decimal من نص/رقم — لا float في المالية."""
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response({"balance": "12.34"})

    client = _make_client(handler)
    balance = await client.get_balance()
    assert isinstance(balance, Decimal)
    assert balance == Decimal("12.34")


async def test_price_dict_response():
    """السعر من dict فيه price → سنتات integer موجب."""
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response({"price": "0.42"})

    client = _make_client(handler)
    assert await client.get_service_price("1", "4") == 42


async def test_price_list_response():
    """السعر من list (أول عنصر فيه cost) → سنتات integer."""
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response([{"cost": "1.05"}])

    client = _make_client(handler)
    assert await client.get_service_price("1", "4") == 105


@pytest.mark.parametrize("payload", [
    {"price": "0"},
    {"price": "-3"},
])
async def test_price_zero_or_negative_rejected(payload):
    """سعر ≤ 0 → SMSPoolError (لا سطر طلب بسعر صفر)."""
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response(payload)

    client = _make_client(handler)
    with pytest.raises(SMSPoolError):
        await client.get_service_price("1", "4")


# ── إعادة المحاولة (GET فقط) ──────────────────────────────────────────────

async def test_retry_on_503_then_success():
    """503 ثم 200 على GET → retry ثم نجاح (لا استثناء)."""
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(503, text="service unavailable")
        return _json_response({"balance": "5.00"})

    client = _make_client(handler)
    assert await client.get_balance() == Decimal("5.00")
    assert calls["n"] == 3


async def test_retry_on_non_json_then_success():
    """استجابة HTML (Cloudflare مؤقتة) ثم JSON → retry ثم نجاح."""
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(
                200, text="<html><body>cf interstitial</body></html>",
                headers={"Content-Type": "text/html"})
        return _json_response({"balance": "7.25"})

    client = _make_client(handler)
    assert await client.get_balance() == Decimal("7.25")
    assert calls["n"] == 2


async def test_no_retry_on_post_error():
    """POST لا يُعاد (غير تكافؤي) — أول خطأ HTTP يُطلق SMSPoolError فوراً."""
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(500, text="boom")

    client = _make_client(handler)
    with pytest.raises(SMSPoolError):
        await client.check_sms("123")
    assert calls["n"] == 1, "POST must NOT retry (non-idempotent)"


# ── الإلغاء ────────────────────────────────────────────────────────────────

async def test_cancel_failure_returns_false():
    """فشل الإلغاء (HTTP 400 أو success=false) → يُبتلع ويُعاد False."""
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response({"success": False, "message": "too late"})

    client = _make_client(handler)
    assert await client.cancel_sms("123") is False


async def test_cancel_http_error_returns_false():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, text="bad request")

    client = _make_client(handler)
    assert await client.cancel_sms("123") is False


# ── الكاش (TTL) وسباق القفل ────────────────────────────────────────────────

async def test_cache_ttl_validity():
    """_is_cache_valid: false قبل التحديث و true بعده حتى تنقضي TTL."""
    import time as _time
    client = SMSPoolClient()
    assert client._is_cache_valid() is False  # _cache_time=0.0
    client._cache_time = _time.time()
    assert client._is_cache_valid() is True
    # انقضاء TTL: طابع أقدم من CACHE_TTL
    client._cache_time -= SMSPoolClient.CACHE_TTL + 1
    assert client._is_cache_valid() is False


async def test_cache_refresh_single_fetch_under_race():
    """سباق تحديث الكاش: تحديثان متتاليان (متزامنان) يجلبان الكتالوج مرة
    واحدة فقط — قفل _cache_lock + double-check داخل [BUG-02 FIX]."""
    fetches = {"countries": 0, "services": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/country/retrieve_all":
            fetches["countries"] += 1
            return _json_response([{"ID": 1, "name": "US", "short_name": "US"}])
        fetches["services"] += 1
        return _json_response([{"ID": 4, "name": "Telegram"}])

    client = _make_client(handler)
    # تحديثان متزامنان لنفس الكاش المنتهي
    await asyncio.gather(client._refresh_cache(), client._refresh_cache())

    assert fetches == {"countries": 1, "services": 1}, \
        "القفل + double-check يجب أن يمنعا جلب الكتالوج مرتين"
    countries = await client.get_countries()
    services = await client.get_services()
    assert countries[0]["ID"] == 1
    assert services[0]["name"] == "Telegram"


# ── حل المفتاح (DB ثم env) ────────────────────────────────────────────────

async def test_key_resolution_env_fallback(monkeypatch):
    """لا مفتاح في DB → السقوط إلى SMSPOOL_API_KEY من البيئة."""
    client = SMSPoolClient()

    async def fake_get_setting(key, default=None):
        return None  # لا مفتاح في DB

    monkeypatch.setenv("SMSPOOL_API_KEY", "env-secret")
    with patch("services.settings_service.settings_service.get_setting",
               new=fake_get_setting):
        headers = await client._auth_headers()
    assert headers == {"Authorization": "Bearer env-secret"}


async def test_reload_credentials_rereads_sources(monkeypatch):
    """reload_credentials يُعيد القراءة من المصادر (بعد التدوير)."""
    client = SMSPoolClient()

    async def fake_get_setting(key, default=None):
        return None

    monkeypatch.setenv("SMSPOOL_API_KEY", "first-key")
    with patch("services.settings_service.settings_service.get_setting",
               new=fake_get_setting):
        await client._auth_headers()
        assert client._api_key == "first-key"
        monkeypatch.setenv("SMSPOOL_API_KEY", "rotated-key")
        await client.reload_credentials()
        assert client._api_key == "rotated-key"
        assert await client._auth_headers() == {"Authorization": "Bearer rotated-key"}
