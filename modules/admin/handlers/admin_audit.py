"""
modules/admin/handlers/admin_audit.py — سجل العمليات الإدارية.

[P3-V2 / AD-3] الشاشة كانت موجودة بلا أي مصدِّر: لا زر يصدر `adm_audit`
ولا أمر /audit له معالج — كل كتابات AuditLog الجادة كان يستحيل على أي
أدمن رؤيتها (AD-04: ميزة امتثال ميتة). الآن: زر «📋 سجل العمليات» في
اللوحة الرئيسية (view_audit_logs) + ترقيم 20/صفحة بنمط adm_ords
(‎`adm_audit_p{page}`) + زر الإحصائيات كما كان.
"""

import logging
from html import escape

from aiogram import Router, types, F
from aiogram.types import InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder

from services.audit_service import audit_service
from database.models import User
from services.permission_service import permission_service
from utils.translations import get_text, get_user_language

router = Router()
logger = logging.getLogger(__name__)

# حجم صفحة سجل العمليات — نفس نمط ترقيم اللوحة القائم (adm_ords).
AUDIT_PAGE_SIZE = 20


def _audit_keyboard(lang: str, page: int, pages: int):
    """كيبورد الشاشة: إحصائيات + تنقل سابق/تالي (نمط adm_ords) + رجوع."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("adm_audit_stats_btn", lang),
        callback_data="adm_audit_stats"))
    if pages > 1:
        nav_row = []
        if page > 0:
            nav_row.append(InlineKeyboardButton(
                text=get_text("btn_prev", lang),
                callback_data=f"adm_audit_p{page - 1}"))
        nav_row.append(InlineKeyboardButton(
            text=f"{page + 1}/{pages}",
            callback_data=f"adm_audit_p{page}"))
        if page + 1 < pages:
            nav_row.append(InlineKeyboardButton(
                text=get_text("btn_next", lang),
                callback_data=f"adm_audit_p{page + 1}"))
        builder.row(*nav_row)
    from utils.callback_factories import AdminMenuCallback
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=AdminMenuCallback(action="main").pack()))
    return builder.as_markup()


async def _render_audit_page(callback: types.CallbackQuery, user: User,
                             page: int):
    """عرض صفحة من سجل العمليات (المنطق المشترك لعاملي الشاشة)."""
    lang = get_user_language(user)
    if not permission_service.has_permission(user.role, "view_audit_logs"):
        return await callback.answer(
            get_text("adm_audit_no_permission", lang), show_alert=True)

    logs, total = await audit_service.get_audit_logs_page(
        page, AUDIT_PAGE_SIZE)
    pages = max((total + AUDIT_PAGE_SIZE - 1) // AUDIT_PAGE_SIZE, 1)
    if page >= pages:
        page = pages - 1
        logs, total = await audit_service.get_audit_logs_page(
            page, AUDIT_PAGE_SIZE)

    if not logs:
        await callback.message.edit_text(
            get_text("adm_audit_no_logs", lang),
            reply_markup=_audit_keyboard(lang, page, pages),
            parse_mode="HTML"
        )
        await callback.answer()
        return

    text = get_text("adm_audit_title", lang,
                    total=total, page=page + 1, pages=pages) + "\n\n"
    for log in logs:
        admin_id   = log.admin_id
        action     = log.action
        details    = log.details or ""
        created_at = log.created_at

        text += f"🔹 <code>{escape(str(action))}</code>\n"
        text += f"   👤 Admin: <code>{escape(str(admin_id))}</code>\n"
        if details:
            text += f"   📄 {escape(str(details)[:50])}\n"
        text += f"   ⏰ <code>{escape(str(created_at))}</code>\n\n"

    await callback.message.edit_text(
        text, reply_markup=_audit_keyboard(lang, page, pages),
        parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data == "adm_audit")
async def admin_audit_logs_main(callback: types.CallbackQuery, user: User, **kwargs):
    """عرض سجل العمليات الإدارية — الصفحة الأولى (الأحدث)."""
    await _render_audit_page(callback, user, 0)


@router.callback_query(F.data.startswith("adm_audit_p"))
async def admin_audit_logs_page(callback: types.CallbackQuery, user: User, **kwargs):
    """[P3-V2 / AD-3] تنقل صفحات سجل العمليات (adm_audit_p{page})."""
    try:
        page = int(callback.data.removeprefix("adm_audit_p"))
    except ValueError:
        page = 0
    await _render_audit_page(callback, user, page)


@router.callback_query(F.data == "adm_audit_stats")
async def admin_audit_stats(callback: types.CallbackQuery, user: User, **kwargs):
    """عرض إحصائيات سجل العمليات"""
    lang = get_user_language(user)
    if not permission_service.has_permission(user.role, "view_audit_logs"):
        return await callback.answer(get_text("adm_audit_no_permission", lang), show_alert=True)

    action_stats, admin_stats = await audit_service.get_audit_statistics()

    text = get_text("adm_audit_stats_title", lang) + "\n\n" + get_text("adm_audit_top_actions", lang) + "\n"
    for stat in action_stats:
        text += f"   • <code>{escape(str(stat.action))}</code>: {stat.count}\n"

    text += "\n" + get_text("adm_audit_top_admins", lang) + "\n"
    for stat in admin_stats:
        text += f"   • Admin <code>{escape(str(stat.admin_id))}</code>: {stat.count} " + get_text("adm_audit_actions_unit", lang) + "\n"

    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text=get_text("btn_back", lang), callback_data="adm_audit"))

    await callback.message.edit_text(text, reply_markup=builder.as_markup(), parse_mode="HTML")
    await callback.answer()
