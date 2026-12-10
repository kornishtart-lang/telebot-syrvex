"""
modules/smm/services/provider_registry.py
سجل مزودي SMM — نقطة الحقيقة الوحيدة للمزود النشط (سجل مستقل عن سجل
مزودي الألعاب المجمد — الخط الأحمر §2.3).

[PHASE_14] لإضافة لوحة SMM أخرى متوافقة مع v2 مستقبلاً: أنشئ Adapter
يرث SmmProviderBase ثم أضف سطراً هنا — لا شيء آخر يتغير (الخطة §2.2-2).
النمط حرفياً بنية modules/sms/services/provider_registry.py.
"""
from __future__ import annotations

from typing import Dict, Optional

from modules.smm.services.provider_base import SmmProviderBase
from modules.smm.services.smmpro_provider import SmmproProvider

# ── السجل الداخلي ──────────────────────────────────────────────────────────
_registry: Dict[str, SmmProviderBase] = {
    "smmpro": SmmproProvider(),
    # مستقبلاً — أي لوحة SMM متوافقة مع API v2 (تغيير Base URL + مفتاح فقط):
    # "justanotherpanel": JustAnotherPanelProvider(),
}

DEFAULT_PROVIDER_ID = "smmpro"


# ── واجهة الاستخدام ────────────────────────────────────────────────────────

def get_provider(provider_id: str) -> Optional[SmmProviderBase]:
    """جلب مزود بمعرفه. يُعيد None إذا لم يُسجَّل."""
    return _registry.get(provider_id)


def get_default_provider() -> SmmProviderBase:
    """جلب المزود الافتراضي (SMM PRO حالياً)."""
    return _registry[DEFAULT_PROVIDER_ID]


def get_all_providers() -> Dict[str, SmmProviderBase]:
    """قائمة بكل المزودين المُسجَّلين (تكرار المهام والمراقب عليها)."""
    return dict(_registry)


def register_provider(provider: SmmProviderBase) -> None:
    """
    تسجيل مزود جديد.

    STARTUP-ONLY — يكتب في module-level dict بلا قفل.
    الاستدعاء المتزامن من مسارات hot قد يُسبِّب قراءات غير متسقة.
    استدعِها مرة واحدة عند بدء التشغيل، أو في conftest.py للاختبارات.
    لا تستدعِها أبداً من الـ handlers أو الـ services أثناء المعالجة الحرارية.
    """
    _registry[provider.provider_id] = provider
