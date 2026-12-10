"""
services/provider_dispatch_service.py — المرحلة ب: الإرسال للمزود والإنهاء
الموحد [PHASE_9 / T5 + T8].

CORE-020 (الخط الأحمر 1): كل نداء HTTP للمزود هنا يقع **خارج أي جلسة DB
مفتوحة** — المرحلة أ (execute_purchase) تُcommit الخصم والطلب وتغلق الجلسة
قبل أن يُستدعى dispatch من معالج الشراء. القراءة قبل الإرسال تجلسة قصيرة
تُغلق قبل النداء، والإنهاء (finalize_provider_order) يفتح جلسته بعد عد الرد.

العقدان المجمّدان للجزء 3 (STATE.md §4 — لا يُعاد تسميتهما):
  * ``dispatch(order_id, *, bot=None, notify=True, provider=None) -> str``
  * ``finalize_provider_order(order_id, provider_status, *, provider_payload=None,
    reason="", bot=None, notify=True) -> str``

خريطة الحالات الموحدة (T5.3 — الحرفي في كل مسارات الجزء 2):
  pending ← IN_PROGRESS · successful ← COMPLETED ·
  error/cancelled ← REFUNDED (مع استرجاع) ·
  مرفوض فوراً (400/402/404) ← REFUNDED (مع استرجاع).
  حالة FAILED لا تُستخدم آلياً لطلبات المزود — تُترك لأداة الأدمن اليدوية
  (الجزء 3).

إيقاف الإرسال الآلي (401/403): علم Redis بلا TTL معمَّل بالمزود [PHASE_11/MP1 —
ADR-0022] — لوحة الأدمن (الجزء 3) تعرضه وتزيله.
تعرضه وتزيله. عدّاد إعادة الإرسال (انهيار بين أ وب): بعد 5 محاولات فاشلة
يتوقف التنبيه الحرج — المفتاح والمسح هنا، الاستدعاء من المراقب (T7).
"""
from __future__ import annotations

import json
import logging
from decimal import Decimal  # [PHASE_10.P3 / F2-ب] عرض مبلغ الاسترجاع Decimal
from html import escape  # [PHASE_10.P3v2 / S3] تهريب HTML لقيم مصدرها المزود
from typing import Optional

from sqlalchemy import select

from database.manager import db_manager
from database.constants import OrderStatus
from database.models import Order, Product, User
from services.notification_service import notification_service
from services.providers import (
    ProviderAuthError,
    ProviderForbiddenError,
    ProviderGoneError,
    ProviderPermanentError,
    ProviderRateLimited,
    ProviderTransientError,
    get_provider,
)
from services.wallet_service import wallet_service
from utils.translations import get_text

logger = logging.getLogger(__name__)

# ── نتائج dispatch (تجميد للجزء 3) ──────────────────────────────────────────

OUTCOME_COMPLETED = "completed"          # سُلِّم — COMPLETED + delivery_data
OUTCOME_REFUNDED = "refunded"            # استُرجع — REFUNDED + محفظة + سحب عمولة
OUTCOME_PENDING = "pending"              # قيد التنفيذ عند المزود — المراقب يحسم
OUTCOME_TRANSIENT = "transient"          # مهلة/5xx — بقي IN_PROGRESS، إرسال آمن لاحقاً
OUTCOME_PAUSED = "paused"                # إيقاف آلي (401/403) — بقي IN_PROGRESS
OUTCOME_SKIPPED = "skipped"              # ليس طلب مزود / حالة نهائية مسبقاً
OUTCOME_REFUND_FAILED = "refund_failed"  # فشل الاسترجاع نفسه — بقي IN_PROGRESS + تنبيه

#: الحالات النهائية للرفض من جسم الرد (data.status) — كلاهما استرجاع موحد.
REFUSAL_STATUSES = ("error", "cancelled")

