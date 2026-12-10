import logging
from html import escape
from typing import Union
from aiogram import Router, F, Bot
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.fsm.context import FSMContext

from services.order_service import order_service
from services.cart_service import cart_service
from services.coupon_service import coupon_service
from services.catalog_service import catalog_service
from database.models import User
from services.notification_service import notification_service
from utils.callback_factories import (
    MainMenuCallback, CategoryCallback, CartCallback,
)
from utils.keyboards import append_home_row
from utils.translations import get_text, get_user_language, translate_if_key
from utils.state_hygiene import _clear_journey_state
# [NAV-CAT v3.0 / المرحلة 4 — R14] عقد الإجابة الواحدة لكل استعلام: مسارات
# السلة تفوّض العرض لـ show_cart (الذي قد يجيب بفرع الفراغ) — answer_once
# القائمة (المرحلة 0) تضمن إجابة واحدة مهما تداخلت المسارات (P-57).
from utils.callback_answers import answer_once
from modules.users.handlers.user_states import CartStates
# [NAV-CAT v3.0 / المرحلة 4 — 4.10-أ] حارس الرسائل غير النصية القائم
# (purchase_handlers.py:38-47) — كان ملصق/صورة أثناء إدخال الكوبون يرفع
# AttributeError (message.text=None) فيقتل ميدلوير الأخطاء حالة الرحلة.
# استيراد الدالة القائمة حصراً — لا إعادة تعريف (قرار المرحلة 0/4.8).
from modules.orders.handlers.purchase_handlers import (
    CART_ITEM_NAME_LIMIT, _reject_non_text,
)

router = Router()
logger = logging.getLogger(__name__)


async def _recent_cart_items(user_id: int, count: int) -> tuple[int, list[str]]:
    """[PHASE_10.P3 / F2-و — F-07] أحدث {count} طلبات المستخدم بعد checkout:

    تعيد (معرف أول طلب، أسماء المنتجات) لبناء إشعار أدمن السلة — قراءة
    قصيرة تُغلق فوراً (بلا أي تفاعل تيليجرام داخلها). أسماء المنتجات
    المحذوفة تسقط إلى «—» (التهريب يقع في الخدمة قبل الدمج HTML).
    """
    if count <= 0:
        return 0, []
    from sqlalchemy import select

    from database.manager import db_manager
    from database.models import Order, Product

    async with db_manager.get_session() as session:
        rows = (await session.execute(
            select(Order.id, Product.name)
            .outerjoin(Product, Order.product_id == Product.id)
            .where(Order.user_id == user_id)
            .order_by(Order.id.desc())
            .limit(count)
        )).all()
    if not rows:
        return 0, []
    pairs = [(oid, (name or "—")) for oid, name in rows]
    pairs.reverse()  # ترتيب الإنشاء الفعلي
    return pairs[0][0], [name for _, name in pairs]


def _cart_item_button_name(name: str) -> str:
    """[NAV-CAT v3.0 / المرحلة 4 — 4.10-د] اسم المنتج في زر الحذف مقصوص عند
    ~30 حرفاً — اسم ≥64 حرفاً كان يتجاوز حد نص زر تيليجرام فيفشل edit_text
    ولا تُعرض السلة إطلاقاً. القص قبل التهريب (escape) كي لا يُقص كيان HTML
    في منتصفه."""
    raw = str(name or "")
    if len(raw) <= CART_ITEM_NAME_LIMIT:
        return escape(raw)
    return escape(raw[:CART_ITEM_NAME_LIMIT]) + "…"


def _empty_cart_keyboard(lang: str):
    """[NAV-CAT v3.0 / المرحلة 4 — 4.5] لوحة شاشة السلة الفارغة: [🛍 تصفح
    المتجر] + [🏠 الرئيسية] بدل النص الميت بلا أزرار."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("cart_btn_browse_store", lang),
        callback_data=CategoryCallback(action="browse").pack()))
    builder.row(InlineKeyboardButton(
        text=get_text("btn_main_menu", lang),
        callback_data=MainMenuCallback(action="back_to_main").pack()))
    return builder.as_markup()


def _checkout_success_keyboard(lang: str):
    """[NAV-CAT v3.0 / المرحلة 4 — 4.6] أزرار نجاح checkout: [📦 طلباتي] +
    [🛍 المتجر] — كانت رسالة نجاح ميتة بلا أي مخرج."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("btn_my_orders", lang),
        callback_data=MainMenuCallback(action="my_orders").pack()))
    builder.row(InlineKeyboardButton(
        text=get_text("btn_store", lang),
        callback_data=CategoryCallback(action="browse").pack()))
    return builder.as_markup()


