"""
لوحة تحكم الأدمن لوحدة خدمات السوشيال ميديا — SMM Admin Handler

[PHASE_14] نمط modules/sms/handlers/sms_admin.py بعد PHASE_13 (خطة §3.5):
  - راوتر smm_admin + SmmAdminState(waiting_markup, waiting_threshold,
    waiting_api_key).
  - الحرس: _is_staff_user للوحة كلها + _is_super_admin_user حرساً مزدوجاً
    لشاشة المفاتيح (قرار D4).
  - الرجوع من اللوحة → جذر المزودين ProviderCallback(action="root") (D3).
  - مفاتيح API بتدوير بخطوة واحدة: probe (POST balance بعميل مؤقت بمفتاح
    صريح) قبل أي حفظ + reload_credentials على المفردة الحية + AuditLog
    (قرارات D4/D5 من PHASE_13 مطبقة على SMM).
  - التقارير من الحالات المنتهية فقط (COMPLETED+PARTIAL) بإيراد صافٍ بعد
    الاستردادات وتكلفة فعلية من provider_charge_cents.
  - الطلبات النشطة: استرجاع/إكمال يدوي مع AuditLog + ترقيم صفحات (نمط
    ALUU PENDING_PAGE_SIZE).
"""
import logging
import os
from decimal import Decimal
from datetime import datetime, timezone

from aiogram import Router, F
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery, Message, InlineKeyboardButton, InlineKeyboardMarkup,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import select, func

from database.manager import db_manager
from database.models import SmmOrder, User
from modules.smm.services.smmpro import (
    SmmProClient,
    SETTINGS_KEY_SMMPRO_API_KEY,
)
from modules.smm.services.provider_registry import get_all_providers
from services.settings_service import settings_service
from services.permission_service import permission_service
from services.audit_service import audit_service
from utils.translations import get_text
from utils.log_redaction import redact_sensitive as redact
from utils.callback_factories import (
    ProviderCallback, SmmPendingCallback, SmmProviderCallback,
)
from utils.security import esc

logger = logging.getLogger(__name__)
router = Router(name="smm_admin")

# حجم صفحة الطلبات النشطة (نمط ALUU PENDING_PAGE_SIZE)
PENDING_PAGE_SIZE = 8


class SmmAdminState(StatesGroup):
    waiting_markup = State()
    waiting_threshold = State()
    waiting_api_key = State()      # تدوير مفتاح SMM PRO (خطوة واحدة)


# ── دوال الحرس والمساعدات ──────────────────────────────────────────────────

async def _get_admin_lang(user_id: int) -> str:
    try:
        async with db_manager.get_session() as session:
            result = await session.execute(
                select(User.language).where(User.telegram_id == user_id)
            )
            from config.settings import DEFAULT_LANGUAGE
            return result.scalar() or DEFAULT_LANGUAGE
    except Exception:
        from config.settings import DEFAULT_LANGUAGE
        return DEFAULT_LANGUAGE


def _is_staff_user(mw_user) -> bool:
    if mw_user is None:
        return False
    return permission_service.is_staff(mw_user.role)


def _is_super_admin_user(mw_user) -> bool:
    """[قرار D4] حارس مفاتيح القسم — حرس مزدوج: خريطة الوسيط
    (manage_settings) + هذا الفحص داخل المعالج (is_super_admin حصراً)."""
    return mw_user is not None and permission_service.is_super_admin(mw_user.role)


def _mask_api_key(value: str | None) -> str:
    """تقنيع المفتاح للعرض — abcd••••yz (نمط _mask_api_key في sms_admin)."""
    if not value:
        return "—"
    text = str(value)
    if len(text) <= 6:
        return "••••••"
    return f"{text[:4]}••••{text[-2:]}"


async def _current_smm_key_masked() -> str:
    """المفتاح الحالي مقنّعاً: DB المشفرة (smmpro_api_key) ثم env
    (SMMPRO_API_KEY) — نفس ترتيب حل SmmProClient._resolve_api_key."""
    key = None
    enc = await settings_service.get_setting(SETTINGS_KEY_SMMPRO_API_KEY)
    if enc is not None and str(enc).strip():
        try:
            from utils.security import decrypt_value
            key = decrypt_value(str(enc)) or None
        except Exception:
            key = None   # قيمة تالفة — لا تُعرض أبداً
    if not key:
        key = os.getenv("SMMPRO_API_KEY", "").strip() or None
    return _mask_api_key(key)


def _smm_keys_keyboard(lang: str) -> InlineKeyboardMarkup:
    """لوحة شاشة المفاتيح — تدوير + رجوع للوحة القسم."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("adm_smm_keys_rotate_btn", lang),
        callback_data="smm_admin_keys_rotate"))
    builder.row(InlineKeyboardButton(
        text=get_text("adm_smm_keys_cancel", lang), callback_data="smm_admin_main"))
    return builder.as_markup()


def _smm_keys_cancel_keyboard(lang: str) -> InlineKeyboardMarkup:
    """لوحة إلغاء إدخال المفتاح أثناء FSM."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("adm_smm_keys_cancel", lang), callback_data="smm_admin_keys"))
    return builder.as_markup()


# ── الشاشة الرئيسية للوحة القسم ────────────────────────────────────────────

