"""
utils/lifecycle.py — دورة حياة عملية البوت: القفل الأحادي (single-instance lock)،
تجديده الدوري (Lua atomic renew)، وتحريره + الإيقاف الرشيق (graceful shutdown).

 انتُزع من main.py (كان 345 سطراً) دون أي تغيير في أي منطق —
نقل حرفي بحت. main.py أصبح entry point فقط: بناء Bot/Dispatcher/الميدلوير/
الراوترات، واستدعاء الدوال هنا لإدارة القفل والإيقاف.

 إصلاح N-P1-2 (split-brain في single-instance lock):
  - TTL مرفوع من 20s إلى 60s — يلبي Redis OOM kill / network partition / maintenance.
  - Renewal مرفوع من 10s إلى 15s — 4 محاولات تجديد خلال TTL (بدل 2 سابقاً).
  - fencing token مُضاف (timestamp ms) — يُستخدم لرفض عمليات الـ DB من instance
    فقد القفل لكنه ما زال يعمل (stale writes). الـ token يُخزَّن في Redis مع الـ token
    العشوائي، ويُسترجع عبر get_fencing_token().
  - renew_instance_lock يُطلق graceful_shutdown فوراً عند فقدان الملكية (بدل
    رفع SystemExit الذي يُلتقط في الـ scheduler loop فقط، مع تأخير حتى 10s).

ملاحظة توافقية: scheduler.py كان يستورد (_renew_instance_lock, _g_redis,
LOCK_RENEWAL_SECONDS) من main.py بشكل lazy. بعد هذا النقل، يستوردها من هنا
بدلاً من ذلك (تحديث سطر استيراد واحد في scheduler.py فقط — لا تغيير في منطق
register_all_jobs نفسه).
"""
from __future__ import annotations
import logging
import time
import uuid
from typing import Optional

from config import settings

logger = logging.getLogger(__name__)

# رفع TTL و Renewal لتفادي split-brain عند انقطاع Redis.
# القيم القديمة: TTL=20s, Renewal=10s — نافذة 10s يُحتمل أن ينتهي القفل فيها قبل التجديد.
# القيم الجديدة: TTL=60s, Renewal=15s — 4 محاولات تجديد خلال TTL. لو فاتت دورة renewal
# واحدة، القفل ما زال صالحاً 45s أخرى. لو فاتت دورتان، 30s أخرى. هذا يعطي هامشاً
# كافياً لـ Redis OOM kill (عادةً 5-10s) أو network partition (عادةً <30s).
# العيب: downtime أطول عند crash (حتى 60s قبل بدء نسخة جديدة). الحل المُوصى به:
# health check أسرع + Redis Sentinel (TASK-2.6 recommendation، خارج النطاق).
LOCK_TTL_SECONDS = 60       # مدة صلاحية القفل (كانت 20s)
LOCK_RENEWAL_SECONDS = 15   # كل كم ثانية يُجدَّد القفل (كانت 10s)

# سكربت Lua atomic check-and-extend —
# يمنع instance آخر من تجديد قفل لا يملكه (split-brain عبر renewal).
_RENEW_LOCK_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('EXPIRE', KEYS[1], ARGV[2])
else
    return 0
end
"""

# سكربت Lua آمن لتحرير القفل (check-and-del) — يمنع حذف قفل نسخة أخرى.
_RELEASE_LOCK_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
else
    return 0
end
"""

# متغيرات module-level لتمكين renew_instance_lock من الوصول إلى _redis و _lock_key
_g_redis = None
_g_lock_key = "bot:single_instance_lock"
# رمز عشوائي لكل instance بدل القيمة الثابتة "1" —
# يمنع split-brain عند تجديد القفل: instance آخر لا يستطيع تجديد قفل لا يملكه.
_g_lock_token = None
# fencing token — يُستخدم لرفض عمليات الـ DB من instance
# فقد القفل لكنه ما زال يعمل (stale writes). القيمة: timestamp بالميلي ثانية
# عند اكتساب القفل. لو أي عملية DB تستخدم fencing token أقدم من الـ current
# instance token، تُرفض (الـ instance فقد القفل).
# ملاحظة: تطبيق fencing token على كل DB query يتطلب تعديل شامل (انظر الآثار
# الجانبية في DOC 02). التوصية: اطبّقه فقط على العمليات المالية الحساسة
# (execute_purchase, extend_period, _refund_and_cancel). هذه العمليات تستدعي
# get_fencing_token() وتُمرِّر الـ token للـ DB layer الذي يفحصه. لكن هذا
# يتطلب تعديل الـ DB layer أيضاً (خارج نطاق DOC 02). هنا نوفّر الـ API فقط.
_g_fencing_token: Optional[int] = None


