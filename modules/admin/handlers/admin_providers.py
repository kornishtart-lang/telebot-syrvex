"""
modules/admin/handlers/admin_providers.py — لوحة «⚙️ المزودون» [PHASE_9 / T10].

هيكل اللوحة (كل الاستهلاك عبر الواجهات المثبتة في STATE.md §4 — لا مسار
مالي موازٍ ولا منطق شراء جديد):

```
⚙️ المزودون (قائمة الجذر من السجل — get_all_providers [MP5])
└── 🟢 ALU API — نشط        ← صف لكل مزود مسجل (اسم العرض + حالته)
    ├── 📊 الحالة والرصيد     ← get_balance فوري + آخر مزامنة + حصة فحص الأسماء
    │                            (get_quota_remaining من provider_namecheck)
    ├── 🔑 مفاتيح API         ← SUPER_ADMIN حصراً — تدوير بخطوتين: إدخال
    │                            المفتاح ← إدخال السر ← تحقق الزوج بعميل مؤقت
    │                            (GET /balance) قبل أي حفظ ← كتابة مشفرة Fernet
    │                            في settings ← reload_credentials() — العرض
    │                            دائماً مقنّع (_mask_key) + TTL حالة FSM
    ├── 💰 الهوامش            ← الافتراضي العام (FSM 0–100، AuditLog) + قائمة
    │                            أقسام المزود مع هامش كل منها وزر تعديل
    │                            (update_category_margin من الجزء 2)
    ├── 🔄 مزامنة الكتالوج    ← آخر مزامنة + «زامن الآن» (sync_provider_catalog
    │                            كما هي) + «إعادة تسعير جماعية» (تحذير تأكيد
    │                            أولاً: يلغي أي تسعير يدوي لمنتجات المزود)
    ├── 📦 الطلبات المعلقة    ← IN_PROGRESS لمزود aluu: #{id} · المستخدم ·
    │                            اللعبة · العمر · آخر حالة — لكل طلب:
    │                            «تحديث» (دفعات status/batch — لا استعلام مفرد)
    │                            + «استرجاع يدوي» + «إكمال يدوي» (نص إثبات)
    └── 🚫 قائمة الحجب        ← عرض محجوبات المزود نفسه (load_provider_scoping)
```

[PHASE_11/MP5] اللوحة معلمة بالمزود: كل معالج يستقبل ``provider_id`` من
``ProviderCallback`` ويعمل مع مزوده (السجل مصدر الحقيقة — الصفوف المستقبلية
المعطلة حُذفت من القائمة الجذرية). مع مزود aluu وحده كل شاشة تعمل كما كانت
حرفياً (أسماء الأفعال aluu_* تاريخية وتخدم كل المزودين).

الصلاحيات: عرض اللوحة وأقسامها لـ ADMIN فأعلى (manage_products — عرض
الكتالوج والطلبات)، **المفاتيح لـ SUPER_ADMIN حصراً** (permission_service).
كل كتابة (هامش/استرجاع/إكمال/مزامنة/تدوير/إعادة تسعير) تدخل AuditLog
(سلسلة hash القائمة عبر db_manager.add_audit_log).

الأمان: لا سر خام يُعرض أبداً — مقنّع (_mask_key)؛ ولا سر يُطبع في السجلات.
"""
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from html import escape  # [PHASE_10.P3 / F2] تهريب قيم إدخال حر في إشعارات HTML
from sqlalchemy import func, select  # [PHASE_10.P3 / F2] استعلامات لغة الزبون/المنتج

from aiogram import Router, F, Bot
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from database.constants import OrderStatus
from database.models import Order, Product, User
from services.audit_service import audit_service
from services.permission_service import permission_service
from services.settings_service import settings_service
from utils.callback_factories import (
    AdminMenuCallback, ProviderCallback, ProviderWlCallback,
    SmsProviderCallback, SmmProviderCallback,
)
from utils.translations import get_text, get_user_language
from .admin_states import (
    ProviderKeysState,
    ProviderManualState,
    ProviderMarginState,
    ProviderWlNameState,
)

router = Router()
logger = logging.getLogger(__name__)

#: [NAV-CAT v3.0 / المرحلة 5 — 5.8/P-33] حجم صفحة قوائم لوحة المزود
#: المسطحة (أقسام الهوامش) — نمط 8/صفحة (كانت مقصوصة حرفياً عند 20).
PROVIDER_LIST_PAGE_SIZE = 8

#: عمود صفحة الطلبات المعلقة.
PENDING_PAGE_SIZE = 8

#: TTL حالة FSM للتدوير (دقيقتان) — لا يبقى السر معلقاً في الذاكرة.
KEY_ROTATION_TTL_SECONDS = 120

#: ثابت عتبة الرصيد (القيمة الحية من الإعدادات).
SETTINGS_KEY_LOW_BALANCE = "aluu_low_balance_threshold_usd"


# ═════════════════════════════════════════════════════════════════════════════
# مساعدات العرض
# ═════════════════════════════════════════════════════════════════════════════

def _mask_key(value: str | None) -> str:
    """تقنيع مفتاح للعرض: أول 4 وآخر 2 حرف فقط — بلا عرض أي سر خام."""
    if not value:
        return "—"
    text = str(value)
    if len(text) <= 6:
        return "••••••"
    return f"{text[:4]}••••{text[-2:]}"


def _pid_of(callback_data) -> str:
    """[MP5] معرف المزود من بيانات الكولباك — الافتراضي aluu (توافق
    الاستدعاء المباشر في الاختبارات؛ التوجيه الحقيقي يمرر الحقل دائماً)."""
    if callback_data is None:
        return "aluu"
    return str(getattr(callback_data, "provider_id", "aluu") or "aluu")


def _resolve_panel_provider(provider_id: str):
    """[MP5] حل مزود اللوحة من معرفه — السجل مصدر الحقيقة."""
    from services.providers import get_provider

    return get_provider(provider_id)


def _provider_display(provider_id: str) -> str:
    """[MP5] اسم عرض المزود للنصوص (غير المسجل يظهر بمعرفه الصريح؛
    getattr دفاعي لأن كعبّات الاختبار قد لا تحمل الاسم)."""
    provider = _resolve_panel_provider(provider_id)
    display = getattr(provider, "display_name", None) if provider else None
    return str(display) if display else provider_id


async def _aluu_status_line(provider_id: str = "aluu") -> str:
    """سطر حالة المزود: نشط/معطّل + إيقاف الإرسال الآلي إن وُجد.

    [PHASE_11/MP1→MP5] علم الإيقاف معمَّل بالمزود — اللوحة تمرر مزودها.
    """
    from services.provider_dispatch_service import is_auto_dispatch_paused

    paused = await is_auto_dispatch_paused(provider_id)
    return "paused" if paused else "active"


async def _providers_root_keyboard(lang: str) -> InlineKeyboardMarkup:
    """[MP5] قائمة المزودين من السجل (مصدر الحقيقة): صف لكل مزود مسجل باسم
    عرضه وحالته — الصفوف المستقبلية المعطلة حُذفت (أمر MP5).

    [PHASE_13 / عيب 1] صف SMSPool بنمط صف ALUU الحرفي (adm_prov_sms_row):
    اسم العرض + حالة القسم من إعداد sms_enabled (مفعّل/معطّل) — لا رصيد
    في الجذر (الرصيد داخل لوحة القسم نفسها، نمط adm_prov_aluu_row). الصف
    يفتح لوحة القسم (sms_admin_main) من سجل SMS المستقل — ليس سجل مزودي
    الألعاب (الخط الأحمر §2.3).
    """
    from services.providers import get_all_providers

    builder = InlineKeyboardBuilder()
    for pid, provider in get_all_providers().items():
        status = await _aluu_status_line(pid)
        status_key = ("adm_prov_status_paused" if status == "paused"
                      else "adm_prov_status_active")
        builder.row(InlineKeyboardButton(
            text=get_text("adm_prov_aluu_row", lang,
                          provider_name=provider.display_name,
                          status=get_text(status_key, lang)),
            callback_data=ProviderCallback(
                action="aluu_menu", provider_id=pid).pack()))

    # [PHASE_13 / عيب 1] صف SMSPool بنمط صف ALUU الحرفي: اسم العرض +
    # حالة القسم (لا رصيد في الجذر — الرصيد داخل لوحة القسم نفسها،
    # نمط adm_prov_aluu_row). سطر لكل مزود مسجل في سجل SMS المستقل
    # (modules.sms.services.provider_registry — الخط الأحمر §2.3:
    # لا يُضاف smspool إلى سجل مزودي الألعاب). كل الصفوف تفتح لوحة
    # القسم نفسها (sms_admin_main) — تعدد مزودي العرض مستقبلي.
    from modules.sms.services.provider_registry import (
        get_all_providers as _sms_providers,
    )
    try:
        _raw_enabled = await settings_service.get_setting("sms_enabled", "true")
        sms_enabled = str(_raw_enabled or "true").lower() != "false"
    except Exception as exc:
        logger.warning("providers root: sms_enabled read degraded: %s", exc)
        sms_enabled = True
    _sms_status = get_text(
        "adm_sms_status_enabled" if sms_enabled else "adm_sms_status_disabled",
        lang)
    for _pid, _prov in _sms_providers().items():
        builder.row(InlineKeyboardButton(
            text=get_text("adm_prov_sms_row", lang,
                          provider_name=getattr(_prov, "display_name", _pid),
                          status=_sms_status),
            # [NAV-CAT v3.0 / المرحلة 5 — 5.10/P-08] مصنعة الكولباك القائمة
            # بمعرف المزود (admin=1 → لوحة القسم الإدارية) بدل الكولباك
            # الحرفي المشترك "sms_admin_main".
            callback_data=SmsProviderCallback(
                provider_id=_pid, admin=1).pack()))

    # [PHASE_14 / §4-9] صف SMM بنمط صف SMSPool الحرفي بعد كتلة SMS:
    # اسم العرض + حالة القسم من إعداد smm_enabled (لا رصيد في الجذر —
    # الرصيد داخل لوحة القسم نفسها). الصف يفتح لوحة القسم (smm_admin_main)
    # من سجل SMM المستقل (modules.smm.services.provider_registry — الخط
    # الأحمر §2.3: لا يُضاف SMM إلى سجل مزودي الألعاب). قراءة degraded
    # بtry/except بنمط كتلة SMS القائمة.
    from modules.smm.services.provider_registry import (
        get_all_providers as _smm_providers,
    )
    try:
        _raw_smm_enabled = await settings_service.get_setting("smm_enabled", "true")
        smm_enabled = str(_raw_smm_enabled or "true").lower() != "false"
    except Exception as exc:
        logger.warning("providers root: smm_enabled read degraded: %s", exc)
        smm_enabled = True
    _smm_status = get_text(
        "adm_smm_status_enabled" if smm_enabled else "adm_smm_status_disabled",
        lang)
    for _smm_pid, _smm_prov in _smm_providers().items():
        builder.row(InlineKeyboardButton(
            text=get_text("adm_prov_smm_row", lang,
                          provider_name=getattr(_smm_prov, "display_name", _smm_pid),
                          status=_smm_status),
            # [NAV-CAT v3.0 / المرحلة 5 — 5.10/P-08] مصنعة الكولباك القائمة
            # بمعرف المزود (admin=1 → لوحة القسم الإدارية).
            callback_data=SmmProviderCallback(
                provider_id=_smm_pid, admin=1).pack()))
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=AdminMenuCallback(action="main").pack()))
    return builder.as_markup()


