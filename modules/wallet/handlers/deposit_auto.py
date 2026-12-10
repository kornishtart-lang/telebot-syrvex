"""deposit_auto.py — رحلة الإيداع التلقائي (شام/سيريتيل) [15-ج-3 ·
V8 · V13 · V14 · V15: مخرج أوامر FSM + الحد الأدنى التلقائي المنفصل].

السجل الكامل للقرارات (V8 فصل الرحلات/V13 العملات/V14 غلاف الرد الحي
والفصل عن اليدوي) موثَّق في STATE.md قيوده — هنا الخلاصة الحاكمة:
  * سيريتيل: المبلغ **بالليرة** (متسامح) · شام: اختيار عملة ثم المبلغ —
    القيد دوماً على الفعلي من find_tx (D13) · الفشل النهائي يُغلق الرحلة
    والعابر تعيده المصالحة (TXTRY) — لا تحويل يدوي صامت.
  * S-2 كود العرض فقط · S-4 حارس «المبلغ أولاً» بعتبات المسارين · S-5
    مصفوفة F-1→F-11 · [V15] الحد الأدنى = tsa_min_auto_cents المنفصل.
الخطوط الحمراء: الطوارئ أولاً (19) · API خارج أي معاملة DB (CORE-020) ·
كل عرض خارجي عبر esc() (14) · كل نص عبر get_text().
"""
from __future__ import annotations

import logging
from decimal import (
    ROUND_CEILING,
    ROUND_HALF_UP,
    Decimal,
    InvalidOperation,
)

from aiogram import F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from modules.wallet.handlers.states import DepositState
from services.settings_service import settings_service
from utils.translations import get_text

router = Router()
logger = logging.getLogger(__name__)

# [V15-SPLIT] الدوال النقية المنتقلة حرفياً إلى deposit_auto_parse.py
# (حد الـ500 — لا تغيير سلوكي؛ Facade أعادة تسمية بالأسماء القديمة).
from modules.wallet.handlers.deposit_auto_parse import (  # noqa: E402,F401
    _claim_currency,
    _claim_display,
    _claim_raw_text,
    _currency_kb,
    _fmt_syp,
    _journey_kb,
    _lang_of,
    _looks_like_tx_number,
    _parse_syp_amount,
    _syp_rate,
    journey_card_edit,
    journey_card_text,
    syp_example,
    store_journey_card,
)

# [V18.1/F5-SPLIT] شاشات الافتتاح (S-2 + اختيار عملة شام + زر تغيير
# المبلغ) فُصلت حرفياً إلى deposit_auto_intro.py (حد الـ500) وتُعاد
# تصديرها هنا بالأسماء القديمة كـ Facade — عرف ADR-0003: كل مستورد قائم
# (wallet.py وV8/V13 tests) يعمل بلا تعديل. راوترها يُضم هنا (نمط
# wallet.py:312) فتُسجَّل معالجاتها كما كانت.
from modules.wallet.handlers import deposit_auto_intro as _intro  # noqa: E402
from modules.wallet.handlers.deposit_auto_intro import (  # noqa: E402,F401
    render_auto_intro_again,
    show_auto_intro,
    tsa_currency_chosen,
    tsa_currency_text_fallback,
)
router.include_router(_intro.router)

