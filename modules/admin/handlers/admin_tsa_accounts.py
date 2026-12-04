"""modules/admin/handlers/admin_tsa_accounts.py — 🗂 إدارة حسابات سيريتيل
[V8-JOURNEY-FIX / V10-SPLIT] — فُصل من admin_tsa_setup.py احتراماً لحد
الـ500 سطر (عرف «الوظيفة الجديدة → ملف شقيق في موديولها» — نمط المحفظة).

تعدد حسابات سيريتيل للتناوب (حد إيداع أقصى لكل حساب لدى سيريتيل — حسابات
الأصدقاء/الأقارب): شاشة الحسابات (الرئيسي + الإضافية) · إضافة (رقم → كود
عرض) · حذف بالفهرس · تحديث الكود عند تكرار الرقم. الرقم الحقيقي داخلي
والزبون لا يرى إلا الكود (خصوصية التاجر).

FSM قصير العمر بنمط admin_providers الحرفي؛ الصلاحية manage_store عبر
بادئة tsaadm: (ميدلوير) + إعادة فحص داخلية للرسائل.
"""
from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from services.settings_service import settings_service
from utils.callback_factories import TsaAdminCallback
from utils.security import esc
from utils.translations import get_text

from modules.admin.handlers.admin_tsa_setup import (
    _SYR_GSM_RE,
    _TSA_CODE_RE,
    TsaSetupState,
    _is_manage_store,
    _lang_of,
)

router = Router()
logger = logging.getLogger(__name__)

# رقم الحساب الإضافي (نفس تحقق الرئيسي) وكود العرض للزبون
_ACC_GSM_RE = _SYR_GSM_RE
_ACC_CODE_RE = _TSA_CODE_RE

# [V12] فاصل الإدخال الموحد «الرقم • الكود» في رسالة واحدة — أي من:
# «0992601782 • 00293687» / «0992601782, 00293687» / سطرين أو مسافة.
_ACC_COMBINED_SEPARATORS = "•·,|/-\t "


def _split_combined(raw: str) -> list[str]:
    """[V12] تفكيك «رقم • كود» إلى جزأيه (أي فاصل معقول) — بلا regex معقدة."""
    parts, buf = [], []
    for ch in raw:
        if ch in _ACC_COMBINED_SEPARATORS:
            if buf:
                parts.append("".join(buf))
                buf = []
        else:
            buf.append(ch)
    if buf:
        parts.append("".join(buf))
    return parts

# ── 🗂 إدارة حسابات سيريتيل (V8: تعدد حسابات التناوب — حد إيداع لكل حساب) ───

async def _accounts_screen_payload(lang: str):
    """نص + كيبورد شاشة الحسابات — الرئيسي + الإضافية (الأدمن يرى الرقم
    الداخلي؛ الزبون لا يرى إلا الكود)."""
    gsm = await settings_service.get_tsa_syriatel_gsm()
    code = await settings_service.get_tsa_syriatel_cash_code()
    extras = await settings_service.get_tsa_syriatel_accounts()
    text = get_text("tsaadm_accounts_title", lang) + "\n\n"
    if gsm and code:
        text += get_text("tsaadm_accounts_primary_line", lang,
                         code=esc(code), gsm=esc(gsm)) + "\n"
    else:
        text += get_text("tsaadm_provider_code_missing", lang) + "\n"
    if extras:
        for idx, acc in enumerate(extras, start=1):
            text += get_text("tsaadm_accounts_extra_line", lang,
                             idx=idx, code=esc(str(acc.get("code") or "")),
                             gsm=esc(str(acc.get("gsm") or ""))) + "\n"
    else:
        text += "\n" + get_text("tsaadm_accounts_empty", lang)

    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text=get_text("btn_tsa_acc_add", lang),
        callback_data=TsaAdminCallback(action="acc_add").pack()))
    for idx in range(1, len(extras) + 1):
        kb.row(InlineKeyboardButton(
            text=get_text("btn_tsa_acc_del", lang, idx=idx),
            callback_data=TsaAdminCallback(
                action="acc_del", value=str(idx)).pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=TsaAdminCallback(
            action="provider", value="syriatel").pack()))
    return text, kb.as_markup()


@router.callback_query(TsaAdminCallback.filter(F.action == "accounts"))
async def tsa_accounts_screen(callback: CallbackQuery,
                               callback_data: TsaAdminCallback,
                               user, state: FSMContext = None):
    """[V8] 🗂 شاشة إدارة الحسابات: إضافة/حذف حسابات التناوب (أصدقاء/
    أقارب التاجر — كل حساب له حد إيداع أقصى لدى سيريتيل)."""
    lang = _lang_of(user)
    if not await _is_manage_store(user):
        return await callback.answer(get_text("err_no_permission", lang),
                                     show_alert=True)
    if state:
        await state.clear()
    text, markup = await _accounts_screen_payload(lang)
    await callback.message.edit_text(
        text, reply_markup=markup, parse_mode="HTML")
    await callback.answer()


@router.callback_query(TsaAdminCallback.filter(F.action == "acc_add"))
async def tsa_accounts_add_prompt(callback: CallbackQuery,
                                   callback_data: TsaAdminCallback,
                                   user, state: FSMContext):
    """[V8] ➕ إضافة حساب — خطوة 1: الرقم (داخلي للتحقق فقط)."""
    lang = _lang_of(user)
    if not await _is_manage_store(user):
        return await callback.answer(get_text("err_no_permission", lang),
                                     show_alert=True)
    await state.set_state(TsaSetupState.waiting_acc_gsm)
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data=TsaAdminCallback(action="accounts").pack()))
    await callback.message.edit_text(
        get_text("tsaadm_accounts_add_prompt", lang),
        reply_markup=kb.as_markup(), parse_mode="HTML")
    await callback.answer()


