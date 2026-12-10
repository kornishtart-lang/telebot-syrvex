""" Helper لتقييم نتائج asyncio.gather(return_exceptions=True)
وتنبيه الأدمن عند تكرار الفشائل.

يُستخدَم بعد كل `asyncio.gather(*tasks, return_exceptions=True)` في المهام
المجدولة (cron jobs) لتوفير:
  1. عدّ النجاحات والفشائل في كل دورة (logger.info دائماً — حتى لو نجح الكل،
     لكي يظهر في اللوغز أن الدورة دارت وكم عنصراً عولج، مما يساعد على المراقبة
     واكتشاف أنماط الأنظمة الصحية).
  2. تسجيل كل فشل بـ logger.error مع exc_info=exception (traceback كامل) +
     معرّف العنصر (order_id / user_id) لاستخراجه من القائمة الأصلية عبر
     `item_id_extractor`.
  3. تنبيه الأدمن عبر `notification_service.notify_admins` عند تجاوز عتبة
     عدد الفشائل (افتراضي 3) — لتفادي الغرق في تنبيهات فشائل 1-2 الطبيعية
     التي تحدث عادياً (شبكة عابرة، مزود مؤقتاً غير متاح، إلخ).

القيود الصارمة المُتَّبَعة:
  - لا يُعدِّل منطق المعالجة في المُستدعي (هذا الـ helper يقرأ النتائج فقط).
  - lazy import لـ `notification_service` و `services.admin_notifier._get_admin_notifier_bot`
    لتفادي circular import (notification_service يستورد settings_service الذي
    قد يُسبِّب حلقة استيراد لو استوردناه على مستوى الـ module في سياقات معينة).
  - التنبيه مُغلَّف بالكامل بـ try/except — لا يكسر الدورة لو فشل الإرسال
    (مثلاً إذا كان Bot غير متاح أو ADMIN_IDS فارغة).
  - الـ Bot يُمار عبر `bot` parameter أو يُكتشَف تلقائياً من Singleton Bot
    المُحقَن في `services.admin_notifier.set_admin_notifier_bot()` عند startup.

مثال الاستخدام:

    results = await asyncio.gather(
        *[_process_one(o) for o in active_orders_data],
        return_exceptions=True,
    )
    await report_gather_results(
        results,
        job_name="Daily-Report",
        failure_threshold=3,
        item_id_extractor=lambda i: f"order#{active_orders_data[i]['id']}",
        bot=bot,
    )
"""
from __future__ import annotations

import logging
from typing import Any, Callable, List, Optional

logger = logging.getLogger(__name__)


