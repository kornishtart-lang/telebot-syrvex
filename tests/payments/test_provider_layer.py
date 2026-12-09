"""tests/payments/test_provider_layer.py — حراس طبقة المزوّد [V18/PHASE_2].

الحراس (من خطة PLAN_V18 v3.0):
  ب-1  اختيار المزوّد — KV يغلب env · قيمة مجهولة ValueError · قيمة
       معروفة غير منفَّذة (apisyria) فشل إقلاع صريح برسالة مميزة (D-21) ·
       الكائن يُعاد استخدامه (هوية الكائن).
  ب-2  مزوّد TSA عبر الغلاف يعيد نفس نتائج عملاء V16 (انحدار مبكر —
       بوابة 11): find_syriatel_tx بالشرط الثلاثي داخل المزوّد · فئات
       فارغة · find_usdt_tx رفض صريح.
  ب-3  لا استيراد مباشر لـ tsa_client خارج services/payments/ (D-3).
  ب-4  عقد D-18 — post_form يرسل Content-Type: x-www-form-urlencoded
       ويضع pin_code في الجسم لا الرابط أبداً (شبكة وهمية تفحص الطلب
       المُرسل فعلياً) + Retry-After عند 429 (D-16).
  ب-5  السقالة تحقق الواجهة كاملة (تواقيع زمن الفحص) وكل نداء يرفع
       ProviderNotImplementedError ولا شبكة/مفاتيح فيها (ج-4 — grep).
"""
from __future__ import annotations

import inspect
from pathlib import Path

import httpx
import pytest

from services.payments import (
    IMPLEMENTED,
    KNOWN_UNIMPLEMENTED,
    ProviderError,
    ProviderNotImplementedError,
    ProviderRateLimitedError,
    ProviderTransientError,
    ProviderUnknownStateError,
    get_payment_provider,
    reset_provider_cache,
)
from services.payments.base import PaymentProvider
from services.payments.providers.apisyria import ApisyriaProvider
from services.payments.providers.tsa import TSAProvider
from services.payments import envelope

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _reset_registry_cache():
    """عزل حراس السجل: كاش نظيف قبل وبعد كل اختبار (لا تسريب هوية)."""
    reset_provider_cache()
    yield
    reset_provider_cache()


# ── ب-1: اختيار المزوّد (KV يغلب env · fail-closed مميز) ───────────────────

async def test_b1_kv_overrides_env(monkeypatch):
    from tests.tsa.conftest import patch_settings_store
    monkeypatch.setenv("PAYMENT_PROVIDER", "tsa")
    patch_settings_store(monkeypatch, {"payment_provider": "tsa"})
    p1 = await get_payment_provider()
    assert p1.name == "tsa"
    # KV تُغيَّر → نفس الاستدعاء يعيد مزوّداً جديداً (إبطال فوري — ز-1)
    patch_settings_store(monkeypatch, {"payment_provider": ""})
    p2 = await get_payment_provider()
    assert p2.name == "tsa"  # سقوط إلى env (tsa) — القيمة الحية الوحيدة


async def test_b1_object_reuse_same_name(monkeypatch):
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, {"payment_provider": "tsa"})
    p1 = await get_payment_provider()
    p2 = await get_payment_provider()
    assert p1 is p2, "الكائن يُعاد استخدامه (هوية ثابتة لنفس الاسم)"


async def test_b1_unknown_provider_valueerror(monkeypatch):
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, {"payment_provider": "nope"})
    with pytest.raises(ValueError, match="مزوّد دفع غير معروف"):
        await get_payment_provider()


async def test_b1_known_unimplemented_boot_failure(monkeypatch):
    """D-21/ج-5: apisyria معروفة غير منفَّذة → فشل إقلاع صريح برسالة
    مميزة «غير منفَّذ بعد — عيّن tsa» — لا صمت ولا تظاهر بعمل."""
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, {"payment_provider": "apisyria"})
    with pytest.raises(RuntimeError, match="غير منفَّذ بعد"):
        await get_payment_provider()
    # نفس الشيء من env (النسخة المتزامنة للإقلاع)
    monkeypatch.setenv("PAYMENT_PROVIDER", "apisyria")
    with pytest.raises(RuntimeError, match="apisyria"):
        from services.payments import get_payment_provider_sync
        get_payment_provider_sync()


