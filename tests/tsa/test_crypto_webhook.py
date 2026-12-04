"""tests/tsa/test_crypto_webhook.py — [PLAN_TSA v2.0 / §13-5] webhook الكريبتو.

السيناريوهات الإلزامية: توقيع صحيح → 200 "ok" وقيد received_amount · توقيع
خاطئ → 401 (ولا أي معالجة) · جسم غير JSON بتوقيع صحيح → 200 "ok" بهدوء ·
track_id مجهول → fallback ‏order_id → مجهول كلياً → 200 "ok" بلا قيد · مكرر
(نهائي سابقاً) → 200 "ok" بلا قيد ثانٍ (يدقق الرصيد) · Paying/Underpaid/
Manual_accept/Refunded · متأخر بعد انتهاء الصلاحية → لا قيد + تنبيه ·
تحديث tsa_last_webhook_at · التسجيل الشرطي للمسار.
"""
from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from database.constants import DepositStatus
from database.manager import db_manager
from database.models import PendingDeposit, User
from monitoring.tsa_webhook import handle_tsa_crypto_webhook
from tests.tsa.conftest import MERCHANT_KEY

MERCHANT_KV = "tsa_merchant_api_key"


async def set_kv(monkeypatch, values: dict):
    """رقعة الإعدادات + عميل موقَّع بمفتاح merchant صريح (لا DB/env —
    التحقق HMAC يعمل عبر الحقن)."""
    from tests.tsa.conftest import patch_settings_store, make_client
    patch_settings_store(monkeypatch, values)
    import httpx
    import services.tsa_client as tsc
    monkeypatch.setattr(
        tsc, "get_tsa_client",
        lambda: make_client(lambda r: httpx.Response(200, json={})))


def _sign(raw: bytes) -> str:
    return hmac.new(MERCHANT_KEY.encode(), raw, hashlib.sha512).hexdigest()


@pytest.fixture
def http_client(monkeypatch):
    """خادم اختبار حقيقي بمسار الـwebhook (نمط test_phase9_webhook) + عميل
    aiohttp يوقع HMAC-SHA512 على الجسم الخام."""

    async def _make():
        app = web.Application()
        app.router.add_post("/webhook/tsa-crypto", handle_tsa_crypto_webhook)
        server = TestServer(app)
        await server.start_server()
        return server

    class _Ctx:
        server = None
        session = None

        async def __aenter__(self):
            self.server = await _make()
            import aiohttp as _aio
            self.session = _aio.ClientSession()
            return self

        async def __aexit__(self, *exc):
            await self.session.close()
            await self.server.close()

        async def post(self, body: bytes, signature: str | None = None):
            sig = signature if signature is not None else _sign(body)
            return await self.session.post(
                self.server.make_url("/webhook/tsa-crypto"),
                data=body, headers={"HMAC": sig})

    return _Ctx()


async def _make_crypto_deposit(uid=701, track="TRK-1", expired=False):
    async with db_manager.get_session() as session:
        session.add(User(telegram_id=uid, username=f"u{uid}", balance=0))
        await session.commit()
    dep = await db_manager.get_or_create_auto_deposit(
        user_id=uid, provider="tsa_crypto", amount_cents=1000,
        method_name="USDT", currency="USDT", raw_amount_text="10")
    if track:
        await db_manager.mark_crypto_fields(
            dep.id, track, "0xCRYPTOADDR", datetime.now(timezone.utc) +
            timedelta(minutes=30), "10")
    return dep


async def _balance(uid: int) -> int:
    from sqlalchemy import select
    async with db_manager.get_session() as session:
        row = (await session.execute(
            select(User).where(User.telegram_id == uid))).scalar_one()
        return int(row.balance)


