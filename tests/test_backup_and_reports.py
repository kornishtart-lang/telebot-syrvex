"""
tests/test_backup_and_reports.py
=================================
18 اختباراً مصنّفاً لنظام التقارير اليومية (خدمة المضيف):
  Unit        (U-01 → U-08) : وحدات مستقلة — لا DB، لا شبكة
  Integration (I-01 → I-06) : تفاعل الخدمة مع Bot/Scheduler/AnalyticsService
  E2E         (E-01 → E-04) : تدفق كامل من الجدولة إلى استلام الرسالة

[V4 Phase B / PLAN_V4 §Step B.5 — R15-enumerated split]
كان الملف يخلط موضوعين: تقارير المضيف (هنا) + اختبارات backup.sh
(Function F-01→F-04 + V5) التي انتقلت حرفياً إلى
ops/tests/test_backup_scripts.py مع انتقال السب-system إلى ops/ —
عدد الاختبارات الكلي محفوظ (18 هنا + 13 هناك).

التشغيل:
  pytest tests/test_backup_and_reports.py -v
  pytest tests/test_backup_and_reports.py -v -k "Unit"
  pytest tests/test_backup_and_reports.py -v -k "Integration"
  pytest tests/test_backup_and_reports.py -v -k "E2E"
"""
from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ══════════════════════════════════════════════════════════════════════════════
# FIXTURES
# ══════════════════════════════════════════════════════════════════════════════

@pytest.fixture
def full_stats() -> dict:
    """dict كامل كما تُعيده get_daily_control_report() فعلياً."""
    return {
        "new_users": 15,
        "total_orders": 42,
        "completed_orders": 38,
        "failed_orders": 4,
        "revenue": 127.50,
        "deposits_count": 10,
        "deposits_amount": 200.00,
        "net_balance_change": 72.50,
        "new_referrals_count": 6,
        "referral_commissions_amount": 5.25,
        "timestamp": datetime.now(timezone.utc),
    }


@pytest.fixture
def zero_stats() -> dict:
    """dict بقيم أصفار — يجب أن يُطلق تحذير all-zeros."""
    return {
        "new_users": 0,
        "total_orders": 0,
        "completed_orders": 0,
        "failed_orders": 0,
        "revenue": 0.0,
        "deposits_count": 0,
        "deposits_amount": 0.0,
        "net_balance_change": 0.0,
        "new_referrals_count": 0,
        "referral_commissions_amount": 0.0,
        "timestamp": datetime.now(timezone.utc),
    }


@pytest.fixture
def mock_bot() -> AsyncMock:
    bot = AsyncMock()
    bot.send_message = AsyncMock()
    return bot


@pytest.fixture
def mock_scheduler() -> MagicMock:
    scheduler = MagicMock()
    scheduler.add_job = MagicMock()
    return scheduler


# ══════════════════════════════════════════════════════════════════════════════
# UNIT TESTS — U-01 → U-08
# ══════════════════════════════════════════════════════════════════════════════