# [NAV-CAT v3.0 / المرحلة 5 — 5.10/P-08] مسار ثانٍ: صف المزود في جذر لوحة
# المزودين (SmmProviderCallback بadmin=1) يفتح هذه اللوحة مباشرة.
@router.callback_query(SmmProviderCallback.filter(F.admin == 1))
@router.callback_query(F.data == "smm_admin_main")
async def smm_admin_main(callback: CallbackQuery, state: FSMContext = None,
                         user=None, **kwargs):
    if not _is_staff_user(user):
        from config.settings import DEFAULT_LANGUAGE
        await callback.answer(get_text("err_unauthorized", DEFAULT_LANGUAGE),
                              show_alert=True)
        return
    # [NAV-CAT v3.0 / المرحلة 5 — 5.12-و/P-66] وجهة أزرار الإلغاء/الرجوع
    # تمسح حالة الأدمن قبل العرض — «الإلغاء» من شاشة الهامش ثم كتابة «50»
    # كان يغيّر هامش ربح المتجر كله بصمت.
    if state is not None:
        from utils.state_hygiene import admin_cancel_clear
        await admin_cancel_clear(state)
    lang = await _get_admin_lang(callback.from_user.id)
    await callback.answer()

    # أرصدة كل مزوّدي SMM (فشل مزوّد → N/A — لا كسر اللوحة)
    providers = get_all_providers()
    balance_lines = []
    for p_id, provider in providers.items():
        display = getattr(provider, "display_name", p_id)
        try:
            balance = await provider.get_balance()
            balance_lines.append(f"  • {display}: {balance:.2f}$")
        except Exception as e:
            logger.warning(f"smm_admin_main: failed to fetch balance for {p_id}: {e}")
            balance_lines.append(f"  • {display}: N/A")
    if len(balance_lines) == 1:
        balance_str = balance_lines[0].split(": ", 1)[1] if ": " in balance_lines[0] else "N/A"
    else:
        balance_str = "\n" + "\n".join(balance_lines)

    multiplier = await settings_service.get_setting("smm_profit_multiplier", "2.0")
    fixed_fee_cents = int(await settings_service.get_setting("smm_fixed_fee_cents", "0") or 0)
    is_enabled = (await settings_service.get_setting("smm_enabled", "true") or "true").lower() != "false"
    threshold = await settings_service.get_setting("smm_balance_alert_threshold", "5.0")

    toggle_cb = "smm_admin_disable" if is_enabled else "smm_admin_enable"
    status_str = get_text("adm_smm_status_enabled" if is_enabled
                          else "adm_smm_status_disabled", lang)
    toggle_text = get_text("adm_smm_btn_disable" if is_enabled
                           else "adm_smm_btn_enable", lang)

    # [HOTFIX-3] الهامش يُعرض بالنسبة المئوية المكافئة + مثال سعر بيع فعلي —
    # «معامل 2.0» وحدها لم تكن مفهومة (تقرير الإطلاق: «نسبة الأرباح لا تُطبّق»).
    try:
        mult_dec = Decimal(str(multiplier))
    except Exception:
        mult_dec = Decimal("2.0")
    if mult_dec < Decimal("1.0"):
        mult_dec = Decimal("1.0")
    # عرض نظيف بلا أصفار ذيلية (normalize يكتب 1E+1 لـ10 — نتجنبه)
    mult_display = format(mult_dec, "f").rstrip("0").rstrip(".") or "1"
    profit_pct = (mult_dec - Decimal("1")) * Decimal("100")
    example_sell = (Decimal("1.00") * mult_dec
                    + Decimal(fixed_fee_cents) / Decimal("100"))
    # [HOTFIX-4] التمهيد في متغيرات قبل f-strings — النص متعدد الأسطر داخل
    # f-string صياغة غير صالحة على Python 3.11 (صورة الإنتاج) وتُسقط البوت
    # بـ SyntaxError عند الاستيراد (صالح فقط على 3.12+ — لا نستخدمه هنا).
    pct_display = f"{profit_pct:.0f}"
    fee_display = f"{fixed_fee_cents / 100:.2f}"
    example_display = f"{example_sell:.2f}"

    text = (
        f"{get_text('adm_smm_admin_main_title', lang)}\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"{get_text('adm_smm_status', lang, status=status_str)}\n"
        f"{get_text('adm_smm_balance', lang, balance=balance_str)}\n"
        f"{get_text('adm_smm_multiplier', lang, mult=mult_display, pct=pct_display)}\n"
        f"{get_text('adm_smm_fixed_fee', lang, fee=fee_display)}\n"
        f"{get_text('adm_smm_margin_example', lang, example=example_display)}\n"
        f"{get_text('adm_smm_threshold', lang, threshold=threshold)}\n"
    )

    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text=toggle_text, callback_data=toggle_cb))
    # [قرار D4] مفاتيح API — SUPER_ADMIN حصراً (حرس مزدوج)
    if _is_super_admin_user(user):
        builder.row(InlineKeyboardButton(
            text=get_text("adm_smm_keys_btn", lang),
            callback_data="smm_admin_keys"))
    builder.row(InlineKeyboardButton(text=get_text("adm_smm_btn_markup", lang),
                                     callback_data="smm_admin_set_markup"))
    builder.row(InlineKeyboardButton(text=get_text("adm_smm_btn_threshold", lang),
                                      callback_data="smm_admin_set_threshold"))
    builder.row(InlineKeyboardButton(text=get_text("adm_smm_btn_stats", lang),
                                      callback_data="smm_admin_stats"))
    builder.row(InlineKeyboardButton(text=get_text("adm_smm_btn_pending", lang),
                                      callback_data="smm_admin_pending"))
    # [قرار D3] الرجوع → جذر المزودين
    builder.row(InlineKeyboardButton(
        text=get_text("adm_smm_btn_back", lang),
        callback_data=ProviderCallback(action="root").pack()))

    await callback.message.edit_text(text, parse_mode="HTML",
                                     reply_markup=builder.as_markup())


