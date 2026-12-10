"""
tests/core/test_coverage_gap_v21.py — [v2.1 / Phase 10.5 / Step 10.5.7]

اختبارات حقيقية (لا تُضعَّف فيها الـ asserts) لإغلاق فجوة التغطية عبر الوحدات
المكتشف أنها 0% (PLAN_V2.1 §F-4):
  - utils/observability.py        (الأكبر: 110 stmts + 70 branches)
  - services/admin_notifier.py
  - services/notifications/admin.py + user.py
    (بعد BUGFIX v2.1: كانت تستورد من _shared.py غير الموجود — انظر تقرير المرحلة 10.5 المؤرشف؛
    سلسلة أدلة v2.1 أُحيلت للتقاعد بقرار المالك، ويُستعاد الملف من تاريخ git عند الوسم ``pre-phase-a``)
  - utils/i18n.py
  - فروع العتبة في services/notifications/_state.py (_NOTIFY_USER_ALERT_THRESHOLD)

قواعد: لا شبكة (sentry_sdk.init مُحاكى، LOG_CHANNEL_ID معطَّل)،
asyncio auto mode، MagicMock/AsyncMock كما في اصطلاح tests/core/.
"""
from __future__ import annotations

import logging
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import services.notifications._state as _notif_state
import utils.observability as observability
from services.notifications.admin import notify_admins
from services.notifications.user import notify_user
from utils.i18n import fetch_user_language, get_user_language


# ─────────────────────────────────────────────────────────────────────────────
# 1) utils/observability.py — setup_observability() فروع متغيرات البيئة
# ─────────────────────────────────────────────────────────────────────────────
class TestSetupObservability:
    """تغطية فروع APP_ENV/ENV/LOG_LEVEL/SENTRY_DSN في setup_observability."""

    def _last_processor(self):
        import structlog
        return structlog.get_config()["processors"][-1]

    def test_dev_mode_console_renderer(self, monkeypatch):
        """APP_ENV=development → ConsoleRenderer ملونة."""
        import structlog
        monkeypatch.setenv("APP_ENV", "development")
        monkeypatch.setenv("SENTRY_DSN", "")
        observability.setup_observability()
        assert isinstance(self._last_processor(), structlog.dev.ConsoleRenderer)

    def test_production_mode_json_renderer(self, monkeypatch):
        """APP_ENV=production → JSONRenderer (قابل للاستعلام في ELK)."""
        import structlog
        monkeypatch.setenv("APP_ENV", "production")
        monkeypatch.setenv("SENTRY_DSN", "")
        observability.setup_observability()
        assert isinstance(self._last_processor(), structlog.processors.JSONRenderer)

    def test_env_fallback_production(self, monkeypatch):
        """بدون APP_ENV: ENV=production fallback → JSONRenderer."""
        import structlog
        monkeypatch.delenv("APP_ENV", raising=False)
        monkeypatch.setenv("ENV", "production")
        monkeypatch.setenv("SENTRY_DSN", "")
        observability.setup_observability()
        assert isinstance(self._last_processor(), structlog.processors.JSONRenderer)

    def test_invalid_log_level_falls_back_to_info(self, monkeypatch):
        """LOG_LEVEL غير صالح → fallback إلى INFO (لا انفجار)."""
        monkeypatch.setenv("APP_ENV", "development")
        monkeypatch.setenv("LOG_LEVEL", "NOT_A_REAL_LEVEL")
        monkeypatch.setenv("SENTRY_DSN", "")
        observability.setup_observability()
        assert logging.getLogger().getEffectiveLevel() == logging.INFO

    def test_valid_log_level_debug(self, monkeypatch):
        """LOG_LEVEL=DEBUG صالح → يُطبَّق فعلاً."""
        monkeypatch.setenv("APP_ENV", "development")
        monkeypatch.setenv("LOG_LEVEL", "DEBUG")
        monkeypatch.setenv("SENTRY_DSN", "")
        observability.setup_observability()
        assert logging.getLogger().getEffectiveLevel() == logging.DEBUG

    def test_sentry_dsn_init_called_with_scrubbers(self, monkeypatch):
        """SENTRY_DSN مُعيَّن → sentry_sdk.init يُستدعى مع before_send scrubbers."""
        monkeypatch.setenv("APP_ENV", "development")
        monkeypatch.setenv("SENTRY_DSN", "https://key@example.com/1")
        with patch("sentry_sdk.init") as mock_init:
            observability.setup_observability()
        mock_init.assert_called_once()
        kwargs = mock_init.call_args.kwargs
        assert kwargs["dsn"] == "https://key@example.com/1"
        # [VULN-5.8] الـ scrubbers يجب أن يكونوا دوال هذا الملف بالذات
        assert kwargs["before_send"] is observability._sentry_before_send
        assert kwargs["before_send_transaction"] is observability._sentry_before_send_transaction

    def test_sentry_dsn_empty_skips_init(self, monkeypatch):
        """SENTRY_DSN فارغ → لا استدعاء لـ sentry_sdk.init (فرع التخطي)."""
        monkeypatch.setenv("APP_ENV", "development")
        monkeypatch.setenv("SENTRY_DSN", "")
        with patch("sentry_sdk.init") as mock_init:
            observability.setup_observability()
        mock_init.assert_not_called()

    def test_sentry_import_failure_is_soft(self, monkeypatch):
        """sentry_sdk غير مستورد → ImportError يُلتقط (تحذير فقط، لا انفجار)."""
        monkeypatch.setenv("APP_ENV", "development")
        monkeypatch.setenv("SENTRY_DSN", "https://key@example.com/1")
        with patch.dict(sys.modules, {"sentry_sdk": None}):
            observability.setup_observability()  # يجب ألا يرفع أي استثناء

    def test_structlog_import_failure_falls_back(self, monkeypatch):
        """structlog غير مستورد → fallback إلى logging.basicConfig (لا انفجار)."""
        monkeypatch.setenv("APP_ENV", "development")
        monkeypatch.setenv("SENTRY_DSN", "")
        with patch.dict(sys.modules, {"structlog": None}):
            observability.setup_observability()  # يجب ألا يرفع أي استثناء
        assert logging.getLogger().getEffectiveLevel() == logging.INFO


