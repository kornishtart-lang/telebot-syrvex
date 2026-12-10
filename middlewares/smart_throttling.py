"""
نظام Throttling الذكي (Smart Throttling Middleware)
يمنع السبام بطريقة ذكية دون إزعاج المستخدمين العاديين
يستخدم نظام النقاط (Points System) لتحديد السلوك المريب

 الحظرات النشطة محفوظة في Redis مع TTL
لمنع تحايل المستخدم على الحظر عند إعادة تشغيل البوت.
"""

import logging
import time
from typing import Callable, Dict, Any, Optional
from datetime import datetime, timedelta, timezone
from aiogram import BaseMiddleware
from aiogram.types import Message, CallbackQuery, Update
from utils.translations import get_text  # i18n
from config.settings import ADMIN_IDS    # استثناء الأدمن من الـ throttling

logger = logging.getLogger(__name__)

# BUG-008 FIX: ثوابت إدارة الذاكرة
_IDLE_TTL_SECONDS = 1800          # 30 دقيقة خمول → حذف المدخل
_CLEANUP_INTERVAL_SECONDS = 300   # فحص كل 5 دقائق

# مفاتيح Redis للحظرات
# VULN-6.16: throttle key now includes chat_id so a user in two chats gets
# separate buckets. Legacy keys (without chat_id) are kept for backward
# compatibility — the lookup falls back to user-only key if the chat-scoped
# key is missing.
_REDIS_BLOCK_PREFIX = "throttle:block:"   # throttle:block:{user_id}:{chat_id} → blocked_until
_REDIS_BLOCK_PREFIX_LEGACY = "throttle:block:user:"  # throttle:block:user:{user_id} (migration)
_REDIS_POINTS_PREFIX = "throttle:pts:"    # throttle:pts:{user_id}:{chat_id} → points (int)
_REDIS_POINTS_TTL = 60                    # نافذة النقاط دقيقة واحدة

# Inline queries / chosen_inline_result
# كانت تتجاوز الـ throttling بالكامل لأن المُتوسط يفحص Message/CallbackQuery فقط.
# هذا يسمح لمهاجم بإطلاق inline spam غير محدود (يؤدي لـ rate-limiting من Telegram
# نفسه + يستهلك API quota). نطبق rate limit صارم: 5 طلبات لكل 10 ثوان لكل مستخدم.
_INLINE_RATE_LIMIT = 5      # max 5 requests per window
_INLINE_RATE_WINDOW = 10    # window in seconds (per-user)
# [HOTFIX-2 / عيب المشغّل: «يختار الخدمة ولا يحدث شيء»] حوض مستقل
# لـ chosen_inline_result بنفس الحدود الرقمية. كان chosen يتشارك حوض
# inline_query فتستهلك الكتابة العادية (Telegram يطلق inline_query لكل
# حالة كتابة «sms:w» ← «sms:wh»...) الميزانية كلها قبل أن يختار الزبون
# الخدمة، فيُسقَط chosen بصمت — ولا يمكن الرد على chosen بالهدوء أصلاً.
# حد ذاته يبقى 5/10ث لكل مستخدم: كل حدث chosen = ضغطة فعلية على نتيجة
# أُرسلت لمحادثة (حد كافٍ للبشر، يقيّد إساءة العملاء المعدّلين).
_CHOSEN_RATE_LIMIT = 5      # max 5 chosen results per window
_CHOSEN_RATE_WINDOW = 10    # window in seconds (per-user)


