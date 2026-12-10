"""services/recharge_service.py — تنفيذ منتج شحن الرصيد الهاتفي
[PLAN_TSA v2.0 / PHASE_18 — 18-ط / R-2 / E13] · [V18 / PHASE_6 / D-10 ·
D-11 · D-12 · D-20 · D-22].

``execute_recharge(user, to_gsm, cents, category, idempotency_key)`` →
``provider.mobile_recharge`` (الواجهة المحايدة — amount هو **الكامل المخصوم
شاملاً الضريبة والعمولة** عقد المواصفة §3.3/§4.7) → نجاح: إشعار rech_success
++ صف recharge_requests(COMPLETED, ref) → فشل معلوم: استرداد فوري E4 ·
حالة مجهولة: PROCESSING ولا استرداد تلقائي (D-12).

[V18/PHASE_6]:
  * **idempotency_key (D-11):** يُولَّد UUID v4 ويُخزَّن في الصف **قبل** نداء
    الشحن (PENDING) ويُعاد إرساله حرفياً عند أي إعادة تحقق (إعادة التحقق
    الإدارية تستدعي ``recheck_recharge`` بنفس المفتاح من الصف — لا يُولَّد
    مفتاح جديد لمحاولة تحقق لنفس الصف أبداً).
  * **جاهزية PIN (D-20):** is_transfer_pin_available للمزوّد النشط — بلا
    PIN لا تبدأ الرحلة أصلاً (fail-closed كالعرف القائم في _resolve_pin).

[V18/PHASE_6 — التقسيم احتراماً لحد الـ500 سطر] منطق الفئات (الكاش
والهامش — D-10/D-22) في ``services/recharge_categories.py`` · طابور الشحن
والحسم اليدوي (D-11/D-12) في ``services/recharge_queue.py`` — وهذا الملف
واجهة تجمعهما مع نواة التنفيذ (إعادة التصدير بنمط ADR-0003: لا يكسر
مستورداً قائماً ولا اختباراً).

[V18/PHASE_5] الجدول recharge_requests (0017) · أفعال التدقيق RECH_*.
"""
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from services.settings_service import settings_service

# ── واجهة إعادة التصدير (ADR-0003 — المستوردون القائمون لا يتغيرون) ─────────
# الفئات: الكاش والهامش (recharge_categories.py)
from services.recharge_categories import (  # noqa: F401
    CATEGORIES_TTL_HOURS,
    DEFAULT_MARGIN_PCT,
    KV_CATEGORIES_FETCHED_AT,
    KV_CATEGORIES_JSON,
    KV_MARGIN_PCT,
    CategoryView,
    _apply_margin,
    fetch_recharge_categories,
    get_cached_categories,
    get_recharge_margin_pct,
)
# الطابور الإداري والحسم اليدوي (recharge_queue.py)
from services.recharge_queue import (  # noqa: F401
    OPEN_STATUSES,
    RESOLVE_COMPLETED,
    RESOLVE_REFUND,
    count_open_recharge_requests,
    get_recharge_request,
    list_open_recharge_requests,
    resolve_recharge_manually,
)

logger = logging.getLogger(__name__)

# نتائج الخدمة (تبقى أسماء V16 — مستهلكوها القائمون لم يتغيروا)
OUTCOME_COMPLETED = "COMPLETED"
OUTCOME_FAILED = "FAILED"
OUTCOME_PROCESSING = "PROCESSING"
OUTCOME_NOT_ENABLED = "NOT_ENABLED"


@dataclass
class RechargeResult:
    outcome: str                      # COMPLETED | FAILED | PROCESSING | NOT_ENABLED
    bill_code: Optional[str] = None
    recharge_amount: Optional[Decimal] = None
    tax: Optional[Decimal] = None
    fee: Optional[Decimal] = None
    detail: Optional[str] = None
    recharge_id: Optional[int] = None  # صف recharge_requests (طابور الحسم)


