"""
scheduler/registration.py — APScheduler job registration.

``register_all_jobs`` registers all 3 cron jobs the bot needs:

  1. ``renew_instance_lock`` — single-instance lock renewal
     (every ``LOCK_RENEWAL_SECONDS`` seconds). This is the watchdog that
     keeps the Redis lock alive; if it loses ownership it raises
     ``SystemExit(1)`` which is caught by ``main()``'s finally block and
     triggers ``graceful_shutdown``.
  2. ``schedule_daily_tasks`` — daily report scheduling (08:00 UTC). The
     underlying job is added inside ``services/daily_report_service.py``.
  3. ``reconcile_missing_referral_commissions_task`` — commission
     reconciliation every 5 minutes. Lives in ``scheduler/referral_jobs.py``
     (neutral home since Phase 3 / Section B). MUST stay registered —
     referral commissions are core business logic.
  4. ``watchdog_check_task`` — [Phase D / PLAN_V3 §Step D.3] DB-subsystem
     watchdog every 15 minutes: stale backup (>25h) / stale drill (>8d) /
     pool saturation (>90%) → deduplicated admin Telegram alerts. The bot
     only OBSERVES (R-D3 / ADR-0017) — execution stays sidecar-only. Wrapped
     in ``with_advisory_lock`` (the utility's first real caller, F-11).
  5. [PHASE_12] أربع مهام الأرقام المؤقتة (modules/sms/): استقصاء وصول
     الكود كل 15 ث + استرداد المنتهي كل 60 ث + استرداد الـ PENDING العالق
     كل 60 ث + مراقب رصيد المزود كل ساعة — نفس الأزمنة والمعرفات
     الملزمة في خطة النقل §5 - المرحلة 5 (max_instances=1، coalesce،
     misfire_grace_time=300 — عرف البيت).
"""

import logging

from aiogram import Bot
from apscheduler.schedulers.asyncio import AsyncIOScheduler

# [Phase 19] Daily report scheduling.
from services.daily_report_service import schedule_daily_tasks
# [Phase 3 / Section B / Move 1] Referral commission reconciliation cron.
from scheduler.referral_jobs import (
    reconcile_missing_referral_commissions_task,
)
# [Phase D / PLAN_V3 §Step D.3] DB-subsystem watchdog (stale backup/drill/
# pool-saturation alerts; R-D3 observe-only — no backup execution here).
from scheduler.watchdog_jobs import watchdog_check_task
# [PHASE_9 / T9] مزامنة كتالوج ALU اليومية (الساعة الهادئة 04:00).
# [PHASE_9 / T7] المراقب الدوري: مصالحة كل 60 ثانية + رصيد كل ساعة.
from scheduler.aluu_jobs import (
    aluu_balance_monitor_task,
    aluu_reconcile_task,
    provider_catalog_sync_task,
)
# [PHASE_12] مهام الأرقام المؤقتة: الاستردادان من modules/sms/tasks/cleanup
# + مراقب الرصيد من scheduler/sms_jobs (نفس أزمنة المصدر — خطة النقل
# §5 - المرحلة 5؛ مصالحة الإحالة موجودة أصلاً في scheduler/referral_jobs).
from modules.sms.tasks.cleanup import (
    auto_refund_expired_orders,
    poll_waiting_sms_orders,
    refund_stale_pending_orders,
)
from scheduler.sms_jobs import monitor_smspool_balance
# [PHASE_14] مهام خدمات السوشيال ميديا: المراقب الجماعي واسترداد الـ PENDING
# العالقة من modules/smm/tasks/reconcile + مراقب الرصيد من scheduler/smm_jobs
# (خطة §7 - المرحلة 5 — نفس عرف مهام SMS أعلاه).
from modules.smm.tasks.reconcile import (
    poll_active_smm_orders,
    refund_stale_pending_smm_orders,
)
from scheduler.smm_jobs import monitor_smm_balance
# [PLAN_TSA v2.0 / PHASE_15+16] مهام بوابة الدفع TSA (خطة §11 — معيار البيت
# الحرفي + عائلة advisory المحجوزة 0x75Ax/D15: النسخ الثانية من البوت لا
# تنفذها أبداً — معرفات وأزمنة عقود مثبتة §11):
#   tsa_reconcile_pending (60ث · 0x75A1) مصالحة المعلقة — ضمانة الملاذ الأخير
#   tsa_health_check (30د · 0x75A3) فشلان متتاليان → WARNING · 403 → CRITICAL
#   tsa_balance_monitor (60د · 0x75A4) رصيدا الاستقبال + عتبة التحوير
#   tsa_crypto_expire (60ث · 0x75A2) انتهاء صلاحية عناوين الكريبتو
#   tsa_webhook_heartbeat (15د · 0x75A5) صمت الـwebhook مع معلقين → WARNING
from scheduler.tsa_jobs import (
    expire_tsa_crypto_addresses,
    monitor_tsa_balances,
    reconcile_pending_tsa_deposits,
    watch_tsa_health,
    watch_tsa_webhook_heartbeat,
)
# [PLAN_TSA v2.0 / PHASE_18] مهام طابور السحب (ADR-0025):
#   tsa_payout_process (60ث · 0x75A6) معالجة PENDING المنتهية نافذتها
#   tsa_payout_stale (60ث · 0x75A7) كاشف العالق (>10 دقائق → حسم موثق)
from scheduler.payout_jobs import tsa_payout_process, tsa_payout_stale

