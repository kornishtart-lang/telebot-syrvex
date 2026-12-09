"""modules/admin/handlers/admin_pay_setup.py — ضبط لوحة TSA من اللوحة نفسها
[PLAN_TSA v2.0 / PHASE_15 — 15-د + V7-PANEL-DRIVEN-CONFIG].

فُصل احتراماً لحد الـ500 سطر (عرف «أي وظيفة جديدة لا تدخل ميزانية ملف قائم
→ ملف جديد في موديولها»). قبل V7 كان المشغّل الذي يضبط كل شيء من اللوحة
عاجزاً عن تفعيل الدفع التلقائي: خطة أ-9 تشترط علم env TSA_AUTO_DEPOSIT_ENABLED
**و** KV، ووجهتا الاستقبال (عنوان شام/رقم سيريتيل) كانتا env حصراً — فيضطر
لتحرير .env وإعادة تشغيل البوت (تجربة المشغّل الحقيقية: «خطأ حفظ — ينقص في
env — أعد التشغيل»). هذا الملف يجعل الضبط كاملاً من اللوحة ويسري فوراً:

  * 🤖 صف الدفع التلقائي الرئيسي (tsaadm:toggle_master) — يقلب KV
    ``tsa_auto_deposit_enabled`` (الموحَّد KV-أولاً ثم env — settings_service).
  * 🏦 شاشات المزوّدين (tsaadm:provider:sham/syriatel/crypto) — الحالة +
    وجهة الاستقبال + التفعيل + زر الضبط.
  * ⚙️ FSM ضبط الوجهات (عنوان شام / رقم سيريتيل) → KV + **probe حي** للرصيد
    بعد الحفظ (أفضل جهد: الحفظ يسري دائماً، والprobe تشخيصي إرشادي).
  * تفعيل المزوّد عند نقص الوجهة → توجيه لزر الضبط بدل تنبيه «أعد التشغيل».

FSM قصير العمر بنمط admin_providers الحرفي؛ الصلاحية manage_store عبر
بادئة tsaadm: (ميدلوير) + إعادة فحص داخلية للرسائل.
"""
from __future__ import annotations

import logging
import re

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from services.settings_service import settings_service
from utils.callback_factories import TsaAdminCallback
from utils.security import esc
from utils.translations import get_text

router = Router()
logger = logging.getLogger(__name__)

# رقم سيريتيل السوري: 10 أرقام يبدأ بـ09 (شام 09{3,5,8}/سيريتيل 09{5,6,9})
_SYR_GSM_RE = re.compile(r"^09\d{8}$")
_SHAM_ADDR_MAX = 128

# [V8-JOURNEY-FIX] كود العرض للزبون: 4..16 رقماً/حرفاً إنجليزياً (مثال 00293687)
_TSA_CODE_RE = re.compile(r"^[A-Za-z0-9]{4,16}$")


class TsaSetupState(StatesGroup):
    """FSM ضبط الوجهات — قصير العمر (يُمسح فور الاستقبال)."""
    waiting_sham_address = State()
    waiting_syriatel_gsm = State()
    # [V8] سيريتيل: بعد الرقم (داخلي للتحقق) يُطلب كود العرض الذي يراه الزبون
    waiting_syriatel_code = State()
    # [V8] إدارة حسابات التناوب (تعدد حسابات سيريتيل — حد إيداع لكل حساب)
    waiting_acc_gsm = State()
    waiting_acc_code = State()


def _lang_of(user) -> str:
    from config.settings import DEFAULT_LANGUAGE
    return user.language if user and user.language else DEFAULT_LANGUAGE


async def _probe_destination_balance(which: str):
    """[V18/PHASE_9/D-3] probe رصيد الوجهة عبر الواجهة المحايدة حصراً —
    شام بالليرة السورية (بطاقة shamcash بعملة SYP — عقد sham_balance())
    وسيريتيل (بطاقة syriatel) · خطأ الحساب يُرفع كما كان (المسبار أفضل
    جهد والمستدعي يعرض سبب الفشل المصنف)."""
    from decimal import Decimal
    from services.payments import get_payment_provider
    provider = await get_payment_provider()
    rows = await provider.balances()
    errors = dict(getattr(provider, "balances_errors", {}) or {})
    if which == "sham":
        if "shamcash" in errors:
            raise errors["shamcash"]
        return next((b.balance for b in rows
                     if b.account == "shamcash" and b.currency == "SYP"),
                    Decimal("0"))
    if "syriatel" in errors:
        raise errors["syriatel"]
    return next((b.balance for b in rows if b.account == "syriatel"),
                Decimal("0"))


