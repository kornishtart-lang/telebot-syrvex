"""tests/smm/test_smmpro_client.py — [PHASE_14 / المرحلة 2] اختبارات وحدة
عميل SMM PRO (httpx) — إلزامية بالخطة §3.10-ز.

يغطي عبر httpx.MockTransport (كل بنود الخطة):
  - نجاح add ({order: int}) ورفض error (HTTP 200!) وغياب order.
  - ترجمة الحالات الست + قيمة مجهولة.
  - balance Decimal (وفشله → Decimal("0") لا استثناء).
  - التحويل الصارم rate/min/max نص↔أرقام (قيمة تالفة → SmmProError).
  - retry للقراءات على 503 ثم نجاح — ولا retry على add بعد فشل واحد.
  - كاش TTL وسباق القفل.
  - bulk 100 + تجزئة (النداء واحد لكل دفعة ≤100).
  - get_service من الكاش (التحويل الصارم).
  - المفتاح في جسم POST حصراً (لا هيدر Bearer — عقد v2).
"""
from __future__ import annotations

import asyncio
import time

from decimal import Decimal
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from modules.smm.services.smmpro import SmmProClient, SmmProError
from modules.smm.services.smmpro_provider import SmmproProvider, _to_bool


# ── أدوات مساعدة ──────────────────────────────────────────────────────────

def _make_client(handler, base_url: str = "https://smmpro.one/api/v2") -> SmmProClient:
    """عميل حقيقي محقون بموصل MockTransport (بدون أي نداء شبكي)."""
    c = SmmProClient(api_key="test-secret-key", base_url=base_url)
    mock_client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        timeout=httpx.Timeout(SmmProClient.REQUEST_TIMEOUT),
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


def _read_body(request: httpx.Request) -> dict:
    """فك جسم form-urlencoded إلى dict."""
    from urllib.parse import parse_qs
    parsed = parse_qs(request.content.decode("utf-8"))
    return {k: v[0] for k, v in parsed.items()}


# ── create_order (action=add — كتابة: لا retry أبداً) ─────────────────────

async def test_create_order_success():
    """نجاح add: {order: int} → order_id نص + charge Decimal."""
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = _read_body(request)
        seen["auth"] = request.headers.get("Authorization")
        return _json_response({"order": 987654, "charge": "1.25"})

    client = _make_client(handler)
    result = await client.create_order("10", "https://instagram.com/x", 1000)
    assert result["order_id"] == "987654"
    assert result["charge"] == Decimal("1.25")
    # عقد v2: POST إلى نقطة النهاية الوحيدة + المفتاح في الجسم حصراً
    # (لا Bearer header — عكس SMSPool).
    assert seen["body"]["key"] == "test-secret-key"
    assert seen["body"]["action"] == "add"
    assert seen["body"]["service"] == "10"
    assert seen["body"]["link"] == "https://instagram.com/x"
    assert seen["body"]["quantity"] == "1000"
    assert seen["auth"] is None, "v2 contract: key goes in the POST body, NOT a header"


async def test_create_order_error_key_with_http_200():
    """عقد الأخطاء v2: error مع HTTP 200 = فشل صريح → SmmProError."""
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response({"error": "Not enough funds"})

    client = _make_client(handler)
    with pytest.raises(SmmProError, match="Not enough funds"):
        await client.create_order("10", "https://instagram.com/x", 1000)


async def test_create_order_missing_order_field():
    """نجاح بلا order → استجابة ناقصة ترفض صراحة (نمط purchase_number)."""
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response({"something": "else"})

    client = _make_client(handler)
    with pytest.raises(SmmProError, match="order مفقود"):
        await client.create_order("10", "https://instagram.com/x", 1000)


async def test_add_never_retries():
    """الكتابة غير تكافؤية: فشل شبكي واحد على add → SmmProError فوراً
    (لا retry أبداً — قد تُنشئ طلبات مزدوجة)."""
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(503, text="boom")

    client = _make_client(handler)
    with pytest.raises(SmmProError):
        await client.create_order("10", "https://instagram.com/x", 1000)
    assert calls["n"] == 1, "add MUST NOT retry (non-idempotent write)"


async def test_add_retries_on_5xx_then_success_for_reads():
    """القراءات تكافؤية: 503 ثم 200 → إعادة المحاولة تنجح (نمط _get)."""
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(503, text="boom")
        return _json_response({"balance": "12.34", "currency": "USD"})

    client = _make_client(handler)
    balance = await client.get_balance()
    assert balance == Decimal("12.34")
    assert calls["n"] == 2


# ── الحالات (action=status) ────────────────────────────────────────────────

