"""modules/wallet/handlers/deposit_auto_intro.py — شاشات افتتاح رحلة
الإيداع التلقائي (S-2 تعليمات المزوّد + اختيار عملة شام) [V18.1/F5-SPLIT].

فُصلت حرفياً من deposit_auto.py (تجاوز حد الـ500 بعد إضافات V18.1 — عرف
V15-SPLIT: الوظائف تنتقل مكاناً جديداً بلا أي تغيير سلوكي، وdeposit_auto
يعيد استيرادها بالأسماء القديمة كـ Facade — عرف ADR-0003: كل مستورد قائم
يعمل بلا تعديل).

المحتوى: show_auto_intro (شاشة تعليمات المزوّد — الكود لا الرقم D-17 ·
تناوب الحسابات V8 · المثال الديناميكي F5-3) · خطوة اختيار عملة شام
(V13) · render_auto_intro_again (زر تغيير المبلغ V8).
"""
from __future__ import annotations

import logging
from decimal import Decimal, ROUND_CEILING  # noqa: E402

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from modules.wallet.handlers.states import DepositState
from services.settings_service import settings_service
from utils.security import esc
from utils.translations import get_text

router = Router()
logger = logging.getLogger(__name__)

# [V18.1/F5-SPLIT] الدوال النقية المشتركة من deposit_auto_parse (نفس عرف
# deposit_auto.py — الأسماء القائمة تبقى تعمل).
from modules.wallet.handlers.deposit_auto_parse import (  # noqa: E402,F401
    _currency_kb,
    _journey_kb,
    _lang_of,
    _syp_rate,
    _verify_intro_kb,
    syp_example,
    store_journey_card,
    journey_card_edit,
    journey_card_text,
)


