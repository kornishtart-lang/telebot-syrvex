"""services/recharge_service.py — تنفيذ منتج شحن الرصيد الهاتفي
[PLAN_TSA v2.0 / PHASE_18 — 18-ط / R-2 / E13].

``execute_recharge(user, to_gsm, cents)`` → ``tsa_transfers.mobile_recharge``
(amount = **الكامل المخصوم شاملاً الضريبة والعمولة** — عقد المواصفة §3.3)
→ نجاح: إشعار rech_success بـ bill_code + recharge_amount الحقيقية (المبلغ
المشحون فعلياً) + صف withdrawal_requests(provider='mobile_recharge',
status=COMPLETED, tx_ref=bill_code) **بعد** نجاح الشحن (سجل تدقيق فقط —
الخصم منفَّذ بمعاملة الشراء القائمة كأي منتج) → فشل: استرداد فوري E4
(نمط واحد).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from services.settings_service import settings_service
from services.tsa_errors import TsaError

logger = logging.getLogger(__name__)


@dataclass
class RechargeResult:
    outcome: str                      # COMPLETED | FAILED | NOT_ENABLED
    bill_code: Optional[str] = None
    recharge_amount: Optional[Decimal] = None
    tax: Optional[Decimal] = None
    fee: Optional[Decimal] = None
    detail: Optional[str] = None


async def is_recharge_enabled() -> bool:
    """تفعيل خدمة الشحن (افتراضي false — كل الأعلام تُقرأ false افتراضياً)."""
    val = await settings_service.get_setting("recharge_enabled", "false")
    return str(val).strip().lower() in ("true", "1", "yes")


async def execute_recharge(user, to_gsm: str, cents: int,
                           client=None) -> RechargeResult:
    """[POLICY:fail-closed] تنفيذ الشحن — المبلغ الكامل المخصوم شامل الضريبة
    والعمولة (E13)؛ الرد يوثّق recharge_amount الحقيقية + bill_code."""
    if not await is_recharge_enabled():
        return RechargeResult("NOT_ENABLED")
    from services.tsa_transfers import TsaTransfersClient
    tsa = client or TsaTransfersClient()
    amount = Decimal(int(cents)) / Decimal("100")
    try:
        result = await tsa.mobile_recharge(str(to_gsm), amount)
    except TsaError as exc:
        logger.error("RECHARGE: فشل الشحن لـ %s: %s", to_gsm, exc)
        return RechargeResult("FAILED", detail=str(exc)[:200])
    except Exception as exc:
        logger.error("RECHARGE: فشل غير متوقع: %s", exc)
        return RechargeResult("FAILED", detail=str(exc)[:200])
    if not result.bill_code:
        return RechargeResult("FAILED", detail="no_bill_code")
    # سجل تدقيق واحد (بعد نجاح الشحن حصراً — الخصم منفَّذ بمعاملة الشراء)
    try:
        from database.manager import db_manager
        from database.models import WithdrawalRequest
        async with db_manager.get_session() as session:
            session.add(WithdrawalRequest(
                user_id=int(user.telegram_id), amount_cents=int(cents),
                provider="mobile_recharge", destination=str(to_gsm)[:128],
                tx_ref=str(result.bill_code)[:128], status="COMPLETED"))
            await session.commit()
        await db_manager.add_audit_log(
            admin_id=None, action="WD_EXECUTED", target_type="WITHDRAWAL",
            target_id=str(to_gsm),
            details=f"شحن رصيد هاتفي bill_code={result.bill_code}")
    except Exception as exc:
        logger.error("RECHARGE: فشل توثيق سجل الشحن: %s", exc)
    return RechargeResult(
        "COMPLETED", bill_code=result.bill_code,
        recharge_amount=result.recharge_amount,
        tax=result.tax, fee=result.fee)
