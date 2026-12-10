import asyncio
import atexit
import logging
import sys
from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.redis import RedisStorage
from aiogram.utils.callback_answer import CallbackAnswerMiddleware
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from config import settings
from database.manager import db_manager
from middlewares.auth import AuthMiddleware, AdminMiddleware
from middlewares.audit_logging import AuditLoggingMiddleware, \
    AdminActionMiddleware  # AdminActionMiddleware مُستورد
from services.audit_service import audit_service as _audit_service  # تمرير audit_service للميدلوير
from middlewares.error_handler import ErrorHandlerMiddleware
from middlewares.smart_throttling import SmartThrottlingMiddleware

# استيراد الراوترات
from handlers import navigation, language, payments, cart, cancel
from modules.products.handlers import products
from modules.wallet.handlers import wallet
from modules.admin.handlers import (
    admin as admin_module,
    admin_panel as admin_panel_module,
    admin_settings as admin_settings_module,
    admin_users_handler as admin_users_module,
    admin_categories_fsm as admin_categories_fsm_module,
    admin_products_fsm as admin_products_fsm_module,
    admin_stats as admin_stats_module,  # CRIT-04
    admin_broadcast as admin_broadcast_module,  # CRIT-05
    admin_orders as admin_orders_module,  # CRIT-06
    admin_coupons as admin_coupons_module,  # CRIT-07
    admin_inventory as admin_inventory_module,  # CRIT-08
    admin_modes as admin_modes_module,  # CRIT-09
    admin_team as admin_team_module,  # CRIT-10
    admin_audit as admin_audit_module,  # CRIT-11
    admin_database as admin_database_module,  # V3-DB
    admin_providers as admin_providers_module,  # PHASE_9 / T10
)
from modules.users.handlers import user as user_module  # CRIT-01
from modules.orders.handlers import purchase_handlers as purchase_module  # CRIT-02
# [PHASE_12] ميزة الأرقام المؤقتة (modules/sms/) — راوترا المستخدم والأدمن
# يُسجّلان قبل legacy_router (الراوتر اليتيم الأخير) وبعد راوترات
# المستخدم/الشراء (خطة النقل §4.3 بند 13؛ نفس تسمية المصدر).
from modules.sms.handlers import sms_user  # PHASE_12
from modules.sms.handlers import sms_admin  # PHASE_12
# [PHASE_14] ميزة خدمات السوشيال ميديا (modules/smm/) — راوترا المستخدم
# والأدمن يُسجّلان قبل legacy_router مباشرة بعد راوتري SMS (خطة §4-12).
from modules.smm.handlers import smm_user  # PHASE_14
from modules.smm.handlers import smm_admin  # PHASE_14
# [PLAN_TSA v2.0 / PHASE_18] موديول شحن الرصيد الهاتفي (modules/recharge) —
# يُسجَّل **قبل** راوتر الشراء: معالج اعتراض الشراء لمنتجات فئة
# phone_recharge يطلق SkipHandler لغيرها (خطة 18-ط/R-1).
from modules.recharge.handlers import recharge_user  # PLAN_TSA
from monitoring.health import start_health_server, set_dependencies, stop_health_server

# Legacy buttons router — catches presses on OLD in-message
# buttons that reference retired services, and shows a friendly
# "service retired" message instead of the generic AdminMiddleware
# "غير متاح" rejection or a forever-spinning button. MUST be
# registered LAST in the dispatcher (see the include_router call
# near the bottom of main()).
from handlers.legacy_buttons import router as legacy_router
from handlers.fallback_buttons import router as fallback_router

# منطق القفل الأحادي (acquire/renew/release) والإيقاف الرشيق
# (graceful_shutdown) انتُقل بالكامل إلى utils/lifecycle.py دون أي تغيير منطقي
# — main.py أصبح entry point فقط (بناء Bot/Dispatcher/الميدلوير/الراوترات).
from utils.lifecycle import (
    build_redis_url,
    acquire_instance_lock,
    graceful_shutdown,
)
# إعادة تصدير للتوافق: scheduler.py يستورد renew_instance_lock من utils.lifecycle
# مباشرة الآن (بدل main.py سابقاً) — انظر ملاحظة التوافق في utils/lifecycle.py.

