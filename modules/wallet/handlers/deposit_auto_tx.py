"""modules/wallet/handlers/deposit_auto_tx.py — خطوة رقم العملية لرحلة
الإيداع التلقائي [V20-P3-SPLIT].

فُصلت حرفياً من deposit_auto.py بعد أن جاوز حد الـ500 سطر بإعادة بناء
فروع الخطأ على بطاقة واحدة (V20-P3/D-1) — عرف V10-SPLIT/ADR-0003:
راوتر الابن يُوصَّل من الراوتر الأب (deposit_auto.py — نمط _intro نفسه)
لا من main.py (يحرسه test_router_wiring_guard الثلاثي)، وdeposit_auto
يعيد تصدير ``tsa_auto_tx_step`` بالاسم القديم كـ Facade — كل مستورد قائم
(اختبارات V8/V13/V14/V4) يعمل بلا تعديل.

المحتوى: tsa_auto_tx_step (S-4→S-5) — رقم العملية → التحقق → فرع النتيجة.
[V20-P3/D-1 — O-5] **بطاقة واحدة للخطأ**: كل فروع الخطأ في هذه الخطوة
(صيغ غير صالحة · إرسال مزدوج · DUP · not_found · نهائي · حد المستخدم ·
انشغال المزوّد · عابر · قرار الإدارة · F-18 · شبكة الأمان) تُحرَّر كسطر
حالة **داخل بطاقة الرحلة الواحدة** — صفر ``message.answer`` (بلاغ الميدان
C5: كومة رسائل خطأ متراكبة كلٌ بكيبورد خاص + بطاقة ترمش فوقها).
"""
from __future__ import annotations

import logging
from decimal import Decimal

from aiogram import Bot, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from modules.wallet.handlers.states import DepositState
from services import deposit_auto_service
from services.payments.policy import TSA_NOT_FOUND_TRIES  # [V20-P5/D-6]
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
    OUTCOME_UNDERPAID_MIN,
    OUTCOME_UPSTREAM,
    OUTCOME_USER_LIMITED,
    AutoVerifyResult,
)
from services.settings_service import settings_service
from utils.security import esc
from utils.translations import get_text

# [V15-SPLIT/V20-P3] الدوال النقية المشتركة من deposit_auto_parse (نفس
# عرف deposit_auto.py — الأسماء القائمة تبقى تعمل).
from modules.wallet.handlers.deposit_auto_parse import (  # noqa: E402
    TX_ID_RE as _TX_ID_RE,
)
from modules.wallet.handlers.deposit_auto_parse import (  # noqa: E402,F401
    _claim_currency,
    _claim_display,
    _claim_raw_text,
    _journey_kb,
    _lang_of,
    journey_card_edit,
    journey_card_text,
)
# [V20-P3/D-1] مساعدات البطاقة والإيصال من deposit_auto_receipt (الشقيق).
from modules.wallet.handlers.deposit_auto_receipt import (  # noqa: E402
    _build_final_receipt,
    _card_settle_error,
)

router = Router()
logger = logging.getLogger(__name__)