async def test_signature_ok_credits_received_amount(monkeypatch, http_client):
    """توقيع صحيح → 200 "ok" وقيد received_amount (وليس amount — §4.3)."""
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false",
                               "dollar_rate": "1250000"})
    dep = await _make_crypto_deposit(701, track="TRK-1")
    payload = json.dumps({"track_id": "TRK-1", "order_id": f"DEP-{dep.id}",
                         "status": "Paid", "received_amount": "9.50",
                         "amount": "10"}).encode()
    async with http_client as hc:
        resp = await hc.post(payload)
    assert resp.status == 200 and await resp.text() == "ok"   # النص الخام «ok» حرفياً
    assert await _balance(701) == 950


async def test_signature_bad_401_no_processing(monkeypatch, http_client):
    await set_kv(monkeypatch, {})
    await _make_crypto_deposit(702, track="TRK-2")
    payload = json.dumps({"track_id": "TRK-2", "status": "Paid",
                          "received_amount": "5"}).encode()
    async with http_client as hc:
        resp = await hc.post(payload, signature="bad")
    assert resp.status == 401
    assert await _balance(702) == 0     # ولا أي معالجة


async def test_non_json_body_with_valid_signature_200_ok(monkeypatch, http_client):
    await set_kv(monkeypatch, {})
    async with http_client as hc:
        resp = await hc.post(b"not json at all")
    assert resp.status == 200 and await resp.text() == "ok"   # idempotent آمن


async def test_unknown_track_falls_back_to_order_id_then_ok(monkeypatch, http_client):
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false",
                               "dollar_rate": "1250000"})
    dep = await _make_crypto_deposit(703, track="TRK-3")
    # لا track_id في الحدث — البحث الثانوي بـ order_id (D19)
    payload = json.dumps({"order_id": f"DEP-{dep.id}", "status": "Paid",
                          "received_amount": "2"}).encode()
    async with http_client as hc:
        resp = await hc.post(payload)
    assert resp.status == 200
    assert await _balance(703) == 200


async def test_totally_unknown_event_200_ok_no_credit(monkeypatch, http_client):
    await set_kv(monkeypatch, {})
    await _make_crypto_deposit(704, track=None)
    payload = json.dumps({"track_id": "NOPE", "order_id": "DEP-999999",
                          "status": "Paid", "received_amount": "5"}).encode()
    async with http_client as hc:
        resp = await hc.post(payload)
    assert resp.status == 200 and await resp.text() == "ok"
    assert await _balance(704) == 0


async def test_duplicate_for_final_row_no_second_credit(monkeypatch, http_client):
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false",
                               "dollar_rate": "1250000"})
    await _make_crypto_deposit(705, track="TRK-5")
    payload = json.dumps({"track_id": "TRK-5", "status": "Paid",
                          "received_amount": "3"}).encode()
    async with http_client as hc:
        first = await hc.post(payload)
    assert first.status == 200
    assert await _balance(705) == 300
    async with http_client as hc:
        second = await hc.post(payload)  # مكرر
    assert second.status == 200
    assert await _balance(705) == 300    # بلا قيد ثانٍ (يدقق الرصيد)


async def test_paying_keeps_pending_no_credit(monkeypatch, http_client):
    await set_kv(monkeypatch, {})
    dep = await _make_crypto_deposit(706, track="TRK-6")
    payload = json.dumps({"track_id": "TRK-6", "status": "Paying",
                          "received_amount": "3"}).encode()
    async with http_client as hc:
        resp = await hc.post(payload)
    assert resp.status == 200
    assert await _balance(706) == 0
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, dep.id)
        assert row.status == DepositStatus.PENDING


async def test_underpaid_no_credit_keeps_pending(monkeypatch, http_client):
    await set_kv(monkeypatch, {})
    dep = await _make_crypto_deposit(707, track="TRK-7")
    payload = json.dumps({"track_id": "TRK-7", "status": "Underpaid",
                          "received_amount": "1"}).encode()
    async with http_client as hc:
        resp = await hc.post(payload)
    assert resp.status == 200
    assert await _balance(707) == 0
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, dep.id)
        assert row.status == DepositStatus.PENDING
        assert (row.admin_message or "").startswith("UNDERPAID|")


