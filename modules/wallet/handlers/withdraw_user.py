"""modules/wallet/handlers/withdraw_user.py — رحلة سحب المستخدم
[PLAN_TSA v2.0 / PHASE_18 — 18-و / ADR-0025].

الشاشات (خطة §10-و):
  U-1 مدخل السحب (wd_title + wd_intro — الحدود اليومية والتبريد) [💸 شام/
      💸 سيريتيل]
  U-2 المبلغ (wd_enter_amount — نفس حزمة تحققات المبلغ القائمة حرفياً + الحد
      الأدنى للسحب)
  U-3 الوجهة (wd_enter_destination_sham/_syriatel — تحقق تنسيق E11 قبل المتابعة)
  U-4 التأكيد المزدوج (wd_resolve_confirm بالاسم المحلول لشام بارزاً /
      wd_confirm لسيريتيل) — تأكيدك نهائي
  U-5 النتيجة (wd_submitted → wd_completed / wd_failed_refunded /
      wd_status_pending)

FSM: WithdrawState.waiting_for_amount → waiting_for_destination →
waiting_for_confirm (states.py). كل معالج يعيد فحص payout_enabled (الحارس
الفعلي داخل المعالج — عرف OD-2) والطوارئ (الخط الأحمر 19).
"""
from __future__ import annotations

import logging
import re
from decimal import Decimal, InvalidOperation

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from modules.wallet.handlers.states import WithdrawState
from services import payout_service
from services.payout_service import (
    PO_COOLDOWN,
    PO_COMPLETED,
    PO_DAILY_LIMIT,
    PO_FAILED_REFUNDED,
    PO_INSUFFICIENT,
    PO_INVALID_DEST,
    PO_MIN,
    PO_PENDING_APPROVAL,
    PO_PROCESSING,
    PO_RESOLVE_FAILED,
    PayoutResult,
)
from services.settings_service import settings_service
from utils.callback_factories import WalletCallback, WdCallback
from utils.keyboards import get_inline_main_menu
from utils.security import esc
from utils.translations import get_text

router = Router()
logger = logging.getLogger(__name__)

_GSM_RE = re.compile(r"^09\d{8}$")
_ADDR_RE = re.compile(r"^[A-Za-z0-9]{8,64}$")


def _lang_of(user) -> str:
    from config.settings import DEFAULT_LANGUAGE
    return user.language if user and user.language else DEFAULT_LANGUAGE


def _cancel_kb(lang: str):
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text=get_text("btn_cancel", lang),
                                callback_data="wallet:main"))
    return kb.as_markup()


def _fmt(cents) -> str:
    from utils.money import format_cents_as_usd
    return format_cents_as_usd(cents)


@router.callback_query(WdCallback.filter(F.action == "withdraw"))
async def wd_entry(callback: CallbackQuery, callback_data: WdCallback,
                   state: FSMContext, user):
    """[U-1] مدخل السحب — الحارس الفعلي داخل المعالج (payout_enabled +
    الطوارئ — عرف OD-2/الخط الأحمر 19)."""
    lang = _lang_of(user)
    try:
        if await settings_service.is_emergency_stop():
            return await callback.answer(
                get_text("wallet_emergency_stop", lang), show_alert=True)
        if not await settings_service.is_payout_enabled():
            await callback.message.edit_text(get_text("wd_not_enabled", lang))
            await callback.answer()
            return
        await state.clear()
        await state.set_state(WithdrawState.waiting_for_amount)
        await state.update_data(wd_provider=None, wd_amount_cents=None,
                                wd_destination=None, wd_resolved_name=None)
        daily = _fmt(await settings_service.get_payout_daily_limit_cents())
        minimum = _fmt(await settings_service.get_payout_min_cents())
        cooldown = await settings_service.get_payout_cooldown_hours()
        kb = InlineKeyboardBuilder()
        kb.row(InlineKeyboardButton(
            text=get_text("btn_wd_sham", lang),
            callback_data=WdCallback(action="dest_sham").pack()))
        kb.row(InlineKeyboardButton(
            text=get_text("btn_wd_syriatel", lang),
            callback_data=WdCallback(action="dest_syriatel").pack()))
        kb.row(InlineKeyboardButton(
            text=get_text("btn_back", lang),
            callback_data=WalletCallback(action="main").pack()))
        await callback.message.edit_text(
            get_text("wd_title", lang) + "\n\n" +
            get_text("wd_intro", lang, daily=daily, min=minimum,
                     cooldown=cooldown),
            reply_markup=kb.as_markup())
        await callback.answer()
    except Exception as e:
        logger.error("Error in wd_entry: %s", e)
        await callback.answer(get_text("err_generic_short", lang))