def test_b1_registry_shape():
    """السجل يعرف الحالتين: tsa منفَّذ · apisyria معروفة غير منفَّذة."""
    assert set(IMPLEMENTED) == {"tsa"}
    assert KNOWN_UNIMPLEMENTED == {"apisyria"}


# ── ب-2: غلاف TSA فوق عملاء V16 (انحدار مبكر — بوابة 11) ──────────────────

async def test_b2_tsa_capabilities_v18():
    """قدرات TSA الحية حرفياً: لا كريبتو · لا فئات (D-10)."""
    p = TSAProvider()
    assert p.name == "tsa"
    assert p.capabilities.crypto_txid_networks == ()
    assert p.capabilities.recharge_categories is False


async def test_b2_tsa_find_syriatel_triple_condition_inside_provider():
    """D-4/D12: الشرط الثلاثي يعيش داخل tsa_client (المزوّد) — عملية
    صادرة عبر الغلاف = None (لا إيداعاً لسحب سابق) — نفس سلوك V16."""
    live_envelope = httpx.Response(200, json={
        "success": True,
        "data": {"found": True, "transaction": {
            "transaction_no": "600000001", "date": "2026-05-01 11:20:00",
            "from": "0930000002", "to": "0930000001", "amount": "25000",
            "status": 1, "history_type": "outgoing"}}})

    def handler(request: httpx.Request) -> httpx.Response:
        return live_envelope

    from services.tsa_client import TsaClient
    client = TsaClient(api_key="k", syriatel_gsm="0930000001",
                       transport=httpx.MockTransport(handler))
    provider = TSAProvider()
    import services.payments.providers.tsa as tsa_mod
    original = tsa_mod.TSAProvider._client
    tsa_mod.TSAProvider._client = lambda self: client
    try:
        found = await provider.find_syriatel_tx("600000001", "0930000001")
        assert found is None, "الصادر يجب ألا يُقيَّد إيداعاً (D12 حرفياً)"
    finally:
        tsa_mod.TSAProvider._client = original
        await client.aclose()


async def test_b2_tsa_find_usdt_rejected_explicitly():
    """قدرة فارغة → رفض صريح ProviderNotFoundError (لا صمت — D-10)."""
    provider = TSAProvider()
    with pytest.raises(ProviderError) as ei:
        await provider.find_usdt_tx("TRC20", "TJxyz", "ab" * 32)
    assert ei.value.known_failure is True


async def test_b2_tsa_recharge_categories_empty():
    provider = TSAProvider()
    assert await provider.recharge_categories() == []


# ── ب-3: العزل — لا استيراد tsa_client خارج الطبقة (D-3) ──────────────────

# القائمة الحالية الموثقة في D-3 (تعاد توجيهها/تحذف بحلول PHASE_4/7 —
# حارس ب-3 الحرفي: صفر خارج الطبقة «بعد اكتمال PHASE_4»).
# [V18/PHASE_7] اللوحات الأربع نظفت (بلا استيراد) · tsa_webhook و
# tsa_crypto_mixin حُذفا كلياً في PHASE_4 — أُنقيا من القائمة.
# [V18/PHASE_9] services/tsa_credentials.py: شقيق tsa_client نفسه (انشق
# عنه لحد الـ500 بعد إضافة سقوط D-19) — من ماكينة العميل الداخلية لا
# مستهلكاً خارجياً للواجهة.
# [V18/PHASE_10 — إغلاق DoD#4] ثوابت سياسة المحرك السبعة انتقلت إلى
# بيتها المحايد services/payments/policy.py فصار tsa_jobs و
# deposit_auto_service يستوردانها من هناك — القائمة تقلصت إلى ماكينة
# العميل الداخلية حصراً (tsa_client نفسه وشقيقه tsa_credentials).
_D3_CURRENT_IMPORTERS = {
    "config/settings.py",                      # ذكر في تعليق فقط
    "modules/wallet/handlers/deposit_crypto.py",
    "services/tsa_client.py",
    "services/tsa_credentials.py",             # شقيق tsa_client (PHASE_9)
    "services/tsa_parse.py",
}