# Admin notifier singleton lives at services/admin_notifier
# (neutral home since Phase 3 / Section B / Move 2).
from services.admin_notifier import set_admin_notifier_bot

# إعداد السجلات
# استدعاء setup_observability() — Sentry/structlog كانا
# مهيَّئين لكن غير مُفعَّلين. الآن setup_observability تُكوِّن structlog (JSON في الإنتاج،
# ملوّن في dev) وتبدأ Sentry تلقائياً إذا وُجد SENTRY_DSN. logging.basicConfig
# لا يزال يُستدعى داخل setup_observability كـ fallback، لكن نُبقي الاستدعاء
# هنا أيضاً للوضوح.
from utils.observability import setup_observability  # noqa: E402
setup_observability()
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)]
)
logger = logging.getLogger(__name__)

scheduler = AsyncIOScheduler()


# ─── cleanup على SystemExit ─────────────────────────────
# المشكلة (N-P1-6): لو acquire_instance_lock يفشل (نسخة أخرى تعمل)، main.py
# يُطلق sys.exit(1) مباشرة — قبل إنشاء bot، قبل graceful_shutdown.
# يبقى فقط إغلاق DB engine لو أُنشئ.
async def _cleanup_on_failure() -> None:
    """ يُستدعى قبل sys.exit في مسارات الفشل.

    كل خطأ يُلتقط ويُسجَّل فقط — لا نريد أن يفشل atexit handler ويرفع
    استثناء غير متوقع (سيُتجاهل بصمت من Python لكنه مُربك في السجلات).
    """
    # إغلاق DB engine لو أُنشئ
    try:
        if db_manager is not None and hasattr(db_manager, "engine") and db_manager.engine is not None:
            await db_manager.engine.dispose()
            logger.info("DB engine disposed on failure path")
    except Exception as e:
        logger.error(f"db_manager.engine.dispose() failed: {e}")


def _sync_exit_handler() -> None:
    """ atexit handler — يستدعي _cleanup_on_failure بشكل متزامن.

    atexit handlers تُستدعى عند sys.exit أو انتهاء Python بشكل طبيعي. هذا يضمن
    cleanup حتى لو sys.exit طُلِق من مسار لم يستدعِ _cleanup_on_failure مباشرة
    (مثلاً استثناء غير متوقع يُصعَد لـ asyncio.run ويتسبب في exit).

    ينشئ event loop مؤقت لأن atexit handlers لا يمكن أن تكون async. لو أي خطأ
    يحدث، نلتقطه بصمت — atexit يجب ألا يفشل (سيُتجاهل بصمت من Python لكنه مُربك).
    """
    try:
        try:
            loop = asyncio.get_event_loop()
            if loop.is_closed():
                raise RuntimeError("event loop closed")
        except RuntimeError:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
        loop.run_until_complete(_cleanup_on_failure())
    except Exception as e:
        # atexit يجب ألا يفشل — نسجّل فقط.
        logger.warning(f"_sync_exit_handler failed (continuing): {e}")


# تسجيل atexit handler — يُستدعى عند sys.exit أو انتهاء Python.
# هذا يضمن cleanup حتى لو sys.exit طُلِق من مسار لم يستدعِ _cleanup_on_failure مباشرة.
atexit.register(_sync_exit_handler)