async def report_gather_results(
    results: List[Any],
    *,
    job_name: str,
    failure_threshold: int = 3,
    item_id_extractor: Optional[Callable[[int], str]] = None,
    failure_predicate: Optional[Callable[[Any], bool]] = None,
    bot: Optional[Any] = None,
) -> dict:
    """يُحلِّل نتائج gather ويُسجِّل النجاحات/الفشائل وينبّه الأدمن عند تجاوز العتبة.

    Args:
        results: قائمة نتائج `asyncio.gather(return_exceptions=True)`.
            العناصر الناجحة تكون قيمها الأصلية؛ العناصر الفاشلة تكون كائنات
            BaseException (Exception أو subclasses).
        job_name: اسم المهمة للتمييز في اللوغز والتنبيه (مثل "Daily-Report").
        failure_threshold: عدد الفشائل الذي عند تجاوزه (>=) يُرسَل تنبيه للأدمن.
            افتراضي 3 — لتفادي إرسال تنبيهات على فشائل 1-2 الطبيعية.
        item_id_extractor: دالة اختيارية `callable(idx: int) -> str` لاستخراج
            معرّف العنصر للـ log (مثل `lambda i: f"order#{orders[i]['id']}"`).
            تُستدعى على index العنصر في `results` لأن العنصر الفاشل نفسه قد
            يكون Exception لا يحوي معرّفاً مفيداً. إذا لم تُمرَّر، يُستخدم
            `index=N` كمعرّف.
        failure_predicate: دالة اختيارية `callable(item) -> bool` تُختبر على
            العناصر غير الاستثنائية. إذا أرجعت True يُعَدّ العنصر فاشلاً
            (فشل دلالي soft failure). يُستخدم في المواقع التي تلتقط الاستثناءات
            داخلياً وتُرجع dict يحوي علم `*_failed=True` (مثل reconcile_orphan
            _pending_proxies حيث _check_one لا تُطلق استثناءات بل تُرجع dict).
        bot: كائن `aiogram.Bot` لإرسال تنبيه الأدمن. إذا لم يُمرَّر، يحاول
            الـ helper الحصول على Singleton Bot من
            `services.admin_notifier._get_admin_notifier_bot()` كـ fallback. إذا تعذَّر
            الحصول على Bot، يُسجَّل تحذير ويُكتَفى بالـ logger.error.

    Returns:
        dict يحوي:
          - `success` (int): عدد النجاحات.
          - `failures` (int): عدد الفشائل.
          - `failure_details` (list[str]): قائمة نصوص تفاصيل الفشائل (للاستخدام
            في اللوغز أو الإحصاءات اللاحقة أو الإرسال للأدمن).
    """
    success_count: int = 0
    failure_count: int = 0
    failure_details: List[str] = []

    for idx, r in enumerate(results):
        is_exception = isinstance(r, BaseException)
        is_soft_failure = False
        if not is_exception and failure_predicate is not None:
            try:
                is_soft_failure = bool(failure_predicate(r))
            except Exception as pred_err:
                # لا نكسر التحليل لو فشل predicate — نُسجّل التحذير ونُكمل
                logger.warning(
                    f"[{job_name}] failure_predicate raised on index={idx}: {pred_err} — treating as success"
                )
                is_soft_failure = False

        if is_exception or is_soft_failure:
            failure_count += 1
            # محاولة استخراج معرّف العنصر — يُسجَّل للسياق في الـ log
            try:
                if item_id_extractor is not None:
                    item_id = item_id_extractor(idx)
                else:
                    item_id = f"index={idx}"
            except Exception as extract_err:
                item_id = f"index={idx} (id extraction failed: {extract_err})"

            failure_type = "exception" if is_exception else "soft_failure"
            detail = (
                f"[{job_name}] {failure_type} #{failure_count} item={item_id}: "
                f"{type(r).__name__}: {r}"
            )
            failure_details.append(detail)
            # logger.error مع exc_info=r لتسجيل traceback كامل (للاستثناءات فقط)
            if is_exception:
                logger.error(detail, exc_info=r)
            else:
                logger.error(detail)
        else:
            success_count += 1

    # سجل الملخص دائماً (حتى لو نجح الكل) — للمراقبة وتحديد الأنماط
    logger.info(
        f"[{job_name}] gather summary: success={success_count}, "
        f"failures={failure_count}, total={len(results)}, threshold={failure_threshold}"
    )

    # تنبيه الأدمن عند تجاوز العتبة (>= threshold) — يُغلَّف بـ try/except
    # لتفادي كسر الدورة لو فشل الإرسال (Bot غير متاح، ADMIN_IDS فارغة، إلخ)
    if failure_threshold > 0 and failure_count >= failure_threshold and failure_count > 0:
        await _notify_admins_threshold_exceeded(
            job_name=job_name,
            success_count=success_count,
            failure_count=failure_count,
            total=len(results),
            failure_threshold=failure_threshold,
            failure_details=failure_details,
            bot=bot,
        )

    return {
        "success": success_count,
        "failures": failure_count,
        "failure_details": failure_details,
    }


