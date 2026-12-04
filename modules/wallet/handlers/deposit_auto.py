"""modules/wallet/handlers/deposit_auto.py — رحلة الإيداع التلقائي (شام/سيريتيل)
[PLAN_TSA v2.0 / PHASE_15 — 15-ج-3/ج-6 · V8-JOURNEY-FIX · V13-CURRENCY-NATIVE].

[V13-CURRENCY-NATIVE — بلاغ المالك 2026-12-04 «العملات!!»]: الزبون كان
يُطالَب بالمبلغ **بالدولار** بينما محفظة سيريتيل ل.س حصراً وشام تقبل
العملتين — فيُجري القسمة العكسية بنفسه (500 ل.س ÷ 155 = 3.2258$!). الآن:
  * سيريتيل كاش: الزبون يُدخل المبلغ **بالليرة السورية** مباشرة
    (50000) — التحويل للدولار داخلي بسعر الصرف المعروض.
  * شام كاش: خطوة **اختيار عملة صريحة** (ل.س/$) قبل المبلغ — شام
    يقبل العملتين (مواصفة TSA §3.3: SYP/USD).
  * تحليل إدخال ل.س متسامح: فاصل الآلاف (50,000 و 50.000) والأرقام
    العربية-الهندية (٥٠٠٠٠) والألفاظ («50000 ليرة») كلها مقبولة.
  **المالية لم تتغير حرفياً:** القيد يقع دوماً على المبلغ **الفعلي** من
  find_tx (verify_and_credit — D13)؛ الادعاء (amount_cents) يبقى مكافئه
  بالدولار للمقارنة (F-10 mismatch) كما كان. صف PENDING يسجّل الآن
  العملة الحقيقية للادعاء (currency=ل.س + raw_amount_text) فترى القناة
  ما ادعاه الزبون فعلاً بعملته.

شاشات المستخدم (خطة §7-ج + V8 + V13):
  S-2 تعليمات المزوّد: سيريتيل = كود العرض فقط (الرقم داخلي للتحقق
      حصراً) + طلب المبلغ بالليرة · شام = الحساب + دعوة اختيار العملة.
  S-2.5 (شام حصراً) اختيار العملة بزرّين (tsa_curr_syp/tsa_curr_usd) —
      أي نص يُجاب بإرشاد الاختيار لا بتجاهل صامت.
  S-3 المبلغ بعملة المحفظة: ل.س → تحويل داخلي بالمكافئ (نفس حدود
      min_deposit/MAX 10000$ القائمة بالمكافئ) · $ → تحققات V8 حرفياً.
  S-4 رقم العملية (يصدّي المبلغ بعملته + المكافئ بالدولار) — حارس
      «أرسل المبلغ أولاً» (8 خانات+) لمسار الدولار حصراً: مبالغ ل.س
      المشروعة تتجاوز 8 خانات بسهولة عند أسعار الصرف الحالية.
  S-5 نتائج التحقق (مصفوفة F-1→F-11 بمفاتيحها الحرفية).

الخطوط الحمراء: الطوارئ يفحص أول شيء (19) · نداء API خارج أي معاملة DB
(CORE-020) · كل عرض خارجي عبر esc() (14) · الفشل → يدوي بنفس الصف PENDING
(g-6: الصورة تلحق بنفس الصف — لا صف جديد) · كل نص عبر get_text().
"""
from __future__ import annotations

import logging
import re
from decimal import (
    ROUND_CEILING,
    ROUND_HALF_UP,
    Decimal,
    InvalidOperation,
)
from typing import Optional

from aiogram import Bot, F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from modules.wallet.handlers.states import DepositState
from services import deposit_auto_service
from services.deposit_auto_service import (
    OUTCOME_COMPLETED,
    OUTCOME_DUP,
    OUTCOME_EUR_MANUAL,
    OUTCOME_NOT_FOUND,
    OUTCOME_NOT_FOUND_FINAL,
    OUTCOME_OLD_TX,
    OUTCOME_OVER_CAP,
    OUTCOME_RATE_LIMITED,
    OUTCOME_REJECTED_CHECK,
    OUTCOME_SHADOW,
    OUTCOME_UPSTREAM,
    AutoVerifyResult,
)
from services.settings_service import settings_service
from utils.security import esc
from utils.translations import get_text