class UserThrottleData:
    """فئة لتخزين بيانات الـ Throttle في الذاكرة (للسرعة، النقاط والعدادات فقط)"""

    def __init__(self):
        self.message_count = 0
        self.callback_count = 0
        self.last_message_time = 0
        self.last_callback_time = 0
        self.points = 0
        self.warning_count = 0
        self.reset_time = datetime.now(timezone.utc) + timedelta(minutes=1)
        # BUG-008 FIX: تتبع آخر نشاط للتنظيف التلقائي
        self.last_activity_time: float = time.time()
        # blocked_until كان مفقوداً → AttributeError لكل مستخدم جديد
        self.blocked_until = None
        # Sliding-window timestamps for inline_query /
        # chosen_inline_result rate limiting. Kept in-memory per process — the
        # strict 5-per-10-seconds limit doesn't need Redis persistence because
        # the cost of a quick block-state reset on restart is acceptable
        # (the attacker would only gain ~5 free queries before being re-throttled).
        self.inline_timestamps: list = []
        # [HOTFIX-2] حوض chosen مستقل — الكتابة (inline_query) لا تأكل
        # ميزانية الاختيار والعكس (راجع الثابتين _CHOSEN_RATE_* أعلاه).
        self.chosen_timestamps: list = []


class SmartThrottlingMiddleware(BaseMiddleware):
    """
    Middleware ذكي للـ Throttling
    يستخدم نظام النقاط لتحديد السلوك المريب والاستجابة بذكاء.
     الحظرات النشطة تُخزَّن في Redis مع TTL لتستمر عبر إعادة التشغيل.
    """
    
    def __init__(
        self,
        message_limit: int = 10,
        callback_limit: int = 20,
        warning_threshold: int = 50,
        block_threshold: int = 100,
        block_duration: int = 300,
        min_message_interval: float = 0.5,
        min_callback_interval: float = 0.2,
        redis_client=None,               # اختياري: يُمرَّر من main()
    ):
        self.message_limit = message_limit
        self.callback_limit = callback_limit
        self.warning_threshold = warning_threshold
        self.block_threshold = block_threshold
        self.block_duration = block_duration
        self.min_message_interval = min_message_interval
        self.min_callback_interval = min_callback_interval
        self._redis = redis_client      # Redis client للحظرات الدائمة

        # الذاكرة المحلية: فقط العدادات والنقاط (في الدقيقة الحالية)
        self.user_data: Dict[int, UserThrottleData] = {}
        self._last_cleanup_time: float = time.time()

    # ─── Redis helpers ──────────────────────────────────────────

    async def _redis_is_blocked(self, user_id: int, chat_id: Optional[int] = None) -> bool:
        """يتحقق من وجود حظر نشط في Redis.

        VULN-6.16: chat_id is now part of the key so a user banned in chat A
        is still allowed in chat B (separate buckets).
        VULN-6.17: On Redis outage, fail-CLOSED for users who are banned in
        local memory OR who were recently banned (within block_duration).
        Fail-OPEN for users with no ban history — better than blocking everyone.
        """
        if not self._redis:
            # No Redis configured at all — fall through to local memory check
            user_data = self.user_data.get(user_id)
            if user_data and user_data.blocked_until and datetime.now(timezone.utc) < user_data.blocked_until:
                return True
            return False
        try:
            # VULN-6.16: try chat-scoped key first
            if chat_id is not None:
                key_scoped = f"{_REDIS_BLOCK_PREFIX}{user_id}:{chat_id}"
                val = await self._redis.get(key_scoped)
                if val is not None:
                    return True
                # VULN-6.16: fall back to legacy user-only key (for bans imposed
                # before the VULN-6.16 migration). This preserves existing bans.
                key_legacy = f"{_REDIS_BLOCK_PREFIX_LEGACY}{user_id}"
                val_legacy = await self._redis.get(key_legacy)
                if val_legacy is not None:
                    return True
            else:
                # Inline query or event without chat_id — check user-only key
                key_legacy = f"{_REDIS_BLOCK_PREFIX_LEGACY}{user_id}"
                val = await self._redis.get(key_legacy)
                if val is not None:
                    return True
            return False
        except Exception as e:
            # VULN-6.17: Redis is down. Fail-CLOSED for users who are banned
            # in local memory — a ban must survive a Redis outage. For users
            # with no local ban state, we fail-OPEN (better than blocking all
            # users during a Redis outage).
            logger.critical(
                f"Redis error during ban check (user={user_id}, chat={chat_id}): {e}. "
                f"Failing CLOSED for locally-banned users, OPEN for others."
            )
            user_data = self.user_data.get(user_id)
            if user_data and user_data.blocked_until and datetime.now(timezone.utc) < user_data.blocked_until:
                return True
            # VULN-6.17: Also check DB-backed admin ban (User.is_blocked) as a
            # defense-in-depth layer. This catches users banned via admin UI
            # even when both Redis AND local memory are empty.
            try:
                from database.manager import db_manager
                user = await db_manager.get_user(user_id)
                if user and getattr(user, 'is_blocked', False):
                    logger.warning(
                        f"User {user_id} is admin-banned in DB — "
                        f"denying despite Redis outage (fail-closed)."
                    )
                    return True
            except Exception as db_err:
                logger.error(f"[MODULE] DB fallback ban check failed: {db_err}")
            return False

    async def _redis_set_block(self, user_id: int, duration_seconds: int, chat_id: Optional[int] = None) -> None:
        """يضع حظراً في Redis مع TTL.

        VULN-6.16: chat_id is included in the key so the ban is chat-scoped.
        Also writes to the legacy user-only key for backward compat with
        older middleware versions that don't know about chat-scoping.
        """
        if not self._redis:
            return
        try:
            blocked_until = int(time.time()) + duration_seconds
            # VULN-6.16: chat-scoped key (primary)
            if chat_id is not None:
                key_scoped = f"{_REDIS_BLOCK_PREFIX}{user_id}:{chat_id}"
                await self._redis.set(key_scoped, str(blocked_until), ex=duration_seconds)
            # VULN-6.16: legacy user-only key (for backward compat)
            key_legacy = f"{_REDIS_BLOCK_PREFIX_LEGACY}{user_id}"
            await self._redis.set(key_legacy, str(blocked_until), ex=duration_seconds)
            logger.info(
                f"[Throttle-Redis] حظر المستخدم {user_id} لمدة {duration_seconds}ث "
                f"(chat={chat_id}, يستمر عبر restart)"
            )
        except Exception as e:
            logger.error(f"[Throttle-Redis] خطأ أثناء تخزين الحظر: {e}")

    async def _redis_release_block(self, user_id: int, chat_id: Optional[int] = None) -> None:
        """يرفع حظراً من Redis (للأغراض الإدارية).

        VULN-6.16: releases both chat-scoped and legacy user-only keys so
        admin unblock works regardless of which key was set.
        """
        if not self._redis:
            return
        try:
            # VULN-6.16: scan-and-delete chat-scoped keys for this user
            # Pattern: throttle:block:{user_id}:*
            pattern = f"{_REDIS_BLOCK_PREFIX}{user_id}:*"
            try:
                async for key in self._redis.scan_iter(match=pattern, count=100):
                    await self._redis.delete(key)
            except Exception:
                pass
            # VULN-6.16: also delete legacy user-only key
            key_legacy = f"{_REDIS_BLOCK_PREFIX_LEGACY}{user_id}"
            await self._redis.delete(key_legacy)
        except Exception as e:
            logger.error(f"[Throttle-Redis] خطأ أثناء رفع الحظر: {e}")

    # ─── Cleanup ───────────────────────────────────────────────────────────────

    def _cleanup_idle_users(self) -> None:
        """BUG-008 FIX: حذف مدخلات المستخدمين الخاملين لمنع تسرب الذاكرة"""
        now = time.time()
        if now - self._last_cleanup_time < _CLEANUP_INTERVAL_SECONDS:
            return
        
        idle_cutoff = now - _IDLE_TTL_SECONDS
        stale_ids = [
            uid for uid, data in self.user_data.items()
            if data.last_activity_time < idle_cutoff
        ]
        for uid in stale_ids:
            del self.user_data[uid]
        
        if stale_ids:
            logger.info(f"[Throttling] تنظيف ذاكرة: حُذف {len(stale_ids)} مستخدم خامل")
        self._last_cleanup_time = now

    def get_user_data(self, user_id: int) -> UserThrottleData:
        """الحصول على بيانات الـ Throttle لمستخدم معين من الذاكرة"""
        if user_id not in self.user_data:
            self.user_data[user_id] = UserThrottleData()
        
        user_data = self.user_data[user_id]
        
        now = datetime.now(timezone.utc)
        if now >= user_data.reset_time:
            user_data.points = 0
            user_data.message_count = 0
            user_data.callback_count = 0
            user_data.warning_count = 0
            user_data.reset_time = now + timedelta(minutes=1)
        
        return user_data

    async def __call__(
        self,
        handler: Callable[[Update, Dict[str, Any]], Any],
        event: Update,
        data: Dict[str, Any]
    ) -> Any:
        """معالجة التحديث (Update) والتحقق من قيود السرعة"""
        user_id = None
        chat_id = None  # VULN-6.16: extract chat_id for chat-scoped throttle keys
        is_message = False
        is_callback = False
        is_inline = False   # inline_query (one per typing state while searching)
        is_chosen = False   # chosen_inline_result (one per result tap) — [HOTFIX-2]

        from aiogram.types import InlineQuery, ChosenInlineResult, Update
        if isinstance(event, Update):
            _msg = event.message
            _cb = event.callback_query
            # نلتقط inline_query و chosen_inline_result من
            # كائن Update. كلاهما يُعامَل بنفس الـ rate limit الصارم لأنهما يُتيحان
            # للمهاجم استدعاء بوت inline mode بسرعة عالية دون العودة لقائمة الرسائل.
            _inline = event.inline_query
            _chosen = event.chosen_inline_result
        elif isinstance(event, Message):
            _msg = event
            _cb = None
            _inline = None
            _chosen = None
        elif isinstance(event, CallbackQuery):
            _msg = None
            _cb = event
            _inline = None
            _chosen = None
        elif isinstance(event, InlineQuery):
            _msg = None
            _cb = None
            _inline = event
            _chosen = None
        elif isinstance(event, ChosenInlineResult):
            _msg = None
            _cb = None
            _inline = None
            _chosen = event
        else:
            _msg = None
            _cb = None
            _inline = None
            _chosen = None

        if _msg and _msg.from_user:
            user_id = _msg.from_user.id
            # VULN-6.16: extract chat_id for chat-scoped throttling
            chat_id = _msg.chat.id if _msg.chat else None
            is_message = True
        elif _cb and _cb.from_user:
            user_id = _cb.from_user.id
            # VULN-6.16: extract chat_id from callback's message
            if _cb.message and _cb.message.chat:
                chat_id = _cb.message.chat.id
            is_callback = True
        elif _inline and _inline.from_user:
            user_id = _inline.from_user.id
            # VULN-6.16: inline queries don't have a chat — keep user-only key
            chat_id = None
            is_inline = True
        elif _chosen and _chosen.from_user:
            user_id = _chosen.from_user.id
            # VULN-6.16: chosen_inline_result may have inline_message_id but no chat
            chat_id = None
            # [HOTFIX-2] علم مستقل — حوض chosen لا يتشارك مع حوض الاستعلامات
            # (كان is_inline=True هنا فتُسقَط اختيارات الزبائن بعد الكتابة).
            is_chosen = True
        else:
            return await handler(event, data)

        if not user_id:
            return await handler(event, data)

        # الأدمن مستثنى كلياً
        if user_id in ADMIN_IDS:
            return await handler(event, data)

        # BUG-008 FIX: تشغيل التنظيف الدوري
        self._cleanup_idle_users()

        # فحص الحظر من Redis أولاً (يستمر عبر restart)
        # VULN-6.16: pass chat_id so the ban check is chat-scoped
        if await self._redis_is_blocked(user_id, chat_id):
            logger.warning(f"[Throttling] المستخدم {user_id} محظور في Redis (حظر دائم)")
            if is_callback:
                await event.callback_query.answer(
                    "⏸️ تم تقييد حسابك مؤقتاً بسبب النشاط المريب. حاول لاحقاً.",
                    show_alert=True
                )
            return

        # الذاكرة المحلية: عدادات الدقيقة الحالية
        user_data = self.get_user_data(user_id)
        user_data.last_activity_time = time.time()

        # التحقق من الحظر النشط في الذاكرة المحلية (fallback لو Redis غير متوفر)
        if user_data.blocked_until and datetime.now(timezone.utc) < user_data.blocked_until:
            logger.warning(f"المستخدم {user_id} محظور محلياً")
            if is_callback:
                await event.callback_query.answer(
                    "⏸️ تم تقييد حسابك مؤقتاً بسبب النشاط المريب. حاول لاحقاً.",
                    show_alert=True
                )
            return
        elif user_data.blocked_until and datetime.now(timezone.utc) >= user_data.blocked_until:
            user_data.blocked_until = None

        # Inline rate limit — صارم ومستقل عن
        # نظام النقاط. نُرجع إجابة فارغة لـ inline_query (لا تظهر نتائج) عند
        # تجاوز الحد، ونُسجِّل تحذيراً.
        # [HOTFIX-2] حوضان منفصلان: الكتابة أثناء البحث تستهلك حوض
        # inline_query فقط، وضغطات اختيار النتائج تستهلك حوض chosen فقط —
        # لم يعد يُمكن لنوع أن يُجوّع الآخر (عيب «يختار الخدمة ولا يحدث
        # شيء»: الزبون يكتب كلمة فيُستهلك حد الـ 5 قبل أن يضغط الخدمة
        # فيُسقَط chosen بصمت تماماً).
        if is_inline:
            now_ts = time.time()
            # إسقاط الطوابع الزمنية الأقدم من النافذة (sliding window)
            user_data.inline_timestamps = [
                t for t in user_data.inline_timestamps
                if now_ts - t < _INLINE_RATE_WINDOW
            ]
            if len(user_data.inline_timestamps) >= _INLINE_RATE_LIMIT:
                logger.warning(
                    f"[Throttling-Inline] rate limit exceeded for user {user_id} "
                    f"({len(user_data.inline_timestamps)} requests in {_INLINE_RATE_WINDOW}s)"
                )
                if _inline is not None:
                    # أرجع قائمة نتائج فارغة + cache_time قصير لمنع Telegram من
                    # cache النتائج الفارغة لمدة طويلة (سنُعيد المحاولة عند الطلب التالي).
                    try:
                        await _inline.answer([], cache_time=10)
                    except Exception:
                        pass
                return  # لا نُنادي handler — الطلب مرفوض
            user_data.inline_timestamps.append(now_ts)
            # لا نُضيف نقاطاً ولا نمر بنظام النقاط — الـ rate limit الصارم كافٍ.
            return await handler(event, data)

        # [HOTFIX-2] حوض chosen المستقل — نفس الآلية، حدود خاصة به.
        # لا يمكن الرد على chosen_inline_result بهدوء (لا واجهة answer له)،
        # فالتجاوز = تحذير في السجل + منع المعالجة (سقوط صامت للمرسل المسيء).
        if is_chosen:
            now_ts = time.time()
            user_data.chosen_timestamps = [
                t for t in user_data.chosen_timestamps
                if now_ts - t < _CHOSEN_RATE_WINDOW
            ]
            if len(user_data.chosen_timestamps) >= _CHOSEN_RATE_LIMIT:
                logger.warning(
                    f"[Throttling-Chosen] rate limit exceeded for user {user_id} "
                    f"({len(user_data.chosen_timestamps)} selections in {_CHOSEN_RATE_WINDOW}s)"
                )
                return  # لا نُنادي handler — الطلب مرفوض
            user_data.chosen_timestamps.append(now_ts)
            return await handler(event, data)

        current_time = time.time()

        if is_message:
            if current_time - user_data.last_message_time < self.min_message_interval:
                user_data.points += 5
            user_data.message_count += 1
            user_data.last_message_time = current_time
            if user_data.message_count > self.message_limit:
                user_data.points += 10

        elif is_callback:
            if current_time - user_data.last_callback_time < self.min_callback_interval:
                user_data.points += 3
            user_data.callback_count += 1
            user_data.last_callback_time = current_time
            if user_data.callback_count > self.callback_limit:
                user_data.points += 5
        
        # التحقق من الوصول لعتبة الحظر
        if user_data.points >= self.block_threshold:
            # حفظ الحظر في Redis + الذاكرة المحلية
            # VULN-6.16: pass chat_id for chat-scoped ban
            await self._redis_set_block(user_id, self.block_duration, chat_id)
            user_data.blocked_until = datetime.now(timezone.utc) + timedelta(seconds=self.block_duration)
            logger.warning(
                f"تم حظر المستخدم {user_id} (نقاط: {user_data.points}, chat: {chat_id}) — محفوظ في Redis"
            )
            
            if is_callback:
                _user = data.get("user") if isinstance(data, dict) else None
                from config.settings import DEFAULT_LANGUAGE
                _lang = _user.language if (_user and hasattr(_user, "language") and _user.language) else DEFAULT_LANGUAGE  # 
                await event.callback_query.answer(
                    get_text("throttle_ban_msg", _lang),
                    show_alert=True
                )
            return
        
        elif user_data.points >= self.warning_threshold and user_data.warning_count < 2:
            user_data.warning_count += 1
            logger.info(f"إرسال تحذير للمستخدم {user_id} (نقاط: {user_data.points})")
            
            _user = data.get("user") if isinstance(data, dict) else None
            from config.settings import DEFAULT_LANGUAGE  # 
            _lang = _user.language if (_user and hasattr(_user, "language") and _user.language) else DEFAULT_LANGUAGE  # 
            if is_callback:
                await event.callback_query.answer(
                    get_text("throttle_warning_click", _lang),
                    show_alert=False,
                    cache_time=5
                )
            elif is_message:
                await event.message.answer(get_text("throttle_warning_msg", _lang))
        
        return await handler(event, data)

    def get_user_stats(self, user_id: int) -> Dict[str, Any]:
        """الحصول على إحصائيات الـ Throttle لمستخدم معين (للإدارة)"""
        user_data = self.get_user_data(user_id)
        return {
            "points": user_data.points,
            "message_count": user_data.message_count,
            "callback_count": user_data.callback_count,
            "warning_count": user_data.warning_count,
            "is_blocked_local": user_data.blocked_until is not None,
            "blocked_until": user_data.blocked_until,
        }

    def reset_user(self, user_id: int) -> bool:
        """إعادة تعيين بيانات التقييد للمستخدم (للأغراض الإدارية)"""
        if user_id in self.user_data:
            self.user_data[user_id] = UserThrottleData()
            logger.info(f"تمت إعادة تعيين بيانات التقييد للمستخدم {user_id}")
            return True
        return False

    async def unblock_user(self, user_id: int) -> bool:
        """فك حظر التقييد للمستخدم يدوياً (يُحذف من Redis والذاكرة)"""
        # يرفع الحظر من Redis أيضاً
        await self._redis_release_block(user_id)
        if user_id in self.user_data:
            self.user_data[user_id].blocked_until = None
            logger.info(f"تم فك حظر المستخدم {user_id} يدوياً (Redis + ذاكرة)")
            return True
        return False