#: [PHASE_11/MP1 — ADR-0022] علم إيقاف الإرسال الآلي (401/403) معمَل
#: بالمزود — بلا TTL حتى يزيله الأدمن (الجزء 3): عطل مزود يوقف البيع
#: من ثنايته فقط. القديم العام يبقى مقروءاً لمزود aluu (رحلة مفتاح واحدة).
LEGACY_AUTO_DISPATCH_PAUSED_KEY = "aluu:auto_dispatch_paused"


def dispatch_paused_key(provider_id: str) -> str:
    """مفتاح علم الإيقاف — قالب ADR-0022: ``dispatch_paused:{provider_id}``."""
    return f"dispatch_paused:{provider_id}"

#: [PHASE_11/MP1 — ADR-0022] عدّاد إعادة إرسال الطلب — استثناء التسمية
#: الوحيد: مقيد بمعرف الطلب فيبقى عاماً (فريدية المعرف) بلا بادئة مزود.
#: القديم يُزرع في الجديد عند أول تسجيل بعد الترقيع (رحلة مفتاح واحدة).
DISPATCH_RETRY_PREFIX = "dispatch_retries:"
LEGACY_DISPATCH_RETRY_PREFIX = "aluu:dispatch_retries:"
MAX_DISPATCH_RETRIES = 5
DISPATCH_RETRY_TTL_SECONDS = 24 * 3600


def _shared_redis():
    """عميل Redis المشترك (نفس عرف watchdog) أو None — تدهور آمن بدونه."""
    try:
        from utils.lifecycle import _g_redis
        return _g_redis
    except Exception:
        return None


# ── علم إيقاف الإرسال الآلي ─────────────────────────────────────────────────

async def is_auto_dispatch_paused(provider_id: str, redis_client=None) -> bool:
    """هل الإرسال الآلي موقوف **لهذا المزود** حصراً؟ [PHASE_11/MP1 — ADR-0022]

    عطل مزود واحد لا يوقف بيع البقية: العلم معمَّل بالمزود، والقراءة تسقط
    للمفتاح القديم العام لمزود aluu حصراً (رحلة مفتاح واحدة — PH11-1.2:
    العلم دائم بلا TTL فلا يُحذف إلا برفعه أو بإيقاف جديد يحل محله).
    """
    redis = redis_client if redis_client is not None else _shared_redis()
    if redis is None:
        return False
    try:
        if await redis.exists(dispatch_paused_key(provider_id)):
            return True
        if provider_id == "aluu":
            return bool(await redis.exists(LEGACY_AUTO_DISPATCH_PAUSED_KEY))
        return False
    except Exception as exc:
        logger.warning(f"[{provider_id}-DISPATCH] قراءة علم الإيقاف فشلت (%s) — نفترض غير موقوف", exc)
        return False


async def pause_auto_dispatch(provider_id: str, reason: str,
                              redis_client=None) -> None:
    """إيقاف الإرسال الآلي **لمزود بعينه** [PHASE_11/MP1 — ADR-0022].

    الكتابة على المفتاح الجديد المعامَل بالمزود؛ لمزود aluu يُمحى القديم
    العام بعدها — تعويض موثق (PH11-1.2: لا حذف دائم بلا تعويض).
    """
    redis = redis_client if redis_client is not None else _shared_redis()
    if redis is None:
        logger.error(f"[{provider_id}-DISPATCH] لا Redis — تعذّر تسجيل إيقاف الإرسال الآلي!")
        return
    try:
        await redis.set(dispatch_paused_key(provider_id), reason or "paused")
        if provider_id == "aluu":
            await redis.delete(LEGACY_AUTO_DISPATCH_PAUSED_KEY)
    except Exception as exc:
        logger.error(f"[{provider_id}-DISPATCH] كتابة علم الإيقاف فشلت: %s", exc)


async def resume_auto_dispatch(provider_id: str, redis_client=None) -> None:
    """إزالة إيقاف الإرسال الآلي لمزوده — أداة الأدمن (عقد مجمّد معلَّم بالمزود).

    [PHASE_11/MP1] الرفع يمحو المسارين (الجديد + القديم العام) فلا يبقى
    علم يتيم تحت أي مسار.
    """
    redis = redis_client if redis_client is not None else _shared_redis()
    if redis is None:
        return
    try:
        await redis.delete(dispatch_paused_key(provider_id),
                           LEGACY_AUTO_DISPATCH_PAUSED_KEY)
    except Exception as exc:
        logger.warning(f"[{provider_id}-DISPATCH] حذف علم الإيقاف فشل: %s", exc)

