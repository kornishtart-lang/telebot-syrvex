"""modules/wallet/handlers/wallet_history.py — «🧾 معاملاتي» + «💳 إيداعاتي»
[PLAN_TSA v2.0 / PHASE_17 — 17-1/17-2].

قراءة فقط (0 with_for_update — عرف order_query_service): آخر 20 سجلاً من
FinancialLog بترقيم صفحات + الفلاتر الأربعة (الكل/إيداعات/مشتريات/
استردادات — الاشتراك بحسب نوع السجل) + فحص الملكية داخل المعالج
(log.user_id == user.telegram_id — عرف my_order القائم).

«إيداعاتي» (W-3): صفوف PendingDeposit (PENDING بشارة «قيد المعالجة» +
صلاحية عنوان الكريبتو + إعادة عرض crypto_address من الصف — هذا سبب عمود
D-4) بلا أي نداء جديد للمزوّد.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from aiogram import F, Router
from aiogram.types import CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.types import InlineKeyboardButton

from database.constants import DepositStatus, PROVIDER_DISPLAY_NAMES
from utils.callback_factories import WalletCallback, WalletHistoryCallback
from utils.money import format_cents_as_usd
from utils.security import esc
from utils.translations import get_text

router = Router()
logger = logging.getLogger(__name__)

PAGE_SIZE = 20          # آخر 20 سجلاً بالصفحة (خطة §9 W-2)
_DEPOSIT_TYPES = ("DEPOSIT", "DEPOSIT_APPROVED")
_PURCHASE_TYPES = ("PURCHASE", "CART_PURCHASE")
_REFUND_TYPES = ("REFUND", "REFUND")


def _lang_of(user) -> str:
    from config.settings import DEFAULT_LANGUAGE
    return user.language if user and user.language else DEFAULT_LANGUAGE


def _rel_date(dt, lang: str) -> str:
    """[V7-UX] تاريخ مضغوط مفهوم: اليوم/أمس (مفتاحا i18n) ثم dd/mm/yy —
    كان "+Nd" مغلقاً على "·" لكل حدث اليوم (سجل بلا أي تاريخ قابل
    للقراءة — شكوى المشغّل البصرية)."""
    if not dt:
        return ""
    try:
        from dateutil import parser as _dp
        if isinstance(dt, str):
            dt = _dp.parse(dt)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        age = datetime.now(timezone.utc) - dt
        if age.total_seconds() < 86400:
            return get_text("wh_today", lang)
        if age.total_seconds() < 172800:
            return get_text("wh_yesterday", lang)
        return f"{dt.day:02d}/{dt.month:02d}/{dt.year % 100:02d}"
    except Exception:
        return ""


def _sanitize_reason(reason: str) -> str:
    """[V20-P4/D-9 قراءةً — بلاغ C6] تعقيم عرضي لأي كود مزوّد خام
    (tsa_sham/tsa_syriatel/…) مخزَّن في أسباب سجلات الإنتاج القديمة —
    بيانات القديم تُنظَّف **عند العرض** لا بترحيل (D-11: صفر ترحيلات
    V20) — نفس خريطة الأسماء الودّية التي تكتب بها المستودع (مصدر واحد)."""
    out = str(reason or "")
    for code, display in PROVIDER_DISPLAY_NAMES.items():
        if code in out:
            out = out.replace(code, display)
    return out


def _row_line(log, lang: str) -> str:
    """صف عرض موحّد: أيقونة + مبلغ منسق + تاريخ نسبي (خطة W-2).
    [V7-UX] سبب السجل (reason) للمشتريات/التسويات — كان الصف بلا أي
    تفصيل يميّز معاملة عن أخرى.
    [V20-P4/D-10 — O-6 «معاملاتي غير جيد نظرياً»] سطر السياق 💬 يُعرض
    **لكل الأنواع عند وجود السبب** (طلب # · عملية # · المنتج — من reason
    القائم المخزَّن أصلاً؛ كان يُعرض للتسويات فقط) · [D-9] السبب يُعقَّم
    عرضياً من أي كود مزوّد خام تاريخي قبل العرض."""
    amount = format_cents_as_usd(abs(int(log.amount or 0)))
    date = _rel_date(log.created_at, lang)
    reason = esc(_sanitize_reason(
        str(getattr(log, "reason", "") or ""))[:120])
    t = str(getattr(log.type, "value", log.type) or "")
    if t in _DEPOSIT_TYPES:
        line = get_text("wh_row_deposit", lang, amount=amount, date=date)
    elif t in _REFUND_TYPES:
        line = get_text("wh_row_refund", lang, amount=amount, date=date)
    elif t in _PURCHASE_TYPES:
        line = get_text("wh_row_purchase", lang, amount=amount, date=date)
    else:
        sign = "+" if int(log.amount or 0) >= 0 else "−"
        line = get_text(
            "wh_row_adjust", lang, sign=sign, amount=amount, date=date)
    return line if not reason else line + "\n💬 " + reason


def _history_kb(page: int, pages: int, flt: str, lang: str):
    """فلاتر + ترقيم + رجوع (أزرار btn_prev/btn_next القائمة)."""
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(
            text=get_text("wh_filter_all", lang) + (" ✅" if flt == "all" else ""),
            callback_data=WalletHistoryCallback(page=0, flt="all").pack()),
        InlineKeyboardButton(
            text=get_text("wh_filter_deposits", lang) + (" ✅" if flt == "deposits" else ""),
            callback_data=WalletHistoryCallback(page=0, flt="deposits").pack()),
    )
    kb.row(
        InlineKeyboardButton(
            text=get_text("wh_filter_purchases", lang) + (" ✅" if flt == "purchases" else ""),
            callback_data=WalletHistoryCallback(page=0, flt="purchases").pack()),
        InlineKeyboardButton(
            text=get_text("wh_filter_refunds", lang) + (" ✅" if flt == "refunds" else ""),
            callback_data=WalletHistoryCallback(page=0, flt="refunds").pack()),
    )
    if pages > 1:
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(
                text=get_text("btn_prev", lang),
                callback_data=WalletHistoryCallback(
                    page=page - 1, flt=flt).pack()))
        if page < pages - 1:
            nav.append(InlineKeyboardButton(
                text=get_text("btn_next", lang),
                callback_data=WalletHistoryCallback(
                    page=page + 1, flt=flt).pack()))
        if nav:
            kb.row(*nav)
    kb.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=WalletCallback(action="main").pack()))
    return kb.as_markup()


async def _fetch_history(user_id: int, flt: str, page: int):
    """[17-4] تجميع معاملات المستخدم بفلترة — الفهرس القائم
    (user_id, created_at) بلا فهارس جديدة (قراءة فقط)."""
    from sqlalchemy import select
    from database.manager import db_manager
    from database.models import FinancialLog

    types = None
    if flt == "deposits":
        types = _DEPOSIT_TYPES
    elif flt == "purchases":
        types = _PURCHASE_TYPES
    elif flt == "refunds":
        types = _REFUND_TYPES
    async with db_manager.get_session() as session:
        base = select(FinancialLog).where(FinancialLog.user_id == int(user_id))
        if types:
            base = base.where(FinancialLog.type.in_(types))
        rows = list((await session.execute(
            base.order_by(FinancialLog.id.desc())
            .offset(page * PAGE_SIZE).limit(PAGE_SIZE))).scalars().all())
        total_q = select(FinancialLog.id).where(FinancialLog.user_id == int(user_id))
        if types:
            total_q = total_q.where(FinancialLog.type.in_(types))
        total = len(list((await session.execute(total_q)).scalars().all()))
    return rows, max(1, -(-total // PAGE_SIZE))


@router.callback_query(WalletHistoryCallback.filter())
async def wallet_history_screen(callback: CallbackQuery, callback_data: WalletHistoryCallback, user):
    """[W-2] «معاملاتي» — آخر 20 سجلاً بترقيم + الفلاتر الأربعة."""
    lang = _lang_of(user)
    try:
        # فحص الملكية داخل المعالج: السجل يعود لمالك الحساب حصراً
        rows, pages = await _fetch_history(
            user.telegram_id, str(callback_data.flt or "all"),
            max(0, int(callback_data.page or 0)))
        page = max(0, int(callback_data.page or 0))
        flt = str(callback_data.flt or "all")
        if not rows:
            # [V21.1/FIX-T1 — بلاغ ميداني: «تكود» في معاملاتي] العنوان
            # wh_title وصفوف wh_row_* تحمل <b> — بلا parse_mode تُعرض الوسوم
            # كنص خام أمام الزبون (بينما my_deposits_screen يمررها). توحيد.
            await callback.message.edit_text(
                get_text("wh_title", lang, count=PAGE_SIZE) + "\n\n" +
                get_text("wh_empty", lang),
                reply_markup=_history_kb(page, pages, flt, lang),
                parse_mode="HTML")
            await callback.answer()
            return
        lines = [_row_line(r, lang) for r in rows]
        text = (get_text("wh_title", lang, count=PAGE_SIZE) + "\n\n"
                + "\n".join(lines) + "\n\n"
                + get_text("wh_page_nav", lang, page=page + 1, pages=pages))
        await callback.message.edit_text(
            text, reply_markup=_history_kb(page, pages, flt, lang),
            parse_mode="HTML")
        await callback.answer()
    except Exception as e:
        logger.error("Error in wallet_history_screen: %s", e)
        await callback.answer(get_text("err_generic_short", lang))


@router.callback_query(WalletCallback.filter(F.action == "my_deposits"))
async def my_deposits_screen(callback: CallbackQuery, user):
    """[W-3] «إيداعاتي» — حالة كل طلب: PENDING بشارة «قيد المعالجة» + مدة
    صلاحية عنوان الكريبتو (مع إعادة عرض crypto_address من الصف — C-4/D-4)
    + سجل COMPLETED/REJECTED."""
    lang = _lang_of(user)
    try:
        from sqlalchemy import select
        from database.manager import db_manager
        from database.models import PendingDeposit

        async with db_manager.get_session() as session:
            stmt = (select(PendingDeposit)
                    .where(PendingDeposit.user_id == user.telegram_id)
                    .order_by(PendingDeposit.id.desc()).limit(20))
            deposits = list((await session.execute(stmt)).scalars().all())
        if not deposits:
            text = get_text("my_deposits_title", lang) + "\n\n" + get_text("wh_empty", lang)
        else:
            lines = []
            for d in deposits:
                amount = format_cents_as_usd(int(d.amount_cents or 0))
                method = esc(str(d.method_name or ""))[:40]
                date = _rel_date(getattr(d, "created_at", None), lang)
                if d.status == DepositStatus.PENDING:
                    # [V18/PHASE_5] عرض صلاحية عنوان الكريبتو حُذف مع عمودي
                    # white-label (track_id/expires_at — 0017): لا عناوين مؤقتة.
                    lines.append(get_text(
                        "my_deposits_pending", lang,
                        id=d.id, amount=amount, method=method,
                        date=date, expiry_note=""))
                else:
                    icon = "✅" if d.status == DepositStatus.COMPLETED else "❌"
                    lines.append(
                        f"{icon} #{d.id} · <b>{amount}$</b> · {method} · {date}")
            text = get_text("my_deposits_title", lang) + "\n\n" + "\n".join(lines)
        kb = InlineKeyboardBuilder()
        # [V7-UX] الرجوع من «إيداعاتي» إلى المحفظة (كان يقفز إلى «معاملاتي»
        # بفلتر الإيداعات — مخرج مربك من شاشة حالة الطلبات).
        kb.row(InlineKeyboardButton(
            text=get_text("btn_back", lang),
            callback_data=WalletCallback(action="main").pack()))
        await callback.message.edit_text(text, reply_markup=kb.as_markup(), parse_mode="HTML")
        await callback.answer()
    except Exception as e:
        logger.error("Error in my_deposits_screen: %s", e)
        await callback.answer(get_text("err_generic_short", lang))
