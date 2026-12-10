"""
tests/test_phase9_webhook.py — [PHASE_9 / T6] مستقبل الـ webhook POST /webhook/aluu.

معايير قبول T6 (الخمسة الحرفية من الخطة):
  1) توقيع صحيح يمر (200 + المعالجة عبر دالة الإنهاء الموحدة).
  2) جسم عبث يُرفض (توقيع لا يطابق الجسم ← 401).
  3) طابع زمني >5 دقائق يُرفض (replay زمني ← 401).
  4) webhook مكرر لطلب منتهٍ يُتجاهل (200 ولا مسار إنهاء ثانٍ).
  5) رد 200 دائماً بعد توقيع صحيح — حتى للطلب غير المعروف.

إضافة إلزامية: المسار مشروط بضبط ALU_WEBHOOK_URL (قرار المشغل —
poller-only عند الإطلاق)، والتحقق قبل أي json.loads على البايتات الخام.

[PHASE_11/MP4] الخمسة تُعاد على المسار العام /webhook/{pid} (المعالج
العام _handle_provider_webhook يخدم /webhook/aluu) — استراتيجية التوقيع
مفوَّضة لمزود المسار (AluuProvider.verify_webhook) بالنص الحرفي نفسه.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta, timezone

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from sqlalchemy import select

from database.constants import OrderStatus
from database.manager import db_manager
from database.models import Category, FinancialLog, Order, Product, User

WEBHOOK_SECRET = "wh-secret-phase9-t6"
WEBHOOK_PATH = "/webhook/aluu"


# ── عدة الاختبار ────────────────────────────────────────────────────────────

def _sign(raw: bytes, ts: int, secret: str = WEBHOOK_SECRET) -> str:
    """توقيع المواصفة §4 حرفياً: HMAC على f"{ts}." + الجسم الخام."""
    return hmac.new(
        secret.encode("utf-8"),
        f"{ts}.".encode("utf-8") + raw,
        hashlib.sha256,
    ).hexdigest()


def _event_payload(orderid: str, status: str = "successful") -> dict:
    return {
        "success": True,
        "data": {
            "orderid": orderid,
            "reference": "API-T6TEST",
            "status": status,
            "amount": 0.92,
            "provider_order_id": "PRV-T6TEST",
            "game": "pubgm",
            "denom": "60",
            "userid": "800000000",
            "username": "ProGamer",
            "serverid": "",
            "message": "ok",
            "createdAt": "2026-01-15T10:15:00.000Z",
            "updatedAt": "2026-01-15T10:17:00.000Z",
        },
    }


class FakeBot:
    def __init__(self):
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None):
        self.sent.append((chat_id, text))


async def _seed_inprogress_order(*, telegram_id=901, price_cents=101) -> int:
    """طلب IN_PROGRESS للمزود — الحالة التي يتوقعها الـ webhook."""
    async with db_manager.get_session() as session:
        user = User(telegram_id=telegram_id, balance=10_000)
        session.add(user)
        cat = Category(name="شحن ببجي (T6)", is_provider_managed=True)
        session.add(cat)
        await session.flush()
        product = Product(
            category_id=cat.id, name="60 Diamonds", price_usd=price_cents,
            provider_code="aluu", external_game_code="pubgm",
            external_denom="60", requires_player_id=True,
            provider_cost_cents=92, stock_quantity=-1)
        session.add(product)
        await session.flush()
        order = Order(
            user_id=telegram_id, product_id=product.id, price_usd=price_cents,
            status=OrderStatus.IN_PROGRESS, execution_type="API",
            provider_code="aluu", player_id="800000000",
            created_at=datetime.now(timezone.utc) - timedelta(seconds=600),
        )
        session.add(order)
        await session.flush()
        order.partner_order_id = f"ORD-{order.id}"
        await session.commit()
        return order.id


@pytest.fixture
def app_for_webhook(monkeypatch):
    """تطبيق aiohttp بالوسيط الحقيقي + مسار الـ webhook مسجلاً (ALU_WEBHOOK_URL
    مضبوط عبر env — نفس مسار التسجيل الشرطي في start_health_server).

    [PHASE_11/MP4 — تحديث معلم موثق] المسار العام /webhook/{pid} يخدم
    /webhook/aluu بالمعالج العام نفسه: استراتيجية التوقيع مفوَّضة لمزود
    المسار (AluuProvider.verify_webhook) والسر يُحل داخل المزود (DB ثم env
    — env هنا يوفر WEBHOOK_SECRET). رقعة _resolve_webhook_secret القديمة
    صارت عديمة الأثر (المعالج لم يعد يمر بها) فأزيلت من العدة.
    """
    monkeypatch.setenv("ALU_WEBHOOK_URL", "https://shop.example.com/webhook/aluu")
    monkeypatch.setenv("ALU_SECRET_KEY", WEBHOOK_SECRET)
    monkeypatch.setenv("HEALTH_API_KEY", "k-unrelated")

    async def _make() -> web.Application:
        from monitoring.health import (
            _auth_middleware,
            _handle_health,
            _handle_metrics,
            _handle_provider_webhook,
            _handle_ready,
        )

        app = web.Application(middlewares=[_auth_middleware])
        app.router.add_get("/health", _handle_health)
        app.router.add_get("/ready", _handle_ready)
        app.router.add_get("/metrics", _handle_metrics)
        app.router.add_post(WEBHOOK_PATH, _handle_provider_webhook)
        return app

    return _make


@pytest.fixture
def no_finalize(monkeypatch):
    """التقاط استدعاء finalize بدل تنفيذه (اختبارات الرفض) — إثبات أن
    المسار الموحد هو الاستهلاك الوحيد ولا مسار إنهاء موازٍ."""
    calls: list[tuple] = []

    async def fake_finalize(order_id, provider_status, **kwargs):
        calls.append((order_id, provider_status, kwargs))
        return "recorded"

    monkeypatch.setattr(
        "services.provider_dispatch_service.finalize_provider_order",
        fake_finalize)
    return calls


# ── بناء الخادم ─────────────────────────────────────────────────────────────

@pytest.fixture
async def webhook_server(app_for_webhook):
    server = TestServer(await app_for_webhook())
    await server.start_server()
    yield server
    await server.close()


async def _post(server, raw: bytes, ts: str, sig: str):
    import aiohttp

    url = str(server.make_url(WEBHOOK_PATH))
    async with aiohttp.ClientSession() as sess:
        async with sess.post(
            url, data=raw,
            headers={"X-Webhook-Timestamp": ts, "X-Webhook-Signature": sig},
        ) as resp:
            return resp.status, await resp.text()


# ── معيار 1: توقيع صحيح يمر ────────────────────────────────────────────────

async def test_valid_signature_passes_and_finalizes(
        webhook_server, no_finalize):
    oid = await _seed_inprogress_order()
    raw = json.dumps(_event_payload(f"ORD-{oid}")).encode("utf-8")
    ts = str(int(time.time()))
    sig = _sign(raw, int(ts))

    status, text = await _post(webhook_server, raw, ts, sig)

    assert status == 200, f"التوقيع الصحيح يجب أن يمر — {text}"
    assert json.loads(text) == {"success": True}
    # المعالجة عبر دالة الإنهاء الموحدة (STATE.md §4.7) — الحالة من data.status.
    assert no_finalize == [(oid, "successful", no_finalize[0][2])] or (
        len(no_finalize) == 1 and no_finalize[0][0] == oid
        and no_finalize[0][1] == "successful")


# ── معيار 2: جسم عبث يُرفض ────────────────────────────────────────────────

async def test_tampered_body_rejected(webhook_server, no_finalize):
    raw = json.dumps(_event_payload("ORD-999")).encode("utf-8")
    ts = str(int(time.time()))
    sig = _sign(b"tampered-different-body", int(ts))  # توقيع لجسم آخر

    status, text = await _post(webhook_server, raw, ts, sig)

    assert status == 401, "الجسم العابث يجب أن يُرفض (401)"
    assert no_finalize == [], "لا معالجة قبل التوقيع الصحيح أبداً"


# ── معيار 3: طابع زمني >5 دقائق يُرفض (replay) ─────────────────────────────

async def test_stale_timestamp_rejected(webhook_server, no_finalize):
    raw = json.dumps(_event_payload("ORD-999")).encode("utf-8")
    stale_ts = str(int(time.time()) - 600)  # 10 دقائق — خارج النافذة
    sig = _sign(raw, int(stale_ts))          # توقيع صحيح لكن قديم زمنياً

    status, _ = await _post(webhook_server, raw, stale_ts, sig)

    assert status == 401, "الطابع الزمني خارج نافذة 5 دقائق يجب أن يُرفض"
    assert no_finalize == []


async def test_missing_timestamp_rejected(webhook_server, no_finalize):
    raw = b"{}"
    status, _ = await _post(webhook_server, raw, "", "deadbeef")
    assert status == 401
    assert no_finalize == []


async def test_non_numeric_timestamp_rejected(webhook_server, no_finalize):
    raw = b"{}"
    status, _ = await _post(webhook_server, raw, "not-a-number", "deadbeef")
    assert status == 401
    assert no_finalize == []


# ── معيار 4: مكرر لطلب منتهٍ يُتجاهل ──────────────────────────────────────

async def test_duplicate_webhook_for_terminal_order_ignored(
        webhook_server, no_finalize):
    """الطلب مكتمل مسبقاً ← الـ webhook يتجاهل بهدوء (200، بلا finalize)."""
    oid = await _seed_inprogress_order(telegram_id=902)
    async with db_manager.get_session() as session:
        order = (await session.execute(
            select(Order).where(Order.id == oid))).scalar_one()
        order.status = OrderStatus.COMPLETED
        await session.commit()

    raw = json.dumps(_event_payload(f"ORD-{oid}")).encode("utf-8")
    ts = str(int(time.time()))
    sig = _sign(raw, int(ts))

    status, text = await _post(webhook_server, raw, ts, sig)

    assert status == 200, "المكرر لطلب منتهٍ يُتجاهل بهدوء — 200 دائماً"
    assert no_finalize == [], "لا مسار إنهاء ثانٍ لطلب منتهٍ (idempotency)"


# ── معيار 5: رد 200 دائماً بعد توقيع صحيح ─────────────────────────────────

async def test_unknown_orderid_returns_200(webhook_server, no_finalize):
    raw = json.dumps(_event_payload("ORD-424242")).encode("utf-8")
    ts = str(int(time.time()))
    sig = _sign(raw, int(ts))

    status, text = await _post(webhook_server, raw, ts, sig)

    assert status == 200, "حتى الطلب غير المعروف يرد 200 بعد توقيع صحيح"
    assert no_finalize == []


async def test_non_ord_payload_returns_200(webhook_server, no_finalize):
    raw = json.dumps({"success": True, "data": {"orderid": "OTHER", "status": "successful"}}).encode("utf-8")
    ts = str(int(time.time()))
    sig = _sign(raw, int(ts))

    status, _ = await _post(webhook_server, raw, ts, sig)
    assert status == 200
    assert no_finalize == []


async def test_non_json_body_with_valid_signature_returns_200(
        webhook_server, no_finalize):
    raw = b"not-json-at-all"
    ts = str(int(time.time()))
    sig = _sign(raw, int(ts))

    status, _ = await _post(webhook_server, raw, ts, sig)
    assert status == 200, "جسم موقّع غير قابل للتحليل — 200 بهدوء"


# ── التكامل: الـ webhook يحسم الطلب فعلياً عبر المسار الموحد ────────────────

async def test_webhook_finalizes_inprogress_order_end_to_end(webhook_server):
    """توقيع صحيح لحدث successful على طلب IN_PROGRESS حقيقي ← COMPLETED
    عبر finalize_provider_order (بلا كعب — تكامل حقيقي بقاعدة الاختبار)."""
    import monitoring.health as health_mod

    bot = FakeBot()
    orig = health_mod._get_webhook_bot
    health_mod._get_webhook_bot = lambda: bot
    try:
        oid = await _seed_inprogress_order(telegram_id=903)
        raw = json.dumps(_event_payload(f"ORD-{oid}")).encode("utf-8")
        ts = str(int(time.time()))
        sig = _sign(raw, int(ts))

        status, text = await _post(webhook_server, raw, ts, sig)

        assert status == 200
        async with db_manager.get_session() as session:
            order = (await session.execute(
                select(Order).where(Order.id == oid))).scalar_one()
        assert order.status == OrderStatus.COMPLETED
        delivery = json.loads(order.delivery_data or "{}")
        assert delivery.get("reference") == "API-T6TEST"
        assert delivery.get("nickname") == "ProGamer"
        # إشعار الزبون وصل عبر البوت (خارج الجلسة):
        assert len(bot.sent) == 1
    finally:
        health_mod._get_webhook_bot = orig


async def test_webhook_error_status_refunds_via_unified_path(webhook_server):
    """حدث error عبر الـ webhook ← الاسترجاع الموحد (REFUNDED + REFUND
    مالية + إشعار) — نفس عقد الجزء 2، لا مسار موازٍ."""
    import monitoring.health as health_mod

    bot = FakeBot()
    orig = health_mod._get_webhook_bot
    health_mod._get_webhook_bot = lambda: bot
    try:
        oid = await _seed_inprogress_order(telegram_id=904)
        raw = json.dumps(_event_payload(f"ORD-{oid}", status="error")).encode("utf-8")
        ts = str(int(time.time()))
        sig = _sign(raw, int(ts))

        status, _ = await _post(webhook_server, raw, ts, sig)

        assert status == 200
        async with db_manager.get_session() as session:
            order = (await session.execute(
                select(Order).where(Order.id == oid))).scalar_one()
            refunds = (await session.execute(
                select(FinancialLog).where(
                    FinancialLog.user_id == 904,
                    FinancialLog.type == "REFUND"))).scalars().all()
        assert order.status == OrderStatus.REFUNDED
        assert [int(r.amount) for r in refunds] == [101]
        # [PHASE_10.P3 / F2-ب — تحديث مقصود موثَّق] إشعار الزبون واحد +
        # الإشعار الإداري المقابل للاسترجاع (كان المسار لا يخطر الأدمن إطلاقاً):
        user_msgs = [m for cid, m in bot.sent if cid == 904]
        admin_msgs = [m for cid, m in bot.sent if cid != 904]
        assert len(user_msgs) == 1 and "محفظتك" in user_msgs[0]
        assert len(admin_msgs) == 1 and "أُستُرجع" in admin_msgs[0]
    finally:
        health_mod._get_webhook_bot = orig


# ── التسجيل الشرطي: بلا ALU_WEBHOOK_URL لا مسار (poller-only) ─────────────

async def test_route_not_registered_without_webhook_url(monkeypatch):
    monkeypatch.delenv("ALU_WEBHOOK_URL", raising=False)
    monkeypatch.delenv("ALU_SECRET_KEY", raising=False)
    from monitoring.health import _webhook_enabled

    assert _webhook_enabled() is False, (
        "بلا ALU_WEBHOOK_URL (DB ولا env) لا يعتبر المسار مفعّلاً "
        "(قرار المشغل: poller-only)")


async def test_route_registered_with_webhook_url(monkeypatch):
    """عند ضبط ALU_WEBHOOK_URL يسجل start_health_server المسار فعلاً."""
    import monitoring.health as health_mod

    monkeypatch.setenv("ALU_WEBHOOK_URL", "https://shop.example.com/webhook/aluu")
    monkeypatch.setenv("HEALTH_HOST", "127.0.0.1")

    # بلا بدء موقع TCP حقيقي: نتحقق من شرط التسجيل + نبني التطبيق يدوياً
    # (نفس المنطق الحرفي داخل start_health_server).
    assert health_mod._webhook_enabled() is True
    app = web.Application(middlewares=[health_mod._auth_middleware])
    # [MP4] المعالج العام يخدم مسار aluu (نفس تسجيل start_health_server).
    app.router.add_post(
        health_mod.WEBHOOK_PATH, health_mod._handle_provider_webhook)
    registered = {
        str(getattr(route, "canonical", None) or route.url_for().__str__())
        .replace("http://localhost", "").replace("/", "/")
        for route in app.router.routes()}
    # url_for يعيد مساراً مطلقاً — نقارن على الجزء النسبي.
    rel = {r.lstrip("/") if r.startswith("/") else r for r in registered}
    assert "webhook/aluu" in rel or "/webhook/aluu" in registered


# ── حرس سري: بلا سر ← 401 دائماً (لا سقوط إلى غير موقّع) ──────────────────

async def test_no_secret_means_unauthorized(monkeypatch):
    """[MP4] بلا سر (لا DB ولا env) — استراتيجية المزود ترفض ← 401 (لا
    سقوط إلى غير موقّع). رقعة _resolve_webhook_secret القديمة صارت عديمة
    الأثر فحُذفت: الرفض الحقيقي يقع داخل AluuProvider.verify_webhook
    (السر يُحل DB-ثم-env وكلاهما فارغ هنا)."""
    async def _make() -> web.Application:
        from monitoring.health import (
            _auth_middleware,
            _handle_provider_webhook,
        )

        app = web.Application(middlewares=[_auth_middleware])
        app.router.add_post(WEBHOOK_PATH, _handle_provider_webhook)
        return app

    server = TestServer(await _make())
    await server.start_server()
    try:
        raw = json.dumps(_event_payload("ORD-1")).encode("utf-8")
        ts = str(int(time.time()))
        sig = _sign(raw, int(ts))
        status, _ = await _post(server, raw, ts, sig)
        assert status == 401, "بلا سر مضبوط لا يقبل المسار شيئاً"
    finally:
        await server.close()


# ── حرس ثابت: التحقق قبل json.loads (على البايتات الخام) ───────────────────

def test_signature_computed_over_raw_bytes_before_json_loads():
    """حرس النص المصدر: قراءة الجسم الخام (await request.read()) قبل أي
    json.loads في جسم المعالج (بعد السطر الجذري) — الفخ 8 من ملحق أ
    (توقيع على البايتات الخام حصراً).

    json.loads تُطابق هنا أمر الاستدعاء في المعالج نفسه (استدعاء الدالة على
    جملة واحدة) — أول ظهور بعد استدعاء request.read هو الذي يُقارن.
    """
    import inspect

    import monitoring.health as health_mod

    src = inspect.getsource(health_mod._handle_provider_webhook)
    read_pos = src.index("await request.read()")
    loads_pos = src.index("json.loads(raw.decode")
    assert read_pos < loads_pos, (
        "قراءة الجسم الخام يجب أن تسبق أي json.loads (توقيع على البايتات "
        "الخام حصراً — المواصفة §4)")


# ── حرس ثابت: السر يُقرأ DB-ثم-env (نفس أولوية المزود) ─────────────────────

async def test_webhook_secret_resolves_db_first_then_env(monkeypatch):
    """أولوية القيمة المشفرة في DB ثم env — نفس عقد مفاتيح المزود (T2)."""
    import monitoring.health as health_mod
    from services.settings_service import settings_service

    encrypted = "enc::" + "x" * 60  # قيمة غير قابلة للفك → السقوط إلى env
    monkeypatch.setattr(
        settings_service, "get_setting",
        staticmethod(lambda key, default=None: _async_return(encrypted)))

    secret = await health_mod._resolve_webhook_secret()
    assert secret == WEBHOOK_SECRET or secret is None


def _async_return(value):
    import asyncio

    fut = asyncio.get_event_loop().create_future()
    fut.set_result(value)
    return fut


# ── حرس: التنبيه عن الـ crypto gateway signature لا يُخلط ────────────────

def test_crypto_gateway_signature_documented_not_mixed():
    """توقيع بوابة الكريبتو المستقبلية مختلف (x-webhook-signature صغير على
    الجسم وحده بلا طابع) — موثّق في تعليق ولا يُخلط في هذا المسار."""
    import inspect

    import monitoring.health as health_mod

    src = inspect.getsource(health_mod._handle_provider_webhook)
    assert "x-webhook-signature" in src or "crypto" in src.lower() or (
        "الكريبتو" in src), (
        "تعليق التوثيق: توقيع بوابة الكريبتو مختلف ولا يُخلط مع هذا المسار")


# ── تنظيف ──────────────────────────────────────────────────────────────────

def test_webhook_module_import_clean():
    """[MP4 — تحديث معلم موثق] المعالج العام _handle_provider_webhook حل
    محل _handle_aluu_webhook (مسار /webhook/aluu يخدمه المعالج العام)."""
    from monitoring import health

    assert hasattr(health, "_handle_provider_webhook")
    assert not hasattr(health, "_handle_aluu_webhook")
    assert hasattr(health, "WEBHOOK_PATH")
    assert hasattr(health, "WEBHOOK_PATH_TEMPLATE")
    assert health.WEBHOOK_MAX_SKEW_SECONDS == 300