# ── تفعيل/تعطيل القسم ──────────────────────────────────────────────────────

@router.callback_query(F.data.in_({"smm_admin_enable", "smm_admin_disable"}))
async def smm_toggle(callback: CallbackQuery, user=None, **kwargs):
    if not _is_staff_user(user):
        from config.settings import DEFAULT_LANGUAGE
        await callback.answer(get_text("err_unauthorized", DEFAULT_LANGUAGE),
                              show_alert=True)
        return
    enable = callback.data == "smm_admin_enable"
    await settings_service.set_setting("smm_enabled",
                                       "true" if enable else "false",
                                       admin_id=callback.from_user.id)
    lang = await _get_admin_lang(callback.from_user.id)
    state_str = get_text("adm_smm_status_enabled" if enable
                         else "adm_smm_status_disabled", lang)
    await callback.answer(get_text("smm_toggle_answer", lang) +
                          f" — {state_str}", show_alert=False)
    await smm_admin_main(callback, user=user)


# ── هامش الربح (كولباك + رسالة FSM) ──────────────────────────────────────

@router.callback_query(F.data == "smm_admin_set_markup")
async def smm_admin_set_markup(callback: CallbackQuery, state: FSMContext,
                               user=None, **kwargs):
    if not _is_staff_user(user):
        from config.settings import DEFAULT_LANGUAGE
        await callback.answer(get_text("err_unauthorized", DEFAULT_LANGUAGE),
                              show_alert=True)
        return
    lang = await _get_admin_lang(callback.from_user.id)
    await callback.answer()
    await state.set_state(SmmAdminState.waiting_markup)
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("adm_smm_btn_back_short", lang),
        callback_data="smm_admin_main"))
    await callback.message.edit_text(
        get_text("adm_smm_markup_title", lang),
        parse_mode="HTML", reply_markup=builder.as_markup())


@router.message(StateFilter(SmmAdminState.waiting_markup))
async def smm_admin_save_markup(message: Message, state: FSMContext,
                                user=None, **kwargs):
    """[HOTFIX-3] حفظ هامش الربح — ثلاث صيغ إدخال:

    1. نسبة مئوية بسيطة: ``30`` أو ``30%`` أو ``30.5`` → معامل ×1.30
       (هذه الصيغة الأساسية — «نسبة الربح» بلغة صاحب المتجر).
    2. معامل عشري (توافق خلفي): ``1.5`` → ×1.5.
    3. متقدمة: ``1.5 0.25`` → المعامل ×1.5 + رسوم ثابتة 0.25$ (تُخزن
       بالسنتات في smm_fixed_fee_cents).

    القاعدة الفاصلة بين الصيغتين 1 و2 (توافق خلفي كامل مع الصيغة القديمة):
    القيمة العشرية 1.0 ≤ v ≤ 10 معامل (``1.5`` → ×1.5 كما كانت الصيغة
    القديمة تماماً)؛ أي قيمة أخرى (عدد صحيح، منتهية بـ %، أو عشرية > 10)
    نسبة مئوية (``30`` / ``30%`` / ``30.5`` → ×1.305).
    """
    if not _is_staff_user(user):
        await state.clear()
        return
    lang = await _get_admin_lang(message.from_user.id)
    parts = (message.text or "").strip().split()
    try:
        if len(parts) > 1:
            # صيغة متقدمة: MULTIPLIER FIXED_FEE_USD (مثال 1.5 0.25)
            multiplier = Decimal(parts[0])
            fee_usd = Decimal(parts[1])
            if multiplier < Decimal("1.0"):
                raise ValueError("Multiplier must be >= 1.0")
            if fee_usd < 0:
                raise ValueError("Fee must be >= 0")
            fixed_fee_cents = int((fee_usd * 100).quantize(Decimal("1")))
            if fixed_fee_cents < 0:
                raise ValueError("Fee cents must be >= 0")
        else:
            raw = parts[0].rstrip("٪%").strip() if parts else ""
            fixed_fee_cents = 0
            if not raw:
                raise ValueError("empty input")
            value = Decimal(raw.replace(",", "."))
            if "." in raw or "," in raw:
                if Decimal("1.0") <= value <= Decimal("10"):
                    # توافق خلفي: المعامل العشري القديم (1.5 → ×1.5)
                    multiplier = value
                elif value > Decimal("10"):
                    # عشرية > 10: نسبة مئوية (30.5 → ×1.305)
                    multiplier = Decimal("1") + value / Decimal("100")
                else:
                    raise ValueError("below 1.0 multiplier")
            else:
                # عدد صحيح: نسبة مئوية بسيطة (30 → ×1.30)
                if value <= 0 or value > Decimal("10000"):
                    raise ValueError("Percent out of range")
                multiplier = Decimal("1") + value / Decimal("100")
            if multiplier < Decimal("1.0001"):
                raise ValueError("Multiplier must exceed 1")
    except (ValueError, IndexError, ArithmeticError):
        await message.answer(get_text("adm_smm_invalid_markup", lang))
        return
    # تخزين بصيغة نظيفة بلا أصفار ذيلية: 1.30 لا 1.3000 (Decimal دقة تامة)
    mult_str = format(multiplier, "f").rstrip("0").rstrip(".") or "1"
    await settings_service.set_setting("smm_profit_multiplier", mult_str,
                                       admin_id=message.from_user.id)
    await settings_service.set_setting("smm_fixed_fee_cents", str(fixed_fee_cents),
                                       admin_id=message.from_user.id)
    await state.clear()
    # مثال سعر محسوب (وحدات متسقة — [HOTFIX-3] كان المثال القديم يجمع سنتات
    # مع دولارات فيعرض 130.00$ لخدمة كلفتها 1.00$): كلفتها 100س →
    # ceil(100×mult)+feeس سنتاً ثم تحويل لدولار.
    fee_usd = Decimal(fixed_fee_cents) / Decimal("100")
    from modules.smm.services.smm_service import compute_price_cents
    example_sell_cents = compute_price_cents(100, multiplier, fixed_fee_cents)
    example = (Decimal(example_sell_cents) / Decimal("100")).quantize(Decimal("0.01"))
    profit_pct = (multiplier - Decimal("1")) * Decimal("100")
    # [NAV-CAT v3.0 / المرحلة 5 — 5.17/P-73] رسالة الإتمام بلوحة رجوع
    # للوحة القسم (كانت بلا أزرار).
    _back_kb = InlineKeyboardBuilder().row(InlineKeyboardButton(
        text=get_text("adm_smm_btn_back_short", lang),
        callback_data="smm_admin_main")).as_markup()
    await message.answer(
        get_text("adm_smm_markup_saved", lang,
                 mult=mult_str,
                 pct=f"{profit_pct:.0f}",
                 fee=f"{fee_usd:.2f}",
                 example=f"{example:.2f}"),
        reply_markup=_back_kb,
        parse_mode="HTML")


