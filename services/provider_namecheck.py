"""
services/provider_namecheck.py — كاش Redis لفحص اسم اللاعب [PHASE_9 / T4].

ثلاثة مستخدمات، كلها بتدهور آمن إلى «لا كاش» عند غياب Redis (dev/اختبارات):
  1) كاش اللقب: ``aluu:namecheck:{game}:{userid}:{serverid}`` ← اللقب،
     TTL 600 ثانية — نفس اللاعب يعيد الشراء خلال 10 دقائق = صفر فحصات
     إضافية (توفير حصة الخطة المجانية 100/يوم).
  2) حصة الفحص اليومية: ``aluu:quota_remaining`` ← آخر X-Daily-Remaining،
     TTL 600 ثانية (تُحدَّث من أي رد يحمل الهيدر — لوحة الأدمن بالجزء 3
     تعرضها بلا نداء GET /api/check).
  3) خيارات السيرفرات: ``aluu:serveropts:{game}`` ← رد server-options
     كاملاً، TTL 24 ساعة — POST واحدة لكل لعبة في اليوم.

العميل: المشترك القائم ``utils.lifecycle._g_redis`` (نفس عرف watchdog) —
حُقن عميل بديل عبر المعامل الأول في الاختبارات. كل دالة لا ترفع أبداً:
فشل Redis = تحذير في السجل + سلوك بلا كاش.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

#: [PHASE_11/MP1 — ADR-0022] كل المفاتيح معمَّلة بالمزود (افتراضي "aluu"
#: — توافق خلفي كامل: قيم المفاتيح لمزود aluu مطابقة حرفياً للقديمة
#: فلا هجرة إطلاقاً؛ المزود الثاني يحصل على عزل كامل من أول يوم).
DEFAULT_PROVIDER_ID = "aluu"
NAMECHECK_KEY_PREFIX = "{provider_id}:namecheck:"


def namecheck_key_prefix(provider_id: str = DEFAULT_PROVIDER_ID) -> str:
    return NAMECHECK_KEY_PREFIX.format(provider_id=provider_id)


def quota_remaining_key(provider_id: str = DEFAULT_PROVIDER_ID) -> str:
    """مفتاح حصة الفحص اليومية — ``{provider_id}:quota_remaining``."""
    return f"{provider_id}:quota_remaining"


def server_options_key_prefix(provider_id: str = DEFAULT_PROVIDER_ID) -> str:
    """بادئة كاش خيارات السيرفرات — ``{provider_id}:serveropts:``."""
    return f"{provider_id}:serveropts:"

#: TTLs بالثواني — من الخطة (T4): لقب 10 دقائق، حصة 10 دقائق، سيرفرات 24 ساعة.
NAMECHECK_TTL_SECONDS = 600
QUOTA_TTL_SECONDS = 600
SERVER_OPTIONS_TTL_SECONDS = 24 * 3600


def _shared_redis():
    """عميل Redis المشترك المحقون عند الإقلاع (نفس عرف watchdog) أو None."""
    try:
        from utils.lifecycle import _g_redis
        return _g_redis
    except Exception:
        return None


def namecheck_cache_key(game_code: str, user_id: str, server_id: str = "",
                        charname: str = "",
                        provider_id: str = DEFAULT_PROVIDER_ID) -> str:
    """مفتاح كاش اللقب — يشمل السيرفر والاسم (نفس اللاعب بسيرفر مختلف أو
    باسم لاعب مختلف = فحص جديد).

    [PHASE_10.P3v2 / S8 — عائد الفحص S-08] الاسم (charname) كان غائباً من
    المفتاح: لنفس اللاعب/السيرفر باسمَي لاعب مختلفين (باقات
    requiresCharName) خلال نافذة 10 دقائق، كان الفحص الثاني يعيد لقب
    الاسم الأول من الكاش ويُعرض ويُخزَّن كـ verified_nickname — ضمانة
    بصرية مالية خاطئة. التوافق الخلفي: باقي المستدعين يرسلون charname
    فارغاً (افتراضي) فيحصلون على السلوك السابق حرفياً."""
    # [PHASE_11/MP1] provider_id جزء المفتاح (قالب ADR-0022) — لمزود
    # aluu القيمة مطابقة حرفياً للقديمة (صفر هجرة).
    return (f"{namecheck_key_prefix(provider_id)}{game_code}:{user_id}:"
            f"{server_id or ''}:{charname or ''}")


def _decode(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value) if value else None


async def get_cached_nickname(
    redis_client=None, *, game_code: str, user_id: str, server_id: str = "",
    charname: str = "", provider_id: str = DEFAULT_PROVIDER_ID,
) -> Optional[str]:
    """اللقب المُخزَّن أو None — بلا كاش عند غياب/فشل Redis (لا يرفع أبداً).

    [PHASE_10.P3v2 / S8] charname جزء من المفتاح (افتراضي فارغ — توافق
    خلفي كامل مع كل المستدعين القدماء)."""
    redis = redis_client if redis_client is not None else _shared_redis()
    if redis is None:
        return None
    try:
        return _decode(await redis.get(
            namecheck_cache_key(game_code, user_id, server_id, charname,
                                provider_id)))
    except Exception as exc:
        logger.warning("[ALU-NAMECHECK] قراءة كاش اللقب فشلت (%s) — بلا كاش", exc)
        return None


async def store_nickname(
    nickname: str, redis_client=None, *, game_code: str, user_id: str,
    server_id: str = "", charname: str = "",
    provider_id: str = DEFAULT_PROVIDER_ID,
    ttl: int = NAMECHECK_TTL_SECONDS,
) -> None:
    redis = redis_client if redis_client is not None else _shared_redis()
    if redis is None or not nickname:
        return
    try:
        await redis.set(
            namecheck_cache_key(game_code, user_id, server_id, charname,
                                provider_id),
            nickname, ex=int(ttl))
    except Exception as exc:
        logger.warning("[ALU-NAMECHECK] كتابة كاش اللقب فشلت (%s) — بلا كاش", exc)


async def store_quota_remaining(
    remaining: int, redis_client=None, ttl: int = QUOTA_TTL_SECONDS,
    *, provider_id: str = DEFAULT_PROVIDER_ID,
) -> None:
    """تخزين X-Daily-Remaining من أي رد فحص — للعرض الإداري (الجزء 3)."""
    redis = redis_client if redis_client is not None else _shared_redis()
    if redis is None or remaining is None:
        return
    try:
        await redis.set(quota_remaining_key(provider_id),
                        str(int(remaining)), ex=int(ttl))
    except Exception as exc:
        logger.warning("[ALU-NAMECHECK] كتابة حصة الفحص فشلت (%s) — بلا كاش", exc)


async def get_quota_remaining(
    redis_client=None, *, provider_id: str = DEFAULT_PROVIDER_ID,
) -> Optional[int]:
    redis = redis_client if redis_client is not None else _shared_redis()
    if redis is None:
        return None
    try:
        raw = _decode(await redis.get(quota_remaining_key(provider_id)))
        return int(raw) if raw is not None else None
    except Exception as exc:
        logger.warning("[ALU-NAMECHECK] قراءة حصة الفحص فشلت (%s) — بلا كاش", exc)
        return None


async def get_server_options(
    provider, game_code: str, redis_client=None,
    ttl: int = SERVER_OPTIONS_TTL_SECONDS,
    *, provider_id: str = DEFAULT_PROVIDER_ID,
) -> Optional[dict]:
    """رد server-options مع كاش 24 ساعة — POST واحدة لكل لعبة يومياً.

    الإخفاق يُعاد كما هو للمستدعي (معالج الشراء يقرر الاحتياط)؛ لا كاش
    للإخفاق. None من الكاش = miss. يعيد dict الرد كما هو أو يرفع استثناء
    المزود.
    """
    redis = redis_client if redis_client is not None else _shared_redis()
    # [PHASE_11/MP1] الكاش معمَّل بالمزود (ADR-0022) — لمزود aluu القيمة
    # مطابقة حرفياً للقديمة.
    key = f"{server_options_key_prefix(provider_id)}{game_code}"
    if redis is not None:
        try:
            cached = _decode(await redis.get(key))
            if cached:
                parsed = json.loads(cached)
                if isinstance(parsed, dict):
                    return parsed
        except Exception as exc:
            logger.warning("[ALU-NAMECHECK] قراءة كاش السيرفرات فشلت (%s)", exc)
    options = await provider.get_server_options(game_code)
    options = options if isinstance(options, dict) else {}
    if redis is not None and options:
        try:
            await redis.set(key, json.dumps(options, ensure_ascii=False), ex=int(ttl))
        except Exception as exc:
            logger.warning("[ALU-NAMECHECK] كتابة كاش السيرفرات فشلت (%s)", exc)
    return options


__all__ = [
    "NAMECHECK_TTL_SECONDS",
    "DEFAULT_PROVIDER_ID",
    "quota_remaining_key",
    "server_options_key_prefix",
    "namecheck_key_prefix",
    "QUOTA_TTL_SECONDS",
    "SERVER_OPTIONS_TTL_SECONDS",
    "get_cached_nickname",
    "get_quota_remaining",
    "get_server_options",
    "namecheck_cache_key",
    "store_nickname",
    "store_quota_remaining",
]
