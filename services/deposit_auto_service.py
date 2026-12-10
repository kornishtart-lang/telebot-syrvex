"""services/deposit_auto_service.py — محرك الإيداع التلقائي عبر TSA
[PLAN_TSA v2.0 / PHASE_15 — 15-ج-4] — المحرك المالي منفصل عن HTTP
(tsa_client) والحوار (handlers — ARCHITECTURE §7):

  * verify_and_credit — خريطة §5-ب حرفياً: pre-flight فريد (بلا قفل) →
    حارس محاولات → find_tx خارج أي جلسة DB (CORE-020) → فرز (DUP/
    NOT_FOUND/RATE_LIMITED/UPSTREAM/VERIFIED) → قرارات D13/D14 → الظل D9
    → القيد الذري D7 (complete_auto_verified_deposit).
  * queue_manual_fallback — [D20] قناة نصية بأزرار الحسم القائمة
    (المسار اليدوي شبكة الأمان الدائمة — F-1→F-19).
  * القاطع D10: عدّاد Redis tsa:upstream_fails (TTL ساعة) — عند 5 →
    tsa_auto_paused=true + AuditLog(TSA_CIRCUIT_OPEN) + CRITICAL.
المال Decimal/Integer حصراً (خط أحمر 3) · esc() للعرض · لا مفاتيح/PIN
في أي سجل (خط أحمر 5).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional

from services.payments.policy import (  # [V18/PHASE_10/D-3] بيتها المحايد
    TSA_CIRCUIT_THRESHOLD,
    TSA_CIRCUIT_TTL_S,
    TSA_FIND_ATTEMPTS_PER_HOUR,
    TSA_NOT_FOUND_TRIES,
)
# [V18 / PHASE_4 / D-3] المحرك محايد: يستهلك واجهة PaymentProvider حصراً —
# أخطاء TSA المترجمة تصل عبر شجرة payments.errors (تزدوج بالوراثة مع
# tsa_errors فكل except قائم في الاختبارات/المستهلكين يبقى صحيحاً).
from services.payments import (
    ProviderRateLimitedError,
    ProviderTransientError,
)
from services.payments.base import PaymentProvider
from utils.rate_limiter import check_rate_limit, retry_after_seconds
from utils.translations import get_text

logger = logging.getLogger(__name__)

# [V15-SPLIT] إشعارات قناة الأدمن فُصلت حرفياً إلى deposit_auto_notify.py
# (حد الـ500 — لا تغيير سلوكي؛ Facade أعادة استيراد بالأسماء القديمة).
from services.deposit_auto_notify import (  # noqa: F401,E402
    _after_commit,
    _audit_verify_event,
    _queue_verified_row,
    _send_channel_reject_reason,
    _send_channel_verified_line,
    _send_channel_verified_line_only,
    close_not_found_3x,        # [V20-P5/D-6] إغلاق عدّاد not_found الموحّد
    notify_auto_failed,
    queue_manual_fallback,
)

# ── نتائج الفرز (مصفوفة §3-د — عقود مثبتة §11) ──────────────────────────
OUTCOME_COMPLETED = "COMPLETED"             # قُيّد آلياً (D7)
OUTCOME_DUP = "DUP"                         # مرجع مستخدم/سباق فهرس (F-6)
OUTCOME_NOT_FOUND = "NOT_FOUND"             # found=false ({n} من 3 — F-1)
OUTCOME_NOT_FOUND_FINAL = "NOT_FOUND_FINAL" # الثالثة → إغلاق الرحلة (F-2 — V14)
OUTCOME_RATE_LIMITED = "RATE_LIMITED"       # 429 المزوّد حصراً (F-3 — رسالة الخدمة)
OUTCOME_USER_LIMITED = "USER_LIMITED"       # [V18.1/F3-3] حد المستخدم الداخلي (20/سا) — رسالة مستقلة عن 429
OUTCOME_UPSTREAM = "UPSTREAM"               # 502/503 → إعادة تلقائية (F-4/F-5)
OUTCOME_REJECTED_CHECK = "REJECTED_CHECK"   # أخفق الشرط الثلاثي (D12)
OUTCOME_OLD_TX = "OLD_TX"                   # أقدم من نافذة الحداثة (F-7)
OUTCOME_EUR_MANUAL = "EUR_MANUAL"           # EUR → طابور أدمن (D13 — F-8)
OUTCOME_OVER_CAP = "OVER_CAP"               # فوق سقف الفوري (F-9) → طابور
OUTCOME_UNDERPAID_MIN = "UNDERPAID_MIN"     # [V19/PHASE_2/D-5] تحت الحد الأدنى التلقائي → طابور قرار (لا ائتمان أعمى تحت الحد)
OUTCOME_SHADOW = "SHADOW"                   # الظل: بلا قيد (F-11 — D9)
OUTCOME_ERROR = "ERROR"                     # استثناء → إعادة تلقائية (F-18)


async def is_auto_journey_ready(provider: str) -> bool:
    """[V12-PAYMENT-HUB] هل رحلة المزوّد التلقائية ستعمل فعلاً الآن؟

    **المقياس الواحد:** التطبيق الحرفي انتقل إلى ``deposit_readiness.py``
    (``auto_journey_blockers`` — قائمة نواقص بمفاتيح i18n، ``not blockers``
    هو الجاهزية) لأن هذا الملف عند حد الـ500 سطر (عرف الملف الشقيق).
    كل المستهلكين (توجيه deposit_step2 · شارة ⚡ · مصفوفة بوابة الدفع ·
    إرشاد إضافة الطريقة) يقرؤون المقياس نفسه — قبله كان تشخيص اللوحة
    يفحص ``tsa_syriatel_gsm`` الرئيسي حصراً فيقول «جاهز» بينما الرحلة تقع
    يدوية (شكوى المالك: وجهتان متناقضتان لنفس السؤال).

    الفروق العقدية عن نسخة V7/V8: فحص **مفتاح TSA** (شام/سيريتيل) — بلا
    مفتاح كانت الرحلة تُعد جاهزة وتموت عند التحقق (TsaAuthError → يدوي في
    منتصفها)؛ سيريتيل: الحساب المكتمل = الرئيسي **أو** الإضافي (رقم+كود
    معاً) كما كان حرفياً (V8)."""
    from services.deposit_readiness import auto_journey_blockers
    return not await auto_journey_blockers(provider)


# [V21.3 — عرف V15-SPLIT/ADR-0003] التناوب الأحادي تقاعد من الاستهلاك
# (عرض كل الأكواد — D-1) لكنه يُعاد تصديره هنا كـ Facade: كل مستورد قائم
# (اختبارات V8/V20/V21 ترقّع das.pick_syriatel_account) يعمل بلا تعديل.
from services.deposit_account_search import (  # noqa: E402,F401
    find_syriatel_tx_any_account as _fanout_search,
    pick_syriatel_account,
)


@dataclass
class AutoVerifyResult:
    """نتيجة محرك التحقق — يقرؤها deposit_auto.py لصياغة رد المستخدم."""
    outcome: str
    deposit_id: Optional[int] = None
    final_cents: Optional[int] = None      # المبلغ الفعلي المتحقق (سنتات)
    fx_rate_used: Optional[str] = None
    currency: Optional[str] = None
    tx_id: Optional[str] = None
    raw_amount_text: Optional[str] = None
    retry_after: Optional[int] = None       # 429 → ثوانٍ حرفية من الرد (F-3)
    attempt: int = 1                        # عدّاد not_found للمستخدم
    reject_reason: Optional[str] = None    # D12: "outgoing" / "status=N"
    mismatch: bool = False                  # ادعى ≠ فعلي (F-10 — يُقيَّد الفعلي)
    claimed_cents: Optional[int] = None
    verified: bool = False                  # تحقق API ناجح (للظل/الطوابير)
    # ── [V19/PHASE_2/D-5] سياسة الناقص/الزائد الصريحة ──
    amount_status: str = "clean"            # clean | underpaid | overpaid
    amount_diff: str = ""                   # الفرق بعملة المقارنة (عرض)
    claimed_display: str = ""               # الادعاء بعملته الأصلية (عرض)
    fx_pinned_fell_back: bool = False       # سقط للسعر الحالي (عمر > نافذة ساعتين)


def _circuit_redis():
    """[POLICY:fail-open] عميل Redis للقاطع — من utils.lifecycle (نمط
    rate_limiter). غيابه = عدّاد بلا ذاكرة (R-14: مقبول — القاطع تحسين)."""
    try:
        from utils import lifecycle
        return getattr(lifecycle, "_g_redis", None)
    except Exception:
        return None


async def record_upstream_failure(bot=None) -> int:
    """[POLICY:fail-closed] [D10] عدّاد القاطع: 5 أعطال 502/503 متتالية
    (Redis tsa:upstream_fails TTL ساعة) → KV tsa_auto_paused=true +
    AuditLog(TSA_CIRCUIT_OPEN) + تنبيه CRITICAL — كل الإيداعات التلقائية
    تتحول يدوية فوراً حتى استئناف الأدمن (tsaadm:resume)."""
    redis = _circuit_redis()
    count = 1
    if redis is not None:
        try:
            count = int(await redis.incr("tsa:upstream_fails"))
            if count == 1:
                await redis.expire("tsa:upstream_fails", TSA_CIRCUIT_TTL_S)
        except Exception as exc:  # Redis معطل — بلا قاطع (R-14 مقبول)
            logger.warning("TSA: تعذر عدّ أعطال القاطع في Redis: %s", exc)
            return 1
    if count >= TSA_CIRCUIT_THRESHOLD:
        from services.settings_service import settings_service
        await settings_service.set_setting("tsa_auto_paused", "true")
        from database.manager import db_manager
        await db_manager.add_audit_log(
            admin_id=None, action="TSA_CIRCUIT_OPEN", target_type="TSA",
            target_id="circuit",
            details=f"فتح القاطع بعد {count} أعطال 502/503 متتالية")
        if bot is not None:
            from services.notification_service import notification_service
            from services.notifications._state import NotificationPriority
            await notification_service.notify_admins(
                bot, get_text("tsaadm_circuit_opened_alert", "ar", fails=count),
                priority=NotificationPriority.CRITICAL)
        logger.error("TSA: فُتح القاطع بعد %s أعطال متتالية — كل الإيداعات "
                     "التلقائية تتحول يدوية", count)
    return count


def _as_provider(client) -> PaymentProvider:
    """توافق الحقن: TsaClient خام (اختبارات V16 القائمة) يُغلَّف في
    TSAProvider فوراً — الترجمة والتطبيع موحّدان (D-4) بلا تعديل توقعات
    أي حارس قائم (قاعدة PHASE_9 الصارمة)."""
    from services.payments.providers.tsa import TSAProvider
    if isinstance(client, PaymentProvider):
        return client
    provider = TSAProvider()
    if client is not None:
        provider._injected_client = client
        provider._client = lambda self=provider, c=client: c  # type: ignore[method-assign]
    return provider


async def verify_and_credit(
    deposit,
    tx_id: str,
    user,
    bot=None,
    attempt: int = 1,
    client: Optional[PaymentProvider] = None,
    gsm: Optional[str] = None,
    system: bool = False,
) -> AutoVerifyResult:
    """[POLICY:fail-closed] [15-ج-4] المحرك — خريطة §5-ب حرفياً.

    المال fail-closed: كل شك → يدوي (مصفوفة F-1→F-19)؛ النداء HTTP خارج أي
    جلسة DB (CORE-020 — الخط الأحمر 2)؛ القيد عبر complete_auto_verified_deposit
    بترتيب القفل الموحد Deposit→User (D7/C-2).

    [V8-JOURNEY-FIX] ``gsm`` اختياري: حساب سيريتيل الذي اختير للتناوب عند بدء
    الرحلة (يُخزَّن في FSM **وعلى الصف** — TH-4) — **[V21.3/D-1]** صار «الحساب
    المفضل أولاً» فقط: البحث يمر عبر **كل** الحسابات المؤهلة (الزبون حوّل
    إلى أي كود — قرار المالك 2026-12-09) لا هذا الحساب حصراً.

    [H-4-FIX] ``system=True`` (مسار المصالحة/الإعادة النظامية): يتخطى حارس
    محاولات المستخدم — الحارس مضاد سبام المستخدمين لا يجب أن يخنق
    «ضمانة الملاذ الأخير» للمصالحة (كانت تتجاهل RATE_LIMITED بصمت وتُهمِل
    النتيجة فتبقى الصفوف معلقة بلا تحقق فعلي).
    """
    from database.manager import db_manager
    from services.settings_service import settings_service
    result = AutoVerifyResult(
        outcome=OUTCOME_ERROR, deposit_id=getattr(deposit, "id", None),
        attempt=max(1, int(attempt)),
        claimed_cents=int(deposit.amount_cents or 0))
    tx_id = (tx_id or "").strip()
    provider = str(getattr(deposit, "provider", "tsa_sham") or "tsa_sham")

    # ── pre-flight (SELECT بلا قفل — خارج أي معاملة): مرجع مكتمل سابقاً؟
    if await db_manager.find_completed_deposit_by_tx(tx_id):
        result.outcome = OUTCOME_DUP
        result.tx_id = tx_id
        return result

    # ── حارس المحاولات: [V18.1/F3-3 — استبدال A-3 بقرار F-O7] 20 محاولة
    # find_tx لكل مستخدم/ساعة + الوقت المتبقي **الحقيقي** (كان مصلّباً 3600)
    # + نتيجة مستقلة USER_LIMITED يميز «حدّي أنا» عن «الخدمة معطلة» (429).
    # [H-4-FIX] ``system`` (المصالحة/إعادة التحقق النظامية) يتخطاه — الحارس
    # مضاد سبام المستخدمين لا يخنق ضمانة الملاذ الأخير للمصالحة.
    if not system and not await check_rate_limit(
            f"tsa_find:{user.telegram_id}",
            TSA_FIND_ATTEMPTS_PER_HOUR, 3600):
        result.outcome = OUTCOME_USER_LIMITED
        # الوقت المتبقي الحقيقي حتى تحرر أقدم محاولة (بسقف 3600 ودنيا 30)
        remaining = await retry_after_seconds(
            f"tsa_find:{user.telegram_id}", 3600)
        result.retry_after = max(30, min(3600, int(remaining or 60)))
        return result

    pay_provider = _as_provider(client) if client else None
    if pay_provider is None:
        from services.payments import get_payment_provider
        pay_provider = await get_payment_provider()
    tx = None
    try:
        # ── نداء API خارج أي جلسة DB (CORE-020) — عبر الواجهة المحايدة (D-3)
        # [V21.3/D-1 — O-1] سيريتيل: البحث عبر **كل** الحسابات المؤهلة
        # (الحساب المفضل للرحلة أولاً) — الزبون حوّل لأي كود؛ البوت يحدد
        # الحساب الذي قبض المال ويستخرج العملية منه. شام كما كان حرفياً.
        if provider.endswith("syriatel"):
            tx, matched_gsm, reject = await _fanout_search(
                pay_provider, tx_id, gsm or "")
            if tx is not None and matched_gsm:
                # الحساب الذي قبض المال فعلاً يُسجَّل على الصف (شفافية
                # الأدمن — أي رقم من أرقام المتجر قبض) — أفضل جهد بلا قفل.
                try:
                    await db_manager.set_deposit_provider_gsm(
                        deposit.id, str(matched_gsm))
                except Exception as exc:
                    logger.warning(
                        "TSA: تعذر تسجيل الحساب القابض #%s (%s): %s",
                        deposit.id, matched_gsm, exc)
                # [V22-CAP] رصيد الحساب القابض يرتفع محلياً بمقدار العملية
                # فور التحقق (بلا نداء API) — لوح السعة يرى الامتلاء حال
                # وقوعه (شرح المالك: سقف الحساب 15000 ل.س — تعدد الأكواد).
                try:
                    from services import syriatel_capacity
                    await syriatel_capacity.apply_local_credit(
                        str(matched_gsm), tx.amount)
                except Exception as exc:  # أفضل جهد — لا يعطل الائتمان
                    logger.debug("V22-CAP: رفع الرصيد المحلي تخطّي: %s", exc)
            if tx is None and reject:
                result.outcome = OUTCOME_REJECTED_CHECK
                result.reject_reason = reject
                result.tx_id = tx_id
                await _send_channel_reject_reason(deposit, tx_id, reject, bot)
                return result
        else:
            tx = await pay_provider.find_sham_tx(tx_id, "")
    except ProviderRateLimitedError as exc:
        result.outcome = OUTCOME_RATE_LIMITED
        result.retry_after = exc.retry_after
        result.tx_id = tx_id
        return result
    except ProviderTransientError as exc:
        # F-4/F-5 [V14-UNMIX]: عدّاد القاطع++ ثم **إعادة تلقائية** — الصف
        # يبقى PENDING بعلامة TXTRY|{tx} (كتبها المعالج قبل النداء) فتتلقاه
        # مهمة المصالحة كل 60ث — لا تحويل يدوي بلا تحقق (بلاغ المالك).
        # [V18] عبر الواجهة: 502/503 مميزة بحمل status_code (ترجمة المزوّد).
        if getattr(exc, "status_code", None) in (502, 503):
            fails = await record_upstream_failure(bot)
            result.outcome = OUTCOME_UPSTREAM
            result.tx_id = tx_id
            logger.error("TSA: 502/503 أثناء التحقق (عدّاد القاطع=%s): %s",
                         fails, exc)
            await _audit_verify_event(deposit, "TSA_UPSTREAM_RETRY_QUEUED",
                                      f"502/503 — إعادة تلقائية للعملية {tx_id}")
            return result
        # بقية العابرة (مهلة/500): إعادة تلقائية عبر المصالحة — لا يدوي
        result.outcome = OUTCOME_ERROR
        result.tx_id = tx_id
        logger.error("TSA: فشل عابر أثناء التحقق (إعادة عبر المصالحة): %s", exc)
        await _audit_verify_event(deposit, "TSA_VERIFY_ERROR_RETRY_QUEUED",
                                  f"فشل عابر — إعادة تلقائية للعملية {tx_id}")
        return result
    except Exception as exc:
        # F-18 [V14-UNMIX]: استثناء غير متوقع → إعادة تلقائية عبر المصالحة
        # (الصف PENDING بعلامة TXTRY) — لا تحويل يدوي.
        logger.error("TSA: استثناء غير متوقع أثناء التحقق: %s", exc, exc_info=True)
        result.outcome = OUTCOME_ERROR
        result.tx_id = tx_id
        await _audit_verify_event(deposit, "TSA_VERIFY_ERROR_RETRY_QUEUED",
                                  f"استثناء غير متوقع — إعادة تلقائية للعملية {tx_id}")
        return result

    # ── found=false (HTTP 200 — تأكيد حي)
    if tx is None:
        if result.attempt >= TSA_NOT_FOUND_TRIES:
            # F-2 [V14-UNMIX]: الثالثة → **إغلاق الرحلة نظامياً** (رفض الصف
            # + إشعار قناة معلوماتي بلا أزرار + توثيق) — كان التحول
            # صامتاً لمسار الصورة اليدوية فيعتمد الأدمن إيداعاً لم يتحقق.
            result.outcome = OUTCOME_NOT_FOUND_FINAL
            result.tx_id = tx_id
            await db_manager.reject_deposit_system(
                deposit.id, f"tsa_not_found_final|{tx_id}")
            await notify_auto_failed(
                deposit, bot,
                reason_key="tsaadm_auto_failed_notice",
                reason_fmt={"reason": get_text("tsa_auto_fail_not_found",
                                                "ar", tries=TSA_NOT_FOUND_TRIES)},
                tx_id=tx_id)
        else:
            result.outcome = OUTCOME_NOT_FOUND       # F-1: (محاولة {n} من 3)
            result.tx_id = tx_id
        return result

    # ── ✅ متحقق (شرط D12) — قرارات D13/D14
    result.verified = True
    result.tx_id = tx_id
    result.currency = tx.currency
    result.raw_amount_text = str(tx.amount)
    currency = (tx.currency or "").strip().upper()
    now = datetime.now(timezone.utc)
    recency_hours = await settings_service.get_tsa_tx_recency_hours()  # [V18] محايد بسقوط توافقي
    if tx.dt is not None and (now - tx.dt) > timedelta(hours=recency_hours):
        # F-7: قديم → طابور أدمن «مُتحقَّق قديم» (المال متحقق — قرار الأدمن)
        await _queue_verified_row(deposit, tx, None, "recency",
                                    recency_hours, tx_id=tx_id)
        result.outcome = OUTCOME_OLD_TX
        await _send_channel_verified_line(
            deposit, tx, int(deposit.amount_cents), currency, tx_id, bot,
            claimed_cents=int(deposit.amount_cents or 0),
            reason=get_text("tsaadm_reason_old_tx", "ar"))
        return result
    if currency == "EUR":
        # F-8/D13: EUR بلا سعر موثق → طابور أدمن (المال متحقق)
        await _queue_verified_row(deposit, tx, None, "eur", None, tx_id=tx_id)
        result.outcome = OUTCOME_EUR_MANUAL
        await _send_channel_verified_line(
            deposit, tx, int(deposit.amount_cents), currency, tx_id, bot,
            claimed_cents=int(deposit.amount_cents or 0),
            reason=get_text("tsaadm_reason_eur", "ar"))
        return result

    # D13: تحويل العملة بالصيغة المصححة C-3
    if currency == "USD":
        final_cents = int((tx.amount * Decimal("100")).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP))
        fx_used = None
    elif currency == "SYP":
        # [V19/PHASE_2/D-4] السعر المثبّت للرحلة داخل نافذة ساعتين —
        # خارجه يسقط للسعر الحالي مع وسم audit (لا تغيير صامت).
        pinned_raw = str(getattr(deposit, "fx_rate_pinned", None) or "").strip()
        age_h = _deposit_age_hours(deposit)
        within_window = (age_h is None) or (age_h <= 2.0)
        use_pinned = bool(pinned_raw) and within_window
        if pinned_raw and not within_window:
            result.fx_pinned_fell_back = True
            await _audit_verify_event(
                deposit, "TSA_FX_PINNED_EXPIRED",
                f"السعر المثبّت ({pinned_raw}) تجاوز نافذة ساعتين "
                f"(عمر {age_h:.1f}س) — سقوط للسعر الحالي")
        final_cents, fx_used = await _compute_syp_usd_cents(
            tx.amount, pinned=(pinned_raw if use_pinned else None))
        if final_cents is None:
            # سعر غير صالح — [V14-UNMIX]: المال **متُحقَّق** فعلاً → طابور
            # «مُتحقَّق مسبقاً» بقرار أدمن (مثل EUR) — لا رسالة مبهمة بأزرار
            await _queue_verified_row(deposit, tx, None, "fx_invalid", None,
                                      tx_id=tx_id)
            result.outcome = OUTCOME_ERROR
            await _send_channel_verified_line(
                deposit, tx, int(deposit.amount_cents), currency, tx_id, bot,
                claimed_cents=int(deposit.amount_cents or 0),
                reason=get_text("tsaadm_reason_fx_invalid", "ar"))
            return result
    else:
        # عملة غير معروفة — المال متحقق: طابور قرار أدمن (لا يُخمَّن — عقد 4)
        await _queue_verified_row(deposit, tx, None, "unknown_currency", None,
                                  tx_id=tx_id)
        result.outcome = OUTCOME_ERROR
        await _send_channel_verified_line(
            deposit, tx, int(deposit.amount_cents), currency, tx_id, bot,
            claimed_cents=int(deposit.amount_cents or 0),
            reason=get_text("tsaadm_reason_unknown_currency", "ar"))
        return result
    result.final_cents = final_cents
    result.fx_rate_used = fx_used

    # ── [V19/PHASE_2/D-5] مقارنة الادعاء بفضاء العملة المُرسلة +
    # سياسة الناقص/الزائد الصريحة (تسامح ±0.5% يقتل إشعار mismatch الكاذب)
    claim_cur = str(getattr(deposit, "currency", None) or "").strip().upper()
    claim_raw = str(getattr(deposit, "raw_amount_text", None) or "").strip()
    if claim_cur == "SYP" and currency == "SYP" and claim_raw:
        try:
            claimed_space = Decimal(claim_raw)
        except Exception:
            claimed_space = Decimal("0")
        status, diff = _amount_status_vs_claim(claimed_space, tx.amount)
        result.claimed_display = f"{claim_raw} ل.س"
        diff_space = "SYP"
    else:
        status, diff = _amount_status_vs_claim(
            Decimal(int(deposit.amount_cents or 0)), Decimal(final_cents))
        result.claimed_display = (
            f"{claim_raw} {claim_cur}" if claim_raw
            else f"{(int(deposit.amount_cents or 0) / 100):.2f}$")
        diff_space = "USD"
    result.amount_status = status
    result.mismatch = status != "clean"
    if diff and diff > 0:
        result.amount_diff = _fmt_amount_diff(diff, diff_space)

    # ── [V19/PHASE_2/D-5] تحت الحد الأدنى التلقائي → طابور قرار أدمن
    # بعلامة UNDERPAID|min_auto (لا ائتمان أعمى تحت الحد) — العلامة تحمل
    # رقم العملية في موضع رابع (parts[3]) فيبصره extract_tx_from_marker
    # عند حسم الأدمن (يغلق ثقب B-2 في مساره الأخير المتبقي).
    min_auto_cents = await settings_service.get_tsa_min_auto_cents()
    if final_cents < int(min_auto_cents):
        await _queue_underpaid_min_row(
            deposit, tx, final_cents, tx_id,
            claimed_cents=int(deposit.amount_cents or 0))
        result.outcome = OUTCOME_UNDERPAID_MIN
        await _send_channel_verified_line(
            deposit, tx, final_cents, currency, tx_id, bot,
            claimed_cents=int(deposit.amount_cents or 0),
            reason=get_text("tsaadm_reason_underpaid_min", "ar",
                            amount=f"{final_cents / 100:.2f}",
                            min=f"{int(min_auto_cents) / 100:.2f}"))
        return result

    max_cents = await settings_service.get_tsa_max_auto_cents()
    if final_cents > max_cents:
        # F-9: فوق سقف الفوري → طابور «مُتحقَّق مسبقاً» بزر اعتماد واحد
        await _queue_verified_row(deposit, tx, final_cents, "over_cap",
                                    final_cents, tx_id=tx_id)
        result.outcome = OUTCOME_OVER_CAP
        await _send_channel_verified_line(
            deposit, tx, final_cents, currency, tx_id, bot,
            claimed_cents=int(deposit.amount_cents or 0),
            reason=get_text("tsaadm_reason_over_cap", "ar"))
        return result

    # ── D9: وضع الظل — تحقق بلا قيد (الاعتماد النهائي بيد الأدمن)
    if await settings_service.is_tsa_shadow_mode():
        await _queue_verified_row(deposit, tx, final_cents, "shadow", None,
                                    tx_id=tx_id)
        result.outcome = OUTCOME_SHADOW
        await _send_channel_verified_line(
            deposit, tx, final_cents, currency, tx_id, bot, shadow=True,
            claimed_cents=int(deposit.amount_cents or 0),
            reason=get_text("tsaadm_reason_shadow", "ar"))
        return result

    # ── القيد الذري D7 (ترتيب المسار القائم حرفياً — C-2)
    success, msg = await db_manager.complete_auto_verified_deposit(
        deposit_id=deposit.id, final_amount_cents=final_cents,
        provider=provider, tx_id=tx_id,
        raw_amount_text=str(tx.amount), fx_rate_used=fx_used or "")
    if not success:
        # DUP (خسر سباق الفهرس الفريد — سليم) أو معالج مسبقاً
        result.outcome = OUTCOME_DUP
        return result
    result.outcome = OUTCOME_COMPLETED
    # [V19/PHASE_2] mismatch محسوبة أعلاه بفضاء الادعاء + التسامح (F-10
    # القديم كان يقارن سنتات بالسعر اللحظي → إشعار كاذب عند انزياح السعر)
    # بعد الـ commit حصراً (ج-7): عمولة الإحالة idempotent بـ deposit_id
    # [V21.3-F3] ``system`` يُمرَّر: المصالحة (system=True) تحتفظ بإشعار
    # «تحديث الرصيد» للزبون؛ المسار الحي يكتفي بإيصال المعالج الموحّد.
    await _after_commit(deposit, tx_id, result, bot, system=system)
    return result


# [V18 / PHASE_4] الكريبتو أعيد بناؤه بنموذج TXID (D-7) في
# services/deposit_crypto_service.py — لا re-export للويبهوك المحذوف.


# ── [V19/PHASE_2] سياسة المبالغ النقية فُصلت إلى deposit_amount_policy.py
# (حد الـ500 — عرف V15-SPLIT) وتُعاد هنا كـ Facade (ADR-0003 — كل مستورد
# قائم/اختبار يبقى يعمل بلا تعديل).
from services.deposit_amount_policy import (  # noqa: E402,F401
    _AMOUNT_TOLERANCE,
    _compute_syp_usd_cents,
    _amount_status_vs_claim,
    _deposit_age_hours,
    _fmt_amount_diff,
    _queue_underpaid_min_row,
)