@router.message(DepositState.waiting_for_tx_id)
async def tsa_auto_tx_step(message: Message, state: FSMContext, user, bot: Bot):
    """[S-4→S-5] رقم العملية → التحقق → فرع النتيجة.

    [V13] الصف يُحدَّث بعملة الادعاء الحقيقية (ل.س/$ + النص الخام) —
    القناة ترى ما ادعاه الزبون بعملته لا «USD» مقنّعة دائماً.

    [V19] هذا الجهاز أعيد بناؤه فوق ثلاثة حصون جديدة:
      * [PHASE_1/D-3 — O-5] IdempotencyGuard ``tx_submit`` TTL 60ث: الإرسال
        المزدوج المتزامن لا يضرب المزوّد — «تم استلامه بالفعل، جارٍ التحقق».
      * [PHASE_5/D-8] البطاقة تُحرَّر في مكانها: بانتظار الرقم ← جارٍ
        التحقق ← الإيصال/الخطأ (رسالة واحدة للرحلة كلها — ينهي السبام).
      * [PHASE_2/D-5] النتيجة المكتملة تحمل amount_status (نظيف/ناقص/زائد)
        فيُصاغ الإيصال الموحد D-9 بمصطلحات دقيقة لا سطر mismatch بارد.
    [V20-P3/D-1 — O-5] **بطاقة واحدة للخطأ**: كل فروع الخطأ في خطوة الرقم
    (صيغ غير صالحة · مزدوج · DUP · not_found · نهائي · حد المستخدم ·
    انشغال المزوّد · عابر · قرار الإدارة · F-18 · شبكة الأمان) تُحرَّر كسطر
    حالة **داخل بطاقة الرحلة الواحدة** — صفر `message.answer` في هذه
    الخطوة (بلاغ الميدان C5: كومة رسائل خطأ متراكبة كلٌ بكيبورد خاص).
    الكيبورد لا يتبدل (إلا الطرفية — الرحلة انتهت)."""
    lang = _lang_of(user)
    data = await state.get_data()
    provider = str(data.get("tsa_provider") or "tsa_sham")
    try:
        raw = (message.text or "").strip()
        amount_usd = Decimal(str(data.get("amount_usd") or "0"))
        if (not message.text or len(raw) < 4 or len(raw) > 64
                or not _TX_ID_RE.match(raw)):
            # [V20-P3/D-1 — O-5] صيغة غير صالحة = **سطر حالة داخل البطاقة**
            # (صفر رسائل جديدة — بلاغ الميدان C5). هوية الصف (#id) محفوظة في
            # الرحلة من خطوة المبلغ (tsa_deposit_id) — الفرع يسبق جلب الصف.
            await _card_settle_error(
                bot, state, message, lang, data,
                int(data.get("tsa_deposit_id") or 0), amount_usd,
                get_text("tsa_dep_invalid_tx", lang))
            return

        # ── [V19/PHASE_1/D-3 — O-5 «النقر/الإرسال المزدوج»] حارس إرسال رقم
        # العملية: نفس المستخدم ضمن 60ث = نداء مزوّد واحد — الثانية تُجاب
        # «تم استلامه بالفعل» ولا تضرب المزوّد (نفس عدة deposit_manual —
        # فشل Redis هنا fail-open مقصود: لا يُحجب الزبون بانقطاع كاش).
        from utils.idempotency import IdempotencyGuard, get_idempotency_redis
        _redis = get_idempotency_redis()
        if _redis is not None:
            _tx_guard = IdempotencyGuard(_redis, ttl=60)
            try:
                if not await _tx_guard.acquire(
                        order_id=0, user_id=user.telegram_id,
                        action="tx_submit"):
                    # [V20-P3/D-1] الإرسال المزدوج → حالة «تم استلامه
                    # بالفعل» داخل البطاقة (نفس المفتاح محتوى حالة — O-5).
                    await _card_settle_error(
                        bot, state, message, lang, data,
                        int(data.get("tsa_deposit_id") or 0), amount_usd,
                        get_text("tsa_dep_tx_already_received", lang))
                    return
            except Exception as _guard_err:
                logger.warning("[V19/D-3] تعذر فحص إرسال العملية (fail-open): %s",
                               _guard_err)

        from database.manager import db_manager
        deposit = await db_manager.get_or_create_auto_deposit(
            user_id=user.telegram_id, provider=provider,
            amount_cents=int(amount_usd * 100),
            method_name=str(data.get("method_name") or ""),
            currency=_claim_currency(data),
            raw_amount_text=_claim_raw_text(data, amount_usd),
            provider_gsm=str(data.get("tsa_gsm") or "") or None,  # [TH-4] حساب التناوب على الصف
            # [V21-NOVA] السعر المثبّت لحظة العرض يُمرّر عند إنشاء الصف
            # (رحلة بلا خطوة مبلغ — ائتمان بسعر البطاقة المعروضة داخل
            # نافذة ساعتين، عقد V19/D-4 نفسه؛ بلا قيمة = لا تغيير).
            fx_rate_pinned=str(data.get("fx_rate_pinned") or "") or None)
        attempt = int(data.get("tsa_nf_attempt") or 0) + 1
        # [V20-P3/D-1] هوية الصف (#id) تُحدَّث في الرحلة — فرع الصيغ أعلاه
        # يبني البطاقة بالهوية ذاتها التي رآها الزبون في خطوة المبلغ.
        await state.update_data(tsa_deposit_id=deposit.id)

        # [V14-RECONCILE-LIVE] وسم TXTRY قبل النداء — [V20-P5/D-5] عبر
        # mark_deposit_txtry (يحفظ عدّاد NF القائم — إعادة تقديم رقم داخل
        # الرحلة لا تصفّر عدّاد الإخفاقات: عدّاد موحّد للصف، جذر بلاغ A7).
        await db_manager.mark_deposit_txtry(deposit.id, raw)

        # [V19/PHASE_5/D-8] البطاقة ← «جارٍ التحقق…» (تحرير لا رسالة جديدة)
        # [V21.3-F2] بلا إلحاق سطر «tsa_dep_card_auto_note»: قالب tsa_dep_enter_tx
        # يحمل السطر ذاته أصلاً («⏱️ الاعتماد التلقائي عادةً خلال أقل من
        # دقيقة») — الإلحاق كان يضاعفه (شوهد مكرراً حرفياً في لقطة الميدان).
        await journey_card_edit(
            bot, state, message,
            journey_card_text(
                lang, deposit.id, str(data.get("method_name") or ""),
                _claim_display(data, amount_usd, lang),
                status_key="tsa_dep_card_status_verifying"),
            reply_markup=_journey_kb(lang, with_change_amount=True))

        result: AutoVerifyResult = await deposit_auto_service.verify_and_credit(
            deposit, raw, user, bot=bot, attempt=attempt,
            gsm=str(data.get("tsa_gsm") or "") or None)  # [V8] حساب التناوب

        if result.outcome == OUTCOME_COMPLETED:
            # [V19/D-9] الإيصال الموحد: نظيف/ناقص/زائد + الرصيد الحي بعد
            # القيد (قراءة واحدة) + ملاحظة التحويل المزدوج اللطيفة (D-13).
            receipt, markup = await _build_final_receipt(
                bot, state, message, user, lang, data, provider, deposit,
                result, raw)
            await journey_card_edit(bot, state, message, receipt,
                                    reply_markup=markup)
            await state.clear()
            return

        if result.outcome == OUTCOME_DUP:
            # F-6: يبقى في S-4 لمحاولة رقم صحيح — [V20-P3/D-1] الحالة
            # داخل البطاقة (صفر رسائل — O-5) والكيبورد بلا تبدل.
            await _card_settle_error(
                bot, state, message, lang, data, deposit.id, amount_usd,
                get_text("tsa_dep_dup", lang))
            return

        if result.outcome in (OUTCOME_NOT_FOUND, OUTCOME_REJECTED_CHECK):
            # F-1: (المحاولة {n} من 3) — REJECTED_CHECK يُعرض للمستخدم
            # كعدم عثور (بلا تسريب السبب الدقيق — الأدمن وحده يراه في القناة)
            # [V20-P3/D-1] حالة داخل البطاقة (O-5).
            # [V20-P5/D-5·D-6 — O-7] إخفاق الزبون الحي يغذي **العدّاد
            # الموحّد على الصف** (نفس عدّاد المصالحة — جذر A7)؛ عند بلوغ
            # 3 من أي مسار: إغلاق الصف عبر الدالة نفسها (bump) — الثالثة
            # الحية تُغلق الصف (تطابق عرف الزبون «3 محاولات»). المحرك
            # نفسه يبقى كما هو (attempt=3 → NOT_FOUND_FINAL بمساره القائم).
            await state.update_data(tsa_nf_attempt=attempt)
            nf = await db_manager.bump_txtry_not_found(deposit.id, raw)
            if nf >= TSA_NOT_FOUND_TRIES:
                await deposit_auto_service.close_not_found_3x(
                    deposit, bot, raw)
                await _card_settle_error(
                    bot, state, message, lang, data, deposit.id, amount_usd,
                    get_text("tsa_dep_not_found_final_closed", lang,
                             id=deposit.id, tx_id=esc(raw), tries=3),
                    terminal=True)
                await state.clear()
                return
            await _card_settle_error(
                bot, state, message, lang, data, deposit.id, amount_usd,
                get_text("tsa_dep_not_found", lang, attempt=attempt))
            return

        if result.outcome == OUTCOME_NOT_FOUND_FINAL:
            # F-2 [V14-UNMIX]: الثالثة → إغلاق الرحلة نظامياً — [V20-P3/D-1]
            # بطاقة ختامية بقالب الرحلة (حالة ← الإغلاق + الدعم، إسقاط
            # التذكير) — عقد _card_terminal_admin نفسه (O-5).
            await _card_settle_error(
                bot, state, message, lang, data, deposit.id, amount_usd,
                get_text("tsa_dep_not_found_final_closed", lang,
                         id=deposit.id, tx_id=esc(raw), tries=3),
                terminal=True)
            await state.clear()
            return

        if result.outcome == OUTCOME_USER_LIMITED:
            await _card_settle_error(
                bot, state, message, lang, data, deposit.id, amount_usd,
                get_text("tsa_dep_user_limit", lang,
                         seconds=int(result.retry_after or 60)))
            return

        if result.outcome == OUTCOME_RATE_LIMITED:
            await _card_settle_error(
                bot, state, message, lang, data, deposit.id, amount_usd,
                get_text("tsa_dep_rate_limited", lang,
                         seconds=int(result.retry_after or 60)))
            return

        if result.outcome == OUTCOME_UPSTREAM:
            # F-4 [V14-UNMIX]: 502/503 عابر — إعادة تلقائية عبر المصالحة
            await _card_settle_error(
                bot, state, message, lang, data, deposit.id, amount_usd,
                get_text("tsa_dep_upstream_retry_later", lang, tx_id=esc(raw)))
            return

        if result.outcome == OUTCOME_UNDERPAID_MIN:
            # [V19/PHASE_2/D-5] المال متحقق لكنه تحت الحد الأدنى → قرار
            # الإدارة — [V20-P3/D-1] بطاقة ختامية بحالة المستخدم نفسها.
            await _card_settle_error(
                bot, state, message, lang, data, deposit.id, amount_usd,
                get_text("tsa_dep_underpaid_min_user", lang), terminal=True)
            await state.clear()
            return

        if result.outcome == OUTCOME_OLD_TX:
            await _card_settle_error(
                bot, state, message, lang, data, deposit.id, amount_usd,
                get_text("tsa_dep_recency", lang,
                         hours=await settings_service.get_tsa_tx_recency_hours()),
                terminal=True)
            await state.clear()
            return

        if result.outcome == OUTCOME_EUR_MANUAL:
            await _card_settle_error(
                bot, state, message, lang, data, deposit.id, amount_usd,
                get_text("tsa_dep_eur_manual", lang), terminal=True)
            await state.clear()
            return

        if result.outcome == OUTCOME_OVER_CAP:
            final_usd = Decimal(result.final_cents or 0) / Decimal("100")
            await _card_settle_error(
                bot, state, message, lang, data, deposit.id, amount_usd,
                get_text("tsa_dep_over_cap", lang, amount=f"{final_usd:.2f}"),
                terminal=True)
            await state.clear()
            return

        if result.outcome == OUTCOME_SHADOW:
            # F-11: الظل لا يقيد أبداً — بطاقة تُقفل على بانتظار الإدارة
            await _card_settle_error(
                bot, state, message, lang, data, deposit.id, amount_usd,
                get_text("tsa_dep_shadow_user", lang), terminal=True)
            await state.clear()
            return

        # F-18: استثناء غير متوقع → [V20-P3/D-1] حالة خطأ عام داخل البطاقة
        # (المفتاح القائم) + اللوج كما هو — يدوي fail-closed عبر المصالحة.
        await _card_settle_error(
            bot, state, message, lang, data, deposit.id, amount_usd,
            get_text("err_generic_short", lang))
    except Exception as e:
        logger.error("Error in tsa_auto_tx_step: %s", e)
        # [V20-P3/D-1] حتى شبكة الأمان تُوحَّد على البطاقة (journey_card_edit
        # يفتح بطاقة بديلة عند تعذر التحرير — D-8) — صفر message.answer هنا.
        try:
            await _card_settle_error(
                bot, state, message, lang, data or {},
                int((data or {}).get("tsa_deposit_id") or 0),
                Decimal(str((data or {}).get("amount_usd") or "0")),
                get_text("err_generic_short", lang))
        except Exception:
            pass