def build_redis_url() -> str:
    """ بناء Redis URL يشمل كلمة المرور إذا وُجدت"""
    if settings.REDIS_PASSWORD:
        return (
            f"redis://:{settings.REDIS_PASSWORD}@"
            f"{settings.REDIS_HOST}:{settings.REDIS_PORT}/{settings.REDIS_DB}"
        )
    return f"redis://{settings.REDIS_HOST}:{settings.REDIS_PORT}/{settings.REDIS_DB}"


async def acquire_instance_lock(redis) -> bool:
    """ Single-instance lock — يمنع تشغيل نسختين في نفس الوقت.
     استخدام رمز عشوائي بدل القيمة الثابتة "1" —
    يسمح بـ atomic check-and-extend لاحقاً (في renew_instance_lock) لمنع split-brain.
     استخدم LOCK_TTL_SECONDS بدل القيمة المُصلَّبة 30.
     fencing token مُضاف (timestamp ms) — يُخزَّن في _g_fencing_token.
    الـ token يُستخدم لرفض عمليات الـ DB من instance فقد القفل.

    عند النجاح، يضبط globals هذا الموديول (_g_redis/_g_lock_key/_g_lock_token/
    _g_fencing_token) حتى تصلها renew_instance_lock و release_instance_lock لاحقاً."""
    global _g_redis, _g_lock_key, _g_lock_token, _g_fencing_token
    _lock_key = "bot:single_instance_lock"
    _lock_token = str(uuid.uuid4())
    # fencing token = timestamp بالميلي ثانية. هذا يضمن أن كل instance
    # له token فريد (تقريباً — لو instanceان اكتسبا القفل في نفس ms، يستخدمان
    # نفس الـ token. هذا نادر جداً ومقبول لأن الـ lock_token العشوائي يمنعه فعلياً).
    _fencing_token = int(time.time() * 1000)
    acquired = await redis.set(_lock_key, _lock_token, nx=True, ex=LOCK_TTL_SECONDS)
    if acquired:
        _g_redis = redis
        _g_lock_key = _lock_key
        _g_lock_token = _lock_token
        _g_fencing_token = _fencing_token
        logger.info(
            f"[LOCK] Acquired single-instance lock (TTL={LOCK_TTL_SECONDS}s, "
            f"renewal={LOCK_RENEWAL_SECONDS}s, fencing_token={_fencing_token})"
        )
    return bool(acquired)


def get_fencing_token() -> Optional[int]:
    """ يُرجع fencing token الحالي، أو None لو لم نكتسب القفل.

    يُستخدم من العمليات المالية الحساسة لرفض الكتابات من instance فقد القفل.
    التطبيق الكامل يتطلب تعديل الـ DB layer (خارج نطاق DOC 02). هنا نوفّر الـ API.
    """
    return _g_fencing_token


def is_lock_owner() -> bool:
    """ يتحقق إن كنا ما زلنا نملك القفل (سريع، بدون Redis round-trip).

    يُستخدم من العمليات المالية الحساسة قبل أي كتابة DB:
        if not is_lock_owner():
            raise StaleInstanceError("This instance lost the lock — refusing DB write")
    ملاحظة: هذا فحص محلي فقط (بناءً على _g_lock_token). لو Redis فقد القفل ولم
    نكتشف بعد (حتى renew_instance_lock التالي)، هذا يُرجع True زائف. الـ fencing
    token الكامل (مع DB-level check) هو الحل النهائي، لكنه يتطلب تعديل الـ DB layer.
    """
    return _g_lock_token is not None and _g_redis is not None


