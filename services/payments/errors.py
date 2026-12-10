"""services/payments/errors.py — شجرة الأخطاء الموحدة للمزوّدين
[V18 / PHASE_2 / D-12 / D-16 / D-18 / D-21].

تُبنى فوق ``services/tsa_errors.py`` القائمة **بتغليف لا بإعادة تسمية
فورية** (تصحيح PHASE_2/3 في الخطة): كل صنف Provider يرث نظيره Tsa — فأي
``except TsaAuthError`` قائم في الكود (recharge_service وtsa_jobs
والاختبارات) يستمر بإمساك الأخطاء الجديدة كما هي، وأي كود محايد جديد
يمسك ``ProviderError``. tsa_errors.py لا يُحذف ولا يُنقل إلا بعد إعادة
توجيه آخر مستورد مباشر له (يتدرج في PHASE_4/PHASE_6).

المصفوفة (§4.8 → D-12 — الحكم على كود HTTP):
  400 → ProviderBadRequestError  (فشل معلوم)
  401 → ProviderAuthError        (فشل معلوم)
  403 → ProviderForbiddenError   (فشل معلوم)
  404 → ProviderNotFoundError    (فشل معلوم)
  405 → ProviderBadRequestError  (فشل معلوم)
  429 → ProviderRateLimitedError (فشل معلوم — يحمل retry_after حرفياً)
  500/502/503/مهلة → ProviderTransientError     (حالة مجهولة)
  انقطاع بلا رد    → ProviderUnknownStateError  (حالة مجهولة)

الخاصيتان الحاسمتان (D-12) على كل صنف:
  * ``known_failure``: True للفشل المعلوم (الطلب رُفض قطعياً → FAILED +
    استرداد آمن للشحن) · False للحالة المجهولة (PROCESSING + تنبيه أدمن
    ولا استرداد تلقائي — الطلب ربما نُفِّذ فعلاً).
  * ``retry_safe``: هل إعادة إرسال نفس النداء آلية لا يمكن أن تُنفِّذ
    مرتين (للقراءات والفشل المعلوم الصريح).

كل الاستثناءات تحمل رسالة منقّاة عبر redact_sensitive — لا مفاتيح ولا
PIN ولا أرقام عملاء في السجلات أبداً (الخط الأحمر 5 — عرف tsa_errors).
"""
from __future__ import annotations

from typing import Any, Optional

from services.tsa_errors import (
    TsaAuthError,
    TsaError,
    TsaForbiddenError,
    TsaNotFoundError,
    TsaPermanentError,
    TsaRateLimitedError,
    TsaTransientError,
    TsaUpstreamError,
)
from utils.log_redaction import redact_sensitive


class ProviderError(Exception):
    """الجذر المشترك لكل أخطاء المزوّدين (D-12: known_failure/retry_safe)."""

    known_failure: bool = False
    retry_safe: bool = False

    def __init__(self, message: str, *, status_code: Optional[int] = None,
                 raw: Any = None) -> None:
        super().__init__(redact_sensitive(message))
        self.status_code = status_code
        self.raw = raw


# ── الفشل المعلوم (استرداد آمن — D-12) ─────────────────────────────────────

class ProviderBadRequestError(ProviderError, TsaPermanentError):
    """400/405 — طلب غير صالح/طريقة غير مدعومة: دائم ومعلوم."""

    known_failure = True
    retry_safe = True


class ProviderAuthError(ProviderError, TsaAuthError):
    """401 — مفتاح X-Api-Key غير صالح/منتهٍ (فشل معلوم)."""

    known_failure = True
    retry_safe = False


class ProviderForbiddenError(ProviderError, TsaForbiddenError):
    """403 — غير مسموح (حساب/مفتاح غير مفعّل — فشل معلوم)."""

    known_failure = True
    retry_safe = False


class ProviderNotFoundError(ProviderError, TsaNotFoundError):
    """404 — المورد/الحساب غير موجود (فشل معلوم).

    تُستعمل أيضاً لرفض نداء قدرة لا يملكها المزوّد (find_usdt_tx على TSA
    — قدرة فارغة D-10): صريح لا صامت.
    """

    known_failure = True
    retry_safe = False


class ProviderRateLimitedError(ProviderError, TsaRateLimitedError):
    """429 — حد المعدل: فشل معلوم يحمل retry_after من الرد/الترويسة
    حرفياً (F-3/D-16: احترام Retry-After آلية محايدة في envelope.py)."""

    known_failure = True
    retry_safe = True

    def __init__(self, message: str, *, retry_after: int = 0,
                 status_code: Optional[int] = None, raw: Any = None) -> None:
        TsaRateLimitedError.__init__(self, message, retry_after=retry_after,
                                     status_code=status_code, raw=raw)


