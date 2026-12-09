"""utils/rate_limiter.py — sliding-window rate limiter for inline queries.

Inline-query DoS protection.

Inline-query handlers that fire one HTTP call upstream on every keystroke
need rate-limit protection, otherwise any Telegram user — including
non-registered / blocked users — could amplify load upstream by spamming
inline queries. Even though no inline-query handler is currently registered,
this module is kept as a reusable utility so future inline-query handlers
inherit rate-limiting by default.

This module provides `check_rate_limit(key, limit, window_seconds)` — a
sliding-window counter that:
  1. Tries Redis first (if a client is available via `utils.lifecycle._g_redis`).
     Uses a sorted-set ZADD/ZREMRANGEBYSCORE/ZCARD pattern that is the
     canonical sliding-window implementation in Redis.
  2. Falls back to an in-memory dict if Redis is unavailable or its methods
     are missing (e.g. the FakeRedis in tests, which only supports SET/GET/
     DELETE/PING/EXPIRE/EVAL). In-memory is per-process — sufficient for a
     single-instance bot and for tests.

Fail-open policy: if both Redis and in-memory fail unexpectedly, return True
(allow). Blocking ALL users because of an internal rate-limiter bug would be
worse than allowing a brief DoS window. The smart_throttling middleware
provides a second layer of defense that catches the burst.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict

logger = logging.getLogger(__name__)


# In-memory fallback state. Keyed by `key` arg to check_rate_limit.
# Each value is a list of monotonic timestamps (floats).
# Guarded by an asyncio.Lock to avoid races between concurrent coroutines
# on the same event loop. Cross-process safety requires Redis.
_in_memory_store: dict[str, list[float]] = defaultdict(list)
_in_memory_lock = asyncio.Lock()


def _get_redis_client():
    """Best-effort lookup of the global Redis client from utils.lifecycle.

    lifecycle.py exposes `_g_redis` (set by `acquire_instance_lock` at
    startup). We import lazily to avoid a circular import at module load.
    """
    try:
        from utils import lifecycle  # type: ignore
        return getattr(lifecycle, "_g_redis", None)
    except Exception:
        return None


async def _check_in_memory(key: str, limit: int, window_seconds: int) -> bool:
    """In-memory sliding window. Per-process only."""
    async with _in_memory_lock:
        now = time.time()
        cutoff = now - window_seconds
        bucket = _in_memory_store[key]
        # Drop expired timestamps in-place.
        # Using slice assignment keeps the same list object referenced by
        # the defaultdict, so other coroutines waiting on the lock see the
        # updated state.
        bucket[:] = [t for t in bucket if t > cutoff]
        if len(bucket) >= limit:
            return False
        bucket.append(now)
        # Cap the bucket size to prevent unbounded growth if `window_seconds`
        # is huge and the user spams continuously.
        if len(bucket) > limit * 10:
            bucket[:] = bucket[-limit * 5:]
        return True


async def _check_redis(redis, key: str, limit: int, window_seconds: int) -> bool:
    """Redis sorted-set sliding window.

    Uses ZREMRANGEBYSCORE (drop old), ZADD (add current), ZCARD (count),
    EXPIRE (auto-cleanup). Atomic via pipeline.
    """
    now = time.time()
    member = f"{now}:{id(now)}"  # unique member per call
    pipe = redis.pipeline()
    pipe.zremrangebyscore(key, 0, now - window_seconds)
    pipe.zadd(key, {member: now})
    pipe.zcard(key)
    pipe.expire(key, window_seconds)
    results = await pipe.execute()
    count = results[2]
    return count <= limit


async def check_rate_limit(key: str, limit: int, window_seconds: int) -> bool:
    """Sliding-window rate limiter.

    Args:
        key: unique identifier for the rate-limit bucket (e.g.
             `"inline_search:{user_id}"`).
        limit: max number of requests allowed in the window.
        window_seconds: size of the sliding window in seconds.

    Returns:
        True if the request is allowed (under the limit), False if it should
        be rate-limited.

    Fail-open policy: if Redis raises an unexpected exception AND the
    in-memory fallback also fails, return True (allow) rather than blocking
    all users. The smart_throttling middleware provides a second layer.
    """
    if limit <= 0 or window_seconds <= 0:
        # Defensive: an invalid limit/window means the caller misconfigured
        # something. Allow the request rather than locking everyone out.
        logger.warning(
            "check_rate_limit called with invalid limit=%s window=%s — allowing",
            limit, window_seconds,
        )
        return True

    redis = _get_redis_client()
    if redis is not None:
        try:
            return await _check_redis(redis, key, limit, window_seconds)
        except AttributeError as ae:
            # The FakeRedis in tests only supports SET/GET/DELETE/PING/EXPIRE/
            # EVAL — it has no zadd/zcard/zremrangebyscore. Fall through to
            # in-memory. Log at debug so tests don't get spammed.
            logger.debug(
                "Redis client lacks sorted-set methods (%s); using in-memory fallback",
                ae,
            )
        except Exception as e:
            # Real Redis failure (network, auth, etc.). Fall through to
            # in-memory and log loudly — ops should investigate.
            logger.warning(
                "Redis rate-limit check failed (%s); using in-memory fallback",
                e,
            )

    # In-memory fallback (or primary if no Redis).
    try:
        return await _check_in_memory(key, limit, window_seconds)
    except Exception as e:
        logger.error(
            "In-memory rate-limit check failed (%s); failing OPEN (allowing)", e,
        )
        return True


def reset_in_memory_store() -> None:
    """Test helper: clear the in-memory store between tests."""
    _in_memory_store.clear()


async def _retry_after_in_memory(key: str, window_seconds: int) -> int | None:
    """Seconds until the oldest member of the in-memory window frees up.

    Returns None if the key is unknown (caller decides the fallback).
    """
    async with _in_memory_lock:
        bucket = _in_memory_store.get(key)
        if not bucket:
            return None
        now = time.time()
        cutoff = now - window_seconds
        live = [t for t in bucket if t > cutoff]
        if not live:
            return 0
        oldest = min(live)
        remaining = int(oldest + window_seconds - now)
        return max(0, remaining)


async def _retry_after_redis(redis, key: str, window_seconds: int) -> int | None:
    """Seconds until the oldest member of the Redis sorted-set frees up.

    ZRANGEBYSCORE with limit 1 returns the oldest live member; its score
    plus window is the release time. Returns None if the key is missing.
    """
    now = time.time()
    try:
        oldest = await redis.zrangebyscore(
            key, now - window_seconds, "+inf", start=0, num=1, withscores=True)
    except Exception:  # pragma: no cover — FakeRedis lacking sorted-set
        raise
    if not oldest:
        return 0
    _, score = oldest[0]
    remaining = int(score + window_seconds - now)
    return max(0, remaining)


async def retry_after_seconds(key: str, window_seconds: int) -> int:
    """[V18.1/F3-2 — استبدال A-3] الثواني الفعلية حتى تحرر أقدم عنصر في
    نافذة الحارس المنزلقة (0 إن لم يكن المفتاح محدوداً).

    كان المحرك يعرض 3600 مصلّبة (حجم النافذة كاملاً) فيرى المستخدم ساعة
    كاملة ولو بقي 40 ثانية. هنا: Redis أولاً (أقدم عضو في الـ sorted-set)
    ثم الاحتياط الذاكري (نظيره) — ومسار الفشل يعيد تقديراً متحفظاً 60
    لا 3600 أبداً.
    """
    redis = _get_redis_client()
    if redis is not None:
        try:
            return await _retry_after_redis(redis, key, window_seconds)
        except AttributeError:
            # FakeRedis in tests lacks sorted-set methods — fall through.
            logger.debug(
                "Redis client lacks sorted-set methods for retry_after (%s); "
                "using in-memory fallback", key)
        except Exception as e:
            logger.warning(
                "Redis retry_after check failed (%s); using in-memory fallback",
                e)
    try:
        return await _retry_after_in_memory(key, window_seconds) or 0
    except Exception as e:
        logger.error(
            "In-memory retry_after check failed (%s); conservative 60s", e)
        return 60  # تقدير متحفظ — لا 3600 أبداً


__all__ = ["check_rate_limit", "reset_in_memory_store", "retry_after_seconds"]
