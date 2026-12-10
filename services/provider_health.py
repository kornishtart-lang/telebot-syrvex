"""
services/provider_health.py — بوابة صحة المزود قبل الخصم [PHASE_10 / 1-2].

الغرض (خطة التطوير الاحترافية — E-02): لا يجوز خصم رصيد زبون مقابل طلب
سيبقى معلقاً إلى أجل غير مسمى لأن المزود معطّل (401/403/شبكة). الدفاعات
الثلاث المتكاملة:

  1) فحص دوري لرصيد المزود يُخزَّن كاشاً بنافذة ~60 ثانية
     (``health:{provider_id}`` [PHASE_11/MP1 — ADR-0022]) — نداء GET /api/v.1/balance واحد في الدقيقة
     مهما بلغ عدد محاولات الشراء.
  2) بوابة في مسار الشراء (``provider_purchase_gate``) تُستدعى من معالج
     التأكيد **قبل** execute_purchase (أي قبل أي خصم) وتفحص:
       أ. علم إيقاف الإرسال الآلي (401/403 سابقاً — عقد provider_dispatch).
       ب. صحة المزود من الكاش أعلاه (أو فحص حي عند غيابه).
     البوابة تُعرض رسالة توقف مؤقت بدل جمع أموال ستعلق.
  3) التمييز الصارم بين نفاد الحصة اليومية (احتياط كتابي مشروع) والفشل
     التقني (منع البيع نهائياً) يقع في معالج فحص الاسم
     (``purchase_handlers._provider_namecheck_step``) — راجع ``is_quota_error``.

حوكمة CORE-020: نداء HTTP (get_balance) يقع هنا خارج أي جلسة DB مفتوحة —
المستدعي (معالج الشراء) يغلق قراءة المنتج قبل استدعاء البوابة، ثم يفتح
execute_purchase جلسته بعد حسم البوابة.

التدهور الآمن: بلا Redis لا كاش — فحص حي لكل محاولة شراء (سلوك dev/اختبار).
كل دالة هنا لا ترفع أبداً: فشل الكاش = تحذير في السجل.
"""
from __future__ import annotations

import json
import logging
from decimal import Decimal, InvalidOperation
from typing import Optional

from services.providers import ProviderError, get_provider
from services.providers.base import BaseProvider
from services.providers.exceptions import ProviderForbiddenError

logger = logging.getLogger(__name__)

#: [PHASE_11/MP1 — ADR-0022] المفتاح معامَل بالمزود: ``health:{provider_id}``
#: (كان ``aluu:health_cache`` عاماً — مفتاح واحد كان يقرأ صحة مزود لآخر).
#: الكاش عابر (TTL 60 ث) فالمفتاح القديم يُترك ينقضي طبيعياً (سياسة
#: التوافق PH11-1.2) لكنه يُقرأ احتياطاً لمزود aluu حصراً (رحلة مفتاح واحدة).
LEGACY_HEALTH_CACHE_KEY = "aluu:health_cache"
HEALTH_TTL_SECONDS = 60


def health_cache_key(provider_id: str) -> str:
    """مفتاح كاش صحة مزود — قالب ADR-0022: ``{purpose}:{provider_id}``."""
    return f"health:{provider_id}"

#: أسباب منع البوابة (تُعاد للمعالج ليقرر الرسالة — لا تظهر للزبون كنص خام).
REASON_PAUSED = "paused"            # علم إيقاف الإرسال الآلي (401/403 سابقاً)
REASON_NO_PROVIDER = "no_provider"  # المزود غير مسجل في السجل
REASON_UNHEALTHY = "unhealthy"      # فشل فحص الرصيد (401/403/شبكة/5xx)
#: [PHASE_10.P3 / F1 — F-01] الرصيد لا يغطي تكلفة الباقة المشتراة حصراً.
REASON_INSUFFICIENT_BALANCE = "insufficient_balance"

#: [PHASE_11/MP1] المفتاح معامَل بالمزود (قالب ADR-0022 — مطابق حرفياً
#: لمزود aluu فلا هجرة).
BALANCE_INSUFFICIENT_ALERT_TTL = 15 * 60


def balance_insufficient_alert_key(provider_id: str) -> str:
    """مفتاح dedup تنبيه الكفاية — ``{provider_id}:balance_insufficient_alert``."""
    return f"{provider_id}:balance_insufficient_alert"