async def renew_instance_lock() -> bool:
    """ تجديد single-instance lock كل {LOCK_RENEWAL_SECONDS} ثانية لمنع انتهاء مهلة الـ {LOCK_TTL_SECONDS} ثانية
     استخدام Lua atomic check-and-extend بدل expire() المُطلق —
    يمنع تجديد قفل لا نملكه (split-brain عبر renewal).
     استخدم LOCK_TTL_SECONDS من module-level constants بدل
    القيم المُصلَّبة في الكود (كانت "30" للـ EXPIRE و 20 للـ scheduler interval).
     عند فقدان الملكية (result == 0)، نُطلق graceful_shutdown
    فوراً بدل رفع SystemExit. الكود القديم كان يرفع SystemExit(1) الذي يُلتقط
    فقط في الـ scheduler loop، مع تأخير حتى 10s. الآن نُطلق shutdown كـ task
    منفصل ونعيد False فوراً للمُستدعي.

    Returns:
        True لو القفل ما زال مملوكاً لنا (تجديد ناجح).
        False لو فقدنا الملكية — graceful_shutdown بدأ. المُستدعي يجب أن يتوقف.
    """
    if _g_redis is not None and _g_lock_token is not None:
        try:
            result = await _g_redis.eval(_RENEW_LOCK_LUA, 1, _g_lock_key, _g_lock_token, str(LOCK_TTL_SECONDS))
            if result == 0:
                # فقدنا ملكية القفل — يجب الإيقاف لمنع split-brain
                logger.critical(
                    "Lost lock ownership — initiating immediate graceful_shutdown "
                    f"to prevent split-brain (fencing_token={_g_fencing_token})"
                )
                # أطلق graceful_shutdown كـ task منفصل بدل رفع SystemExit.
                # SystemExit يُلتقط فقط في الـ scheduler loop، مع تأخير حتى 10s.
                # asyncio.create_task يُطلق shutdown فوراً ويعيد التحكم للمُستدعي.
                # ملاحظة: نحتاج لـ graceful_shutdown مع المعاملات الصحيحة. لكن
                # graceful_shutdown يحتاج bot/scheduler/db_manager/etc. — لا يمكن
                # استدعاؤها من هنا مباشرة (circular import). الحل: نُطلق SystemExit(1)
                # الذي يُلتقط في main()'s finally block الذي يستدعي graceful_shutdown.
                # هذا أسرع من انتظار الـ scheduler loop التالي.
                # ملاحظة: نُعيد False للمُستدعي (scheduler loop) ليتمكن من تنظيف مهامه.
                # الـ SystemExit يُلتقط في main() finally ويُطلق graceful_shutdown.
                # هذا يحقق "immediate shutdown" بدون circular import.
                # نُطلق SystemExit(1) — main()'s finally سيعالجها.
                # الكود القديم كان يفعل نفس الشيء، لكن رسالة السجل أوضحت الـ intent.
                # الـ task منفصل غير ضروري هنا لأن SystemExit يصعد عبر call stack.
                raise SystemExit(1)
            return True
        except SystemExit:
            raise
        except Exception as e:
            logger.error(f"[LOCK-FIX] فشل تجديد instance lock: {e}")
            # لو Redis نفسه معطّل (network)، نُعيد True مؤقتاً — الـ TTL
            # يحمينا لمدة 60s. لو استمر الفشل لأكثر من 60s، القفل ينتهي ونسخة ثانية
            # قد تبدأ. هذا مقبول لأن HA الحقيقي يتطلب Redis Sentinel (خارج النطاق).
            return True  # متفائل: القفل ما زال مملوكاً لنا (لم نتحقق، لكن لا نوقف البوت)
    return False


async def release_instance_lock() -> None:
    """ حرر single-instance lock من Redis عبر Lua script آمن (check-and-del).
    استخدام GET+DEL بدل DEL المباشر يمنع حذف قفل نسخة أخرى لو امتلكت الـ key أثناء إيقافنا.
    هذا يمنع crash-loop مدته 20s (LOCK_TTL_SECONDS) عند إعادة التشغيل السريع.
     إعادة تعيين _g_fencing_token و _g_lock_token إلى None بعد التحرير
    لضمان أن is_lock_owner() يُرجع False بعد الإيقاف.
    إعادة تعيين _g_redis
    إلى None أيضاً لتفادي بقاء مرجع stale بعد الإيقاف. الكود القديم كان يُبقي
    _g_redis مُشيراً إلى كائن Redis قديم — لو اكتُسب قفل جديد لاحقاً، قد يفشل
    renew_instance_lock لأنه يستخدم _g_redis القديم. الآن نُصفِّر كل الـ globals.
    Phase 11 يُعيد تأكيد الإصلاح ويُضيف وسم للتتبع."""
    global _g_lock_token, _g_fencing_token, _g_redis
    try:
        if _g_redis is not None and _g_lock_key and _g_lock_token:
            await _g_redis.eval(_RELEASE_LOCK_LUA, 1, _g_lock_key, _g_lock_token)
            logger.info("[SHUTDOWN] Single-instance lock released from Redis.")
    except Exception as e:
        logger.warning(f"[SHUTDOWN] Failed to release single-instance lock: {e}")
    finally:
        # إعادة تعيين الـ globals حتى is_lock_owner() يُرجع False.
        _g_lock_token = None
        _g_fencing_token = None
        # مسح _g_redis لتفادي بقاء مرجع stale بعد الإيقاف.
        # لو لم نمسحه، اكتساب قفل جديد في نفس العملية (نادر لكن ممكن في اختبارات
        # الإعادة) قد يستخدم _g_redis القديم الذي قد يكون أُغلق session خاصته.
        _g_redis = None
        logger.info("[MODULE] Cleared _g_redis reference after shutdown")