def _status_icon(on: bool) -> str:
    return "🟢" if on else "⏸"


async def _is_manage_store(user) -> bool:
    """إعادة فحص داخلية (نمط FINAL-FIX MOD-005) — الميدلوير يفحص البادئة
    وهذا يفحص الدور للرسائل/الـ FSM."""
    from database.constants import UserRole
    return getattr(user, "role", None) in (UserRole.ADMIN, UserRole.SUPER_ADMIN)


# ── الصف الرئيسي: 🤖 الدفع التلقائي (KV الموحّد — يسري فوراً) ─────────────

@router.callback_query(TsaAdminCallback.filter(F.action == "toggle_master"))
async def tsa_toggle_master(callback: CallbackQuery, callback_data: TsaAdminCallback,
                           user, state: FSMContext = None):
    """قلب KV ``tsa_auto_deposit_enabled`` + AuditLog — الزر الذي يحل محل
    متغير env الرئيسي: الضبط من اللوحة بلا .env وبلا إعادة تشغيل."""
    lang = _lang_of(user)
    current = await settings_service.is_tsa_auto_deposit_enabled()
    new_value = "false" if current else "true"
    await settings_service.set_setting(
        "tsa_auto_deposit_enabled", new_value, admin_id=user.telegram_id)
    from database.manager import db_manager
    await db_manager.add_audit_log(
        admin_id=user.telegram_id, action="TSA_SETTINGS_UPDATED",
        target_type="TSA", target_id="tsa_auto_deposit_enabled",
        details=f"tsa_auto_deposit_enabled = {new_value} (الزر الرئيسي)")
    if new_value == "true":
        # ناقص المفاتيح/الوجهات؟ التنبيه يوجّه لأزرار اللوحة نفسها (لا env)
        from modules.admin.handlers.admin_pay import _tsa_local_key_available
        missing = []
        if not await _tsa_local_key_available():
            missing.append(get_text("tsaadm_diag_key_missing", lang))
        if not (await settings_service.get_tsa_sham_address()
                or await settings_service.get_tsa_syriatel_gsm()):
            missing.append(get_text("tsaadm_diag_dest_missing", lang))
        if missing:
            await callback.answer(
                get_text("tsaadm_toggle_warn", lang,
                         items="، ".join(missing)), show_alert=True)
        else:
            # قالب يحمل {key} واسم معامل get_text الأول «key» — .format() يدوي
            await callback.answer(
                get_text("tsaadm_toggle_done", lang).format(
                    key="tsa_auto_deposit_enabled", value=new_value))
    else:
        await callback.answer(
            get_text("tsaadm_toggle_done", lang).format(
                key="tsa_auto_deposit_enabled", value=new_value))
    from modules.admin.handlers.admin_pay import tsa_admin_main
    await tsa_admin_main(callback, user, state)


# ── شاشات المزوّدين (bank of each provider) ────────────────────────────────

async def _provider_ready(provider: str) -> bool:
    from services import deposit_auto_service
    return await deposit_auto_service.is_auto_journey_ready(provider)