async def _save_account_pair(message: Message, state: FSMContext, user,
                               lang: str, gsm: str, code: str) -> None:
    """[V12] حفظ الثنائي (رقم+كود) — المسار المشترك للإدخال الموحد
    «الرقم • الكود» والمسار التسلسلي القائم على حد سواء (نفس عقد
    tsa_accounts_code_save حرفياً: تحديث كود رقم قائم/إضافة جديد + تدقيق)."""
    await state.clear()
    accounts = await settings_service.get_tsa_syriatel_accounts()
    # رقم موجود → تحديث كوده (لا تكرار)؛ رقم جديد → إضافة
    for acc in accounts:
        if str(acc.get("gsm") or "") == gsm:
            acc["code"] = code
            break
    else:
        accounts.append({"gsm": gsm, "code": code})
    await settings_service.set_tsa_syriatel_accounts(
        accounts, admin_id=user.telegram_id)
    from database.manager import db_manager
    await db_manager.add_audit_log(
        admin_id=user.telegram_id, action="TSA_SETTINGS_UPDATED",
        target_type="TSA", target_id="tsa_syriatel_accounts",
        details=f"add/update account gsm={gsm} code=[REDACTED] "
                f"(total={len(accounts)})")
    await message.answer(
        get_text("tsaadm_accounts_saved", lang, code=esc(code)),
        parse_mode="HTML")
    text, markup = await _accounts_screen_payload(lang)
    await message.answer(text, reply_markup=markup, parse_mode="HTML")


@router.message(TsaSetupState.waiting_acc_gsm)
async def tsa_accounts_gsm_save(message: Message, state: FSMContext, user):
    """[V12] الإدخال الموحّد: «الرقم • الكود» في رسالة واحدة (يفك التباس
    بلاغ المالك: أدخل القيمتين متبادلتين مرتين في المسار التسلسلي).
    رسالة برقم صحيح فقط → المسار التسلسلي القائم كما هو حرفياً (بلا
    أي تغيير سلوكي لمن يعرف الخطوتين)."""
    lang = _lang_of(user)
    if not await _is_manage_store(user):
        await state.clear()
        await message.answer(get_text("err_no_permission", lang))
        return
    raw = (message.text or "").strip()
    if not raw:
        await message.answer(get_text("tsaadm_setup_invalid_gsm", lang))
        return
    parts = _split_combined(raw)
    if len(parts) == 2:
        gsm, code = parts[0], parts[1]
        if _ACC_GSM_RE.match(gsm) and _ACC_CODE_RE.match(code):
            await _save_account_pair(message, state, user, lang, gsm, code)
            return
    elif len(parts) == 1 and _ACC_GSM_RE.match(parts[0]):
        pass  # رقم فقط → الخطوتان القائمتان كما هما
    else:
        # صيغة مزدوجة تالفة أو رقم غير صالح — إرشاد الصيغة الموحدة نفسها
        await message.answer(get_text("tsaadm_setup_invalid_gsm", lang))
        return
    await state.update_data(acc_gsm=parts[0])
    await state.set_state(TsaSetupState.waiting_acc_code)
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data=TsaAdminCallback(action="accounts").pack()))
    await message.answer(
        get_text("tsaadm_accounts_code_prompt", lang),
        reply_markup=kb.as_markup(), parse_mode="HTML")


@router.message(TsaSetupState.waiting_acc_code)
async def tsa_accounts_code_save(message: Message, state: FSMContext, user):
    """[V8] خطوة 2 (المسار التسلسلي القائم): كود الحساب → الحفظ — الآن عبر
    _save_account_pair المشترك (نفس عقد الخطوة نفسها حرفياً)."""
    lang = _lang_of(user)
    if not await _is_manage_store(user):
        await state.clear()
        await message.answer(get_text("err_no_permission", lang))
        return
    data = await state.get_data()
    gsm = str(data.get("acc_gsm") or "").strip()
    raw = (message.text or "").strip()
    if not _ACC_CODE_RE.match(raw) or not gsm:
        await message.answer(get_text("tsaadm_setup_invalid_code", lang))
        return
    await _save_account_pair(message, state, user, lang, gsm, raw)


@router.callback_query(TsaAdminCallback.filter(F.action == "acc_del"))
async def tsa_accounts_del(callback: CallbackQuery,
                           callback_data: TsaAdminCallback,
                           user, state: FSMContext = None):
    """[V8] 🗑 حذف حساب إضافي بالفهرس (1=الأول) — التوزيع على الباقين."""
    lang = _lang_of(user)
    if not await _is_manage_store(user):
        return await callback.answer(get_text("err_no_permission", lang),
                                     show_alert=True)
    try:
        idx = int(str(callback_data.value or "0"))
    except (TypeError, ValueError):
        idx = 0
    accounts = await settings_service.get_tsa_syriatel_accounts()
    if idx < 1 or idx > len(accounts):
        return await callback.answer(get_text("err_generic_short", lang))
    removed = accounts.pop(idx - 1)
    await settings_service.set_tsa_syriatel_accounts(
        accounts, admin_id=user.telegram_id)
    from database.manager import db_manager
    await db_manager.add_audit_log(
        admin_id=user.telegram_id, action="TSA_SETTINGS_UPDATED",
        target_type="TSA", target_id="tsa_syriatel_accounts",
        details=f"remove account gsm={removed.get('gsm')} "
                f"(remaining={len(accounts)})")
    await callback.answer(get_text("tsaadm_accounts_removed", lang))
    text, markup = await _accounts_screen_payload(lang)
    await callback.message.edit_text(
        text, reply_markup=markup, parse_mode="HTML")


