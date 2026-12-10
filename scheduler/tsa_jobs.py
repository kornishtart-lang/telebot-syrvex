"""scheduler/tsa_jobs.py — مهام TSA المجدولة
[PLAN_TSA v2.0 / PHASE_15 — 15-د-4 · PHASE_16 — 16-6 / D15].

خمس مهام بمعيار البيت الحرفي (max_instances=1 · coalesce=True ·
misfire_grace_time=300) + عائلة advisory المحجوزة **0x75Ax** (D15 —
«TSA» بأسلوب leet العائلي نفسه المتبع في 0xA1=ALU و0x0DBA=watchdog؛ تُمدد
سجل ADR-0022 §5 عبر ADR-0024 — النسخ الثانية من البوت لا تنفذها أبداً):

  ``tsa_reconcile_pending``   (60ث · 0x75A1) مصالحة المعلقة — ضمانة الملاذ
                             الأخير (نمط aluu_reconcile): PENDING بلا مرجع
                             عمره >2د → إعادة find_tx واحدة بترتيب الأقدم ·
                             مهمل النظافة >48س → REJECTED · حارس عالمي للـ429.
  ``tsa_health_check``        (30د · 0x75A3) فشلان متتاليان → WARNING · 403
                             → CRITICAL تنبيه الاشتراك (R-7).
  ``tsa_balance_monitor``     (60د · 0x75A4) قراءة الرصيدين بالتبريد ب-6 +
                             سطر التقرير + تجاوز عتبة التحوير → تنبيه.
  [V18/PHASE_4/D-7] مهمتا الكريبتو (0x75A2) ونبض الويبهوك (0x75A5)
  حُذفتا مع الميزة — ثلاث مهام فقط تبقى.

القاطع (D10) داخل كل نداء عميل فاشل 502/503 عبر
deposit_auto_service.record_upstream_failure.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from sqlalchemy import select

from scheduler.advisory_lock import with_advisory_lock

logger = logging.getLogger("scheduler")

# ── [D15] عائلة أقفال advisory المحجوزة لـ TSA حصراً (سجل ADR-0022 §5) ──────
TSA_RECONCILE_LOCK_KEY = 0x75A1          # مصالحة المعلقة (60ث) + زر retry
TSA_HEALTH_LOCK_KEY = 0x75A3             # فحص الاتصال (30د)
TSA_BALANCE_LOCK_KEY = 0x75A4            # مراقب الرصيد (60د)
# [V18 / PHASE_1 / O-1] 0x75A6 (معالج طابور السحب) و0x75A7 (كاشف العالق)
# حُذفا مع scheduler/payout_jobs.py — لا يُعاد ترقيم العائلة (هوية القفل
# = قيمته لا موقعه — عرف D15/ADR-0022).

# [V22-CAP] سعة استقبال سيريتيل — هوية جديدة في العائلة نفسها
SYRIATEL_CAPACITY_LOCK_KEY = 0x75A9

# [R-14] تتبع الفشل المتتالي لفحص الاتصال (فشلان → WARNING)
_health_fail_streak = 0

# [V18.1/F4-4] كشف الفشل الدائم لوجهة الاستقبال: عدّاد لكل صف إيداع
# (فشل دائم = خطأ معلوم من صنف الوجهة — 403/404/400، لا 401 مفتاح)
# 3 دورات متتالية لنفس الصف → تنبيه أدمن مرة واحدة في الساعة كحد أقصى
# (تبريد بنمط notification_admin_alerts) — لا يغيّر حكم الصفوف إطلاقاً.
_perm_fail_streak: dict[int, int] = {}
_perm_alert_last_ts: float | None = None   # None = لم يُرسل تنبيه قط
_PERM_FAIL_THRESHOLD = 3
_PERM_ALERT_COOLDOWN_S = 3600


async def _alert_permanent_destination_failure(bot: Bot, dep_id: int,
                                               exc: Exception) -> None:
    """[V18.1/F4-4] تنبيه أدمن مبرَّد ساعياً عند رفض وجهة الاستقبال الدائم
    (الحساب المحذوف لدى المزوّد — حادثة المالك): «شغّل زر المزامنة». لا
    يغيّر حكم الصفوف (تبقى حتى مهمل النظافة 48س كما هي)."""
    import time as _time
    global _perm_alert_last_ts
    streak = _perm_fail_streak.get(int(dep_id), 0) + 1
    _perm_fail_streak[int(dep_id)] = streak
    if streak < _PERM_FAIL_THRESHOLD:
        return
    now = _time.monotonic()
    if (_perm_alert_last_ts is not None
            and now - _perm_alert_last_ts < _PERM_ALERT_COOLDOWN_S):
        return  # تبريد ساعي — لا سبام
    _perm_alert_last_ts = now
    from services.notification_service import notification_service
    from services.notifications._state import NotificationPriority
    from utils.translations import get_text
    try:
        await notification_service.notify_admins(
            bot, get_text("tsaadm_dest_perm_fail_alert", "ar",
                          id=int(dep_id)),
            priority=NotificationPriority.HIGH)
    except Exception as notify_exc:  # أفضل جهد — التنبيه لا يوقف الدورة
        logger.warning("TSA reconcile: فشل تنبيه الفشل الدائم: %s",
                       notify_exc)


async def reconcile_pending_tsa_deposits(bot: Bot) -> None:
    """[POLICY:fail-closed] 60ث + advisory 0x75A1 — الصفوف PENDING بلا مرجع
    عمرها >2د → إعادة find_tx واحدة بترتيب الأقدم (الصف يحمل آخر محاولة في
    admin_message بصيغة TXTRY|{tx_id})؛ النجاح يقيّد عبر D7 الذري؛ الفشل
    المتكرر >48س → REJECTED(مهمل)؛ 429 عالمي يوقف الدورة ويحترم retry_after.

    [TH-4-FIX] التحقق يقع على **حساب التناوب المحفوظ على الصف**
    (provider_gsm) لا الحساب الرئيسي — كان gsm=None دائماً فكانت إيداعات
    حسابات الأصدقاء (التي دفع فيها الزبون فعلاً) تُبحث على الرئيسي → found=false
    إلى الأبد → رفض 48س بلا ائتمان (برهان E).

    [H-4-FIX] تحصين الدورة: (1) مسار المصالحة يستدعي verify_and_credit
    بـ ``system=True`` — حارس محاولات المستخدم (6/ساعة) لم يعد يخنق
    «ضمانة الملاذ الأخير» بصمت؛ (2) خطأ صف واحد لا يجهض الدورة (continue
    بلا توثيق خسارة بدل return)؛ (3) نتيجة التحقق تُسجّل لا تُهمَ.
    """
    from services.payments.policy import (  # [V18/PHASE_10/D-3] بيتها المحايد
        TSA_ABANDON_HOURS,
        TSA_NOT_FOUND_TRIES,   # [V20-P5/D-6] عتبة إغلاق العدّاد الموحّد
        TSA_RECONCILE_MIN_AGE_S,
    )
    from services import deposit_auto_service
    # [V18/PHASE_4/D-4] المصالحة محايدة المزوّد: تمر بالواجهة (parametrize
    # في الاختبارات: TSA حقيقي + فيك apisyria) — أخطاء الشجرة الموحدة.
    from services.payments import (
        ProviderError,
        ProviderRateLimitedError,
        ProviderTransientError,
    )
    from services.payments.errors import ProviderAuthError
    from database.constants import DepositStatus
    from database.manager import db_manager
    from database.models import PendingDeposit

    async def _cycle() -> None:
        from services.payments.policy import TSA_JOURNEY_STALE_MIN
        now = datetime.now(timezone.utc)
        async with db_manager.get_session() as session:
            stmt = (select(PendingDeposit)
                    .where(PendingDeposit.status == DepositStatus.PENDING,
                           PendingDeposit.provider.like("tsa_%"),
                           PendingDeposit.provider != "tsa_crypto",
                           PendingDeposit.external_tx_id.is_(None))
                    .order_by(PendingDeposit.id.asc()).limit(10))
            rows = list((await session.execute(stmt)).scalars().all())
        if not rows:
            return
        provider_obj = None  # [V18/PHASE_4] الواجهة المحايدة (D-4)
        for d in rows:
            try:
                age = (now - (d.created_at.replace(tzinfo=timezone.utc)
                              if d.created_at.tzinfo is None else d.created_at))
                # مهمل النظافة: >48س بلا حسم → REJECTED (يختبر من زاوية الخدمة)
                if age > timedelta(hours=TSA_ABANDON_HOURS):
                    await db_manager.reject_deposit_system(
                        d.id, f"tsa_abandoned_{TSA_ABANDON_HOURS}h")
                    continue
                marker = str(d.admin_message or "")
                # [V14-JOURNEY-CLEANUP] رحلة إيداع متروكة: الزبون أدخل المبلغ ثم
                # اختفى (بلا رقم عملية ولا صورة إيصال ولا علامة طابور) — كانت
                # تتجمد PENDING حتى 48س فتمتلئ طوابير الأدمن «بقيد انتظار وهمية»
                # (بلاغ المالك). 30 دقيقة ثم إغلاق نظامي — لم يُحرَّك أي مال.
                if (not marker.startswith(("TXTRY|", "TSAV|", "UNDERPAID|"))
                        and not d.proof_photo_id
                        and age > timedelta(minutes=TSA_JOURNEY_STALE_MIN)):
                    await db_manager.reject_deposit_system(
                        d.id, f"tsa_journey_stale_{TSA_JOURNEY_STALE_MIN}m")
                    continue
                if age < timedelta(seconds=TSA_RECONCILE_MIN_AGE_S):
                    continue  # أصغر من نافذة الدورة — حرس السباق مع المحاولة الحية
                if not marker.startswith("TXTRY|"):
                    continue  # لا رقم محاولة معروف — الحسم اليدوي للأدمن
                # [V20-P5/D-5] التحليل: الحقل الثاني حصراً — العلامة امتدت
                # بـ NF{n} فصار split("|")[1] (قطعتان أو ثلاث يُعطيان الرقم).
                tx_id = marker.split("|")[1][:64]
                if await db_manager.find_completed_deposit_by_tx(tx_id):
                    await db_manager.reject_deposit_system(d.id, "tsa_dup_retry")
                    continue
                # [TH-4-FIX] الحساب المختار للتناوب من الصف (لا الرئيسي)
                row_gsm = str(getattr(d, "provider_gsm", None) or "").strip() or None
                try:
                    if provider_obj is None:
                        from services.payments import get_payment_provider
                        provider_obj = await get_payment_provider()
                    if d.provider.endswith("syriatel"):
                        # [V21.3/D-1] بحث مروح عبر كل الحسابات المؤهلة
                        # (المفضل من الصف أولاً) — الزبون حوّل لأي كود
                        # والإيداع يُعثر عليه أياً كان الكود (المقياس نفسه
                        # الذي يستهلكه المسار الحي — deposit_account_search).
                        from services.deposit_account_search import (
                            find_syriatel_tx_any_account,
                        )
                        tx, _matched, reject = await find_syriatel_tx_any_account(
                            provider_obj, tx_id, row_gsm or "")
                    else:
                        tx = await provider_obj.find_sham_tx(tx_id, "")
                        reject = None
                except ProviderRateLimitedError as exc:
                    # حارس عالمي للـ429: أوقف الدورة واحترم retry_after
                    logger.warning(
                        "TSA reconcile: 429 عالمي — إيقاف الدورة (%s ث)", exc.retry_after)
                    return
                except ProviderTransientError as exc:
                    # [V18] 502/503 → القاطع · بقية العابرة → إعادة لاحقة
                    if getattr(exc, "status_code", None) in (502, 503):
                        await deposit_auto_service.record_upstream_failure(bot)
                        logger.error("TSA reconcile: 502/503 — %s", exc)
                        return
                    logger.error("TSA reconcile: فشل عابر — %s", exc)
                    return
                except ProviderError as exc:
                    # [V18.1/F4-4] فشل دائم من صنف الوجهة (403 محذوف/موقوف ·
                    # 404 غير موجود · 400 طلب مرفوض — لا 401 المفتاح: له
                    # تنبيهاته الخاصة) → عدّاد الصف ثم تنبيه مبرَّد ساعياً
                    # يوجّه للأداة الصحيحة (زر المزامنة F4-2). حكم الصف
                    # **لا يتغير** (يبقى للمصاللة حتى مهمل النظافة).
                    if (exc.known_failure
                            and not isinstance(exc, ProviderAuthError)):
                        await _alert_permanent_destination_failure(
                            bot, d.id, exc)
                        logger.error(
                            "TSA reconcile: فشل دائم لوجهة الصف #%s (%s) — "
                            "شغّل زر المزامنة في شاشة الوجهات",
                            d.id, str(exc)[:120])
                    else:
                        logger.error(
                            "TSA reconcile: خطأ مزوّد للصف #%s: %s",
                            d.id, exc)
                    continue
                if tx is None:
                    if reject == "outgoing":
                        # إدعاء عملية صادرة كإيداع — رفض فوري (إشارة احتيال
                        # حتمية لا تتغير بالمحاولات)
                        await db_manager.reject_deposit_system(
                            d.id, f"tsa_rejected_{reject}")
                    elif reject:
                        # [TH-4-sibling] رفض لحظي (status=0 أثناء تسجيل العملية
                        # عند سيريتيل) — المسار الحي يمنح المستخدم 3 محاولات؛
                        # الدورة تعيد المحاولة بعد دقيقة ولا ترفض من أول سبب
                        # عابر (كانت ترفض الصف من أول status=0)
                        logger.info(
                            "TSA reconcile: سبب عابر (%s) للصف #%s — إعادة لاحقاً",
                            reject, d.id)
                    else:
                        # [V20-P5/D-6 — O-7] found=false صريح → عدّاد الإخفاق
                        # الموحّد على الصف (نفس عدّاد المسار الحي — جذر بلاغ
                        # A7: كل خطأ كتابة زبون كان يترك صف TXTRY معلقاً 48س
                        # يزاحم «قرارك» بصرياً) — عند بلوغ 3 من أي مسار:
                        # إغلاق tsa_not_found_3x + سطر قناة بلا أزرار (نمط
                        # F-2). حد الـ48س العام لا يُمسّ (يبقى للصفوف الأخرى).
                        nf = await db_manager.bump_txtry_not_found(
                            d.id, tx_id)
                        if nf >= TSA_NOT_FOUND_TRIES:
                            await deposit_auto_service.close_not_found_3x(
                                d, bot, tx_id)
                            logger.info(
                                "TSA reconcile: أُغلق الصف #%s بعد %s إخفاقات "
                                "find_tx (tsa_not_found_3x)", d.id, nf)
                    continue
                # تحقق ناجح → المحرك الكامل (قرارات D13/D14/الظل/القيد D7)
                user = await db_manager.get_user(d.user_id)
                if user is not None:
                    result = await deposit_auto_service.verify_and_credit(
                        d, tx_id, user, bot=bot, attempt=1,
                        gsm=row_gsm, system=True)  # [H-4] بلا حارس المستخدم
                    logger.info(
                        "TSA reconcile: نتيجة إعادة التحقق للصف #%s → %s",
                        d.id, getattr(result, "outcome", "?"))
                # نجاح أي نداء للصف يصفّر عدّاد الفشل الدائم (F4-4)
                _perm_fail_streak.pop(int(d.id), None)
            except Exception as exc:
                # [H-4-FIX] خطأ صف واحد لا يجهض الدورة — توثيق ومتابعة البقية
                logger.error(
                    "TSA reconcile: فشل غير متوقع للصف #%s (تُتابع بقية الصفوف): %s",
                    d.id, exc)
                continue

    await with_advisory_lock(TSA_RECONCILE_LOCK_KEY, _cycle)


async def watch_tsa_health(bot: Bot) -> None:
    """[POLICY:fail-fast] 30د + advisory 0x75A3 — فشلان متتاليان → WARNING؛
    403 → CRITICAL تنبيه الاشتراك (tsaadm_subscription_alert — R-7/OD-1)."""
    global _health_fail_streak
    # [V18/PHASE_4/D-3] عبر الواجهة المحايدة — ProviderForbiddenError يزدوج
    # بالوراثة مع TsaForbiddenError (سلوك V16 حرفياً — بوابة الانحدار 11).
    from services.payments import (
        ProviderForbiddenError,
        get_payment_provider,
    )
    from services.notification_service import notification_service
    from services.notifications._state import NotificationPriority
    from utils.translations import get_text

    async def _cycle() -> None:
        global _health_fail_streak
        try:
            await (await get_payment_provider()).probe()
            _health_fail_streak = 0
        except ProviderForbiddenError:
            _health_fail_streak += 1
            await notification_service.notify_admins(
                bot, get_text("tsaadm_subscription_alert", "ar"),
                priority=NotificationPriority.CRITICAL)
        except Exception as exc:
            _health_fail_streak += 1
            if _health_fail_streak >= 2:
                await notification_service.notify_admins(
                    bot, f"⚠️ TSA health check failed ×{_health_fail_streak}: "
                         f"{str(exc)[:200]}",
                    priority=NotificationPriority.HIGH)
            logger.warning("TSA health check failed (%s): %s",
                           _health_fail_streak, exc)

    await with_advisory_lock(TSA_HEALTH_LOCK_KEY, _cycle)


async def monitor_tsa_balances(bot: Bot) -> None:
    """[POLICY:fail-fast] 60د + advisory 0x75A4 — قراءة الرصيدين بالتبريد
    ب-6 (نتيجة مخزنة ≥30ث) + سطر التقرير اليومي + تجاوز عتبة
    tsa_balance_alert_usd → تنبيه «حان وقت التحوير» (OD-13)."""
    # [V18/PHASE_4/D-3] عبر الواجهة المحايدة — balances() يعيد شام بكل
    # عملاته (التبريد الداخلي ب-6 داخل العميل كما في V16) + سيريتيل SYP.
    from services.payments import get_payment_provider
    from services.settings_service import settings_service
    from services.notification_service import notification_service
    from services.notifications._state import NotificationPriority
    from utils.translations import get_text

    async def _cycle() -> None:
        from decimal import ROUND_HALF_UP, Decimal
        from services import deposit_auto_service
        provider = await get_payment_provider()
        threshold = await settings_service.get_tsa_balance_alert_usd()
        # [V14-LIVE-ENVELOPE] شام تحمل عملات معاً: قيمة الدولار المكافئة =
        # جزء USD الفعلي + جزء ل.س المحوَّل بسعر الصرف C-3.
        sham_usd_cents = None
        try:
            all_balances = await provider.balances()
            if "shamcash" in getattr(provider, "balances_errors", {}):
                raise RuntimeError(provider.balances_errors["shamcash"])
            sham = {b.currency: b.balance for b in all_balances
                    if b.account == "shamcash"}
            parts = []
            usd_part = sham.get("USD", Decimal("0"))
            parts.append(int((usd_part * Decimal("100")).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP)))
            syp_cents, _ = await deposit_auto_service._compute_syp_usd_cents(
                sham.get("SYP", Decimal("0")))
            if syp_cents is not None:
                parts.append(syp_cents)
            sham_usd_cents = sum(parts) if parts else None
        except Exception as exc:
            logger.warning("TSA balance (شام كاش): %s", exc)
        readers = [("شام كاش", sham_usd_cents)]
        try:
            if "syriatel" in getattr(provider, "balances_errors", {}):
                raise RuntimeError(provider.balances_errors["syriatel"])
            syr = next((b.balance for b in all_balances
                        if b.account == "syriatel"), Decimal("0"))
            syr_cents, _ = await deposit_auto_service._compute_syp_usd_cents(syr)
            readers.append(("سيريتيل كاش", syr_cents))
        except Exception as exc:
            logger.warning("TSA balance (سيريتيل كاش): %s", exc)
        for provider_name, cents in readers:
            if cents is None:
                continue
            if cents >= threshold * 100:
                await notification_service.notify_admins(
                    bot, get_text(
                        "tsaadm_balance_alert", "ar",
                        provider=provider_name, threshold=str(threshold)),
                    priority=NotificationPriority.HIGH)

    await with_advisory_lock(TSA_BALANCE_LOCK_KEY, _cycle)

# [V18 / PHASE_4 / D-7] انتهاء عناوين الكريبتو (0x75A2) ونبض الويبهوك
# (0x75A5) حُذفا مع بوابة white-label — لا عناوين مؤقتة ولا ويبهوك
# في V18 (الكريبتو رحلة TXID سحبَ عند مزوّد يملك القدرة — D-10).


# ══ [V22-CAP] مزامنة سعة حسابات سيريتيل (10د · 0x75A9) ═════════════════════

async def sync_syriatel_capacity(bot: Bot) -> None:
    """[V22-CAP] كل 10 دقائق: قراءة رصيد أقدم حسابين (غير المقروء أولاً)
    عبر ``syriatel_balance_for`` بإيقاع الوثائق (نداءان/دقيقة → 31ث بينهما)
    — دورة كاملة على N حساباً = ⌈N/2⌉ جولات؛ الأرصدة المقروءة تغذّي علامات
    الامتلاء في شاشة الزبون (deposit_auto_intro) وشاشة الأدمن (admin_pay_accounts).

    كل ائتمان متحقَّق يرفع الرصيد محلياً فوراً (apply_local_credit —
    deposit_auto_service) فالمهمة عدّال الحقيقة لا المصدر الوحيد. بلا حسابات
    مؤهلة → جولة صامتة (لا نداء)."""
    from services import syriatel_capacity

    async def _cycle() -> None:
        await syriatel_capacity.sync_stale_accounts(limit=2)

    await with_advisory_lock(SYRIATEL_CAPACITY_LOCK_KEY, _cycle)


# ══ [V19/PHASE_3/D-6 — O-6] نظافة رحلات الإيداع المهجورة ═══════════════════
HYGIENE_JOURNEYS_LOCK_KEY = 0x75A8  # عائلة 0x75Ax — هوية جديدة (عرف D15)

HYGIENE_JOURNEY_TTL_MIN = 30        # بلا علامة + عمر > 30 دقيقة → إغلاق نظامي


async def hygiene_journeys(bot: Bot) -> None:
    """[V19/PHASE_3/D-6 — خطة V19] كل 5 دقائق: صفوف رحلة **بلا علامة**
    (admin_message فارغ — زبون أدخل مبلغاً ثم غادر بلا دفع) عمرها >30 دقيقة
    تُغلق نظامياً ``abandoned_ttl`` عبر close_auto_deposit_journey (+ AuditLog
    DEPOSIT_JOURNEY_CLOSED).

    الإغلاق عند مخارج الرحلة (زر الإلغاء/الأوامر/تغيير الطريقة — wallet.py)
    يسبق هذه المهمة عادة؛ هذه ضمانة الملاذ الأخير لمن غادر بلا أي زر
    (انقطاع جلسة FSM). مسار المصالحة القائم (V14-JOURNEY-CLEANUP) يبقى
    خطاً ثانياً — كلتاهما idempotent (فحص PENDING + marker داخل المعاملة).

    لا تُمسّ أبداً: TXTRY (المصالحة مالكة إياه) · TSAV/UNDERPAID/AMBIG
    (قرار مالي معلق بيد الأدمن) — المستودع نفسه يفلتر."""
    from database.manager import db_manager

    async def _cycle() -> None:
        stale = await db_manager.list_abandoned_journeys(
            older_than_minutes=HYGIENE_JOURNEY_TTL_MIN)
        closed_total = 0
        for row in stale:
            closed_total += await db_manager.close_auto_deposit_journey(
                int(row.user_id), str(getattr(row, "provider", "") or ""),
                "abandoned_ttl")
        if closed_total:
            logger.info(
                "[V19/D-6] hygiene_journeys: أُغلقت %s رحلة مهجورة (> %s دقيقة)",
                closed_total, HYGIENE_JOURNEY_TTL_MIN)

    await with_advisory_lock(HYGIENE_JOURNEYS_LOCK_KEY, _cycle)
