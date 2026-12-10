"""modules/admin/handlers/admin_pay_provider.py — شاشات المزوّد وPIN والوجهات
[V18 / PHASE_7 / D-5 · D-6 · D-17 · D-19 · D-20 · D-21].

فُصلت هنا احتراماً لحد الـ500 سطر (عرف «أي وظيفة جديدة لا تدخل ميزانية ملف
قائم → ملف جديد في موديولها» — موصولة من admin_pay_setup بنمط
admin_pay_accounts/limits؛ توثَّق في STATE.md) — ثلاث شاشات جديدة:

  * **شاشة المزوّد (D-5/D-21):** المزوّد النشط + مصدر قيمته (KV/env/افتراضي)
    + زرّا المزوّدين **دائماً**: tsa (نشط) وapisyria («قادم — غير منفَّذ»).
    اختيار apisyria = رسالة إعلامية + قيد AuditLog **ولا يغيّر شيئاً**
    (حارس ز-6) · المزوّد المنفَّذ غير النشط (يوم التفعيل) → شاشة تأكيد
    تحذيرية **صادرة تلقائياً من جدول القدرات** (ما سيعمل/ما سيتوقف + تنبيه
    انقطاع الجلسات) — مبنية كاملة الآن وتُبرهن بالفيك (ز-1) ولا تُفتح
    لمزوّد غير منفَّذ في V18 (D-21).
  * **شاشة PIN (D-20):** إدخال/تدوير رمز PIN للتحويلات للمزوّد النشط →
    تشفير Fernet في KV ``payment_transfer_pin_{provider}`` + AuditLog بلا
    قيمة + **لا يُعرض أبداً بعد الحفظ** (حارس ز-5 — برهان log_redaction).
  * **شاشة الوجهات (D-17):** عنوان شام + سيريتيل (الرئيسي + الحسابات
    الإضافية) + عنوانا USDT (TRC20/BEP20 — KV ``payment_usdt_address_{NET}``)
    — إدارة يدوية من KV كما هو قائم · [V18.1/F4-2] **زر «🔄 مزامنة مع
    المزوّد»** يقارنها بحسابات المزوّد الحية ويكشف/يعالج المحذوف منها
    (admin_pay_dest_sync.py — قرار F-O8). كود العرض للزبون يبقى كود التاجر.
"""
from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from services.settings_service import settings_service
from services.payments import (  # [V18/PHASE_7/D-3] الواجهة حصراً
    get_payment_provider,
    reset_provider_cache,
)
from utils.callback_factories import TsaAdminCallback
from utils.security import esc, encrypt_value
from utils.translations import get_text

router = Router()
logger = logging.getLogger(__name__)

USDT_NETWORKS = ("TRC20", "BEP20")


class PayProviderState(StatesGroup):
    """FSM قصير العمر — الأسرار (PIN/العناوين) تُمسح فور الاستقبال."""
    waiting_transfer_pin = State()
    waiting_usdt_address = State()


def _lang_of(user) -> str:
    from config.settings import DEFAULT_LANGUAGE
    return user.language if user and user.language else DEFAULT_LANGUAGE


def _is_super_admin(user) -> bool:
    from database.constants import UserRole
    return getattr(user, "role", None) == UserRole.SUPER_ADMIN


async def _is_manage_store(user) -> bool:
    from database.constants import UserRole
    return getattr(user, "role", None) in (UserRole.ADMIN, UserRole.SUPER_ADMIN)


async def _provider_source(lang: str) -> str:
    """مصدر قيمة المزوّد النشط: KV (اللوحة) · env · الافتراضي (D-5)."""
    try:
        kv = await settings_service.get_setting("payment_provider")
        if kv is not None and str(kv).strip():
            return get_text("payadm_source_kv", lang)
    except Exception:
        pass
    import os
    if os.getenv("PAYMENT_PROVIDER", "").strip():
        return get_text("payadm_source_env", lang)
    return get_text("payadm_source_default", lang)


