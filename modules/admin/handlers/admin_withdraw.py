"""modules/admin/handlers/admin_withdraw.py — طابور سحب الأدمن
[PLAN_TSA v2.0 / PHASE_18 — 18-ز / ADR-0025].

خريطة الأزرار (دخول اللوحة: زر [💱 السحب] داخل لوحة TSA — صلاحية manage_store،
والأفعال المالية تعاد فحصها داخلياً manage_users — نمط FINAL-FIX MOD-005):
  صف طلب wdadm_row · [✅ اعتماد وتنفيذ] (شاشة تأكيد ثم wdadm:do_approve) ·
  [❌ رفض واسترداد] (تأكيد ثم wdadm:do_reject) · [🔍 تحقق صادر] (شرطي:
  PROCESSING) · ◀️/▶️ ترقيم صفحات 8.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder

from services import payout_service
from services.settings_service import settings_service
from utils.callback_factories import TsaAdminCallback, WdAdminCallback
from utils.money import format_cents_as_usd
from utils.security import esc
from utils.translations import get_text

router = Router()
logger = logging.getLogger(__name__)

PAGE_SIZE = 8  # PENDING_PAGE_SIZE


def _lang_of(user) -> str:
    from config.settings import DEFAULT_LANGUAGE
    return user.language if user and user.language else DEFAULT_LANGUAGE


def _fmt(cents) -> str:
    return format_cents_as_usd(cents)


async def _pending_withdrawals():
    from sqlalchemy import select
    from database.manager import db_manager
    from database.models import WithdrawalRequest

    async with db_manager.get_session() as session:
        stmt = (select(WithdrawalRequest)
                .where(WithdrawalRequest.status.in_(("PENDING", "PROCESSING")))
                .order_by(WithdrawalRequest.id.asc()))
        return list((await session.execute(stmt)).scalars().all())


async def _get_wd(wd_id: int):
    from services.payout_service import _get_wd
    return await _get_wd(wd_id)


async def wd_admin_queue(callback: CallbackQuery, user, page: int = 0):
    """طابور السحب: صفوف الطلبات (PENDING/PROCESSING) + ترقيم صفحات 8."""
    lang = _lang_of(user)
    rows = await _pending_withdrawals()
    total = len(rows)
    pages = max(1, -(-total // PAGE_SIZE))
    page = max(0, min(page, pages - 1))
    slice_ = rows[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
    kb = InlineKeyboardBuilder()
    manual_until = await settings_service.get_payout_manual_approve_until()
    note = ""
    if manual_until:
        try:
            from dateutil import parser as _dp
            until = _dp.parse(manual_until)
            if until.tzinfo is None:
                until = until.replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) < until:
                note = "\n\n" + get_text(
                    "wdadm_manual_until_note", lang, date=manual_until[:16])
        except Exception:
            pass
    if not slice_:
        text = get_text("wdadm_queue_title", lang, count=total) + note + "\n\n" + \
            get_text("wdadm_queue_empty", lang)
    else:
        lines = []
        for wd in slice_:
            status_icon = "⏳" if wd.status == "PENDING" else "🔍"
            lines.append(get_text(
                "wdadm_row", lang, id=wd.id, user=esc(str(wd.user_id)),
                amount=_fmt(wd.amount_cents), provider=esc(wd.provider),
                destination=esc(str(wd.destination)[:40]),
                resolved_name=esc(str(wd.resolved_name or "—")),
                status=f"{status_icon} {wd.status}"))
        text = (get_text("wdadm_queue_title", lang, count=total) + note +
                "\n\n" + "\n\n".join(lines))
    for wd in slice_:
        row_btns = []
        if wd.status == "PENDING":
            row_btns.append(InlineKeyboardButton(
                text=get_text("btn_wdadm_approve", lang),
                callback_data=WdAdminCallback(
                    action="approve", value=wd.id).pack()))
        if wd.status == "PROCESSING":
            row_btns.append(InlineKeyboardButton(
                text=get_text("btn_wdadm_check", lang),
                callback_data=WdAdminCallback(
                    action="check", value=wd.id).pack()))
        if row_btns:
            kb.row(*row_btns)
        kb.row(InlineKeyboardButton(
            text=get_text("btn_wdadm_reject", lang),
            callback_data=WdAdminCallback(
                action="reject_ask", value=wd.id).pack()))
    if pages > 1:
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(
                text=get_text("adm_prev_btn", lang),
                callback_data=WdAdminCallback(
                    action="page", value=page - 1).pack()))
        if page < pages - 1:
            nav.append(InlineKeyboardButton(
                text=get_text("adm_next_btn", lang),
                callback_data=WdAdminCallback(
                    action="page", value=page + 1).pack()))
        if nav:
            kb.row(*nav)
    kb.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=TsaAdminCallback(action="main").pack()))
    await callback.message.edit_text(
        text, reply_markup=kb.as_markup(), parse_mode="HTML")


@router.callback_query(TsaAdminCallback.filter(F.action == "wd"))
async def wd_entry_from_tsa(callback: CallbackQuery, callback_data: TsaAdminCallback, user):
    await wd_admin_queue(callback, user, page=0)
    await callback.answer()


@router.callback_query(WdAdminCallback.filter(F.action == "page"))
async def wd_queue_page(callback: CallbackQuery, callback_data: WdAdminCallback, user):
    await wd_admin_queue(callback, user, page=int(callback_data.value or 0))
    await callback.answer()


@router.callback_query(WdAdminCallback.filter(F.action == "approve"))
async def wd_approve_confirm(callback: CallbackQuery, callback_data: WdAdminCallback, user):
    """شاشة تأكيد wdadm_approve_confirm قبل التنفيذ (الأفعال المالية:
    manage_users معاد فحصها داخلياً — نمط FINAL-FIX MOD-005)."""
    lang = _lang_of(user)
    if not _has_manage_users(user):
        return await callback.answer(get_text("err_no_permission", lang),
                                     show_alert=True)
    wd = await _get_wd(int(callback_data.value or 0))
    if not wd or wd.status != "PENDING":
        return await callback.answer(
            get_text("wdadm_queue_empty", lang), show_alert=True)
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text=get_text("btn_wdadm_approve", lang),
        callback_data=WdAdminCallback(
            action="do_approve", value=wd.id).pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data=TsaAdminCallback(action="wd").pack()))
    await callback.message.edit_text(
        get_text("wdadm_approve_confirm", lang, id=wd.id,
                 user=esc(str(wd.user_id)), amount=_fmt(wd.amount_cents),
                 destination=esc(str(wd.destination)),
                 resolved_name=esc(str(wd.resolved_name or "—"))),
        reply_markup=kb.as_markup(), parse_mode="HTML")
    await callback.answer()


def _has_manage_users(user) -> bool:
    from services.permission_service import permission_service
    return permission_service.has_permission(user.role, "manage_users")


@router.callback_query(WdAdminCallback.filter(F.action == "do_approve"))
async def wd_approve_execute(callback: CallbackQuery, callback_data: WdAdminCallback,
                             user, state: FSMContext = None):
    """يطلق مسار التنفيذ 18-هـ[3+] (نافذة E8) — AuditLog(WD_APPROVED)."""
    lang = _lang_of(user)
    if not _has_manage_users(user):
        return await callback.answer(get_text("err_no_permission", lang),
                                     show_alert=True)
    wd_id = int(callback_data.value or 0)
    from database.manager import db_manager
    await db_manager.add_audit_log(
        admin_id=user.telegram_id, action="WD_APPROVED",
        target_type="WITHDRAWAL", target_id=str(wd_id),
        details="اعتماد أدمن وتنفيذ سحب")
    bot: Bot = callback.bot
    result = await payout_service.execute_withdrawal(wd_id, bot=bot)
    await callback.answer(str(result.outcome), show_alert=True)
    await wd_admin_queue(callback, user, page=0)


@router.callback_query(WdAdminCallback.filter(F.action == "reject_ask"))
async def wd_reject_ask(callback: CallbackQuery, callback_data: WdAdminCallback, user):
    lang = _lang_of(user)
    if not _has_manage_users(user):
        return await callback.answer(get_text("err_no_permission", lang),
                                     show_alert=True)
    wd = await _get_wd(int(callback_data.value or 0))
    if not wd or wd.status != "PENDING":
        return await callback.answer(
            get_text("wdadm_queue_empty", lang), show_alert=True)
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text=get_text("btn_wdadm_reject", lang),
        callback_data=WdAdminCallback(
            action="do_reject", value=wd.id).pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data=TsaAdminCallback(action="wd").pack()))
    await callback.message.edit_text(
        get_text("wdadm_approve_confirm", lang, id=wd.id,
                 user=esc(str(wd.user_id)), amount=_fmt(wd.amount_cents),
                 destination=esc(str(wd.destination)),
                 resolved_name=esc(str(wd.resolved_name or "—"))),
        reply_markup=kb.as_markup(), parse_mode="HTML")
    await callback.answer()


@router.callback_query(WdAdminCallback.filter(F.action == "do_reject"))
async def wd_reject_execute(callback: CallbackQuery, callback_data: WdAdminCallback,
                            user, state: FSMContext = None):
    """[6] رفض + استرداد E4 + إشعار المستخدم."""
    lang = _lang_of(user)
    if not _has_manage_users(user):
        return await callback.answer(get_text("err_no_permission", lang),
                                     show_alert=True)
    bot: Bot = callback.bot
    result = await payout_service.admin_reject_withdrawal(
        int(callback_data.value or 0), user.telegram_id, bot=bot)
    if result.outcome == payout_service.PO_REJECTED:
        await callback.answer(
            get_text("wdadm_rejected", lang, id=result.wd_id), show_alert=True)
    else:
        await callback.answer(str(result.outcome), show_alert=True)
    await wd_admin_queue(callback, user, page=0)


@router.callback_query(WdAdminCallback.filter(F.action == "check"))
async def wd_check_outgoing(callback: CallbackQuery, callback_data: WdAdminCallback,
                            user, state: FSMContext = None):
    """[زر 🔍 تحقق صادر] (شرطي: صف PROCESSING) — find_outgoing_tx: صادرة
    مؤكدة → COMPLETED بمرجع / لا أثر → عرض النتيجة (لا يسترد ذاتياً)."""
    lang = _lang_of(user)
    if not _has_manage_users(user):
        return await callback.answer(get_text("err_no_permission", lang),
                                     show_alert=True)
    bot: Bot = callback.bot
    result = await payout_service.check_outgoing(
        int(callback_data.value or 0), bot=bot)
    await callback.answer(str(result.outcome), show_alert=True)
    await wd_admin_queue(callback, user, page=0)