#: رموز 403 الموثقة التي تعني مشكلة IP تقنية لا نفاد حصة (المواصفة §6).
_IP_FORBIDDEN_CODES = frozenset({"IP_NOT_ALLOWED", "IP_WHITELIST_REQUIRED"})


def is_quota_exhaustion_error(exc: "ProviderError") -> bool:
    """هل خطأ فحص الاسم هو نفاد الحصة اليومية (احتياط كتابي مشروع)؟

    [PHASE_10 / 1-2 — E-02] التمييز الصارم (فشل مغلق):
      * 403 برمز غير فارغ ليس رمز IP = نفاد الحصة (الدلالة الوحيدة
        المشروعة للتأكيد الكتابي المزدوج — قرار 6 معلّق في الفصل الثامن).
      * 401 / 403-IP / 403 بلا رمز / 429 / 5xx / مهلة / دائم = فشل تقني
        ← منع البيع نهائياً بلا خصم (الاحتياط الكتابي كان يسمح سابقاً
        بخصم أموال مقابل طلبات تبقى معلقة إلى الأبد عند أول عطل).
    """
    code = str(getattr(exc, "code", None) or "").strip().upper()
    if not code:
        return False                       # بلا رمز = غير معروف ← تقني (فشل مغلق)
    if code in _IP_FORBIDDEN_CODES or "IP" in code:
        return False                       # مشكلة قائمة/عنوان IP ← تقني
    return isinstance(exc, ProviderForbiddenError)


def _shared_redis():
    """عميل Redis المشترك (نفس عرف watchdog) أو None — تدهور آمن بدونه."""
    try:
        from utils.lifecycle import _g_redis
        return _g_redis
    except Exception:
        return None


async def get_provider_health(
    provider: BaseProvider, redis_client=None,
) -> dict:
    """صحة المزود من الكاش (نافذة 60 ث) أو بفحص رصيد حي.

    تعيد ``{"ok": bool, "balance": Decimal | None, "error": str | None}`` —
    فشل أي نداء (``ProviderError`` من أي صنف: مصادقة/حظر/مهلة/معدل/دائم) =
    ``ok=False``. [PHASE_10.P3 / F1] الرصيد يعاد ``Decimal`` جاهزاً: الكاش
    يخزّن السلسلة (``str(balance)`` — JSON) وتُحلَّل عند القراءة؛ البوابة
    تفحص كفاية الرصيد للباقة المشتراة حصراً — **رصيد لا يغطي التكلفة = منع
    قبل الخصم** (التعليق القديم كان يقر «رصيد صفري يعني 402 عند الإنشاء —
    الاسترجاع الموحد يتكفل به؛ ليس تعليقاً»: قرار F1 نقضه — تلك دورة
    خصم/استرجاع كاملة لكل زبون بدل رسالة توقف مؤقت قبل أي خصم، مع إشعار
    «طلب جديد» مضلل للأدمن — جذر شكوى المالك رقم 5).

    الفشل نفسه يُخزَّن في الكاش أيضاً (نافذة 60 ث) حتى لا تُقصف الواجهة
    بنداءات على مزود معلن تعطله.
    """
    redis = redis_client if redis_client is not None else _shared_redis()
    pid = provider.provider_id
    cache_key = health_cache_key(pid)
    if redis is not None:
        try:
            cached = await redis.get(cache_key)
            if not cached and pid == "aluu":
                # [PHASE_11/MP1] رحلة مفتاح واحدة: المفتاح القديم العام
                # يخص aluu حصراً (سياسة التوافق PH11-1.2 — TTL ينقضي طبيعياً).
                cached = await redis.get(LEGACY_HEALTH_CACHE_KEY)
            if cached:
                parsed = json.loads(cached if isinstance(cached, str)
                                   else cached.decode("utf-8", "replace"))
                if isinstance(parsed, dict) and "ok" in parsed:
                    # [PHASE_10.P3 / F1] حلّ السلسلة المخزنة إلى Decimal جاهز.
                    raw_balance = parsed.get("balance")
                    if raw_balance is None:
                        parsed["balance"] = None
                    else:
                        try:
                            parsed["balance"] = Decimal(str(raw_balance))
                        except (InvalidOperation, ValueError):
                            # سلسلة كاش غير قابلة للتحليل — لا نفترض رصيداً:
                            # البوابة مع required_cost_cents تفشل مغلقة.
                            parsed["balance"] = None
                    return parsed
        except Exception as exc:
            logger.warning(f"[{pid}-HEALTH] قراءة كاش الصحة فشلت (%s) — فحص حي", exc)

    # فحص حي — نداء HTTP خارج أي جلسة DB (CORE-020 — عقد المستدعي).
    try:
        balance = await provider.get_balance()
        # القيمة المعادة Decimal جاهزة؛ الكاش يحمل السلسلة (نص V1 حرفياً).
        health = {"ok": True, "balance": balance, "error": None}
        cache_payload = {"ok": True, "balance": str(balance), "error": None}
    except ProviderError as exc:
        health = {"ok": False, "balance": None,
                  "error": exc.__class__.__name__}
        cache_payload = health
    except Exception as exc:  # مزود كعب بلا get_balance أو خطأ غير متوقع
        health = {"ok": False, "balance": None, "error": "unexpected"}
        cache_payload = health
        logger.warning(f"[{pid}-HEALTH] فحص الرصيد رفع خطأ غير متوقع (%s)", exc)

    if redis is not None:
        try:
            await redis.set(
                cache_key, json.dumps(cache_payload, ensure_ascii=False),
                ex=HEALTH_TTL_SECONDS)
        except Exception as exc:
            logger.warning(f"[{pid}-HEALTH] كتابة كاش الصحة فشلت (%s)", exc)
    return health


