"""
لوحة تحكم الأدمن لوحدة الأرقام المؤقتة — SMS Admin Handler
الميثاق: SMS Module Blueprint V1.1 — القسم الثامن
إزالة كل if lang == واستبدالها بـ get_text() — Zero hardcoded strings

[PHASE_12] منقول حرفياً من bot_phase25_clean (خطة النقل §3.4) مع الانحراف
الموثق رقم 3 فقط (§4.4): زر الرجوع من النص الحرفي "admin_main" إلى
AdminMenuCallback(action="main").pack() — عرف الوجهة (§4.2).
[PHASE_13] لوحة مزود متداخلة: الرجوع → جذر المزودين + مسار مفاتيح API بنمط ALUU.
"""
import logging
import os                                   # [PHASE_13] fallback env في العرض المقنّع
from decimal import Decimal  # [CRIT-3 FIX] Decimal للحسابات المالية بدل float
from datetime import datetime, timezone

from aiogram import Router, F
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message, InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import select, func

from database.manager import db_manager
from database.models import SmsOrder, User
# استبدال الاستيراد المباشر لـ smspool_client بطبقة
# تجريد المزود. الكود القديم كان يستدعي smspool_client.get_balance() مباشرةً،
# مما يكسر لوحة الأدمن عند إضافة مزود ثانٍ. الآن نكرّر على get_all_providers()
# لعرض رصيد كل مزود. نبقي SMSPoolError للاستيراد لأنه يُستخدم في except.
from modules.sms.services.smspool import (
    SMSPoolError,
    SMSPoolClient,                          # [PHASE_13] عميل التحقق المؤقت (probe)
    SETTINGS_KEY_SMSPOOL_API_KEY,            # [PHASE_13] مفتاح settings الموحد
)
from modules.sms.services.provider_registry import get_all_providers  # get_default_provider غير مستخدم هنا (استيراد ميت في المصدر — أزيل لبوابة ruff)
from services.settings_service import settings_service
from services.permission_service import permission_service
from services.audit_service import audit_service   # [PHASE_13] تدوين تدوير المفتاح
from utils.translations import get_text
from utils.callback_answers import answer_once
from utils.log_redaction import redact_sensitive as redact   # [PHASE_13]
# [PHASE_13 / عيب 1] لوحة مزود متداخلة: الرجوع → جذر لوحة المزودين
# (ProviderCallback action=root) — لا لوحة الأدمن الرئيسية.
from utils.callback_factories import ProviderCallback, SmsProviderCallback

logger = logging.getLogger(__name__)
router = Router(name="sms_admin")


class SmsAdminState(StatesGroup):
    waiting_markup    = State()
    waiting_threshold = State()
    waiting_api_key   = State()   # [PHASE_13] تدوير مفتاح SMSPool (خطوة واحدة)


# ── دالة جلب لغة الأدمن ───────────────────────────────────────────────────

async def _get_admin_lang(user_id: int) -> str:
    try:
        async with db_manager.get_session() as session:
            result = await session.execute(
                select(User.language).where(User.telegram_id == user_id)
            )
            from config.settings import DEFAULT_LANGUAGE
            return result.scalar() or DEFAULT_LANGUAGE  # 
    except Exception:
        from config.settings import DEFAULT_LANGUAGE
        return DEFAULT_LANGUAGE


def _is_staff_user(mw_user) -> bool:
    if mw_user is None:
        return False
    return permission_service.is_staff(mw_user.role)


def _is_super_admin_user(mw_user) -> bool:
    """[PHASE_13] حارس مفاتيح القسم — نفس فلسفة adm_prov_keys في
    admin_providers.py: خريطة الوسيط (manage_settings) + هذا الفحص
    المزدوج داخل المعالج (is_super_admin حصراً)."""
    return mw_user is not None and permission_service.is_super_admin(mw_user.role)


def _mask_api_key(value: str | None) -> str:
    """[PHASE_13] تقنيع المفتاح للعرض — نفس منطق _mask_key في
    admin_providers.py (نسخة محلية بلا استيراد خاص عبر الوحدات)."""
    if not value:
        return "—"
    text = str(value)
    if len(text) <= 6:
        return "••••••"
    return f"{text[:4]}••••{text[-2:]}"


