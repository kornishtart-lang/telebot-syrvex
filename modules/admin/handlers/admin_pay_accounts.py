"""modules/admin/handlers/admin_pay_accounts.py — 📶 سيريتيل كاش: الحسابات
والأرصدة والسعة [V8-JOURNEY-FIX / V10-SPLIT · إعادة بناء V22-CAP].

[شرح المالك 2026-12-10 — «هذا النظام ضعيف جداً مقارنة ببوت نوفا خصوصاً
لوحة الأدمن»]: تعدد حسابات سيريتيل ليس تناوباً أعمى — كل حساب (رقم داخلي
+ كود عرض) له **سقف رصيد 15000 ل.س** (تحديث سيريتيل 2025؛ كان 5500)،
فالمتجر يضيف حسابات حتى يوسّع استقباله، والزبون يرى الأكواد كلها ويحوّل
إلى أيٍّ منها فالكود الممتلئ يُعلَّم له.

هذه الشاشة الواحدة تجمع ما كان مبعثراً (بلاغ «اللوحة عشوائية وملبكة»):
  * قائمة الحسابات (الرئيسي + الإضافية): الكود للزبون · الرقم داخلي ·
    الرصيد/السقف · الحالة (✅ متاح / 🟡 يقترب / ⛔ ممتلئ / ❓ غير مقروء) ·
    عمر آخر قراءة.
  * ➕ إضافة/تحديث حساب: «الرقم • الكود» أو «الرقم • الكود • السقف»
    (السقف اختياري — 0 = تجاري بلا سقف «الدفع اليدوي»).
  * ✏️ تحرير كود/سقف حساب قائم · 🗑 حذف إضافي بالفهرس.
  * 🔄 مزامنة الأرصدة (جولة خلفية بإيقاع الوثائق: نداءان/دقيقة).
  * 👁 معاينة شاشة الزبون حرفياً (برهان خصوصية: لا رقم حقيقي فيها).
  * 📏 سقف الحساب الافتراضي للمتجر (15000 افتراضياً).

الحسابات تُخزَّن KV ``tsa_syriatel_accounts`` ({"gsm","code","cap"?}) —
انظر services/syriatel_capacity.py (مقياس الحالة الموحّد).
FSM قصير العمر بنمط admin_providers؛ الصلاحية manage_store عبر بادئة
tsaadm: (ميدلوير) + إعادة فحص داخلية للرسائل.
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

from modules.admin.handlers.admin_pay_common import (  # [V22-CAP-SPLIT] ورقة
    # بلا دورة استيراد — كان الاستيراد من admin_pay_setup يفجّر دورة عند
    # استيراد هذه الوحدة مباشرة (راجع docstring admin_pay_common).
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

# [V12] فاصل الإدخال الموحد في رسالة واحدة — أي من:
# «0992601782 • 00293687» / «0992601782 • 00293687 • 15000» / سطرين ومسافة.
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


# ── 📶 شاشة الحسابات والأرصدة (V22-CAP: كل سيريتيل كاش في مكان واحد) ──────

def _state_line(lang: str, row: dict) -> str:
    """سطر الحالة لكل حساب — من مقياس الحالة الموحّد (KV فقط)."""
    from services import syriatel_capacity
    cap = row.get("cap")
    bal = row.get("bal")
    state = row.get("state")
    age = row.get("bal_age_min")
    age_txt = (get_text("tsaadm_acc_age", lang, min=age)
               if age is not None else "")
    if bal is None:
        return (get_text("tsaadm_acc_state_unknown", lang) + age_txt)
    if cap == 0:
        return (get_text("tsaadm_acc_state_unlimited", lang,
                         bal=f"{bal:,}") + age_txt)
    if state == syriatel_capacity.STATE_FULL:
        line = get_text("tsaadm_acc_state_full", lang)
    elif state == syriatel_capacity.STATE_NEAR:
        line = get_text("tsaadm_acc_state_near", lang,
                        remaining=f"{row.get('remaining'):,}")
    else:
        line = get_text("tsaadm_acc_state_ok", lang,
                        remaining=f"{row.get('remaining'):,}")
    return (get_text("tsaadm_acc_bal_line", lang,
                     bal=f"{bal:,}", cap=f"{cap:,}", state=line) + age_txt)


async def _ops_screen_payload(lang: str):
    """نص + كيبورد شاشة سيريتيل كاش الكاملة — الحسابات والأرصدة والسعة."""
    from services import syriatel_capacity
    states = await syriatel_capacity.account_states()
    default_cap = await settings_service.get_tsa_syriatel_capacity_default()
    text = get_text("tsaadm_accounts_title", lang) + "\n"
    text += get_text("tsaadm_accounts_privacy_line", lang) + "\n\n"
    kb = InlineKeyboardBuilder()
    if not states:
        text += get_text("tsaadm_provider_code_missing", lang) + "\n"
        text += "\n" + get_text("tsaadm_accounts_empty", lang)
    for idx, row in enumerate(states):
        header = (get_text("tsaadm_accounts_primary_line", lang,
                           code=esc(str(row.get("code") or "")),
                           gsm=esc(str(row.get("gsm") or "")))
                  if row.get("primary")
                  else get_text(
                      "tsaadm_accounts_extra_line", lang, idx=idx,
                      code=esc(str(row.get("code") or "")),
                      gsm=esc(str(row.get("gsm") or ""))))
        cap_note = ""
        if not row.get("primary") and row.get("cap") is not None \
                and int(row["cap"]) == 0:
            cap_note = "\n" + get_text("tsaadm_acc_own_cap_unlimited", lang)
        elif (not row.get("primary") and row.get("cap") is not None
              and int(row["cap"]) > 0):
            cap_note = "\n" + get_text(
                "tsaadm_acc_own_cap_line", lang, cap=f"{int(row['cap']):,}")
        text += header + "\n" + _state_line(lang, row) + cap_note + "\n"
    text += "\n" + get_text("tsaadm_acc_cap_default_line", lang,
                            cap=f"{default_cap:,}")
    text += "\n" + get_text("tsaadm_acc_footer", lang)
    kb.row(InlineKeyboardButton(
        text=get_text("btn_tsa_acc_add", lang),
        callback_data=TsaAdminCallback(action="acc_add").pack()),
        InlineKeyboardButton(
            text=get_text("btn_tsa_acc_sync", lang),
            callback_data=TsaAdminCallback(action="acc_sync").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_tsa_acc_preview", lang),
        callback_data=TsaAdminCallback(action="acc_preview").pack()),
        InlineKeyboardButton(
            text=get_text("btn_tsa_acc_cap", lang, value=f"{default_cap:,}"),
            callback_data=TsaAdminCallback(action="acc_cap").pack()))
    for idx in range(len(states)):
        label = (get_text("btn_tsa_acc_edit_primary", lang)
                 if states[idx].get("primary")
                 else get_text("btn_tsa_acc_edit", lang, idx=idx))
        kb.row(InlineKeyboardButton(
            text=label,
            callback_data=TsaAdminCallback(
                action="acc_edit", value=str(idx)).pack()))
    for idx in range(1, len(states)):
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
    """[V8 → V22-CAP] 📶 شاشة سيريتيل كاش الكاملة: الحسابات والأرصدة
    والسعة — ما كان مبعثراً عبر الشاشات صار هنا (بلاغ «اللوحة عشوائية»)."""
    lang = _lang_of(user)
    if not await _is_manage_store(user):
        return await callback.answer(get_text("err_no_permission", lang),
                                     show_alert=True)
    if state:
        await state.clear()
    text, markup = await _ops_screen_payload(lang)
    await callback.message.edit_text(
        text, reply_markup=markup, parse_mode="HTML")
    await callback.answer()


# ── 🔄 مزامنة الأرصدة (جولة خلفية بإيقاع الوثائق) ─────────────────────────

@router.callback_query(TsaAdminCallback.filter(F.action == "acc_sync"))
async def tsa_accounts_sync(callback: CallbackQuery,
                            callback_data: TsaAdminCallback, user):
    """[V22-CAP] جولة كاملة في الخلفية (create_task بلا حجب): قراءة رصيد كل
    حساب مؤهل عبر ``syriatel_balance_for`` بإيقاع ≥31ث بين النداءين (نداءان/
    دقيقة — حد الوثائق الحية). النتائج تظهر عند إعادة فتح الشاشة — عقد
    الصدق: التنبيه يشرح الإيقاع بلا وعد لحظي كاذب."""
    lang = _lang_of(user)
    if not await _is_manage_store(user):
        return await callback.answer(get_text("err_no_permission", lang),
                                     show_alert=True)
    from services import syriatel_capacity
    if syriatel_capacity.spawn_full_sync():
        await callback.answer(
            get_text("tsaadm_acc_sync_toast", lang), show_alert=True)
    else:
        await callback.answer(
            get_text("tsaadm_acc_sync_running_toast", lang))


# ── 👁 معاينة شاشة الزبون (برهان الخصوصية D-17) ────────────────────────────

@router.callback_query(TsaAdminCallback.filter(F.action == "acc_preview"))
async def tsa_accounts_preview(callback: CallbackQuery,
                               callback_data: TsaAdminCallback, user):
    """[V22-CAP] ما يراه الزبون حرفياً: كتلة الأكواد بعلامات السعة كما في
    افتتاحية الإيداع (deposit_auto_intro) — **بلا أي رقم حقيقي** (برهان
    الخصوصية: ما يراه الأدمن هنا هو ما يراه الزبون تماماً، لا أكثر)."""
    lang = _lang_of(user)
    if not await _is_manage_store(user):
        return await callback.answer(get_text("err_no_permission", lang),
                                     show_alert=True)
    from services import syriatel_capacity
    states = await syriatel_capacity.account_states()
    if not states:
        return await callback.answer(
            get_text("tsaadm_provider_code_missing", lang), show_alert=True)

    def _marker(st: str) -> str:
        if st == syriatel_capacity.STATE_FULL:
            return " " + get_text("tsa_dep_code_state_full", lang)
        if st == syriatel_capacity.STATE_NEAR:
            return " " + get_text("tsa_dep_code_state_near", lang)
        if st == syriatel_capacity.STATE_OK:
            return " " + get_text("tsa_dep_code_state_ok", lang)
        return ""

    lines = [f"<code>{esc(str(r.get('code') or ''))}</code>"
             f"{_marker(str(r.get('state') or ''))}" for r in states]
    codes_block = "\n".join(lines)
    if len(lines) >= 2:
        codes_block += "\n" + get_text("tsa_dep_cards_note", lang)
    text = (get_text("tsaadm_acc_preview_title", lang) + "\n\n"
            + codes_block + "\n\n" + get_text("tsaadm_acc_preview_footer", lang))
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=TsaAdminCallback(action="accounts").pack()))
    await callback.message.edit_text(
        text, reply_markup=kb.as_markup(), parse_mode="HTML")
    await callback.answer()


# ── 📏 سقف الحساب الافتراضي (KV) ──────────────────────────────────────────

@router.callback_query(TsaAdminCallback.filter(F.action == "acc_cap"))
async def tsa_accounts_cap_prompt(callback: CallbackQuery,
                                  callback_data: TsaAdminCallback, user,
                                  state: FSMContext):
    lang = _lang_of(user)
    if not await _is_manage_store(user):
        return await callback.answer(get_text("err_no_permission", lang),
                                     show_alert=True)
    await state.set_state(TsaSetupState.waiting_acc_cap)
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data=TsaAdminCallback(action="accounts").pack()))
    await callback.message.edit_text(
        get_text("tsaadm_acc_cap_prompt", lang),
        reply_markup=kb.as_markup(), parse_mode="HTML")
    await callback.answer()


@router.message(TsaSetupState.waiting_acc_cap)
async def tsa_accounts_cap_save(message: Message, state: FSMContext, user):
    """حفظ سقف المتجر الافتراضي (ل.س) — 0 = كل الحسابات تجارية بلا سقف."""
    lang = _lang_of(user)
    if not await _is_manage_store(user):
        await state.clear()
        await message.answer(get_text("err_no_permission", lang))
        return
    value = _parse_cap((message.text or "").strip())
    await state.clear()
    if value < 0:
        await message.answer(get_text("tsaadm_acc_cap_invalid", lang))
        return
    await settings_service.set_setting(
        "tsa_syriatel_capacity_syp", str(value), admin_id=user.telegram_id)
    from database.manager import db_manager
    await db_manager.add_audit_log(
        admin_id=user.telegram_id, action="TSA_SETTINGS_UPDATED",
        target_type="TSA", target_id="tsa_syriatel_capacity_syp",
        details=f"سقف حساب سيريتيل الافتراضي = {value} ل.س")
    await message.answer(
        get_text("tsaadm_acc_cap_saved", lang, cap=f"{value:,}"),
        parse_mode="HTML")
    text, markup = await _ops_screen_payload(lang)
    await message.answer(text, reply_markup=markup, parse_mode="HTML")


# ── ➕ إضافة/تحديث حساب (الإدخال الموحّد «رقم • كود • سقف؟») ───────────────

@router.callback_query(TsaAdminCallback.filter(F.action == "acc_add"))
async def tsa_accounts_add_prompt(callback: CallbackQuery,
                                  callback_data: TsaAdminCallback,
                                  user, state: FSMContext):
    """[V8 → V22-CAP] ➕ إضافة حساب — الإدخال الموحّد بثلاثة أجزاء (السقف
    اختياري؛ الرقم الموجود يُحدَّث كوده وسقفه لا يكرَّر)."""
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
                             lang: str, gsm: str, code: str,
                             cap=None) -> None:
    """[V12 → V22-CAP] حفظ الثنائي (رقم+كود) وسقفه الاختياري — المسار
    المشترك: رقم موجود → تحديث كوده وسقفه؛ رقم جديد → إضافة + تدقيق."""
    await state.clear()
    accounts = await settings_service.get_tsa_syriatel_accounts()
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
    await settings_service.set_tsa_syriatel_accounts(
        accounts, admin_id=user.telegram_id)
    from database.manager import db_manager
    cap_note = "" if cap is None else f" cap={cap}"
    await db_manager.add_audit_log(
        admin_id=user.telegram_id, action="TSA_SETTINGS_UPDATED",
        target_type="TSA", target_id="tsa_syriatel_accounts",
        details=f"add/update account gsm={gsm} code=[REDACTED]{cap_note} "
                f"(total={len(accounts)})")
    await message.answer(
        get_text("tsaadm_accounts_saved", lang, code=esc(code)),
        parse_mode="HTML")
    text, markup = await _ops_screen_payload(lang)
    await message.answer(text, reply_markup=markup, parse_mode="HTML")


@router.message(TsaSetupState.waiting_acc_gsm)
async def tsa_accounts_gsm_save(message: Message, state: FSMContext, user):
    """[V12 → V22-CAP] الإدخال الموحّد: «الرقم • الكود • السقف؟» —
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
    """[V8 → V22-CAP] خطوة 2 (المسار التسلسلي القائم): كود الحساب (وسقفه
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


# ── ✏️ تحرير كود/سقف حساب قائم ─────────────────────────────────────────────

@router.callback_query(TsaAdminCallback.filter(F.action == "acc_edit"))
async def tsa_accounts_edit_prompt(callback: CallbackQuery,
                                   callback_data: TsaAdminCallback,
                                   user, state: FSMContext):
    """[V22-CAP] تحرير حساب قائم بالفهرس (0 = الرئيسي): كود جديد فقط أو
    «كود • سقف» (سقف الحساب هذا — 0 تجاري). الرقم الداخلي لا يُغيَّر هنا."""
    lang = _lang_of(user)
    if not await _is_manage_store(user):
        return await callback.answer(get_text("err_no_permission", lang),
                                     show_alert=True)
    try:
        idx = int(str(callback_data.value or "0"))
    except (TypeError, ValueError):
        idx = 0
    await state.update_data(acc_edit_idx=idx)
    await state.set_state(TsaSetupState.waiting_acc_edit)
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data=TsaAdminCallback(action="accounts").pack()))
    current = ""
    if idx == 0:
        current = await settings_service.get_tsa_syriatel_cash_code()
    else:
        accounts = await settings_service.get_tsa_syriatel_accounts()
        if 1 <= idx <= len(accounts):
            current = str(accounts[idx - 1].get("code") or "")
    prompt = get_text("tsaadm_acc_edit_prompt", lang)
    if current:
        prompt += "\n" + get_text("tsaadm_setup_current", lang,
                                   current=esc(current))
    await callback.message.edit_text(
        prompt, reply_markup=kb.as_markup(), parse_mode="HTML")
    await callback.answer()


@router.message(TsaSetupState.waiting_acc_edit)
async def tsa_accounts_edit_save(message: Message, state: FSMContext, user):
    """حفظ الكود (وسقف الحساب اختيارياً): idx=0 → KV الرئيسية (الكود +
    ``tsa_syriatel_primary_cap``) · idx≥1 → الحساب الإضافي بالفهرس."""
    lang = _lang_of(user)
    if not await _is_manage_store(user):
        await state.clear()
        await message.answer(get_text("err_no_permission", lang))
        return
    data = await state.get_data()
    try:
        idx = int(data.get("acc_edit_idx") or 0)
    except (TypeError, ValueError):
        idx = 0
    raw = (message.text or "").strip()
    parts = _split_combined(raw)
    code_part, cap = raw, None
    if len(parts) == 2:
        parsed_cap = _parse_cap(parts[1])
        if parsed_cap >= 0:
            code_part, cap = parts[0], parsed_cap
    if not _ACC_CODE_RE.match(code_part):
        await message.answer(get_text("tsaadm_setup_invalid_code", lang))
        return
    await state.clear()
    from database.manager import db_manager
    if idx == 0:
        await settings_service.set_setting(
            "tsa_syriatel_cash_code", code_part,
            admin_id=user.telegram_id)
        if cap is not None:
            await settings_service.set_setting(
                "tsa_syriatel_primary_cap", str(cap),
                admin_id=user.telegram_id)
        else:
            # إعادة الكتابة بقيمة فارغة = العودة لسقف المتجر الافتراضي
            await settings_service.set_setting(
                "tsa_syriatel_primary_cap", "", admin_id=user.telegram_id)
        await db_manager.add_audit_log(
            admin_id=user.telegram_id, action="TSA_SETTINGS_UPDATED",
            target_type="TSA", target_id="tsa_syriatel_cash_code",
            details=f"تحرير كود الرئيسي = [REDACTED]"
                    f"{' · سقف خاص ' + str(cap) + ' ل.س' if cap is not None else ''}")
    else:
        accounts = await settings_service.get_tsa_syriatel_accounts()
        if not (1 <= idx <= len(accounts)):
            await message.answer(get_text("err_generic_short", lang))
            return
        acc = accounts[idx - 1]
        acc["code"] = code_part
        if cap is None:
            acc.pop("cap", None)
        else:
            acc["cap"] = int(cap)
        await settings_service.set_tsa_syriatel_accounts(
            accounts, admin_id=user.telegram_id)
        await db_manager.add_audit_log(
            admin_id=user.telegram_id, action="TSA_SETTINGS_UPDATED",
            target_type="TSA", target_id="tsa_syriatel_accounts",
            details=f"تحرير حساب #{idx} gsm={acc.get('gsm')} "
                    f"code=[REDACTED]{'' if cap is None else f' · cap={cap}'}")
    await message.answer(
        get_text("tsaadm_acc_edit_saved", lang, code=esc(code_part)),
        parse_mode="HTML")
    text, markup = await _ops_screen_payload(lang)
    await message.answer(text, reply_markup=markup, parse_mode="HTML")


# ── 🗑 حذف حساب إضافي (V8 — كما هو) ───────────────────────────────────────

@router.callback_query(TsaAdminCallback.filter(F.action == "acc_del"))
async def tsa_accounts_del(callback: CallbackQuery,
                          callback_data: TsaAdminCallback,
                          user, state: FSMContext = None):
    """[V8] 🗑 حذف حساب إضافي بالفهرس (1=الأول) — توزيع الباقين."""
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
    text, markup = await _ops_screen_payload(lang)
    await callback.message.edit_text(
        text, reply_markup=markup, parse_mode="HTML")