async def register_dispatch_retry(order_id: int, redis_client=None) -> int:
    """INCR + TTL يوم — يعيد رقم المحاولة الحالية (1 = الأولى).

    [PHASE_11/MP1 — ADR-0022] العدّاد عام (مقيد بمعرف الطلب الفريد)؛ عند
    أول تسجيل بعد الترقيع يُزرع رصيد القديم في الجديد ثم يُمحى (رحلة مفتاح
    واحدة — INCR يحفظ TTL المفتاح الموجود فالإجراء لا يمدّد العدّاد).
    """
    redis = redis_client if redis_client is not None else _shared_redis()
    if redis is None:
        return 1  # بلا Redis: المراقب يعيد المحاولة كل دورة (سلوك الحد الأدنى)
    try:
        new_key = f"{DISPATCH_RETRY_PREFIX}{order_id}"
        legacy_key = f"{LEGACY_DISPATCH_RETRY_PREFIX}{order_id}"
        legacy = await redis.get(legacy_key)
        if legacy is not None and await redis.get(new_key) is None:
            try:
                seed = max(int(legacy), 0)
            except (TypeError, ValueError):
                seed = 0
            if seed:
                await redis.set(new_key, str(seed),
                                ex=DISPATCH_RETRY_TTL_SECONDS)
                await redis.delete(legacy_key)
        count = await redis.incr(new_key)
        if count == 1:
            await redis.expire(new_key, DISPATCH_RETRY_TTL_SECONDS)
        return int(count)
    except Exception as exc:
        logger.warning("[DISPATCH] عدّاد إعادة الإرسال فشل (%s) — نفترض 1", exc)
        return 1


async def reset_dispatch_retries(order_id: int, redis_client=None) -> None:
    """تصفير عدّاد إعادة الإرسال — يمحو المسارين (جديد + قديم) معاً."""
    redis = redis_client if redis_client is not None else _shared_redis()
    if redis is None:
        return
    try:
        await redis.delete(f"{DISPATCH_RETRY_PREFIX}{order_id}",
                           f"{LEGACY_DISPATCH_RETRY_PREFIX}{order_id}")
    except Exception as exc:
        logger.warning("[DISPATCH] تصفير عدّاد إعادة الإرسال فشل: %s", exc)


async def get_dispatch_retries(order_id: int, redis_client=None) -> int:
    """رقم المحاولة الحالية — القراءة من الجديد ثم القديم (رحلة مفتاح واحدة)."""
    redis = redis_client if redis_client is not None else _shared_redis()
    if redis is None:
        return 0
    try:
        value = await redis.get(f"{DISPATCH_RETRY_PREFIX}{order_id}")
        if value is None:
            value = await redis.get(f"{LEGACY_DISPATCH_RETRY_PREFIX}{order_id}")
        return int(value) if value is not None else 0
    except Exception:
        return 0

async def _alert_admin(message: str, alert_key: str) -> None:
    from services.notification_admin_alerts import _notify_admins_critical_failure
    try:
        await _notify_admins_critical_failure(message, alert_key=alert_key)
    except Exception as exc:  # pragma: no cover — التنبيه لا يكسر المسار أبداً
        logger.error("[DISPATCH] فشل تنبيه الأدمن (%s): %s", alert_key, exc)


def _provider_label(provider_code: str) -> str:
    """[PHASE_11/MP1 — ADR-0022] اسم عرض المزود للتنبيهات والإشعارات
    (``[{display_name}]``)؛ المزود غير المسجل يظهر بمعرفه الصريح."""
    provider = get_provider(provider_code)
    return provider.display_name if provider is not None else provider_code


