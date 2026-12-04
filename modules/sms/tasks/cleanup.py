"""
إصلاح cleanup.py — إزالة كل النصوص العربية المضمنة
واستبدالها بـ get_text() مع دعم لغة المستخدم الفعلية.

[PHASE_12] منقول حرفياً من bot_phase25_clean (خطة النقل §3.5) مع
تعديلات §4.2 فقط: استيراد fetch_user_language من utils.i18n (نقطة
الدخول الموحّدة في الوجهة) + الانحرافان الموثقان رقم 1 ورقم 2 (§4.4):
  1. تشفير sms_code/full_sms في مسار polling أيضاً (المصدر يكتب خاماً —
     والقراءة عبر decrypt_value_or_default تُضيّع الكود الخام عند العرض).
  2. فك تشفير رقم الهاتف قبل إشعار polling (المصدر يمرر ciphertext
     للمستخدم في نص sms_code_received).
"""
import asyncio
import logging
from datetime import datetime, timezone, timedelta
from typing import TYPE_CHECKING
from aiogram import Bot
from sqlalchemy import select
from database.manager import db_manager
from database.models import SmsOrder, User
from modules.sms.services.provider_registry import get_default_provider as _get_sms_client  # [BUG-06 FIX]
from modules.sms.services.provider_registry import get_provider  # 
from utils.translations import get_text
from utils.i18n import fetch_user_language  # [DRY-FIX-1] دالة موحَّدة بدل النسخة المحلية المُلغاة

# [NAV-CAT v3.0 / المرحلة 3] استيراد نوعي فقط — يصلح توطين التوصيف (F821)
# دون استيراد وقت تشغيل.
if TYPE_CHECKING:
    from modules.sms.services.provider_base import SmsProviderBase

logger = logging.getLogger(__name__)

# منع تداخل دورتين من poll_waiting_sms_orders
_poll_running: bool = False


# timeout على كل bot.send_message — مستخدم واحد محظور
# أو بطيء الرد كان يمنع دورة polling كاملة (1000 طلب نشط قد تستغرق 200 ثانية
# لو علق كل send على timeout الإفتراضي الطويل). الآن كل send محدود بـ 5 ثوانٍ.
async def _safe_send(bot: Bot, user_id: int, text: str, parse_mode: str = "HTML") -> None:
    """bot.send_message مع timeout صارم. تتجاهل الأخطاء وتسجلها فقط."""
    try:
        await asyncio.wait_for(
            bot.send_message(user_id, text, parse_mode=parse_mode),
            timeout=5.0,
        )
    except asyncio.TimeoutError:
        logger.warning(f"[SMS-028] send_message to user {user_id} timed out (5s) — skipping")
    except Exception as e:
        logger.warning(f"[SMS-028] send_message to user {user_id} failed: {e}")


# أداة مساعدة لاختيار المزود بناءً على order.provider_id
def _provider_for_order(order_or_dict) -> "SmsProviderBase":
    """يُرجِع المزود الصحيح للطلب بناءً على provider_id، أو الافتراضي كـ fallback."""
    provider_id = None
    if hasattr(order_or_dict, "provider_id"):
        provider_id = order_or_dict.provider_id
    elif isinstance(order_or_dict, dict):
        provider_id = order_or_dict.get("provider_id")
    if provider_id:
        p = get_provider(provider_id)
        if p:
            return p
    return _get_sms_client()


# [DRY-FIX-1] تم نقل جلب لغة المستخدم إلى utils.user_lang.fetch_user_language الموحَّدة.


