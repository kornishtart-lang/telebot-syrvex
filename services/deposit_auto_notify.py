"""services/deposit_auto_notify.py — إشعارات قناة الأدمن للإيداع التلقائي
[V15-SPLIT — فُصلت حرفياً من deposit_auto_service.py (كان 593 سطراً — فوق
حد الـ500 الملزم لملفات الخطة) بنفس عرف الأرحلة القائمة: **لا أي تغيير
سلوكي** — نفس الشيفرة مكاناً جديداً، والمحرك يعيد استيرادها بالأسماء
القديمة (عقد Facade — كل مستورد قائم يعمل بلا تعديل).

المحتوى (كلها fail-open/fail-closed كما كانت):
  * notify_auto_failed (وقديمه queue_manual_fallback) — [V14-UNMIX] إشعار
    معلوماتي بلا أي أزرار قبول — لا قرار مالي بلا تحقق.
  * سطر القناة للتحقق الناجح (+ بانر الظل D9) وسطر الملخص بعد الائتمان
    + إشعار تغير الرصيد + عمولة الإحالة بعد الـ commit حصراً (ج-7).
  * وسم طوابير القرار (TSAV|reason|detail|tx) + توثيق الأحداث + إشعار
    أسباب الرفض الدقيقة (صادر/حالة) — كلها بلا أزرار قبول.
"""
from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:  # pragma: no cover — حاشية فقط (لا استيراد دائري)
    from services.deposit_auto_service import AutoVerifyResult

from utils.security import esc
from utils.translations import get_text

logger = logging.getLogger(__name__)

# [H-1-FIX] إشعارات القناة الحاملة للقرارات المالية لم تعد «أفضل جهد» بلا
# إعادة — فشل send (429 قناة تحت الضغط/انقطاع) كان يعني سطر التحقق/بانر
# الظل بأزرار الاعتماد لا يصل أحداً أبداً → أموال مستقبلة غير مرئية حتى
# 48س ثم رفض نظامي. الآن: محاولات محدودة (3) بفواصل قصيرة تحترم مهلة
# تيليغرام (TelegramRetryAfter)، والفشل النهائي يُوثّق في AuditLog — لا
# ضياع صامت. (إشعار المستخدم الفرد يبfail-open كما كان — هذا للقرار المالي.)
_NOTIFY_ATTEMPTS = 3
_NOTIFY_MAX_BACKOFF_S = 8.0


async def _send_channel_with_retry(bot, chat_id: int, text: str,
                                    reply_markup=None,
                                    parse_mode: str = "HTML"):
    """[H-1-FIX] إرسال قناة قرار مالي بمحاولات محدودة — يعيد message أو None.

    * ``aiogram`` 429 (TelegramRetryAfter) → انتظار retry_after مقيداً بـ
      ``_NOTIFY_MAX_BACKOFF_S`` (لا يعلّق المهام المجدولة).
    * فشل عابر آخر (شبكة/5xx) → فاصل قصير متزايد (1ث ثم 3ث).
    * الفشل النهائي → None (المستدعي يوثّق AuditLog — لا صمت)."""
    last_exc: Optional[Exception] = None
    for attempt in range(1, _NOTIFY_ATTEMPTS + 1):
        try:
            return await bot.send_message(
                chat_id, text, reply_markup=reply_markup,
                parse_mode=parse_mode)
        except Exception as exc:  # aiogram/base — التفصيل في السجل المنقّى
            last_exc = exc
            retry_after = 0.0
            ra = getattr(exc, "retry_after", None)
            if isinstance(ra, (int, float)) and ra > 0:
                retry_after = min(float(ra), _NOTIFY_MAX_BACKOFF_S)
            if attempt < _NOTIFY_ATTEMPTS:
                wait = retry_after or (1.0 if attempt == 1 else 3.0)
                logger.warning(
                    "TSA-CH: فشل إرسال قناة (محاولة %s/%s — إعادة بعد %.1fث): %s",
                    attempt, _NOTIFY_ATTEMPTS, wait, exc)
                await asyncio.sleep(wait)
    logger.error(
        "TSA-CH: فشل إرسال قناة القرار نهائياً بعد %s محاولات: %s",
        _NOTIFY_ATTEMPTS, last_exc)
    return None