async def _build_cart_view(user: User, state: FSMContext, lang: str):
    """[NAV-CAT v3.0 / المرحلة 4 — 4.7] بناء محتوى شاشة السلة (نص + لوحة).

    مستخلص من show_cart كي تستعمله مسارات الرسالة (apply_coupon) والكولباك
    معاً بلا ازدواج: الكوبون يُحرر رسالة السلة القائمة بدل إرسال رسالة
    جديدة (P-44). يعيد None عند سلة فارغة/فاشلة، و(tupl) عند النجاح.
    """
    cart_summary = await cart_service.get_cart_details(user.telegram_id)
    if not cart_summary or not cart_summary.items:
        return None

    items = cart_summary.items
    data = await state.get_data()
    coupon_code = data.get("applied_coupon")
    total_cents = cart_summary.total_cents

    # Use coupon_service to validate and calculate discount
    coupon = None
    discount_cents = 0

    if coupon_code:
        is_valid, msg = await coupon_service.validate_coupon(
            coupon_code, user.telegram_id, total_cents)
        if is_valid:
            coupon = await coupon_service.get_coupon_by_code(coupon_code)
            discount_cents = await coupon_service.calculate_discount(
                coupon, total_cents)
        else:
            # Clear invalid coupon from state
            await state.update_data(applied_coupon=None)
            coupon = None

    final_total = max(0, total_cents - discount_cents)

    text = f'{get_text("cart_title", lang)}\n\n'
    builder = InlineKeyboardBuilder()
    for item in items:
        text += f"🔹 {escape(item.product.name)} (x{item.quantity}) - {item.product.price_usd/100:.2f}$\n"
        # [NAV-CAT v3.0 / المرحلة 4 — 4.4] أزرار كمية [-]/[+] عبر CartCallback
        # (أول استخدام للمصنع وفق قرار المرحلة 0) + زر الحذف الخام القائم
        # باسمه المقصوص (4.10-د) — صف واحد لكل عنصر.
        builder.row(
            InlineKeyboardButton(
                text="➖",
                callback_data=CartCallback(
                    action="qty_dec", product_id=item.product.id).pack()),
            InlineKeyboardButton(
                text="➕",
                callback_data=CartCallback(
                    action="qty_inc", product_id=item.product.id).pack()),
            InlineKeyboardButton(
                text=f"❌ {_cart_item_button_name(item.product.name)}",
                callback_data=f"cart_rem_{item.product.id}"),
        )

    text += "\n" + get_text("cart_total", lang, total=f"{total_cents/100:.2f}")
    if discount_cents > 0 and coupon is not None:
        text += "\n" + get_text("cart_discount", lang, code=escape(coupon.code), discount=f"{discount_cents/100:.2f}")
        text += "\n" + get_text("cart_final_total", lang, total=f"{final_total/100:.2f}")

    # [NAV-CAT v3.0 / المرحلة 4 — 4.10-ج] كوبون مطبَّق ← [🗑 إزالة الكوبون]
    # (كانت الإزالة الوحيدة: كوبون خاطئ أو تفريغ السلة بالكامل).
    if discount_cents > 0 and coupon is not None:
        builder.row(InlineKeyboardButton(
            text=get_text("cart_btn_remove_coupon", lang),
            callback_data="cart_coupon_remove"))
    else:
        builder.row(InlineKeyboardButton(
            text=get_text("cart_btn_add_coupon", lang),
            callback_data="cart_coupon"))
    builder.row(InlineKeyboardButton(text=get_text("btn_clear_cart", lang), callback_data="cart_clear"))
    builder.row(InlineKeyboardButton(text=get_text("btn_checkout", lang), callback_data="cart_checkout"))
    # [NAV-CAT v3.0 / المرحلة 4 — 4.4/P-05] [رجوع] يعود لجذور المتجر
    # (تصفح الأقسام) بدل الذهاب للقائمة الرئيسية.
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=CategoryCallback(action="browse").pack()))
    return text, builder.as_markup()


# CartStates منقولة إلى modules/users/handlers/user_states.py
# ([NAV-CAT v3.0 / P0-0.9] — كانت في admin_states.py بلا مبرر دوري)
@router.callback_query(F.data == "cart")
async def show_cart_handler(callback: CallbackQuery, user: User, state: FSMContext):
    try:
        await show_cart(callback, user, state)
        # [NAV-CAT v3.0 / المرحلة 4 — R14] إجابة واحدة حصراً: مبتلعة إن كان
        # قد أُجيب (فرع الفراغ داخل show_cart) — لا سبينر معلق ولا ازدواج.
        await answer_once(callback)
    except Exception as e:
        logger.error(f"Error in show_cart_handler: {e}")
        lang = get_user_language(user)
        await answer_once(callback, get_text("err_cart_display", lang))