@router.callback_query(TsaAdminCallback.filter(F.action == "provider"))
async def tsa_provider_screen(callback: CallbackQuery, callback_data: TsaAdminCallback,
                             user, state: FSMContext = None):
    """شاشة مزوّد واحدة: الحالة + وجهة الاستقبال الحالية + تفعيل + ضبط."""
    lang = _lang_of(user)
    which = str(callback_data.value or "")
    if which not in ("sham", "syriatel", "crypto"):
        from modules.admin.handlers.admin_pay import tsa_admin_main
        return await tsa_admin_main(callback, user, state)
    if which == "crypto":
        from modules.admin.handlers.admin_pay import tsa_admin_main
        # الكريبتو يبقى صف تفعيل مباشراً في اللوحة (زر toggle_crypto القائم)
        return await tsa_admin_main(callback, user, state)

    title = get_text(f"tsaadm_provider_screen_{which}", lang)
    if which == "sham":
        dest = await settings_service.get_tsa_sham_address()
        dest_line = (get_text("tsaadm_provider_dest_line", lang,
                              dest=esc(dest))
                     if dest else get_text("tsaadm_provider_dest_missing", lang))
        enabled = await settings_service.is_tsa_sham_enabled()
    else:
        dest = await settings_service.get_tsa_syriatel_gsm()
        dest_line = (get_text("tsaadm_provider_dest_line", lang,
                              dest=esc(dest))
                     if dest else get_text("tsaadm_provider_dest_missing", lang))
        enabled = await settings_service.is_tsa_syriatel_enabled()
    master = await settings_service.is_tsa_auto_deposit_enabled()

    text = (title + "\n" + dest_line + "\n\n" +
            get_text("tsaadm_provider_master_line", lang,
                     state=_status_icon(master)) + "\n" +
            get_text("tsaadm_provider_enabled_line", lang,
                     state=_status_icon(enabled)))
    # [V8-JOURNEY-FIX] سيريتيل: كود العرض (ما يراه الزبون) + سطر الحسابات
    # الإضافية للتناوب — الرقم داخلي للتحقق حصراً ولا يظهر للزبون أبداً.
    if which == "syriatel":
        code = await settings_service.get_tsa_syriatel_cash_code()
        text += "\n" + (
            get_text("tsaadm_provider_code_line", lang, code=esc(code))
            if code else get_text("tsaadm_provider_code_missing", lang))
        extras = await settings_service.get_tsa_syriatel_accounts()
        text += "\n" + get_text(
            "tsaadm_provider_accounts_line", lang, count=len(extras))
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text=get_text("tsaadm_provider_toggle_row", lang,
                      state=_status_icon(enabled)),
        callback_data=TsaAdminCallback(
            action=f"toggle_{which}").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_tsa_setup", lang),
        callback_data=TsaAdminCallback(
            action=f"setup_{which}").pack()))
    if which == "syriatel":
        kb.row(InlineKeyboardButton(
            text=get_text("btn_tsa_accounts", lang),
            callback_data=TsaAdminCallback(action="accounts").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=TsaAdminCallback(action="main").pack()))
    await callback.message.edit_text(text, reply_markup=kb.as_markup(),
                                     parse_mode="HTML")
    await callback.answer()


# ── ⚙️ ضبط الوجهات (FSM قصير + probe حي بعد الحفظ) ───────────────────────

@router.callback_query(TsaAdminCallback.filter(F.action.in_(["setup_sham", "setup_syriatel"])))
async def tsa_setup_prompt(callback: CallbackQuery, callback_data: TsaAdminCallback,
                           user, state: FSMContext):
    lang = _lang_of(user)
    if not await _is_manage_store(user):
        return await callback.answer(get_text("err_no_permission", lang),
                                     show_alert=True)
    which = "sham" if callback_data.action == "setup_sham" else "syriatel"
    await state.set_state(TsaSetupState.waiting_sham_address
                          if which == "sham" else TsaSetupState.waiting_syriatel_gsm)
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data=TsaAdminCallback(
            action="provider", value=which).pack()))
    current = (await settings_service.get_tsa_sham_address() if which == "sham"
               else await settings_service.get_tsa_syriatel_gsm())
    prompt = get_text(f"tsaadm_setup_{which}_prompt", lang)
    if current:
        prompt += "\n" + get_text(
            "tsaadm_setup_current", lang, current=esc(current))
    await callback.message.edit_text(prompt, reply_markup=kb.as_markup(),
                                      parse_mode="HTML")
    await callback.answer()