@pytest.mark.parametrize("provider_status,expected", [
    ("Pending", "IN_PROGRESS"),
    ("Processing", "IN_PROGRESS"),
    ("In progress", "IN_PROGRESS"),
    ("Completed", "COMPLETED"),
    ("Partial", "PARTIAL"),
    ("Canceled", "CANCELLED"),
])
async def test_status_translation_all_six(provider_status, expected):
    """ترجمة الحالات الست بخريطة §2.4 حرفياً من الحقل الحرفي status."""
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response({
            "charge": "0.50", "start_count": 1000, "remains": 0,
            "status": provider_status, "currency": "USD",
        })

    client = _make_client(handler)
    result = await client.get_order_status("123")
    assert result["status"] == expected


async def test_status_unknown_value_flagged():
    """قيمة مجهولة → UNKNOWN:... (تجاهل مع تسجيل — لا اجتهاد)."""
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response({"charge": "0.5", "status": "Weird", "remains": 0})

    client = _make_client(handler)
    result = await client.get_order_status("123")
    assert result["status"].startswith("UNKNOWN:")
    assert "Weird" in result["status"]


async def test_status_normalization_types():
    """التطبيع: charge → Decimal، start_count/remains → int أو None."""
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response({
            "charge": "1.25", "start_count": "500", "remains": "25",
            "status": "Partial", "currency": "USD",
        })

    client = _make_client(handler)
    result = await client.get_order_status("123")
    assert result["charge"] == Decimal("1.25")
    assert result["start_count"] == 500
    assert result["remains"] == 25


# ── balance ────────────────────────────────────────────────────────────────

async def test_balance_decimal_from_string():
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response({"balance": "9.01", "currency": "USD"})

    client = _make_client(handler)
    assert await client.get_balance() == Decimal("9.01")


async def test_balance_invalid_value_returns_zero_not_raise():
    """رصيد تالف → Decimal("0") لا استثناء (نمط smspool)."""
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response({"balance": "not-a-number"})

    client = _make_client(handler)
    assert await client.get_balance() == Decimal("0")


# ── التحويل الصارم في الـ Adapter (get_service) ───────────────────────────

async def test_get_service_strict_conversion():
    """get_service من الكاش بتحويل صارم: rate نص → Decimal، min/max نص →
    int، الأعلام → bool."""
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response([
            {"service": "10", "name": "Instagram Followers",
             "category": "Instagram", "rate": "1.25", "min": "100",
             "max": "100000", "refill": True, "cancel": False,
             "dripfeed": False},
        ])

    with patch.object(SmmProClient, "CACHE_TTL", 60):
        client = _make_client(handler)
        # نضخ الكاش مباشرة (نمط الوحدة — لا شبكة زائدة)
        client._services_cache = [{
            "service": "10", "name": "Instagram Followers",
            "category": "Instagram", "rate": "1.25", "min": "100",
            "max": "100000", "refill": True, "cancel": False,
            "dripfeed": False}]
        client._cache_time = time.time()
        provider = SmmproProvider()
        with patch("modules.smm.services.smmpro_provider.smmpro_client", client):
            info = await provider.get_service("10")
    assert info.rate == Decimal("1.25")
    assert info.min_quantity == 100
    assert info.max_quantity == 100000
    assert info.refill is True
    assert info.cancel is False
    assert info.dripfeed is False


async def test_get_service_corrupt_rate_raises():
    """rate تالف → SmmProError صريح — لا stub كاذب ولا تجاهل صامت."""
    client = _make_client(lambda r: _json_response([]))
    client._services_cache = [{
        "service": "10", "name": "X", "category": "Y", "rate": "abc",
        "min": "100", "max": "1000", "refill": 0, "cancel": 0, "dripfeed": 0}]
    client._cache_time = time.time()
    provider = SmmproProvider()
    with patch("modules.smm.services.smmpro_provider.smmpro_client", client):
        with pytest.raises(SmmProError, match="rate تالف"):
            await provider.get_service("10")


async def test_get_service_corrupt_min_max_raises():
    """min/max تالفان → SmmProError صريح."""
    client = _make_client(lambda r: _json_response([]))
    client._services_cache = [{
        "service": "10", "name": "X", "category": "Y", "rate": "1.25",
        "min": "abc", "max": "1000", "refill": 0, "cancel": 0, "dripfeed": 0}]
    client._cache_time = time.time()
    provider = SmmproProvider()
    with patch("modules.smm.services.smmpro_provider.smmpro_client", client):
        with pytest.raises(SmmProError, match="min/max تالفان"):
            await provider.get_service("10")