def _capability_lines(provider, lang: str) -> tuple[list[str], list[str]]:
    """ما سيعمل/ما سيتوقف مع مزوّد — **صادرة تلقائياً من جدول القدرات**
    (لا قائمة يدوية تتقادم): القدرة وحدها تتكلم (D-10)."""
    caps = provider.capabilities
    works = [get_text("payadm_cap_syriatel", lang),
             get_text("payadm_cap_sham", lang)]
    if caps.crypto_txid_networks:
        works.append(get_text(
            "payadm_cap_usdt", lang,
            networks="/".join(caps.crypto_txid_networks)))
    works.append(get_text(
        "payadm_cap_categories" if caps.recharge_categories
        else "payadm_cap_free", lang))
    stops: list[str] = []
    if not caps.crypto_txid_networks:
        stops.append(get_text("payadm_cap_usdt_off", lang))
    if not caps.recharge_categories:
        stops.append(get_text("payadm_cap_categories_off", lang))
    return works, stops


# ── شاشة المزوّد (D-5/D-21) ─────────────────────────────────────────────────

@router.callback_query(TsaAdminCallback.filter(F.action == "provider_choice"))
async def provider_choice_screen(callback: CallbackQuery,
                                 callback_data: TsaAdminCallback, user):
    """المزوّد النشط + مصدره + زرّا المزوّدين دائماً (tsa نشط · apisyria
    «قادم») — الاختيار غير المنفَّذ محجوب برسالة وقيد ولا يغيّر شيئاً."""
    lang = _lang_of(user)
    from services.payments.registry import KNOWN_UNIMPLEMENTED
    try:
        active = await get_payment_provider()
        active_name = active.name
    except (RuntimeError, ValueError):
        active_name = "tsa"
    text = (get_text("payadm_provider_title", lang) + "\n"
            + get_text("payadm_provider_active_line",
                       lang, name=esc(active_name),
                       source=await _provider_source(lang)))
    kb = InlineKeyboardBuilder()
    # زرّا المزوّدين المعروفين — دائماً (حتى يرى المشغّل الخريطة كاملة)
    kb.row(InlineKeyboardButton(
        text=get_text("payadm_provider_row", lang, name="tsa",
                      state=get_text(
                          "payadm_state_active" if active_name == "tsa"
                          else "payadm_state_inactive", lang)),
        callback_data=TsaAdminCallback(
            action="provider_pick", value="tsa").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("payadm_provider_row", lang, name="apisyria",
                      state=get_text("payadm_state_coming", lang)),
        callback_data=TsaAdminCallback(
            action="provider_pick", value="apisyria").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=TsaAdminCallback(action="main").pack()))
    await callback.message.edit_text(text, reply_markup=kb.as_markup(),
                                     parse_mode="HTML")
    await callback.answer()
    _ = KNOWN_UNIMPLEMENTED  # (السجل يُقرأ في provider_pick — هنا للخريطة)


@router.callback_query(TsaAdminCallback.filter(F.action == "provider_pick"))
async def provider_pick(callback: CallbackQuery,
                        callback_data: TsaAdminCallback, user):
    """اختيار مزوّد: النشط → تنبيه · غير المنفَّذ → رسالة قادمة + AuditLog
    **بلا أي تغيير** (ز-6) · المنفَّذ غير النشط → شاشة التأكيد (D-5)."""
    lang = _lang_of(user)
    if not await _is_manage_store(user):
        return await callback.answer(get_text("err_no_permission", lang),
                                     show_alert=True)
    name = str(callback_data.value or "").strip().lower()
    from services.payments.registry import IMPLEMENTED, KNOWN_UNIMPLEMENTED
    try:
        active_name = (await get_payment_provider()).name
    except (RuntimeError, ValueError):
        active_name = "tsa"

    if name == active_name:
        return await callback.answer(get_text(
            "payadm_provider_already_active", lang, name=esc(name)),
            show_alert=True)
    if name in KNOWN_UNIMPLEMENTED:
        # D-21/ز-6: قيد AuditLog بلا أي تغيير في KV/env
        from database.manager import db_manager
        await db_manager.add_audit_log(
            admin_id=callback.from_user.id, action="PAY_PROVIDER_BLOCKED",
            target_type="PROVIDER", target_id=name,
            details="محاولة اختيار مزوّد غير منفَّذ (قادم) — لا تغيير")
        return await callback.answer(get_text(
            "payadm_provider_blocked", lang, name=esc(name)), show_alert=True)
    if name not in IMPLEMENTED:
        return await callback.answer(get_text(
            "payadm_provider_unknown", lang, name=esc(name)), show_alert=True)
    # مزوّد منفَّذ غير نشط (يوم التفعيل) → شاشة التأكيد التحذيرية
    return await _render_confirm_screen(callback, user, name)