async def is_recharge_enabled() -> bool:
    """تفعيل خدمة الشحن (افتراضي false — كل الأعلام تُقرأ false افتراضياً)."""
    val = await settings_service.get_setting("recharge_enabled", "false")
    return str(val).strip().lower() in ("true", "1", "yes")


async def is_transfer_pin_available() -> bool:
    """[D-20] جاهزية PIN للمزوّد النشط: KV payment_transfer_pin_{provider}
    (Fernet) بسقوط توافقي للقديم tsa_transfer_pin_enc على TSA — بلا PIN لا
    تبدأ رحلة الشحن أصلاً (fail-closed: «الخدمة غير مهيأة» لا بيعاً أعمى)."""
    from services.payments import get_payment_provider
    try:
        provider = await get_payment_provider()
    except (RuntimeError, ValueError):
        return False
    name = provider.name
    # القراءة التوافقية: الجديد أولاً ثم القديم (D-19 — بلا هجرة إلزامية)
    for key in (f"payment_transfer_pin_{name}",
                "tsa_transfer_pin_enc" if name == "tsa" else None):
        if not key:
            continue
        try:
            enc = await settings_service.get_setting(key)
            if enc and str(enc).strip():
                from utils.security import DecryptionError, decrypt_value
                try:
                    if decrypt_value(str(enc).strip()):
                        return True
                except DecryptionError:
                    continue
        except Exception:
            continue
    return False


# ── التنفيذ (V16 semantics حرفياً + idempotency والواجهة) ───────────────────

def _as_recharge_provider(client=None, provider=None):
    """توافق الحقن: client خام (اختبارات V16 — كائن له mobile_recharge) →
    غلاف TSAProvider مع حقن عميل الشحن (لا تعديل توقعات الحراس القائمة)."""
    from services.payments.base import PaymentProvider
    from services.payments.providers.tsa import TSAProvider
    if isinstance(provider, PaymentProvider):
        return provider
    if isinstance(client, PaymentProvider):
        return client
    prov = TSAProvider()
    if client is not None:
        prov._recharge_client = lambda c=client: c
    return prov


