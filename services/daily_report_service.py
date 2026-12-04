"""
daily_report_service.py — خدمة التقرير اليومي V3
يرسل ملخصاً إحصائياً كل 24 ساعة لقناة ADMIN_REPORT_CHANNEL_ID.

V3 changes:
  - إرسال إشعار خطأ للـ admin عند فشل قراءة DB (بدلاً من الفشل الصامت)
  - رسالة warning مُحسَّنة مع المفاتيح المتاحة فعلياً للتشخيص السريع
  - توثيق كامل لمعنى net_balance_change داخل التقرير

[V4 Phase E / PLAN_V4 §Step E.1–E.2]:
  - ترويسة التقرير تحمل هوية النشر: [DEPLOYMENT_ID] + CUSTOMER_LABEL
    (بيانات وصفية فقط — R-E2؛ أساس الأسطول، V-2).
  - يُلحق قسم 🩺 صحة التشغيل | Ops Health في نهاية التقرير
    (services/ops_health_service.py) — فشل بنائه لا يُسقط التقرير أبداً.

 تنبيه الخطأ الآن يصل لـ ADMIN_IDS عبر DM إضافية —
قبل هذا الإصلاح، الإشعار كان يُرسَل لنفس ADMIN_REPORT_CHANNEL_ID التي قد تكون
هي نفسها معطلة (سبب الفشل الأصلي). الآن навстрًا لمسارَين متوازيَين:
قناة التقارير + DM لكل أدمن في ADMIN_IDS، لضمان وصول التنبيه.
"""
import asyncio
import logging
from datetime import datetime, timezone
from aiogram import Bot
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from config.settings import (
    ADMIN_REPORT_CHANNEL_ID,
    ADMIN_IDS,
    CUSTOMER_LABEL,
    DEPLOYMENT_ID,
)
from services.analytics_service import AnalyticsService

logger = logging.getLogger(__name__)


async def _notify_admins_dm(bot: Bot, text: str) -> None:
    """ إرسال نص لكل أدمن في ADMIN_IDS عبر DM.

    تجاهل الأخطاء (مثلاً أدمن لم يبدأ البوت بعد، أو حظر البوت) حتى لا
    نُسقط الإشعارات الأخرى. المهلة الكلية محدودة بـ asyncio.gather.
    """
    if not ADMIN_IDS:
        return
    async def _send_one(admin_id: int) -> None:
        try:
            await asyncio.wait_for(
                bot.send_message(admin_id, text, parse_mode="HTML"),
                timeout=5.0,
            )
        except Exception as e:
            logger.warning(f"[DailyReport] Failed to DM admin {admin_id}: {e}")
    await asyncio.gather(*[_send_one(aid) for aid in ADMIN_IDS], return_exceptions=True)

# ── المفاتيح التي تُعيدها get_daily_control_report() فعلياً ──────────────────
# مأخوذة مباشرة من analytics_service.py — تحديث هنا إذا تغيّرت الدالة
EXPECTED_KEYS = {
    'new_users',
    'total_orders',
    'completed_orders',
    'failed_orders',
    'revenue',
    'deposits_count',
    'deposits_amount',
    'net_balance_change',
    'new_referrals_count',
    'referral_commissions_amount',
    'timestamp',          # الدالة الفعلية تُعيد هذا المفتاح دائماً
}


