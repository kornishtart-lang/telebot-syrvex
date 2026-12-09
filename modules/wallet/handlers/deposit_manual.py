"""modules/wallet/handlers/deposit_manual.py — دورة إيداع الصورة اليدوية
[PLAN_TSA v2.0 / PHASE_15 — 15-ج-1].

**نقل حرفي** من modules/wallet/handlers/wallet.py (deposit_step3 + deposit_step4،
الأسطر 127-261 من النسخة الأصلية) **بلا أي تغيير سلوك** — خطوة سلامة تخفض
wallet.py تحت الميزانية وتعزل المسار اليدوي القائم عن المسارات الجديدة.
هذا المسار هو **شبكة الأمان الدائمة** لكل فشل في المسار التلقائي (مصفوفة
F-1→F-19) ويبقى سليماً حرفياً (مطلب المالك المحوري §3-د).

الدين القائم الموثق (R-18/G-17 — لا يُصلح في نطاق الخطة): النصوص المضمّنة
القائمة نُقلت كما هي بلا تغيير سلوك؛ كل نص **جديد** حصرياً عبر get_text().
"""
import logging
from decimal import Decimal, InvalidOperation

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder as IKB
from html import escape

from services.settings_service import settings_service
from services.wallet_service import wallet_service
from modules.wallet.handlers.states import DepositState
from utils.keyboards import (
    get_deposit_verification_keyboard,
    get_inline_main_menu,
)
from utils.translations import get_text

router = Router()
logger = logging.getLogger(__name__)


def get_user_language(user) -> str:
    from config.settings import DEFAULT_LANGUAGE
    return user.language if user and user.language else DEFAULT_LANGUAGE


def proof_step_kb(lang: str):
    """[V8-JOURNEY-FIX] كيبورد خطوة الإيصال — نفس إبحار المسارات الأخرى:
    تغيير المبلغ · تغيير الطريقة · إلغاء. يصدر من هنا لأن المسار اليدوي
    هو مالك الخطوة (المسار التلقائي المحوَّل يدوياً يعيد استخدامه)."""
    kb = IKB()
    kb.row(
        InlineKeyboardButton(
            text=get_text("btn_dep_change_amount", lang),
            callback_data="wallet:amount"),
        InlineKeyboardButton(
            text=get_text("btn_dep_change_method", lang),
            callback_data="wallet:deposit"))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang), callback_data="wallet:main"))
    return kb.as_markup()


