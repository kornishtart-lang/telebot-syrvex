"""monitoring/tsa_webhook.py — مستقبل webhook الكريبتو
[PLAN_TSA v2.0 / PHASE_16 — 16-1].

``POST /webhook/tsa-crypto`` بنمط ``_handle_provider_webhook`` الحرفي
(monitoring/health.py:135-279):

  1) الجسم الخام يُقرأ ``raw = await request.read()`` **قبل أي شيء** ويُوقَّع
     قبل أي json.loads (الخط الأحمر 20 — نمط health.py:194-204 الحرفي).
  2) التوقيع: عقد TSA الكريبتو — HMAC-SHA512 على الجسم الخام بلا طابع زمني
     (هيدر ``HMAC``) · فشل → 401 بلا أي تفاصيل تُسرَّب.
  3) جسم غير JSON بتوقيع صالح → ``200 "ok"`` بهدوء (idempotent آمن).
  4) البحث: الأساس track_id ثم order_id بديلاً ``DEP-{id}`` (D19) · غير
     موجود أو حالة نهائية سابقاً → ``200 "ok"`` فوراً (idempotent — يدقق
     الرصيد في الاختبار). النص الخام «ok» حرفياً — ليس JSON.
  5) فرز الحالة (Paying/Paid/Underpaid/Manual_accept/Refunded) عبر
     deposit_auto_service.apply_crypto_webhook — **لا HTTP داخل جلسة DB**
     (CORE-020).

التسجيل شرطي (D11 — fail-closed): env ``TSA_CRYPTO_ENABLED`` **و** KV
``tsa_crypto_enabled`` **و** مفتاح merchant موجود — وإلا لا يُسجَّل المسار
أصلاً (يرد aiohttp ‏404).
"""
from __future__ import annotations

import json
import logging

from aiohttp import web
from aiohttp.web import Request, Response

from utils.log_redaction import redact_sensitive

logger = logging.getLogger(__name__)

WEBHOOK_PATH = "/webhook/tsa-crypto"


async def is_tsa_crypto_webhook_enabled() -> bool:
    """[POLICY:fail-closed] [D11] التسجيل الشرطي: env **و** KV **و** مفتاح
    merchant موجود (DB المشفرة ثم env) — الثلاثة معاً أو لا مسار أصلاً."""
    try:
        from config import settings as _cfg
        if not bool(getattr(_cfg, "TSA_CRYPTO_ENABLED", False)):
            return False
        from services.settings_service import settings_service
        if not await settings_service.is_tsa_crypto_kv_enabled():
            return False
        # مفتاح merchant موجود؟ (DB المشفرة ثم env — قراءة طازجة)
        from services.settings_service import settings_service as _ss
        from services.tsa_client import SETTINGS_KEY_TSA_MERCHANT_API_KEY
        from utils.security import DecryptionError, decrypt_value
        enc = await _ss.get_setting(SETTINGS_KEY_TSA_MERCHANT_API_KEY)
        if enc and str(enc).strip():
            try:
                if decrypt_value(str(enc)):
                    return True
            except DecryptionError:
                pass
        return bool(getattr(_cfg, "TSA_MERCHANT_API_KEY", ""))
    except Exception as exc:
        logger.error(
            "TSA-WEBHOOK: فشل فحص شرط التسجيل — غير مفعَّل (fail-closed): %s",
            redact_sensitive(exc))
        return False


async def handle_tsa_crypto_webhook(request: Request) -> Response:
    """[16-1] مستقبل إشعارات white-label — انظر docstring الوحدة."""
    from services.tsa_client import get_tsa_client
    from services.settings_service import settings_service

    # ── 1) الجسم الخام أولاً — التوقيع قبل أي json.loads (الخط الأحمر 20)
    raw = await request.read()
    try:
        signature_ok = await get_tsa_client().verify_crypto_webhook(
            raw, request.headers.get("HMAC", ""))
    except Exception as exc:
        logger.error("[TSA-WEBHOOK] فشل فحص التوقيع: %s", redact_sensitive(exc))
        return _unauthorized()
    if not signature_ok:
        logger.warning("[TSA-WEBHOOK] حدث مرفوض (توقيع) ip=%s", request.remote)
        return _unauthorized()

    # ── 2) جسم سليم؟ — 200 "ok" دائماً بعد التوقيع الصالح (نمط health.py)
    try:
        body = json.loads(raw.decode("utf-8"))
        if not isinstance(body, dict):
            raise ValueError("not an object")
    except Exception:
        logger.warning("[TSA-WEBHOOK] جسم غير قابل للتحليل بعد توقيع صالح")
        return _ok()

    # ── 3) البحث عن الصف: track_id الأساسي ثم order_id بديلاً (D19)
    track_id = str(body.get("track_id") or "")
    order_id = str(body.get("order_id") or "")
    status = str(body.get("status") or "")
    received_amount = body.get("received_amount", body.get("amount"))
    logger.info(
        "[TSA-WEBHOOK] وصل حدث status=%s track=%s order=%s",
        redact_sensitive(status), redact_sensitive(track_id[:16]),
        redact_sensitive(order_id[:16]))

    from database.constants import DepositStatus
    from database.manager import db_manager

    deposit = None
    if track_id:
        deposit = await db_manager.find_deposit_by_track_id(track_id)
    if deposit is None and order_id.startswith("DEP-"):
        deposit = await db_manager.find_deposit_by_order_id(order_id[4:])
    if deposit is None:
        # مجهول كلياً — 200 بهدوء (لا إعادة إرسال مضمونة)
        return _ok()
    if deposit.status != DepositStatus.PENDING:
        # مكرر لصف نهائي — idempotent (يدقق الرصيد في الاختبار)
        logger.info("[TSA-WEBHOOK] الصف #%s منتهٍ (%s) — تجاهل المكرر",
                    deposit.id, deposit.status)
        return _ok()

    # ── 4) المعالجة عبر محرك الإيداع (لا HTTP داخل جلسة DB — CORE-020)
    bot = _get_webhook_bot()
    from services.deposit_auto_service import apply_crypto_webhook
    late_check = _late_webhook(deposit, status)
    try:
        if late_check:
            # F-15: webhook متأخر بعد REJECTED(منتهي) — لا قيد صامت أبداً:
            # تنبيه أدمن لقرار يدوي موثق (قبول بإدخال يدوي أو رفض + رد من TSA)
            await _alert_late(deposit, status, received_amount, track_id, bot)
            return _ok()
        result = await apply_crypto_webhook(
            deposit, status, str(received_amount if received_amount is not None
                                else ""), track_id, bot=bot)
        # إشعارات المستخدم بالحالة (E14 — بلغة المستخدم)
        await _notify_user_status(deposit, result, received_amount, bot)
    except Exception as exc:
        # الفشل غير مميت: نبض الـwebhook (15د) + إدارة يدوية من لوحة TSA
        logger.error(
            "[TSA-WEBHOOK] فشل معالجة الحدث للصف #%s — الإدارة اليدوية تحسم: %s",
            deposit.id, exc, exc_info=True)
    # تحديث نبض webhook عند كل حدث مقبول (يغذي نبض 15د)
    try:
        await settings_service.set_setting(
            "tsa_last_webhook_at",
            _utcnow_iso())
    except Exception as exc:
        logger.warning("[TSA-WEBHOOK] فشل تحديث tsa_last_webhook_at: %s", exc)
    return _ok()


