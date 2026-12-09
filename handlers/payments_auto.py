"""handlers/payments_auto.py — [V19/PHASE_4/D-7 — O-7] شاشة «الطرق التلقائية».

صف لكل قدرة مزوّد جاهزة (سيريتيل ⚡ / شام ⚡ / USDT):
  * لا صف بعد → زر «إنشاء طريقة الزبائن» يُنشئ payment_method بكود المزوّد
    واسم موحّد (i18n) ثم يفتح شاشة المزوّد مباشرة (tsa_provider_screen /
    tsa_keys_screen) لإكمال وجهة الاستقبال — **لا نصوص تعليمات تُحرَّر
    هنا**: التوجيه والتعليمات من عند المزوّد (deposit_auto_intro هو مصدر
    نصوص رحلة الزبون الوحيد — عقد المقياس الواحد).
  * صف موجود → الحالة بمقياس deposit_readiness الواحد (جاهز/نواقص) +
    زر «إعدادات المزوّد» + تحرير/حذف بأزرار ap_edit_/ap_del_ask_ القائمة.

الإنشاء بلا وجهة يبقى مخفياً عن الزبون حتى جهوزية المقياس الواحد
(شارة ⚡ = نفس مقياس التوجيه — لا وعد كاذب).
"""
from __future__ import annotations

import logging
from typing import Any

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext
from aiogram.utils.keyboard import InlineKeyboardBuilder

from database.constants import PAYMENT_PROVIDER_CODES
from services.payment_service import payment_service
from services.permission_service import permission_service
from utils.callback_factories import TsaAdminCallback
from utils.security import esc
from utils.translations import get_text, get_user_language

router = Router()
logger = logging.getLogger(__name__)

# [D-7] قدرات المزوّدين — صف لكل قدرة (usdt = رحلة TXID الكريبتو):
# (provider, code, اسم i18n موحّد, ترويسة العرض, مفتاح شاشة المزوّد)
_AUTO_CAPABILITIES = (
    ("tsa_syriatel", "syriatel_cash",
     "paym_auto_name_syriatel", "payadm2_method_syriatel", "syriatel"),
    ("tsa_sham", "sham_cash",
     "paym_auto_name_sham", "payadm2_method_sham", "sham"),
    ("tsa_crypto", "usdt",
     "paym_auto_name_usdt", "payadm2_method_crypto", "usdt"),
)


def _lang_of(user) -> str:
    return get_user_language(user)


async def _auto_status(provider: str, lang: str) -> str:
    """[D-7] الحالة بمقياس deposit_readiness الواحد — نفس مقياس التوجيه
    والشارة (عقد المقياس الواحد: لا وعد ⚡ كاذب)."""
    from services.deposit_readiness import auto_journey_blockers
    if provider == "tsa_crypto":
        return get_text("apa_ready", lang)  # الكريبتو جاهز بلا وجهة KV
    blockers = await auto_journey_blockers(provider)
    if not blockers:
        return get_text("apa_ready", lang)
    items = "، ".join(get_text(k, lang) for k in blockers)
    return get_text("apa_not_ready", lang, items=items)


