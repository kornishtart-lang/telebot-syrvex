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
from decimal import Decimal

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
    syp_example,
    store_journey_card,
)


async def show_auto_intro(provider: str, method, callback: CallbackQuery,
                          state: FSMContext, user) -> None:
    """[S-2 / الخط الأحمر 19] شاشة تعليمات المزوّد — تفتح فور اختيار طريقة ذات
    code (بلا خطوة مبلغ وسيطة): العنوان/الكود داخل <code>{esc}</code> + السعر.

    [V8-JOURNEY-FIX] سيريتيل: يُعرض **كود الحساب المختار للتناوب** فقط
    (pick_syriatel_account — الرقم الحقيقي 09XXXXXXXX لا يصل الزبون أبداً).
    إن فرغت الجهة لحظة العرض (سباق مع لوحة الأدمن) → مسار يدوي صريح
    (نفس F-5) — لا وعد ⚡ كاذب.

    [V20-P2/D-2 — O-3] **بطاقة مثبتة للرحلة**: أول عرض يخزّن الثنائي
    الكامل (tsa_gsm + tsa_code) في FSM؛ كل إعادة عرض **داخل نفس الرحلة**
    (زر «✏️ تغيير المبلغ» — render_auto_intro_again) يعيد استخدام الثنائي
    المخزَّن ولا يستدعي pick_syriatel_account ثانية (ثغرة الميدان C3:
    المال ذهب للبطاقة الأولى بينما tsa_gsm في FSM تغيّر للثانية → التحقق
    على الحساب الخطأ). إعادة الاختيار = رحلة جديدة حصراً (deposit_step2
    يصفر tsa_gsm/tsa_code كما هو اليوم).

    [V20-P2/D-3 — O-3] سطر الشفافية «قد يختلف كود المتجر بين الزيارات»
    يظهر فقط عند تعدد الحسابات المؤهلة (≥2) — حساب واحد = لا ضجيج نصي
    (يُخزَّن علمه في FSM فيُعاد عرضه في نفس الرحلة بلا إعادة قراءة).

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
        # ── [V20-P2/D-2] الثنائي المخزَّن من نفس الرحلة أولاً — لا إعادة اختيار ──
        data = dict(await state.get_data()) if state is not None else {}
        gsm = str(data.get("tsa_gsm") or "")
        code = str(data.get("tsa_code") or "")
        cards_note = bool(data.get("tsa_cards_note"))
        if not (gsm and code):
            from services.deposit_auto_service import pick_syriatel_account
            gsm, code = await pick_syriatel_account()
            if not (gsm and code):
                # سباق نادر: الكود/الرقم أُفرغ أثناء الرحلة → يدوي صريح (F-5)
                from modules.wallet.handlers.wallet import render_manual_journey
                return await render_manual_journey(
                    callback, state, user, method, notice=True)
            # [V20-P2/D-3] الشفافية المشروطة: تعدد حسابات مؤهلة (≥2) فقط
            from services.deposit_readiness import syriatel_eligible_accounts
            cards_note = len(await syriatel_eligible_accounts()) >= 2
        # [V19/PHASE_5/D-10 — O-1 + V-1 **مقفلة V20/O-1·O-2**] مصطلحات تطبيق
        # سيريتيل كاش الحرفية من قرار المالك: «تحويل إلى حساب سيريتيل كاش»،
        # تحويل يدوي حصراً، والوجهة «كود المتجر» (لا «بطاقة» ولا رقم هاتف —
        # خصوصية V8 محفوظة).
        text = get_text(
            "tsa_dep_intro_syriatel", lang,
            code=esc(code), rate=f"{rate:,.0f}",
            example=syp_example(rate),
            menu_transfer=get_text("tsa_menu_transfer", lang),
            menu_to_card=get_text("tsa_menu_to_card", lang))
        if cards_note:
            # D-3: السطر تحت الكود مباشرة (أول سطر يحمله)
            note = get_text("tsa_dep_cards_note", lang)
            lines = text.split("\n")
            for i, ln in enumerate(lines):
                if "<code>" in ln and code in ln:
                    lines.insert(i + 1, note)
                    break
            else:
                lines.append(note)
            text = "\n".join(lines)
        await state.update_data(
            tsa_path="auto", tsa_provider=provider,
            method_id=getattr(method, "id", None),
            method_name=method.name, tsa_nf_attempt=0, tsa_gsm=gsm,
            tsa_code=code, tsa_cards_note=cards_note,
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
    [V13] شام: يعيد أيضاً خطوة اختيار العملة (زيارة كاملة للخطوة 1)."""
    data = await state.get_data()
    provider = str(data.get("tsa_provider") or "tsa_sham")

    class _Method:
        def __init__(self, mid, name):
            self.id, self.name = mid, name

    method = _Method(data.get("method_id"),
                     str(data.get("method_name") or ""))
    await show_auto_intro(provider, method, callback, state, user)