# ── حد تنبيه الرصيد (كولباك + رسالة FSM) ──────────────────────────────────

@router.callback_query(F.data == "smm_admin_set_threshold")
async def smm_set_alert_threshold(callback: CallbackQuery, state: FSMContext,
                                   user=None, **kwargs):
    if not _is_staff_user(user):
        from config.settings import DEFAULT_LANGUAGE
        await callback.answer(get_text("err_unauthorized", DEFAULT_LANGUAGE),
                              show_alert=True)
        return
    lang = await _get_admin_lang(callback.from_user.id)
    await callback.answer()
    await state.set_state(SmmAdminState.waiting_threshold)
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("adm_smm_btn_back_short", lang),
        callback_data="smm_admin_main"))
    await callback.message.edit_text(
        get_text("adm_smm_threshold_title", lang),
        parse_mode="HTML", reply_markup=builder.as_markup())


@router.message(StateFilter(SmmAdminState.waiting_threshold))
async def smm_admin_save_threshold(message: Message, state: FSMContext,
                                    user=None, **kwargs):
    if not _is_staff_user(user):
        await state.clear()
        return
    lang = await _get_admin_lang(message.from_user.id)
    try:
        threshold = Decimal((message.text or "").strip())
        if threshold < 0:
            raise ValueError("Threshold must be >= 0")
    except (ValueError, ArithmeticError):
        await message.answer(get_text("adm_smm_invalid_threshold", lang))
        return
    await settings_service.set_setting("smm_balance_alert_threshold",
                                        str(threshold),
                                        admin_id=message.from_user.id)
    await state.clear()
    # [NAV-CAT v3.0 / المرحلة 5 — 5.17/P-73] رسالة الإتمام بلوحة رجوع.
    _back_kb = InlineKeyboardBuilder().row(InlineKeyboardButton(
        text=get_text("adm_smm_btn_back_short", lang),
        callback_data="smm_admin_main")).as_markup()
    await message.answer(
        get_text("adm_smm_threshold_saved", lang, threshold=threshold),
        reply_markup=_back_kb,
        parse_mode="HTML")


# ── التقارير الإحصائية (من الحالات المنتهية فقط) ──────────────────────────

