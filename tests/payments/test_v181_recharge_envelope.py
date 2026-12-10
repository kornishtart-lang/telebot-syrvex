"""tests/payments/test_v181_recharge_envelope.py — [V18.1 / PHASE_F1 / F1-7]
حراس العطل الميداني الأول (الأخطر مالياً): «كل عملية شحن ناجحة تتحول
تلقائياً للمراجعة اليدوية للأدمن».

الجذر (خطة §2 عطل 1): قاعدة M-1 القديمة (غياب bill_code = حالة مجهولة)
طُبقت على mobile_recharge بينما رد TSA الحي لهذه النقطة لا يحمل bill_code
أصلاً — النجاح فيه يُعرف من مظروف success:true (دليل ميداني 2026-12-08).

الحراس السبعة (خطة F1-7 — كل واحد يمنع تكرار العطل):
  1. success:true بلا bill_code → COMPLETED (حارس العطل الميداني) + إشعار
     النجاح يحمل رقم الطلب الداخلي.
  2. success:true مع bill_code → COMPLETED بالمرجع (توافق خلفي كامل).
  3. success:false + HTTP 200 → FAILED معلوم (لا PROCESSING أبداً) — يغلق
     الثغرة المالية المركبة (نجاح مزيف يصنَّف مجهولاً).
  4. مهلة شبكة → UNKNOWN/PROCESSING بلا استرداد (D-12 محفوظ).
  5. fee_amount في الرد تُقرأ صحيحة (لا None).
  6. زر إعادة التحقق بلا تأكيد = لا نداء مزوّد (استبدال A-5).
  7. (بوابة الانحدار 11 — استبدال A-4) ورقة النجاح: نجاح فوري بمرجع
     (bill_code إن وُجد وإلا رقم الطلب) — تحديث التوقع موثق بإسناد قرار
     المالك F-O5 داخل تعليق هذا الملف وفي test_tsa_regression_gate11.py.
"""
from __future__ import annotations

from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import httpx

from database.manager import db_manager
from database.models import RechargeRequest, User
from services.payments.providers.tsa import TSAProvider
from services.payments.providers.tsa_recharge import TsaTransfersClient


# ── عدة مشتركة (نمط test_recharge_categories.test_free_amount_tsa_via_interface)

async def _kv(monkeypatch, values: dict):
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, values)


def _recharge_provider(handler) -> TSAProvider:
    """مزوّد TSA بعميل شحن حقيقي فوق MockTransport (لا شبكة)."""
    client = TsaTransfersClient(
        transport=httpx.MockTransport(handler), syriatel_gsm="0999999999")
    provider = TSAProvider()
    provider._recharge_client = lambda c=client: c
    return provider


def _patch_pin(monkeypatch):
    import services.payments.providers.tsa_recharge as _tr

    async def _pin():
        return "1111"
    monkeypatch.setattr(_tr, "_resolve_pin", _pin)


async def _make_user(uid: int) -> User:
    async with db_manager.get_session() as session:
        user = User(telegram_id=uid, username=f"u{uid}", balance=0,
                    language="ar")
        session.add(user)
        await session.commit()
    return user


# ── الحارس 1: success:true بلا bill_code → COMPLETED (العطل الميداني) ─────