async def _current_sms_key_masked() -> str:
    """[PHASE_13] المفتاح الحالي مقنّعاً: DB المشفرة (smspool_api_key)
    ثم env (SMSPOOL_API_KEY) — نفس ترتيب حل SMSPoolClient
    ._resolve_credentials حرفياً. قيمة تالفة/مفقودة → "—" (لا عرض خام)."""
    key = None
    enc = await settings_service.get_setting(SETTINGS_KEY_SMSPOOL_API_KEY)
    if enc is not None and str(enc).strip():
        try:
            from utils.security import decrypt_value
            key = decrypt_value(str(enc)) or None
        except Exception:
            key = None   # قيمة تالفة — لا تُعرض أبداً
    if not key:
        key = os.getenv("SMSPOOL_API_KEY", "").strip() or None
    return _mask_api_key(key)


# ── الشاشة الرئيسية للأدمن ────────────────────────────────────────────────

# [NAV-CAT v3.0 / المرحلة 5 — 5.10/P-08] مسار ثانٍ: صف المزود في جذر لوحة
# المزودين (SmsProviderCallback بadmin=1) يفتح هذه اللوحة مباشرة.
@router.callback_query(SmsProviderCallback.filter(F.admin == 1))
@router.callback_query(F.data == "sms_admin_main")
async def sms_admin_main(callback: CallbackQuery, state: FSMContext = None,
                         user=None, **kwargs):
    if not _is_staff_user(user):
        from config.settings import DEFAULT_LANGUAGE
        await callback.answer(get_text("err_unauthorized", DEFAULT_LANGUAGE), show_alert=True)
        return
    # [NAV-CAT v3.0 / المرحلة 5 — 5.12-ز/P-66] وجهة أزرار الإلغاء/الرجوع
    # (الهامش/العتبة/المفاتيح) تمسح حالة الأدمن قبل العرض — رقم يكتبه
    # الأدمن لاحقاً كان يغيّر إعدادات القسم بصمت.
    if state is not None:
        from utils.state_hygiene import admin_cancel_clear
        await admin_cancel_clear(state)
    lang = await _get_admin_lang(callback.from_user.id)
    # [NAV-CAT v3.0 / المرحلة 3 — 3.11-ج/P-57] answer_once: كانت الإجابة
    # الخام هنا تُستهلك ثم sms_toggle (المستدعي) يجيب مجدداً → استثناء
    # «خطأ فني» على كل تفعيل/تعطيل رغم نجاحه.
    await answer_once(callback)

    # تكرار على كل المزودين المسجَّلين لعرض أرصدتهم.
    # الكود القديم كان يستدعي smspool_client.get_balance() مباشرةً، مما يُكسر
    # اللوحة عند إضافة مزود ثانٍ (يُعرض رصيد واحد فقط). الآن نبني سطر رصيد
    # لكل مزود. عند وجود مزود واحد فقط، نُبقي التنسيق القديم للتوافق.
    providers = get_all_providers()
    balance_lines = []
    for p_id, provider in providers.items():
        try:
            balance = await provider.get_balance()
            display = getattr(provider, "display_name", p_id)
            balance_lines.append(f"  • {display}: {balance:.2f}$")
        except SMSPoolError:
            display = getattr(provider, "display_name", p_id)
            balance_lines.append(f"  • {display}: N/A")
        except Exception as e:
            logger.warning(f"sms_admin_main: failed to fetch balance for {p_id}: {e}")
            display = getattr(provider, "display_name", p_id)
            balance_lines.append(f"  • {display}: N/A")
    if len(balance_lines) == 1:
        balance_str = balance_lines[0].split(": ", 1)[1] if ": " in balance_lines[0] else "N/A"
    else:
        balance_str = "\n" + "\n".join(balance_lines)

    multiplier      = await settings_service.get_setting("sms_profit_multiplier", "2.0")
    fixed_fee_cents = int(await settings_service.get_setting("sms_fixed_fee_cents", "0") or 0)
    is_enabled      = (await settings_service.get_setting("sms_enabled", "true") or "true").lower() != "false"
    threshold       = await settings_service.get_setting("sms_balance_alert_threshold", "5.0")

    toggle_cb = "sms_admin_disable" if is_enabled else "sms_admin_enable"

    # كل النصوص عبر get_text — لا hardcoded strings
    status_str  = get_text("adm_sms_status_enabled" if is_enabled else "adm_sms_status_disabled", lang)
    toggle_text = get_text("adm_sms_btn_disable" if is_enabled else "adm_sms_btn_enable", lang)

    sep = "━━━━━━━━━━━━━━━━━━━━━"
    text = (
        f"{get_text('sms_admin_main_title', lang)}\n{sep}\n"
        f"{get_text('adm_sms_status',    lang, status=status_str)}\n"
        f"{get_text('adm_sms_balance',   lang, balance=balance_str)}\n"
        f"{get_text('adm_sms_multiplier',lang, mult=multiplier)}\n"
        f"{get_text('adm_sms_fixed_fee', lang, fee=f'{fixed_fee_cents / 100:.2f}')}\n"
        f"{get_text('adm_sms_threshold', lang, threshold=threshold)}\n"
    )

    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text=toggle_text, callback_data=toggle_cb))
    # [PHASE_13 / عيب 2] «🔑 مفاتيح API» — SUPER_ADMIN حصراً (نمط
    # adm_prov_keys_btn في _aluu_menu_keyboard: يُخفى عن غيره). موضع
    # مباشرة بعد زر الحالة/التفعيل — نفس ترتيب قائمة ALUU (status ثم keys).
    if _is_super_admin_user(user):
        builder.row(InlineKeyboardButton(
            text=get_text("adm_sms_keys_btn", lang),
            callback_data="sms_admin_keys"))
    builder.row(InlineKeyboardButton(text=get_text("adm_sms_btn_markup",    lang), callback_data="sms_admin_set_markup"))
    builder.row(InlineKeyboardButton(text=get_text("adm_sms_btn_threshold", lang), callback_data="sms_admin_set_threshold"))
    builder.row(InlineKeyboardButton(text=get_text("adm_sms_btn_stats",     lang), callback_data="sms_admin_stats"))
    # [PHASE_13 / عيب 1] وجهة الرجوع: جذر لوحة المزودين (ProviderCallback
    # action=root) — لا لوحة الأدمن الرئيسية (الانحراف الموثق U3).
    builder.row(InlineKeyboardButton(text=get_text("adm_sms_btn_back", lang),
                                     callback_data=ProviderCallback(action="root").pack()))

    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=builder.as_markup())