@router.callback_query(F.data == "smm_admin_stats")
async def smm_admin_stats(callback: CallbackQuery, user=None, **kwargs):
    if not _is_staff_user(user):
        from config.settings import DEFAULT_LANGUAGE
        await callback.answer(get_text("err_unauthorized", DEFAULT_LANGUAGE),
                              show_alert=True)
        return
    lang = await _get_admin_lang(callback.from_user.id)
    await callback.answer()

    now = datetime.now(timezone.utc)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    # كل الأرقام من الحالات المنتهية فقط (COMPLETED+PARTIAL) — خطة §3.5
    FINISHED = (SmmOrder.status == "COMPLETED") | (SmmOrder.status == "PARTIAL")

    async with db_manager.get_session() as session:
        async def _stats(since):
            q = await session.execute(
                select(
                    func.count(SmmOrder.id),
                    func.sum(SmmOrder.price_cents),
                    func.sum(SmmOrder.refunded_cents),
                    func.sum(SmmOrder.provider_charge_cents),
                ).where(SmmOrder.created_at >= since, FINISHED)
            )
            total, revenue, refunded, cost = q.one()
            total = total or 0
            revenue = revenue or 0
            refunded = refunded or 0
            cost = cost or 0
            return total, revenue - refunded, cost, (revenue - refunded) - cost

        # الطلبات الإجمالية (كل الحالات) للفترة + الفاشلة/الملغاة
        async def _counts(since):
            total_r = await session.execute(
                select(func.count(SmmOrder.id)).where(SmmOrder.created_at >= since))
            total = total_r.scalar() or 0
            finished_r = await session.execute(
                select(func.count(SmmOrder.id)).where(
                    SmmOrder.created_at >= since, FINISHED))
            finished = finished_r.scalar() or 0
            failed_r = await session.execute(
                select(func.count(SmmOrder.id)).where(
                    SmmOrder.created_at >= since,
                    SmmOrder.status.in_(("CANCELLED", "FAILED"))))
            failed = failed_r.scalar() or 0
            return total, finished, failed

        day_total, day_finished, day_failed = await _counts(day_start)
        day_orders, day_net, day_cost, day_profit = await _stats(day_start)
        month_total, month_finished, month_failed = await _counts(month_start)
        month_orders, month_net, month_cost, month_profit = await _stats(month_start)

    sep = "━━━━━━━━━━━━━━━━━━━━━"
    text = (
        f"{get_text('adm_smm_stats_title', lang)}\n"
        f"{get_text('adm_smm_today', lang)}\n"
        f"{get_text('adm_smm_orders', lang, count=day_total)}\n"
        f"{get_text('adm_smm_success', lang, count=day_finished)}\n"
        f"{get_text('adm_smm_failed', lang, count=day_failed)}\n"
        f"{get_text('adm_smm_revenue', lang, amount=f'{day_net / 100:.2f}')}\n"
        f"{get_text('adm_smm_cost', lang, amount=f'{day_cost / 100:.2f}')}\n"
        f"{get_text('adm_smm_profit', lang, amount=f'{day_profit / 100:.2f}')}\n"
        f"{sep}\n"
        f"{get_text('adm_smm_month', lang)}\n"
        f"{get_text('adm_smm_orders', lang, count=month_total)}\n"
        f"{get_text('adm_smm_success', lang, count=month_finished)}\n"
        f"{get_text('adm_smm_failed', lang, count=month_failed)}\n"
        f"{get_text('adm_smm_revenue', lang, amount=f'{month_net / 100:.2f}')}\n"
        f"{get_text('adm_smm_cost', lang, amount=f'{month_cost / 100:.2f}')}\n"
        f"{get_text('adm_smm_profit', lang, amount=f'{month_profit / 100:.2f}')}\n"
    )

    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("adm_smm_btn_back_short", lang),
        callback_data="smm_admin_main"))
    await callback.message.edit_text(text, parse_mode="HTML",
                                     reply_markup=builder.as_markup())


# ── الطلبات النشطة (استرجاع/إكمال يدوي + ترقيم) ──────────────────────────

async def _pending_page_text(page: int, lang: str):
    """بناء شاشة الطلبات النشطة (PENDING/IN_PROGRESS) — الأحدث 8 بصفحة."""
    async with db_manager.get_session() as session:
        base = select(SmmOrder).where(
            SmmOrder.status.in_(("PENDING", "IN_PROGRESS")))
        total_r = await session.execute(
            select(func.count(SmmOrder.id)).where(
                SmmOrder.status.in_(("PENDING", "IN_PROGRESS"))))
        total = total_r.scalar() or 0
        pages = max(1, (total + PENDING_PAGE_SIZE - 1) // PENDING_PAGE_SIZE)
        page = max(0, min(page, pages - 1))
        rows_r = await session.execute(
            base.order_by(SmmOrder.id.desc())
            .offset(page * PENDING_PAGE_SIZE).limit(PENDING_PAGE_SIZE))
        orders = rows_r.scalars().all()
        lines = []
        buttons = []
        now = datetime.now(timezone.utc)
        for o in orders:
            created = o.created_at.replace(tzinfo=timezone.utc) \
                if o.created_at and o.created_at.tzinfo is None else o.created_at
            age_h = (now - created).total_seconds() / 3600 if created else 0
            lines.append(
                f"#{o.id} — {esc(o.service_name)} ×{o.quantity} — "
                f"{o.price_cents / 100:.2f}$ ({age_h:.0f}h)")
            buttons.append((o.id,))
    if not orders:
        return get_text("adm_smm_pending_empty", lang), None, page, pages
    text = (get_text("adm_smm_pending_title", lang, page=page + 1, pages=pages)
            + "\n" + "\n".join(lines))
    return text, buttons, page, pages


def _pending_keyboard(lang: str, buttons, page: int, pages: int):
    """[NAV-CAT v3.0 / المرحلة 5 — 5.15/P-71] الإكمال (الموافقة) والاسترجاع
    (الفعل المالي العكسي) في صفين مستقلين — لا تجاور، والاسترجاع خلف
    شاشة تأكيد (refund → شاشة، refund_go → تنفيذ).

    [V3-N10 FIX 2026-12 / تقرير التدقيق 02 §5-N10] أزرار الأفعال تحمل
    الصفحة الحالية — كانت تصلّبها 0 فتعود شاشات التأكيد والتنفيذ
    والإلغاء دائماً للصفحة الأولى (بخلاف لوحة المزودين الموحدة 5.15
    التي تحفظها)."""
    builder = InlineKeyboardBuilder()
    for (order_id,) in buttons:
        builder.row(
            InlineKeyboardButton(
                text=get_text("adm_smm_pending_complete_btn", lang, id=order_id),
                callback_data=SmmPendingCallback(action="complete",
                                                  order_id=order_id,
                                                  page=page).pack()))
        builder.row(
            InlineKeyboardButton(
                text=get_text("adm_smm_pending_refund_btn", lang, id=order_id),
                callback_data=SmmPendingCallback(action="refund",
                                                  order_id=order_id,
                                                  page=page).pack()))
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(
            text="◀️", callback_data=SmmPendingCallback(
                action="page", page=page - 1).pack()))
    if page < pages - 1:
        nav.append(InlineKeyboardButton(
            text="▶️", callback_data=SmmPendingCallback(
                action="page", page=page + 1).pack()))
    if nav:
        builder.row(*nav)
    builder.row(InlineKeyboardButton(
        text=get_text("adm_smm_btn_back_short", lang),
        callback_data="smm_admin_main"))
    return builder.as_markup()


