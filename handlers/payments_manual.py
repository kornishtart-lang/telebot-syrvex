"""handlers/payments_manual.py — [V19/PHASE_4/D-7 — O-7] شاشة «الطرق اليدوية».

مسار إضافة/تحرير يدوي **منفصل تماماً** عن التلقائي (إنهاء السباغيتي):
اسم → تعليمات عربية → تعليمات إنجليزية/تخطٍّ → تفعيل — **بلا خطوة كود
إطلاقاً** (الكود يُشتق من المسار نفسه: NULL=يدوي). لا نصوص تعليمات تُحرَّر
في شاشة التلقائي والعكس — مسارا الإضافة لا يتقاطعان في شاشة واحدة.

يستخدم مستودع payment_service القائم حرفياً (add/update/delete/toggle)
وأزرار ap_edit_/ap_del_ask_ القائمة للتحرير — لا منطق جديد فوق R13.

[V21.2/HOTFIX — بلاغ الميدان ×4]:
1. **خطوة الإنجليزية كانت تُعيد استخدام حالة التحرير** (waiting_for_edit_details)
   فيلتقطها معالج التحرير في الراوتر الأب (معالجات الأب تُفحص قبل الأبناء
   في aiogram) فيصرخ «انتهت صلاحية العملية (فُقدت بياناتها)» على كل إضافة
   يدوية تُتمّ بالنص — أصبحت حالة مخصصة ``waiting_for_en`` (الحفظ والتخطي
   يعملان كليهما).
2. **زر 🔙 رجوع + ❌ إلغاء على كل خطوة** (الاسم/العربية/الإنجليزية) — كانت
   شاشات بلا أزرار إطلاقاً: أدمن يدخل المطالبة فلا مخرج (بلاغ الميدان
   «لا يوجد زر رجوع»).
3. ``ap_add_back`` — رجوع خطوة-خطوة (EN→عربية→اسم→القائمة).
4. الرسائل غير النصية (ملصق/صورة) لا تقتل الرحلة بعد الآن: توجيه مهذب
   + الحالة محفوظة (كانت تمسح الرحلة على ملصق).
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


def _add_step_kb(lang: str, with_skip: bool = False):
    """[V21.2/FIX-NAV] كيبورد خطوات الإضافة اليدوية: 🔙 رجوع + ❌ إلغاء
    على كل خطوة (و⏭ تخطي على خطوة الإنجليزية) — لا خطوة بلا مخرج بعد
    اليوم (بلاغ الميدان: «عند اختيار طريقة دفع يدوية لا يوجد زر رجوع»)."""
    kb = InlineKeyboardBuilder()
    if with_skip:
        kb.row(types.InlineKeyboardButton(
            text=get_text("apm_skip_en", lang), callback_data="apm_skip_en"))
    kb.row(
        types.InlineKeyboardButton(
            text=get_text("btn_back", lang), callback_data="ap_add_back"),
        types.InlineKeyboardButton(
            text=get_text("btn_cancel", lang), callback_data="ap_add_cancel"))
    return kb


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
        # [V21.2/FIX-NAV] مطالبة الاسم كانت بلا أزرار — مخرج دائم الآن.
        await callback.message.edit_text(
            get_text("apm_add_name_prompt", lang),
            reply_markup=_add_step_kb(lang).as_markup())
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in manual_add_start: {e}")
        await callback.answer(get_text("err_internal_error", lang), show_alert=True)


@router.callback_query(F.data == "ap_add_back")
async def manual_add_back(callback: types.CallbackQuery, state: FSMContext, user: Any):
    """[V21.2/FIX-NAV] 🔙 رجوع خطوة-خطوة في الإضافة اليدوية:
    الإنجليزية → العربية → الاسم → الشاشة المجمّعة (نهاية الرجوع).
    الأوامر النصية أثناء الخطوات يلتقطها payments_fsm_command_escape
    (مدخل الطوارئ) — هذا الزر هو الرجوع المنظم نفسه."""
    lang = _lang_of(user)
    if not permission_service.has_permission(user.role, "manage_payment_methods"):
        await state.clear()
        return await callback.answer(get_text("err_no_permission", lang), show_alert=True)
    try:
        current = await state.get_state()
        if current == PaymentMethodStates.waiting_for_en:
            await state.set_state(PaymentMethodStates.waiting_for_details)
            await callback.message.edit_text(
                get_text("apm_add_ar_prompt", lang),
                reply_markup=_add_step_kb(lang).as_markup())
        elif current == PaymentMethodStates.waiting_for_details:
            await state.set_state(PaymentMethodStates.waiting_for_name)
            await callback.message.edit_text(
                get_text("apm_add_name_prompt", lang),
                reply_markup=_add_step_kb(lang).as_markup())
        else:
            # خطوة الاسم = أول الخطوات → الرجوع للشاشة المجمّعة حيث بدأت.
            from handlers.payments import _display_payment_methods_list
            await state.clear()
            await _display_payment_methods_list(callback, user, edit_message=True)
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in manual_add_back: {e}")
        await callback.answer(get_text("err_internal_error", lang), show_alert=True)


@router.message(PaymentMethodStates.waiting_for_name)
async def manual_add_name(message: types.Message, state: FSMContext, user: Any):
    """[D-7] خطوة الاسم للمسار اليدوي — تحقق صارم ثم تعليمات عربية
    صريحة (لا «تفاصيل الدفع» مبهمة).

    [V21.2] يُستدعى عبر تفويض admin_add_pay_name (كان معالج الأب القديم
    يبتلع النص بلا تحقق — «/start» أصبح اسم طريقة في الإنتاج)."""
    lang = _lang_of(user)
    try:
        if not permission_service.has_permission(user.role, "manage_payment_methods"):
            await state.clear()
            return await message.answer(get_text("err_no_permission", lang))
        # [V21.2] رسالة غير نصية (ملصق/صورة/صوت) لا تقتل الرحلة — توجيه
        # مهذب + الحالة محفوظة (كانت المسافة الفارغة تمسح كل شيء).
        if not message.text:
            return await message.answer(
                get_text("adm_send_text_only", lang),
                reply_markup=_add_step_kb(lang).as_markup())
        name = message.text.strip()
        if not name or len(name) > 64:
            return await message.answer(
                get_text("adm_paym_name_too_long", lang),
                reply_markup=_add_step_kb(lang).as_markup())
        await state.update_data(ap_mode="manual", name=name)
        await state.set_state(PaymentMethodStates.waiting_for_details)
        await message.answer(
            get_text("apm_add_ar_prompt", lang),
            reply_markup=_add_step_kb(lang).as_markup())
    except Exception as e:
        logger.error(f"Error in manual_add_name: {e}")
        await state.clear()
        await message.answer(get_text("err_internal_error", lang))


async def manual_add_details(message: types.Message, state: FSMContext, user: Any) -> None:
    """تعليمات عربية → إنجليزية (مع زر تخطٍّ) — توجيه من payments.py
    (admin_add_pay_finish) عند ap_mode=manual (استيراد مؤجل — لا دائري).

    [V21.2/FIX-EN-STEP] الحالة الآن ``waiting_for_en`` المخصصة لمسار
    **الإضافة** — كانت waiting_for_edit_details (حالة التحرير) فيبتلع
    معالج التحرير الأب أي نص هنا ويقتل الرحلة بـ«انتهت صلاحية العملية»
    (جذر بلاغ الميدان: «يظهر لي هذا عند محاولة إتمام أي طريقة دفع يدوية»)."""
    lang = _lang_of(user)
    try:
        if not permission_service.has_permission(user.role, "manage_payment_methods"):
            await state.clear()
            return await message.answer(get_text("err_no_permission", lang))
        if not message.text:
            return await message.answer(
                get_text("adm_send_text_only", lang),
                reply_markup=_add_step_kb(lang).as_markup())
        ar = message.text.strip()
        if not ar:
            return await message.answer(
                get_text("adm_send_text_only", lang),
                reply_markup=_add_step_kb(lang).as_markup())
        await state.update_data(description_ar=ar[:500])
        await state.set_state(PaymentMethodStates.waiting_for_en)
        # [D-7] خطوة الإنجليزية بزر تخطٍّ (لا نص سحري يُكتبه الأدمن)
        # [V21.2/FIX-NAV] + زرّا 🔙 رجوع و ❌ إلغاء (كانا غائبين).
        await message.answer(
            get_text("apm_add_en_prompt", lang),
            reply_markup=_add_step_kb(lang, with_skip=True).as_markup())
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


@router.message(PaymentMethodStates.waiting_for_en)
async def manual_add_en(message: types.Message, state: FSMContext, user: Any):
    """التعليمات الإنجليزية نصاً — ثم الحفظ المباشر (بلا شاشة كود).

    [V21.2/FIX-EN-STEP] فلتر الحالة صار ``waiting_for_en`` (المخصصة
    للإضافة) — لا مساحة لالتهام معالج التحرير بعد الآن."""
    lang = _lang_of(user)
    try:
        if not permission_service.has_permission(user.role, "manage_payment_methods"):
            await state.clear()
            return await message.answer(get_text("err_no_permission", lang))
        if not message.text:
            return await message.answer(
                get_text("adm_send_text_only", lang),
                reply_markup=_add_step_kb(lang, with_skip=True).as_markup())
        en = message.text.strip()
        if not en or len(en) > 500:
            return await message.answer(
                get_text("adm_paym_details_too_long", lang),
                reply_markup=_add_step_kb(lang, with_skip=True).as_markup())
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
