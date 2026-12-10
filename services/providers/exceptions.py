"""
services/providers/exceptions.py — شجرة أخطاء المزودين الموحدة [PHASE_9 / T1].

كل فشل مزود خارجي يمر من هنا — المستدعي (رحلة الشراء والمراقب الدوري في
الجزء 2) يلتقط هذه الأصناف ليميز فشل المزود عن فشل المتجر الداخلي، ويقرر
مساره (استرجاع / تنبيه أدمن / إعادة محاولة / إيقاف الاستعلام) وفق الدلالة
الموثقة لكل صنف أدناه — لا وفق رسالة النص.

المصفوفة (المواصفة §6 + الخطة T1) — أي تعارض يُحسم لصالح المواصفة:

    HTTP / الحالة         الاستثناء                   دلالة المستدعي
    400 / 402 / 404       ProviderPermanentError      لا إعادة محاولة — مسار الاسترجاع
    401                   ProviderAuthError           تنبيه SUPER_ADMIN فوري + إيقاف الطلبات الآلية
    403 (IP_NOT_ALLOWED/  ProviderForbiddenError      تسجيل ip/code كما أعادهما المزود
          IP_WHITELIST_REQUIRED/حصة)                             + تنبيه أدمن
    409                   ليس خطأ إطلاقاً — يُعاد ProviderOrderResult من جسم الطلب
                                                     الموجود (مزامنة الطلب القائم) —
                                                     يعالجه AluuProvider.create_order
                                                     مباشرة ولا يمثل هذا الصنف
    410                   ProviderGoneError           إيقاف استعلام هذا المعرف نهائياً
    429                   ProviderRateLimited         تراجع أسّي (exponential backoff)
    5xx / مهلة شبكة       ProviderTransientError      آمن لإعادة المحاولة بنفس
                                                     partner_orderid (مقدس — لا شحن مزدوج)

لا تُبتكر استثناءات جديدة خارج هذه الشجرة — أي حاجة جديدة تُناقش في الجزء
اللاحق وتُوثق في STATE.md §5 (الواجهات المثبتة §4 تُجمَّد بأسمائها).
"""
from __future__ import annotations

from typing import Any


class ProviderError(Exception):
    """جذر شجرة أخطاء المزودين — كل أخطاء المزود ترث منه حصراً.

    Attributes:
        provider_id: معرف المزود ("aluu" ...) — للتقارير والتنبيهات.
        status_code: رمز HTTP الذي سبّب الخطأ (إن وجد).
        code: رمز خطأ المزود من جسم الرد إن وجد (مثل IP_NOT_ALLOWED).
        ip: الـIP كما أعاده المزود (حالة 403 تحديداً — يساعد ضبط القائمة البيضاء).
        raw: الجسم الخام (dict إن تحلل، وإلا نص مقنّى) — للتحقيق فقط، لا يُعرض
            للمستخدم النهائي ولا يدخل السجلات إلا عبر redact_sensitive.
    """

    def __init__(
        self,
        message: str,
        *,
        provider_id: str = "",
        status_code: int | None = None,
        code: str | None = None,
        ip: str | None = None,
        raw: Any = None,
    ) -> None:
        super().__init__(message)
        self.provider_id = provider_id
        self.status_code = status_code
        self.code = code
        self.ip = ip
        self.raw = raw


class ProviderPermanentError(ProviderError):
    """400 / 402 / 404 — فشل نهائي: لا إعادة محاولة، المسار هو الاسترجاع.

    400: حقل غير صالح / لاعب غير صالح (غير مسار فحص mlbb) / رابط webhook غير آمن /
         رصيد ALU منخفض. 402: رصيد محفظة ALU غير كافٍ. 404: منتج/طلب/لاعب غير موجود.
    """


class ProviderAuthError(ProviderError):
    """401 — مفتاح API غير صالح/مفقود أو توقيع مرفوض: تنبيه SUPER_ADMIN فوري
    وإيقاف الطلبات الآلية حتى التدخل. يُستخدم أيضاً محلياً عند غياب المفتاح/
    السر كلياً (لا DB ولا env) أو عند تعذر التوقيع في وضع IP-free."""


class ProviderForbiddenError(ProviderError):
    """403 — IP_NOT_ALLOWED / IP_WHITELIST_REQUIRED / بلوغ الحصة اليومية:
    يُسجل ip وcode كما أعادهما المزود + تنبيه أدمن (الحقول على الاستثناء)."""


class ProviderGoneError(ProviderError):
    """410 — المعرف غير قابل للاستعلام نهائياً: أوقف استعلام هذا المعرف فوراً
    (درس المواصفة §2.5: 404 المتكرر ينتهي بـ410 — لا تستمر بالاقتراع)."""


class ProviderRateLimited(ProviderError):
    """429 — تجاوز حد المعدل: تراجع أسّي قبل إعادة المحاولة."""


class ProviderTransientError(ProviderError):
    """5xx أو فشل شبكة/مهلة — آمن لإعادة المحاولة **بنفس partner_orderid**
    (المعرف مقدس: إعادة الإرسال بنفس المعرف لا تسبب شحناً مزدوجاً أبداً —
    409 يعيد الطلب الموجود)."""


__all__ = [
    "ProviderError",
    "ProviderPermanentError",
    "ProviderAuthError",
    "ProviderForbiddenError",
    "ProviderGoneError",
    "ProviderRateLimited",
    "ProviderTransientError",
]
