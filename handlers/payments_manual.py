"""handlers/payments_manual.py — [V19/PHASE_4/D-7 — O-7] شاشة «الطرق اليدوية».

مسار إضافة/تحرير يدوي **منفصل تماماً** عن التلقائي (إنهاء السباغيتي):
اسم → تعليمات عربية → تعليمات إنجليزية/تخطٍّ → تفعيل — **بلا خطوة كود
إطلاقاً** (الكود يُشتق من المسار نفسه: NULL=يدوي). لا نصوص تعليمات تُحرَّر
في شاشة التلقائي والعكس — مسارا الإضافة لا يتقاطعان في شاشة واحدة.

يستخدم مستودع payment_service القائم حرفياً (add/update/delete/toggle)
وأزرار ap_edit_/ap_del_ask_ القائمة للتحرير — لا منطق جديد فوق R13.
"""
from __future__ import annotations

import logging
from html import escape
from typing import Any

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext
from aiogram.utils.keyboard import InlineKeyboardBuilder

from handlers.payments import (
    PaymentMethodStates,
)
from services.payment_service import payment_service
from services.permission_service import permission_service
from utils.translations import get_text, get_user_language

router = Router()
logger = logging.getLogger(__name__)


def _lang_of(user) -> str:
    return get_user_language(user)


async def _display_manual_methods_list(update_obj, user: Any,
                                       edit_message: bool = False) -> None:
    """شاشة الطرق اليدوية — صفوف code IS NULL حصراً (مصدر الحقيقة R13)."""
    lang = _lang_of(user)
    try:
        methods = await payment_service.get_all_payment_methods(only_active=False)
        manual = [m for m in methods if not getattr(m, "code", None)]
        builder = InlineKeyboardBuilder()
        for m in manual:
            mark = "✅" if m.is_active else "🚫"
            builder.row(
                types.InlineKeyboardButton(
                    text=f"{mark} {escape(m.name)}",
                    callback_data=f"ap_edit_{m.id}"),
                types.InlineKeyboardButton(
                    text=get_text("adm_paym_delete_btn", lang),
                    callback_data=f"ap_del_ask_{m.id}"))
        builder.row(types.InlineKeyboardButton(
            text=get_text("adm_paym_add_btn", lang),
            callback_data="ap_kind_manual"))
        builder.row(types.InlineKeyboardButton(
            text=get_text("btn_back", lang), callback_data="adm_paym"))
        text = get_text("apm_title", lang)
        if not manual:
            text += "\n\n" + get_text("apm_none", lang)
        if edit_message and isinstance(update_obj, types.CallbackQuery):
            await update_obj.message.edit_text(
                text, reply_markup=builder.as_markup(), parse_mode="HTML")
        elif isinstance(update_obj, types.Message):
            await update_obj.answer(
                text, reply_markup=builder.as_markup(), parse_mode="HTML")
        elif isinstance(update_obj, types.CallbackQuery):
            await update_obj.message.answer(
                text, reply_markup=builder.as_markup(), parse_mode="HTML")
    except Exception as e:
        logger.error(f"Error in _display_manual_methods_list: {e}")


@router.callback_query(F.data == "apm_screen")
async def manual_methods_screen(callback: types.CallbackQuery, user: Any):
    lang = _lang_of(user)
    if not permission_service.has_permission(user.role, "manage_payment_methods"):
        return await callback.answer(get_text("err_no_permission", lang), show_alert=True)
    await _display_manual_methods_list(callback, user, edit_message=True)
    await callback.answer()


@router.callback_query(F.data == "ap_kind_manual")
async def manual_add_start(callback: types.CallbackQuery, state: FSMContext, user: Any):
    """بدء الإضافة اليدوية — نفس خطوتي الاسم/التعليمات القائمتين لكن
    الوجهة النهائية حفظ مباشر بلا شاشة كود (الكود NULL مشتق من المسار)."""
    lang = _lang_of(user)
    try:
        if not permission_service.has_permission(user.role, "manage_payment_methods"):
            return await callback.answer(get_text("err_no_permission", lang), show_alert=True)
        await state.update_data(ap_mode="manual")
        await state.set_state(PaymentMethodStates.waiting_for_name)
        await callback.message.edit_text(get_text("apm_add_name_prompt", lang))
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in manual_add_start: {e}")
        await callback.answer(get_text("err_internal_error", lang), show_alert=True)


@router.message(PaymentMethodStates.waiting_for_name)
async def manual_add_name(message: types.Message, state: FSMContext, user: Any):
    """[D-7] خطوة الاسم للمسار اليدوي — نفس عرف المسار القائم (فحص
    الصلاحية داخل FSM) ثم تعليمات عربية صريحة (لا «تفاصيل الدفع» مبهمة)."""
    lang = _lang_of(user)
    try:
        if not permission_service.has_permission(user.role, "manage_payment_methods"):
            await state.clear()
            return await message.answer(get_text("err_no_permission", lang))
        name = (message.text or "").strip()
        if not name or len(name) > 64:
            await state.clear()
            return await message.answer(get_text("err_generic_short", lang))
        await state.update_data(ap_mode="manual", name=name)
        await state.set_state(PaymentMethodStates.waiting_for_details)
        await message.answer(get_text("apm_add_ar_prompt", lang))
    except Exception as e:
        logger.error(f"Error in manual_add_name: {e}")
        await state.clear()
        await message.answer(get_text("err_internal_error", lang))