async def show_auto_intro(provider: str, method, callback: CallbackQuery,
                          state: FSMContext, user) -> None:
    """[S-2 / الخط الأحمر 19] شاشة تعليمات المزوّد — تفتح فور اختيار طريقة ذات
    code (بلا خطوة مبلغ وسيطة): العنوان/الكود داخل <code>{esc}</code> + السعر.

    [V21.3/D-1 — طلب المالك 2026-12-09] سيريتيل: تُعرض **كل الأكواد
    المؤهلة معاً** (الرقم الحقيقي 09XXXXXXXX لا يصل الزبون أبداً — عقد
    الخصوصية D-17 محفوظ) والزبون يحوّل إلى أيٍّ منها؛ التحقق المروح يحدد
    الحساب القابض. حساب واحد → افتتاحية الكود الواحد كما كانت (بلا ضجيج).
    إن فرغت الجهة لحظة العرض (سباق مع لوحة الأدمن) → مسار يدوي صريح
    (نفس F-5) — لا وعد ⚡ كاذب.

    [V20-P2/D-2 — O-3 · مُحدَّث V21.3] **بطاقة مثبتة للرحلة**: أول عرض
    يخزّن قائمة الأكواد (tsa_codes) في FSM؛ كل إعادة عرض **داخل نفس
    الرحلة** (زر «✏️ تغيير المبلغ» — render_auto_intro_again) يعيد
    القائمة المخزَّنة نفسها. ثغرة الميدان C3 (مال ذهب لكود آخر بينما
    tsa_gsm تغيّر) مغلقة الآن بالتصميم: البحث المروح يعثر على المال
    في أي حساب مؤهل.

    [V20-P2/D-3 — O-3 · مُحدَّث V21.3] سطر الشفافية تحت كتلة الأكواد
    يظهر فقط عند تعددها (≥2): «يمكنك التحويل إلى أي كود — التحقق يتعرّف
    تلقائياً على الكود الذي حوّلت إليه» — حساب واحد = لا ضجيج نصي.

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
        # ── [V21.3/D-1 — طلب المالك 2026-12-09] كل الأكواد المؤهلة تُعرض
        # معاً والزبون يحوّل إلى **أي** كود منها؛ التحقق المروح
        # (deposit_account_search) يحدد الحساب الذي قبض المال — الزبون لا
        # يذكر الكود أصلاً، كل ما عليه إرسال رقم عملية التحويل.
        # الثبات داخل الرحلة (عقد D-2 بروحه): القائمة المخزَّنة تُعاد
        # عرضها كما هي — ومع البحث المروح صار المال يُعثر عليه أياً كان
        # الكود فثغرة C3 (مال ذهب لكود آخر) مغلقة بالتصميم لا بالتثبيت.
        data = dict(await state.get_data()) if state is not None else {}
        gsm = str(data.get("tsa_gsm") or "")
        codes = [str(c) for c in (data.get("tsa_codes") or []) if str(c)]
        if not codes and str(data.get("tsa_code") or ""):
            # رحلة قائمة تخزن الثنائي القديم (D-2) — توافق خلفي
            codes = [str(data.get("tsa_code"))]
        if not codes:
            from services.deposit_readiness import syriatel_eligible_accounts
            entries = await syriatel_eligible_accounts()
            if not entries:
                # سباق نادر: الكود/الرقم أُفرغ أثناء الرحلة → يدوي صريح (F-5)
                from modules.wallet.handlers.wallet import render_manual_journey
                return await render_manual_journey(
                    callback, state, user, method, notice=True)
            codes = [c for _g, c in entries]
            if not gsm:
                gsm = str(entries[0][0])
            await state.update_data(tsa_codes=codes)
        multi = len(codes) >= 2
        cards_note = multi
        # [V22-CAP] علامة السعة لكل كود من آخر مزامنة (KV حصراً — عقد مقياس
        # V12/F4-3: لا نداء API عند العرض): ✅ يستقبل · 🟡 يقترب · ⛔ ممتلئ
        # (حد حساب سيريتيل 15000 ل.س — شرح المالك 2026-12-10). الرصيد غير
        # المقروء = لا علامة (لا تخمين). الاستقرار (عقد D-2) محفوظ: قائمة
        # الأكواد المخزَّنة تُعاد كما هي — العلامات فقط تُحسب طازجة.
        from services import syriatel_capacity
        _cap_states = await syriatel_capacity.account_states()

        def _state_of(code: str) -> str:
            return syriatel_capacity.state_of_code(_cap_states, code)

        def _marker(st: str) -> str:
            if st == syriatel_capacity.STATE_FULL:
                return " " + get_text("tsa_dep_code_state_full", lang)
            if st == syriatel_capacity.STATE_NEAR:
                return " " + get_text("tsa_dep_code_state_near", lang)
            if st == syriatel_capacity.STATE_OK:
                return " " + get_text("tsa_dep_code_state_ok", lang)
            return ""
        # [V19/PHASE_5/D-10 — O-1 + V-1 **مقفلة V20/O-1·O-2** · مُستبدلة
        # بعقد V21-NOVA-PARITY (قرار المالك 2026-12-09 — «هكذا يجب أن يكون
        # عنا السيريتيل كاش» بلقطة بوت نوفا المرجعية)]: البطاقة تعرض
        # كود المتجر + سطر سعر الصرف + سطر الحد الأدنى (دولار + مكافئ ل.س)
        # + ملاحظة «✅ تحقق من الدفعة» — بلا خطوة إدخال مبلغ نصية: المبلغ
        # يُستخلص من عملية التحويل نفسها عند التحقق (التحويل يدوي حصراً
        # والوجهة «كود المتجر» — مصطلحات O-1/O-2 محفوظة حرفياً).
        min_auto_cents = await settings_service.get_tsa_min_auto_cents()
        min_usd = Decimal(int(min_auto_cents)) / Decimal("100")
        min_syp = (min_usd * rate).quantize(
            Decimal("0.01"), rounding=ROUND_CEILING)
        if multi:
            # كل كود في سطره الخاص تحت الآخر — وسطر «أي كود» تحت الكتلة
            codes_block = "\n".join(
                f"<code>{esc(c)}</code>{_marker(_state_of(c))}"
                for c in codes)
            codes_block += "\n" + get_text("tsa_dep_cards_note", lang)
            # [V22-CAP] كل الأكواد ممتلئة (كلها بقراءة معروفة = full) →
            # سطر صريح (لا وعد ⚡ كاذب): الزبون يفهم فوراً لماذا تعذّر التحويل.
            if codes and all(_state_of(c) == syriatel_capacity.STATE_FULL
                             for c in codes):
                codes_block += "\n" + get_text("tsa_dep_all_full_note", lang)
            text = get_text(
                "tsa_dep_intro_syriatel_multi", lang,
                codes=codes_block, rate=f"{rate:,.0f}",
                min_usd=f"{min_usd:.2f}", min_syp=f"{min_syp:,.2f}")
        else:
            text = get_text(
                "tsa_dep_intro_syriatel", lang,
                code=esc(codes[0]), rate=f"{rate:,.0f}",
                min_usd=f"{min_usd:.2f}", min_syp=f"{min_syp:,.2f}")
            # [V22-CAP] كود وحيد ممتلئ/يقترب → سطر صريح تحت البطاقة (لا
            # نشر مخفي — الحقيقة كما هي، بلا ادعاء إعادة توجيه لكود آخر).
            _st0 = _state_of(codes[0])
            if _st0 == syriatel_capacity.STATE_FULL:
                text += "\n" + get_text("tsa_dep_single_full_note", lang)
            elif _st0 == syriatel_capacity.STATE_NEAR:
                text += "\n" + get_text("tsa_dep_single_near_note", lang)
        await state.update_data(
            tsa_path="auto", tsa_provider=provider,
            method_id=getattr(method, "id", None),
            method_name=method.name, tsa_nf_attempt=0, tsa_gsm=gsm,
            tsa_code=codes[0], tsa_codes=codes, tsa_cards_note=cards_note,
            tsa_currency="SYP", amount_syp=None,
            # [V21-NOVA] رحلة بلا ادعاء مبلغ + السعر المثبّت لحظة العرض
            # (يُمرَّر للصف عند إنشائه — ائتمان بنفس سعر البطاقة المعروضة
            # داخل نافذة ساعتين كما في V19/D-4).
            amount_usd=None,
            fx_rate_pinned=str(rate))
        # [V21-NOVA] لا خطوة مبلغ: الزبون يحوّل ما يشاء (≥ الحد الأدنى)
        # ثم يضغط «✅ تحقق من الدفعة» (أو يرسل رقم العملية مباشرة — الحارس
        # نفسه). الحالة تُفتح على خطوة الرقم حصراً.
        await state.set_state(DepositState.waiting_for_tx_id)
        reply_markup = _verify_intro_kb(lang)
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
    # [V19/PHASE_5/D-8] هذه الرسالة نفسها هي بطاقة الرحلة — تُحرَّر في
    # مكانها عبر الرحلة كلها (بانتظار الرقم ← جارٍ التحقق ← الإيصال).
    await store_journey_card(state, callback.message)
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
    if currency == "SYP":
        # [V18.1/F5-3] المثال ديناميكي من سعر الصرف الحالي (لا 50000 الصلبة)
        prompt_key_kwargs = {"example": syp_example(await _syp_rate())}
    else:
        prompt_key_kwargs = {}
    prompt_key = ("tsa_dep_amount_prompt_syp" if currency == "SYP"
                  else "tsa_dep_amount_prompt_usd")
    await callback.message.edit_text(
        get_text(prompt_key, lang, **prompt_key_kwargs),
        reply_markup=_journey_kb(lang), parse_mode="HTML")
    await callback.answer()



async def render_auto_intro_again(callback: CallbackQuery, state: FSMContext,
                                  user) -> None:
    """[V8-JOURNEY-FIX] زر «✏️ تغيير المبلغ» داخل المسار التلقائي — إعادة
    شاشة S-2 (تعليمات المزوّد/الكود) مع إعادة اختيار حساب التناوب لسيريتيل
    ثم العودة لخطوة المبلغ. يقرأ المزوّد والطريقة من FSM (بلا معامِلات).
    [V13] شام: يعيد أيضاً خطوة اختيار العملة (زيارة كاملة للخطوة 1).
    [V21-NOVA] سيريتيل: يعيد افتتاحية نوفا (زر التحقق) — أزرار الرسائل
    القديمة العالقة تعيد الزبون لنفس نقطة البداية بلا انقطاع."""
    data = await state.get_data()
    provider = str(data.get("tsa_provider") or "tsa_sham")

    class _Method:
        def __init__(self, mid, name):
            self.id, self.name = mid, name

    method = _Method(data.get("method_id"),
                     str(data.get("method_name") or ""))
    await show_auto_intro(provider, method, callback, state, user)


@router.callback_query(F.data == "tsa_verify_payment")
async def tsa_verify_payment_clicked(callback: CallbackQuery,
                                     state: FSMContext, user):
    """[V21-NOVA-PARITY — قرار المالك 2026-12-09] زر «✅ تحقق من الدفعة» —
    نقطة تحوّل رحلة سيريتيل بنمط بوت نوفا: الزبون حوّل فعلاً ثم ضغط الزر ←
    البطاقة (نفسها — تحرير في المكان، عقد D-8) تصبح «بانتظار رقم العملية»
    ويُنشأ صف PENDING بالسعر المثبّت **قبل أي نداء API** (عقد D6 محفوظ —
    المبلغ صفر: الفعلي يُستخلص من عملية التحويل عند التحقق لا من ادعاء).

    حارس السياق (عرف RBAC-SYNC/tsa_curr_*): زر عابر من رحلة انتهت/بلا
    سياق سيريتيل يُجاب بلطف (tsa_dep_stale_button) لا بتحويل غامض —
    السياق في FSM هو مصدر الحقيقة. الضغط المزدوج: صف واحد يعاد استخدامه
    (get_or_create) والبطاقة نفسها → «not modified» يُحتمل بصمت."""
    lang = _lang_of(user)
    try:
        data = await state.get_data()
        if (data.get("tsa_path") != "auto"
                or data.get("tsa_provider") != "tsa_syriatel"):
            await callback.answer(
                get_text("tsa_dep_stale_button", lang), show_alert=True)
            return

        from database.manager import db_manager
        deposit = await db_manager.get_or_create_auto_deposit(
            user_id=user.telegram_id,
            provider="tsa_syriatel",
            amount_cents=0,          # [V21-NOVA] بلا ادعاء — الفعلي عند التحقق
            method_name=str(data.get("method_name") or ""),
            currency="SYP", raw_amount_text="",
            provider_gsm=str(data.get("tsa_gsm") or "") or None,  # [TH-4]
            fx_rate_pinned=str(data.get("fx_rate_pinned") or "") or None)
        await state.update_data(tsa_deposit_id=deposit.id)
        await state.set_state(DepositState.waiting_for_tx_id)

        card = journey_card_text(
            lang, deposit.id, str(data.get("method_name") or ""),
            get_text("tsa_dep_amount_auto", lang))
        try:
            await callback.message.edit_text(
                card, reply_markup=_journey_kb(lang), parse_mode="HTML")
        except Exception as exc:
            # «not modified» (ضغطة مزدوجة): البطاقة تعرض الحالة المطلوبة
            # أصلاً — نجاح صامت (نفس عقد journey_card_edit).
            if "not modified" not in str(exc).lower():
                raise
        # [V19/D-8] هذه البطاقة نفسها تُحرَّر عبر بقية الرحلة.
        await store_journey_card(state, callback.message)
        await callback.answer(get_text("tsa_verify_toast", lang))
    except Exception as e:
        logger.error("Error in tsa_verify_payment_clicked: %s", e)
        await callback.answer(get_text("err_generic_short", lang))
