"""handlers/payments_code.py — «نوع طريقة الدفع» (code — D3)
[PLAN_TSA v2.0 / PHASE_15 — ج-9 — فصل من handlers/payments.py احتراماً لحد
الـ500 سطر (الخط الأحمر 9 — «أي وظيفة جديدة لا تدخل ميزانية ملف قائم → ملف
جديد في موديولها»)].

الخطوة الرابعة عند الإضافة (أزرار: 💳 شام كاش تلقائي / 📶 سيريتيل كاش تلقائي /
₿ USDT كريبتو / ✍️ يدوي (بلا كود)) + زر [⚙️ نوع الطريقة] عند التحرير — كولباكات
حرفية من الخطة (ap_code_*). FSM ‏PaymentMethodStates معرف في payments.py
(التوافق الخلفي R13) ويُستورد هنا.
"""
import logging
from html import escape
from typing import Any

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext
from aiogram.utils.keyboard import InlineKeyboardBuilder

from database.constants import PAYMENT_PROVIDER_CODES
from handlers.payments import (
    PaymentMethodStates,
    _display_payment_methods_list,
)
from services.payment_service import payment_service
from services.permission_service import permission_service
from utils.translations import get_text

router = Router()
logger = logging.getLogger(__name__)

# [ج-9] خيارات نوع الطريقة — كولباكات حرفية من الخطة (مسجّلة ضمن بادئة
# 'ap_' في PREFIX_PERMISSION_MAP — manage_payment_methods)
_AP_CODE_CHOICES = (
    ("ap_code_sham", "sham_cash"),
    ("ap_code_syriatel", "syriatel_cash"),
    ("ap_code_usdt", "usdt"),
    ("ap_code_none", None),
)


def _ap_code_choice_kb(lang: str, edit_mode: bool = False,
                       current_code: str = None):
    """أزرار اختيار نوع الطريقة (💳 شام / 📶 سيريتيل / ₿ USDT / ✍️ يدوي)."""
    builder = InlineKeyboardBuilder()
    labels = {
        "sham_cash": "💳 " + get_text("tsa_dep_intro_sham", lang).split("\n")[0][:28],
        "syriatel_cash": "📶 " + get_text("tsa_dep_intro_syriatel", lang).split("\n")[0][:28],
        "usdt": "₿ USDT",
        None: "✍️ " + ("يدوي (بلا كود)" if lang == "ar" else "Manual (no code)"),
    }
    for cb, code_value in _AP_CODE_CHOICES:
        mark = " ✅" if (current_code or None) == code_value else ""
        builder.row(types.InlineKeyboardButton(
            text=labels[code_value] + mark, callback_data=cb))
    builder.row(types.InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data="adm_paym" if edit_mode else "ap_add_cancel"))
    return builder.as_markup()


async def _auto_readiness_followup(message: types.Message, user: Any,
                                    lang: str, code: str | None) -> None:
    """[V12-PAYMENT-HUB] إرشاد الجاهزية فور إضافة/تحرير طريقة ذات كود —
    **نفس مقياس التوجيه** (auto_journey_blockers): الطريقة تُحفظ كعادتها
    دائماً، ثم إن كان مزوّدها غير جاهز تصل رسالة واحدة تسمّي النواقص
    بالضبط بأزرار إكمالها داخل البوابة.

    جذر بلاغ المالك (07:09 في اللوج): أضاف «سريتيل كاش» وفعّل التلقائي
    وأضاف الحساب — أول إحاطة عن عدم جاهزية التلقائي جاءت من رسالة رحلة
    الزبون «الشحن التلقائي غير متاح حالياً» بلا أي سبب. من الآن الأدمن
    يعرف من جهته ما ينقص لحظة اختيار النوع نفسه."""
    provider = PAYMENT_PROVIDER_CODES.get(code) if code else None
    if not provider:
        return
    from services.deposit_readiness import auto_journey_blockers
    blockers = await auto_journey_blockers(provider)
    if not blockers:
        await message.answer(get_text("tsaadm_method_add_ready", lang))
        return
    items = "، ".join(get_text(k, lang) for k in blockers)
    from utils.callback_factories import TsaAdminCallback
    kb = InlineKeyboardBuilder()
    if provider == "tsa_syriatel":
        kb.row(types.InlineKeyboardButton(
            text=get_text("btn_tsa_accounts", lang),
            callback_data=TsaAdminCallback(action="accounts").pack()))
    if provider in ("tsa_sham", "tsa_syriatel"):
        which = "syriatel" if provider == "tsa_syriatel" else "sham"
        kb.row(types.InlineKeyboardButton(
            text=get_text(f"tsaadm_provider_screen_{which}", lang),
            callback_data=TsaAdminCallback(
                action="provider", value=which).pack()))
    else:  # tsa_crypto
        kb.row(types.InlineKeyboardButton(
            text=get_text("tsaadm_keys_title", lang),
            callback_data=TsaAdminCallback(action="keys").pack()))
    kb.row(types.InlineKeyboardButton(
        text=get_text("btn_tsaadm_panel", lang),
        callback_data=TsaAdminCallback(action="main").pack()))
    await message.answer(
        get_text("tsaadm_method_add_notready", lang, items=items),
        reply_markup=kb.as_markup(), parse_mode="HTML")


async def show_code_choice(message: types.Message, state: FSMContext, lang: str):
    """[الخطوة الرابعة عند الإضافة] شاشة اختيار نوع الطريقة (بلا كود = يدوي)."""
    await state.set_state(PaymentMethodStates.waiting_for_code)
    await message.answer(
        ("⚙️ اختر نوع طريقة الدفع:" if lang == "ar"
         else "⚙️ Choose the payment method type:"),
        reply_markup=_ap_code_choice_kb(lang))


