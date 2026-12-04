import logging
from html import escape
from decimal import Decimal
from aiogram import Router, F
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder

from database.models import User
from services.catalog_service import catalog_service
from services.cart_service import cart_service
from services.settings_service import settings_service
from utils.keyboards import (
    get_categories_keyboard, get_products_keyboard,
    get_products_sort_chips, get_product_detail_keyboard,
    PRODUCTS_PAGE_SIZE, append_home_row,
)
from utils.money import format_cents_as_usd
from utils.natural_sort import normalize_products_sort, sort_products
from utils.translations import get_text, get_user_language
from utils.callback_factories import CategoryCallback, ProductCallback, MainMenuCallback

router = Router()
logger = logging.getLogger(__name__)


class SearchFSM(StatesGroup):
    """[PHASE_10.P3v2 / CAT] حالة FSM قصيرة لبحث الألعاب — يكتب الزبون
    اسم اللعبة (عربي/إنجليزي/جزئي) فيُجاب بأزرار أقسام الألعاب."""
    waiting_for_query = State()


def get_search_keyboard(lang: str, include_cancel: bool = True) -> "InlineKeyboardBuilder":
    """لوحة مطالبة البحث: زر إلغاء فقط (نص CAT — زر إلغاء)."""
    builder = InlineKeyboardBuilder()
    if include_cancel:
        builder.row(InlineKeyboardButton(
            text=get_text("btn_cancel", lang),
            callback_data="search_cancel"))
    return builder


@router.callback_query(F.data == "search_open")
async def search_open_handler(callback: CallbackQuery, state: FSMContext, user: User):
    """فتح البحث — من قائمة الأقسام الجذرية أو من قسمَي الجذر المُدارين."""
    try:
        lang = get_user_language(user)
        await state.set_state(SearchFSM.waiting_for_query)
        try:
            await callback.message.edit_text(
                get_text("search_prompt", lang),
                reply_markup=get_search_keyboard(lang).as_markup(),
                parse_mode="HTML")
        except Exception as edit_err:
            if "message is not modified" not in str(edit_err).lower():
                raise
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in search_open_handler: {e}")
        await state.clear()
        lang = get_user_language(user)
        await callback.answer(get_text("err_generic_short", lang))


@router.callback_query(F.data == "search_cancel")
async def search_cancel_handler(callback: CallbackQuery, state: FSMContext, user: User):
    """إلغاء البحث — العودة لقائمة الأقسام الجذرية (الحالة تُمسح دائماً)."""
    await state.clear()
    await show_categories(callback, user)


@router.message(SearchFSM.waiting_for_query)
async def search_query_handler(message: Message, state: FSMContext, user: User):
    """تنفيذ البحث — الأمان: الوسم النصي مهرب والاستعلام محدود النتائج."""
    try:
        lang = get_user_language(user)
        if not message.text or not message.text.strip():
            await message.answer(get_text("purchase_send_text_only", lang))
            return
        query = message.text.strip()[:64]   # سقف الوسم — لا استعلام ضخم
        await state.clear()

        results = await catalog_service.search_game_categories(query, limit=20)
        if not results:
            await message.answer(
                get_text("search_no_results", lang, query=escape(query)),
                reply_markup=get_search_keyboard(lang, include_cancel=False).as_markup(),
                parse_mode="HTML")
            return

        text = get_text("search_results_title", lang,
                        query=escape(query), count=len(results))
        builder = InlineKeyboardBuilder()
        for cat in results:
            builder.row(InlineKeyboardButton(
                text=f"🎮 {escape(cat.name)}",
                callback_data=CategoryCallback(
                    action="view", category_id=cat.id).pack()))
        builder.row(InlineKeyboardButton(
            text=get_text("btn_back", lang),
            callback_data=CategoryCallback(action="browse").pack()))
        # [NAV-CAT v3.0 / P0-0.2 — R3] شاشة نتائج البحث (عمق ≥2): صف
        # [🏠 الرئيسية] بعد صف الرجوع.
        append_home_row(builder, lang)
        await message.answer(text, reply_markup=builder.as_markup(),
                             parse_mode="HTML")
    except Exception as e:
        logger.error(f"Error in search_query_handler: {e}")
        await state.clear()
        lang = get_user_language(user)
        # [NAV-CAT v3.0 / المرحلة 6 — صفر شاشات ميتة] خطأ البحث يعرض
        # الرئيسية بدل نص ميت.
        err_builder = InlineKeyboardBuilder()
        append_home_row(err_builder, lang)
        await message.answer(get_text("err_generic_short", lang),
                             reply_markup=err_builder.as_markup())


