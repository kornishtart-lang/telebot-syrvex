"""tests/tsa/test_v10_fin_scale.py — [V10-FIN-4] حارس مقياس مبلغ السحب.

الجذر (اكتشاف تدقيق V10): execute_withdrawal كانت تحسب
``amount_syp = usd_cents × (dollar_rate/100)`` — تُسقط قسمة السنتات على 100
فتُحوَّل **100× مبلغ السحب** (سحب $10 بسعر 12500 كان يرسل 12,500,000 ل.س
بدل 125,000 — خسارة مباشرة لكل سحب منفَّذ). الصيغة المرجعية الموحدة
(deposit_manual.py:112 · wallet_admin_deps.py:174 · خطة C-3):
``amount_syp = (usd_cents / 100) × (dollar_rate / 100)``.

اختبارات V9 لم تلتقطها لأن StubTransfers يعدّ النداءات ولا يفحص **قيمة**
المبلغ — هذا الحارس يقفل العقد بالقيمة الدقيقة:
  S1  سحب $50 بسعر 12500 → transfer واحد بمبلغ 625,000 ل.س بالضبط.
  S2  سحب سيريتيل بنفس المقياس (المزوّد الآخر).
  S3  الاتساق العكسي مع صيغة الإيداع C-3 (8500 ل.س ↔ 68 سنتاً):
      الإيداع يحوّل 8500 ل.س إلى 68 سنتاً والسحب يحوّل 68 سنتاً إلى 8500
      ل.س — لا انجراف مقياس بين الاتجاهين.
  S4  سعر مختلف (13000) يحترم المقياس نفسه.
"""
from __future__ import annotations

from decimal import Decimal

from services import payout_service as ps

from tests.tsa.test_v9_fin_integrity import (
    FakeBot,
    StubTransfers,
    guards_on,
    make_user,
    make_wd,
    set_kv,
)

RATE_12500 = {"dollar_rate": "1250000"}   # أدمن أدخل 12500 ل.س/$
RATE_13000 = {"dollar_rate": "1300000"}   # أدمن أدخل 13000 ل.س/$


async def test_s1_sham_withdrawal_exact_syp_amount(monkeypatch):
    """سحب $50 (5000 سنت) بسعر 12500 → transfer بـ 625,000 ل.س حصراً
    (الصيغة القديمة كانت ترسل 62,500,000 — خطأ مقياس 100×)."""
    await set_kv(monkeypatch, dict(RATE_12500))
    guards_on(monkeypatch)
    user = await make_user()
    wd = await make_wd(user.telegram_id, cents=5000, provider="tsa_sham")
    stub = StubTransfers("ok")
    monkeypatch.setattr(ps, "_transfers_client", lambda: stub)

    result = await ps.execute_withdrawal(wd.id, bot=FakeBot())

    assert result.outcome == ps.PO_COMPLETED, result.outcome
    assert len(stub.transfer_calls) == 1
    sent = stub.transfer_calls[0][1]
    assert sent == Decimal("625000.00"), (
        f"مبلغ التحويل خاطئ: أُرسل {sent} — الصحيح 625000.00 ل.س "
        f"(خطأ مقياس ×{sent / Decimal('6250') if sent else '?'})")


async def test_s2_syriatel_withdrawal_exact_syp_amount(monkeypatch):
    """نفس المقياس لمزوّد سيريتيل — الخطأ كان سيصيب كليهما."""
    await set_kv(monkeypatch, dict(RATE_12500))
    guards_on(monkeypatch)
    user = await make_user()
    wd = await make_wd(user.telegram_id, cents=1000, provider="tsa_syriatel")
    stub = StubTransfers("ok")
    monkeypatch.setattr(ps, "_transfers_client", lambda: stub)

    result = await ps.execute_withdrawal(wd.id, bot=FakeBot())

    assert result.outcome == ps.PO_COMPLETED, result.outcome
    sent = stub.transfer_calls[0][1]
    assert sent == Decimal("125000.00"), (
        f"سحب سيريتيل $10 بسعر 12500 يجب أن يرسل 125,000 ل.س — أُرسل {sent}")


async def test_s3_round_trip_consistency_with_deposit_formula(monkeypatch):
    """الاتساق العكسي مع صيغة الإيداع C-3: 8500 ل.س → 68 سنتاً (إيداع)
    و68 سنتاً → 8500 ل.س (سحب) — لا انجراف مقياس بين الاتجاهين."""
    from services.deposit_auto_service import _compute_syp_usd_cents

    await set_kv(monkeypatch, dict(RATE_12500))
    # الاتجاه 1 (إيداع — العقد المرجعي C-3 الحرفي)
    cents, fx = await _compute_syp_usd_cents(Decimal("8500"))
    assert cents == 68, f"إيداع 8500 ل.س بسعر 12500 = 68 سنتاً (C-3): {cents}"
    assert fx == "12500"

    # الاتجاه 2 (سحب — الصيغة المصححة V10-FIN-4)
    guards_on(monkeypatch)
    user = await make_user()
    wd = await make_wd(user.telegram_id, cents=68, provider="tsa_sham")
    stub = StubTransfers("ok")
    monkeypatch.setattr(ps, "_transfers_client", lambda: stub)
    result = await ps.execute_withdrawal(wd.id, bot=FakeBot())
    assert result.outcome == ps.PO_COMPLETED
    sent = stub.transfer_calls[0][1]
    assert sent == Decimal("8500.00"), (
        f"سحب 68 سنتاً يجب أن يرسل 8500 ل.س (عكس C-3) — أُرسل {sent}")


async def test_s4_different_rate_respects_scale(monkeypatch):
    """سعر 13000: سحب $10 → 130,000 ل.س (وليس 13,000,000)."""
    await set_kv(monkeypatch, dict(RATE_13000))
    guards_on(monkeypatch)
    user = await make_user()
    wd = await make_wd(user.telegram_id, cents=1000, provider="tsa_sham")
    stub = StubTransfers("ok")
    monkeypatch.setattr(ps, "_transfers_client", lambda: stub)

    result = await ps.execute_withdrawal(wd.id, bot=FakeBot())

    assert result.outcome == ps.PO_COMPLETED
    sent = stub.transfer_calls[0][1]
    assert sent == Decimal("130000.00"), (
        f"سحب $10 بسعر 13000 يجب أن يرسل 130,000 ل.س — أُرسل {sent}")