def test_b3_no_new_direct_tsa_client_imports():
    """حارس ب-3 (نسخة PHASE_2): لا مستورد جديد لـ tsa_client خارج الطبقة
    خارج قائمة D-3 الموثقة — القائمة تتقلص مع المراحل حتى صفر عند
    اكتمال PHASE_4 (حينها يصبح الحارس المطلق في PHASE_9)."""
    offenders = []
    for f in ROOT.rglob("*.py"):
        rel = f.relative_to(ROOT).as_posix()
        if rel.startswith(("services/payments/", "tests/")):
            continue
        if rel not in _D3_CURRENT_IMPORTERS:
            src = f.read_text(encoding="utf-8", errors="replace")
            for lineno, line in enumerate(src.splitlines(), start=1):
                code = line.split("#")[0]
                if "tsa_client" in code and (
                        "import" in code or "from" in code):
                    offenders.append(f"{rel}:{lineno}")
    assert not offenders, f"مستورد جديد خارج قائمة D-3: {offenders[:10]}"


# ── ب-4: عقد D-18 — post_form حرفياً (شبكة وهمية تفحص الطلب المرسل) ────────

async def test_b4_post_form_content_type_and_pin_in_body():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["content_type"] = request.headers.get("content-type", "")
        captured["body"] = request.content.decode("utf-8")
        captured["headers"] = dict(request.headers)
        return httpx.Response(200, json={"success": True, "data": {
            "bill_code": "B-77", "recharge_amount": "1.92"}})

    data = await envelope.post_form(
        "https://apisyria.com/api/v1", "syriatel", "mobile_recharge",
        fields={"gsm": "0930000001", "target_gsm": "0991112223",
                "category": "1.92", "pin_code": "1234",
                "idempotency_key": "550e8400-e29b-41d4-a716-446655440000"},
        api_key="apisyria-key-abc", transport=httpx.MockTransport(handler))

    # الترميز (D-18): form-urlencoded حرفياً
    assert captured["content_type"] == "application/x-www-form-urlencoded", (
        captured["content_type"])
    # المفتاح في الترويسة حصراً (D-6) — لا أثر له في الرابط أو الجسم
    assert captured["headers"].get("x-api-key") == "apisyria-key-abc"
    assert "apisyria-key-abc" not in captured["url"]
    # pin_code في الجسم لا الرابط أبداً (نص التوثيق §19)
    assert "pin_code=1234" in captured["body"]
    assert "pin" not in captured["url"].lower()
    # resource/action في الرابط دائماً «حتى في POST» (§4.0/1)
    assert "resource=syriatel" in captured["url"]
    assert "action=mobile_recharge" in captured["url"]
    assert "target_gsm" not in captured["url"]
    assert data.get("bill_code") == "B-77"


async def test_b4_post_json_content_type():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["content_type"] = request.headers.get("content-type", "")
        captured["body"] = request.content.decode("utf-8")
        return httpx.Response(200, json={"success": True, "data": {}})

    await envelope.post_json(
        "https://apisyria.com/api/v1", "syriatel", "link",
        payload={"gsm": "0930000001", "password": "secret"},
        api_key="k", transport=httpx.MockTransport(handler))
    assert captured["content_type"] == "application/json"
    assert '"gsm"' in captured["body"]


async def test_b4_retry_after_respected_on_429():
    """D-16: 429 → ProviderRateLimitedError يحمل Retry-After الحرفي —
    فشل معلوم (لا إعادة محاولة داخل النداء — ج-3)."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "37"},
                              json={"success": False, "error": "طلبات كثيرة"})

    with pytest.raises(ProviderRateLimitedError) as ei:
        await envelope.get("https://apisyria.com/api/v1", "syriatel",
                           "find_tx",
                           params={"tx": "600000001", "gsm": "0930000001"},
                           api_key="k", transport=httpx.MockTransport(handler))
    assert ei.value.retry_after == 37
    assert ei.value.known_failure is True


async def test_b4_5xx_unknown_state_no_auto_refund_semantics():
    """D-12: 5xx = حالة مجهولة (known_failure=False — لا استرداد آلي)."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, json={"success": False, "error": "upstream"})

    with pytest.raises(ProviderTransientError) as ei:
        await envelope.get("https://apisyria.com/api/v1", "syriatel",
                           "balance", params={"gsm": "0930000001"},
                           api_key="k", transport=httpx.MockTransport(handler))
    assert ei.value.known_failure is False


