"""modules/wallet/handlers/deposit_crypto.py — رحلة إيداع USDT بنموذج TXID
[V18 / PHASE_4 / D-7 / D-10 / D-22] — إعادة بناء كاملة.

النموذج القديم (white-label + webhook) هُدم (O-4). الرحلة الجديدة **تُبنى
كاملة الآن وتقودها القدرات حصراً** (D-22): على TSA القدرة فارغة → الزر
لا يظهر إطلاقاً (حارس د-5) · تعمل فور تفعيل مزوّد يملك
crypto_txid_networks بلا أي سطر كود جديد — تُبرهن بالفيك في الاختبارات
(حارس د-1..د-3).

الشاشات (خطة PHASE_4-ب):
  T-1  اختيار الشبكة — أزرار من provider.capabilities.crypto_txid_networks
       (TRC20 ثم BEP20 — §4.2) — **لا قائمة ثابتة في الكود**
  T-2  بطاقة العنوان الثابت (KV payment_usdt_address_{NETWORK} — يضبطه
       الأدمن) + تحذير «أرسل USDT على شبكة {الشبكة} حصراً ثم أدخل رقم
       العملية»
  T-3  إدخال TXID (FSM): تطبيع 0x/تقليم/تحقق 64 Hex (د-2) — ثلاث محاولات
       فاشلة → إلغاء ودعم. لا مدخل آخر.
  T-4  التحقق عبر deposit_crypto_service.verify_usdt_txid → شاشات النتيجة
       (لم تصل بعد + زر إعادة · ائتمان/ظل/غموض/ازدواج).

لا كولباك قديم معلق: أزرار depcry/tsa_net القديمة ميتة مع الرحلة القديمة
(الصيد العام legacy_buttons/fallback_buttons يلتقطها برسالة انتهاء
الصلاحية القائمة — سلوك V16 للمتقاعد نفسه).
"""
from __future__ import annotations

import logging
from aiogram import F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from modules.wallet.handlers.states import DepositState
from services.settings_service import settings_service
from utils.callback_factories import TsaNetCallback, TxidCopyCallback
from utils.security import esc
from utils.translations import get_text

router = Router()
logger = logging.getLogger(__name__)

# د-2: الحد الأقصى لمحاولات إدخال TXID الفاشلة قبل الإلغاء
_MAX_TXID_ATTEMPTS = 3


def _lang_of(user) -> str:
    from config.settings import DEFAULT_LANGUAGE
    return user.language if user and user.language else DEFAULT_LANGUAGE


def _cancel_kb(lang: str):
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text=get_text("btn_cancel", lang),
                                callback_data="wallet:main"))
    return kb.as_markup()


async def _active_networks() -> tuple[str, ...]:
    """الشبكات من قدرات المزوّد النشط حصراً (D-10 — لا قائمة ثابتة)."""
    from services.payments import get_payment_provider
    try:
        provider = await get_payment_provider()
    except (RuntimeError, ValueError):
        return ()
    return tuple(provider.capabilities.crypto_txid_networks or ())


async def show_crypto_networks(method, callback: CallbackQuery,
                               state: FSMContext, user) -> None:
    """[T-1] مدخل رحلة TXID — لا يُستدعى أصلاً إلا بقدرة غير فارغة
    (التوجيه في wallet.deposit_step2 يفحص القدرة أولاً — د-5)."""
    lang = _lang_of(user)
    if await settings_service.is_emergency_stop():
        await callback.answer(get_text("wallet_emergency_stop", lang),
                              show_alert=True)
        return
    networks = await _active_networks()
    if not networks:
        # حارس مزدوج (القدرة فارغة): لا رحلة — يدوي (fail-closed D-10)
        logger.warning("TXID: show_crypto_networks بقدرة فارغة — توجيه يدوي")
        from modules.wallet.handlers.wallet import render_manual_journey
        return await render_manual_journey(
            callback, state, user, method, notice=True)
    kb = InlineKeyboardBuilder()
    for net in networks:
        kb.row(InlineKeyboardButton(
            text=get_text("txid_net_btn", lang, network=net),
            callback_data=TsaNetCallback(network=net).pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang), callback_data="wallet:main"))
    await state.update_data(
        tsa_path="crypto_txid", method_id=getattr(method, "id", None),
        method_name=method.name, txid_attempt=0, tsa_network=None)
    await state.set_state(DepositState.waiting_for_network)
    await callback.message.edit_text(
        get_text("txid_intro", lang),
        reply_markup=kb.as_markup())
    await callback.answer()