class TestUnit:
    """اختبارات الوحدة — لا DB، لا شبكة، لا Bot حقيقي."""

    # U-01
    def test_build_report_text_contains_required_sections(self, full_stats):
        """يجب أن يحتوي نص التقرير على جميع الأقسام الأساسية."""
        from services.daily_report_service import _build_report_text
        text = _build_report_text(full_stats)
        assert "📊" in text, "يجب أن يحتوي على emoji التقرير"
        assert "👥" in text, "يجب أن يحتوي على قسم المستخدمين"
        assert "📦" in text, "يجب أن يحتوي على قسم الطلبات"
        assert "💰" in text, "يجب أن يحتوي على قسم المالية"
        assert "🔗" in text, "يجب أن يحتوي على قسم الإحالات"

    # U-02
    def test_build_report_text_values_correct(self, full_stats):
        """يجب أن تظهر القيم الصحيحة في نص التقرير."""
        from services.daily_report_service import _build_report_text
        text = _build_report_text(full_stats)
        assert "15" in text,     "عدد المستخدمين الجدد يجب أن يظهر"
        assert "42" in text,     "إجمالي الطلبات يجب أن يظهر"
        assert "127.50" in text, "الإيرادات يجب أن تظهر"
        assert "200.00" in text, "الودائع يجب أن تظهر"
        assert "5.25" in text,   "العمولات يجب أن تظهر"

    # U-03
    def test_build_report_text_zero_warning_triggered(self, zero_stats):
        """يجب أن يظهر تحذير all-zeros عند القيم الصفرية."""
        from services.daily_report_service import _build_report_text
        text = _build_report_text(zero_stats)
        assert "⚠️" in text, "يجب أن يظهر تحذير all-zeros"
        assert "All zeros" in text or "كل القيم صفر" in text

    # U-04
    def test_build_report_text_zero_warning_not_triggered(self, full_stats):
        """يجب ألّا يظهر تحذير all-zeros عند وجود نشاط."""
        from services.daily_report_service import _build_report_text
        text = _build_report_text(full_stats)
        assert "All zeros" not in text
        assert "كل القيم صفر" not in text

    # U-05
    def test_build_report_text_positive_net_balance(self, full_stats):
        """net_balance_change موجب → يجب عرض 'فائض ودائع'."""
        from services.daily_report_service import _build_report_text
        full_stats["net_balance_change"] = 50.0
        text = _build_report_text(full_stats)
        assert "فائض ودائع" in text or "Deposit surplus" in text

    # U-06
    def test_build_report_text_negative_net_balance(self, full_stats):
        """net_balance_change سالب → يجب عرض 'استهلاك صافي'."""
        from services.daily_report_service import _build_report_text
        full_stats["net_balance_change"] = -30.0
        text = _build_report_text(full_stats)
        assert "استهلاك صافي" in text or "Net consumption" in text

    # U-07
    def test_build_report_text_missing_keys_default_to_zero(self):
        """المفاتيح المفقودة في dict يجب أن تُعالَج كـ 0 بلا استثناء."""
        from services.daily_report_service import _build_report_text
        sparse_stats = {"timestamp": datetime.now(timezone.utc)}
        text = _build_report_text(sparse_stats)
        # لا يجب أن يرمي KeyError
        assert "0" in text

    # U-08
    def test_expected_keys_matches_actual_analytics_return(self, full_stats):
        """EXPECTED_KEYS يجب أن تُطابق تماماً مفاتيح الدالة الفعلية."""
        from services.daily_report_service import EXPECTED_KEYS
        actual_keys = set(full_stats.keys())
        extra_in_expected = EXPECTED_KEYS - actual_keys
        missing_from_expected = actual_keys - EXPECTED_KEYS
        assert not extra_in_expected, (
            f"EXPECTED_KEYS تحتوي مفاتيح غير موجودة في الدالة الفعلية: {extra_in_expected}"
        )
        assert not missing_from_expected, (
            f"مفاتيح موجودة في الدالة الفعلية لكن غير مُدرجة في EXPECTED_KEYS: {missing_from_expected}"
        )


# ══════════════════════════════════════════════════════════════════════════════
# INTEGRATION TESTS — I-01 → I-06
# ══════════════════════════════════════════════════════════════════════════════

