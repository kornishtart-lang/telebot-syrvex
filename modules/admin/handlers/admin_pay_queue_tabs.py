"""modules/admin/handlers/admin_pay_queue_tabs.py — [V19/PHASE_6/D-6·D-11]

الطابور المبوّب (قرارك/تحقق/جارية/الكل) ببطاقات موحدة لكل صف — فُصل من
admin_pay_queues.py احتراماً لحد الـ500 سطر (عرف V10-SPLIT، نفس نمط
admin_pay_balances) ويربط راوتره من هناك (ADR-0003).

بطاقة الصف تجيب «من/كم/ماذا/منذ متى/ما التالي» من نظرة واحدة (O-6):
@username (لا أرقام هواتف) · ادعى بعملته + المكافيف · العملية · العمر ·
الإجراء التالي وزمنه — بلا حقول خاماً كما في لقطات الميدان (B-8).
"""
from __future__ import annotations

import logging
from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder

from utils.callback_factories import TsaAdminCallback
from utils.security import esc
from utils.translations import get_text

from modules.admin.handlers.admin_pay_queues import (  # noqa: E402,F401
    PAGE_SIZE,
    _age_of,
    _friendly_reason,
    _lang_of,
    _nf_count_of_marker,
    _row_category,
    _tx_of_marker,
)

router = Router()
logger = logging.getLogger(__name__)


def _queue_tab_of(d) -> str:
    """[V19/PHASE_6/D-6] تبويب الصف: قرار (TSAV/UNDERPAID/AMBIG) · تحقق
    (TXTRY) · جارية (بلا علامة) · كريبتو تاريخية."""
    cat = _row_category(d)
    return {"review": "decision", "waiting": "waiting",
            "journey": "running", "crypto": "crypto"}[cat]


def _method_label(provider: str, lang: str) -> str:
    """[V19/PHASE_6/D-11] اسم الطريقة الودود (لا أسماء مزوّدين خاماً)."""
    key = {"tsa_sham": "payadm2_method_sham",
           "tsa_syriatel": "payadm2_method_syriatel",
           "tsa_crypto": "payadm2_method_crypto"}.get(str(provider or ""))
    return get_text(key, lang) if key else esc(str(provider or "")[:24])


def _claimed_display(d) -> str:
    """[V19/PHASE_6/D-11] ادعاء الزبون بعملته الحقيقية + المكافيف —
    الأدمن يرى «ادّعى 50,000 ل.س (≈ 4.00$)» لا دولاراً صامتاً."""
    raw = str(getattr(d, "raw_amount_text", None) or "").strip()
    cur = str(getattr(d, "currency", None) or "").strip().upper()
    cents = int(getattr(d, "amount_cents", 0) or 0)
    usd = f"{cents / 100:.2f}"
    if raw and cur == "SYP":
        return f"{raw} ل.س (≈ {usd}$)"
    if raw and cur:
        return f"{raw} {cur} (≈ {usd}$)"
    return f"{usd}$"


async def _usernames_map(user_ids) -> dict:
    """[V19/PHASE_6/D-11] @username لصفوف الصفحة الحالية — استعلام واحد
    (لا N+1)؛ tg_id وحده عند الغياب (خصوصية: لا أرقام هواتف أبداً)."""
    try:
        from database.models import User
        from database.manager import db_manager
        ids = [int(u) for u in user_ids if u]
        if not ids:
            return {}
        async with db_manager.get_session() as session:
            from sqlalchemy import select as _sel
            rows = (await session.execute(
                _sel(User.telegram_id, User.username)
                .where(User.telegram_id.in_(ids)))).fetchall()
        return {r[0]: (f"@{r[1]}" if r[1] else str(r[0])) for r in rows}
    except Exception:
        return {int(u): str(u) for u in user_ids if u}


_TABS = ("decision", "waiting", "running", "all")