# ─────────────────────────────────────────────────────────────────────────────
# 2) utils/observability.py — _sentry_scrub (VULN-5.8)
# ─────────────────────────────────────────────────────────────────────────────
class TestSentryScrub:
    """دالة التنقية النقية _sentry_scrub — مفاتيح حساسة → [REDACTED]."""

    def test_sensitive_keys_redacted(self):
        data = {
            "x-api-key": "sk-123", "Authorization": "Bearer t", "Cookie": "sid=1",
            "bot_token": "111:abc", "database_url": "postgres://u:p@h/db",
            "password": "hunter2", "access_token": "at", "api_secret": "s",
        }
        out = observability._sentry_scrub(data)
        for key in data:
            assert out[key] == "[REDACTED]", f"{key} لم يُنقَّ"

    def test_case_insensitive_keys(self):
        out = observability._sentry_scrub({"X-Api-Key": "v", "AUTHORIZATION": "v"})
        assert out["X-Api-Key"] == "[REDACTED]"
        assert out["AUTHORIZATION"] == "[REDACTED]"

    def test_heuristic_substring_keys(self):
        """أي مفتاح يحوي key/secret/password/token/api → يُنقَّ (CVE-2025-28587)."""
        out = observability._sentry_scrub(
            {"MY_PROXY_KEY": 1, "client_secret_x": 2, "session_token": 3, "my_api": 4}
        )
        assert all(v == "[REDACTED]" for v in out.values())

    def test_nested_dicts_and_lists(self):
        data = {"outer": {"inner": [{"token": "t"}, "plain"], "safe": "ok"}
                }
        out = observability._sentry_scrub(data)
        assert out["outer"]["inner"][0]["token"] == "[REDACTED]"
        assert out["outer"]["safe"] == "ok"

    def test_scalars_pass_through(self):
        assert observability._sentry_scrub(42) == 42
        assert observability._sentry_scrub(None) is None
        assert observability._sentry_scrub(True) is True
        # نص نظيف يمر كما هو (عبر redact_all)
        assert observability._sentry_scrub("hello clean world") == "hello clean world"

    def test_never_raises_on_weird_objects(self):
        """الضمان: الدالة لا ترفع أبدًا مهما كان المدخل."""
        class Weird:
            def __getattr__(self, name):
                raise RuntimeError("boom")
        weird = Weird()
        assert observability._sentry_scrub(weird) is weird