class TestIntegration:
    """اختبارات التكامل — تتحقق من تفاعل الخدمة مع Bot/Scheduler/AnalyticsService."""

    # I-01
    @pytest.mark.asyncio
    async def test_send_daily_report_calls_send_message_once(self, mock_bot, full_stats):
        """send_daily_report يجب أن يستدعي bot.send_message مرة واحدة عند النجاح."""
        with patch("services.daily_report_service.ADMIN_REPORT_CHANNEL_ID", 123456), \
             patch("services.daily_report_service.AnalyticsService.get_daily_control_report",
                   new=AsyncMock(return_value=full_stats)):
            from services.daily_report_service import send_daily_report
            await send_daily_report(mock_bot)
        mock_bot.send_message.assert_called_once()

    # I-02
    @pytest.mark.asyncio
    async def test_send_daily_report_skips_when_channel_zero(self, mock_bot):
        """send_daily_report يجب أن يتوقف عند ADMIN_REPORT_CHANNEL_ID = 0."""
        with patch("services.daily_report_service.ADMIN_REPORT_CHANNEL_ID", 0):
            from services.daily_report_service import send_daily_report
            await send_daily_report(mock_bot)
        mock_bot.send_message.assert_not_called()

    # I-03
    @pytest.mark.asyncio
    async def test_send_daily_report_sends_error_alert_on_empty_stats(self, mock_bot):
        """[V3] يجب إرسال إشعار خطأ عند إعادة dict فارغ من DB.

        الإصدار الحالي من daily_report_service يُرسل إشعار الخطأ إلى
        ADMIN_REPORT_CHANNEL_ID وإلى كل admin في ADMIN_IDS (defense-in-depth).
        نتحقق من أن إرسال واحد على الأقل تم، وأن النص يحوي 🚨.
        """
        with patch("services.daily_report_service.ADMIN_REPORT_CHANNEL_ID", 123456), \
             patch("services.daily_report_service.AnalyticsService.get_daily_control_report",
                   new=AsyncMock(return_value={})):
            from services.daily_report_service import send_daily_report
            await send_daily_report(mock_bot)
        assert mock_bot.send_message.call_count >= 1, "يجب إرسال إشعار خطأ واحد على الأقل"
        # كل استدعاء يجب أن يحوي 🚨 في النص
        for call_args in mock_bot.send_message.call_args_list:
            text = call_args.kwargs.get("text", "") or (str(call_args.args) if call_args.args else "")
            assert "🚨" in text, f"الإشعار لا يحوي 🚨: {text!r}"

    # I-04
    @pytest.mark.asyncio
    async def test_send_daily_report_does_not_raise_on_bot_exception(self, mock_bot, full_stats):
        """فشل bot.send_message يجب ألّا يؤثر على عمل البوت (يُلتقط كـ Exception)."""
        mock_bot.send_message.side_effect = Exception("Telegram API error")
        with patch("services.daily_report_service.ADMIN_REPORT_CHANNEL_ID", 123456), \
             patch("services.daily_report_service.AnalyticsService.get_daily_control_report",
                   new=AsyncMock(return_value=full_stats)):
            from services.daily_report_service import send_daily_report
            # يجب ألّا يُطلق استثناء
            await send_daily_report(mock_bot)

    # I-05
    def test_schedule_daily_tasks_registers_job(self, mock_scheduler, mock_bot):
        """schedule_daily_tasks يجب أن يُسجّل job واحدة بالمعاملات الصحيحة."""
        with patch("services.daily_report_service.ADMIN_REPORT_CHANNEL_ID", 123456):
            from services.daily_report_service import schedule_daily_tasks
            schedule_daily_tasks(mock_scheduler, mock_bot)
        mock_scheduler.add_job.assert_called_once()
        _, kwargs = mock_scheduler.add_job.call_args
        assert kwargs.get("id") == "daily_report"
        assert kwargs.get("replace_existing") is True
        assert kwargs.get("timezone") == "UTC"
        assert kwargs.get("hour") == 8
        assert kwargs.get("minute") == 0
        assert kwargs.get("misfire_grace_time") == 3600

    # I-06
    @pytest.mark.asyncio
    async def test_send_daily_report_logs_missing_keys_warning(
        self, mock_bot, full_stats, caplog
    ):
        """يجب تسجيل warning في logs عند وجود مفاتيح مفقودة في stats dict."""
        incomplete_stats = {k: v for k, v in full_stats.items() if k != "revenue"}
        with patch("services.daily_report_service.ADMIN_REPORT_CHANNEL_ID", 123456), \
             patch("services.daily_report_service.AnalyticsService.get_daily_control_report",
                   new=AsyncMock(return_value=incomplete_stats)):
            import logging
            with caplog.at_level(logging.WARNING, logger="services.daily_report_service"):
                from services.daily_report_service import send_daily_report
                await send_daily_report(mock_bot)
        assert any("مفاتيح مفقودة" in r.message for r in caplog.records), \
            "يجب تسجيل warning يذكر المفاتيح المفقودة"


# ══════════════════════════════════════════════════════════════════════════════
# E2E TESTS — E-01 → E-04
# ══════════════════════════════════════════════════════════════════════════════