# ── تفعيل/تعطيل القسم ──────────────────────────────────────────────────────

@router.callback_query(F.data.in_({"sms_admin_enable", "sms_admin_disable"}))
async def sms_toggle(callback: CallbackQuery, user=None, **kwargs):
    if not _is_staff_user(user):
        from config.settings import DEFAULT_LANGUAGE
        await callback.answer(get_text("err_unauthorized", DEFAULT_LANGUAGE), show_alert=True)
        return
    enable = callback.data == "sms_admin_enable"
    await settings_service.set_setting("sms_enabled", "true" if enable else "false", admin_id=callback.from_user.id)
    lang = await _get_admin_lang(callback.from_user.id)
    state_str = get_text("adm_sms_status_enabled" if enable else "adm_sms_status_disabled", lang)
    # [NAV-CAT v3.0 / المرحلة 3 — 3.11-ج/P-57] الإجابة الواحدة عبر
    # answer_once — إعادة عرض اللوحة (sms_admin_main) لا تجيب ثانيةً.
    await answer_once(callback, get_text("adm_sms_toggle_answer", lang, state=state_str), show_alert=False)
    await sms_admin_main(callback, user=user)


# ── 🔑 مفاتيح API (نمط ALUU — SUPER_ADMIN حصراً) ──────────────────────────

def _sms_keys_keyboard(lang: str) -> InlineKeyboardMarkup:
    """لوحة شاشة المفاتيح — تدوير + رجوع للوحة القسم."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("adm_sms_keys_rotate_btn", lang),
        callback_data="sms_admin_keys_rotate"))
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang), callback_data="sms_admin_main"))
    return builder.as_markup()


def _sms_keys_cancel_keyboard(lang: str) -> InlineKeyboardMarkup:
    """لوحة إلغاء إدخال المفتاح (نمط _cancel_keyboard في admin_providers)."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang), callback_data="sms_admin_keys"))
    return builder.as_markup()


@router.callback_query(F.data == "sms_admin_keys")
async def sms_admin_keys_view(callback: CallbackQuery, state: FSMContext = None,
                              user=None, **kwargs):
    """عرض المفتاح مقنّعاً + زر التدوير — SUPER_ADMIN حصراً (حرس مزدوج).

    [NAV-CAT v3.0 / المرحلة 5 — 5.12-ز/P-66] وجهة زر إلغاء إدخال المفتاح
    تمسح الحالة قبل العرض — نص يكتبه الأدمن بعدها لا يُعامل مفتاحاً.
    """
    if not _is_super_admin_user(user):
        from config.settings import DEFAULT_LANGUAGE
        await callback.answer(
            get_text("adm_prov_keys_denied", DEFAULT_LANGUAGE), show_alert=True)
        return
    if state is not None:
        from utils.state_hygiene import admin_cancel_clear
        await admin_cancel_clear(state)
    lang = await _get_admin_lang(callback.from_user.id)
    await callback.answer()
    masked = await _current_sms_key_masked()
    await callback.message.edit_text(
        get_text("adm_sms_keys_view", lang,
                 api_key=masked,
                 source=get_text("adm_prov_keys_source", lang)),
        reply_markup=_sms_keys_keyboard(lang),
        parse_mode="HTML")