async def show_cart(event: Union[CallbackQuery, Message], user: User, state: FSMContext):
    # تهيئة lang قبل try — لو رمى get_user_language(user)
    # استثناءً (مثلاً user=None بسبب خطأ في middleware، أو DB timeout)،
    # الكود القديم كان يدخل except block ويحاول استخدام lang غير المعرَّفَة
    # → UnboundLocalError يُخفي الخطأ الأصلي. الآن lang='ar' كقيمة افتراضية آمنة.
    lang = 'ar'
    try:
        # [NAV-CAT v3.0 / المرحلة 4] كشف النوع بنمط _flow_send القائم
        # (purchase_handlers.py): النوع الحقيقي أولاً ثم البط — حدث له data+message
        # = شبيه كولباك (يخدم الاختبارات التي تستدعي بأحداث مزيفة بنفس الشكل).
        is_callback = isinstance(event, CallbackQuery) or (
            hasattr(event, "data") and hasattr(event, "message"))
        lang = get_user_language(user)
        message = event.message if is_callback else event
        # [NAV-CAT v3.0 / P0-0.3 — P-37] جذر السلة: مسح رحلة الشاشات السابقة
        # بحفظ صريح — selected_provider_id و applied_coupon محميان (الكوبون
        # بيانات السلة الحية المستهلكة أدناه؛ لا state.clear() العمياء).
        await _clear_journey_state(
            state, keep=("selected_provider_id", "applied_coupon"))

        view = await _build_cart_view(user, state, lang)
        if view is None:
            # [NAV-CAT v3.0 / المرحلة 4 — 4.5] شاشة السلة الفارغة تحصل على
            # [🛍 تصفح المتجر] بدل النص الميت بلا مخرج.
            if is_callback:
                # [NAV-CAT v3.0 / المرحلة 4 — R14] عبر answer_once — المستدعون
                # (إزالة عنصر/كمية/كوبون) قد يجيبون قبل التفويض إلينا.
                await answer_once(event, get_text("cart_empty", lang),
                                  show_alert=True)
                try:
                    await message.edit_text(
                        get_text("cart_empty", lang),
                        reply_markup=_empty_cart_keyboard(lang))
                except Exception as e:
                    logger.error(f"[cart] خطأ غير متوقع: {e}", exc_info=True)  #
            else:
                await message.answer(
                    get_text("cart_empty", lang),
                    reply_markup=_empty_cart_keyboard(lang))
            return

        text, markup = view
        if is_callback:
            await message.edit_text(text, reply_markup=markup, parse_mode="HTML")
        else:
            await message.answer(text, reply_markup=markup, parse_mode="HTML")
    except Exception as e:
        logger.error(f"Error in show_cart: {e}")
        if is_callback:
            await answer_once(event, get_text("err_generic_short", lang))
        else:
            # [NAV-CAT v3.0 / المرحلة 6 — صفر شاشات ميتة] خطأ العرض يعرض
            # الرئيسية (مسار الرسالة — الكولباك toast فقط أعلاه).
            err_builder = InlineKeyboardBuilder()
            append_home_row(err_builder, lang)
            await message.answer(get_text("err_generic_short", lang),
                                 reply_markup=err_builder.as_markup())

@router.callback_query(F.data == "cart_coupon")
async def ask_coupon(callback: CallbackQuery, state: FSMContext, user: User):
    """[NAV-CAT v3.0 / المرحلة 4 — 4.4/4.7] مطالبة كود الكوبون.

    تحرّر رسالة السلة القائمة (edit_text) بدل إرسال رسالة جديدة — بعد
    الكوبون تبقى رسالة سلة واحدة حية فقط (P-13/P-44) — وتضيف [❌ إلغاء]
    يعيد عرض السلة. مرجع الرسالة (chat_id/message_id) يُخزَّن في state
    ليستهلكه apply_coupon عند التحرير مجدداً.
    """
    try:
        lang = get_user_language(user)
        builder = InlineKeyboardBuilder()
        builder.row(InlineKeyboardButton(
            text=get_text("btn_cancel", lang),
            callback_data="cart_coupon_cancel"))
        try:
            await callback.message.edit_text(
                get_text("cart_coupon_prompt", lang),
                reply_markup=builder.as_markup())
        except Exception as edit_err:
            if "message is not modified" not in str(edit_err).lower():
                logger.warning(f"[cart] فشل تحرير رسالة السلة للمطالبة: {edit_err}")
        # مرجع رسالة السلة (المحرَّرة أعلاه) لتحريرها مرة أخرى بعد الإدخال.
        chat_ref = getattr(getattr(callback.message, "chat", None), "id", None)
        msg_ref = getattr(callback.message, "message_id", None)
        if chat_ref is not None and msg_ref is not None:
            await state.update_data(cart_msg_chat=chat_ref, cart_msg_id=msg_ref)
        await state.set_state(CartStates.waiting_for_coupon)
        await answer_once(callback)
    except Exception as e:
        logger.error(f"Error in ask_coupon: {e}")
        lang = get_user_language(user)
        await answer_once(callback, get_text("err_generic_short", lang))