async def _render_confirm_screen(callback, user, name: str):
    """شاشة التأكيد التحذيرية — صادرة تلقائياً من جدول قدرات الهدف (D-10):
    ما سيعمل · ما سيتوقف · تنبيه انقطاع الجلسات. لا تُفتح لغير المنفَّذ."""
    lang = _lang_of(user)
    from services.payments.registry import IMPLEMENTED
    cls = IMPLEMENTED.get(name)
    if cls is None:
        return await callback.answer(get_text(
            "payadm_provider_blocked", lang, name=esc(name)), show_alert=True)
    target = cls()
    works, stops = _capability_lines(target, lang)
    text = (get_text("payadm_confirm_title", lang, name=esc(name)) + "\n\n"
            + get_text("payadm_confirm_works", lang,
                       items="، ".join(works)) + "\n"
            + get_text("payadm_confirm_stops", lang,
                       items="، ".join(stops) if stops else "—") + "\n\n"
            + get_text("payadm_confirm_restart", lang))
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text=get_text("btn_payadm_confirm_switch", lang),
        callback_data=TsaAdminCallback(
            action="provider_switch", value=name).pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data=TsaAdminCallback(
            action="provider_choice").pack()))
    await callback.message.edit_text(text, reply_markup=kb.as_markup(),
                                     parse_mode="HTML")
    await callback.answer()


@router.callback_query(TsaAdminCallback.filter(F.action == "provider_switch"))
async def provider_switch(callback: CallbackQuery,
                          callback_data: TsaAdminCallback, user):
    """تنفيذ التبديل (مزوّد **منفَّذ** حصراً بعد شاشة التأكيد — D-5):
    KV ``payment_provider`` + إبطال كاش السجل (يسري في نفس الجلسة — ز-1)
    + AuditLog + تنبيه أسطول الأدمن. في V18 لا مزوّد منفَّذاً غير TSA
    فالمسار غير قابل للوصول إنتاجياً (يُبرهن بالفيك في الاختبار حصراً)."""
    lang = _lang_of(user)
    if not await _is_manage_store(user):
        return await callback.answer(get_text("err_no_permission", lang),
                                     show_alert=True)
    name = str(callback_data.value or "").strip().lower()
    from services.payments.registry import IMPLEMENTED
    if name not in IMPLEMENTED:
        return await callback.answer(get_text(
            "payadm_provider_blocked", lang, name=esc(name)), show_alert=True)
    await settings_service.set_setting(
        "payment_provider", name, admin_id=user.telegram_id)
    reset_provider_cache()
    from database.manager import db_manager
    await db_manager.add_audit_log(
        admin_id=user.telegram_id, action="PAY_PROVIDER_SWITCHED",
        target_type="PROVIDER", target_id=name,
        details=f"تبديل مزوّد الدفع النشط إلى {name} من اللوحة")
    try:
        from services.notification_service import notification_service
        await notification_service.notify_admins(
            callback.bot, get_text("payadm_switched_alert", "ar",
                                   name=name))
    except Exception as exc:  # أفضل جهد
        logger.warning("payments: فشل تنبيه التبديل: %s", exc)
    await callback.answer(get_text("payadm_switched", lang, name=esc(name)),
                          show_alert=True)
    await provider_choice_screen(
        callback, TsaAdminCallback(action="provider_choice"), user)


# ── شاشة PIN للتحويلات (D-20) ───────────────────────────────────────────────

@router.callback_query(TsaAdminCallback.filter(F.action == "pin"))
async def pin_screen(callback: CallbackQuery, callback_data: TsaAdminCallback,
                     user, state: FSMContext):
    """إدخال/تدوير PIN للمزوّد النشط — FSM قصير العمر، القيمة لا تبقى في
    الذاكرة ولا تدخل أي سجل ولا تُعرض بعد الحفظ أبداً (حارس ز-5)."""
    lang = _lang_of(user)
    if not _is_super_admin(user):
        return await callback.answer(get_text("err_no_permission", lang),
                                     show_alert=True)
    try:
        provider_name = (await get_payment_provider()).name
    except (RuntimeError, ValueError):
        provider_name = "tsa"
    await state.update_data(pin_provider=provider_name)
    await state.set_state(PayProviderState.waiting_transfer_pin)
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data=TsaAdminCallback(action="main").pack()))
    await callback.message.edit_text(
        get_text("payadm_pin_prompt", lang, provider=esc(provider_name)),
        reply_markup=kb.as_markup(), parse_mode="HTML")
    await callback.answer()