router = Router()
logger = logging.getLogger(__name__)

# S-4: تنظيف رقم العملية (4..64 محرفاً — أرقام وحروف إنجليزية فقط)
_TX_ID_RE = re.compile(r"^[A-Za-z0-9]+$")

# [V13] حدود المبلغ بالليرة السورية: أرقام/كسر عشري فقط (يُرفض العلمي 1e5)
_SYP_RE = re.compile(r"^\d+(?:\.\d+)?$")

# [V13] الأرقام العربية-الهندية والفارسية → لاتينية (٥٠٠٠٠ → 50000)
_DIGIT_MAP = str.maketrans(
    "٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

# [V13] ألفاظ شائعة تُطرد من إدخال المبلغ («50000 ليرة سورية» → 50000)
_SYP_WORDS = ("ل.س", "ل.س.", "ليرة", "ليره", "سورية", "سوريا", "syp", "$")


def _lang_of(user) -> str:
    from config.settings import DEFAULT_LANGUAGE
    return user.language if user and user.language else DEFAULT_LANGUAGE


def _journey_kb(lang: str, with_change_amount: bool = False):
    """[V8-JOURNEY-FIX] إبحار سلس داخل الرحلة: تغيير المبلغ (wallet:amount
    → إعادة شاشة الإدخال حسب المسار) · تغيير الطريقة (wallet:deposit →
    قائمة الطرق القائمة) · إلغاء (wallet:main) — لا زبون عالق أبداً."""
    kb = InlineKeyboardBuilder()
    if with_change_amount:
        kb.row(
            InlineKeyboardButton(
                text=get_text("btn_dep_change_amount", lang),
                callback_data="wallet:amount"),
            InlineKeyboardButton(
                text=get_text("btn_dep_change_method", lang),
                callback_data="wallet:deposit"))
    else:
        kb.row(InlineKeyboardButton(
            text=get_text("btn_dep_change_method", lang),
            callback_data="wallet:deposit"))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data="wallet:main"))
    return kb.as_markup()


def _currency_kb(lang: str):
    """[V13] كيبورد اختيار عملة شام كاش: زرّا العملة + إبحار الرحلة."""
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(
            text=get_text("btn_dep_curr_syp", lang),
            callback_data="tsa_curr_syp"),
        InlineKeyboardButton(
            text=get_text("btn_dep_curr_usd", lang),
            callback_data="tsa_curr_usd"))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_dep_change_method", lang),
        callback_data="wallet:deposit"))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data="wallet:main"))
    return kb.as_markup()


def _looks_like_tx_number(raw: str, digits: int = 8) -> bool:
    """[V8-JOURNEY-FIX] نص يبدو رقم عملية تحويل (خانات رقمية+ فوق العتبة)
    لا مبلغاً بالدولار — أي مبلغ $ مشروع ≤ 10000$ لا يتجاوز 5 خانات.
    [V13] مسار ل.س يستدعيها بعتبة **9 خانات حصراً**: مبالغ ل.س المشروعة
    تتجاوز 8 خانات بسهولة عند أسعار الصرف الحالية (1000$ @12500 =
    12,500,000 ل.س — 8 خانات) بينما رقم العملية الكلاسيكي 9 خانات
    (288100001) — فالحدان منفصلان لا يتصادمان."""
    return raw.isdigit() and len(raw) >= digits