async def test_f171_success_envelope_without_bill_code_completes(monkeypatch):
    """[F1-7/1 — استبدال A-1 بقرار F-O5] رد TSA الحي (مظروف success:true
    بلا bill_code) يجب أن يُصنَّف COMPLETED فوراً — لا مراجعة أدمن للنجاح
    أبداً. الصف يُختم COMPLETED وref يبقى NULL (سليم — _finish_row لا يكتب
    فارغاً)."""
    await _kv(monkeypatch, {"recharge_enabled": "true"})
    monkeypatch.setenv("TSA_API_KEY", "tsa-key-181")
    _patch_pin(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        # الرد الحي الموثق (دليل ميداني 2026-12-08): مظروف success + data
        # بلا bill_code وعمولة fee_amount.
        return httpx.Response(200, json={
            "success": True,
            "data": {"recharge_amount": "2.0", "tax": "0.06",
                     "fee_amount": "0.02"}})

    provider = _recharge_provider(handler)
    user = await _make_user(1811)
    from services import recharge_service as rs
    res = await rs.execute_recharge(user, "0991112223", 200, provider=provider)
    assert res.outcome == rs.OUTCOME_COMPLETED, (
        f"النجاح الموثق من المزوّد صُنِّف {res.outcome} — العطل الميداني "
        "الأول عاد (A-1)")
    assert res.recharge_id, "صف الشحن مفقود"
    assert not (res.bill_code or ""), "bill_code غائب في الرد الحي أصلاً"
    # إشعار النجاح يحمل رقم الطلب الداخلي (F1-5/قرار F-O5)
    from modules.recharge.handlers.recharge_user import _success_ref_line
    line = _success_ref_line(res, "ar")
    assert f"#{res.recharge_id}" in line, line
    # الصف COMPLETED لا PENDING/PROCESSING (صفر مراجعات أدمن للنجاح)
    async with db_manager.get_session() as session:
        row = await session.get(RechargeRequest, res.recharge_id)
        assert str(row.status) == "COMPLETED", row.status
        assert not (row.ref or ""), "ref يبقى NULL عند غياب bill_code"


# ── الحارس 2: success:true مع bill_code → COMPLETED بالمرجع (توافق خلفي) ──

async def test_f172_success_with_bill_code_backward_compat(monkeypatch):
    """[F1-7/2] رد V16 الحرفي (success:true + bill_code) يمر كما هو —
    COMPLETED بالمرجع الحرفي."""
    await _kv(monkeypatch, {"recharge_enabled": "true"})
    monkeypatch.setenv("TSA_API_KEY", "tsa-key-181")
    _patch_pin(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": True, "data": {
            "bill_code": "BC-181", "recharge_amount": "2.0",
            "tax": "0.06", "fee": "0"}})

    provider = _recharge_provider(handler)
    user = await _make_user(1812)
    from services import recharge_service as rs
    res = await rs.execute_recharge(user, "0991112223", 200, provider=provider)
    assert res.outcome == rs.OUTCOME_COMPLETED
    assert res.bill_code == "BC-181"
    from modules.recharge.handlers.recharge_user import _success_ref_line
    assert "BC-181" in _success_ref_line(res, "ar")


# ── الحارس 3: success:false + HTTP 200 → FAILED معلوم (الثغرة المركبة) ────

async def test_f173_envelope_failure_is_known_failed(monkeypatch):
    """[F1-7/3 — استبدال A-1] مظروف success:false مع HTTP 200 = فشل أعمال
    معلوم → FAILED (استرداد فوري آمن E4) — لا PROCESSING أبداً. كان يصنَّف
    «مجهولاً» (bill_code غائب) فيرى الأدمن «قيد التأكيد» فيحسم «تم الشحن
    فعلاً» لعملية لم تُنفَّذ — عكس اتجاه الأمان تماماً."""
    await _kv(monkeypatch, {"recharge_enabled": "true"})
    monkeypatch.setenv("TSA_API_KEY", "tsa-key-181")
    _patch_pin(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "success": False,
            "message": "رصيد المصدر غير كافٍ",
            "data": {}})

    provider = _recharge_provider(handler)
    user = await _make_user(1813)
    from services import recharge_service as rs
    res = await rs.execute_recharge(user, "0991112223", 200, provider=provider)
    assert res.outcome == rs.OUTCOME_FAILED, (
        f"فشل الأعمال المعلوم صُنِّف {res.outcome} — الثغرة المالية "
        "المركبة مفتوحة")
    assert "رصيد المصدر غير كافٍ" in str(res.detail or ""), res.detail
    async with db_manager.get_session() as session:
        row = await session.get(RechargeRequest, res.recharge_id)
        assert str(row.status) == "FAILED", row.status


# ── الحارس 4: مهلة شبكة → UNKNOWN/PROCESSING بلا استرداد (D-12) ──────────