@router.message(TsaSetupState.waiting_sham_address)
@router.message(TsaSetupState.waiting_syriatel_gsm)
async def tsa_setup_save(message: Message, state: FSMContext, user):
    """حفظ الوجهة في KV + AuditLog.

    [V8-JOURNEY-FIX] سيريتيل باتت **خطوتين**: الرقم (داخلي للتحقق) ثم كود
    العرض الذي يراه الزبون (خصوصية التاجر — الرقم لا يظهر للزبون أبداً):
    بعد حفظ الرقم يُطلب الكود مباشرة (زر تخطي يحافظ على الحالي) وprobe
    الرصيد يقع بعد إكمال الكود. شام كما كان حرفياً (probe بعد الحفظ)."""
    lang = _lang_of(user)
    if not await _is_manage_store(user):
        await state.clear()
        await message.answer(get_text("err_no_permission", lang))
        return
    current_state = await state.get_state()
    which = ("sham" if current_state == TsaSetupState.waiting_sham_address
             else "syriatel")
    raw = (message.text or "").strip()

    if which == "sham":
        await state.clear()
        if not raw or len(raw) > _SHAM_ADDR_MAX:
            await message.answer(get_text("tsaadm_setup_invalid_addr", lang))
            return
        kv_key, value = "tsa_sham_address", raw
    else:
        if not _SYR_GSM_RE.match(raw):
            await message.answer(get_text("tsaadm_setup_invalid_gsm", lang))
            return
        kv_key, value = "tsa_syriatel_gsm", raw

    await settings_service.set_setting(kv_key, value, admin_id=user.telegram_id)
    from database.manager import db_manager
    await db_manager.add_audit_log(
        admin_id=user.telegram_id, action="TSA_SETTINGS_UPDATED",
        target_type="TSA", target_id=kv_key, details=f"{kv_key} = {value}")

    if which == "syriatel":
        # [V8] خطوة 2: كود العرض للزبون — زر تخطي يحافظ على الحالي
        await state.set_state(TsaSetupState.waiting_syriatel_code)
        kb = InlineKeyboardBuilder()
        kb.row(InlineKeyboardButton(
            text=get_text("btn_tsa_skip_code", lang),
            callback_data=TsaAdminCallback(action="skip_code").pack()))
        kb.row(InlineKeyboardButton(
            text=get_text("btn_cancel", lang),
            callback_data=TsaAdminCallback(
                action="provider", value="syriatel").pack()))
        await message.answer(
            get_text("tsaadm_setup_saved", lang,
                     what=get_text("tsaadm_setup_what_syriatel", lang)))
        await message.answer(
            get_text("tsaadm_setup_code_prompt", lang),
            reply_markup=kb.as_markup(), parse_mode="HTML")
        return

    # probe حي (أفضل جهد) — عبر الواجهة المحايدة [V18/PHASE_9/D-3]
    probe_note = ""
    try:
        balance = await _probe_destination_balance("sham")
        probe_note = "\n" + get_text(
            "tsaadm_setup_probe_ok", lang, balance=f"{balance:,}")
    except Exception as exc:
        logger.warning("payments: probe رصيد %s بعد الضبط فشل: %s", which, exc)
        # [V18.1/F4-1] reason مهروّب — رسالة HTML تنفجر بالنص الخام
        probe_note = "\n" + get_text(
            "tsaadm_setup_probe_fail", lang, reason=esc(str(exc)[:120]))

    await message.answer(
        get_text("tsaadm_setup_saved", lang,
                 what=get_text(f"tsaadm_setup_what_{which}", lang))
        + probe_note)
    # توجيه المشغّل لإكمال التفعيل إن كان كل شيء جاهزاً الآن
    if not await settings_service.is_tsa_auto_deposit_enabled():
        await message.answer(get_text("tsaadm_setup_next_master", lang))


