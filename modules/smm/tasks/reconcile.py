"""
modules/smm/tasks/reconcile.py — المراقب الدوري واسترداد العالق.

[PHASE_14] نمط modules/sms/tasks/cleanup.py (خطة §3.6-1/2) بحقول SMM:

  1. ``poll_active_smm_orders`` (كل 60 ث): المراقب الجماعي — يستقصي كل
     IN_PROGRESS (لها provider_order_id) عبر status الجماعي بدفعات ≤100
     (تقطيع خارجي — المزوّد لا يقطّع)، معالجة متوازية Semaphore(10) +
     gather(return_exceptions=True) + report_gather_results بعتبة 3،
     والإشعارات بلغة المستخدم من JOIN users (منع N+1). كل انتقال حالة عبر
     محرك الحالة الموحَّد apply_provider_status (نفسه المستخدم من زر
     التحديث — مصدر واحد للحقيقة يمنع double-spend). PENDING لا تُستقصى
     إطلاقاً (لا معرف لها لدى المزوّد بعد) — شبكة أمانها المهمة 2.
  2. ``refund_stale_pending_smm_orders`` (كل 60 ث): طلبات PENDING عمرها
     > 10 دقائق → استرداد وقائي + إشعار + تنبيه أدمن حرج (سياسة OD-4 —
     الطلب قد يكون أُنشئ لدى المزوّد).

الطلبات العالقة (OD-5): خطأ حالة متكرر 3 دورات متتالية (سجل داخلي
في الذاكرة) أو عمر > 72 ساعة → تنبيه أدمن مرة واحدة لكل طلب (عمود
stuck_alerted) — لا استرداد تلقائي (قرار مالي بيد الأدمن).
"""
import asyncio
import logging
from datetime import datetime, timezone, timedelta

from aiogram import Bot
from sqlalchemy import select

from database.manager import db_manager
from database.models import SmmOrder, User
from utils.translations import get_text
from utils.i18n import fetch_user_language
from utils.gather_reporter import report_gather_results
from utils.log_redaction import redact_sensitive

logger = logging.getLogger(__name__)

# منع تداخل دورتي المراقب
_poll_running: bool = False
# دفعات status الجماعي (تقطيع خارجي — ≤100 لكل نداء)
BULK_BATCH_SIZE = 100
# التوازي المحدود لمعالجة النتائج (Pattern-3 في ARCHITECTURE.md §6)
CONCURRENCY = 10
# عتبة العمر العالق للتنبيه (OD-5: 72 ساعة)
STUCK_ORDER_HOURS = 72
# تكرار خطأ الحالة المتكرر قبل تنبيه الأدمن (3 دورات متتالية)
STATUS_ERROR_ALERT_THRESHOLD = 3
# عمر الطلب العالق قبل الاسترداد الوقائي
STALE_PENDING_MINUTES = 10

# عدّاد داخلي لأخطاء حالة المزوّد المتكررة (per-order — دورات متتالية)
_status_error_streaks: dict = {}


# timeout على كل bot.send_message — مستخدم واحد محظور أو بطيء الرد
# لا يعلّق دورة كاملة (نمط SMS-028).
async def _safe_send(bot: Bot, user_id: int, text: str, parse_mode: str = "HTML") -> None:
    """bot.send_message مع timeout صارم. تتجاهل الأخطاء وتسجلها فقط."""
    try:
        await asyncio.wait_for(
            bot.send_message(user_id, text, parse_mode=parse_mode),
            timeout=5.0,
        )
    except asyncio.TimeoutError:
        logger.warning(f"[SMM-028] send_message to user {user_id} timed out (5s) — skipping")
    except Exception as e:
        logger.warning(f"[SMM-028] send_message to user {user_id} failed: {e}")


# ── 1) المراقب الجماعي ─────────────────────────────────────────────────────

async def poll_active_smm_orders(bot: Bot) -> None:
    """المراقب الدوري كل 60 ث — الطلبات الحية IN_PROGRESS فقط (PENDING لها
    المهمة 2). معالجة النتائج عبر محرك الحالة الموحَّد + إشعارات بلغة
    المستخدم الفعلية."""
    global _poll_running
    if _poll_running:
        logger.warning("[SMM-Poll] الدورة السابقة لم تنتهِ بعد — تخطي هذه الدورة")
        return
    _poll_running = True
    try:
        await _do_poll_active_smm_orders(bot)
    finally:
        _poll_running = False


