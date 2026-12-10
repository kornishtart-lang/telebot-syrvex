"""services/deposit_amount_policy.py — [V19/PHASE_2/D-4 · D-5]

سياسة مبالغ الإيداع النقية: مقارنة الادعاء بفضاء العملة المُرسلة (تسامح
±0.5%) + الفرق الناقص/الزائد بعملة المقارنة + عمر الصف لنافذة السعر
المثبّتة + وسم طابور «أقل من الحد الأدنى». فُصلت من deposit_auto_service.py
احتراماً لحد الـ500 (عرف V15-SPLIT) والمحرك يعيد استيرادها كـ Facade
(ADR-0003). المال Decimal/Integer حصراً (خط أحمر 3).
"""
from __future__ import annotations

import logging
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional

logger = logging.getLogger(__name__)

# ── [V19/PHASE_2/D-5] مقارنة الادعاء بالفضاء الصحيح + تسامح ±0.5% ──────
_AMOUNT_TOLERANCE = Decimal("0.005")


def _amount_status_vs_claim(
    claimed: Decimal, actual: Decimal,
) -> tuple[str, Decimal]:
    """مقارنة الفعلي مع الادعاء **بفضاء العملة المُرسلة** (D-4/D-5):

    * نظيف داخل ±0.5% (تسامح التقريب والعمولات) — لا سطر mismatch كاذباً
      بسبب انزياح سعر الصرف (B-3a: «رقم عملية صحيح ورقم تحويل خاطئ»).
    * ناقص/زائد خارج التسامح — يعود التصنيف والفرق المطلق بعملة المقارنة.
    claimed/actual ≤ 0 → "clean" (لا ادعاء قديم قابل للمقارنة — R13 تاريخي)."""
    if claimed <= 0 or actual < 0:
        return "clean", Decimal("0")
    ratio = actual / claimed
    if ratio >= (Decimal("1") - _AMOUNT_TOLERANCE) \
            and ratio <= (Decimal("1") + _AMOUNT_TOLERANCE):
        return "clean", Decimal("0")
    if ratio < (Decimal("1") - _AMOUNT_TOLERANCE):
        return "underpaid", (claimed - actual)
    return "overpaid", (actual - claimed)


def _deposit_age_hours(deposit) -> Optional[float]:
    """عمر الصف بالساعات من created_at — None عند غيابه (يُعامل كأقل من
    النافذة — أأمن مالياً: يستخدم المثبّت)."""
    from datetime import datetime, timezone

    created = getattr(deposit, "created_at", None)
    if created is None:
        return None
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - created).total_seconds() / 3600.0


def _fmt_amount_diff(diff: Decimal, space: str) -> str:
    """[V19/PHASE_2/D-5] الفرق بعملة المقارنة — عرض واحد للإيصال والقناة
    (SYP بلا كسور أو بكسريه · USD بكسرين)."""
    if space == "SYP":
        return (f"{diff:,.0f} ل.س" if diff == diff.to_integral_value()
                else f"{diff:,.2f} ل.س")
    return f"{diff / Decimal('100'):.2f}$"


async def _queue_underpaid_min_row(deposit, tx, actual_cents: int,
                                   tx_id: str,
                                   claimed_cents: int = 0) -> None:
    """[V19/PHASE_2/D-5] وسم صف «أقل من الحد الأدنى التلقائي» — علامة
    UNDERPAID|min_auto|{claimed}|{tx} (نفس ترتيب مواضع TSAV الرابع للعملية)
    + تعيين المبلغ الفعلي (اعتماد الضغطة الواحدة يقيّد الفعلي عند الحسم)."""
    from database.manager import db_manager
    try:
        marker = (f"UNDERPAID|min_auto|{int(claimed_cents or 0)}"
                  f"|{tx_id or getattr(tx, 'tran_id', '')}")
        await db_manager.mark_deposit_queue_reason(deposit.id, marker[:500])
        if actual_cents is not None:
            await db_manager.set_deposit_amount_cents(deposit.id, actual_cents)
    except Exception as exc:
        logger.error("TSA: فشل وسم صف الحد الأدنى #%s: %s", deposit.id, exc)


async def _compute_syp_usd_cents(
    amount_syp: Decimal, pinned: Optional[str] = None,
) -> tuple[Optional[int], Optional[str]]:
    """[D13 — الصيغة المصححة C-3] syp_per_usd = Decimal(dollar_rate)/100
    (المخزَّن ×100) ثم usd_cents = (amount_syp*100/syp_per_usd) بـ
    ROUND_HALF_UP. أمثلة مرجعية محسوبة: 8500 SYP بسعر 12500 → 68 سنتاً ·
    8500/13000 → 65 · 482500/12500 → 3860. fx_rate_used = str(syp_per_usd).

    [V19/PHASE_2/D-4] ``pinned``: سعر **لحظة إدخال المبلغ** (fx_rate_pinned
    من الصف) يستخدم بدل سعر لحظة التحقق — انزياح السعر بين العرض
    والتحقق كان يولّد إشعار mismatch كاذباً (B-3a). None/غير صالح →
    السعر الحالي كما كان قبل V19 (R13 — الصفوف التاريخية NULL)."""
    from services.settings_service import settings_service
    syp_per_usd = None
    if pinned:
        try:
            candidate = Decimal(str(pinned))
            if candidate > 0:
                syp_per_usd = candidate
        except Exception:
            syp_per_usd = None
    if syp_per_usd is None:
        rate_raw = await settings_service.get_dollar_rate()
        syp_per_usd = Decimal(str(rate_raw)) / Decimal("100")
    if syp_per_usd <= 0:
        logger.error("TSA: dollar_rate غير صالح (%s) — تحويل يدوي", syp_per_usd)
        return None, None
    usd_cents = int((amount_syp * Decimal("100") / syp_per_usd).quantize(
        Decimal("1"), rounding=ROUND_HALF_UP))
    return usd_cents, str(syp_per_usd)
