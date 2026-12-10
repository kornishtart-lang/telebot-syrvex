"""services/deposit_crypto_service.py — محرك إيداع USDT بنموذج TXID
[V18 / PHASE_4 / D-7 · D-8 · D-9 · D-10 · D-22].

**إعادة بناء كاملة:** النموذج القديم (white-label + webhook الدافع push)
هُدم مع بوابة TSA الكريبتوية (O-4 — خسارة موثقة: ERC20/SOL/BTC/LTC/GRAM
والدفع الناقص والإيداع الفوري). النموذج الجديد: **طلب سحب (pull) لا دفع
(push)** — عنوان محفظة ثابت معروض للزبون + الزبون يدخل رقم العملية
(TXID) + البوت يتحقق عبر find_usdt_tx (D-7) — أبسط نشراً وأقل سطح هجوم
(لا HTTPS عام ولا reverse proxy ولا توقيع HMAC).

تقودها القدرات حصراً (D-10/D-22): على TSA القدرة فارغة فالرحلة مخفية
كلياً (لا زر USDT إطلاقاً — حارس د-5) وتعمل فور تفعيل مزوّد يملك
crypto_txid_networks بلا أي سطر كود جديد — تُبرهن بالفيك في الاختبارات.

خريطة القرار (كلها من الخطة):
  * count=0 → NOT_ARRIVED (لم تصل بعد — **لا صف يُنشأ** — إعادة محاولة)
  * تعدد عناصر لنفس TXID → PENDING بعلامة AMBIG (ambiguous_txid —
    قرار أدمن حصراً: لا ائتمان آلي ولا جمع تلقائي للمبالغ — §4.5)
  * عنصر واحد مطابق → صف PendingDeposit + external_tx_id =
    "USDT-{NETWORK}:{txid}" (D-9 — نفس الفهرس الفريد الجزئي لحارس TH-1)
    + مطالبة ائتمان ذرية بنمط D7 القائم
  * **وضع الظل أولاً (D-8):** payment_crypto_shadow=true (افتراضي) →
    علامة TSAV|shadow للطابور القائم (نفس أزرار الاعتماد) — لا ائتمان
    فوري مهما كانت نتيجة find_tx (يغلق ملاحظة تدقيق ما بعد V16).
  * 429 → RATE_LIMITED (فشل معلوم — احترام Retry-After عند المستهلك) ·
    5xx/مهلة/انقطاع → UNKNOWN (بلا صف جديد ولا قيد).
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Optional

from services.payments.errors import (
    ProviderRateLimitedError,
    ProviderTransientError,
    ProviderUnknownStateError,
)
from utils.translations import get_text

logger = logging.getLogger(__name__)

# د-2: TXID = 64 محرفاً Hex (البادئة 0x اختيارية — نص التوثيق §4.5)
_TXID_RE = re.compile(r"^[0-9a-fA-F]{64}$")

# نتائج المحرك (تقرؤها الشاشات)
CRYPTO_OUTCOME_CREDITED = "CREDITED"          # قُيّد آلياً (بلا ظل)
CRYPTO_OUTCOME_SHADOW = "SHADOW"              # الظل: طابور اعتماد الأدمن
CRYPTO_OUTCOME_NOT_ARRIVED = "NOT_ARRIVED"    # count=0 — لا صف يُنشأ
CRYPTO_OUTCOME_AMBIGUOUS = "AMBIGUOUS"        # تعدد عناصر — طابور أدمن
CRYPTO_OUTCOME_DUP = "DUP"                    # نفس TXID قُيّد سابقاً (D-9)
CRYPTO_OUTCOME_OVER_CAP = "OVER_CAP"          # فوق سقف الفوري — طابور
CRYPTO_OUTCOME_RATE_LIMITED = "RATE_LIMITED"  # 429 (فشل معلوم)
CRYPTO_OUTCOME_UNKNOWN = "UNKNOWN"            # مهلة/5xx/انقطاع — لا قيد
CRYPTO_OUTCOME_ERROR = "ERROR"                # غير متوقع


def normalize_txid(raw: str) -> Optional[str]:
    """[د-2] تطبيع مدخل الزبون — إزالة 0x الاختيارية + تقليم + تحقق
    64 محرفاً Hex؛ أي انحراف → None (رفض بلا أي نداء شبكة)."""
    text = (raw or "").strip()
    if text[:2] in ("0x", "0X"):
        text = text[2:]
    if not _TXID_RE.match(text):
        return None
    return text.lower()


def external_tx_id(network: str, txid: str) -> str:
    """[D-9] مفتاح الازدواج المؤهل بالشبكة: ``USDT-TRC20:{txid}`` — ازدواج
    عبر شبكتين مقصود ومسموح (تحويلان حقيقيان مختلفان — R-6)."""
    net = str(network).strip().upper()
    clean = normalize_txid(txid) or str(txid).strip().lower()
    return f"USDT-{net}:{clean}"


@dataclass
class TxidVerifyResult:
    """نتيجة محرك TXID — تقرؤها شاشة الزبون."""
    outcome: str
    deposit_id: Optional[int] = None
    final_cents: Optional[int] = None
    txid: Optional[str] = None
    network: str = ""
    address: str = ""
    amount: Optional[Decimal] = None
    retry_after: Optional[int] = None
    reason: Optional[str] = None


async def verify_usdt_txid(
    user,
    network: str,
    raw_txid: str,
    bot=None,
    provider=None,
    deposit=None,
) -> TxidVerifyResult:
    """[POLICY:fail-closed] محرك رحلة TXID — نداء واحد find_usdt_tx.

    ``provider`` قابل للحقن (الاختبارات تمرر فيك العقود — D-22) · ``deposit``
    قابل للحقن (إعادة المحاولة على صف قائم) — بلا حقن: يُنشأ الصف عند وجود
    نتيجة موجودة فقط (لا صف لعملية لم تصل — الخطة حرفياً).
    """
    from database.manager import db_manager
    from services.settings_service import settings_service

    net = str(network).strip().upper()
    result = TxidVerifyResult(outcome=CRYPTO_OUTCOME_ERROR, network=net)

    txid = normalize_txid(raw_txid)
    if txid is None:
        result.outcome = CRYPTO_OUTCOME_ERROR
        result.reason = "invalid_txid"
        return result

    result.txid = txid
    address = await settings_service.get_payment_usdt_address(net)
    result.address = address
    if not address:
        result.outcome = CRYPTO_OUTCOME_ERROR
        result.reason = "no_address"
        logger.error("TXID: لا عنوان محفظة مضبوطاً لشبكة %s (KV "
                     "payment_usdt_address_%s) — الرحلة غير جاهزة أصلاً",
                     net, net)
        return result

    if provider is None:
        from services.payments import get_payment_provider
        provider = await get_payment_provider()

    # pre-flight الازدواج (D-9): نفس TXID مكتمل سابقاً؟
    ext_id = external_tx_id(net, txid)
    if await db_manager.find_completed_deposit_by_tx(ext_id):
        result.outcome = CRYPTO_OUTCOME_DUP
        return result

    try:
        rows = await provider.find_usdt_tx(net, address, txid)
    except ProviderRateLimitedError as exc:
        result.outcome = CRYPTO_OUTCOME_RATE_LIMITED
        result.retry_after = int(exc.retry_after or 60)
        return result
    except (ProviderTransientError, ProviderUnknownStateError) as exc:
        # حالة مجهولة (D-12): لا صف جديد ولا قيد — إعادة محاولة الزبون
        logger.error("TXID: حالة مجهولة أثناء find_usdt_tx: %s", exc)
        result.outcome = CRYPTO_OUTCOME_UNKNOWN
        return result

    # ── count=0 → لم تصل بعد (لا صف يُنشأ — نص الخطة حرفياً)
    if not rows:
        result.outcome = CRYPTO_OUTCOME_NOT_ARRIVED
        return result

    # ── الصف (يُنشأ الآن فقط — بعد ظهور نتيجة موجودة)
    if deposit is None:
        method_name = f"USDT-{net}"
        deposit = await db_manager.get_or_create_auto_deposit(
            user_id=user.telegram_id,
            provider=_deposit_code(net),
            amount_cents=0,
            method_name=method_name,
            currency="USDT", raw_amount_text="",
            provider_gsm=None)
    result.deposit_id = deposit.id

    # ── تعدد عناصر = غموض (§4.5): طابور أدمن حصراً — لا ائتمان ولا جمع
    if len(rows) > 1:
        await db_manager.mark_deposit_queue_reason(
            deposit.id, f"AMBIG|ambiguous_txid|{len(rows)}|{ext_id}"[:500])
        result.outcome = CRYPTO_OUTCOME_AMBIGUOUS
        result.reason = "ambiguous_txid"
        await _notify_admin_queue(deposit, bot,
                                  get_text("txid_ambiguous_admin", "ar",
                                           count=len(rows), network=net,
                                           txid=txid[:16]))
        return result

    # ── عنصر واحد مطابق: المبلغ والحسم
    row = rows[0]
    try:
        amount = Decimal(str(row.amount))
    except (InvalidOperation, TypeError, ValueError):
        amount = None
    if amount is None or amount <= 0:
        await db_manager.mark_deposit_queue_reason(
            deposit.id, f"AMBIG|amount_invalid|0|{ext_id}"[:500])
        result.outcome = CRYPTO_OUTCOME_ERROR
        result.reason = "amount_invalid"
        return result
    result.amount = amount
    final_cents = int((amount * Decimal("100")).quantize(Decimal("1")))

    # حداثة العملية (نفس نافذة D14 القائمة — محايدة)
    from services.settings_service import SettingsService
    recency_hours = await SettingsService.get_tx_recency_hours()
    dt = _parse_dt(row.datetime_text)
    if dt is not None and (datetime.now(timezone.utc) - dt) > timedelta(
            hours=recency_hours):
        await db_manager.mark_deposit_queue_reason(
            deposit.id, f"TSAV|recency|{recency_hours}|{txid}"[:500])
        await db_manager.set_deposit_amount_cents(deposit.id, final_cents)
        result.outcome = CRYPTO_OUTCOME_SHADOW
        result.final_cents = final_cents
        result.reason = "recency"
        await _notify_admin_queue(deposit, bot,
                                  get_text("txid_old_admin", "ar",
                                           network=net, txid=txid[:16]))
        return result

    # سقف الفوري (D14 القائم)
    max_cents = await SettingsService.get_tsa_max_auto_cents()
    if final_cents > max_cents:
        await db_manager.mark_deposit_queue_reason(
            deposit.id, f"TSAV|over_cap|{final_cents}|{txid}"[:500])
        await db_manager.set_deposit_amount_cents(deposit.id, final_cents)
        result.outcome = CRYPTO_OUTCOME_OVER_CAP
        result.final_cents = final_cents
        await _notify_admin_queue(deposit, bot,
                                  get_text("txid_overcap_admin", "ar",
                                           amount=str(amount), network=net))
        return result

    # ── وضع الظل أولاً (D-8): طابور اعتماد الأدمن — لا ائتمان فوري
    if await SettingsService.is_payment_crypto_shadow():
        await db_manager.mark_deposit_queue_reason(
            deposit.id, f"TSAV|shadow|{final_cents}|{txid}"[:500])
        await db_manager.set_deposit_amount_cents(deposit.id, final_cents)
        result.outcome = CRYPTO_OUTCOME_SHADOW
        result.final_cents = final_cents
        await _notify_admin_queue(deposit, bot,
                                  get_text("txid_shadow_admin", "ar",
                                           amount=str(amount), network=net,
                                           txid=txid[:16]))
        return result

    # ── القيد الذري (D7 القائم حرفياً — external_tx_id يمتد لحارس D-9)
    success, _msg = await db_manager.complete_auto_verified_deposit(
        deposit_id=deposit.id, final_amount_cents=final_cents,
        provider=_deposit_code(net), tx_id=ext_id,
        raw_amount_text=str(amount), fx_rate_used="")
    if not success:
        result.outcome = CRYPTO_OUTCOME_DUP
        return result
    result.outcome = CRYPTO_OUTCOME_CREDITED
    result.final_cents = final_cents
    return result


def _deposit_code(network: str) -> str:
    """كود صف الإيداع المؤهل بالمزوّد (PROVIDER_DEPOSIT_CODES — §6-أ-3)."""
    from database.constants import PROVIDER_DEPOSIT_CODES
    net = str(network).strip().upper()
    method = f"usdt_{net.lower()}"
    # المزوّد النشط (tsa في V18 — القدرة فارغة أصلاً فلا يصله هذا المسار
    # أصلاً؛ الفيك في الاختبارات يمرر apisyria)
    from services.payments.registry import get_payment_provider_sync
    try:
        name = get_payment_provider_sync().name
    except (RuntimeError, ValueError):
        name = "apisyria"  # حقن الاختبارات للرحلة الخاملة
    return PROVIDER_DEPOSIT_CODES.get((name, method), f"{name}_usdt_{net.lower()}")


def _parse_dt(text: str) -> Optional[datetime]:
    """تحليل طابع العملية (عرف parse_ts القائم — متسامح)."""
    try:
        from dateutil import parser as _dp
        dt = _dp.parse(str(text or ""))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


async def _notify_admin_queue(deposit, bot, text: str) -> None:
    """إشعار قناة الأدمن بصف قرار (نفس عرف notify_auto_failed — أفضل جهد)."""
    if bot is None:
        return
    try:
        from services.notification_service import notification_service
        from services.notifications._state import NotificationPriority
        await notification_service.notify_admins(
            bot, text, priority=NotificationPriority.NORMAL)
    except Exception as exc:  # أفضل جهد — الطابور هو المصدر
        logger.debug("TXID: تعذر إشعار قناة الأدمن: %s", exc)


# [V18/PHASE_4] apply_crypto_webhook حُذف مع الويبهوك (D-7) — لا مستورد