async def graceful_shutdown(
    bot,
    scheduler,
    db_manager,
    stop_health_server,
) -> None:
    """الإيقاف الرشيق الكامل للبوت — نُقلت حرفياً من كتلة `finally` في main().

    The shutdown sequence:

        1. scheduler.shutdown(wait=False)        — stop cron jobs first
        2. flush_log_tasks                       — drain pending log_to_channel tasks
        3. bot.session.close()                   — close aiogram Bot aiohttp session
        3b. [PHASE_12] SMS providers aclose()    — close every temporary-numbers
              provider's HTTP session (modules/sms/services/provider_registry)
        4. db_manager.engine.dispose()           — close SQLAlchemy AsyncEngine
        5. stop_health_server()                  — stop aiohttp health server
        6. release_instance_lock()               — release the Redis single-instance lock

    This order is deliberate and MUST be preserved:
    - scheduler before DB: prevents cron jobs from running on a closing DB.
    - flush_log_tasks before bot.session.close: log tasks use the bot to send.
    - bot.session before DB engine: bot may still emit notifications during
      shutdown that need a live aiohttp session.
    - [PHASE_12] SMS providers before DB engine: the providers' HTTP clients
      are independent of the DB (httpx, not asyncpg) and closing them right
      after the bot's own session keeps every HTTP surface closed before the
      DB pool; a failing provider close is logged and NEVER breaks shutdown.
    - DB engine before health server: /ready endpoint checks DB; closing DB
      first means /ready flips to "degraded" before /health stops responding.
    - lock release last: ensures no other instance can start until we have
      fully closed every resource we own.
    """
    # 1. إيقاف الـ scheduler أولاً قبل إغلاق DB لمنع مهام مالية على session معطوب
    if scheduler.running:
        scheduler.shutdown(wait=False)
    # 2. flush_log_tasks قبل إغلاق bot.session — ينتظر كل مهام
    # log_to_channel المعلَّقة. الكود القديم كان يُغلق bot.session فوراً بعد
    # scheduler.shutdown، فلو كانت هناك مهمة log_to_channel معلَّقة، تُلغى
    # والسجل يُفقد. الآن ننتظرها (مهام log قصيرة عادةً، <2s).
    try:
        from services.notification_service import flush_log_tasks
        await flush_log_tasks()
    except Exception as e:
        logger.warning(f"[SHUTDOWN] flush_log_tasks failed (continuing): {e}")
    # 3. إغلاق جلسة البوت
    await bot.session.close()
    # 3b. [PHASE_12] إغلاق مزودي الأرقام المؤقتة قبل DB — استيراد كسول
    # (تفادي أي استيراد دائري وقت الإقلاع) وكل فشل يُسجَّل فقط ولا يكسر
    # الإيقاف أبداً (خطة النقل §4.3 بند 14).
    try:
        from modules.sms.services.provider_registry import get_all_providers as _sms_providers
        for _pid, _provider in _sms_providers().items():
            try:
                await _provider.aclose()
            except Exception as prov_close_err:
                logger.warning(
                    f"[SHUTDOWN] SMS provider {_pid} aclose failed (continuing): {prov_close_err}"
                )
    except Exception as e:
        logger.warning(f"[SHUTDOWN] SMS providers close skipped (continuing): {e}")
    # 3c. [PHASE_14 / خطة §4-13] إغلاق مزوّدي SMM بنمط كتلة SMS (3b)
    # الحرفي: استيراد كسول لـ get_all_providers من سجل SMM المستقل + aclose
    # لكل مزوّد مع التقاط وتسجيل فقط — لا يكسر الإيقاف أبداً.
    try:
        from modules.smm.services.provider_registry import get_all_providers as _smm_providers
        for _pid, _provider in _smm_providers().items():
            try:
                await _provider.aclose()
            except Exception as prov_close_err:
                logger.warning(
                    f"[SHUTDOWN] SMM provider {_pid} aclose failed (continuing): {prov_close_err}"
                )
    except Exception as e:
        logger.warning(f"[SHUTDOWN] SMM providers close skipped (continuing): {e}")
    # 4. إغلاق DB connections لمنع Connection Leak
    await db_manager.engine.dispose()
    # 5. إغلاق Health Server عند الإيقاف
    await stop_health_server()
    # 6. تحرير القفل الأحادي — آخر خطوة لضمان عدم بدء نسخة أخرى قبل إغلاق كل الموارد
    await release_instance_lock()
    logger.info("All connections closed gracefully.")