async def auto_refund_expired_orders(bot: Bot = None):
    """
    فصل استدعاءات الـ API عن الـ Session المفتوح.
    دعم لغة المستخدم عند الإرسال.
    كل الرسائل عبر get_text() — لا hardcoded strings.
    قراءة provider_order_id مع fallback إلى smspool_order_id
    للصفوف القديمة التي لم تُهاجَر بعد. الكود القديم كان يستخدم smspool_order_id
    فقط — مما يكسر عند إضافة مزود ثانٍ (طلبات المزود الجديد ليس لها smspool_order_id).
    """
    now = datetime.now(timezone.utc)

    expired_orders_data = []
    try:
        async with db_manager.get_session() as session:
            stmt = select(SmsOrder).where(
                SmsOrder.status == 'WAITING_SMS',
                SmsOrder.expires_at <= now,
                SmsOrder.is_refunded.is_(False)
            )
            result = await session.execute(stmt)
            orders = result.scalars().all()
            for o in orders:
                # استخدم provider_order_id مع fallback لـ legacy
                external_id = getattr(o, "provider_order_id", None) or o.smspool_order_id
                expired_orders_data.append({
                    "id":               o.id,
                    "user_id":          o.user_id,
                    # نبقي smspool_order_id للتوافق مع الكود القديم الذي يقرأه
                    "smspool_order_id": external_id,
                    "provider_order_id": external_id,
                    "price_cents":      o.price_cents,
                    "service_name":     o.service_name,
                    # حفظ provider_id لاستخدامه في اختيار المزود
                    "provider_id":      getattr(o, "provider_id", None),
                })
    except Exception as e:
        logger.error(f"[SMS-Cleanup] Failed to fetch expired orders: {e}")
        return

    if not expired_orders_data:
        return

    logger.info(f"[SMS-Cleanup] Found {len(expired_orders_data)} expired orders.")

    for data in expired_orders_data:
        order_id    = data["id"]
        user_id     = data["user_id"]
        # استخدم المعرف الموحَّد provider_order_id
        external_id = data.get("provider_order_id") or data.get("smspool_order_id")
        price_cents = data["price_cents"]

        try:
            if external_id:
                try:
                    # استخدم المزود الفعلي للطلب
                    provider = _provider_for_order(data)
                    await provider.cancel_order(external_id)
                except Exception as api_err:
                    logger.warning(f"API Cancel failed for order #{order_id}: {api_err}")

            # [FINAL-FIX SMS-011] إعادة هيكلة ترتيب القفل: User أولاً (with_for_update)
            # ثم SmsOrder — ليطابق ترتيب القفل في sms_user.py (lines 819-826).
            # الترتيب السابق كان SmsOrder ثم User (عبر wallet_service.update_balance
            # الذي يفتح جلسة جديدة)، مما يُسبِّب Deadlock عند تزامن cleanup مع
            # تدفقات الاسترداد اليدوي في sms_user.py. الآن كلا المسارين يقفلان
            # بنفس الترتيب (User → SmsOrder) فيتفادى Deadlock تماماً.
            async with db_manager.get_session() as update_session:
                # (1) قفل صف المستخدم أولاً
                from sqlalchemy import select as _sel
                user_stmt = _sel(User).where(User.telegram_id == user_id).with_for_update()
                user_res = await update_session.execute(user_stmt)
                user_obj = user_res.scalar_one_or_none()
                if not user_obj:
                    logger.warning(f"[SMS-Cleanup] User {user_id} not found — skipping order #{order_id}")
                    continue

                # (2) ثم قفل/قراءة صف SmsOrder
                stmt = _sel(SmsOrder).where(SmsOrder.id == order_id).with_for_update()
                result = await update_session.execute(stmt)
                order_check = result.scalar_one_or_none()

                if order_check and order_check.status == 'WAITING_SMS' and not order_check.is_refunded:
                    # [FINAL-FIX SMS-011] تحديث الرصيد داخل نفس الجلسة بدل
                    # wallet_service.update_balance (الذي يفتح جلسة جديدة بقفل
                    # User ثانٍ بعكس الترتيب). هذا يضمن atomicity + ترتيب قفل موحَّد.
                    from database.models import FinancialLog
                    balance_before = int(user_obj.balance)
                    user_obj.balance = balance_before + price_cents
                    update_session.add(FinancialLog(
                        user_id=user_id,
                        amount=price_cents,
                        balance_before=balance_before,
                        balance_after=user_obj.balance,
                        type="REFUND",
                        reason=f"استرداد تلقائي: انتهاء صلاحية طلب رقم #{order_id}",
                        admin_id=None,
                    ))

                    order_check.status       = 'EXPIRED'
                    order_check.is_refunded  = True
                    order_check.completed_at = datetime.now(timezone.utc)
                    await update_session.commit()
                    logger.info(f"[SMS-Cleanup] ✅ Refunded order #{order_id} for user {user_id}")

                    # رسالة بلغة المستخدم الفعلية عبر get_text()
                    if bot:
                        try:
                            lang = await fetch_user_language(user_id)
                            msg = get_text(
                                "sms_expired_refund_msg", lang,
                                order_id=order_id,
                                service=data["service_name"],
                                amount=f"{price_cents / 100:.2f}"
                            )
                            # استبدال bot.send_message بـ _safe_send
                            # لتفادي حجب دورة cleanup كاملة عند تعليق إرسال لمستخدم واحد.
                            await _safe_send(bot, user_id, msg)
                        except Exception as notify_err:
                            logger.warning(f"Failed to notify user {user_id}: {notify_err}")
                else:
                    logger.info(f"[SMS-Cleanup] Order #{order_id} already processed or status changed.")

        except Exception as e:
            logger.error(f"Error cleaning up SMS order #{order_id}: {e}")