async def test_f174_network_timeout_stays_unknown(monkeypatch):
    """[F1-7/4 — خط أحمر 1] الحالة المجهولة (مهلة/5xx/جسم فاسد) تبقى
    PROCESSING بلا استرداد تلقائي — D-12 محفوظ حرفياً بعد إصلاح A-1."""
    await _kv(monkeypatch, {"recharge_enabled": "true"})
    monkeypatch.setenv("TSA_API_KEY", "tsa-key-181")
    _patch_pin(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("انقطاع بعد وصول الطلب")

    provider = _recharge_provider(handler)
    user = await _make_user(1814)
    from services import recharge_service as rs
    res = await rs.execute_recharge(user, "0991112223", 200, provider=provider)
    assert res.outcome == rs.OUTCOME_PROCESSING, (
        f"الحالة المجهولة يجب أن تبقى PROCESSING — حصلنا {res.outcome}")
    async with db_manager.get_session() as session:
        row = await session.get(RechargeRequest, res.recharge_id)
        assert str(row.status) == "PROCESSING", row.status


# ── الحارس 5: fee_amount تُقرأ صحيحة ───────────────────────────────────────

async def test_f175_fee_amount_parsed(monkeypatch):
    """[F1-7/5] العمولة في الرد الحي باسم fee_amount لا fee — تُقرأ صحيحة
    (كانت تعود None بينما المحلل القديم يقرأ fee حصراً)."""
    monkeypatch.setenv("TSA_API_KEY", "tsa-key-181")
    _patch_pin(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": True, "data": {
            "recharge_amount": "2.0", "tax": "0.06", "fee_amount": "0.02"}})

    provider = _recharge_provider(handler)
    result = await provider.mobile_recharge(
        source="", target_gsm="0991112223", category=None,
        amount=Decimal("2"), idempotency_key=None)
    assert result.fee == Decimal("0.02"), f"fee_amount لم تُقرأ: {result.fee}"
    # التوافق الخلفي: fee القديمة تُقرأ أيضاً
    def handler_v16(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": True, "data": {
            "bill_code": "B", "recharge_amount": "2.0",
            "tax": "0", "fee": "0.05"}})
    provider2 = _recharge_provider(handler_v16)
    result2 = await provider2.mobile_recharge(
        source="", target_gsm="0991112223", category=None,
        amount=Decimal("2"), idempotency_key=None)
    assert result2.fee == Decimal("0.05"), result2.fee


# ── الحارس 6: إعادة تحقق بلا تأكيد = لا نداء مزوّد (استبدال A-5) ──────────

async def test_f176_recheck_requires_confirmation_no_provider_call(monkeypatch):
    """[F1-7/6 — استبدال A-5] زر «🔄 إعادة تحقق» على TSA يعرض شاشة التأكيد
    **فقط** — لا نداء مزوّد قبل التصريح الصريح (عقد TSA لا يوثق idempotency
    لـ mobile_recharge — إعادة النداء قد تنفّذ شحناً ثانياً فعلياً)."""
    from modules.admin.handlers import admin_recharge as ar
    from utils.callback_factories import TsaAdminCallback

    callback = MagicMock()
    callback.answer = AsyncMock()
    callback.message = MagicMock()
    callback.message.edit_text = AsyncMock()
    user = MagicMock()
    user.language = "ar"

    calls = {"recheck": 0}
    from services import recharge_service as rs

    async def _no_recheck(*a, **kw):
        calls["recheck"] += 1
        raise AssertionError("نداء مزوّد قبل التصريح الصريح — A-5 مكسور")
    monkeypatch.setattr(rs, "recheck_recharge", _no_recheck)

    await ar.recharge_recheck_confirm(
        callback, TsaAdminCallback(action="rech_recheck", value="77"), user)
    assert calls["recheck"] == 0, " rech_recheck يجب ألا يُستدعى من التأكيد"
    # شاشة التأكيد عُرضت وفيها زر المتابعة الحصري rech_recheck_go
    markup = callback.message.edit_text.await_args.kwargs["reply_markup"]
    flat = [str(b.callback_data)
            for row in markup.inline_keyboard for b in row]
    assert any("rech_recheck_go" in c for c in flat), flat
    assert any("rech_resolve" in c for c in flat), flat  # زر الإلغاء للتفصيل


# ── الحارس 7: سطر المرجع (ورقة النجاح — استبدال A-4) ──────────────────────

def test_f177_success_ref_line_order_number():
    """[F1-7/7 — استبدال A-4 بإسناد قرار المالك F-O5، ليس تمريراً لفشل]
    ورقة النجاح الجديدة: bill_code إن وُجد، وإلا رقم الطلب الداخلي — لا
    مرجع فارغاً بعد اليوم (كان يُعرض «الرقم المرجعي:» فارغاً في كل نجاح)."""
    from modules.recharge.handlers.recharge_user import _success_ref_line

    class _R:
        bill_code = "BC-XYZ"
        recharge_id = 55
    assert "BC-XYZ" in _success_ref_line(_R(), "ar")

    class _R2:
        bill_code = None
        recharge_id = 91
    line = _success_ref_line(_R2(), "ar")
    assert "#91" in line and "BC" not in line, line
    assert _success_ref_line(None, "ar") == ""