async def test_get_service_missing_raises():
    """خدمة غير موجودة في الكاش → SmmProError (لا stub كاذب)."""
    client = _make_client(lambda r: _json_response([]))
    client._services_cache = []
    client._cache_time = time.time()
    provider = SmmproProvider()
    with patch("modules.smm.services.smmpro_provider.smmpro_client", client):
        with pytest.raises(SmmProError, match="خدمة غير موجودة"):
            await provider.get_service("999")


def test_to_bool_variants():
    """تحويل الأعلام الصارم: true/"true"/1 → True — ما عدا ذلك False."""
    assert _to_bool(True) is True
    assert _to_bool("true") is True
    assert _to_bool(1) is True
    assert _to_bool("1") is True
    assert _to_bool(False) is False
    assert _to_bool(0) is False
    assert _to_bool("false") is False
    assert _to_bool(None) is False


# ── search_services (محلي: name + category) ────────────────────────────────

async def test_search_services_filters_name_and_category():
    """الفلترة على name + category معاً (اللوحات تضع المنصة في الفئة)."""
    client = _make_client(lambda r: _json_response([]))
    client._services_cache = [
        {"service": "1", "name": "Followers", "category": "Instagram", "rate": "1", "min": "1", "max": "2"},
        {"service": "2", "name": "Likes", "category": "TikTok", "rate": "1", "min": "1", "max": "2"},
        {"service": "3", "name": "Views", "category": "YouTube", "rate": "1", "min": "1", "max": "2"},
    ]
    client._cache_time = time.time()
    found = await client.search_services("insta")
    assert [s["service"] for s in found] == ["1"]
    found = await client.search_services("likes")
    assert [s["service"] for s in found] == ["2"]
    found = await client.search_services("youtube")
    assert [s["service"] for s in found] == ["3"]


# ── status الجماعي (bulk) ──────────────────────────────────────────────────

async def test_bulk_status_batches_of_100():
    """عقد العميل: نداء واحد بـ CSV كامل — التقطيع ≤100 خارجي (المستدعي
    يقطّع — خطة §3.2). 100 طلب → نداء واحد بـ orders=CSV بكل المعرفات."""
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = _read_body(request)
        orders = body["orders"].split(",")
        calls.append(len(orders))
        return _json_response({o: {"charge": "0.1", "status": "Completed",
                                   "remains": 0, "currency": "USD"}
                               for o in orders})

    client = _make_client(handler)
    ids = [str(i) for i in range(100)]
    result = await client.get_orders_status_bulk(ids)
    # نداء واحد فقط — العميل لا يقطّع؛ المستدعي (المراقب) يقطّع ≤100 (خطة §3.6-1)
    assert calls == [100]
    assert len(result) == 100
    assert result["0"]["status"] == "COMPLETED"
    assert result["99"]["status"] == "COMPLETED"


async def test_bulk_status_batch_split_helper():
    """التقطيع الخارجي: مراقب المهمة يقطّع 250 معرفاً إلى دفعات [100,100,50]
    ويستدعي العميل لكل دفعة (يُختبر كاملاً في test_smm_polling — هنا العقد
    الأساسي: دفعة واحدة لكل استدعاء ودمج النتائج)."""
    seen_batches = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = _read_body(request)
        seen_batches.append(len(body["orders"].split(",")))
        return _json_response({})

    client = _make_client(handler)
    ids = [str(i) for i in range(250)]
    merged = {}
    for i in range(0, len(ids), 100):
        merged.update(await client.get_orders_status_bulk(ids[i:i + 100]))
    assert seen_batches == [100, 100, 50]  # التقطيع الخارجي ≤100
    assert merged == {}


async def test_bulk_status_unknown_order_error_passthrough():
    """الطلب المجهول لدى المزوّد يعيد {"error": ...} — يُمرَّر كما هو."""
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response({
            "111": {"charge": "0.1", "status": "Completed", "remains": 0,
                    "currency": "USD"},
            "999": {"error": "Incorrect order ID"},
        })

    client = _make_client(handler)
    result = await client.get_orders_status_bulk(["111", "999"])
    assert result["111"]["status"] == "COMPLETED"
    assert result["999"]["error"] == "Incorrect order ID"


# ── refill / cancel ────────────────────────────────────────────────────────

async def test_request_refill_success_true():
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response({"refill": "1"})

    client = _make_client(handler)
    assert await client.request_refill("123") is True


async def test_request_refill_error_swallowed_to_false():
    """refill خطأ → False مع تسجيل (يبتلع SmmProError — نمط resend_sms)."""
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response({"error": "Incorrect order ID"})

    client = _make_client(handler)
    assert await client.request_refill("123") is False