async def test_b4_connect_error_unknown_state():
    """انقطاع بلا رد → ProviderUnknownStateError (D-12 حرفياً)."""
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    with pytest.raises(ProviderUnknownStateError):
        await envelope.get("https://apisyria.com/api/v1", "status", None,
                           api_key="k", transport=httpx.MockTransport(handler))


async def test_b4_missing_envelope_no_keyerror():
    """نجاح بلا data = جسم الرد كما هو بلا KeyError (قاعدة الفيك ج-1 —
    أشكال probe تجعل الحقول في الجذر مباشرة)."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": True})

    data = await envelope.get("https://apisyria.com/api/v1", "status", None,
                              api_key="k", transport=httpx.MockTransport(handler))
    assert data == {"success": True}


# ── ب-5: السقالة تحقق الواجهة كاملة + لا شبكة فيها (ج-4) ──────────────────

def test_b5_scaffold_implements_full_interface():
    """توافق التواقيع زمن الفحص: كل دالة مجردة للواجهة موجودة بنفس
    التوقيع في السقالة — أي نقص = فشل."""
    abstract = {
        name for name, member in inspect.getmembers(
            PaymentProvider, inspect.isfunction)
        if getattr(member, "__isabstractmethod__", False)}
    assert abstract, "الواجهة يجب أن تعرف دوالاً مجردة"
    scaffold_sig = {
        name: inspect.signature(getattr(ApisyriaProvider, name))
        for name in abstract}
    base_sig = {
        name: inspect.signature(getattr(PaymentProvider, name))
        for name in abstract}
    assert set(scaffold_sig) == abstract
    for name in abstract:
        assert str(scaffold_sig[name]) == str(base_sig[name]), (
            f"توقيع {name} في السقالة يخالف الواجهة")
    # التسجيل الشكلي: كلتا الحالتين في السجل
    assert "apisyria" in KNOWN_UNIMPLEMENTED


async def test_b5_scaffold_all_calls_raise_not_implemented():
    p = ApisyriaProvider()
    calls = [
        p.probe(),
        p.list_accounts(),
        p.balances(),
        p.find_sham_tx("700000001", "a1b2"),
        p.find_syriatel_tx("600000001", "0930000001"),
        p.find_usdt_tx("TRC20", "TJxyz", "ab" * 32),
        p.recharge_categories(),
        p.mobile_recharge(source="0930000001", target_gsm="0991112223",
                          category="1.92", amount=None,
                          idempotency_key="k"),
    ]
    for coro in calls:
        with pytest.raises(ProviderNotImplementedError):
            await coro
    # aclose في السقالة = no-op صريح (لا يرفع)
    await p.aclose()


def test_b5_scaffold_no_network_no_keys():
    """حارس ج-4 الحرفي: grep httpx|X-Api-Key في ملف السقالة → صفر."""
    src = (ROOT / "services" / "payments" / "providers" /
           "apisyria.py").read_text(encoding="utf-8")
    code_lines = [ln.split("#")[0] for ln in src.splitlines()]
    for ln in code_lines:
        assert "httpx" not in ln, f"شبكة في السقالة: {ln!r}"
        assert "X-Api-Key" not in ln, f"مفتاح في السقالة: {ln!r}"


def test_b5_scaffold_capabilities_documented():
    """قدرات apisyria معرفة للتوثيق (D-10/D-22) — الفيك يعيدها في
    الاختبارات فتُبرهن الرحلات الخاملة."""
    caps = ApisyriaProvider.capabilities
    assert caps.crypto_txid_networks == ("TRC20", "BEP20")
    assert caps.recharge_categories is True
    assert caps.incoming_only_find_tx is True


def test_b5_error_tree_dual_inheritance():
    """تغليف لا إعادة تسمية (PHASE_2/3): أصناف Provider تزدوج بأصناف TSA
    فكل except قائم يبقى صحيحاً والكود المحايد يمسك ProviderError."""
    from services.tsa_errors import TsaAuthError, TsaRateLimitedError
    from services.payments.errors import (
        ProviderAuthError as PA, ProviderRateLimitedError as PR)
    assert issubclass(PA, TsaAuthError)
    assert issubclass(PR, TsaRateLimitedError)
    # الخواص الحاسمتان (D-12)
    assert PA.known_failure is True and PA.retry_safe is False
    assert PR.known_failure is True and PR.retry_safe is True
    assert ProviderTransientError.known_failure is False
    assert ProviderUnknownStateError.known_failure is False
