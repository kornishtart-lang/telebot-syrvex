"""modules/admin/handlers/admin_tsa.py — بوابة الدفع والشحن الموحّدة
[V12-PAYMENT-HUB — طلب المالك 2026-12-04: «كل الدفع في مكان واحد»]
[PLAN_TSA v2.0 / PHASE_15 — 15-د-1 (+ PHASE_16 قسم الكريبتو)].

[V12] قبلها كانت إدارة الدفع منفصمة على مسارين بعيدين: (أ) الإعدادات ←
طرق الدفع (إضافة/تحرير الطرق) · (ب) «الدفع التلقائي (TSA)» هنا — حالة
المزوّدين/المفاتيح/الطوابير. لا شاشة واحدة تجيب «ما الذي ينقص بالضبط
لتعمل طريقتي تلقائياً؟» (بلاغ المالك: «آلاف الأزرار المخربطة» + رحلة
وقعت يدوية بلا تفسير). اللوحة الآن هي **بوابة الدفع**:
  * مصفوفة جاهزية بمقياس واحد (deposit_readiness.auto_journey_blockers —
    نفس مقياس التوجيه deposit_step2 والشارة ⚡): سطر لكل مزوّد بما ينقصه
    **بالضبط**؛ المزوّد المتعطّل عمداً ⏸ بلا ضجيج (كان بانر «عنوان شام
    كاش» يظهر لمن يستخدم سيريتيل حصراً).
  * 📋 طرق الدفع صفاً هنا (كان مدفوناً في الإعدادات) · الطوابير الثلاثة
    بقائمة واحدة (tsaadm:queues) · 🔄 تحديث الأرصدة داخل شاشة الأرصدة.

[V7-PANEL-DRIVEN-CONFIG]: مقابض التفعيل/الضبط (الصف الرئيسي 🤖 + شاشات
المزوّدين + FSM الوجهات + تنبيهات التفعيل) انتقلت إلى ``admin_tsa_setup.py``
احتراماً لحد الـ500 سطر — هذا الملف يحتفظ بالبوابة نفسها + شاشة المفاتيح.

خريطة الأزرار (خطة §7-د + امتداد V7 الموثَّق):
  🤖 الدفع التلقائي: {state} → tsaadm:toggle_master (KV الموحّد — فوري)
  شام كاش / سيريتيل كاش → tsaadm:provider:… (شاشة مزوّد: تفعيل + ⚙️ ضبط الوجهة)
  USDT كريبتو → tsaadm:toggle_crypto · وضع الظل → tsaadm:toggle_shadow
  مفاتيح SUPER_ADMIN بـ probe حي قبل الحفظ (نمط admin_providers.py:532-668).
"""
from __future__ import annotations

import logging
from decimal import Decimal

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from services.settings_service import settings_service
from services.tsa_client import (
    SETTINGS_KEY_TSA_API_KEY,
    SETTINGS_KEY_TSA_MERCHANT_API_KEY,
    TsaClient,
    get_tsa_client,
)
from services.tsa_errors import TsaAuthError, TsaError
from utils.callback_factories import AdminMenuCallback, TsaAdminCallback
from utils.security import encrypt_value
from utils.translations import get_text

router = Router()
logger = logging.getLogger(__name__)

PAGE_SIZE = 8  # PENDING_PAGE_SIZE (خطة §11)


class TsaKeysState(StatesGroup):
    """[د-1/شاشة المفاتيح] FSM قصير العمر — السر يُمسح فور الاستقبال."""
    waiting_local_key = State()
    waiting_crypto_key = State()


def _lang_of(user) -> str:
    from config.settings import DEFAULT_LANGUAGE
    return user.language if user and user.language else DEFAULT_LANGUAGE


def _status_icon(on: bool) -> str:
    return "🟢" if on else "⏸"


# [V12] أسماء المزوّدين لمصفوفة الجاهزية (مفاتيح i18n — لا نص مضمن)
_HUB_PROVIDER_NAMES = {
    "tsa_syriatel": "tsaadm_hub_name_syriatel",
    "tsa_sham": "tsaadm_hub_name_sham",
    "tsa_crypto": "tsaadm_hub_name_crypto",
}