async def _notify_admins_threshold_exceeded(
    *,
    job_name: str,
    success_count: int,
    failure_count: int,
    total: int,
    failure_threshold: int,
    failure_details: List[str],
    bot: Optional[Any],
) -> None:
    """إرسال تنبيه للأدمن عند تجاوز عدد الفشائل العتبة.

     مُغلَّف بالكامل بـ try/except لتفادي كسر الدورة. lazy
    import لـ notification_service لتفادي circular import. لو لم يُمرَّر
    `bot`، نحاول الحصول على Singleton Bot من `services.admin_notifier._get_admin_notifier_bot`
    كـ fallback.
    """
    try:
        # lazy import لتفادي circular import — notification_service يستورد
        # settings_service الذي قد يكون مستورداً بدوره من سياقات أخرى
        try:
            from services.notification_service import notification_service  # noqa: WPS433
        except ImportError as import_err:
            # بيئة التشغيل قد لا تحتوي على aiogram (مثلاً في tests/CI) —
            # هذه ليست كارثة، فقط تَجاوُز التنبيه وسجّل تحذيراً
            logger.warning(
                f"[{job_name}] cannot import notification_service for admin alert: "
                f"{import_err} — alert skipped. "
                f"Failure count was {failure_count}/{total}."
            )
            return

        if bot is None:
            # Fallback: حاول الحصول على Singleton Bot المُحقَن في admin_notifier
            # (neutral home since Phase 3 / Section B / Move 2).
            try:
                from services.admin_notifier import (  # noqa: WPS433
                    _get_admin_notifier_bot,
                )
                bot = _get_admin_notifier_bot()
            except Exception as import_err:
                logger.warning(
                    f"[{job_name}] cannot import _get_admin_notifier_bot for admin alert: "
                    f"{import_err} — alert skipped"
                )
                return

        if bot is None:
            logger.warning(
                f"[{job_name}] no Bot available for admin alert "
                f"(singleton not injected yet) — alert skipped. "
                f"Failure count was {failure_count}/{total}."
            )
            return

        # بناء رسالة موجزة — نُحدِّدها بأقل من 1900 حرف لتفادي Telegram limit
        # نعرض أول 5 فشائل + عدد الباقي
        shown = failure_details[:5]
        details_str = "\n".join(shown)
        if len(failure_details) > 5:
            details_str += f"\n... (+{len(failure_details) - 5} more)"

        # escape HTML special chars in details to avoid breaking parse_mode=HTML
        safe_details = (
            details_str
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )
        # قص نهائي لتفادي تجاوز حد Telegram message
        safe_details = safe_details[:1500]

        message = (
            f"⚠️ <b>تنبيه: تجاوز فشائل gather العتبة</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━\n"
            f"المهمة: <b>{job_name}</b>\n"
            f"النجاحات: <b>{success_count}</b>\n"
            f"الفشائل: <b>{failure_count}</b>\n"
            f"الإجمالي: <b>{total}</b>\n"
            f"العتبة: <b>{failure_threshold}</b>\n\n"
            f"<b>أحدث الفشائل:</b>\n"
            f"<code>{safe_details}</code>"
        )

        # notify_admins آمنة داخلياً (تلف كل استدعاء بـ try/except) — لكن نُغلِّفها
        # بطبقة إضافية احتياطاً لأي خطأ غير متوقع
        try:
            sent = await notification_service.notify_admins(
                bot, message, parse_mode="HTML"
            )
            logger.info(
                f"[{job_name}] admin alert sent to {sent} admin(s) — "
                f"failure_count={failure_count}/{total} exceeded threshold={failure_threshold}"
            )
        except Exception as send_err:
            logger.error(
                f"[{job_name}] notification_service.notify_admins raised: {send_err} — "
                f"alert lost but caller unaffected"
            )
    except Exception as e:
        # الطبقة الخارجية — لو فشل lazy import نفسه أو أي شيء آخر غير متوقع
        logger.error(
            f"[{job_name}] _notify_admins_threshold_exceeded critical error: {e}",
            exc_info=True,
        )
