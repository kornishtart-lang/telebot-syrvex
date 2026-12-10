# admin_categories_fsm.py — معالجات إدارة الأقسام (FSM)
# [NAV-CAT v3.0 / المرحلة 5 — لوحة الإدارة]:
#   5.3  — أزرار [⬆️][⬇️] تبدل Category.sort_order + عمود icon بمنتقي إيموجي.
#   5.6  — إلغاء inline لكل مطالبات FSM عبر get_nav_footer(cancel=True).
#   5.7  — رجوع شاشة القسم للأب المباشر (لا الجذور دائماً) — P-07.
#   5.8  — ترقيم القوائم المسطحة (الجذور/الأبناء/منتقي الأب) بنمط 8/صفحة.
#   5.9  — استعلام مجمّع لعدد الأبناء بدل N+1 — P-46.
#   5.13 — إصلاح /skip في تعديل الوصف (تمرير Message مكان CallbackQuery) — P-60.
#   5.20 — رسائل الخدمة الخام عبر مفاتيح locales — P-75.
import logging
from html import escape
from aiogram import Router, F
from aiogram.types import CallbackQuery, Message, InlineKeyboardButton
from aiogram.fsm.context import FSMContext
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import select, func

from database.models import User, Product
from database.manager import db_manager
from services.permission_service import permission_service
from services.catalog_service import catalog_service as admin_product_service
from utils.translations import get_text, get_user_language
from utils.keyboards import append_nav_footer
from utils.callback_factories import AdminMenuCallback, CategoryCallback
from .admin_states import AdminState, CategoryEditState, CategoryAddState

router = Router()
logger = logging.getLogger(__name__)

#: [NAV-CAT v3.0 / المرحلة 5 — 5.8/P-33] حجم صفحة القوائم المسطحة (الجذور
#: والأبناء ومنتقي الأب) — نمط 8/صفحة.
CATS_PAGE_SIZE = 8

#: [NAV-CAT v3.0 / المرحلة 5 — 5.3/P-25] منتقي الأيقونة — مجموعة إيموجي
#: ثابتة (مؤشر القائمة يُرمَّز في الكولباك: adm_cat_icon_set:{id}:{idx}).
CATEGORY_ICON_CHOICES = (
    "🎮", "📱", "💎", "🔥", "⚔️", "🏆",
    "🎯", "🚀", "🔮", "👑", "🛡️", "⚔",
    "🎰", "🎳", "⚽", "🏀", "🎧", "💬",
    "📚", "🎨", "🍿", "✈️", "🚗", "🎁",
)


def _admin_prompt_keyboard(lang: str, back_callback=None):
    """[5.6/P-32] لوحة مطالبة FSM الإدارية: [❌ إلغاء] من التذييل الموحد
    (get_nav_footer) + رجوع اختياري — تعميم نمط _cancel_keyboard القائم."""
    builder = InlineKeyboardBuilder()
    append_nav_footer(builder, lang, include_cancel=True,
                      back_callback=back_callback, include_home=False,
                      cancel_action="admin_action")
    return builder.as_markup()


def _cats_nav_row(lang: str, page: int, pages: int, pack_page):
    """صف ترقيم موحد (السابق N/M التالي) — pack_page(page) يبني كولباك الصفحة."""
    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton(
            text=get_text("btn_prev", lang),
            callback_data=pack_page(page - 1)))
    nav_row.append(InlineKeyboardButton(
        text=get_text("adm_cats_page_info", lang, page=page + 1, pages=pages),
        callback_data=pack_page(page)))
    if page + 1 < pages:
        nav_row.append(InlineKeyboardButton(
            text=get_text("btn_next", lang),
            callback_data=pack_page(page + 1)))
    return nav_row