# ─────────────────────────────────────────────────────────────────────────────
# 3) utils/observability.py — before_send hooks
# ─────────────────────────────────────────────────────────────────────────────
class TestSentryBeforeSend:
    """_sentry_before_send / _sentry_before_send_transaction."""

    def test_event_fully_scrubbed(self):
        event = {
            "request": {
                "headers": {"Authorization": "Bearer x", "X-Api-Key": "k", "User-Agent": "ua"},
                "query_string": "a=1",
                "data": {"api_key": "k", "nested": {"token": "t"}},
            },
            "breadcrumbs": {"values": [{"data": {"secret": "s"}}, {"data": "not-a-dict"}]},
            "extra": {"bot_token": "111:abc", "count": 7},
            "exception": {
                "values": [
                    {"stacktrace": {"frames": [{"vars": {"password": "p", "x": 1}}]}}
                ]
            },
        }
        out = observability._sentry_before_send(event, hint=None)
        assert out["request"]["headers"]["Authorization"] == "[REDACTED]"
        assert out["request"]["headers"]["X-Api-Key"] == "[REDACTED]"
        assert out["request"]["headers"]["User-Agent"] == "ua"
        assert out["request"]["data"]["api_key"] == "[REDACTED]"
        assert out["request"]["data"]["nested"]["token"] == "[REDACTED]"
        assert out["breadcrumbs"]["values"][0]["data"]["secret"] == "[REDACTED]"
        assert out["extra"]["bot_token"] == "[REDACTED]"
        assert out["extra"]["count"] == 7
        assert out["exception"]["values"][0]["stacktrace"]["frames"][0]["vars"]["password"] == "[REDACTED]"

    def test_non_dict_event_passthrough(self):
        assert observability._sentry_before_send("not-a-dict", None) == "not-a-dict"
        assert observability._sentry_before_send(None, None) is None

    def test_environment_dict_scrubbed(self):
        event = {"environment": {"SENTRY_KEY": "k", "plain": "v"}}
        out = observability._sentry_before_send(event, None)
        assert out["environment"]["SENTRY_KEY"] == "[REDACTED]"
        assert out["environment"]["plain"] == "v"

    def test_scatcher_failure_returns_event_unmodified(self):
        """أي انفجار داخلي → الحدث يُعاد كما هو (لا يُفقد الخطأ أبدًا)."""
        class ExplodingDict(dict):
            def __getitem__(self, key):
                raise RuntimeError("boom")
        event = ExplodingDict({"request": "x"})
        out = observability._sentry_before_send(event, None)
        assert out is event

    def test_transaction_event_scrubbed(self):
        event = {
            "request": {"headers": {"Cookie": "sid=1", "Accept": "*/*"}},
            "extra": {"refresh_token": "rt"},
        }
        out = observability._sentry_before_send_transaction(event, None)
        assert out["request"]["headers"]["Cookie"] == "[REDACTED]"
        assert out["request"]["headers"]["Accept"] == "*/*"
        assert out["extra"]["refresh_token"] == "[REDACTED]"

    def test_transaction_non_dict_passthrough(self):
        assert observability._sentry_before_send_transaction(12345, None) == 12345