def _build_report_text(stats: dict) -> str:
    """يبني نص HTML منسق ثنائي اللغة من dict التقرير."""
    now_utc_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    # [V4 Phase E / §Step E.1] سطر هوية النشر في ترويسة التقرير —
    # مع أسطول من نشرات N لا يمكن تمييز هضم نشرٍ عن آخر بدونه (V-2).
    # الهوية بيانات وصفية فقط (R-E2): المعرّف دائماً، والاسم عند تعيينه.
    identity_line = f"🏷️ [{DEPLOYMENT_ID}]"
    if CUSTOMER_LABEL:
        identity_line += f" — {CUSTOMER_LABEL}"

    # تحذير all-zeros (احتمال مشكلة في DB)
    total_activity = (
        stats.get('new_users', 0)
        + stats.get('total_orders', 0)
        + stats.get('deposits_count', 0)
    )
    zero_warning = ""
    if total_activity == 0:
        zero_warning = (
            "\n⚠️ كل القيم صفر — قد تكون هناك مشكلة في قراءة البيانات\n"
            "⚠️ All zeros — possible data read issue\n"
        )

    # net_balance_change = ودائع العملاء − قيمة مشترياتهم المكتملة
    # موجب = عملاء أودعوا أكثر مما استهلكوا (رصيد معلّق غير مُحوَّل لإيراد)
    # سالب = الإيرادات استنزفت أكثر من الودائع الجديدة في هذه الفترة
    net_val = stats.get('net_balance_change', 0)
    net_label    = "فائض ودائع"     if net_val >= 0 else "استهلاك صافي"
    net_label_en = "Deposit surplus" if net_val >= 0 else "Net consumption"

    return (
        f"📊 التقرير اليومي | Daily Report\n"
        f"{identity_line}\n"
        f"📅 {now_utc_str}\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"{zero_warning}"
        f"\n👥 المستخدمون | Users\n"
        f"  • جدد (24س) | New (24h): {stats.get('new_users', 0)}\n"
        f"\n📦 الطلبات | Orders\n"
        f"  • الإجمالي | Total: {stats.get('total_orders', 0):,}\n"
        f"  • مكتملة | Completed: {stats.get('completed_orders', 0)}\n"
        f"  • فاشلة | Failed: {stats.get('failed_orders', 0)}\n"
        f"\n💰 المالية | Finance\n"
        f"  • الإيرادات | Revenue: ${stats.get('revenue', 0):.2f}\n"
        f"  • الودائع | Deposits ({stats.get('deposits_count', 0)}): "
        f"${stats.get('deposits_amount', 0):.2f}\n"
        f"  • {net_label} | {net_label_en}: ${net_val:.2f}\n"
        f"  (الودائع − المشتريات | Deposits − Purchases)\n"
        f"\n🔗 الإحالات | Referrals\n"
        f"  • إحالات جديدة | New: {stats.get('new_referrals_count', 0)}\n"
        f"  • عمولات | Commissions: "
        f"${stats.get('referral_commissions_amount', 0):.2f}\n"
    )


