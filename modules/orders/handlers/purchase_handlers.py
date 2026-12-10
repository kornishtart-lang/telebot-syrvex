import json
import logging
from decimal import Decimal  # [MED-03 FIX] Decimal للعروض المالية بدل float /100
from aiogram import Router, F
from aiogram.types import CallbackQuery, Message, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from html import escape
from services.order_service import order_service
from services.catalog_service import catalog_service
from services.coupon_service import coupon_service
from services.notification_service import notification_service
from services.provider_namecheck import (
    get_cached_nickname,
    get_server_options,
    store_nickname,
    store_quota_remaining,
)
from services.provider_health import (
    is_quota_exhaustion_error,
    provider_purchase_gate,
)
from services.providers import ProviderError, get_provider
from services.providers.exceptions import (
    ProviderAuthError,
    ProviderForbiddenError,
)
from database.models import User
from utils.callback_factories import (
    ProductCallback, MainMenuCallback, CategoryCallback, WalletCallback,
)
from utils.translations import get_text, get_user_language, translate_if_key
from utils.idempotency import get_idempotency_guard, IdempotencyError

router = Router()
logger = logging.getLogger(__name__)

#: [NAV-CAT v3.0 / المرحلة 4 — 4.10-د] حد قص اسم المنتج في زر الحذف بالسلة
#: (للنقل إلى handlers/cart.py — حدود أزرار تيليجرام 64 حرفاً).
CART_ITEM_NAME_LIMIT = 30


def _purchase_back_button(lang: str, target: str) -> InlineKeyboardButton:
    """[NAV-CAT v3.0 / المرحلة 4 — 4.2] زر [⬅️ رجوع] لخطوات المعرف/السيرفر/الاسم.

    الوجهة مشفّرة في الزر نفسه (purchase_back:{coupon|player_id|server}) —
    انتقال خلفي داخل حالات PurchaseFSM بلا مسح أي بيانات مدخلة
    (البيانات تبقى في state حتى يقرر المستخدم إعادة إدخالها).
    """
    return InlineKeyboardButton(
        text=get_text("btn_nav_back", lang),
        callback_data=f"purchase_back:{target}",
    )


