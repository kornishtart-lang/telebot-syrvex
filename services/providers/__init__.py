"""
services/providers/ — الطبقة الموحدة للمزودين [PHASE_9 / T1].

الواجهة العامة الكاملة (مجمّدة في STATE.md §4). أي استيراد يحتاجه الجزء 2
يأتي من هنا حصراً — لا من الوحدات الداخلية مباشرة.
"""
from services.providers.base import (
    BaseProvider,
    PlayerCheckResult,
    ProviderOrderResult,
)
from services.providers.exceptions import (
    ProviderAuthError,
    ProviderError,
    ProviderForbiddenError,
    ProviderGoneError,
    ProviderPermanentError,
    ProviderRateLimited,
    ProviderTransientError,
)
from services.providers.aluu import (
    DEFAULT_ALUU_LOW_BALANCE_THRESHOLD_USD,
    DEFAULT_ALUU_MARGIN_PERCENT,
    SETTINGS_KEY_ALUU_API_KEY,
    SETTINGS_KEY_ALUU_DEFAULT_MARGIN_PERCENT,
    SETTINGS_KEY_ALUU_LOW_BALANCE_THRESHOLD_USD,
    SETTINGS_KEY_ALUU_SECRET_KEY,
    AluuProvider,
)
from services.providers.registry import (
    get_all_providers,
    get_default_provider,
    get_provider,
)

__all__ = [
    # العقد
    "BaseProvider",
    "PlayerCheckResult",
    "ProviderOrderResult",
    # شجرة الاستثناءات
    "ProviderError",
    "ProviderPermanentError",
    "ProviderAuthError",
    "ProviderForbiddenError",
    "ProviderGoneError",
    "ProviderRateLimited",
    "ProviderTransientError",
    # المزود الأول
    "AluuProvider",
    "SETTINGS_KEY_ALUU_API_KEY",
    "SETTINGS_KEY_ALUU_SECRET_KEY",
    "SETTINGS_KEY_ALUU_DEFAULT_MARGIN_PERCENT",
    "SETTINGS_KEY_ALUU_LOW_BALANCE_THRESHOLD_USD",
    "DEFAULT_ALUU_MARGIN_PERCENT",
    "DEFAULT_ALUU_LOW_BALANCE_THRESHOLD_USD",
    # السجل
    "get_provider",
    "get_default_provider",
    "get_all_providers",
]