async def refund_stale_pending_orders(bot: Bot = None):
    """
    [C-06] طلبات PENDING تجاوزت 10 دقائق — حالة مجهولة.
    رسائل الإشعار عبر get_text().
    """
    now          = datetime.now(timezone.utc)
    stale_cutoff = now - timedelta(minutes=10)

    stale_orders_data = []
    try:
        async with db_manager.get_session() as session:
            stmt = select(SmsOrder).where(
                SmsOrder.status == 'PENDING',
                SmsOrder.created_at <= stale_cutoff,
                SmsOrder.is_refunded.is_(False)
            )
            result = await session.execute(stmt)
            orders = result.scalars().all()
            for o in orders:
                stale_orders_data.append({
                    "id":          o.id,
                    "user_id":     o.user_id,
                    "price_cents": o.price_cents,
                    "service_name": o.service_name
                })
    except Exception as e:
        logger.error(f"[SMS-Cleanup] Failed to fetch stale PENDING orders: {e}")
        return

    if not stale_orders_data:
        return

    logger.warning(f"[SMS-Cleanup] Found {len(stale_orders_data)} stale PENDING orders — refunding.")

    for data in stale_orders_data:
        order_id    = data["id"]
        user_id     = data["user_id"]
        price_cents = data["price_cents"]
        try:
            # [FINAL-FIX SMS-011] نفس إعادة الهيكلة في auto_refund_expired_orders:
            # قفل User أولاً ثم SmsOrder — لتوحيد ترتيب القفل عبر كل تدفقات الاسترداد
            # وتفادي Deadlock مع sms_user.py.
            async with db_manager.get_session() as session:
                from sqlalchemy import select as _sel
                user_stmt = _sel(User).where(User.telegram_id == user_id).with_for_update()
                user_res = await session.execute(user_stmt)
                user_obj = user_res.scalar_one_or_none()
                if not user_obj:
                    logger.warning(f"[SMS-Cleanup] User {user_id} not found — skipping stale order #{order_id}")
                    continue

                stmt = _sel(SmsOrder).where(SmsOrder.id == order_id).with_for_update()
                result = await session.execute(stmt)
                o = result.scalar_one_or_none()

                if o and o.status == 'PENDING' and not o.is_refunded:
                    from database.models import FinancialLog
                    balance_before = int(user_obj.balance)
                    user_obj.balance = balance_before + price_cents
                    session.add(FinancialLog(
                        user_id=user_id,
                        amount=price_cents,
                        balance_before=balance_before,
                        balance_after=user_obj.balance,
                        type="REFUND",
                        reason=f"استرداد وقائي: طلب PENDING معلق #{order_id}",
                        admin_id=None,
                    ))
                    o.status       = 'CANCELLED'
                    o.is_refunded  = True
                    o.completed_at = datetime.now(timezone.utc)
                    await session.commit()
                    logger.info(f"[SMS-Cleanup] ✅ Refunded stale PENDING order #{order_id} for user {user_id}")

                    # رسالة بلغة المستخدم عبر get_text()
                    if bot:
                        try:
                            lang = await fetch_user_language(user_id)
                            msg = get_text(
                                "sms_stale_refund_msg", lang,
                                order_id=order_id,
                                amount=f"{price_cents / 100:.2f}"
                            )
                            # استبدال bot.send_message بـ _safe_send
                            await _safe_send(bot, user_id, msg)
                        except Exception as notify_err:
                            logger.warning(f"Failed to notify user {user_id}: {notify_err}")
        except Exception as e:
            logger.error(f"[SMS-Cleanup] Error refunding stale PENDING order #{order_id}: {e}")


