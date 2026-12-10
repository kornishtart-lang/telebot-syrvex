"""
tests/proxy/test_notifications_doc02.py — اختبارات TASK-2.4 (الإشعارات).

DOC 02 TASK-2.4 تتطلب 4 اختبارات:
- test_notify_user_retries_after_retry_after
- test_notify_admins_parallel
- test_log_to_channel_tracked
- test_flush_log_tasks_before_shutdown

الاختبارات تتحقق من:
1. notify_user يعيد المحاولة بعد TelegramRetryAfter (3 retries).
2. notify_admins يرسل بالتوازي (asyncio.gather + Semaphore(3)).
3. log_to_channel يُتتبَّع في _log_tasks.
4. flush_log_tasks ينتظر كل المهام المعلَّقة.
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch


from aiogram.exceptions import TelegramRetryAfter, TelegramForbiddenError, TelegramBadRequest


def _make_method():
    """ينشئ TelegramMethod وهمي لاستخدامه في استثناءات aiogram (التي تتطلب method)."""
    method = MagicMock()
    method.__name__ = "TestMethod"
    return method


class TestNotifyUserRetryAfter:
    """TASK-2.4 / N-P1-3: notify_user يعيد المحاولة بعد RetryAfter."""

    async def test_notify_user_retries_after_retry_after(self):
        """RetryAfter يُعالَج بإعادة المحاولة (3 محاولات)."""
        from services.notification_service import NotificationService

        bot = MagicMock()
        method = _make_method()
        # المحاولة الأولى: RetryAfter مع retry_after=0.1 (سريع للاختبار)
        # المحاولة الثانية: نجاح
        bot.send_message = AsyncMock(
            side_effect=[
                TelegramRetryAfter(method=method, message="rate limited", retry_after=0.1),
                None,  # success — AsyncMock يرجع None افتراضياً
            ]
        )

        # patch asyncio.sleep لتسريع الاختبار
        with patch("services.notification_service.asyncio.sleep", new=AsyncMock()):
            result = await NotificationService.notify_user(bot, 123, "test")

        assert result is True, "notify_user يجب أن ينجح بعد retry"
        assert bot.send_message.call_count == 2, "يجب أن تكون هناك محاولتان"

    async def test_notify_user_returns_false_after_3_retries(self):
        """لو استمر RetryAfter 3 مرات، نُرجع False."""
        from services.notification_service import NotificationService, reset_notify_user_failures

        bot = MagicMock()
        method = _make_method()
        bot.send_message = AsyncMock(
            side_effect=TelegramRetryAfter(method=method, message="rate limited", retry_after=0.1)
        )

        reset_notify_user_failures()  # تنظيف قبل الاختبار
        with patch("services.notification_service.asyncio.sleep", new=AsyncMock()):
            result = await NotificationService.notify_user(bot, 123, "test")

        assert result is False, "بعد 3 retries فاشلة، يجب أن نُرجع False"
        assert bot.send_message.call_count == 3, "يجب أن تكون هناك 3 محاولات"

    async def test_notify_user_forbidden_returns_false(self):
        """لو المستخدم حظر البوت (TelegramForbiddenError)، نُرجع False فوراً."""
        from services.notification_service import NotificationService, reset_notify_user_failures

        bot = MagicMock()
        method = _make_method()
        bot.send_message = AsyncMock(
            side_effect=TelegramForbiddenError(method=method, message="Forbidden: bot was blocked by the user")
        )

        reset_notify_user_failures()
        result = await NotificationService.notify_user(bot, 123, "test")

        assert result is False
        assert bot.send_message.call_count == 1, "Forbidden لا يجب أن يُعيد المحاولة"


class TestNotifyAdminsParallel:
    """TASK-2.4 / N-P1-4: notify_admins بالتوازي."""

    async def test_notify_admins_parallel(self):
        """notify_admins يرسل بالتوازي (3 في وقت واحد)."""
        from services.notification_service import NotificationService

        bot = MagicMock()
        # تتبُّع التزامن: نسجّل وقت بدء كل استدعاء ونتحقق أنها متداخلة.
        call_times = []

        async def _slow_send(chat_id, text, parse_mode=None, reply_markup=None):
            call_times.append(("start", chat_id, asyncio.get_event_loop().time()))
            await asyncio.sleep(0.05)  # 50ms لكل استدعاء
            call_times.append(("end", chat_id, asyncio.get_event_loop().time()))

        bot.send_message = _slow_send

        admin_ids = [1, 2, 3, 4, 5]
        # لو تسلسلي: 5 × 50ms = 250ms. لو بالتوازي (3): ~100ms (موجتين).
        start = asyncio.get_event_loop().time()
        with patch("services.notification_service.ADMIN_IDS", admin_ids):
            success_count = await NotificationService.notify_admins(bot, "test")
        elapsed = asyncio.get_event_loop().time() - start

        assert success_count == 5, f"كل 5 إرسالات يجب أن تنجح، حصلنا على: {success_count}"
        # لو بالتوازي، يجب أن يكون أقل من 250ms (التسلسلي). نتحقق أنه < 200ms.
        # (نعطي هامش 50ms للأخطاء.)
        assert elapsed < 0.20, f"الإرسال بالتوازي يجب أن يكون سريعاً، استغرق: {elapsed:.3f}s"

    async def test_notify_admins_returns_success_count(self):
        """notify_admins يُرجع عدد النجاحات (للتوافق مع الكود القديم)."""
        from services.notification_service import NotificationService

        bot = MagicMock()
        method = _make_method()
        # 2 نجاح + 1 فشل (Forbidden)
        async def _send(chat_id, text, parse_mode=None, reply_markup=None):
            if chat_id == 3:
                raise TelegramForbiddenError(method=method, message="blocked")
        bot.send_message = _send

        admin_ids = [1, 2, 3]
        with patch("services.notification_service.ADMIN_IDS", admin_ids):
            success_count = await NotificationService.notify_admins(bot, "test")

        assert success_count == 2, f"2 نجاح متوقع، حصلنا على: {success_count}"

    async def test_notify_admins_empty_list_returns_zero(self):
        """لو admin_ids فارغة، نُرجع 0."""
        from services.notification_service import NotificationService

        bot = MagicMock()
        bot.send_message = AsyncMock()

        with patch("services.notification_service.ADMIN_IDS", []):
            success_count = await NotificationService.notify_admins(bot, "test")

        assert success_count == 0
        bot.send_message.assert_not_called()


class TestLogToChannelTracked:
    """TASK-2.4 / N-P1-5: log_to_channel يُتتبَّع في _log_tasks."""

    async def test_log_to_channel_tracked(self):
        """log_to_channel مهامها تُتتبَّع ويمكن انتظارها."""
        from services.notification_service import (
            NotificationService,
            _log_tasks,
        )

        bot = MagicMock()
        bot.send_message = AsyncMock()

        # تنظيف الـ set قبل الاختبار
        _log_tasks.clear()

        with patch("services.notification_service.LOG_CHANNEL_ID", 12345):
            await NotificationService.log_to_channel(bot, "test log")

        # الـ task يجب أن يكون في الـ set (لم يكتمل بعد)
        assert len(_log_tasks) >= 1, "المهمة يجب أن تكون في _log_tasks"

        # انتظر اكتمالها
        await asyncio.sleep(0.05)

        # بعد الاكتمال، يجب أن تُزال من الـ set (done_callback)
        # نعطي time للأحداث
        for _ in range(10):
            await asyncio.sleep(0.01)
            if len(_log_tasks) == 0:
                break
        assert len(_log_tasks) == 0, "المهمة يجب أن تُزال من _log_tasks بعد الاكتمال"
        bot.send_message.assert_called_once()

    async def test_log_to_channel_no_channel_id_returns_early(self):
        """لو LOG_CHANNEL_ID غير مُهيَّأ، لا يُنشئ task."""
        from services.notification_service import NotificationService, _log_tasks

        bot = MagicMock()
        _log_tasks.clear()

        with patch("services.notification_service.LOG_CHANNEL_ID", 0):
            await NotificationService.log_to_channel(bot, "test")

        assert len(_log_tasks) == 0, "لا يجب إنشاء task لو LOG_CHANNEL_ID=0"
        bot.send_message.assert_not_called()


class TestFlushLogTasks:
    """TASK-2.4 / N-P1-5: flush_log_tasks ينتظر كل المهام المعلَّقة."""

    async def test_flush_log_tasks_before_shutdown(self):
        """flush_log_tasks ينتظر كل المهام المعلَّقة."""
        from services.notification_service import (
            NotificationService,
            flush_log_tasks,
            _log_tasks,
        )

        bot = MagicMock()
        bot.send_message = AsyncMock()

        _log_tasks.clear()

        with patch("services.notification_service.LOG_CHANNEL_ID", 12345):
            # أنشئ 3 مهام معلَّقة
            await NotificationService.log_to_channel(bot, "log 1")
            await NotificationService.log_to_channel(bot, "log 2")
            await NotificationService.log_to_channel(bot, "log 3")

        # يجب أن تكون هناك مهام معلَّقة
        assert len(_log_tasks) >= 1, "يجب أن تكون هناك مهام معلَّقة"

        # flush_log_tasks يجب أن ينتظرها كلها
        await flush_log_tasks()

        # بعد flush، الـ set يجب أن يكون فارغاً (أو شبه فارغ — done_callback قد يتأخر)
        for _ in range(10):
            await asyncio.sleep(0.01)
            if len(_log_tasks) == 0:
                break
        assert len(_log_tasks) == 0, "flush_log_tasks يجب أن ينتظر كل المهام"
        assert bot.send_message.call_count == 3, f"3 إرسالات متوقعة، حصلنا على: {bot.send_message.call_count}"

    async def test_flush_log_tasks_no_pending_is_noop(self):
        """flush_log_tasks آمنة للاستدعاء بدون مهام معلَّقة (no-op)."""
        from services.notification_service import flush_log_tasks, _log_tasks

        _log_tasks.clear()
        # يجب ألا يفشل أو ينتظر
        await flush_log_tasks()
        assert len(_log_tasks) == 0


class TestNotifyUserFailureTracking:
    """TASK-2.10 / P1-13: تتبُّع فشل notify_user."""

    async def test_notify_user_failure_counter_increments(self):
        """كل فشل notify_user يزيد العداد."""
        from services.notification_service import (
            NotificationService,
            get_notify_user_failures,
            reset_notify_user_failures,
        )

        bot = MagicMock()
        method = _make_method()
        bot.send_message = AsyncMock(
            side_effect=TelegramBadRequest(method=method, message="bad request")
        )

        reset_notify_user_failures()
        assert get_notify_user_failures() == 0

        await NotificationService.notify_user(bot, 123, "test")
        assert get_notify_user_failures() == 1

        await NotificationService.notify_user(bot, 123, "test")
        assert get_notify_user_failures() == 2

    async def test_notify_user_failure_counter_resets_on_success(self):
        """النجاح يُعيد تعيين عداد الفشل لـ 0."""
        from services.notification_service import (
            NotificationService,
            get_notify_user_failures,
            reset_notify_user_failures,
        )

        bot = MagicMock()
        method = _make_method()
        # فشل ثم نجاح
        bot.send_message = AsyncMock(
            side_effect=[TelegramBadRequest(method=method, message="bad"), None]
        )

        reset_notify_user_failures()
        await NotificationService.notify_user(bot, 123, "test")
        assert get_notify_user_failures() == 1

        await NotificationService.notify_user(bot, 123, "test")
        assert get_notify_user_failures() == 0, "النجاح يجب أن يُعيد التعيين لـ 0"