async def send_daily_report(bot: Bot) -> None:
    """
    يُستدعى من Scheduler كل 24 ساعة.
    فشل الإرسال لا يؤثر على عمل البوت — كل خطأ يُسجَّل فقط.
    [V3] عند فشل DB يُرسل إشعار خطأ للـ admin بدلاً من الفشل الصامت.
    """
    if not ADMIN_REPORT_CHANNEL_ID:
        logger.warning(
            "[DailyReport] ADMIN_REPORT_CHANNEL_ID = 0 أو غير محدد في .env — "
            "تم تخطي التقرير. أضف ADMIN_REPORT_CHANNEL_ID في .env لتفعيل التقارير."
        )
        return

    try:
        stats = await AnalyticsService.get_daily_control_report(hours=24)
        if not stats:
            logger.error(
                "[DailyReport] get_daily_control_report() أعادت dict فارغاً — "
                "مشكلة في قراءة DB. تحقق من logs الـ analytics_service."
            )
            # [V3] إرسال إشعار خطأ للـ admin بدلاً من الفشل الصامت
            # إرسال تنبيه DM متوازٍ لكل أدمن في ADMIN_IDS
            # تحسباً لتعطل قناة التقارير نفسها (سبب الفشل الأصلي قد يكون في القناة).
            error_text = (
                "🚨 خطأ في التقرير اليومي | Daily Report Error\n"
                "━━━━━━━━━━━━━━━━━━━━━\n"
                "❌ فشل جلب بيانات التقرير من قاعدة البيانات.\n"
                "❌ Failed to fetch report data from database.\n\n"
                "🔍 تحقق من: docker logs telegram_shop_bot | grep analytics"
            )
            try:
                await bot.send_message(
                    chat_id=ADMIN_REPORT_CHANNEL_ID,
                    text=error_text,
                    parse_mode="HTML",
                )
            except Exception as chan_err:
                logger.error(f"[DailyReport] فشل إرسال إشعار الخطأ للقناة: {chan_err}")
            await _notify_admins_dm(bot, error_text)
            return

        # تحذير في log لو ظهرت مفاتيح غير متوقعة (لا يوقف الإرسال)
        missing_keys = EXPECTED_KEYS - set(stats.keys())
        if missing_keys:
            logger.warning(
                f"[DailyReport] مفاتيح مفقودة: {missing_keys} — "
                f"ستظهر كـ 0 في التقرير. "
                f"المفاتيح المتاحة فعلياً: {sorted(stats.keys())}"
            )

        report_text = _build_report_text(stats)

        # [V4 Phase E / §Step E.2] 🩺 صحة التشغيل | Ops Health — قسم صحة
        # التشغيل من الأسطح الموجودة فقط (R-E1): ملفات الحالة + مساعدات
        # القراءة في db_admin_service + عدّادات 24 ساعة في الذاكرة.
        # فشل بناء القسم لا يُسقط التقرير أبداً (العقد الملزم):
        # هضمٌ ينهار بسبب حالة ناقصة أسوأ من عدم وجود هضم.
        try:
            from services.ops_health_service import build_ops_health_section
            ops_section = await build_ops_health_section()
            if ops_section:
                report_text = f"{report_text}\n{ops_section}"
        except Exception as ops_exc:
            logger.warning(
                "[DailyReport] تعذّر بناء قسم صحة التشغيل — أُرسل التقرير بدونه: %s",
                ops_exc,
            )

        await bot.send_message(
            chat_id=ADMIN_REPORT_CHANNEL_ID,
            text=report_text,
            parse_mode="HTML",
        )
        logger.info("[DailyReport] ✅ تم إرسال التقرير اليومي بنجاح.")

    except Exception as e:
        logger.error(f"[DailyReport] فشل إرسال التقرير: {e}", exc_info=True)
        # إرسال DM للأدمن عند أي استثناء غير متوقع في دورة التقرير.
        try:
            await _notify_admins_dm(
                bot,
                f"🚨 استثناء غير متوقع في دورة التقرير اليومي: <code>{str(e)[:300]}</code>\n"
                f"راجع docker logs telegram_shop_bot | grep DailyReport",
            )
        except Exception as notify_err:
            logger.error(f"[DailyReport] فشل DM التنبيه البديل: {notify_err}")


def schedule_daily_tasks(scheduler: AsyncIOScheduler, bot: Bot) -> None:
    """
    تضيف job التقرير اليومي في الـ Scheduler.

    ⚠️ تحذير misfire:
    إذا أعدت restart البوت بين 8:00 و 9:00 UTC سيُرسل التقرير فوراً
    (بسبب misfire_grace_time=3600). هذا سلوك مقصود.
    لتجنبه: أوقف البوت قبل 7:50 UTC أو بعد 9:00 UTC.

    🧪 للاختبار اليدوي بدون انتظار 8:00 UTC:
      docker exec telegram_shop_bot python -c "
      import asyncio
      from aiogram import Bot
      from config.settings import BOT_TOKEN, ADMIN_REPORT_CHANNEL_ID
      from services.daily_report_service import send_daily_report
      print(f'Channel: {ADMIN_REPORT_CHANNEL_ID}')
      asyncio.run(send_daily_report(Bot(token=BOT_TOKEN)))
      print('Done')
      "
    """
    scheduler.add_job(
        send_daily_report,
        trigger='cron',
        hour=8,
        minute=0,
        timezone='UTC',             # صريح — لا يعتمد على timezone السيرفر
        args=[bot],
        id='daily_report',
        replace_existing=True,      # يمنع تكرار الـ job عند restart
        misfire_grace_time=3600,    # إذا restart البوت بعد 8:00 بأقل من ساعة
    )
    logger.info(
        "[DailyReport] ✅ تم جدولة التقرير اليومي — 08:00 UTC (11:00 بتوقيت السعودية).\n"
        "[DailyReport] ⚠️  restart البوت بين 8:00-9:00 UTC سيُطلق التقرير فوراً (مقصود)."
    )