def _parse_tab_value(value) -> tuple[str, int]:
    """[V19/PHASE_6/D-6] قيمة الزر ``tab.page`` — القيمة الرقمية المجردة
    (المتصفح القديم) تُقرأ صفحة للتبويب الافتراضي «قرارك» (R13).

    [V19-DEV] الفاصل ``.`` لا ``:`` — مصنّف TsaAdminCallback يحزم
    بفاصل ``:`` فانفجرت قيم ``decision:0`` بـ ValueError عند الباك
    (اكتشفه حارس test_8) — البقعة الوحيدة المسموح بها للنقطتين هي
    فاصل المصنّف نفسه."""
    raw = str(value or "").strip()
    if "." in raw:
        tab, _, page_s = raw.partition(".")
        tab = tab if tab in _TABS else "decision"
        try:
            return tab, max(0, int(page_s))
        except ValueError:
            return tab, 0
    try:
        return "decision", max(0, int(raw))
    except ValueError:
        return "decision", 0


async def _render_pending_queue(callback, user, tab: str, page: int):
    """[V19/PHASE_6/D-6 · D-11 — O-6] طابور مبوّب: قرارك (الافتراضي —
    هذا ما يفتحه الأدمن لأجله) · تحقق تلقائي · جارية (تُخفى افتراضياً)
    · الكل. بطاقة موحدة لكل صف تجيب «من/كم/ماذا/منذ متى/ما التالي» من
    نظرة واحدة — بلا حقول خاماً (tsa_sham/$1.00/949449) كما في اللقطات."""
    lang = _lang_of(user)
    from database.manager import db_manager
    rows = await db_manager.list_pending_auto_deposits(limit=1000)
    buckets = {"decision": [], "waiting": [], "running": [], "crypto": []}
    for d in rows:
        buckets.setdefault(_queue_tab_of(d), []).append(d)

    tab = tab if tab in _TABS else "decision"
    if tab == "all":
        shown = (buckets["decision"] + buckets["waiting"]
                 + buckets["running"] + buckets["crypto"])
    else:
        shown = buckets.get(tab, [])

    total = len(shown)
    pages = max(1, -(-total // PAGE_SIZE))
    page = max(0, min(page, pages - 1))
    slice_ = shown[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
    kb = InlineKeyboardBuilder()

    if not slice_:
        text = get_text("payadm2_empty", lang)
    else:
        names = await _usernames_map([d.user_id for d in slice_])
        lines = []
        for d in slice_:
            tab_of = _queue_tab_of(d)
            if tab_of == "decision":
                next_line = get_text("payadm2_row_decision_needed", lang)
            elif tab_of == "waiting":
                next_line = get_text("payadm2_next_auto_retry", lang)
                # [V20-P5/D-5 — O-7] «· فشل {n}/3» من عدّاد العلامة — رؤية
                # الأدمن لسبب اختفاء الصف القادم من تبويب «تحقق تلقائي».
                nf = _nf_count_of_marker(d)
                if nf:
                    from services.payments.policy import TSA_NOT_FOUND_TRIES
                    next_line += get_text(
                        "payadm2_nf_progress", lang,
                        n=nf, tries=TSA_NOT_FOUND_TRIES)
            else:
                next_line = get_text("payadm2_next_none", lang)
            lines.append(get_text(
                "payadm2_row_card", lang,
                id=d.id,
                user=esc(names.get(int(d.user_id), str(d.user_id))),
                method=_method_label(d.provider, lang),
                claimed=_claimed_display(d),
                tx=esc(_tx_of_marker(d) or "—"),
                age=_age_of(d, lang),
                next=next_line))
        text = "\n\n".join(lines)

    # أزرار الصفوف (نفس الأفعال القائمة — R13)
    for d in slice_:
        tab_of = _queue_tab_of(d)
        if tab_of == "waiting":
            kb.row(
                InlineKeyboardButton(
                    text=get_text("btn_tsa_retry", lang),
                    callback_data=TsaAdminCallback(
                        action="retry", value=str(d.id)).pack()))
        elif tab_of == "decision":
            kb.row(
                InlineKeyboardButton(
                    text=get_text("btn_tsa_pending_resolve", lang),
                    callback_data=TsaAdminCallback(
                        action="resolve", value=str(d.id)).pack()))
        elif tab_of == "running":
            # رحلة جارية: إغلاق إداري فقط — لا أزرار حسم (المال لم يُقدَّم)
            kb.row(
                InlineKeyboardButton(
                    text=get_text("btn_tsa_close_journey", lang),
                    callback_data=TsaAdminCallback(
                        action="close_journey", value=str(d.id)).pack()))

    # [V19/PHASE_6/D-11] التبويبات الأربعة بعدّاداتها (قرارك أولاً — الافتراضي)
    kb.row(
        InlineKeyboardButton(
            text=get_text("payadm2_tab_decision", lang,
                          n=len(buckets["decision"])),
            callback_data=TsaAdminCallback(
                action="pending", value="decision.0").pack()),
        InlineKeyboardButton(
            text=get_text("payadm2_tab_waiting", lang,
                          n=len(buckets["waiting"])),
            callback_data=TsaAdminCallback(
                action="pending", value="waiting.0").pack()))
    kb.row(
        InlineKeyboardButton(
            text=get_text("payadm2_tab_running", lang,
                          n=len(buckets["running"])),
            callback_data=TsaAdminCallback(
                action="pending", value="running.0").pack()),
        InlineKeyboardButton(
            text=get_text("payadm2_tab_all", lang, n=total),
            callback_data=TsaAdminCallback(
                action="pending", value="all.0").pack()))

    if pages > 1:
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(
                text=get_text("adm_prev_btn", lang),
                callback_data=TsaAdminCallback(
                    action="pending", value=f"{tab}.{page - 1}").pack()))
        if page < pages - 1:
            nav.append(InlineKeyboardButton(
                text=get_text("adm_next_btn", lang),
                callback_data=TsaAdminCallback(
                    action="pending", value=f"{tab}.{page + 1}").pack()))
        if nav:
            kb.row(*nav)

    # [V19/PHASE_3/D-6] إغلاق جماعي للرحلات الجارية (زر يدوي)
    if tab in ("running", "all") and buckets["running"]:
        kb.row(InlineKeyboardButton(
            text=get_text("payadm2_bulk_close", lang),
            callback_data=TsaAdminCallback(
                action="bulk_close_journeys", value="running").pack()))

    kb.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=TsaAdminCallback(action="main").pack()))
    header = get_text(
        "tsaadm_pending_counts", lang,
        journeys=len(buckets["running"]), waiting=len(buckets["waiting"]),
        review=len(buckets["decision"]), crypto=len(buckets["crypto"]))
    await callback.message.edit_text(
        get_text("payadm2_queue_title", lang) + "\n\n" + header + "\n\n" + text,
        reply_markup=kb.as_markup(), parse_mode="HTML")