@router.callback_query(F.data == "cart_coupon_cancel")
async def cancel_coupon_entry(callback: CallbackQuery, user: User, state: FSMContext):
    """[NAV-CAT v3.0 / المرحلة 4 — 4.4/P-13] [❌ إلغاء] أثناء إدخال الكوبون
    يعيد عرض السلة (تحرير الرسالة نفسها) بلا مسح الكوبون الحي."""
    try:
        await state.set_state(None)
        await show_cart(callback, user, state)
        # [R14] إجابة واحدة: مبتلعة تلقائياً إن أجاب فرع الفراغ في show_cart.
        await answer_once(callback)
    except Exception as e:
        logger.error(f"Error in cancel_coupon_entry: {e}")
        await answer_once(callback, get_text("err_generic_short",
                                            get_user_language(user)))

@router.callback_query(F.data == "cart_coupon_remove")
async def remove_applied_coupon(callback: CallbackQuery, user: User, state: FSMContext):
    """[NAV-CAT v3.0 / المرحلة 4 — 4.10-ج] [🗑 إزالة الكوبون] — الإزالة
    النظيفة للكوبون المطبَّق بدل الاضطرار لتفريغ السلة كاملة."""
    try:
        lang = get_user_language(user)
        await state.update_data(applied_coupon=None)
        await answer_once(callback, get_text("cart_coupon_removed", lang))
        await show_cart(callback, user, state)
    except Exception as e:
        logger.error(f"Error in remove_applied_coupon: {e}")
        await answer_once(callback, get_text("err_generic_short",
                                            get_user_language(user)))

