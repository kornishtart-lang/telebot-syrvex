# admin_users_handler.py — إدارة المستخدمين في لوحة الأدمن
# المرحلة 4 من خطة إعادة الهيكلة الجراحية
# منقول من:
#   admin.py      → admin_users_search, admin_report_24h, admin_export_users
#   admin_fsm.py  → process_user_search, show_user_dossier, admin_view_user_callback,
#                   admin_toggle_block, admin_edit_balance_start, process_edit_balance

import logging
from html import escape
from datetime import datetime
from pathlib import Path

from aiogram import Router, F
from aiogram.types import CallbackQuery, Message, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.fsm.context import FSMContext

from database.models import User
from database.manager import db_manager
from services.permission_service import permission_service
from modules.users.services.user_service import user_service
from services.notification_service import notification_service
from services.analytics_service import analytics_service
from utils.translations import get_text, get_user_language
from utils.user_lang import fetch_user_language
from decimal import Decimal
from utils.callback_factories import AdminMenuCallback
from utils.money import parse_money_to_cents as _parse_money_to_cents
from .admin_states import AdminState

router = Router()
logger = logging.getLogger(__name__)

# سقف أعلى لقيمة الرصيد المُحدَّد يدوياً — يمنع إثراء ذاتي بمبالغ خيالية
MAX_ADMIN_BALANCE_CENTS = 10_000_000  # $100,000


# ── بحث المستخدمين ────────────────────────────────────────────────────────────

@router.callback_query(AdminMenuCallback.filter(F.action == "users"))
async def admin_users_search(callback: CallbackQuery, state: FSMContext, user: User):
    try:
        if not permission_service.has_permission(user.role, "manage_users"):
            await callback.answer(get_text("err_no_permission_manage_users", get_user_language(user)), show_alert=True)
            return
        lang = get_user_language(user)
        await callback.message.answer(get_text("adm_search_user_prompt", lang))
        await state.set_state(AdminState.waiting_for_user_id)
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in admin_users_search: {e}")
        await callback.answer(get_text("adm_error_label", get_user_language(user)))


@router.message(AdminState.waiting_for_user_id)
async def process_user_search(message: Message, state: FSMContext, user: User):
    try:
        lang = get_user_language(user)
        # إعادة فحص الصلاحية داخل FSM handler —
        # قد يفقد المستخدم الصلاحية بين بدء FSM وتقديم البحث (تخفيض الرتبة).
        if not permission_service.has_permission(user.role, "manage_users"):
            await message.answer(get_text("err_no_permission", lang))
            await state.clear()
            return
        # اقتطاع الاستعلام لـ 100 حرف — منع DoS بسيط
        # (استعلام 10KB يُجبر LIKE scan على table كاملة). 100 حرف كافية لأي
        # معرّف تيليجرام رقمي أو username حقيقي.
        query = (message.text or "").strip()[:100]
        users = await user_service.search_users_advanced(query)
        if not users:
            await message.answer(get_text("adm_user_search_not_found", lang, query=escape(query)), parse_mode="HTML")
            await state.clear()
            return
        if len(users) > 1:
            text = get_text("adm_user_search_multiple", lang, count=len(users))
            # [P3-V2 / AD-7 / AD-09-9] النتائج مقصوصة عند حد البحث (20) —
            # كان العدد يوهم الاكتمال: تنبيه صريح بتحسين الاستعلام.
            if len(users) >= user_service.SEARCH_USERS_LIMIT:
                text += "\n" + get_text(
                    "adm_user_search_truncated", lang,
                    limit=user_service.SEARCH_USERS_LIMIT)
            builder = InlineKeyboardBuilder()
            for u in users:
                builder.row(InlineKeyboardButton(
                    text=f"{escape(u.first_name or '')} (@{escape(str(u.username or u.telegram_id))})",
                    callback_data=f"adm_view_user_{u.telegram_id}"
                ))
            builder.row(InlineKeyboardButton(text=get_text("adm_back_btn", lang), callback_data=AdminMenuCallback(action="users").pack()))
            await message.answer(text, reply_markup=builder.as_markup())
        else:
            await show_user_dossier(message, users[0].telegram_id, lang)
        await state.clear()
    except Exception as e:
        logger.error(f"Error in process_user_search: {e}", exc_info=True)
        await message.answer(get_text("err_internal_error", get_user_language(user)))
        await state.clear()