@router.callback_query(TsaAdminCallback.filter(F.action == "pending"))
async def tsa_pending_queue(callback: CallbackQuery, callback_data: TsaAdminCallback, user):
    """[V19/PHASE_6] قيمة الزر ``tab:page`` (القيمة الرقمية القديمة =
    صفحة تبويب «قرارك» الافتراضي — R13)."""
    tab, page = _parse_tab_value(callback_data.value)
    await _render_pending_queue(callback, user, tab, page)
    await callback.answer()


@router.callback_query(TsaAdminCallback.filter(F.action == "bulk_close_journeys"))
async def tsa_bulk_close_journeys(callback: CallbackQuery, user):
    """[V19/PHASE_3/D-6] إغلاق جماعي للرحلات الجارية (بلا علامة) — لم
    يُحرَّك أي مال؛ TXTRY/قرار محمية داخل المستودع نفسه."""
    lang = _lang_of(user)
    from database.manager import db_manager
    rows = await db_manager.list_pending_auto_deposits(limit=1000)
    targets = [d for d in rows if _queue_tab_of(d) == "running"]
    closed = 0
    for d in targets:
        closed += await db_manager.close_auto_deposit_journey(
            int(d.user_id), str(getattr(d, "provider", "") or ""),
            "bulk_admin")
    if closed:
        await db_manager.add_audit_log(
            admin_id=callback.from_user.id,
            action="TSA_BULK_JOURNEYS_CLOSED", target_type="DEPOSIT",
            target_id="bulk",
            details=f"إغلاق جماعي {closed} رحلة جارية من الطابور — لم يُحرَّك مال")
    await callback.answer(
        get_text("payadm2_bulk_done", lang, n=closed), show_alert=True)
    await _render_pending_queue(callback, user, "running", 0)
