"""modules/wallet/handlers/wallet.py — واجهة المحفظة (Facade + توجيه)
[PLAN_TSA v2.0 / PHASE_15 — 15-ج-1/ج-2].

**Facade (عرف ADR-0003):** دورة الصورة اليدوية انتقلت حرفياً إلى
``deposit_manual.py`` ومعالجات اعتماد الأدمن إلى ``wallet_admin_deps.py``
(بلا أي تغيير سلوك) — هذا الملف يعيد تصدير كل رمز منتقل فكل مستورد قائم
يعمل بلا تعديل (استيراد main.py لا يُمس).

**التوجيه (15-ج-2):** ``deposit_step2`` يوجّه حسب ``method.code`` (D3):
كود tsa_sham/tsa_syriatel مع مزوّد مفعّل والقاطع مغلق → ``deposit_auto`` ·
كود usdt مع الكريبتو مفعّلاً → ``deposit_crypto`` · وإلا → المسار اليدوي
القائم كما هو **حرفياً** (بلا كود = يدوي — R13).

**التوصيل:** راوترات المسارات الجديدة تُضمَّن هنا بالترتيب: deposit_auto →
deposit_crypto → wallet_history → deposit_manual →
wallet_admin_deps. معالج مبلغ المسار التلقائي يطلق ``SkipHandler`` للمسار
اليدوي المشترك (نفس حالة waiting_for_amount).
"""
import logging
from decimal import Decimal, InvalidOperation  # noqa: F401 (Facade)
from aiogram import Router, F, Bot  # noqa: F401 (Facade)
from aiogram.types import Message, CallbackQuery, InlineKeyboardButton  # noqa: F401 (Facade)
from aiogram.fsm.context import FSMContext
from aiogram.utils.keyboard import InlineKeyboardBuilder  # noqa: F401 (Facade)
from html import escape

from utils.translations import get_text
from utils.keyboards import (
    get_wallet_keyboard, get_deposit_methods_keyboard,
    deposit_methods_screen_text,
)
from services.user_service import user_service  # noqa: F401 (Facade)
from services.wallet_service import wallet_service  # noqa: F401 (Facade)
from services import deposit_auto_service
from services.payment_service import payment_service
from services.settings_service import settings_service
from services.notification_service import notification_service  # noqa: F401 (Facade)
from services.permission_service import permission_service  # noqa: F401 (Facade)
from database.models import User
from database.manager import db_manager  # noqa: F401 (Facade)
from database.constants import DepositStatus, PAYMENT_PROVIDER_CODES  # noqa: F401 (Facade)
from config.settings import LOG_CHANNEL_ID  # noqa: F401 (Facade)
from utils.callback_factories import WalletCallback, DepositMethodCallback, DepositAdminCallback  # noqa: F401 (Facade)

# [15-ج-1] Facade — إعادة تصدير كل رمز منتقل (عرف ADR-0003)
from modules.wallet.handlers.states import (  # noqa: F401
    AdminDepositApprovalState,
    DepositState,
)
from modules.wallet.handlers import deposit_manual as _deposit_manual  # noqa: F401
from modules.wallet.handlers import deposit_auto as _deposit_auto
from modules.wallet.handlers import deposit_crypto as _deposit_crypto
from modules.wallet.handlers import wallet_history as _wallet_history
from modules.wallet.handlers import wallet_admin_deps as _wallet_admin_deps

deposit_step3 = _deposit_manual.deposit_step3  # noqa: F401
deposit_step4 = _deposit_manual.deposit_step4  # noqa: F401
admin_approve_start = _wallet_admin_deps.admin_approve_start  # noqa: F401
admin_deposit_amount_cancel = _wallet_admin_deps.admin_deposit_amount_cancel  # noqa: F401
admin_approve_custom_amount = _wallet_admin_deps.admin_approve_custom_amount  # noqa: F401
admin_approve_fixed_confirm = _wallet_admin_deps.admin_approve_fixed_confirm  # noqa: F401
admin_approve_cancel = _wallet_admin_deps.admin_approve_cancel  # noqa: F401
admin_approve_fixed = _wallet_admin_deps.admin_approve_fixed  # noqa: F401
admin_reject_deposit = _wallet_admin_deps.admin_reject_deposit  # noqa: F401