@router.callback_query(F.data == "sms_admin_keys_rotate")
async def sms_admin_keys_rotate_start(callback: CallbackQuery, state: FSMContext,
                                      user=None, **kwargs):
    """بدء التدوير — خطوة واحدة (مفتاح Bearer واحد، لا زوج).
    حالة FSM قصيرة العمر تُمسح فور استقبال المفتاح."""
    if not _is_super_admin_user(user):
        from config.settings import DEFAULT_LANGUAGE
        await callback.answer(
            get_text("adm_prov_keys_denied", DEFAULT_LANGUAGE), show_alert=True)
        return
    lang = await _get_admin_lang(callback.from_user.id)
    await callback.answer()
    await state.set_state(SmsAdminState.waiting_api_key)
    await callback.message.answer(
        get_text("adm_sms_keys_prompt", lang),
        reply_markup=_sms_keys_cancel_keyboard(lang),
        parse_mode="HTML")


@router.message(StateFilter(SmsAdminState.waiting_api_key))
async def sms_admin_keys_receive_and_verify(message: Message, state: FSMContext,
                                            user=None, **kwargs):
    """استقبال المفتاح ← تحقق فوري بعميل مؤقت (GET /balance) قبل أي
    حفظ ← كتابة مشفرة Fernet ← reload_credentials على المفردة الحية ←
    AuditLog. لا كتابة شيء عند فشل التحقق (عقد ALUU الحرفي)."""
    if not _is_super_admin_user(user):
        await state.clear()
        return
    lang = await _get_admin_lang(message.from_user.id)
    raw = (message.text or "").strip()
    if not raw or len(raw) < 8:
        # إدخال قصير — نبقى في الحالة لإعادة الإرسال (نمط aluu_keys_receive_api)
        return await message.answer(get_text("adm_prov_keys_invalid", lang))
    await state.clear()   # لا يبقى المفتاح في الذاكرة بعد هذه النقطة أبداً

    # ── تحقق بعميل مؤقت — لا كتابة قبل النجاح (نمط probe في admin_providers) ──
    probe = SMSPoolClient(api_key=raw)
    try:
        await probe.get_balance()
    except Exception as exc:
        logger.error("[SMS-KEYS] فشل تحقق مفتاح SMSPool الجديد: %s",
                     redact(exc))
        return await message.answer(
            get_text("adm_sms_keys_verify_failed", lang))
    finally:
        try:
            await probe.close()
        except Exception:
            pass

    # ── الكتابة المشفرة (Fernet) بعد التحقق + إعادة التحميل ──────────────
    from utils.security import encrypt_value
    try:
        ok = await settings_service.set_setting(
            SETTINGS_KEY_SMSPOOL_API_KEY, encrypt_value(raw),
            admin_id=message.from_user.id)
        if not ok:
            return await message.answer(
                get_text("adm_prov_keys_save_failed", lang))
    except Exception as exc:
        logger.error("[SMS-KEYS] فشل حفظ مفتاح SMSPool المشفر: %s",
                     redact(exc))
        return await message.answer(
            get_text("adm_prov_keys_save_failed", lang))

    # reload_credentials على المفردة الحية (نفس عقد ALUU على المثيل الحي).
    # لا invalidate_provider_health هنا — ذاكرة الصحة خاصة بمزودي الألعاب
    # (services/providers) ولا توجد لمزودي SMS.
    from modules.sms.services.smspool import smspool_client
    try:
        await smspool_client.reload_credentials()
    except Exception as exc:   # pragma: no cover — المحاولة التالية تعيد الحل
        logger.warning("SMS client refresh failed (exception type: %s)",
                       type(exc).__name__)

    await audit_service.log_action(
        message.from_user.id, "SMSPOOL_KEY_ROTATED",
        "تدوير مفتاح SMSPool (تحقق GET /balance قبل الحفظ) — القيمة "
        "مشفرة Fernet، لا تُعرض")
    # [NAV-CAT v3.0 / المرحلة 5 — 5.17/P-73] رسالة الإتمام بلوحة رجوع
    # لشاشة المفاتيح (كانت بلا أزرار).
    await message.answer(get_text("adm_sms_keys_rotated", lang),
                         reply_markup=_sms_keys_keyboard(lang))