@router.callback_query(TsaNetCallback.filter(), DepositState.waiting_for_network)
async def crypto_network_chosen(callback: CallbackQuery,
                                callback_data: TsaNetCallback,
                                state: FSMContext, user):
    """[T-1→T-2] الشبكة اختيرت (من قدرات المزوّد) → بطاقة العنوان الثابت."""
    lang = _lang_of(user)
    data = await state.get_data()
    if data.get("tsa_path") != "crypto_txid":
        raise SkipHandler  # رحلة white-label القديمة ماتت — لا معالج آخر
    network = str(callback_data.network or "").strip().upper()
    networks = await _active_networks()
    if network not in networks:
        await callback.answer(get_text("err_generic_short", lang))
        return
    address = await settings_service.get_payment_usdt_address(network)
    if not address:
        # عقد صدق V12: عنوان غير مضبوط = الرحلة غير جاهزة أصلاً
        await callback.message.edit_text(
            get_text("txid_not_ready", lang),
            reply_markup=_cancel_kb(lang), parse_mode="HTML")
        await callback.answer()
        return
    await state.update_data(tsa_network=network, txid_address=address)
    await state.set_state(DepositState.waiting_for_tx_id)
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text=get_text("btn_copy_addr", lang),
        callback_data=TxidCopyCallback(network=network).pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang), callback_data="wallet:main"))
    await callback.message.edit_text(
        get_text("txid_address_card", lang,
                 network=esc(network), address=esc(address)) + "\n\n" +
        get_text("txid_network_warning", lang, network=esc(network)) + "\n\n" +
        get_text("txid_enter_prompt", lang),
        reply_markup=kb.as_markup(), parse_mode="HTML")
    await callback.answer()


@router.callback_query(TxidCopyCallback.filter())
async def crypto_copy_address(callback: CallbackQuery,
                              callback_data: TxidCopyCallback, user):
    """زر نسخ العنوان — إجابة toast باسم الشبكة (العنوان ليس سراً)."""
    await callback.answer(str(callback_data.network or ""), show_alert=False)


@router.message(DepositState.waiting_for_tx_id)
async def crypto_txid_step(message: Message, state: FSMContext, user, bot=None):
    """[T-3] إدخال TXID → [T-4] التحقق عبر المحرك (لا صف قبل نتيجة موجودة).

    ثلاث محاولات إدخال فاشلة → إلغاء + دعم (نمط الرحلات القائمة).
    """
    lang = _lang_of(user)
    data = await state.get_data()
    if data.get("tsa_path") != "crypto_txid":
        raise SkipHandler  # المساران التلقائي/اليدوي يعملان كما هما
    network = str(data.get("tsa_network") or "")

    from services.deposit_crypto_service import normalize_txid
    raw = (message.text or "").strip()
    txid = normalize_txid(raw)
    if txid is None:
        attempt = int(data.get("txid_attempt") or 0) + 1
        if attempt >= _MAX_TXID_ATTEMPTS:
            await state.clear()
            await message.answer(get_text("txid_too_many_invalid", lang),
                                 reply_markup=_cancel_kb(lang))
            return
        await state.update_data(txid_attempt=attempt)
        await message.answer(get_text(
            "txid_invalid", lang, remaining=_MAX_TXID_ATTEMPTS - attempt))
        return

    await message.answer(get_text("txid_verifying", lang))
    from services.deposit_crypto_service import verify_usdt_txid
    try:
        result = await verify_usdt_txid(user, network, txid, bot=bot)
    except Exception as exc:
        logger.error("TXID: فشل غير متوقع في رحلة الزبون: %s", exc,
                     exc_info=True)
        await message.answer(get_text("err_generic_short", lang))
        return

    if result.outcome == "NOT_ARRIVED":
        # لم تصل بعد — لا صف أُنشئ (نص الخطة) — زر إعادة إدخال
        kb = InlineKeyboardBuilder()
        kb.row(InlineKeyboardButton(
            text=get_text("btn_txid_retry", lang),
            callback_data="txidret"))
        kb.row(InlineKeyboardButton(
            text=get_text("btn_cancel", lang), callback_data="wallet:main"))
        await message.answer(get_text("txid_not_arrived", lang),
                             reply_markup=kb.as_markup())
        await state.update_data(txid_retry_txid=txid)
        return
    if result.outcome == "DUP":
        await state.clear()
        await message.answer(get_text("txid_dup", lang))
        return
    if result.outcome == "RATE_LIMITED":
        seconds = int(result.retry_after or 60)
        await message.answer(get_text(
            "tsa_dep_rate_limited", lang, seconds=seconds))
        return
    if result.outcome in ("UNKNOWN", "ERROR"):
        await message.answer(get_text("txid_unknown_retry_later", lang))
        return
    if result.outcome == "AMBIGUOUS":
        await state.clear()
        await message.answer(get_text("txid_ambiguous_user", lang))
        return
    # CREDITTED (بلا ظل) أو SHADOW/OVER_CAP (طابور الأدمن)
    await state.clear()
    amount_usd = (result.final_cents or 0) / 100
    if result.outcome == "CREDITTED":
        await message.answer(get_text(
            "txid_credited", lang, amount=f"{amount_usd:.2f}"))
    else:
        await message.answer(get_text(
            "txid_queued_admin", lang, amount=f"{amount_usd:.2f}"))


@router.callback_query(F.data == "txidret")
async def crypto_txid_retry(callback: CallbackQuery, state: FSMContext, user):
    """زر «إعادة إدخال رقم العملية» بعد «لم تصل بعد» — نفس الشبكة/العنوان."""
    lang = _lang_of(user)
    data = await state.get_data()
    if data.get("tsa_path") != "crypto_txid":
        await callback.answer(get_text("err_generic_short", lang))
        return
    network = str(data.get("tsa_network") or "")
    address = str(data.get("txid_address") or "")
    await state.set_state(DepositState.waiting_for_tx_id)
    await callback.message.edit_text(
        get_text("txid_address_card", lang,
                 network=esc(network), address=esc(address)) + "\n\n" +
        get_text("txid_enter_prompt", lang),
        reply_markup=_cancel_kb(lang), parse_mode="HTML")
    await callback.answer()
