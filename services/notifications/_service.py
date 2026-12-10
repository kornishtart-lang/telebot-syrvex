"""
notifications/_service.py — [Phase 19] The NotificationService class and its
singletons.

The class is kept in a single file (rather than split across user.py /
admin.py) because:

- Tests assert ``hasattr(notification_service, "notify_user")`` and patch
  ``NotificationService.notify_user`` / ``NotificationService.notify_admins``
  via ``patch.object``. Splitting the class would break this contract.
- The class methods reference each other (``notify_admins_new_order`` calls
  ``notify_admins`` + ``log_to_channel``; ``notify_order_status_change``
  calls ``notify_user``; ``notify_balance_change`` calls ``notify_user``).
  Cross-file references inside one class are awkward in Python.

Shared module-level state (NotificationPriority, _log_tasks,
_notify_user_failures, metrics counters, _maybe_alert_consecutive_failures,
flush_log_tasks) lives in ``_state.py``. Tests assert identity-based
equality on these singletons, so they MUST be imported (not redefined)
from ``_state.py``.
"""

import asyncio
import logging
from decimal import Decimal
from typing import List, Any

from aiogram import Bot
from aiogram.exceptions import TelegramForbiddenError, TelegramBadRequest, TelegramRetryAfter

from database.manager import db_manager
from utils.security import esc  # حماية HTML Injection في إشعارات الأدمن
from utils.translations import get_text
from services.settings_service import settings_service  # دعم i18n في الإشعارات
from utils.log_redaction import redact_pii

# [Phase 19] Shared state + helpers come from _state.py — import (don't
# redefine) so identity is preserved across the package. We import the
# module itself (not just its symbols) so we can mutate the mutable
# module-level globals (_notify_user_failures, _metrics_*) via attribute
# access — Python ints are immutable, so a top-level ``from _state import
# _notify_user_failures`` creates a stale snapshot in this module's namespace.
from services.notifications import _state
from services.notifications._state import (
    NotificationPriority,
    _PRIORITY_MAX_RETRIES,
    _log_tasks,
    _maybe_alert_consecutive_failures,
)

logger = logging.getLogger("services.notification_service")


def _resolve_admin_ids() -> list:
    """[Phase 19] Resolve ADMIN_IDS dynamically to honor test patches on
    ``services.notification_service.ADMIN_IDS``.

    The original flat module read ADMIN_IDS from its own namespace at call
    time, allowing tests to do ``patch("services.notification_service.ADMIN_IDS", [...])``.
    After the Phase 19 split, the function lives in ``_service.py`` but the
    test-patch target is still the shim ``services.notification_service``.
    We honor that contract by looking up ADMIN_IDS through the shim module
    at call time.
    """
    import services.notification_service as _shim
    return list(_shim.ADMIN_IDS)


def _resolve_log_channel_id():
    """[Phase 19] Resolve LOG_CHANNEL_ID dynamically to honor test patches on
    ``services.notification_service.LOG_CHANNEL_ID``.
    """
    import services.notification_service as _shim
    return _shim.LOG_CHANNEL_ID


