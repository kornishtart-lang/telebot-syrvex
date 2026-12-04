"""services/deposit_auto_service.py — محرك الإيداع التلقائي عبر TSA
[PLAN_TSA v2.0 / PHASE_15 — 15-ج-4] — المحرك المالي منفصل عن HTTP
(tsa_client) والحوار (handlers — ARCHITECTURE §7):

  * verify_and_credit — خريطة §5-ب حرفياً: pre-flight فريد (بلا قفل) →
    حارس محاولات → find_tx خارج أي جلسة DB (CORE-020) → فرز (DUP/
    NOT_FOUND/RATE_LIMITED/UPSTREAM/VERIFIED) → قرارات D13/D14 → الظل D9
    → القيد الذري D7 (complete_auto_verified_deposit).
  * apply_crypto_webhook — [16-5] القيد على received_amount لا amount
    (المواصفة §4.3 CRITICAL) — مفصولة بملف شقيق (حد 500).
  * queue_manual_fallback — [D20] قناة نصية بأزرار الحسم القائمة
    (المسار اليدوي شبكة الأمان الدائمة — F-1→F-19).
  * القاطع D10: عدّاد Redis tsa:upstream_fails (TTL ساعة) — عند 5 →
    tsa_auto_paused=true + AuditLog(TSA_CIRCUIT_OPEN) + CRITICAL.
المال Decimal/Integer حصراً (خط أحمر 3) · esc() للعرض · لا مفاتيح/PIN
في أي سجل (خط أحمر 5).
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from utils.security import esc
from typing import Any, Optional

from services.tsa_client import (
    TSA_CIRCUIT_THRESHOLD,
    TSA_CIRCUIT_TTL_S,
    TSA_FIND_ATTEMPTS_PER_HOUR,
    TSA_NOT_FOUND_TRIES,
    TsaClient,
    get_tsa_client,
)
from services.tsa_errors import TsaRateLimitedError, TsaUpstreamError
from utils.rate_limiter import check_rate_limit
from utils.translations import get_text

logger = logging.getLogger(__name__)

# ── نتائج الفرز (مصفوفة §3-د — عقود مثبتة §11) ──────────────────────────
OUTCOME_COMPLETED = "COMPLETED"             # قُيّد آلياً (D7)
OUTCOME_DUP = "DUP"                         # مرجع مستخدم/سباق فهرس (F-6)
OUTCOME_NOT_FOUND = "NOT_FOUND"             # found=false ({n} من 3 — F-1)
OUTCOME_NOT_FOUND_FINAL = "NOT_FOUND_FINAL" # الثالثة → يدوي نهائي (F-2)
OUTCOME_RATE_LIMITED = "RATE_LIMITED"       # 429 (F-3) أو حارس المحاولات
OUTCOME_UPSTREAM = "UPSTREAM"               # 502/503 → يدوي (F-4/F-5)
OUTCOME_REJECTED_CHECK = "REJECTED_CHECK"   # أخفق الشرط الثلاثي (D12)
OUTCOME_OLD_TX = "OLD_TX"                   # أقدم من نافذة الحداثة (F-7)
OUTCOME_EUR_MANUAL = "EUR_MANUAL"           # EUR → يدوي (D13 — F-8)
OUTCOME_OVER_CAP = "OVER_CAP"               # فوق سقف الفوري (F-9) → طابور
OUTCOME_SHADOW = "SHADOW"                   # الظل: بلا قيد (F-11 — D9)
OUTCOME_ERROR = "ERROR"                     # استثناء → يدوي (F-18)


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


async def pick_syriatel_account() -> tuple[Optional[str], Optional[str]]:
    """[V8-JOURNEY-FIX] اختيار حساب سيريتيل للتناوب — يقرأه show_auto_intro:

    الحسابات المؤهلة = الرئيسي (tsa_syriatel_gsm + tsa_syriatel_cash_code)
    **و** الإضافية (tsa_syriatel_accounts) — بشرط اكتمال الثنائي (رقم+كود):
    حساب بلا كود لا يُعرض للزبون (الرقم محجوب دوماً). التناوب دقيقة بدقيقة
    (int(time)//60 % n — بلا حالة محفوظة بلا عدّاد بلا AuditLog spam) فيوزّع
    الإيداعات على الحسابات (حد الإيداع الأقصى لكل حساب لدى سيريتيل — مطلب
    المالك: حسابات الأصدقاء/الأقارب).
    """
    from services.settings_service import settings_service as _ss
    primary_gsm = await _ss.get_tsa_syriatel_gsm()
    primary_code = await _ss.get_tsa_syriatel_cash_code()
    entries: list[tuple[str, str]] = []
    if primary_gsm and primary_code:
        entries.append((primary_gsm, primary_code))
    for acc in await _ss.get_tsa_syriatel_accounts():
        gsm, code = str(acc.get("gsm") or ""), str(acc.get("code") or "")
        if gsm and code and (gsm, code) not in entries:
            entries.append((gsm, code))
    if not entries:
        return None, None
    idx = int(time.time() // 60) % len(entries)
    return entries[idx]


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


async def _compute_syp_usd_cents(amount_syp: Decimal) -> tuple[Optional[int], Optional[str]]:
    """[D13 — الصيغة المصححة C-3] syp_per_usd = Decimal(dollar_rate)/100
    (المخزَّن ×100) ثم usd_cents = (amount_syp*100/syp_per_usd) بـ
    ROUND_HALF_UP. أمثلة مرجعية محسوبة: 8500 SYP بسعر 12500 → 68 سنتاً ·
    8500/13000 → 65 · 482500/12500 → 3860. fx_rate_used = str(syp_per_usd)."""
    from services.settings_service import settings_service
    rate_raw = await settings_service.get_dollar_rate()
    syp_per_usd = Decimal(str(rate_raw)) / Decimal("100")
    if syp_per_usd <= 0:
        logger.error("TSA: dollar_rate غير صالح (%s) — تحويل يدوي", rate_raw)
        return None, None
    usd_cents = int((amount_syp * Decimal("100") / syp_per_usd).quantize(
        Decimal("1"), rounding=ROUND_HALF_UP))
    return usd_cents, str(syp_per_usd)


async def queue_manual_fallback(
    deposit, bot, lang: str = "ar", reason_key: str = "tsaadm_channel_fallback",
    reason_fmt: Optional[dict] = None,
) -> None:
    """[POLICY:fail-closed] [D20 / F-4] رسالة قناة **نصية** (لا صور) بأزرار
    الحسم القائمة get_deposit_verification_keyboard — نفس أزرار اليوم، صفر
    تعلم جديد للأدمن. admin_message_id يُحدَّث بمعرف الرسالة النصية."""
    if bot is None:
        return
    from config.settings import LOG_CHANNEL_ID
    if not LOG_CHANNEL_ID:
        return
    from utils.keyboards import get_deposit_verification_keyboard
    from database.manager import db_manager
    try:
        amount_cents = int(deposit.amount_cents or 0)
        text = get_text(
            reason_key, lang,
            id=deposit.id, amount=f"{amount_cents / 100:.2f}",
            **(reason_fmt or {}))
        admin_msg = await bot.send_message(
            LOG_CHANNEL_ID, text,
            reply_markup=get_deposit_verification_keyboard(
                deposit.id, amount_cents, lang),
            parse_mode="HTML")
        await db_manager.update_pending_deposit_admin_msg(
            deposit.id, admin_msg.message_id)
        await db_manager.add_audit_log(
            admin_id=None, action="TSA_FALLBACK_MANUAL", target_type="DEPOSIT",
            target_id=str(deposit.id), details=f"سبب التحويل اليدوي: {reason_key}")
    except Exception as exc:
        logger.error("TSA: فشل إرسال رسالة التحويل اليدوي للقناة: %s", exc)


async def _send_channel_verified_line(deposit, tx, final_cents: int,
                                      currency: str, tx_id: str,
                                      bot, shadow: bool = False) -> None:
    """[D9/D20] سطر القناة للتحقق الناجح + بانر الظل إن كان — رسالة نصية
    بأزرار الحسم القائمة (الظل: الاعتماد النهائي بيد الأدمن دائماً)."""
    if bot is None:
        return
    from config.settings import LOG_CHANNEL_ID
    if not LOG_CHANNEL_ID:
        return
    from utils.keyboards import get_deposit_verification_keyboard
    from database.manager import db_manager
    try:
        lang = "ar"
        text = get_text(
            "tsaadm_channel_verified_line", lang,
            amount=f"{final_cents / 100:.2f}", currency=currency or "",
            tx_id=esc(str(tx_id)[:64]), datetime=tx.datetime_text if tx else "")
        if shadow:
            text += "\n" + get_text("tsaadm_channel_shadow_banner", lang)
        admin_msg = await bot.send_message(
            LOG_CHANNEL_ID, text,
            reply_markup=get_deposit_verification_keyboard(
                deposit.id, int(final_cents), lang),
            parse_mode="HTML")
        await db_manager.update_pending_deposit_admin_msg(
            deposit.id, admin_msg.message_id)
    except Exception as exc:
        logger.error("TSA: فشل إرسال سطر القناة للتحقق الناجح: %s", exc)


async def verify_and_credit(
    deposit,
    tx_id: str,
    user,
    bot=None,
    attempt: int = 1,
    client: Optional[TsaClient] = None,
    gsm: Optional[str] = None,
) -> AutoVerifyResult:
    """[POLICY:fail-closed] [15-ج-4] المحرك — خريطة §5-ب حرفياً.

    المال fail-closed: كل شك → يدوي (مصفوفة F-1→F-19)؛ النداء HTTP خارج أي
    جلسة DB (CORE-020 — الخط الأحمر 2)؛ القيد عبر complete_auto_verified_deposit
    بترتيب القفل الموحد Deposit→User (D7/C-2).

    [V8-JOURNEY-FIX] ``gsm`` اختياري: حساب سيريتيل الذي اختير للتناوب عند بدء
    الرحلة (يُخزَّن في FSM) — التحقق يقع على الحساب الصحيح لا الرئيسي حصراً.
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

    # ── حارس المحاولات: 6 محاولات find_tx لكل مستخدم/ساعة (R-5)
    if not await check_rate_limit(
            f"tsa_find:{user.telegram_id}",
            TSA_FIND_ATTEMPTS_PER_HOUR, 3600):
        result.outcome = OUTCOME_RATE_LIMITED
        result.retry_after = 3600
        return result

    tsa = client or get_tsa_client()
    tx = None
    try:
        # ── نداء API خارج أي جلسة DB (CORE-020)
        if provider == "tsa_syriatel":
            tx = await tsa.find_syriatel_tx(tx_id, gsm=gsm)
            if tx is None and tsa.last_reject_reason:
                result.outcome = OUTCOME_REJECTED_CHECK
                result.reject_reason = tsa.last_reject_reason
                result.tx_id = tx_id
                await _send_channel_reject_reason(deposit, tx_id, tsa.last_reject_reason, bot)
                return result
        else:
            tx = await tsa.find_sham_tx(tx_id)
    except TsaRateLimitedError as exc:
        result.outcome = OUTCOME_RATE_LIMITED
        result.retry_after = exc.retry_after
        result.tx_id = tx_id
        return result
    except TsaUpstreamError as exc:
        # F-4/F-5: عدّاد القاطع++ ثم تحويل يدوي
        fails = await record_upstream_failure(bot)
        result.outcome = OUTCOME_UPSTREAM
        result.tx_id = tx_id
        logger.error("TSA: 502/503 أثناء التحقق (عدّاد القاطع=%s): %s", fails, exc)
        await queue_manual_fallback(deposit, bot)
        return result
    except Exception as exc:
        # F-18: استثناء غير متوقع → يدوي fail-closed
        logger.error("TSA: استثناء غير متوقع أثناء التحقق: %s", exc, exc_info=True)
        result.outcome = OUTCOME_ERROR
        result.tx_id = tx_id
        await queue_manual_fallback(deposit, bot)
        return result

    # ── found=false (HTTP 200 — تأكيد حي)
    if tx is None:
        if result.attempt >= TSA_NOT_FOUND_TRIES:
            result.outcome = OUTCOME_NOT_FOUND_FINAL  # F-2: يدوي نهائي
            await queue_manual_fallback(deposit, bot)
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
    recency_hours = await settings_service.get_tsa_tx_recency_hours()
    if tx.dt is not None and (now - tx.dt) > timedelta(hours=recency_hours):
        # F-7: قديم → طابور أدمن «مُتحقَّق قديم» (يدوي)
        await _queue_verified_row(deposit, tx, None, "recency", recency_hours)
        result.outcome = OUTCOME_OLD_TX
        await _send_channel_verified_line(deposit, tx, int(deposit.amount_cents), currency, tx_id, bot)
        return result
    if currency == "EUR":
        # F-8/D13: EUR بلا سعر موثق → توجيه يدوي
        await _queue_verified_row(deposit, tx, None, "eur", None)
        result.outcome = OUTCOME_EUR_MANUAL
        await _send_channel_verified_line(deposit, tx, int(deposit.amount_cents), currency, tx_id, bot)
        return result

    # D13: تحويل العملة بالصيغة المصححة C-3
    if currency == "USD":
        final_cents = int((tx.amount * Decimal("100")).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP))
        fx_used = None
    elif currency == "SYP":
        final_cents, fx_used = await _compute_syp_usd_cents(tx.amount)
        if final_cents is None:  # سعر غير صالح → يدوي fail-closed
            await _queue_verified_row(deposit, tx, None, "fx_invalid", None)
            result.outcome = OUTCOME_ERROR
            await queue_manual_fallback(deposit, bot)
            return result
    else:
        # عملة غير معروفة → يدوي (المال لا يُخمَّن — عقد الختام 4)
        await _queue_verified_row(deposit, tx, None, "unknown_currency", None)
        result.outcome = OUTCOME_ERROR
        await queue_manual_fallback(deposit, bot)
        return result
    result.final_cents = final_cents
    result.fx_rate_used = fx_used

    max_cents = await settings_service.get_tsa_max_auto_cents()
    if final_cents > max_cents:
        # F-9: فوق سقف الفوري → طابور «مُتحقَّق مسبقاً» بزر اعتماد واحد
        await _queue_verified_row(deposit, tx, final_cents, "over_cap", final_cents)
        result.outcome = OUTCOME_OVER_CAP
        await _send_channel_verified_line(deposit, tx, final_cents, currency, tx_id, bot)
        return result

    # ── D9: وضع الظل — تحقق بلا قيد (الاعتماد النهائي بيد الأدمن)
    if await settings_service.is_tsa_shadow_mode():
        await _queue_verified_row(deposit, tx, final_cents, "shadow", None)
        result.outcome = OUTCOME_SHADOW
        await _send_channel_verified_line(deposit, tx, final_cents, currency, tx_id, bot, shadow=True)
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
    result.mismatch = int(deposit.amount_cents or 0) != final_cents  # F-10
    # بعد الـ commit حصراً (ج-7): عمولة الإحالة idempotent بـ deposit_id
    await _after_commit(deposit, tx_id, result, bot)
    return result