@router.callback_query(F.data == "noop")
async def noop_handler(callback: CallbackQuery):
    await callback.answer()


@router.callback_query(CategoryCallback.filter(F.action == "browse"))
async def show_categories_cb(callback: CallbackQuery, user: User):
    await show_categories(callback, user)


async def show_categories(event, user: User):
    """عرض الأقسام الرئيسية فقط (parent_id IS NULL)

    [PHASE_10.P3 / F4-د — F-12] ترويسة رصيد الزبون أعلى قائمة الأقسام
    الجذرية فقط (الزهيد الثمين من المرحلة الثانية — التعميم لكل الشاشات
    مؤجل للجيل القادم بقرار المشغل 3). العرض Decimal (الخط الأحمر 5).
    """
    try:
        lang = get_user_language(user)
        categories = await catalog_service.get_root_categories(only_active=True)

        text = get_text("categories_available", lang)
        # الرصيد من كائن user الجاهز — بلا أي استعلام إضافي. منزلتان
        # عشريتان دائماً (5$ تُعرض 5.00 لا 5).
        balance = (Decimal(getattr(user, "balance", 0) or 0)
                   / Decimal(100)).quantize(Decimal("0.01"))
        text += get_text("store_header_balance", lang, balance=balance)
        # [PHASE_13 / عيب 3] زر الأرقام المؤقتة داخل شاشة المتجر — شرطي
        # بحالة القسم (الاستيراد lazy بنمط الملف).
        from modules.sms.handlers.sms_user_validators import is_sms_section_enabled
        from modules.smm.handlers.smm_user_validators import is_smm_section_enabled
        sms_enabled = await is_sms_section_enabled()
        smm_enabled = await is_smm_section_enabled()
        reply_markup = get_categories_keyboard(categories, lang,
                                               sms_enabled=sms_enabled,
                                               smm_enabled=smm_enabled)

        if isinstance(event, Message):
            await event.answer(text, reply_markup=reply_markup, parse_mode="HTML")
        else:
            if not categories:
                await event.answer(get_text("no_categories_available", lang), show_alert=True)
                return
            try:
                await event.message.edit_text(text, reply_markup=reply_markup, parse_mode="HTML")
            except Exception as edit_err:
                if "message is not modified" not in str(edit_err).lower():
                    raise
            await event.answer()
    except Exception as e:
        logger.error(f"خطأ في عرض الأقسام: {e}")
        if isinstance(event, CallbackQuery):
            lang = get_user_language(user)
            await event.answer(get_text("err_loading_categories", lang))


@router.callback_query(CategoryCallback.filter(F.action == "view"))
async def show_category_products(callback: CallbackQuery, callback_data: CategoryCallback, user: User):
    """فتح قسم من قائمة الأقسام — الصفحة الأولى."""
    await render_category_page(callback, user, callback_data.category_id, 0)


@router.callback_query(F.data.startswith("prods:"))
async def products_page_handler(callback: CallbackQuery, user: User):
    """[PHASE_10.P3 / F4-أ — F-09] ترقيم صفحات قائمة باقات القسم —
    `prods:{category_id}:{page}` بنمط srvpage/adm_ords القائم.

    [NAV-CAT v3.0 / المرحلة 2 — P-20] الصيغة الموسعة
    `prods:{category_id}:{page}:{sort}` حيث sort ∈ {n,a,d} — الكولباكات
    القديمة ثلاثية الأجزاء (بلا الفرز — أزرار رسائل قائمة) تُفك
    بالافتراضي 'n' (توافق خلفي R13).
    """
    try:
        parts = callback.data.split(":")
        try:
            category_id = int(parts[1])
            page = max(0, int(parts[2])) if len(parts) > 2 else 0
        except (ValueError, IndexError):
            category_id, page = 0, 0
        sort = normalize_products_sort(parts[3]) if len(parts) > 3 else "n"
        if not category_id:
            lang = get_user_language(user)
            await callback.answer(get_text("err_generic_short", lang))
            return
        await render_category_page(callback, user, category_id, page, sort)
    except Exception as e:
        logger.error(f"Error in products_page_handler: {e}")
        lang = get_user_language(user)
        await callback.answer(get_text("err_generic_short", lang))


