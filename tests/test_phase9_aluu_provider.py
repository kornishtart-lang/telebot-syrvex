"""
tests/test_phase9_aluu_provider.py — [PHASE_9 / T1] اختبارات طبقة مزود ALU.

كل الاختبارات بـ httpx.MockTransport (لا شبكة حقيقية ولا متغير بيئة اختبار —
الحقن عبر المنشئ حصراً كما يوجب عقد T1). التغطية حسب معايير قبول T1:

  1) فخ 200-invalid: game-check يعيد HTTP 200 للاعب غير الموجود — الصلاحية
     من الحقل فقط (valid/success)، لا من status ولا message.
  2) فخ mlbb 400: مسار mlbb-check يعيد 400 للاعب غير المعروف — valid=False
     بلا استثناء.
  3) ترتيب استخراج اللقب: username → name → nickname.
  4) 409 يعيد ProviderOrderResult لا استثناء (idempotency بالمفتاح المقدس).
  5) كل صف بمصفوفة الأخطاء يرفع الاستثناء الصحيح (400/402/404/401/403/410/
     429/5xx/مهلة شبكة) — 403 يحمل ip/code كما أعادهما المزود.
  6) توقيع HMAC للوضع IP-free يطابق صيغة المواصفة §1.2 بمتجه محسوب يدوياً
     (GET فارغ الجسم + GET بسلسلة استعلام + POST بجسم JSON بالبايتات الحرفية).
  7) أولوية DB-ثم-env (معيار قبول T2 المؤجل هنا وجوداً للمزود): DB المشفرة
     تتقدم، ثم env احتياطاً، وغيابهما = ProviderAuthError، والقيمة التالفة
     تسقط إلى env بتحذير، وreload_credentials() تلتقط التحديث.
  8) البطارية المساندة: الرصيد Decimal، فحص الدفعة (نتيجة/null/حد 50)،
     حمولة create_order (الحقول الشرطية + webhook من الإعدادات)، هيدر
     X-Daily-Remaining، والسجل منقّى (redact_sensitive).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
from decimal import Decimal

import httpx
import pytest
from cryptography.fernet import Fernet

from services.providers import (
    AluuProvider,
    ProviderAuthError,
    ProviderForbiddenError,
    ProviderGoneError,
    ProviderPermanentError,
    ProviderRateLimited,
    ProviderTransientError,
    SETTINGS_KEY_ALUU_API_KEY,
    get_all_providers,
    get_default_provider,
    get_provider,
)
from services.providers.base import PlayerCheckResult, ProviderOrderResult
from services.providers.registry import _build_registry, _configured_provider_ids

API_KEY = "test-api-key-xyz"
SECRET_KEY = "ipfree-secret-abcdef"
FIXED_TS = "1700000000"


# ── عدة البناء ──────────────────────────────────────────────────────────────

def make_provider(handler, **kwargs) -> AluuProvider:
    """مزود معزول: مفاتيح صريحة (لا DB ولا env) + MockTransport + ساعة ثابتة."""
    kwargs.setdefault("api_key", API_KEY)
    return AluuProvider(
        transport=httpx.MockTransport(handler),
        clock=lambda: 1700000000.0,
        **kwargs,
    )


@pytest.fixture
def fernet_key():
    """مفتاح Fernet حقيقي على settings المُحاكى + تصفير كاش security —
    نفس نمط tests/core/test_encryption.py (يُستعاد الحال بعد الاختبار)."""
    import config.settings as settings
    import utils.security as sec

    key = Fernet.generate_key().decode()
    saved_key = getattr(settings, "ENCRYPTION_KEY", "")
    saved_keys = getattr(settings, "ENCRYPTION_KEYS", "")
    settings.ENCRYPTION_KEY = key
    settings.ENCRYPTION_KEYS = ""
    sec._FERNET = None
    sec._FERNETS = []
    yield key
    sec._FERNET = None
    sec._FERNETS = []
    settings.ENCRYPTION_KEY = saved_key
    settings.ENCRYPTION_KEYS = saved_keys


def patch_settings_store(monkeypatch, values: dict) -> None:
    """يرقّع settings_service.get_setting بمخزن قيم في الذاكرة (مفاتيح DB)."""
    from services.settings_service import settings_service

    async def fake_get_setting(key, default=None):
        return values.get(key, default)

    monkeypatch.setattr(settings_service, "get_setting", fake_get_setting)


# ── 1) فخ فحص الاسم: 200-invalid ────────────────────────────────────────────

async def test_game_check_200_invalid_player_is_not_valid():
    """الفخ الأول (المواصفة §3): HTTP 200 مع valid="invalid" — الصلاحية من
    الحقل حصراً، و"name":"na" لا يظهر كلقب."""
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"valid": "invalid", "name": "na", "region": "na"})

    async with AsyncCloser(make_provider(handler)) as provider:
        result = await provider.check_player("pubgm", "800000000")
    assert isinstance(result, PlayerCheckResult)
    assert result.valid is False
    assert result.nickname is None
    # المسار الصحيح: game-check بمعاملات code/characterId
    assert calls[0].url.path == "/api/check/game-check"
    assert "code=pubgm" in str(calls[0].url)
    assert "characterId=800000000" in str(calls[0].url)


async def test_game_check_valid_shape_with_uid_region():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "valid": "valid", "name": "PlayerName", "nickname": "PlayerName",
            "uid": "800000000", "region": "Asia",
        }, headers={"X-Daily-Remaining": "87"})

    async with AsyncCloser(make_provider(handler)) as provider:
        result = await provider.check_player("pubgm", "800000000")
    assert result.valid is True
    assert result.nickname == "PlayerName"
    assert result.quota_remaining == 87  # من هيدر X-Daily-Remaining


async def test_game_check_success_shape_genshin_style():
    """صيغة Genshin/Magic Chess: {"success": true, "username": ...} — الصلاحية
    عبر success is True واللقب من username."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": True, "username": "GenshinPlayer"})

    async with AsyncCloser(make_provider(handler)) as provider:
        result = await provider.check_player("genshin_un", "7654321", server_id="os_euro")
    assert result.valid is True
    assert result.nickname == "GenshinPlayer"