async def _after_commit(deposit, tx_id: str, result: AutoVerifyResult, bot) -> None:
    """[ج-7] بعد commit الناجح حصراً: إشعار تغير الرصيد + سطر LOG_CHANNEL
    (tsaadm_channel_verified_line) + عمولة الإحالة (نفس نداء المسار اليدوي —
    idempotent بـ deposit_id). إشعار نجاح المستخدم التفصيلي (tsa_dep_success
    مع الفرق mismatch) مسؤولية المعالج (deposit_auto.py)."""
    if bot is None:
        return
    from services.notification_service import notification_service
    try:
        await _send_channel_verified_line_only(deposit, result, tx_id, bot)
    except Exception as exc:
        logger.warning("TSA: فشل سطر القناة بعد الائتمان (fail-open): %s", exc)
    try:
        await notification_service.notify_balance_change(
            bot, deposit.user_id, result.final_cents,
            reason=get_text("wallet_deposit_reason", "ar", deposit_id=deposit.id),
            user_lang="ar")
    except Exception as exc:
        logger.warning("TSA: فشل إشعار تغير الرصيد (fail-open): %s", exc)
    try:
        from services.referral_service import referral_service
        await referral_service.distribute_commission_on_deposit(
            user_id=deposit.user_id, deposit_id=deposit.id,
            amount_cents=result.final_cents, bot=bot)
    except Exception as exc:
        logger.warning("TSA: تخطيت عمولة الإحالة بعد الائتمان التلقائي: %s", exc)