@router.message(DepositState.waiting_for_amount)
async def deposit_step3(message: Message, state: FSMContext, user):
    """المرحلة الثالثة: التحقق من المبلغ وطلب صورة الإيصال

    (نقل حرفي من wallet.py:127-196 — نفس تحققات المبلغ القوية حرفياً:
    رفض الترميز العلمي، رفض NaN/Infinity، quantize لخانتين، حد أدنى
    min_deposit وحد أقصى صلب MAX_DEPOSIT_USD=10000.)
    """
    lang = get_user_language(user)
    try:
        amount_str = message.text.replace('$', '').strip()

        # [CRIT-NEW-01 FIX] منع الصياغة العلمية (1e9, 1E10) — Decimal تقبلها وتُنتج مليارات
        if 'e' in amount_str.lower():
            await message.answer(get_text('wallet_invalid_amount', lang))
            return

        amount_usd = Decimal(amount_str)

        # [P3-V2 / F6 / M-04] NaN وInfinity يجتازان كل المقارنات
        # (‎NaN<=0 وNaN<min وNaN>max كلها False — فخ V2 رقم 10) ← فحص
        # صريح قبل أي مقارنة.
        if amount_usd.is_nan() or amount_usd.is_infinite():
            await message.answer(get_text('wallet_invalid_amount', lang))
            return

        # تقريب صريح لـ 2 منازل عشرية قبل التخزين —
        # Decimal('10.999') يُخزَّن كما هو في state.update_data(amount_usd=str(amount_usd))
        # ثم يُقتطع لاحقاً في int(amount_usd * 100) دون تنبيه المستخدم. الآن
        # نُقرّب صراحةً لـ 0.01، فالمستخدم يرى المبلغ النهائي قبل المتابعة.
        amount_usd = amount_usd.quantize(Decimal("0.01"))

        min_deposit_cents = await settings_service.get_min_deposit()
        min_deposit = Decimal(min_deposit_cents) / Decimal("100")

        # [CRIT-NEW-01 FIX] حد أقصى للإيداع — منع طلبات إيداع وهمية بمبالغ خيالية
        MAX_DEPOSIT_USD = Decimal("10000")

        if amount_usd <= 0:
            raise ValueError("Amount must be positive")

        if amount_usd > MAX_DEPOSIT_USD:
            await message.answer(get_text('wallet_max_deposit', lang, max_deposit=str(MAX_DEPOSIT_USD)))
            return

        if amount_usd < min_deposit:
            await message.answer(get_text('wallet_min_deposit', lang, min_deposit=str(min_deposit)))
            return

        await state.update_data(amount_usd=str(amount_usd))

        # [BLUEPRINT-FIX-2.3] عرض المبلغ بالعملة المحلية
        # [BUG-01-FIX] dollar_rate مُخزَّن بمقياس ×100 (مثل 12500 = 125 ل.س/سنت)
        # amount_usd هو دولار حقيقي → يجب القسمة على 100 أولاً للحصول على ل.س صحيحة
        dollar_rate = await settings_service.get_dollar_rate()
        local_amount = amount_usd * Decimal(str(dollar_rate)) / Decimal("100")

        # إضافة تلميح الصورة + كيبورد الإبحار (V8) لمرحلة رفع الإيصال:
        # أي إدخال نصي يُجاب بالإرشاد لا بتجاهل صامت — لا زبون عالق.
        await message.answer(
            get_text('wallet_send_proof', lang, amount=str(amount_usd)) +
            "\n\n" + get_text('wallet_local_amount', lang, local_amount=float(local_amount)) +
            "\n\n" + get_text('wallet_proof_text_hint', lang),
            parse_mode="HTML",
            reply_markup=proof_step_kb(lang)
        )
        await state.set_state(DepositState.waiting_for_proof)
    except (ValueError, InvalidOperation):
        await message.answer(get_text('wallet_invalid_amount', lang))
    except Exception as e:
        logger.error("Error in deposit_step3: " + str(e))
        await message.answer(get_text('err_generic_short', lang))