async def render_category_page(callback: CallbackQuery, user: User,
                                category_id: int, page: int = 0,
                                sort: str = "n"):
    """شاشة القسم الموحدة (F4 — كلا الفرعين من نص V1):

    1. قسم له أقسام فرعية → الأقسام الفرعية (كاملة، أو مرقّمة 12/صفحة
       عند تجاوزها الحد — P-17) + المنتجات المباشرة مرقّمة صفحات +
       تنقل + رجوع للأب.
    2. قسم بلا أقسام فرعية → باقاته مرتّبة ومرقّمة صفحات (12/صفحة) +
       تنقل + رجوع للأب (F4-ج — F-10).

    الفرز (F4-ب + P-20) في طبقة العرض على القائمة الجُمعة — بلا عمود DB
    وبلا ترحيل؛ الأرقام داخل النص تُقارن رقمياً («86» < «172» < «1290»)،
    ورقائق n/a/d تعيد فتح الشاشة بالفرز المختار (تبديل الفرز يعيد
    للصفحة 0 — نمط SMM P-23).

    [NAV-CAT v3.0 / المرحلة 2] زر البحث في كل شاشات الأقسام (كان الجذور
    المُدارة فقط) + ترويسة «ابتداءً من X$» (R7) + عدّاد صفحة واحد
    يُرقّم الأقسام الفرعية والباقات المباشرة معاً — الصفحة ≤ 12 قسماً
    فرعياً + ≤ 12 باقة (P-17/P-16).
    """
    try:
        lang = get_user_language(user)
        category_id = int(category_id)
        page = max(0, int(page))
        sort = normalize_products_sort(sort)

        category = await catalog_service.get_category_by_id(category_id)
        if not category:
            await callback.answer(get_text("err_generic_short", lang), show_alert=True)
            return

        description = category.description_ar if lang == "ar" else category.description_en
        if not description:
            description = category.description_ar or category.description_en

        has_subs = await catalog_service.has_subcategories(category_id)

        if has_subs:
            subcategories = await catalog_service.get_subcategories(category_id)
            direct_products = await catalog_service.get_products_by_category(category_id, only_active=True)
            # [P-20] الفرز الموحّد n/a/d فوق الفرز الطبيعي المستقر.
            direct_products = sort_products(direct_products, sort)
            # [R7] أرخص باقة (مباشرة أو في الأقسام الفرعية) للترويسة.
            starting_price = await catalog_service.get_category_starting_price(category_id)

            header = f"<b>📂 {escape(category.name)}</b>"
            if description:
                header += f"\n\n{escape(description)}"
            # [إضافة V2 رقم 3] سطر عدد الباقات + تلميح البحث (يرتبط بـ CAT).
            if direct_products:
                header += "\n" + get_text(
                    "products_count_hint", lang, count=len(direct_products))
            # [NAV-CAT v3.0 / المرحلة 2 — R7] «ابتداءً من X$».
            if starting_price is not None:
                header += "\n" + get_text(
                    "category_starting_from", lang,
                    price=format_cents_as_usd(starting_price))
            header += f"\n\n{get_text('subcategories_available', lang)}"

            # بناء الكيبورد يدوياً بالترتيب الصحيح:
            # 0. زر البحث (P-CAT) — في كل شاشات الأقسام (كان الجذور
            #    المُدارة فقط)
            # 1. الأقسام الفرعية — كاملة، أو مرقّمة عند >12 (P-17)
            # 2. رقائق الفرز فوق الباقات المباشرة (P-20)
            # 3. المنتجات المباشرة مرقّمة صفحات (F4-أ)
            # 4. صف تنقل واحد لقائمتَي الشاشة + زر العودة للأب (F4-ج)
            builder = InlineKeyboardBuilder()
            builder.row(InlineKeyboardButton(
                text=get_text("btn_search", lang),
                callback_data="search_open"))

            # [P-17] عدّاد صفحة واحد للشاشة: يُرقّم الأقسام الفرعية عند
            # تجاوزها حجم الصفحة والباقات المباشرة معاً (قسم ≤12 فرعاً
            # تبقى كلها ظاهرة في كل صفحة — السلوك القائم).
            subs_pages = (
                -(-len(subcategories) // PRODUCTS_PAGE_SIZE)
                if len(subcategories) > PRODUCTS_PAGE_SIZE else 1)
            prods_pages = (
                -(-len(direct_products) // PRODUCTS_PAGE_SIZE)
                if direct_products else 0)
            total_pages = max(subs_pages, prods_pages)
            page = min(page, total_pages - 1)

            sub_slice = (
                subcategories[
                    page * PRODUCTS_PAGE_SIZE:(page + 1) * PRODUCTS_PAGE_SIZE]
                if subs_pages > 1 else subcategories)
            for sub in sub_slice:
                builder.row(InlineKeyboardButton(
                    text=f"📂 {escape(sub.name)}",
                    callback_data=CategoryCallback(action="view", category_id=sub.id).pack()
                ))

            # [P-20] رقائق الفرز أعلى قائمة الباقات (خيار واحد — لا رقائق).
            if len(direct_products) > 1:
                builder.row(*get_products_sort_chips(category_id, lang, sort))

            if direct_products:
                for p in direct_products[
                        page * PRODUCTS_PAGE_SIZE:(page + 1) * PRODUCTS_PAGE_SIZE]:
                    price_usd = Decimal(p.price_usd) / Decimal(100)
                    builder.row(InlineKeyboardButton(
                        text=f"📦 {escape(p.name)} - {price_usd:,.2f}$",
                        callback_data=ProductCallback(
                            action="view", product_id=p.id,
                            category_id=category_id, page=page).pack()
                    ))

            if total_pages > 1:
                nav_row = []
                if page > 0:
                    nav_row.append(InlineKeyboardButton(
                        text=get_text("btn_prev", lang),
                        callback_data=f"prods:{category_id}:{page - 1}:{sort}"))
                nav_row.append(InlineKeyboardButton(
                    text=f"{page + 1}/{total_pages}",
                    callback_data=f"prods:{category_id}:{page}:{sort}"))
                if page + 1 < total_pages:
                    nav_row.append(InlineKeyboardButton(
                        text=get_text("btn_next", lang),
                        callback_data=f"prods:{category_id}:{page + 1}:{sort}"))
                builder.row(*nav_row)

            # [F4-ج] الرجوع للقسم الأب (لو القسم جذرياً → سلوك القديم: الجذور).
            if category.parent_id:
                back_cb = CategoryCallback(
                    action="view", category_id=category.parent_id).pack()
            else:
                back_cb = CategoryCallback(action="browse").pack()
            builder.row(InlineKeyboardButton(
                text=get_text("btn_back", lang), callback_data=back_cb))

            try:
                await callback.message.edit_text(
                    header,
                    reply_markup=builder.as_markup(),
                    parse_mode="HTML"
                )
            except Exception as edit_err:
                if "message is not modified" not in str(edit_err).lower():
                    raise
            await callback.answer()
            return

        # لا أقسام فرعية → عرض المنتجات (مرتّبة + مرقّمة صفحات)
        products = await catalog_service.get_products_by_category(category_id, only_active=True)
        if not products:
            await callback.answer(get_text("no_products_in_category", lang), show_alert=True)
            return
        # [P-20] الفرز الموحّد n/a/d فوق الفرز الطبيعي المستقر.
        products = sort_products(products, sort)

        total_pages = max(1, -(-len(products) // PRODUCTS_PAGE_SIZE))
        page = min(page, total_pages - 1)

        # [R7] أرخص باقة في القسم للترويسة.
        starting_price = await catalog_service.get_category_starting_price(category_id)

        header = f"<b>📦 {escape(category.name)}</b>"
        if description:
            header += f"\n\n{escape(description)}"
        # [إضافة V2 رقم 3] عدد الباقات المتاح + تلميح البحث.
        header += "\n" + get_text("products_count_hint", lang, count=len(products))
        # [NAV-CAT v3.0 / المرحلة 2 — R7] «ابتداءً من X$».
        if starting_price is not None:
            header += "\n" + get_text(
                "category_starting_from", lang,
                price=format_cents_as_usd(starting_price))
        header += f"\n\n{get_text('products_available', lang)}"

        try:
            await callback.message.edit_text(
                header,
                reply_markup=get_products_keyboard(
                    products[page * PRODUCTS_PAGE_SIZE:(page + 1) * PRODUCTS_PAGE_SIZE],
                    category_id, lang, page=page, total_pages=total_pages,
                    back_to_category_id=category.parent_id,
                    sort=sort),
                parse_mode="HTML"
            )
        except Exception as edit_err:
            if "message is not modified" not in str(edit_err).lower():
                raise
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in show_category_products: {e}")
        lang = get_user_language(user)
        await callback.answer(get_text("err_generic_short", lang))


@router.callback_query(ProductCallback.filter(F.action == "view"))
async def show_product_details(callback: CallbackQuery, callback_data: ProductCallback, user: User):
    """عرض تفاصيل منتج محدد"""
    try:
        lang = get_user_language(user)
        product_id = callback_data.product_id
        product = await catalog_service.get_product_details(product_id)

        if not product:
            await callback.answer(get_text("product_unavailable", lang), show_alert=True)
            return

        price_usd = (product.price_usd / 100) if product.price_usd else 0.0
        description = product.description_ar if lang == "ar" else product.description_en
        if not description:
            description = product.description_ar or product.description_en or get_text("no_description", lang)

        try:
            dollar_rate = await settings_service.get_dollar_rate()
        except Exception as rate_error:
            logger.error(f"Error loading dollar rate: {rate_error}")
            dollar_rate = 100

        price_line = f'{get_text("label_price", lang)} <b>{price_usd:.2f}$</b>'
        if dollar_rate and dollar_rate != 100:
            local_price = product.price_usd * dollar_rate // 10000
            price_line += f' (<b>{local_price:,}</b> ل.س)'

        text = (
            f"<b>📦 {escape(str(product.name))}</b>\n\n"
            f'{get_text("label_description", lang)} {escape(str(description))}\n'
            f'{price_line}\n'
        )

        category_id = product.category_id or callback_data.category_id
        # [PHASE_10.P3 / F4 — إضافة V2 رقم 2] صفحة القائمة التي فُتح منها
        # المنتج — يمرَّر للوحة التفاصيل ليرجع الزر إليها بعينها.
        from_page = getattr(callback_data, "page", None) or 0

        # [PHASE_9 / T5.4] منتج مزود: لا زر «أضف للسلة» — شراء مباشر فقط.
        try:
            await callback.message.edit_text(
                text,
                reply_markup=get_product_detail_keyboard(
                    product.id, category_id, lang,
                    is_provider_product=bool(product.provider_code),
                    from_page=from_page),
                parse_mode="HTML"
            )
        except Exception as parse_err:
            logger.error(f"HTML Parse Error in show_product_details: {parse_err}")
            plain_text = f'📦 {product.name}\n\n{get_text("label_price", lang)} {price_usd:.2f}$'
            await callback.message.edit_text(
                plain_text,
                reply_markup=get_product_detail_keyboard(
                    product.id, category_id, lang,
                    is_provider_product=bool(product.provider_code),
                    from_page=from_page)
            )
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in show_product_details: {e}", exc_info=True)
        lang = get_user_language(user)
        await callback.answer(get_text("err_show_product", lang))


@router.callback_query(ProductCallback.filter(F.action == "add_to_cart"))
async def add_to_cart_handler(callback: CallbackQuery, callback_data: ProductCallback, user: User):
    """إضافة منتج إلى السلة"""
    try:
        lang = get_user_language(user)
        product_id = callback_data.product_id
        # [PHASE_9 / T5.4] دفاع بالعمق: منتجات المزود لا تدخل السلة أبداً —
        # حتى لو وصله الـ callback يدوياً (الزر مخفي أصلاً في صفحة المنتج).
        product = await catalog_service.get_product_details(product_id)
        if product and product.provider_code:
            await callback.answer(get_text("cart_provider_not_allowed", lang), show_alert=True)
            return
        success = await cart_service.add_product_to_cart(user.telegram_id, product_id, quantity=1)
        if success is False:
            await callback.answer(get_text("err_add_to_cart_failed", lang), show_alert=True)
            return

        builder = InlineKeyboardBuilder()
        builder.row(InlineKeyboardButton(text=get_text("btn_view_cart", lang), callback_data="cart"))
        # [PHASE_10.P3 / F4 — إضافة V2 رقم 2] العودة لقائمة باقات القسم
        # بنفس الصفحة التي فُتح منها المنتج (كانت تعيد للقسم من صفحته الأولى).
        back_page = getattr(callback_data, "page", None) or 0
        if callback_data.category_id:
            back_cb = f"prods:{callback_data.category_id}:{back_page}"
        else:
            back_cb = CategoryCallback(action="browse").pack()
        builder.row(InlineKeyboardButton(
            text=get_text("btn_back_to_products", lang),
            callback_data=back_cb
        ))
        builder.row(InlineKeyboardButton(
            text=get_text("btn_main_menu", lang),
            callback_data=MainMenuCallback(action="back_to_main").pack()
        ))

        await callback.message.edit_text(
            get_text("product_added_to_cart", lang),
            reply_markup=builder.as_markup(),
            parse_mode="HTML"
        )
        await callback.answer(get_text("product_added_short", lang))
    except Exception as e:
        logger.error(f"Error in add_to_cart_handler: {e}")
        lang = get_user_language(user)
        await callback.answer(get_text("err_add_to_cart_failed", lang))