async def invalidate_provider_health(
    provider_id: Optional[str] = None, redis_client=None,
) -> None:
    """محو كاش الصحة — تستدعيه لوحة الأدمن بعد تدوير المفاتيح أو رفع الإيقاف
    حتى تستأنف المبيعات فوراً بدل انتظار انقضاء النافذة."""
    redis = redis_client if redis_client is not None else _shared_redis()
    if redis is None:
        return
    # [PHASE_11/MP1 — ADR-0022] None = كل المزودين المسجلين + المفتاح
    # القديم العام (توافق خلفي مع المستدعين القدماء بلا وسيط)؛ مزود
    # بعينه = كاشه وحده (إبطال مزود لا يمس غيره).
    if provider_id is None:
        from services.providers import get_all_providers
        targets = [health_cache_key(pid) for pid in get_all_providers()]
        targets.append(LEGACY_HEALTH_CACHE_KEY)
    else:
        targets = [health_cache_key(provider_id)]
        if provider_id == "aluu":
            targets.append(LEGACY_HEALTH_CACHE_KEY)
    try:
        await redis.delete(*targets)
    except Exception as exc:
        # [3.11-COMPAT] القيمة مرفوعة خارج f-string بدل "all" بعلامات
        # مطابقة للخارجية (PEP 701 = 3.12+ فقط؛ صورة python:3.11 تكسر
        # الاستيراد عند الإقلاع فيدخل البوت restart loop).
        pid = provider_id or "all"
        logger.warning(f"[{pid}-HEALTH] محو كاش الصحة فشلت: %s", exc)


async def _alert_insufficient_balance(
    required_usd: Decimal, provider: BaseProvider,
) -> None:
    """[PHASE_10.P3 / F1] تنبيه أدمن مكرَّس عند رفض الكفاية — dedup ربع ساعة.

    عرف ``_alert_admin`` نفسه (تنبيه مكرَّس بمفتاح) بمفتاح Redis
    ``aluu:balance_insufficient_alert`` بنافذة 15 دقيقة — ملاحظة: عند
    البوابة لا يوجد طلب بعد (المنع قبل الخصم وقبل أي إنشاء) فالتنبيه يحمل
    التكلفة المطلوبة؛ حقل ``ORD-id`` في نص الأمر لا قيمة حقيقية له في هذه
    النقطة (توثيق في ملاحظات التنفيذ).
    """
    redis = _shared_redis()
    if redis is not None:
        try:
            was_set = await redis.set(
                balance_insufficient_alert_key(provider.provider_id), "1",
                ex=BALANCE_INSUFFICIENT_ALERT_TTL, nx=True)
            if not was_set:
                return  # نُبِّه داخل نافذة الـ15 دقيقة — لا تكرار.
        except Exception as exc:
            logger.warning(
                f"[{provider.provider_id}-HEALTH] dedup تنبيه الكفاية فشل (%s) — يمر التنبيه", exc)
    from services.notification_admin_alerts import _notify_admins_critical_failure
    try:
        await _notify_admins_critical_failure(
            f"🔴 [{provider.display_name}] رصيد محفظة المزود لا يغطي طلب شراء بتكلفة {required_usd}$ "
            f"— البوابة منعت الخصم قبل إنشاء أي طلب. أوقف بيع باقات المزود "
            f"حتى الشحن.",
            alert_key=f"{provider.provider_id}:balance_insufficient")
    except Exception as exc:  # pragma: no cover — التنبيه لا يكسر البوابة
        logger.error(f"[{provider.provider_id}-HEALTH] فشل تنبيه أدمن الكفاية: %s", exc)


