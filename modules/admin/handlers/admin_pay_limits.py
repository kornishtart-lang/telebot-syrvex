"""modules/admin/handlers/admin_pay_limits.py — حدود الدفع التلقائي
[V15 — طلب المالك 2026-12-06: «الحد الأدنى للتلقائي يحتاج تعديل — قبول
0.1$ لأتمكن من تجربة السريتيل كاش بنفسي»]. [V18/PHASE_1/O-1] قسم تفعيل
السحب حُذف نهائياً مع ميزة السحب («ما فائدة طوابير السحب؟» حُسم بالإزالة).

فُصل موديولاً شقيقاً احتراماً لحد الـ500 سطر (نمط admin_pay_accounts —
V10-SPLIT):

  * 🎚️ الحد الأدنى للإيداع التلقائي (KV ``tsa_min_auto_cents`` — منفصل عن
    ``min_deposit`` اليدوي الذي لا يُمسّ إطلاقاً بطلب صريح من المالك):
    شاشة تعرض القيمة الحالية + FSM إدخال بالدولار (0.10..10000) + AuditLog.
    يقرؤه deposit_auto في مسارَي ل.س و$ معاً.
"""
from __future__ import annotations

import logging
from decimal import Decimal, InvalidOperation

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from services.settings_service import settings_service
from utils.callback_factories import TsaAdminCallback
from utils.translations import get_text

router = Router()
logger = logging.getLogger(__name__)


def _lang_of(user) -> str:
    from config.settings import DEFAULT_LANGUAGE
    return user.language if user and user.language else DEFAULT_LANGUAGE


class TsaLimitsState(StatesGroup):
    """[V15-MIN-AUTO] FSM قصير العمر لإدخال الحد الأدنى التلقائي بالدولار."""
    waiting_min_auto = State()


# ── 🎚️ الحد الأدنى للإيداع التلقائي ────────────────────────────────────────

@router.callback_query(TsaAdminCallback.filter(F.action == "min_auto"))
async def tsa_min_auto_screen(callback: CallbackQuery, callback_data: TsaAdminCallback,
                              user, state: FSMContext = None):
    """شاشة الحد الأدنى التلقائي: القيمة الحالية + مثال بالمكافئ بالليرة +
    دعوة الإدخال بالدولار (0.10..10000) — الحد الأدنى اليدوي لا يُدار هنا
    (يُدار من إعداداته القائمة كما هو — طلب المالك الصريح)."""
    lang = _lang_of(user)
    cents = await settings_service.get_tsa_min_auto_cents()
    usd = Decimal(cents) / Decimal("100")
    rate = Decimal(str(await settings_service.get_dollar_rate())) / Decimal("100")
    min_syp = (Decimal(cents) * rate / Decimal("100")).quantize(Decimal("1"))
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text=get_text("tsaadm_min_auto_input_btn", lang),
        callback_data=TsaAdminCallback(action="min_auto_input").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=TsaAdminCallback(action="main").pack()))
    await callback.message.edit_text(
        get_text("tsaadm_min_auto_title", lang) + "\n\n" +
        get_text("tsaadm_min_auto_current", lang,
                 usd=f"{usd:.2f}", syp=f"{min_syp:,.0f}") + "\n\n" +
        get_text("tsaadm_min_auto_help", lang),
        reply_markup=kb.as_markup(), parse_mode="HTML")
    await callback.answer()


@router.callback_query(TsaAdminCallback.filter(F.action == "min_auto_input"))
async def tsa_min_auto_prompt(callback: CallbackQuery, callback_data: TsaAdminCallback,
                              user, state: FSMContext):
    """بدء الإدخال — FSM قصير العمر مع زر إلغاء يمسح فوراً."""
    lang = _lang_of(user)
    await state.set_state(TsaLimitsState.waiting_min_auto)
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data=TsaAdminCallback(action="min_auto").pack()))
    await callback.message.edit_text(
        # [V21.1/FIX-T2 — بلاغ ميداني: «تكود» في الحد الأدنى] القالب
        # tsaadm_min_auto_prompt يحمل <code>0.1</code> — بلا parse_mode
        # تظهر الوسوم خاماً أمام الأدمن (شاشة العرض المجاورة تمررها).
        get_text("tsaadm_min_auto_prompt", lang),
        reply_markup=kb.as_markup(), parse_mode="HTML")
    await callback.answer()


@router.message(TsaLimitsState.waiting_min_auto)
async def tsa_min_auto_save(message: Message, state: FSMContext, user):
    """استقبال الحد بالدولار → سنتات (×100) → KV + قصّ المدى + AuditLog.

    المدى المقبول: $0.10..$10,000 (نفس نطاق القصّ في settings_service —
    قيمة خارج المدى → رسالة إعادة إدخال لا رفض صامت)."""
    lang = _lang_of(user)
    raw = (message.text or "").replace("$", "").strip().replace(",", "")
    await state.clear()
    try:
        usd = Decimal(raw)
    except (InvalidOperation, ValueError):
        usd = None
    if usd is None or usd <= 0 or usd.is_nan() or usd.is_infinite():
        return await message.answer(get_text("tsaadm_min_auto_invalid", lang))
    cents = int((usd * Decimal("100")).quantize(Decimal("1")))
    if cents < 10 or cents > 1_000_000:
        return await message.answer(get_text("tsaadm_min_auto_range", lang))
    await settings_service.set_setting(
        "tsa_min_auto_cents", str(cents), admin_id=user.telegram_id)
    from database.manager import db_manager
    await db_manager.add_audit_log(
        admin_id=user.telegram_id, action="TSA_SETTINGS_UPDATED",
        target_type="TSA", target_id="tsa_min_auto_cents",
        details=f"tsa_min_auto_cents = {cents} (${usd:.2f})")
    await message.answer(get_text("tsaadm_min_auto_saved", lang, usd=f"{usd:.2f}"))
