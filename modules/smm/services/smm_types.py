"""smm_types — أنواع بيانات SMM (dataclasses + enums).

[PHASE_14] ميزة «خدمات السوشيال ميديا» — تُبنى من الصفر (لا مصدر نقل).
النمط حرفياً بنية modules/sms/services/sms_types.py لكن بحقول SMM
(خطة PHASE_14 §3.3-د): SmmOrderSummary بمنطقة عرض آمنة خارج الجلسة
(منع DetachedInstanceError) + PurchaseStatus/PurchaseResult بنفس الأصل.

لا منطق مالي هنا — المعادلات الثلاث موحَّدة في smm_service.py (§3.3-أ).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Optional


# ── SmmOrderSummary — نسخة آمنة لا تحتاج session مفتوحة ─────────────────────

@dataclass
class SmmOrderSummary:
    """
    نسخة آمنة من SmmOrder للعرض — لا تحتاج session مفتوحة.
    جميع البيانات مُحوَّلة لأنواع Python أساسية قبل إغلاق الجلسة.
    يمنع DetachedInstanceError بالكامل (نمط SmsOrderSummary).

    الحقل المحسوب ``delivered`` = quantity − (remains or 0) — المُسلَّم فعلياً.
    """
    id:                 int
    provider_id:        Optional[str]
    service_name:       str
    service_category:    Optional[str]
    link:               str
    quantity:           int
    price_cents:         int
    cost_cents:          int
    refunded_cents:     int
    status:             str
    start_count:        Optional[int]
    remains:            Optional[int]
    provider_order_id:  Optional[str]
    refill_count:       int
    last_refill_at:     Optional[datetime]
    created_at:         datetime
    completed_at:       Optional[datetime] = None
    # [NAV-CAT v3.0 / المرحلة 1 — P-56] قدرتا الخدمة المجمّدتان وقت الشراء
    # (عمودا الترحيل 0012 — بيانات عرض فقط، لا منطق مالي): القيمة الافتراضية
    # False تحفظ التوافق الخلفي للطلبات الأقدم من الترحيل ولأي استدعاء موضعي
    # قائم. تُستهلك في بناء أزرار بطاقة الطلب (تعبئة/إلغاء مشروطان بالقدرة).
    service_refill:     bool = False
    service_cancel:     bool = False

    @property
    def delivered(self) -> int:
        """المُسلَّم فعلياً = quantity − (remains or 0)."""
        return self.quantity - (self.remains or 0)


# ── نتيجة العملية ────────────────────────────────────────────────────────────

class PurchaseStatus(Enum):
    SUCCESS                       = "success"
    INSUFFICIENT_USER_BALANCE     = "insufficient_user_balance"
    INSUFFICIENT_PROVIDER_BALANCE = "insufficient_provider_balance"
    PROVIDER_ERROR                = "provider_error"
    DB_ERROR                      = "db_error"


@dataclass
class PurchaseResult:
    status:           PurchaseStatus
    order_id:         Optional[int] = None
    error_i18n_key:   Optional[str] = None
    extra:            dict          = field(default_factory=dict)
    # فشل غامض بعد الخصم (timeout بعد add — OD-4): المستخدم استُرد كاملاً
    # لكن الطلب قد يكون أُنشئ فعلاً لدى المزوّد → تنبيه أدمن حرج من المعالج.
    ambiguous_failure: bool         = False


# ── SmmServiceInfo — بطاقة خدمة موحَّدة عبر المزودين ─────────────────────────

@dataclass
class SmmServiceInfo:
    """
    بطاقة خدمة SMM مُطبَّعة من كائن v2 الخام — التحويل الصارم يحدث في
    الـ Adapter (rate نص → Decimal، min/max نص → int، refill/cancel/dripfeed
    → bool). أي حقل تالف = استثناء صريح، لا stub كاذب (§3.2-Adapter).
    """
    service_id:     str
    name:           str
    category:       Optional[str]
    rate:           Decimal          # سعر 1000 وحدة بالدولار
    min_quantity:   int
    max_quantity:   int
    refill:         bool
    cancel:         bool
    dripfeed:       bool


__all__ = [
    "SmmOrderSummary",
    "PurchaseStatus",
    "PurchaseResult",
    "SmmServiceInfo",
]