def _parse_syp_amount(raw: str) -> Optional[Decimal]:
    """[V13] تحليل مبلغ بالليرة السورية بتسامح الإدخال البشري:

    * أرقام عربية-هندية/فارسية → لاتينية.
    * إزالة الألفاظ («ليرة»، «ل.س»، «سورية»، SYP) والمسافات.
    * فاصل الآلاف: "," يُزال دوماً · "." متبوعاً بثلاث أصفار (50.000)
      يُقرأ فاصل آلاف لا كسراً (٥٠٠٠٠).
    * ما تبقى يجب أن يكون أرقاماً (± كسر عشري) — يُرفض العلمي (1e5)
      وأي محارف غريبة (None → رسالة إدخال صحيحة).
    """
    if not raw:
        return None
    s = str(raw).translate(_DIGIT_MAP)
    for word in _SYP_WORDS:
        s = s.replace(word, "")
    s = s.replace(" ", "").replace(",", "").strip()
    if not s:
        return None
    head, dot, tail = s.partition(".")
    if dot and len(tail) == 3 and set(tail) <= {"0"}:
        s = head + tail          # 50.000 = فاصل آلاف (لا 50 بالضبط)
    if not _SYP_RE.match(s):
        return None
    try:
        value = Decimal(s)
    except InvalidOperation:
        return None
    if value.is_nan() or value.is_infinite():
        return None
    return value


def _fmt_syp(x: Decimal) -> str:
    """عرض مبلغ ل.س: صحيح بلا كسور (50,000) أو بكسريه (50,000.50)."""
    return f"{x:,.0f}" if x == x.to_integral_value() else f"{x:,.2f}"


async def _syp_rate() -> Optional[Decimal]:
    """[V13] ل.س الحقيقية لكل 1$ = المخزَّن ÷100 (عقد لوحة الأدمن —
    المُخزَّن ×100). غير صالح → None (fail-closed — نفس عقد D13/C-3)."""
    try:
        rate_raw = await settings_service.get_dollar_rate()
    except Exception as exc:
        logger.error("V13: تعذرت قراءة سعر الصرف: %s", exc)
        return None
    rate = Decimal(str(rate_raw)) / Decimal("100")
    if rate <= 0:
        logger.error("V13: سعر صرف غير صالح (%s) — لا تحويل عكسي", rate_raw)
        return None
    return rate


def _claim_currency(data: dict) -> str:
    """[V13] عملة ادعاء الزبون من سياق الرحلة (توافق قديم: بلا قيمة =
    دولار كما كان — الرحلات القديمة الجارية لا تتعطل بتحديث النسخة)."""
    return str(data.get("tsa_currency") or "USD").upper()


def _claim_raw_text(data: dict, amount_usd: Decimal) -> str:
    """[V13] النص الخام للادعاء بعملته الحقيقية (صف PENDING يسجّل ما
    ادعاه الزبون فعلاً — شفافية القناة) — ل.س بالس text وإلا الدولار."""
    if _claim_currency(data) == "SYP":
        return str(data.get("amount_syp") or amount_usd)
    return str(amount_usd)


def _claim_display(data: dict, amount_usd: Decimal) -> str:
    """[V13] صدى المبلغ في رسائل الزبون: ل.س + المكافئ بالدولار معاً
    («50,000 ل.س (≈ 4.00$)») أو «20.00$» — الزبون لا يخمن أبداً."""
    if _claim_currency(data) == "SYP":
        amount_syp = data.get("amount_syp")
        if amount_syp is not None:
            try:
                return (f"{_fmt_syp(Decimal(str(amount_syp)))} ل.س "
                        f"(≈ {amount_usd:.2f}$)")
            except (InvalidOperation, ValueError):
                pass
    return f"{amount_usd:.2f}$"


