"""modules/admin/handlers/admin_pay.py — بوابة الدفع والشحن الموحّدة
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
المزوّدين + FSM الوجهات + تنبيهات التفعيل) انتقلت إلى ``admin_pay_setup.py``
احتراماً لحد الـ500 سطر — هذا الملف يحتفظ بالبوابة نفسها + شاشة المفاتيح.

خريطة الأزرار (خطة §7-د + امتداد V7 الموثَّق):
  🤖 الدفع التلقائي: {state} → tsaadm:toggle_master (KV الموحّد — فوري)
  شام كاش / سيريتيل كاش → tsaadm:provider:… (شاشة مزوّد: تفعيل + ⚙️ ضبط الوجهة)
  وضع الظل → tsaadm:toggle_shadow [V18/PHASE_4: toggle_crypto حُذف]
  مفاتيح SUPER_ADMIN بـ probe حي قبل الحفظ (نمط admin_providers.py:532-668).
"""
from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from services.settings_service import settings_service
from services.payments import (  # [V18/PHASE_7/D-3] الواجهة حصراً — لا tsa_client مباشرة
    get_payment_provider,
    reset_provider_cache,
)
from services.tsa_errors import TsaAuthError
from utils.callback_factories import AdminMenuCallback, TsaAdminCallback
from utils.security import encrypt_value
from utils.translations import get_text

router = Router()
logger = logging.getLogger(__name__)

PAGE_SIZE = 8  # PENDING_PAGE_SIZE (خطة §11)


class TsaKeysState(StatesGroup):
    """[د-1/شاشة المفاتيح] FSM قصير العمر — السر يُمسح فور الاستقبال.
    [V18/PHASE_4] حالة مفتاح الكريبتو حُذفت مع بوابة white-label."""
    waiting_local_key = State()


def _lang_of(user) -> str:
    from config.settings import DEFAULT_LANGUAGE
    return user.language if user and user.language else DEFAULT_LANGUAGE


def _status_icon(on: bool) -> str:
    return "🟢" if on else "⏸"