@router.callback_query(F.data.startswith("adm_view_user_"))
async def admin_view_user_callback(callback: CallbackQuery, user: User):
    # IDOR — الكود القديم لم يفحص صلاحية manage_users، فأي مستخدم
    # يستطيع قراءة ملف أي مستخدم آخر (رصيد، إنفاق، إحالات) عبر إرسال adm_view_user_<ID>
    lang = get_user_language(user)
    if not permission_service.has_permission(user.role, "manage_users"):
        return await callback.answer(get_text("err_no_permission", lang), show_alert=True)
    try:
        target_id = int(callback.data.split("_")[-1])
    except (ValueError, IndexError):
        # [NAV-CAT v3.0 / المرحلة 5 — 5.20/P-75] نص صلب → مفتاح ترجمة.
        return await callback.answer(
            get_text("adm_invalid_id", lang), show_alert=True)
    await show_user_dossier(callback.message, target_id, lang, edit=True)
    await callback.answer()


async def show_user_dossier(message: Message, target_id: int, lang: str, edit: bool = False):
    """عرض ملف الدوسيه الشامل للمستخدم"""
    dossier = await user_service.get_user_dossier(target_id)
    if not dossier:
        return await message.answer(get_text("adm_user_dossier_fetch_failed", lang))
    u = dossier["user"]
    ref_info = (
        get_text("adm_user_referrer", lang, id=dossier["referrer"].telegram_id)
        if dossier["referrer"]
        else get_text("adm_user_no_referrer", lang)
    )
    full_name = f"{escape(u.first_name or 'N/A')} {escape(u.last_name or '')}".strip()
    text = get_text(
        "adm_user_dossier_text", lang,
        id=u.telegram_id, name=full_name,
        username=escape(u.username) if u.username else "N/A",
        role=u.role, language=u.language,
        blocked=get_text("adm_yes_btn", lang) if u.is_blocked else get_text("adm_no_btn", lang),
        balance=u.balance / 100,
        orders_count=dossier["orders_count"],
        total_spent=dossier["total_spent"],
        referrals_count=dossier["referrals_count"],
        total_commissions=dossier["total_commissions"],
        ref_info=ref_info,
        created_at=u.created_at.strftime("%Y-%m-%d")
    )
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text=get_text("adm_edit_balance_btn", lang), callback_data=f"adm_edit_bal_{u.telegram_id}"))
    builder.row(InlineKeyboardButton(text=get_text("adm_toggle_block_btn", lang), callback_data=f"adm_toggle_block_{u.telegram_id}"))
    builder.row(InlineKeyboardButton(text=get_text("adm_back_to_search_btn", lang), callback_data=AdminMenuCallback(action="users").pack()))
    builder.row(InlineKeyboardButton(text=get_text("adm_admin_panel_btn", lang), callback_data=AdminMenuCallback(action="main").pack()))
    if edit:
        await message.edit_text(text, reply_markup=builder.as_markup(), parse_mode="HTML")
    else:
        await message.answer(text, reply_markup=builder.as_markup(), parse_mode="HTML")