async def _audit_notify_failure(context: str, deposit_id: int,
                                exc: Exception) -> None:
    """[H-1-FIX] توثيق فشل الإشعار الحامل لقرار مالي — الفشل الصامت كان
    يخفي أموالاً معلقة عن الأدمن بالكامل (وضع الظل + عطل قناة = رفض 48س)."""
    try:
        from database.manager import db_manager
        await db_manager.add_audit_log(
            admin_id=None, action="TSA_NOTIFY_FAILED",
            target_type="DEPOSIT", target_id=str(deposit_id),
            details=f"فشل إشعار قناة القرار ({context}) بعد المحاولات: "
                    f"{str(exc)[:200]}")
    except Exception as audit_exc:
        logger.error("TSA-CH: فشل توثيق فشل الإشعار نفسه: %s", audit_exc)


async def notify_auto_failed(
    deposit, bot, reason_key: str = "tsaadm_auto_failed_notice",
    reason_fmt: Optional[dict] = None, tx_id: str = "",
) -> None:
    """[V14-UNMIX] إشعار قناة **معلوماتي فقط — بلا أي أزرار قبول/رفض**:

    [بلاغ المالك 2026-12-05 «لا نعد نخلط الدفع اليدوي بالتلقائي»]: كان
    ``queue_manual_fallback`` يرسل للقناة رسالة مبهمة (بلا مستخدم ولا
    مزوّد ولا رقم عملية — وبحامل ``{reason}`` غير معبّىء كما ظهر بلقطة
    الشاشة: «تحويل يدوي: تعذّر التحقق التلقائي ({reason})») **مع أزرار
    قبول المبلغ** — فيعتمد الأدمن إيداعاً لم يتحقق أصلاً. الآن: الرحلة
    التلقائية تُغلق نظامياً عند فشلها النهائي (رفض الصف + توثيق) ويصل
    الأدمن سطر شفافية كامل بلا أي إجراء مطلوب — لا قرار مالي بلا تحقق."""
    if bot is None:
        return
    from config.settings import LOG_CHANNEL_ID
    if not LOG_CHANNEL_ID:
        return
    from database.manager import db_manager
    try:
        amount_cents = int(deposit.amount_cents or 0)
        claimed = str(getattr(deposit, "raw_amount_text", None) or "").strip()
        currency = str(getattr(deposit, "currency", None) or "")
        if claimed:
            if currency and currency != "USD":
                claimed = f"{claimed} {currency} (≈ {amount_cents / 100:.2f}$)"
        else:
            claimed = f"{amount_cents / 100:.2f}$"
        text = get_text(
            reason_key, "ar",
            id=deposit.id, user=esc(str(deposit.user_id)),
            provider=str(getattr(deposit, "provider", "") or "tsa"),
            amount=claimed, tx_id=esc(str(tx_id)[:64]),
            **(reason_fmt or {}))
        admin_msg = await _send_channel_with_retry(
            bot, LOG_CHANNEL_ID, text, parse_mode="HTML")
        if admin_msg is None:
            await _audit_notify_failure(
                "auto_failed_notice", deposit.id, RuntimeError("send failed"))
            return
        await db_manager.update_pending_deposit_admin_msg(
            deposit.id, admin_msg.message_id)
        await db_manager.add_audit_log(
            admin_id=None, action="TSA_AUTO_FAILED_CLOSED", target_type="DEPOSIT",
            target_id=str(deposit.id),
            details=f"إغلاق رحلة تلقائية فاشلة: {reason_key} · العملية {tx_id}")
    except Exception as exc:
        logger.error("TSA: فشل إرسال إشعار فشل التحقق للقناة: %s", exc)


# [V14-UNMIX] عقد الاسم القديم يُحفظ توافقياً — السلوك الجديد إشعار معلوماتي
# بلا أزرار (queue_manual_fallback = notify_auto_failed) — لا تحويل يدوي.
queue_manual_fallback = notify_auto_failed


