"""
utils/idempotency.py — منع الخصم المزدوج

 TASK-1.3: رفع DEFAULT_TTL_SECONDS من 60 إلى 180 لاستيعاب
    execute_order مع 3 retries + exponential backoff (يصل إلى 41+ ثانية تحت الحمل).
 TASK-1.8: إدخال IdempotencyError للتمييز بين "عملية قيد
    التنفيذ" (False) و"Redis غير متاح" (استثناء). الفشل الصامت في Redis كان
    يُعطِّل كل المشتريات برسالة مضلِّلة. الآن raise + notify_admins.

يستخدم Redis SETNX لضمان أن callback الدفع
لا يُنفَّذ مرتين حتى لو أعاد Telegram إرسال الـ callback.

الاستخدام في purchase_handlers.py:
    from utils.idempotency import IdempotencyGuard

    guard = IdempotencyGuard(redis_client)
    try:
        if not await guard.acquire(order_id=order.id, user_id=user.id, action="confirm_payment"):
            await callback.answer("⚠️ العملية قيد التنفيذ.", show_alert=True)
            return
    except IdempotencyError as e:
        # Redis down — رفض الشراء + تنبيه أدمن
        logger.critical(f"Redis down: {e}")
        await _notify_admins_critical_failure(...)
        return await callback.answer(_("service_temporary_unavailable"))
"""
import logging
from typing import Optional

logger = logging.getLogger(__name__)

# مدة الاحتجاز الافتراضية بالثواني.
# تم رفع الـ TTL من 180 إلى 600 ثانية.
# السابق (180s) كان يغطي execute_order مع 3 retries + backoff (يصل إلى 41+ ثانية
# تحت الحمل)، لكن العمليات طويلة الأمد (مثلاً bulk migration، أو انقطاع مزود
# ممتد مع retries) قد تتجاوز 180s — فينتهي الـ guard ويسمح بإعادة المحاولة
# أثناء العملية الأصلية. 600s (10 دقائق) توازن أفضل بين الحماية واستهلاك
# Redis memory.
# ملاحظة: guard.release() يُحرِّر فوراً عند الفشل، وguard.extend() الجديد
# (VULN-13.6) يُتيح تمديد الـ TTL للعمليات التي تتجاوز 600s.
DEFAULT_TTL_SECONDS = 600


class IdempotencyError(Exception):
    """ يُرفع عندما يكون Redis غير متاح أو يُرجع خطأ.

    يُميِّز هذا الاستثناء عن الحالة الطبيعية "العملية قيد التنفيذ" (التي
    تُرجع False من acquire). المُستدعي يجب أن يعامل هذا الاستثناء بشكل
    مختلف: رفض العملية + تنبيه الأدمن + رسالة "خدمة غير متاحة مؤقتاً"
    للمستخدم بدلاً من رسالة "العملية قيد التنفيذ" المضلِّلة.

    الأسباب المحتملة:
      - redis_client is None (init_idempotency_guard لم يُستدعَ).
      - Redis يرفض الاتصال (network down / Redis crashed).
      - Redis مهلة (timeout) أثناء SET.
      - أي استثناء آخر من redis-py.
    """
    pass