async def test_manual_accept_after_underpaid_credits_received(monkeypatch, http_client):
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false",
                               "dollar_rate": "1250000"})
    await _make_crypto_deposit(708, track="TRK-8")
    under = json.dumps({"track_id": "TRK-8", "status": "Underpaid",
                        "received_amount": "9"}).encode()
    async with http_client as hc:
        await hc.post(under)
    accept = json.dumps({"track_id": "TRK-8", "status": "Manual_accept",
                        "received_amount": "9"}).encode()
    async with http_client as hc:
        resp = await hc.post(accept)
    assert resp.status == 200
    assert await _balance(708) == 900


async def test_refunded_rejects(monkeypatch, http_client):
    await set_kv(monkeypatch, {})
    dep = await _make_crypto_deposit(709, track="TRK-9")
    payload = json.dumps({"track_id": "TRK-9", "status": "Refunded",
                          "received_amount": "5"}).encode()
    async with http_client as hc:
        resp = await hc.post(payload)
    assert resp.status == 200
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, dep.id)
        assert row.status == DepositStatus.REJECTED


async def test_late_after_expiry_no_silent_credit(monkeypatch, http_client):
    """F-15: وصل الحدث بعد REJECTED(منتهي) — لا قيد صامت: قرار يدوي موثق."""
    await set_kv(monkeypatch, {"tsa_shadow_mode": "false",
                               "dollar_rate": "1250000"})
    dep = await _make_crypto_deposit(710, track="TRK-10")
    # انتهت الصلاحية → رفض نظامي بسبب الانتهاء
    from sqlalchemy import update
    async with db_manager.get_session() as session:
        await session.execute(
            update(PendingDeposit).where(PendingDeposit.id == dep.id)
            .values(status=DepositStatus.REJECTED,
                    admin_message="tsa_crypto_expired"))
        await session.commit()
    payload = json.dumps({"track_id": "TRK-10", "status": "Paid",
                          "received_amount": "10"}).encode()
    async with http_client as hc:
        resp = await hc.post(payload)
    assert resp.status == 200
    assert await _balance(710) == 0     # ممنوع القيد الصامت


async def test_updates_last_webhook_at(monkeypatch, http_client):
    values = {"tsa_shadow_mode": "false", "dollar_rate": "1250000"}
    await set_kv(monkeypatch, values)
    await _make_crypto_deposit(711, track="TRK-11")
    payload = json.dumps({"track_id": "TRK-11", "status": "Paid",
                          "received_amount": "1"}).encode()
    async with http_client as hc:
        await hc.post(payload)
    assert values.get("tsa_last_webhook_at")   # تحديث النبض (نبض 15د)


async def test_conditional_registration_gate(monkeypatch):
    """D11: env **و** KV **و** مفتاح merchant — الثلاثة معاً أو لا مسار."""
    from monitoring.tsa_webhook import is_tsa_crypto_webhook_enabled
    import config.settings as _cfg

    async def fake_get(key, default=None):
        return values.get(key, default)

    from services.settings_service import SettingsService
    monkeypatch.setattr(SettingsService, "get_setting",
                        staticmethod(fake_get))
    # env مفعل + KV مفعل + مفتاح env موجود → True
    values = {"tsa_crypto_enabled": "true"}
    monkeypatch.setattr(_cfg, "TSA_CRYPTO_ENABLED", True, raising=False)
    monkeypatch.setattr(_cfg, "TSA_MERCHANT_API_KEY", "mk", raising=False)
    assert await is_tsa_crypto_webhook_enabled() is True
    # KV معطل → False (fail-closed)
    values = {"tsa_crypto_enabled": "false"}
    assert await is_tsa_crypto_webhook_enabled() is False
    # KV مفعل بلا مفتاح → False
    values = {"tsa_crypto_enabled": "true"}
    monkeypatch.setattr(_cfg, "TSA_MERCHANT_API_KEY", "", raising=False)
    assert await is_tsa_crypto_webhook_enabled() is False
