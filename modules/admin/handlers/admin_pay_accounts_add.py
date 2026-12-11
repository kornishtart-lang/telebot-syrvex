"""modules/admin/handlers/admin_pay_accounts_add.py — ➕ إضافة حسابات
سيريتيل كاش (الإدخال الموحّد) [V23-HUB · انقسام عن admin_pay_accounts].

[بلاغ المالك 2026-12-10 — «اضافة رقم حساب في بوتي معقدة... واجهة غريبة»]:
المسار القديم كان يتطلب ضبط الرئيسي عبر FSM «ضبط الوجهة» (رقم → كود) ثم
إضافة الإضافيين من شاشة أخرى — مساران لنفس السؤال. الآن **الإدخال الموحّد
وحده يحكم كل شيء** (نمط بوت «Store Pro» المرجعي):

  «الرقم • الكود» أو «الرقم • الكود • السقف» — برسالة واحدة:
  * لا رئيسي بعد (أول حساب للمتجر) → يصبح **الحساب الرئيسي** مباشرة
    (tsa_syriatel_gsm + tsa_syriatel_cash_code [+ tsa_syriatel_primary_cap]).
  * الرقم = رقم الرئيسي الحالي → تحديث كوده وسقفه.
  * رقم جديد → حساب إضافي (القائمة القائمة كما كانت)؛ الرقم الموجود
    في الإضافيين → تحديثه (لا تكرار).

الخصوصية (عقد D-17): الرقم داخلي للتحقق حصراً؛ الكود هو ما يراه الزبون.
أمثلة المطالبات صيغ عامة (09XXXXXXXX • 00XXXXXX) — **لا أرقام حقيقية
في أي نص** (حراسة V23-G1).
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

from modules.admin.handlers.admin_pay_common import (
    _SYR_GSM_RE,
    _TSA_CODE_RE,
    TsaSetupState,
    _is_manage_store,
    _lang_of,
)

router = Router()
logger = logging.getLogger(__name__)

# رقم الحساب (10 خانات تبدأ 09) وكود العرض (4..16 رقماً/حرفاً إنجليزياً)
_ACC_GSM_RE = _SYR_GSM_RE
_ACC_CODE_RE = _TSA_CODE_RE

# [V12] فاصل الإدخال الموحّد في رسالة واحدة — أي من:
# «09XXXXXXXX • 00XXXXXX» / «09XXXXXXXX • 00XXXXXX • 15000» / سطرين ومسافة.
_ACC_COMBINED_SEPARATORS = "•·,|/-\t "


def _split_combined(raw: str) -> list[str]:
    """[V12] تفكيك «رقم • كود • سقف؟» لأجزائه (أي فاصل معقول)."""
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


def _parse_cap(raw: str):
    """[V22-CAP] تحليل السقف: int موجب أو 0 (تجاري) · قيمة غير صالحة → -1."""
    try:
        value = int(str(raw).strip())
    except (ValueError, TypeError):
        return -1
    return value if value >= 0 else -1


async def _save_account_pair(message: Message, state: FSMContext, user,
                              lang: str, gsm: str, code: str,
                              cap=None, *, force_primary: bool = False) -> None:
    """[V23-HUB] المسار المشترك — الأول أو الرئيسي أو الإضافي (عقد واحد):

    * لا رئيسي مكتمل بعد → هذا الحساب **هو الرئيسي** (KV gsm + code،
      والسقف إن كُتب). أول حساب للمتجر يعمل فوراً بلا أي خطوة إضافية
      (بلاغ «الربط معقد» — نمط Store Pro: أرسل الرقم والكود فقط).
    * gsm = الرئيسي (أو force_primary من تحرير «استبدال كامل») → تحديث
      كوده ورقمه وسقفه (لا صف مكرر في الإضافيين).
    * غير ذلك → القائمة الإضافية كما كانت: رقم موجود يُحدَّث، جديد يُضاف.
    """
    from database.manager import db_manager
    await state.clear()
    primary_gsm = await settings_service.get_tsa_syriatel_gsm()
    primary_code = await settings_service.get_tsa_syriatel_cash_code()
    accounts = await settings_service.get_tsa_syriatel_accounts()

    if force_primary or not primary_gsm or not primary_code or gsm == primary_gsm:
        # رئيسي (أول حساب أو تحديث/استبدال الرئيسي) — KV حصراً؛ وأي صف
        # مكرر بذات الرقم في الإضافيين يُستبعد (تنظيف الدورة القديمة).
        accounts = [a for a in accounts
                    if str(a.get("gsm") or "") != gsm]
        # [V22.1-HOTFIX — بلاغ المالك 2026-12-11 «عطاني أنه تمت الإضافة
        # ولم يُضف»]: set_setting يبتلع خطأ الكتابة ويُعيد False — تُنفَّذ
        # الكتابات كلها ثم أي فشل → فشل صريح، لا نجاح كاذب.
        saved = await settings_service.set_tsa_syriatel_accounts(
            accounts, admin_id=user.telegram_id)
        saved &= await settings_service.set_setting(
            "tsa_syriatel_gsm", gsm, admin_id=user.telegram_id)
        saved &= await settings_service.set_setting(
            "tsa_syriatel_cash_code", code, admin_id=user.telegram_id)
        saved &= await settings_service.set_setting(
            "tsa_syriatel_primary_cap",
            str(int(cap)) if cap is not None else "",
            admin_id=user.telegram_id)
        if not saved:
            logger.error(
                "V22.1: فشل حفظ الحساب الرئيسي في قاعدة البيانات "
                "(gsm=%s, extras=%s) — رسالة فشل صريحة للأدمن",
                gsm, len(accounts))
            await message.answer(
                get_text("tsaadm_accounts_save_failed", lang))
            return
        cap_note = "" if cap is None else f" cap={cap}"
        is_first = not force_primary and (not primary_gsm or not primary_code)
        await db_manager.add_audit_log(
            admin_id=user.telegram_id, action="TSA_SETTINGS_UPDATED",
            target_type="TSA", target_id="tsa_syriatel_gsm",
            details=f"{'تعيين' if is_first else 'تحديث'} "
                    f"الحساب الرئيسي gsm={gsm} code=[REDACTED]{cap_note}")
        saved_key = ("tsaadm_accounts_saved_primary" if is_first
                     else "tsaadm_accounts_saved_primary_update")
    else:
        for acc in accounts:
            if str(acc.get("gsm") or "") == gsm:
                acc["code"] = code
                if cap is None:
                    acc.pop("cap", None)
                else:
                    acc["cap"] = int(cap)
                break
        else:
            row = {"gsm": gsm, "code": code}
            if cap is not None:
                row["cap"] = int(cap)
            accounts.append(row)
        saved = await settings_service.set_tsa_syriatel_accounts(
            accounts, admin_id=user.telegram_id)
        if not saved:
            # [V22.1-HOTFIX] فشل الكتابة → فشل صريح لا نجاح كاذب.
            logger.error(
                "V22.1: فشل حفظ حساب سيريتيل كاش الإضافي في قاعدة البيانات "
                "(total=%s) — رسالة فشل صريحة للأدمن", len(accounts))
            await message.answer(
                get_text("tsaadm_accounts_save_failed", lang))
            return
        cap_note = "" if cap is None else f" cap={cap}"
        await db_manager.add_audit_log(
            admin_id=user.telegram_id, action="TSA_SETTINGS_UPDATED",
            target_type="TSA", target_id="tsa_syriatel_accounts",
            details=f"add/update account gsm={gsm} code=[REDACTED]{cap_note} "
                    f"(total={len(accounts)})")
        saved_key = "tsaadm_accounts_saved"

    # [V23.2 — بلاغ المالك 2026-12-11 «أريد أكثر من رقم لكل واحد كوده ويظهر
    # أكثر من كود للزبون»]: تأكيد صريح بعد كل حفظ ناجح بعدد الأكواد التي
    # سيراها الزبائن فعلاً في شاشة الدفع — نفس مقياس شاشة الزبون حرفياً
    # (syriatel_eligible_accounts: الرئيسي + الإضافيين بثنائي مكتمل) — يقطع
    # الشك عند جذره: «أُضيف الحساب، لكن كم كوداً سيرى زبوني الآن؟».
    from services.deposit_readiness import syriatel_eligible_accounts
    visible = len(await syriatel_eligible_accounts())
    if visible <= 1:
        codes_note = get_text("tsaadm_acc_codes_now_one", lang)
    elif visible == 2:
        codes_note = get_text("tsaadm_acc_codes_now_two", lang)
    else:
        codes_note = get_text("tsaadm_acc_codes_now_multi",
                              lang, count=visible)
    await message.answer(
        get_text(saved_key, lang, code=esc(code)) + "\n\n" + codes_note,
        parse_mode="HTML")
    from modules.admin.handlers.admin_pay_accounts import _ops_screen_payload
    text, markup = await _ops_screen_payload(lang)
    await message.answer(text, reply_markup=markup, parse_mode="HTML")


@router.callback_query(TsaAdminCallback.filter(F.action == "acc_add"))
async def tsa_accounts_add_prompt(callback: CallbackQuery,
                                  callback_data: TsaAdminCallback,
                                  user, state: FSMContext):
    """[V8 → V22-CAP → V23-HUB] ➕ إضافة حساب — الإدخال الموحّد بثلاثة
    أجزاء (السقف اختياري؛ أول حساب يصبح الرئيسي مباشرة)."""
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


@router.message(TsaSetupState.waiting_acc_gsm)
async def tsa_accounts_gsm_save(message: Message, state: FSMContext, user):
    """[V12 → V23-HUB] الإدخال الموحّد: «الرقم • الكود • السقف؟» —
    السقف اختياري (0 = تجاري بلا سقف). رسالة برقم صحيح فقط → المسار
    التسلسلي القائم كما هو (بلا أي تغيير سلوكي لمن يعرف الخطوتين)."""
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
    cap = None
    if len(parts) == 3:
        cap = _parse_cap(parts[2])
        if cap < 0:
            await message.answer(get_text("tsaadm_acc_cap_invalid", lang))
            return
    if len(parts) in (2, 3) and _ACC_GSM_RE.match(parts[0]) \
            and _ACC_CODE_RE.match(parts[1]):
        await _save_account_pair(message, state, user, lang,
                                 parts[0], parts[1], cap)
        return
    if len(parts) == 1 and _ACC_GSM_RE.match(parts[0]):
        pass  # رقم فقط → الخطوتان القائمتان كما هما
    else:
        await message.answer(get_text("tsaadm_setup_invalid_gsm", lang))
        return
    await state.update_data(acc_gsm=parts[0], acc_cap=cap)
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
    """[V8 → V23-HUB] خطوة 2 (المسار التسلسلي القائم): كود الحساب (وسقفه
    إن كُتب «كود • سقف») → الحفظ عبر المسار المشترك."""
    lang = _lang_of(user)
    if not await _is_manage_store(user):
        await state.clear()
        await message.answer(get_text("err_no_permission", lang))
        return
    data = await state.get_data()
    gsm = str(data.get("acc_gsm") or "").strip()
    cap = data.get("acc_cap")
    raw = (message.text or "").strip()
    parts = _split_combined(raw)
    if len(parts) == 2:
        code_part, cap_part = parts[0], parts[1]
        parsed_cap = _parse_cap(cap_part)
        if parsed_cap >= 0:
            cap = parsed_cap
        else:
            code_part = raw  # ليس سقفاً صالحاً — كامل النص هو الكود
    else:
        code_part = raw
    if not _ACC_CODE_RE.match(code_part) or not gsm:
        await message.answer(get_text("tsaadm_setup_invalid_code", lang))
        return
    await _save_account_pair(message, state, user, lang, gsm, code_part, cap)