logger = logging.getLogger("scheduler")


def register_all_jobs(scheduler: AsyncIOScheduler, bot: Bot) -> None:
    """ يسجِّل كل مهام APScheduler الـ cron دفعةً واحدة.

    تم نقل كل استدعاءات `scheduler.add_job(...)` من `main.on_startup` إلى هنا
    للحفاظ على ترتيب التسجيل الأصلي بدقّة. القيم (interval / max_instances /
    coalesce / misfire_grace_time / ids) لم تُلمَس.

    Three jobs are registered: lock renewal, daily report, commission
    reconciliation.
    """
    # Lazy import من utils.lifecycle — انظر docstring للتفسير.
    from utils.lifecycle import (
        renew_instance_lock as _renew_instance_lock,
        _g_redis,
        LOCK_RENEWAL_SECONDS,
    )

    # إعداد المجدول
    # إضافة max_instances=1, coalesce=True, misfire_grace_time=300
    # لكل add_job لتفادي تداخل jobs معاً واستهلاك connections زائدة. بدون هذه
    # القيم، AsyncIOScheduler() يستخدم defaults قد تُطلق 5-6 jobs في نفس الثانية
    # (15s + 30s + 60s تتزامن أحياناً)، كل واحد يستهلك DB connections.
    # max_instances=1: لا تُطلق نسخة ثانية من نفس الـ job بينما الأولى ما زالت تعمل.
    # coalesce=True: دمج النسخ المتراكمة بدل إطلاقها دفعة واحدة.
    # misfire_grace_time=300: سماح 5 دقائق تأخير قبل إلغاء الـ job (تفادي
    # الإلغاء الصامت عند restart البوت أو ارتفاع الحمل مؤقتاً).

    # تجديد single-instance lock — يجدِّد مهلة LOCK_TTL_SECONDS كل LOCK_RENEWAL_SECONDS
    # استخدم module-level constant بدل القيمة المُصلَّبة 20.
    if _g_redis is not None:
        scheduler.add_job(
            _renew_instance_lock,
            'interval', seconds=LOCK_RENEWAL_SECONDS,
            # مهمة الحراسة لا تحتاج misfire_grace_time طويل —
            # إذا فاتت دورة تجديد، الـ Lua check-and-extend سيكشف فقدان الملكية
            # ويرفض التمديد آمناً. لكن نُبقي نفس الإعدادات للاتساق.
            max_instances=1, coalesce=True, misfire_grace_time=300,
        )

    # التقرير اليومي الساعة 08:00 UTC (11:00 توقيت السعودية)
    # ملاحظة: schedule_daily_tasks يضيف jobها الخاص داخل services/daily_report_service.py
    # بقيم misfire_grace_time=3600 (مقصودة للتقرير اليومي — يسمح بإطلاقه خلال ساعة
    # بعد restart البوت). لا نُعدّل تلك القيم لأنها مقصودة لمهمة يومية.
    schedule_daily_tasks(scheduler, bot)

    # مهمة مصالحة عمولات الإحالة المفقودة (كل 5 دقائق).
    # تبحث عن الطلبات الملتزمة (COMPLETED/PAID) بدون ReferralCommission وتُعيد
    # توزيع العمولة بأمان. يمنع فقدان العمولات عند فشل distribute_commission_on_purchase
    # بعد commit الطلب. max_instances=1 + coalesce=True لمنع تداخل الدورات.
    # misfire_grace_time=300 يسمح بـ 5 دقائق تأخير قبل إلغاء الـ job عند ارتفاع الحمل.
    # Neutral home — moved to scheduler/referral_jobs.py. MUST stay registered.
    scheduler.add_job(
        reconcile_missing_referral_commissions_task,
        'interval', minutes=5, args=[bot], id="commission_reconcile_missing",
        max_instances=1, coalesce=True, misfire_grace_time=300,
    )

    # [Phase D / PLAN_V3 §Step D.3] مهمة حراس نظام قاعدة البيانات (كل 15 دقيقة):
    # تقرأ backup_state.json / drill_state.json من التحميل للقراءة فقط + إحصاءات
    # الـ pool، وتُنذّر الأدمن عبر Telegram عند: نسخة احتياطية أقدم من 25 ساعة،
    # أو تدريب استعادة أقدم من 8 أيام، أو إشباع pool أعلى من 90%. التنبيهات
    # مخصومة (لا تكرار خلال 6 ساعات — حالة في Redis بـ TTL) مع إشعار استرداد
    # أحادي عند العودة للصلاح. البوت يراقب فقط ولا يُنفّذ أي backup (R-D3/ADR-0017).
    # with_advisory_lock داخل المهمة — أول مستدعٍ حقيقي للأداة (F-11): نسختان
    # من البوت لا تُنذّران الأدمن مرتين أبداً. نفس نمط البيت: max_instances=1،
    # coalesce=True، misfire_grace_time=300.
    scheduler.add_job(
        watchdog_check_task,
        'interval', minutes=15, args=[bot], id="watchdog_db_backup_health",
        max_instances=1, coalesce=True, misfire_grace_time=300,
    )

    # [PHASE_9 / T9 · PHASE_11/MP3] مزامنة كتالوج كل مزود مسجل — يومياً 04:00
    # (الساعة الهادئة). نفس دالة sync_provider_catalog التي يستدعيها زر
    # «زامن الآن» لكل مزوده. [MP3] المهمة حلقة داخلية على get_all_providers()
    # وكل مزود بقفل advisory المشتق الخاص به (aluu = 0xA1C9 المحجوزة).
    # misfire_grace_time=3600 (نفس عرف التقرير اليومي — مهمة يومية تسمح
    # بساعة تأخير بعد restart).
    scheduler.add_job(
        provider_catalog_sync_task,
        'cron', hour=4, minute=0, args=[bot], id="aluu_catalog_sync",
        max_instances=1, coalesce=True, misfire_grace_time=3600,
    )

    # [PHASE_9 / T7 · PHASE_11/MP3] المراقب الدوري لكل مزود مسجل — إلزامي من
    # اليوم الأول (إطلاق poller-only بلا webhook: ALU لا تضمن إعادة إرسال
    # الـwebhook). كل 60 ث: [MP3] تجميع IN_PROGRESS كله (بلا تصلب مزود) ثم
    # توزيع حسب order.provider_code — لكل مزود: إعادة إرسال المعطّلين
    # (انهيار بين أ وب) + فحص الحالة دفعات 50 عبر status/batch حصراً
    # (الاستعلام المفرد وtrack مقيّدان 20/دقيقة — لا يُستخدمان) + 410 Gone
    # + تعتيم الزمن. الحسم عبر finalize_provider_order. أقفال advisory
    # لكل مزود داخل الدورة (aluu = 0xA17E المحجوزة).
    scheduler.add_job(
        aluu_reconcile_task,
        'interval', seconds=60, args=[bot], id="aluu_reconcile",
        max_instances=1, coalesce=True, misfire_grace_time=300,
    )

    # [PHASE_9 / T7 · PHASE_11/MP3] مراقب رصيد محفظة كل مزود كل ساعة: أقل من
    # عتبة المزود ({pid}_low_balance_threshold_usd، افتراضي 5$) ← تنبيه
    # مكرّس بـ dedup 6 ساعات (نفس عرف watchdog). أقفال advisory لكل مزود
    # داخل الدورة (aluu = 0xA1BA المحجوزة).
    scheduler.add_job(
        aluu_balance_monitor_task,
        'interval', minutes=60, args=[bot], id="aluu_balance_monitor",
        max_instances=1, coalesce=True, misfire_grace_time=300,
    )

    # [PHASE_12 / خطة النقل §5 - المرحلة 5] مهام الأرقام المؤقتة الأربع —
    # نفس الأزمنة والمُعرفات الملزمة: استقصاء الطلبات النشطة كل 15 ث
    # (Semaphore(10) + gather + _poll_running مانع التداخل داخل المهمة)،
    # استرداد المنتهية كل 60 ث (إلغاء المزود + قفل User→SmsOrder +
    # FinancialLog REFUND + إشعار بلغة المستخدم)، استرداد الـ PENDING
    # العالقة كل 60 ث (عمر > 10 دقائق — حالة مجهولة)، ومراقب رصيد مزودي
    # SMS كل ساعة (عتبة sms_balance_alert_threshold + fallback قناة السجل).
    scheduler.add_job(
        poll_waiting_sms_orders, 'interval', seconds=15, args=[bot],
        id="sms_poll_waiting_orders",
        max_instances=1, coalesce=True, misfire_grace_time=300,
    )
    scheduler.add_job(
        auto_refund_expired_orders, 'interval', seconds=60, args=[bot],
        id="sms_auto_refund_expired",
        max_instances=1, coalesce=True, misfire_grace_time=300,
    )
    scheduler.add_job(
        refund_stale_pending_orders, 'interval', seconds=60, args=[bot],
        id="sms_refund_stale_pending",
        max_instances=1, coalesce=True, misfire_grace_time=300,
    )
    scheduler.add_job(
        monitor_smspool_balance, 'interval', minutes=60, args=[bot],
        id="sms_balance_monitor",
        max_instances=1, coalesce=True, misfire_grace_time=300,
    )

    # [PHASE_14] مهام خدمات السوشيال ميديا (خطة §3.6/§7 - المرحلة 5) — نفس
    # معيار البيت (max_instances=1، coalesce، misfire_grace_time=300):
    # المراقب الجماعي (status دفعات ≤100 عبر محرك الحالة الموحّد) كل 60 ث،
    # استرداد الـ PENDING العالقة (عمر > 10 دقائق — حالة مجهولة) كل 60 ث،
    # ومراقب رصيد مزودي SMM كل ساعة (عتبة smm_balance_alert_threshold
    # + fallback قناة السجل).
    scheduler.add_job(
        poll_active_smm_orders, 'interval', seconds=60, args=[bot],
        id="smm_poll_active_orders",
        max_instances=1, coalesce=True, misfire_grace_time=300,
    )
    scheduler.add_job(
        refund_stale_pending_smm_orders, 'interval', seconds=60, args=[bot],
        id="smm_refund_stale_pending",
        max_instances=1, coalesce=True, misfire_grace_time=300,
    )
    scheduler.add_job(
        monitor_smm_balance, 'interval', minutes=60, args=[bot],
        id="smm_balance_monitor",
        max_instances=1, coalesce=True, misfire_grace_time=300,
    )

    # [PLAN_TSA v2.0 / PHASE_15+16 — 15-د-5 / 16-6] مهام TSA الخمس (معرفات
    # وأزمنة عقود §11 + أقفال advisory عائلة 0x75Ax/D15 داخل كل مهمة —
    # معيار البيت: max_instances=1 · coalesce=True · misfire_grace_time=300).
    # الظل الافتراضي: الأعلام كلها false فلا تغيير سلوكي حتى التفعيل (T0).
    scheduler.add_job(
        reconcile_pending_tsa_deposits, 'interval', seconds=60, args=[bot],
        id="tsa_reconcile_pending",
        max_instances=1, coalesce=True, misfire_grace_time=300,
    )
    scheduler.add_job(
        watch_tsa_health, 'interval', minutes=30, args=[bot],
        id="tsa_health_check",
        max_instances=1, coalesce=True, misfire_grace_time=300,
    )
    scheduler.add_job(
        monitor_tsa_balances, 'interval', minutes=60, args=[bot],
        id="tsa_balance_monitor",
        max_instances=1, coalesce=True, misfire_grace_time=300,
    )
    scheduler.add_job(
        expire_tsa_crypto_addresses, 'interval', seconds=60, args=[bot],
        id="tsa_crypto_expire",
        max_instances=1, coalesce=True, misfire_grace_time=300,
    )
    scheduler.add_job(
        watch_tsa_webhook_heartbeat, 'interval', minutes=15, args=[bot],
        id="tsa_webhook_heartbeat",
        max_instances=1, coalesce=True, misfire_grace_time=300,
    )

    # [PLAN_TSA v2.0 / PHASE_18 — 18-ح] مهام طابور السحب (ADR-0025 · عائلة
    # advisory 0x75A6/0x75A7 — D15).
    scheduler.add_job(
        tsa_payout_process, 'interval', seconds=60, args=[bot],
        id="tsa_payout_process",
        max_instances=1, coalesce=True, misfire_grace_time=300,
    )
    scheduler.add_job(
        tsa_payout_stale, 'interval', seconds=60, args=[bot],
        id="tsa_payout_stale",
        max_instances=1, coalesce=True, misfire_grace_time=300,
    )


__all__ = [
    "register_all_jobs",
]