@router.message(DepositState.waiting_for_proof, F.photo)
async def deposit_step4(message: Message, state: FSMContext, user, bot: Bot):
    """المرحلة الرابعة: استلام الإيصال وإنشاء طلب الشحن والإرسال لقناة السجلات

    (نقل حرفي من wallet.py:198-261.)

    [PLAN_TSA / 15-ج-6] امتداد واحد: عند وجود صف إيداع تلقائي PENDING نشط
    للمستخدم (تحويل يدوي من المسار التلقائي — F-4/F-2/F-19)، الصورة تُلحق
    **بنفس الصف القائم** عبر get_or_create_auto_deposit (D6: صف واحد نشط
    لكل مستخدم/مزوّد — لا صف جديد، والتحويل اليدوي لا يفقد هوية الطلب).
    """
    lang = get_user_language(user)
    try:
        if message.photo[-1].file_size > 5 * 1024 * 1024:
            await message.answer(get_text('wallet_photo_too_large', lang))
            return

        data = await state.get_data()
        photo_id = message.photo[-1].file_id
        amount_usd = Decimal(data["amount_usd"])
        amount_cents = int(amount_usd * 100)

        # [P3-V2 / F6 / M-04] حارس معدل طلبات الإيداع — نفس عدة
        # idempotency بمفتاح deposit_request بحد 1/دقيقة: الضغط المزدوج
        # على إرسال الإيصال كان ينتج طلبَي قبول «شرعيين» لإيصال واحد
        # (الاعتماد ذري لكن الواجهة مضللة للأدمن). فشل Redis هنا fail-open
        # مقصود: طلب الإيداع لا يحرك مالاً (الموافقة هي التي تفعل) فلا
        # يُحجب الزبون بانقطاع كاش — المفتاح عابر بـ TTL دقيقة.
        from utils.idempotency import IdempotencyGuard, get_idempotency_redis
        _redis = get_idempotency_redis()
        if _redis is not None:
            _rate_guard = IdempotencyGuard(_redis, ttl=60)
            try:
                if not await _rate_guard.acquire(
                        order_id=0, user_id=user.telegram_id,
                        action="deposit_request"):
                    return await message.answer(
                        get_text('wallet_deposit_rate_limited', lang))
            except Exception as _rate_err:
                logger.warning(
                    "[M-04] تعذر فحص معدل الإيداع (fail-open): %s", _rate_err)

        # [PLAN_TSA / 15-ج-6] التحويل اليدوي من المسار التلقائي: الصورة تلحق
        # بنفس الصف PENDING القائم (D6) — لا صف جديد. [V13] الصف يُحدَّث
        # بعملة الادعاء الحقيقية (ل.س/$ + النص الخام بعملته) — القناة ترى
        # ما ادعاه الزبون فعلاً لا «USD» مقنّعة.
        deposit = None
        from database.manager import db_manager
        active_auto = data.get("tsa_provider")
        if active_auto:
            claim_currency = str(data.get("tsa_currency") or "USD").upper()
            claim_raw = (str(data.get("amount_syp") or amount_usd)
                         if claim_currency == "SYP" else str(amount_usd))
            deposit = await db_manager.get_or_create_auto_deposit(
                user_id=user.telegram_id, provider=str(active_auto),
                amount_cents=amount_cents,
                method_name=str(data.get("method_name") or active_auto),
                currency=claim_currency, raw_amount_text=claim_raw)
            await db_manager.attach_proof_to_deposit(deposit.id, photo_id)
        else:
            deposit = await wallet_service.create_deposit_request(
                user_id=user.telegram_id,
                amount_cents=amount_cents,
                method_name=data["method_name"],
                proof_photo_id=photo_id
            )

        from config.settings import LOG_CHANNEL_ID
        if LOG_CHANNEL_ID:
            # [V13] سطر الادعاء بعملته الحقيقية (ل.س + المكافئ) — الأدمن يرى
            # «ادعى الزبون: 50,000 ل.س (≈ 4.00$)» لا دولاراً صامتاً.
            amount_display = str(amount_usd)
            if (str(data.get("tsa_currency") or "").upper() == "SYP"
                    and data.get("amount_syp")):
                amount_display = get_text(
                    "tsa_dep_claim_syp_admin", lang,
                    amount_syp=str(data["amount_syp"]),
                    amount_usd=str(amount_usd))
            caption = (
                get_text('wallet_new_deposit_request', lang, deposit_id=deposit.id) + "\n\n" +
                get_text('wallet_user_info', lang, user_name=escape(user.first_name or ""), user_id=user.telegram_id) + "\n" +
                get_text('wallet_requested_amount', lang, amount=amount_display) + "\n" +
                get_text('wallet_method', lang, method_name=escape(data['method_name']))
            )
            admin_lang = await settings_service.get_bot_admin_language()
            admin_msg = await bot.send_photo(
                LOG_CHANNEL_ID, photo_id, caption=caption,
                reply_markup=get_deposit_verification_keyboard(
                    deposit.id, amount_cents, admin_lang,
                    provider=str(getattr(deposit, "provider", "") or "")),
                parse_mode="HTML"
            )
            await wallet_service.update_deposit_admin_msg(deposit.id, admin_msg.message_id)

        await message.answer(
            get_text('wallet_deposit_sent_success', lang),
            reply_markup=get_inline_main_menu(user.role, user.language)
        )
        await state.clear()
    except Exception as e:
        logger.error("Error in deposit_step4: " + str(e))
        await message.answer(get_text('err_generic_short', lang))


@router.message(DepositState.waiting_for_proof)
async def deposit_proof_nontext_fallback(message: Message, state: FSMContext, user):
    """[V8-JOURNEY-FIX / بلاغ المالك: «لا رجوع/إلغاء/إعادة محاولة سلسة»]
    أي رسالة ليست صورة (نص/ملصق/ملف) في خطوة الإيصال كانت تُتجاهل صمتاً —
    الزبون يرسل «رقم غير موجود» أو أي شيء فلا رد ولا زر: شعور انقطاع.
    الآن: تلميح صريح (الإيصال صورة) + نفس أزرار الإبحار — إعادة المحاولة
    والرجوع والإلغاء متاحة دوماً. الصور تلتقطها deposit_step4 قبل هذا
    المعالج (تسجيله في الملف بعدها)، والإلغاء النصي (/cancel) يلتقطه
    handlers/cancel.py المسجل قبل راوتر المحفظة."""
    lang = get_user_language(user)
    await message.answer(
        get_text("wallet_proof_text_hint", lang),
        reply_markup=proof_step_kb(lang), parse_mode="HTML")
