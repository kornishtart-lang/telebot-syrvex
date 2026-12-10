"""services/tsa_parse.py — أدوات تحليل ردود TSA الحية [V15-SPLIT].

فُصلت من ``services/tsa_client.py`` (كان 585 سطراً — فوق حد الـ500 الذي
تضخّم عبر V14/V15 بينما العرف يُبقي ملفات TSA كلها ≤500) بنمط الأرحلة
القائمة (admin_pay_accounts / wallet_history...): **لا أي تغيير سلوكي** —
نفس الشيفرة حرفياً بمكان جديد.

المحتوى:
  * ``TsaTx`` — صف عملية واردة موثَّقة (D12/D18).
  * ``to_decimal`` — D18: Decimal(str(value)) مهما كان النوع الظاهري
    (شام أرقام JSON وسيريتيل نصوص — لا float أبداً، القاعدة الذهبية 7).
  * ``parse_ts`` — طابع زمني ISO/حر → datetime UTC أو None.
  * ``envelope_data`` / ``extract_tx_envelope`` / ``tsa_tx_from_row``
    — [V14-LIVE-ENVELOPE] تفكيك غلاف الرد الحي ``{success, data: {...}}``
    (كان القراء يقرأ ``found`` من جذر الرد فتُعدّ كل عملية حقيقية «غير
    موجودة»).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Optional

logger = logging.getLogger(__name__)


def to_decimal(value: Any) -> Decimal:
    """D18 — المبالغ تعود نصوصاً أو أرقاماً حسب المورد: Decimal(str(v))
    حصراً مهما كان النوع الظاهري (لا float أبداً — القاعدة الذهبية 7)."""
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal("0")


def parse_ts(value: Any) -> Optional[datetime]:
    """تحليل طابع زمني من TSA (ISO أو نص حر) → datetime واعي UTC أو None."""
    if not value:
        return None
    try:
        from dateutil import parser as _dp
        dt = _dp.parse(str(value))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


@dataclass(frozen=True)
class TsaTx:
    """عملية واردة موثَّقة من find_tx (D12/D18)."""
    tran_id: str
    amount: Decimal
    currency: str
    datetime_text: str
    from_name: str
    dt: Optional[datetime] = None


def envelope_data(body: dict) -> dict:
    """[V14-LIVE-ENVELOPE] الوثائق الحية (tsa-api.com/api/docs): كل الردود
    ``{success, data: {...}}`` — كل منطق القراءة يبدأ من ``data`` ويسقط
    توافقياً إلى الجذر للأشكال المسطحة القديمة."""
    data = body.get("data") if isinstance(body.get("data"), dict) else {}
    return data


def extract_tx_envelope(body: dict) -> tuple[bool, dict]:
    """[V14-LIVE-ENVELOPE] found + صف العملية من غلاف الرد الحي:

    * ``found``: تحت ``data`` (الشكل الحي) أو الجذر (شكل مسطح توافقي).
    * صف العملية: ``data.transaction`` (الحي) أو الجذر/``data`` مباشرة
      إن حمل tran_id/transaction_no (توافق الاختبارات القائمة).
    لا يُخمَّن أبداً: ``found`` غائب/غير صادق = غير موجودة."""
    data = envelope_data(body)
    raw_found = data.get("found", body.get("found"))
    found = raw_found is True or str(raw_found).lower() == "true"
    trow = (data.get("transaction")
            if isinstance(data.get("transaction"), dict) else None)
    if trow is None:
        flat = data if data else body
        if isinstance(flat, dict) and (flat.get("tran_id")
                                        or flat.get("transaction_no")):
            trow = flat
    return found, (trow if isinstance(trow, dict) else {})


def tsa_tx_from_row(trow: dict, tx_id: str,
                    default_currency: str = "") -> TsaTx:
    """[V14-LIVE-ENVELOPE] خريطة الأسماء الحية المتسامحة (شام/سيريتيل):
    tran_id|transaction_no · datetime|date · from_name|from — الرقم
    الظاهري المختلط يمر Decimal(str(value)) حصراً (D18).

    ``default_currency``: رد سيريتيل الحي **لا يحمل حقل currency أصلاً**
    (سيريتيل كاش ل.س حصراً — توثيق tsa-api.com الحي) — تمرير "SYP" من
    find_syriatel_tx يحول العملة الغائبة إلى ليرة لا إلى «عملة غير
    معروفة» فتسقط دفعة سيريتيل حقيقية في طابور يدوي بلا سبب."""
    dt_text = trow.get("datetime") or trow.get("date")
    return TsaTx(
        tran_id=str(trow.get("tran_id") or trow.get("transaction_no")
                    or tx_id),
        amount=to_decimal(trow.get("amount")),
        currency=str(trow.get("currency") or default_currency or ""),
        datetime_text=str(dt_text or ""),
        from_name=str(trow.get("from_name") or trow.get("from") or ""),
        dt=parse_ts(dt_text),
    )