# [V20-P3-SPLIT — حد الـ500 بعد بطاقة الخطأ الواحدة D-1] خطوة رقم العملية
# فُصلت حرفياً إلى deposit_auto_tx.py (عرف V10-SPLIT) — راوترها يُضم هنا من
# الأب حصراً (لا main.py — يحرسه test_router_wiring_guard الثلاثي) وتُعاد
# تصديرها بالاسم القديم كـ Facade (ADR-0003: كل مستورد قائم يعمل).
from modules.wallet.handlers import deposit_auto_tx as _tx  # noqa: E402
from modules.wallet.handlers.deposit_auto_tx import (  # noqa: E402,F401
    tsa_auto_tx_step,
)
router.include_router(_tx.router)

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
                # [V18.1/F5-3] مثال ديناميكي من السعر الحالي
                await message.answer(
                    get_text("tsa_dep_amount_first_syp", lang,
                             example=syp_example(await _syp_rate())),
                    reply_markup=_journey_kb(lang), parse_mode="HTML")
                return
            amount_syp = _parse_syp_amount(message.text or "")
            if amount_syp is None or amount_syp <= 0:
                await message.answer(
                    get_text("tsa_dep_invalid_syp", lang,
                             example=syp_example(await _syp_rate())),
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

            # [V15-MIN-AUTO] الحد الأدنى للتلقائي منفصل عن اليدوي (طلب
            # المالك: اليدوي ممتاز بلا مساس — التلقائي قابل للتعديل من
            # البوابة، افتراضي $0.10 ليختبر المشغّل الرحلة بنفسه).
            min_deposit_cents = await settings_service.get_tsa_min_auto_cents()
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
                tsa_nf_attempt=0,
                # [V19/PHASE_2/D-4] السعر المثبّت لحظة الإدخال — يُستخدم
                # عند الائتمان داخل نافذة ساعتين (يقتل إشعار mismatch الكاذب)
                fx_rate_pinned=str(rate))

            from database.manager import db_manager
            deposit = await db_manager.get_or_create_auto_deposit(
                user_id=user.telegram_id,
                provider=str(data.get("tsa_provider") or "tsa_sham"),
                amount_cents=claimed_cents,
                method_name=str(data.get("method_name") or ""),
                currency="SYP", raw_amount_text=str(amount_syp),
                provider_gsm=str(data.get("tsa_gsm") or "") or None,  # [TH-4] حساب التناوب على الصف
                fx_rate_pinned=str(rate))  # [V19/D-4] مثبّت على الصف
            # [V20-P3/D-1] هوية الصف (#id) في الرحلة — فروع خطوة الرقم تبني
            # البطاقة بالهوية ذاتها التي رآها الزبون هنا.
            await state.update_data(tsa_deposit_id=deposit.id)

            # [V19/PHASE_5/D-8 — O-8] بطاقة رحلة واحدة تُحرَّر في مكانها:
            # افتتاحية ⏵ بطاقة «بانتظار رقم العملية» (لا رسالة جديدة — ينهي
            # إحساس «سبام البوت» من لقطات الميدان).
            await journey_card_edit(
                message.bot, state, message,
                journey_card_text(
                    lang, deposit.id,
                    str(data.get("method_name") or ""),
                    f"{_fmt_syp(amount_syp)} ل.س (≈ {amount_usd:.2f}$)"),
                reply_markup=_journey_kb(lang, with_change_amount=True))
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

        # [V15-MIN-AUTO] مسار $ التلقائي — نفس الحد الأدنى المنفصل (لا
        # min_deposit اليدوي) — توحيد القياس مع مسار ل.س أعلاه.
        min_deposit_cents = await settings_service.get_tsa_min_auto_cents()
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
            amount_usd=str(amount_usd), amount_syp=None, tsa_nf_attempt=0,
            # [V19/PHASE_2/D-4] يُثبَّت لمسار $ أيضاً (توحيد المصدر — لا أثر
            # مالياً على مقارنة $، شفافية تدقيق فقط)
            fx_rate_pinned=str(await _syp_rate() or ""))

        # D6: صف PENDING واحد نشط لكل مستخدم/مزوّد يُنشأ **قبل نداء API** —
        # currency=USD الادعاء، raw_amount_text=الادعاء (يُستبدل بالفعلي عند
        # الائتمان). لا عمليات مخفية عن الأدمن.
        from database.manager import db_manager
        deposit = await db_manager.get_or_create_auto_deposit(
            user_id=user.telegram_id,
            provider=str(data.get("tsa_provider") or "tsa_sham"),
            amount_cents=int(amount_usd * 100),
            method_name=str(data.get("method_name") or ""),
            currency="USD", raw_amount_text=str(amount_usd))
        # [V20-P3/D-1] هوية الصف (#id) في الرحلة — توحيد مسار $ مع مسار ل.س.
        await state.update_data(tsa_deposit_id=deposit.id)

        # [V19/PHASE_5/D-8] بطاقة واحدة تُحرَّر — لا رسالة S-4 منفصلة
        await journey_card_edit(
            message.bot, state, message,
            journey_card_text(
                lang, deposit.id,
                str(data.get("method_name") or ""),
                f"{amount_usd:.2f}$"),
            reply_markup=_journey_kb(lang, with_change_amount=True))
        await state.set_state(DepositState.waiting_for_tx_id)
    except (ValueError, InvalidOperation):
        await message.answer(get_text('wallet_invalid_amount', lang))
    except Exception as e:
        logger.error("Error in tsa_auto_amount_step: %s", e)
        await message.answer(get_text('err_generic_short', lang))

# ── [V19/PHASE_5 · V20-P3/D-1] مساعدات البطاقة والإيصال فُصلت إلى
# deposit_auto_receipt.py (حد الـ500 — عرف V15-SPLIT) وتُعاد هنا كـ Facade
# (ADR-0003: كل مستورد قائم/اختبار يعمل بلا تعديل).
# [V20-P3/D-1] _card_settle_error يحلّ محل _card_back_to_waiting/
# _card_terminal_admin (يتيمتان وحُذفتا — التوثيق في رأس الملف الشقيق).
from modules.wallet.handlers.deposit_auto_receipt import (  # noqa: E402,F401
    _build_final_receipt,
    _card_settle_error,
)


@router.callback_query(F.data == "tsa_fallback_photo")
async def tsa_fallback_photo_tombstone(callback: CallbackQuery):
    """[V14-UNMIX] شاهد قبر لزر «إرسال صورة الإيصال» من رسائل ما قبل V14:
    الزر أُزيل (لا تحويل يدوي بعد الفشل) — أزرار الرسائل القديمة العالقة
    تُجاب بلطف لا بدوارٍ لا نهائي، ويُرشد الزبون لإيداع جديد."""
    lang = "ar"
    try:
        from utils.user_lang import fetch_user_language
        lang = (await fetch_user_language(callback.from_user.id) or "ar")
    except Exception:
        pass
    await callback.answer(
        get_text("tsa_dep_stale_button", lang), show_alert=True)
