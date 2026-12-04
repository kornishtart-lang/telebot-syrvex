"""modules/wallet/handlers/deposit_crypto.py — رحلة إيداع USDT كريبتو
[PLAN_TSA v2.0 / PHASE_16 — 16-4].

الشاشات (خطة §8):
  C-1 اختيار الشبكة (tsa_crypto_intro + تحذير tsa_crypto_no_trc20 — لا TRC20
      في TSA أصلاً!) — الشبكات الثلاث حصراً (BEP20/ERC20/SOL حسب OD-6)
  C-2 المبلغ (نفس تحققات القائمة حرفياً)
  C-3 بطاقة العنوان (tsa_crypto_address: العنوان <code>{esc}</code> + المبلغ
      **من الرد** pay_amount لا الطلب + الصلاحية) — بلا زر «تحقق» (لا polling
      API موثق — D11)

CORE-020: صف PENDING يُنشأ ويُقرَّب commit **أولاً** ثم create_white_label
خارج الجلسة. فشل → الصف يبقى PENDING بمرجع NULL (F-17) + order_id=DEP-{id}.
"""
from __future__ import annotations

import logging
from decimal import Decimal, InvalidOperation

from aiogram import F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from database.constants import DepositStatus, TSA_CRYPTO_NETWORKS
from modules.wallet.handlers.states import DepositState
from services.settings_service import settings_service
from services.tsa_client import get_tsa_client
from services.tsa_errors import TsaRateLimitedError
from utils.callback_factories import CryptoDepositCallback, TsaNetCallback
from utils.security import esc
from utils.translations import get_text

router = Router()
logger = logging.getLogger(__name__)


def _lang_of(user) -> str:
    from config.settings import DEFAULT_LANGUAGE
    return user.language if user and user.language else DEFAULT_LANGUAGE


def _cancel_kb(lang: str):
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text=get_text("btn_cancel", lang),
                                callback_data="wallet:main"))
    return kb.as_markup()


async def show_crypto_networks(method, callback: CallbackQuery,
                               state: FSMContext, user) -> None:
    """[C-1 / الخط الأحمر 19] اختيار الشبكة — الطوارئ أولاً؛ الشبكات من
    الثابت TSA_CRYPTO_NETWORKS (يُبنى الزر شرطياً — لا TRC20 أبداً)."""
    lang = _lang_of(user)
    if await settings_service.is_emergency_stop():
        await callback.answer(get_text("wallet_emergency_stop", lang), show_alert=True)
        return
    kb = InlineKeyboardBuilder()
    net_keys = {"BEP20": "tsa_crypto_net_bep20",
                "ERC20": "tsa_crypto_net_erc20",
                "SOL": "tsa_crypto_net_sol"}
    for net in TSA_CRYPTO_NETWORKS:
        kb.row(InlineKeyboardButton(
            text=get_text(net_keys[net], lang),
            callback_data=TsaNetCallback(network=net).pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang), callback_data="wallet:main"))
    await state.update_data(
        tsa_path="crypto", method_id=getattr(method, "id", None),
        method_name=method.name)
    await state.set_state(DepositState.waiting_for_network)
    await callback.message.edit_text(
        get_text("tsa_crypto_intro", lang) + "\n\n" +
        get_text("tsa_crypto_no_trc20", lang),
        reply_markup=kb.as_markup())
    await callback.answer()


@router.callback_query(TsaNetCallback.filter(), DepositState.waiting_for_network)
async def crypto_network_chosen(callback: CallbackQuery,
                                callback_data: TsaNetCallback,
                                state: FSMContext, user):
    """[C-1→C-2] الشبكة اختيرت → إدخال المبلغ (نفس مفتاح القائمة)."""
    lang = _lang_of(user)
    network = str(callback_data.network or "").upper()
    if network not in TSA_CRYPTO_NETWORKS:
        await callback.answer(get_text("err_generic_short", lang))
        return
    await state.update_data(tsa_network=network)
    await state.set_state(DepositState.waiting_for_amount)
    await callback.message.edit_text(
        get_text("wallet_enter_amount", lang),
        reply_markup=_cancel_kb(lang), parse_mode="HTML")
    await callback.answer()


