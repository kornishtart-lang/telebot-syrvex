"""sms_types — أنواع بيانات SMS (dataclasses + enums).

تم نقل SmsOrderSummary, PurchaseStatus, PurchaseResult من
`sms_service.py` (509 سطر، تجاوز 8) للحفاظ على قاعدة الـ 500 سطر.
الـ Facade `sms_service.py` يُعيد تصديرها للحفاظ على توافق كل callers.

المنطق منقول حرفياً — لا تغيير.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Optional


# ── SmsOrderSummary — نسخة آمنة لا تحتاج session مفتوحة ─────────────────────

@dataclass
class SmsOrderSummary:
    """
    نسخة آمنة من SmsOrder للعرض — لا تحتاج session مفتوحة.
    جميع البيانات مُحوَّلة لأنواع Python أساسية قبل إغلاق الجلسة.
    يمنع DetachedInstanceError بالكامل.

    إضافة provider_order_id كحقل أولي. نُحافظ على
    smspool_order_id كـ alias للتوافق مع الكود القديم الذي يقرأه.
    """
    id:               int
    service_name:     str
    phone_number:     Optional[str]
    sms_code:         Optional[str]
    status:           str
    price_cents:      int
    created_at:       datetime
    expires_at:       Optional[datetime]
    smspool_order_id: Optional[str]
    is_refunded:      bool
    # معرف الطلب الموحَّد عبر المزودين
    provider_order_id: Optional[str] = None
    provider_id:      Optional[str] = None


# ── نتيجة العملية ────────────────────────────────────────────────────────────

class PurchaseStatus(Enum):
    SUCCESS                      = "success"
    INSUFFICIENT_USER_BALANCE    = "insufficient_user_balance"
    INSUFFICIENT_PROVIDER_BALANCE = "insufficient_provider_balance"
    PROVIDER_ERROR               = "provider_error"
    DB_ERROR                     = "db_error"


@dataclass
class PurchaseResult:
    status:           PurchaseStatus
    order_id:         Optional[int] = None
    phone_number:     Optional[str] = None
    smspool_order_id: Optional[str] = None
    expires_in:       int           = 1200        # ثوان — لعرض العداد في الواجهة
    error_i18n_key:   Optional[str] = None
    extra:            dict          = field(default_factory=dict)
    # معرف الطلب الموحَّد عبر المزودين
    provider_order_id: Optional[str] = None


__all__ = ["SmsOrderSummary", "PurchaseStatus", "PurchaseResult"]