async def _provider_row_status(provider: str, lang: str) -> str:
    """[V12] حالة صف المزوّد المضغوطة (نص الزر): 🟢 جاهز · ⏸ غير مفعّل عمداً ·
    ❌ معطّل بنواقص — التفصيل في مصفوفة النص أعلاه (لا تكرار في الزر)."""
    from services.deposit_readiness import auto_journey_blockers
    blockers = await auto_journey_blockers(provider)
    if not blockers:
        return "🟢"
    if "tsaadm_diag_provider_off" in blockers:
        return "⏸"
    return "❌"


async def _hub_matrix_line(provider: str, lang: str) -> str:
    """[V12] سطر مصفوفة الجاهزية لمزوّد — **نفس مقياس التوجيه** (عقد المقياس
    الواحد): جاهز / غير مفعّل عمداً / معطّل مع النواقص المسمّاة حرفياً."""
    from services.deposit_readiness import auto_journey_blockers
    name = get_text(_HUB_PROVIDER_NAMES[provider], lang)
    blockers = await auto_journey_blockers(provider)
    if not blockers:
        return get_text("tsaadm_hub_ready", lang, name=name)
    if "tsaadm_diag_provider_off" in blockers:
        # مزوّد متعطّل عمداً ليس «ناقصاً» — لا ضجيج نواقص لمن لا يستخدمه
        # (بلاغ المالك: بانر «عنوان شام كاش» لمن يستخدم سيريتيل حصراً).
        return get_text("tsaadm_hub_disabled", lang, name=name)
    items = "، ".join(get_text(k, lang) for k in blockers)
    return get_text("tsaadm_hub_blocked", lang, name=name, items=items)


def _panel_kb(pending_count: int, review_count: int,
              paused: bool, lang: str, syr_status: str, sham_status: str,
              crypto_status: str, shadow_on: bool, master_on: bool):
    """[V12] بوابة الدفع — 10 صفوف ثابتة (كانت 13 + الطرق مدفونة بالإعدادات):
    التشغيل · المزوّدون · الطرق · المفاتيح · الأرصدة · الفحص · الطوابير ·
    الظل · (استئناف) · رجوع. تحديث الأرصدة داخل شاشته، والطوابير الثلاثة
    داخل قائمة واحدة (tsaadm:queues)."""
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text=get_text("tsaadm_row_master", lang, state=_status_icon(master_on)),
        callback_data=TsaAdminCallback(action="toggle_master").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("tsaadm_row_syriatel", lang, status=syr_status),
        callback_data=TsaAdminCallback(action="provider", value="syriatel").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("tsaadm_row_sham", lang, status=sham_status),
        callback_data=TsaAdminCallback(action="provider", value="sham").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("tsaadm_row_crypto", lang, status=crypto_status),
        callback_data=TsaAdminCallback(action="toggle_crypto").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("tsaadm_hub_methods_row", lang),
        callback_data="adm_paym"))
    kb.row(InlineKeyboardButton(
        text=get_text("tsaadm_keys_title", lang),
        callback_data=TsaAdminCallback(action="keys").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("tsaadm_balances_title", lang, ago="—"),
        callback_data=TsaAdminCallback(action="balances").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_tsa_health", lang),
        callback_data=TsaAdminCallback(action="health").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("tsaadm_hub_queues_row", lang),
        callback_data=TsaAdminCallback(action="queues").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("tsaadm_shadow_row", lang,
                      state=_status_icon(shadow_on)),
        callback_data=TsaAdminCallback(action="toggle_shadow").pack()))
    if paused:
        kb.row(InlineKeyboardButton(
            text=get_text("btn_tsa_resume", lang),
            callback_data=TsaAdminCallback(action="resume").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=AdminMenuCallback(action="main").pack()))
    return kb.as_markup()


