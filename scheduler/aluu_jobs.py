"""
scheduler/aluu_jobs.py — مهام المزودين المجدولة [PHASE_9 / T9 + T7 · PHASE_11/MP3].

T9: ``provider_catalog_sync_task`` — مزامنة كتالوج المزودين اليومية (04:00،
الساعة الهادئة) — نفس دالة ``provider_catalog_service.sync_provider_catalog``
حرفياً (زر «زامن الآن» في لوحة الأدمن بالجزء 3 يستدعي الدالة نفسها).

T7: المراقب الدوري (إلزامي من اليوم الأول — إطلاق poller-only بلا webhook):
  * ``aluu_reconcile_task`` كل 60 ثانية: جلب IN_PROGRESS كله (الفهرس
    الجزئي 0005) بعمر > 30 ث ← توزيع حسب ``order.provider_code`` ثم لكل
    مزود: إعادة إرسال المعطّلين (بلا مرجع، عمر > 120 ث، عدّاد Redis وحد 5
    محاولات) + فحص الحالة دفعات 50 عبر check_status_batch فقط (الاستعلام
    المفرد وtrack مقيّدان 20 طلب/دقيقة — لا يُستخدمان إطلاقاً) + 410 Gone
    (مجموعة Redis لكل مزود بـ TTL 7 أيام واستثناء من الاستعلامات) + تعتيم
    الزمن (2 س تحذير / 24 س حرج). الحسم كله عبر دالة الإنهاء الموحدة
    ``finalize_provider_order`` (خريطة T5.3).
  * ``aluu_balance_monitor_task`` كل ساعة: رصيد محفظة كل مزود مقابل عتبته
    ``{pid}_low_balance_threshold_usd`` — تنبيه مكرَّس بـ dedup 6 ساعات
    (نفس عرف watchdog).

[PHASE_11/MP1 — ADR-0022] تنبيهات الوحدة كلها بنطاق المزود
(``{pid}:…``) وتحمل اسم العرض — قيم aluu مطابقة حرفياً للقيم القديمة.

[PHASE_11/MP3 — ADR-0022 §5] الحلقات الثلاث تعممت لكل مزود مسجل
(``for provider in get_all_providers()``) — الاستعلام بلا أي تصلب مزود:
يُجمَّع IN_PROGRESS كله ثم يُوزَّع حسب ``order.provider_code`` ودفعات
``check_status_batch`` تُجمَّع لكل مزود على حدة (يغلق MP-01). كل مزود
يعمل تحت قفل advisory مشتق خاص به (``provider_task_lock_key``) وعزله
الفشل لا يمنع دورة البقية (يغلق MP-10/N25 جزئياً — عتبة الرصيد لكل مزود).

الأنماط الملزمة (نمط البيت): ``max_instances=1, coalesce=True,
misfire_grace_time=300`` + ``with_advisory_lock`` لكل (مهمة، مزود).

مفاتيح advisory locks الموثقة (ADR-0022 §5): عائلة ALU القائمة
(``0xA1xx``) تبقى لمزود aluu حصراً (لا يُعيَّن أي منها لمزود آخر أبداً)،
وكل مزود آخر يأخذ مفتاحاً مشتقاً من العائلة العامة:
``provider_task_lock_key(slot, pid) = 0xB1000000 | (slot << 16) | fnv1a_16(pid)``
  * ``aluu`` (المحجوزة): مزامنة 0xA1C9 · مصالحة 0xA17E · رصيد 0xA1BA.
  * خانات المهام: 1 = مزامنة الكتالوج · 2 = دورة المصالحة · 3 = الرصيد.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from aiogram import Bot
from sqlalchemy import select

from scheduler.advisory_lock import with_advisory_lock

logger = logging.getLogger("scheduler")

# ── مفاتيح advisory locks — ثوابت مستقلة موثقة ─────────────────────────────
ALUU_CATALOG_SYNC_LOCK_KEY = 0xA1C9  # A1 = ALU، C9 = Catalog sync (T9)
ALUU_RECONCILE_LOCK_KEY = 0xA17E     # ReconcilE كل 60 ثانية (T7)
ALUU_BALANCE_LOCK_KEY = 0xA1BA       # Balance Alert كل ساعة (T7)

# ── [PHASE_11/MP3 — ADR-0022 §5] مفاتيح advisory المشتقة لكل مزود ───────────
#: خانات المهام الثلاث (ADR-0022: 1=مزامنة · 2=مصالحة · 3=رصيد).
TASK_SLOT_CATALOG_SYNC = 1
TASK_SLOT_RECONCILE = 2
TASK_SLOT_BALANCE = 3

#: عائلة ALU القائمة (0xA1xx) تبقى لمزود aluu حصراً (ADR-0022 §5): لا
#: يُعيَّن أي منها لمزود آخر أبداً، وaluu نفسه يستهلكها كما هي — صفر هجرة
#: مع المزود الوحيد (الخط الأحمر PH11-1.1) والاستبعاد المتبادل مع زر
#: «زامن الآن» (AD-1) محفوظ حرفياً.
_ALUU_LEGACY_TASK_LOCK_KEYS = {
    TASK_SLOT_CATALOG_SYNC: ALUU_CATALOG_SYNC_LOCK_KEY,
    TASK_SLOT_RECONCILE: ALUU_RECONCILE_LOCK_KEY,
    TASK_SLOT_BALANCE: ALUU_BALANCE_LOCK_KEY,
}

#: المزود الافتراضي للمستدعين القدامى (توافق خلفي — بلا تصلب جديد).
DEFAULT_PROVIDER_ID = "aluu"


def fnv1a_16(s: str) -> int:
    """تجزئة FNV-1a للسلسلة مقنّعة إلى 16 بت (ADR-0022 §5)."""
    h = 0x811C9DC5
    for byte in s.encode("utf-8"):
        h ^= byte
        h = (h * 0x01000193) & 0xFFFFFFFF
    return h & 0xFFFF


def provider_task_lock_key(task_slot: int, provider_id: str) -> int:
    """مفتاح advisory لمهمة مزود (ADR-0022 §5).

    الصيغة العامة: ``0xB1000000 | (task_slot << 16) | fnv1a_16(pid)`` —
    النطاق الناتج (≥ 0xB1000000) بعيد عن العائلات القائمة (watchdog
    0x0DBA · ALU 0xA1xx). لمزود aluu حصراً تُعاد قيم عائلته المحجوزة
    القائمة (حرفية السلوك مع المزود الوحيد).
    """
    if provider_id == "aluu":
        legacy = _ALUU_LEGACY_TASK_LOCK_KEYS.get(task_slot)
        if legacy is not None:
            return legacy
    return 0xB100_0000 | (task_slot << 16) | fnv1a_16(provider_id)

# ── ثوابت دورة المصالحة (من الخطة T7 حرفياً) ────────────────────────────────
#: عمر أدنى لدخول دورة المصالحة (لا تلمس طلبات في منتصف الإرسال المباشر).
RECONCILE_MIN_AGE_SECONDS = 30
#: عمر إعادة إرسال المعطّلين (انهيار بين أ وب).
RESEND_AGE_SECONDS = 120
#: حد المحاولات الفاشلة لإعادة الإرسال قبل التوقف والتنبيه الحرج.
MAX_RESEND_ATTEMPTS = 5
#: دفعة status/batch القصوى (المواصفة §2.5).
STATUS_CHUNK_SIZE = 50
#: تعتيم الزمن: تحذير ثم حرج.
STUCK_WARN_SECONDS = 2 * 3600
STUCK_CRITICAL_SECONDS = 24 * 3600
#: [PHASE_10.P3 / F2-د — F-08] العين الأولى على المعلق: بين 10 دقائق
#: وSTUCK_WARN بلا تسوية — كانت الفجوة t=0→2h عمياء تماماً للأدمن.
PENDING_EARLY_SECONDS = 10 * 60
#: dedup تنبيه المعلق المبكر — ساعة لكل طلب.
PENDING_EARLY_TTL_SECONDS = 3600
#: dedup تنبيهات البطء/الرصيد (نفس عرف watchdog — 6 ساعات).
ALERT_DEDUP_SECONDS = 6 * 3600

# ── مفاتيح Redis [PHASE_11/MP3 — ADR-0022: بنطاق المزود] ────────────────────
#: مجموعة معرفات 410 Gone — تُستثنى من استعلامات الحالة (TTL 7 أيام لكل
#: إضافة). القيمة القديمة العامة بقيت لمزود aluu حرفياً (توافق خلفي).
GONE_IDS_KEY = "aluu:gone_ids"
GONE_TTL_SECONDS = 7 * 24 * 3600
#: dedup تنبيه تعتيم الزمن لكل طلب (بادئة لكل مزود).
STUCK_ALERT_PREFIX = "aluu:stuck_alert:"
#: dedup تنبيه الرصيد المنخفض (لكل مزود).
BALANCE_ALERT_KEY = "aluu:balance_alert"


def gone_ids_key(provider_id: str = DEFAULT_PROVIDER_ID) -> str:
    """مفتاح مجموعة 410 للمزود — ``{pid}:gone_ids`` (قالب بيانات الكاش
    ADR-0022). قيمة aluu مطابقة حرفياً للمفتاح القديم GONE_IDS_KEY."""
    return f"{provider_id}:gone_ids"


def balance_alert_key(provider_id: str = DEFAULT_PROVIDER_ID) -> str:
    """مفتاح dedup تنبيه الرصيد — ``{pid}:balance_alert`` (قالب alert_key
    ADR-0022). قيمة aluu مطابقة حرفياً للقديم BALANCE_ALERT_KEY."""
    return f"{provider_id}:balance_alert"


def low_balance_settings_key(provider_id: str) -> str:
    """مفتاح KV لعتبة رصيد المزود — ``{pid}_low_balance_threshold_usd``
    (قالب إعدادات ADR-0022). قيمة aluu مطابقة حرفياً للمفتاح القائم
    SETTINGS_KEY_ALUU_LOW_BALANCE_THRESHOLD_USD."""
    return f"{provider_id}_low_balance_threshold_usd"


def _shared_redis():
    """عميل Redis المشترك (نفس عرف watchdog) أو None — تدهور آمن بدونه."""
    try:
        from utils.lifecycle import _g_redis
        return _g_redis
    except Exception:
        return None


async def _alert_admin(message: str, alert_key: str) -> None:
    from services.notification_admin_alerts import _notify_admins_critical_failure
    try:
        await _notify_admins_critical_failure(message, alert_key=alert_key)
    except Exception as exc:  # pragma: no cover — التنبيه لا يكسر الدورة
        logger.error("[ALU-MONITOR] فشل تنبيه الأدمن (%s): %s", alert_key, exc)


def _age_seconds(created_at: datetime, now: datetime) -> float:
    """عمر الطلب بالثواني — SQLite يعيد datetimes ساذجة (بلا tzinfo) فنوحّدها
    إلى UTC قبل الطرح (PostgreSQL يعيد واعية — التطبيع آمن للحالتين)."""
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    return (now - created_at).total_seconds()


async def _set_dedup(key: str, ttl: int = ALERT_DEDUP_SECONDS) -> bool:
    """True إذا كان الإدخال جديداً (يُنبَّه)، False إذا مكرَّراً داخل النافذة."""
    redis = _shared_redis()
    if redis is None:
        return True  # بلا Redis: التنبيه يمر (حدّه المعدِّل الداخلي للقناة)
    try:
        was_set = await redis.set(key, "1", ex=int(ttl), nx=True)
        return bool(was_set)
    except Exception as exc:
        logger.warning("[ALU-MONITOR] dedup set(%s) فشل (%s) — يمر التنبيه", key, exc)
        return True


# ── مجموعة 410 Gone [MP3: بنطاق المزود] ────────────────────────────────────

async def mark_gone_id(partner_order_id: str, provider=None) -> None:
    """إضافة معرف إلى مجموعة gone الخاصة بمزوده (TTL 7 أيام) + تنبيه أدمن.

    [PHASE_11/MP1→MP3 — ADR-0022] المجموعة والتنبيه بنطاق المزود:
    ``{pid}:gone_ids`` و``{pid}:gone:{id}`` — قيم aluu مطابقة حرفياً
    للقيم القديمة (صفر هجرة). ``provider`` اختياري (الدورة تمرره)؛
    غيابه يقيّم إلى aluu (توافق خلفي للمستدعين القدامى).
    """
    if provider is not None:
        pid = provider.provider_id
        label = provider.display_name
    else:
        pid = DEFAULT_PROVIDER_ID
        from services.provider_dispatch_service import _provider_label
        label = _provider_label(DEFAULT_PROVIDER_ID)
    redis = _shared_redis()
    if redis is not None:
        try:
            key = gone_ids_key(pid)
            await redis.sadd(key, partner_order_id)
            await redis.expire(key, GONE_TTL_SECONDS)
        except Exception as exc:
            logger.warning("[ALU-MONITOR] تسجيل gone(%s) فشل: %s", partner_order_id, exc)
    await _alert_admin(
        f"🔴 [{label}] المعرف {partner_order_id} أصبح 410 Gone (غير قابل للاستعلام "
        f"نهائياً) — أُوقف استعلامه وأُضيف لقائمة الاستثناء 7 أيام. الحسم "
        f"اليدوي من لوحة الأدمن.",
        alert_key=f"{pid}:gone:{partner_order_id}")


async def get_gone_ids(provider_id: str = DEFAULT_PROVIDER_ID) -> set[str]:
    """مجموعة gone الخاصة بمزود — الافتراضي aluu (توافق خلفي للمستدعين)."""
    redis = _shared_redis()
    if redis is None:
        return set()
    try:
        members = await redis.smembers(gone_ids_key(provider_id))
        return {m.decode() if isinstance(m, bytes) else str(m) for m in members}
    except Exception:
        return set()


# ═════════════════════════════════════════════════════════════════════════════
# T9 — مزامنة الكتالوج اليومية [MP3: حلقة لكل مزود]
# ═════════════════════════════════════════════════════════════════════════════

async def provider_catalog_sync_task(bot: Bot) -> None:
    """مهمة يومية (04:00): مزامنة كتالوج كل مزود مسجل.

    الـ bot يُمرَّر للاتساق مع توقيع باقي cron jobs لكن الدالة لا تستخدمه —
    المزامنة تعمل على المزود + DB فقط. [PHASE_11/MP3] حلقة على
    ``get_all_providers()``: كل مزود بمفتاحه المشتق الخاص (aluu بعائلته
    المحجوزة 0xA1C9 = نفس مفتاح زر «زامن الآن» — الاستبعاد المتبادل AD-1
    محفوظ). انشغال/فشل مزود لا يمنع مزامنة البقية.
    """
    from services.providers import get_all_providers
    from services.provider_catalog_service import sync_provider_catalog

    for provider in get_all_providers().values():
        pid = provider.provider_id

        async def _run(p=provider, p_pid=pid) -> None:
            summary = await sync_provider_catalog(p)
            if summary.get("ok"):
                logger.info(
                    "[%s-SYNC] المزامنة اليومية: games=%s products=%s hidden=%s errors=%s",
                    p_pid, summary.get("games_synced"), summary.get("products_upserted"),
                    summary.get("products_hidden"), summary.get("errors"),
                )
            else:
                logger.error("[%s-SYNC] فشلت المزامنة اليومية: %s",
                             p_pid, summary.get("errors"))

        try:
            await with_advisory_lock(
                provider_task_lock_key(TASK_SLOT_CATALOG_SYNC, pid), _run)
        except Exception as exc:
            # عزل المزود: فشل مزامنته لا يمنع بقية المزودين (على PostgreSQL
            # with_advisory_lock تبتلع الاستثناء وتعيد None أصلاً؛ هذا الحرس
            # يغطي مسار no-op على SQLite والاختبارات).
            logger.error("[CATALOG-SYNC] فشلت مزامنة مزود %s: %s", pid, exc)


# ═════════════════════════════════════════════════════════════════════════════
# T7 — المهمة 1: المصالحة كل 60 ثانية [MP3: تجميع ثم توزيع حسب المزود]
# ═════════════════════════════════════════════════════════════════════════════

async def aluu_reconcile_task(bot: Bot) -> None:
    """دورة المصالحة كل 60 ثانية — أقفال لكل مزود داخل الدورة (MP3)."""
    await _run_reconcile_cycle(bot)


async def _run_reconcile_cycle(bot: Bot, provider=None) -> None:
    """[MP3] دورة المصالحة: تجميع IN_PROGRESS كله ثم توزيع حسب المزود.

    نص الأمر (PH11-2/MP3): الاستعلام بلا ``provider_code == "aluu"`` —
    يُجمَّع كل المعلق ثم يُوزَّع حسب ``order.provider_code``، ودفعات
    ``check_status_batch`` تُجمَّع لكل مزود على حدة (يغلق MP-01). كل مزود
    يعمل تحت قفل advisory المشتق الخاص به — عطل مزود أو انشغال قفله لا
    يمنع دورة البقية.

    ``provider`` حقن صريح للاختبارات (دورة ذلك المزود وحده)؛ الإنتاج يأخذ
    كل المزودين المسجلين من السجل. فشل أي عنصر لا يكسر بقية الدورة (كل
    كتلة معزولة).
    """
    from database.manager import db_manager
    from database.constants import OrderStatus
    from database.models import Order

    now = datetime.now(timezone.utc)
    min_age = now - timedelta(seconds=RECONCILE_MIN_AGE_SECONDS)

    # ── الجمع: كل IN_PROGRESS (بلا تصلب مزود) ثم التوزيع في الذاكرة حسب
    # provider_code. نُلقط كل شيء دفعة واحدة (الجلسة تُغلق قبل أي نداء
    # مزود — CORE-020). الطلبات اليدوية (provider_code NULL) خارج الدورة.
    async with db_manager.get_session() as session:
        orders = (await session.execute(
            select(Order).where(
                Order.status == OrderStatus.IN_PROGRESS,
                Order.provider_code.isnot(None),
                Order.created_at <= min_age,
            ).order_by(Order.created_at)
        )).scalars().all()
        snapshots_by_pid: dict[str, list[dict]] = {}
        for o in orders:
            pid = o.provider_code or ""
            if not pid:
                continue
            snapshots_by_pid.setdefault(pid, []).append({
                "id": o.id,
                "partner_order_id": o.partner_order_id,
                "provider_order_id": o.provider_order_id,
                "created_at": o.created_at,
            })

    if not snapshots_by_pid:
        return

    if provider is not None:
        providers = [provider]
    else:
        from services.providers import get_all_providers
        providers = list(get_all_providers().values())

    for prov in providers:
        pid = prov.provider_id
        snaps = snapshots_by_pid.get(pid)
        if not snaps:
            continue
        try:
            # القفل لكل مزود على حدة: نسخة بوت أخرى تعالج مزوداً آخر الآن
            # دون تنافس (نتيجة None = القفل مشغول — تلك النسخة تكمله).
            await with_advisory_lock(
                provider_task_lock_key(TASK_SLOT_RECONCILE, pid),
                _reconcile_provider_orders, bot, prov, snaps, now)
        except Exception as exc:
            logger.error(
                "[PROVIDER-MONITOR] فشلت دورة المصالحة لمزود %s: %s — تُكمل "
                "بقية المزودين", pid, exc)

    unknown = set(snapshots_by_pid) - {p.provider_id for p in providers}
    if unknown:
        logger.warning(
            "[PROVIDER-MONITOR] طلبات IN_PROGRESS لمزودين غير مسجلين في "
            "السجل (لا معالجة): %s", ", ".join(sorted(unknown)))


async def _reconcile_provider_orders(
        bot: Bot, provider, snapshots: list[dict], now: datetime) -> None:
    """جسم دورة مصالحة مزود واحد: إعادة إرسال + فحص الدفعات + 410 + تعتيم.

    [MP3] كل مفاتيح Redis والتنبيهات بنطاق ``provider.provider_id`` — قيم
    aluu مطابقة حرفياً للقيم القديمة (صفر هجرة). فشل أي عنصر لا يكسر بقية
    الدورة (كل كتلة معزولة).
    """
    from services.provider_dispatch_service import (
        MAX_DISPATCH_RETRIES,
        OUTCOME_COMPLETED,
        OUTCOME_PENDING,
        OUTCOME_REFUND_FAILED,
        OUTCOME_TRANSIENT,
        dispatch,
        finalize_provider_order,
        get_dispatch_retries,
        register_dispatch_retry,
        reset_dispatch_retries,
    )

    pid = provider.provider_id
    gone = await get_gone_ids(pid)

    # ── 1) إعادة إرسال المعطّلين (انهيار بين أ وب): بلا مرجع وعمره > 120 ث ──
    for snap in snapshots:
        if snap["provider_order_id"]:
            continue  # مُرسَل — مسار فحص الحالة أدناه
        partner_id = snap["partner_order_id"]
        if not partner_id:
            logger.error("[ALU-MONITOR] طلب %s IN_PROGRESS بلا partner_order_id!", snap["id"])
            continue
        age = _age_seconds(snap["created_at"], now)
        if age < RESEND_AGE_SECONDS:
            continue
        if await get_dispatch_retries(snap["id"]) >= MAX_RESEND_ATTEMPTS:
            continue  # توقف إعادة الإرسال — التنبيه الحرج أُرسل عند المحاولة الخامسة
        outcome = await dispatch(snap["id"], bot=bot, provider=provider)
        if outcome in (OUTCOME_COMPLETED, OUTCOME_PENDING):
            await reset_dispatch_retries(snap["id"])
        elif outcome in (OUTCOME_TRANSIENT, OUTCOME_REFUND_FAILED):
            # محاولة فاشلة (مهلة/5xx أو فشل الإنهاء) — عدّاد بحد 5 ثم توقف.
            attempts = await register_dispatch_retry(snap["id"])
            if attempts >= MAX_DISPATCH_RETRIES:
                await _alert_admin(
                    f"🔴 [{provider.display_name}] فشل إرسال الطلب {partner_id} بعد {MAX_RESEND_ATTEMPTS} محاولات — "
                    f"توقفت إعادة الإرسال. الطلب يبقى قيد التنفيذ حتى الحسم اليدوي "
                    f"(لوحة الأدمن).",
                    alert_key=f"{pid}:resend_exhausted:{snap['id']}")

    # ── 2) فحص الحالة دفعات (المُرسَلون فقط) — الاستعلام المفرد محظور ─────────
    queryable = [
        s for s in snapshots
        if s["provider_order_id"] and s["partner_order_id"]
        and s["partner_order_id"] not in gone
    ]
    for start in range(0, len(queryable), STATUS_CHUNK_SIZE):
        chunk = queryable[start:start + STATUS_CHUNK_SIZE]
        ids = [s["partner_order_id"] for s in chunk]
        try:
            results = await _query_status_chunk(provider, ids)
        except Exception as exc:
            logger.error("[ALU-MONITOR] فشل فحص الدفعة: %s", exc)
            continue
        for snap in chunk:
            entry = results.get(snap["partner_order_id"])
            if not isinstance(entry, dict):
                continue  # المزود لا يعرفه (None) — لا استنتاج
            status = entry.get("status")
            if not isinstance(status, str) or not status:
                continue  # الحالة من الحقل الحرفي حصراً — لا تُبنى من غيره
            if status == "pending":
                continue  # ليست نهائية — انتظر
            await finalize_provider_order(
                snap["id"], status, provider_payload=entry, bot=bot)

    # ── 3) تعتيم الزمن: 2 س تحذير / 24 س حرج (dedup لكل طلب) ────────────────
    for snap in snapshots:
        partner_id = snap["partner_order_id"] or f"ORD-{snap['id']}"
        age = _age_seconds(snap["created_at"], now)
        if age >= STUCK_CRITICAL_SECONDS:
            if await _set_dedup(f"{pid}:stuck_alert:{snap['id']}:critical"):
                await _alert_admin(
                    f"🔴 [{provider.display_name}] الطلب {partner_id} قيد التنفيذ منذ أكثر من 24 ساعة — "
                    f"حرج. يُنصح بالحسم اليدوي من لوحة الأدمن (إنهاء أو استرجاع).",
                    alert_key=f"{pid}:stuck_critical:{snap['id']}")
        elif age >= STUCK_WARN_SECONDS:
            if await _set_dedup(f"{pid}:stuck_alert:{snap['id']}:warn"):
                await _alert_admin(
                    f"🟡 [{provider.display_name}] الطلب {partner_id} قيد التنفيذ منذ أكثر من ساعتين — "
                    f"يُتابع آلياً؛ راجعه إن تكرر.",
                    alert_key=f"{pid}:stuck_warn:{snap['id']}")
        elif age >= PENDING_EARLY_SECONDS:
            # [PHASE_10.P3 / F2-د — F-08] عين مبكرة: أول ساعة عمياء كانت تؤخر
            # اكتشاف أعطال إرسال لا تصل حد المحاولات الخمس. تنبيه واحد لكل
            # طلب داخل نافذة ساعة (لا يلمس STUCK_WARN/CRITICAL القائمة).
            if await _set_dedup(
                    f"{pid}:pending_early:{snap['id']}",
                    ttl=PENDING_EARLY_TTL_SECONDS):
                await _alert_admin(
                    f"⏳ [{provider.display_name}] الطلب {partner_id} مكتوم منذ {int(age // 60)} دقيقة — "
                    f"يتابع آلياً.",
                    alert_key=f"{pid}:pending_early:{snap['id']}")


async def _query_status_chunk(provider, ids: list[str]) -> dict[str, dict | None]:
    """فحص دفعة مع عزل 410: عند 410 ننصّف الدفعة حتى المعرف المذنب ونضيفه
    لمجموعة gone (المصادر لا تُخبر أي معرف أتى بالـ 410 من دفعة جماعية).
    البحث الثنائي نادر (أحداث 410 استثنائية) ويبقى داخل status/batch حصراً
    — الاستعلام المفرد وtrack مقيّدان 20 طلب/دقيقة ولا يُستخدمان أبداً."""
    from services.providers import ProviderGoneError

    try:
        return await provider.check_status_batch(ids)
    except ProviderGoneError:
        if len(ids) == 1:
            await mark_gone_id(ids[0], provider)
            return {}
        mid = len(ids) // 2
        left = await _query_status_chunk(provider, ids[:mid])
        right = await _query_status_chunk(provider, ids[mid:])
        merged = dict(left)
        merged.update(right)
        return merged


# ═════════════════════════════════════════════════════════════════════════════
# T7 — المهمة 2: مراقب الرصيد كل ساعة [MP3: حلقة لكل مزود]
# ═════════════════════════════════════════════════════════════════════════════

async def aluu_balance_monitor_task(bot: Bot) -> None:
    """مراقب رصيد محفظة كل مزود كل ساعة — أقفال لكل مزود (MP3)."""
    await _run_balance_check(bot)


async def _run_balance_check(bot: Bot, provider=None) -> None:
    """[MP3] حلقة لكل مزود: كل مزود بعتبته ``{pid}_low_balance_threshold_usd``
    (يغلق MP-10/N25) وتنبيه مكرَّس بمفتاحه ``{pid}:balance_alert``.

    ``provider`` حقن صريح للاختبارات (ذلك المزود وحده). فشل مزود لا يمنع
    فحص البقية.
    """
    if provider is not None:
        providers = [provider]
    else:
        from services.providers import get_all_providers
        providers = list(get_all_providers().values())

    for prov in providers:
        try:
            await with_advisory_lock(
                provider_task_lock_key(TASK_SLOT_BALANCE, prov.provider_id),
                _balance_check_provider, bot, prov)
        except Exception as exc:
            logger.error(
                "[PROVIDER-MONITOR] فشل مراقب رصيد مزود %s: %s — تُكمل بقية "
                "المزودين", prov.provider_id, exc)


async def _balance_check_provider(bot: Bot, provider) -> None:
    """رصيد مزود واحد مقابل عتبته ← تنبيه مكرَّس (dedup 6 س) يحمل الرصيد
    وعتبة إعادة الشحن. فشل الجلب يُسجَّل فقط (الدورة القادمة)."""
    from services.settings_service import settings_service

    pid = provider.provider_id
    try:
        balance = await provider.get_balance()
    except Exception as exc:
        logger.warning("[ALU-MONITOR] تعذر جلب رصيد محفظة المزود %s: %s", pid, exc)
        return

    raw_threshold = await settings_service.get_setting(
        low_balance_settings_key(pid), "5")
    try:
        threshold = Decimal(str(raw_threshold))
    except (InvalidOperation, ValueError):
        threshold = Decimal("5")

    if balance < threshold:
        if await _set_dedup(balance_alert_key(pid)):
            await _alert_admin(
                f"🟡 [{provider.display_name}] رصيد محفظة المزود منخفض: {balance}$ — أقل من عتبة "
                f"إعادة الشحن ({threshold}$). يرجى شحن المحفظة (USDT BEP20) "
                f"لتجنب فشل الطلبات (402).",
                alert_key=f"{pid}:low_balance")


__all__ = [
    # مفاتيح advisory locks (عائلة aluu المحجوزة)
    "ALUU_CATALOG_SYNC_LOCK_KEY",
    "ALUU_RECONCILE_LOCK_KEY",
    "ALUU_BALANCE_LOCK_KEY",
    # مفاتيح advisory المشتقة [MP3 — ADR-0022 §5]
    "TASK_SLOT_CATALOG_SYNC",
    "TASK_SLOT_RECONCILE",
    "TASK_SLOT_BALANCE",
    "fnv1a_16",
    "provider_task_lock_key",
    # ثوابت الدورة
    "RECONCILE_MIN_AGE_SECONDS",
    "RESEND_AGE_SECONDS",
    "MAX_RESEND_ATTEMPTS",
    "STATUS_CHUNK_SIZE",
    "STUCK_WARN_SECONDS",
    "STUCK_CRITICAL_SECONDS",
    "PENDING_EARLY_SECONDS",
    "PENDING_EARLY_TTL_SECONDS",
    "GONE_IDS_KEY",
    "GONE_TTL_SECONDS",
    # بناة مفاتيح Redis بنطاق المزود [MP3]
    "gone_ids_key",
    "balance_alert_key",
    "low_balance_settings_key",
    "DEFAULT_PROVIDER_ID",
    # T9
    "provider_catalog_sync_task",
    # T7
    "aluu_reconcile_task",
    "aluu_balance_monitor_task",
    "get_gone_ids",
    "mark_gone_id",
]