async def execute_recharge(user, to_gsm: str, cents: int,
                           client=None, provider=None,
                           category: Optional[str] = None,
                           idempotency_key: Optional[str] = None,
                           source: Optional[str] = None) -> RechargeResult:
    """[POLICY:fail-closed] تنفيذ الشحن — المبلغ الكامل المخصوم شامل الضريبة
    والعمولة (E13)؛ الرد يوثّق recharge_amount الحقيقية + مرجع المزوّد.

    [M-1-FIX / D-12] فصل الفشل المعلوم عن الحالة **المجهولة**: الفشل
    المعلوم (400/401/403/404/405/429) → FAILED والاسترداد آمن؛ الحالة
    المجهولة (مهلة/انقطاع/5xx/جسم بلا bill_code — الطلب **ربما نُفِّذ**) →
    PROCESSING **ولا استرداد تلقائي**.

    [D-11] الصف يُدرج PENDING بمفتاح idempotency (UUID v4 يُولَّد هنا إن
    لم يُمرَّر) **قبل** النداء ويُحدَّث بعد الحسم — إعادة التحقق الإدارية
    تعيد نفس المفتاح من الصف (recheck_recharge).

    [V18.1/F1-4 — توثيق فقط، لا تغيير منطق] ``ref`` قد يأتي فارغاً على
    TSA وهو سليم: الرد الحي لـ mobile_recharge لا يحمل bill_code أصلاً
    (دليل ميداني 2026-12-08) والنجاح يُقرأ من مظروف success:true (F-O5)
    — ``_finish_row`` لا يكتب ref فارغاً أصلاً فيبقى NULL، ورسالة النجاح
    تعرض رقم الطلب الداخلي مكانه (F1-5).
    """
    if not await is_recharge_enabled():
        return RechargeResult(OUTCOME_NOT_ENABLED)
    from services.payments.errors import ProviderError
    pay_provider = _as_recharge_provider(client, provider)
    amount = Decimal(int(cents)) / Decimal("100")
    key = idempotency_key or str(uuid.uuid4())

    # [D-11/و-1] مفتاح موجود سابقاً = محاولة مكررة لنفس العملية: لا صف
    # جديد ولا نداء مزوّد — يُعاد وضع الصف القائم (السباق بين نداءين
    # متزامنين يحسمه الفهرس الفريد: الخاسر يرى الصف عند إعادة القراءة).
    existing = await _find_row_by_key(key)
    if existing is not None:
        return RechargeResult(
            _row_status_to_outcome(existing["status"]),
            bill_code=str(existing.get("ref") or ""),
            detail="idempotent_retry",
            recharge_id=existing["id"])

    # [D-11] الصف قبل النداء (PENDING) — provider الجدول منذ 0017
    recharge_id, insert_state = await _insert_pending_row(
        user, to_gsm, cents, category=category, idempotency_key=key,
        source=source or await _default_source(pay_provider),
        provider=pay_provider)
    if insert_state == _INSERT_RACE:
        # [و-1] خسر سباق الفهرس الفريد: عملية مكررة بنفس المفتاح — **لا
        # نداء مزوّد**؛ يُعاد وضع الصف الفائز (قد يكون PENDING بعد — PROCESSING
        # سليم دلالياً: «قيد التنفيذ»).
        existing = await _find_row_by_key(key)
        if existing is not None:
            return RechargeResult(
                _row_status_to_outcome(existing["status"]),
                bill_code=str(existing.get("ref") or ""),
                detail="idempotent_retry",
                recharge_id=existing["id"])
        return RechargeResult(OUTCOME_PROCESSING, detail="idempotent_race")

    try:
        result = await pay_provider.mobile_recharge(
            source=source or "",
            target_gsm=str(to_gsm), category=category, amount=amount,
            idempotency_key=key)
        outcome = result.outcome
    except ProviderError as exc:
        if exc.known_failure:
            await _finish_row(recharge_id, "FAILED", ref="",
                              reason=str(exc)[:200])
            return RechargeResult(
                OUTCOME_FAILED, detail=str(exc)[:200],
                recharge_id=recharge_id)
        # الحالة المجهولة — لا استرداد تلقائي (D-12)
        await _finish_row(recharge_id, "PROCESSING", ref="",
                          reason=str(exc)[:200])
        return RechargeResult(
            OUTCOME_PROCESSING, detail=str(exc)[:200],
            recharge_id=recharge_id)

    if outcome == "COMPLETED":
        await _finish_row(recharge_id, "COMPLETED", ref=str(result.ref or ""),
                          cost_amount=result.sent_amount)
        return RechargeResult(
            OUTCOME_COMPLETED, bill_code=str(result.ref or ""),
            recharge_amount=result.recharge_amount,
            tax=result.tax, fee=result.fee, recharge_id=recharge_id)
    if outcome == "UNKNOWN":
        await _finish_row(recharge_id, "PROCESSING", ref="",
                          reason=str(result.detail or "unknown")[:200])
        return RechargeResult(
            OUTCOME_PROCESSING, detail=str(result.detail or ""),
            recharge_id=recharge_id)
    # FAILED_KNOWN
    await _finish_row(recharge_id, "FAILED", ref="",
                      reason=str(result.detail or "")[:200])
    return RechargeResult(
        OUTCOME_FAILED, detail=str(result.detail or ""),
        recharge_id=recharge_id)