class IdempotencyGuard:
    """
    حارس الـ Idempotency باستخدام Redis SETNX.
    كل عملية تحصل على مفتاح فريد مبني من order_id + user_id + action.

     التغيير السلوكي: acquire() لم يعد يُرجع False عند فشل Redis.
    الآن يرفع IdempotencyError. هذا يمنع الرسالة المضلِّلة "العملية قيد
    التنفيذ" عندما Redis فعلاً معطّل. False يُرجع فقط عندما تكون العملية
    فعلاً قيد التنفيذ (Redis سليم + key موجود).
    """

    def __init__(self, redis_client, ttl: int = DEFAULT_TTL_SECONDS):
        self._redis = redis_client
        self._ttl = ttl

    def _build_key(self, order_id: int, user_id: int, action: str) -> str:
        return f"idempotency:{action}:{user_id}:{order_id}"

    async def acquire(self, order_id: int, user_id: int, action: str) -> bool:
        """
        يحاول الحصول على القفل.

        يُعيد True إذا نجح (العملية لم تُنفَّذ من قبل).
        يُعيد False إذا كانت العملية قيد التنفيذ أو نُفِّذت مسبقاً (Redis سليم).

         يرفع IdempotencyError إذا كان Redis غير متاح أو فشل.
        هذا التمييز ضروري لمنع تعطيل كل المشتريات عند انقطاع Redis.
        """
        # Fail-CLOSED مع استثناء صريح بدل False صامت.
        if self._redis is None:
            logger.critical(
                "IdempotencyGuard: Redis غير مهيَّأ — رفع IdempotencyError. "
                f"action={action}, user_id={user_id}"
            )
            raise IdempotencyError(
                f"Redis client not initialized (action={action}, user_id={user_id})"
            )

        key = self._build_key(order_id, user_id, action)
        try:
            # SET key 1 NX EX ttl — يضع المفتاح فقط إذا لم يكن موجوداً
            result = await self._redis.set(key, "1", nx=True, ex=self._ttl)
            return result is not None  # None = المفتاح موجود مسبقاً (in-progress)
        except Exception as exc:
            # خطأ Redis = IdempotencyError، ليس False.
            # الفرق: False يعني "العملية قيد التنفيذ" (طبيعي)،
            # IdempotencyError يعني "البنية التحتية معطّلة" (حرج).
            logger.critical(
                f"IdempotencyGuard.acquire Redis error: {exc}. "
                f"Raising IdempotencyError (action={action}, user_id={user_id})"
            )
            raise IdempotencyError(f"Redis error during acquire: {exc}") from exc

    async def release(self, order_id: int, user_id: int, action: str) -> None:
        """
        يُحرر القفل يدوياً (اختياري — يُستخدم إذا فشلت العملية ونريد السماح بإعادة المحاولة).

         لم يعد يُستدعى عند نجاح العملية.
        يُستدعى فقط عند الفشل (كي يستطيع المستخدم المحاولة ثانية) أو عند
        استثناء غير متوقع في الـ handler.

        ملاحظة: لا يرفع IdempotencyError — تحرير القفل فشلٌ غير حرج (سينتهي
        بالـ TTL تلقائياً). نسجِّل الخطأ فقط.
        """
        if self._redis is None:
            return
        key = self._build_key(order_id, user_id, action)
        try:
            await self._redis.delete(key)
        except Exception as exc:
            logger.error(f"IdempotencyGuard.release error: {exc}")

    async def extend(
        self,
        order_id: int,
        user_id: int,
        action: str,
        additional_ttl: int = 300,
    ) -> bool:
        """تمديد TTL لـ guard موجود.

        مفيد للعمليات طويلة الأمد التي قد تتجاوز الـ TTL الافتراضي (600s).
        الـ guard key يجب أن يكون موجوداً (تم الحصول عليه عبر acquire).

        Args:
            order_id, user_id, action: نفس معاملات acquire().
            additional_ttl: ثوانٍ لإضافتها إلى الـ TTL الحالي (default 300 = 5 دقائق).
            لو الـ TTL الحالي مثلاً 120s، بعد extend يصبح 420s (ليس إضافة تراكمية
            بل استبدال للـ TTL كاملاً بـ additional_ttl — هذا سلوك Redis EXPIRE).

        Returns:
            True إذا تم التمديد، False إذا الـ guard غير موجود (انتهى أو لم يُحصل عليه).

        ملاحظة: لا يرفع IdempotencyError — فشل التمديد غير حرج (الـ guard سينتهي
        بالـ TTL الأصلي). نسجِّل التحذير فقط.
        """
        if self._redis is None:
            return False
        key = self._build_key(order_id, user_id, action)
        try:
            # EXPIRE يُرجع True لو الـ key موجود، False لو غير موجود.
            extended = await self._redis.expire(key, additional_ttl)
            if extended:
                logger.debug(
                    f"Extended guard {key} by {additional_ttl}s"
                )
            return bool(extended)
        except Exception as exc:
            logger.warning(f"[MODULE] Failed to extend guard {key}: {exc}")
            return False


# Instance عالمي — يُهيَّأ من main() بعد إنشاء redis_client
_guard_instance: Optional[IdempotencyGuard] = None


def init_idempotency_guard(redis_client, ttl: int = DEFAULT_TTL_SECONDS) -> IdempotencyGuard:
    """يُستدعى من main() لتهيئة الـ guard العالمي.

    الـ ttl الافتراضي أصبح 600 ثانية (انظر DEFAULT_TTL_SECONDS).
    """
    global _guard_instance
    _guard_instance = IdempotencyGuard(redis_client, ttl)
    return _guard_instance


def get_idempotency_guard() -> Optional[IdempotencyGuard]:
    """جلب الـ instance العالمي.

     يُرجع None إذا لم يُهيَّأ. المُستدعي مسؤول عن الفشل المغلق
    (fail-closed) عند غياب الـ guard.
    """
    return _guard_instance


def get_idempotency_redis():
    """Return the shared Redis client used by the IdempotencyGuard.

    Why this accessor exists:
      The per-user purchase lock (Phase 12) needs a Redis client. The codebase
      convention (per E12 analysis) is to REUSE the shared singleton created in
      main.py — NOT to call ``redis.asyncio.from_url(REDIS_URL)`` per request.
      This accessor exposes that shared client to handlers that need short-lived
      ad-hoc locks without breaking IdempotencyGuard encapsulation.

    Returns:
        The redis.asyncio.Redis client, or ``None`` if the guard was never
        initialized (caller must fail-open or fail-closed as appropriate).
    """
    if _guard_instance is None:
        return None
    return _guard_instance._redis