async def test_try_cancel_disabled_flag_short_circuits():
    """OD-2: smm_cancel_enabled=false → False فوراً بلا أي نداء شبكي."""
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return _json_response({})

    client = _make_client(handler)
    assert await client.try_cancel("123") is False
    assert calls["n"] == 0, "disabled flag must short-circuit before any HTTP call"


async def test_try_cancel_enabled_interprets_response():
    """العلم مفعّل → الرد {"cancel": ...} → True؛ خطأ → False."""
    import services.settings_service as ss

    async def _fake_get(key, default=None):
        if key == "smm_cancel_enabled":
            return "true"
        return default

    with patch.object(ss.settings_service, "get_setting",
                      AsyncMock(side_effect=_fake_get)):
        client = _make_client(lambda r: _json_response({"cancel": 1}))
        assert await client.try_cancel("123") is True

        client2 = _make_client(lambda r: _json_response(
            {"error": "Incorrect order ID"}))
        assert await client2.try_cancel("123") is False


# ── الكاش (TTL + سباق القفل) ───────────────────────────────────────────────

async def test_services_cache_ttl_and_single_fetch():
    """كاش TTL: نداء services واحد لطلبتين متتاليتين — ثم انتهاء TTL
    يجلب من جديد."""
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return _json_response([
            {"service": "1", "name": "A", "rate": "1", "min": "1", "max": "9"},
        ])

    client = _make_client(handler)
    first = await client.get_services()
    second = await client.get_services()
    assert first is second  # نفس الكائن — كاش
    assert calls["n"] == 1
    # انتهاء TTL → جلب جديد
    client._cache_time = time.time() - client.CACHE_TTL - 1
    await client.get_services()
    assert calls["n"] == 2


async def test_services_cache_lock_race_single_refresh():
    """سباق القفل: 10 get_services متزامنة بعد انتهاء TTL → تحديث واحد
    فقط خلف القفل (فحص مزدوج — نمط _refresh_cache)."""
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        import time as _time
        _time.sleep(0.01)  # نافذة تعارض — كل نداء يستغرق أطول من بدء الآخر
        return _json_response([
            {"service": "1", "name": "A", "rate": "1", "min": "1", "max": "9"},
        ])

    client = _make_client(handler)
    client._cache_time = time.time() - client.CACHE_TTL - 1
    results = await asyncio.gather(*[client.get_services() for _ in range(10)])
    assert calls["n"] == 1, "double-checked lock must prevent cache stampede"
    assert all(r == results[0] for r in results)


async def test_services_non_list_response_honest_outage():
    """[NAV-CAT v3.0 / المرحلة 1 — P-62] استجابة غير قائمة + كاش فارغ =
    انقطاع صادق: SmmProError تُرفع (كانت تُوسَم كاشاً فارغاً صالحاً فترى
    المعالجات «0 منصة» بدل رسالة الانقطاع)."""
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response({"unexpected": "shape"})

    client = _make_client(handler)
    from modules.smm.services.smmpro import SmmProError
    with pytest.raises(SmmProError):
        await client.get_services()


async def test_services_refresh_failure_empty_cache_raises():
    """[NAV-CAT v3.0 / المرحلة 1 — P-62] فشل التحديث (خطأ شبكي) مع كاش
    فارغ = SmmProError — إشارة فشل صادقة تلتقطها مسارات الخطأ القائمة في
    المعالجات فتعرض «الخدمة غير متاحة مؤقتاً» لا «0 منصة»."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    client = _make_client(handler)
    from modules.smm.services.smmpro import SmmProError
    with pytest.raises(SmmProError):
        await client.get_services()


async def test_services_refresh_failure_stale_cache_kept():
    """[NAV-CAT v3.0 / المرحلة 1 — P-62] فشل التحديث مع كاش قديم **غير
    فارغ** = تقديم الكاش القديم (متاح قديم أفضل من لا شيء) بلا انهيار —
    ولا يُوسَم صالحاً فتُعاد محاولة التحديث في النداء التالي."""
    fresh = [{"service": "10", "name": "IG Followers", "category": "IG",
              "rate": "1.25", "min": "100", "max": "100000"}]
    seen = {"calls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["calls"] += 1
        # النداء الأول ينجح (يبني كاشاً غير فارغ) ثم كل تحديث يفشل
        if seen["calls"] == 1:
            return _json_response(fresh)
        return httpx.Response(500)

    client = _make_client(handler)
    first = await client.get_services()
    assert first == fresh
    # إبطال صلاحية الكاش قسرياً ثم فشل التحديث → الكاش القديم يُقدَّم
    client._cache_time = 0.0
    stale = await client.get_services()
    assert stale == fresh, "stale non-empty cache must still be served"
    # _cache_time لم تُحدَّث → النداء التالي يعيد محاولة التحديث
    assert client._cache_time == 0.0