@router.callback_query(F.data.startswith("adm_toggle_block_"))
async def admin_toggle_block(callback: CallbackQuery, user: User):
    try:
        if not permission_service.has_permission(user.role, "manage_users"):
            return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
        target_id = int(callback.data.split("_")[-1])
        lang = get_user_language(user)
        target_user = await user_service.get_user_by_telegram_id(target_id)
        if not target_user:
            return await callback.answer(get_text("adm_user_not_found", lang), show_alert=True)

        # منع الحظر الذاتي + حظر super admin + حظر عضو طاقم آخر
        # (لمشرف عادي). الكود القديم كان يسمح بكل ذلك → DoS ذاتي + حرب إدارية.
        if target_id == user.telegram_id:
            return await callback.answer(
                get_text("adm_block_self_denied", lang), show_alert=True)
        if permission_service.is_super_admin(target_user.role):
            return await callback.answer(
                get_text("adm_block_super_denied", lang), show_alert=True)
        if not permission_service.is_super_admin(user.role) and \
           permission_service.is_staff(target_user.role):
            # مشرف عادي (ADMIN/OPERATOR/SUPPORT) لا يستطيع حظر عضو طاقم آخر
            return await callback.answer(
                get_text("adm_block_staff_denied", lang), show_alert=True)

        # [P3-V2 / AD-7 / AD-09-6] القلب بجلسة واحدة مقفلة (كان قراءة بجلسة
        # وكتابة بأخرى — سباق TOCTOU بين أدمنين متعارضين) + AuditLog (كان
        # غائباً عن فعل حساس أمنياً) + إشعار المستهدف (كان صامتاً كلياً).
        from sqlalchemy.future import select as sa_select
        from database.models import User as UserModel
        async with db_manager.get_session() as session:
            stmt = sa_select(UserModel).where(
                UserModel.telegram_id == target_id).with_for_update()
            res = await session.execute(stmt)
            u = res.scalar_one_or_none()
            if not u:
                await session.rollback()
                return await callback.answer(
                    get_text("adm_user_not_found", lang), show_alert=True)
            new_blocked = not u.is_blocked
            u.is_blocked = new_blocked
            await db_manager.add_audit_log(
                admin_id=user.telegram_id,
                action="BLOCK_USER" if new_blocked else "UNBLOCK_USER",
                target_type="USER",
                target_id=str(target_id),
                details=(f"حظر المستخدم {target_id}" if new_blocked
                         else f"فك حظر المستخدم {target_id}"),
                session=session,
            )
            target_lang = u.language or "ar"
            await session.commit()

        # إشعار المستهدف خارج المعاملة (الخط الأحمر 8) بلغته.
        try:
            await notification_service.notify_user(
                bot=callback.bot,
                user_id=target_id,
                message=get_text(
                    "adm_user_blocked_notice" if new_blocked
                    else "adm_user_unblocked_notice", target_lang),
            )
        except Exception as notify_err:
            logger.warning(
                f"[AD-7] فشل إشعار حظر/فك حظر المستخدم {target_id}: {notify_err}")

        status_text = get_text("adm_user_blocked", lang) if new_blocked else get_text("adm_user_unblocked", lang)
        await callback.answer(f"{status_text} (ID: {target_id})", show_alert=True)
        await show_user_dossier(callback.message, target_id, lang, edit=True)
    except Exception as e:
        logger.error(f"Error in admin_toggle_block: {e}", exc_info=True)
        await callback.answer(get_text("adm_user_block_change_error", get_user_language(user)), show_alert=True)


@router.callback_query(F.data.startswith("adm_edit_bal_"))
async def admin_edit_balance_start(callback: CallbackQuery, state: FSMContext, user: User):
    try:
        lang = get_user_language(user)
        if not permission_service.has_permission(user.role, "manage_users"):
            return await callback.answer(get_text("err_no_permission", lang), show_alert=True)
        target_id = int(callback.data.split("_")[-1])
        await state.update_data(target_user_id=target_id)
        await callback.message.answer(get_text("adm_edit_bal_prompt", lang), parse_mode="HTML")
        await state.set_state(AdminState.waiting_for_new_balance)
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in admin_edit_balance_start: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


@router.message(AdminState.waiting_for_new_balance)
async def process_edit_balance(message: Message, state: FSMContext, user: User):
    try:
        lang = get_user_language(user)
        # إعادة فحص الصلاحية داخل FSM handler —
        # قد يفقد المستخدم الصلاحية بين بدء FSM وتقديم الرصيد (تخفيض الرتبة)
        if not permission_service.has_permission(user.role, "manage_users"):
            await state.clear()
            return await message.answer(get_text("err_no_permission", lang))
        data = await state.get_data()
        target_id = data.get("target_user_id")
        # منع تعديل الرصيد الذاتي — يمنع إثراء الأدمن لنفسه
        if target_id == user.telegram_id:
            await state.clear()
            return await message.answer(
                get_text("adm_edit_bal_self_denied", lang))
        try:
            new_balance_cents = _parse_money_to_cents(message.text)
        except ValueError:
            await message.answer(get_text("adm_edit_bal_invalid", lang))
            return
        # سقف أعلى — يمنع إثراء ذاتي بمبلغ خيالي ($100M) عبر خطأ مطبعي أو تواطؤ
        if new_balance_cents < 0 or new_balance_cents > MAX_ADMIN_BALANCE_CENTS:
            # [P3-V2 / F8] عرض مالي Decimal (الخط الأحمر 5).
            return await message.answer(
                get_text("adm_edit_bal_range_error", lang,
                         max=Decimal(MAX_ADMIN_BALANCE_CENTS) / Decimal(100)),
                parse_mode="HTML"
            )
        success, result_msg, actual_diff_cents = await user_service.update_user_balance_admin(
            target_uid=target_id,
            new_balance_cents=new_balance_cents,
            admin_id=user.telegram_id
        )
        if success:
            await message.answer(
                get_text("adm_edit_bal_success", lang, id=target_id, amount=Decimal(new_balance_cents) / Decimal(100)),
                parse_mode="HTML"
            )
            try:
                # [P3-V2 / AD-05] الفارق الحقيقي (كان يُعرض الرصيد الجديد
                # كأنه «التغيير»: تعديل 50$→10$ يُشعر المستخدم «+10.00$»
                # بدل «−40.00$») + لغة المستهدف لا لغة الأدمن (النمط
                # المعمم من F2-ج/V2-4 — الجلب داخل مسار الإشعار).
                target_lang = await fetch_user_language(target_id)
                await notification_service.notify_balance_change(
                    bot=message.bot,
                    user_id=target_id,
                    delta_cents=actual_diff_cents,
                    new_balance_cents=new_balance_cents,
                    reason=get_text("adm_edit_bal_notif_reason", target_lang,
                                    admin_id=user.telegram_id),
                    user_lang=target_lang,
                )
            except Exception as notif_err:
                logger.warning(f"[NOTIF-01] فشل إشعار تعديل الرصيد للمستخدم {target_id}: {notif_err}")
        else:
            await message.answer(
                get_text("adm_edit_bal_failed", lang, reason=result_msg))
        await state.clear()
    except Exception as e:
        logger.error(f"Error in process_edit_balance: {e}")
        await message.answer(get_text("adm_edit_bal_error", lang))
        await state.clear()