# ── 2) فخ mlbb 400 ──────────────────────────────────────────────────────────

async def test_mlbb_check_400_unknown_player_is_invalid_not_error():
    """الفخ الثاني: mlbb-check يعيد 400 للاعب غير المعروف — valid=False بلا
    استثناء، مع النداء على المسار الخاص بمعاملاته (user_id/server_id)."""
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(400, json={"success": False, "message": "Player not found"})

    async with AsyncCloser(make_provider(handler)) as provider:
        result = await provider.check_player("mlbb", "12345678", server_id="1234")
    assert result.valid is False
    assert result.nickname is None
    assert calls[0].url.path == "/api/check/mlbb-check"
    assert "user_id=12345678" in str(calls[0].url)
    assert "server_id=1234" in str(calls[0].url)


async def test_mlbb_variant_game_codes_use_mlbb_check():
    """mlbb_* (متغيرات MLBB) كلها تسلك مسار mlbb-check الخاص."""
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(200, json={"valid": "valid", "name": "MLBBPro"})

    async with AsyncCloser(make_provider(handler)) as provider:
        result = await provider.check_player("mlbb_ph", "1111", server_id="2222")
    assert result.valid is True
    assert result.nickname == "MLBBPro"
    assert seen == ["/api/check/mlbb-check"]


async def test_mlbb_check_200_valid():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"valid": "valid", "name": "MLBBPro"},
                              headers={"X-Daily-Remaining": "12"})

    async with AsyncCloser(make_provider(handler)) as provider:
        result = await provider.check_player("mlbb", "12345678", server_id="1234")
    assert result.valid is True
    assert result.nickname == "MLBBPro"
    assert result.quota_remaining == 12


# ── 3) ترتيب استخراج اللقب: username → name → nickname ─────────────────────