async def _do_poll_active_smm_orders(bot: Bot) -> None:
    """الجسم الفعلي للمراقب الجماعي."""
    active_orders_data = []
    try:
        async with db_manager.get_session() as session:
            # JOIN مع User لجلب اللغة في نفس الاستعلام — يمنع N+1 (نمط SMS)
            stmt = (
                select(SmmOrder, User.language)
                .join(User, SmmOrder.user_id == User.telegram_id)
                .where(SmmOrder.status == "IN_PROGRESS")
            )
            result = await session.execute(stmt)
            from config.settings import DEFAULT_LANGUAGE
            for o, lang in result.all():
                # IN_PROGRESS فقط ولها provider_order_id (PENDING لا معرف لها
                # لدى المزوّد — لا تُستقصى إطلاقاً: خطة §3.6-1)
                if not o.provider_order_id:
                    continue
                active_orders_data.append({
                    "id": o.id,
                    "user_id": o.user_id,
                    "user_lang": lang or DEFAULT_LANGUAGE,
                    "provider_order_id": o.provider_order_id,
                    "provider_id": getattr(o, "provider_id", None),
                    "created_at": o.created_at,
                    # حقول العرض للإشعارات (لا استعلام إضافي لكل طلب)
                    "service_name": o.service_name,
                    "quantity": o.quantity,
                    "price_cents": o.price_cents,
                })
    except Exception as e:
        logger.error(f"[SMM-Poll] Failed to fetch active orders: {e}")
        return

    if not active_orders_data:
        return

    # تجميع معرفات كل مزوّد على حدة → تقسيم دفعات ≤ 100 → status الجماعي
    from modules.smm.services.provider_registry import (
        get_provider, get_all_providers,
    )
    providers = get_all_providers()
    by_provider: dict = {}
    for o in active_orders_data:
        pid = o["provider_id"] or "smmpro"
        by_provider.setdefault(pid, []).append(o)

    async def _fetch_provider_batch(pid: str, batch: list) -> dict:
        provider = get_provider(pid) or providers.get(pid)
        if provider is None:
            return {}
        ids = [o["provider_order_id"] for o in batch]
        return await provider.get_orders_status_bulk(ids)

    order_to_result: dict = {}
    for pid, orders in by_provider.items():
        for i in range(0, len(orders), BULK_BATCH_SIZE):
            batch = orders[i:i + BULK_BATCH_SIZE]
            try:
                statuses = await _fetch_provider_batch(pid, batch)
            except Exception as exc:
                logger.error(
                    "[SMM-Poll] bulk status فشل للمزوّد %s (دُفعة %s): %s",
                    pid, i // BULK_BATCH_SIZE, redact_sensitive(exc))
                continue
            for o in batch:
                res = statuses.get(o["provider_order_id"])
                if res is not None:
                    order_to_result[o["id"]] = res

    # معالجة متوازية عبر محرك الحالة الموحَّد (Semaphore(10) + gather)
    semaphore = asyncio.Semaphore(CONCURRENCY)

    async def _process_one(o_data: dict) -> None:
        async with semaphore:
            await _poll_single_order(bot, o_data, order_to_result.get(o_data["id"]))

    results = await asyncio.gather(
        *[_process_one(o) for o in active_orders_data],
        return_exceptions=True,
    )
    # تقرير الدورة — تنبيه عند 3+ إخفاقات (Pattern-3 / GATHER-LOG-FIX)
    await report_gather_results(
        results,
        job_name="SMM-Poll",
        failure_threshold=3,
        item_id_extractor=lambda i: (
            f"order#{active_orders_data[i]['id']} "
            f"user={active_orders_data[i].get('user_id')}"
            if i < len(active_orders_data) else f"index={i}"
        ),
        bot=bot,
    )


async def _poll_single_order(bot: Bot, o: dict, status_result) -> None:
    """معالجة طلب واحد من نتائج المراقب الجماعي — عبر محرك الحالة الموحَّد
    (mark_completed/apply_partial/apply_cancelled داخل معاملة مقفولة مع
    إعادة فحص — منع double-spend تحديث+مراقب)."""
    order_id = o["id"]
    try:
        if status_result is None:
            _record_status_error(bot, o, None)
            return
        # رد per-order فيه error (طلب مجهول لدى المزوّد) — عدّاد داخلي؛
        # تكراره 3 دورات متتالية → تنبيه أدمن (لا استرداد تلقائي)
        if "error" in status_result:
            _record_status_error(bot, o, status_result.get("error"))
            return

        # خطأ متكرر سابق حُلَّت حالته الآن — تصفير العدّاد
        _status_error_streaks.pop(order_id, None)

        from modules.smm.services.smm_service import smm_service
        outcome = await smm_service.apply_provider_status(order_id, status_result)

        if outcome == "COMPLETED":
            order = _order_summary(o, status_result)
            try:
                lang = o.get("user_lang") or "ar"
                msg = get_text(
                    "smm_completed_msg", lang,
                    id=order_id, service=order["service_name"],
                    qty=order["quantity"])
                await _safe_send(bot, o["user_id"], msg)
                logger.info(
                    f"[SMM-Poll] ✅ Completed order #{order_id}, "
                    f"notified user {o['user_id']}")
            except Exception as notify_err:
                logger.warning(
                    f"[SMM-Poll] Failed to notify user {o['user_id']}: {notify_err}")

        elif outcome == "PARTIAL":
            order = _order_summary(o, status_result)
            remains = int(status_result.get("remains") or 0)
            delivered = order["quantity"] - remains
            refund = await _read_order_refunded(order_id)
            try:
                lang = o.get("user_lang") or "ar"
                msg = get_text(
                    "smm_partial_refund_msg", lang,
                    delivered=delivered, qty=order["quantity"],
                    amount=f"{refund / 100:.2f}")
                await _safe_send(bot, o["user_id"], msg)
            except Exception as notify_err:
                logger.warning(
                    f"[SMM-Poll] Failed to notify partial for {o['user_id']}: {notify_err}")

        elif outcome == "CANCELLED":
            order = _order_summary(o, status_result)
            price = order["price_cents"]
            try:
                lang = o.get("user_lang") or "ar"
                msg = get_text(
                    "smm_cancelled_provider_msg", lang,
                    amount=f"{price / 100:.2f}")
                await _safe_send(bot, o["user_id"], msg)
            except Exception as notify_err:
                logger.warning(
                    f"[SMM-Poll] Failed to notify cancel for {o['user_id']}: {notify_err}")

        # IGNORED/ERROR — حالة حية أو فشل داخلي (مُسجَّل في smm_service)

        # طلب عالق بالعمر: > 72 ساعة (OD-5) → تنبيه أدمن مرة واحدة
        await _alert_if_stuck_by_age(bot, o)

    except Exception as e:
        logger.warning(f"[SMM-Poll] Error polling order #{order_id}: {e}")


def _order_summary(o: dict, status_result: dict) -> dict:
    """بيانات العرض الأساسية من بيانات الدورة (لا استعلام إضافي)."""
    from modules.smm.services.smm_service import _to_cents
    return {
        "service_name": o.get("service_name", ""),
        "quantity": o.get("quantity", 0),
        "price_cents": o.get("price_cents", 0),
        "charge_cents": _to_cents(status_result.get("charge")) if status_result else None,
    }


async def _read_order_refunded(order_id: int) -> int:
    """قراءة قيمة الاسترداد الفعلية (refunded_cents) بعد apply_partial —
    للإشعار فقط. الفشل → 0 (لا يكسر الدورة)."""
    try:
        async with db_manager.get_session() as session:
            r = await session.execute(
                select(SmmOrder.refunded_cents, SmmOrder.price_cents)
                .where(SmmOrder.id == order_id))
            row = r.one_or_none()
            if row:
                return row[0] or row[1] or 0
            return 0
    except Exception as exc:
        logger.warning(f"[SMM-Poll] read refunded failed #{order_id}: {exc}")
        return 0


def _record_status_error(bot: Bot, o: dict, error) -> None:
    """تسجيل خطأ حالة لطلب: عدّاد دورات متتالية — 3 دورات → تنبيه أدمن
    بمفتاح smm_stuck_admin_alert (لا استرداد تلقائي — قرار مالي بيد الأدمن)."""
    order_id = o["id"]
    _status_error_streaks[order_id] = _status_error_streaks.get(order_id, 0) + 1
    logger.warning(
        "[SMM-Poll] order #%s status error (streak %s): %s",
        order_id, _status_error_streaks[order_id], redact_sensitive(str(error)),
    )
    if _status_error_streaks[order_id] >= STATUS_ERROR_ALERT_THRESHOLD:
        _status_error_streaks.pop(order_id, None)
        asyncio.ensure_future(_send_stuck_alert(bot, o, hours=None))


async def _alert_if_stuck_by_age(bot: Bot, o: dict) -> None:
    """طلب IN_PROGRESS عمره > 72 ساعة (OD-5) → تنبيه أدمن مرة واحدة (عمود
    stuck_alerted — §3.7)."""
    try:
        created = o.get("created_at")
        if not created:
            return
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        age_hours = (datetime.now(timezone.utc) - created).total_seconds() / 3600
        if age_hours <= STUCK_ORDER_HOURS:
            return
        async with db_manager.get_session() as session:
            res = await session.execute(
                select(SmmOrder).where(SmmOrder.id == o["id"]).with_for_update())
            order = res.scalar_one_or_none()
            if not order or order.stuck_alerted:
                return
            order.stuck_alerted = True
            await session.commit()
        await _send_stuck_alert(bot, o, hours=age_hours)
    except Exception as exc:
        logger.warning(f"[SMM-Poll] stuck-age alert failed #{o.get('id')}: {exc}")


async def _send_stuck_alert(bot: Bot, o: dict, hours) -> None:
    """تنبيه أدمن بطلب عالق (مرة واحدة لكل طلب — الحارس في المستدعيين)."""
    try:
        from config.settings import ADMIN_IDS
        for admin_id in ADMIN_IDS:
            try:
                await _safe_send(
                    bot, admin_id,
                    get_text(
                        "smm_stuck_admin_alert", "ar",
                        id=o.get("id"), service=o.get("service_name", ""),
                        qty=o.get("quantity", 0),
                        hours=(f"{hours:.0f}" if hours is not None else "?")))
            except Exception as e:
                logger.warning(f"[SMM-Poll] stuck alert to {admin_id} failed: {e}")
    except Exception as exc:
        logger.error(f"[SMM-Poll] _send_stuck_alert failed: {exc}")


# ── 2) استرداد PENDING العالق ─────────────────────────────────────────────

async def refund_stale_pending_smm_orders(bot: Bot = None) -> None:
    """طلبات PENDING عمرها > 10 دقائق (حالة مجهولة — فشل بين الخصم
    والإرسال لم يلتقطه execute_purchase لسبب انهيار) → استرداد وقائي
    بترتيب القفل الموحَّد + FinancialLog REFUND + إشعار + تنبيه أدمن
    حرج (نفس سياسة OD-4 — الطلب قد يكون أُنشئ لدى المزوّد)."""
    now = datetime.now(timezone.utc)
    stale_cutoff = now - timedelta(minutes=STALE_PENDING_MINUTES)

    stale_orders_data = []
    try:
        async with db_manager.get_session() as session:
            stmt = select(SmmOrder).where(
                SmmOrder.status == "PENDING",
                SmmOrder.created_at <= stale_cutoff,
                SmmOrder.is_refunded == False,  # noqa: E712
            )
            result = await session.execute(stmt)
            orders = result.scalars().all()
            for o in orders:
                stale_orders_data.append({
                    "id": o.id,
                    "user_id": o.user_id,
                    "price_cents": o.price_cents,
                    "service_name": o.service_name,
                    "quantity": o.quantity,
                })
    except Exception as e:
        logger.error(f"[SMM-Cleanup] Failed to fetch stale PENDING orders: {e}")
        return

    if not stale_orders_data:
        return

    logger.warning(
        f"[SMM-Cleanup] Found {len(stale_orders_data)} stale PENDING orders — refunding.")

    for data in stale_orders_data:
        order_id = data["id"]
        user_id = data["user_id"]
        price_cents = data["price_cents"]
        try:
            # ترتيب القفل الموحَّد User → SmmOrder (نمط SMS-011 حرفياً)
            async with db_manager.get_session() as session:
                from sqlalchemy import select as _sel
                user_stmt = _sel(User).where(
                    User.telegram_id == user_id).with_for_update()
                user_res = await session.execute(user_stmt)
                user_obj = user_res.scalar_one_or_none()
                if not user_obj:
                    logger.warning(
                        f"[SMM-Cleanup] User {user_id} not found — skipping "
                        f"stale order #{order_id}")
                    continue

                stmt = _sel(SmmOrder).where(
                    SmmOrder.id == order_id).with_for_update()
                result = await session.execute(stmt)
                o = result.scalar_one_or_none()

                if o and o.status == "PENDING" and not o.is_refunded:
                    # تحديث الرصيد دائماً عبر wallet_service.update_balance بجلسة
                    # الطلب المقفولة نفسها (سلوك §3.10-أ-6) — ترتيب القفل محفوظ:
                    # User مُقفل أعلاه قبل الطلب، وإعادة قفله داخل update_balance
                    # في نفس المعاملة no-op آمنة.
                    from services.wallet_service import wallet_service
                    refund_ok, _ = await wallet_service.update_balance(
                        target_uid=user_id,
                        delta_cents=+price_cents,
                        log_type="REFUND",
                        reason=f"استرداد وقائي: طلب SMM معلق #{order_id}",
                        session=session,
                    )
                    if not refund_ok:
                        await session.rollback()
                        logger.error(
                            f"[SMM-Cleanup] فشل الاسترداد الوقائي للمستخدم "
                            f"{user_id} (طلب #{order_id})!")
                        continue
                    o.status = "CANCELLED"
                    o.is_refunded = True
                    o.refunded_cents = (o.refunded_cents or 0) + price_cents
                    o.completed_at = datetime.now(timezone.utc)
                    await session.commit()
                    logger.info(
                        f"[SMM-Cleanup] ✅ Refunded stale PENDING order "
                        f"#{order_id} for user {user_id}")

                    # إشعار المستخدم بلغته
                    if bot:
                        try:
                            lang = await fetch_user_language(user_id)
                            msg = get_text(
                                "smm_stale_refund_msg", lang,
                                id=order_id,
                                amount=f"{price_cents / 100:.2f}")
                            await _safe_send(bot, user_id, msg)
                        except Exception as notify_err:
                            logger.warning(
                                f"Failed to notify user {user_id}: {notify_err}")

                    # تنبيه أدمن حرج (سياسة OD-4: الطلب قد يكون أُنشئ لدى المزوّد)
                    try:
                        from services.notification_admin_alerts import (
                            _notify_admins_critical_failure,
                        )
                        await _notify_admins_critical_failure(
                            f"🚨 طلب SMM معلق استُرد وقائياً — الطلب #{order_id} "
                            f"({data['service_name']} × {data['quantity']}، "
                            f"{price_cents / 100:.2f}$، المستخدم {user_id}). تحقّق "
                            f"من لوحة المزوّد: قد يكون الطلب أُنشئ فعلاً لدى المزوّد."
                        )
                    except Exception as notify_err:
                        logger.error(
                            f"[SMM-Cleanup] stale admin alert failed: {notify_err}")
                else:
                    logger.info(
                        f"[SMM-Cleanup] Order #{order_id} already processed or "
                        f"status changed.")
        except Exception as e:
            logger.error(
                f"[SMM-Cleanup] Error refunding stale PENDING order #{order_id}: {e}")


__all__ = [
    "poll_active_smm_orders",
    "refund_stale_pending_smm_orders",
    "BULK_BATCH_SIZE",
    "CONCURRENCY",
    "STUCK_ORDER_HOURS",
    "STATUS_ERROR_ALERT_THRESHOLD",
    "STALE_PENDING_MINUTES",
]