router = Router()
logger = logging.getLogger(__name__)


def get_user_language(user: User) -> str:
    from config.settings import DEFAULT_LANGUAGE
    return user.language if user and user.language else DEFAULT_LANGUAGE


async def _close_stale_auto_journey(state, user) -> None:
    """[V19/PHASE_3/D-6 — O-6] إغلاق رحلة الإيداع التلقائية المهجورة عند
    الخروج من مسارها (❌ الإلغاء · /start أو أي أمر أثناء الرحلة · فتح
    قائمة الطرق من جديد). المستودع نفسه يفلتر: لا يُمسّ صفوف TXTRY
    (المصالحة مالكة إياه) ولا صفوف القرار TSAV/UNDERPAID/AMBIG."""
    try:
        if state is None or user is None:
            return
        data = await state.get_data()
        provider = data.get("tsa_provider")
        if not provider or data.get("tsa_path") != "auto":
            return
        from database.manager import db_manager
        closed = await db_manager.close_auto_deposit_journey(
            user.telegram_id, str(provider), "journey_exit")
        if closed:
            logger.info(
                "[V19/D-6] أُغلقت %s رحلة إيداع مهجورة عند الخروج (user=%s)",
                closed, user.telegram_id)
    except Exception as exc:
        logger.warning("[V19/D-6] تعذر إغلاق رحلة مهجورة: %s", exc)


@router.message(F.text.in_(["💰 المحفظة", "💰 Wallet", "/wallet"]))
@router.callback_query(WalletCallback.filter(F.action == "main"))
async def handle_wallet_main(event: Message | CallbackQuery, user: User, state: FSMContext = None):
    """عرض القائمة الرئيسية للمحفظة"""
    lang = get_user_language(user)
    try:
        # [V19/PHASE_3/D-6] زر ❌ الإلغاء في رحلة الإيداع = الخروج للمحفظة:
        # الرحلة التلقائية غير المكتملة تُغلق نظامياً هنا (لا صف وهمي يعيش 48س).
        await _close_stale_auto_journey(state, user)
        # مسح أي FSM نشط عند العودة للمحفظة (الإلغاء)
        if state:
            await state.clear()
        balance_usd = Decimal(str(user.balance)) / Decimal("100")
        balance_str = "{:,.2f}".format(balance_usd)

        text = (
            get_text('wallet_title', lang) + "\n\n" +
            get_text('wallet_current_balance', lang, balance=balance_str) + "\n\n" +
            get_text('wallet_deposit_prompt', lang)
        )
        reply_markup = get_wallet_keyboard(lang, user)

        if isinstance(event, Message):
            await event.answer(text, reply_markup=reply_markup, parse_mode="HTML")
        else:
            await event.message.edit_text(text, reply_markup=reply_markup, parse_mode="HTML")
            await event.answer()
    except Exception as e:
        logger.error("Error in handle_wallet_main: " + str(e))
        if isinstance(event, CallbackQuery):
            await event.answer(get_text('err_generic_short', lang))


@router.callback_query(F.data == "dep_method_group_none")
async def deposit_method_group_noop(callback: CallbackQuery):
    """[V19/PHASE_4/D-7] ترويسات مجموعتي قائمة الطرق (⚡ فوري / 🧾 يدوي)
    أزرار placeholder غير قابلة للنقر — ضغطة زائدة تُجاب صمتاً بنمط noop
    القائم (أزرار Inline لا تكون بلا callback_data)."""
    await callback.answer()