@pytest.mark.parametrize(
    "body, expected",
    [
        ({"valid": "valid", "username": "FromUsername", "name": "FromName", "nickname": "FromNickname"}, "FromUsername"),
        ({"valid": "valid", "name": "FromName", "nickname": "FromNickname"}, "FromName"),
        ({"valid": "valid", "nickname": "FromNickname"}, "FromNickname"),
        ({"success": True, "username": "", "name": "FallbackName"}, "FallbackName"),
        ({"valid": "valid"}, None),  # صالح بلا أي لقب — None لا تخمين
    ],
)
async def test_nickname_extraction_order(body, expected):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    async with AsyncCloser(make_provider(handler)) as provider:
        result = await provider.check_player("pubgm", "800000000")
    assert result.valid is True
    assert result.nickname == expected


# ── 4) 409 يعيد نتيجة لا استثناء ───────────────────────────────────────────

async def test_create_order_409_returns_existing_order_result():
    """409 ليس خطأ (المصفوفة): جسم الرد يحمل الطلب الموجود — نتيجة مزامنة."""
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v.1/create"
        return httpx.Response(409, json={
            "success": False,
            "message": "Duplicate partner_orderid",
            "data": {
                "orderid": "ORD-10001", "reference": "API-EXISTING-9",
                "status": "pending", "amount": 0.92, "game": "pubgm",
            },
        })

    async with AsyncCloser(make_provider(handler)) as provider:
        result = await provider.create_order(
            game_code="pubgm", denom="60", user_id="5123456789",
            partner_order_id="ORD-10001",
        )
    assert isinstance(result, ProviderOrderResult)
    assert result.status == "pending"  # pending ليست نهائية — الجزء 2 يتابع
    assert result.reference == "API-EXISTING-9"
    assert result.amount_usd == Decimal("0.92")


async def test_create_order_200_successful_with_voucher_codes():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "success": True, "message": "Order accepted",
            "data": {
                "orderid": "ORD-10002", "reference": "API-GIFT-1",
                "status": "successful", "amount": 1.2,
                "voucher_codes": [{"card_no": "XXXX-XXXX", "pin": "000000", "raw": ""}],
            },
        })

    async with AsyncCloser(make_provider(handler)) as provider:
        result = await provider.create_order(
            game_code="bigo", denom="10", user_id="555", partner_order_id="ORD-10002",
        )
    assert result.status == "successful"
    assert result.voucher_codes is not None
    assert result.voucher_codes[0]["card_no"] == "XXXX-XXXX"
    assert result.amount_usd == Decimal("1.2")


async def test_create_order_payload_conditional_fields_and_webhook():
    """الحقول الشرطية تُرسل عند وجودها فقط + webhook من الإعدادات عند غياب
    الوسيط الصريح (None = المضبوط، والقيمة الصريحة تتقدم)."""
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content.decode()))
        return httpx.Response(200, json={"data": {
            "reference": "API-X", "status": "pending", "amount": 0.92}})

    async with AsyncCloser(
        make_provider(handler, webhook_url="https://w.example.com/hook")
    ) as provider:
        await provider.create_order(
            game_code="pubgm", denom="60", user_id="5123456789",
            partner_order_id="ORD-1",
        )
    assert captured == {
        "game": "pubgm", "denom": "60", "userid": "5123456789",
        "partner_orderid": "ORD-1",
        "partner_webhook_url": "https://w.example.com/hook",
    }  # serverid/charname الفارغان لم يُرسلا

    async with AsyncCloser(
        make_provider(handler, webhook_url="https://w.example.com/hook")
    ) as provider:
        await provider.create_order(
            game_code="honkai", denom="100", user_id="uid-1", server_id="os_euro",
            charname="Char", partner_order_id="ORD-2",
            webhook_url="https://override.example/hook",
        )
    assert captured["serverid"] == "os_euro"
    assert captured["charname"] == "Char"
    assert captured["partner_webhook_url"] == "https://override.example/hook"


# ── 5) مصفوفة الأخطاء ← شجرة الاستثناءات (كل صف) ───────────────────────────

