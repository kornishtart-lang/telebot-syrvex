"""modules/admin/handlers/admin_pay_accounts.py — 📶 سيريتيل كاش: لوحة
العمليات الموحّدة (Hub) [V8-JOURNEY-FIX / V10-SPLIT · V22-CAP · V23-HUB].

[بلاغ المالك 2026-12-10 — «هذا النظام ضعيف جداً وغير متطور مقارنة ببوت
النوفا خصوصاً لوحة الأدمن العشوائية الملبكة في سريتيل كاش» + مسار الوصول
الطويل (لوحة التحكم → الدفع والشحن → إعداد الدفع → الوجهات → ضبط سيريتيل
كاش → مطالبة نصية غريبة)]: هذه الشاشة صارت **الوجهة الوحيدة لكل سيريتيل
كاش** — تدخلان من بوابة الدفع (زر سيريتيل كاش) أو من شاشة الوجهات، وتجمع:

  * ترويسة الحالة: وجهة الاستقبال الداخلية + الدفع التلقائي العام + تفعيل
    سيريتيل كاش (زر التفعيل داخل الشاشة — لا مسار ضبط FSM منفصل بعدها).
  * قائمة الحسابات (الرئيسي + الإضافية): الكود للزبون · الرقم داخلي ·
    الرصيد/السقف · الحالة (✅ متاح / 🟡 يقترب / ⛔ ممتلئ / ❓ غير مقروء) ·
    عمر آخر قراءة.
  * ➕ إضافة حساب «الرقم • الكود • سقف؟» برسالة واحدة — **أول حساب يصبح
    الرئيسي مباشرة** (نمط Store Pro المرجعي) — انظر admin_pay_accounts_add.
  * ✏️ تحرير كود/سقف (والرئيسي: استبدال كامل «رقم • كود • سقف») · 🗑 حذف.
  * 🔄 مزامنة الأرصدة · 👁 معاينة شاشة الزبون (برهان خصوصية D-17) ·
    📏 سقف الحساب الافتراضي للمتجر.

مسار «ضبط الوجهة» القديم لسيريتيل (FSM رقم→كود) تقاعد من الواجهة —
شاشة الحسابات تغطيه (إضافة أول حساب = ضبط الرئيسي). شام كاش لم يُمسّ.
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

# [V23-HUB] الإدخال الموحّد + المسار المشترك للحفظ — موديول شقيق
# (حد الـ500 · ADR-0003: إعادة التصدير تحفظ كل مستورد قائم).
from modules.admin.handlers.admin_pay_accounts_add import (  # noqa: F401
    _split_combined,
    _parse_cap,
    _save_account_pair,
    tsa_accounts_add_prompt,
    tsa_accounts_gsm_save,
    tsa_accounts_code_save,
)

router = Router()
logger = logging.getLogger(__name__)

_ACC_GSM_RE = _SYR_GSM_RE
_ACC_CODE_RE = _TSA_CODE_RE


def _icon(on: bool) -> str:
    return "🟢" if on else "⏸"


# ── 📶 لوحة سيريتيل كاش الموحّدة (V22-CAP → V23-HUB: كل شيء هنا) ─────────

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
    """[V23-HUB] نص + كيبورد لوحة سيريتيل كاش — الحالة والحسابات معاً."""
    from services import syriatel_capacity
    states = await syriatel_capacity.account_states()
    default_cap = await settings_service.get_tsa_syriatel_capacity_default()
    master_on = await settings_service.is_tsa_auto_deposit_enabled()
    enabled = await settings_service.is_tsa_syriatel_enabled()
    gsm = await settings_service.get_tsa_syriatel_gsm()

    text = get_text("tsaadm_accounts_title", lang) + "\n"
    if gsm:
        text += get_text("tsaadm_provider_dest_line", lang,
                         dest=esc(gsm)) + "\n"
    text += (get_text("tsaadm_provider_master_line", lang,
                      state=_icon(master_on)) + "\n"
             + get_text("tsaadm_provider_enabled_line", lang,
                        state=_icon(enabled)) + "\n\n"
             + get_text("tsaadm_accounts_privacy_line", lang) + "\n\n")
    if not states:
        text += get_text("tsaadm_accounts_empty", lang)
    for idx, row in enumerate(states):
        header = (get_text("tsaadm_accounts_primary_line", lang,
                           code=esc(str(row.get("code") or "")),
                           gsm=esc(str(row.get("gsm") or "")))
                  if row.get("primary")
                  else get_text(
                      "tsaadm_accounts_extra_line", lang, idx=idx,
                      code=esc(str(row.get("code") or "")),
                      gsm=esc(str(row.get("gsm") or ""))))
        # [V23-HUB] وسم «سقف خاص» عند سقف فعلي خاص بالحساب حصراً (own_cap)
        # — قبل V22 كان يوسم بسقف المتجر الافتراضي فيظهر «سقف خاص: 15,000»
        # لكل حساب بلا سقف خاص (تشويش لوحة — بلاغ «اللوحة عشوائية»).
        cap_note = ""
        if not row.get("primary") and row.get("own_cap") is not None:
            if int(row["own_cap"]) == 0:
                cap_note = "\n" + get_text("tsaadm_acc_own_cap_unlimited",
                                           lang)
            else:
                cap_note = "\n" + get_text(
                    "tsaadm_acc_own_cap_line", lang,
                    cap=f"{int(row['own_cap']):,}")
        text += header + "\n" + _state_line(lang, row) + cap_note + "\n"
    text += "\n" + get_text("tsaadm_acc_cap_default_line", lang,
                            cap=f"{default_cap:,}")
    text += "\n" + get_text("tsaadm_acc_footer", lang)

    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text=get_text("btn_tsa_acc_add", lang),
        callback_data=TsaAdminCallback(action="acc_add").pack()),
        InlineKeyboardButton(
            text=get_text("btn_tsa_acc_sync", lang),
            callback_data=TsaAdminCallback(action="acc_sync").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("tsaadm_provider_toggle_row", lang,
                      state=_icon(enabled)),
        callback_data=TsaAdminCallback(action="toggle_syriatel").pack()))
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
        callback_data=TsaAdminCallback(action="main").pack()))
    return text, kb.as_markup()


@router.callback_query(TsaAdminCallback.filter(F.action == "accounts"))
async def tsa_accounts_screen(callback: CallbackQuery,
                              callback_data: TsaAdminCallback,
                              user, state: FSMContext = None):
    """[V8 → V22-CAP → V23-HUB] 📶 لوحة سيريتيل كاش: الحالة والحسابات
    والأرصدة والسعة — ما كان مبعثراً عبر الشاشات صار هنا."""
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


async def tsa_accounts_open(callback: CallbackQuery, user,
                            state: FSMContext = None) -> None:
    """[V23-HUB] فتح اللوحة من أي مكان (إعادة توجيه شاشة المزوّد/الضبط
    القديمة) — بلا فلتر كولباك: مستدعى مباشرة من admin_pay_setup."""
    await tsa_accounts_screen(callback, TsaAdminCallback(action="accounts"),
                              user, state)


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
            get_text("tsaadm_accounts_empty_alert", lang), show_alert=True)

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
    saved = await settings_service.set_setting(
        "tsa_syriatel_capacity_syp", str(value), admin_id=user.telegram_id)
    if not saved:
        # [V22.1-HOTFIX] لا «تم الحفظ» كاذب عند فشل الكتابة في قاعدة البيانات.
        logger.error("V22.1: فشل حفظ سقف المتجر الافتراضي (DB)")
        await message.answer(get_text("tsaadm_accounts_save_failed", lang))
        return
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


# ── ✏️ تحرير كود/سقف حساب قائم (الرئيسي: استبدال كامل اختياري) ─────────────

@router.callback_query(TsaAdminCallback.filter(F.action == "acc_edit"))
async def tsa_accounts_edit_prompt(callback: CallbackQuery,
                                   callback_data: TsaAdminCallback,
                                   user, state: FSMContext):
    """[V22-CAP → V23-HUB] تحرير حساب بالفهرس (0 = الرئيسي): «كود» أو
    «كود • سقف» — وللرئيسي حصراً «رقم • كود • سقف؟» يستبدل الحساب كاملاً."""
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
    if idx == 0:
        prompt += "\n" + get_text("tsaadm_acc_edit_primary_hint", lang)
    if current:
        prompt += "\n" + get_text("tsaadm_setup_current", lang,
                                   current=esc(current))
    await callback.message.edit_text(
        prompt, reply_markup=kb.as_markup(), parse_mode="HTML")
    await callback.answer()


@router.message(TsaSetupState.waiting_acc_edit)
async def tsa_accounts_edit_save(message: Message, state: FSMContext, user):
    """حفظ التحرير: «كود» أو «كود • سقف» · الرئيسي يقبل أيضاً استبدالاً
    كاملاً «رقم • كود • سقف؟» (رقم يطابق صيغة 09XXXXXXXX → استبدال)."""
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

    # [V23-HUB] استبدال الرئيسي كاملاً: «رقم • كود • سقف؟»
    if (idx == 0 and len(parts) in (2, 3)
            and _ACC_GSM_RE.match(parts[0])
            and _ACC_CODE_RE.match(parts[1])):
        cap = None
        if len(parts) == 3:
            cap = _parse_cap(parts[2])
            if cap < 0:
                await message.answer(get_text("tsaadm_acc_cap_invalid",
                                               lang))
                return
        await _save_account_pair(message, state, user, lang,
                                 parts[0], parts[1], cap,
                                 force_primary=True)
        return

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
        saved = await settings_service.set_setting(
            "tsa_syriatel_cash_code", code_part,
            admin_id=user.telegram_id)
        if not saved:
            # [V22.1-HOTFIX] فشل الكتابة → فشل صريح لا نجاح كاذب.
            logger.error("V22.1: فشل حفظ كود الرئيسي المعدّل (DB)")
            await message.answer(
                get_text("tsaadm_accounts_save_failed", lang))
            return
        # إعادة الكتابة بقيمة فارغة = العودة لسقف المتجر الافتراضي
        saved_cap = await settings_service.set_setting(
            "tsa_syriatel_primary_cap",
            str(cap) if cap is not None else "",
            admin_id=user.telegram_id)
        if not saved_cap:
            logger.error("V22.1: فشل حفظ سقف الرئيسي المعدّل (DB)")
            await message.answer(
                get_text("tsaadm_accounts_save_failed", lang))
            return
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
        saved = await settings_service.set_tsa_syriatel_accounts(
            accounts, admin_id=user.telegram_id)
        if not saved:
            # [V22.1-HOTFIX] فشل الكتابة → فشل صريح لا نجاح كاذب.
            logger.error("V22.1: فشل حفظ تحرير حساب إضافي (DB)")
            await message.answer(
                get_text("tsaadm_accounts_save_failed", lang))
            return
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
    saved = await settings_service.set_tsa_syriatel_accounts(
        accounts, admin_id=user.telegram_id)
    if not saved:
        # [V22.1-HOTFIX] فشل الحذف في DB — الحساب باقٍ فعلياً؛ لا رسالة
        # «تم الحذف» كاذبة (اللوحة تعيد رسم الواقع من قاعدة البيانات).
        logger.error("V22.1: فشل حذف حساب سيريتيل إضافي (DB) — باقٍ فعلياً")
        return await callback.answer(
            get_text("tsaadm_accounts_save_failed", lang), show_alert=True)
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


# [V23-HUB] أزرار الإضافة (acc_add + FSM الإدخال الموحّد) — الموديول الشقيق
# يوصل راوتره هنا (نفس عرف توصيل admin_pay_setup للأبناء).
from modules.admin.handlers import admin_pay_accounts_add  # noqa: E402,F401
router.include_router(admin_pay_accounts_add.router)
