"""
tests/test_phase11_mp4.py — [PHASE_11 / MP4] ويب هوك لكل مزود.

معيارا القبول الحرفيان من أمر العمل (PH11-2/MP4):
  * اختبارات V1 الخمسة للتوقيع تُعاد للمسار العام — غطّتها
    tests/test_phase9_webhook.py كاملة (18 اختباراً على المعالج العام
    _handle_provider_webhook الذي يخدم /webhook/aluu) بعد تحديث عُدّتها.
  * اختبار حدث موقّع من مزود B لطلب ALU → تجاهل (لا حسم) — يغلق N18
    (فحص هوية الطلب: order.provider_code == مسار المزود).

يغطي كذلك:
  * استراتيجية التوقيع مفوَّضة للمزود: AluuProvider.verify_webhook بالنص
    الحرفي (نافذة 5 دقائق + HMAC على f"{ts}." + الجسم الخام) والسر
    aluu_secret_key DB-ثم-env (قراءة طازجة).
  * الافتراضي fail-closed: BaseProvider بلا استراتيجية يرفض.
  * تفعيل مسار كل مزود: {pid}_webhook_url (KV)؛ وaluu توافقاً ALU_WEBHOOK_URL
    env حرفياً (بلا قراءة DB).
  * مسار بلا مزود مسجل → 404 هادئ.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from sqlalchemy import select

from database.constants import OrderStatus
from database.manager import db_manager
from database.models import Category, Order, Product, User
from services.providers.aluu import AluuProvider
from services.providers.base import BaseProvider, PlayerCheckResult, ProviderOrderResult
import monitoring.health as health_mod


# ── عدة الاختبار ────────────────────────────────────────────────────────────

PROVB_PATH = "/webhook/provb"
GHOST_PATH = "/webhook/ghost"
UNIT_SECRET = "mp4-unit-secret"


def _alu_sign(raw: bytes, ts: int, secret: str = UNIT_SECRET) -> str:
    """توقيع صيغة ALU حرفياً (المواصفة §4)."""
    return hmac.new(
        secret.encode("utf-8"),
        f"{ts}.".encode("utf-8") + raw,
        hashlib.sha256,
    ).hexdigest()


class WebhookStubProvider(BaseProvider):
    """مزود B وهمي: استراتيجيته تقبل كل شيء (نختبر فحص الهوية لا التوقيع)."""

    def __init__(self):
        self.webhook_verifications: list[bytes] = []

    @property
    def provider_id(self) -> str:
        return "provb"

    @property
    def display_name(self) -> str:
        return "Provider B"

    async def verify_webhook(self, headers, raw: bytes) -> bool:
        self.webhook_verifications.append(raw)
        return True

    async def get_balance(self) -> Decimal:
        return Decimal("100")

    async def check_player(self, game_code, user_id, server_id="",
                           charname=""):
        return PlayerCheckResult(valid=True, nickname="Stub")

    async def create_order(self, *, game_code, denom, user_id, server_id="",
                           charname="", partner_order_id, webhook_url=None):
        return ProviderOrderResult(status="pending", reference="R", raw={})

    async def check_status_batch(self, partner_order_ids):
        return {pid: None for pid in partner_order_ids}


class NoStrategyProvider(WebhookStubProvider):
    """يزيل استراتيجية التوقيع — الافتراضي fail-closed يجب أن يرفض."""

    @property
    def provider_id(self) -> str:
        return "nostrat"

    async def verify_webhook(self, headers, raw: bytes) -> bool:
        return await BaseProvider.verify_webhook(self, headers, raw)


async def _seed_inprogress_order(*, provider_code="aluu",
                                 telegram_id=950) -> int:
    async with db_manager.get_session() as session:
        user = User(telegram_id=telegram_id, balance=10_000)
        session.add(user)
        cat = Category(name=f"قسم MP4 {provider_code}",
                       is_provider_managed=True,
                       provider_code=provider_code)
        session.add(cat)
        await session.flush()
        product = Product(
            category_id=cat.id, name="60D MP4", price_usd=101,
            provider_code=provider_code, external_game_code="pubgm",
            external_denom="60", requires_player_id=True,
            provider_cost_cents=92, stock_quantity=-1)
        session.add(product)
        await session.flush()
        order = Order(
            user_id=telegram_id, product_id=product.id, price_usd=101,
            status=OrderStatus.IN_PROGRESS, execution_type="API",
            provider_code=provider_code, player_id="800000000",
            created_at=datetime.now(timezone.utc) - timedelta(seconds=600),
        )
        session.add(order)
        await session.flush()
        order.partner_order_id = f"ORD-{order.id}"
        await session.commit()
        return order.id


def _patch_get_provider(monkeypatch, stub, *extra):
    """يوجّه get_provider للمزود الوهمي (المستورد الكسول في المعالج)."""
    import services.providers as providers_pkg
    real_get = providers_pkg.get_provider
    mapping = {stub.provider_id: stub}
    for p in extra:
        mapping[p.provider_id] = p

    def fake_get(pid):
        return mapping.get(pid) if pid in mapping else real_get(pid)

    monkeypatch.setattr(providers_pkg, "get_provider", fake_get)


def _app_with(path: str) -> web.Application:
    app = web.Application(middlewares=[health_mod._auth_middleware])
    app.router.add_post(path, health_mod._handle_provider_webhook)
    return app


@pytest.fixture
async def provb_server(monkeypatch):
    stub = WebhookStubProvider()
    _patch_get_provider(monkeypatch, stub)
    server = TestServer(_app_with(PROVB_PATH))
    await server.start_server()
    yield server, stub
    await server.close()


@pytest.fixture
def no_finalize(monkeypatch):
    calls: list[tuple] = []

    async def fake_finalize(order_id, provider_status, **kwargs):
        calls.append((order_id, provider_status))
        return "recorded"

    monkeypatch.setattr(
        "services.provider_dispatch_service.finalize_provider_order",
        fake_finalize)
    return calls


async def _post(server, path: str, raw: bytes, headers: dict | None = None):
    import aiohttp
    url = str(server.make_url(path))
    async with aiohttp.ClientSession() as sess:
        async with sess.post(url, data=raw, headers=headers or {}) as resp:
            return resp.status, await resp.text()


# ═════════════════════════════════════════════════════════════════════════════
# 1) معيار القبول الحرفي: حدث موقّع من مزود B لطلب ALU → تجاهل (N18)
# ═════════════════════════════════════════════════════════════════════════════

async def test_provider_b_event_for_aluu_order_ignored_no_finalize(
        provb_server, no_finalize, caplog):
    """[N18] حدث موقّع صحيحاً من مزود B (مسار provb) لطلب يعود لمزود aluu
    → 200 بهدوء + PROVIDER_MISMATCH في السجل + صفر حسم."""
    server, stub = provb_server
    oid = await _seed_inprogress_order(provider_code="aluu", telegram_id=951)
    raw = json.dumps({
        "success": True,
        "data": {"orderid": f"ORD-{oid}", "status": "successful",
                 "reference": "API-B", "username": "Ghost"},
    }).encode("utf-8")

    with caplog.at_level("WARNING"):
        status, text = await _post(server, PROVB_PATH, raw)

    assert status == 200 and json.loads(text) == {"success": True}
    assert no_finalize == [], "حدث مزود آخر لا يحسم طلبنا أبداً (N18)"
    assert "PROVIDER_MISMATCH" in caplog.text, "رمز سجل صريح للتجاهل"
    fetched = await _get_order(oid)
    assert fetched.status == OrderStatus.IN_PROGRESS  # لم يُلمس


async def test_aluu_event_for_provb_order_ignored_too(
        provb_server, no_finalize):
    """الاتجاه المعاكس بنفس الحارس: حدث على مسار provb لطلب provb حقيقي
    يعمل؛ لكن حدث aluu موقّع بمفتاح B على مسار B لطلب aluu يُتجاهل —
    الهوية تُفحص من الطلب لا من التوقيع."""
    server, stub = provb_server
    oid = await _seed_inprogress_order(provider_code="aluu", telegram_id=952)
    raw = json.dumps({
        "success": True,
        "data": {"orderid": f"ORD-{oid}", "status": "error"},
    }).encode("utf-8")
    status, _ = await _post(server, PROVB_PATH, raw)
    assert status == 200
    assert no_finalize == []
    assert (await _get_order(oid)).status == OrderStatus.IN_PROGRESS


async def _get_order(order_id: int) -> Order:
    async with db_manager.get_session() as session:
        return (await session.execute(
            select(Order).where(Order.id == order_id))).scalar_one()


async def test_own_provider_event_still_finalizes(provb_server, no_finalize):
    """التحكم الإيجابي: حدث من مزود B لطلب provb نفسه → الحسم يعمل عبر
    المسار الموحد (فحص الهوية لا يكسر المسار الصحيح)."""
    server, stub = provb_server
    oid = await _seed_inprogress_order(provider_code="provb",
                                       telegram_id=953)
    raw = json.dumps({
        "success": True,
        "data": {"orderid": f"ORD-{oid}", "status": "successful",
                 "reference": "API-B", "username": "ProB"},
    }).encode("utf-8")
    status, _ = await _post(server, PROVB_PATH, raw)
    assert status == 200
    assert no_finalize == [(oid, "successful")]


# ═════════════════════════════════════════════════════════════════════════════
# 2) استراتيجية التوقيع مفوَّضة للمزود — AluuProvider.verify_webhook
# ═════════════════════════════════════════════════════════════════════════════

async def test_aluu_verify_webhook_valid_signature(monkeypatch):
    monkeypatch.setenv("ALU_SECRET_KEY", UNIT_SECRET)
    provider = AluuProvider()
    raw = json.dumps({"data": {"status": "successful"}}).encode("utf-8")
    ts = str(int(time.time()))
    sig = _alu_sign(raw, int(ts))
    assert await provider.verify_webhook(
        {"X-Webhook-Timestamp": ts, "X-Webhook-Signature": sig}, raw) is True


async def test_aluu_verify_webhook_tampered_body(monkeypatch):
    monkeypatch.setenv("ALU_SECRET_KEY", UNIT_SECRET)
    provider = AluuProvider()
    raw = b'{"data": {"status": "successful"}}'
    ts = str(int(time.time()))
    sig = _alu_sign(b"other-body", int(ts))
    assert await provider.verify_webhook(
        {"X-Webhook-Timestamp": ts, "X-Webhook-Signature": sig}, raw) is False


async def test_aluu_verify_webhook_wrong_secret(monkeypatch):
    monkeypatch.setenv("ALU_SECRET_KEY", UNIT_SECRET)
    provider = AluuProvider()
    raw = b'{"x": 1}'
    ts = str(int(time.time()))
    sig = _alu_sign(raw, int(ts), secret="attacker-secret")
    assert await provider.verify_webhook(
        {"X-Webhook-Timestamp": ts, "X-Webhook-Signature": sig}, raw) is False


async def test_aluu_verify_webhook_stale_timestamp(monkeypatch):
    monkeypatch.setenv("ALU_SECRET_KEY", UNIT_SECRET)
    provider = AluuProvider()
    raw = b"{}"
    stale_ts = str(int(time.time()) - 600)
    sig = _alu_sign(raw, int(stale_ts))
    assert await provider.verify_webhook(
        {"X-Webhook-Timestamp": stale_ts, "X-Webhook-Signature": sig},
        raw) is False


async def test_aluu_verify_webhook_missing_timestamp(monkeypatch):
    monkeypatch.setenv("ALU_SECRET_KEY", UNIT_SECRET)
    provider = AluuProvider()
    assert await provider.verify_webhook(
        {"X-Webhook-Signature": "deadbeef"}, b"{}") is False


async def test_aluu_verify_webhook_non_numeric_timestamp(monkeypatch):
    monkeypatch.setenv("ALU_SECRET_KEY", UNIT_SECRET)
    provider = AluuProvider()
    assert await provider.verify_webhook(
        {"X-Webhook-Timestamp": "not-a-number",
         "X-Webhook-Signature": "deadbeef"}, b"{}") is False


async def test_aluu_verify_webhook_no_secret_fails_closed(monkeypatch):
    monkeypatch.delenv("ALU_SECRET_KEY", raising=False)
    provider = AluuProvider()
    raw = b"{}"
    ts = str(int(time.time()))
    sig = _alu_sign(raw, int(ts))
    assert await provider.verify_webhook(
        {"X-Webhook-Timestamp": ts, "X-Webhook-Signature": sig},
        raw) is False


async def test_base_provider_default_verify_webhook_rejects():
    """مزود بلا استراتيجية توقيع (الافتراضي) لا يقبل أحداثاً — fail-closed."""
    provider = NoStrategyProvider()
    assert await provider.verify_webhook({}, b"{}") is False


async def test_aluu_webhook_secret_env_fallback(monkeypatch):
    """السر يُحل DB-ثم-env (قراءة طازجة) — env هنا هو المصدر المتاح."""
    monkeypatch.setenv("ALU_SECRET_KEY", "fresh-secret")
    provider = AluuProvider()
    assert await provider._webhook_secret() == "fresh-secret"


async def test_resolve_webhook_secret_delegates_to_provider(monkeypatch):
    """[توافق خلفي] مدخل health القديم يوجّه لمزوده (aluu)."""
    monkeypatch.setenv("ALU_SECRET_KEY", "delegated-secret")
    assert await health_mod._resolve_webhook_secret() == "delegated-secret"
    monkeypatch.setenv("ALU_SECRET_KEY", "b-secret")
    assert await health_mod._resolve_webhook_secret("aluu") == "b-secret"


# ═════════════════════════════════════════════════════════════════════════════
# 3) تفعيل مسار كل مزود + التسجيل
# ═════════════════════════════════════════════════════════════════════════════

async def test_webhook_enabled_for_aluu_env_only(monkeypatch):
    """aluu: ALU_WEBHOOK_URL env يفعّل المسار حرفياً (بلا DB — سلوك T6)."""
    monkeypatch.delenv("ALU_WEBHOOK_URL", raising=False)

    async def fake_get(key, default=None):
        assert key == "aluu_webhook_url"
        return None

    from services.settings_service import settings_service
    monkeypatch.setattr(
        settings_service, "get_setting",
        staticmethod(lambda key, default=None: _async_value(None)))
    assert await health_mod._webhook_enabled_for("aluu") is False

    monkeypatch.setenv("ALU_WEBHOOK_URL", "https://shop.example.com/wh")
    assert await health_mod._webhook_enabled_for("aluu") is True


async def test_webhook_enabled_for_aluu_kv_backcompat(monkeypatch):
    """توافق خلفي: {pid}_webhook_url KV يفعّل مسار aluu أيضاً (القالب العام)."""
    monkeypatch.delenv("ALU_WEBHOOK_URL", raising=False)
    from services.settings_service import settings_service as ss

    monkeypatch.setattr(
        ss, "get_setting", staticmethod(lambda key, default=None: _async_value(
            "https://shop.example.com/webhook/aluu" if key == "aluu_webhook_url"
            else None)))
    assert await health_mod._webhook_enabled_for("aluu") is True


async def test_webhook_enabled_for_second_provider_via_kv(monkeypatch):
    """مزود ثانٍ: مساره يفعَّل بـ provb_webhook_url فقط (بلا env خاص)."""
    monkeypatch.delenv("ALU_WEBHOOK_URL", raising=False)
    from services.settings_service import settings_service as ss
    monkeypatch.setattr(
        ss, "get_setting", staticmethod(lambda key, default=None: _async_value(
            "https://shop.example.com/webhook/provb"
            if key == "provb_webhook_url" else None)))
    assert await health_mod._webhook_enabled_for("provb") is True
    assert await health_mod._webhook_enabled_for("nohook") is False


async def test_enabled_webhook_provider_ids_from_registry(monkeypatch):
    monkeypatch.setenv("ALU_WEBHOOK_URL", "https://shop.example.com/wh")
    from services.settings_service import settings_service as ss
    monkeypatch.setattr(
        ss, "get_setting", staticmethod(lambda key, default=None: _async_value(
            "https://shop.example.com/webhook/provb"
            if key == "provb_webhook_url" else None)))
    import services.providers as providers_pkg
    monkeypatch.setattr(
        providers_pkg, "get_all_providers",
        lambda: {"aluu": AluuProvider(),
                 "provb": WebhookStubProvider(),
                 "nohook": WebhookStubProvider()})

    ids = await health_mod._enabled_webhook_provider_ids()
    assert ids == ["aluu", "provb"]


async def test_webhook_enabled_for_fails_closed_when_db_down(monkeypatch):
    monkeypatch.delenv("ALU_WEBHOOK_URL", raising=False)
    from services.settings_service import settings_service as ss

    async def broken_get(key, default=None):
        raise RuntimeError("DB down")

    monkeypatch.setattr(ss, "get_setting", staticmethod(
        lambda key, default=None: broken_get(key, default)))
    assert await health_mod._webhook_enabled_for("provb") is False


# ═════════════════════════════════════════════════════════════════════════════
# 4) مسار بلا مزود مسجل → 404 هادئ
# ═════════════════════════════════════════════════════════════════════════════

async def test_route_without_registered_provider_404(monkeypatch):
    """مسار مسجل لمزود حُذف من السجل — 404 هادئ (لا 500 ولا قبول)."""
    import services.providers as providers_pkg
    real_get = providers_pkg.get_provider
    monkeypatch.setattr(
        providers_pkg, "get_provider",
        lambda pid: None if pid == "ghost" else real_get(pid))
    server = TestServer(_app_with(GHOST_PATH))
    await server.start_server()
    try:
        status, text = await _post(
            server, GHOST_PATH, b"{}",
            headers={"X-Webhook-Timestamp": str(int(time.time())),
                     "X-Webhook-Signature": "x"})
        assert status == 404
        assert json.loads(text)["error"] == "unknown_provider"
    finally:
        await server.close()


def _async_value(value):
    import asyncio
    fut = asyncio.get_event_loop().create_future()
    fut.set_result(value)
    return fut


# ═════════════════════════════════════════════════════════════════════════════
# 5) ثوابت العقد
# ═════════════════════════════════════════════════════════════════════════════

def test_webhook_path_constants():
    assert health_mod.WEBHOOK_PATH == "/webhook/aluu"
    assert health_mod.WEBHOOK_PATH_TEMPLATE == "/webhook/{provider_id}"
    assert health_mod.WEBHOOK_MAX_SKEW_SECONDS == 300
    from services.providers.aluu import WEBHOOK_MAX_SKEW_SECONDS as aluu_skew
    assert aluu_skew == 300  # الصيغة نفسها داخل الاستراتيجية


def test_aluu_signature_strategy_present_on_contract():
    """الاستراتيجية جزء من عقد BaseProvider (الافتراضي fail-closed) —
    وAluuProvider يطبقها."""
    assert callable(getattr(BaseProvider, "verify_webhook", None))
    assert callable(getattr(AluuProvider, "verify_webhook", None))