async def show_auto_intro(provider: str, method, callback: CallbackQuery,
                          state: FSMContext, user) -> None:
    """[S-2 / الخط الأحمر 19] شاشة تعليمات المزوّد — تفتح فور اختيار طريقة ذات
    code (بلا خطوة مبلغ وسيطة): العنوان/الكود داخل <code>{esc}</code> + السعر.

    [V8-JOURNEY-FIX] سيريتيل: يُعرض **كود الحساب المختار للتناوب** فقط
    (pick_syriatel_account — الرقم الحقيقي 09XXXXXXXX لا يصل الزبون أبداً).
    إن فرغت الجهة لحظة العرض (سباق مع لوحة الأدمن) → مسار يدوي صريح
    (نفس F-5) — لا وعد ⚡ كاذب.

    [V13] سيريتيل: المبلغ يُطلب **بالليرة السورية** (محفظته ل.س حصراً) ·
    شام: زرّا **اختيار العملة** (ل.س/$) قبل المبلغ.
    """
    lang = _lang_of(user)
    # الطوارئ أول شيء كالمسار القائم (wallet.py:77-78) — D16/الخط الأحمر 19
    if await settings_service.is_emergency_stop():
        await callback.answer(get_text("wallet_emergency_stop", lang), show_alert=True)
        return
    rate = Decimal(str(await settings_service.get_dollar_rate())) / Decimal("100")
    # [V7-PANEL-DRIVEN-CONFIG] وجهة الاستقبال من الموحّد (KV-أولاً من
    # اللوحة ثم env) — كان استيراد config حرفياً فتظهر تعليمات فارغة.
    from services.settings_service import settings_service as _ss
    gsm: str = ""
    if provider == "tsa_syriatel":
        from services.deposit_auto_service import pick_syriatel_account
        gsm, code = await pick_syriatel_account()
        if not (gsm and code):
            # سباق نادر: الكود/الرقم أُفرغ أثناء الرحلة → يدوي صريح (F-5)
            from modules.wallet.handlers.wallet import render_manual_journey
            return await render_manual_journey(
                callback, state, user, method, notice=True)
        text = get_text(
            "tsa_dep_intro_syriatel", lang,
            code=esc(code), rate=f"{rate:,.0f}")
        await state.update_data(
            tsa_path="auto", tsa_provider=provider,
            method_id=getattr(method, "id", None),
            method_name=method.name, tsa_nf_attempt=0, tsa_gsm=gsm,
            tsa_currency="SYP", amount_syp=None)
        await state.set_state(DepositState.waiting_for_amount)
        reply_markup = _journey_kb(lang)
    else:
        text = get_text(
            "tsa_dep_intro_sham", lang,
            account=esc(await _ss.get_tsa_sham_address()), rate=f"{rate:,.0f}")
        await state.update_data(
            tsa_path="auto", tsa_provider=provider,
            method_id=getattr(method, "id", None),
            method_name=method.name, tsa_nf_attempt=0, tsa_gsm=gsm,
            tsa_currency=None, amount_syp=None)
        # [V13] شام: خطوة اختيار العملة قبل المبلغ (ل.س/$)
        await state.set_state(DepositState.waiting_for_currency)
        reply_markup = _currency_kb(lang)
    await callback.message.edit_text(
        text, reply_markup=reply_markup, parse_mode="HTML")
    await callback.answer()


@router.message(DepositState.waiting_for_currency)
async def tsa_currency_text_fallback(message: Message, state: FSMContext, user):
    """[V13] نص/صورة أُرسلت مكان الضغط على زر العملة (شام) → إرشاد صريح
    بإعادة عرض زرّي العملة (لا تجاهل صامت — نفس عقد V8 لكل خطوة)."""
    lang = _lang_of(user)
    await message.answer(
        get_text("tsa_dep_choose_currency", lang),
        reply_markup=_currency_kb(lang), parse_mode="HTML")


@router.callback_query(F.data.in_({"tsa_curr_syp", "tsa_curr_usd"}))
async def tsa_currency_chosen(callback: CallbackQuery, state: FSMContext, user):
    """[V13 / S-2.5] زر العملة لشام كاش → تثبيت العملة في الرحلة ثم شاشة
    المبلغ بعملته. زر عابر من رحلة انتهت (بلا سياق شام) يُجاب بلطف لا
    بتحويل غامض — السياق في FSM هو مصدر الحقيقة."""
    lang = _lang_of(user)
    data = await state.get_data()
    if (data.get("tsa_path") != "auto"
            or data.get("tsa_provider") != "tsa_sham"):
        await callback.answer(get_text("tsa_dep_choose_currency", lang)[:190])
        return
    currency = "SYP" if callback.data == "tsa_curr_syp" else "USD"
    await state.update_data(tsa_currency=currency, amount_syp=None)
    await state.set_state(DepositState.waiting_for_amount)
    prompt_key = ("tsa_dep_amount_prompt_syp" if currency == "SYP"
                  else "tsa_dep_amount_prompt_usd")
    await callback.message.edit_text(
        get_text(prompt_key, lang),
        reply_markup=_journey_kb(lang), parse_mode="HTML")
    await callback.answer()