async def _send_channel_verified_line_only(deposit, result: AutoVerifyResult,
                                           tx_id: str, bot) -> None:
    """سطر ملخص LOG_CHANNEL بعد القيد الآلي الناجح (D20 — رسالة نصية)."""
    from config.settings import LOG_CHANNEL_ID
    if not LOG_CHANNEL_ID:
        return
    from database.manager import db_manager
    text = get_text(
        "tsaadm_channel_verified_line", "ar",
        amount=f"{(result.final_cents or 0) / 100:.2f}",
        currency=result.currency or "", tx_id=esc(str(tx_id)[:64]), datetime="")
    admin_msg = await bot.send_message(LOG_CHANNEL_ID, text, parse_mode="HTML")
    await db_manager.update_pending_deposit_admin_msg(deposit.id, admin_msg.message_id)


async def _queue_verified_row(deposit, tx, actual_cents: Optional[int],
                              reason: str, detail: Any) -> None:
    """[F-7/F-8/F-9/F-11] وسم صف PENDING بعلامة طابور القرار + تعيين المبلغ
    الفعلي (اعتماد الضغطة الواحدة القائم يقيّد الفعلي — شفاف للأدمن)."""
    from database.manager import db_manager
    try:
        marker = f"TSAV|{reason}|{detail if detail is not None else ''}"
        if reason == "recency":
            marker = f"TSAV|recency|{detail}"
        await db_manager.mark_deposit_queue_reason(deposit.id, marker)
        if actual_cents is not None:
            await db_manager.set_deposit_amount_cents(deposit.id, actual_cents)
    except Exception as exc:
        logger.error("TSA: فشل وسم صف طابور القرار #%s: %s", deposit.id, exc)