@router.callback_query(F.data.in_([cb for cb, _ in _AP_CODE_CHOICES]),
                       PaymentMethodStates.waiting_for_code)
async def admin_add_pay_code(callback: types.CallbackQuery, state: FSMContext, user: Any):
    """حفظ الطريقة الجديدة بعد اختيار نوعها (كولباكات حرفية ap_code_*)."""
    data = await state.get_data()
    try:
        lang = get_user_language_of(user)
        if not permission_service.has_permission(user.role, "manage_payment_methods"):
            await state.clear()
            return await callback.answer(get_text("err_no_permission", lang), show_alert=True)
        code = dict(_AP_CODE_CHOICES)[callback.data]
        await payment_service.add_payment_method(
            data["name"], data.get("description_ar") or "", user.telegram_id,
            description_en=data.get("description_en"), code=code)
        await state.clear()
        await callback.message.answer(
            get_text("adm_paym_add_success", lang, name=escape(data['name'])), parse_mode="HTML")
        # [V12-PAYMENT-HUB] إرشاد الجاهزية فور الإضافة — لا مفاجأة من جهة
        # الزبون بعد الآن (نفس مقياس التوجيه deposit_step2 حرفياً).
        await _auto_readiness_followup(callback.message, user, lang, code)
        await _display_payment_methods_list(callback.message, user)
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in admin_add_pay_code: {type(e).__name__}")
        await callback.answer(get_text("adm_paym_add_failed", get_user_language_of(user)), show_alert=True)


@router.callback_query(F.data == "ap_add_cancel")
async def admin_add_pay_cancel(callback: types.CallbackQuery, state: FSMContext, user: Any):
    """إلغاء إضافة طريقة الدفع من شاشة اختيار النوع — لا يُحفظ شيء."""
    await state.clear()
    await _display_payment_methods_list(callback, user, edit_message=True)
    await callback.answer()


def get_user_language_of(user):
    from utils.translations import get_user_language
    return get_user_language(user)


# ── زر [⚙️ نوع الطريقة] عند التحرير ──────────────────────────────────────────

@router.callback_query(F.data == "ap_code_edit")
async def admin_edit_pay_code_prompt(callback: types.CallbackQuery, state: FSMContext, user: Any):
    """عرض النوع الحالي وإعادة الاختيار (شام/سيريتيل/USDT/يدوي)."""
    lang = get_user_language_of(user)
    if not permission_service.has_permission(user.role, "manage_payment_methods"):
        await state.clear()
        return await callback.answer(get_text("err_no_permission", lang), show_alert=True)
    data = await state.get_data()
    method_id = data.get("method_id")
    if not method_id:
        await state.clear()
        return await callback.answer(get_text("adm_paym_state_lost", lang), show_alert=True)
    current = await payment_service.get_payment_method_by_id(method_id)
    if not current:
        await state.clear()
        return await callback.answer(get_text("adm_paym_not_found", lang), show_alert=True)
    await state.set_state(PaymentMethodStates.waiting_for_edit_code)
    await callback.message.edit_text(
        ("⚙️ النوع الحالي: " if lang == "ar" else "⚙️ Current type: ")
        + (getattr(current, "code", None) or ("يدوي" if lang == "ar" else "manual")),
        reply_markup=_ap_code_choice_kb(lang, edit_mode=True,
                                        current_code=getattr(current, "code", None)))
    await callback.answer()


@router.callback_query(F.data.in_([cb for cb, _ in _AP_CODE_CHOICES]),
                       PaymentMethodStates.waiting_for_edit_code)
async def admin_edit_pay_code_execute(callback: types.CallbackQuery, state: FSMContext, user: Any):
    """تعيين نوع الطريقة (القيم الصريحة فقط — ap_code_none = يدوي NULL)."""
    lang = get_user_language_of(user)
    if not permission_service.has_permission(user.role, "manage_payment_methods"):
        await state.clear()
        return await callback.answer(get_text("err_no_permission", lang), show_alert=True)
    data = await state.get_data()
    method_id = data.get("method_id")
    if not method_id:
        await state.clear()
        return await callback.answer(get_text("adm_paym_state_lost", lang), show_alert=True)
    current = await payment_service.get_payment_method_by_id(method_id)
    if not current:
        await state.clear()
        return await callback.answer(get_text("adm_paym_not_found", lang), show_alert=True)
    new_code = dict(_AP_CODE_CHOICES)[callback.data] or ""  # "" = يدوي NULL
    success, msg = await payment_service.update_payment_method(
        method_id=method_id,
        name=current.name,
        description_ar=current.description_ar,
        description_en=current.description_en,  # [G-18 FIX] يحفظ الوصف الإنجليزي
        is_active=current.is_active,
        admin_id=user.telegram_id,
        code=new_code,
    )
    await state.clear()
    if success:
        await callback.answer(
            get_text("tsaadm_toggle_done", lang).format(
                key="code", value=new_code or "manual"))
        # [V12] تحرير النوع لنوع تلقائي → إرشاد الجاهزية نفسه (حرفياً).
        await _auto_readiness_followup(callback.message, user, lang,
                                        new_code or None)
        await _display_payment_methods_list(callback, user, edit_message=True)
    else:
        await callback.answer(get_text("adm_paym_edit_failed", lang, msg=msg), show_alert=True)