@router.message(TsaSetupState.waiting_syriatel_code)
async def tsa_setup_code_save(message: Message, state: FSMContext, user):
    """[V8-JOURNEY-FIX] حفظ كود العرض (ما يراه الزبون) — الرقم يبقى داخلياً.
    خطأ صياغة → رسالة واعية والمشغل يعيد المحاولة (بلا خروج من الخطوة)."""
    lang = _lang_of(user)
    if not await _is_manage_store(user):
        await state.clear()
        await message.answer(get_text("err_no_permission", lang))
        return
    raw = (message.text or "").strip()
    if not _TSA_CODE_RE.match(raw):
        await message.answer(get_text("tsaadm_setup_invalid_code", lang))
        return
    await state.clear()
    await settings_service.set_setting(
        "tsa_syriatel_cash_code", raw, admin_id=user.telegram_id)
    from database.manager import db_manager
    await db_manager.add_audit_log(
        admin_id=user.telegram_id, action="TSA_SETTINGS_UPDATED",
        target_type="TSA", target_id="tsa_syriatel_cash_code",
        details="tsa_syriatel_cash_code = [REDACTED] (كود عرض الزبون)")

    # probe حي (أفضل جهد) — عبر الواجهة المحايدة [V18/PHASE_9/D-3]
    probe_note = ""
    try:
        balance = await _probe_destination_balance("syriatel")
        probe_note = "\n" + get_text(
            "tsaadm_setup_probe_ok", lang, balance=f"{balance:,}")
    except Exception as exc:
        logger.warning("payments: probe رصيد سيريتيل بعد الكود فشل: %s", exc)
        # [V18.1/F4-1] reason مهروّب — رسالة HTML تنفجر بالنص الخام
        probe_note = "\n" + get_text(
            "tsaadm_setup_probe_fail", lang, reason=esc(str(exc)[:120]))

    await message.answer(
        get_text("tsaadm_setup_code_saved", lang) + probe_note,
        parse_mode="HTML")
    if not await settings_service.is_tsa_auto_deposit_enabled():
        await message.answer(get_text("tsaadm_setup_next_master", lang))


@router.callback_query(TsaAdminCallback.filter(F.action == "skip_code"))
async def tsa_setup_code_skip(callback: CallbackQuery, callback_data: TsaAdminCallback,
                              user, state: FSMContext):
    """[V8] زر «⏭ تخطي» — الإبقاء على الكود الحالي بلا تغيير."""
    lang = _lang_of(user)
    if state:
        await state.clear()
    await callback.answer(get_text("tsaadm_setup_code_skip", lang))
    await tsa_provider_screen(
        callback, TsaAdminCallback(action="provider", value="syriatel"),
        user, state)


# ── تفعيل المزوّدات (نقلت من admin_pay.py — نفس العقود §7-د أزرار 2/3/4) ──

async def _toggle_kv(callback, user, key: str, new_value: str,
                     missing_hint: str = ""):
    """قلب KV + AuditLog(TSA_SETTINGS_UPDATED) + إعادة رسم شاشة المزوّد.
    [V7] عند التفعيل مع وجهة ناقصة → التنبيه يوجّه لزر ⚙️ الضبط (لا env)."""
    lang = _lang_of(user)
    await settings_service.set_setting(key, new_value, admin_id=user.telegram_id)
    from database.manager import db_manager
    await db_manager.add_audit_log(
        admin_id=user.telegram_id, action="TSA_SETTINGS_UPDATED",
        target_type="TSA", target_id=key, details=f"{key} = {new_value}")
    if new_value == "true" and missing_hint:
        await callback.answer(
            get_text("tsaadm_toggle_warn", lang, items=missing_hint),
            show_alert=True)
    else:
        # قالب يحمل {key} واسم معامل get_text الأول «key» — .format() يدوي
        await callback.answer(
            get_text("tsaadm_toggle_done", lang).format(
                key=key, value=new_value))


@router.callback_query(TsaAdminCallback.filter(F.action == "toggle_sham"))
async def tsa_toggle_sham(callback: CallbackQuery, callback_data: TsaAdminCallback,
                         user, state: FSMContext = None):
    current = await settings_service.is_tsa_sham_enabled()
    hint = ""
    if not current:
        if not await settings_service.get_tsa_sham_address():
            hint = get_text("tsaadm_hint_setup_sham", _lang_of(user))
        elif not await settings_service.is_tsa_auto_deposit_enabled():
            hint = get_text("tsaadm_hint_master", _lang_of(user))
    await _toggle_kv(callback, user, "tsa_sham_enabled",
                    "false" if current else "true", missing_hint=hint)
    await tsa_provider_screen(callback, TsaAdminCallback(
        action="provider", value="sham"), user, state)