async def tsa_admin_main(callback: CallbackQuery, user, state: FSMContext = None):
    """[V12] بوابة الدفع — مصفوفة جاهزية **بمقياس التوجيه نفسه** لكل مزوّد
    (deposit_readiness — عقد المقياس الواحد) + الأزرار الموحّدة: الطرق ·
    المزوّدون · المفاتيح · الأرصدة · الفحص · الطوابير · الظل.

    قبل V12 كان تشخيص اللوحة يفحص ``tsa_syriatel_gsm`` الرئيسي حصراً
    (يتجاهل كود العرض/الحسابات الإضافية/العلم/القاطع) فيقول «جاهز» بينما
    توجيه الإيداع يوقع الرحلة يدوية — وجهتان متناقضتان لنفس السؤال (جذر
    بلاغ المالك: «فعّلت التلقائي وأضفت الكود ولا شحن تلقائي»)."""
    lang = _lang_of(user)
    try:
        from database.manager import db_manager
        pending = await db_manager.count_pending_auto_deposits()
        pending_list = await db_manager.list_pending_auto_deposits(limit=1000)
        review = len([d for d in pending_list
                      if d.admin_message and str(d.admin_message).startswith("TSAV|")])
        from services.settings_service import settings_service as _ss
        master_on = await _ss.is_tsa_auto_deposit_enabled()
        paused = await settings_service.is_tsa_auto_paused()
        shadow_on = await settings_service.is_tsa_shadow_mode()

        # مصفوفة الجاهزية — المقياس الواحد (blockers): جاهز/غير مفعّل/نواقص
        matrix = [await _hub_matrix_line(p, lang)
                  for p in ("tsa_syriatel", "tsa_sham", "tsa_crypto")]
        text = (get_text("tsaadm_hub_title", lang) + "\n"
                + get_text("tsaadm_hub_intro", lang) + "\n\n"
                + "\n".join(matrix))
        # إرشاد الطرق: لا طريقة مربوطة بمزوّد بعد → الصف الأول من البوابة
        try:
            from services.payment_service import payment_service
            methods = await payment_service.get_all_payment_methods(
                only_active=True)
            if not any(getattr(m, "code", None) for m in methods):
                text += "\n\n" + get_text("tsaadm_diag_no_method", lang)
        except Exception:
            pass

        syr_status = await _provider_row_status("tsa_syriatel", lang)
        sham_status = await _provider_row_status("tsa_sham", lang)
        crypto_status = await _provider_row_status("tsa_crypto", lang)
        await callback.message.edit_text(
            text, reply_markup=_panel_kb(
                pending, review, paused, lang, syr_status, sham_status,
                crypto_status, shadow_on, master_on),
            parse_mode="HTML")
        await callback.answer()
    except Exception as e:
        logger.error("Error in tsa_admin_main: %s", e)
        await callback.answer(get_text("err_generic_short", _lang_of(user)))


# ── [V12] قائمة الطوابير الثلاثة (دمج 3 صفوف بقائمة واحدة) ─────────────────

@router.callback_query(TsaAdminCallback.filter(F.action == "queues"))
async def tsa_queues_menu(callback: CallbackQuery, callback_data: TsaAdminCallback,
                          user, state: FSMContext = None):
    """[V12] 📥 طوابير الدفع — قائمة واحدة تؤدي للطوابير الثلاثة القائمة
    (معلقة/تحقق مسبقاً/سحوبات) — الشاشات نفسها بلا أي تغيير سلوكي، فقط
    مدخل واحد بدل ثلاثة صفوف في البوابة (طلب المالك: تقليص الأزرار)."""
    lang = _lang_of(user)
    from database.manager import db_manager
    pending = await db_manager.count_pending_auto_deposits()
    pending_list = await db_manager.list_pending_auto_deposits(limit=1000)
    review = len([d for d in pending_list
                  if d.admin_message and str(d.admin_message).startswith("TSAV|")])
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text=get_text("tsaadm_pending_title", lang, count=pending),
        callback_data=TsaAdminCallback(action="pending").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("tsaadm_review_queue_title", lang, count=review),
        callback_data=TsaAdminCallback(action="review").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_tsaadm_wd", lang),
        callback_data=TsaAdminCallback(action="wd").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=TsaAdminCallback(action="main").pack()))
    await callback.message.edit_text(
        get_text("tsaadm_queues_title", lang),
        reply_markup=kb.as_markup(), parse_mode="HTML")
    await callback.answer()


async def _tsa_local_key_available() -> bool:
    """[V12] مفتاح المحافظ المحلية متاح؟ — تفويض إلى المقياس الموحّد في
    settings_service.is_tsa_local_key_available (DB المشفرة أولاً ثم env).
    النسخة المحلية هنا بقيت حصراً لأن مستوردين قائمين (admin_tsa_setup)
    واختبارات (test_13) يقرؤونها بهذا الاسم."""
    from services.settings_service import SettingsService
    return await SettingsService.is_tsa_local_key_available()


async def _tsa_merchant_key_available() -> bool:
    """[V12] مفتاح بوابة الكريبتو — تفويض إلى settings_service (عقد واحد)."""
    from services.settings_service import SettingsService
    return await SettingsService.is_tsa_merchant_key_available()


