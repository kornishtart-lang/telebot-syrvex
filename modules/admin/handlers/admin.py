# admin.py — نواة لوحة الأدمن (بعد M5)
# يحتوي: admin_products_main, admin_category_products
#         admin_orders/broadcast/coupons/stats routers
# المنقول في مراحل سابقة:
#   admin_panel.py           ← admin_panel, admin_panel_cb, handle_admin_main_callback   (M4)
#   admin_settings.py        ← كل دوال الإعدادات + Force Join                           (M4)
#   admin_users_handler.py   ← admin_users_search, report_24h, export_users              (M4)
#   admin_categories_fsm.py  ← admin_categories_main + CategoryEditState flows           (M5)
#
# ⚠️ admin_categories_main منقولة إلى admin_categories_fsm.py في M5
#    أي استيراد خارجي يجب أن يستورد من admin_categories_fsm
#
# [NAV-CAT v3.0 / المرحلة 5]:
#   5.1  — بحث المنتجات (زر [🔍 بحث] + FSM قصير + نتائج 10/صفحة مرقّمة).
#   5.9  — شاشتا المنتجات تعملان LIMIT/OFFSET في SQL (لا تحميل الكل في
#          الذاكرة) — الترتيب حتمي بالاسم ثم المعرف.
#   5.12 — موجهات الكوبونات تمسح حالة الأدمن قبل العرض (P-66).

from utils.callback_factories import CategoryCallback
import logging
from html import escape
from decimal import Decimal
from aiogram import Router, F
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.fsm.context import FSMContext

from database.models import User, Product
from services.permission_service import permission_service
from utils.translations import get_text, get_user_language
from utils.callback_factories import (
    AdminMenuCallback, ProductCallback, AdminProductSearchCallback,
)
from database.manager import db_manager
from sqlalchemy import select, func
from sqlalchemy.orm import selectinload

router = Router()
logger = logging.getLogger(__name__)

#: [PHASE_10.P3 / F5-أ — F-11] حجم صفحة منتجات الأدمن — الشاشة كانت تجلب
#: **كل** المنتجات (312+ بعد المزامنة) في رسالة edit_text واحدة (سطر نص +
#: زر لكل منتج) ← يتجاوز حد 4096/الأزرار ← يفشل edit_text — الشاشة لا تفتح
#: أصلاً (عين شكوى المالك «التنقل سيء للمالك/الأدمن»).
ADM_PRODUCTS_PAGE_SIZE = 20

#: [NAV-CAT v3.0 / المرحلة 5 — 5.1/P-27] حجم صفحة نتائج بحث المنتجات —
#: 10/صفحة مرقّمة من اليوم الأول (يتجنب عيب بحث المستخدمين المقصوص عند 20
#: بلا ترقيم — user_service.SEARCH_USERS_LIMIT).
ADM_PSEARCH_PAGE_SIZE = 10


# [COMPAT M5] backward-compatible re-export — admin_categories_main منقولة لـ admin_categories_fsm
# أي كود يستورد منها يجب أن يحوّل استيراده، لكن نوفر re-export احترازياً
from .admin_categories_fsm import admin_categories_main  # noqa: E402,F401
from .admin_states import AdminProductSearchState  # noqa: E402


@router.callback_query(AdminMenuCallback.filter(F.action == "products"))
async def admin_products_main(callback: CallbackQuery, user: User):
    """عرض كافة المنتجات للإدارة — الصفحة الأولى (مرقّمة — F5-أ)."""
    await _render_admin_products_page(callback, user, 0)


@router.callback_query(F.data.startswith("adm_prods_"))
async def admin_products_page(callback: CallbackQuery, user: User):
    """[PHASE_10.P3 / F5-أ] ترقيم صفحات شاشة منتجات الأدمن."""
    try:
        page = max(0, int(callback.data.split("_")[-1]))
    except (ValueError, IndexError):
        page = 0
    await _render_admin_products_page(callback, user, page)