@router.message(CartStates.waiting_for_coupon)
async def apply_coupon(message: Message, state: FSMContext, user: User):
    """[NAV-CAT v3.0 / المرحلة 4 — 4.7/4.10-أ] معالجة كود الكوبون.

    - ملصق/صورة أثناء الإدخال تُرفض بلطف عبر _reject_non_text القائم
      (الرحلة تبقى حية) بدل AttributeError يقتل الحالة.
    - التحقق المتزامن قبل إظهار «تم التطبيق» (كما كان).
    - بعد النتيجة تُحرَّر رسالة السلة القائمة (bot.edit_message_text على
      المرجع المخزن من ask_coupon) بدل إرسال رسالة سلة جديدة — رسالة
      سلة واحدة حية (P-44) مع سطر النتيجة فوقها.
    """
    # [4.8-نمط] lang آمنة قبل try — يستهلكها فرع except.
    lang = 'ar'
    try:
        lang = get_user_language(user)
        # [NAV-CAT v3.0 / المرحلة 4 — 4.10-أ] حارس الرسائل غير النصية القائم
        # (purchase_handlers.py:38-47) — ملصق/صورة لم يعد يفجّر الرحلة.
        if await _reject_non_text(message, lang):
            return
        code = message.text.strip().upper()
        # التحقق المتزامن من الكوبون قبل إظهار "تم التطبيق" —
        # الكود القديم كان يخزّن الكود أولاً ثم يُظهر رسالة نجاح، والتحقق الفعلي
        # يؤجَّل لـ checkout. هذا يُربك المستخدم: يرى "تم تطبيق الكوبون ✅" ثم في
        # checkout يكتشف أن الكوبون منتهي/مستخدم/غير صالح. الآن نُتحقق فوراً ونُخبره.
        cart_summary = await cart_service.get_cart_details(user.telegram_id)
        total_cents = cart_summary.total_cents if cart_summary else 0
        is_valid, msg = await coupon_service.validate_coupon(code, user.telegram_id, total_cents)
        if not is_valid:
            await state.update_data(applied_coupon=None)
            # [FIX 20261118-C1] ترجمة سبب رفض الكوبون بدل عرض مفتاح إنجليزي خام.
            # الكود القديم كان يمرر msg — وهو مفتاح ترجمة مثل "err_coupon_min_amount"
            # — كنص جاهز داخل cart_coupon_invalid، فيرى المستخدم رسالة مبهمة
            # "❌ الكوبون غير صالح: err_coupon_min_amount". الآن نُترجم السبب
            # نفسه ونبثق المبلغ للحد الأدنى — تماماً كما يفعل مسار الشراء المفرد
            # (purchase_handlers.handle_coupon_input) — فيرى المستخدم سبباً
            # مفهوماً بالعربية (منتهي/مستخدم سابقاً/حد أدنى غير مستوفى...).
            coupon_obj = await coupon_service.get_coupon_by_code(code)
            amount = ""
            if coupon_obj is not None and coupon_obj.min_amount:
                amount = f"{coupon_obj.min_amount / 100:.2f}"
            reason_text = get_text(msg, lang, amount=amount) if msg else ""
            header = (
                get_text("cart_coupon_invalid", lang, reason=reason_text)
                if reason_text else get_text("cart_coupon_invalid_generic", lang))
        else:
            await state.update_data(applied_coupon=code)
            header = get_text("cart_coupon_applied", lang, code=escape(code))
        await state.set_state(None)

        # [NAV-CAT v3.0 / المرحلة 4 — 4.7/P-44] تحرير رسالة السلة القائمة
        # بدل إرسال رسالة جديدة — المرجع خزّنه ask_coupon قبل الخطوة.
        data = await state.get_data()
        cart_chat = data.get("cart_msg_chat")
        cart_mid = data.get("cart_msg_id")
        # مسح رحلة خطوة الكوبون بحفظ الكوبون الحي (نمط جذر السلة القائم).
        await _clear_journey_state(
            state, keep=("selected_provider_id", "applied_coupon"))
        view = await _build_cart_view(user, state, lang)
        if view is None:
            body = get_text("cart_empty", lang)
            markup = _empty_cart_keyboard(lang)
        else:
            body, markup = view
        full_text = f"{header}\n\n{body}"
        edited = False
        bot = getattr(message, "bot", None)
        if bot is not None and cart_chat and cart_mid:
            try:
                await bot.edit_message_text(
                    chat_id=cart_chat, message_id=cart_mid,
                    text=full_text, parse_mode="HTML", reply_markup=markup)
                edited = True
            except Exception as edit_err:
                logger.warning(
                    f"[cart] فشل تحرير رسالة السلة بعد الكوبون: {edit_err}")
        if not edited:
            # هبوط آمن: الرسالة القديمة غير قابلة للتحرير (محذوفة/قديمة
            # جداً/بلا مرجع) — رسالة واحدة جديدة تحمل السلة كاملة.
            await message.answer(full_text, reply_markup=markup, parse_mode="HTML")
    except Exception as e:
        logger.error(f"Error in apply_coupon: {e}")
        lang = get_user_language(user)
        # [NAV-CAT v3.0 / المرحلة 6 — صفر شاشات ميتة] خطأ الكوبون يعرض
        # الرئيسية — الحالة أُسقطت أعلاه فلا مطالبة حية تبقى.
        err_builder = InlineKeyboardBuilder()
        append_home_row(err_builder, lang)
        await message.answer(get_text("err_generic_short", lang),
                             reply_markup=err_builder.as_markup())
        await state.set_state(None)

@router.callback_query(F.data.startswith("cart_rem_"))
async def remove_from_cart_cb(callback: CallbackQuery, user: User, state: FSMContext):
    try:
        prod_id = int(callback.data.split("_")[2])
        await cart_service.remove_from_cart(user.telegram_id, prod_id)
        lang = get_user_language(user)
        # [NAV-CAT v3.0 / المرحلة 4 — R14/P-57] عبر answer_once: حذف آخر عنصر
        # كان يجيب مرتين (توست النجاح + توست الفراغ من show_cart) — الاستدعاء
        # الثاني يرفع TelegramBadRequest فيمحو وسيط الأخطاء حالة FSM.
        await answer_once(callback, get_text("cart_remove_success", lang))
        await show_cart(callback, user, state)
    except Exception as e:
        logger.error(f"Error removing from cart: {e}")
        lang = get_user_language(user)
        await answer_once(callback, get_text("cart_remove_failed", lang))