@pytest.mark.parametrize("status_code", [400, 402, 404])
async def test_matrix_permanent_errors(status_code):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json={"success": False, "message": "boom"})

    async with AsyncCloser(make_provider(handler)) as provider:
        with pytest.raises(ProviderPermanentError) as exc_info:
            await provider.get_balance()
    assert exc_info.value.status_code == status_code


async def test_matrix_401_auth_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"success": False, "message": "Invalid API key"})

    async with AsyncCloser(make_provider(handler)) as provider:
        with pytest.raises(ProviderAuthError):
            await provider.get_balance()


async def test_matrix_403_forbidden_carries_ip_and_code():
    """403: يُسجل ip/code كما أعادهما ALU (يساعد ضبط القائمة البيضاء)."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={
            "success": False, "message": "IP not allowed",
            "code": "IP_NOT_ALLOWED", "ip": "203.0.113.10",
        })

    async with AsyncCloser(make_provider(handler)) as provider:
        with pytest.raises(ProviderForbiddenError) as exc_info:
            await provider.get_balance()
    assert exc_info.value.code == "IP_NOT_ALLOWED"
    assert exc_info.value.ip == "203.0.113.10"


async def test_matrix_410_gone():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(410, json={"success": False, "message": "Gone"})

    async with AsyncCloser(make_provider(handler)) as provider:
        with pytest.raises(ProviderGoneError):
            await provider.check_status_batch(["ORD-1"])


async def test_matrix_429_rate_limited():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"success": False, "message": "Slow down"})

    async with AsyncCloser(make_provider(handler)) as provider:
        with pytest.raises(ProviderRateLimited):
            await provider.get_balance()


@pytest.mark.parametrize("status_code", [500, 502, 503])
async def test_matrix_5xx_transient(status_code):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json={"success": False, "message": "upstream"})

    async with AsyncCloser(make_provider(handler)) as provider:
        with pytest.raises(ProviderTransientError):
            await provider.get_balance()


async def test_matrix_network_timeout_is_transient():
    """مهلة شبكة/فشل اتصال — مكافئ 5xx: آمن إعادة المحاولة بنفس partner_orderid."""
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("connection timed out", request=request)

    async with AsyncCloser(make_provider(handler)) as provider:
        with pytest.raises(ProviderTransientError):
            await provider.create_order(
                game_code="pubgm", denom="60", user_id="5123456789",
                partner_order_id="ORD-10001",
            )


# ── 6) توقيع HMAC للوضع IP-free — متجهات محسوبة يدوياً (المواصفة §1.2) ─────

def _spec_hmac(secret: str, string_to_sign: str) -> str:
    """الصيغة الحرفية من المواصفة — تُحسب هنا باستقلال عن كود المزود."""
    return hmac.new(secret.encode(), string_to_sign.encode(), hashlib.sha256).hexdigest()


async def test_ip_free_signature_get_empty_body_hand_computed():
    """متجه يدوي: GET /api/v.1/balance بجسم فارغ — النقطة الختامية تبقى."""
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["sig"] = request.headers.get("X-Signature")
        seen["ts"] = request.headers.get("X-Timestamp")
        seen["raw_path"] = request.url.raw_path.decode()
        return httpx.Response(200, json={"data": {"wallet_balance": 5.5}})

    async with AsyncCloser(make_provider(
        handler, secret_key=SECRET_KEY, ip_free_mode=True,
    )) as provider:
        balance = await provider.get_balance()
    assert balance == Decimal("5.5")
    expected = _spec_hmac(SECRET_KEY, f"{FIXED_TS}.GET./api/v.1/balance.")
    assert seen["ts"] == FIXED_TS
    assert seen["sig"] == expected  # متجه محسوب يدوياً من صيغة المواصفة


async def test_ip_free_signature_get_with_query_string_hand_computed():
    """متجه يدوي ثانٍ: GET بسلسلة استعلام — التوقيع على المسار+الاستعلام
    معاً كما يُرسل فعلياً (إثبات تطابق الموقَّع مع المُرسَل)."""
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["sig"] = request.headers.get("X-Signature")
        seen["raw_path"] = request.url.raw_path.decode()
        return httpx.Response(200, json={"valid": "valid", "name": "P"})

    async with AsyncCloser(make_provider(
        handler, secret_key=SECRET_KEY, ip_free_mode=True,
    )) as provider:
        await provider.check_player("pubgm", "800000000")

    expected_path = "/api/check/game-check?code=pubgm&characterId=800000000"
    assert seen["raw_path"] == expected_path  # المُرسَل فعلياً
    expected = _spec_hmac(SECRET_KEY, f"{FIXED_TS}.GET.{expected_path}.")
    assert seen["sig"] == expected  # الموقَّع يطابق المُرسَل حرفياً


async def test_ip_free_signature_post_exact_json_bytes():
    """POST: التوقيع على بايتات JSON الحرفية المرسلة (wire-consistency)."""
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["sig"] = request.headers.get("X-Signature")
        seen["content"] = request.content
        return httpx.Response(200, json={"data": {
            "reference": "API-X", "status": "pending", "amount": 0.92}})

    async with AsyncCloser(make_provider(
        handler, secret_key=SECRET_KEY, ip_free_mode=True,
    )) as provider:
        await provider.create_order(
            game_code="pubgm", denom="60", user_id="5123456789",
            partner_order_id="ORD-10001",
        )
    body_str = seen["content"].decode()
    expected = _spec_hmac(SECRET_KEY, f"{FIXED_TS}.POST./api/v.1/create.{body_str}")
    assert seen["sig"] == expected
    # الجسم الموقَّع هو نفسه المرسل — تسلسل JSON مضغوط بلا فراغات
    # (بترتيب بناء الحمولة في create_order: game/denom/partner_orderid ثم الشرطية)
    assert body_str == json.dumps(
        {"game": "pubgm", "denom": "60", "partner_orderid": "ORD-10001",
         "userid": "5123456789"},
        separators=(",", ":"), ensure_ascii=False,
    )


async def test_ip_free_mode_without_secret_raises_auth_error():
    """IP-free بلا سر (لا DB ولا env ولا حقن) — رفض صاخب عند الطلب لا صمت."""

    async def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        return httpx.Response(200, json={})

    provider = AluuProvider(
        api_key=API_KEY, ip_free_mode=True,
        transport=httpx.MockTransport(handler), clock=lambda: 1700000000.0,
    )
    async with AsyncCloser(provider):
        with pytest.raises(ProviderAuthError):
            await provider.get_balance()


async def test_ip_free_headers_and_api_key_both_present():
    """حتى في وضع IP-free يبقى x-api-key إلزامياً على كل طلب (المواصفة §1.2)."""
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["x-api-key"] = request.headers.get("x-api-key")
        seen["content-type"] = request.headers.get("content-type")
        return httpx.Response(200, json={"data": {"wallet_balance": 1}})

    async with AsyncCloser(make_provider(
        handler, secret_key=SECRET_KEY, ip_free_mode=True,
    )) as provider:
        await provider.get_balance()
    assert seen["x-api-key"] == API_KEY


# ── 7) أولوية DB-ثم-env (معيار قبول T2 — يثبت هنا على المزود) ──────────────

async def test_credentials_db_encrypted_wins_over_env(monkeypatch, fernet_key):
    """DB المشفرة (aluu_api_key) تتقدم على env — المفتاح المفكوك يُرسل."""
    from utils.security import encrypt_value

    patch_settings_store(monkeypatch, {
        SETTINGS_KEY_ALUU_API_KEY: encrypt_value("db-key-777"),
    })
    monkeypatch.setenv("ALU_API_KEY", "env-key-111")
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["key"] = request.headers.get("x-api-key")
        return httpx.Response(200, json={"data": {"wallet_balance": 1}})

    async with AsyncCloser(AluuProvider(
        transport=httpx.MockTransport(handler), clock=lambda: 1700000000.0,
    )) as provider:
        await provider.get_balance()
    assert seen["key"] == "db-key-777"


async def test_credentials_env_fallback_when_db_empty(monkeypatch):
    patch_settings_store(monkeypatch, {})  # لا شيء في DB
    monkeypatch.setenv("ALU_API_KEY", "env-key-111")
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["key"] = request.headers.get("x-api-key")
        return httpx.Response(200, json={"data": {"wallet_balance": 1}})

    async with AsyncCloser(AluuProvider(
        transport=httpx.MockTransport(handler), clock=lambda: 1700000000.0,
    )) as provider:
        await provider.get_balance()
    assert seen["key"] == "env-key-111"


async def test_credentials_missing_everywhere_raises_auth(monkeypatch):
    patch_settings_store(monkeypatch, {})
    monkeypatch.delenv("ALU_API_KEY", raising=False)

    async def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        return httpx.Response(200, json={})

    async with AsyncCloser(AluuProvider(
        transport=httpx.MockTransport(handler), clock=lambda: 1700000000.0,
    )) as provider:
        with pytest.raises(ProviderAuthError):
            await provider.get_balance()


async def test_credentials_corrupted_db_value_falls_back_to_env(
        monkeypatch, fernet_key, caplog):
    """قيمة DB تالفة (ليست Fernet صالحاً): خطأ صاخب في السجل ثم env — المتجر
    يظل يعمل بدل تعطيل كل الشحن بصمت."""
    patch_settings_store(monkeypatch, {
        SETTINGS_KEY_ALUU_API_KEY: "not-a-valid-fernet-token",
    })
    monkeypatch.setenv("ALU_API_KEY", "env-key-111")
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["key"] = request.headers.get("x-api-key")
        return httpx.Response(200, json={"data": {"wallet_balance": 1}})

    with caplog.at_level(logging.ERROR):
        async with AsyncCloser(AluuProvider(
            transport=httpx.MockTransport(handler), clock=lambda: 1700000000.0,
        )) as provider:
            await provider.get_balance()
    assert seen["key"] == "env-key-111"
    assert any("فشل فك تشفير" in rec.message for rec in caplog.records)


async def test_reload_credentials_picks_up_db_update(monkeypatch, fernet_key):
    """reload_credentials() (تستدعيها لوحة الأدمن — الجزء 3): التحديث في DB
    يُلتقط في الطلب التالي فوراً."""
    from utils.security import encrypt_value

    store = {SETTINGS_KEY_ALUU_API_KEY: encrypt_value("db-old")}
    patch_settings_store(monkeypatch, store)
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("x-api-key"))
        return httpx.Response(200, json={"data": {"wallet_balance": 1}})

    async with AsyncCloser(AluuProvider(
        transport=httpx.MockTransport(handler), clock=lambda: 1700000000.0,
    )) as provider:
        await provider.get_balance()
        assert seen == ["db-old"]
        store[SETTINGS_KEY_ALUU_API_KEY] = encrypt_value("db-new")
        await provider.reload_credentials()
        await provider.get_balance()
    assert seen == ["db-old", "db-new"]


# ── 8) البطارية المساندة ───────────────────────────────────────────────────

async def test_get_balance_decimal_from_wallet_balance():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "success": True, "data": {"wallet_balance": 123.456, "currency": "USD"}})

    async with AsyncCloser(make_provider(handler)) as provider:
        balance = await provider.get_balance()
    assert isinstance(balance, Decimal)
    assert balance == Decimal("123.456")


async def test_check_status_batch_maps_results_and_nulls():
    def handler(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content.decode()) == {"ids": ["ORD-1", "ORD-2"]}
        return httpx.Response(200, json={
            "success": True,
            "results": {"ORD-1": {"orderid": "ORD-1", "status": "successful"},
                        "ORD-2": None},
            "cached_not_found": 0,
        })

    async with AsyncCloser(make_provider(handler)) as provider:
        result = await provider.check_status_batch(["ORD-1", "ORD-2"])
    assert result == {
        "ORD-1": {"orderid": "ORD-1", "status": "successful"},
        "ORD-2": None,
    }


async def test_check_status_batch_empty_and_over_limit():
    async def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        return httpx.Response(200, json={})

    async with AsyncCloser(make_provider(handler)) as provider:
        assert await provider.check_status_batch([]) == {}
        with pytest.raises(ValueError):
            await provider.check_status_batch([f"ORD-{i}" for i in range(51)])


async def test_catalog_endpoints():
    games_called = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v.1/games":
            games_called.append(True)
            return httpx.Response(200, json={"data": [
                {"gamecode": "pubgm", "Name": "PUBG Mobile", "totalProducts": 12}]})
        if request.url.path == "/api/v.1/products/pubgm":
            return httpx.Response(200, json={"gameCode": "pubgm", "count": 1, "data": [
                {"Pack": "60", "price": 0.92, "requiresUserId": True,
                 "requiresServerId": False, "requiresCharName": False}]})
        if request.url.path == "/api/v.1/server-options":
            assert json.loads(request.content.decode()) == {"gamecode": "honkai"}
            return httpx.Response(200, json={
                "serverMode": "select",
                "server_list": [{"value": "os_euro", "label": "Europe"}]})
        raise AssertionError(f"unexpected path {request.url.path}")

    async with AsyncCloser(make_provider(handler)) as provider:
        games = await provider.get_games()
        products = await provider.get_products("pubgm")
        servers = await provider.get_server_options("honkai")
    assert games == [{"gamecode": "pubgm", "Name": "PUBG Mobile", "totalProducts": 12}]
    assert products[0]["Pack"] == "60"
    assert servers["serverMode"] == "select"
    assert games_called == [True]


async def test_error_message_redacts_echoed_api_key():
    """رد مزود يردد مفتاحاً — رسالة الاستثناء منقّاة (redact_sensitive)."""
    leaked = "sk-super-secret-value-999"

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.dumps({"success": False, "message": f"bad key x-api-key: {leaked}"})
        return httpx.Response(400, content=body.encode(),
                              headers={"Content-Type": "application/json"})

    async with AsyncCloser(make_provider(handler)) as provider:
        with pytest.raises(ProviderPermanentError) as exc_info:
            await provider.get_balance()
    assert leaked not in str(exc_info.value)
    assert "[REDACTED]" in str(exc_info.value)


# ── السجل (registry.py) ─────────────────────────────────────────────────────

def test_registry_default_build_contains_aluu():
    providers = get_all_providers()
    assert "aluu" in providers
    assert isinstance(providers["aluu"], AluuProvider)
    assert get_provider("aluu") is providers["aluu"]
    assert get_default_provider() is providers["aluu"]


def test_registry_unknown_provider_returns_none():
    assert get_provider("bogus") is None


def test_registry_unknown_in_build_is_ignored_with_warning(caplog):
    with caplog.at_level(logging.WARNING):
        registry = _build_registry(["aluu", "bogus"])
    assert set(registry) == {"aluu"}
    assert any("bogus" in rec.message for rec in caplog.records)


def test_registry_build_skips_all_unknown_without_crash(caplog):
    with caplog.at_level(logging.WARNING):
        registry = _build_registry(["one", "two"])
    assert registry == {}


def test_configured_provider_ids_default(monkeypatch):
    monkeypatch.delenv("PROVIDERS", raising=False)
    assert _configured_provider_ids() == ["aluu"]


def test_configured_provider_ids_env_split(monkeypatch):
    monkeypatch.setenv("PROVIDERS", " aluu , smm , ")
    assert _configured_provider_ids() == ["aluu", "smm"]


def test_provider_identity():
    provider = AluuProvider(api_key="k")
    assert provider.provider_id == "aluu"
    assert provider.display_name == "ALU API"


# ── مساعد الإغلاق ───────────────────────────────────────────────────────────

class AsyncCloser:
    """يضمن aclose() للعميل بعد كل اختبار (لا تحذيرات موارد)."""

    def __init__(self, provider: AluuProvider):
        self._provider = provider

    async def __aenter__(self) -> AluuProvider:
        return self._provider

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self._provider.aclose()