@router.callback_query(TsaAdminCallback.filter(F.action == "resume"))
async def tsa_resume(callback: CallbackQuery, callback_data: TsaAdminCallback, user):
    """[زر 6 / D10] استئناف الدفع التلقائي بعد القاطع + AuditLog + تنبيه أسطول."""
    lang = _lang_of(user)
    await settings_service.set_setting("tsa_auto_paused", "false",
                                       admin_id=user.telegram_id)
    from database.manager import db_manager
    await db_manager.add_audit_log(
        admin_id=user.telegram_id, action="TSA_CIRCUIT_RESUMED",
        target_type="TSA", target_id="circuit", details="استئناف يدوي من اللوحة")
    from services.notification_service import notification_service
    bot: Bot = callback.bot
    await notification_service.notify_admins(
        bot, get_text("tsaadm_resumed", lang))
    await callback.answer(get_text("tsaadm_resumed", lang))
    await tsa_admin_main(callback, user)


# ── شاشة المفاتيح (SUPER_ADMIN — نمط admin_providers.py:532-668 الحرفي) ──────

def _mask(value: str) -> str:
    if not value:
        return "—"
    return (value[:3] + "…" + value[-2:]) if len(value) > 6 else "…"


async def _current_key_masks() -> tuple[str, str]:
    from services.settings_service import settings_service as _ss
    from utils.security import DecryptionError, decrypt_value

    async def _mask_of(kv_key: str, env_name: str) -> str:
        try:
            enc = await _ss.get_setting(kv_key)
            if enc and str(enc).strip():
                try:
                    return _mask(decrypt_value(str(enc)))
                except DecryptionError:
                    return "—"
        except Exception:
            pass
        from config import settings as _cfg
        return _mask(getattr(_cfg, env_name, "") or "")
    local_mask = await _mask_of(SETTINGS_KEY_TSA_API_KEY, "TSA_API_KEY")
    crypto_mask = await _mask_of(SETTINGS_KEY_TSA_MERCHANT_API_KEY,
                                 "TSA_MERCHANT_API_KEY")
    return local_mask, crypto_mask


@router.callback_query(TsaAdminCallback.filter(F.action == "keys"))
async def tsa_keys_screen(callback: CallbackQuery, callback_data: TsaAdminCallback,
                          user, state: FSMContext):
    """[زر 7] شاشة المفاتيح — SUPER_ADMIN داخلياً (نمط FINAL-FIX MOD-005).
    [V7] نص الشاشة يميّز المصدرين: «إدارة API» (المحلي) و«API تاجر»
    (الكريبتو — اختياري لمن لا يستخدم USDT — سؤال المشغّل المتكرر)."""
    lang = _lang_of(user)
    if not _is_super_admin(user):
        return await callback.answer(get_text("err_no_permission", lang),
                                     show_alert=True)
    local_mask, crypto_mask = await _current_key_masks()
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text=get_text("tsaadm_keys_row", lang, masked=f"🔑 {local_mask}").split("\n")[0],
        callback_data=TsaAdminCallback(action="keys_local").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("tsaadm_keys_row", lang, masked=f"🔑 {crypto_mask}").split("\n")[1],
        callback_data=TsaAdminCallback(action="keys_crypto").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=TsaAdminCallback(action="main").pack()))
    await callback.message.edit_text(
        get_text("tsaadm_keys_title", lang) + "\n\n" +
        get_text("tsaadm_keys_row", lang, masked=f"🔑 {local_mask}").split("\n")[0] +
        "\n" + get_text("tsaadm_keys_row", lang, masked=f"🔑 {crypto_mask}").split("\n")[1] +
        "\n\n" + get_text("tsaadm_keys_help", lang),
        reply_markup=kb.as_markup())
    await callback.answer()


def _is_super_admin(user) -> bool:
    from database.constants import UserRole
    return getattr(user, "role", None) == UserRole.SUPER_ADMIN


@router.callback_query(TsaAdminCallback.filter(F.action.in_(["keys_local", "keys_crypto"])))
async def tsa_keys_prompt(callback: CallbackQuery, callback_data: TsaAdminCallback,
                          user, state: FSMContext):
    """بدء إدخال مفتاح — FSM قصير العمر + زر إلغاء يمسح فوراً."""
    lang = _lang_of(user)
    if not _is_super_admin(user):
        return await callback.answer(get_text("err_no_permission", lang),
                                     show_alert=True)
    await state.update_data(tsa_key_target=callback_data.action)
    await state.set_state(TsaKeysState.waiting_local_key
                          if callback_data.action == "keys_local"
                          else TsaKeysState.waiting_crypto_key)
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data=TsaAdminCallback(action="keys").pack()))
    await callback.message.edit_text(
        get_text("tsaadm_keys_prompt_local" if callback_data.action == "keys_local"
                 else "tsaadm_keys_prompt_crypto", lang),
        reply_markup=kb.as_markup())
    await callback.answer()


