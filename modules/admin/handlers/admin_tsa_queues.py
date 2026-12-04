"""modules/admin/handlers/admin_tsa_queues.py — طوابير لوحة TSA والمقاييس
[PLAN_TSA v2.0 / PHASE_15 — 15-د-1 / PHASE_16 — 16-9].

الجزء الثاني من لوحة «💳 الدفع التلقائي» (فُصل احتراماً لحد الـ500 سطر —
عرف «أي وظيفة جديدة لا تدخل ميزانية ملف قائم → ملف جديد في موديولها»):
  * الأرصدة (بالتبريد الداخلي ب-6) + زر التحديث المحترم للتبريد
  * 🩺 فحص الاتصال (probe حي — جديد v2)
  * 🤖 طابور الإيداعات التلقائية المعلقة (صفحات 8) + [🔄 إعادة تحقق] تحت
    advisory ‏0x75A1 (نفس مفتاح reconcile)
  * ✅ طابور «مُتحقَّق مسبقاً» (سقف/قديم/EUR/الظل) بأزرار الحسم القائمة
  * قائمة «قيد الانتظار الكريبتو» (عناوين حية بمدة متبقية + منتهية) + قائمة
    Underpaid بأزرار رفض/انتظار (قرار Manual_accept من لوحة TSA — 16-9)
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder

from database.constants import DepositStatus
from scheduler.tsa_jobs import TSA_RECONCILE_LOCK_KEY, with_advisory_lock
from services import deposit_auto_service
from services.tsa_client import get_tsa_client
from utils.callback_factories import TsaAdminCallback
from utils.keyboards import get_deposit_verification_keyboard
from utils.money import format_cents_as_usd
from utils.security import esc
from utils.translations import get_text

router = Router()
logger = logging.getLogger(__name__)

PAGE_SIZE = 8  # PENDING_PAGE_SIZE

# [V7-UX] أسباب الطوابير الإدارية — كانت تُعرض أكواداً خاماً (TSAV|over_cap)
_REASON_LABELS = {
    "over_cap": "tsaadm_reason_over_cap",
    "old_tx": "tsaadm_reason_old_tx",
    "eur": "tsaadm_reason_eur",
    "shadow": "tsaadm_reason_shadow",
    "underpaid": "tsaadm_reason_underpaid",
}


def _friendly_reason(raw, lang: str) -> str:
    """[V7-UX] TSAV|over_cap|5000 → نص مفهوم للأدمن (كان كوداً خاماً)."""
    parts = str(raw or "").split("|")
    code = parts[1] if len(parts) > 1 and parts[0] in ("TSAV", "UNDERPAID") else ""
    if code in _REASON_LABELS:
        return get_text(_REASON_LABELS[code], lang)
    return esc(str(raw or "")[:60])


def _lang_of(user) -> str:
    from config.settings import DEFAULT_LANGUAGE
    return user.language if user and user.language else DEFAULT_LANGUAGE


def _fmt(cents) -> str:
    return format_cents_as_usd(cents)


# ── زر 8: الأرصدة (بالتبريد ب-6) ─────────────────────────────────────────────

async def _read_balances():
    """قراءة الرصيدين عبر العميل (بالتبريد الداخلي ≥30ث لكل مورد)."""
    client = get_tsa_client()
    sham = syr = None
    try:
        sham = await client.sham_balance()
    except Exception as exc:
        logger.warning("TSA: تعذّر قراءة رصيد شام: %s", exc)
    try:
        syr = await client.syriatel_balance()
    except Exception as exc:
        logger.warning("TSA: تعذّر قراءة رصيد سيريتيل: %s", exc)
    return sham, syr


async def _render_balances(callback, user):
    """[V7] شاشة الأرصدة — بطاقة لكل مزوّد: الوجهة المضبوطة + الرصيد أو
    سبب التعذر + زر ⚙️ ضبط عند غياب الوجهة + **زر رجوع** (كانت الشاشة بلا
    كيبورد إطلاقاً → المستخدم عالق بلا مخرج — شكوى المشغّل الحقيقية)."""
    lang = _lang_of(user)
    from services.settings_service import settings_service
    sham, syr = await _read_balances()
    sham_dest = await settings_service.get_tsa_sham_address()
    syr_dest = await settings_service.get_tsa_syriatel_gsm()

    def _dest_line(dest: str) -> str:
        shown = esc(dest[:24]) + ("…" if len(dest) > 24 else "")
        return get_text("tsaadm_balances_dest", lang, dest=shown)

    lines = [get_text("tsaadm_balances_title", lang, ago="—")]
    kb = InlineKeyboardBuilder()
    if sham_dest:
        lines.append(_dest_line(sham_dest))
        if sham is not None:
            lines.append(get_text("tsaadm_balances_row", lang,
                                 provider="شام كاش", amount=f"{sham:,}"))
        else:
            lines.append(get_text("tsaadm_balances_error",
                                 lang, provider="شام كاش"))
    else:
        lines.append(get_text("tsaadm_balances_unconfigured",
                              lang, provider="شام كاش"))
    if syr_dest:
        lines.append(_dest_line(syr_dest))
        if syr is not None:
            lines.append(get_text("tsaadm_balances_row", lang,
                                 provider="سيريتيل كاش", amount=f"{syr:,}"))
        else:
            lines.append(get_text("tsaadm_balances_error",
                                 lang, provider="سيريتيل كاش"))
    else:
        lines.append(get_text("tsaadm_balances_unconfigured",
                              lang, provider="سيريتيل كاش"))
    lines.append(get_text("tsaadm_balances_hint", lang))
    if not sham_dest:
        kb.row(InlineKeyboardButton(
            text=get_text("btn_tsa_setup", lang) + " — شام",
            callback_data=TsaAdminCallback(
                action="setup_sham").pack()))
    if not syr_dest:
        kb.row(InlineKeyboardButton(
            text=get_text("btn_tsa_setup", lang) + " — سيريتيل",
            callback_data=TsaAdminCallback(
                action="setup_syriatel").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_tsa_refresh_bal", lang),
        callback_data=TsaAdminCallback(action="refresh_bal").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=TsaAdminCallback(action="main").pack()))
    await callback.message.edit_text(
        "\n".join(lines), reply_markup=kb.as_markup(), parse_mode="HTML")


@router.callback_query(TsaAdminCallback.filter(F.action == "balances"))
async def tsa_balances(callback: CallbackQuery, callback_data: TsaAdminCallback, user):
    await _render_balances(callback, user)
    await callback.answer()


@router.callback_query(TsaAdminCallback.filter(F.action == "refresh_bal"))
async def tsa_refresh_balances(callback: CallbackQuery, callback_data: TsaAdminCallback, user):
    """زر التحديث — قراءة حية محترمة للتبريد: مجاوز → رسالة cooldown."""
    lang = _lang_of(user)
    client = get_tsa_client()
    client._cooldown_cache.clear()  # قراءة حية مقصودة من زر الأدمن
    from services.settings_service import settings_service
    has_dest = (await settings_service.get_tsa_sham_address()
                or await settings_service.get_tsa_syriatel_gsm())
    sham, syr = await _read_balances()
    # التبريد يمنع النداء الثاني خلال 30ث — نعرض ما توفر
    if sham is None and syr is None:
        await callback.answer(
            get_text("tsaadm_balances_cooldown", lang, seconds=30), show_alert=True)
        return
    await _render_balances(callback, user)
    if has_dest:
        await callback.answer()
    else:
        await callback.answer(get_text("tsaadm_balances_need_setup",
                                       lang), show_alert=True)


@router.callback_query(TsaAdminCallback.filter(F.action == "health"))
async def tsa_health(callback: CallbackQuery, callback_data: TsaAdminCallback, user):
    """زر 10 (جديد v2): probe حي → tsaadm_health_ok (user+limit) أو _fail."""
    lang = _lang_of(user)
    try:
        body = await get_tsa_client().health_check()
        data = body.get("data") if isinstance(body.get("data"), dict) else body
        await callback.answer(get_text(
            "tsaadm_health_ok", lang,
            user=esc(str(data.get("user", ""))[:40]),
            limit=str(data.get("limits", ""))), show_alert=True)
    except Exception as exc:
        logger.error("TSA: فشل فحص الاتصال: %s", exc)
        await callback.answer(get_text(
            "tsaadm_health_fail", lang, reason=str(exc)[:120]), show_alert=True)


# ── زر 11: طابور المعلقة (صفحات 8) + إعادة تحقق ────────────────────────────

async def _render_pending_queue(callback, user, page: int):
    lang = _lang_of(user)
    from database.manager import db_manager
    rows = await db_manager.list_pending_auto_deposits(limit=1000)
    total = len(rows)
    pages = max(1, -(-total // PAGE_SIZE))
    page = max(0, min(page, pages - 1))
    slice_ = rows[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
    kb = InlineKeyboardBuilder()
    if not slice_:
        text = get_text("tsaadm_pending_empty", lang)
    else:
        lines = []
        for d in slice_:
            lines.append(get_text(
                "tsaadm_pending_row", lang, id=d.id,
                user=esc(str(d.user_id)), amount=_fmt(d.amount_cents),
                provider=esc(d.provider),
                note=_friendly_reason(d.admin_message, lang)))
        text = "\n\n".join(lines)
    for d in slice_:
        kb.row(
            InlineKeyboardButton(
                text=get_text("btn_tsa_retry", lang),
                callback_data=TsaAdminCallback(
                    action="retry", value=str(d.id)).pack()),
            InlineKeyboardButton(
                text=get_text("btn_tsa_pending_resolve", lang),
                callback_data=TsaAdminCallback(
                    action="resolve", value=str(d.id)).pack()),
        )
    if pages > 1:
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(
                text=get_text("adm_prev_btn", lang),
                callback_data=TsaAdminCallback(
                    action="pending", value=str(page - 1)).pack()))
        if page < pages - 1:
            nav.append(InlineKeyboardButton(
                text=get_text("adm_next_btn", lang),
                callback_data=TsaAdminCallback(
                    action="pending", value=str(page + 1)).pack()))
        if nav:
            kb.row(*nav)
    kb.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=TsaAdminCallback(action="main").pack()))
    await callback.message.edit_text(
        get_text("tsaadm_pending_title", lang, count=total) + "\n\n" + text,
        reply_markup=kb.as_markup(), parse_mode="HTML")


@router.callback_query(TsaAdminCallback.filter(F.action == "pending"))
async def tsa_pending_queue(callback: CallbackQuery, callback_data: TsaAdminCallback, user):
    try:
        page = int(callback_data.value or 0)
    except (TypeError, ValueError):
        page = 0
    await _render_pending_queue(callback, user, page)
    await callback.answer()


@router.callback_query(TsaAdminCallback.filter(F.action == "resolve"))
async def tsa_pending_resolve(callback: CallbackQuery, callback_data: TsaAdminCallback, user):
    """[زر 12 من خريطة اللوحة] «⚖️ أزرار الحسم» — يحوّل الرسالة لعرض أزرار
    الاعتماد القائمة (get_deposit_verification_keyboard) — نفس أزرار اليوم."""
    lang = _lang_of(user)
    from database.manager import db_manager
    deposit = await db_manager.get_pending_deposit(int(callback_data.value or 0))
    if not deposit or deposit.status != DepositStatus.PENDING:
        await callback.answer(get_text("wallet_deposit_not_found_or_processed", lang),
                              show_alert=True)
        return
    await callback.message.edit_reply_markup(
        reply_markup=get_deposit_verification_keyboard(
            deposit.id, int(deposit.amount_cents or 0), lang))
    await callback.answer()


@router.callback_query(TsaAdminCallback.filter(F.action == "retry"))
async def tsa_pending_retry(callback: CallbackQuery, callback_data: TsaAdminCallback, user):
    """[زر «إعادة تحقق»] يستدعي verify_and_credit تحت advisory ‏0x75A1 نفسه
    (يستبعد مع مهمة reconcile — لا تنفيذ مزدوج)."""
    lang = _lang_of(user)
    from database.manager import db_manager

    async def _do():
        deposit = await db_manager.get_pending_deposit(int(callback_data.value or 0))
        if not deposit or deposit.status != DepositStatus.PENDING:
            return get_text("wallet_deposit_not_found_or_processed", lang)
        bot: Bot = callback.bot
        user_row = await db_manager.get_user(deposit.user_id)
        result = await deposit_auto_service.verify_and_credit(
            deposit, str(deposit.admin_message or ""), user_row, bot=bot, attempt=1)
        return result.outcome

    outcome = await with_advisory_lock(TSA_RECONCILE_LOCK_KEY, _do)
    if outcome is None:
        outcome = "BUSY"
    await db_audit_retry(callback.from_user.id, callback_data.value, outcome)
    await callback.answer(get_text(
        "tsaadm_retry_done", lang, id=int(callback_data.value or 0),
        result=str(outcome)))


async def db_audit_retry(admin_id: int, deposit_id, outcome: str) -> None:
    from database.manager import db_manager
    await db_manager.add_audit_log(
        admin_id=int(admin_id), action="TSA_PENDING_RETRY",
        target_type="DEPOSIT", target_id=str(deposit_id),
        details=f"إعادة تحقق يدوي: {outcome}")


# ── زر 12: طابور «مُتحقَّق مسبقاً» (سقف/قديم/EUR/الظل) ─────────────────────────

async def _render_review_queue(callback, user, page: int):
    lang = _lang_of(user)
    from database.manager import db_manager
    rows = await db_manager.list_pending_auto_deposits(limit=1000)
    review = [d for d in rows
              if d.admin_message and str(d.admin_message).startswith(("TSAV|", "UNDERPAID|"))]
    total = len(review)
    pages = max(1, -(-total // PAGE_SIZE))
    page = max(0, min(page, pages - 1))
    slice_ = review[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
    kb = InlineKeyboardBuilder()
    if not slice_:
        text = get_text("tsaadm_review_queue_empty", lang)
    else:
        lines = []
        for d in slice_:
            reason = _friendly_reason(d.admin_message, lang)
            lines.append(get_text(
                "tsaadm_review_queue_row", lang, id=d.id,
                user=esc(str(d.user_id)), amount=_fmt(d.amount_cents),
                reason=reason, detail=""))
        text = "\n\n".join(lines)
    for d in slice_:
        kb.row(InlineKeyboardButton(
            text=get_text("btn_tsa_pending_resolve", lang),
            callback_data=TsaAdminCallback(
                action="resolve", value=str(d.id)).pack()))
    if pages > 1:
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(
                text=get_text("adm_prev_btn", lang),
                callback_data=TsaAdminCallback(
                    action="review", value=str(page - 1)).pack()))
        if page < pages - 1:
            nav.append(InlineKeyboardButton(
                text=get_text("adm_next_btn", lang),
                callback_data=TsaAdminCallback(
                    action="review", value=str(page + 1)).pack()))
        if nav:
            kb.row(*nav)
    kb.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=TsaAdminCallback(action="main").pack()))
    await callback.message.edit_text(
        get_text("tsaadm_review_queue_title", lang, count=total) + "\n\n" + text,
        reply_markup=kb.as_markup(), parse_mode="HTML")


@router.callback_query(TsaAdminCallback.filter(F.action == "review"))
async def tsa_review_queue(callback: CallbackQuery, callback_data: TsaAdminCallback, user):
    try:
        page = int(callback_data.value or 0)
    except (TypeError, ValueError):
        page = 0
    await _render_review_queue(callback, user, page)
    await callback.answer()


# ── [16-9] قائمة «قيد الانتظار الكريبتو» (حي/منتهي) + Underpaid ─────────────

@router.callback_query(TsaAdminCallback.filter(F.action == "crypto_list"))
async def tsa_crypto_list(callback: CallbackQuery, callback_data: TsaAdminCallback, user):
    """عناوين حية بمدة متبقية + منتهية + قائمة Underpaid (قرار Manual_accept
    من لوحة TSA أو رفض — زر أزرار الحسم يعرض القائمة القائمة)."""
    lang = _lang_of(user)
    from database.manager import db_manager
    rows = await db_manager.list_pending_auto_deposits(limit=1000)
    crypto_rows = [d for d in rows if d.provider == "tsa_crypto"]
    now = datetime.now(timezone.utc)
    lines = []
    kb = InlineKeyboardBuilder()
    for d in crypto_rows:
        minutes = ""
        if d.expires_at:
            try:
                exp = d.expires_at
                if isinstance(exp, str):
                    from dateutil import parser as _dp
                    exp = _dp.parse(exp)
                if exp.tzinfo is None:
                    exp = exp.replace(tzinfo=timezone.utc)
                mins = int((exp - now).total_seconds() // 60)
                minutes = (get_text("my_deposits_expiry_note", lang, minutes=mins)
                           if mins > 0 else "⛔")
            except Exception:
                minutes = ""
        lines.append(f"#{d.id} · {esc(str(d.crypto_address or '')[:20])}… · {minutes}")
        kb.row(InlineKeyboardButton(
            text=get_text("btn_tsa_pending_resolve", lang),
            callback_data=TsaAdminCallback(
                action="resolve", value=str(d.id)).pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=TsaAdminCallback(action="main").pack()))
    await callback.message.edit_text(
        get_text("tsaadm_pending_title", lang, count=len(crypto_rows)) +
        "\n\n" + ("\n".join(lines) if lines else
                  get_text("tsaadm_pending_empty", lang)),
        reply_markup=kb.as_markup(), parse_mode="HTML")
    await callback.answer()


# ── [18-ز / RUNTIME-FIX-3] مدخل طابور السحب ──────────────────────────────────
# كان هنا معالج ثانٍ لـ action="wd" (tsa_wd_entry) بلا callback.answer — **مكرر**
# مع admin_withdraw.wd_entry_from_tsa المسجّل بعده؛ المعالج الأول المسجّل
# كان يفوز بالكولباك والثاني يبقى كوداً ميتاً. حُذف المكرر: المعالج الوحيد
# الآن هو admin_withdraw.wd_entry_from_tsa (يجيب الكولباك صراحةً ويعرض
# الطابور بنفس دالة العرض المشتركة wd_admin_queue).
