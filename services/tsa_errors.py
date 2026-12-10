"""services/tsa_errors.py — شجرة استثناءات TSA [PLAN_TSA v2.0 / PHASE_15 — 15-ب-1].

نمط services/providers/exceptions.py الحرفي (بدون الدخول في عقد providers
المجمد — D1: هذه شجرة مستقلة لخدمة دفع لا لمزوّد طلبات SMM).

مصفوفة الأخطاء (تأكيد حي — المواصفة §5):
  400 → TsaPermanentError   (طلب غير صالح — دائم)
  401 → TsaAuthError        (مفتاح خاطئ)
  403 → TsaForbiddenError   (حساب موقوف/اشتراك منتهٍ → تنبيه اشتراك CRITICAL)
  404 → TsaNotFoundError    (غير موجود — دائم)
  405 → TsaPermanentError   (فعل غير مسموح للمورد)
  429 → TsaRateLimitedError (يحمل retry_after من الرد حرفياً)
  502/503 → TsaUpstreamError (مزود الدفع معطل — **يغذي القاطع** D10)
  بقية ≥500/مهلة/شبكة → TsaTransientError (فشل عابر)

كل الاستثناءات تحمل رسالة منقّاة عبر redact_sensitive — لا مفاتيح ولا PIN
ولا أرقام عملاء في السجلات أبداً (الخط الأحمر 5).
"""
from __future__ import annotations

from typing import Any, Optional

from utils.log_redaction import redact_sensitive


class TsaError(Exception):
    """الجذر المشترك لكل أخطاء TSA."""

    def __init__(self, message: str, *, status_code: Optional[int] = None,
                 raw: Any = None) -> None:
        super().__init__(redact_sensitive(message))
        self.status_code = status_code
        self.raw = raw


class TsaPermanentError(TsaError):
    """400/404/405 — خطأ دائم: إعادة المحاولة بنفس المدخلات عبث."""


class TsaAuthError(TsaError):
    """401 — مفتاح X-Api-Key غير صالح (أو merchant_api_key على الكريبتو)."""


class TsaForbiddenError(TsaError):
    """403 — حساب موقوف أو اشتراك TSA منتهٍ (تنبيه اشتراك CRITICAL — R-7)."""


class TsaNotFoundError(TsaError):
    """404 — المورد غير موجود (دائم)."""


class TsaRateLimitedError(TsaError):
    """429 — حد المعدل: يحمل retry_after بالثواني حرفياً من الرد (F-3)."""

    def __init__(self, message: str, *, retry_after: int = 0,
                 status_code: Optional[int] = None, raw: Any = None) -> None:
        super().__init__(message, status_code=status_code, raw=raw)
        self.retry_after = max(0, int(retry_after or 0))


class TsaUpstreamError(TsaError):
    """502/503 — مزود الدفع معطل: **يغذّي عدّاد القاطع** (D10)."""


class TsaTransientError(TsaError):
    """بقية ≥500/مهلة/خطأ شبكة — فشل عابر (آمن إعادة المحاولة للقراءات فقط)."""