@router.callback_query(WdCallback.filter(F.action.in_(["dest_sham", "dest_syriatel"])),
                       WithdrawState.waiting_for_amount)
async def wd_choose_destination(callback: CallbackQuery, callback_data: WdCallback,
                                state: FSMContext, user):
    """[U-1→U-2] اختيار الوسيلة → إدخال المبلغ."""
    lang = _lang_of(user)
    provider = "tsa_sham" if callback_data.action == "dest_sham" else "tsa_syriatel"
    await state.update_data(wd_provider=provider)
    minimum = _fmt(await settings_service.get_payout_min_cents())
    await state.set_state(WithdrawState.waiting_for_amount)
    await callback.message.edit_text(
        get_text("wd_enter_amount", lang, min=minimum),
        reply_markup=_cancel_kb(lang))
    await callback.answer()


@router.message(WithdrawState.waiting_for_amount)
async def wd_amount_step(message: Message, state: FSMContext, user):
    """[U-2] المبلغ — نفس حزمة تحققات المبلغ القائمة حرفياً (علمي/NaN/Inf/
    quantize) + الحد الأدنى للسحب."""
    lang = _lang_of(user)
    try:
        if not await settings_service.is_payout_enabled():
            await state.clear()
            await message.answer(get_text("wd_not_enabled", lang))
            return
        amount_str = message.text.replace('$', '').strip() if message.text else ""
        if 'e' in amount_str.lower():
            await message.answer(get_text('wallet_invalid_amount', lang))
            return
        amount_usd = Decimal(amount_str)
        if amount_usd.is_nan() or amount_usd.is_infinite():
            await message.answer(get_text('wallet_invalid_amount', lang))
            return
        amount_usd = amount_usd.quantize(Decimal("0.01"))
        min_cents = await settings_service.get_payout_min_cents()
        if amount_usd <= 0:
            raise ValueError("Amount must be positive")
        if int(amount_usd * 100) < min_cents:
            await message.answer(get_text(
                "wd_min_amount", lang, min=_fmt(min_cents)))
            return
        await state.update_data(wd_amount_cents=int(amount_usd * 100))
        await state.set_state(WithdrawState.waiting_for_destination)
        data = await state.get_data()
        if data.get("wd_provider") == "tsa_sham":
            await message.answer(
                get_text("wd_enter_destination_sham", lang),
                reply_markup=_cancel_kb(lang))
        else:
            await message.answer(
                get_text("wd_enter_destination_syriatel", lang),
                reply_markup=_cancel_kb(lang))
    except (ValueError, InvalidOperation):
        await message.answer(get_text('wallet_invalid_amount', lang))
    except Exception as e:
        logger.error("Error in wd_amount_step: %s", e)
        await message.answer(get_text('err_generic_short', lang))


@router.message(WithdrawState.waiting_for_destination)
async def wd_destination_step(message: Message, state: FSMContext, user, bot: Bot):
    """[U-3] الوجهة — تحقق تنسيق E11 قبل أي نداء، ثم التأكيد المزدوج
    (الاسم المحلول لشام يُعرض بارزاً — E9: نقطة تحقق مضادة للتحويل الخاطئ)."""
    lang = _lang_of(user)
    try:
        if not await settings_service.is_payout_enabled():
            await state.clear()
            await message.answer(get_text("wd_not_enabled", lang))
            return
        dest = (message.text or "").strip()
        data = await state.get_data()
        provider = str(data.get("wd_provider") or "tsa_sham")
        if provider == "tsa_syriatel":
            if not _GSM_RE.match(dest):
                await message.answer(get_text("wd_invalid_destination", lang))
                return
        else:
            if not _ADDR_RE.match(dest):
                await message.answer(get_text("wd_invalid_destination", lang))
                return
        await state.update_data(wd_destination=dest)
        cents = int(data.get("wd_amount_cents") or 0)

        if provider == "tsa_sham":
            # E9: resolve قبل التأكيد — فشل الحل يمنع التقدم بلا تخمين
            from services.tsa_transfers import get_tsa_transfers
            try:
                recipient = await get_tsa_transfers().resolve_sham_recipient(dest)
            except Exception as exc:
                logger.error("WD: فشل resolve شام: %s", exc)
                recipient = None
            if recipient is None:
                await message.answer(get_text("wd_invalid_destination", lang))
                return
            await state.update_data(wd_resolved_name=recipient.name)
            text = get_text(
                "wd_resolve_confirm", lang, name=esc(recipient.name),
                address=esc(dest), amount=_fmt(cents))
        else:
            text = get_text("wd_confirm", lang, gsm=esc(dest), amount=_fmt(cents))
        kb = InlineKeyboardBuilder()
        kb.row(InlineKeyboardButton(
            text=get_text("btn_wd_confirm", lang),
            callback_data=WdCallback(action="confirm").pack()))
        kb.row(InlineKeyboardButton(
            text=get_text("btn_cancel", lang),
            callback_data=WalletCallback(action="main").pack()))
        await state.set_state(WithdrawState.waiting_for_confirm)
        await message.answer(text, reply_markup=kb.as_markup(), parse_mode="HTML")
    except Exception as e:
        logger.error("Error in wd_destination_step: %s", e)
        await message.answer(get_text('err_generic_short', lang))