@router.message(DepositState.waiting_for_amount)
async def tsa_auto_amount_step(message: Message, state: FSMContext, user):
    """[S-3 / V13] المبلغ بعملة المحفظة (ل.س أو $ حسب tsa_currency) — نفس
    تحققات الحدود القائمة حرفياً (علمي/NaN/Inf/quantize/min_deposit/
    MAX_DEPOSIT_USD=10000) بالمكافئ ثم إنشاء/تحديث صف PENDING واحد نشط
    (D6) وفتح S-4.

    [V8-JOURNEY-FIX] حارس «المبلغ أولاً» (مسار $ حصراً): نص يبدو رقم عملية
    (8 خانات+) كان يُقرأ مبلغاً فيرده البوت بـ«الحد الأقصى 10000$». مبالغ
    ل.س المشروعة تتجاوز 8 خانات بسهولة فلا يُطبَّق الحارس عليها.

    [V13] مسار ل.س: الزبون يُدخل ما سيحوّله فعلاً («50000») — البوت يحوّل
    داخلياً بنفس صيغة D13/C-3 (المكافئ بالسنتات ROUND_HALF_UP) ويعرض له
    «50,000 ل.س (≈ 4.00$)». صف PENDING يسجّل currency=ل.س + النص الخام.

    SkipHandler للمسار اليدوي المشترك: الحالة waiting_for_amount مشتركة —
    رسائل المسار اليدوي تمر كما هي إلى deposit_manual.deposit_step3.
    """
    data = await state.get_data()
    if data.get("tsa_path") != "auto":
        raise SkipHandler  # المسار اليدوي القائم يعمل كما هو
    lang = _lang_of(user)
    currency = _claim_currency(data)
    try:
        amount_str = message.text.replace('$', '').strip() if message.text else ""

        if currency == "SYP":
            # ── [V13] المبلغ بالليرة السورية — ما سيدفعه الزبون فعلاً ──
            # [V13/V8] حارس رقم العملة بعتبة 9 خانات حصراً (8 خانات مبلغ
            # ل.س مشروع تماماً — انظر _looks_like_tx_number)
            raw_text = (message.text or "").strip()
            if _looks_like_tx_number(raw_text, digits=9):
                await message.answer(
                    get_text("tsa_dep_amount_first_syp", lang),
                    reply_markup=_journey_kb(lang), parse_mode="HTML")
                return
            amount_syp = _parse_syp_amount(message.text or "")
            if amount_syp is None or amount_syp <= 0:
                await message.answer(
                    get_text("tsa_dep_invalid_syp", lang),
                    reply_markup=_journey_kb(lang), parse_mode="HTML")
                return
            amount_syp = amount_syp.quantize(Decimal("0.01"))

            rate = await _syp_rate()
            if rate is None:
                # سعر صرف غير صالح → يدوي صريح (المال لا يُخمَّن)
                await message.answer(get_text('err_generic_short', lang))
                return

            # المكافئ بالدولار — نفس صيغة D13/C-3 الحرفية
            claimed_cents = int(
                (amount_syp * Decimal("100") / rate).quantize(
                    Decimal("1"), rounding=ROUND_HALF_UP))

            min_deposit_cents = await settings_service.get_min_deposit()
            MAX_DEPOSIT_CENTS = Decimal("10000") * Decimal("100")

            if claimed_cents < int(min_deposit_cents):
                min_syp = (Decimal(int(min_deposit_cents)) * rate
                           / Decimal("100")).quantize(
                               Decimal("1"), rounding=ROUND_CEILING)
                min_usd = Decimal(int(min_deposit_cents)) / Decimal("100")
                await message.answer(
                    get_text("tsa_dep_min_syp", lang,
                             min_syp=f"{min_syp:,.0f}",
                             min_usd=f"{min_usd:.2f}"),
                    reply_markup=_journey_kb(lang), parse_mode="HTML")
                return
            if Decimal(str(claimed_cents)) > MAX_DEPOSIT_CENTS:
                max_syp = Decimal("10000") * rate
                await message.answer(
                    get_text("tsa_dep_max_syp", lang,
                             max_syp=f"{max_syp:,.0f}", max_usd="10,000"),
                    reply_markup=_journey_kb(lang), parse_mode="HTML")
                return

            amount_usd = Decimal(claimed_cents) / Decimal("100")
            await state.update_data(
                amount_usd=str(amount_usd), amount_syp=str(amount_syp),
                tsa_nf_attempt=0)

            from database.manager import db_manager
            await db_manager.get_or_create_auto_deposit(
                user_id=user.telegram_id,
                provider=str(data.get("tsa_provider") or "tsa_sham"),
                amount_cents=claimed_cents,
                method_name=str(data.get("method_name") or ""),
                currency="SYP", raw_amount_text=str(amount_syp))

            await message.answer(
                get_text("tsa_dep_enter_tx", lang,
                         amount=f"{_fmt_syp(amount_syp)} ل.س (≈ {amount_usd:.2f}$)"),
                reply_markup=_journey_kb(lang, with_change_amount=True),
                parse_mode="HTML")
            await state.set_state(DepositState.waiting_for_tx_id)
            return

        # ── مسار الدولار ($ / متوافق مع رحلات V12 الجارية) ──
        # [V8-JOURNEY-FIX] رقم عملية أُرسل مكان المبلغ → إرشاد «أرسل المبلغ
        # أولاً» بدل رسالة السقف المضللة (بلاغ المالك الأصلي)
        if _looks_like_tx_number(amount_str):
            await message.answer(
                get_text("tsa_dep_amount_first", lang),
                reply_markup=_journey_kb(lang), parse_mode="HTML")
            return

        # [CRIT-NEW-01 FIX] منع الصياغة العلمية — حرفياً من deposit_step3
        if 'e' in amount_str.lower():
            await message.answer(get_text('wallet_invalid_amount', lang))
            return

        amount_usd = Decimal(amount_str)

        # [P3-V2 / F6 / M-04] NaN وInfinity — حرفياً من deposit_step3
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

        await state.update_data(
            amount_usd=str(amount_usd), amount_syp=None, tsa_nf_attempt=0)

        # D6: صف PENDING واحد نشط لكل مستخدم/مزوّد يُنشأ **قبل نداء API** —
        # currency=USD الادعاء، raw_amount_text=الادعاء (يُستبدل بالفعلي عند
        # الائتمان). لا عمليات مخفية عن الأدمن.
        from database.manager import db_manager
        await db_manager.get_or_create_auto_deposit(
            user_id=user.telegram_id,
            provider=str(data.get("tsa_provider") or "tsa_sham"),
            amount_cents=int(amount_usd * 100),
            method_name=str(data.get("method_name") or ""),
            currency="USD", raw_amount_text=str(amount_usd))

        # S-4: رقم العملية — يردد المبلغ + أزرار الإبحار (تغيير/إلغاء)
        await message.answer(
            get_text("tsa_dep_enter_tx", lang, amount=f"{amount_usd:.2f}$"),
            reply_markup=_journey_kb(lang, with_change_amount=True),
            parse_mode="HTML")
        await state.set_state(DepositState.waiting_for_tx_id)
    except (ValueError, InvalidOperation):
        await message.answer(get_text('wallet_invalid_amount', lang))
    except Exception as e:
        logger.error("Error in tsa_auto_amount_step: %s", e)
        await message.answer(get_text('err_generic_short', lang))