def _aluu_menu_keyboard(lang: str, user_role: str, paused: bool,
                        provider_id: str = "aluu") -> InlineKeyboardMarkup:
    """قائمة المزود الداخلية [MP5] — «المفاتيح» لـ SUPER_ADMIN حصراً
    (تُخفى عن ADMIN)؛ كل زر يحمل معرف المزود."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("adm_prov_status_balance_btn", lang),
        callback_data=ProviderCallback(
            action="aluu_status", provider_id=provider_id).pack()))
    if permission_service.is_super_admin(user_role):
        builder.row(InlineKeyboardButton(
            text=get_text("adm_prov_keys_btn", lang),
            callback_data=ProviderCallback(
                action="aluu_keys", provider_id=provider_id).pack()))
    builder.row(InlineKeyboardButton(
        text=get_text("adm_prov_margins_btn", lang),
        callback_data=ProviderCallback(
            action="aluu_margins", provider_id=provider_id).pack()))
    builder.row(InlineKeyboardButton(
        text=get_text("adm_prov_sync_btn", lang),
        callback_data=ProviderCallback(
            action="aluu_sync", provider_id=provider_id).pack()))
    builder.row(InlineKeyboardButton(
        text=get_text("adm_prov_pending_btn", lang),
        callback_data=ProviderCallback(
            action="aluu_pending", provider_id=provider_id).pack()))
    builder.row(InlineKeyboardButton(
        text=get_text("adm_prov_blocklist_btn", lang),
        callback_data=ProviderCallback(
            action="aluu_blocklist", provider_id=provider_id).pack()))
    # [NAV-CAT v3.0 / المرحلة 5 — 5.4/P-30] محرر اللائحة البيضاء — تفعيل/
    # إخفاء الألعاب المُزامنة + الاسم العربي من اللوحة (بلا لمس DB).
    builder.row(InlineKeyboardButton(
        text=get_text("adm_prov_wl_btn", lang),
        callback_data=ProviderWlCallback(
            action="view", provider_id=provider_id).pack()))
    if paused:
        builder.row(InlineKeyboardButton(
            text=get_text("adm_prov_resume_btn", lang),
            callback_data=ProviderCallback(
                action="aluu_resume_dispatch", provider_id=provider_id).pack()))
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=ProviderCallback(action="root").pack()))
    return builder.as_markup()


# ═════════════════════════════════════════════════════════════════════════════
# القائمة الجذرية للوحة
# ═════════════════════════════════════════════════════════════════════════════

@router.callback_query(AdminMenuCallback.filter(F.action == "providers"))
async def providers_root_menu(callback: CallbackQuery, user: User, **kwargs):
    if not permission_service.has_permission(user.role, "manage_products"):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)), show_alert=True)
    lang = get_user_language(user)
    await callback.message.edit_text(
        get_text("adm_prov_root_title", lang),
        reply_markup=await _providers_root_keyboard(lang),
        parse_mode="HTML")
    await callback.answer()


@router.callback_query(ProviderCallback.filter(F.action == "root"))
async def back_to_providers_root(callback: CallbackQuery, user: User, state: FSMContext):
    await state.clear()
    await providers_root_menu(callback, user)


@router.callback_query(ProviderCallback.filter(F.action == "aluu_menu"))
async def aluu_menu(callback: CallbackQuery, user: User, state: FSMContext,
                   callback_data: ProviderCallback | None = None):
    """[MP5] قائمة مزود بعينه — الحالة والعنوان ولوحة الأزرار بمزوده."""
    if not permission_service.has_permission(user.role, "manage_products"):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)), show_alert=True)
    await state.clear()
    lang = get_user_language(user)
    pid = _pid_of(callback_data)
    if _resolve_panel_provider(pid) is None:
        return await callback.answer(
            get_text("adm_prov_unknown_provider", lang), show_alert=True)
    paused = await _aluu_status_line(pid) == "paused"
    status_key = "adm_prov_status_paused" if paused else "adm_prov_status_active"
    await callback.message.edit_text(
        get_text("adm_prov_aluu_menu_title", lang,
                 provider_name=_provider_display(pid),
                 status=get_text(status_key, lang)),
        reply_markup=_aluu_menu_keyboard(lang, user.role, paused, pid),
        parse_mode="HTML")
    await callback.answer()


@router.callback_query(ProviderCallback.filter(F.action == "aluu_resume_dispatch"))
async def aluu_resume_dispatch(callback: CallbackQuery, user: User,
                               state: FSMContext,
                               callback_data: ProviderCallback | None = None):
    """رفع إيقاف الإرسال الآلي (401/403 سابقاً) لمزود الزر — عقد
    resume_auto_dispatch (§4.7)."""
    if not permission_service.has_permission(user.role, "manage_products"):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)), show_alert=True)
    from services.provider_dispatch_service import resume_auto_dispatch
    # [PHASE_10 / 1-2] محو كاش صحة المزود أيضاً حتى تستأنف بوابة الشراء
    # المبيعات فور الرفع بدل انتظار انقضاء نافذة الـ 60 ثانية.
    from services.provider_health import invalidate_provider_health

    lang = get_user_language(user)
    pid = _pid_of(callback_data)
    if _resolve_panel_provider(pid) is None:
        return await callback.answer(
            get_text("adm_prov_unknown_provider", lang), show_alert=True)
    await resume_auto_dispatch(pid)
    await invalidate_provider_health(pid)
    await audit_service.log_action(
        user.telegram_id, "PROVIDER_RESUME_DISPATCH",
        f"رفع إيقاف الإرسال الآلي لمزود {pid} (علم Redis dispatch_paused:{pid})")
    await state.clear()
    paused = await _aluu_status_line(pid) == "paused"
    await callback.message.edit_text(
        get_text("adm_prov_aluu_menu_title", lang,
                 provider_name=_provider_display(pid),
                 status=get_text("adm_prov_status_active", lang)),
        reply_markup=_aluu_menu_keyboard(lang, user.role, paused, pid),
        parse_mode="HTML")
    await callback.answer(get_text("adm_prov_resumed", lang), show_alert=True)


# ═════════════════════════════════════════════════════════════════════════════
# 📊 الحالة والرصيد
# ═════════════════════════════════════════════════════════════════════════════

@router.callback_query(ProviderCallback.filter(F.action == "aluu_status"))
async def aluu_status_view(callback: CallbackQuery, user: User,
                          callback_data: ProviderCallback | None = None):
    """[MP5] الحالة والرصيد لمزود الزر — عتبته وحصته وكاشه الخاصان به."""
    if not permission_service.has_permission(user.role, "manage_products"):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)), show_alert=True)
    lang = get_user_language(user)
    pid = _pid_of(callback_data)
    if _resolve_panel_provider(pid) is None:
        return await callback.answer(
            get_text("adm_prov_unknown_provider", lang), show_alert=True)
    await callback.answer(get_text("adm_prov_checking", lang))

    balance_text = get_text("adm_prov_balance_unavailable", lang)
    balance = None
    try:
        provider = _resolve_panel_provider(pid)
        if provider is not None:
            balance = await provider.get_balance()
            balance_text = f"{balance.normalize():.2f}$"
    except Exception as exc:
        logger.error("[PROVIDER-PANEL] فشل جلب رصيد %s: %s", pid, exc)
        balance_text = get_text("adm_prov_balance_unavailable", lang)

    # حصة فحص الأسماء من كاش Redis (§4.12) — بلا نداء GET /api/check.
    quota_text = get_text("adm_prov_quota_unknown", lang)
    try:
        from services.provider_namecheck import get_quota_remaining

        quota = await get_quota_remaining(provider_id=pid)
        if quota is not None:
            quota_text = str(quota)
    except Exception as exc:
        logger.warning("[PROVIDER-PANEL] تعذّرت قراءة حصة فحص أسماء %s: %s",
                       pid, exc)

    # [MP3] عتبة كل مزود بمفتاحه (قالب ADR-0022 — قيمة aluu مطابقة للقديم).
    from scheduler.aluu_jobs import low_balance_settings_key

    threshold_raw = await settings_service.get_setting(
        low_balance_settings_key(pid), "5")
    paused = await _aluu_status_line(pid) == "paused"
    status_key = "adm_prov_status_paused" if paused else "adm_prov_status_active"

    low = balance is not None and balance < Decimal(str(threshold_raw or "5"))
    balance_line = balance_text + (
        get_text("adm_prov_balance_low_suffix", lang) if low else "")

    await callback.message.edit_text(
        get_text(
            "adm_prov_status_view", lang,
            provider_name=_provider_display(pid),
            status=get_text(status_key, lang),
            balance=balance_line,
            quota=quota_text,
            threshold=str(threshold_raw or "5"),
        ),
        reply_markup=_back_to_aluu_menu(lang, user.role, paused, pid),
        parse_mode="HTML")


def _back_to_aluu_menu(lang: str, user_role: str, paused: bool,
                       provider_id: str = "aluu") -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=ProviderCallback(
            action="aluu_menu", provider_id=provider_id).pack()))
    return builder.as_markup()


# ═════════════════════════════════════════════════════════════════════════════
# 🔑 مفاتيح API — SUPER_ADMIN حصراً — تدوير بخطوتين + تحقق قبل الحفظ
# ═════════════════════════════════════════════════════════════════════════════

def _keys_keyboard(lang: str, provider_id: str = "aluu") -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("adm_prov_keys_rotate_btn", lang),
        callback_data=ProviderCallback(
            action="aluu_keys_rotate", provider_id=provider_id).pack()))
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=ProviderCallback(
            action="aluu_menu", provider_id=provider_id).pack()))
    return builder.as_markup()


async def _current_keys_masked(provider_id: str = "aluu") -> tuple[str, str]:
    """[MP5] مفتاحا مزود بعينه مقنّعَين للعرض — DB ثم env، بلا عرض أي سر خام.

    مفاتيح KV بقالب ADR-0022 (``{pid}_api_key``/``{pid}_secret_key`` — قيم
    aluu مطابقة حرفياً للمفاتيح القائمة)؛ الاحتياط env لمزود aluu حصراً
    (متغيراته القائمة — لا متغير env جديد).
    """
    api_enc = await settings_service.get_setting(f"{provider_id}_api_key")
    secret_enc = await settings_service.get_setting(f"{provider_id}_secret_key")

    import os

    def _resolve(encrypted, env_name):
        if encrypted is not None and str(encrypted).strip():
            try:
                from utils.security import decrypt_value

                value = decrypt_value(str(encrypted))
                if value:
                    return value
            except Exception:
                return None  # قيمة تالفة — لا نعرض شيئاً منها
        return os.getenv(env_name, "").strip() or None

    # [MP5] env fallback لمزود aluu فقط (متغيراته القائمة حرفياً)؛ غيره
    # يُدار من اللوحة/DB حصراً (عرف ADR-0022 للقراءة الخلفية).
    api = _resolve(api_enc, "ALU_API_KEY" if provider_id == "aluu" else "")
    secret = _resolve(secret_enc, "ALU_SECRET_KEY" if provider_id == "aluu" else "")
    return _mask_key(api), _mask_key(secret)


@router.callback_query(ProviderCallback.filter(F.action == "aluu_keys"))
async def aluu_keys_view(callback: CallbackQuery, user: User,
                         callback_data: ProviderCallback | None = None,
                         state: FSMContext = None):
    """عرض المفاتيح مقنّعة + زر التدوير — SUPER_ADMIN حصراً (حرس مزدوج).

    [NAV-CAT v3.0 / المرحلة 5 — 5.12-ب/P-66] وجهة زر الإلغاء في تدوير
    المفاتيح تمسح الحالة قبل العرض — كان أي نص ≥ 8 أحرف بعد «الإلغاء»
    يُعامل مفتاح API جديداً فيبتلع سرّ الأدمن التالي.
    [V3-N2 FIX 2026-12] المسح صار **قبل** فحص SUPER_ADMIN: الرفض كان
    يعود بلا مسح فتبقى الحالة النشطة (مثل انتظار هامش/إثبات) تبتلع
    رسائل الأدمن اللاحقة — نفس نمط P-66 الذي وُلدت الحالة لعلاجه.
    """
    # [V3-N2] المسح أولاً — إلغاء الأدمن لا يجوز أن يترك حالة حية مهما
    # كانت رتبة الضاغط أو نتيجة فحص الوجهة (fail-safe للحالة).
    if state is not None:
        from utils.state_hygiene import admin_cancel_clear
        await admin_cancel_clear(state)
    if not permission_service.is_super_admin(user.role):
        return await callback.answer(
            get_text("adm_prov_keys_denied", get_user_language(user)), show_alert=True)
    lang = get_user_language(user)
    pid = _pid_of(callback_data)
    if _resolve_panel_provider(pid) is None:
        return await callback.answer(
            get_text("adm_prov_unknown_provider", lang), show_alert=True)
    api_masked, secret_masked = await _current_keys_masked(pid)
    source = get_text("adm_prov_keys_source", lang)
    await callback.message.edit_text(
        get_text("adm_prov_keys_view", lang,
                 provider_name=_provider_display(pid),
                 api_key=api_masked, secret_key=secret_masked, source=source),
        reply_markup=_keys_keyboard(lang, pid),
        parse_mode="HTML")
    await callback.answer()


def _cancel_keyboard(lang: str, provider_id: str = "aluu",
                     action: str = "aluu_keys",
                     page: int | None = None) -> InlineKeyboardMarkup:
    """[V3-N2 FIX 2026-12 / تقرير التدقيق 02 §5-N2] لوحة إلغاء موحدة
    بوجهة قابلة للتمرير حسب السياق — كانت تحشو action="aluu_keys" دائماً
    فكان زر [إلغاء] في مسارات الهوامش/قسم هامش/إثبات معلق يعِد بالعودة
    لشاشة الهوامش أو قائمة المعلقين ثم يقود لشاشة المفاتيح (SUPER_ADMIN
    حصراً) — أدمن/أوبراتور يرى «غير مصرح» وتبقى حالته النشطة تبتلع
    رسائله اللاحقة (نمط P-66 نفسه). الآن كل موضع استدعاء يمرر وجهته
    الصحيحة، والوجهات جميعها تمسح الحالة قبل فحص الصلاحية."""
    builder = InlineKeyboardBuilder()
    kwargs = {"action": action, "provider_id": provider_id}
    if page is not None:
        kwargs["page"] = page
    builder.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data=ProviderCallback(**kwargs).pack()))
    return builder.as_markup()


@router.callback_query(ProviderCallback.filter(F.action == "aluu_keys_rotate"))
async def aluu_keys_rotate_start(callback: CallbackQuery, user: User,
                                 state: FSMContext,
                                 callback_data: ProviderCallback | None = None):
    """الخطوة 1: إدخال مفتاح API الجديد — SUPER_ADMIN حصراً.

    حالة FSM قصيرة العمر (تُمسح فور استقبال السر أو الإلغاء) — لا يبقى
    السر في الذاكرة بعد هذه النقطة أبداً (اختبارنا يثبت المسح).
    [MP5] الحالة تحمل معرف المزود المستهدف حتى نهاية الخطوتين.
    """
    if not permission_service.is_super_admin(user.role):
        return await callback.answer(
            get_text("adm_prov_keys_denied", get_user_language(user)), show_alert=True)
    lang = get_user_language(user)
    pid = _pid_of(callback_data)
    if _resolve_panel_provider(pid) is None:
        return await callback.answer(
            get_text("adm_prov_unknown_provider", lang), show_alert=True)
    await state.set_state(ProviderKeysState.waiting_for_api_key)
    await state.set_data({"provider_id": pid})
    await callback.message.answer(
        get_text("adm_prov_keys_prompt_api", lang,
                 provider_name=_provider_display(pid)),
        reply_markup=_cancel_keyboard(lang, pid),
        parse_mode="HTML")
    await callback.answer()


@router.message(StateFilter(ProviderKeysState.waiting_for_api_key))
async def aluu_keys_receive_api(message: Message, state: FSMContext, user: User):
    if not permission_service.is_super_admin(user.role):
        await state.clear()
        return await message.answer(get_text("adm_prov_keys_denied", get_user_language(user)))
    lang = get_user_language(user)
    raw = (message.text or "").strip()
    if not raw or len(raw) < 8:
        return await message.answer(get_text("adm_prov_keys_invalid", lang))
    await state.update_data(new_api_key=raw)
    await state.set_state(ProviderKeysState.waiting_for_secret_key)
    # [MP5] معرف المزود محفوظ في الحالة (rotate_start وضعه).
    # [NAV-CAT v3.0 / المرحلة 5 — 5.6/P-32] خطوة السر كانت بلا لوحة إلغاء
    # — الآن إلغاء inline عبر التذييل الموحّد (get_nav_footer).
    _api_data = await state.get_data()
    _api_pid = str(_api_data.get("provider_id") or "aluu")
    await message.answer(
        get_text("adm_prov_keys_prompt_secret", lang),
        reply_markup=_cancel_keyboard(lang, _api_pid))


@router.message(StateFilter(ProviderKeysState.waiting_for_secret_key))
async def aluu_keys_receive_secret_and_verify(message: Message, state: FSMContext, user: User):
    """الخطوة 2: السر ← تحقق الزوج بعميل مؤقت (GET /balance) قبل أي حفظ.

    لا يُكتب شيء في settings إلا بعد نجاح التحقق — زوج غير صالح يعني صفر
    كتابة (معايير قبول T10). العرض لا يكرر السر أبداً.

    [MP5] التدوير بمزود الزر: عميل التحقق يُبنى من **صنف مزوده** (الحقن
    موجود في المنشئ — عقد الجزء 1) والمفاتيح تُكتب بقالب ADR-0022
    (``{pid}_api_key``/``{pid}_secret_key`` — قيم aluu مطابقة حرفياً
    للثوابت القائمة). معرف المزود محفوظ في الحالة (الافتراضي aluu —
    توافق الحالات القديمة).
    """
    if not permission_service.is_super_admin(user.role):
        await state.clear()
        return await message.answer(get_text("adm_prov_keys_denied", get_user_language(user)))
    lang = get_user_language(user)
    raw = (message.text or "").strip()
    if not raw or len(raw) < 8:
        return await message.answer(get_text("adm_prov_keys_invalid", lang))

    data = await state.get_data()
    new_api_key = str(data.get("new_api_key") or "")
    pid = str(data.get("provider_id") or "aluu")
    await state.clear()  # لا يبقى السر في الذاكرة بعد هذه النقطة أبداً

    live = _resolve_panel_provider(pid)
    if live is None:
        return await message.answer(
            get_text("adm_prov_unknown_provider", lang))

    # ── تحقق الزوج بعميل مؤقت — لا كتابة قبل النجاح ──────────────────────
    # [MP5] عبر صنف مزوده نفسه (الحقن في المنشئ موجود) — AluuProvider
    # بالضبط كما كان؛ صنف لا يقبل الحقن = فشل تحقق نظيف (لا كتابة).
    try:
        probe = type(live)(api_key=new_api_key, secret_key=raw)
    except TypeError as exc:
        logger.error("[PROVIDER-PANEL] صنف %s لا يقبل حقن الزوج: %s", pid, exc)
        return await message.answer(get_text("adm_prov_keys_verify_failed", lang))
    # [P3-V2 / AD-7 / AD-09-10 / فخ V2-16] probe.aclose() كان يتسرب عند فشل
    # تحقق الزوج (الاستثناء يقفز قبل aclose) — try/finally حول أي عميل مؤقت.
    try:
        await probe.get_balance()
    except Exception as exc:
        logger.error("[PROVIDER-PANEL] زوج مفاتيح %s الجديد فشل التحقق: %s",
                     pid, exc)
        return await message.answer(get_text("adm_prov_keys_verify_failed", lang))
    finally:
        try:
            await probe.aclose()
        except Exception:
            pass

    # ── الكتابة المشفرة (Fernet) بعد التحقق + reload ─────────────────────
    from utils.security import encrypt_value

    try:
        ok1 = await settings_service.set_setting(
            f"{pid}_api_key", encrypt_value(new_api_key),
            admin_id=user.telegram_id)
        ok2 = await settings_service.set_setting(
            f"{pid}_secret_key", encrypt_value(raw),
            admin_id=user.telegram_id)
        if not (ok1 and ok2):
            return await message.answer(get_text("adm_prov_keys_save_failed", lang))
    except Exception as exc:
        logger.error("[PROVIDER-PANEL] فشل حفظ مفاتيح %s المشفرة: %s", pid, exc)
        return await message.answer(get_text("adm_prov_keys_save_failed", lang))

    # reload_credentials على المثيل الحي (§4 من الجزء 1 — عقد reload).
    # [PHASE_10 / 1-2] + محو كاش صحة المزود: تدوير المفاتيح يعني أن أي
    # «غير صحي» مخزّن من المفاتيح القديمة (نافذة 60 ث) يجب أن يسقط فوراً.
    try:
        from services.provider_health import invalidate_provider_health

        await live.reload_credentials()
        await invalidate_provider_health(pid)
    except Exception as exc:  # pragma: no cover — إعادة المحاولة عند الطلب التالي
        logger.warning("provider refresh failed for %s (exception type: %s)",
                       pid, type(exc).__name__)

    await audit_service.log_action(
        user.telegram_id, "PROVIDER_KEYS_ROTATED",
        f"تدوير مفاتيح مزود {pid} (تدوير بخطوتين مع تحقق GET /balance قبل "
        "الحفظ) — القيم مشفرة Fernet، لا تُعرض")
    # [NAV-CAT v3.0 / المرحلة 5 — 5.17/P-73] رسالة الإتمام بلوحة رجوع
    # لشاشة المفاتيح (كانت بلا أزرار).
    await message.answer(get_text("adm_prov_keys_rotated", lang),
                         reply_markup=_keys_keyboard(lang, pid))


# ═════════════════════════════════════════════════════════════════════════════
# 💰 الهوامش — العام + أقسام المزود
# ═════════════════════════════════════════════════════════════════════════════

async def _default_margin_percent(provider_id: str = "aluu") -> Decimal:
    """[MP5] الهامش العام الافتراضي لمزود بعينه — مفتاح KV بقالب ADR-0022
    (قيمة aluu مطابقة حرفياً للمفتاح القائم عبر عقد MP2
    ``default_margin_settings_key``)."""
    from services.provider_catalog_service import default_margin_settings_key

    raw = await settings_service.get_setting(
        default_margin_settings_key(provider_id), "10")
    try:
        return Decimal(str(raw))
    except (InvalidOperation, ValueError, TypeError):
        return Decimal("10")


def _margins_keyboard(lang: str, provider_id: str = "aluu") -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("adm_prov_margin_edit_default_btn", lang),
        callback_data=ProviderCallback(
            action="aluu_margin_default", provider_id=provider_id).pack()))
    builder.row(InlineKeyboardButton(
        text=get_text("adm_prov_margin_categories_btn", lang),
        callback_data=ProviderCallback(
            action="aluu_margin_categories", provider_id=provider_id).pack()))
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=ProviderCallback(
            action="aluu_menu", provider_id=provider_id).pack()))
    return builder.as_markup()


@router.callback_query(ProviderCallback.filter(F.action == "aluu_margins"))
async def aluu_margins_view(callback: CallbackQuery, user: User,
                            callback_data: ProviderCallback | None = None,
                            state: FSMContext | None = None):
    """شاشة الهوامش (الجذر).

    [V3-N5 FIX 2026-12 / تقرير التدقيق 02 §5-N5] اجتياح 5.12 (P-66) غطى
    جذور اللوحات فقط — هذه الشاشة الفرعية لم تكن تستقبل state أصلاً،
    فأدمن داخل ``waiting_for_category`` يفتحها ثم يكتب رقماً عادياً كان
    يُطبَّق هامشاً صامتاً لقسم (سيناريو P-66 بالحرف). الآن تستقبل الحالة
    وتمسحها **قبل** فحص الصلاحية (نمط V3-N2: الإلغاء/التنقل لا يترك
    حالة حية مهما كانت رتبة الضاغط)."""
    # [V3-N5] مسح الحالة أولاً — نفس عرف aluu_keys_view بعد V3-N2.
    if state is not None:
        from utils.state_hygiene import admin_cancel_clear
        await admin_cancel_clear(state)
    if not permission_service.has_permission(user.role, "manage_products"):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)), show_alert=True)
    lang = get_user_language(user)
    pid = _pid_of(callback_data)
    if _resolve_panel_provider(pid) is None:
        return await callback.answer(
            get_text("adm_prov_unknown_provider", lang), show_alert=True)
    default_margin = await _default_margin_percent(pid)
    await callback.message.edit_text(
        get_text("adm_prov_margins_view", lang,
                 provider_name=_provider_display(pid),
                 default=str(default_margin.normalize())),
        reply_markup=_margins_keyboard(lang, pid),
        parse_mode="HTML")
    await callback.answer()


@router.callback_query(ProviderCallback.filter(F.action == "aluu_margin_default"))
async def aluu_margin_default_prompt(callback: CallbackQuery, user: User,
                                     state: FSMContext,
                                     callback_data: ProviderCallback | None = None):
    if not permission_service.has_permission(user.role, "manage_products"):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)), show_alert=True)
    lang = get_user_language(user)
    pid = _pid_of(callback_data)
    if _resolve_panel_provider(pid) is None:
        return await callback.answer(
            get_text("adm_prov_unknown_provider", lang), show_alert=True)
    current = await _default_margin_percent(pid)
    await state.set_state(ProviderMarginState.waiting_for_default)
    # [MP5] معرف المزود في الحالة — الكتابة تخصص مفتاح مزوده.
    await state.update_data(provider_id=pid)
    # [NAV-CAT v3.0 / المرحلة 5 — 5.6/P-32] إلغاء inline عبر التذييل الموحد
    # + رجوع لشاشة الهوامش.
    # [V3-N2 FIX 2026-12] الوجهة الفعلية لشاشة الهوامش (كانت aluu_keys
    # فكان الإلغاء يكسر المسار لأي رتبة أدنى من SUPER_ADMIN).
    await callback.message.answer(
        get_text("adm_prov_margin_default_prompt", lang,
                 provider_name=_provider_display(pid),
                 current=str(current.normalize())),
        reply_markup=_cancel_keyboard(lang, pid, action="aluu_margins"),
        parse_mode="HTML")
    await callback.answer()


@router.message(StateFilter(ProviderMarginState.waiting_for_default))
async def aluu_margin_default_set(message: Message, state: FSMContext, user: User):
    """تعديل الهامش العام (FSM، تحقق 0–100، AuditLog) — Decimal حصراً.

    [MP5] يكتب مفتاح مزود الحالة (الافتراضي aluu — توافق الحالات القديمة).
    """
    from services.provider_catalog_service import default_margin_settings_key

    if not permission_service.has_permission(user.role, "manage_products"):
        await state.clear()
        return await message.answer(get_text("err_no_permission", get_user_language(user)))
    lang = get_user_language(user)
    data = await state.get_data()
    pid = str(data.get("provider_id") or "aluu")
    raw = (message.text or "").strip()
    try:
        margin = Decimal(raw)
    except (InvalidOperation, ValueError, TypeError):
        await state.clear()
        return await message.answer(get_text("adm_prov_margin_invalid", lang))
    if margin < 0 or margin > 100:
        await state.clear()
        return await message.answer(get_text("adm_prov_margin_invalid", lang))
    quantized = margin.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    ok = await settings_service.set_setting(
        default_margin_settings_key(pid), str(quantized),
        admin_id=user.telegram_id)
    await state.clear()
    if not ok:
        return await message.answer(get_text("adm_prov_margin_save_failed", lang))
    await audit_service.log_action(
        user.telegram_id, "PROVIDER_DEFAULT_MARGIN_UPDATED",
        f"الهامش العام الافتراضي لمزود {pid} صار {quantized}% "
        "(يُطبَّق عند المزامنة/إعادة التسعير القادمة)")
    # [NAV-CAT v3.0 / المرحلة 5 — 5.17/P-73] رسالة الإتمام بلوحة رجوع
    # لشاشة الهوامش (كانت بلا أزرار).
    await message.answer(
        get_text("adm_prov_margin_updated", lang,
                 margin=str(quantized.normalize())),
        reply_markup=_margins_keyboard(lang, pid))


async def _provider_managed_categories(provider_id: str = "aluu") -> list:
    """[MP5] أقسام مزود بعينه المُدارة (الأقسام الأبوين + أقسام الألعاب
    تحتها) — بنطاق ``Category.provider_code`` (ترحيل 0009: جذور كل مزود
    وأقسامه تخصه؛ مطابقة aluu تعيد نفس النتيجة القائمة)."""
    from sqlalchemy import select

    from database.manager import db_manager
    from database.models import Category

    async with db_manager.get_session() as session:
        roots = (await session.execute(
            select(Category).where(
                Category.provider_code == provider_id,
                Category.is_provider_managed.is_(True),
                Category.parent_id.is_(None),
            ))).scalars().all()
        root_ids = [r.id for r in roots]
        if not root_ids:
            return []
        children = (await session.execute(
            select(Category).where(
                Category.parent_id.in_(root_ids),
                Category.provider_code == provider_id,
                Category.is_provider_managed.is_(True),
            ).order_by(Category.parent_id, Category.name)
        )).scalars().all()
        # الأبناء يرثون اسم الأب للعرض (قسم المجموعة في القائمة).
        root_names = {r.id: r.name for r in roots}
        return [
            (cat, root_names.get(cat.parent_id, ""))
            for cat in children
        ]


@router.callback_query(ProviderCallback.filter(F.action == "aluu_margin_categories"))
async def aluu_margin_categories_view(callback: CallbackQuery, user: User,
                                      callback_data: ProviderCallback | None = None,
                                      state: FSMContext | None = None):
    """قائمة أقسام الهوامش المُدارة.

    [V3-N5 FIX 2026-12 / تقرير التدقيق 02 §5-N5] لم تكن تستقبل state —
    انظر aluu_margins_view أعلاه (نفس سيناريو P-66 الصامت)."""
    # [V3-N5] مسح الحالة أولاً — نفس عرف aluu_keys_view بعد V3-N2.
    if state is not None:
        from utils.state_hygiene import admin_cancel_clear
        await admin_cancel_clear(state)
    if not permission_service.has_permission(user.role, "manage_products"):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)), show_alert=True)
    lang = get_user_language(user)
    pid = _pid_of(callback_data)
    if _resolve_panel_provider(pid) is None:
        return await callback.answer(
            get_text("adm_prov_unknown_provider", lang), show_alert=True)
    pairs = await _provider_managed_categories(pid)
    # [NAV-CAT v3.0 / المرحلة 5 — 5.8/P-33] ترقيم أقسام الهوامش 8/صفحة
    # (كانت الأزرار مقصوصة حرفياً عند 20 — أقسام أقدم غير قابلة للوصول).
    page = max(0, int(getattr(callback_data, "page", 0) or 0))
    total = len(pairs)
    pages = max(1, -(-total // PROVIDER_LIST_PAGE_SIZE))
    page = min(max(0, page), pages - 1)
    page_slice = pairs[
        page * PROVIDER_LIST_PAGE_SIZE:(page + 1) * PROVIDER_LIST_PAGE_SIZE]
    lines = []
    for cat, group in page_slice:
        margin_text = (
            f"{Decimal(cat.margin_percent).normalize()}%"
            if cat.margin_percent is not None
            else get_text("adm_prov_margin_inherited", lang))
        lines.append(get_text(
            "adm_prov_margin_category_row", lang,
            name=cat.name, group=group, margin=margin_text))
    body = "\n".join(lines) if lines else get_text("adm_prov_margin_no_categories", lang)
    # أزرار تعديل هامش كل قسم في الصفحة.
    builder = InlineKeyboardBuilder()
    for cat, _group in page_slice:
        builder.row(InlineKeyboardButton(
            text=cat.name,
            callback_data=ProviderCallback(
                action="aluu_margin_cat_page", category_id=cat.id,
                provider_id=pid).pack()))
    if pages > 1:
        nav_row = []
        if page > 0:
            nav_row.append(InlineKeyboardButton(
                text=get_text("btn_prev", lang),
                callback_data=ProviderCallback(
                    action="aluu_margin_categories", page=page - 1,
                    provider_id=pid).pack()))
        nav_row.append(InlineKeyboardButton(
            text=get_text("adm_cats_page_info", lang,
                          page=page + 1, pages=pages),
            callback_data=ProviderCallback(
                action="aluu_margin_categories", page=page,
                provider_id=pid).pack()))
        if page + 1 < pages:
            nav_row.append(InlineKeyboardButton(
                text=get_text("btn_next", lang),
                callback_data=ProviderCallback(
                    action="aluu_margin_categories", page=page + 1,
                    provider_id=pid).pack()))
        builder.row(*nav_row)
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=ProviderCallback(
            action="aluu_margins", provider_id=pid).pack()))
    await callback.message.edit_text(
        get_text("adm_prov_margin_categories_view", lang, rows=body),
        reply_markup=builder.as_markup(),
        parse_mode="HTML")
    await callback.answer()


# ── تعديل هامش قسم مفرد (نفس عقد الجزء 2: update_category_margin) ─────────

def _category_margin_keyboard(category_id: int, lang: str,
                              provider_id: str = "aluu") -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("adm_prov_margin_edit_btn", lang),
        callback_data=ProviderCallback(
            action="aluu_margin_cat_edit", category_id=category_id,
            provider_id=provider_id).pack()))
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=ProviderCallback(
            action="aluu_margin_categories", provider_id=provider_id).pack()))
    return builder.as_markup()


@router.callback_query(ProviderCallback.filter(F.action == "aluu_margin_cat_page"))
async def aluu_margin_category_page(callback: CallbackQuery, user: User,
                                    callback_data: ProviderCallback):
    if not permission_service.has_permission(user.role, "manage_products"):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)), show_alert=True)
    lang = get_user_language(user)
    category_id = int(callback_data.category_id or 0)
    pid = _pid_of(callback_data)
    pairs = await _provider_managed_categories(pid)
    target = next(((cat, group) for cat, group in pairs if cat.id == category_id), None)
    if target is None:
        return await callback.answer(
            get_text("adm_prov_margin_cat_not_found", lang), show_alert=True)
    cat, group = target
    margin_text = (
        f"{Decimal(cat.margin_percent).normalize()}%"
        if cat.margin_percent is not None
        else get_text("adm_prov_margin_inherited", lang))
    await callback.message.edit_text(
        get_text("adm_prov_margin_category_view", lang,
                 name=cat.name, group=group, margin=margin_text),
        reply_markup=_category_margin_keyboard(cat.id, lang, pid),
        parse_mode="HTML")
    await callback.answer()


@router.callback_query(ProviderCallback.filter(F.action == "aluu_margin_cat_edit"))
async def aluu_margin_category_edit_start(
        callback: CallbackQuery, user: User, state: FSMContext,
        callback_data: ProviderCallback):
    if not permission_service.has_permission(user.role, "manage_products"):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)), show_alert=True)
    lang = get_user_language(user)
    await state.set_state(ProviderMarginState.waiting_for_category)
    await state.update_data(category_id=int(callback_data.category_id or 0))
    # [NAV-CAT v3.0 / المرحلة 5 — 5.6/P-32] إلغاء inline عبر التذييل الموحد.
    # [V3-N2 FIX 2026-12] الوجهة الفعلية لقائمة أقسام الهوامش (كانت
    # aluu_keys فكان الإلغاء يكسر المسار لأي رتبة أدنى من SUPER_ADMIN).
    await callback.message.answer(
        get_text("adm_prov_margin_category_prompt", lang),
        reply_markup=_cancel_keyboard(
            lang, _pid_of(callback_data),
            action="aluu_margin_categories"))
    await callback.answer()


@router.message(StateFilter(ProviderMarginState.waiting_for_category))
async def aluu_margin_category_set(message: Message, state: FSMContext, user: User):
    """تعديل هامش قسم مُدار — نفس دالة الجزء 2 (update_category_margin) حرفياً."""
    from services.catalog_service import catalog_service

    if not permission_service.has_permission(user.role, "manage_products"):
        await state.clear()
        return await message.answer(get_text("err_no_permission", get_user_language(user)))
    lang = get_user_language(user)
    data = await state.get_data()
    category_id = int(data.get("category_id") or 0)
    await state.clear()
    raw = (message.text or "").strip()
    if raw.lower() in ("/skip", "skip"):
        margin = None  # وراثة الأب ثم العام
    else:
        try:
            margin = Decimal(raw)
        except (InvalidOperation, ValueError, TypeError):
            return await message.answer(get_text("adm_prov_margin_invalid", lang))
        if margin < 0 or margin > 100:
            return await message.answer(get_text("adm_prov_margin_invalid", lang))
    success, msg = await catalog_service.update_category_margin(
        category_id, admin_id=user.telegram_id, margin_percent=margin)
    if success:
        # [NAV-CAT v3.0 / المرحلة 5 — 5.17/P-73] رسالة الإتمام بلوحة رجوع
        # لقائمة أقسام الهوامش (كانت بلا أزرار).
        _back_kb = InlineKeyboardBuilder().row(InlineKeyboardButton(
            text=get_text("btn_back", lang),
            callback_data=ProviderCallback(
                action="aluu_margin_categories",
                provider_id=str(data.get("provider_id", "aluu"))).pack()
        )).as_markup()
        await message.answer(
            get_text("adm_prov_margin_updated", lang,
                     margin=str(margin) if margin is not None
                     else get_text("adm_prov_margin_inherited", lang)),
            reply_markup=_back_kb)
    else:
        await message.answer(get_text("adm_prov_margin_save_failed", lang))


# ═════════════════════════════════════════════════════════════════════════════
# 🔄 مزامنة الكتالوج + إعادة التسعير الجماعية
# ═════════════════════════════════════════════════════════════════════════════

async def _last_sync_text(lang: str, provider_id: str = "aluu") -> str:
    """[MP5] ملخص آخر مزامنة لمزود بعينه (قالب ADR-0022 — قيمة aluu
    مطابقة حرفياً للمفتاح القائم)."""
    raw = await settings_service.get_setting(f"{provider_id}_last_sync_summary")
    if not raw:
        return get_text("adm_prov_sync_never", lang)
    return str(raw)


def _sync_keyboard(lang: str, provider_id: str = "aluu") -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("adm_prov_sync_now_btn", lang),
        callback_data=ProviderCallback(
            action="aluu_sync_now", provider_id=provider_id).pack()))
    builder.row(InlineKeyboardButton(
        text=get_text("adm_prov_reprice_btn", lang),
        callback_data=ProviderCallback(
            action="aluu_reprice_confirm", provider_id=provider_id).pack()))
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=ProviderCallback(
            action="aluu_menu", provider_id=provider_id).pack()))
    return builder.as_markup()


@router.callback_query(ProviderCallback.filter(F.action == "aluu_sync"))
async def aluu_sync_view(callback: CallbackQuery, user: User,
                         callback_data: ProviderCallback | None = None,
                         state: FSMContext | None = None):
    """شاشة المزامنة.

    [V3-N5 FIX 2026-12 / تقرير التدقيق 02 §5-N5] لم تكن تستقبل state —
    انظر aluu_margins_view أعلاه (نفس سيناريو P-66 الصامت)."""
    # [V3-N5] مسح الحالة أولاً — نفس عرف aluu_keys_view بعد V3-N2.
    if state is not None:
        from utils.state_hygiene import admin_cancel_clear
        await admin_cancel_clear(state)
    if not permission_service.has_permission(user.role, "manage_products"):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)), show_alert=True)
    lang = get_user_language(user)
    pid = _pid_of(callback_data)
    if _resolve_panel_provider(pid) is None:
        return await callback.answer(
            get_text("adm_prov_unknown_provider", lang), show_alert=True)
    await callback.message.edit_text(
        get_text("adm_prov_sync_view", lang,
                 last_sync=await _last_sync_text(lang, pid)),
        reply_markup=_sync_keyboard(lang, pid),
        parse_mode="HTML")
    await callback.answer()


@router.callback_query(ProviderCallback.filter(F.action == "aluu_sync_now"))
async def aluu_sync_now(callback: CallbackQuery, user: User,
                        callback_data: ProviderCallback | None = None):
    """«زامن الآن» — نفس دالة المزامنة المثبتة (§4.9) بمزودها.

    تعمل كأمر خلفي قصير (await مباشر — المزامنة مرحلتا جمع-ثم-كتابة محدودتان
    زمنياً) ثم رسالة نتيجة بالملخص. كل تشغيل يدوي يدخل AuditLog.

    [P3-V2 / AD-1] التفاف بنفس advisory lock الخاص بالمهمة اليومية
    (الاستبعاد المتبادل المقصود: زر يدوي + مهمة 04:00 أو أدمنان اثنان لا
    يتنافسان على upsert الـSELECT-then-INSERT). القفل مشغول (نتيجة None)
    ← رسالة «المزامنة جارية من مهام أخرى» — لا فشل.

    [PHASE_11/MP5] المسار يستقبل ``provider_id`` من زر اللوحة (حقله في
    ProviderCallback) — وكل المفاتيح (القفل المشتق · آخر مزامنة · التدقيق)
    تُبنى من المعرف نفسه فقيم aluu مطابقة حرفياً للسلوك القائم (مفتاح
    0xA1C9 = عائلة aluu المحجوزة في provider_task_lock_key).
    """
    from services.provider_catalog_service import sync_provider_catalog
    from services.providers import get_provider
    from scheduler.aluu_jobs import (
        TASK_SLOT_CATALOG_SYNC,
        provider_task_lock_key,
    )
    from scheduler.advisory_lock import with_advisory_lock

    if not permission_service.has_permission(user.role, "manage_products"):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)), show_alert=True)
    lang = get_user_language(user)
    provider_id = _pid_of(callback_data)
    await callback.answer(get_text("adm_prov_sync_running", lang))

    # with_advisory_lock تبتلع استثناءات func وتعيد None (عرف الأداة) — لذا
    # يُلتقط فشل المزامنة داخل _run_sync نفسها حتى لا يظهر «مشغول» لفشل حقيقي.
    sync_error: list[str] = []

    async def _run_sync() -> dict:
        try:
            return await sync_provider_catalog(get_provider(provider_id))
        except Exception as exc:
            logger.error("[ALU-PANEL] فشلت المزامنة اليدوية: %s", exc)
            sync_error.append(str(exc))
            return {"ok": False, "errors": ["sync_failed"]}

    summary = await with_advisory_lock(
        provider_task_lock_key(TASK_SLOT_CATALOG_SYNC, provider_id), _run_sync)
    if summary is None:
        # القفل مأخوذ من مزامنة أخرى (المهمة اليومية أو زر يدوي آخر) أو فشل
        # اكتسابه fail-closed — دورة كاملة تُترك للجهة الأخرى، لا تنافس هنا.
        # [NAV-CAT v3.0 / المرحلة 5 — 5.17/P-73] رسالة النتيجة بلوحة رجوع
        # لشاشة المزامنة (كانت بلا أزرار).
        return await callback.message.answer(
            get_text("adm_prov_sync_busy", lang),
            reply_markup=_sync_keyboard(lang, provider_id))
    if sync_error:
        return await callback.message.answer(
            get_text("adm_prov_sync_failed", lang),
            reply_markup=_sync_keyboard(lang, provider_id))
    await settings_service.set_setting(
        f"{provider_id}_last_sync_summary",
        datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC") +
        f" · games={summary.get('games_synced')} · upserted="
        f"{summary.get('products_upserted')} · hidden={summary.get('products_hidden')}",
        admin_id=user.telegram_id)
    await audit_service.log_action(
        user.telegram_id, "PROVIDER_CATALOG_SYNC",
        f"مزامنة يدوية لمزود {provider_id}: {summary}")
    await callback.message.answer(
        get_text("adm_prov_sync_done", lang,
                 games=summary.get("games_synced", 0),
                 products=summary.get("products_upserted", 0),
                 hidden=summary.get("products_hidden", 0)),
        reply_markup=_sync_keyboard(lang, provider_id))


async def _resolve_margin_from_dict(
        category, cats_by_id: dict, provider_id: str) -> Decimal:
    """[NAV-CAT v3.0 / المرحلة 5 — 5.18/P-77] سلسلة الهامش الطبقي من قاموس
    أقسام محمّل دفعة واحدة — نفس عقد resolve_margin_percent (أول أسل يحمل
    margin_percent غير NULL يفوز، وإلا الهامش العام لمزود الجذر) بلا
    استعلام لكل منتج (N+1)."""
    current = category
    depth = 0
    while current is not None and depth < 10:
        margin = getattr(current, "margin_percent", None)
        if margin is not None:
            try:
                return Decimal(str(margin))
            except Exception:  # pragma: no cover — قيمة Numeric سليمة دائماً
                pass
        if current.parent_id is None:
            break
        current = cats_by_id.get(current.parent_id)
        depth += 1
    return await _default_margin_percent(provider_id)


# ── إعادة التسعير الجماعية (تحذير تأكيد أولاً) ─────────────────────────────

@router.callback_query(ProviderCallback.filter(F.action == "aluu_reprice_confirm"))
async def aluu_reprice_confirm_view(callback: CallbackQuery, user: User,
                                    callback_data: ProviderCallback | None = None):
    if not permission_service.has_permission(user.role, "manage_products"):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)), show_alert=True)
    lang = get_user_language(user)
    pid = _pid_of(callback_data)
    if _resolve_panel_provider(pid) is None:
        return await callback.answer(
            get_text("adm_prov_unknown_provider", lang), show_alert=True)
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(
            text=get_text("adm_prov_reprice_go_btn", lang),
            callback_data=ProviderCallback(
                action="aluu_reprice_run", provider_id=pid).pack()),
        InlineKeyboardButton(
            text=get_text("adm_prov_reprice_cancel_btn", lang),
            callback_data=ProviderCallback(
                action="aluu_sync", provider_id=pid).pack()))
    await callback.message.edit_text(
        get_text("adm_prov_reprice_warning", lang),
        reply_markup=builder.as_markup(),
        parse_mode="HTML")
    await callback.answer()


@router.callback_query(ProviderCallback.filter(F.action == "aluu_reprice_run"))
async def aluu_reprice_run(callback: CallbackQuery, user: User,
                           callback_data: ProviderCallback | None = None):
    """إعادة التسعير الجماعية: إعادة حساب price_usd لكل منتجات مزود الزر
    من سلسلة الهوامش الحالية (قسم ← أب ← عام) — بعد تأكيد صريح.

    تحذير التأكيد يذكر صراحة أن هذا يلغي أي تسعير يدوي لمنتجات المزود.
    """
    if not permission_service.has_permission(user.role, "manage_products"):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)), show_alert=True)
    lang = get_user_language(user)
    pid = _pid_of(callback_data)
    if _resolve_panel_provider(pid) is None:
        return await callback.answer(
            get_text("adm_prov_unknown_provider", lang), show_alert=True)
    await callback.answer(get_text("adm_prov_reprice_running", lang))

    from sqlalchemy import select

    from database.manager import db_manager
    from database.models import Category
    from services.provider_catalog_service import price_with_margin

    updated = 0
    try:
        async with db_manager.get_session() as session:
            products = (await session.execute(
                select(Product).where(
                    Product.provider_code == pid,
                    Product.is_active.is_(True),
                ))).scalars().all()
            # [NAV-CAT v3.0 / المرحلة 5 — 5.18/P-77] تحميل الأقسام مرة
            # واحدة (dict) — كان يجلب Category منفصلاً لكل منتج ثم يمشي
            # سلسلة الأسلاف باستعلام لكل واحد (N+1 على 200+ منتج).
            cats_by_id = {
                c.id: c
                for c in (await session.execute(select(Category))).scalars().all()}
            for product in products:
                category = cats_by_id.get(product.category_id)
                if category is None:
                    continue
                margin = await _resolve_margin_from_dict(
                    category, cats_by_id, pid)
                if product.provider_cost_cents is None:
                    continue
                product.price_usd = price_with_margin(
                    int(product.provider_cost_cents), margin)
                # [P3-V2 / AD-2] إعادة التسعير الجماعية قرار مشغل صريح
                # «أعد الحساب من الهوامش» — تمسح أي سعر يدوي محفوظ
                # (price_override_cents) ليعود المنتج للتسعير المُدار، ولو
                # تُرك العلم لاستعادته المزامنة القادمة.
                product.price_override_cents = None
                updated += 1
            await session.commit()
    except Exception as exc:
        logger.error("[ALU-PANEL] فشلت إعادة التسعير الجماعية: %s", exc)
        # [NAV-CAT v3.0 / المرحلة 5 — 5.17/P-73] لوحة رجوع للمزامنة.
        return await callback.message.answer(
            get_text("adm_prov_reprice_failed", lang),
            reply_markup=_sync_keyboard(lang, pid))

    await audit_service.log_action(
        user.telegram_id, "PROVIDER_BULK_REPRICE",
        f"إعادة تسعير جماعية لمنتجات {pid}: {updated} منتجاً من سلسلة الهوامش "
        "الحالية (تلغي أي تسعير يدوي سابق)")
    await callback.message.answer(
        get_text("adm_prov_reprice_done", lang, count=updated),
        reply_markup=_sync_keyboard(lang, pid))


# ═════════════════════════════════════════════════════════════════════════════
# 📦 الطلبات المعلقة — عرض + تحديث + استرجاع يدوي + إكمال يدوي
# ═════════════════════════════════════════════════════════════════════════════

async def _pending_orders(page: int = 0,
                          provider_id: str = "aluu") -> tuple[list, int]:
    """[MP5] طلبات IN_PROGRESS لمزود بعينه (نفس نمط استعلام §4.10) مرتبة
    بالأحدث — فلترة بمزود الزر."""
    from sqlalchemy import select

    from database.manager import db_manager
    from database.models import Category

    async with db_manager.get_session() as session:
        # [P3-V2 / AD-7 / AD-09-10] COUNT حقيقي — كان يجلب كل المعرفات
        # ثم len() (ذاكرة وشبكة بلا داعٍ مع نمو المعلقين).
        total_count = int((await session.execute(
            select(func.count(Order.id)).where(
                Order.status == OrderStatus.IN_PROGRESS,
                Order.provider_code == provider_id,
            ))).scalar() or 0)
        rows = (await session.execute(
            select(Order, Product, Category).join(
                Product, Order.product_id == Product.id, isouter=True).join(
                Category, Product.category_id == Category.id, isouter=True).where(
                Order.status == OrderStatus.IN_PROGRESS,
                Order.provider_code == provider_id,
            ).order_by(Order.id.desc()).limit(PENDING_PAGE_SIZE).offset(
                page * PENDING_PAGE_SIZE))).all()
    return rows, total_count


def _age_text(created_at) -> str:
    """عمر الطلب نصاً — SQLite يعيد datetimes ساذجة (نوحد إلى UTC قبل الطرح)."""
    if created_at is None:
        return "—"
    now = datetime.now(timezone.utc)
    created = created_at if created_at.tzinfo else created_at.replace(tzinfo=timezone.utc)
    delta = max(now - created, timedelta(0))
    minutes = int(delta.total_seconds() // 60)
    if minutes < 60:
        return f"{minutes}m"
    hours = minutes // 60
    if hours < 24:
        return f"{hours}h{minutes % 60}m"
    return f"{hours // 24}d{hours % 24}h"


@router.callback_query(ProviderCallback.filter(F.action == "aluu_pending"))
async def _render_pending_list(msg, user: User, provider_id: str, page: int):
    """[NAV-CAT v3.0 / المرحلة 5 — 5.15-ب/P-71] بناء قائمة الطلبات المعلقة
    موحّداً: أزرار الأفعال تحمل الصفحة الحالية (AD-09-14) + صف التنقل يُبنى
    دائماً (إعادة الرسم بعد الحسم كانت تسقطه كلياً وتفقد page=).

    [5.15/P-71] الاسترجاع (فعل مالي عكسي) في صف مستقل أسفل التحديث/الإكمال
    ولا يجاور زر الموافقة (الإكمال) — ويقود لشاشة تأكيد.
    """
    lang = get_user_language(user)
    rows, total = await _pending_orders(page, provider_id)
    lines = []
    for order, product, category in rows:
        lines.append(get_text(
            "adm_prov_pending_row", lang,
            order_id=order.id, user_id=order.user_id,
            game=(product.name if product else "—"),
            age=_age_text(order.created_at),
            state=(order.provider_order_id or "—")))
    body = "\n".join(lines) if lines else get_text("adm_prov_pending_empty", lang)
    pages = max(1, (total + PENDING_PAGE_SIZE - 1) // PENDING_PAGE_SIZE)
    builder = InlineKeyboardBuilder()
    for order, _product, _category in rows[:PENDING_PAGE_SIZE]:
        builder.row(
            InlineKeyboardButton(
                text=get_text("adm_prov_pending_update_btn", lang, order_id=order.id),
                callback_data=ProviderCallback(
                    action="aluu_pending_update", order_id=order.id,
                    page=page, provider_id=provider_id).pack()),
            InlineKeyboardButton(
                text=get_text("adm_prov_pending_complete_btn", lang, order_id=order.id),
                callback_data=ProviderCallback(
                    action="aluu_pending_complete", order_id=order.id,
                    page=page, provider_id=provider_id).pack()))
        builder.row(
            InlineKeyboardButton(
                text=get_text("adm_prov_pending_refund_btn", lang, order_id=order.id),
                callback_data=ProviderCallback(
                    action="aluu_pending_refund", order_id=order.id,
                    page=page, provider_id=provider_id).pack()))
    if pages > 1:
        builder.row(
            InlineKeyboardButton(
                text=get_text("adm_prov_pending_prev_btn", lang),
                callback_data=ProviderCallback(
                    action="aluu_pending", page=max(0, page - 1),
                    provider_id=provider_id).pack()),
            InlineKeyboardButton(
                text=get_text("adm_prov_pending_page_info", lang,
                              page=page + 1, pages=pages),
                callback_data=ProviderCallback(
                    action="aluu_pending", page=page, provider_id=provider_id).pack()),
            InlineKeyboardButton(
                text=get_text("adm_prov_pending_next_btn", lang),
                callback_data=ProviderCallback(
                    action="aluu_pending", page=min(pages - 1, page + 1),
                    provider_id=provider_id).pack()))
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=ProviderCallback(
            action="aluu_menu", provider_id=provider_id).pack()))
    await msg.edit_text(
        get_text("adm_prov_pending_view", lang,
                 provider_name=_provider_display(provider_id),
                 count=total, rows=body),
        reply_markup=builder.as_markup(),
        parse_mode="HTML")


@router.callback_query(ProviderCallback.filter(F.action == "aluu_pending"))
async def aluu_pending_view(callback: CallbackQuery, user: User,
                            callback_data: ProviderCallback, state: FSMContext):
    if not permission_service.has_permission(user.role, "manage_products"):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)), show_alert=True)
    await state.clear()
    pid = _pid_of(callback_data)
    current_page = callback_data.page or 0
    await _render_pending_list(callback.message, user, pid, current_page)
    await callback.answer()


async def _load_order(order_id: int) -> Order | None:
    from sqlalchemy import select

    from database.manager import db_manager

    async with db_manager.get_session() as session:
        return (await session.execute(
            select(Order).where(Order.id == order_id))).scalar_one_or_none()


@router.callback_query(ProviderCallback.filter(F.action == "aluu_pending_update"))
async def aluu_pending_update(callback: CallbackQuery, user: User,
                              callback_data: ProviderCallback):
    """«تحديث» طلب: دفعات status/batch حصراً (لا استعلام مفرد ولا track) —
    نداء واحد على المعرفات المطلوبة ثم الحسم عبر دالة الإنهاء الموحدة."""
    if not permission_service.has_permission(user.role, "manage_products"):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)), show_alert=True)
    lang = get_user_language(user)
    order_id = int(callback_data.order_id or 0)
    order = await _load_order(order_id)
    if order is None or order.status != OrderStatus.IN_PROGRESS:
        return await callback.answer(
            get_text("adm_prov_pending_not_inprogress", lang), show_alert=True)

    # [MP5] مزود الطلب هو مصدر الحقيقة (زر المزود رشّحه أصلاً — دفاع عمق).
    from services.providers import get_provider

    provider = get_provider(order.provider_code or _pid_of(callback_data))
    if provider is None:
        return await callback.answer(
            get_text("adm_prov_no_provider", lang), show_alert=True)

    partner_order_id = order.partner_order_id or f"ORD-{order.id}"
    try:
        # دفعة من معرف واحد — نفس مسار الدفعات (الفخ 5: 50/نداء، 100/ث).
        results = await provider.check_status_batch([partner_order_id])
    except Exception as exc:
        logger.error("[ALU-PANEL] فشل تحديث الطلب %s: %s", order_id, exc)
        return await callback.answer(
            get_text("adm_prov_pending_update_failed", lang), show_alert=True)

    info = results.get(partner_order_id)
    status = str((info or {}).get("status") or "") if info else ""
    if not info or not status:
        return await callback.answer(
            get_text("adm_prov_pending_update_unknown", lang), show_alert=True)

    from services.provider_dispatch_service import finalize_provider_order

    # [PHASE_10.P3 / F2-ج — F-04] الزر كان يستدعي finalize بلا bot= فيسقط
    # شرط (notify and bot is not None) — الزبون يُحسم طلبه بصمت تام. النمط
    # نفسه المستخدم في معالج الاسترجاع اليدوي بنفس الملف (سهو لا قرار).
    bot = _panel_bot()
    outcome = await finalize_provider_order(
        order_id, status, provider_payload=dict(info),
        bot=bot, notify=bot is not None)
    await audit_service.log_action(
        user.telegram_id, "PROVIDER_ORDER_STATUS_REFRESH",
        f"تحديث يدوي لطلب {order_id} عبر status/batch: status={status} → "
        f"outcome={outcome}")
    await callback.answer(
        get_text("adm_prov_pending_update_done", lang, outcome=outcome),
        show_alert=True)
    await aluu_pending_refresh_message(
        callback, user, page=int(callback_data.page or 0),
        provider_id=_pid_of(callback_data))


async def aluu_pending_refresh_message(callback: CallbackQuery, user: User,
                                        page: int = 0, provider_id: str = "aluu"):
    """إعادة رسم قائمة المعلقين بعد حسم يدوي — نفس عارض القائمة بالضبط
    ([NAV-CAT v3.0 / المرحلة 5 — 5.15-ب/P-71]: كانت النسخة المكررة تبني
    الأزرار بلا page= وتسقط صف التنقل كلياً — الآن عارض واحد مشترك)."""
    try:
        await _render_pending_list(callback.message, user, provider_id,
                                   max(0, page))
    except Exception:  # pragma: no cover — رسالة نفسها لم تتغير
        pass


@router.callback_query(ProviderCallback.filter(F.action == "aluu_pending_refund"))
async def aluu_pending_manual_refund(callback: CallbackQuery, user: User,
                                      callback_data: ProviderCallback):
    """[NAV-CAT v3.0 / المرحلة 5 — 5.5/P-31] «استرجاع يدوي» — شاشة تأكيد
    تعرض الطلب والمبلغ والمستخدم قبل التنفيذ (كان تنفيذاً فورياً من أول
    ضغطة؛ الكولباكات القديمة في الرسائل المعلقة تقود للتأكيد نفسه).

    نمط admin_products_fsm.py:332-356: زر التنفيذ في صف وزر الإلغاء في صف
    مستقل بمعزل عن أزرار الإكمال/التحديث.
    """
    if not permission_service.has_permission(user.role, "manage_products"):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)), show_alert=True)
    lang = get_user_language(user)
    order_id = int(callback_data.order_id or 0)
    order = await _load_order(order_id)
    if order is None or order.status != OrderStatus.IN_PROGRESS:
        return await callback.answer(
            get_text("adm_prov_pending_not_inprogress", lang), show_alert=True)
    pid = _pid_of(callback_data)
    page = int(callback_data.page or 0)
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("adm_prov_refund_confirm_btn", lang),
        callback_data=ProviderCallback(
            action="refgo", order_id=order_id,
            page=page, provider_id=pid).pack()))
    builder.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data=ProviderCallback(
            action="aluu_pending", page=page, provider_id=pid).pack()))
    await callback.message.edit_text(
        get_text("adm_prov_refund_confirm_text", lang,
                 order_id=order.id, user_id=order.user_id,
                 amount=order.price_usd / 100),
        reply_markup=builder.as_markup(),
        parse_mode="HTML")
    await callback.answer()


@router.callback_query(ProviderCallback.filter(F.action == "refgo"))
async def aluu_pending_manual_refund_execute(callback: CallbackQuery, user: User,
                                             callback_data: ProviderCallback):
    """تنفيذ الاسترجاع بعد التأكيد — نفس عقد الاسترجاع الموحد (finalize
    error): REFUNDED + محفظة REFUND + سحب عمولة + إشعار، في جلسة ذرية."""
    if not permission_service.has_permission(user.role, "manage_products"):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)), show_alert=True)
    lang = get_user_language(user)
    order_id = int(callback_data.order_id or 0)
    order = await _load_order(order_id)
    if order is None or order.status != OrderStatus.IN_PROGRESS:
        return await callback.answer(
            get_text("adm_prov_pending_not_inprogress", lang), show_alert=True)

    from services.provider_dispatch_service import (
        OUTCOME_REFUNDED,
        OUTCOME_REFUND_FAILED,
        finalize_provider_order,
    )

    bot = _panel_bot()
    # [PHASE_10.P3 / F2-ج — إضافة V2 رقم 4] سبب الاسترجاع يُخزَّن بلغة
    # الزبون المستهدف لا بنص عربي صلب (كان ثابتاً حرفياً بلغة الأدمن).
    target_user = None
    if order.user_id:
        from database.manager import db_manager
        from database.models import User as UserModel
        async with db_manager.get_session() as session:
            target_user = (await session.execute(
                select(UserModel).where(
                    UserModel.telegram_id == order.user_id)
            )).scalar_one_or_none()
    from config.settings import DEFAULT_LANGUAGE
    target_lang = (get_user_language(target_user)
                   if target_user else DEFAULT_LANGUAGE)
    refund_reason = get_text("adm_prov_manual_refund_reason", target_lang)
    outcome = await finalize_provider_order(
        order_id, "error",
        reason=refund_reason,
        bot=bot, notify=bot is not None)
    await audit_service.log_action(
        user.telegram_id, "PROVIDER_ORDER_MANUAL_REFUND",
        f"استرجاع يدوي للطلب {order_id} عبر عقد الاسترجاع الموحد → {outcome}")
    if outcome == OUTCOME_REFUND_FAILED:
        return await callback.answer(
            get_text("adm_prov_pending_refund_failed", lang), show_alert=True)
    if outcome != OUTCOME_REFUNDED:
        return await callback.answer(
            get_text("adm_prov_pending_noop", lang, outcome=outcome), show_alert=True)
    await callback.answer(get_text("adm_prov_pending_refunded", lang), show_alert=True)
    await aluu_pending_refresh_message(
        callback, user, page=int(callback_data.page or 0),
        provider_id=_pid_of(callback_data))


@router.callback_query(ProviderCallback.filter(F.action == "aluu_pending_complete"))
async def aluu_pending_manual_complete(callback: CallbackQuery, user: User,
                                       callback_data: ProviderCallback, state: FSMContext):
    """«إكمال يدوي»: الأدمن يؤكد التسليم خارجياً — يطلب نص إثبات (FSM)."""
    if not permission_service.has_permission(user.role, "manage_products"):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)), show_alert=True)
    lang = get_user_language(user)
    order_id = int(callback_data.order_id or 0)
    order = await _load_order(order_id)
    if order is None or order.status != OrderStatus.IN_PROGRESS:
        return await callback.answer(
            get_text("adm_prov_pending_not_inprogress", lang), show_alert=True)
    await state.set_state(ProviderManualState.waiting_for_proof)
    await state.update_data(order_id=order_id)
    # [NAV-CAT v3.0 / المرحلة 5 — 5.6/P-32] إلغاء inline عبر التذييل الموحد
    # + رجوع لقائمة المعلقين بنفس الصفحة.
    # [V3-N2 FIX 2026-12] الوجهة الفعلية لقائمة المعلقين بنفس الصفحة
    # (كانت aluu_keys فكان الإلغاء يكسر المسار لأي رتبة أدنى من
    # SUPER_ADMIN).
    await callback.message.answer(
        get_text("adm_prov_pending_proof_prompt", lang, order_id=order_id),
        reply_markup=_cancel_keyboard(
            lang, _pid_of(callback_data), action="aluu_pending",
            page=int(callback_data.page or 0)))
    await callback.answer()


@router.message(StateFilter(ProviderManualState.waiting_for_proof))
async def aluu_pending_receive_proof(message: Message, state: FSMContext, user: User):
    """نص الإثبات ← إكمال يدوي: COMPLETED + delivery_data بالإثبات + AuditLog.

    هذا هو الاستخدام الوحيد المصرَّح به لـ FAILED/الإكمال خارج خريطة الحالات
    الآلية: قرار أدمن بشري موثَّق — خريطة T5.3 لم تُمس (الخط الأحمر 12).
    """
    if not permission_service.has_permission(user.role, "manage_products"):
        await state.clear()
        return await message.answer(get_text("err_no_permission", get_user_language(user)))
    lang = get_user_language(user)
    data = await state.get_data()
    order_id = int(data.get("order_id") or 0)
    await state.clear()
    proof = (message.text or "").strip()
    if not proof:
        return await message.answer(get_text("adm_prov_pending_proof_invalid", lang))

    import json

    from sqlalchemy import select

    from database.manager import db_manager

    async with db_manager.get_session() as session:
        order = (await session.execute(
            select(Order).where(Order.id == order_id).with_for_update()
        )).scalar_one_or_none()
        if order is None or order.status != OrderStatus.IN_PROGRESS:
            return await message.answer(
                get_text("adm_prov_pending_not_inprogress", lang))
        order.status = OrderStatus.COMPLETED
        order.delivery_data = json.dumps({
            "manual_completion": True,
            "proof": proof[:500],
            "completed_by": user.telegram_id,
            "completed_at": datetime.now(timezone.utc).isoformat(),
        }, ensure_ascii=False)
        await session.commit()
    await audit_service.log_action(
        user.telegram_id, "PROVIDER_ORDER_MANUAL_COMPLETE",
        f"إكمال يدوي للطلب {order_id} بتسليم خارجي — إثبات الأدمن: "
        f"{proof[:200]}")
    # [PHASE_10.P3 / F2-ج — F-04] الإكمال اليدوي كان يجيب الأدمن فقط —
    # الزبون لا يعلم أن شحنته وصلت. الآن إشعار الزبون بقالب الإنجاز المعتاد
    # (الباقة + اللقب الموثق إن وُجد) عبر notify_user خارج أي جلسة؛ بيانات
    # الإثبات مهربة (V2 رقم 3) لأنها إدخال أدمن حر داخل رسالة HTML.
    try:
        notify_bot = _panel_bot()
        if notify_bot is not None:
            from services.notification_service import notification_service
            fresh = await _load_order(order_id)
            if fresh is not None:
                from database.manager import db_manager
                from database.models import User as UserModel
                async with db_manager.get_session() as session:
                    target_user = (await session.execute(
                        select(UserModel).where(
                            UserModel.telegram_id == fresh.user_id)
                    )).scalar_one_or_none()
                fresh_lang = (get_user_language(target_user)
                              if target_user else "ar")
                package = escape(str(
                    (await _load_product_name(order_id)) or "الباقة"))
                nickname = escape(str(fresh.verified_nickname or ""))
                if nickname:
                    user_msg = get_text(
                        "purchase_provider_completed", fresh_lang,
                        package=package, nickname=nickname,
                        player_id=fresh.player_id or "", order_id=order_id)
                else:
                    user_msg = get_text(
                        "purchase_provider_completed_no_nickname", fresh_lang,
                        package=package, player_id=fresh.player_id or "",
                        order_id=order_id)
                await notification_service.notify_user(
                    notify_bot, fresh.user_id, user_msg)
    except Exception as complete_notify_err:
        logger.error(
            "[F2] فشل إشعار زبون الإكمال اليدوي للطلب %s: %s",
            order_id, complete_notify_err)
    # [NAV-CAT v3.0 / المرحلة 5 — 5.17/P-73] رسالة الإتمام بلوحة رجوع
    # لقائمة المعلقين (كانت بلا أزرار).
    _back_kb = InlineKeyboardBuilder().row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=ProviderCallback(action="aluu_pending").pack()
    )).as_markup()
    await message.answer(
        get_text("adm_prov_pending_completed", lang, order_id=order_id),
        reply_markup=_back_kb)


async def _load_product_name(order_id: int) -> str | None:
    """اسم منتج الطلب (لإشعار الإكمال اليدوي) أو None."""
    from sqlalchemy import select

    from database.manager import db_manager
    from database.models import Order, Product

    async with db_manager.get_session() as session:
        return (await session.execute(
            select(Product.name)
            .join(Order, Order.product_id == Product.id)
            .where(Order.id == order_id)
        )).scalar_one_or_none()


def _panel_bot() -> Bot | None:
    """البوت الحي للإشعارات من اللوحة (Singleton الأدمن القائم)."""
    try:
        from services.admin_notifier import _get_admin_notifier_bot

        return _get_admin_notifier_bot()
    except Exception:  # pragma: no cover — حرس
        return None


# ═════════════════════════════════════════════════════════════════════════════
# 🚫 قائمة الحجب — عرض ثابت
# ═════════════════════════════════════════════════════════════════════════════

@router.callback_query(ProviderCallback.filter(F.action == "aluu_blocklist"))
async def aluu_blocklist_view(callback: CallbackQuery, user: User,
                              callback_data: ProviderCallback | None = None,
                              state: FSMContext | None = None):
    """[MP5] قوائم مزود الزر الخاصة (مسموح/محجوب) — من نطاق المزود
    (load_provider_scoping — عقد MP2: قيم aluu الافتراضية = الثوابت
    القائمة حرفياً؛ لكل مزود آخر قوائمه من إعداداته).

    [NAV-CAT v3.0 / المرحلة 5 — 5.18/P-77] سقف نصي + ترقيم 8/صفحة — كانت
    تبني النص كاملاً بلا سقف (100 بادئة+ تتجاوز حد 4096 حرفاً فيفشل
    edit_text كلياً). عرض فقط — التحرير من محرر اللائحة البيضاء (5.4).

    [V3-N5 FIX 2026-12 / تقرير التدقيق 02 §5-N5] لم تكن تستقبل state —
    انظر aluu_margins_view أعلاه (نفس سيناريو P-66 الصامت).
    """
    # [V3-N5] مسح الحالة أولاً — نفس عرف aluu_keys_view بعد V3-N2.
    if state is not None:
        from utils.state_hygiene import admin_cancel_clear
        await admin_cancel_clear(state)
    if not permission_service.has_permission(user.role, "manage_products"):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)), show_alert=True)
    lang = get_user_language(user)
    pid = _pid_of(callback_data)
    if _resolve_panel_provider(pid) is None:
        return await callback.answer(
            get_text("adm_prov_unknown_provider", lang), show_alert=True)
    from services.provider_catalog_service import load_provider_scoping

    scoping = await load_provider_scoping(pid)

    prefixes = list(scoping.blocked_prefixes)
    total = len(prefixes)
    pages = max(1, -(-total // PROVIDER_LIST_PAGE_SIZE))
    page = min(max(0, int(getattr(callback_data, "page", 0) or 0)), pages - 1)
    page_slice = prefixes[
        page * PROVIDER_LIST_PAGE_SIZE:(page + 1) * PROVIDER_LIST_PAGE_SIZE]

    if page_slice:
        blocked_rows = "\n".join(
            get_text("adm_prov_blocklist_row", lang, code=prefix)
            for prefix in page_slice)
        blocked_rows = get_text(
            "adm_cats_page_info", lang, page=page + 1, pages=pages) + "\n" + blocked_rows
    else:
        blocked_rows = "—"
    allowed_games = ", ".join(sorted(scoping.allowed_games)[:30])
    allowed_apps = ", ".join(sorted(scoping.allowed_apps)[:30])
    builder = InlineKeyboardBuilder()
    if pages > 1:
        nav_row = []
        if page > 0:
            nav_row.append(InlineKeyboardButton(
                text=get_text("btn_prev", lang),
                callback_data=ProviderCallback(
                    action="aluu_blocklist", page=page - 1,
                    provider_id=pid).pack()))
        nav_row.append(InlineKeyboardButton(
            text=get_text("adm_cats_page_info", lang, page=page + 1, pages=pages),
            callback_data=ProviderCallback(
                action="aluu_blocklist", page=page,
                provider_id=pid).pack()))
        if page + 1 < pages:
            nav_row.append(InlineKeyboardButton(
                text=get_text("btn_next", lang),
                callback_data=ProviderCallback(
                    action="aluu_blocklist", page=page + 1,
                    provider_id=pid).pack()))
        builder.row(*nav_row)
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=ProviderCallback(
            action="aluu_menu", provider_id=pid).pack()))
    await callback.message.edit_text(
        get_text("adm_prov_blocklist_view", lang,
                 blocked=blocked_rows,
                 allowed_games=allowed_games,
                 allowed_apps=allowed_apps),
        reply_markup=builder.as_markup(),
        parse_mode="HTML")
    await callback.answer()


# ═════════════════════════════════════════════════════════════════════════════
# 🎛 [NAV-CAT v3.0 / المرحلة 5 — 5.4/P-30/P-49] محرر اللائحة البيضاء
#
# يعرض الألعاب المُزامَنة لمزود الزر ويسمح بالتفعيل/الإخفاء والاسم العربي
# — كل كتابة KV عبر settings_service.set_setting(key, json.dumps(v),
# admin_id=...) (الكتابة تختم AuditLog ذرياً أصلاً — settings_service).
# أسماء المفاتيح الحاكمة من التنفيذ لا من ADR (بعد حسم P-49):
#   {pid}_allowed_codes · {pid}_blocked_prefixes · {pid}_game_names_ar
# (provider_catalog_service.settings_key_* — عقد MP2).
# ═════════════════════════════════════════════════════════════════════════════

async def _wl_games(provider_id: str) -> list:
    """ألعاب المزود المُزامَنة (أقسام الألعاب تحت جذوره) مرتبة بالاسم —
    يعيد قائمة كائنات Category لأقسام الألعاب."""
    pairs = await _provider_managed_categories(provider_id)
    return [cat for cat, _group in pairs]


async def _wl_read_allowed(pid: str) -> dict:
    """قراءة {pid}_allowed_codes كقاموس games/apps — البذرة من scoping
    الفعّال (قيم aluu الافتراضية عند غياب KV)."""
    import json as _json

    from services.provider_catalog_service import load_provider_scoping

    raw = await settings_service.get_setting(
        f"{pid}_allowed_codes")
    parsed = None
    if raw:
        try:
            parsed = _json.loads(str(raw))
        except Exception:
            parsed = None
    if isinstance(parsed, dict):
        return parsed
    scoping = await load_provider_scoping(pid)
    return {
        "games": sorted(scoping.allowed_games),
        "apps": sorted(scoping.allowed_apps),
    }


async def _wl_write_allowed(pid: str, payload: dict, admin_id: int) -> bool:
    import json as _json

    return await settings_service.set_setting(
        f"{pid}_allowed_codes", _json.dumps(payload, ensure_ascii=False),
        admin_id=admin_id)


async def _wl_read_names(pid: str) -> dict:
    import json as _json

    from services.provider_catalog_service import load_provider_scoping

    raw = await settings_service.get_setting(f"{pid}_game_names_ar")
    if raw:
        try:
            parsed = _json.loads(str(raw))
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    scoping = await load_provider_scoping(pid)
    return dict(scoping.names_ar)


async def _wl_write_names(pid: str, names: dict, admin_id: int) -> bool:
    import json as _json

    return await settings_service.set_setting(
        f"{pid}_game_names_ar", _json.dumps(names, ensure_ascii=False),
        admin_id=admin_id)


@router.callback_query(ProviderWlCallback.filter(F.action.in_({"view", "page"})))
async def provider_wl_view(callback: CallbackQuery, user: User,
                           callback_data: ProviderWlCallback, state: FSMContext):
    """شاشة اللائحة البيضاء — صفحة ألعاب المزود مع حالة كل لعبة وأزرارها."""
    if not permission_service.has_permission(user.role, "manage_products"):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)), show_alert=True)
    if state is not None:
        from utils.state_hygiene import admin_cancel_clear
        await admin_cancel_clear(state)
    lang = get_user_language(user)
    pid = _pid_of(callback_data)
    if _resolve_panel_provider(pid) is None:
        return await callback.answer(
            get_text("adm_prov_unknown_provider", lang), show_alert=True)

    games = await _wl_games(pid)
    allowed = await _wl_read_allowed(pid)
    names = await _wl_read_names(pid)
    allowed_games = {str(c).strip().lower() for c in allowed.get("games", [])}

    total = len(games)
    pages = max(1, -(-total // PROVIDER_LIST_PAGE_SIZE))
    page = min(max(0, int(callback_data.page or 0)), pages - 1)
    page_slice = games[
        page * PROVIDER_LIST_PAGE_SIZE:(page + 1) * PROVIDER_LIST_PAGE_SIZE]

    rows_lines = []
    builder = InlineKeyboardBuilder()
    for idx, cat in enumerate(page_slice):
        code = (getattr(cat, "external_code", None) or "").strip().lower()
        display = names.get(code) or cat.name
        is_on = code in allowed_games
        rows_lines.append(get_text(
            "adm_prov_wl_row_on" if is_on else "adm_prov_wl_row_off",
            lang, name=escape(display), code=escape(code or str(cat.id))))
        builder.row(
            InlineKeyboardButton(
                text=get_text(
                    "adm_prov_wl_hide_btn" if is_on else "adm_prov_wl_show_btn",
                    lang),
                callback_data=ProviderWlCallback(
                    action="toggle", provider_id=pid, idx=idx,
                    page=page).pack()),
            InlineKeyboardButton(
                text=get_text("adm_prov_wl_name_btn", lang),
                callback_data=ProviderWlCallback(
                    action="name", provider_id=pid, idx=idx,
                    page=page).pack()))
    body = "\n".join(rows_lines) if rows_lines else get_text(
        "adm_prov_wl_empty", lang)

    if pages > 1:
        nav_row = []
        if page > 0:
            nav_row.append(InlineKeyboardButton(
                text=get_text("btn_prev", lang),
                callback_data=ProviderWlCallback(
                    action="page", provider_id=pid, page=page - 1).pack()))
        nav_row.append(InlineKeyboardButton(
            text=get_text("adm_cats_page_info", lang,
                          page=page + 1, pages=pages),
            callback_data=ProviderWlCallback(
                action="page", provider_id=pid, page=page).pack()))
        if page + 1 < pages:
            nav_row.append(InlineKeyboardButton(
                text=get_text("btn_next", lang),
                callback_data=ProviderWlCallback(
                    action="page", provider_id=pid, page=page + 1).pack()))
        builder.row(*nav_row)
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=ProviderCallback(
            action="aluu_menu", provider_id=pid).pack()))
    await callback.message.edit_text(
        get_text("adm_prov_wl_title", lang,
                 provider_name=_provider_display(pid), rows=body),
        reply_markup=builder.as_markup(),
        parse_mode="HTML")
    await callback.answer()


@router.callback_query(ProviderWlCallback.filter(F.action == "toggle"))
async def provider_wl_toggle(callback: CallbackQuery, user: User,
                             callback_data: ProviderWlCallback):
    """تفعيل/إخفاء لعبة — كتابة {pid}_allowed_codes (JSON) عبر KV مباشرة
    (بلا لمس DB)؛ AuditLog يُختم ذرياً من set_setting نفسها."""
    if not permission_service.has_permission(user.role, "manage_products"):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)), show_alert=True)
    lang = get_user_language(user)
    pid = _pid_of(callback_data)
    page = int(callback_data.page or 0)
    games = await _wl_games(pid)
    start = page * PROVIDER_LIST_PAGE_SIZE
    idx = int(callback_data.idx or 0)
    if idx < 0 or start + idx >= len(games):
        return await callback.answer(
            get_text("adm_prov_wl_not_found", lang), show_alert=True)
    cat = games[start + idx]
    code = (getattr(cat, "external_code", None) or "").strip().lower()
    if not code:
        return await callback.answer(
            get_text("adm_prov_wl_not_found", lang), show_alert=True)

    allowed = await _wl_read_allowed(pid)
    games_list = [str(c).strip().lower()
                  for c in allowed.get("games", []) if str(c).strip()]
    if code in games_list:
        games_list.remove(code)
        turned_on = False
    else:
        games_list.append(code)
        turned_on = True
    allowed["games"] = sorted(games_list)
    ok = await _wl_write_allowed(pid, allowed, user.telegram_id)
    if not ok:
        return await callback.answer(
            get_text("adm_prov_wl_save_failed", lang), show_alert=True)
    await callback.answer(
        get_text("adm_prov_wl_toggled_on" if turned_on
                 else "adm_prov_wl_toggled_off", lang))
    # إعادة رسم نفس الصفحة (شاشة عرض صرفة).
    await provider_wl_view(
        callback, user,
        ProviderWlCallback(action="view", provider_id=pid, page=page),
        state=None)


@router.callback_query(ProviderWlCallback.filter(F.action == "name"))
async def provider_wl_name_prompt(callback: CallbackQuery, user: User,
                                  callback_data: ProviderWlCallback,
                                  state: FSMContext):
    """بدء تعديل الاسم العربي للعبة — FSM قصير مع إلغاء inline (5.6)."""
    if not permission_service.has_permission(user.role, "manage_products"):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)), show_alert=True)
    lang = get_user_language(user)
    pid = _pid_of(callback_data)
    page = int(callback_data.page or 0)
    games = await _wl_games(pid)
    start = page * PROVIDER_LIST_PAGE_SIZE
    idx = int(callback_data.idx or 0)
    if idx < 0 or start + idx >= len(games):
        return await callback.answer(
            get_text("adm_prov_wl_not_found", lang), show_alert=True)
    cat = games[start + idx]
    code = (getattr(cat, "external_code", None) or "").strip().lower()
    await state.set_state(ProviderWlNameState.waiting_for_name)
    await state.update_data(wl_pid=pid, wl_code=code, wl_page=page)
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data=ProviderWlCallback(
            action="view", provider_id=pid, page=page).pack()))
    await callback.message.answer(
        get_text("adm_prov_wl_name_prompt", lang, game=escape(code or cat.name)),
        reply_markup=builder.as_markup(),
        parse_mode="HTML")
    await callback.answer()


@router.message(StateFilter(ProviderWlNameState.waiting_for_name))
async def provider_wl_name_receive(message: Message, state: FSMContext,
                                   user: User):
    """الاسم العربي الجديد ← كتابة {pid}_game_names_ar (JSON) عبر KV —
    /skip يزيل الاسم المخصص."""
    if not permission_service.has_permission(user.role, "manage_products"):
        await state.clear()
        return await message.answer(
            get_text("err_no_permission", get_user_language(user)))
    lang = get_user_language(user)
    data = await state.get_data()
    pid = str(data.get("wl_pid") or "aluu")
    code = str(data.get("wl_code") or "")
    await state.clear()
    if not code:
        return await message.answer(
            get_text("adm_prov_wl_not_found", lang))
    raw = (message.text or "").strip()
    if raw.lower() in ("/skip", "skip"):
        new_name = None
    elif len(raw) < 2:
        return await message.answer(get_text("adm_prov_wl_name_invalid", lang))
    else:
        new_name = raw

    names = await _wl_read_names(pid)
    if new_name is None:
        names.pop(code, None)
    else:
        names[code] = new_name
    ok = await _wl_write_names(pid, names, user.telegram_id)
    if not ok:
        return await message.answer(
            get_text("adm_prov_wl_save_failed", lang))
    await message.answer(get_text("adm_prov_wl_name_set", lang))