@router.callback_query(TsaAdminCallback.filter(F.action == "toggle_syriatel"))
async def tsa_toggle_syriatel(callback: CallbackQuery, callback_data: TsaAdminCallback,
                              user, state: FSMContext = None):
    current = await settings_service.is_tsa_syriatel_enabled()
    hint = ""
    if not current:
        gsm = await settings_service.get_tsa_syriatel_gsm()
        code = await settings_service.get_tsa_syriatel_cash_code()
        if not gsm or not code:
            # [V8] نقص الرقم **أو الكود** → التوجيه لزر الضبط (بلا كود يبقى
            # الرحلة يدوية: الرقم لا يظهر للزبون أبداً — عقد الخصوصية)
            hint = get_text("tsaadm_hint_setup_syriatel", _lang_of(user))
        elif not await settings_service.is_tsa_auto_deposit_enabled():
            hint = get_text("tsaadm_hint_master", _lang_of(user))
    await _toggle_kv(callback, user, "tsa_syriatel_enabled",
                    "false" if current else "true", missing_hint=hint)
    await tsa_provider_screen(callback, TsaAdminCallback(
        action="provider", value="syriatel"), user, state)


# ── 🗂 إدارة حسابات سيريتيل — فُصلت إلى admin_pay_accounts.py (V10-SPLIT:
# حد الـ500 سطر — نمط موديولات المحفظة الشقيقة) ────────────────────────────
from modules.admin.handlers import admin_pay_accounts  # noqa: E402,F401
router.include_router(admin_pay_accounts.router)

# ── [V15] حدود الدفع (الحد الأدنى التلقائي) — موديول شقيق جديد بنفس عرف
# V10-SPLIT. [V18/PHASE_1] مقبض تفعيل السحب حُذف من الموديول مع ميزة السحب.
from modules.admin.handlers import admin_pay_limits  # noqa: E402,F401
router.include_router(admin_pay_limits.router)

# ── [V18/PHASE_7] شاشات المزوّد (D-5/D-21) + PIN التحويلات (D-20) + الوجهات
# (D-17) — موديول شقيق جديد بنفس عرف V10-SPLIT (حد الـ500).
from modules.admin.handlers import admin_pay_provider  # noqa: E402,F401
router.include_router(admin_pay_provider.router)

# ── [V18.1/PHASE_F4/F4-2] مزامنة الوجهات مع المزوّد (قرار F-O8) — موديول
# شقيق جديد بنفس عرف V10-SPLIT: زر المزامنة في شاشة الوجهات يقارن KV المحلي
# بحسابات المزوّد الحية ويكشف/يعالج المحذوف منها.
from modules.admin.handlers import admin_pay_dest_sync  # noqa: E402,F401
router.include_router(admin_pay_dest_sync.router)

# [V18 / PHASE_4 / D-7] معالج تفعيل الكريبتو (toggle_crypto) حُذف نهائياً
# مع بوابة white-label — KV tsa_crypto_enabled صار قيمة ميتة تُنظَّف عند
# النشر (O-2). زر USDT يعود يوم تفعيل مزوّد يملك قدرة TXID (D-10).

@router.callback_query(TsaAdminCallback.filter(F.action == "toggle_shadow"))
async def tsa_toggle_shadow(callback: CallbackQuery, callback_data: TsaAdminCallback,
                            user, state: FSMContext = None):
    """وضع الظل (D9) — [V18.1/F2-2] التنبيه سطران حصراً: الحالة الجديدة +
    الأثر المباشر للضغطة (كان نصاً تعليمياً كاملاً بأمثلة يخفي الجواب).
    الشرح التعليمي الطويل انتقل إلى سطر المساعدة داخل شاشة الشرح نفسها."""
    lang = _lang_of(user)
    current = await settings_service.is_tsa_shadow_mode()
    new_value = "false" if current else "true"
    await settings_service.set_setting(
        "tsa_shadow_mode", new_value, admin_id=user.telegram_id)
    from database.manager import db_manager
    await db_manager.add_audit_log(
        admin_id=user.telegram_id, action="TSA_SETTINGS_UPDATED",
        target_type="TSA", target_id="tsa_shadow_mode",
        details=f"tsa_shadow_mode = {new_value}")
    on = not current
    await callback.answer(get_text(
        "tsaadm_shadow_explained", lang,
        mode=get_text(
            "tsaadm_shadow_mode_on" if on
            else "tsaadm_shadow_mode_off", lang),
        effect=get_text(
            "tsaadm_shadow_effect_on" if on
            else "tsaadm_shadow_effect_off", lang)), show_alert=True)
    from modules.admin.handlers.admin_pay import tsa_admin_main
    await tsa_admin_main(callback, user, state)
