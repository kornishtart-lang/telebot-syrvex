"""services/payments/registry.py — سجل اختيار المزوّد [V18 / PHASE_2 / D-5 / D-21].

قاعدة الاختيار (D-5): KV ``payment_provider`` (لوحة الأدمن) أولاً ثم env
``PAYMENT_PROVIDER`` — الافتراضي ``tsa``.

Fail-closed بحالتين مميزتين:
  * قيمة **مجهولة تماماً** → ValueError فوري عند الإقلاع (لا صمت إلى
    مزوّد خاطئ ولا تظاهر بالعمل).
  * قيمة **معروفة غير منفَّذة** (apisyria في V18 — D-21) → فشل إقلاع صريح
    برسالة مميزة «apisyria غير منفَّذ بعد — عيّن tsa». لا مخرج صامت لهذه
    الحالة أبداً — الوكيل لا يبنيه والاختبار ج-5 يبرهنه.

إعادة الاستخدام والإبطال: الكائن يُخزَّن مؤقتاً مع مفتاح الاسم المُحلَّل —
نفس الاسم = نفس الكائن (هوية ثابتة للأدوات الحية) · تغيّر الاسم (KV أو
env) = كائن جديد في نفس الجلسة (إبطال فوري — حارس ز-1).
"""
from __future__ import annotations

import logging

from services.payments.base import PaymentProvider

logger = logging.getLogger(__name__)

# الحاكمتان (D-21):
IMPLEMENTED: dict[str, type[PaymentProvider]] = {}
KNOWN_UNIMPLEMENTED: set[str] = {"apisyria"}

DEFAULT_PROVIDER = "tsa"
_KV_KEY = "payment_provider"
_ENV_KEY = "PAYMENT_PROVIDER"


def _resolve_name_sync() -> str:
    """env فقط (متزامن — للاستدعاءات داخل الإقلاع قبل جاهزية DB)."""
    import os
    value = os.getenv(_ENV_KEY, "").strip().lower()
    return value or DEFAULT_PROVIDER


async def _resolve_name() -> str:
    """KV أولاً ثم env (D-5) — قيمة فارغة في KV تسقط إلى env."""
    try:
        from services.settings_service import settings_service
        value = await settings_service.get_setting(_KV_KEY)
        if value is not None and str(value).strip():
            return str(value).strip().lower()
    except Exception as exc:  # DB معطلة أثناء الإقلاع — env يبقى حياً
        logger.warning("payments: تعذّرت قراءة %s من KV — env (%s)",
                       _KV_KEY, exc)
    return _resolve_name_sync()


def _validate_name(name: str) -> None:
    """فحص الاسم قبل البناء — fail-closed مميزاً لكل حالة (D-21)."""
    if name in KNOWN_UNIMPLEMENTED:
        raise RuntimeError(
            f"مزوّد الدفع «{name}» غير منفَّذ بعد — عيّن tsa "
            f"(V18: apisyria سقالة تهيئة فقط — D-21؛ التفعيل عبر runbook "
            f"docs/runbooks/apisyria-activation.md)")
    if name not in IMPLEMENTED:
        raise ValueError(
            f"مزوّد دفع غير معروف: {name!r} — القيم المعروفة: "
            f"{sorted({*IMPLEMENTED, *KNOWN_UNIMPLEMENTED})}")


def _build(name: str) -> PaymentProvider:
    _validate_name(name)
    cls = IMPLEMENTED[name]
    return cls()


# ── الكاش المفرد (إعادة استخدام + إبطال عند تغيّر الاسم) ──────────────────

_cached_name: str | None = None
_cached_provider: PaymentProvider | None = None


async def get_payment_provider() -> PaymentProvider:
    """المزوّد النشط (KV ثم env — D-5) بكائن مفرد يعاد استخدامه.

    أي تغيّر في الاسم المُحلَّل يبني كائناً جديداً في نفس الجلسة (إبطال) —
    حارس ز-1 يبرهن انعكاس ذلك على الجاهزية والأزرار.
    """
    global _cached_name, _cached_provider
    name = await _resolve_name()
    if _cached_provider is not None and _cached_name == name:
        return _cached_provider
    provider = _build(name)
    _cached_name, _cached_provider = name, provider
    logger.info("payments: المزوّد النشط = %s", name)
    return provider


def get_payment_provider_sync() -> PaymentProvider:
    """نسخة الإقلاع المتزامنة (env حصراً — قبل جاهزية DB): تُستعمل من
    main.py عند بدء التشغيل للتأكد fail-closed قبل أي مسار حي (ج-5)."""
    global _cached_name, _cached_provider
    name = _resolve_name_sync()
    if _cached_provider is not None and _cached_name == name:
        return _cached_provider
    provider = _build(name)
    _cached_name, _cached_provider = name, provider
    return provider


def reset_provider_cache() -> None:
    """إبطال يدوي (اختبارات + شاشة تبديل المزوّد المستقبلية)."""
    global _cached_name, _cached_provider
    if _cached_provider is not None:
        try:  # أفضل جهد — إغلاق موارد النقل القديمة
            import asyncio
            asyncio.get_running_loop().create_task(
                _cached_provider.aclose())
        except RuntimeError:
            pass
    _cached_name, _cached_provider = None, None


async def aclose_payment_provider() -> None:
    """إغلاق نظيف عند إيقاف البوت (نمط close_tsa_client القائم)."""
    global _cached_name, _cached_provider
    if _cached_provider is not None:
        await _cached_provider.aclose()
    _cached_name, _cached_provider = None, None


def register_provider(name: str, cls: type[PaymentProvider],
                      *, implemented: bool = True) -> None:
    """تسجيل مزوّد في السجل (يوم التفعيل: apisyria يتحرك من السقالة إلى
    المنفَّذ بسطر واحد — §7 خطوة 2: KNOWN_UNIMPLEMENTED → IMPLEMENTED)."""
    global KNOWN_UNIMPLEMENTED
    if implemented:
        IMPLEMENTED[name] = cls
        KNOWN_UNIMPLEMENTED.discard(name)
    else:
        KNOWN_UNIMPLEMENTED.add(name)
        IMPLEMENTED.pop(name, None)
    reset_provider_cache()


# ── تسجيل المنفَّذين (import متأخر يمنع الدوران: tsa يستورد العملاء) ──────

def _register_builtin() -> None:
    from services.payments.providers.tsa import TSAProvider
    IMPLEMENTED["tsa"] = TSAProvider
    KNOWN_UNIMPLEMENTED.discard("tsa")


_register_builtin()