def _late_webhook(deposit, status: str) -> bool:
    """[F-15] وصل الحدث بعد انتهاء صلاحية العنوان (REJECTED بسبب انتهاء)؟ —
    لا قيد صامت: قرار يدوي موثق حصراً."""
    from database.constants import DepositStatus
    if deposit.status != DepositStatus.REJECTED:
        return False
    return "expired" in str(deposit.admin_message or "")


async def _alert_late(deposit, status: str, received_amount, track_id: str,
                     bot) -> None:
    """[F-15] تنبيه CRITICAL «دفعة متأخرة» — قرار يدوي موثق."""
    if bot is None:
        return
    try:
        from services.notification_service import notification_service
        from services.notifications._state import NotificationPriority
        from utils.translations import get_text
        await notification_service.notify_admins(
            bot, get_text(
                "tsa_crypto_late_alert", "ar", id=deposit.id,
                amount=f"{int(deposit.amount_cents or 0) / 100:.2f}",
                track_id=str(track_id)[:64]),
            priority=NotificationPriority.CRITICAL)
        from database.manager import db_manager
        await db_manager.add_audit_log(
            admin_id=None, action="TSA_LATE_WEBHOOK_ALERT",
            target_type="DEPOSIT", target_id=str(deposit.id),
            details=f"حدث متأخر {status} بعد انتهاء الصلاحية — قرار يدوي")
    except Exception as exc:
        logger.error("[TSA-WEBHOOK] فشل تنبيه الدفعة المتأخرة: %s", exc)


async def _notify_user_status(deposit, result, received_amount, bot) -> None:
    """إشعارات المستخدم بكل انتقال حالة (E14 — Paying/Paid/Underpaid/Refunded)."""
    if bot is None:
        return
    try:
        from services.notification_service import notification_service
        from services.deposit_auto_service import OUTCOME_COMPLETED
        from utils.translations import get_text
        from utils.user_lang import fetch_user_language
        lang = await fetch_user_language(deposit.user_id) or "ar"
        if result.outcome == OUTCOME_COMPLETED:
            await notification_service.notify_user(
                bot, deposit.user_id, get_text(
                    "tsa_crypto_paid", lang,
                    amount=f"{(result.final_cents or 0) / 100:.2f}"))
        elif result.outcome == "PAYING":
            await notification_service.notify_user(
                bot, deposit.user_id, get_text("tsa_crypto_paying", lang))
        elif result.outcome == "UNDERPAID":
            await notification_service.notify_user(
                bot, deposit.user_id, get_text(
                    "tsa_crypto_underpaid_user", lang,
                    received=str(received_amount or "0")[:16],
                    required=f"{int(deposit.amount_cents or 0) / 100:.2f}"))
        elif result.outcome == "REFUNDED":
            await notification_service.notify_user(
                bot, deposit.user_id, get_text("tsa_crypto_refunded", lang))
    except Exception as exc:
        logger.warning("[TSA-WEBHOOK] فشل إشعار المستخدم (fail-open): %s", exc)


def _get_webhook_bot():
    """البوت المشترك للإشعارات — Singleton الأدمن القائم (نمط health.py)."""
    try:
        from services.admin_notifier import _get_admin_notifier_bot
        return _get_admin_notifier_bot()
    except Exception:  # pragma: no cover — حرس
        return None


def _utcnow_iso() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


def _ok() -> Response:
    """[D19] الرد النصي الخام «ok» حرفياً — ليس JSON (عقد TSA)."""
    return web.Response(status=200, text="ok")


def _unauthorized() -> Response:
    return web.Response(
        status=401, text=json.dumps({"success": False,
                                     "error": "invalid_signature"}),
        content_type="application/json")