def _claimed_note_of(deposit, claimed_cents, final_cents) -> str:
    """[V19/PHASE_2/D-5] سطر الادعاء بعملته الحقيقية — الأدمن يرى «ادّعى
    50,000 ل.س (≈ 4.00$)» لا دولاراً صامتاً (كان "ادّعى 4.00$" مقنّعاً).

    [V21-NOVA-PARITY] رحلة بلا ادعاء (افتتاحية نوفا — amount_cents=0):
    صفر ادعاء = لا سطر ادعاء أصلاً («ادّعى 0.00$» هراء بصري) — نفس عقد
    _amount_status_vs_claim (claimed ≤ 0 → clean)."""
    try:
        if (claimed_cents is None or int(claimed_cents) <= 0
                or int(claimed_cents) == int(final_cents or 0)):
            return ""
        raw = str(getattr(deposit, "raw_amount_text", None) or "").strip()
        cur = str(getattr(deposit, "currency", None) or "").strip().upper()
        usd = f"{int(claimed_cents) / 100:.2f}"
        if raw and cur == "SYP":
            return f" · ادّعى {raw} ل.س (≈ {usd}$)"
        if raw and cur:
            return f" · ادّعى {raw} {cur} (≈ {usd}$)"
        return f" · ادّعى {usd}$"
    except Exception:
        return ""


def _status_mark_of(result) -> str:
    """[V19/PHASE_2/D-5 — O-4] علامة الحالة لسطر القناة: ناقص/زائد — الأدمن
    يرى القصة كاملة بلا فتح قاعدة بيانات (UNDERPAID/OVERPAID بعلامتها)."""
    status = str(getattr(result, "amount_status", "") or "")
    if status == "underpaid":
        return " ⚠️ ناقص"
    if status == "overpaid":
        return " ➕ زائد"
    return ""


async def _send_channel_verified_line(deposit, tx, final_cents: int,
                                      currency: str, tx_id: str,
                                      bot, shadow: bool = False,
                                      claimed_cents: Optional[int] = None,
                                      reason: str = "") -> None:
    """[D9/D20/V14-CONTEXT] سطر القناة للتحقق الناجح + بانر الظل إن كان —
    رسالة نصية بأزرار الحسم القائمة (الظل: الاعتماد النهائي بيد الأدمن).

    [V14-CONTEXT] بلاغ المالك: رسائل القناة كانت بلا مستخدم ولا مزوّد —
    الأدمن لا يعرف لمن ولأي محفظة. الآن كل سطر يحمل: رقم الطلب · المستخدم
    · المزوّد · المبلغ الفعلي المتحقق بعملته · رقم العملية · الادعاء
    الأصلي إن اختلف (F-10) · سبب الطابور إن وجد."""
    if bot is None:
        return
    from config.settings import LOG_CHANNEL_ID
    if not LOG_CHANNEL_ID:
        return
    from utils.keyboards import get_deposit_verification_keyboard
    from database.manager import db_manager
    try:
        lang = "ar"
        claimed_note = _claimed_note_of(deposit, claimed_cents, final_cents)
        text = get_text(
            "tsaadm_channel_verified_line", lang,
            id=deposit.id, user=esc(str(deposit.user_id)),
            provider=str(getattr(deposit, "provider", "") or "tsa"),
            amount=f"{final_cents / 100:.2f}", currency=currency or "",
            tx_id=esc(str(tx_id)[:64]), datetime=tx.datetime_text if tx else "",
            claimed_note=claimed_note)
        if shadow:
            text += "\n" + get_text("tsaadm_channel_shadow_banner", lang)
        if reason:
            text += "\n" + get_text("tsaadm_channel_reason_line", "ar",
                                     reason=reason)
        admin_msg = await _send_channel_with_retry(
            bot, LOG_CHANNEL_ID, text,
            reply_markup=get_deposit_verification_keyboard(
                deposit.id, int(final_cents), lang,
                provider=str(getattr(deposit, "provider", "") or "")),
            parse_mode="HTML")
        if admin_msg is None:
            await _audit_notify_failure(
                "verified_line", deposit.id, RuntimeError("send failed"))
            return
        await db_manager.update_pending_deposit_admin_msg(
            deposit.id, admin_msg.message_id)
    except Exception as exc:
        logger.error("TSA: فشل إرسال سطر القناة للتحقق الناجح: %s", exc)