# ── تعديل هامش الربح ──────────────────────────────────────────────────────

@router.callback_query(F.data == "sms_admin_set_markup")
async def sms_admin_set_markup(callback: CallbackQuery, state: FSMContext, user=None, **kwargs):
    if not _is_staff_user(user):
        from config.settings import DEFAULT_LANGUAGE
        await callback.answer(get_text("err_unauthorized", DEFAULT_LANGUAGE), show_alert=True)
        return
    lang = await _get_admin_lang(callback.from_user.id)
    await callback.answer()
    await state.set_state(SmsAdminState.waiting_markup)

    current = await settings_service.get_setting("sms_profit_multiplier", "2.0")
    fixed   = await settings_service.get_setting("sms_fixed_fee_cents", "0")

    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text=get_text("adm_sms_cancel", lang), callback_data="sms_admin_main"))

    text = get_text("adm_sms_markup_title", lang,
                    current=current,
                    fixed=f"{int(fixed or 0) / 100:.2f}")

    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=builder.as_markup())


@router.message(StateFilter(SmsAdminState.waiting_markup))
async def sms_admin_save_markup(message: Message, state: FSMContext, user=None, **kwargs):
    if not _is_staff_user(user):
        await state.clear()
        return

    lang = await _get_admin_lang(message.from_user.id)
    parts = message.text.strip().split()
    try:
        multiplier = Decimal(parts[0])  # [CRIT-3 FIX] Decimal بدل float
        fixed_fee  = int(parts[1]) if len(parts) > 1 else 0
        if multiplier < Decimal("1.0"):
            raise ValueError("Multiplier must be >= 1.0")
        if fixed_fee < 0:
            raise ValueError("Fee must be >= 0")
    except (ValueError, IndexError):
        await message.answer(get_text("adm_sms_invalid_markup", lang))
        return

    await settings_service.set_setting("sms_profit_multiplier", str(multiplier), admin_id=message.from_user.id)
    await settings_service.set_setting("sms_fixed_fee_cents",   str(fixed_fee),  admin_id=message.from_user.id)
    await state.clear()

    # round(Decimal) يُرجِع int في بايثون، ثم القسمة على 100
    # تُنتج float — يُفقد نقاء Decimal قبل التنسيق. الآن نستخدم .quantize للحفاظ
    # على Decimal صريح بدقة سنتات.
    example_decimal = (Decimal("0.10") * multiplier * 100 + Decimal(fixed_fee)).quantize(Decimal("0.01"))
    # [NAV-CAT v3.0 / المرحلة 5 — 5.17/P-73] رسالة الإتمام بلوحة رجوع
    # للوحة القسم (كانت بلا أزرار).
    _back_kb = InlineKeyboardBuilder().row(InlineKeyboardButton(
        text=get_text("btn_back", lang), callback_data="sms_admin_main")).as_markup()
    await message.answer(
        get_text("adm_sms_markup_saved", lang,
                 mult=multiplier,
                 fee=f"{fixed_fee / 100:.2f}",
                 example=f"{example_decimal:.2f}"),
        reply_markup=_back_kb,
        parse_mode="HTML"
    )


# ── حد تنبيه الرصيد ────────────────────────────────────────────────────────

@router.callback_query(F.data == "sms_admin_set_threshold")
async def sms_set_alert_threshold(callback: CallbackQuery, state: FSMContext, user=None, **kwargs):
    if not _is_staff_user(user):
        from config.settings import DEFAULT_LANGUAGE
        await callback.answer(get_text("err_unauthorized", DEFAULT_LANGUAGE), show_alert=True)
        return
    lang = await _get_admin_lang(callback.from_user.id)
    await callback.answer()
    await state.set_state(SmsAdminState.waiting_threshold)

    current = await settings_service.get_setting("sms_balance_alert_threshold", "5.0")
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text=get_text("adm_sms_cancel", lang), callback_data="sms_admin_main"))

    text = get_text("adm_sms_threshold_title", lang, current=current)
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=builder.as_markup())