@router.message(PayProviderState.waiting_transfer_pin)
async def pin_save(message: Message, state: FSMContext, user):
    """حفظ PIN مشفراً (Fernet) في KV ``payment_transfer_pin_{provider}`` —
    AuditLog بلا قيمة · مسح فوري من FSM · لا عرض بعد الحفظ (ز-5)."""
    lang = _lang_of(user)
    if not _is_super_admin(user):
        await state.clear()
        await message.answer(get_text("err_no_permission", lang))
        return
    data = await state.get_data()
    provider_name = str(data.get("pin_provider") or "tsa")
    raw = (message.text or "").strip()
    await state.clear()  # السر يُمسح فور الاستقبال
    if not raw or not raw.isdigit() or not (4 <= len(raw) <= 8):
        await message.answer(get_text("payadm_pin_invalid", lang))
        return
    await settings_service.set_setting(
        f"payment_transfer_pin_{provider_name}", encrypt_value(raw),
        admin_id=user.telegram_id)
    raw = None  # لا أثر في الذاكرة
    from database.manager import db_manager
    await db_manager.add_audit_log(
        admin_id=user.telegram_id, action="PAY_PIN_ROTATED",
        target_type="PROVIDER", target_id=provider_name,
        details="تدوير رمز PIN للتحويلات (مشفر — القيمة لا تُخزَّن هنا)")
    await message.answer(get_text(
        "payadm_pin_saved", lang, provider=esc(provider_name)))


# ── شاشة الوجهات (D-17) ─────────────────────────────────────────────────────

@router.callback_query(TsaAdminCallback.filter(F.action == "destinations"))
async def destinations_screen(callback: CallbackQuery,
                              callback_data: TsaAdminCallback, user):
    """عنوان شام · سيريتيل (الرئيسي + الحسابات الإضافية) · عنوانا USDT —
    إدارة يدوية من KV كما هو قائم (D-17) · «جلب من المزوّد» يوم التفعيل."""
    lang = _lang_of(user)
    lines = [get_text("payadm_dest_title", lang)]
    sham = await settings_service.get_tsa_sham_address()
    lines.append(get_text(
        "payadm_dest_sham_line", lang,
        dest=esc(sham) if sham else get_text("payadm_dest_missing", lang)))
    gsm = await settings_service.get_tsa_syriatel_gsm()
    code = await settings_service.get_tsa_syriatel_cash_code()
    extras = await settings_service.get_tsa_syriatel_accounts()
    lines.append(get_text(
        "payadm_dest_syr_line", lang,
        gsm=esc(gsm) if gsm else "—", code=esc(code) if code else "—",
        count=len(extras)))
    for network in USDT_NETWORKS:
        addr = await settings_service.get_payment_usdt_address(network)
        lines.append(get_text(
            "payadm_dest_usdt_line", lang, network=network,
            dest=esc(addr) if addr else get_text("payadm_dest_missing", lang)))
    kb = InlineKeyboardBuilder()
    # [V18.1/F4-2 — قرار F-O8] زر المزامنة أعلى أزرار الضبط: يقارن هذه
    # الوجهات المخزنة بحسابات المزوّد الحية ويكشف المحذوف منها.
    kb.row(InlineKeyboardButton(
        text=get_text("btn_payadm_dest_sync", lang),
        callback_data=TsaAdminCallback(action="dest_sync").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_payadm_dest_setup_sham", lang),
        callback_data=TsaAdminCallback(action="setup_sham").pack()))
    # [V23-HUB — قرار المالك 2026-12-10 «مسار الوصول الصعب + واجهة غريبة»]:
    # سيريتيل كاش تُدار من لوحة الحسابات الموحّدة (لا مطالبة FSM رقم→كود).
    kb.row(InlineKeyboardButton(
        text=get_text("btn_payadm_syr_accounts", lang),
        callback_data=TsaAdminCallback(action="accounts").pack()))
    for network in USDT_NETWORKS:
        kb.row(InlineKeyboardButton(
            text=get_text("btn_payadm_dest_usdt_set", lang, network=network),
            callback_data=TsaAdminCallback(
                action="setup_usdt", value=network).pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=TsaAdminCallback(action="main").pack()))
    await callback.message.edit_text(
        "\n".join(lines), reply_markup=kb.as_markup(), parse_mode="HTML")
    await callback.answer()