@router.callback_query(WalletCallback.filter(F.action == "deposit"))
async def deposit_step1(callback: CallbackQuery, state: FSMContext, user: User):
    """المرحلة الأولى: عرض طرق الدفع المتاحة"""
    lang = get_user_language(user)
    try:
        # [V19/PHASE_3/D-6] تغيير الطريقة = إنهاء الرحلة السابقة: فتح قائمة
        # الطرق من جديد يُغلق رحلة الإيداع التلقائية غير المكتملة نظامياً
        # (كان الصف يعيش 48س «طلباً وهمياً» — بلاغ الميدان O-6).
        await _close_stale_auto_journey(state, user)
        if await settings_service.is_emergency_stop():
            return await callback.answer(get_text('wallet_emergency_stop', lang), show_alert=True)

        # [BUG-H04 FIX] only_active=True لإخفاء طرق الدفع المعطّلة عن المستخدمين
        methods = await payment_service.get_all_payment_methods(only_active=True)
        if not methods:
            await callback.answer(get_text('wallet_no_methods', lang), show_alert=True)
            return

        # [V7-PANEL-DRIVEN-CONFIG] شارة ⚡ = جهوزية حقيقية فقط (نفس مقياس
        # التوجيه) — قبله كانت تُعرض لمجرد وجود code بينما الرحلة تقع يدوية.
        auto_ready_ids = set()
        for m in methods:
            code = getattr(m, "code", None)
            provider = PAYMENT_PROVIDER_CODES.get(code) if code else None
            if provider and await deposit_auto_service.is_auto_journey_ready(provider):
                auto_ready_ids.add(m.id)

        keyboard = get_deposit_methods_keyboard(methods, lang,
                                                auto_ready_ids=auto_ready_ids)
        # [V20-P1/O-4/D-4] ترويستا المجموعتين نصاً في الرسالة نفسها (لا
        # أزرار noop كاملة العرض — بلاغ الميدان C1) + الدليل المطابق:
        # الشارة ⚡ على زر الطريقة الجاهزة حقيقةً لا في الترويسة (C2 —
        # الدليل القائم كان يصف شارات على مستوى الزر لم تعد موجودة).
        text = deposit_methods_screen_text(methods, auto_ready_ids, lang)
        await callback.message.edit_text(
            text,
            reply_markup=keyboard, parse_mode="HTML")
        await state.set_state(DepositState.waiting_for_method)
        await callback.answer()
    except Exception as e:
        logger.error("Error in deposit_step1: " + str(e))
        await callback.answer(get_text('err_generic_short', lang))