# ── الحالة المجهولة (لا استرداد تلقائي — D-12) ─────────────────────────────

class ProviderTransientError(ProviderError, TsaTransientError):
    """500/502/503/مهلة — فشل عابر **حالة مجهولة** للعمليات المالية:
    الطلب ربما نُفِّذ لدى المزوّد → لا استرداد تلقائي (قرار يدوي عبر
    إعادة تحقق بنفس idempotency_key — D-11)."""

    known_failure = False
    retry_safe = False


class ProviderUnknownStateError(ProviderError):
    """انقطاع بلا رد أصلاً (خطأ شبكة قبل أي استجابة) — حالة مجهولة صرفة:
    لا فشلاً مؤكداً ولا نجاحاً → PROCESSING + تنبيه أدمن (E5/M-1)."""

    known_failure = False
    retry_safe = False


# ── سقالة غير المنفَّذ (D-21) ───────────────────────────────────────────────

class ProviderNotImplementedError(ProviderError, NotImplementedError):
    """نداء على مزوّد معروف لكنه **غير منفَّذ** (apisyria في V18 — السقالة
    ترفعه من كل دالة). ليس فشل مزوّد ولا حالة مجهولة: حالة برمجية صريحة
    تدل على استدعاء مسار مهيأ بلا تنفيذ."""


# ── المترجم: خطأ TSA → نظيره الموحد (يستعمله غلاف providers/tsa.py) ────────

_TSA_TO_PROVIDER: tuple[tuple[type, type], ...] = (
    (TsaAuthError, ProviderAuthError),
    (TsaForbiddenError, ProviderForbiddenError),
    (TsaNotFoundError, ProviderNotFoundError),
    (TsaRateLimitedError, ProviderRateLimitedError),
    (TsaUpstreamError, ProviderTransientError),
    (TsaTransientError, ProviderTransientError),
    (TsaPermanentError, ProviderBadRequestError),
)


def to_provider_error(exc: TsaError) -> ProviderError:
    """ترجمة خطأ TSA القائم إلى نظيره الموحد بلا فقد معلومات.

    النظير يرث صنف TSA الأصلي (تغليف) فيبقى كل ``except Tsa*Error`` قائم
    صحيحاً — والكود المحايد الجديد يمسك ProviderError. الأصناف غير
    الممثلة تُغلَّف في ProviderError الجذر بلا تغيير دلالة.
    """
    message = str(exc)
    status = getattr(exc, "status_code", None)
    raw = getattr(exc, "raw", None)
    for tsa_cls, prov_cls in _TSA_TO_PROVIDER:
        if isinstance(exc, tsa_cls) and not isinstance(exc, prov_cls):
            if prov_cls is ProviderRateLimitedError:
                return ProviderRateLimitedError(
                    message,
                    retry_after=int(getattr(exc, "retry_after", 0) or 0),
                    status_code=status, raw=raw)
            return prov_cls(message, status_code=status, raw=raw)
    return exc if isinstance(exc, ProviderError) else ProviderError(
        message, status_code=status, raw=raw)


# ── تصنيف كود HTTP الموحد (يستعمله envelope.py ويوم تفعيل apisyria) ────────

KNOWN_FAILURE_STATUS = frozenset({400, 401, 403, 404, 405, 429})
UNKNOWN_STATE_STATUS = frozenset({500, 502, 503})


def error_for_status(status_code: int, message: str, *,
                     retry_after: int = 0,
                     raw: Any = None) -> ProviderError:
    """بناء الخطأ الموحد من كود HTTP حرفياً وفق خريطة §4.8 → D-12."""
    if status_code == 429:
        return ProviderRateLimitedError(
            message, retry_after=retry_after, status_code=status_code, raw=raw)
    if status_code in (400, 405):
        return ProviderBadRequestError(
            message, status_code=status_code, raw=raw)
    if status_code == 401:
        return ProviderAuthError(message, status_code=status_code, raw=raw)
    if status_code == 403:
        return ProviderForbiddenError(message, status_code=status_code, raw=raw)
    if status_code == 404:
        return ProviderNotFoundError(message, status_code=status_code, raw=raw)
    if status_code in UNKNOWN_STATE_STATUS or status_code >= 500:
        return ProviderTransientError(
            message, status_code=status_code, raw=raw)
    return ProviderError(message, status_code=status_code, raw=raw)


__all__ = [
    "ProviderError",
    "ProviderBadRequestError",
    "ProviderAuthError",
    "ProviderForbiddenError",
    "ProviderNotFoundError",
    "ProviderRateLimitedError",
    "ProviderTransientError",
    "ProviderUnknownStateError",
    "ProviderNotImplementedError",
    "to_provider_error",
    "error_for_status",
    "KNOWN_FAILURE_STATUS",
    "UNKNOWN_STATE_STATUS",
]
