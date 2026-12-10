"""modules/admin/handlers/admin_pay_queues.py — طوابير لوحة TSA والمقاييس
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
    # [V19/PHASE_2/D-5] صفوف «أقل من الحد الأدنى للتلقائي»
    "min_auto": "tsaadm_reason_underpaid_min",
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


@router.callback_query(TsaAdminCallback.filter(F.action == "health"))
async def tsa_health(callback: CallbackQuery, callback_data: TsaAdminCallback, user):
    """زر 10 (جديد v2): probe حي → tsaadm_health_ok (user+limit) أو _fail.
    [V18/PHASE_7/D-3] probe عبر **الواجهة** حصراً (get_payment_provider →
    provider.probe — لا عميل TSA مباشر): يعمل للمزوّد النشط أياً كان."""
    lang = _lang_of(user)
    try:
        from services.payments import get_payment_provider
        provider = await get_payment_provider()
        status = await provider.probe()
        await callback.answer(get_text(
            "tsaadm_health_ok", lang,
            user=esc(str(status.display_name or status.uid)[:40]),
            limit=str(status.max_linked_accounts)), show_alert=True)
    except Exception as exc:
        logger.error("payments: فشل فحص الاتصال: %s", exc)
        # [V18.1/F4-1] reason مهروّب — قصّ غير آمن على نص خام كان يمرر
        # كيانات HTML إلى التنبيه (نمط حادثة الحساب المحذوف)
        from utils.security import esc as _esc
        await callback.answer(get_text(
            "tsaadm_health_fail", lang, reason=_esc(str(exc)[:120])),
            show_alert=True)


# ── زر 11: طابور المعلقة (تصنيف V14) + إعادة تحقق ──────────────────────────

def _row_category(d) -> str:
    """[V14-QUEUE-SPLIT] صنف صف الإيداع التلقائي المعلق:

    * ``review``: مُتحقَّق مسبقاً/قرار مطلوب (علامة TSAV/UNDERPAID/AMBIG —
      [V18/PHASE_4] AMBIG = غموض TXID متعدد العناصر → قرار الأدمن حصراً).
    * ``crypto``: [V18/PHASE_4] صفوف tsa_crypto التاريخية فقط (لا جديدة
      بعد هدم white-label) — تُعرض للعلم لا للقرار.
    * ``waiting``: قُدِّم رقم عملية (علامة TXTRY) — المصالحة تعيد التحقق
      تلقائياً كل 60ث؛ لا شيء مطلوب من الأدمن الآن.
    * ``journey``: الزبون أدخل المبلغ فقط — **لا شيء مطلوب منك إطلاقاً**
      (كانت هذه «القيد الانتظار الوهمية» التي تربك الأدمن — بلاغ المالك).
    """
    marker = str(getattr(d, "admin_message", None) or "")
    if marker.startswith(("TSAV|", "UNDERPAID|", "AMBIG|")):
        return "review"
    if str(getattr(d, "provider", "") or "") == "tsa_crypto":
        return "crypto"
    if marker.startswith("TXTRY|"):
        return "waiting"
    return "journey"


def _tx_of_marker(d) -> str:
    """[V14-RETRY-FIX] رقم العملية الحقيقي من العلامة — كان الزر يمرر نص
    العلامة كاملاً (``TSAV|over_cap|5000``) كرقم عملية للـAPI فيفشل
    حتماً. TXTRY|{tx} أو TSAV|reason|detail|{tx} أو UNDERPAID|...|{tx}
    ([V19/PHASE_2]: نفس موضع الرابع لعلامات UNDERPAID|min_auto).
    [V20-P5/D-5] التحليل يصير ``split("|")[1]`` — العلامة امتدت بعدّاد
    NF{n} فالحقل الثاني حصراً هو الرقم (قطعتان أو ثلاث يُعطيان نفسه)."""
    marker = str(getattr(d, "admin_message", None) or "")
    if marker.startswith("TXTRY|"):
        parts = marker.split("|")
        return (parts[1][:64] if len(parts) >= 2 else "")
    if marker.startswith(("TSAV|", "UNDERPAID|")):
        parts = marker.split("|")
        return (parts[3][:64] if len(parts) > 3 else "")
    return ""


def _nf_count_of_marker(d) -> int:
    """[V20-P5/D-5 — O-7] عدّاد إخفاقات find_tx الصريحة من علامة الصف
    (``TXTRY|{tx}|NF{n}``) — 0 للعلامات بلا عدّاد (قطعتان/بلا علامة):
    رؤية الأدمن لسبب اختفاء الصف القادم من تبويب «تحقق تلقائي»."""
    marker = str(getattr(d, "admin_message", None) or "")
    if marker.startswith("TXTRY|"):
        parts = marker.split("|")
        if len(parts) >= 3 and parts[2].startswith("NF"):
            try:
                return int(parts[2][2:])
            except (ValueError, IndexError):
                return 0
    return 0


def _age_of(d, lang: str) -> str:
    """[V15-QUEUE-AGE] عمر صف الإيداع بصيغة بشرية («قبل 12 د» / «قبل 3 س»)
    من ``created_at`` — نضج الطابور للمشغّل بلا فتح قاعدة بيانات (طلب
    المالك: «تحسين متابعة المسارات والفشل والطلبات»)."""
    created = getattr(d, "created_at", None)
    if not created:
        return "—"
    try:
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        minutes = int((datetime.now(timezone.utc) - created).total_seconds() // 60)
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


@router.callback_query(TsaAdminCallback.filter(F.action == "close_journey"))
async def tsa_pending_close_journey(callback: CallbackQuery, callback_data: TsaAdminCallback, user):
    """[V14-QUEUE-SPLIT] إغلاق إداري لرحلة إيداع جارية متروكة: رفض نظامي
    (لم يُقدَّم رقم عملية — لم يُحرَّك أي مال) + توثيق. الزبون يبدأ رحلة
    جديدة إن شاء — الصف يُعاد إنشاؤه تلقائياً عند إدخاله مبلغاً جديداً."""
    lang = _lang_of(user)
    from database.manager import db_manager
    deposit_id = int(callback_data.value or 0)
    deposit = await db_manager.get_pending_deposit(deposit_id)
    if not deposit or deposit.status != DepositStatus.PENDING:
        await callback.answer(get_text(
            "wallet_deposit_not_found_or_processed", lang), show_alert=True)
        return
    if _row_category(deposit) != "journey":
        await callback.answer(get_text("tsaadm_close_journey_wrong_type", lang),
                              show_alert=True)
        return
    ok = await db_manager.reject_deposit_system(
        deposit_id, "tsa_journey_closed_by_admin")
    if ok:
        await db_manager.add_audit_log(
            admin_id=callback.from_user.id, action="TSA_JOURNEY_CLOSED",
            target_type="DEPOSIT", target_id=str(deposit_id),
            details="إغلاق رحلة إيداع متروكة من لوحة الأدمن — لم يُحرَّك مال")
    await callback.answer(get_text(
        "tsaadm_journey_closed_alert", lang, id=deposit_id), show_alert=True)
    await _render_pending_queue(callback, user, "decision", 0)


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
    """[زر «إعادة تحقق» — V14-RETRY-FIX] يستدعي verify_and_credit تحت
    advisory ‏0x75A1 نفسه (يستبعد مع مهمة reconcile — لا تنفيذ مزدوج).

    رقم العملية يُستخرج من العلامة (TXTRY|{tx} أو TSAV|...|{tx}) — كان
    الزر يمرر نص العلامة **كاملاً** كرقم عملية (``TSAV|over_cap|5000``)
    فكانت كل إعادة تحقق إدارية تفشل حتماً بلا تشخيص."""
    lang = _lang_of(user)
    from database.manager import db_manager

    async def _do():
        deposit = await db_manager.get_pending_deposit(int(callback_data.value or 0))
        if not deposit or deposit.status != DepositStatus.PENDING:
            return get_text("wallet_deposit_not_found_or_processed", lang)
        tx_id = (_tx_of_marker(deposit)
                 or str(getattr(deposit, "external_tx_id", None) or ""))
        if not tx_id:
            return get_text("tsaadm_retry_no_tx", lang, id=deposit.id)
        bot: Bot = callback.bot
        user_row = await db_manager.get_user(deposit.user_id)
        # [TH-4-FIX] حساب التناوب المحفوظ على الصف — كان الزر يتحقق على الحساب
        # الرئيسي فكانت إعادة التحقق تفشل لكل إيداع دُفع في حساب إضافي.
        row_gsm = str(getattr(deposit, "provider_gsm", None) or "").strip() or None
        result = await deposit_auto_service.verify_and_credit(
            deposit, tx_id, user_row, bot=bot, attempt=1, gsm=row_gsm)
        return result.outcome

    outcome = await with_advisory_lock(TSA_RECONCILE_LOCK_KEY, _do)
    if outcome is None:
        outcome = "BUSY"
    await db_audit_retry(callback.from_user.id, callback_data.value, outcome)
    await callback.answer(get_text(
        "tsaadm_retry_done", lang, id=int(callback_data.value or 0),
        result=str(outcome)), show_alert=True)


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


# [V18 / PHASE_4 / D-7] قسم «قيد الانتظار الكريبتو» (16-9) حُذف مع
# white-label — لا عناوين مؤقتة ولا Underpaid في V18 (رحلة TXID بلا
# انتهاء صلاحية أصلاً).


# [V18 / PHASE_1 / O-1] قسم مدخل طابور السحب (تعليقات تاريخية 18-ز)
# حُذف نهائياً — طابور السحب كله في admin_withdraw.py الذي حُذف مع الميزة.

# ── [V15-SPLIT] شاشة الأرصدة فُصلت إلى admin_pay_balances.py (كان الملف
# فوق حد الـ500) — إعادة تصدير للأسماء القديمة (مستوردون قائمون:
# test_v7 يستدعي tsa_balances مباشرة) + توصيل راوترها (عرف admin_pay_accounts).
# [V19/PHASE_6] التبويبات والبطاقات الجديدة فُصلت إلى
# admin_pay_queue_tabs.py (حد الـ500 — عرف V10-SPLIT) وتُوصل هنا.
from modules.admin.handlers import admin_pay_queue_tabs  # noqa: E402
from modules.admin.handlers.admin_pay_queue_tabs import (  # noqa: E402,F401
    _render_pending_queue,
    tsa_bulk_close_journeys,
    tsa_pending_queue,
)
router.include_router(admin_pay_queue_tabs.router)
from modules.admin.handlers import admin_pay_balances  # noqa: E402
from modules.admin.handlers.admin_pay_balances import (  # noqa: E402,F401
    _classify_balance_error,
    _read_balances,
    _render_balances,
    tsa_balances,
    tsa_refresh_balances,
)
router.include_router(admin_pay_balances.router)

# [V18/PHASE_6-7] شاشات أدمن الشحن (الطابور + الحسم اليدوي + الفئات) —
# فُصلت هنا احتراماً لحد الـ500 (عرف «ملف جديد في موديولها») وتوصل من
# هنا (نمط admin_pay_balances) — تستخدم TsaAdminCallback نفسه فلا سجل
# جديد في خريطة صلاحيات الميدلوير (tsaadm: → manage_store قائمة).
from modules.admin.handlers import admin_recharge  # noqa: E402
router.include_router(admin_recharge.router)
