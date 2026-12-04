"""
services/providers/registry.py — سجل المزودين الديناميكي [PHASE_9 / T1].

يبنى مرة واحدة وقت الاستيراد من متغير البيئة PROVIDERS (قائمة مفصولة
بفواصل، الافتراضي "aluu"). المزود المجهول: تحذير وتجاهل — لا crash أبداً
(إضافة مزود مستقبلي = سطر في _PROVIDER_FACTORIES فقط، بلا تعديل على هذا
المنطق).

الواجهة العامة (مجمّدة — STATE.md §4):
    get_provider(pid) -> BaseProvider | None
    get_default_provider() -> BaseProvider | None
    get_all_providers() -> dict[str, BaseProvider]
"""
from __future__ import annotations

import logging
import os
from typing import Callable

from services.providers.base import BaseProvider
from services.providers.exceptions import ProviderError

logger = logging.getLogger(__name__)

# مصانع المزودين — كل مزود جديد يُسجل هنا فقط (استيراد كسول لتفادي الدوران).
_PROVIDER_FACTORIES: dict[str, Callable[[], BaseProvider]] = {
    "aluu": lambda: _aluu_factory(),
}


def _aluu_factory() -> BaseProvider:
    from services.providers.aluu import AluuProvider

    return AluuProvider()


def _configured_provider_ids() -> list[str]:
    raw = os.getenv("PROVIDERS", "aluu")
    return [pid.strip() for pid in raw.split(",") if pid.strip()]


def _build_registry(provider_ids: list[str]) -> dict[str, BaseProvider]:
    """يبني خريطة {pid: instance} — المجهول يُحذَّر عنه ويُتجاهل (لا crash)."""
    registry: dict[str, BaseProvider] = {}
    for pid in provider_ids:
        factory = _PROVIDER_FACTORIES.get(pid)
        if factory is None:
            logger.warning(
                "مزود مجهول %r في PROVIDERS — تجاهل (المسجلون: %s)",
                pid, ", ".join(sorted(_PROVIDER_FACTORIES)),
            )
            continue
        try:
            registry[pid] = factory()
        except ProviderError as exc:
            # المزود لا يفتح موارد في منشئه (المفاتيح تُحل عند أول استخدام)
            # — هذا الحرس صافٍ فقط: أي فشل بناء لا يُسقط بقية المزودين.
            logger.error("فشل بناء المزود %r: %s", pid, exc)
    return registry


# التسجيل وقت الاستيراد فقط — بلا إعادة بناء لاحقاً (عقد الخطة).
_REGISTRY: dict[str, BaseProvider] = _build_registry(_configured_provider_ids())


def get_provider(provider_id: str) -> BaseProvider | None:
    """المزود المسجل بمعرفه — None إن لم يكن مسجلاً (المستدعي يقرر)."""
    return _REGISTRY.get(provider_id)


def get_default_provider() -> BaseProvider | None:
    """المزود الافتراضي = أول مزود في ترتيب PROVIDERS — None لو القائمة فارغة."""
    for provider in _REGISTRY.values():
        return provider
    return None


def get_all_providers() -> dict[str, BaseProvider]:
    """نسخة من السجل كله {pid: instance}."""
    return dict(_REGISTRY)


__all__ = ["get_provider", "get_default_provider", "get_all_providers"]