def _purchase_end_keyboard(lang: str, category_id=None, page=None) -> InlineKeyboardBuilder:
    """[NAV-CAT v3.0 / المرحلة 4 — 4.3] لوحة نهاية ناجحة: [📦 طلباتي] +
    [🛍 متابعة التسوق] — العودة لقسم المنتج **بنفس الصفحة** التي فُتح منها
    (prods:{cat}:{page}) إن توفر السياق، وإلا جذر المتجر (category:browse)."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("btn_my_orders", lang),
        callback_data=MainMenuCallback(action="my_orders").pack(),
    ))
    if category_id:
        continue_cb = f"prods:{category_id}:{page or 0}"
    else:
        continue_cb = CategoryCallback(action="browse").pack()
    builder.row(InlineKeyboardButton(
        text=get_text("purchase_continue_shopping", lang),
        callback_data=continue_cb,
    ))
    return builder


def _fail_home_keyboard(lang: str) -> InlineKeyboardBuilder:
    """[NAV-CAT v3.0 / المرحلة 6 — صفر شاشات ميتة] لوحة شاشات الخطأ/النهاية
    غير السياقية في رحلة الشراء: [🏠 الرئيسية] وحده (زر الرئيسية يمسح
    الرحلة عبر _clear_journey_state — لا حالة عالقة بعد التنقل)."""
    from utils.keyboards import append_home_row
    builder = InlineKeyboardBuilder()
    append_home_row(builder, lang)
    return builder


def _looks_like_balance_failure(reason: str, lang: str) -> bool:
    """[NAV-CAT v3.0 / المرحلة 4 — 4.3] تمييز فشل الرصيد عن بقية الفشل من
    النص المترجم الجاهز (execute_purchase يعيد نصاً نهائياً لا مفتاحاً):
    مقارنة بالبادئة الثابتة لقالب purchase_fail_insufficient_balance في
    لغتي ar/en — تعمل أيّ لغة خدمة رجعت بها الخدمة."""
    if not reason:
        return False
    for probe in (lang, "ar", "en"):
        template = get_text("purchase_fail_insufficient_balance", probe)
        prefix = template.split("{")[0].strip()
        if prefix and reason.strip().startswith(prefix):
            return True
    return False


async def _reject_non_text(message: Message, lang: str) -> bool:
    """[PHASE_10.P3v2 / S7 — عائد الفحص S-07] رسالة غير نصية (ملصق/صورة/
    صوت/متصل) أثناء خطوة إدخال نصي: الكود القديم كان ينفجر
    (message.text=None ← AttributeError) فيمسح ميدلوير الأخطاء حالة
    FSM وتُقتل الرحلة كلها. الآن: رسالة «أرسل نصاً» والرحلة تبقى حية.
    يُعيد True إذا كانت الرسالة غير نصية (المعالج يخرج فوراً)."""
    if message.text is None:
        await message.answer(get_text("purchase_send_text_only", lang))
        return True
    return False


class PurchaseFSM(StatesGroup):
    applying_coupon = State()
    waiting_for_player_id = State()
    confirming_purchase = State()
    # [PHASE_9 / T4] حالات مسار منتجات المزود (فحص الاسم قبل الخصم):
    waiting_for_server_id = State()            # serverid (select/manual من server-options)
    waiting_for_written_confirmation = State() # احتياط التأكيد الكتابي المزدوج
    # [PHASE_10 / 1-1] اسم اللاعب (charname) لباقات requiresCharName —
    # خطوة إلزامية قبل الفحص والخصم (نداء الإنشاء يرفض بدونه برمز 400).
    waiting_for_player_name = State()

# إضافة user: User لـ start_purchase وحفظ lang في FSM state
@router.callback_query(ProductCallback.filter(F.action == "buy_now"))
async def start_purchase(callback: CallbackQuery, callback_data: ProductCallback, state: FSMContext, user: User):
    """بدء عملية الشراء وطلب الكوبون"""
    # [NAV-CAT v3.0 / المرحلة 4 — 4.9] lang قيمة آمنة قبل try — يُستعملها
    # فرع except دون UnboundLocalError لو رمى get_user_language مبكراً.
    lang = "ar"
    # [NAV-CAT v3.0 / المرحلة 4 — 4.9/P-58] تعقب القفل لتحريره في except أيضاً —
    # استثناء بين acquire والتحرير السعيد كان يترك قفل purchase_start
    # محتجزاً 600 ثانية (نمط 552-563 القائم يحرر عند الفشل والاستثناء أصلاً).
    guard = None
    lock_held = False
    try:
        lang = get_user_language(user)
        product_id = callback_data.product_id

        # HIGH-02: منع الضغط المزدوج على "اشتر الآن"
        # [NAV-CAT v3.0 / المرحلة 4 — 4.11] نص صلب ← مفتاح i18n بمرور lang الفعلي.
        guard = get_idempotency_guard()
        if guard:
            lock_held = await guard.acquire(order_id=product_id, user_id=user.telegram_id, action="purchase_start")
            if not lock_held:
                await callback.answer(get_text("cart_processing_wait", lang), show_alert=True)
                return
        product = await catalog_service.get_product_details(product_id)
        
        if not product:
            # [FIX purchase_start-leak] تحرير القفل عند الخروج المبكر — كان يبقى
            # محجوزاً 600 ثانية ويحجب أي محاولة شراء جديدة لنفس المنتج.
            if guard:
                await guard.release(order_id=product_id, user_id=user.telegram_id, action="purchase_start")
            lock_held = False
            await callback.answer(get_text("purchase_product_unavailable", lang))
            return

        # [PHASE_10.P3v2 / S2 — عائد الفحص S-02] تصفير كامل قبل بدء الرحلة
        # الجديدة: update_data يدمج ولا يصفّر، فكانت بيانات رحلة مهجورة
        # (player_id/server_id/charname/verified_nickname/coupon_code/
        # server_choices) من منتج سابق تسافر مع المنتج الجديد — خصم وشحن
        # لحساب لاعب خاطئ ولقب موثّق مزوّر وكوبون يُطبَّق صامتاً. التصفير
        # الصريح يضمن أن كل رحلة تبدأ من صفحة بيضاء (سلوك cancel القائم
        # محفوظ — لا مساس بالحراسة أعلاه).
        await state.clear()
        # حفظ lang في state ليستخدمها كل handler تالٍ في السلسلة
        # [NAV-CAT v3.0 / المرحلة 4 — 4.1/4.3] + سياق البطاقة (القسم والصفحة
        # التي فُتح منها المنتج) — تستهلكه شاشات الإلغاء/النهاية الذكية
        # للعودة للمنتج/للقسم بنفس الصفحة (P-06/P-12).
        await state.update_data(
            product_id=product_id, lang=lang,
            category_id=callback_data.category_id,
            page=callback_data.page)
        await state.set_state(PurchaseFSM.applying_coupon)
        
        builder = InlineKeyboardBuilder()
        builder.row(InlineKeyboardButton(
            text=get_text("purchase_btn_skip_coupon", lang),
            callback_data="skip_coupon"
        ))
        builder.row(InlineKeyboardButton(
            text=get_text("btn_cancel", lang),
            callback_data="cancel_purchase"
        ))
        
        await callback.message.edit_text(
            f"{get_text('purchase_product_title', lang)} {escape(product.name)}\n"
            f"{get_text('purchase_price_label', lang)} {Decimal(product.price_usd)/100:.2f}$\n\n"
            f"{get_text('purchase_enter_coupon', lang)}",
            reply_markup=builder.as_markup(),
            parse_mode="HTML"
        )
        await callback.answer()
        # [FIX purchase_start-leak] تحرير قفل بدء الشراء فور عرض خطوة الكوبون.
        # القفل القديم لم يُحرَّر أبداً (TTL=600s) فكانت أي محاولة شراء ثانية
        # لنفس المنتج خلال 10 دقائق تُحجب برسالة "قيد المعالجة يرجى الانتظار"
        # حتى بعد إتمام الشراء الأول أو إلغائه. الحماية المالية الفعلية ضد
        # الخصم المزدوج هي قفل purchase_confirm في execute_purchase_handler
        # (acquire → execute → release) ولم تُمس.
        if guard:
            try:
                await guard.release(order_id=product_id, user_id=user.telegram_id, action="purchase_start")
            except Exception as rel_err:
                logger.warning(f"[FIX purchase_start-leak] فشل تحرير القفل: {rel_err}")
        lock_held = False
    except Exception as e:
        logger.error(f"Error in start_purchase: {e}")
        # [NAV-CAT v3.0 / المرحلة 4 — 4.9/P-58] تحرير قفل البدء عند الاستثناء —
        # استثناء بين acquire والتحرير السعيد كان يحتجز القفل 600 ثانية.
        if guard and lock_held:
            try:
                await guard.release(order_id=callback_data.product_id,
                                    user_id=user.telegram_id,
                                    action="purchase_start")
            except Exception as rel_err:
                logger.warning(
                    f"[NAV-CAT v3.0/4.9] فشل تحرير قفل purchase_start في except: {rel_err}")
        # [NAV-CAT v3.0 / المرحلة 4 — 4.11] مرور lang الفعلي بدل "ar" المثبت.
        await callback.answer(get_text("err_generic_short", lang))

@router.callback_query(F.data == "cancel_purchase")
async def cancel_purchase(callback: CallbackQuery, state: FSMContext):
    """إلغاء عملية الشراء — [NAV-CAT v3.0 / المرحلة 4 — 4.1/P-06] شاشة ترمّم:
    [⬅️ العودة للمنتج] (بطاقة المنتج نفسها بنفس القسم/الصفحة) + [🏠 الرئيسية]
    بدل الشاشة العامة السابقة؛ عند غياب سياق الرحلة (زر عتيق) تبقى الشاشة
    العامة القائمة (رئيسية + متجر) — لا انحدار.
    """
    # استعادة lang من FSM state
    data = await state.get_data()
    lang = data.get("lang", "ar")
    product_id = data.get("product_id")
    category_id = data.get("category_id")
    page = data.get("page")
    await state.clear()
    builder = InlineKeyboardBuilder()
    if product_id:
        builder.row(InlineKeyboardButton(
            text=get_text("purchase_btn_back_to_product", lang),
            callback_data=ProductCallback(
                action="view", product_id=product_id,
                category_id=category_id, page=page).pack()
        ))
    builder.row(InlineKeyboardButton(
        text=get_text("btn_main_menu", lang),
        callback_data=MainMenuCallback(action="back_to_main").pack()
    ))
    if not product_id:
        builder.row(InlineKeyboardButton(
            text=get_text("btn_store", lang),
            callback_data=CategoryCallback(action="browse").pack()
        ))
    await callback.message.edit_text(
        get_text("purchase_cancelled", lang),
        reply_markup=builder.as_markup()
    )
    await callback.answer()

@router.callback_query(F.data == "skip_coupon", PurchaseFSM.applying_coupon)
async def skip_coupon(callback: CallbackQuery, state: FSMContext, user: User):
    """تخطي مرحلة الكوبون والذهاب للتأكيد أو طلب معرف اللاعب"""
    # [NAV-CAT v3.0 / المرحلة 4 — 4.11] lang آمن قبل try لفرع except.
    lang = "ar"
    try:
        # استعادة lang من FSM state (user متوفر هنا)
        data = await state.get_data()
        lang = data.get("lang", get_user_language(user))
        product_id = data.get("product_id")
        product = await catalog_service.get_product_details(product_id)

        # [PHASE_10.P3v2 / S7 — عائد الفحص M-06] منتج حُذف منتصف الرحلة:
        # الكود القديم يمرر product=None لشاشة التأكيد التي تفترض وجوده ←
        # AttributeError ← toast عام والحالة تبقى معلقة بلا لوحة. الآن:
        # رسالة واضحة + تصفير + زر عودة (نمط معالجة الكوبون يُعمَّم).
        if product is None:
            await state.clear()
            builder = InlineKeyboardBuilder()
            builder.row(InlineKeyboardButton(
                text=get_text("btn_main_menu", lang),
                callback_data=MainMenuCallback(action="back_to_main").pack()
            ))
            builder.row(InlineKeyboardButton(
                text=get_text("btn_store", lang),
                callback_data=CategoryCallback(action="browse").pack()
            ))
            await callback.message.edit_text(
                get_text("purchase_product_unavailable", lang),
                reply_markup=builder.as_markup()
            )
            await callback.answer()
            return

        # [PHASE_9 / T4] منتج مزود ← مسار فحص الاسم (لا يتقاطع مع المسار اليدوي).
        if product and product.provider_code:
            await _provider_purchase_step(callback, state, product, lang)
            await callback.answer()
            return

        if product and product.effective_requires_player_id:
            await state.set_state(PurchaseFSM.waiting_for_player_id)
            builder = InlineKeyboardBuilder()
            builder.row(InlineKeyboardButton(
                text=get_text("purchase_btn_skip_player_id", lang),
                callback_data="skip_player_id"
            ))
            # [NAV-CAT v3.0 / المرحلة 4 — 4.2] [⬅️ رجوع] بجوار [❌ إلغاء] —
            # خطوة المعرف تعود لخطوة الكوبون مع بقاء البيانات.
            builder.row(_purchase_back_button(lang, "coupon"),
                        InlineKeyboardButton(
                            text=get_text("btn_cancel", lang),
                            callback_data="cancel_purchase"
                        ))
            await callback.message.edit_text(
                get_text("purchase_player_id_required", lang),
                reply_markup=builder.as_markup(),
                parse_mode="HTML"
            )
        else:
            await show_purchase_confirmation(callback, state, product_id, None, lang)
        await callback.answer()
    except Exception as e:
        logger.error(f"خطأ في تخطي الكوبون: {e}")
        # [NAV-CAT v3.0 / المرحلة 4 — 4.11] مرور lang الفعلي بدل "ar" المثبت.
        await callback.answer(get_text("err_generic_short", lang))

@router.callback_query(F.data == "skip_player_id", PurchaseFSM.waiting_for_player_id)
async def skip_player_id(callback: CallbackQuery, state: FSMContext):
    """تخطي إدخال معرف اللاعب — ممنوع لمنتج مزود يتطلب المعرف (الشحن مستحيل بلا لاعب)."""
    data = await state.get_data()
    lang = data.get("lang", "ar")
    product = await catalog_service.get_product_details(data['product_id'])
    # [PHASE_10.P3v2 / S7 — M-06] منتج محذوف منتصف الرحلة ← خروج نظيف
    # (كان يمرر None لشاشة التأكيد ← AttributeError ← حالة معلقة بلا لوحة).
    if product is None:
        await state.clear()
        builder = InlineKeyboardBuilder()
        builder.row(InlineKeyboardButton(
            text=get_text("btn_main_menu", lang),
            callback_data=MainMenuCallback(action="back_to_main").pack()
        ))
        await callback.message.edit_text(
            get_text("purchase_product_unavailable", lang),
            reply_markup=builder.as_markup()
        )
        await callback.answer()
        return
    if product and product.provider_code:
        if product.effective_requires_player_id:
            # [PHASE_9 / T4] لا تخطٍّ لمنتج مزود يتطلب معرفاً — طلب المعرف مجدداً
            # بلا زر تخطٍّ (زر الإلغاء متاح دائماً).
            # [NAV-CAT v3.0 / المرحلة 4 — 4.2] + [⬅️ رجوع] لخطوة الكوبون.
            await state.set_state(PurchaseFSM.waiting_for_player_id)
            builder = InlineKeyboardBuilder()
            builder.row(_purchase_back_button(lang, "coupon"),
                        InlineKeyboardButton(
                            text=get_text("btn_cancel", lang),
                            callback_data="cancel_purchase"
                        ))
            await callback.message.edit_text(
                get_text("purchase_player_id_required_no_skip", lang),
                reply_markup=builder.as_markup(),
                parse_mode="HTML"
            )
            await callback.answer()
            return
        await _provider_purchase_step(callback, state, product, lang)
        await callback.answer()
        return
    await show_purchase_confirmation(callback, state, data['product_id'], data.get('coupon_code'), lang)
    await callback.answer()

@router.message(PurchaseFSM.waiting_for_player_id)
async def handle_player_id_input(message: Message, state: FSMContext, user: User):
    """معالجة إدخال معرف اللاعب"""
    # [HIGH-04 FIX] فحص حالة المستخدم هنا لمنع إكمال الشراء بعد حظره أثناء FSM
    if user.is_blocked:
        await state.clear()
        # [NAV-CAT v3.0 / المرحلة 4 — 4.11] نص صلب ← مفتاح i18n بلغة المستخدم
        # الفعلية (كانت عربية صلبة حتى لزبون EN).
        # [NAV-CAT v3.0 / المرحلة 6 — صفر شاشات ميتة] شاشة الحظر طرفية —
        # زر الرئيسية (يمسح الرحلة عند الوصول R12).
        await message.answer(get_text("purchase_account_blocked",
                                      get_user_language(user)),
                             reply_markup=_fail_home_keyboard(
                                 get_user_language(user)).as_markup())
        return
    # استعادة lang من FSM state (لا user object هنا)
    data = await state.get_data()
    lang = data.get("lang", "ar")
    # [PHASE_10.P3v2 / S7 — عائد الفحص S-07] ملصق/صورة أثناء إدخال المعرف
    # كان يقتل الرحلة كلها (message.text=None ← ميدلوير الأخطاء يمسح FSM).
    if await _reject_non_text(message, lang):
        return
    player_id = message.text.strip()
    if not player_id:
        await message.answer(get_text("purchase_invalid_player_id", lang))
        return

    # [MED-NEW-01 FIX] حد أقصى للطول + رفض المحتوى غير الصالح
    if len(player_id) > 64:
        await message.answer(get_text("purchase_invalid_player_id", lang))
        return
    # السماح بالأحرف والأرقام والشرطات والنقاط فقط (أشكال معرفات الألعاب الشائعة)
    import re
    if not re.match(r'^[\w\-\.]{1,64}$', player_id):
        await message.answer(get_text("purchase_invalid_player_id", lang))
        return

    await state.update_data(player_id=player_id)
    # [PHASE_9 / T4] منتج مزود ← مسار السيرفر ثم فحص الاسم قبل أي خصم.
    product = await catalog_service.get_product_details(data['product_id'])
    # [PHASE_10.P3v2 / S7 — M-06] منتج محذوف منتصف الرحلة ← خروج نظيف
    if product is None:
        await state.clear()
        builder = InlineKeyboardBuilder()
        builder.row(InlineKeyboardButton(
            text=get_text("btn_main_menu", lang),
            callback_data=MainMenuCallback(action="back_to_main").pack()
        ))
        await message.answer(
            get_text("purchase_product_unavailable", lang),
            reply_markup=builder.as_markup()
        )
        return
    if product and product.provider_code:
        await _provider_purchase_step(message, state, product, lang)
        return
    await show_purchase_confirmation(message, state, data['product_id'], data.get('coupon_code'), lang)

@router.callback_query(F.data == "confirm_final_purchase", PurchaseFSM.confirming_purchase)
async def execute_purchase_handler(callback: CallbackQuery, state: FSMContext, user: User):
    """تنفيذ عملية الشراء النهائية"""
    # [NAV-CAT v3.0 / المرحلة 4 — 4.11] lang آمن قبل try لفرع except الخارجي.
    lang = "ar"
    try:
        data = await state.get_data()
        lang = data.get("lang", get_user_language(user))
        product_id = data.get("product_id")
        # [NAV-CAT v3.0 / المرحلة 4 — 4.3] سياق البطاقة (القسم/الصفحة) — يُقرأ
        # قبل state.clear() لتبقى متاحة لأزرار شاشات النهاية الذكية.
        category_id = data.get("category_id")
        from_page = data.get("page")

        # HIGH-02: منع الخصم المزدوج عند الضغط السريع على "تأكيد"
        # [PHASE_10.P3v2 / S6 — عائد الفحص S-06/M-01] عقد
        # utils/idempotency.py:44-58 لم يكن ملتقطاً: انقطاع Redis يرفع
        # IdempotencyError فيلتقطه except العام فيرى الزبون «❌ حدث خطأ.»
        # بدل رسالة «الخدمة غير متاحة مؤقتاً» المخصصة (مع تنبيه أدمن).
        guard = get_idempotency_guard()
        if guard:
            try:
                acquired = await guard.acquire(
                    order_id=product_id, user_id=user.telegram_id,
                    action="purchase_confirm")
            except IdempotencyError as idem_err:
                logger.critical(
                    "[PHASE_10.P3v2/S6] Redis غير متاح أمام حارس الشراء — "
                    "رفض fail-closed: %s", idem_err)
                try:
                    from services.notification_admin_alerts import _notify_admins_critical_failure
                    await _notify_admins_critical_failure(
                        f"⚠️ [S6] حارس idempotency للشراء غير متاح (Redis down) — "
                        f"شراء المستخدم {user.telegram_id} مرفوض fail-closed: "
                        f"{idem_err}",
                        alert_key="idempotency_redis_down_purchase")
                except Exception as alert_err:  # التنبيه لا يكسر المسار أبداً
                    logger.warning(
                        "[PHASE_10.P3v2/S6] فشل تنبيه الأدمن: %s", alert_err)
                await callback.answer(
                    get_text("service_temporary_unavailable", lang),
                    show_alert=True)
                return
            if not acquired:
                # [NAV-CAT v3.0 / المرحلة 4 — 4.11] نص صلب ← مفتاح i18n بمرور lang الفعلي.
                await callback.answer(get_text("cart_processing_wait", lang), show_alert=True)
                return

        coupon_code = data.get("coupon_code")

        # [PHASE_10 / 1-2 — E-02] بوابة صحة المزود قبل الخصم: قراءة المنتج
        # (جلسة قصيرة تُغلق) ثم البوابة (نداء HTTP خارج أي جلسة — CORE-020)
        # ثم execute_purchase بجلسته — لا خصم أبداً والمزود موقوف/معطّل.
        # [PHASE_10.P3 / F1 — F-01] البوابة تفحص أيضاً كفاية الرصيد لهذه
        # الباقة حصراً (provider_cost_cents): رصيد مزود لا يغطي التكلفة =
        # منع قبل الخصم بدل دورة خصم/استرجاع كاملة (gate_product موجود
        # أصلاً قبل البوابة — بلا أي نداء إضافي).
        gate_product = await catalog_service.get_product_details(product_id)
        if gate_product is not None and getattr(gate_product, "provider_code", None):
            gate_ok, gate_reason = await provider_purchase_gate(
                str(gate_product.provider_code),
                required_cost_cents=getattr(
                    gate_product, "provider_cost_cents", None),
            )
            if not gate_ok:
                logger.warning(
                    "[PHASE_10] بوابة الشراء منعت الخصم (السبب: %s)", gate_reason)
                if guard:
                    try:
                        await guard.release(
                            order_id=product_id, user_id=user.telegram_id,
                            action="purchase_confirm")
                    except Exception as rel_err:
                        logger.warning("[PHASE_10] فشل تحرير قفل البوابة: %s", rel_err)
                await state.clear()
                await callback.message.edit_text(
                    get_text("purchase_provider_unavailable", lang),
                    parse_mode="HTML"
                )
                await callback.answer()
                return

        try:
            player_id = data.get("player_id")
            charname = data.get("charname")
            verified_nickname = data.get("verified_nickname")
            success, message, order = await order_service.execute_purchase(
                user_id=user.telegram_id,
                product_id=product_id,
                coupon_code=coupon_code,
                player_id=player_id,
                server_id=data.get("server_id"),
                charname=charname,
                verified_nickname=verified_nickname,
            )

            if success:
                # [PHASE_10.P3v2 / S6 — عائد الفحص S-06] بيانات الرحلة
                # استُهلكت في الطلب: مسح الحالة فور نجاح الـ commit (قبل
                # dispatch لا بعده) — ضغطة ثانية على زر «تأكيد الشراء» في
                # أي رسالة تأكيد قديمة بالمحادثة لا تجد FSM فلا تصل لهذا
                # المعالج أصلاً. المسح كان يتأخر حتى ما بعد dispatch
                # (~30 ث) فتبقى نافذة شراء مزدوج مفتوحة طوالها.
                await state.clear()
                order_id = order.id if order else 'N/A'
                final_price = order.price_usd if order else 0
                delivery_data = order.delivery_data if order else None
                is_auto = True if delivery_data else False

                # [PHASE_10.P3v2 / S6 — عائد الفحص S-06] القفل كان يُحرَّر
                # فور النجاح قبل نداء dispatch: خلال نافذة الإرسال (~30 ث)
                # يكتسب ضغطٌ ثانٍ القفلَ المحرَّر وينفّذ شراءً ثانياً كاملاً
                # (خصم + طلب). الآن يبقى القفل محتجزاً حتى نهاية dispatch
                # وكل الرسائل (تحرير في finally) — لا شراء متسلسل. فشل
                # الرحلة (else/except أدناه) يحرر فوراً لإتاحة إعادة المحاولة.
                try:
                    # [PHASE_9 / T5.2] المرحلة ب لطلبات المزود: استدعاء مباشر (لا
                    # create_task) خارج معاملة execute_purchase المغلقة — قبل الرد
                    # على الزبون برسالة صادقة عن حالة الطلب (CORE-020).
                    provider_outcome = None
                    if order is not None and getattr(order, "provider_code", None):
                        from services.provider_dispatch_service import dispatch
                        # [PHASE_10 / 1-4 — E-05] رد فوري قصير قبل نداء الإرسال:
                        # الزبون يرى «جارٍ التنفيذ» خلال أقل من ثانية بدل صمت
                        # يصل إلى 30 ثانية حتى انتهاء مهلة HTTP للمزود.
                        try:
                            await callback.message.edit_text(
                                get_text("purchase_provider_processing", lang),
                                parse_mode="HTML"
                            )
                        except Exception as edit_err:
                            logger.warning(
                                "[PHASE_10] فشل الرد الفوري قبل الإرسال: %s", edit_err)
                        try:
                            provider_outcome = await dispatch(
                                order.id, bot=callback.bot, notify=False)
                        except Exception as dispatch_err:
                            logger.error(
                                f"[T5] فشل إرسال الطلب {order.id} للمزود ({dispatch_err}) — "
                                f"يبقى IN_PROGRESS ويتولاه المراقب الدوري")
                            provider_outcome = "transient"

                    if provider_outcome is not None:
                        # نصوص رحلة المزود (لا تفاصيل مزود داخلية للزبون):
                        if provider_outcome == "completed":
                            fresh = await order_service.get_order_by_id(order_id) if order_id != 'N/A' else None
                            nickname = ""
                            if fresh and fresh.delivery_data:
                                try:
                                    nickname = str(json.loads(fresh.delivery_data).get("nickname") or "")
                                except Exception:
                                    nickname = ""
                            product_obj = await catalog_service.get_product_details(product_id)
                            # [PHASE_10.P3v2 / S3 — عائد الفحص S-03] كلا القيمتين
                            # مصدره رد المزود/كتالوجه المُزامَن (مصدر خارجي) وتُرسلان
                            # بـ parse_mode=HTML — بلا تهريب: اسم فيه <a href=...>
                            # يظهر كرابط قابل للنقر عند الزبون، ووسوم غير موازنة تفشل
                            # الإرسال كلياً (نفس عيب المسار الموازي في finalize).
                            p_name = escape(str(getattr(product_obj, 'name', 'الباقة')))
                            nickname = escape(nickname)
                            if nickname:
                                success_text = get_text(
                                    "purchase_provider_completed", lang,
                                    package=p_name, nickname=nickname,
                                    player_id=player_id or "", order_id=order_id)
                            else:
                                success_text = get_text(
                                    "purchase_provider_completed_no_nickname", lang,
                                    package=p_name, player_id=player_id or "",
                                    order_id=order_id)
                        elif provider_outcome == "refunded":
                            success_text = get_text(
                                "purchase_provider_refunded", lang, order_id=order_id)
                        else:
                            # pending / transient / paused — قيد التنفيذ، المراقب يحسم.
                            success_text = get_text(
                                "purchase_provider_in_progress", lang, order_id=order_id)
                    elif is_auto and delivery_data:
                        success_text = get_text(
                            "purchase_success_auto", lang,
                            order_id=order_id,
                            delivery_data=escape(delivery_data)
                        )
                    else:
                        success_text = get_text(
                            "purchase_success_manual", lang,
                            order_id=order_id
                        )

                    # [NAV-CAT v3.0 / المرحلة 4 — 4.3/P-12] شاشة نهاية ذكية:
                    # [📦 طلباتي] + [🛍 متابعة التسوق] (قسم المنتج بنفس الصفحة)
                    # — يشمل فروع المزود (completed/refunded/in_progress) لأنها
                    # تصب كلها في هذا التعديل الوحيد.
                    await callback.message.edit_text(
                        success_text, parse_mode="HTML",
                        reply_markup=_purchase_end_keyboard(
                            lang, category_id, from_page).as_markup())

                    try:
                        # [FIX admin-notif] استدعاء notify_admins_new_order — الدالة كانت
                        # موجودة بلا أي مستدعٍ (dead code)، فلم يصل للأدمن أي إشعار DM
                        # بطلب جديد، والوحيد ما يصل كان رسالة قناة السجلات فقط. الآن:
                        # DM لكل مشرف (بالمعرف الحقيقي للمستخدم) + سجل القناة معاً،
                        # وتشمل معرف اللاعب player_id إن وُجد (مهم للطلبات اليدوية).
                        # [PHASE_10.P3 / F2-أ — F-02] الإشعار صار يحمل الحقيقة:
                        # النوع (شحن تلقائي/يدوي) والنتيجة الفعلية بعد dispatch —
                        # الطلب المسترجع فوراً بفشل المزود يظهر بلونه الحقيقي، لا
                        # كأنه نجح.
                        bot = callback.bot
                        product_obj = await catalog_service.get_product_details(product_id)
                        p_name = str(getattr(product_obj, 'name', 'منتج غير معروف'))
                        is_provider_order = bool(
                            order is not None
                            and getattr(order, "provider_code", None))
                        if is_provider_order:
                            execution_type = "provider"
                            # paused = لم يُرسل بعد (يبقى IN_PROGRESS) — أصدق
                            # وصف إداري له «قيد الإرسال» (توثيق في ملاحظات
                            # التنفيذ: تحويل paused→transient للعرض فقط).
                            outcome = {
                                "completed": "completed",
                                "refunded": "refunded",
                                "pending": "pending",
                                "transient": "transient",
                                "paused": "transient",
                            }.get(provider_outcome, "transient")
                        else:
                            execution_type = "manual"
                            outcome = ("completed" if (is_auto and delivery_data)
                                       else "paid")
                        await notification_service.notify_admins_new_order(
                            bot=bot,
                            order_id=order_id,
                            user_id=user.telegram_id,
                            product_id=p_name,
                            price_usd=final_price,
                            username=user.first_name or str(user.telegram_id),
                            player_id=player_id,
                            execution_type=execution_type,
                            outcome=outcome,
                        )
                    except Exception as notify_err:
                        logger.error(f"Notification error: {notify_err}")
                finally:
                    # [PHASE_10.P3v2 / S6] التحرير هنا لا فور النجاح: القفل يبقى
                    # محتجزاً خلال كامل نافذة dispatch (~30 ث) — الضغطة الثانية
                    # على زر تأكيد قديم تصطدم به ولا تُنشئ طلباً ثانياً.
                    if guard:
                        try:
                            await guard.release(
                                order_id=product_id,
                                user_id=user.telegram_id,
                                action="purchase_confirm"
                            )
                        except Exception as rel_err:
                            logger.warning(
                                f"[PHASE_10.P3v2/S6] فشل تحرير قفل idempotency "
                                f"بعد اكتمال dispatch: {rel_err}")
            else:
                # [HIGH-01 FIX] تحرير القفل عند فشل الشراء لإتاحة إعادة المحاولة فوراً
                if guard:
                    await guard.release(order_id=product_id, user_id=user.telegram_id, action="purchase_confirm")
                # [NAV-CAT v3.0 / المرحلة 4 — 4.10-ب] سباق انتهاء الكوبون: الخدمة
                # تعيد مفتاح i18n خاماً (err_coupon_expired...) — نترجمه قبل
                # العرض كما يفعل المسار المسبق handle_coupon_input (لا مفتاح
                # خام يصل الزبون).
                reason_text = translate_if_key(message, lang)
                # [NAV-CAT v3.0 / المرحلة 4 — 4.3/P-12] أزرار نهاية واعية:
                # فشل بالرصيد ← [💳 اشحن رصيدك] + [⬅️ العودة للمنتج]؛
                # فشل آخر ← [⬅️ العودة للمنتج] + [🏠 الرئيسية].
                end_builder = InlineKeyboardBuilder()
                if product_id:
                    end_builder.row(InlineKeyboardButton(
                        text=get_text("purchase_btn_back_to_product", lang),
                        callback_data=ProductCallback(
                            action="view", product_id=product_id,
                            category_id=category_id, page=from_page).pack()
                    ))
                if _looks_like_balance_failure(reason_text, lang):
                    end_builder.row(InlineKeyboardButton(
                        text=get_text("purchase_btn_charge_balance", lang),
                        callback_data=WalletCallback(action="deposit").pack()
                    ))
                else:
                    end_builder.row(InlineKeyboardButton(
                        text=get_text("btn_main_menu", lang),
                        callback_data=MainMenuCallback(action="back_to_main").pack()
                    ))
                await callback.message.edit_text(
                    get_text("purchase_failed", lang, reason=reason_text),
                    parse_mode="HTML",
                    reply_markup=end_builder.as_markup()
                )
        except Exception as exec_err:
            logger.error(f"Critical error in confirm_purchase: {exec_err}")
            # [HIGH-01 FIX] تحرير القفل عند استثناء غير متوقع
            if guard:
                await guard.release(order_id=product_id, user_id=user.telegram_id, action="purchase_confirm")
            # [NAV-CAT v3.0 / المرحلة 4 — 4.3] الاستثناء الحرج أيضاً يحصل على
            # أزرار خروج واعية ([⬅️ العودة للمنتج] + [🏠 الرئيسية]) بدل شاشة
            # ميتة بلا أزرار.
            err_builder = InlineKeyboardBuilder()
            if product_id:
                err_builder.row(InlineKeyboardButton(
                    text=get_text("purchase_btn_back_to_product", lang),
                    callback_data=ProductCallback(
                        action="view", product_id=product_id,
                        category_id=category_id, page=from_page).pack()
                ))
            err_builder.row(InlineKeyboardButton(
                text=get_text("btn_main_menu", lang),
                callback_data=MainMenuCallback(action="back_to_main").pack()
            ))
            await callback.message.edit_text(
                get_text("purchase_error_contact_support", lang),
                parse_mode="HTML",
                reply_markup=err_builder.as_markup()
            )
        
        await state.clear()
        await callback.answer()
    except Exception as e:
        logger.error(f"خطأ في تنفيذ الشراء: {e}")
        # [NAV-CAT v3.0 / المرحلة 4 — 4.11] مرور lang الفعلي بدل "ar" المثبت.
        await callback.answer(get_text("err_generic_short", lang))

@router.message(PurchaseFSM.applying_coupon)
async def handle_coupon_input(message: Message, state: FSMContext, user: User):
    """معالجة إدخال الكوبون والتحقق منه"""
    # [NAV-CAT v3.0 / المرحلة 4 — 4.11] lang آمن قبل try لفرع except.
    lang = "ar"
    try:
        # استعادة lang من FSM state
        data = await state.get_data()
        lang = data.get("lang", get_user_language(user))
        # [PHASE_10.P3v2 / S7 — عائد الفحص S-07] ملصق/صورة أثناء إدخال
        # الكوبون كان يقتل الرحلة (message.text=None ← AttributeError).
        if await _reject_non_text(message, lang):
            return
        coupon_code = message.text.strip().upper()
        product_id = data.get("product_id")
        
        product = await catalog_service.get_product_details(product_id)
        if not product:
            # [NAV-CAT v3.0 / المرحلة 6 — صفر شاشات ميتة] شاشة طرفية — الرئيسية.
            await message.answer(get_text("purchase_product_unavailable", lang),
                                 reply_markup=_fail_home_keyboard(lang).as_markup())
            await state.clear()
            return

        is_valid, res_key = await coupon_service.validate_coupon(coupon_code, user.telegram_id, product.price_usd)
        
        if is_valid:
            coupon = await coupon_service.get_coupon_by_code(coupon_code)
            discount = await coupon_service.calculate_discount(coupon, product.price_usd)
            await message.answer(f"✅ {get_text(res_key, lang, discount=f'{Decimal(discount)/100:.2f}')}")
            await state.update_data(coupon_code=coupon_code)
            # [PHASE_9 / T4] منتج مزود ← مسار فحص الاسم (لا يتقاطع مع المسار اليدوي).
            if product.provider_code:
                await _provider_purchase_step(message, state, product, lang)
            elif product.effective_requires_player_id:
                await state.set_state(PurchaseFSM.waiting_for_player_id)
                builder = InlineKeyboardBuilder()
                builder.row(InlineKeyboardButton(
                    text=get_text("purchase_btn_skip_player_id", lang),
                    callback_data="skip_player_id"
                ))
                # [NAV-CAT v3.0 / المرحلة 4 — 4.2] [⬅️ رجوع] بجوار [❌ إلغاء].
                builder.row(_purchase_back_button(lang, "coupon"),
                            InlineKeyboardButton(
                                text=get_text("btn_cancel", lang),
                                callback_data="cancel_purchase"
                            ))
                await message.answer(
                    get_text("purchase_player_id_required", lang),
                    reply_markup=builder.as_markup(),
                    parse_mode="HTML"
                )
            else:
                await show_purchase_confirmation(message, state, product_id, coupon_code, lang)
        else:
            builder = InlineKeyboardBuilder()
            builder.row(InlineKeyboardButton(
                text=get_text("purchase_btn_skip_coupon", lang),
                callback_data="skip_coupon"
            ))
            builder.row(InlineKeyboardButton(
                text=get_text("btn_cancel", lang),
                callback_data="cancel_purchase"
            ))
            # [PHASE_10.P3v2 / S5 — عائد الفحص S-05] فرع الفشل كان يقيّم
            # Decimal(coupon.min_amount) بينما coupon يُعرَّف في فرع النجاح
            # فقط ← NameError يلتقطه except العام فيرى الزبون «❌ حدث خطأ.»
            # بدل سبب الرفض الحقيقي. جلب كائن الكوبون هنا (نفس نمط السلة
            # handlers/cart.py:136-139) — والقيمة تنساب للقالب مهربة بالقالب.
            amount = ""
            if res_key == "err_coupon_min_amount":
                failed_coupon = await coupon_service.get_coupon_by_code(coupon_code)
                if failed_coupon is not None and failed_coupon.min_amount:
                    amount = f"{Decimal(failed_coupon.min_amount)/100:.2f}"
            await message.answer(
                get_text("purchase_coupon_invalid", lang,
                         reason=get_text(res_key, lang, amount=amount)),
                reply_markup=builder.as_markup()
            )
    except Exception as e:
        logger.error(f"Error in handle_coupon_input: {e}")
        # [NAV-CAT v3.0 / المرحلة 4 — 4.11] مرور lang الفعلي بدل "ar" المثبت.
        # [NAV-CAT v3.0 / المرحلة 6 — صفر شاشات ميتة] خطأ داخلي — الرئيسية.
        await message.answer(get_text("err_generic_short", lang),
                             reply_markup=_fail_home_keyboard(lang).as_markup())

# ═══════════════════════════════════════════════════════════════════════════
# [PHASE_9 / T4] مسار منتجات المزود: معرف اللاعب ← السيرفر ← فحص الاسم
# إلزامي قبل الخصم (لا شراء بلا تحقق أو تأكيد كتابي مزدوج — قرار محسوم).
# المسار اليدوي القائم أعلاه لم يُلمس إلا في نقاط التفريع الثلاث أعلاه.
# ═══════════════════════════════════════════════════════════════════════════

async def _flow_send(event, text: str, reply_markup=None):
    """إرسال/تعديل رسالة خطوة من خطوات المسار — CallbackQuery يعدّل، Message يرسل.

    الكشف: النوع الحقيقي أولاً ثم البط (حدث له data+message = شبيه كولباك —
    يخدم الاختبارات التي تستدعي الدوال بأحداث مزيفة بنفس الشكل).
    """
    if isinstance(event, CallbackQuery) or (
            hasattr(event, "data") and hasattr(event, "message")):
        await event.message.edit_text(text, reply_markup=reply_markup, parse_mode="HTML")
    else:
        await event.answer(text, reply_markup=reply_markup, parse_mode="HTML")


async def _provider_purchase_step(event, state: FSMContext, product, lang: str):
    """موجّه مسار المزود: معرف اللاعب ← السيرفر (إن لزم) ← اسم اللاعب
    (إن لزم) ← فحص الاسم ← التأكيد."""
    data = await state.get_data()
    player_id = data.get("player_id")

    # 1) يتطلب معرفاً وليس لدينا واحد ← اطلبه (بلا زر تخطٍّ — الشحن مستحيل بدونه).
    if product.effective_requires_player_id and not player_id:
        await state.set_state(PurchaseFSM.waiting_for_player_id)
        builder = InlineKeyboardBuilder()
        # [NAV-CAT v3.0 / المرحلة 4 — 4.2] [⬅️ رجوع] لخطوة الكوبون بجوار الإلغاء.
        builder.row(_purchase_back_button(lang, "coupon"),
                    InlineKeyboardButton(
                        text=get_text("btn_cancel", lang),
                        callback_data="cancel_purchase"
                    ))
        await _flow_send(event, get_text("purchase_player_id_required_no_skip", lang),
                         builder.as_markup())
        return

    # 2) لا يتطلب معرفاً ولا اسماً ← لا فحص اسم ممكن/لازم ← التأكيد المباشر.
    # ([PHASE_10 / 1-1] باقة بلا معرف لكن مع requiresCharName — حالة نادرة —
    # تبقى داخل المسار: خطوة الاسم قبل التأكيد؛ دفاع execute_purchase يحسمها.)
    if (not product.effective_requires_player_id
            and not getattr(product, "requires_charname", False)):
        await show_purchase_confirmation(event, state, data.get("product_id"),
                                         data.get("coupon_code"), lang)
        return

    # 3) يتطلب سيرفر ولم يُدخل ← خطوة السيرفر (server-options بكاش 24 ساعة).
    if product.requires_server_id and not data.get("server_id"):
        await _server_options_step(event, state, product, lang)
        return

    # 4) السيرفر مكتمل (أو غير مطلوب) ← الاسم إن لزم ثم فحص الاسم.
    await _after_server_charname_then_namecheck(event, state, product, lang)


async def _after_server_charname_then_namecheck(event, state: FSMContext, product, lang: str):
    """[PHASE_10 / 1-1 — E-01] بعد اكتمال السيرفر (أو تخطيه بserverMode=none
    أو عدم طلب اللعبة له أصلاً): خطوة اسم اللاعب إن طلبتها الباقة
    (requiresCharName) — إلزامية قبل أي فحص أو خصم لأن نداء إنشاء الطلب
    يرفض الباقة بدونه برمز 400 ثم استرجاع فوري — ثم فحص الاسم.

    مساعد مشترك لكل نقاط خروج خطوة السيرفر الثلاث (select/manual/none) كي
    لا يتخطى أي مسار خطوة الاسم — بلا عودة للموجّه (تلافياً أي دوران)."""
    data = await state.get_data()
    if (getattr(product, "requires_charname", False)
            and not (data.get("charname") or "").strip()):
        await state.set_state(PurchaseFSM.waiting_for_player_name)
        # [NAV-CAT v3.0 / المرحلة 4 — 4.2] وجهة الرجوع الديناميكية: خطوة
        # السيرفر إن كانت قد عُرضت فعلاً (server_step_mode مسجل عند عرضها)،
        # وإلا خطوة المعرف إن كانت مطلوبة، وإلا خطوة الكوبون — الرجوع يعيد
        # دائماً للخطوة السابقة الفعلية لا لموضع افتراضي.
        if data.get("server_step_mode"):
            back_target = "server"
        elif product.effective_requires_player_id:
            back_target = "player_id"
        else:
            back_target = "coupon"
        builder = InlineKeyboardBuilder()
        builder.row(_purchase_back_button(lang, back_target),
                    InlineKeyboardButton(
                        text=get_text("btn_cancel", lang),
                        callback_data="cancel_purchase"
                    ))
        await _flow_send(event, get_text("purchase_player_name_required", lang),
                         builder.as_markup())
        return
    await _provider_namecheck_step(event, state, product, lang)


async def _server_options_step(event, state: FSMContext, product, lang: str):
    """خطوة السيرفر: POST server-options مرة واحدة لكل لعبة (كاش Redis 24 ساعة).

    serverMode: "select" ← أزرار من server_list (القيمة تُرسل serverid) ·
    "manual" ← إدخال نصي حر (زون MLBB مثلاً) · "none" ← تخطَّ.
    فشل جلب الخيارات = فشل تقني ← هبوط آمن إلى الإدخال النصي اليدوي.
    """
    provider = get_provider(product.provider_code) if product.provider_code else None
    options: dict = {}
    fetch_failed = False
    if provider is not None:
        try:
            options = await get_server_options(
                provider, product.external_game_code,
                provider_id=product.provider_code) or {}
        except Exception as exc:
            logger.warning(
                "[T4] فشل جلب خيارات السيرفر لـ %s (%s) — هبوط إلى الإدخال اليدوي",
                product.external_game_code, exc)
            fetch_failed = True
            options = {}

    server_mode = str(options.get("serverMode") or "").strip().lower()
    server_list = [s for s in (options.get("server_list") or []) if isinstance(s, dict)]

    if server_mode == "select" and server_list:
        # [NAV-CAT v3.0 / المرحلة 4 — 4.2] تعليم وضع خطوة السيرفر — تستهلكه
        # وجهة الرجوع من خطوة الاسم (server) وحرْق شاشة الرجوع select/‏manual.
        await state.update_data(server_choices=server_list, server_page=0,
                                server_step_mode="select")
        await state.set_state(PurchaseFSM.waiting_for_server_id)
        # [PHASE_10 / 1-4 — E-06] ترقيم صفحات قائمة السيرفرات: صف واحد
        # ضخم من الأزرار يكسر حد تيليجرام (~100 زر/رسالة) — العرض صفحة
        # صفحة مع أزرار تنقل، والاختيار يبقى بمؤشر القائمة الكاملة
        # (srvopt:{index} كما هو — عقد الكولباك المجمّد).
        await _render_server_page(
            event, state, lang, page=0,
            back_target=("player_id" if product.effective_requires_player_id
                         else "coupon"))
        return

    if server_mode == "none" and not fetch_failed:
        # الخطة (T4): serverMode="none" ← تخطَّ — اللعبة لا تحتاج سيرفر أصلاً
        # (تعارض نظري مع requires_server_id على الباقة؛ كلمة server-options
        # الحاكمة للسلوك الفعلي).
        # [PHASE_10 / 1-1] عبر المساعد: خطوة الاسم إن لزمت ثم الفحص (E-01).
        await _after_server_charname_then_namecheck(event, state, product, lang)
        return

    # manual (أو وضع مجهول أو فشل تقني في الجلب) ← إدخال نصي حر.
    # [NAV-CAT v3.0 / المرحلة 4 — 4.2] تعليم الوضع manual + [⬅️ رجوع] للخطوة
    # السابقة (المعرف إن كان مطلوباً — السيرفر لا يُطلب إلا بعده — وإلا الكوبون).
    await state.update_data(server_step_mode="manual")
    await state.set_state(PurchaseFSM.waiting_for_server_id)
    builder = InlineKeyboardBuilder()
    builder.row(
        _purchase_back_button(
            lang,
            "player_id" if product.effective_requires_player_id else "coupon"),
        InlineKeyboardButton(
            text=get_text("btn_cancel", lang),
            callback_data="cancel_purchase"
        ))
    await _flow_send(event, get_text("purchase_server_id_required", lang),
                     builder.as_markup())


#: [PHASE_10 / 1-4] حجم صفحة السيرفرات — بلا زر الإلغاء وحده، يبقى هامش
#: أمان مريح تحت حد تيليجرام البالغ نحو 100 زر في الرسالة الواحدة.
SERVER_PAGE_SIZE = 40


async def _render_server_page(event, state: FSMContext, lang: str, *, page: int,
                             back_target: str = "player_id") -> None:
    """عرض صفحة من قائمة السيرفرات المخزنة في state (server_choices).

    صفحة = SERVER_PAGE_SIZE زر اختيار (مؤشر القائمة الكاملة في الكولباك)
    + زرا التنقل (السابق/التالي) عند تعدد الصفحات + زر الإلغاء دائماً.
    [NAV-CAT v3.0 / المرحلة 4 — 4.2] ``back_target``: وجهة زر [⬅️ رجوع]
    بجوار الإلغاء (المعرف أو الكوبون — يُحسبها المستدعي من أعلام المنتج).
    """
    data = await state.get_data()
    choices = data.get("server_choices") or []
    total_pages = max(1, -(-len(choices) // SERVER_PAGE_SIZE))
    page = max(0, min(page, total_pages - 1))
    await state.update_data(server_page=page)

    builder = InlineKeyboardBuilder()
    start = page * SERVER_PAGE_SIZE
    for index in range(start, min(start + SERVER_PAGE_SIZE, len(choices))):
        choice = choices[index]
        builder.row(InlineKeyboardButton(
            text=str(choice.get("label") or choice.get("value") or "?"),
            callback_data=f"srvopt:{index}"
        ))
    if total_pages > 1:
        nav_row = []
        if page > 0:
            nav_row.append(InlineKeyboardButton(
                text=get_text("purchase_server_page_prev", lang, page=page, total=total_pages),
                callback_data=f"srvpage:{page - 1}"))
        if page < total_pages - 1:
            nav_row.append(InlineKeyboardButton(
                text=get_text("purchase_server_page_next", lang, page=page + 1, total=total_pages),
                callback_data=f"srvpage:{page + 1}"))
        if nav_row:
            builder.row(*nav_row)
    # [NAV-CAT v3.0 / المرحلة 4 — 4.2] [⬅️ رجوع] بجوار [❌ إلغاء] — يعيد
    # لخطوة المعرف (أو الكوبون لباقة لا تطلب معرفاً) مع بقاء البيانات.
    builder.row(_purchase_back_button(lang, back_target),
                InlineKeyboardButton(
                    text=get_text("btn_cancel", lang),
                    callback_data="cancel_purchase"
                ))
    prompt = get_text("purchase_server_select_prompt", lang)
    if total_pages > 1:
        prompt += "\n" + get_text(
            "purchase_server_page_indicator", lang,
            page=page + 1, total=total_pages)
    await _flow_send(event, prompt, builder.as_markup())


@router.callback_query(F.data.startswith("srvpage:"), PurchaseFSM.waiting_for_server_id)
async def handle_server_page(callback: CallbackQuery, state: FSMContext):
    """[PHASE_10 / 1-4 — E-06] التنقل بين صفحات قائمة السيرفرات (لا إعادة
    جلب — القائمة الكاملة مخزنة في state من نداء server-options الوحيد).
    [PHASE_10.P3v2 / S7 — عائد الفحص S-07] الضغطة المزدوجة على نفس الصفحة
    كانت ترفع TelegramBadRequest(message is not modified) الذي يصعد
    لميدلوير الأخطاء فيمسح حالة FSM — الرحلة تُقتل. الآن يُبتلع الخطأ
    تحديداً بنمط بقية الشاشات (navigation.py/products.py) وأي خطأ آخر
    يُرفع كما هو."""
    data = await state.get_data()
    lang = data.get("lang", "ar")
    try:
        page = int(callback.data.split(":", 1)[1])
    except ValueError:
        page = 0
    try:
        await _render_server_page(callback, state, lang, page=page)
    except Exception as edit_err:
        if "message is not modified" not in str(edit_err).lower():
            raise
    await callback.answer()


@router.callback_query(F.data.startswith("srvopt:"), PurchaseFSM.waiting_for_server_id)
async def handle_server_option_selected(callback: CallbackQuery, state: FSMContext):
    """اختيار السيرفر من الأزرار (serverMode=select) — القيمة من server_list."""
    data = await state.get_data()
    lang = data.get("lang", "ar")
    try:
        index = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer(get_text("purchase_server_id_invalid", lang))
        return
    choices = data.get("server_choices") or []
    if index < 0 or index >= len(choices):
        await callback.answer(get_text("purchase_server_id_invalid", lang))
        return
    value = str(choices[index].get("value") or "").strip()
    if not value:
        await callback.answer(get_text("purchase_server_id_invalid", lang))
        return
    await state.update_data(server_id=value)
    product = await catalog_service.get_product_details(data.get("product_id"))
    if not product or not product.provider_code:
        await callback.answer(get_text("purchase_product_unavailable", lang), show_alert=True)
        return
    # [PHASE_10 / 1-1] عبر المساعد بعد السيرفر: خطوة الاسم إن لزمت ثم الفحص
    # (لباقة تتطلب سيرفراً واسماً معاً — قبل أي خصم). 
    # [PHASE_10.P3v2 / S7 — عائد الفحص S-07] الضغطة المزدوجة على نفس
    # السيرفر قد تعيد تعديل الرسالة بالمحتوى نفسه (لقب من الكاش) ←
    # «message is not modified» كان يقتل الرحلة عبر ميدلوير الأخطاء —
    # يُبتلع تحديداً بنمط بقية الشاشات وأي خطأ آخر يُرفع.
    try:
        await _after_server_charname_then_namecheck(callback, state, product, lang)
    except Exception as edit_err:
        if "message is not modified" not in str(edit_err).lower():
            raise
    await callback.answer()


@router.message(PurchaseFSM.waiting_for_server_id)
async def handle_server_id_input(message: Message, state: FSMContext, user: User):
    """إدخال السيرفر نصياً (serverMode=manual أو هبوط الإدخال الآمن)."""
    import re
    data = await state.get_data()
    lang = data.get("lang", "ar")
    # [PHASE_10.P3v2 / S7 — عائد الفحص S-07] رسالة غير نصية لا تقتل الرحلة
    if await _reject_non_text(message, lang):
        return
    server_id = (message.text or "").strip()
    if not server_id or len(server_id) > 64 or not re.match(r'^[\w\-\.]{1,64}$', server_id):
        await message.answer(get_text("purchase_server_id_invalid", lang))
        return
    product = await catalog_service.get_product_details(data.get("product_id"))
    if not product or not product.provider_code:
        # [NAV-CAT v3.0 / المرحلة 6 — صفر شاشات ميتة] المنتج غير متاح بعد
        # مسح الحالة — شاشة طرفية بلا أزرار ممنوعة: زر الرئيسية.
        await message.answer(get_text("purchase_product_unavailable", lang),
                             reply_markup=_fail_home_keyboard(lang).as_markup())
        await state.clear()
        return
    # [PHASE_10.P3v2 / S7 — عائد الفحص M-09] زون موبايل ليجندز (mlbb) أرقام
    # 4-5 خانات حصراً — القرار الموثّق: زونات MLBB رقمية بهذا الشكل عند
    # المزود، والقبول العام الحالي (أي \w) كان يمرر أي أحرف Unicode
    # فيفجر نداء الإنشاء متأخراً عند المزود برسالة أقل وضوحاً. بقية
    # الألعاب: النمط العام كما هو (معرفات سيرفرات نصية متنوعة).
    if (getattr(product, "external_game_code", "") == "mlbb"
            and not re.fullmatch(r"\d{4,5}", server_id)):
        await message.answer(get_text("purchase_server_id_invalid", lang))
        return
    await state.update_data(server_id=server_id)
    # [PHASE_10 / 1-1] عبر المساعد بعد السيرفر: خطوة الاسم إن لزمت ثم الفحص
    # (لباقة تتطلب سيرفراً واسماً معاً — قبل أي خصم).
    await _after_server_charname_then_namecheck(message, state, product, lang)


@router.message(PurchaseFSM.waiting_for_player_name)
async def handle_player_name_input(message: Message, state: FSMContext, user: User):
    """[PHASE_10 / 1-1 — E-01] إدخال اسم اللاعب (charname) لباقات
    requiresCharName — إلزامي قبل الفحص والخصم (لا تخطٍّ: نداء الإنشاء يرفض
    الباقة بدونه برمز 400)."""
    import re
    if user and user.is_blocked:
        await state.clear()
        # [NAV-CAT v3.0 / المرحلة 4 — 4.11] نص صلب ← مفتاح i18n بلغة المستخدم.
        # [NAV-CAT v3.0 / المرحلة 6 — صفر شاشات ميتة] شاشة الحظر طرفية —
        # نفس عقد الموضع المقابل في handle_player_id_input أعلاه.
        await message.answer(get_text("purchase_account_blocked",
                                      get_user_language(user)),
                             reply_markup=_fail_home_keyboard(
                                 get_user_language(user)).as_markup())
        return
    data = await state.get_data()
    lang = data.get("lang", "ar")
    # [PHASE_10.P3v2 / S7 — عائد الفحص S-07] رسالة غير نصية لا تقتل الرحلة
    if await _reject_non_text(message, lang):
        return
    player_name = (message.text or "").strip()
    # حسم حد الإدخال: غير فارغ، حتى 64 حرفاً، أحرف/أرقام/فراغات/شرطات/نقاط
    # (أشكال أسماء اللاعبين الشائعة) — لا كوماندات ولا رموز تحكم.
    if (not player_name or len(player_name) > 64
            or player_name.startswith("/")
            or not re.match(r'^[\w \-\.]{1,64}$', player_name, re.UNICODE)):
        await message.answer(get_text("purchase_player_name_invalid", lang))
        return

    await state.update_data(charname=player_name)
    product = await catalog_service.get_product_details(data.get("product_id"))
    if not product or not product.provider_code:
        # [NAV-CAT v3.0 / المرحلة 6 — صفر شاشات ميتة] المنتج غير متاح بعد
        # مسح الحالة — شاشة طرفية بلا أزرار ممنوعة: زر الرئيسية.
        await message.answer(get_text("purchase_product_unavailable", lang),
                             reply_markup=_fail_home_keyboard(lang).as_markup())
        await state.clear()
        return
    # [PHASE_10 / 1-1] الاسم اكتمل ← فحص الاسم مباشرة (كل بقية الحقول
    # كانت مكتملة قبل خطوة الاسم — الموجّه لا يعيد خطوة مكتملة).
    await _provider_namecheck_step(message, state, product, lang)


async def _provider_namecheck_step(event, state: FSMContext, product, lang: str):
    """فحص اسم اللاعب قبل الخصم (إلزامي) — مع كاش اللقب (TTL 10 دقائق).

    صالح ← عرض اللقب + التأكيد · غير صالح ← إعادة الإدخال (لا خصم) ·
    نفاد الحصة اليومية وحده ← احتياط التأكيد الكتابي المزدوج ·
    [PHASE_10 / 1-2] فشل تقني (401/403-IP/مهلة/5xx/429) ← منع البيع
    نهائياً بلا خصم — لا احتياط كتابي بعد اليوم لأخطاء تقنية (E-02).
    """
    data = await state.get_data()
    player_id = data.get("player_id") or ""
    server_id = data.get("server_id") or ""
    # [PHASE_10 / 1-1 — E-01] اسم اللاعب المُدخل يُرسل ضمن نداء الفحص نفسه
    # (game-check?code=&characterId=&server_code=&charname= — المواصفة §3).
    charname = data.get("charname") or ""
    game_code = product.external_game_code or ""

    provider = get_provider(product.provider_code) if product.provider_code else None
    if provider is None:
        # [PHASE_10 / 1-2 — E-02] لا مزود مسجل = فشل تقني مؤكد — منع البيع
        # (فشل مغلق) بدل الاحتياط الكتابي الذي كان يخصم رصيداً لطلب سيُرسل
        # إلى لا أحد ويبقى معلقاً إلى الأبد.
        logger.error("[PHASE_10] فحص الاسم: المزود %s غير مسجل — منع البيع",
                     product.provider_code)
        await _show_technical_failure_stop(event, state, lang)
        return

    # الكاش أولاً — نفس اللاعب خلال 10 دقائق = صفر فحصات إضافية.
    # [PHASE_10.P3v2 / S8 — عائد الفحص S-08] charname يدخل مفتاح الكاش:
    # الفحص باسمَي لاعب مختلفين لنفس المعرف/السيرفر خلال 10 دقائق كان
    # يعيد لقب الاسم الأول ويُعرض «موثقاً» — ضمانة بصرية مالية خاطئة.
    # [PHASE_11/MP1 — ADR-0022] كل مفاتيح الكاش معمَّلة بمزود المنتج.
    cached = await get_cached_nickname(
        game_code=game_code, user_id=player_id, server_id=server_id,
        charname=charname, provider_id=product.provider_code)
    if cached:
        await state.update_data(verified_nickname=cached)
        await show_purchase_confirmation(event, state, data.get("product_id"),
                                         data.get("coupon_code"), lang)
        return

    try:
        result = await provider.check_player(
            game_code, user_id=player_id, server_id=server_id,
            charname=charname)
    except ProviderError as exc:
        # [PHASE_10 / 1-2 — E-02] التمييز الصارم: نفاد الحصة اليومية وحده
        # مشروع للاحتياط الكتابي المزدوج؛ كل فشل آخر تقني: منع البيع نهائياً
        # بلا خصم (مع إيقاف الإرسال الآلي وتنبيه الأدمن عند 401/403).
        if not is_quota_exhaustion_error(exc):
            logger.error(
                "[PHASE_10] فحص الاسم فشل تقنياً لـ %s:%s (%s) — منع البيع",
                game_code, player_id, exc.__class__.__name__)
            await _handle_namecheck_technical_failure(exc, provider)
            await _show_technical_failure_stop(event, state, lang)
            return
        logger.warning(
            "[T4] نفدت حصة فحص الأسماء لـ %s:%s — احتياط التأكيد الكتابي",
            game_code, player_id)
        await _show_written_confirmation_fallback(
            event, state, lang, player_id, server_id, charname)
        return

    if result.quota_remaining is not None:
        await store_quota_remaining(
            result.quota_remaining, provider_id=product.provider_code)

    if result.valid and result.nickname:
        await store_nickname(
            result.nickname, game_code=game_code,
            user_id=player_id, server_id=server_id, charname=charname,
            provider_id=product.provider_code)
        await state.update_data(verified_nickname=result.nickname)
        await show_purchase_confirmation(event, state, data.get("product_id"),
                                         data.get("coupon_code"), lang)
        return

    if result.valid and not result.nickname:
        # صالح بلا لقب (شكل رد غير متوقع) — نعرض التأكيد بالمعرف كما هو.
        await state.update_data(verified_nickname=None)
        await show_purchase_confirmation(event, state, data.get("product_id"),
                                         data.get("coupon_code"), lang)
        return

    # غير صالح ← رسالة خطأ + إعادة إدخال المعرف (لا خصم ولا تخطٍّ).
    # [NAV-CAT v3.0 / المرحلة 4 — 4.2] [⬅️ رجوع] لخطوة الكوبون بجوار الإلغاء.
    await state.set_state(PurchaseFSM.waiting_for_player_id)
    builder = InlineKeyboardBuilder()
    builder.row(_purchase_back_button(lang, "coupon"),
                InlineKeyboardButton(
                    text=get_text("btn_cancel", lang),
                    callback_data="cancel_purchase"
                ))
    await _flow_send(event, get_text("purchase_namecheck_invalid", lang),
                     builder.as_markup())


async def _show_written_confirmation_fallback(
    event, state: FSMContext, lang: str, player_id: str, server_id: str,
    charname: str = "",
):
    """احتياط نفاد الحصة اليومية حصراً: عرض المدخلات كما كتبها الزبون + «اكتب
    نعم للتأكيد» — تأكيد كتابي مزدوج لا تخطٍّ صامت أبداً (قرار محسوم 1.أ-4).
    [PHASE_10 / 1-2] اقتصر هذا المسار على نفاد الحصة؛ الفشل التقني يمنع
    البيع نهائياً (E-02)."""
    await state.set_state(PurchaseFSM.waiting_for_written_confirmation)
    text = get_text(
        "purchase_namecheck_fallback", lang,
        player_id=player_id or "—",
        server_id=server_id or "—",
        charname=charname or "",
    )
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data="cancel_purchase"
    ))
    await _flow_send(event, text, builder.as_markup())


async def _handle_namecheck_technical_failure(
    exc: Exception, provider=None,
) -> None:
    """[PHASE_10 / 1-2 — E-02] فشل تقني في الفحص: عند 401/403 (مصادقة/IP)
    نوقف الإرسال الآلي وننبه الأدمن — نفس عقد dispatch — فتمنع بوابة
    الشراء كل خصم لاحق حتى تدخل لوحة الأدمن وترفع الإيقاف. أخطاء المهلة
    والـ 5xx/429 مؤقتة: تنبيه بدون إيقاف (إعادة المحاولة آمنة بعقد
    partner_orderid)."""
    # [PHASE_11/MP1 — ADR-0022] مزود هذا المنتج: الإيقاف والتنبيه بنطاقه
    # حصراً (معرف + اسم عرض) — معرفان لكل الفشل التقني لا لفرع 401/403 وحده.
    pid = provider.provider_id if provider is not None else "aluu"
    label = provider.display_name if provider is not None else pid
    try:
        if isinstance(exc, (ProviderAuthError, ProviderForbiddenError)):
            from services.provider_dispatch_service import pause_auto_dispatch
            await pause_auto_dispatch(pid, str(exc))
        try:
            from services.notification_admin_alerts import _notify_admins_critical_failure
            await _notify_admins_critical_failure(
                f"🔴 [{label}] فشل تقني في فحص اسم اللاعب أثناء رحلة الشراء "
                f"({exc.__class__.__name__}) — مُنع البيع حمايةً لأموال الزبائن. "
                f"{'أُوقف الإرسال الآلي حتى الرفع من لوحة الأدمن.' if isinstance(exc, (ProviderAuthError, ProviderForbiddenError)) else 'خطأ مؤقت — أعد المحاولة بعد قليل.'}",
                alert_key=f"{pid}:namecheck_technical")
        except Exception as alert_err:  # التنبيه لا يكسر المسار أبداً
            logger.warning("[PHASE_10] فشل تنبيه الأدمن: %s", alert_err)
    except Exception as pause_err:  # pragma: no cover — الإيقاف نفسه لا يكسر المسار
        logger.warning("[PHASE_10] فشل إيقاف الإرسال الآلي: %s", pause_err)


async def _show_technical_failure_stop(event, state: FSMContext, lang: str) -> None:
    """[PHASE_10 / 1-2 — E-02] رسالة منع البيع عند الفشل التقني: لا خصم ولا
    احتياط كتابي ولا تخطٍّ صامت — رحلة الشراء تُطوى ويمكن للزبون إعادة
    المحاولة بعد восстанов المزود (رسائل واضحة بلا تفاصيل مزود داخلية)."""
    await state.clear()
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("btn_main_menu", lang),
        callback_data=MainMenuCallback(action="back_to_main").pack()
    ))
    await _flow_send(event, get_text("purchase_provider_unavailable", lang),
                     builder.as_markup())


@router.message(PurchaseFSM.waiting_for_written_confirmation)
async def handle_written_confirmation(message: Message, state: FSMContext, user: User):
    """التأكيد الكتابي المزدوج: «نعم» حصراً تكمل، وغيره يعيد الطلب (الإلغاء
    بالزر متاح دائماً في الرسالة نفسها).
    [PHASE_10.P3v2 / S7 — عائد الفحص M-10] توسيع المقبول: «نعم.» و«نعم!»
    (بأي حالة أحرف وبعد تشذيب علامات الترقيم الطرفية) كانت تُرفض — الآن
    المرادفات الثلاثة مقبولة بعد التطبيع، ورسالة الخطأ تحمل زر الإلغاء
    نفسه (كانت بلا لوحة — الزر في رسالة سابقة قد تكون بعيدة)."""
    data = await state.get_data()
    lang = data.get("lang", "ar")
    # [PHASE_10.P3v2 / S7 — S-07] رسالة غير نصية لا تقتل الرحلة
    if await _reject_non_text(message, lang):
        return
    # التطبيع: أحرف صغيرة + تشذيب علامات الترقيم الطرفية (. ! ؟ ؟ ومسافات)
    answer = (message.text or "").strip().lower().strip(".!؟? \u061f")
    if answer in ("نعم", "نعم للتأكيد", "yes"):
        await state.update_data(verified_nickname=None)  # لا لقب موثّقاً — تأكيد كتابي
        await show_purchase_confirmation(
            message, state, data.get("product_id"), data.get("coupon_code"), lang)
        return
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data="cancel_purchase"
    ))
    await message.answer(get_text("purchase_written_confirm_wrong", lang),
                         reply_markup=builder.as_markup())


@router.callback_query(F.data.startswith("purchase_back:"))
async def purchase_step_back(callback: CallbackQuery, state: FSMContext):
    """[NAV-CAT v3.0 / المرحلة 4 — 4.2] الرجوع خطوة بخطوة داخل رحلة الشراء.

    زر [⬅️ رجوع] بجوار [❌ إلغاء] في خطوات المعرف/السيرفر/الاسم يعيد
    للخطوة السابقة (purchase_back:{coupon|player_id|server}) — انتقال حالة
    خلفي بين حالات PurchaseFSM **بلا مسح أي بيانات مدخلة** (player_id/
    server_id/charname/coupon_code تبقى في state؛ إعادة الإدخال فوقها
    تُحدّثها فقط). الوجهة مشفّرة في الزر نفسه — لا اشتقاق من الحالة
    الحالية (يعمل حتى من رسالة أقدم في المحادثة).
    """
    data = await state.get_data()
    lang = data.get("lang", "ar")
    try:
        target = callback.data.split(":", 1)[1] if ":" in callback.data else ""
    except (IndexError, AttributeError):
        target = ""

    product = await catalog_service.get_product_details(data.get("product_id"))
    if product is None:
        # رحلة منتهية أو منتج محذوف منتصفها ← خروج نظيف (نمط M-06 القائم).
        await state.clear()
        builder = InlineKeyboardBuilder()
        builder.row(InlineKeyboardButton(
            text=get_text("btn_main_menu", lang),
            callback_data=MainMenuCallback(action="back_to_main").pack()
        ))
        builder.row(InlineKeyboardButton(
            text=get_text("btn_store", lang),
            callback_data=CategoryCallback(action="browse").pack()
        ))
        await callback.message.edit_text(
            get_text("purchase_product_unavailable", lang),
            reply_markup=builder.as_markup()
        )
        await callback.answer()
        return

    if target == "coupon":
        # إعادة عرض خطوة الكوبون (نفس شاشة start_purchase حرفياً).
        await state.set_state(PurchaseFSM.applying_coupon)
        builder = InlineKeyboardBuilder()
        builder.row(InlineKeyboardButton(
            text=get_text("purchase_btn_skip_coupon", lang),
            callback_data="skip_coupon"
        ))
        builder.row(InlineKeyboardButton(
            text=get_text("btn_cancel", lang),
            callback_data="cancel_purchase"
        ))
        await callback.message.edit_text(
            f"{get_text('purchase_product_title', lang)} {escape(product.name)}\n"
            f"{get_text('purchase_price_label', lang)} {Decimal(product.price_usd)/100:.2f}$\n\n"
            f"{get_text('purchase_enter_coupon', lang)}",
            reply_markup=builder.as_markup(),
            parse_mode="HTML"
        )
    elif target == "player_id":
        # إعادة عرض خطوة المعرف (بلا تخطٍّ) — القيمة القديمة محفوظة في state.
        await state.set_state(PurchaseFSM.waiting_for_player_id)
        builder = InlineKeyboardBuilder()
        builder.row(_purchase_back_button(lang, "coupon"),
                    InlineKeyboardButton(
                        text=get_text("btn_cancel", lang),
                        callback_data="cancel_purchase"
                    ))
        await callback.message.edit_text(
            get_text("purchase_player_id_required_no_skip", lang),
            reply_markup=builder.as_markup(),
            parse_mode="HTML"
        )
    elif target == "server":
        # إعادة عرض خطوة السيرفر كما عُرضت أولاً: قائمة select من choices
        # المخزنة (بلا نداء مزود جديد) أو مطالبة الإدخال اليدوي.
        await state.set_state(PurchaseFSM.waiting_for_server_id)
        back_target = ("player_id" if product.effective_requires_player_id
                       else "coupon")
        choices = data.get("server_choices") or []
        if data.get("server_step_mode") == "select" and choices:
            await _render_server_page(callback, state, lang,
                                      page=data.get("server_page") or 0,
                                      back_target=back_target)
        else:
            builder = InlineKeyboardBuilder()
            builder.row(_purchase_back_button(lang, back_target),
                        InlineKeyboardButton(
                            text=get_text("btn_cancel", lang),
                            callback_data="cancel_purchase"
                        ))
            await callback.message.edit_text(
                get_text("purchase_server_id_required", lang),
                reply_markup=builder.as_markup(),
                parse_mode="HTML"
            )
    else:
        # وجهة مجهولة (كولباك تالف) — إجابة صامتة بلا كسر.
        await callback.answer()
        return
    await callback.answer()


async def show_purchase_confirmation(event, state: FSMContext, product_id: int, coupon_code: str = None, lang: str = "ar"):
    """عرض ملخص الطلب النهائي للتأكيد"""
    try:
        product = await catalog_service.get_product_details(product_id)
        
        price_cents = product.price_usd
        discount_cents = 0
        
        if coupon_code:
            coupon = await coupon_service.get_coupon_by_code(coupon_code)
            if coupon:
                discount_cents = await coupon_service.calculate_discount(coupon, price_cents)
        
        final_price = max(0, price_cents - discount_cents)

        text = (
            f"{get_text('purchase_confirm_title', lang)}\n\n"
            f"📦 {get_text('purchase_product_label', lang)} {escape(product.name)}\n"
            f"{get_text('purchase_original_price', lang)} {Decimal(price_cents)/100:.2f}$\n"
        )

        # [PHASE_9 / T4] سطور رحلة المزود: اللقب الموثّق + المعرف + السيرفر
        # (تظهر لمنتجات المزود فقط — المسار اليدوي بلا هذه الحقول في state).
        # [PHASE_10 / 1-1] + سطر اسم اللاعب لباقات requiresCharName.
        state_data = await state.get_data()
        verified_nickname = state_data.get("verified_nickname")
        player_id = state_data.get("player_id")
        server_id = state_data.get("server_id")
        charname = state_data.get("charname")
        if verified_nickname:
            text += f"{get_text('purchase_account_label', lang)} <b>{escape(str(verified_nickname))}</b>\n"
        if charname:
            text += f"{get_text('purchase_player_name_label', lang)} <b>{escape(str(charname))}</b>\n"
        if player_id:
            text += f"{get_text('purchase_player_id_label', lang)} <code>{escape(str(player_id))}</code>\n"
        if server_id:
            text += f"{get_text('purchase_server_label', lang)} <code>{escape(str(server_id))}</code>\n"
        text += "\n"

        if discount_cents > 0:
            text += f"{get_text('purchase_discount', lang)} -{Decimal(discount_cents)/100:.2f}$\n"
            text += f"{get_text('purchase_total', lang)} <b>{Decimal(final_price)/100:.2f}$</b>"
        else:
            text += f"{get_text('purchase_total', lang)} <b>{Decimal(price_cents)/100:.2f}$</b>"

        builder = InlineKeyboardBuilder()
        builder.row(InlineKeyboardButton(
            text=get_text("purchase_btn_confirm", lang),
            callback_data="confirm_final_purchase"
        ))
        builder.row(InlineKeyboardButton(
            text=get_text("btn_cancel", lang),
            callback_data="cancel_purchase"
        ))
        
        await state.update_data(product_id=product_id, coupon_code=coupon_code)
        await state.set_state(PurchaseFSM.confirming_purchase)

        # [PHASE_9 / T4] نفس قاعدة الإرسال الموحدة (_flow_send) — الكولباك
        # يعدّل والرسالة تُرسل جديدة (كان isinstance حرفياً؛ البط يخدم الاختبارات).
        await _flow_send(event, text, builder.as_markup())
    except Exception as e:
        logger.error(f"Error in show_purchase_confirmation: {e}")
        if isinstance(event, CallbackQuery):
            await event.answer(get_text("err_generic_short", lang))
        else:
            await event.answer(get_text("err_generic_short", lang))