async def poll_waiting_sms_orders(bot: Bot):
    """
    [C-07] تحقق كل 15 ثانية من وصول الكود لأي طلب نشط.
    رسائل الإشعار عبر get_text().
    منع تداخل دورتين إذا استغرقت الدورة السابقة أكثر من 15 ثانية.
    """
    global _poll_running
    if _poll_running:
        logger.warning("[SMS-Poll] الدورة السابقة لم تنتهِ بعد — تخطي هذه الدورة")
        return
    _poll_running = True
    try:
      await _do_poll_waiting_sms_orders(bot)
    finally:
      _poll_running = False


async def _do_poll_waiting_sms_orders(bot: Bot):
    """الجسم الفعلي لـ poll — يُستدعى من poll_waiting_sms_orders فقط.

    قراءة provider_order_id مع fallback إلى smspool_order_id.
    Batch polling مع bounded concurrency (Semaphore(10) +
    asyncio.gather) بدل المعالجة التسلسلية. الكود القديم كان يُعالج طلباً طلباً
    — 1000 طلب نشط تحتاج ~200s لكل دورة مقابل 15s interval. الآن نُعالج
    عدة طلبات بالتوازي (10 كحد أقصى) لتقليل زمن الدورة وتفادي تأخير الإشعارات.

    إزالة نمط N+1 في جلب لغة المستخدم. الكود القديم كان يفتح
    session منفصل لكل طلب لجلب User.language عبر _get_user_lang (نفس الدالة
    مكررة في cleanup.py و sync.py). مع 100 طلب نشط: 1 (لجلب الطلبات) + 100
    (لجلب اللغة لكل طلب) + 100 (لكل UPDATE) = 201 session acquisition لكل
    دورة 15 ثانية ≈ 13/ثانية. الآن نستخدم JOIN مع جدول users في الاستعلام
    الأول لجلب لغة المستخدم مع الطلب في نفس الـ query، ثم نمرر اللغة كحقل
    في dict إلى _poll_single_order — لا حاجة لاستدعاء _get_user_lang إطلاقاً.
    هذا يخفض الـ acquisitions من 201 إلى 1 + 100 = 101 لكل دورة (≈ 50% خفض).
    منطق الـ async iteration محفوظ: ما زلنا نستخدم Semaphore(10) + gather
    بنفس البنية، فقط البيانات الإضافية (user_lang) تُمرَّر في dict.
    """
    active_orders_data = []
    try:
        async with db_manager.get_session() as session:
            # JOIN مع User لجلب اللغة في نفس الاستعلام —
            # يجنب فتح session منفصل لكل طلب داخل _poll_single_order.
            # SmsOrder.user_id هو ForeignKey إلى users.telegram_id.
            from sqlalchemy import select as _sel
            stmt = (
                _sel(SmsOrder, User.language)
                .join(User, SmsOrder.user_id == User.telegram_id)
                .where(SmsOrder.status == 'WAITING_SMS')
            )
            result = await session.execute(stmt)
            # نقرأ كل صف (order, language) — نُخزّن اللغة في dict لتجنب
            # session إضافية في _poll_single_order
            from config.settings import DEFAULT_LANGUAGE
            for o, lang in result.all():
                # استخدم provider_order_id مع fallback لـ legacy
                external_id = getattr(o, "provider_order_id", None) or o.smspool_order_id
                active_orders_data.append({
                    "id":           o.id,
                    "user_id":      o.user_id,
                    # اللغة مُجلَبة مسبقاً من JOIN — تفادي N+1
                    "user_lang":    lang or DEFAULT_LANGUAGE,
                    # نبقي smspool_id للتوافق مع الكود الذي يقرأه أدناه
                    "smspool_id":   external_id,
                    "provider_order_id": external_id,
                    "price_cents":  o.price_cents,
                    "service_name": o.service_name,
                    "phone_number": o.phone_number or "",
                    # حفظ provider_id لاستخدامه في اختيار المزود
                    "provider_id":  getattr(o, "provider_id", None),
                })
    except Exception as e:
        logger.error(f"[SMS-Poll] Failed to fetch active orders: {e}")
        return

    if not active_orders_data:
        return

    # معالجة متوازية مع bounded concurrency.
    # Semaphore(10) يحدد الحد الأقصى لطلبات API المتزامنة للمزود لتفادي
    # إغراق المزود وضرب rate-limit. asyncio.gather يُجمِّع النتائج.
    import asyncio as _asyncio
    semaphore = _asyncio.Semaphore(10)

    async def _process_one(o_data: dict) -> None:
        async with semaphore:
            await _poll_single_order(bot, o_data)

    # gather مع return_exceptions=True لتفادي أن فشل طلب واحد يُبطل الدورة كلها
    results = await _asyncio.gather(
        *[_process_one(o) for o in active_orders_data],
        return_exceptions=True,
    )
    # [GATHER-LOG-FIX] تحليل النتائج: عدّ النجاحات/الفشائل، تسجيل كل فشل بـ
    # logger.error مع exc_info (traceback كامل) + معرّف الطلب، وتنبيه الأدمن
    # عند تجاوز 3 فشائل/دورة. الـ helper منفصل في utils/gather_reporter.py
    # ولا يُعدِّل منطق المعالجة — يقرأ النتائج فقط. التنبيه مُغلَّف بـ try/except
    # داخل الـ helper فلا يكسر الدورة لو فشل الإرسال.
    from utils.gather_reporter import report_gather_results  # [GATHER-LOG-FIX]
    await report_gather_results(
        results,
        job_name="SMS-Poll",
        failure_threshold=3,
        item_id_extractor=lambda i: (
            f"order#{active_orders_data[i]['id']} "
            f"user={active_orders_data[i].get('user_id')}"
            if i < len(active_orders_data) else f"index={i}"
        ),
        bot=bot,
    )