async def _products_page_rows(category_id: int | None, page: int):
    """[NAV-CAT v3.0 / المرحلة 5 — 5.9/P-34] شريحة منتجات واحدة من SQL —
    COUNT + LIMIT/OFFSET بلا تحميل الكل في الذاكرة (كانت الشاشة تجلب كل
    المنتجات ثم تفرزها في بايثون). الترتيب حتمي (name, id). تُقصّ الصفحة
    للنطاق داخل الجلسة نفسها وتعيد (الصفوف، الإجمالي، الصفحة المُقصّة)."""
    async with db_manager.get_session() as session:
        base = [Product.category_id == category_id] if category_id else []
        total = int((await session.execute(
            select(func.count(Product.id)).where(*base))).scalar() or 0)
        pages = max(1, -(-total // ADM_PRODUCTS_PAGE_SIZE))
        page = min(max(0, page), pages - 1)
        stmt = (
            select(Product).options(selectinload(Product.category))
            .where(*base)
            .order_by(Product.name, Product.id)
            .limit(ADM_PRODUCTS_PAGE_SIZE)
            .offset(page * ADM_PRODUCTS_PAGE_SIZE))
        products = (await session.execute(stmt)).scalars().all()
    return list(products), total, page


async def _render_admin_products_page(callback: CallbackQuery, user: User,
                                       page: int):
    """شاشة منتجات الأدمن الموحدة: 20 منتجاً/صفحة من SQL (5.9) + سطر مختصر
    (أول 40 حرفاً) + [🔍 بحث] (5.1)."""
    try:
        if not permission_service.has_permission(user.role, "manage_products"):
            return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
        lang = get_user_language(user)

        # [5.9] الإجمالي من COUNT — والصفحة من LIMIT/OFFSET.
        products, total, page = await _products_page_rows(None, page)
        pages = max(1, -(-total // ADM_PRODUCTS_PAGE_SIZE))

        text = get_text("adm_products_page_title", lang,
                        page=page + 1, pages=pages, total=total)
        builder = InlineKeyboardBuilder()
        # [5.1] زر البحث في رأس الشاشة — الوصول لأي منتج ≤ 4 نقرات.
        builder.row(InlineKeyboardButton(
            text=get_text("adm_psearch_btn", lang),
            callback_data="adm_psearch"))

        if not products:
            text += get_text("adm_no_products", lang)
        else:
            for p in products:
                status = "✅" if p.is_active else "❌"
                cat_name = escape(p.category.name) if p.category else get_text("adm_no_category", lang)
                price_usd = Decimal(p.price_usd) / Decimal(100)
                # سطر مختصر — أول 40 حرفاً من الاسم (نص V1) لا الاسم كاملاً.
                text += (f"{status} {escape(p.name[:40])} "
                         f"({cat_name}) - {price_usd:,.2f}$\n")
                builder.row(InlineKeyboardButton(
                    text=f"⚙️ {escape(p.name[:20])}",
                    callback_data=ProductCallback(action="edit", product_id=p.id, category_id=p.category_id).pack()
                ))

            if pages > 1:
                nav_row = []
                if page > 0:
                    nav_row.append(InlineKeyboardButton(
                        text=get_text("btn_prev", lang),
                        callback_data=f"adm_prods_{page - 1}"))
                nav_row.append(InlineKeyboardButton(
                    text=f"{page + 1}/{pages}",
                    callback_data=f"adm_prods_{page}"))
                if page + 1 < pages:
                    nav_row.append(InlineKeyboardButton(
                        text=get_text("btn_next", lang),
                        callback_data=f"adm_prods_{page + 1}"))
                builder.row(*nav_row)

        builder.row(InlineKeyboardButton(text=get_text("btn_back", lang), callback_data=AdminMenuCallback(action="categories").pack()))
        await callback.message.edit_text(text, reply_markup=builder.as_markup(), parse_mode="HTML")
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in _render_admin_products_page: {e}")
        await callback.answer(get_text("adm_error_label", get_user_language(user)))


# ═════════════════════════════════════════════════════════════════════════════
# [NAV-CAT v3.0 / المرحلة 5 — 5.1/P-27] بحث المنتجات
# ═════════════════════════════════════════════════════════════════════════════

@router.callback_query(F.data == "adm_psearch")
async def admin_product_search_start(callback: CallbackQuery, state: FSMContext,
                                     user: User):
    """زر [🔍 بحث] من شاشة كل المنتجات — بحث بلا فلتر قسم."""
    await _admin_product_search_prompt(callback, state, user, None)


@router.callback_query(F.data.startswith("adm_psearch_cat_"))
async def admin_product_search_start_scoped(callback: CallbackQuery,
                                            state: FSMContext, user: User):
    """زر [🔍 بحث] من شاشة منتجات قسم — الفلتر مسبق بمعرف القسم."""
    try:
        category_id = int(callback.data.rsplit("_", 1)[1])
    except (ValueError, IndexError):
        category_id = None
    await _admin_product_search_prompt(callback, state, user, category_id)


async def _admin_product_search_prompt(callback: CallbackQuery,
                                       state: FSMContext, user: User,
                                       category_id: int | None):
    try:
        if not permission_service.has_permission(user.role, "manage_products"):
            return await callback.answer(
                get_text("err_no_permission", get_user_language(user)),
                show_alert=True)
        lang = get_user_language(user)
        await state.set_state(AdminProductSearchState.waiting_for_query)
        await state.update_data(psearch_category_id=category_id)
        builder = InlineKeyboardBuilder()
        from utils.keyboards import append_nav_footer
        append_nav_footer(builder, lang, include_cancel=True,
                          cancel_action="admin_action")
        await callback.message.answer(
            get_text("adm_psearch_prompt", lang),
            reply_markup=builder.as_markup(), parse_mode="HTML")
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in _admin_product_search_prompt: {e}")
        await callback.answer(get_text("adm_error_label", get_user_language(user)))


@router.message(AdminProductSearchState.waiting_for_query)
async def admin_product_search_run(message: Message, state: FSMContext,
                                   user: User):
    """تنفيذ البحث: ILIKE على products.name + فلتر قسم اختياري — النتائج
    10/صفحة مرقّمة، والاستعلام محفوظ في بيانات FSM (بلا حالة نشطة — رسائل
    الأدمن اللاحقة لا تُبتلع) لأزرار الترقيم."""
    if not permission_service.has_permission(user.role, "manage_products"):
        await state.clear()
        return await message.answer(
            get_text("err_no_permission", get_user_language(user)))
    lang = get_user_language(user)
    data = await state.get_data()
    category_id = data.get("psearch_category_id")
    raw = (message.text or "").strip()
    if "|" in raw:
        query_part, _, cat_part = raw.partition("|")
        query = query_part.strip()
        cat_part = cat_part.strip()
        if cat_part.isdigit():
            category_id = int(cat_part)
    else:
        query = raw
    if len(query) < 2:
        return await message.answer(get_text("adm_psearch_invalid", lang))

    await state.set_state(None)  # بيانات البحث تبقى للترقيم بلا ابتلاع الرسائل
    await state.update_data(psearch_query=query,
                            psearch_category_id=category_id)
    await _render_admin_product_search(message, state, user, query,
                                       category_id, 0, new_message=True)


async def _render_admin_product_search(src, state: FSMContext, user: User,
                                       query: str, category_id: int | None,
                                       page: int, new_message: bool = False):
    """عرض صفحة نتائج بحث المنتجات — زر لكل نتيجة يفتح شاشة تعديل المنتج
    القائمة (ProductCallback edit)."""
    from services.catalog_service import catalog_service
    lang = get_user_language(user)
    products, total = await catalog_service.search_products_admin(
        query, category_id=category_id,
        limit=ADM_PSEARCH_PAGE_SIZE, offset=page * ADM_PSEARCH_PAGE_SIZE)
    pages = max(1, -(-total // ADM_PSEARCH_PAGE_SIZE))
    page = min(max(0, page), pages - 1)

    text = get_text("adm_psearch_results_title", lang,
                    query=escape(query), total=total,
                    page=page + 1, pages=pages)
    builder = InlineKeyboardBuilder()
    if not products:
        text += get_text("adm_psearch_empty", lang)
    else:
        for p in products:
            status = "✅" if p.is_active else "❌"
            price_usd = Decimal(p.price_usd) / Decimal(100)
            text += f"{status} {escape(p.name[:40])} - {price_usd:,.2f}$\n"
            builder.row(InlineKeyboardButton(
                text=f"⚙️ {escape(p.name[:20])}",
                callback_data=ProductCallback(
                    action="edit", product_id=p.id,
                    category_id=p.category_id).pack()))
        if pages > 1:
            nav_row = []
            if page > 0:
                nav_row.append(InlineKeyboardButton(
                    text=get_text("btn_prev", lang),
                    callback_data=AdminProductSearchCallback(
                        action="page", page=page - 1).pack()))
            nav_row.append(InlineKeyboardButton(
                text=f"{page + 1}/{pages}",
                callback_data=AdminProductSearchCallback(
                    action="page", page=page).pack()))
            if page + 1 < pages:
                nav_row.append(InlineKeyboardButton(
                    text=get_text("btn_next", lang),
                    callback_data=AdminProductSearchCallback(
                        action="page", page=page + 1).pack()))
            builder.row(*nav_row)

    # بحث جديد + رجوع للشاشة الأصلية (منتجات القسم عند وجود فلتر).
    builder.row(InlineKeyboardButton(
        text=get_text("adm_psearch_btn", lang),
        callback_data=(f"adm_psearch_cat_{category_id}"
                       if category_id else "adm_psearch")))
    back_data = (CategoryCallback(action="list_prods",
                                  category_id=category_id).pack()
                 if category_id
                 else AdminMenuCallback(action="products").pack())
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang), callback_data=back_data))

    if new_message:
        await src.answer(text, reply_markup=builder.as_markup(),
                         parse_mode="HTML")
    else:
        await src.message.edit_text(
            text, reply_markup=builder.as_markup(), parse_mode="HTML")
        await src.answer()


@router.callback_query(AdminProductSearchCallback.filter(F.action == "page"))
async def admin_product_search_page(callback: CallbackQuery,
                                    callback_data: AdminProductSearchCallback,
                                    state: FSMContext, user: User):
    """ترقيم نتائج البحث — الاستعلام من بيانات FSM (بلا حالة نشطة)."""
    if not permission_service.has_permission(user.role, "manage_products"):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)),
            show_alert=True)
    data = await state.get_data()
    query = data.get("psearch_query")
    if not query:
        # ضاع الاستعلام (مسح الحالة/إعادة تشغيل) — عودة للشاشة الأم.
        return await _render_admin_products_page(callback, user, 0)
    await _render_admin_product_search(
        callback, state, user, query,
        data.get("psearch_category_id"), callback_data.page)