async def _after_commit(deposit, tx_id: str, result: AutoVerifyResult,
                         bot, system: bool = False) -> None:
    """[ج-7] بعد commit الناجح حصراً: سطر LOG_CHANNEL
    (tsaadm_channel_verified_line) + عمولة الإحالة (نفس نداء المسار اليدوي —
    idempotent بـ deposit_id). إشعار نجاح المستخدم التفصيلي (tsa_dep_success
    مع الفرق mismatch) مسؤولية المعالج (deposit_auto.py).

    [V21.3-F3 — بلاغ الميدان «البوت يصبح عشوائي ويرسل العديد من
    الأزرار/الرسائل»] إشعار «تحديث الرصيد» المنفصل يُرسل الآن **في مسار
    المصالحة حصراً** (``system=True`` — هناك لا إيصال يصل الزبون فالإشعار
    هو إخطاره الوحيد). المسار الحي (``system=False``) يكتفي بإيصال
    المعالج الموحّد الذي يحمل الرصيد الحي بعد القيد أصلاً (D-9: قراءة
    واحدة) — كان الزبون يتلقى رسالتين متتاليتين بنفس الأرقام (تحديث
    الرصيد + إيصال) فوق بطاقة ثالثة عالقة."""
    if bot is None:
        return
    from services.notification_service import notification_service
    try:
        await _send_channel_verified_line_only(deposit, result, tx_id, bot)
    except Exception as exc:
        logger.warning("TSA: فشل سطر القناة بعد الائتمان (fail-open): %s", exc)
    if system:
        # المصالحة/إعادة التحقق النظامية: لا معالج حياً سيعرض إيصالاً —
        # «تحديث الرصيد» هو إخطار الزبون الوحيد هنا (كما كان دائماً).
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
    """سطر ملخص LOG_CHANNEL بعد القيد الآلي الناجح (D20 — رسالة نصية).
    [V14-CONTEXT] نفس سياق السطر الكامل: مستخدم + مزوّد + الادعاء إن اختلف.
    [V19/PHASE_2/D-5 — O-4] الادعاء بعملته الحقيقية + علامة ناقص/زائد في
    سطر القناة (الأدمن يرى القصة كاملة بلا فتح قاعدة بيانات)."""
    from config.settings import LOG_CHANNEL_ID
    if not LOG_CHANNEL_ID:
        return
    from database.manager import db_manager
    claimed_note = _claimed_note_of(
        deposit, int(getattr(deposit, "amount_cents", 0) or 0),
        int(result.final_cents or 0))
    mark = _status_mark_of(result)
    text = get_text(
        "tsaadm_channel_verified_line", "ar",
        id=deposit.id, user=esc(str(deposit.user_id)),
        provider=str(getattr(deposit, "provider", "") or "tsa"),
        amount=f"{(result.final_cents or 0) / 100:.2f}",
        currency=result.currency or "", tx_id=esc(str(tx_id)[:64]), datetime="",
        claimed_note=claimed_note) + mark
    admin_msg = await _send_channel_with_retry(
        bot, LOG_CHANNEL_ID, text, parse_mode="HTML")
    if admin_msg is None:
        await _audit_notify_failure(
            "post_commit_line", deposit.id, RuntimeError("send failed"))
        return
    await db_manager.update_pending_deposit_admin_msg(
        deposit.id, admin_msg.message_id)


async def _audit_verify_event(deposit, action: str, details: str) -> None:
    """[V14-UNMIX] توثيق مسار الإعادة التلقائية (502/503/استثناء) — الصف
    يبقى PENDING بعلامة TXTRY فتتلقاه المصالحة؛ الأثر يُوثّق للأدمن."""
    try:
        from database.manager import db_manager
        await db_manager.add_audit_log(
            admin_id=None, action=action, target_type="DEPOSIT",
            target_id=str(deposit.id), details=details)
    except Exception as exc:
        logger.warning("TSA: فشل توثيق حدث التحقق #%s: %s", deposit.id, exc)


