"""services/payments — طبقة مزوّد الدفع المحايدة [V18 / PHASE_2 / O-3 / D-3].

كل كود تشغيلي خارج هذه الحزمة يتعامل مع الواجهة PaymentProvider حصراً
(الواجهة المجمّدة في base.py) — لا يستورد tsa_client أو apisyria_client
مباشرة إطلاقاً (الاستثناء الوحيد: داخل providers/ — حارس ب-3).

الواجهة العامة (تُوسّع في PHASE_3/4):
  * get_payment_provider() — المزوّد النشط (KV ثم env — D-5/D-21).
  * الأنواع الموحدة والأخطاء الموحدة والقدرات (D-4/D-10/D-12).
"""
from services.payments.base import (  # noqa: F401
    AccountBalance,
    LinkedAccount,
    NormalizedIncomingTx,
    NormalizedRechargeResult,
    NormalizedUsdtTx,
    PaymentProvider,
    ProviderCapabilities,
    ProviderStatus,
    RechargeCategory,
    RECHARGE_COMPLETED,
    RECHARGE_FAILED_KNOWN,
    RECHARGE_UNKNOWN,
)
from services.payments.errors import (  # noqa: F401
    ProviderAuthError,
    ProviderBadRequestError,
    ProviderError,
    ProviderForbiddenError,
    ProviderNotFoundError,
    ProviderNotImplementedError,
    ProviderRateLimitedError,
    ProviderTransientError,
    ProviderUnknownStateError,
)
from services.payments.registry import (  # noqa: F401
    KNOWN_UNIMPLEMENTED,
    IMPLEMENTED,
    aclose_payment_provider,
    get_payment_provider,
    get_payment_provider_sync,
    reset_provider_cache,
)