def _panel_notifier_bot():
    """[PHASE_10.P3 / F2-ب] بوت الإشعارات الإدارية (Singleton الأدمن) —
    احتياط حين يستدعى الإنهاء بلا bot (كالمراقب في بعض الاختبارات)."""
    try:
        from services.admin_notifier import _get_admin_notifier_bot
        return _get_admin_notifier_bot()
    except Exception:  # pragma: no cover — حرس
        return None


# ── المرحلة ب: الإرسال خارج أي معاملة ──────────────────────────────────────

async def dispatch(
    order_id: int,
    *,
    bot=None,
    notify: bool = True,
    provider=None,
) -> str:
    """إرسال طلب مزود إلى المزود (المرحلة ب — خارج أي معاملة DB).

    الاستدعاء المباشر من معالج الشراء بعد نجاح execute_purchase مباشرة
    (بلا create_task)، ومن المراقب الدوري (T7) لإعادة إرسال المعطّلين.

    المخرجات: ثوابت OUTCOME_* أعلاه. الاستدعاء على طلب غير مزود أو حالة
    نهائية = OUTCOME_SKIPPED (idempotent).
    """
    # ── قراءة قصيرة (لا HTTP داخلها) ثم إغلاق الجلسة قبل أي نداء شبكة ──
    async with db_manager.get_session() as session:
        order = (await session.execute(
            select(Order).where(Order.id == order_id))).scalar_one_or_none()
        if order is None or not order.provider_code:
            return OUTCOME_SKIPPED
        if order.status != OrderStatus.IN_PROGRESS:
            # حُسم مسبقاً (COMPLETED/REFUNDED/...) — idempotent؛ 409 لاحق لن
            # يخصم مرتين لأن المرسَل دائماً نفس partner_order_id.
            return OUTCOME_SKIPPED
        partner_order_id = order.partner_order_id or f"ORD-{order.id}"
        provider_code = order.provider_code
        player_id = order.player_id or ""
        server_id = order.server_id or ""
        # [PHASE_10 / 1-1 — E-01] اسم اللاعب المُدخل في الرحلة: يُمرَّر
        # حرفياً لنداء الإنشاء (باقات requiresCharName ترفض بدونه برمز 400).
        charname = order.charname or ""
        product = (await session.execute(
            select(Product).where(Product.id == order.product_id)
        )).scalar_one_or_none() if order.product_id else None

    if await is_auto_dispatch_paused(provider_code):
        logger.warning(
            f"[{provider_code}-DISPATCH] الإرسال الآلي موقوف (401/403 سابقاً) — الطلب %s يبقى IN_PROGRESS",
            partner_order_id)
        return OUTCOME_PAUSED

    if provider is None:
        provider = get_provider(provider_code)
    if provider is None:
        logger.error(f"[{provider_code}-DISPATCH] المزود %s غير مسجل — الطلب %s يبقى IN_PROGRESS",
                     provider_code, partner_order_id)
        await _alert_admin(
            f"🔴 [{provider_code}] تعذّر إرسال {partner_order_id}: المزود '{provider_code}' غير مسجل في السجل — الطلبات تبقى قيد التنفيذ.",
            alert_key=f"{provider_code}:no_provider")
        return OUTCOME_TRANSIENT

    game_code = getattr(product, "external_game_code", None) if product else None
    denom = getattr(product, "external_denom", None) if product else None
    if not game_code or not denom:
        # بيانات منتج ناقصة — فشل دائم (كل إعادة إرسال ستفشل): استرجاع موحد.
        logger.error(f"[{provider_code}-DISPATCH] منتج الطلب %s بلا external codes — استرجاع", partner_order_id)
        return await finalize_provider_order(
            order_id, "error", reason="بيانات منتج المزود ناقصة (بلا game/denom)",
            bot=bot, notify=notify)

    # ── نداء HTTP الوحيد — لا جلسة DB مفتوحة هنا (CORE-020) ─────────────
    try:
        result = await provider.create_order(
            game_code=game_code, denom=denom,
            user_id=player_id, server_id=server_id,
            charname=charname,
            partner_order_id=partner_order_id,
        )
    except ProviderPermanentError as exc:
        # 400/402/404 — مرفوض فوراً: لا إعادة محاولة، مسار الاسترجاع (T8).
        logger.error(f"[{provider_code}-DISPATCH] رفض فوري (%s) للطلب %s: %s",
                     exc.status_code, partner_order_id, exc)
        return await finalize_provider_order(
            order_id, "error", reason=f"رفض فوري من المزود (HTTP {exc.status_code})",
            bot=bot, notify=notify)
    except (ProviderAuthError, ProviderForbiddenError) as exc:
        # 401/403 — حرج فوري: إيقاف الإرسال الآلي + تنبيه؛ الطلب يبقى IN_PROGRESS.
        logger.critical(f"[{provider_code}-DISPATCH] مصادقة/حظر (%s) — إيقاف الإرسال الآلي: %s",
                        exc.status_code, exc)
        await pause_auto_dispatch(provider_code, str(exc))
        await _alert_admin(
            f"🔴 [{provider.display_name}] خطأ مصادقة/حظر (HTTP {exc.status_code}) — أُوقف الإرسال الآلي مؤقتاً. "
            f"الطلبات تبقى قيد التنفيذ حتى الحسم. راجع المفاتيح/القائمة البيضاء. التفاصيل: {exc}",
            alert_key=f"{provider_code}:auth_forbidden")
        return OUTCOME_PAUSED
    except (ProviderTransientError, ProviderRateLimited, ProviderGoneError) as exc:
        # مهلة/5xx/429 — آمن إعادة المحاولة بنفس partner_orderid؛ لا استرجاع.
        logger.warning(f"[{provider_code}-DISPATCH] فشل مؤقت للطلب %s — يبقى IN_PROGRESS: %s",
                       partner_order_id, exc)
        return OUTCOME_TRANSIENT

    # الحالة من data.status حصراً (الخط الأحمر 6) — الخريطة الموحدة T5.3.
    status = result.status
    payload = result.raw if isinstance(result.raw, dict) else {}

    if status == "successful":
        await reset_dispatch_retries(order_id)
        return await finalize_provider_order(
            order_id, "successful", provider_payload=payload, bot=bot, notify=notify)
    if status == "pending":
        await reset_dispatch_retries(order_id)
        return await finalize_provider_order(
            order_id, "pending", provider_payload=payload, bot=bot, notify=notify)
    if status in REFUSAL_STATUSES:
        return await finalize_provider_order(
            order_id, status, provider_payload=payload,
            reason=f"المزود أعاد status={status}", bot=bot, notify=notify)
    # حالة مجهولة — لا تُبنى حالة من message أبداً؛ يبقى IN_PROGRESS للمراقب.
    logger.error(f"[{provider_code}-DISPATCH] حالة مزود غير معروفة '%s' للطلب %s — يبقى IN_PROGRESS",
                 status, partner_order_id)
    return OUTCOME_TRANSIENT