class NotificationService:
    """خدمة الإشعارات لإرسال الرسائل للمستخدمين والإدارة

     إصلاحات N-P1-3,4,5:
      - N-P1-3: notify_user تلتقط TelegramRetryAfter صراحةً (3 retries مع e.retry_after).
      - N-P1-4: notify_admins يرسل بالتوازي (asyncio.gather + Semaphore(3)).
      - N-P1-5: log_to_channel يُتتبِّع مهامها في _log_tasks + flush_log_tasks للإيقاف.

    [Phase 19] الفئة تبقى موحَّدة في ملف واحد (_service.py) لأن الاختبارات تعتمد
    على hasattr(notification_service, "notify_user") و patch NotificationService.*.
    تقسيم الفئة عبر ملفات سيكسر هذا العقد. الـ package notifications/ يوفّر التقسيم
    على مستوى الوحدة لا على مستوى الفئة.
    """

    # عدد محاولات إعادة إرسال notify_user عند RetryAfter.
    NOTIFY_USER_MAX_RETRIES = 3
    # أقصى تزامن في notify_admins (3 بالتوازي).
    NOTIFY_ADMINS_CONCURRENCY = 3

    @staticmethod
    async def notify_user(bot: Bot, user_id: int, message: str, parse_mode: str = "HTML", reply_markup=None) -> bool:
        """[POLICY:fail-open] إرسال إشعار لمستخدم معين مع معالجة الأخطاء الشائعة.

         notify_user هو fail-open: لا يُطلق استثناء عند الفشل،
        بل يُرجع False ويُسجِّل warning. هذا منعكس في callers (cron jobs) التي
        تستخدم asyncio.gather(return_exceptions=True) — فشل إشعار واحد لا يُوقف
        الدورة كاملة. راجع ADR-0007 للتفاصيل.

         معالجة TelegramRetryAfter صراحةً:
          - 3 محاولات مع انتظار e.retry_after + 0.5s (هامش أمان).
          - لو استنفدنا المحاولات، نُرجع False (لا نُطلق استثناء — السلسلة لا تتوقف).
         ترتيب except مهم: TelegramRetryAfter هو subclass من TelegramBadRequest
        في بعض إصدارات aiogram، فلو وضعناه بعد BadRequest لن يُلتقط أبداً.
         تتبُّع الفشل المتتالي: كل فشل يزيد العداد. لو وصل
        للـ threshold (50)، نُنبِّه الأدمن. النجاح يُعيد التعيين لـ 0.
        """
        # [Phase 19] Use _state._notify_user_failures (attribute access on
        # the _state module) so increments are visible to
        # get_notify_user_failures() which lives in _state.py.
        for attempt in range(NotificationService.NOTIFY_USER_MAX_RETRIES):
            try:
                await bot.send_message(
                    chat_id=user_id,
                    text=message,
                    parse_mode=parse_mode,
                    reply_markup=reply_markup,
                )
                logger.info(f"notify_user: تم إرسال إشعار للمستخدم {user_id} (attempt={attempt+1})")
                # نجاح — إعادة تعيين عداد الفشل المتتالي.
                if _state._notify_user_failures > 0:
                    _state._notify_user_failures = 0
                return True
            except TelegramRetryAfter as e:
                # Rate limit — انتظر retry_after + 0.5s هامش أمان ثم أعد المحاولة.
                wait_sec = float(e.retry_after) + 0.5
                logger.warning(
                    f"notify_user: Rate limited for user {user_id}, retrying after {wait_sec:.1f}s "
                    f"(attempt {attempt+1}/{NotificationService.NOTIFY_USER_MAX_RETRIES})"
                )
                await asyncio.sleep(wait_sec)
                continue
            except TelegramForbiddenError:
                logger.warning(f"notify_user: المستخدم {user_id} قام بحظر البوت.")
                # هذا فشل دائم (user blocked) — نزيد العداد لكنه ليس
                # خطأ في الإرسال. المستخدم اختار حظر البوت، لا نُنبِّه الأدمن.
                _state._notify_user_failures += 1
                return False
            except TelegramBadRequest as e:
                logger.error(f"notify_user: طلب غير صالح عند الإرسال للمستخدم {user_id}: {e}")
                _state._notify_user_failures += 1
                await _maybe_alert_consecutive_failures()
                return False
            except Exception as e:
                logger.error(f"notify_user: فشل إرسال الإشعار للمستخدم {user_id}: {e}")
                _state._notify_user_failures += 1
                await _maybe_alert_consecutive_failures()
                return False
        # استنفدنا المحاولات الثلاث على RetryAfter — نسجّل ونُرجع False.
        logger.error(
            f"notify_user: فشل الإرسال للمستخدم {user_id} بعد {NotificationService.NOTIFY_USER_MAX_RETRIES} "
            f"محاولات RetryAfter. قد يكون المستخدم يتلقى رسائل كثيرة جداً."
        )
        _state._notify_user_failures += 1
        await _maybe_alert_consecutive_failures()
        return False

    @staticmethod
    async def notify_admins(
        bot: Bot,
        message: str,
        parse_mode: str = "HTML",
        admin_ids: List[int] = None,
        priority: "NotificationPriority" = None,
    ) -> int:
        """إرسال إشعار لجميع المشرفين المسجلين بالتوازي.

         الكود القديم كان تسلسلياً (5 أدمن × 2s = 10s للتنبيه الحرج).
        الآن نستخدم asyncio.gather + Semaphore(3) للإرسال بالتوازي مع تحديد التزامن
        لتفادي rate-limit من Telegram. الـ Semaphore يضمن ألا نرسل أكثر من 3 رسائل
        في نفس اللحظة (Telegram يفرض ~30 msg/s لكل bot).

         توسيع TASK-2.4:
          - priority parameter (LOW/NORMAL/HIGH/CRITICAL) يتحكم في عدد retries.
          - exponential backoff بين المحاولات (2^attempt seconds).
          - metrics: notify_admins_total + notify_admins_failed_total per priority.
          - escalation: لو CRITICAL وفشل كل الأدمن، نُرسل لـ LOG_CHANNEL كـ fallback.

        return_exceptions=True يضمن أن فشل إرسال لأدمن واحد لا يبطل الإرسال للباقي.
        نُرجع عدد النجاحات (للتوافق مع الكود القديم الذي كان يُرجع success_count).
        """
        # default priority = NORMAL (متوافق مع السلوك التاريخي).
        if priority is None:
            priority = NotificationPriority.NORMAL

        # [Phase 19] Resolve ADMIN_IDS dynamically to honor test patches on
        # services.notification_service.ADMIN_IDS.
        if admin_ids is not None:
            target_ids = list(admin_ids)
        else:
            target_ids = _resolve_admin_ids()
        if not target_ids:
            return 0

        # update total metric.
        _state._metrics_notify_admins_total[priority.value] = (
            _state._metrics_notify_admins_total.get(priority.value, 0) + 1
        )

        semaphore = asyncio.Semaphore(NotificationService.NOTIFY_ADMINS_CONCURRENCY)
        max_retries = _PRIORITY_MAX_RETRIES.get(priority, 2)

        async def _send_one(admin_id: int) -> bool:
            """ يُرسل لأدمن واحد مع retry + exponential backoff.

            لو TelegramRetryAfter: نحترم retry_after + 0.5s ونعيد المحاولة (لا يحتسب
            من max_retries لأن هذا rate-limit مؤقت).
            لو TelegramForbiddenError: الأدمن حظر البوت — لا retry.
            لو خطأ آخر: نُعيد المحاولة بـ exponential backoff (2^attempt).
            """
            async with semaphore:
                for attempt in range(max_retries):
                    try:
                        await bot.send_message(
                            chat_id=admin_id,
                            text=message[:1900],  # حد Telegram الآمن.
                            parse_mode=parse_mode,
                        )
                        return True
                    except TelegramRetryAfter as e:
                        # احترم retry_after من Telegram ثم أعد المحاولة.
                        wait_sec = float(e.retry_after) + 0.5
                        logger.warning(
                            f"notify_admins: Rate limited for admin {admin_id}, "
                            f"retrying after {wait_sec:.1f}s (attempt {attempt+1}/{max_retries})"
                        )
                        await asyncio.sleep(wait_sec)
                        continue
                    except TelegramForbiddenError:
                        logger.warning(f"notify_admins: Admin {admin_id} blocked the bot")
                        return False
                    except Exception as e:
                        logger.warning(
                            f"notify_admins: notify admin {admin_id} attempt {attempt+1}/{max_retries} failed: {e}"
                        )
                        if attempt < max_retries - 1:
                            # exponential backoff: 2^attempt seconds.
                            await asyncio.sleep(2 ** attempt)
                return False

        results = await asyncio.gather(
            *[_send_one(aid) for aid in target_ids],
            return_exceptions=True,
        )

        success_count = 0
        failed_admins: List[int] = []
        for aid, r in zip(target_ids, results):
            if isinstance(r, Exception):
                logger.error(f"notify_admins: استثناء غير متوقع للمشرف {aid}: {r}")
                failed_admins.append(aid)
            elif r is True:
                success_count += 1
            else:
                failed_admins.append(aid)

        # update failed metric.
        if failed_admins:
            _state._metrics_notify_admins_failed[priority.value] = (
                _state._metrics_notify_admins_failed.get(priority.value, 0) + len(failed_admins)
            )
            logger.warning(
                f"notify_admins: فشل الإرسال لـ {len(failed_admins)}/{len(target_ids)} مشرف (priority={priority.value}): {failed_admins}"
            )

            # CRITICAL escalation: لو كل الأدمن فشلوا، نُرسل لـ LOG_CHANNEL.
            log_channel_id = _resolve_log_channel_id()
            if (
                priority == NotificationPriority.CRITICAL
                and len(failed_admins) == len(target_ids)
                and log_channel_id
            ):
                logger.critical(
                    f"notify_admins: CRITICAL escalation — all {len(target_ids)} admins failed. "
                    f"Sending to LOG_CHANNEL as fallback. Message: {message[:200]}"
                )
                try:
                    # [VULN-5.7] Redact PII from the caller-supplied message before it
                    # reaches the shared Telegram log channel.
                    safe_message = redact_pii(message)
                    await bot.send_message(
                        chat_id=log_channel_id,
                        text=(
                            f"🚨 <b>ESCALATION — CRITICAL notification failed for all admins</b>\n\n"
                            f"{safe_message}"
                        ),
                        parse_mode="HTML",
                    )
                except Exception as esc_e:
                    logger.error(
                        f"notify_admins: CRITICAL escalation to LOG_CHANNEL also failed: {esc_e}"
                    )

        return success_count

    @staticmethod
    async def log_to_channel(bot: Bot, message: str, parse_mode: str = "HTML"):
        """إرسال سجل العمليات إلى قناة السجلات (Log Channel) بشكل غير متزامن.

         الكود القديم كان يُنشئ asyncio.create_task بدون tracking،
        فلو البوت توقف، السجل يُفقد. الآن نُضيف كل task للـ _log_tasks set ونُزيلها
        عند الانتهاء (done_callback). flush_log_tasks ينتظر كل المهام المعلَّقة
        ويُستدعى في graceful_shutdown.
        """
        # تتبُّع المهمة في module-level set + done_callback للإزالة التلقائية.
        if not _resolve_log_channel_id():
            return

        task = asyncio.create_task(
            NotificationService._log_to_channel_impl(bot, message, parse_mode)
        )
        _log_tasks.add(task)
        task.add_done_callback(_log_tasks.discard)

    @staticmethod
    async def _log_to_channel_impl(bot: Bot, message: str, parse_mode: str = "HTML"):
        """ تنفيذ فعلي لإرسال السجل لقناة السجلات.

        منفصلة عن log_to_channel لتسهيل tracking المهمة. كل استثناء يُلتقط ويُسجَّل
        فقط — لا نريد أن نُطلق استثناء في مهمة خلفية (سيُتجاهل بصمت من asyncio).

        قبل الإرسال، نُطبِّق redact_pii على النص لأن log_to_channel
        يُستقبَل نصاً من callers عديدة (cart.py، notify_admins_new_order، إلخ)
        قد يحتوي على معرِّفات المستخدم، أرقام هواتف، أو إيميلات.
        """
        # [VULN-5.7] Redact PII once per payload — both the initial attempt and
        # the RetryAfter retry operate on the same masked text.
        log_channel_id = _resolve_log_channel_id()
        # [FIX log-channel] keep_telegram_ids=True — معرف المستخدم التيليجرامي
        # بيانات تشغيلية ضرورية للتاجر في قناة سجلاته الخاصة (من أرسل الطلب؟
        # من طلب الشحن؟). بقية أنماط PII (هاتف/إيميل/IP/بطاقة) تبقى منقّاة.
        safe_message = redact_pii(message, keep_telegram_ids=True)
        try:
            await bot.send_message(chat_id=log_channel_id, text=safe_message, parse_mode=parse_mode)
        except TelegramRetryAfter as e:
            # نحترم retry_after أيضاً في الـ log channel.
            wait_sec = float(e.retry_after) + 0.5
            logger.warning(
                f"log_to_channel: Rate limited, retrying after {wait_sec:.1f}s"
            )
            await asyncio.sleep(wait_sec)
            try:
                await bot.send_message(chat_id=log_channel_id, text=safe_message, parse_mode=parse_mode)
            except Exception as retry_e:
                logger.error(f"log_to_channel: فشل الإرسال بعد RetryAfter retry: {retry_e}")
        except Exception as e:
            logger.error(f"log_to_channel: فشل الإرسال لقناة السجلات: {e}")

    @staticmethod
    async def notify_admins_new_order(
        bot: Bot, order_id: int, user_id: int, product_id: Any,
        price_usd: int = None, username: str = "N/A", player_id: str = None,
        execution_type: str = None, outcome: str = None,
        items: List[str] = None,
    ):
        """إشعار الإدارة بوجود طلب شراء جديد.

        [PHASE_10.P3 / F2-أ — F-02] الوسائط الاختيارية الثلاثة (توافق خلفي
        كامل — كل مستدعٍ قائم بلا تغيير) تجعل الإشعار صادقاً:
          * ``execution_type``: "provider" (شحن تلقائي) | "manual" (طلب يدوي)
            | "cart" (سلة) — يضيف سطر «النوع: …».
          * ``outcome``: "completed" | "pending" | "refunded" | "transient"
            | "paid" — يضيف سطر «الحالة: …» الحقيقية بعد dispatch (كان
            الإشعار يوحي بنجاح كل طلب حتى المسترجع فوراً بفشل المزود).
          * ``items``: أسماء منتجات السلة (F2-و/F-07) — سطر «طلب سلة: N
            منتجات — {أسماء حتى 5 + وN أخرى}» بدل المجموع المجرد.
        كل قيمة عرضية (أسماء/معرفات) مهربة قبل الدمج — إشعار الأدمن HTML.
        """
        lang = await settings_service.get_bot_admin_language()
        product_display = str(product_id)

        # تنقية username وplayer_id قبل الدمج في HTML
        message = get_text("adm_notif_new_order", lang, id=order_id, user=esc(username), uid=esc(user_id), prod=esc(product_display))
        if price_usd is not None:
            message += get_text("adm_notif_price", lang, price=f"{price_usd // 100}.{price_usd % 100:02d}")  # حساب صحيح بلا float
        if player_id:
            message += get_text("adm_notif_player_id", lang, pid=esc(player_id))

        # [PHASE_10.P3 / F2-و — F-07] سطر السلة: أسماء مختصرة لا مجموع مجرد.
        if items:
            shown = [esc(str(n)) for n in items[:5]]
            items_text = "، ".join(shown)
            extra = len(items) - 5
            if extra > 0:
                items_text += get_text("adm_notif_cart_more", lang, count=extra)
            message += get_text(
                "adm_notif_cart_line", lang, count=len(items), items=items_text)

        # [PHASE_10.P3 / F2-أ] سطرا النوع والحالة — الحقيقة كاملة للأدمن.
        if execution_type:
            type_key = {
                "provider": "adm_notif_order_type_provider",
                "manual": "adm_notif_order_type_manual",
                "cart": "adm_notif_order_type_cart",
            }.get(execution_type)
            if type_key:
                message += get_text(type_key, lang)
        if outcome:
            state_key = {
                "completed": "adm_notif_order_state_completed",
                "pending": "adm_notif_order_state_pending",
                "refunded": "adm_notif_order_state_refunded",
                "transient": "adm_notif_order_state_transient",
                "paid": "adm_notif_order_state_paid",
            }.get(outcome)
            if state_key:
                message += get_text(state_key, lang)

        await NotificationService.notify_admins(bot, message)
        await NotificationService.log_to_channel(bot, get_text("adm_log_new_order", lang) + message)

    @staticmethod
    async def notify_order_status_change(bot: Bot, user_id: int, order_id: int, status: str, details: str = None, user_lang: str = "ar"):
        """إشعار المستخدم بتحديث حالة طلبه — دعم user_lang"""
        status_key_map = {
            "PAID": "notify_order_paid",
            "IN_PROGRESS": "notify_order_in_progress",
            "COMPLETED": "notify_order_completed",
            "REJECTED": "notify_order_rejected",
            "FAILED": "notify_order_failed",
            "CANCELED": "notify_order_canceled",
            "REFUNDED": "notify_order_refunded",
        }
        status_key = status_key_map.get(status)
        status_text = get_text(status_key, user_lang) if status_key else status
        msg = get_text("notify_order_status_msg", user_lang, order_id=order_id, status=status_text)
        if details:
            msg += get_text("notify_order_status_notes", user_lang, details=details)
        await NotificationService.notify_user(bot, user_id, msg)

    @staticmethod
    async def notify_admins_new_deposit(bot: Bot, deposit_id: str, user_id: int, username: str, amount_usd: str, receipt_file_id: str):
        """إشعار الإدارة بطلب شحن رصيد جديد مع صورة الإيصال"""  # docstring نُقلت قبل أول سطر تنفيذي
        lang = await settings_service.get_bot_admin_language()
        # تنقية username قبل الدمج في HTML caption
        message = get_text("adm_notif_new_deposit", lang, id=esc(deposit_id), user=esc(username), uid=esc(user_id), amount=esc(amount_usd))

        # الإرسال لجميع المشرفين مع صورة الإيصال
        admin_ids_resolved = _resolve_admin_ids()
        for admin_id in admin_ids_resolved:
            try:
                await bot.send_photo(
                    chat_id=admin_id,
                    photo=receipt_file_id,
                    caption=message,
                    parse_mode="HTML"
                )
            except TelegramRetryAfter as e:
                # معالجة Flood Control — انتظار المدة المطلوبة ثم إعادة المحاولة
                logger.warning(f"[notify_admins_new_deposit] Flood Control: انتظار {e.retry_after}s قبل إرسال الإشعار للمشرف {admin_id}")
                await asyncio.sleep(e.retry_after)
                try:
                    await bot.send_photo(chat_id=admin_id, photo=receipt_file_id, caption=message, parse_mode="HTML")
                except Exception as retry_err:
                    logger.error(f"فشل إعادة إرسال إشعار الشحن للمشرف {admin_id} بعد RetryAfter: {retry_err}")
            except Exception as e:
                logger.error(f"فشل إرسال إشعار الشحن للمشرف {admin_id}: {e}")

    @staticmethod
    async def notify_balance_change(bot: Bot, user_id: int, delta_cents: int, new_balance_cents: int = None, reason: str = "", user_lang: str = "ar"):
        """إشعار المستخدم بتغيير في رصيده المالي — دعم user_lang"""
        try:
            if new_balance_cents is None:
                user = await db_manager.get_user(user_id)
                if not user:
                    logger.warning(f"[notify_balance_change] المستخدم {user_id} غير موجود — تم تخطي الإشعار.")
                    return
                new_balance_cents = user.balance
                # جلب لغة المستخدم إذا لم تُمرَّر
                if user_lang == "ar" and hasattr(user, "language"):
                    user_lang = user.language or "ar"

            # Decimal بدل float لتجنب تقريب خاطئ في الأرقام المالية
            amount = Decimal(delta_cents) / Decimal(100)
            new_balance = Decimal(new_balance_cents) / Decimal(100)
            # [P3-V2 / AD-05] علامة صادقة: الفارق السالب كان يُعرض بلا أي
            # علامة («40.00$» لخصم 40$) — الآن «−40.00$» كما بنص الأمر.
            if amount > 0:
                sign = "+"
            elif amount < 0:
                sign = "−"
            else:
                sign = ""
            message = get_text(
                "notify_balance_change", user_lang,
                sign=sign, amount=abs(amount), new_balance=new_balance, reason=reason
            )
            await NotificationService.notify_user(bot, user_id, message)
        except Exception as e:
            logger.error(f"[notify_balance_change] فشل إرسال الإشعار للمستخدم {user_id}: {e}")


# Singletons.
notification_service = NotificationService()
notification_manager = notification_service  # اسم مستعار للتوافق مع الأكواد القديمة