async def recheck_recharge(recharge_id: int, bot=None,
                           provider=None) -> RechargeResult:
    """[D-11/D-12/و-3] إعادة تحقق إدارية: **يعيد نداء المزوّد فعلاً بنفس
    idempotency_key من الصف حرفياً** (لا يُولَّد مفتاح جديد لمحاولة تحقق
    لنفس الصف أبداً — §20: «أعد المفتاح نفسه عند تكرار الطلب»، والمزوّد
    يزيل التكرار من طرفه). الحالة المجهولة تبقى غموضة (لا استرداد آلي) ·
    زر الحسم اليدوي هو القرار الوحيد الخارج منها (شاشة الطابور —
    ``services/recharge_queue.py``).

    لا يمر عبر مسار الإدراج (الصف موجود) — يحدّث الصف القائم بالحسم."""
    from database.manager import db_manager
    from database.models import RechargeRequest
    from services.payments import get_payment_provider
    from services.payments.errors import ProviderError
    from decimal import Decimal as _D

    async with db_manager.get_session() as session:
        row = await session.get(RechargeRequest, int(recharge_id))
        if row is None:
            return RechargeResult(OUTCOME_FAILED, detail="row_not_found")
        if str(row.status) not in ("PENDING", "PROCESSING"):
            # محسوم سابقاً — نعيد وضعه (idempotent)
            return RechargeResult(
                _row_status_to_outcome(str(row.status)),
                bill_code=str(row.ref or ""),
                recharge_id=row.id, detail="already_resolved")
        target = str(row.target_gsm)
        cents = int(row.charged_cents)
        key = str(row.idempotency_key or "")
        category = row.category
        source = str(row.source or "")
        rid = int(row.id)

    if provider is None:
        provider = await get_payment_provider()
    amount = _D(int(cents)) / _D("100")
    try:
        result = await provider.mobile_recharge(
            source=source, target_gsm=target, category=category,
            amount=amount, idempotency_key=key or None)
        outcome = result.outcome
    except ProviderError as exc:
        if exc.known_failure:
            await _finish_row(rid, "FAILED", ref="", reason=str(exc)[:200])
            return RechargeResult(OUTCOME_FAILED, detail=str(exc)[:200],
                                  recharge_id=rid)
        await _finish_row(rid, "PROCESSING", ref="", reason=str(exc)[:200])
        return RechargeResult(OUTCOME_PROCESSING, detail=str(exc)[:200],
                              recharge_id=rid)

    if outcome == "COMPLETED":
        await _finish_row(rid, "COMPLETED", ref=str(result.ref or ""),
                          cost_amount=result.sent_amount)
        return RechargeResult(
            OUTCOME_COMPLETED, bill_code=str(result.ref or ""),
            recharge_amount=result.recharge_amount, tax=result.tax,
            fee=result.fee, recharge_id=rid)
    if outcome == "UNKNOWN":
        await _finish_row(rid, "PROCESSING", ref="",
                          reason=str(result.detail or "unknown")[:200])
        return RechargeResult(OUTCOME_PROCESSING,
                              detail=str(result.detail or ""),
                              recharge_id=rid)
    await _finish_row(rid, "FAILED", ref="",
                      reason=str(result.detail or "")[:200])
    return RechargeResult(OUTCOME_FAILED, detail=str(result.detail or ""),
                          recharge_id=rid)


# ── صفوف recharge_requests ──────────────────────────────────────────────────

def _row_status_to_outcome(status: str) -> str:
    """ترجمة حالة الصف إلى نتيجة الخدمة (إعادة المحاولة idempotent)."""
    return {"COMPLETED": OUTCOME_COMPLETED,
            "PROCESSING": OUTCOME_PROCESSING,
            "FAILED": OUTCOME_FAILED}.get(str(status or ""), OUTCOME_PROCESSING)


async def _find_row_by_key(key: str) -> Optional[dict]:
    """قراءة صف الشحن بمفتاح idempotency (لا جلسة مفتوحة أثناء النداء)."""
    if not key:
        return None
    try:
        from database.manager import db_manager
        from database.models import RechargeRequest
        from sqlalchemy import select
        async with db_manager.get_session() as session:
            row = (await session.execute(
                select(RechargeRequest)
                .where(RechargeRequest.idempotency_key == str(key)[:64])
            )).scalar_one_or_none()
            if row is None:
                return None
            return {"id": int(row.id), "status": str(row.status),
                    "ref": str(row.ref or "")}
    except Exception as exc:
        logger.debug("RECHARGE: تعذر فحص مفتاح idempotency: %s", exc)
        return None