# ── الإنهاء الموحد: تسليم أو استرجاع (عقد الجزء 3 — webhook + الحسم اليدوي) ─

async def finalize_provider_order(
    order_id: int,
    provider_status: str,
    *,
    provider_payload: Optional[dict] = None,
    reason: str = "",
    bot=None,
    notify: bool = True,
) -> str:
    """الإنهاء الموحد لطلب مزود (تسليم/استرجاع/انتظار) في جلسة واحدة ذرية.

    provider_status: "successful" | "error" | "cancelled" | "pending".
    Idempotent بالتصميم: طلب خرج من IN_PROGRESS = OUTCOME_SKIPPED (لا استرجاع
    مزدوج ولا إشعار مزدوج). الاسترجاع (T8) في نفس الجلسة: REFUNDED + محفظة
    (log REFUND) + سحب عمولة الإحالة القائم (clawback VULN-2.10) + admin_notes.

    فشل الاسترجاع نفسه (DB error): يبقى IN_PROGRESS + تنبيه حرج + إعادة
    المحاولة في الدورة القادمة للمراقب (OUTCOME_REFUND_FAILED).
    """
    payload = provider_payload or {}
    reference = str(payload.get("reference") or payload.get("orderid") or "")
    provider_order_id = str(payload.get("provider_order_id") or reference)
    # [PHASE_11/MP1 — ADR-0022] مزود الطلب يُلقط أول قراءة؛ "unknown" حين
    # يفشل التحضير نفسه (تنبيه بنية تحتية لا بمزود معلوم) — المعرف هنا
    # ليستخدمه فحص الحالة المجهولة أعلى الدالة أيضاً.
    order_provider_code = "unknown"

    # حالة غير معروفة لا تُبنى منها نتيجة أبداً (الخط الأحمر 6 — الحالة من
    # data.status الحرفي حصراً): يبقى IN_PROGRESS للمراقب، ولا تسليم ولا استرجاع.
    if provider_status not in ("successful", "pending", *REFUSAL_STATUSES):
        logger.error(
            f"[{order_provider_code}-DISPATCH] حالة مزود غير معروفة '%s' للطلب %s — يبقى IN_PROGRESS",
            provider_status, order_id)
        return OUTCOME_TRANSIENT

    notify_job: Optional[dict] = None  # (user_id, lang, message) — خارج الجلسة
    # [PHASE_10.P3 / F2-ب — F-02] إشعار أدمن مقابل عند الاسترجاع — يعمل في
    # كل المسارات (شراء/مراقب/ويب هوك/لوحة)؛ علم notify يحكم إشعارات الزبون
    # حصراً (مسار الشراء يخاطب زبونه بنفسه فلذلك يمرر notify=False).
    admin_refund_notice: Optional[dict] = None
    try:
        async with db_manager.get_session() as session:
            order = (await session.execute(
                select(Order).where(Order.id == order_id).with_for_update()
            )).scalar_one_or_none()
            if order is None or order.status != OrderStatus.IN_PROGRESS:
                return OUTCOME_SKIPPED  # idempotent — حُسم مسبقاً

            # rollback يُبطل سمات ORM — نُلقط القيم المطلوبة بعد.rollback قبل أي
            # استخدام في مسارات الفشل (expire_on_commit=False يجعل ما بعد
            # commit آمناً، لكن rollback يُبطل دائماً).
            oid = order.id
            # [PHASE_11/MP1] مزود الطلب — تنبيهات النطاق والعرض أدناه.
            order_provider_code = order.provider_code or "unknown"

            user = (await session.execute(
                select(User).where(User.telegram_id == order.user_id)
            )).scalar_one_or_none()
            user_lang = (user.language if user else None) or "ar"
            product = (await session.execute(
                select(Product).where(Product.id == order.product_id)
            )).scalar_one_or_none() if order.product_id else None

            if provider_status == "pending":
                # ليس نهائية — حفظ المرجع فقط والانتظار (المراقب يحسم).
                if provider_order_id:
                    order.provider_order_id = provider_order_id
                await session.commit()
                return OUTCOME_PENDING

            if provider_status == "successful":
                order.status = OrderStatus.COMPLETED
                if provider_order_id:
                    order.provider_order_id = provider_order_id
                # [PHASE_10 / 1-3 — E-03] اللقب من رد المزود، ومع غيابه
                # (رد الحالة الدفعي/الويب هوك لا يحمل username أصلاً) يسقط
                # إلى اللقب الموثّق المحفوظ على الطلب وقت الفحص — فلا يصل
                # زبون إشعار إنجاز مبتور الاسم في أي مسار تشغيل.
                nickname = (payload.get("username") or payload.get("nickname")
                            or order.verified_nickname or "")
                order.delivery_data = json.dumps({
                    "reference": reference,
                    "provider_order_id": provider_order_id,
                    "amount": payload.get("amount"),
                    "nickname": nickname,
                    "voucher_codes": payload.get("voucher_codes"),
                    "game": payload.get("game"),
                    "denom": payload.get("denom"),
                    "message": payload.get("message"),
                }, ensure_ascii=False)
                await session.commit()
                # [PHASE_10.P3v2 / S3 — عائد الفحص S-03] اسم الباقة واللقب
                # مصدرهما كتالوج المزود المُزامَن/رده (مصدر خارجي) والإشعار
                # يُرسل عبر notify_user بـ parse_mode=HTML — التهريب إلزامي
                # وإلا: رابط قابل للنقر مزروع في محادثة الزبون أو فشل إرسال
                # كلي عند وسوم غير موازنة (نفس عيب مسار المعالج — أُصلح هنا
                # وفي purchase_handlers معاً).
                package = escape(str(product.name if product else "الباقة"))
                nickname = escape(str(nickname))
                if nickname:
                    message = get_text(
                        "purchase_provider_completed", user_lang,
                        package=package, nickname=str(nickname),
                        player_id=order.player_id or "", order_id=order.id)
                else:
                    message = get_text(
                        "purchase_provider_completed_no_nickname", user_lang,
                        package=package, player_id=order.player_id or "",
                        order_id=order.id)
                notify_job = {"user_id": order.user_id, "message": message}
                return OUTCOME_COMPLETED

            # error / cancelled ← مسار الاسترجاع الموحد (T8) — نفس الجلسة الذرية.
            refund_ok, refund_res = await wallet_service.update_balance(
                target_uid=order.user_id, delta_cents=+int(order.price_usd),
                log_type="REFUND",
                reason=f"استرجاع تلقائي - فشل تنفيذ المزود ORD-{order.id}",
                session=session)
            if not refund_ok:
                await session.rollback()
                logger.critical(
                    f"[{order_provider_code}-DISPATCH] فشل استرجاع رصيد الطلب %s (%s) — يبقى IN_PROGRESS",
                    oid, refund_res)
                await _alert_admin(
                    f"🔴 [{_provider_label(order_provider_code)}] فشل استرجاع الطلب ORD-{oid}: {refund_res} — "
                    f"يبقى قيد التنفيذ وتُعاد المحاولة في الدورة القادمة.",
                    alert_key=f"{order_provider_code}:refund_fail:{oid}")
                return OUTCOME_REFUND_FAILED

            # إعادة استخدام مسار سحب عمولة الإحالة القائم (VULN-2.10) — لا
            # مسار موازٍ؛ idempotent داخلياً (is_clawed_back).
            try:
                from services.referral_service import referral_service
                await referral_service.clawback_commission_on_order(
                    order.id, session=session)
            except Exception as claw_exc:
                # الاسترداد نفسه نجح — الـ clawback يُتابع يدوياً (نفس عرف
                # order_cancellation_service.reject_order).
                logger.error(
                    f"[{order_provider_code}-DISPATCH] فشل سحب عمولة الإحالة للطلب %s: %s",
                    order.id, claw_exc)

            order.status = OrderStatus.REFUNDED
            # [PHASE_10.P3 / F2-ب — F-02] علم منع تكرار إشعار الاسترجاع المقابل
            # (نص V1: admin_notes يبدأ بالمؤشر) — الحارس الجوهري هو idempotency
            # الحالة نفسها (الطلب خرج من IN_PROGRESS فأي استدعاء لاحق = SKIPPED)؛
            # المؤشر يوثّق أن الإشعار أُرسل ويحرس أي مسار مستقبلي يعيد الاستدعاء.
            notice_reason = (reason or f"فشل تنفيذ المزود (status={provider_status})")
            order.admin_notes = f"[REFUND_NOTIFIED] {notice_reason}"[:500]
            await session.commit()
            notify_job = {
                "user_id": order.user_id,
                "message": get_text(
                    "purchase_provider_refunded", user_lang, order_id=order.id),
            }
            # المبلغ عرضه Decimal حصراً (الخط الأحمر 5) — نفس عرف المال.
            admin_refund_notice = {
                "provider_label": _provider_label(order_provider_code),
                "partner_order_id": order.partner_order_id or f"ORD-{order.id}",
                "user_id": order.user_id,
                "amount_usd": Decimal(order.price_usd) / Decimal(100),
                "reason": notice_reason,
            }
            return OUTCOME_REFUNDED
    except Exception as exc:
        logger.critical(
            f"[{order_provider_code}-DISPATCH] خطأ DB أثناء إنهاء الطلب %s (%s) — يبقى IN_PROGRESS",
            order_id, exc, exc_info=True)
        await _alert_admin(
            f"🔴 [{_provider_label(order_provider_code)}] خطأ أثناء إنهاء الطلب ORD-{order_id}: {exc} — يبقى قيد "
            f"التنفيذ وتُعاد المحاولة في الدورة القادمة.",
            alert_key=f"{order_provider_code}:finalize_fail:{order_id}")
        return OUTCOME_REFUND_FAILED

    finally:
        # إشعار الزبون خارج الجلسة دائماً (لا تفاعل تيليجرام داخل معاملة).
        if notify_job is not None and notify and bot is not None:
            try:
                await notification_service.notify_user(
                    bot=bot, user_id=notify_job["user_id"],
                    message=notify_job["message"])
            except Exception as notify_exc:
                logger.warning(
                    f"[{order_provider_code}-DISPATCH] فشل إشعار زبون الطلب %s: %s", order_id, notify_exc)

        # [PHASE_10.P3 / F2-ب — F-02] الإشعار الإداري المقابل للاسترجاع:
        # كان مسار الاسترجاع الناجح (REFUNDED + محفظة + سحب عمولة) لا يخطر
        # الأدمن إطلاقاً — الأدمن يرى «طلبات ناجحة» بينما هي مسترجعة/فاشلة.
        # خارج الجلسة دائماً؛ البوت: المعطى أو Singleton الأدمن احتياطاً.
        # (لا «تلقائياً» في النص — الإنهاء يخدم المسار اليدوي أيضاً؛ السبب
        # المُمرَّر يحمل الحقيقة: فشل مزود / استرجاع يدوي من اللوحة.)
        if admin_refund_notice is not None:
            notice = admin_refund_notice
            notice_bot = bot if bot is not None else _panel_notifier_bot()
            if notice_bot is not None:
                notice_text = (
                    f"🔁 [{notice['provider_label']}] الطلب {notice['partner_order_id']} أُستُرجع "
                    f"({notice['reason']}) وأُعيد {notice['amount_usd']}$ "
                    f"لمحفظة الزبون ({notice['user_id']}).")
                try:
                    await notification_service.notify_admins(
                        notice_bot, notice_text)
                    await notification_service.log_to_channel(
                        notice_bot, notice_text)
                except Exception as notice_exc:
                    logger.error(
                        f"[{order_provider_code}-DISPATCH] فشل إشعار أدمن الاسترجاع للطلب %s: %s",
                        order_id, notice_exc)
            else:
                logger.error(
                    f"[{order_provider_code}-DISPATCH] تعذر إشعار أدمن استرجاع الطلب %s — لا بوت "
                    "متاح (المسار اليدوي من اللوحة يبقى مرئياً بسجل التدقيق).",
                    order_id)


__all__ = [
    "LEGACY_AUTO_DISPATCH_PAUSED_KEY",
    "dispatch_paused_key",
    "DISPATCH_RETRY_PREFIX",
    "LEGACY_DISPATCH_RETRY_PREFIX",
    "MAX_DISPATCH_RETRIES",
    "OUTCOME_COMPLETED",
    "OUTCOME_PAUSED",
    "OUTCOME_PENDING",
    "OUTCOME_REFUND_FAILED",
    "OUTCOME_REFUNDED",
    "OUTCOME_SKIPPED",
    "OUTCOME_TRANSIENT",
    "REFUSAL_STATUSES",
    "dispatch",
    "finalize_provider_order",
    "get_dispatch_retries",
    "is_auto_dispatch_paused",
    "pause_auto_dispatch",
    "register_dispatch_retry",
    "reset_dispatch_retries",
    "resume_auto_dispatch",
]