@router.callback_query(CategoryCallback.filter(F.action == "list_prods"))
async def admin_category_products(callback: CallbackQuery, callback_data: CategoryCallback, user: User):
    """عرض منتجات قسم محدد للأدمن — الصفحة الأولى (مرقّمة — F5-أ)."""
    await _render_admin_category_products(callback, user, callback_data.category_id, 0)


@router.callback_query(F.data.startswith("adm_cat_prods_"))
async def admin_category_products_page(callback: CallbackQuery, user: User):
    """[PHASE_10.P3 / F5-أ] ترقيم صفحات منتجات قسم للأدمن
    (adm_cat_prods_{cat_id}_{page}) — قسم MLBB وحده كان يكسر الشاشة."""
    parts = callback.data.split("_")
    try:
        category_id = int(parts[3])
        page = max(0, int(parts[4]))
    except (ValueError, IndexError):
        category_id, page = 0, 0
    if not category_id:
        return await callback.answer(
            get_text("adm_error_label", get_user_language(user)))
    await _render_admin_category_products(callback, user, category_id, page)


async def _render_admin_category_products(callback: CallbackQuery, user: User,
                                           category_id: int, page: int):
    """شاشة منتجات القسم للأدمن: 20/صفحة من SQL (5.9) + سطر مختصر (F5-أ)
    + [🔍 بحث] داخل القسم (5.1)."""
    try:
        if not permission_service.has_permission(user.role, "manage_products"):
            return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
        lang = get_user_language(user)

        async with db_manager.get_session() as session:
            from database.models import Category
            cat_stmt = select(Category).where(Category.id == category_id)
            cat_res = await session.execute(cat_stmt)
            category = cat_res.scalar_one_or_none()
            if not category:
                return await callback.answer(get_text("adm_category_not_found", lang))

        # [5.9] الإجمالي من COUNT — والصفحة من LIMIT/OFFSET (لا الكل في
        # الذاكرة ثم فرز بايثون).
        products, total, page = await _products_page_rows(category_id, page)
        pages = max(1, -(-total // ADM_PRODUCTS_PAGE_SIZE))

        text = get_text("adm_category_products_title", lang, name=escape(category.name))
        text += get_text("adm_products_page_title", lang,
                         page=page + 1, pages=pages, total=total)
        builder = InlineKeyboardBuilder()
        # [5.1] بحث داخل هذا القسم تحديداً.
        builder.row(InlineKeyboardButton(
            text=get_text("adm_psearch_btn", lang),
            callback_data=f"adm_psearch_cat_{category_id}"))

        if not products:
            text += get_text("adm_no_products_in_category", lang)
        else:
            for p in products:
                status = "✅" if p.is_active else "❌"
                price_usd = Decimal(p.price_usd) / Decimal(100)
                text += f"{status} {escape(p.name[:40])} - {price_usd:,.2f}$\n"
                builder.row(InlineKeyboardButton(
                    text=f"⚙️ {escape(p.name[:20])}",
                    callback_data=ProductCallback(action="edit", product_id=p.id, category_id=p.category_id).pack()
                ))

            if pages > 1:
                nav_row = []
                if page > 0:
                    nav_row.append(InlineKeyboardButton(
                        text=get_text("btn_prev", lang),
                        callback_data=f"adm_cat_prods_{category_id}_{page - 1}"))
                nav_row.append(InlineKeyboardButton(
                    text=f"{page + 1}/{pages}",
                    callback_data=f"adm_cat_prods_{category_id}_{page}"))
                if page + 1 < pages:
                    nav_row.append(InlineKeyboardButton(
                        text=get_text("btn_next", lang),
                        callback_data=f"adm_cat_prods_{category_id}_{page + 1}"))
                builder.row(*nav_row)

        builder.row(InlineKeyboardButton(text=get_text("adm_add_product_to_category_btn", lang), callback_data=CategoryCallback(action="add_prod", category_id=category_id).pack()))
        builder.row(InlineKeyboardButton(text=get_text("adm_back_to_categories_btn", lang), callback_data=AdminMenuCallback(action="categories").pack()))
        await callback.message.edit_text(text, reply_markup=builder.as_markup(), parse_mode="HTML")
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in admin_category_products: {e}")
        await callback.answer(get_text("adm_error_label", get_user_language(user)))


@router.callback_query(AdminMenuCallback.filter(F.action == "orders"))
async def admin_orders_router(callback: CallbackQuery, user: User, state: FSMContext):
    from .admin_orders import admin_orders_main
    await admin_orders_main(callback, user, state)


@router.callback_query(AdminMenuCallback.filter(F.action == "broadcast"))
async def admin_broadcast_router(callback: CallbackQuery, state: FSMContext, user: User):
    from .admin_broadcast import start_broadcast
    await start_broadcast(callback, state, user)


@router.callback_query(AdminMenuCallback.filter(F.action == "coupons"))
async def admin_coupons_router(callback: CallbackQuery, state: FSMContext, user: User):
    from .admin_coupons import admin_coupons_main
    # [NAV-CAT v3.0 / المرحلة 5 — 5.12-أ/P-66] الوجهة تمسح حالة الأدمن قبل
    # العرض: «الإلغاء» من أي خطوة كوبون كان ينقل فقط وتبقى الحالة حية
    # فتُبتلع رسالة الأدمن اللاحقة كمدخل للخطوة القديمة.
    await admin_coupons_main(callback, user, state)


@router.callback_query(AdminMenuCallback.filter(F.action == "stats"))
async def admin_stats_router(callback: CallbackQuery, user: User):
    from .admin_stats import show_stats
    await show_stats(callback, user)
