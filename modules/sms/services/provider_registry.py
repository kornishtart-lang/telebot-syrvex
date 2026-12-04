"""
modules/sms/services/provider_registry.py
سجل مزودي SMS — نقطة الحقيقة الوحيدة للمزود النشط.
لإضافة مزود جديد مستقبلاً: أنشئ Adapter يرث SmsProviderBase ثم أضفه هنا.
"""
from __future__ import annotations

from typing import Dict, Optional

from modules.sms.services.provider_base import SmsProviderBase
from modules.sms.services.smspool_provider import SmspoolProvider

# ── السجل الداخلي ──────────────────────────────────────────────────────────
_registry: Dict[str, SmsProviderBase] = {
    "smspool": SmspoolProvider(),
    # مستقبلاً — مثال:
    # "smshub": SmshubProvider(),
    # "grizzlysms": GrizzlySmsProvider(),
}

DEFAULT_PROVIDER_ID = "smspool"


# ── واجهة الاستخدام ────────────────────────────────────────────────────────

def get_provider(provider_id: str) -> Optional[SmsProviderBase]:
    """جلب مزود بمعرفه. يُعيد None إذا لم يُسجَّل."""
    return _registry.get(provider_id)


def get_default_provider() -> SmsProviderBase:
    """جلب المزود الافتراضي (SMSPool حالياً)."""
    return _registry[DEFAULT_PROVIDER_ID]


def get_all_providers() -> Dict[str, SmsProviderBase]:
    """
    قائمة بكل المزودين المُسجَّلين.
    مفيد مستقبلاً لعرض أزرار اختيار المزود في لوحة التحكم.
    """
    return dict(_registry)


def register_provider(provider: SmsProviderBase) -> None:
    """
    تسجيل مزود جديد.

    STARTUP-ONLY — يكتب في module-level dict بلا قفل.
    الاستدعاء المتزامن من مسارات hot قد يُسبِّب قراءات غير متسقة.
    استدعِها مرة واحدة في main.py عند بدء التشغيل، أو في conftest.py للاختبارات.
    لا تستدعِها أبداً من الـ handlers أو الـ services أثناء المعالجة الحرارية.
    """
    _registry[provider.provider_id] = provider