async def _default_source(provider) -> str:
    """الحساب المصدر للمزوّد (TSA: وجهة KV الرئيسية — سلوك V16 عبر العميل)."""
    try:
        if provider.name == "tsa":
            from services.settings_service import SettingsService
            return str(await SettingsService.get_tsa_syriatel_gsm() or "")
    except Exception:
        pass
    return ""


_INSERT_OK = "ok"
_INSERT_RACE = "race"          # خسر سباق الفهرس الفريد (نفس المفتاح توازياً)
_INSERT_AUDIT_FAIL = "audit"   # فشل سجل تدقيق (لا يوقف الشحن — أفضل جهد)


async def _insert_pending_row(user, to_gsm: str, cents: int, *,
                              category: Optional[str],
                              idempotency_key: str,
                              source: Optional[str],
                              provider=None) -> tuple[Optional[int], str]:
    """[D-11] إدراج صف PENDING قبل النداء.

    إشارات الحالة: ok (الصف أُدرج — المتصل يمضي للنداء) · race (خسر سباق
    الفهرس الفريد — **لا نداء مزوّد**: عملية مكررة توازياً بنفس المفتاح) ·
    audit (فشل توثيقي غير متعلق بالمفتاح — الشحن يمضي أفضل جهد)."""
    from database.manager import db_manager
    from database.models import RechargeRequest
    from sqlalchemy.exc import IntegrityError
    try:
        provider_name = (provider.name if provider is not None else None) \
            or _active_provider_name()
    except Exception:
        provider_name = "tsa"
    try:
        async with db_manager.get_session() as session:
            row = RechargeRequest(
                user_id=int(user.telegram_id), provider=provider_name,
                source=str(source or "")[:32] or None,
                category=str(category or "")[:16] or None,
                charged_cents=int(cents),
                cost_amount=None, target_gsm=str(to_gsm)[:16],
                idempotency_key=str(idempotency_key)[:64],
                ref=None, status="PENDING")
            session.add(row)
            await session.commit()
            return int(row.id), _INSERT_OK
    except IntegrityError:
        return None, _INSERT_RACE
    except Exception as exc:
        # سجل التدقيق أفضل جهد — الشحن نفسه لا يتوقف (الحسم من الرد والسجل)
        logger.error("RECHARGE: فشل إدراج صف PENDING: %s", exc)
        return None, _INSERT_AUDIT_FAIL


def _active_provider_name() -> str:
    try:
        from services.payments.registry import get_payment_provider_sync
        return get_payment_provider_sync().name
    except (RuntimeError, ValueError):
        return "tsa"


async def _finish_row(recharge_id, status: str, *, ref: str,
                      reason: Optional[str] = None,
                      cost_amount=None) -> None:
    """حسم الصف — العمود ``cost_amount`` = ``sent_amount`` لدى المزوّد
    (سعر المزوّد للتدقيق والربح — عقد PHASE_6-3) · المبلغ المشحون فعلياً
    (recharge_amount) يعود للمستخدم في الإشعار حصراً ولا يُخزَّن هنا."""
    if recharge_id is None:
        return
    try:
        from datetime import datetime, timezone as _tz
        from database.manager import db_manager
        from database.models import RechargeRequest
        from sqlalchemy import update
        async with db_manager.get_session() as session:
            values = {"status": str(status),
                      "processed_at": datetime.now(_tz.utc)}
            if ref:
                values["ref"] = str(ref)[:128]
            if reason:
                values["failure_reason"] = str(reason)[:500]
            if cost_amount is not None:
                values["cost_amount"] = cost_amount
            await session.execute(
                update(RechargeRequest)
                .where(RechargeRequest.id == int(recharge_id))
                .values(**values))
            await session.commit()
    except Exception as exc:
        logger.error("RECHARGE: فشل تحديث صف #%s → %s: %s",
                     recharge_id, status, exc)