@router.callback_query(CartCallback.filter(F.action == "qty_inc"))
async def cart_qty_increase(callback: CallbackQuery, callback_data: CartCallback,
                           user: User, state: FSMContext):
    """[NAV-CAT v3.0 / المرحلة 4 — 4.4] زر [➕] — زيادة كمية عنصر بواحد
    عبر add_product_to_cart القائم (فحص التفعيل والمخزون داخلها)."""
    lang = get_user_language(user)
    try:
        product_id = callback_data.product_id
        ok = await cart_service.add_product_to_cart(
            user.telegram_id, product_id, quantity=1)
        if not ok:
            # سبب الرفض لرسالة دقيقة: منتج محذوف/معطّل أو مخزون لا يكفي.
            product = await catalog_service.get_product_details(product_id)
            if product is None:
                await answer_once(callback, get_text("err_generic_short", lang))
                return
            if not product.is_active:
                await answer_once(
                    callback,
                    get_text("cart_fail_product_inactive", lang,
                             name=product.name), show_alert=True)
                return
            await answer_once(
                callback,
                get_text("cart_over_stock", lang, name=product.name,
                         stock=(product.stock_quantity
                                if product.stock_quantity is not None else 0)),
                show_alert=True)
            return
        await show_cart(callback, user, state)
        await answer_once(callback)
    except Exception as e:
        logger.error(f"Error in cart_qty_increase: {e}")
        await answer_once(callback, get_text("err_generic_short", lang))

@router.callback_query(CartCallback.filter(F.action == "qty_dec"))
async def cart_qty_decrease(callback: CallbackQuery, callback_data: CartCallback,
                            user: User, state: FSMContext):
    """[NAV-CAT v3.0 / المرحلة 4 — 4.4] زر [➖] — إنقاص كمية عنصر بواحد
    (لا ينزل تحت 1: الحذف له زره المستقل فلا يصبح [-] فعلاً تدميرياً)."""
    lang = get_user_language(user)
    try:
        product_id = callback_data.product_id
        current = await cart_service.get_product_quantity_in_cart(
            user.telegram_id, product_id)
        if current == 0:
            # العنصر لم يعد بالسلة (حُذف في نافذة أخرى) — إعادة عرض السلة.
            await show_cart(callback, user, state)
            await answer_once(callback, get_text("err_generic_short", lang))
            return
        if current <= 1:
            await answer_once(callback, get_text("cart_qty_min", lang),
                              show_alert=True)
            return
        ok = await cart_service.decrease_quantity(user.telegram_id, product_id)
        if not ok:
            await answer_once(callback, get_text("err_generic_short", lang))
            return
        await show_cart(callback, user, state)
        await answer_once(callback)
    except Exception as e:
        logger.error(f"Error in cart_qty_decrease: {e}")
        await answer_once(callback, get_text("err_generic_short", lang))

@router.callback_query(F.data == "cart_clear")
async def clear_cart_handler(callback: CallbackQuery, user: User, state: FSMContext):
    """[NAV-CAT v3.0 / المرحلة 4 — 4.11/P-72-ج] تفريغ السلة خلف شاشة تأكيد
    (نمط adm_coup_delconf_ القائم) — كان يمسح كل شيء بضغطة واحدة بلا
    تأكيد ثم يعرض نصاً ميتاً."""
    try:
        lang = get_user_language(user)
        builder = InlineKeyboardBuilder()
        builder.row(InlineKeyboardButton(
            text=get_text("cart_clear_confirm_btn", lang),
            callback_data="cart_clear_yes"))
        builder.row(InlineKeyboardButton(
            text=get_text("btn_cancel", lang),
            callback_data="cart"))
        await callback.message.edit_text(
            get_text("cart_clear_confirm_title", lang),
            reply_markup=builder.as_markup(), parse_mode="HTML")
        await answer_once(callback)
    except Exception as e:
        logger.error(f"Error in clear_cart_handler: {e}")
        lang = get_user_language(user)
        await answer_once(callback, get_text("err_generic_short", lang))

@router.callback_query(F.data == "cart_clear_yes")
async def clear_cart_confirmed(callback: CallbackQuery, user: User, state: FSMContext):
    """تنفيذ التفريغ بعد التأكيد + شاشة نهاية بأزرار ([🛍 تصفح المتجر] +
    [🏠 الرئيسية]) بدل النص الميت."""
    try:
        await cart_service.clear_cart(user.telegram_id)
        await state.update_data(applied_coupon=None)
        lang = get_user_language(user)
        await answer_once(callback, get_text("cart_clear_success", lang))
        # [NAV-CAT v3.0 / المرحلة 4 — 4.5] شاشة النهاية بعد التفريغ تحصل
        # على أزرار خروج بدل نص ميت.
        await callback.message.edit_text(
            get_text("cart_empty", lang),
            reply_markup=_empty_cart_keyboard(lang))
    except Exception as e:
        logger.error(f"Error in clear_cart_confirmed: {e}")
        lang = get_user_language(user)
        await answer_once(callback, get_text("err_generic_short", lang))