@router.callback_query(DepositMethodCallback.filter(), DepositState.waiting_for_method)
async def deposit_step2(callback: CallbackQuery, callback_data: DepositMethodCallback, state: FSMContext, user: User):
    """المرحلة الثانية: التوجيه حسب method.code (D3 — 15-ج-2 + V8)

    كود tsa_sham/tsa_syriatel مع مزوّد مفعّل **والقاطع مغلق** → المسار
    التلقائي (deposit_auto.show_auto_intro) · كود usdt مع الكريبتو مفعّلاً →
    deposit_crypto.show_crypto_networks · وإلا (بلا كود أو معطّل أو القاطع
    مفتوح F-5) → المسار اليدوي القائم **كما هو حرفياً** — [V8] مع إشعار
    صريح «الشحن التلقائي غير متاح حالياً» للطرق ذات الكود (يفك الاختلاط:
    شارة بلا رحلة تلقائية = وعد كاذب).
    """
    lang = get_user_language(user)
    try:
        method_id = callback_data.method_id
        method = await payment_service.get_payment_method_by_id(method_id)
        if not method:
            await callback.answer(get_text('wallet_no_methods', lang), show_alert=True)
            return

        await state.update_data(method_id=method_id, method_name=method.name,
                                tsa_path=None, tsa_provider=None,
                                tsa_nf_attempt=0, tsa_gsm=None,
                                # [V20-P2/D-2] رحلة جديدة = اختيار بطاقة جديد:
                                # الثنائي المخزَّن يُصفَّر هنا حصراً (لا داخل
                                # الرحلة — بطاقة مثبتة O-3) · [V21.3] القائمة
                                # (tsa_codes) تُصفَّر معه لنفس العقد
                                tsa_code=None, tsa_cards_note=None,
                                tsa_codes=None,
                                # [V20-P3/D-1] هوية صف الرحلة تُصفَّر أيضاً
                                tsa_deposit_id=None,
                                tsa_currency=None, amount_syp=None)

        # ── التوجيه الآلي حسب الكود (15-ج-2 + V7 الموحّد) ──
        code = getattr(method, "code", None)
        provider = PAYMENT_PROVIDER_CODES.get(code) if code else None
        if provider in ("tsa_sham", "tsa_syriatel"):
            # [V7] مقياس واحد موحّد (نفسه الذي يرسم شارة ⚡): العلم الرئيسي
            # KV-أولاً + KV المزوّد + وجهة الاستقبال KV-أولاً + القاطع مغلق.
            from services import deposit_auto_service as _das
            if await _das.is_auto_journey_ready(provider):
                return await _deposit_auto.show_auto_intro(
                    provider, method, callback, state, user)
            # F-5: القاطع مفتوح أو المزوّد معطّل أو وجهة الاستقبال فارغة →
            # يدوي مباشرة (المسار القائم) — V8: مع إشعار صريح
            return await render_manual_journey(
                callback, state, user, method, notice=True)
        elif code == "usdt":
            # [V18/PHASE_4/D-10/D-22] رحلة USDT-TXID الجديدة — تقودها
            # **قدرة المزوّد النشط** حصراً (لا usdt→tsa_crypto ثابتاً بعد
            # اليوم): TSA قدرة فارغة → يدوي بإشعار (نفس سلوك V16 حين كان
            # الكريبتو معطلاً) · تفعيل مزوّد يملك الشبكات → الرحلة تعمل
            # بلا أي سطر كود جديد هنا.
            from modules.wallet.handlers import deposit_crypto as _dc_mod
            networks = await _dc_mod._active_networks()
            if networks:
                return await _deposit_crypto.show_crypto_networks(
                    method, callback, state, user)
            return await render_manual_journey(
                callback, state, user, method, notice=True)

        # ── المسار اليدوي القائم — كما هو حرفياً ──
        return await render_manual_journey(callback, state, user, method)
    except Exception as e:
        logger.error("Error in deposit_step2: " + str(e))
        await callback.answer(get_text('err_generic_short', lang))


async def render_manual_journey(callback: CallbackQuery, state: FSMContext,
                                 user: User, method, notice: bool = False) -> None:
    """[V8-JOURNEY-FIX] شاشة بدء المسار اليدوي (مخرَج مشترك):

    * ``notice=True`` للطرق ذات الكود غير الجاهزة (F-5: سيريتيل بلا كود عرض /
      القاطع مفتوح / الكريبتو بلا webhook) — إشعار «الشحن التلقائي غير متاح
      حالياً» يفك الاختلاط بين اليدوي/التلقائي (بلاغ المالك: «تسلس/تداخل
      الرحلات») · الطرق بلا كود أبداً (حوالة يدوية) بلا إشعار.
    * يُستدعى أيضاً من deposit_auto.show_auto_intro عند فراغ كود سيريتيل
      لحظة العرض (سباق نادر مع لوحة الأدمن)."""
    lang = get_user_language(user)
    description = getattr(method, "description_en" if lang == 'en'
                          else "description_ar", None) or ""
    description_text = f"\n\n{get_text('wallet_method_details_label', lang)}\n{escape(description)}" if description else ""

    text = get_text('wallet_enter_amount', lang) + description_text
    if notice:
        text = get_text('wallet_manual_notice', lang) + "\n\n" + text

    cancel_builder = InlineKeyboardBuilder()
    # [V21.2/FIX-NAV — بلاغ الميدان: «عند اختيار طريقة دفع يدوية لا يوجد
    # زر رجوع»] شاشة المبلغ كانت تحمل ❌ الإلغاء وحده (وجهة المحفظة)
    # — لا سبيل للعودة لقائمة الطرق إلا بفتح المحفظة من جديد. زر
    # «💳 تغيير الطريقة» (wallet:deposit) يعيد قائمة الطرق مباشرة —
    # نفس عرف خطوة الإيصال (proof_step_kb) فينتج إبحاراً متسقاً.
    cancel_builder.row(
        InlineKeyboardButton(
            text=get_text("btn_dep_change_method", lang),
            callback_data=WalletCallback(action="deposit").pack()),
        InlineKeyboardButton(
            text=get_text("btn_cancel", lang),
            callback_data=WalletCallback(action="main").pack()))

    await callback.message.edit_text(text, reply_markup=cancel_builder.as_markup(), parse_mode="HTML")
    await state.set_state(DepositState.waiting_for_amount)
    await callback.answer()