@router.callback_query(WdCallback.filter(F.action == "confirm"),
                       WithdrawState.waiting_for_confirm)
async def wd_confirm_execute(callback: CallbackQuery, state: FSMContext,
                             user, bot: Bot):
    """[U-4→U-5] التأكيد النهائي → تنفيذ الرحلة الذرية (18-هـ).

    [V9-FIN-3] حارس الضغطة المزدوجة: الحالة تُمسح **قبل** التنفيذ لا بعده —
    نداءا كولباك متزامنان (تأخير تيليغرام/ضغط مزدوج) كانا كليهما يعبران
    فلتر الحالة وينفذان request_withdrawal مرتين = خصم مزدوج وطلبا سحب
    اثنين. الآن: الثاني لا يجد الحالة فلا يُنفَّذ (المسح deterministic بلا
    Redis — أقوى من حارس IdempotencyFail-open)."""
    lang = _lang_of(user)
    try:
        data = await state.get_data()
        provider = str(data.get("wd_provider") or "")
        destination = str(data.get("wd_destination") or "")
        cents = int(data.get("wd_amount_cents") or 0)
        if not provider or not destination or cents <= 0:
            await state.clear()
            await callback.answer(get_text("err_generic_short", lang))
            return
        # [V9-FIN-3] المسح قبل التنفيذ — الضغطة الثانية لا تلتقط المعالج
        await state.clear()
        result: PayoutResult = await payout_service.request_withdrawal(
            user, provider, destination, cents, bot=bot)
        if result.outcome in (PO_COMPLETED, PO_PENDING_APPROVAL, PO_FAILED_REFUNDED,
                              PO_PROCESSING):
            if result.outcome == PO_PENDING_APPROVAL:
                text = get_text("wd_status_pending", lang, id=result.wd_id)
            else:
                text = get_text("wd_submitted", lang, id=result.wd_id)
            await callback.message.edit_text(
                text, reply_markup=get_inline_main_menu(user.role, user.language))
            await callback.answer()
            return
        if result.outcome == PO_COOLDOWN:
            hours = result.detail or await settings_service.get_payout_cooldown_hours()
            await callback.answer(
                get_text("wd_cooldown_wait", lang, hours=hours), show_alert=True)
            return
        if result.outcome == PO_DAILY_LIMIT:
            await callback.answer(
                get_text("wd_daily_limit", lang, limit=_fmt(result.detail)),
                show_alert=True)
            return
        if result.outcome == PO_MIN:
            await callback.answer(
                get_text("wd_min_amount", lang, min=_fmt(result.detail)),
                show_alert=True)
            return
        if result.outcome in (PO_INVALID_DEST, PO_RESOLVE_FAILED):
            await callback.answer(
                get_text("wd_invalid_destination", lang), show_alert=True)
            return
        if result.outcome == PO_INSUFFICIENT:
            await callback.answer(
                get_text("wallet_insufficient_balance", lang), show_alert=True)
            return
        await callback.answer(get_text("wd_not_enabled", lang), show_alert=True)
    except Exception as e:
        logger.error("Error in wd_confirm_execute: %s", e)
        await callback.answer(get_text("err_generic_short", lang))