@router.message(TsaKeysState.waiting_local_key)
@router.message(TsaKeysState.waiting_crypto_key)
async def tsa_keys_save(message: Message, state: FSMContext, user):
    """[شاشة المفاتيح] استقبال المفتاح → **probe حي قبل الحفظ** → تشفير →
    KV → reload_credentials بلا إعادة تشغيل. السر يُمسح من FSM فور
    الاستقبال (لا يبقى في الذاكرة) ولا يُعرض أبداً."""
    lang = _lang_of(user)
    if not _is_super_admin(user):
        await state.clear()
        await message.answer(get_text("err_no_permission", lang))
        return
    data = await state.get_data()
    target = data.get("tsa_key_target")
    raw_key = (message.text or "").strip()
    await state.clear()  # مسح السر فور الاستقبال
    if not raw_key:
        await message.answer(get_text("err_generic_short", lang))
        return
    try:
        if target == "keys_local":
            probe_client = TsaClient(api_key=raw_key)
            await probe_client.health_check()  # probe حي — يرفع عند فشل المفتاح
            await settings_service.set_setting(
                SETTINGS_KEY_TSA_API_KEY, encrypt_value(raw_key),
                admin_id=user.telegram_id)
        else:
            probe_client = TsaClient(merchant_api_key=raw_key)
            await _probe_crypto_key(probe_client)
            await settings_service.set_setting(
                SETTINGS_KEY_TSA_MERCHANT_API_KEY, encrypt_value(raw_key),
                admin_id=user.telegram_id)
        await get_tsa_client().reload_credentials()  # بلا إعادة تشغيل
        from database.manager import db_manager
        await db_manager.add_audit_log(
            admin_id=user.telegram_id, action="TSA_KEY_ROTATED",
            target_type="TSA", target_id=target or "key",
            details="تدوير مفتاح TSA من اللوحة (probe حي ناجح)")
        await message.answer(get_text("tsaadm_keys_probe_ok", lang))
    except TsaAuthError:
        await message.answer(get_text(
            "tsaadm_keys_probe_fail", lang, reason="401"))
    except Exception as exc:
        logger.error("TSA: فشل probe المفتاح: %s", exc)
        await message.answer(get_text(
            "tsaadm_keys_probe_fail", lang, reason=str(exc)[:120]))
    finally:
        raw_key = None


async def _probe_crypto_key(client: TsaClient) -> None:
    """probe مفتاح الكريبتو: نداء white-label فاشل متحكم به (مبلغ 0.01
    وعمر 15د) — 401 = مفتاح خاطئ؛ أي رد آخر (حتى 400) = المفتاح مقبول
    من البوابة (توثيق الاختبار الأدق في أمر الإقفال)."""
    try:
        await client.create_crypto_white_label(
            Decimal("0.01"), network="BEP20",
            order_id="PROBE", lifetime_minutes=15, under_paid_coverage=0)
    except TsaAuthError:
        raise
    except TsaError:
        return  # مفتاح مقبول — خطأ معلمات/رصيد فقط


@router.callback_query(TsaAdminCallback.filter(F.action == "main"))
async def tsa_admin_back(callback: CallbackQuery, callback_data: TsaAdminCallback,
                         user, state: FSMContext = None):
    """[RUNTIME-FIX-1 / §7-د زر 1] زر «⬅️ رجوع» من أي شاشة تابعة (المفاتيح ·
    طابور الانتظار · طابور التحقق · قائمة الكريبتو · طابور السحب · شاشات
    المزوّد) — إعادة رسم اللوحة الرئيسية (tsa_admin_main تجيب الكولباك)."""
    await tsa_admin_main(callback, user, state)


@router.callback_query(AdminMenuCallback.filter(F.action == "tsa"))
async def tsa_admin_entry(callback: CallbackQuery, callback_data, user, state: FSMContext = None):
    """[زر القائمة الرئيسية — خطة §7-د زر 1] مدخل لوحة «💳 الدفع التلقائي»
    (AdminMenuCallback action=tsa — صلاحية manage_store عبر الميدلوير)."""
    await tsa_admin_main(callback, user, state)