@router.callback_query(F.data == "cart_checkout")
async def cart_checkout(callback: CallbackQuery, user: User, state: FSMContext, bot: Bot):
    # [NAV-CAT v3.0 / المرحلة 4 — 4.8/P-59] تعريف lang في بداية المعالج قبل
    # حارس idempotency — فرع النقر المزدوج (if not acquired) كان يقرأ lang
    # غير المعرفة → UnboundLocalError → «خطأ داخلي» بدل «قيد المعالجة».
    lang = get_user_language(user)
    # [NAV-CAT v3.0 / المرحلة 4 — 4.9/P-58] تعقب القفل — الاستثناء العام كان
    # يترك قفل cart_checkout محتجزاً 600 ثانية فيحجب إعادة المحاولة.
    guard = None
    lock_held = False
    try:
        data = await state.get_data()
        coupon_code = data.get("applied_coupon")

        # حارس idempotency لمسار السلة —
        # الكود القديم يستدعي execute_cart_purchase مباشرة دون حارس. تيليجرام معروف بإعادة
        # تسليم callbacks تحت مشاكل الشبكة، والنقر المزدوج يُخصم مرتين ويُنشئ طلبات مكررة.
        # مسار execute_purchase (منتج واحد) محمي بـ guard؛ الآن نفس الحماية لمسار السلة.
        from utils.idempotency import get_idempotency_guard, IdempotencyError
        guard = get_idempotency_guard()
        if guard:
            # [PHASE_10.P3v2 / S6 — عائد الفحص M-01] عقد utils/idempotency.py:44-58
            # غير ملتقط في مسار السلة أيضاً: انقطاع Redis يرفع IdempotencyError
            # فيصعد لـ except العام ← «خطأ داخلي» مضلل بدل رسالة «الخدمة غير
            # متاحة مؤقتاً» المخصصة (مع تنبيه أدمن) — نفس علاج مسار الشراء المفرد.
            try:
                acquired = await guard.acquire(
                    order_id=0, user_id=user.telegram_id, action="cart_checkout"
                )
            except IdempotencyError as idem_err:
                logger.critical(
                    "[PHASE_10.P3v2/S6] Redis غير متاح أمام حارس السلة — "
                    "رفض fail-closed: %s", idem_err)
                try:
                    from services.notification_admin_alerts import _notify_admins_critical_failure
                    await _notify_admins_critical_failure(
                        f"⚠️ [S6] حارس idempotency للسلة غير متاح (Redis down) — "
                        f"checkout المستخدم {user.telegram_id} مرفوض fail-closed: "
                        f"{idem_err}",
                        alert_key="idempotency_redis_down_cart")
                except Exception as alert_err:  # التنبيه لا يكسر المسار أبداً
                    logger.warning(
                        "[PHASE_10.P3v2/S6] فشل تنبيه الأدمن: %s", alert_err)
                lang = get_user_language(user)
                return await answer_once(
                    callback,
                    get_text("service_temporary_unavailable", lang),
                    show_alert=True
                )
            if not acquired:
                # [NAV-CAT v3.0 / المرحلة 4 — 4.8] lang معرفة الآن — الضغطة
                # الثانية ترى «قيد المعالجة» لا «خطأ داخلي».
                return await answer_once(
                    callback,
                    get_text("cart_processing_wait", lang), show_alert=True
                )
            lock_held = True

        # Use Service for atomic purchase
        success, result = await order_service.execute_cart_purchase(
            user_id=user.telegram_id,
            coupon_code=coupon_code
        )

        # إذا فشلت العملية (نفاد مخزون، رصيد غير كافٍ) نُحرر القفل
        # للسماح بإعادة المحاولة بعد تصحيح المستخدم للسبب.
        if not success and guard:
            await guard.release(order_id=0, user_id=user.telegram_id, action="cart_checkout")
            lock_held = False

        if success:
            # [FIX cart_checkout-leak] تحرير القفل بعد النجاح أيضاً — كان يُحرَّر
            # عند الفشل فقط فيبقى محجوزاً 600 ثانية بعد شراء ناجح، فيُحجب أي
            # checkout جديد لنفس المستخدم خلال 10 دقائق. نفس منطق MOD-030
            # المطبَّق على purchase_confirm. الذرية المالية مضمونة داخل
            # execute_cart_purchase نفسها (transaction واحدة).
            if guard:
                try:
                    await guard.release(order_id=0, user_id=user.telegram_id, action="cart_checkout")
                except Exception as rel_err:
                    logger.warning(f"[FIX cart_checkout-leak] فشل تحرير القفل: {rel_err}")
                lock_held = False

            total_price = result["total_price"]
            order_count = result["order_count"]
            deliveries = result.get("deliveries", [])
            await state.clear()
            lang = get_user_language(user)
            # [NAV-CAT v3.0 / المرحلة 4 — 4.6] نجاح checkout بأزرار
            # [📦 طلباتي] + [🛍 المتجر] بدل رسالة ميتة.
            await callback.message.edit_text(
                get_text("cart_checkout_success", lang, count=order_count),
                reply_markup=_checkout_success_keyboard(lang))

            # إرسال بيانات التسليم للمنتجات التلقائية
            if deliveries:
                for d in deliveries:
                    await callback.message.answer(
                        get_text("purchase_success_auto", lang,
                                 order_id=d.get("order_id", ""),
                                 delivery_data=escape(d["delivery_data"])),
                        parse_mode="HTML"
                    )

            # Financial Notification (Auto-fetch balance)
            import asyncio
            asyncio.create_task(notification_service.notify_balance_change(
                bot=bot,
                user_id=user.telegram_id,
                delta_cents=-total_price,
                reason=get_text("cart_balance_reason", lang),
                user_lang=lang  # تمرير لغة المستخدم
            ))

            username = user.username or user.telegram_id
            log_text = "\n".join([
                get_text("cart_log_title", lang),
                get_text("cart_log_user", lang, user=escape(str(username))),
                get_text("cart_log_coupon", lang, coupon=escape(str(coupon_code or get_text("cart_log_no_coupon", lang)))),
                get_text("cart_log_count", lang, count=order_count),
            ])
            await notification_service.log_to_channel(bot, log_text)

            # [PHASE_10.P3 / F2-و — F-07] إشعار أدمن للسلة: كان checkout
            # يخطر قناة السجل فقط — طلبات PAID اليدوية من السلة تنتظر التسليم
            # بصمت تامة بينما الشراء المفرد يخطر (عدم اتساق). الآن إشعار أدمن
            # واحد بالسلة كاملة: النوع «سلة» + عدد المنتجات + أسماؤها المختصرة
            # (حتى 5 + «وN أخرى») + الإجمالي — أسماء المنتجات مهرَّبة داخل
            # الخدمة (إشعار الأدمن HTML).
            try:
                first_order_id, item_names = await _recent_cart_items(
                    user.telegram_id, order_count)
                await notification_service.notify_admins_new_order(
                    bot=bot,
                    order_id=first_order_id if first_order_id else 0,
                    user_id=user.telegram_id,
                    product_id=(item_names[0] if item_names else "—"),
                    price_usd=total_price,
                    username=str(username),
                    execution_type="cart",
                    outcome="paid",
                    items=item_names or None,
                )
            except Exception as cart_notify_err:
                logger.error(
                    f"[F2] فشل إشعار أدمن السلة: {cart_notify_err}")
            # [NAV-CAT v3.0 / المرحلة 4 — R14] نجاح checkout كان لا يجيب
            # الاستعلام إطلاقاً (سبينر معلق حتى المهلة) — إجابة واحدة هنا
            # (مبتلعة تلقائياً لو أجاب مسار أسبق).
            await answer_once(callback)
        else:
            # [NAV-CAT v3.0 / المرحلة 4 — 4.10-ب] رسالة الفشل قد تكون مفتاح
            # i18n خاماً (سباق الكوبون عند التأكيد — validate_coupon يعيد
            # msg مفتاحاً) — نترجمه قبل العرض في toast كما يفعل المسار المسبق.
            reason = translate_if_key(result, lang) if isinstance(result, str) else result
            await answer_once(callback, f"❌ {reason}", show_alert=True)
    except Exception as e:
        logger.error(f"Error in cart_checkout: {e}")
        # [NAV-CAT v3.0 / المرحلة 4 — 4.9/P-58] تحرير القفل عند الاستثناء —
        # كان يبقى محتجزاً 600 ثانية فيحجب إعادة محاولة checkout كاملة.
        if guard and lock_held:
            try:
                await guard.release(order_id=0, user_id=user.telegram_id,
                                    action="cart_checkout")
            except Exception as rel_err:
                logger.warning(
                    f"[NAV-CAT v3.0/4.9] فشل تحرير قفل cart_checkout في except: {rel_err}")
        lang = get_user_language(user)
        await answer_once(callback, get_text("cart_checkout_internal_error", lang),
                          show_alert=True)