async def on_startup(bot: Bot):
    """العمليات التي تتم عند بدء تشغيل البوت"""
    logger.info("Starting bot...")

    # حقن Singleton Bot لاستخدامه في _notify_admins_critical_failure.
    set_admin_notifier_bot(bot)
    logger.info("[ADMIN-NOTIFY] Singleton Bot injected for critical-failure alerts.")

    # Verify ENCRYPTION_KEY is set — protects user PII (utils/security.py,
    # migrate_encrypt_pii.py). Required for bot startup.
    # تحقق صريح من ENCRYPTION_KEY عبر _get_fernet() — فشل = SystemExit(1).
    # يحمي:
    #   - بيانات المستخدمين الشخصية (utils/security.py، scripts/migrate_encrypt_pii.py)
    # يمنع البوت من بدء التشغيل لو كان ENCRYPTION_KEY فارغاً/غير صالح، فلا
    # ينهار عند أول تشفير لبيانات PII.
    try:
        from utils.security import _get_fernet
        _get_fernet()
        logger.info("[STARTUP] ENCRYPTION_KEY verified — Fernet is ready.")
    except Exception as e:
        logger.critical(f"[STARTUP] ENCRYPTION_KEY missing or invalid — bot cannot start: {e}")
        # _cleanup_on_failure قبل SystemExit.
        await _cleanup_on_failure()
        raise SystemExit(1)

    # إنشاء جداول قاعدة البيانات إذا لم تكن موجودة
    try:  # Scheduler لا يبدأ إذا فشل init_db
        await db_manager.init_db()
    except Exception as e:
        logger.critical(f"[STARTUP] فشل init_db — لن يبدأ Scheduler لتجنب مهام على DB غير جاهزة: {e}")
        # _cleanup_on_failure قبل raise
        await _cleanup_on_failure()
        raise  # إيقاف التشغيل فوراً إذا فشل DB

    # [Phase D / PLAN_V3 §Step D.2] Fix the dead pool-metrics bug (G-12):
    # monitoring.pool_metrics.set_pool_metrics_dependencies() was defined but
    # NEVER called — every db_pool_* gauge rendered 0 forever. Inject the
    # dependency right after init_db succeeds so the gauges become real.
    from monitoring import pool_metrics
    pool_metrics.set_pool_metrics_dependencies(db_manager)
    logger.info("[STARTUP] DB pool metrics dependency injected.")

    # [Phase D / §Step D.2 / R-D2] Slow-query counter: monitoring registers a
    # handler into database.manager's callback registry (the import lives in
    # monitoring — manager never imports monitoring, no cycle). After this,
    # db_slow_queries_total + db_last_slow_query_ms are live on /metrics.
    from monitoring import db_metrics
    db_metrics.register_db_metrics()
    logger.info("[STARTUP] DB slow-query metrics handler registered.")

    # [Phase D / ADR-0019] Surface a stuck restore on boot (the bot does NOT
    # resume execution — the sidecar owns it; the bot only logs + the admin
    # panel will show the state on the next Restore-view open). If
    # restore_state.json exists AND its phase is non-terminal AND store_mode
    # is MAINTENANCE, log a CRITICAL so the operator sees it on boot.
    try:
        from services.db_admin_service import db_admin_service, RESTORE_TERMINAL_PHASES
        rstate = db_admin_service.get_restore_state()
        if isinstance(rstate, dict):
            rphase = str(rstate.get("phase") or "")
            if rphase and rphase not in RESTORE_TERMINAL_PHASES:
                # Check if store is in MAINTENANCE (the handshake was made).
                from services.settings_service import settings_service
                from config.settings import StoreMode
                current_mode = await settings_service.get_setting(
                    "store_mode", StoreMode.MANUAL)
                if str(current_mode).upper() == StoreMode.MAINTENANCE:
                    logger.critical(
                        "[STARTUP] Stuck restore detected: phase=%s artifact=%s "
                        "admin=%s — store_mode is MAINTENANCE. The sidecar owns "
                        "execution; the watchdog will alert if it stays stuck "
                        ">30 min. See docs/runbooks/restore-from-telegram.md.",
                        rphase, rstate.get("artifact"), rstate.get("admin_id"),
                    )
    except Exception as exc:
        logger.debug("[STARTUP] restore-state surface check skipped: %s", exc)

    # إعداد المجدول — تم نقل كل تسجيل cron jobs إلى scheduler.register_all_jobs
    # للحفاظ على ترتيب التسجيل الأصلي بدقّة. الـ scheduler الوحيد المعرَّف هنا يُمرَّر
    # كـ parameter، وكذلك الـ bot. انظر scheduler.py للقيم (max_instances/coalesce/
    # misfire_grace_time) — لم تُلمَس.
    from scheduler import register_all_jobs
    register_all_jobs(scheduler, bot)

    scheduler.start()
    logger.info("Scheduler started.")