async def manual_add_details(message: types.Message, state: FSMContext, user: Any) -> None:
    """تعليمات عربية → إنجليزية (مع زر تخطٍّ) — توجيه من payments.py
    (admin_add_pay_finish) عند ap_mode=manual (استيراد مؤجل — لا دائري)."""
    lang = _lang_of(user)
    try:
        if not permission_service.has_permission(user.role, "manage_payment_methods"):
            await state.clear()
            return await message.answer(get_text("err_no_permission", lang))
        ar = (message.text or "").strip()
        if not ar:
            await state.clear()
            return await message.answer(get_text("err_generic_short", lang))
        await state.update_data(description_ar=ar[:500])
        await state.set_state(PaymentMethodStates.waiting_for_edit_details)
        # [D-7] خطوة الإنجليزية بزر تخطٍّ (لا نص سحري يُكتبه الأدمن)
        builder = InlineKeyboardBuilder()
        builder.row(types.InlineKeyboardButton(
            text=get_text("apm_skip_en", lang), callback_data="apm_skip_en"))
        builder.row(types.InlineKeyboardButton(
            text=get_text("btn_cancel", lang), callback_data="ap_add_cancel"))
        await message.answer(
            get_text("apm_add_en_prompt", lang),
            reply_markup=builder.as_markup())
    except Exception as e:
        logger.error(f"Error in manual_add_details: {e}")
        await state.clear()
        await message.answer(get_text("err_internal_error", lang))


@router.callback_query(F.data == "apm_skip_en")
async def manual_skip_en(callback: types.CallbackQuery, state: FSMContext, user: Any):
    """تخطّي الإنجليزية: الوصف الإنجليزي يسقط للعربية (المستودع القائم —
    description_en=None → fallback عربي) ثم حفظ مباشر."""
    lang = _lang_of(user)
    if not permission_service.has_permission(user.role, "manage_payment_methods"):
        await state.clear()
        return await callback.answer(get_text("err_no_permission", lang), show_alert=True)
    await state.update_data(description_en=None)
    data = dict(await state.get_data())
    await state.clear()
    ok = await payment_service.add_payment_method(
        data.get("name") or "", data.get("description_ar") or "",
        user.telegram_id, description_en=None, code=None)
    if ok:
        await callback.message.answer(
            get_text("apm_added", lang, name=escape(data.get("name") or "")),
            parse_mode="HTML")
        await _display_manual_methods_list(callback.message, user)
    else:
        await callback.message.answer(get_text("adm_paym_add_failed", lang))
    await callback.answer()


@router.message(PaymentMethodStates.waiting_for_edit_details)
async def manual_add_en(message: types.Message, state: FSMContext, user: Any):
    """التعليمات الإنجليزية نصاً — ثم الحفظ المباشر (بلا شاشة كود)."""
    lang = _lang_of(user)
    try:
        if not permission_service.has_permission(user.role, "manage_payment_methods"):
            await state.clear()
            return await message.answer(get_text("err_no_permission", lang))
        en = (message.text or "").strip()
        if not en or len(en) > 500:
            await state.clear()
            return await message.answer(get_text("err_generic_short", lang))
        await state.update_data(description_en=en[:500])
        await manual_finish(message, state, user)
    except Exception as e:
        logger.error(f"Error in manual_add_en: {e}")
        await state.clear()
        await message.answer(get_text("err_internal_error", lang))


async def manual_finish(message: types.Message, state: FSMContext, user: Any) -> None:
    """الخطوة الأخيرة للمسار اليدوي: حفظ مباشر code=None (المستودع القائم
    كما هو — add_payment_method بلا كود)."""
    lang = _lang_of(user)
    try:
        if not permission_service.has_permission(user.role, "manage_payment_methods"):
            await state.clear()
            return await message.answer(get_text("err_no_permission", lang))
        data = await state.get_data()
        ok = await payment_service.add_payment_method(
            data.get("name") or "", data.get("description_ar") or "",
            user.telegram_id,
            description_en=data.get("description_en"),
            code=None)  # [D-7] الكود يُشتق من المسار: يدوي = NULL دوماً
        await state.clear()
        if ok:
            await message.answer(
                get_text("apm_added", lang,
                         name=escape(data.get("name") or "")),
                parse_mode="HTML")
            await _display_manual_methods_list(message, user)
        else:
            await message.answer(get_text("adm_paym_add_failed", lang))
    except Exception as e:
        logger.error(f"Error in manual_finish: {e}")
        await message.answer(get_text("adm_paym_add_failed", lang))
        await state.clear()