@router.callback_query(F.data == "smm_admin_pending")
async def smm_admin_pending(callback: CallbackQuery, user=None, **kwargs):
    if not _is_staff_user(user):
        from config.settings import DEFAULT_LANGUAGE
        await callback.answer(get_text("err_unauthorized", DEFAULT_LANGUAGE),
                              show_alert=True)
        return
    lang = await _get_admin_lang(callback.from_user.id)
    await callback.answer()
    text, buttons, page, pages = await _pending_page_text(0, lang)
    markup = _pending_keyboard(lang, buttons or [], page, pages) if buttons else None
    if markup is None:
        builder = InlineKeyboardBuilder()
        builder.row(InlineKeyboardButton(
            text=get_text("adm_smm_btn_back_short", lang),
            callback_data="smm_admin_main"))
        markup = builder.as_markup()
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)


@router.callback_query(SmmPendingCallback.filter(F.action == "page"))
async def smm_admin_pending_page(callback: CallbackQuery,
                                 callback_data: SmmPendingCallback,
                                 user=None, **kwargs):
    if not _is_staff_user(user):
        from config.settings import DEFAULT_LANGUAGE
        await callback.answer(get_text("err_unauthorized", DEFAULT_LANGUAGE),
                              show_alert=True)
        return
    lang = await _get_admin_lang(callback.from_user.id)
    await callback.answer()
    text, buttons, page, pages = await _pending_page_text(callback_data.page, lang)
    markup = _pending_keyboard(lang, buttons or [], page, pages) if buttons else None
    if markup is None:
        builder = InlineKeyboardBuilder()
        builder.row(InlineKeyboardButton(
            text=get_text("adm_smm_btn_back_short", lang),
            callback_data="smm_admin_main"))
        markup = builder.as_markup()
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)


async def _smm_order_amount_cents(order_id: int) -> int | None:
    """مبلغ طلب SMM بالسنتات (لشاشة التأكيد) أو None عند غيابه."""
    async with db_manager.get_session() as session:
        r = await session.execute(
            select(SmmOrder.price_cents).where(SmmOrder.id == order_id))
        return r.scalar_one_or_none()


async def _smm_redraw_pending(callback: CallbackQuery, page: int, lang: str):
    """[NAV-CAT v3.0 / المرحلة 5 — 5.15/P-71] إعادة رسم قائمة الطلبات
    النشطة بعد الحسم — الطلب المعالج كان يبقى بأزراره الحية وضغطه مجدداً
    يعطي «الخدمة غير متاحة»."""
    try:
        text, buttons, page, pages = await _pending_page_text(page, lang)
        markup = _pending_keyboard(lang, buttons or [], page, pages) if buttons else None
        if markup is None:
            builder = InlineKeyboardBuilder()
            builder.row(InlineKeyboardButton(
                text=get_text("adm_smm_btn_back_short", lang),
                callback_data="smm_admin_main"))
            markup = builder.as_markup()
        await callback.message.edit_text(text, parse_mode="HTML",
                                         reply_markup=markup)
    except Exception as exc:  # pragma: no cover — رسالة لم تتغير
        logger.debug("smm pending redraw failed: %s", exc)


@router.callback_query(SmmPendingCallback.filter(F.action == "refund"))
async def smm_admin_pending_refund(callback: CallbackQuery,
                                    callback_data: SmmPendingCallback,
                                    user=None, **kwargs):
    """[NAV-CAT v3.0 / المرحلة 5 — 5.15/P-71] استرجاع يدوي — شاشة تأكيد
    تعرض الطلب والمبلغ قبل التنفيذ (كان تنفيذاً فورياً من أول ضغطة)."""
    if not _is_staff_user(user):
        from config.settings import DEFAULT_LANGUAGE
        await callback.answer(get_text("err_unauthorized", DEFAULT_LANGUAGE),
                              show_alert=True)
        return
    lang = await _get_admin_lang(callback.from_user.id)
    order_id = callback_data.order_id
    # [V3-N10] الصفحة الحالية تُحفظ عبر سلسلة التأكيد (كانت تُفقد → 0).
    cur_page = max(0, int(callback_data.page or 0))
    amount = await _smm_order_amount_cents(order_id)
    if amount is None:
        return await callback.answer(get_text("smm_service_unavailable", lang),
                                     show_alert=True)
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("adm_smm_refund_confirm_btn", lang),
        callback_data=SmmPendingCallback(action="refund_go",
                                         order_id=order_id,
                                         page=cur_page).pack()))
    builder.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        # [V3-N10] زر الإلغاء يعود لصفحة القائمة نفسها (كان دائماً 0).
        callback_data=SmmPendingCallback(action="page",
                                         page=cur_page).pack()))
    await callback.message.edit_text(
        get_text("adm_smm_refund_confirm_text", lang, id=order_id,
                 amount=f"{amount / 100:.2f}"),
        reply_markup=builder.as_markup(), parse_mode="HTML")
    await callback.answer()