@router.callback_query(WalletCallback.filter(F.action == "amount"))
async def deposit_back_to_amount(callback: CallbackQuery, state: FSMContext,
                                 user: User):
    """[V8-JOURNEY-FIX] زر «✏️ تغيير المبلغ» — عودة لخطوة المبلغ في أي مسار:
    * تلقائي → إعادة شاشة S-2 (تعليمات المزوّد/كود التناوب) — deposit_auto.
    * كريبتو → سؤال المبلغ القائم (الشبكة محفوظة في FSM).
    * يدوي/فاقد للسياق → سؤال المبلغ القائم.
    لا يُمسح شيء من بيانات الرحلة إلا ما يُعاد ضبطه لاحقاً."""
    lang = get_user_language(user)
    try:
        data = await state.get_data() or {}
        if data.get("tsa_path") == "auto":
            await _deposit_auto.render_auto_intro_again(callback, state, user)
            return
        kb = InlineKeyboardBuilder()
        # [V21.2/FIX-NAV] نفس عرف render_manual_journey: زر تغيير الطريقة
        # بجانب الإلغاء — لا شاشة مبلغ بلا مخرج لقائمة الطرق.
        kb.row(
            InlineKeyboardButton(
                text=get_text("btn_dep_change_method", lang),
                callback_data=WalletCallback(action="deposit").pack()),
            InlineKeyboardButton(
                text=get_text("btn_cancel", lang), callback_data="wallet:main"))
        await state.set_state(DepositState.waiting_for_amount)
        await callback.message.edit_text(
            get_text("wallet_enter_amount", lang),
            reply_markup=kb.as_markup(), parse_mode="HTML")
        await callback.answer()
    except Exception as e:
        logger.error("Error in deposit_back_to_amount: " + str(e))
        await callback.answer(get_text('err_generic_short', lang))


# ── [V15-FSM-ESCAPE — بلاغ المالك 2026-12-06 ×2 بلقطات شاشة] ────────────────
# /start (وأي أمر) أثناء رحلة محفظة جارية كان يُقرأ **مدخلاً للرحلة**: البوت
# يرد على /start نفسه بـ«رقم عملية غير صالح» (الصورة المرفقة: 5× /start كلها
# بنفس رسالة الخطأ) — لأن راوتر المحفظة مسجَّل في main.py **قبل** راوتر
# /start فمعالجات الحالة تبتلع الأوامر.
#
# آلية الإصلاح (وليس SkipHandler بعد المسح): ``raw_state`` يُقرأ مرة واحدة
# عند بدء معالجة التحديث — مسح الحالة داخل المعالج لا يُحدث قيمة الفلترة
# للمعالجات اللاحقة في نفس التحديث؛ أي «امسح ثم SkipHandler» يعيد المطابقة
# لمعالجات الرحلة نفسها (raw_state القديم) فيبتلع الأمر مجدداً. لذلك
# المعالج الواحد هنا يسمّي الوجهة **بنفسه** بشكل حتمي:
#   * /start → استدعاء ``cmd_start`` الحقيقي مباشرة (القائمة الرئيسية
#     بمنطقها الكامل: الترحيب بلغة المستخدم + كيبورد المتجر).
#   * أي أمر آخر (/cancel · /wallet · …) → إشعار إلغاء + واجهة المحفظة
#     (نفس وجهة زر ❌ الإلغاء داخل الرحلات).
from aiogram.filters import StateFilter  # noqa: E402