async def _queue_verified_row(deposit, tx, actual_cents: Optional[int],
                              reason: str, detail: Any,
                              tx_id: str = "") -> None:
    """[F-7/F-8/F-9/F-11] وسم صف PENDING بعلامة طابور القرار + تعيين المبلغ
    الفعلي (اعتماد الضغطة الواحدة القائم يقيّد الفعلي — شفاف للأدمن).
    [V14] العلامة تحمل رقم العملية **كما دخل المستخدم** (``TSAV|reason|
    detail|tx``) فيستطيع زر «إعادة تحقق» الرجوع للتحقق الحي بنفس الرقم
    الذي نجح البحث به — لا نص العلامة كاملاً كما كان (V14-RETRY-FIX)."""
    from database.manager import db_manager
    try:
        marker = (f"TSAV|{reason}|{detail if detail is not None else ''}"
                  f"|{tx_id or getattr(tx, 'tran_id', '')}")
        await db_manager.mark_deposit_queue_reason(deposit.id, marker[:500])
        if actual_cents is not None:
            await db_manager.set_deposit_amount_cents(deposit.id, actual_cents)
    except Exception as exc:
        logger.error("TSA: فشل وسم صف طابور القرار #%s: %s", deposit.id, exc)


async def _send_channel_reject_reason(deposit, tx_id: str, reason: str, bot) -> None:
    """[D12/OD-4/V14-UNMIX] إشعار قناة معلوماتي بالسبب الدقيق للرفض
    (صادر/حالة غير مكتملة) — **بلا أزرار قبول**: المال لم يتحقق وارداً فلا
    يُعرض قرار مالي. الرحلة تكمل عدّ محاولاتها (تُغلق نظامياً في الثالثة)
    والتوثيق للأدمن شفافية لا إجراء."""
    if bot is None:
        return
    from config.settings import LOG_CHANNEL_ID
    if not LOG_CHANNEL_ID:
        return
    try:
        key = ("tsaadm_verify_rej_outgoing"
               if reason == "outgoing" else "tsaadm_verify_rej_status")
        text = get_text("tsaadm_auto_failed_notice", "ar",
                        id=deposit.id, user=esc(str(deposit.user_id)),
                        provider=str(getattr(deposit, "provider", "") or "tsa"),
                        amount=f"{int(deposit.amount_cents or 0) / 100:.2f}$",
                        tx_id=esc(str(tx_id)[:64]),
                        reason=get_text(key, "ar"))
        admin_msg = await _send_channel_with_retry(
            bot, LOG_CHANNEL_ID, text, parse_mode="HTML")
        if admin_msg is None:
            await _audit_notify_failure(
                "reject_reason", deposit.id, RuntimeError("send failed"))
            return
        from database.manager import db_manager
        await db_manager.update_pending_deposit_admin_msg(
            deposit.id, admin_msg.message_id)
    except Exception as exc:
        logger.error("TSA: فشل إرسال سبب الرفض للقناة: %s", exc)


async def close_not_found_3x(deposit, bot, tx_id: str) -> bool:
    """[V20-P5/D-6 — O-7] إغلاق صف إيداع عند بلوغ عدّاد الإخفاقات الموحّد
    3 (من أي مسار — زبون حي أو مصالحة): ``reject_deposit_system`` بعلامة
    ``tsa_not_found_3x`` + سطر قناة معلوماتي **بلا أزرار** (نفس نمط F-2
    القائم عبر notify_auto_failed — الأدمن يرى الإغلاق) + يحرس 48س العام
    (TSA_ABANDON_HOURS يبقى للصفوف الأخرى — لا مسّ).

    يعيد True إن أُغلق فعلاً (صف PENDING فقط — إغلاق idempotent: راكب
    متأخر يرى False ويمرّ)."""
    from database.manager import db_manager
    ok = await db_manager.reject_deposit_system(
        deposit.id, "tsa_not_found_3x")
    if not ok:
        return False
    if bot is not None:
        from services.payments.policy import TSA_NOT_FOUND_TRIES
        await notify_auto_failed(
            deposit, bot,
            reason_key="tsaadm_auto_failed_notice",
            reason_fmt={"reason": get_text("tsa_auto_fail_not_found", "ar",
                                          tries=TSA_NOT_FOUND_TRIES)},
            tx_id=tx_id)
    return True