@router.callback_query(SmmPendingCallback.filter(F.action == "refund_go"))
async def smm_admin_pending_refund_execute(callback: CallbackQuery,
                                           callback_data: SmmPendingCallback,
                                           user=None, **kwargs):
    """تنفيذ الاسترجاع بعد التأكيد — apply_cancelled بمصدر «أدمن» مع
    AuditLog ثم إعادة رسم القائمة (5.15)."""
    if not _is_staff_user(user):
        from config.settings import DEFAULT_LANGUAGE
        await callback.answer(get_text("err_unauthorized", DEFAULT_LANGUAGE),
                              show_alert=True)
        return
    lang = await _get_admin_lang(callback.from_user.id)
    order_id = callback_data.order_id
    from modules.smm.services.smm_service import smm_service
    refunded = await smm_service.apply_cancelled(order_id, source="أدمن (يدوي)")
    if refunded:
        await audit_service.log_action(
            callback.from_user.id, "SMM_ADMIN_REFUND",
            f"استرجاع يدوي لطلب SMM #{order_id} بمبلغ {refunded} سنتاً")
        await callback.answer(get_text(
            "adm_smm_pending_refunded", lang, id=order_id,
            amount=f"{refunded / 100:.2f}"), show_alert=True)
        # [5.15/P-71] إعادة رسم القائمة بعد الحسم.
        # [V3-N10] بنفس الصفحة التي انطلق منها الفعل (كانت تُصلَّب 0).
        await _smm_redraw_pending(callback,
                                  max(0, int(callback_data.page or 0)), lang)
    else:
        await callback.answer(get_text("smm_service_unavailable", lang),
                              show_alert=True)


@router.callback_query(SmmPendingCallback.filter(F.action == "complete"))
async def smm_admin_pending_complete(callback: CallbackQuery,
                                     callback_data: SmmPendingCallback,
                                     user=None, **kwargs):
    """[NAV-CAT v3.0 / المرحلة 5 — 5.15/P-71] إكمال يدوي — شاشة تأكيد
    تعرض الطلب والمبلغ قبل التنفيذ (كان تنفيذاً فورياً من أول ضغطة)."""
    if not _is_staff_user(user):
        from config.settings import DEFAULT_LANGUAGE
        await callback.answer(get_text("err_unauthorized", DEFAULT_LANGUAGE),
                              show_alert=True)
        return
    lang = await _get_admin_lang(callback.from_user.id)
    order_id = callback_data.order_id
    # [V3-N10] الصفحة الحالية تُحفظ عبر سلسلة التأكيد (كانت تُفقد → 0).
    cur_page = max(0, int(callback_data.page or 0))
    amount = await _smm_order_amount_cents(order_id)
    if amount is None:
        return await callback.answer(get_text("smm_service_unavailable", lang),
                                     show_alert=True)
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("adm_smm_complete_confirm_btn", lang),
        callback_data=SmmPendingCallback(action="complete_go",
                                         order_id=order_id,
                                         page=cur_page).pack()))
    builder.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        # [V3-N10] زر الإلغاء يعود لصفحة القائمة نفسها (كان دائماً 0).
        callback_data=SmmPendingCallback(action="page",
                                         page=cur_page).pack()))
    await callback.message.edit_text(
        get_text("adm_smm_complete_confirm_text", lang, id=order_id,
                 amount=f"{amount / 100:.2f}"),
        reply_markup=builder.as_markup(), parse_mode="HTML")
    await callback.answer()


@router.callback_query(SmmPendingCallback.filter(F.action == "complete_go"))
async def smm_admin_pending_complete_execute(callback: CallbackQuery,
                                             callback_data: SmmPendingCallback,
                                             user=None, **kwargs):
    """تنفيذ الإكمال بعد التأكيد — mark_completed مع provider_charge_cents
    كما هي (للاستخدام عند تعطل API المزوّد نهائياً) ثم إعادة الرسم."""
    if not _is_staff_user(user):
        from config.settings import DEFAULT_LANGUAGE
        await callback.answer(get_text("err_unauthorized", DEFAULT_LANGUAGE),
                              show_alert=True)
        return
    lang = await _get_admin_lang(callback.from_user.id)
    order_id = callback_data.order_id
    # نقرأ provider_charge_cents الحالي إن وُجد ونمرره كما هو
    charge = None
    async with db_manager.get_session() as session:
        r = await session.execute(
            select(SmmOrder.provider_charge_cents).where(SmmOrder.id == order_id))
        charge = r.scalar_one_or_none()
    from modules.smm.services.smm_service import smm_service
    ok = await smm_service.mark_completed(order_id, provider_charge_cents=charge)
    if ok:
        await audit_service.log_action(
            callback.from_user.id, "SMM_ADMIN_COMPLETE",
            f"إكمال يدوي لطلب SMM #{order_id}")
        await callback.answer(get_text(
            "adm_smm_pending_completed", lang, id=order_id), show_alert=True)
        # [5.15/P-71] إعادة رسم القائمة بعد الحسم.
        # [V3-N10] بنفس الصفحة التي انطلق منها الفعل (كانت تُصلَّب 0).
        await _smm_redraw_pending(callback,
                                  max(0, int(callback_data.page or 0)), lang)
    else:
        await callback.answer(get_text("smm_service_unavailable", lang),
                              show_alert=True)