async def _display_auto_methods_list(update_obj, user: Any,
                                     edit_message: bool = False) -> None:
    lang = _lang_of(user)
    try:
        methods = await payment_service.get_all_payment_methods(only_active=False)
        by_code = {m.code: m for m in methods if getattr(m, "code", None)}
        builder = InlineKeyboardBuilder()
        lines = []
        for provider, code, name_key, label_key, which in _AUTO_CAPABILITIES:
            existing = by_code.get(code)
            status = await _auto_status(provider, lang)
            # [V21.1/FIX-T3 — بلاغ ميداني: «إعدادات المزوّد 3 مرات»] نص
            # مُسمّى بقدرة الزر (سيريتيل/شام/USDT) بدل النص الواحد العام.
            provider_btn = types.InlineKeyboardButton(
                text=get_text("apa_provider_btn_named", lang,
                              name=get_text(name_key, lang)),
                callback_data=TsaAdminCallback(
                    action="keys" if provider == "tsa_crypto"
                    else "provider", value=which).pack())
            if existing:
                mark = "✅" if existing.is_active else "🚫"
                lines.append(
                    f"{mark} {get_text(label_key, lang)} — "
                    + get_text("apa_row_exists", lang, status=status))
                builder.row(
                    provider_btn,
                    types.InlineKeyboardButton(
                        text=f"✏️ {esc(existing.name[:24])}",
                        callback_data=f"ap_edit_{existing.id}"))
                builder.row(
                    types.InlineKeyboardButton(
                        text=get_text("adm_paym_delete_btn", lang),
                        callback_data=f"ap_del_ask_{existing.id}"))
            else:
                lines.append(
                    f"➖ {get_text(label_key, lang)} — "
                    + get_text("apa_row_missing", lang))
                builder.row(
                    types.InlineKeyboardButton(
                        text=get_text("apa_create_btn", lang),
                        callback_data=f"apa_create_{code}"),
                    provider_btn)
        builder.row(types.InlineKeyboardButton(
            text=get_text("btn_back", lang), callback_data="adm_paym"))
        text = get_text("apa_title", lang) + "\n\n" + "\n".join(lines)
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
        logger.error(f"Error in _display_auto_methods_list: {e}")


@router.callback_query(F.data.in_({"apa_screen", "ap_kind_auto"}))
async def auto_methods_screen(callback: types.CallbackQuery, user: Any):
    lang = _lang_of(user)
    if not permission_service.has_permission(user.role, "manage_payment_methods"):
        return await callback.answer(get_text("err_no_permission", lang), show_alert=True)
    await _display_auto_methods_list(callback, user, edit_message=True)
    await callback.answer()


@router.callback_query(F.data.startswith("apa_create_"))
async def auto_create_method(callback: types.CallbackQuery,
                             state: FSMContext, user: Any):
    """«إنشاء طريقة الزبائن»: يُنشئ الصف بكود المزوّد + الاسم الموحّد (i18n)
    ثم يفتح شاشة المزوّد مباشرة (tsa_provider_screen / tsa_keys_screen)
    لإكمال الوجهة — لا نصوص تعليمات هنا قط (المزوّد يوجّه رحلة الزبون)."""
    lang = _lang_of(user)
    try:
        if not permission_service.has_permission(user.role, "manage_payment_methods"):
            return await callback.answer(get_text("err_no_permission", lang), show_alert=True)
        code = callback.data.partition("apa_create_")[2]
        spec = next((s for s in _AUTO_CAPABILITIES if s[1] == code), None)
        provider = PAYMENT_PROVIDER_CODES.get(code)
        if not spec or not provider:
            return await callback.answer(get_text("err_generic_short", lang), show_alert=True)
        _, _, name_key, _label, which = spec
        methods = await payment_service.get_all_payment_methods(only_active=False)
        if any(getattr(m, "code", None) == code for m in methods):
            return await callback.answer(get_text("err_generic_short", lang), show_alert=True)
        ok = await payment_service.add_payment_method(
            get_text(name_key, lang), "",  # تعليمات فارغة — المزوّد يوجّه
            user.telegram_id, code=code)
        if not ok:
            return await callback.answer(get_text("adm_paym_add_failed", lang), show_alert=True)
        # فتح شاشة المزوّد مباشرة لإكمال وجهة الاستقبال (D-7: التوجيه
        # والتعليمات من عند المزوّد — شاشة الطرق التلقائية لا تحرر نصوصاً)
        await callback.answer(
            get_text("apa_created", lang, name=get_text(name_key, lang)))
        if provider == "tsa_crypto":
            from modules.admin.handlers.admin_pay import tsa_keys_screen
            await tsa_keys_screen(
                callback, TsaAdminCallback(action="keys"), user, state)
        else:
            from modules.admin.handlers.admin_pay_setup import tsa_provider_screen
            await tsa_provider_screen(
                callback, TsaAdminCallback(action="provider", value=which),
                user, state)
    except Exception as e:
        logger.error(f"Error in auto_create_method: {e}")
        await callback.answer(get_text("err_internal_error", lang), show_alert=True)