async def provider_purchase_gate(
    provider_code: str, *, provider: Optional[BaseProvider] = None,
    required_cost_cents: Optional[int] = None,
) -> tuple[bool, str]:
    """بوابة الشراء قبل الخصم (عقد معالج التأكيد — خارج أي جلسة DB).

    تعيد ``(True, "")`` للمضي في الشراء، أو ``(False, reason)`` لعرض رسالة
    التوقف المؤقت بدل خصم أموال ستعلق:

      * ``paused``      — علم إيقاف الإرسال الآلي موجود (401/403 سابقاً
                          لدى الفحص أو الإرسال) حتى يرفعه الأدمن.
      * ``no_provider`` — المزود غير مسجل في السجل (فشل إرسال مؤكد).
      * ``unhealthy``  — فشل فحص رصيد المزود (401/403/شبكة/5xx) داخل نافذة
                          الكاش أو بفحص حي.
      * ``insufficient_balance`` — [PHASE_10.P3 / F1 — F-01] المزود صحي
                          تقنياً لكن رصيده لا يغطي ``required_cost_cents``
                          (تكلفة هذه الباقة حصراً): منع قبل الخصم بدل دورة
                          خصم/استرجاع كاملة لكل زبون. ``None`` (الافتراضي)
                          = لا فحص كفاية — توافق خلفي كامل مع كل مستدعٍ قائم.
    """
    from services.provider_dispatch_service import is_auto_dispatch_paused

    # [PHASE_11/MP1 — ADR-0022] الإيقاف منعٌ بمزود هذا المنتج حصراً —
    # عطل مزود واحد لا يوقف بيع البقية.
    if await is_auto_dispatch_paused(provider_code):
        return False, REASON_PAUSED

    if provider is None:
        provider = get_provider(provider_code)
    if provider is None:
        # لا مزود مسجل = فشل إرسال مؤكد لكل طلب — منع الخصم (فشل مغلق).
        logger.error(f"[{provider_code}-HEALTH] بوابة الشراء: المزود %s غير مسجل — منع", provider_code)
        return False, REASON_NO_PROVIDER

    health = await get_provider_health(provider)
    if not health.get("ok"):
        logger.warning(
            f"[{provider_code}-HEALTH] بوابة الشراء: المزود %s غير صحي (%s) — منع الخصم",
            provider_code, health.get("error"))
        return False, REASON_UNHEALTHY

    # [PHASE_10.P3 / F1 — F-01] كفاية الرصيد للباقة المشتراة حصراً: «صحي
    # تقنياً» لا يساوي «قادر على تنفيذ هذه الباقة». رصيد مجهول (كاش تالف)
    # مع تكلفة مطلوبة = منع (فشل مغلق — لا نفترض الكفاية).
    if required_cost_cents is not None:
        balance = health.get("balance")
        required_usd = Decimal(required_cost_cents) / Decimal(100)
        if balance is None or balance < required_usd:
            logger.warning(
                f"[{provider_code}-HEALTH] بوابة الشراء: رصيد المزود (%s) لا يغطي تكلفة "
                "الباقة (%s$) — منع الخصم قبل أي طلب",
                balance if balance is not None else "غير معروف", required_usd)
            await _alert_insufficient_balance(required_usd, provider)
            return False, REASON_INSUFFICIENT_BALANCE
    return True, ""


__all__ = [
    "LEGACY_HEALTH_CACHE_KEY",
    "HEALTH_TTL_SECONDS",
    "health_cache_key",
    "balance_insufficient_alert_key",
    "REASON_PAUSED",
    "REASON_NO_PROVIDER",
    "REASON_UNHEALTHY",
    "REASON_INSUFFICIENT_BALANCE",
    "BALANCE_INSUFFICIENT_ALERT_TTL",
    "get_provider_health",
    "invalidate_provider_health",
    "is_quota_exhaustion_error",
    "provider_purchase_gate",
]