async def _poll_single_order(bot: Bot, o: dict) -> None:
    """معالجة طلب واحد في polling — مُستخرَجة لتعمل
    ضمن asyncio.gather مع bounded concurrency.

    توقيع الدالة لم يتغير — لكنها الآن تستقبل o['user_lang']
    مباشرة من الاستعلام JOIN في _do_poll_waiting_sms_orders بدل استدعاء
    _get_user_lang (الذي كان يفتح session منفصل لكل طلب = N+1).
    """
    try:
        # استخدم المعرف الموحَّد provider_order_id
        external_id = o.get("provider_order_id") or o.get("smspool_id")
        if not external_id:  # [BUG-06 FIX] guard against None
            return
        # استخدم المزود الفعلي للطلب بدل الافتراضي
        provider = _provider_for_order(o)
        check      = await provider.check_sms(external_id)
        status     = check.get('status')
        sms_code   = check.get('sms', '')

        # معالجة كافة حالات smspool وليس فقط 3 و 6:
        # 4 = REFUNDED عند المزود → استرداد محلي
        # 5,7 = EXPIRED عند المزود → استرداد محلي
        # 6 = CANCELLED → استرداد محلي
        # 1,2 = WAITING_SMS (لا شيء)
        if status == 3 and sms_code and sms_code != '0':
            # وصل الكود — تحديث DB وإشعار المستخدم
            async with db_manager.get_session() as session:
                stmt = select(SmsOrder).where(SmsOrder.id == o['id']).with_for_update()
                result = await session.execute(stmt)
                order = result.scalar_one_or_none()
                if order and order.status == 'WAITING_SMS':
                    # [انحراف موثق رقم 1 / §4.4] تشفير sms_code و full_sms في
                    # مسار polling أيضاً — المصدر يكتب خاماً هنا بينما القراءة
                    # تمر بـ decrypt_value_or_default (تُضيّع الكود الخام عند
                    # العرض). الآن يطابق مسار التحديث اليدوي
                    # (encrypt_value(x) if x else None).
                    from utils.security import encrypt_value
                    order.sms_code      = encrypt_value(sms_code) if sms_code else None
                    order.full_sms      = encrypt_value(check.get('full_sms')) if check.get('full_sms') else None
                    order.status        = 'COMPLETED'
                    order.completed_at  = datetime.now(timezone.utc)
                    await session.commit()

                    try:
                        # استخدم اللغة المُجلَبة مسبقاً من JOIN
                        # بدل استدعاء _get_user_lang (تفادي N+1)
                        lang = o.get("user_lang")
                        if not lang:
                            from config.settings import DEFAULT_LANGUAGE
                            lang = DEFAULT_LANGUAGE
                        from utils.security import decrypt_value_or_default
                        # [انحراف موثق رقم 2 / §4.4] فك تشفير الرقم قبل الإشعار —
                        # المصدر يمرر ciphertext فيظهر النص المشفّر للمستخدم.
                        msg = get_text(
                            "sms_code_received", lang,
                            phone=decrypt_value_or_default(
                                o.get("phone_number"), default="—"),
                            code=sms_code,
                            full_sms=check.get('full_sms', '')
                        )
                        # استبدال bot.send_message بـ _safe_send
                        await _safe_send(bot, o['user_id'], msg)
                        logger.info(f"[SMS-Poll] ✅ Code received for order #{o['id']}, notified user {o['user_id']}")
                    except Exception as notify_err:
                        logger.warning(f"[SMS-Poll] Failed to notify user {o['user_id']}: {notify_err}")

        elif status in (4, 5, 6, 7):
            # كل الحالات الطرفية الأخرى → استرداد الرصيد
            # status 4 = REFUNDED, 5 = EXPIRED, 6 = CANCELLED, 7 = EXPIRED (timeout)
            # [FINAL-FIX SMS-011] نفس إعادة الهيكلة: قفل User ثم SmsOrder.
            async with db_manager.get_session() as session:
                from sqlalchemy import select as _sel
                user_stmt = _sel(User).where(User.telegram_id == o['user_id']).with_for_update()
                user_res = await session.execute(user_stmt)
                user_obj = user_res.scalar_one_or_none()
                if not user_obj:
                    logger.warning(f"[SMS-Poll] User {o['user_id']} not found — skipping order #{o['id']}")
                    return

                stmt = _sel(SmsOrder).where(SmsOrder.id == o['id']).with_for_update()
                result = await session.execute(stmt)
                order = result.scalar_one_or_none()
                if order and order.status == 'WAITING_SMS' and not order.is_refunded:
                    from database.models import FinancialLog
                    balance_before = int(user_obj.balance)
                    user_obj.balance = balance_before + o['price_cents']
                    session.add(FinancialLog(
                        user_id=o['user_id'],
                        amount=o['price_cents'],
                        balance_before=balance_before,
                        balance_after=user_obj.balance,
                        type="REFUND",
                        reason=f"إلغاء من المزود (polling): طلب #{o['id']}",
                        admin_id=None,
                    ))
                    order.status       = 'CANCELLED'
                    order.is_refunded  = True
                    order.completed_at = datetime.now(timezone.utc)
                    await session.commit()

                    try:
                        # استخدم اللغة المُجلَبة مسبقاً من JOIN
                        # بدل استدعاء _get_user_lang (تفادي N+1)
                        lang = o.get("user_lang")
                        if not lang:
                            from config.settings import DEFAULT_LANGUAGE
                            lang = DEFAULT_LANGUAGE
                        msg = get_text(
                            "sms_cancelled_provider_msg", lang,
                            order_id=o['id'],
                            service=o['service_name'],
                            amount=f"{o['price_cents'] / 100:.2f}"
                        )
                        # استبدال bot.send_message بـ _safe_send
                        await _safe_send(bot, o['user_id'], msg)
                    except Exception as notify_err:
                        logger.warning(f"[SMS-Poll] Failed to notify cancellation for user {o['user_id']}: {notify_err}")

    except Exception as e:
        logger.warning(f"[SMS-Poll] Error polling order #{o['id']}: {e}")