_WALLET_JOURNEY_STATES = (
    # DepositState كامل الرحلات (يدوي/تلقائي/كريبتو/العملة/رقم العملية)
    DepositState.waiting_for_method, DepositState.waiting_for_amount,
    DepositState.waiting_for_proof, DepositState.waiting_for_tx_id,
    DepositState.waiting_for_network, DepositState.waiting_for_currency,
    # مبلغ الاعتماد المخصص للأدمن (مسار المحفظة نفسه)
    AdminDepositApprovalState.waiting_for_custom_amount,
)


@router.message(F.text.startswith("/"), StateFilter(*_WALLET_JOURNEY_STATES))
async def wallet_fsm_command_escape(message: Message, state: FSMContext,
                                    user: User = None):
    """[V15-FSM-ESCAPE] مخرج طوارئ واحد لكل الأوامر داخل رحلات المحفظة:
    مسح الرحلة ثم استدعاء الوجهة مباشرة — /start يعطي قائمة البداية
    الحقيقية (cmd_start)، وغيره يعطي إشعار إلغاء + واجهة المحفظة. لا زبون
    عالق في رحلة دفع بعد اليوم مهما كتب."""
    lang = get_user_language(user) if user else "ar"
    # [V19/PHASE_3/D-6] أمر أثناء الرحلة (منها /start) = مخرج الطوارئ:
    # الرحلة التلقائية غير المكتملة تُغلق نظامياً قبل المسح — لا صف وهمي.
    await _close_stale_auto_journey(state, user)
    await state.clear()
    raw = (message.text or "").strip()
    if raw.startswith("/start"):
        try:
            from modules.users.handlers.user import cmd_start
            await cmd_start(message, state, user=user)
            return
        except Exception as exc:  # pragma: no cover — fallback آمن للمحفظة
            logger.error("V15-FSM-ESCAPE: تعذر استدعاء cmd_start: %s", exc)
    try:
        await message.answer(get_text("wallet_fsm_cancelled", lang))
    except Exception:  # pragma: no cover
        pass
    await handle_wallet_main(message, user, state)


# ── [15-ج-1] توصيل راوترات المسارات: الجديدة قبل اليدوي (SkipHandler) ────────
# معالج مبلغ المسار التلقائي (deposit_auto) يعترض waiting_for_amount حصراً لما
# تكون tsa_path="auto" ويطلق SkipHandler بعدها — فالرسائل اليدوية تمر إلى
# deposit_manual.deposit_step3 القائم كما هي (صفر تغيير سلوك للمسار اليدوي).
router.include_router(_deposit_auto.router)
router.include_router(_deposit_crypto.router)
router.include_router(_wallet_history.router)
router.include_router(_deposit_manual.router)
router.include_router(_wallet_admin_deps.router)


@router.callback_query(F.data == "dep_method_group_none")
async def _dep_method_group_header_tombstone(callback: CallbackQuery):
    """[V19/PHASE_4/D-7] ترويسة مجموعة في قائمة طرق الدفع — زر عرض فقط
    (بلا فعل): يُجاب بلطف لا بتنبيه انتهاء صلاحية مضلل."""
    await callback.answer()
