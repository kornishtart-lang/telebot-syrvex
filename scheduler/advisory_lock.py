"""
scheduler/advisory_lock.py — PostgreSQL advisory lock helper.

What this module provides:
- ``with_advisory_lock`` — generic advisory-lock wrapper. Kept as a
  reusable utility; no current scheduler caller uses it, but it is
  harmless and may be useful again if a future cron needs cross-instance
  mutual exclusion.

Behavior of ``with_advisory_lock`` is unchanged from earlier phases:
- pg_try_advisory_lock unavailable on SQLite → no-op (returns func result).
- Lock acquired in a short-lived session, func executes inside try/finally
  so the lock stays held throughout func's execution.
- FAIL-CLOSED: if lock acquisition fails for any reason, the cron cycle
  is skipped instead of running func without protection.
"""

import logging

logger = logging.getLogger("scheduler")


async def with_advisory_lock(lock_key: int, func, *args, **kwargs):
    """يُغلِّف cron function بـ PostgreSQL advisory lock.

    pg_try_advisory_lock غير مُتاح في SQLite — نكتشف الـ engine ونُعيد
    no-op (نُنفِّذ func مباشرة) في تلك الحالة.

    الإصلاح الحرج: في تطبيق PHASE 3 كان القفل
    يُكتسب ثم يُحرَّر فوراً داخل الـ session، ثم func يُنفَّذ بعد إغلاق الـ session
    بدون حماية القفل. هذا يجعل advisory lock عديم الفائدة. الآن نُنفِّذ func
    داخل try/finally بحيث يُحرَّر القفل فقط بعد انتهاء func (ناجحاً أو فاشلاً).
    هذا يضمن أن نسختين متزامنتين من البوت لا تُنفِّذان نفس cron أبداً.

    Returns:
        نتيجة func، أو None لو القفل مأخوذ من نسخة أخرى.
    """
    from database.manager import db_manager
    from sqlalchemy import text
    # اكتشاف SQLite: لا يدعم advisory locks.
    engine_url = str(db_manager.engine.url)
    if engine_url.startswith("sqlite"):
        # SQLite (test environment) — no-op.
        return await func(*args, **kwargs)
    # [VULN-11.3] نُكتسب القفل في session قصيرة العمر، لكن نُنفِّذ func
    # داخل try/finally بحيث يُبقى القفل محتجزاً طوال تنفيذ func. لو فشل
    # اكتساب القفل نُرجع None فوراً (النسخة الأخرى تعمل بالفعل).
    session_ctx = None
    session = None
    lock_held = False
    try:
        session_ctx = db_manager.get_session()
        session = await session_ctx.__aenter__()
        result = await session.execute(
            text("SELECT pg_try_advisory_lock(:key)"), {"key": lock_key}
        )
        acquired = result.scalar_one()
        if not acquired:
            logger.debug(
                f"Cron {lock_key} already running on another instance — skipping"
            )
            await session_ctx.__aexit__(None, None, None)
            return None
        lock_held = True
        # func يُنفَّذ هنا والقفل محتجز — هذا جوهر الإصلاح.
        try:
            return await func(*args, **kwargs)
        finally:
            # حرِّر القفل صراحةً قبل إغلاق الـ session.
            try:
                await session.execute(
                    text("SELECT pg_advisory_unlock(:key)"), {"key": lock_key}
                )
                await session.commit()
            except Exception as unlock_e:
                logger.warning(
                    f"Failed to release advisory lock {lock_key}: {unlock_e}"
                )
            lock_held = False
            await session_ctx.__aexit__(None, None, None)
            session = None
            session_ctx = None
    except Exception as e:
        logger.error(f"[MODULE] Error in advisory lock {lock_key}: {e}", exc_info=True)
        # [VULN-11.3] لو اكتسبنا القفل لكن func رفعت exception نُحرره قبل الخروج.
        if lock_held and session is not None:
            try:
                await session.execute(
                    text("SELECT pg_advisory_unlock(:key)"), {"key": lock_key}
                )
                await session.commit()
            except Exception:
                pass
        if session_ctx is not None and session is not None:
            try:
                await session_ctx.__aexit__(type(e), e, e.__traceback__)
            except Exception:
                pass
        # FAIL-CLOSED: لو فشل اكتساب القفل لأي سبب (DB connection error,
        # pg_try_advisory_lock query error, session creation failure, …)
        # نتجاهل دورة الـ cron بدلاً من تنفيذ func بدون قفل. هذا يمنع
        # التشغيل المتزامن للـ cron عبر نسختين من البوت أو تشغيل يدوي متزامن.
        # الاستثناء سُجِّل بالفعل، لذا Observability محفوظة. الـ cron سيُحاول
        # مجدداً في الجدولة القادمة.
        return None


__all__ = [
    "with_advisory_lock",
]