# [V12] أسماء المزوّدين لمصفوفة الجاهزية (مفاتيح i18n — لا نص مضمن)
_HUB_PROVIDER_NAMES = {
    "tsa_syriatel": "tsaadm_hub_name_syriatel",
    "tsa_sham": "tsaadm_hub_name_sham",
    # [V18/PHASE_4] tsa_crypto حُذف — usdt يعود كapisyria_usdt_* يوم التفعيل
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
              shadow_on: bool, master_on: bool,
              min_auto_usd: str = "0.10",
              cats_capable: bool = False,
              rech_count: int = 0):
    """[V18.1/F6-1 — شكوى ميدانية 6] بوابة الدفع بـ**سبعة صفوف مجموعية**
    بدل 16 صفاً متوالياً: التشغيل · المزوّدان (صف واحد بعمودين) · الظل ·
    الطوابير (بالأعداد الثلاثة) · الأرصدة‖الفحص · إعدادات الدفع (شاشة
    فرعية تجمع الستة المنفصلة) · رجوع.
    مصفوفة الجاهزية النصية تبقى أعلى الشاشة (أفضل ما في اللوحة — عقد
    المقياس الواحد) · استئناف القاطع (طارئ) يلتحق بصف الطوابير حصراً
    فلا يتجاوز العدد 7 أبداً (حارس F6-6/2) · صف الفئات انتقل للإعدادات
    الفرعية (TSA: مخفي أصلاً بقدرة False)."""
    kb = InlineKeyboardBuilder()
    # 1 — التشغيل الرئيسي
    kb.row(InlineKeyboardButton(
        text=get_text("tsaadm_row_master", lang, state=_status_icon(master_on)),
        callback_data=TsaAdminCallback(action="toggle_master").pack()))
    # 2 — المزوّدان معاً (كلاهما يفتح شاشة المزوّد القائمة)
    kb.row(
        InlineKeyboardButton(
            text=get_text("tsaadm_row_syriatel", lang, status=syr_status),
            callback_data=TsaAdminCallback(
                action="provider", value="syriatel").pack()),
        InlineKeyboardButton(
            text=get_text("tsaadm_row_sham", lang, status=sham_status),
            callback_data=TsaAdminCallback(
                action="provider", value="sham").pack()))
    # 3 — وضع الظل (بحالة وأثر مباشر — F2-3)
    kb.row(InlineKeyboardButton(
        text=get_text("tsaadm_shadow_row", lang,
                      state=_status_icon(shadow_on),
                      hint=get_text(
                          "tsaadm_shadow_hint_on" if shadow_on
                          else "tsaadm_shadow_hint_off", lang)),
        callback_data=TsaAdminCallback(action="toggle_shadow").pack()))
    # 4 — الطوابير بالأعداد الثلاثة (+ استئناف القاطع إن كان مفتوحاً)
    queues_btn = InlineKeyboardButton(
        text=get_text("tsaadm_hub_queues_counts_row", lang,
                      pending=pending_count, review=review_count,
                      rech=rech_count),
        callback_data=TsaAdminCallback(action="queues").pack())
    if paused:
        kb.row(queues_btn, InlineKeyboardButton(
            text=get_text("btn_tsa_resume", lang),
            callback_data=TsaAdminCallback(action="resume").pack()))
    else:
        kb.row(queues_btn)
    # 5 — الأرصدة ‖ فحص الاتصال
    kb.row(
        InlineKeyboardButton(
            text=get_text("tsaadm_balances_title", lang, ago="—"),
            callback_data=TsaAdminCallback(action="balances").pack()),
        InlineKeyboardButton(
            text=get_text("btn_tsa_health", lang),
            callback_data=TsaAdminCallback(action="health").pack()))
    # 6 — إعدادات الدفع (الشاشة الفرعية الجديدة — F6-2)
    kb.row(InlineKeyboardButton(
        text=get_text("btn_pay_settings", lang),
        callback_data=TsaAdminCallback(action="settings").pack()))
    # 7 — رجوع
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
                  for p in ("tsa_syriatel", "tsa_sham")]
        # [V18/PHASE_7/D-20] سطر جاهزية الشحن: بلا PIN للمزوّد النشط
        # الرحلة لا تبدأ أصلاً (و-6) — الصدق في المصفوفة نفسها (عقد V12).
        from services.recharge_service import is_transfer_pin_available
        if await is_transfer_pin_available():
            matrix.append(get_text("payadm_rech_ready", lang))
        else:
            matrix.append(get_text("payadm_rech_pin_missing", lang))
        text = (get_text("tsaadm_hub_title", lang) + "\n"
                + get_text("tsaadm_hub_intro", lang) + "\n\n"
                + "\n".join(matrix))
        # [V18.1/F2-4 — صدق الحدود] سطر واحد يسرد الحالات التي تبقى للمراجعة
        # **رغم إطفاء الظل** — ينهي الالتباس «أطفأته وما زال يحوّل للمراجعة»
        # (فوق السقف · قديم · يورو · سعر غير صالح — عقد مقياس V12).
        if not shadow_on:
            text += "\n" + get_text("tsaadm_review_despite_shadow", lang)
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
        # [V18/PHASE_6-2] قدرة الفئات للمزوّد النشط (TSA=False — الزر مخفي)
        from modules.admin.handlers.admin_recharge import \
            provider_has_categories
        cats_capable = await provider_has_categories()
        # [V15-MIN-AUTO] قيمة الصف الحية من KV
        from decimal import Decimal as _D
        min_auto_cents = await settings_service.get_tsa_min_auto_cents()
        min_auto_usd = f"{_D(min_auto_cents) / _D('100'):.2f}"
        # [V18.1/F6-1] عدد طابور الشحن لصف الطوابير المجموعي
        from services.recharge_queue import count_open_recharge_requests
        rech_open = await count_open_recharge_requests()
        await callback.message.edit_text(
            text, reply_markup=_panel_kb(
                pending, review, paused, lang, syr_status, sham_status,
                shadow_on, master_on, min_auto_usd, cats_capable,
                rech_count=rech_open),
            parse_mode="HTML")
        await callback.answer()
    except Exception as e:
        logger.error("Error in tsa_admin_main: %s", e)
        await callback.answer(get_text("err_generic_short", _lang_of(user)))