@router.message(StateFilter(SmsAdminState.waiting_threshold))
async def sms_admin_save_threshold(message: Message, state: FSMContext, user=None, **kwargs):
    if not _is_staff_user(user):
        await state.clear()
        return

    lang = await _get_admin_lang(message.from_user.id)
    try:
        threshold = Decimal(message.text.strip())  # [CRIT-3 FIX]
        if threshold < 0:
            raise ValueError("Threshold must be >= 0")
    except (ValueError, IndexError):
        await message.answer(get_text("adm_sms_invalid_threshold", lang))
        return

    await settings_service.set_setting("sms_balance_alert_threshold", str(threshold), admin_id=message.from_user.id)
    await state.clear()
    # [NAV-CAT v3.0 / المرحلة 5 — 5.17/P-73] رسالة الإتمام بلوحة رجوع.
    _back_kb = InlineKeyboardBuilder().row(InlineKeyboardButton(
        text=get_text("btn_back", lang), callback_data="sms_admin_main")).as_markup()
    await message.answer(
        get_text("adm_sms_threshold_saved", lang, threshold=threshold),
        reply_markup=_back_kb,
        parse_mode="HTML"
    )


# ── التقارير الإحصائية ──────────────────────────────────────────────────────

@router.callback_query(F.data == "sms_admin_stats")
async def sms_admin_stats(callback: CallbackQuery, user=None, **kwargs):
    if not _is_staff_user(user):
        from config.settings import DEFAULT_LANGUAGE
        await callback.answer(get_text("err_unauthorized", DEFAULT_LANGUAGE), show_alert=True)
        return
    lang = await _get_admin_lang(callback.from_user.id)
    await callback.answer()

    now         = datetime.now(timezone.utc)
    day_start   = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    async with db_manager.get_session() as session:
        # [M-02] الإيراد والتكلفة تُحسب من COMPLETED فقط
        day_q = await session.execute(
            select(
                func.count(SmsOrder.id).label("total"),
                func.sum(SmsOrder.price_cents).filter(SmsOrder.status == "COMPLETED").label("revenue"),
                func.sum(SmsOrder.cost_cents).filter(SmsOrder.status == "COMPLETED").label("cost"),
            ).where(SmsOrder.created_at >= day_start)
        )
        day = day_q.one()

        day_success_r = await session.execute(
            select(func.count(SmsOrder.id)).where(
                SmsOrder.created_at >= day_start,
                SmsOrder.status == "COMPLETED"
            )
        )
        day_success = day_success_r.scalar() or 0

        month_q = await session.execute(
            select(
                func.count(SmsOrder.id).label("total"),
                func.sum(SmsOrder.price_cents).filter(SmsOrder.status == "COMPLETED").label("revenue"),
                func.sum(SmsOrder.cost_cents).filter(SmsOrder.status == "COMPLETED").label("cost"),
            ).where(SmsOrder.created_at >= month_start)
        )
        month = month_q.one()

    day_total    = day.total or 0
    day_rev      = (day.revenue or 0) / 100
    day_cost     = (day.cost or 0) / 100
    day_profit   = day_rev - day_cost
    month_total  = month.total or 0
    month_rev    = (month.revenue or 0) / 100
    month_cost   = (month.cost or 0) / 100
    month_profit = month_rev - month_cost

    sep = "━━━━━━━━━━━━━━━━━━━━━"
    # كل النصوص عبر get_text
    text = (
        f"{get_text('adm_sms_stats_title', lang)}\n"
        f"{get_text('adm_sms_today', lang)}\n"
        f"{get_text('adm_sms_orders',  lang, total=day_total)}\n"
        f"{get_text('adm_sms_success', lang, success=day_success, failed=day_total - day_success)}\n"
        f"{get_text('adm_sms_revenue', lang).format(rev=day_rev)}\n"
        f"{get_text('adm_sms_cost',    lang).format(cost=day_cost)}\n"
        f"{get_text('adm_sms_profit',  lang).format(profit=day_profit)}\n"
        f"{sep}\n"
        f"{get_text('adm_sms_month', lang)}\n"
        f"{get_text('adm_sms_orders',  lang, total=month_total)}\n"
        f"{get_text('adm_sms_revenue', lang).format(rev=month_rev)}\n"
        f"{get_text('adm_sms_cost',    lang).format(cost=month_cost)}\n"
        f"{get_text('adm_sms_profit',  lang).format(profit=month_profit)}\n"
    )

    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text=get_text("adm_sms_btn_back_short", lang), callback_data="sms_admin_main"))
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=builder.as_markup())