# ─────────────────────────────────────────────────────────────────────────────
# 4) services/admin_notifier.py — Singleton injector
# ─────────────────────────────────────────────────────────────────────────────
class TestAdminNotifier:
    """set_admin_notifier_bot / _get_admin_notifier_bot."""

    def setup_method(self):
        # عزل: إعادة الحالة الافتراضية قبل كل اختبار
        from services import admin_notifier
        admin_notifier._admin_notifier_bot = None

    def test_default_is_none(self):
        from services.admin_notifier import _get_admin_notifier_bot
        assert _get_admin_notifier_bot() is None

    def test_set_then_get_returns_same_object(self):
        from services.admin_notifier import set_admin_notifier_bot, _get_admin_notifier_bot
        bot = MagicMock(name="bot-1")
        set_admin_notifier_bot(bot)
        assert _get_admin_notifier_bot() is bot

    def test_reinjection_replaces(self):
        from services.admin_notifier import set_admin_notifier_bot, _get_admin_notifier_bot
        first, second = MagicMock(name="bot-1"), MagicMock(name="bot-2")
        set_admin_notifier_bot(first)
        set_admin_notifier_bot(second)
        assert _get_admin_notifier_bot() is second
        assert _get_admin_notifier_bot() is not first


# ─────────────────────────────────────────────────────────────────────────────
# 5) services/notifications/admin.py + user.py — الواجهتان (بعد BUGFIX _shared)
# ─────────────────────────────────────────────────────────────────────────────
class TestNotificationsFacades:
    """الواجهتان المنطقيتان تستوردان وتُعيدان تصدير الرموز الصحيحة."""

    def test_admin_facade_reexports(self):
        import services.notifications.admin as admin_facade
        from services.notifications._service import NotificationService
        from services.notifications._state import (
            NotificationPriority, _PRIORITY_MAX_RETRIES,
            get_notify_admins_metrics, reset_notify_admins_metrics,
        )
        assert admin_facade.NotificationService is NotificationService
        assert admin_facade.NotificationPriority is NotificationPriority
        assert admin_facade._PRIORITY_MAX_RETRIES is _PRIORITY_MAX_RETRIES
        assert admin_facade.get_notify_admins_metrics is get_notify_admins_metrics
        assert admin_facade.reset_notify_admins_metrics is reset_notify_admins_metrics
        # aliases مرتبطة بالـ staticmethods الفعلية
        assert admin_facade.notify_admins is NotificationService.notify_admins
        from services.notification_admin_alerts import _notify_admins_critical_failure
        assert admin_facade._notify_admins_critical_failure is _notify_admins_critical_failure

    def test_user_facade_reexports(self):
        import services.notifications.user as user_facade
        from services.notifications._service import NotificationService, notification_service
        from services.notifications._state import (
            get_notify_user_failures, reset_notify_user_failures, flush_log_tasks,
        )
        assert user_facade.NotificationService is NotificationService
        assert user_facade.notification_service is notification_service
        assert user_facade.get_notify_user_failures is get_notify_user_failures
        assert user_facade.reset_notify_user_failures is reset_notify_user_failures
        assert user_facade.flush_log_tasks is flush_log_tasks
        assert user_facade.notify_user is NotificationService.notify_user

    async def test_notify_admins_with_mocked_bot(self):
        """notify_admins مع bot مُحاكى: يرسل لكل admin ويعيد عدد النجاحات."""
        bot = MagicMock(name="bot")
        bot.send_message = AsyncMock(return_value=MagicMock())
        sent = await notify_admins(bot, "hello admins", admin_ids=[111, 222])
        assert sent == 2
        assert bot.send_message.await_count == 2
        texts = [c.kwargs.get("text") for c in bot.send_message.await_args_list]
        assert texts == ["hello admins", "hello admins"]

    async def test_notify_user_success_resets_failure_counter(self):
        """notify_user ناجح → True وإرسال بالنص الصحيح + تصفير عداد الفشل."""
        _notif_state._notify_user_failures = 3
        bot = MagicMock(name="bot")
        bot.send_message = AsyncMock(return_value=MagicMock())
        ok = await notify_user(bot, 999, "مرحبًا")
        assert ok is True
        assert bot.send_message.await_count == 1
        assert bot.send_message.await_args.kwargs["chat_id"] == 999
        assert bot.send_message.await_args.kwargs["text"] == "مرحبًا"
        assert _notif_state.get_notify_user_failures() == 0

    async def test_notify_user_failure_increments_counter(self):
        """notify_user فاشل → False (fail-open) وعداد الفشل يرتفع."""
        _notif_state.reset_notify_user_failures()
        bot = MagicMock(name="bot")
        bot.send_message = AsyncMock(side_effect=RuntimeError("network down"))
        ok = await notify_user(bot, 999, "hi")
        assert ok is False
        assert _notif_state.get_notify_user_failures() == 1
        _notif_state.reset_notify_user_failures()

    async def test_consecutive_failure_threshold_alert_once(self, monkeypatch, caplog):
        """عتبة _NOTIFY_USER_ALERT_THRESHOLD: تنبيه واحد عند ==50 ولا شيء قبلها/بعدها."""
        # عزل الشبكة: لا LOG_CHANNEL ولا BOT token في بيئة الاختبار
        monkeypatch.setattr(_notif_state, "LOG_CHANNEL_ID", None)
        _notif_state.reset_notify_user_failures()

        # 49 → لا تنبيه (فرع < threshold)
        _notif_state._notify_user_failures = _notif_state._NOTIFY_USER_ALERT_THRESHOLD - 1
        await _notif_state._maybe_alert_consecutive_failures()

        # 50 → تنبيه حرج مرة واحدة (فرع == threshold)
        _notif_state._notify_user_failures = _notif_state._NOTIFY_USER_ALERT_THRESHOLD
        with caplog.at_level(logging.CRITICAL):
            await _notif_state._maybe_alert_consecutive_failures()
        assert any(
            "consecutive times" in r.message for r in caplog.records if r.levelno == logging.CRITICAL
        ), "كان يجب تسجيل تنبيه CRITICAL عند بلوغ العتبة"

        # 51 → لا تكرار للتنبيه (فرع > threshold)
        caplog.clear()
        _notif_state._notify_user_failures = _notif_state._NOTIFY_USER_ALERT_THRESHOLD + 1
        await _notif_state._maybe_alert_consecutive_failures()
        assert not [
            r for r in caplog.records
            if r.levelno == logging.CRITICAL and "consecutive times" in r.message
        ], "لا يجب تكرار التنبيه بعد العتبة"
        _notif_state.reset_notify_user_failures()


# ─────────────────────────────────────────────────────────────────────────────
# 6) utils/i18n.py — نقطة الاستيراد الموحدة
# ─────────────────────────────────────────────────────────────────────────────
class TestI18nFacade:
    """utils.i18n يعيد تصدير الدالتين الموحدتين من مصادرهما."""

    def test_imports_resolve_and_all_matches(self):
        import utils.i18n as i18n
        import utils.translations
        import utils.user_lang
        assert callable(get_user_language)
        assert callable(fetch_user_language)
        assert i18n.__all__ == ["get_user_language", "fetch_user_language"]
        # نفس هوية الدوال الأصلية (re-export فقط — لا نسخ)
        assert i18n.get_user_language is utils.translations.get_user_language
        assert i18n.fetch_user_language is utils.user_lang.fetch_user_language

    def test_get_user_language_fallback_default(self):
        """get_user_language لمستخدم بلا لغة مخزنة → fallback 'ar'."""
        user = MagicMock()
        user.language = None
        assert get_user_language(user) == "ar"