class TestE2E:
    """
    اختبارات End-to-End — تدفق كامل من الجدولة وحتى استلام الرسالة في القناة.
    تحاكي الدورة الكاملة: Scheduler → send_daily_report → bot.send_message.
    """

    # E-01
    @pytest.mark.asyncio
    async def test_full_flow_normal_day(self, mock_bot, mock_scheduler, full_stats):
        """
        تدفق يوم عادي:
        schedule → job → AnalyticsService → _build_report_text → send_message
        """
        with patch("services.daily_report_service.ADMIN_REPORT_CHANNEL_ID", -1001234567890), \
             patch("services.daily_report_service.AnalyticsService.get_daily_control_report",
                   new=AsyncMock(return_value=full_stats)):
            from services.daily_report_service import schedule_daily_tasks, send_daily_report
            # الجدولة تُسجّل الـ job
            schedule_daily_tasks(mock_scheduler, mock_bot)
            mock_scheduler.add_job.assert_called_once()
            # تنفيذ الـ job يدوياً يُرسل التقرير
            await send_daily_report(mock_bot)
            mock_bot.send_message.assert_called_once()
            # التحقق من محتوى الرسالة
            call_kwargs = mock_bot.send_message.call_args.kwargs
            sent_text = call_kwargs.get("text", "")
            assert "127.50" in sent_text, "الإيرادات يجب أن تظهر في الرسالة النهائية"
            assert "parse_mode" in call_kwargs

    # E-02
    @pytest.mark.asyncio
    async def test_full_flow_zero_activity_day(self, mock_bot, mock_scheduler, zero_stats):
        """تدفق يوم بلا نشاط — يجب أن يُرسل التقرير مع تحذير all-zeros."""
        with patch("services.daily_report_service.ADMIN_REPORT_CHANNEL_ID", -1001234567890), \
             patch("services.daily_report_service.AnalyticsService.get_daily_control_report",
                   new=AsyncMock(return_value=zero_stats)):
            from services.daily_report_service import send_daily_report
            await send_daily_report(mock_bot)
        mock_bot.send_message.assert_called_once()
        sent_text = mock_bot.send_message.call_args.kwargs.get("text", "")
        assert "⚠️" in sent_text, "تحذير all-zeros يجب أن يصل في الرسالة"

    # E-03
    @pytest.mark.asyncio
    async def test_full_flow_db_failure_sends_alert(self, mock_bot, mock_scheduler):
        """تدفق فشل DB — يجب أن يُرسل إشعار خطأ للإدارة.

        الإصدار الحالي يُرسل للقناة + لكل admin في ADMIN_IDS.
        نتحقق من أن إرسال واحد على الأقل تم.
        """
        with patch("services.daily_report_service.ADMIN_REPORT_CHANNEL_ID", -1001234567890), \
             patch("services.daily_report_service.AnalyticsService.get_daily_control_report",
                   new=AsyncMock(return_value={})):
            from services.daily_report_service import send_daily_report
            await send_daily_report(mock_bot)
        assert mock_bot.send_message.call_count >= 1, "يجب إرسال إشعار خطأ واحد على الأقل"
        # بعض الاستدعاءات تمرر text كموضعي (positional) وبعضها كـ kwarg — نتحقق من الكل
        found_alert = False
        for c in mock_bot.send_message.call_args_list:
            text = c.kwargs.get("text", "") or (c.args[1] if len(c.args) > 1 else "")
            if "🚨" in text:
                found_alert = True
                break
        assert found_alert, "إشعار الخطأ يجب أن يحوي 🚨"

    # E-04
    @pytest.mark.asyncio
    async def test_full_flow_no_channel_configured(self, mock_bot, mock_scheduler, full_stats):
        """تدفق بلا channel — لا يُرسل أي شيء، لا يُطلق استثناء."""
        with patch("services.daily_report_service.ADMIN_REPORT_CHANNEL_ID", 0), \
             patch("services.daily_report_service.AnalyticsService.get_daily_control_report",
                   new=AsyncMock(return_value=full_stats)):
            from services.daily_report_service import send_daily_report
            await send_daily_report(mock_bot)
        mock_bot.send_message.assert_not_called()