@router.message(DepositState.waiting_for_amount)
async def crypto_amount_step(message: Message, state: FSMContext, user):
    """[C-2→C-3] المبلغ → إنشاء العنوان. نفس تحققات المبلغ القائمة حرفياً؛
    صف PENDING يُنشأ ويُقرَّب commit أولاً ثم النداء **خارج الجلسة** (CORE-020)."""
    data = await state.get_data()
    if data.get("tsa_path") != "crypto":
        raise SkipHandler  # المسار التلقائي/اليدوي يعمل كما هو
    lang = _lang_of(user)
    try:
        amount_str = message.text.replace('$', '').strip() if message.text else ""
        if 'e' in amount_str.lower():
            await message.answer(get_text('wallet_invalid_amount', lang))
            return
        amount_usd = Decimal(amount_str)
        if amount_usd.is_nan() or amount_usd.is_infinite():
            await message.answer(get_text('wallet_invalid_amount', lang))
            return
        amount_usd = amount_usd.quantize(Decimal("0.01"))
        min_deposit_cents = await settings_service.get_min_deposit()
        min_deposit = Decimal(min_deposit_cents) / Decimal("100")
        MAX_DEPOSIT_USD = Decimal("10000")
        if amount_usd <= 0:
            raise ValueError("Amount must be positive")
        if amount_usd > MAX_DEPOSIT_USD:
            await message.answer(get_text('wallet_max_deposit', lang, max_deposit=str(MAX_DEPOSIT_USD)))
            return
        if amount_usd < min_deposit:
            await message.answer(get_text('wallet_min_deposit', lang, min_deposit=str(min_deposit)))
            return

        from database.manager import db_manager
        deposit = await db_manager.get_or_create_auto_deposit(
            user_id=user.telegram_id, provider="tsa_crypto",
            amount_cents=int(amount_usd * 100),
            method_name=str(data.get("method_name") or "USDT"),
            currency="USDT", raw_amount_text=str(amount_usd))

        # CORE-020: النداء خارج الجلسة بعد commit الصف — D17: قص القيم
        network = str(data.get("tsa_network") or "BEP20")
        lifetime = await settings_service.get_tsa_crypto_lifetime_minutes()
        coverage = await settings_service.get_tsa_crypto_underpaid_coverage()
        client = get_tsa_client()
        try:
            wl = await client.create_crypto_white_label(
                Decimal(amount_usd), currency="USDT", network=network,
                order_id=f"DEP-{deposit.id}",  # ≤100 محرف ✓ (D19)
                lifetime_minutes=lifetime,
                under_paid_coverage=coverage)
        except TsaRateLimitedError as exc:
            # F-3: الثواني حرفياً من الرد — الصف يبقى PENDING (F-17)
            await message.answer(get_text(
                "tsa_dep_rate_limited", lang,
                seconds=int(exc.retry_after or 60)))
            return
        except Exception as exc:
            # F-17: فشل الإنشاء → الصف يبقى PENDING بمرجع NULL (إعادة/إلغاء)
            logger.error("TSA: فشل إنشاء عنوان كريبتو: %s", exc)
            await _show_create_failed(message, deposit.id, lang)
            return

        track_id = str(wl.get("track_id") or "")
        address = str(wl.get("crypto_address") or wl.get("address") or "")
        pay_amount = str(wl.get("pay_amount") or amount_usd)
        from datetime import datetime, timedelta, timezone
        expires_at = datetime.now(timezone.utc) + timedelta(minutes=lifetime)
        await db_manager.mark_crypto_fields(
            deposit.id, track_id, address, expires_at, pay_amount)

        # C-3: بطاقة العنوان — المبلغ الدقيق من الرد (لا الطلب)
        kb = InlineKeyboardBuilder()
        kb.row(InlineKeyboardButton(
            text=get_text("btn_tsa_crypto_cancel", lang),
            callback_data=CryptoDepositCallback(
                action="cancel", deposit_id=deposit.id).pack()))
        await message.answer(
            get_text("tsa_crypto_address", lang,
                     minutes=lifetime, address=esc(address),
                     amount=esc(pay_amount), network=esc(network)) +
            "\n\n" + get_text("tsa_crypto_waiting", lang),
            reply_markup=kb.as_markup(), parse_mode="HTML")
        await message.answer(
            get_text("tsa_crypto_no_trc20", lang), parse_mode="HTML")
        await state.clear()
    except (ValueError, InvalidOperation):
        await message.answer(get_text('wallet_invalid_amount', lang))
    except Exception as e:
        logger.error("Error in crypto_amount_step: %s", e)
        await message.answer(get_text('err_generic_short', lang))


async def _show_create_failed(message: Message, deposit_id: int, lang: str):
    """[F-17] فشل إنشاء العنوان: الصف يبقى PENDING بمرجع NULL — زر إعادة
    المحاولة (إدخال مبلغ جديد) + إلغاء الطلب."""
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text=get_text("btn_tsa_retry", lang),
        callback_data=CryptoDepositCallback(
            action="retry", deposit_id=deposit_id).pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_tsa_crypto_cancel", lang),
        callback_data=CryptoDepositCallback(
            action="cancel", deposit_id=deposit_id).pack()))
    await message.answer(
        get_text("tsa_crypto_create_failed", lang),
        reply_markup=kb.as_markup())


@router.callback_query(CryptoDepositCallback.filter(F.action == "retry"))
async def crypto_retry(callback: CallbackQuery, callback_data: CryptoDepositCallback,
                       state: FSMContext, user):
    """[F-17] إعادة المحاولة: العودة لخطوة الشبكة (عنوان جديد)."""
    lang = _lang_of(user)
    from database.manager import db_manager
    deposit = await db_manager.get_pending_deposit(callback_data.deposit_id)
    if not deposit or deposit.status != DepositStatus.PENDING:
        await callback.answer(get_text("err_generic_short", lang))
        return
    await show_crypto_networks(_method_of(deposit), callback, state, user)


def _method_of(deposit):
    class _M:
        id = None
        name = str(getattr(deposit, "method_name", None) or "USDT")
    return _M()


@router.callback_query(CryptoDepositCallback.filter(F.action == "cancel"))
async def crypto_cancel(callback: CallbackQuery, callback_data: CryptoDepositCallback,
                        state: FSMContext, user):
    """[C-3 / 16-4] إلغاء الطلب قبل أي دفعة مرصودة فقط — REJECTED بسبب
    tsa_crypto_cancelled (بعد Paying الزر يرفض بلطف: الدفعة مرصودة)."""
    lang = _lang_of(user)
    from database.constants import DepositStatus
    from database.manager import db_manager
    deposit = await db_manager.get_pending_deposit(callback_data.deposit_id)
    if not deposit or deposit.status != DepositStatus.PENDING:
        await callback.answer(get_text("err_generic_short", lang))
        return
    # بعد رصد دفعة (Paying) لا إلغاء: تُدار من لوحة TSA / الـ webhook
    marker = str(deposit.admin_message or "")
    if marker.startswith("PAYING"):
        await callback.answer(get_text("tsa_crypto_paying", lang), show_alert=True)
        return
    await db_manager.reject_deposit_system(deposit.id, "tsa_crypto_cancelled")
    await callback.message.edit_text(
        get_text("tsa_crypto_cancelled", lang))
    await callback.answer()