# ── التقارير والتصدير ─────────────────────────────────────────────────────────

@router.callback_query(AdminMenuCallback.filter(F.action == "report_24h"))
async def admin_report_24h(callback: CallbackQuery, user: User):
    try:
        if not permission_service.has_permission(user.role, "view_stats"):
            return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
        lang = get_user_language(user)
        report = await analytics_service.get_daily_control_report(hours=24)
        if not report:
            return await callback.answer(get_text("adm_report_24h_failed", lang), show_alert=True)
        text = get_text(
            "adm_report_24h_text", lang,
            new_users=report["new_users"],
            total_orders=report["total_orders"],
            completed_orders=report["completed_orders"],
            failed_orders=report["failed_orders"],
            revenue=report["revenue"],
            deposits_count=report["deposits_count"],
            deposits_amount=report["deposits_amount"],
            new_referrals_count=report["new_referrals_count"],
            referral_commissions_amount=report["referral_commissions_amount"],
            net_balance_change=report["net_balance_change"],
            timestamp=report["timestamp"].strftime("%Y-%m-%d %H:%M")
        )
        await callback.message.edit_text(
            text,
            reply_markup=callback.message.reply_markup if callback.message.reply_markup else None,
            parse_mode="HTML"
        )
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in admin_report_24h: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


@router.callback_query(AdminMenuCallback.filter(F.action == "export_users"))
async def admin_export_users(callback: CallbackQuery, user: User):
    try:
        if not permission_service.has_permission(user.role, "manage_users"):
            return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
        from services.export_service import export_service
        import os
        # إضافة uuid4 suffix لاسم الملف لمنع التصادم عند
        # إجراء تصديرين في نفس الثانية من أدمنين مختلفين (كان يحدث overwrite/corruption).
        from uuid import uuid4
        await callback.answer(get_text("adm_export_preparing", get_user_language(user)))
        # استخدام مسار مطلق بدل المسار النسبي لضمان الاستقرار في Docker
        _exports_dir = Path(__file__).resolve().parent.parent.parent.parent / "exports"
        os.makedirs(_exports_dir, exist_ok=True)
        # SECURITY: file_path مبني برمجياً من timestamp + uuid4 — لا مدخلات مستخدم 
        # uuid4 يمنع same-second collision
        file_path = str(
            _exports_dir / f"users_export_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:8]}.csv"
        )
        # [FINAL-FIX CORE-019] تمرير admin_id لتسجيله في audit log داخل export_service
        success = await export_service.export_users_to_csv(file_path, admin_id=user.telegram_id)
        if success and os.path.exists(file_path):
            from aiogram.types import FSInputFile
            await callback.message.answer_document(
                FSInputFile(file_path),
                caption=get_text("adm_export_success", get_user_language(user), date=datetime.now().strftime("%Y-%m-%d %H:%M"))
            )
            os.remove(file_path)
        else:
            await callback.message.answer(get_text("adm_export_failed", get_user_language(user)))
    except Exception as e:
        logger.error(f"Error in admin_export_users: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))