@router.message(DepositState.waiting_for_tx_id)
async def tsa_auto_tx_step(message: Message, state: FSMContext, user, bot: Bot):
    """[S-4→S-5] رقم العملية → التحقق → فرع النتيجة بمفاتيح §12 الحرفية
    (مصفوفة §3-د بنداً بنداً).

    [V13] الصف يُحدَّث بعملة الادعاء الحقيقية (ل.س/$ + النص الخام) —
    القناة ترى ما ادعاه الزبون بعملته لا «USD» مقنّعة دائماً."""
    lang = _lang_of(user)
    data = await state.get_data()
    provider = str(data.get("tsa_provider") or "tsa_sham")
    try:
        raw = (message.text or "").strip()
        if (not message.text or len(raw) < 4 or len(raw) > 64
                or not _TX_ID_RE.match(raw)):
            await message.answer(get_text("tsa_dep_invalid_tx", lang))
            return

        await message.answer(get_text("tsa_dep_verifying", lang))

        from database.manager import db_manager
        amount_usd = Decimal(str(data.get("amount_usd") or "0"))
        deposit = await db_manager.get_or_create_auto_deposit(
            user_id=user.telegram_id, provider=provider,
            amount_cents=int(amount_usd * 100),
            method_name=str(data.get("method_name") or ""),
            currency=_claim_currency(data),
            raw_amount_text=_claim_raw_text(data, amount_usd))
        attempt = int(data.get("tsa_nf_attempt") or 0) + 1

        result: AutoVerifyResult = await deposit_auto_service.verify_and_credit(
            deposit, raw, user, bot=bot, attempt=attempt,
            gsm=str(data.get("tsa_gsm") or "") or None)  # [V8] حساب التناوب

        if result.outcome == OUTCOME_COMPLETED:
            # F-10: يُقيَّد الفعلي — يُذكر الفرق إن وجد
            final_usd = Decimal(result.final_cents or 0) / Decimal("100")
            text = get_text(
                "tsa_dep_success", lang,
                amount=f"{final_usd:.2f}", tx_id=esc(raw))
            if result.mismatch:
                claimed = Decimal(result.claimed_cents or 0) / Decimal("100")
                text += "\n\n" + get_text(
                    "tsa_dep_mismatch", lang,
                    actual=f"{final_usd:.2f}", requested=f"{claimed:.2f}")
            from utils.keyboards import get_inline_main_menu
            await message.answer(
                text, parse_mode="HTML",
                reply_markup=get_inline_main_menu(user.role, user.language))
            await state.clear()
            return

        if result.outcome == OUTCOME_DUP:
            # F-6: يبقى في S-4 لمحاولة رقم صحيح — بأزرار الإبحار (V8)
            await message.answer(
                get_text("tsa_dep_dup", lang),
                reply_markup=_journey_kb(lang, with_change_amount=True),
                parse_mode="HTML")
            return

        if result.outcome in (OUTCOME_NOT_FOUND, OUTCOME_REJECTED_CHECK):
            # F-1: (المحاولة {n} من 3) — REJECTED_CHECK يُعرض للمستخدم
            # كعدم عثور (بلا تسريب السبب الدقيق — الأدمن وحده يراه في القناة)
            await state.update_data(tsa_nf_attempt=attempt)
            await message.answer(
                get_text("tsa_dep_not_found", lang, attempt=attempt),
                reply_markup=_journey_kb(lang, with_change_amount=True),
                parse_mode="HTML")
            return

        if result.outcome == OUTCOME_NOT_FOUND_FINAL:
            # F-2: يدوي نهائي — تلميح الصورة + حالة waiting_for_proof القائمة
            await _switch_to_manual_photo(message, state, data, provider, lang)
            await message.answer(
                get_text("tsa_dep_not_found_final", lang) + "\n\n" +
                get_text("tsa_dep_manual_photo_hint", lang))
            return

        if result.outcome == OUTCOME_RATE_LIMITED:
            # F-3: الثواني حرفياً من الرد — بأزرار الإبحار (V8)
            await message.answer(
                get_text(
                    "tsa_dep_rate_limited", lang,
                    seconds=int(result.retry_after or 60)),
                reply_markup=_journey_kb(lang, with_change_amount=True),
                parse_mode="HTML")
            return

        if result.outcome == OUTCOME_UPSTREAM:
            # F-4: تحويل يدوي — زر الصورة يحول لحالة waiting_for_proof القائمة
            kb = InlineKeyboardBuilder()
            kb.row(InlineKeyboardButton(
                text=get_text("tsa_dep_manual_photo_hint", lang),
                callback_data="tsa_fallback_photo"))
            await message.answer(
                get_text("tsa_dep_upstream_down", lang),
                reply_markup=kb.as_markup())
            return

        if result.outcome == OUTCOME_OLD_TX:
            await message.answer(get_text(
                "tsa_dep_recency", lang,
                hours=await settings_service.get_tsa_tx_recency_hours()))
            return

        if result.outcome == OUTCOME_EUR_MANUAL:
            await message.answer(get_text("tsa_dep_eur_manual", lang))
            return

        if result.outcome == OUTCOME_OVER_CAP:
            final_usd = Decimal(result.final_cents or 0) / Decimal("100")
            await message.answer(get_text(
                "tsa_dep_over_cap", lang, amount=f"{final_usd:.2f}"))
            return

        if result.outcome == OUTCOME_SHADOW:
            # F-11: الظل لا يقيد أبداً
            await message.answer(get_text("tsa_dep_shadow_user", lang))
            return

        # F-18: استثناء غير متوقع → err_generic_short (الموجود) — يدوي fail-closed
        await message.answer(get_text("err_generic_short", lang))
    except Exception as e:
        logger.error("Error in tsa_auto_tx_step: %s", e)
        await message.answer(get_text('err_generic_short', lang))