# ── 🔑 مفاتيح API (SUPER_ADMIN حصراً — حرس مزدوج) ─────────────────────────

@router.callback_query(F.data == "smm_admin_keys")
async def smm_admin_keys_view(callback: CallbackQuery, user=None, **kwargs):
    """عرض المفتاح مقنّعاً + زر التدوير — SUPER_ADMIN حصراً (حرس مزدوج)."""
    if not _is_super_admin_user(user):
        from config.settings import DEFAULT_LANGUAGE
        await callback.answer(
            get_text("err_no_permission", DEFAULT_LANGUAGE), show_alert=True)
        return
    lang = await _get_admin_lang(callback.from_user.id)
    await callback.answer()
    masked = await _current_smm_key_masked()
    await callback.message.edit_text(
        get_text("adm_smm_keys_title", lang) + "\n" +
        get_text("adm_smm_keys_current", lang, masked=masked),
        reply_markup=_smm_keys_keyboard(lang),
        parse_mode="HTML")


@router.callback_query(F.data == "smm_admin_keys_rotate")
async def smm_admin_keys_rotate_start(callback: CallbackQuery, state: FSMContext,
                                       user=None, **kwargs):
    """بدء التدوير — خطوة واحدة: استقبال المفتاح ثم probe قبل أي حفظ."""
    if not _is_super_admin_user(user):
        from config.settings import DEFAULT_LANGUAGE
        await callback.answer(
            get_text("err_no_permission", DEFAULT_LANGUAGE), show_alert=True)
        return
    lang = await _get_admin_lang(callback.from_user.id)
    await callback.answer()
    await state.set_state(SmmAdminState.waiting_api_key)
    await callback.message.answer(
        get_text("adm_smm_keys_prompt", lang),
        reply_markup=_smm_keys_cancel_keyboard(lang),
        parse_mode="HTML")


@router.message(StateFilter(SmmAdminState.waiting_api_key))
async def smm_admin_keys_receive_and_verify(message: Message,
                                             state: FSMContext,
                                             user=None, **kwargs):
    """استقبال المفتاح ← probe فوري بعميل مؤقت (POST balance) قبل أي
    حفظ ← كتابة مشفرة Fernet ← reload_credentials على المفردة الحية ←
    AuditLog. لا كتابة شيء عند فشل التحقق (قرار D5)."""
    if not _is_super_admin_user(user):
        await state.clear()
        return
    lang = await _get_admin_lang(message.from_user.id)
    raw = (message.text or "").strip()
    if not raw or len(raw) < 8:
        # إدخال قصير — نبقى في الحالة لإعادة الإرسال
        return await message.answer(get_text("adm_smm_keys_invalid", lang))
    await state.clear()   # لا يبقى المفتاح في الذاكرة بعد هذه النقطة أبداً

    # ── probe قبل أي حفظ — عميل مؤقت بمفتاح صريح ──────────────────────
    probe = SmmProClient(api_key=raw)
    try:
        await probe.get_balance()
    except Exception as exc:
        logger.error("[SMM-KEYS] فشل تحقق مفتاح SMM PRO الجديد: %s", redact(exc))
        return await message.answer(get_text("adm_smm_keys_probe_failed", lang))
    finally:
        try:
            await probe.aclose()
        except Exception:
            pass

    # ── الكتابة المشفرة (Fernet) بعد التحقق + إعادة التحميل ────────────
    from utils.security import encrypt_value
    try:
        ok = await settings_service.set_setting(
            SETTINGS_KEY_SMMPRO_API_KEY, encrypt_value(raw),
            admin_id=message.from_user.id)
        if not ok:
            return await message.answer(get_text("adm_smm_keys_probe_failed", lang))
    except Exception as exc:
        logger.error("[SMM-KEYS] فشل حفظ مفتاح SMM PRO المشفر: %s", redact(exc))
        return await message.answer(get_text("adm_smm_keys_probe_failed", lang))

    # reload_credentials على المفردة الحية (طلبات جديدة فوراً بلا إعادة تشغيل)
    from modules.smm.services.smmpro import smmpro_client
    try:
        await smmpro_client.reload_credentials()
    except Exception as exc:   # pragma: no cover — المحاولة التالية تعيد الحل
        logger.warning("SMM client refresh failed (exception type: %s)",
                       type(exc).__name__)

    await audit_service.log_action(
        message.from_user.id, "SMMPRO_KEY_ROTATED",
        "تدوير مفتاح SMM PRO (تحقق POST balance قبل الحفظ) — القيمة "
        "مشفرة Fernet، لا تُعرض")
    # [NAV-CAT v3.0 / المرحلة 5 — 5.17/P-73] رسالة الإتمام بلوحة رجوع
    # لشاشة المفاتيح.
    await message.answer(get_text("adm_smm_keys_saved", lang),
                         reply_markup=_smm_keys_keyboard(lang))