async def _send_channel_reject_reason(deposit, tx_id: str, reason: str, bot) -> None:
    """[D12/OD-4] رسالة قناة بالسبب الدقيق للرفض (صادر/حالة غير مكتملة) —
    تسريع قرار الأدمن اليدوي. رسالة نصية بأزرار الحسم القائمة (D20)."""
    if bot is None:
        return
    from config.settings import LOG_CHANNEL_ID
    if not LOG_CHANNEL_ID:
        return
    try:
        from utils.keyboards import get_deposit_verification_keyboard
        key = ("tsaadm_verify_rej_outgoing"
               if reason == "outgoing" else "tsaadm_verify_rej_status")
        text = (get_text("tsaadm_channel_fallback", "ar", reason=reason)
                + "\n\n" + get_text(key, "ar"))
        admin_msg = await bot.send_message(
            LOG_CHANNEL_ID, text,
            reply_markup=get_deposit_verification_keyboard(
                deposit.id, int(deposit.amount_cents or 0), "ar"),
            parse_mode="HTML")
        from database.manager import db_manager
        await db_manager.update_pending_deposit_admin_msg(
            deposit.id, admin_msg.message_id)
    except Exception as exc:
        logger.error("TSA: فشل إرسال سبب الرفض للقناة: %s", exc)

# ── [PHASE_16 / 16-5] الكريبتو — خريطة §5-ج ───────────────────────────────
# فُصل إلى services/deposit_crypto_service.py (حد الـ500 سطر) — إعادة التصدير
# تحفظ العقد المثبت §11 (deposit_auto_service.apply_crypto_webhook حرفياً):
from services.deposit_crypto_service import (  # noqa: F401,E402
    apply_crypto_webhook,
)