# ── [V18.1/F6-2] شاشة «⚙️ إعدادات الدفع» الفرعية ─────────────────────

# ── [V18.1/F6-2] شاشة «⚙️ إعدادات الدفع» الفرعية — فُصلت إلى
# admin_pay_provider.py (حد الـ500: admin_pay.py عند الحافة — عرف
# V10-SPLIT) وتُعاد تصديرها هنا كـ Facade كي تبقى كل الاستيرادات القائمة
# (الاختبارات وwallet للمستقبل) تعمل بلا تعديل (نمط ADR-0003).
from modules.admin.handlers.admin_pay_provider import (  # noqa: E402,F401
    pay_settings_screen as pay_settings_screen,
)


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
    # [V18 / PHASE_1 / O-1] زر طابور السحب وصف «تفعيل السحب» حُذفا نهائياً
    # مع ميزة السحب (إدارة السحب الخارجي = لوحة مزوّد الدفع اليدوية).
    # [V18 / PHASE_6-7] طابور الشحن: صفوف PENDING/PROCESSING من
    # recharge_requests (المبلغ الحر حي على TSA — الحالة المجهولة تظهر هنا).
    from services.recharge_queue import count_open_recharge_requests
    rech_open = await count_open_recharge_requests()
    kb.row(InlineKeyboardButton(
        text=get_text("tsaadm_recharge_queue_row", lang, count=rech_open),
        callback_data=TsaAdminCallback(action="rech_queue").pack()))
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
    النسخة المحلية هنا بقيت حصراً لأن مستوردين قائمين (admin_pay_setup)
    واختبارات (test_13) يقرؤونها بهذا الاسم."""
    from services.settings_service import SettingsService
    return await SettingsService.is_tsa_local_key_available()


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


# ── شاشة المفتاح الواحد (SUPER_ADMIN — [V18/PHASE_7/D-6/D-19] المفتاح
# محايد باسم المزوّد النشط — شاشتا مفتاح التاجر وعنوان الويبهوك حُذفتا
# نهائياً في PHASE_4 مع white-label) ──────────────────────────────────

def _mask(value: str) -> str:
    if not value:
        return "—"
    return (value[:3] + "…" + value[-2:]) if len(value) > 6 else "…"


async def _active_provider_name() -> str:
    """اسم المزوّد النشط (fail-open إلى tsa — الاسم فقط لا نداء)."""
    try:
        return (await get_payment_provider()).name
    except (RuntimeError, ValueError):
        return "tsa"


async def _current_key_masks() -> str:
    """قناع المفتاح الواحد **الفعّال** للمزوّد النشط [D-19]: ما يُستعمل
    فعلاً (الجديد payment_api_key_{provider} ثم القديم tsa_api_key ثم env)
    — قراءة موحدة عبر ``tsa_credentials.read_active_api_key`` والمفتاح لا
    يُعرض كاملاً أبداً (قناع حصراً)."""
    from services.tsa_credentials import read_active_api_key
    return _mask(await read_active_api_key() or "")


@router.callback_query(TsaAdminCallback.filter(F.action == "keys"))
async def tsa_keys_screen(callback: CallbackQuery, callback_data: TsaAdminCallback,
                          user, state: FSMContext):
    """[زر 7] شاشة المفتاح الواحد — SUPER_ADMIN داخلياً (نمط FINAL-FIX
    MOD-005) · [V18/PHASE_7] مفتاح المزوّد النشط حصراً (شاشات مفتاح التاجر
    والويبهوك حُذفت نهائياً — ز-2)."""
    lang = _lang_of(user)
    if not _is_super_admin(user):
        return await callback.answer(get_text("err_no_permission", lang),
                                     show_alert=True)
    local_mask = await _current_key_masks()
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text=get_text("tsaadm_keys_row", lang, masked=f"🔑 {local_mask}").split("\n")[0],
        callback_data=TsaAdminCallback(action="keys_local").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=TsaAdminCallback(action="main").pack()))
    await callback.message.edit_text(
        get_text("tsaadm_keys_title", lang) + "\n\n" +
        get_text("tsaadm_keys_row", lang, masked=f"🔑 {local_mask}").split("\n")[0] +
        "\n\n" + get_text("tsaadm_keys_help", lang),
        reply_markup=kb.as_markup())
    await callback.answer()


def _is_super_admin(user) -> bool:
    from database.constants import UserRole
    return getattr(user, "role", None) == UserRole.SUPER_ADMIN


@router.callback_query(TsaAdminCallback.filter(F.action == "keys_local"))
async def tsa_keys_prompt(callback: CallbackQuery, callback_data: TsaAdminCallback,
                          user, state: FSMContext):
    """بدء إدخال مفتاح — FSM قصير العمر + زر إلغاء يمسح فوراً."""
    lang = _lang_of(user)
    if not _is_super_admin(user):
        return await callback.answer(get_text("err_no_permission", lang),
                                     show_alert=True)
    await state.update_data(tsa_key_target=callback_data.action)
    await state.set_state(TsaKeysState.waiting_local_key)
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data=TsaAdminCallback(action="keys").pack()))
    await callback.message.edit_text(
        get_text("tsaadm_keys_prompt_local", lang),
        reply_markup=kb.as_markup())
    await callback.answer()


@router.message(TsaKeysState.waiting_local_key)
async def tsa_keys_save(message: Message, state: FSMContext, user):
    """[شاشة المفتاح الواحد — V18/PHASE_7] استقبال المفتاح → تشفير Fernet →
    KV ``payment_api_key_{provider}`` (D-19) → إبطال كاش السجل → **probe حي
    عبر الواجهة** (D-3 — لا عميل TSA مباشر) → نجاح: توثيق ويبقى · فشل:
    **تراجع كامل** (المفتاح القديم يعود فوراً — لا يُترك مفتاح فاشل عاملاً).
    السر يُمسح من FSM فور الاستقبال ولا يُعرض أبداً."""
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
    provider_name = await _active_provider_name()
    kv_key = f"payment_api_key_{provider_name}"
    try:
        old_enc = await settings_service.get_setting(kv_key)
        old_enc = str(old_enc).strip() if old_enc else ""
        await settings_service.set_setting(
            kv_key, encrypt_value(raw_key), admin_id=user.telegram_id)
        reset_provider_cache()          # عملاء المفرد يُغلقون ويُعاد بناؤهم
        provider = await get_payment_provider()
        await provider.probe()          # probe حي عبر الواجهة بالمفتاح الجديد
        from database.manager import db_manager
        await db_manager.add_audit_log(
            admin_id=user.telegram_id, action="PAY_KEY_ROTATED",
            target_type="PROVIDER", target_id=provider_name,
            details=(f"تدوير مفتاح مزوّد الدفع {provider_name} من اللوحة "
                     f"(probe حي ناجح عبر الواجهة)"))
        await message.answer(get_text("tsaadm_keys_probe_ok", lang))
    except TsaAuthError:
        await _rollback_key(kv_key, old_enc)
        await message.answer(get_text(
            "tsaadm_keys_probe_fail", lang, reason="401"))
    except Exception as exc:
        logger.error("payments: فشل probe المفتاح (%s): %s",
                     provider_name, exc)
        await _rollback_key(kv_key, old_enc)
        # [V18.1/F4-1] تهرّيب دفاعي موحد (رسالة بلا parse_mode اليوم —
        # لا يضر ويمنع انفجاراً مستقبلاً لو أضيف HTML)
        from utils.security import esc as _esc
        await message.answer(get_text(
            "tsaadm_keys_probe_fail", lang, reason=_esc(str(exc)[:120])))
    finally:
        raw_key = None
        _ = target


async def _rollback_key(kv_key: str, old_enc: str) -> None:
    """فشل probe → إعادة المفتاح القديم حرفياً (صفر كتابة فاشلة باقية) —
    عقد V7 (صفر كتابة عند فشل probe) بنفس الروح عبر الواجهة."""
    try:
        await settings_service.set_setting(kv_key, old_enc or "")
        reset_provider_cache()
    except Exception as exc:  # pragma: no cover — أفضل جهد
        logger.error("payments: فشل تراجع المفتاح %s: %s", kv_key, exc)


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