@router.callback_query(AdminMenuCallback.filter(F.action == "categories"))
async def admin_categories_main(callback: CallbackQuery, user: User,
                                state: FSMContext = None,
                                callback_data: AdminMenuCallback = None):
    try:
        if state:
            await state.clear()
        if not permission_service.has_permission(user.role, "manage_products"):
            return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
        lang = get_user_language(user)
        # [5.8/P-33] ترقيم جذور الأقسام 8/صفحة (كانت قائمة بلا سقف — 30+
        # جذراً تكسر الشاشة) + [5.9/P-46] عدد الأبناء باستعلام مجمّع واحد
        # بدل N+1 (كان has_subcategories لكل جذر).
        page = max(0, int(getattr(callback_data, "page", 0) or 0))
        root_cats = await admin_product_service.get_root_categories(only_active=False)
        total = len(root_cats)
        pages = max(1, -(-total // CATS_PAGE_SIZE))
        page = min(max(0, page), pages - 1)
        page_slice = root_cats[page * CATS_PAGE_SIZE:(page + 1) * CATS_PAGE_SIZE]
        sub_counts = await admin_product_service.get_subcategory_counts(
            [cat.id for cat in page_slice])

        text = get_text("adm_cat_main_title", lang)
        builder = InlineKeyboardBuilder()
        for cat in page_slice:
            status = "✅" if cat.is_active else "❌"
            icon = cat.icon or ("🗂" if sub_counts.get(cat.id, 0) else "📁")
            builder.row(InlineKeyboardButton(
                text=f"{status} {icon} {escape(cat.name)}",
                callback_data=CategoryCallback(action="adm_open", category_id=cat.id).pack()
            ))
        if pages > 1:
            builder.row(*_cats_nav_row(
                lang, page, pages,
                lambda p: AdminMenuCallback(action="categories", page=p).pack()))
        builder.row(InlineKeyboardButton(
            text=get_text("adm_add_category_btn", lang),
            callback_data=CategoryCallback(action="add").pack()
        ))
        builder.row(InlineKeyboardButton(
            text=get_text("adm_show_all_products_btn", lang),
            callback_data=AdminMenuCallback(action="products").pack()
        ))
        builder.row(InlineKeyboardButton(
            text=get_text("btn_back", lang),
            callback_data=AdminMenuCallback(action="main").pack()
        ))
        await callback.message.edit_text(text, reply_markup=builder.as_markup(), parse_mode="HTML")
    except Exception as e:
        logger.error(f"Error in admin_categories_main: {e}")
        await callback.answer(get_text("adm_error_label", get_user_language(user)))


async def _render_category_screen(msg, user: User, cat_id: int,
                                  subcats_page: int = 0):
    """رسم شاشة القسم — تعمل مع callback.message وMessage معاً (5.13/P-60:
    /skip كان يمرر Message لمعالج يفترض CallbackQuery → AttributeError).

    [5.3] أزرار [⬆️][⬇️] + [🎨 الأيقونة]. [5.7/P-07] الرجوع للأب المباشر.
    [5.8/P-33] الأبناء مرقّمون 8/صفحة.
    """
    lang = get_user_language(user)
    cat = await admin_product_service.get_category_by_id(cat_id)
    if not cat:
        await msg.edit_text(get_text("adm_category_not_found", lang))
        return
    subcats = await admin_product_service.get_subcategories(cat_id)
    async with db_manager.get_session() as session:
        result = await session.execute(
            select(func.count(Product.id)).where(Product.category_id == cat_id)
        )
        direct_products_count = result.scalar() or 0

    # [5.8] شريحة الأبناء لهذه الصفحة.
    total_subs = len(subcats)
    sub_pages = max(1, -(-total_subs // CATS_PAGE_SIZE))
    subcats_page = min(max(0, subcats_page), sub_pages - 1)
    sub_slice = subcats[
        subcats_page * CATS_PAGE_SIZE:(subcats_page + 1) * CATS_PAGE_SIZE]

    status_icon = "✅" if cat.is_active else "❌"
    status_text = get_text("adm_status_enabled", lang) if cat.is_active else get_text("adm_status_disabled", lang)
    desc = escape(cat.description_ar) if cat.description_ar else "—"

    text = get_text("adm_cat_open_title", lang,
        name=escape(cat.name), status_icon=status_icon, status_text=status_text, desc=desc)
    # [P3-V2 / AD-2] شارة القسم المُدار بالمزود في شاشته (يغلق AD-03
    # جزء التحذير — الحذف مرفوض أصلاً في المستودع).
    if cat.is_provider_managed:
        text += "\n" + get_text("adm_managed_badge", lang)
    if subcats:
        text += get_text("adm_cat_has_subs", lang, subs=total_subs, products=direct_products_count)
    else:
        text += get_text("adm_cat_no_subs", lang, products=direct_products_count)

    builder = InlineKeyboardBuilder()
    # [5.3/P-29] الترتيب والأيقونة — صف واحد فوق أدوات التحرير.
    builder.row(
        InlineKeyboardButton(
            text=get_text("adm_cat_move_up_btn", lang),
            callback_data=f"adm_cat_move:{cat_id}:u"),
        InlineKeyboardButton(
            text=get_text("adm_cat_move_down_btn", lang),
            callback_data=f"adm_cat_move:{cat_id}:d"),
        InlineKeyboardButton(
            text=get_text("adm_cat_icon_btn", lang),
            callback_data=f"adm_cat_icon:{cat_id}"),
    )
    builder.row(
        InlineKeyboardButton(
            text=get_text("adm_cat_edit_name_btn", lang),
            callback_data=CategoryCallback(action="edit", category_id=cat_id).pack()
        ),
        InlineKeyboardButton(
            text=get_text("adm_cat_edit_desc_btn", lang),
            callback_data=CategoryCallback(action="edit_desc", category_id=cat_id).pack()
        ),
    )
    toggle_text = get_text("adm_category_enable_btn", lang) if not cat.is_active else get_text("adm_category_disable_btn", lang)
    builder.row(
        InlineKeyboardButton(
            text=toggle_text,
            callback_data=CategoryCallback(action="toggle", category_id=cat_id).pack()
        ),
        InlineKeyboardButton(
            text=get_text("adm_delete_btn", lang),
            callback_data=CategoryCallback(action="delete", category_id=cat_id).pack()
        ),
    )
    # [PHASE_9 / T9.3] زر الهامش — للأقسام المُدارة بالمزود فقط.
    if cat.is_provider_managed:
        current_margin = cat.margin_percent if cat.margin_percent is not None else "—"
        builder.row(InlineKeyboardButton(
            text=get_text("adm_cat_edit_margin_btn", lang, margin=current_margin),
            callback_data=CategoryCallback(action="edit_margin", category_id=cat_id).pack()
        ))
    if sub_slice:
        builder.row(InlineKeyboardButton(text=get_text("adm_cat_subs_header", lang), callback_data="noop"))
        for sub in sub_slice:
            sub_status = "✅" if sub.is_active else "❌"
            sub_icon = sub.icon or "📁"
            builder.row(InlineKeyboardButton(
                text=f"{sub_status} {sub_icon} {escape(sub.name)}",
                callback_data=CategoryCallback(action="adm_open", category_id=sub.id).pack()
            ))
        if sub_pages > 1:
            builder.row(*_cats_nav_row(
                lang, subcats_page, sub_pages,
                lambda p, _cid=cat_id: f"adm_cat_page:{_cid}:{p}"))
    builder.row(InlineKeyboardButton(
        text=get_text("adm_cat_products_btn", lang, count=direct_products_count),
        callback_data=CategoryCallback(action="list_prods", category_id=cat_id).pack()
    ))
    builder.row(InlineKeyboardButton(
        text=get_text("adm_cat_add_sub_btn", lang),
        callback_data=f"adm_add_sub_{cat_id}"
    ))
    # [NAV-CAT v3.0 / المرحلة 5 — 5.7/P-07] الرجوع للأب المباشر (كان يقفز
    # للجذور دائماً — parent_id محمّل أصلاً).
    if cat.parent_id:
        back_cb = CategoryCallback(action="adm_open",
                                   category_id=cat.parent_id).pack()
    else:
        back_cb = AdminMenuCallback(action="categories").pack()
    builder.row(InlineKeyboardButton(
        text=get_text("adm_cat_back_btn", lang),
        callback_data=back_cb
    ))
    await msg.edit_text(text, reply_markup=builder.as_markup(), parse_mode="HTML")


@router.callback_query(CategoryCallback.filter(F.action == "adm_open"))
async def admin_category_open(callback: CallbackQuery, callback_data: CategoryCallback, user: User, state: FSMContext = None):
    try:
        if state:
            await state.clear()
        if not permission_service.has_permission(user.role, "manage_products"):
            return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
        await _render_category_screen(
            callback.message, user, callback_data.category_id, 0)
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in admin_category_open: {e}")
        await callback.answer(get_text("adm_error_label", get_user_language(user)))


@router.callback_query(F.data.startswith("adm_cat_page:"))
async def admin_category_subcats_page(callback: CallbackQuery, user: User):
    """[5.8/P-33] ترقيم الأقسام الفرعية داخل شاشة القسم (صفحة الأبناء)."""
    try:
        if not permission_service.has_permission(user.role, "manage_products"):
            return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
        parts = callback.data.split(":")
        cat_id = int(parts[1])
        page = max(0, int(parts[2])) if len(parts) > 2 else 0
        await _render_category_screen(callback.message, user, cat_id, page)
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in admin_category_subcats_page: {e}")
        await callback.answer(get_text("adm_error_label", get_user_language(user)))


# ── [NAV-CAT v3.0 / المرحلة 5 — 5.3/P-29] تحريك القسم + منتقي الأيقونة ─────

@router.callback_query(F.data.startswith("adm_cat_move:"))
async def admin_category_move(callback: CallbackQuery, user: User):
    """أزرار [⬆️][⬇️] — تبديل sort_order مع الجار المباشر ثم إعادة الرسم."""
    try:
        if not permission_service.has_permission(user.role, "manage_products"):
            return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
        parts = callback.data.split(":")
        cat_id = int(parts[1])
        direction = "up" if parts[2] == "u" else "down"
        success, msg = await admin_product_service.move_category(
            cat_id, direction, user.telegram_id)
        await callback.answer(
            (get_text("adm_op_done", get_user_language(user)) if success
             else get_text("adm_op_failed_reason", get_user_language(user), reason=msg)),
            show_alert=True)
        if success:
            await _render_category_screen(callback.message, user, cat_id, 0)
    except Exception as e:
        logger.error(f"Error in admin_category_move: {e}")
        await callback.answer(get_text("adm_error_label", get_user_language(user)))


@router.callback_query(F.data.startswith("adm_cat_icon:"))
async def admin_category_icon_picker(callback: CallbackQuery, user: User):
    """منتقي إيموجي بسيط لقسم — شبكة ثابتة + إزالة + رجوع."""
    try:
        if not permission_service.has_permission(user.role, "manage_products"):
            return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
        lang = get_user_language(user)
        cat_id = int(callback.data.split(":")[1])
        cat = await admin_product_service.get_category_by_id(cat_id)
        if not cat:
            return await callback.answer(get_text("adm_category_not_found", lang), show_alert=True)
        builder = InlineKeyboardBuilder()
        row = []
        for idx, emoji in enumerate(CATEGORY_ICON_CHOICES):
            row.append(InlineKeyboardButton(
                text=emoji,
                callback_data=f"adm_cat_icon_set:{cat_id}:{idx}"))
            if len(row) == 6:
                builder.row(*row)
                row = []
        if row:
            builder.row(*row)
        builder.row(InlineKeyboardButton(
            text=get_text("adm_cat_icon_clear", lang),
            callback_data=f"adm_cat_icon_set:{cat_id}:-1"))
        builder.row(InlineKeyboardButton(
            text=get_text("btn_back", lang),
            callback_data=CategoryCallback(action="adm_open", category_id=cat_id).pack()))
        await callback.message.edit_text(
            get_text("adm_cat_icon_picker_title", lang, name=escape(cat.name)),
            reply_markup=builder.as_markup(), parse_mode="HTML")
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in admin_category_icon_picker: {e}")
        await callback.answer(get_text("adm_error_label", get_user_language(user)))


@router.callback_query(F.data.startswith("adm_cat_icon_set:"))
async def admin_category_icon_set(callback: CallbackQuery, user: User):
    """تطبيق الأيقونة المختارة (مؤشر -1 = إزالة/افتراضي) ثم شاشة القسم."""
    try:
        if not permission_service.has_permission(user.role, "manage_products"):
            return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
        lang = get_user_language(user)
        parts = callback.data.split(":")
        cat_id = int(parts[1])
        idx = int(parts[2])
        if idx < 0 or idx >= len(CATEGORY_ICON_CHOICES):
            icon = ""   # إزالة — تعود للأيقونة الافتراضية
        else:
            icon = CATEGORY_ICON_CHOICES[idx]
        success, msg = await admin_product_service.update_category(
            cat_id, admin_id=user.telegram_id, icon=icon)
        if success:
            await callback.answer(get_text("adm_cat_icon_updated", lang))
            await _render_category_screen(callback.message, user, cat_id, 0)
        else:
            await callback.answer(
                get_text("adm_op_failed_reason", lang, reason=msg), show_alert=True)
    except Exception as e:
        logger.error(f"Error in admin_category_icon_set: {e}")
        await callback.answer(get_text("adm_error_label", get_user_language(user)))


@router.callback_query(F.data.startswith("adm_add_sub_"))
async def admin_add_subcategory_start(callback: CallbackQuery, state: FSMContext, user: User):
    try:
        if not permission_service.has_permission(user.role, "manage_products"):
            return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
        lang = get_user_language(user)
        parent_id = int(callback.data.replace("adm_add_sub_", ""))
        parent_cat = await admin_product_service.get_category_by_id(parent_id)
        parent_name = escape(parent_cat.name) if parent_cat else str(parent_id)
        await state.update_data(parent_id=parent_id)
        await state.set_state(CategoryAddState.waiting_for_name)
        # [5.6] إلغاء inline عبر التذييل الموحد + رجوع لشاشة القسم الأب.
        await callback.message.answer(
            get_text("adm_cat_add_sub_prompt", lang, parent_name=parent_name),
            reply_markup=_admin_prompt_keyboard(
                lang, back_callback=CategoryCallback(
                    action="adm_open", category_id=parent_id)),
            parse_mode="HTML"
        )
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in admin_add_subcategory_start: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


@router.callback_query(F.data == "noop")
async def noop_handler(callback: CallbackQuery):
    await callback.answer()


@router.callback_query(CategoryCallback.filter(F.action == "add"))
async def admin_add_category_start(callback: CallbackQuery, state: FSMContext, user: User):
    try:
        if not permission_service.has_permission(user.role, "manage_products"):
            return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
        lang = get_user_language(user)
        await state.set_state(CategoryAddState.waiting_for_name)
        # [5.6] إلغاء inline عبر التذييل الموحد.
        await callback.message.answer(
            get_text("adm_category_add_name_prompt", lang),
            reply_markup=_admin_prompt_keyboard(lang))
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in admin_add_category_start: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


@router.message(CategoryAddState.waiting_for_name)
async def process_category_name(message: Message, state: FSMContext, user: User):
    lang = get_user_language(user)
    if not permission_service.has_permission(user.role, "manage_products"):
        await message.answer(get_text("err_no_permission", lang))
        await state.clear()
        return
    try:
        cat_name = message.text.strip()
        if len(cat_name) < 2:
            await message.answer(get_text("adm_category_name_too_short", lang))
            return
        await state.update_data(cat_name=cat_name)
        data = await state.get_data()
        if data.get("parent_id") is not None:
            await state.set_state(CategoryAddState.waiting_for_description)
            await message.answer(
                get_text("adm_category_add_description_prompt", lang),
                reply_markup=_admin_prompt_keyboard(lang))
            return
        await state.set_state(CategoryAddState.waiting_for_parent)
        await _render_parent_picker(message, user, 0)
    except Exception as e:
        logger.error(f"Error in process_category_name: {e}")
        await message.answer(get_text("adm_category_add_failed", lang))
        await state.clear()


async def _render_parent_picker(src, user: User, page: int):
    """منتقي الأب — جذور الأقسام مرقّمة 8/صفحة (5.8/P-33) + بدون أب + إلغاء.

    تعمل مع Message (اختيار الأب خطوة إدخال) — ترسل رسالة جديدة."""
    lang = get_user_language(user)
    root_cats = await admin_product_service.get_root_categories(only_active=False)
    total = len(root_cats)
    pages = max(1, -(-total // CATS_PAGE_SIZE))
    page = min(max(0, page), pages - 1)
    page_slice = root_cats[page * CATS_PAGE_SIZE:(page + 1) * CATS_PAGE_SIZE]

    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("adm_category_no_parent_btn", lang),
        callback_data="cat_parent_none"
    ))
    for cat in page_slice:
        builder.row(InlineKeyboardButton(
            text=f"📁 {escape(cat.name)}",
            callback_data=f"cat_parent_{cat.id}"
        ))
    if pages > 1:
        builder.row(*_cats_nav_row(
            lang, page, pages, lambda p: f"adm_catpar_pg:{p}"))
    # [5.6] إلغاء inline عبر التذييل الموحد.
    builder.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data=AdminMenuCallback(action="categories").pack()))
    await src.answer(
        get_text("adm_category_select_parent", lang),
        reply_markup=builder.as_markup()
    )


@router.callback_query(F.data.startswith("adm_catpar_pg:"))
async def process_parent_picker_page(callback: CallbackQuery, state: FSMContext,
                                     user: User):
    """[5.8] ترقيم منتقي الأب — يعيد رسم الصفحة المطلوبة ضمن نفس الحالة."""
    try:
        current_state = await state.get_state()
        if current_state != CategoryAddState.waiting_for_parent:
            return await callback.answer()
        page = max(0, int(callback.data.split(":")[1]))
        # رسالة منتقي الأب تُعاد بناءها كرسالة جديدة (نمط القائمة الأصلية).
        await _render_parent_picker(callback.message, user, page)
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in process_parent_picker_page: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


@router.callback_query(F.data.startswith("cat_parent_"))
async def process_category_parent(callback: CallbackQuery, state: FSMContext, user: User):
    lang = get_user_language(user)
    try:
        current_state = await state.get_state()
        if current_state != CategoryAddState.waiting_for_parent:
            await callback.answer()
            return
        parent_raw = callback.data.replace("cat_parent_", "")
        parent_id = None if parent_raw == "none" else int(parent_raw)
        await state.update_data(parent_id=parent_id)
        await state.set_state(CategoryAddState.waiting_for_description)
        await callback.message.edit_text(get_text("adm_category_add_description_prompt", lang))
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in process_category_parent: {e}")
        await callback.answer(get_text("err_internal_error", lang))


@router.message(CategoryAddState.waiting_for_description)
async def process_category_description(message: Message, state: FSMContext, user: User):
    lang = get_user_language(user)
    if not permission_service.has_permission(user.role, "manage_products"):
        await message.answer(get_text("err_no_permission", lang))
        await state.clear()
        return
    try:
        data = await state.get_data()
        cat_name = data.get("cat_name", "")
        parent_id = data.get("parent_id")
        desc = None if (message.text or "").strip() == "/skip" else (message.text or "").strip()
        category = await admin_product_service.create_category(
            name=cat_name, admin_id=user.telegram_id,
            parent_id=parent_id, description_ar=desc, description_en=desc,
        )
        if parent_id:
            parent_cat = await admin_product_service.get_category_by_id(parent_id)
            parent_name = escape(parent_cat.name) if parent_cat else str(parent_id)
            await message.answer(
                get_text("adm_category_created_sub", lang, name=escape(category.name), parent=parent_name),
                parse_mode="HTML"
            )
        else:
            await message.answer(
                get_text("adm_category_created", lang, name=escape(category.name)),
                parse_mode="HTML"
            )
        await state.clear()
    except Exception as e:
        logger.error(f"Error in process_category_description: {e}")
        await message.answer(get_text("adm_category_add_failed", lang))
        await state.clear()


@router.message(AdminState.waiting_for_cat_name)
async def process_add_category(message: Message, state: FSMContext, user: User):
    lang = get_user_language(user)
    if not permission_service.has_permission(user.role, "manage_products"):
        await message.answer(get_text("err_no_permission", lang))
        await state.clear()
        return
    try:
        cat_name = message.text.strip()
        if len(cat_name) < 2:
            await message.answer(get_text("adm_category_name_too_short", lang))
            return
        await admin_product_service.create_category(name=cat_name, admin_id=user.telegram_id)
        await message.answer(
            get_text("adm_category_created", lang, name=escape(cat_name)),
            parse_mode="HTML"
        )
        await state.clear()
    except Exception as e:
        logger.error(f"Error in process_add_category: {e}")
        await message.answer(get_text("adm_category_add_failed", lang))
        await state.clear()


@router.callback_query(CategoryCallback.filter(F.action == "toggle"))
async def admin_category_toggle(callback: CallbackQuery, callback_data: CategoryCallback, user: User):
    try:
        if not permission_service.has_permission(user.role, "manage_products"):
            return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
        cat_id = callback_data.category_id
        success, msg = await admin_product_service.toggle_category(cat_id, user.telegram_id)
        icon = "✅" if success else "❌"
        await callback.answer(f"{icon} {msg}", show_alert=True)
        if success:
            await _render_category_screen(callback.message, user, cat_id, 0)
    except Exception as e:
        logger.error(f"Error in admin_category_toggle: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


@router.callback_query(CategoryCallback.filter(F.action == "delete"))
async def admin_category_delete_confirm(callback: CallbackQuery, callback_data: CategoryCallback, state: FSMContext, user: User):
    try:
        lang = get_user_language(user)
        await state.clear()
        if not permission_service.has_permission(user.role, "manage_products"):
            return await callback.answer(get_text("err_no_permission", lang), show_alert=True)
        cat_id = callback_data.category_id
        builder = InlineKeyboardBuilder()
        builder.row(InlineKeyboardButton(
            text=get_text("adm_category_delete_confirm_btn", lang),
            callback_data=f"cat_delete_confirmed_{cat_id}"
        ))
        builder.row(InlineKeyboardButton(
            text=get_text("adm_cancel_btn", lang),
            callback_data=CategoryCallback(action="adm_open", category_id=cat_id).pack()
        ))
        # [P3-V2 / AD-2] قسم مُدار بالمزود ← تحذير صريح قبل ضغطة الحذف
        # (المستودع سيرفض — التحذير يوفر الضغطة ويشرح السبب).
        confirm_title = get_text("adm_category_delete_confirm_title", lang, id=cat_id)
        cat = await admin_product_service.get_category_by_id(cat_id)
        if cat and getattr(cat, "is_provider_managed", False):
            confirm_title += "\n\n" + get_text("adm_managed_delete_warning", lang)
        await callback.message.edit_text(
            confirm_title,
            reply_markup=builder.as_markup(), parse_mode="HTML"
        )
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in admin_category_delete_confirm: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


@router.callback_query(F.data == "adm_categories_back")
async def admin_categories_back_handler(callback: CallbackQuery, state: FSMContext, user: User):
    try:
        await state.clear()
        await admin_categories_main(callback, user, state)
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in admin_categories_back_handler: {e}", exc_info=True)
        try:
            await callback.answer(get_text("adm_error_label", get_user_language(user)), show_alert=True)
        except Exception as ex:
            logger.debug(f"non-critical: {ex}")


@router.callback_query(F.data.startswith("cat_delete_confirmed_"))
async def admin_category_delete_execute(callback: CallbackQuery, user: User):
    try:
        if not permission_service.has_permission(user.role, "manage_products"):
            return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
        cat_id = int(callback.data.split("_")[-1])
        success, msg = await db_manager.delete_category(cat_id, user.telegram_id)
        await callback.answer(f"✅ {msg}" if success else f"❌ {msg}", show_alert=True)
        if success:
            await admin_categories_main(callback, user)
    except Exception as e:
        logger.error(f"Error in admin_category_delete_execute: {e}")
        await callback.answer(get_text("adm_error_label", get_user_language(user)))


@router.callback_query(CategoryCallback.filter(F.action == "edit"))
async def admin_category_edit_start(callback: CallbackQuery, callback_data: CategoryCallback, state: FSMContext, user: User):
    try:
        if not permission_service.has_permission(user.role, "manage_products"):
            return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
        cat_id = callback_data.category_id
        await state.update_data(category_id=cat_id)
        await state.set_state(CategoryEditState.waiting_for_new_name)
        lang = get_user_language(user)
        # [5.6] إلغاء inline + رجوع لشاشة القسم.
        sent = await callback.message.answer(
            get_text("adm_prod_edit_name_prompt", lang),
            reply_markup=_admin_prompt_keyboard(
                lang, back_callback=CategoryCallback(
                    action="adm_open", category_id=cat_id)))
        await state.update_data(prompt_message_id=sent.message_id, prompt_chat_id=sent.chat.id)
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in admin_category_edit_start: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


@router.message(CategoryEditState.waiting_for_new_name)
async def process_edit_category(message: Message, state: FSMContext, user: User):
    lang = get_user_language(user)
    try:
        # [P3-V2 / AD-7 / AD-09-1] فحص الصلاحية داخل معالج FSM — كان غائباً:
        # تخفيض رتبة أدمن منتصف التدفق كان يتركه يعيد تسمية الأقسام.
        if not permission_service.has_permission(user.role, "manage_products"):
            await message.answer(get_text("err_no_permission", lang))
            await state.clear()
            return
        data = await state.get_data()
        cat_id = data.get("category_id")
        new_name = (message.text or "").strip()
        prompt_msg_id = data.get("prompt_message_id")
        prompt_chat_id = data.get("prompt_chat_id")
        if prompt_msg_id and prompt_chat_id:
            try:
                await message.bot.delete_message(chat_id=prompt_chat_id, message_id=prompt_msg_id)
            except Exception as e:
                logger.debug(f"non-critical: {e}")
        if new_name.startswith("/"):
            await message.answer(get_text("adm_prod_edit_name_invalid_cmd", lang))
            await state.clear()
            return
        if len(new_name) < 2:
            await message.answer(get_text("adm_prod_edit_name_too_short", lang))
            return
        success, msg = await admin_product_service.update_category(cat_id, admin_id=user.telegram_id, name=new_name)
        # [5.20/P-75] رسائل الخدمة الخام عبر مفاتيح ترجمة.
        if success:
            await message.answer(get_text("adm_op_done", lang))
        else:
            await message.answer(get_text("adm_op_failed_reason", lang, reason=msg))
        await state.clear()
    except Exception as e:
        logger.error(f"Error in process_edit_category: {e}")
        await message.answer(get_text("adm_category_add_failed", lang))
        await state.clear()


@router.callback_query(CategoryCallback.filter(F.action == "edit_desc"))
async def admin_category_edit_desc_start(callback: CallbackQuery, callback_data: CategoryCallback, state: FSMContext, user: User):
    try:
        if not permission_service.has_permission(user.role, "manage_products"):
            return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
        lang = get_user_language(user)
        cat_id = callback_data.category_id
        await state.update_data(category_id=cat_id)
        await state.set_state(CategoryEditState.waiting_for_new_description)
        # [5.6] إلغاء inline + رجوع لشاشة القسم.
        sent = await callback.message.answer(
            get_text("adm_category_add_description_prompt", lang),
            reply_markup=_admin_prompt_keyboard(
                lang, back_callback=CategoryCallback(
                    action="adm_open", category_id=cat_id)),
            parse_mode="HTML"
        )
        await state.update_data(prompt_message_id=sent.message_id, prompt_chat_id=sent.chat.id)
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in admin_category_edit_desc_start: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


@router.message(CategoryEditState.waiting_for_new_description)
async def process_edit_category_description(message: Message, state: FSMContext, user: User):
    lang = get_user_language(user)
    try:
        # [P3-V2 / AD-7 / AD-09-1] فحص الصلاحية داخل معالج FSM — كما أعلاه.
        if not permission_service.has_permission(user.role, "manage_products"):
            await message.answer(get_text("err_no_permission", lang))
            await state.clear()
            return
        data = await state.get_data()
        cat_id = data.get("category_id")
        prompt_msg_id = data.get("prompt_message_id")
        prompt_chat_id = data.get("prompt_chat_id")
        if prompt_msg_id and prompt_chat_id:
            try:
                await message.bot.delete_message(chat_id=prompt_chat_id, message_id=prompt_msg_id)
            except Exception as e:
                logger.debug(f"non-critical: {e}")
        # [P3-V2 / AD-7 / AD-09-5] /skip في التعديل = إبقاء الوصف الحالي —
        # كان يمرر None فتتجاهله update_category وتعرض «لا توجد تغييرات»
        # كنجاح مُرقّع بلا معنى. الآن رسالة صريحة + إعادة فتح شاشة القسم.
        if (message.text or "").strip() == "/skip":
            await message.answer(
                get_text("adm_category_desc_kept", lang))
            await state.clear()
            # [NAV-CAT v3.0 / المرحلة 5 — 5.13/P-60] البناء المباشر لشاشة
            # القسم بدل تمرير Message لمعالج يفترض CallbackQuery (كان يرفع
            # AttributeError → «❌ خطأ» بعد وعد «تم الإبقاء على الوصف»).
            if cat_id:
                await _render_category_screen(message, user, int(cat_id), 0)
            return
        new_desc = (message.text or "").strip()
        success, msg = await admin_product_service.update_category(
            cat_id, admin_id=user.telegram_id,
            description_ar=new_desc, description_en=new_desc,
        )
        # [5.20/P-75] رسائل الخدمة الخام عبر مفاتيح ترجمة.
        if success:
            await message.answer(get_text("adm_op_done", lang))
        else:
            await message.answer(get_text("adm_op_failed_reason", lang, reason=msg))
        await state.clear()
    except Exception as e:
        logger.error(f"Error in process_edit_category_description: {e}")
        await message.answer(get_text("adm_category_add_failed", lang))
        await state.clear()


# ── [PHASE_9 / T9.3] هامش القسم المُدار بالمزود ─────────────────────────────

@router.callback_query(CategoryCallback.filter(F.action == "edit_margin"))
async def admin_category_margin_start(callback: CallbackQuery, callback_data: CategoryCallback, state: FSMContext, user: User):
    """بدء تعديل هامش القسم — يُعرض للأقسام is_provider_managed فقط (الزر
    نفسه لا يظهر لغيرها، وهنا نرفض دفاعاً بالعمق لو وصله callback يدوي)."""
    try:
        if not permission_service.has_permission(user.role, "manage_products"):
            return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
        lang = get_user_language(user)
        cat_id = callback_data.category_id
        cat = await admin_product_service.get_category_by_id(cat_id)
        if not cat or not cat.is_provider_managed:
            return await callback.answer(get_text("adm_cat_margin_not_managed", lang), show_alert=True)
        await state.update_data(category_id=cat_id)
        await state.set_state(CategoryEditState.waiting_for_margin)
        current = cat.margin_percent if cat.margin_percent is not None else get_text("adm_cat_margin_inherited", lang)
        # [5.6] إلغاء inline + رجوع لشاشة القسم.
        await callback.message.answer(
            get_text("adm_cat_margin_prompt", lang, current=current),
            reply_markup=_admin_prompt_keyboard(
                lang, back_callback=CategoryCallback(
                    action="adm_open", category_id=cat_id)),
            parse_mode="HTML"
        )
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in admin_category_margin_start: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


@router.message(CategoryEditState.waiting_for_margin)
async def process_edit_category_margin(message: Message, state: FSMContext, user: User):
    """تنفيذ تعديل الهامش: نسبة عشرية 0..100، أو /skip للوراثة (NULL)."""
    from decimal import Decimal, InvalidOperation
    lang = get_user_language(user)
    try:
        if not permission_service.has_permission(user.role, "manage_products"):
            await message.answer(get_text("err_no_permission", lang))
            await state.clear()
            return
        data = await state.get_data()
        cat_id = data.get("category_id")
        raw = (message.text or "").strip()
        if raw.lower() in ("/skip", "skip"):
            margin = None
        else:
            try:
                margin = Decimal(raw)
            except InvalidOperation:
                await message.answer(get_text("adm_cat_margin_invalid", lang))
                return
            if margin < 0 or margin > 100:
                await message.answer(get_text("adm_cat_margin_invalid", lang))
                return
        success, msg = await admin_product_service.update_category_margin(
            cat_id, admin_id=user.telegram_id, margin_percent=margin)
        if success:
            await message.answer(get_text("adm_cat_margin_updated", lang))
        else:
            # [5.20/P-75] رسالة الخدمة الخام عبر مفتاح ترجمة.
            await message.answer(get_text("adm_op_failed_reason", lang, reason=msg))
        await state.clear()
    except Exception as e:
        logger.error(f"Error in process_edit_category_margin: {e}")
        await message.answer(get_text("adm_error_label", lang))
        await state.clear()