@router.callback_query(TsaAdminCallback.filter(F.action == "setup_usdt"))
async def usdt_address_prompt(callback: CallbackQuery,
                              callback_data: TsaAdminCallback, user,
                              state: FSMContext):
    lang = _lang_of(user)
    if not await _is_manage_store(user):
        return await callback.answer(get_text("err_no_permission", lang),
                                     show_alert=True)
    network = str(callback_data.value or "").strip().upper()
    if network not in USDT_NETWORKS:
        return await callback.answer(get_text("err_generic_short", lang))
    await state.update_data(usdt_network=network)
    await state.set_state(PayProviderState.waiting_usdt_address)
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data=TsaAdminCallback(action="destinations").pack()))
    await callback.message.edit_text(
        get_text("payadm_dest_usdt_prompt", lang, network=network),
        reply_markup=kb.as_markup(), parse_mode="HTML")
    await callback.answer()


@router.message(PayProviderState.waiting_usdt_address)
async def usdt_address_save(message: Message, state: FSMContext, user):
    """حفظ عنوان USDT الثابت للشبكة (KV payment_usdt_address_{NET} — D-17)."""
    lang = _lang_of(user)
    if not await _is_manage_store(user):
        await state.clear()
        await message.answer(get_text("err_no_permission", lang))
        return
    data = await state.get_data()
    network = str(data.get("usdt_network") or "").strip().upper()
    raw = (message.text or "").strip()
    await state.clear()
    if not raw or len(raw) > 128 or network not in USDT_NETWORKS:
        await message.answer(get_text("payadm_dest_usdt_invalid", lang))
        return
    await settings_service.set_setting(
        f"payment_usdt_address_{network}", raw, admin_id=user.telegram_id)
    from database.manager import db_manager
    await db_manager.add_audit_log(
        admin_id=user.telegram_id, action="PAY_DESTINATION_UPDATED",
        target_type="PROVIDER", target_id=f"usdt_{network}",
        details=f"عنوان USDT {network} محدَّث من شاشة الوجهات")
    await message.answer(get_text(
        "payadm_dest_usdt_saved", lang, network=network))

# ── [V18.1/F6-2] شاشة «⚙️ إعدادات الدفع» الفرعية ─────────────────────

@router.callback_query(TsaAdminCallback.filter(F.action == "settings"))
async def pay_settings_screen(callback: CallbackQuery,
                              callback_data: TsaAdminCallback, user,
                              state: FSMContext = None):
    """[V18.1/F6-2 — شكوى ميدانية 6] مدخل واحد بدل ستة: يجمع المداخل
    المنفصلة اليوم (كل شاشاتها القائمة بلا أي تغيير سلوكي):
    🔀 المزوّد · 🔢 PIN · 📍 الوجهات (+ زر المزامنة F4-2 داخلها) ·
    🔑 المفاتيح · 🎚️ الحد الأدنى · 📋 طرق الدفع (+ فئات الشحن عند القدرة).
    زر رجوع يعيد للبوابة. (تُعاد تصديرها من admin_pay.py — Facade ADR-0003.)"""
    lang = _lang_of(user)
    from decimal import Decimal as _D
    min_auto_cents = await settings_service.get_tsa_min_auto_cents()
    min_auto_usd = f"{_D(min_auto_cents) / _D('100'):.2f}"
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text=get_text("btn_payadm_provider", lang),
        callback_data=TsaAdminCallback(action="provider_choice").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_payadm_pin", lang),
        callback_data=TsaAdminCallback(action="pin").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_payadm_dest", lang),
        callback_data=TsaAdminCallback(action="destinations").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("tsaadm_keys_title", lang),
        callback_data=TsaAdminCallback(action="keys").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("tsaadm_min_auto_row", lang, value=min_auto_usd),
        callback_data=TsaAdminCallback(action="min_auto").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("tsaadm_hub_methods_row", lang),
        callback_data="adm_paym"))
    # صف الفئات — قدرة المزوّد النشط حصراً (TSA=False → مخفي)
    from modules.admin.handlers.admin_recharge import provider_has_categories
    if await provider_has_categories():
        kb.row(InlineKeyboardButton(
            text=get_text("btn_rech_cats", lang),
            callback_data=TsaAdminCallback(action="rech_cats").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=TsaAdminCallback(action="main").pack()))
    await callback.message.edit_text(
        get_text("payadm_settings_title", lang),
        reply_markup=kb.as_markup(), parse_mode="HTML")
    await callback.answer()