async def main():
    # بناء URL موحد يشمل كلمة المرور
    _redis_url = build_redis_url()

    # إعداد التخزين (Redis)
    # [PHASE_10.P3v2 / S2 — عائد الفحص S-02] state_ttl يوم واحد: الحالات
    # المهجورة كانت تبقى في Redis إلى الأجل (تبقى حتى بعد إعادة تشغيل البوت)
    # فتتسرب بيانات رحلة قديمة (player_id/verified_nickname/coupon) لأي شراء
    # تالٍ — start_purchase يصفّر الآن صراحةً، وهذا TTL دفاعي يقصّر عمر ما
    # يُهجر رغم ذلك. التوافق مراجع: aiogram 3.7.0 يدعم state_ttl في
    # RedisStorage.from_url.
    storage = RedisStorage.from_url(_redis_url, state_ttl=86400)

    # تهيئة Idempotency Guard لمنع الطلبات المزدوجة
    import redis.asyncio as aioredis
    from utils.idempotency import init_idempotency_guard
    _redis = aioredis.from_url(_redis_url)
    # فحص Redis قبل الإقلاع — رفض التشغيل لو Redis معطّل.
    # بدون هذا الفحص، البوت قد يبدأ ويستقبل طلبات شراء لكن IdempotencyGuard
    # سيرفضها كلها (Fail-CLOSED)، فتظهر للمستخدمين رسالة "خدمة غير متاحة"
    # بدون سبب واضح. الفحص المبكر يعطي رسالة واضحة في السجلات.
    try:
        pong = await _redis.ping()
        if not pong:
            raise RuntimeError("Redis PING returned falsy value")
        logger.info("[STARTUP] Redis ping OK — IdempotencyGuard will function.")
    except Exception as redis_err:
        logger.critical(
            f"[STARTUP] Redis unavailable at {_redis_url}: {redis_err}. "
            f"Refusing to start — IdempotencyGuard cannot protect purchases without Redis. "
            f"Start Redis first, then retry."
        )
        # في الإنتاج، أوقف البوت — لا معنى لتشغيله بدون Redis (كل المشتريات محجوبة).
        # _cleanup_on_failure قبل sys.exit — يُغلِق _redis (لو مفتوح)
        # و db_manager.engine (لو أُنشئ).
        await _cleanup_on_failure()
        sys.exit(1)
    init_idempotency_guard(_redis)

    # Single-instance lock — يمنع تشغيل نسختين في نفس الوقت
    acquired = await acquire_instance_lock(_redis)
    if not acquired:
        logger.critical("[STARTUP] نسخة أخرى من البوت تعمل بالفعل! إيقاف التشغيل.")
        # _cleanup_on_failure قبل sys.exit.
        await _cleanup_on_failure()
        sys.exit(1)

    # إنشاء البوت والموزع
    bot = Bot(token=settings.BOT_TOKEN)
    dp = Dispatcher(storage=storage)

    # تسجيل الميدلوير (الترتيب مهم)
    # Auth يجب أن يسبق SmartThrottling لأن Throttling يعتمد على data['user']
    dp.update.middleware(ErrorHandlerMiddleware())

    dp.update.middleware(AuthMiddleware())

    # instance واحد مشترك مع redis_client — الحظرات تستمر عبر إعادة التشغيل
    _shared_throttle_mw = SmartThrottlingMiddleware(redis_client=_redis)
    dp.update.middleware(_shared_throttle_mw)

    dp.update.middleware(AdminMiddleware())

    dp.callback_query.middleware(CallbackAnswerMiddleware())
    # تمرير bot إضافة لـ audit_service — لإرسال حقيقي لقناة الـ audit trail
    _shared_audit_mw = AuditLoggingMiddleware(audit_service=_audit_service, log_channel_id=settings.LOG_CHANNEL_ID,
                                              bot=bot)
    dp.message.middleware(_shared_audit_mw)
    dp.callback_query.middleware(_shared_audit_mw)

    # instance واحد مشترك — مثيلان منفصلان كان لكل منهما dict مستقل
    # فبيانات الرسائل كانت في instance1 وبيانات الأزرار في instance2 دون تشارك
    _shared_admin_action_mw = AdminActionMiddleware()
    dp.message.middleware(_shared_admin_action_mw)
    dp.callback_query.middleware(_shared_admin_action_mw)

    # [V19/PHASE_1/D-3·D-12 — O-5] debounce مالي إداري (3ث لكل أدمن×كولباك)
    # قبل راوترات الاعتماد — الضغطة الثانية toast «⏳ جارٍ التنفيذ…» بلا
    # تنفيذ مزدوج (المطالبة الذرية TH-1 تبقى خط الدفاع الحقيقي دائماً).
    from middlewares.throttle_financial import ThrottleFinancialMiddleware
    dp.callback_query.middleware(ThrottleFinancialMiddleware())

    # تسجيل الراوترات
    dp.include_router(language.router)
    dp.include_router(navigation.router)
    dp.include_router(cancel.router)
    dp.include_router(payments.router)
    dp.include_router(cart.router)
    dp.include_router(products.router)
    dp.include_router(wallet.router)

    # [V19/PHASE_4/D-7 — O-7] راوترا الطرق المنفصلان (يدوي/تلقائي)
    # مسارات adm_paym/ap_* تُلتقط هنا (كان غير مسجلَين = أزرار شاشة
    # الاختيار ميتة تسقط في fallback). توصيلهما داخل handlers/payments.py
    # (نمط payments_code القائم) — لا تسجيل مباشر هنا أبداً: الراوتر معلّق
    # على payments.router عند الاستيراد، وإدراجه هنا مرة ثانية يرفع
    # «RuntimeError: Router is already attached» ويُسقط الإقلاع كله.

    # راوترات لوحة الأدمن
    dp.include_router(admin_panel_module.router)
    dp.include_router(admin_settings_module.router)
    dp.include_router(admin_users_module.router)
    dp.include_router(admin_categories_fsm_module.router)  # M5
    dp.include_router(admin_products_fsm_module.router)  # M5
    dp.include_router(admin_module.router)

    # راوترات المستخدم والشراء
    dp.include_router(user_module.router)  # CRIT-01
    dp.include_router(recharge_user.router)  # [PLAN_TSA/PHASE_18] قبل الشراء (اعتراض SkipHandler)
    dp.include_router(purchase_module.router)  # CRIT-02

    # [PHASE_12] راوترا الأرقام المؤقتة — قبل legacy_router حتى تلتقط
    # راوترات الميزة كل كولباكاتها/bحثها الـ inline أولاً (المسجل أخيراً لا
    # يلتقط إلا ما لم يطالب به أحد — عرف legacy_buttons نفسه).
    dp.include_router(sms_user.router)  # PHASE_12
    dp.include_router(sms_admin.router)  # PHASE_12

    # [PHASE_14] راوترا خدمات السوشيال ميديا — بعد راوتري SMS مباشرة
    # وقبل legacy_router بذات المبرر (الميزة الحية تلتقط كولباكاتها وبحثها
    # الـ inline أولاً — خطة §4-12).
    dp.include_router(smm_user.router)  # PHASE_14
    dp.include_router(smm_admin.router)  # PHASE_14

    # راوترات الأدمن المفقودة
    dp.include_router(admin_stats_module.router)  # CRIT-04
    dp.include_router(admin_broadcast_module.router)  # CRIT-05
    dp.include_router(admin_orders_module.router)  # CRIT-06
    dp.include_router(admin_coupons_module.router)  # CRIT-07
    dp.include_router(admin_inventory_module.router)  # CRIT-08
    dp.include_router(admin_modes_module.router)  # CRIT-09
    dp.include_router(admin_team_module.router)  # CRIT-10
    dp.include_router(admin_audit_module.router)  # CRIT-11
    dp.include_router(admin_database_module.router)  # V3-DB
    dp.include_router(admin_providers_module.router)  # PHASE_9 / T10
    # [PLAN_TSA v2.0 / PHASE_15+18] راوترات بوابة الدفع TSA — قبل
    # legacy_router حصراً (التعليق التوجيهي القائم عند تسجيل الأدمن):
    # لوحة «💳 الدفع التلقائي» + طوابيرها + طابور السحب. الصلاحيات عبر
    # PREFIX_PERMISSION_MAP (tsaadm:/wdadm: → manage_store) والأفعال
    # الحساسة تعاد فحصها داخل المعالجات (نمط FINAL-FIX MOD-005).
    from modules.admin.handlers import admin_pay as admin_pay_module  # PLAN_TSA / 15-د-7
    from modules.admin.handlers import admin_pay_queues as admin_pay_queues_module  # PLAN_TSA / 15-د
    from modules.admin.handlers import admin_pay_setup as admin_pay_setup_module  # V7-PANEL-DRIVEN
    dp.include_router(admin_pay_module.router)  # 💳 الدفع التلقائي (TSA)
    dp.include_router(admin_pay_queues_module.router)  # طوابير اللوحة (+ tabs)
    dp.include_router(admin_pay_setup_module.router)  # الصف الرئيسي + شاشات الضبط
    # [V19/PHASE_6/D-6·D-11] الطابور المبوّب (قرارك/تحقق/جارية/الكل) ببطاقات
    # موحدة — راوتره admin_pay_queue_tabs يُوصَّل داخل admin_pay_queues.py
    # (عرف V10-SPLIT، نفس نمط admin_pay_balances). لا تسجيل مباشر هنا: الراوتر
    # معلّق على admin_pay_queues.router عند الاستيراد، وإدراجه هنا مرة ثانية
    # يرفع «RuntimeError: Router is already attached» ويُسقط الإقلاع كله.

    # Legacy buttons router — registered LAST.
    # Any callback_query that references retired services (and is not
    # claimed by an earlier router) ends up here, and the user receives
    # a friendly "service retired" message instead of the generic
    # "غير متاح" rejection (or a forever-spinning button). See
    # handlers/legacy_buttons.py for the full list of caught prefixes.
    dp.include_router(legacy_router)
    # [PHASE_10.P3v2 / F6 / M-02] الحارس الأخير — بعد كل الراوترات حرفياً
    # (وبعد legacy_buttons): أي كولباك عبر الميدلوير ولم يلتقطه أحد (حالة
    # FSM فُقدت) يُجاب بـ«انتهت صلاحية العملية» بدل دوّار الأبد.
    dp.include_router(fallback_router)

    # تشغيل البوت
    try:
        await on_startup(bot)
        # تشغيل Health Server قبل polling — Docker يعتمد عليه للـ HEALTHCHECK
        set_dependencies(db_manager, _redis)
        await start_health_server(host="0.0.0.0", port=8080)
        await dp.start_polling(bot)
    finally:
        # الإيقاف الرشيق الكامل انتقل إلى utils/lifecycle.py —
        # نفس ترتيب الإغلاق: scheduler → flush_log_tasks → bot.session →
        # DB engine → health server → lock release.
        await graceful_shutdown(
            bot=bot,
            scheduler=scheduler,
            db_manager=db_manager,
            stop_health_server=stop_health_server,
        )


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Bot stopped.")