async def _switch_to_manual_photo(message: Message, state: FSMContext,
                                  data: dict, provider: str, lang: str) -> None:
    """[F-2/F-4] التحويل اليدوي: الحالة القائمة waiting_for_proof — الصورة
    تلحق بنفس الصف PENDING (deposit_manual.deposit_step4 يقرأ tsa_provider
    و tsa_currency [V13]).
    [V8] نفس تلميح الصورة وأزرار الإبحار الخاصة بالمسار اليدوي (تغيير
    المبلغ/الطريقة/إلغاء) — لا زبون عالق بعد التحويل.
    [V13] المبلغ المعروض بعملته الحقيقية (ل.س + المكافئ) — الزبون يرى
    ما أدخله لا دولاراً غريباً."""
    amount_usd = Decimal(str(data.get("amount_usd") or "0"))
    await state.update_data(
        tsa_provider=provider, method_name=str(data.get("method_name") or ""))
    await state.set_state(DepositState.waiting_for_proof)
    from modules.wallet.handlers.deposit_manual import proof_step_kb
    await message.answer(
        get_text("wallet_send_proof", lang, amount=_claim_display(data, amount_usd)) +
        "\n\n" + get_text("wallet_proof_text_hint", lang),
        reply_markup=proof_step_kb(lang), parse_mode="HTML")


