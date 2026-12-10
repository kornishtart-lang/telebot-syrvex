"""modules/admin/handlers/admin_recharge.py — شاشات أدمن الشحن
[V18 / PHASE_6 / D-10 · D-11 · D-12 · D-20 · D-22].

فُصلت من ``admin_pay_queues.py`` احتراماً لحد الـ500 سطر (عرف «أي وظيفة
جديدة لا تدخل ميزانية ملف قائم → ملف جديد في موديولها») — الراوتر
موصول من هناك (نمط admin_pay_balances):

  * **شاشة طابور الشحن** (PHASE_6-7): صفوف PENDING/PROCESSING من
    ``recharge_requests`` — [V18.1/F6-3] أيقونة حالة لكل صف وزر واحد
    [⚖️] يفتح شاشة التفصيل وفيها الإجراءان: إعادة تحقق **خلف تأكيد
    صريح بتحذير الشحن المزدوج** (F1-6/A-5 — عقد TSA لا يوثق
    idempotency لـ mobile_recharge) + حسم يدوي (القرار الوحيد الخارج
    من الغموض — ``resolve_recharge_manually`` بمطالبة ذرية وتدقيق).
  * **شاشة فئات الشحن** (PHASE_6-2): تحديث فوري للكاش + عرض الفئات
    وأسعارها (التكلفة والبيع والهامش) — **تظهر فقط عند قدرة فئات
    مفعّلة للمزوّد النشط — على TSA مخفية** (قدرة False حرفياً — تُبرهن
    بالفيك).
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder

from services.recharge_queue import (
    RESOLVE_COMPLETED,
    RESOLVE_REFUND,
    list_open_recharge_requests,
    resolve_recharge_manually,
)
from utils.callback_factories import TsaAdminCallback
from utils.money import format_cents_as_usd
from utils.security import esc
from utils.translations import get_text

router = Router()
logger = logging.getLogger(__name__)

PAGE_SIZE = 8  # PENDING_PAGE_SIZE (عرف الطوابير)


def _lang_of(user) -> str:
    from config.settings import DEFAULT_LANGUAGE
    return user.language if user and user.language else DEFAULT_LANGUAGE


def _fmt(cents) -> str:
    return format_cents_as_usd(cents)


def _age_of(row, lang: str) -> str:
    """عمر الصف بصيغة بشرية (نمط admin_pay_queues._age_of — V15-QUEUE-AGE)."""
    created = getattr(row, "created_at", None)
    if not created:
        return "—"
    try:
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        minutes = int(
            (datetime.now(timezone.utc) - created).total_seconds() // 60)
    except Exception:  # pragma: no cover — أعمدة قديمة/فارغة
        return "—"
    if minutes < 1:
        return get_text("tsaadm_age_now", lang)
    if minutes < 60:
        return get_text("tsaadm_age_minutes", lang, minutes=minutes)
    hours = minutes // 60
    if hours < 24:
        return get_text("tsaadm_age_hours", lang, hours=hours)
    return get_text("tsaadm_age_days", lang, days=hours // 24)


async def provider_has_categories() -> bool:
    """قدرة المزوّد النشط recharge_categories (TSA=False — زر الفئات مخفي
    عليها حرفياً — v3.0)."""
    from services.payments import get_payment_provider
    try:
        provider = await get_payment_provider()
    except (RuntimeError, ValueError):
        return False
    return bool(provider.capabilities.recharge_categories)


# ── شاشة طابور الشحن (PHASE_6-7) ────────────────────────────────────────────

async def _render_recharge_queue(callback, user, page: int):
    lang = _lang_of(user)
    rows = await list_open_recharge_requests(limit=1000)
    total = len(rows)
    pages = max(1, -(-total // PAGE_SIZE))
    page = max(0, min(page, pages - 1))
    slice_ = rows[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
    kb = InlineKeyboardBuilder()
    if not slice_:
        text = get_text("rechadm_queue_empty", lang)
    else:
        lines = []
        for r in slice_:
            cat = str(r.category or "") or get_text("rechadm_free_amount", lang)
            reason = str(r.failure_reason or "").strip()
            # [V18.1/F6-3] أيقونة حالة الصف — PENDING/PROCESSING متميزان
            # بصرياً (كانا بنفس الشكل — ضجيج بلا تمييز).
            status = get_text(
                "rechadm_row_processing" if str(r.status) == "PROCESSING"
                else "rechadm_row_pending", lang)
            lines.append(get_text(
                "rechadm_queue_row", lang, id=r.id,
                status=status,
                user=esc(str(r.user_id)), amount=_fmt(r.charged_cents),
                category=esc(cat[:16]), phone=esc(str(r.target_gsm or "")),
                age=_age_of(r, lang),
                reason=esc(reason[:120] if reason else "—")))
        text = "\n\n".join(lines)
    # [V18.1/F6-3] زر واحد للصف يفتح شاشة التفصيل (الحسم) وفيها الإجراءان
    # (إعادة تحقق — خلف تأكيد F1-6 — والحسم) بدل زرين لكل صف.
    for r in slice_:
        kb.row(InlineKeyboardButton(
            text=get_text("btn_rech_resolve", lang),
            callback_data=TsaAdminCallback(
                action="rech_resolve", value=str(r.id)).pack()))
    if pages > 1:
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(
                text=get_text("adm_prev_btn", lang),
                callback_data=TsaAdminCallback(
                    action="rech_queue", value=str(page - 1)).pack()))
        if page < pages - 1:
            nav.append(InlineKeyboardButton(
                text=get_text("adm_next_btn", lang),
                callback_data=TsaAdminCallback(
                    action="rech_queue", value=str(page + 1)).pack()))
        if nav:
            kb.row(*nav)
    kb.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=TsaAdminCallback(action="queues").pack()))
    await callback.message.edit_text(
        get_text("rechadm_queue_title", lang, count=total) + "\n\n" + text,
        reply_markup=kb.as_markup(), parse_mode="HTML")


@router.callback_query(TsaAdminCallback.filter(F.action == "rech_queue"))
async def recharge_queue_screen(callback: CallbackQuery,
                                callback_data: TsaAdminCallback, user):
    try:
        page = int(callback_data.value or 0)
    except (TypeError, ValueError):
        page = 0
    await _render_recharge_queue(callback, user, page)
    await callback.answer()


@router.callback_query(TsaAdminCallback.filter(F.action == "rech_recheck"))
async def recharge_recheck_confirm(callback: CallbackQuery,
                                   callback_data: TsaAdminCallback, user):
    """[V18.1/F1-6 — استبدال A-5] شاشة تأكيد صريحة قبل أي إعادة تحقق على
    TSA: عقد TSA §3.4 لا يوثق idempotency لـ mobile_recharge أصلاً — إعادة
    النداء قد تُشحن مرتين فعلياً. الضغطة الأولى تعرض التحذير فقط (**لا
    نداء مزوّد**) — التنفيذ الحصري عبر rech_recheck_go بعد التصريح."""
    lang = _lang_of(user)
    rid = int(callback_data.value or 0)
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text=get_text("btn_rech_recheck_go", lang),
        callback_data=TsaAdminCallback(
            action="rech_recheck_go", value=str(rid)).pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data=TsaAdminCallback(
            action="rech_resolve", value=str(rid)).pack()))
    await callback.message.edit_text(
        get_text("rechadm_recheck_confirm", lang, id=rid),
        reply_markup=kb.as_markup(), parse_mode="HTML")
    await callback.answer()


@router.callback_query(TsaAdminCallback.filter(F.action == "rech_recheck_go"))
async def recharge_recheck(callback: CallbackQuery,
                           callback_data: TsaAdminCallback, user):
    """تنفيذ إعادة التحقق **بعد** التصريح الصريح (F1-6) — ``recheck_recharge``
    يعيد النداء **بنفس المفتاح من الصف حرفياً** (D-11) · الغموضة تبقى غموضة
    (لا استرداد آلي — D-12) · نتيجة كل ضغطة موثقة AuditLog (نمط db_audit_retry)."""
    lang = _lang_of(user)
    rid = int(callback_data.value or 0)
    from services.recharge_service import recheck_recharge
    try:
        result = await recheck_recharge(rid, bot=callback.bot)
    except Exception as exc:
        logger.error("RECHARGE: فشل إعادة التحقق الإدارية #%s: %s", rid, exc)
        result = None
    outcome = str(getattr(result, "outcome", "ERROR")
                  + (f" ({result.detail})" if result and result.detail else ""))
    from database.manager import db_manager
    await db_manager.add_audit_log(
        admin_id=callback.from_user.id, action="RECH_RECHECK",
        target_type="RECHARGE", target_id=str(rid),
        details=f"إعادة تحقق يدوية من طابور الشحن: {outcome[:200]}")
    await callback.answer(get_text(
        "rechadm_recheck_alert", lang, id=rid, result=outcome[:160]),
        show_alert=True)
    await _render_recharge_queue(callback, user, 0)


@router.callback_query(TsaAdminCallback.filter(F.action == "rech_resolve"))
async def recharge_resolve_screen(callback: CallbackQuery,
                                  callback_data: TsaAdminCallback, user):
    """شاشة الحسم — القرار الوحيد الخارج من الغموضة (زرّان لا ثالث لهما)."""
    lang = _lang_of(user)
    from services.recharge_queue import get_recharge_request
    row = await get_recharge_request(int(callback_data.value or 0))
    if row is None or str(row.status) not in ("PENDING", "PROCESSING"):
        await callback.answer(get_text("rechadm_row_resolved", lang),
                              show_alert=True)
        return await _render_recharge_queue(callback, user, 0)
    cat = str(row.category or "") or get_text("rechadm_free_amount", lang)
    kb = InlineKeyboardBuilder()
    # [V18.1/F1-6/F6-3] شاشة التفصيل تحمل الإجراءين: إعادة تحقق (خلف
    # تأكيد التحذير المزدوج) + قرارا الحسم.
    kb.row(InlineKeyboardButton(
        text=get_text("btn_rech_recheck", lang),
        callback_data=TsaAdminCallback(
            action="rech_recheck", value=str(row.id)).pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_rech_resolve_ok", lang),
        callback_data=TsaAdminCallback(
            action="rech_resolve_ok", value=str(row.id)).pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_rech_resolve_refund", lang),
        callback_data=TsaAdminCallback(
            action="rech_resolve_refund", value=str(row.id)).pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=TsaAdminCallback(action="rech_queue").pack()))
    await callback.message.edit_text(
        get_text(
            "rechadm_resolve_title", lang, id=row.id,
            user=esc(str(row.user_id)), amount=_fmt(row.charged_cents),
            category=esc(cat[:16]), phone=esc(str(row.target_gsm or "")),
            reason=esc(str(row.failure_reason or "—")[:160])),
        reply_markup=kb.as_markup(), parse_mode="HTML")
    await callback.answer()


async def _resolve(callback, callback_data, user, decision: str):
    lang = _lang_of(user)
    rid = int(callback_data.value or 0)
    result = await resolve_recharge_manually(
        rid, decision, admin_id=callback.from_user.id, bot=callback.bot)
    detail = str(result.detail or result.outcome)
    await callback.answer(get_text(
        "rechadm_resolved_alert", lang, id=rid, result=detail[:160]),
        show_alert=True)
    await _render_recharge_queue(callback, user, 0)


@router.callback_query(TsaAdminCallback.filter(F.action == "rech_resolve_ok"))
async def recharge_resolve_complete(callback: CallbackQuery,
                                    callback_data: TsaAdminCallback, user):
    """حسم «تم الشحن فعلاً» — إغلاق COMPLETED بلا استرداد (مال قائم)."""
    await _resolve(callback, callback_data, user, RESOLVE_COMPLETED)


@router.callback_query(TsaAdminCallback.filter(
        F.action == "rech_resolve_refund"))
async def recharge_resolve_refund(callback: CallbackQuery,
                                  callback_data: TsaAdminCallback, user):
    """حسم «لم يتم» — FAILED + استرداد المحفظة مرة واحدة (مطالبة ذرية)."""
    await _resolve(callback, callback_data, user, RESOLVE_REFUND)


# ── شاشة فئات الشحن (PHASE_6-2 — مخفية على TSA بالقدرة False) ──────────────

@router.callback_query(TsaAdminCallback.filter(F.action == "rech_cats"))
async def recharge_categories_screen(callback: CallbackQuery,
                                     callback_data: TsaAdminCallback, user):
    """تحديث فوري للكاش + عرض الفئات وأسعارها (تكلفة المزوّد · سعر البيع ·
    الهامش). على TSA الزر مخفي — والوصول المزوّج يُحرس بالقدرة (fail-closed)."""
    lang = _lang_of(user)
    if not await provider_has_categories():
        await callback.answer(get_text("rechadm_cats_off", lang),
                              show_alert=True)
        return
    from services.recharge_categories import (
        fetch_recharge_categories, get_recharge_margin_pct)
    cats, err = await fetch_recharge_categories()
    margin = await get_recharge_margin_pct()
    kb = InlineKeyboardBuilder()
    if not cats:
        text = get_text("rechadm_cats_unavailable", lang)
        if err:
            text += f"\n\n<code>{esc(str(err)[:120])}</code>"
    else:
        lines = [get_text(
            "rechadm_cats_row", lang, category=esc(c.category),
            cost=format_cents_as_usd(c.cost_cents),
            sell=format_cents_as_usd(c.sell_cents)) for c in cats]
        text = "\n".join(lines)
    kb.row(InlineKeyboardButton(
        text=get_text("btn_rech_cats_refresh", lang),
        callback_data=TsaAdminCallback(action="rech_cats").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=TsaAdminCallback(action="main").pack()))
    await callback.message.edit_text(
        get_text("rechadm_cats_title", lang, margin=margin) + "\n\n" + text,
        reply_markup=kb.as_markup(), parse_mode="HTML")
    await callback.answer()