async def render_auto_intro_again(callback: CallbackQuery, state: FSMContext,
                                  user) -> None:
    """[V8-JOURNEY-FIX] زر «✏️ تغيير المبلغ» داخل المسار التلقائي — إعادة
    شاشة S-2 (تعليمات المزوّد/الكود) مع إعادة اختيار حساب التناوب لسيريتيل
    ثم العودة لخطوة المبلغ. يقرأ المزوّد والطريقة من FSM (بلا معامِلات).
    [V13] شام: يعيد أيضاً خطوة اختيار العملة (زيارة كاملة للخطوة 1)."""
    data = await state.get_data()
    provider = str(data.get("tsa_provider") or "tsa_sham")

    class _Method:
        def __init__(self, mid, name):
            self.id, self.name = mid, name

    method = _Method(data.get("method_id"),
                     str(data.get("method_name") or ""))
    await show_auto_intro(provider, method, callback, state, user)


@router.callback_query(F.data == "tsa_fallback_photo")
async def tsa_fallback_photo(callback: CallbackQuery, state: FSMContext, user):
    """[F-4] زر «إرسال صورة الإيصال» بعد 502/503 — يحوّل لحالة
    waiting_for_proof القائمة (الصورة تلحق بنفس الصف PENDING — لا صف جديد)."""
    lang = _lang_of(user)
    data = await state.get_data()
    provider = str(data.get("tsa_provider") or "tsa_sham")
    await _switch_to_manual_photo(callback.message, state, data, provider, lang)
    await callback.answer()
