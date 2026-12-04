# admin_products_fsm.py — معالجات إضافة وتعديل المنتجات (FSM)
# المرحلة 5 من خطة إعادة الهيكلة الجراحية
# منقول من: admin_fsm.py
#   ProductAddState flows: admin_product_add_start → ... → admin_product_add_inventory_items
#   ProductEditState + ProductFieldEditState flows: edit_menu, toggle, delete, name/price/stock
#
# ⚠️ الخطوط الحمراء:
#   - لا يحتوي هذا الملف على أي منطق مالي
#   - _parse_money_to_cents + _validate_positive_decimal → utils/money.py (TECH-01)

import logging
from aiogram import Router, F
from aiogram.types import CallbackQuery, Message, InlineKeyboardButton
from aiogram.fsm.context import FSMContext
from aiogram.utils.keyboard import InlineKeyboardBuilder

from database.models import User
from services.permission_service import permission_service
from services.catalog_service import catalog_service as admin_product_service
from utils.translations import get_text, get_user_language
from utils.callback_factories import AdminMenuCallback, CategoryCallback, ProductCallback
from utils.keyboards import append_nav_footer
from utils.money import parse_money_to_cents as _parse_money_to_cents
from .admin_states import ProductAddState, ProductFieldEditState

router = Router()
logger = logging.getLogger(__name__)


def _admin_prompt_keyboard(lang: str, back_callback=None):
    """[NAV-CAT v3.0 / المرحلة 5 — 5.6/P-32] لوحة مطالبة FSM الإدارية:
    صف [❌ إلغاء] من التذييل الموحّد (get_nav_footer) + رجوع اختياري —
    تعميم نمط _cancel_keyboard القائم في admin_providers."""
    builder = InlineKeyboardBuilder()
    append_nav_footer(builder, lang, include_cancel=True,
                      back_callback=back_callback, include_home=False,
                      cancel_action="admin_action")
    return builder.as_markup()


# ─── إضافة منتج جديد ──────────────────────────────────────────────────────────
@router.callback_query(CategoryCallback.filter(F.action == "add_prod"))
async def admin_product_add_start(callback: CallbackQuery, callback_data: CategoryCallback, state: FSMContext, user: User):
    try:
        if not permission_service.has_permission(user.role, "manage_products"):
            return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)

        await state.update_data(category_id=callback_data.category_id)
        await state.set_state(ProductAddState.waiting_for_name)
        # [5.6] إلغاء inline عبر التذييل الموحّد.
        await callback.message.answer(
            get_text("adm_prod_add_title", get_user_language(user)),
            reply_markup=_admin_prompt_keyboard(
                get_user_language(user),
                back_callback=CategoryCallback(
                    action="list_prods",
                    category_id=callback_data.category_id)),
            parse_mode="HTML")
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in admin_product_add_start: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


@router.message(ProductAddState.waiting_for_name)
async def admin_product_add_name(message: Message, state: FSMContext, user: User):
    # [FINAL-FIX MOD-005] فحص صلاحية in-handler — لا يمكن الاعتماد فقط على فحص
    # نقطة الدخول لأن مستخدماً قد يدخل FSM state عبر Redis persistence ثم يُرسل
    # رسالة بعد إسقاط صلاحياته. بدون هذا الفحص يكتمل الإنشاء بدون صلاحية.
    if not permission_service.has_permission(user.role, "manage_products"):
        await state.clear()
        return await message.answer(get_text("err_no_permission", get_user_language(user)))
    await state.update_data(product_name=message.text.strip())
    await state.set_state(ProductAddState.waiting_for_description)
    await message.answer(
        get_text("adm_prod_add_desc_prompt", get_user_language(user)),
        reply_markup=_admin_prompt_keyboard(get_user_language(user)))


@router.message(ProductAddState.waiting_for_description)
async def admin_product_add_desc(message: Message, state: FSMContext, user: User):
    # [FINAL-FIX MOD-005] فحص صلاحية in-handler.
    if not permission_service.has_permission(user.role, "manage_products"):
        await state.clear()
        return await message.answer(get_text("err_no_permission", get_user_language(user)))
    await state.update_data(product_description=message.text.strip())
    await state.set_state(ProductAddState.waiting_for_price)
    await message.answer(
        get_text("adm_prod_add_price_prompt", get_user_language(user)),
        reply_markup=_admin_prompt_keyboard(get_user_language(user)))


@router.message(ProductAddState.waiting_for_price)
async def admin_product_add_price(message: Message, state: FSMContext, user: User):
    # [FINAL-FIX MOD-005] فحص صلاحية in-handler.
    if not permission_service.has_permission(user.role, "manage_products"):
        await state.clear()
        return await message.answer(get_text("err_no_permission", get_user_language(user)))
    try:
        price_cents = _parse_money_to_cents(message.text)
        # [P3-V2 / AD-8 / AD-08] مسار الإضافة يوافق مسار التعديل: سعر 0$
        # كان مقبولاً هنا ومرفوضاً هناك (خسارة هامش بخطأ مطبعي).
        if price_cents <= 0:
            return await message.answer(
                get_text("adm_prod_add_price_positive",
                         get_user_language(user)))
        await state.update_data(price_usd=price_cents)

        # التفرع الجديد: سؤال عن نوع المخزون
        lang = get_user_language(user)
        await state.set_state(ProductAddState.waiting_for_inventory_type)
        builder = InlineKeyboardBuilder()
        builder.row(
            InlineKeyboardButton(text=get_text("adm_prod_inv_type_auto", lang), callback_data="inv_type_auto"),
            InlineKeyboardButton(text=get_text("adm_prod_inv_type_manual", lang), callback_data="inv_type_manual")
        )
        await message.answer(get_text("adm_prod_inv_type_title", lang), reply_markup=builder.as_markup(), parse_mode="HTML")
    except ValueError:
        await message.answer(get_text("adm_prod_add_price_invalid", get_user_language(user)))


@router.callback_query(F.data.in_(["inv_type_auto", "inv_type_manual"]), ProductAddState.waiting_for_inventory_type)
async def admin_product_add_inventory_type(callback: CallbackQuery, state: FSMContext, user: User):
    # [FINAL-FIX MOD-005] فحص صلاحية in-handler.
    if not permission_service.has_permission(user.role, "manage_products"):
        await state.clear()
        return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
    try:
        lang = get_user_language(user)
        is_auto = callback.data == "inv_type_auto"
        await state.update_data(has_auto_inventory=is_auto)

        if is_auto:
            # مسار التلقائي: تخطي الكمية ومعرف اللاعب، الانتقال لإنشاء المنتج ثم إضافة العناصر
            data = await state.get_data()
            product = await admin_product_service.create_product(
                category_id=data["category_id"],
                name=data["product_name"],
                description=data.get("product_description", ""),
                price_usd=data["price_usd"],
                stock_quantity=0,  # سيبدأ بصفر ويحدث تلقائياً
                has_auto_inventory=True,
                requires_player_id=False,
                product_type="digital",
                admin_id=user.telegram_id
            )

            if product:
                await state.update_data(product_id=product.id)
                await state.set_state(ProductAddState.waiting_for_inventory_items)
                await callback.message.answer(
                    get_text("adm_prod_auto_created_success", lang, id=product.id),
                    parse_mode="HTML"
                )
            else:
                await callback.message.answer(get_text("adm_prod_create_failed", lang))
                await state.clear()
        else:
            # مسار اليدوي: طلب الكمية ثم سؤال معرف اللاعب
            await state.set_state(ProductAddState.waiting_for_stock)
            await callback.message.answer(
                get_text("adm_prod_manual_stock_prompt", lang),
                reply_markup=_admin_prompt_keyboard(lang))

        await callback.answer()
    except Exception as e:
        logger.error(f"Error in admin_product_add_inventory_type: {e}")
        await callback.message.answer(get_text("err_internal_error", lang))
        await state.clear()


@router.message(ProductAddState.waiting_for_stock)
async def admin_product_add_stock(message: Message, state: FSMContext, user: User):
    # [FINAL-FIX MOD-005] فحص صلاحية in-handler.
    if not permission_service.has_permission(user.role, "manage_products"):
        await state.clear()
        return await message.answer(get_text("err_no_permission", get_user_language(user)))
    try:
        lang = get_user_language(user)
        stock = int(message.text.strip())
        # [P3-V2 / AD-8 / AD-08] المخزون السالب (غير ‎-1 غير المحدود) كان
        # مقبولاً في الإضافة ومرفوضاً في التعديل — نفس قاعدة التعديل.
        if stock < -1:
            return await message.answer(
                get_text("adm_prod_add_stock_range", lang))
        await state.update_data(stock=stock)
        await state.set_state(ProductAddState.waiting_for_player_id_flag)

        builder = InlineKeyboardBuilder()
        builder.row(
            InlineKeyboardButton(text=get_text("adm_prod_pid_no", lang), callback_data="prod_pid_no"),
            InlineKeyboardButton(text=get_text("adm_prod_pid_yes", lang), callback_data="prod_pid_yes")
        )
        await message.answer(
            get_text("adm_prod_pid_settings_title", lang),
            reply_markup=builder.as_markup(),
            parse_mode="HTML"
        )
    except ValueError:
        await message.answer(get_text("adm_prod_stock_invalid", lang))


@router.callback_query(F.data.in_(["prod_pid_yes", "prod_pid_no"]), ProductAddState.waiting_for_player_id_flag)
async def admin_product_add_pid_finish(callback: CallbackQuery, state: FSMContext, user: User):
    # [FINAL-FIX MOD-005] فحص صلاحية in-handler.
    if not permission_service.has_permission(user.role, "manage_products"):
        await state.clear()
        return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
    try:
        lang = get_user_language(user)
        requires_pid = callback.data == "prod_pid_yes"
        data = await state.get_data()

        # إعادة جلب القسم والتحقق من is_active قبل إنشاء
        # المنتج. الفئة قد تكون عُطِّلت بين بدء الـ flow وهذه الخطوة (عدة خطوات FSM
        # تفصل بين admin_product_add_start وهنا). رفض الإنشاء إن لم تعد active.
        # ملاحظة: لا نمسح FSM state عند الرفض — يبقى للأدمن إعادة المحاولة بعد
        # إعادة تفعيل القسم أو اختيار قسم آخر (احترام قاعدة FSM in audit).
        from database.manager import db_manager
        from database.models import Category
        from sqlalchemy.future import select as _sel
        category_id = data.get("category_id")
        if category_id is None:
            await callback.message.answer(get_text("adm_prod_create_failed", lang))
            await state.clear()
            await callback.answer()
            return
        async with db_manager.get_session() as _chk_session:
            cat_obj = (
                await _chk_session.execute(_sel(Category).where(Category.id == category_id))
            ).scalar_one_or_none()
        if cat_obj is None or not getattr(cat_obj, "is_active", True):
            await callback.message.answer(
                get_text("adm_prod_category_inactive", lang)
            )
            await state.clear()
            await callback.answer()
            return

        product = await admin_product_service.create_product(
            category_id=data["category_id"],
            name=data["product_name"],
            description=data.get("product_description", ""),
            price_usd=data["price_usd"],
            stock_quantity=data["stock"],
            has_auto_inventory=False,
            requires_player_id=requires_pid,
            product_type="digital",
            admin_id=user.telegram_id
        )

        if product:
            await callback.message.answer(get_text("adm_prod_manual_success", lang, id=product.id))
        else:
            await callback.message.answer(get_text("adm_prod_create_failed", lang))

        await state.clear()
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in admin_product_add_pid_finish: {e}")
        await callback.message.answer(get_text("err_internal_error", lang))
        await state.clear()


@router.message(ProductAddState.waiting_for_inventory_items)
async def admin_product_add_inventory_items(message: Message, state: FSMContext, user: User):
    # [FINAL-FIX MOD-005] فحص صلاحية in-handler.
    if not permission_service.has_permission(user.role, "manage_products"):
        await state.clear()
        return await message.answer(get_text("err_no_permission", get_user_language(user)))
    try:
        data = await state.get_data()
        product_id = data.get("product_id")
        items_text = message.text.strip()

        lang = get_user_language(user)
        if not items_text:
            await message.answer(get_text("adm_prod_add_inv_items_prompt", lang),
                                 reply_markup=_admin_prompt_keyboard(lang))
            return

        items = [item.strip() for item in items_text.split('\n---\n') if item.strip()]

        count = await admin_product_service.add_inventory_items(
            product_id=product_id,
            items_data=items,
            admin_id=user.telegram_id
        )

        await message.answer(get_text("adm_prod_add_inv_items_success", lang, count=count))
        # [NAV-CAT v3.0 / المرحلة 5 — 5.17/P-73] رسالة الإتمام تعيد رسم شاشة
        # منتجات القسم (كانت بلا أزرار — الأدمن يعيد فتح الشاشة يدوياً).
        await _redraw_category_products_after_action(message, user, data)
        await state.clear()
    except Exception as e:
        logger.error(f"Error in admin_product_add_inventory_items: {e}")
        await message.answer(get_text("adm_prod_add_inv_items_failed", get_user_language(user)))
        await state.clear()


# ─── إدارة منتج موجود (تعديل/حذف/تفعيل) ──────────────────────────────────────

async def _redraw_category_products_after_action(src, user: User, data: dict):
    """[NAV-CAT v3.0 / المرحلة 5 — 5.17/P-73] إعادة رسم شاشة منتجات القسم
    بعد أفعال المنتج (حذف/إضافة عناصر مخزون) — رسالة جديدة بأزرار القائمة
    (كانت رسائل الإتمام بلا لوحات)."""
    try:
        from .admin import _render_admin_category_products

        class _Cb:
            """غلاف CallbackQuery-شكل لرسالة Message — edit_text يعمل
            مباشرة على رسالة الأدمن نفسها."""
            def __init__(self, message):
                self.message = message

            async def answer(self, *a, **kw):
                return None

        category_id = (data or {}).get("category_id") or 0
        if not category_id:
            return
        await _render_admin_category_products(
            _Cb(src), user, int(category_id), 0)
    except Exception as exc:
        logger.debug("[5.17] redraw category products skipped: %s", exc)


@router.callback_query(ProductCallback.filter(F.action == "edit"))
async def admin_product_edit_menu(callback: CallbackQuery, callback_data: ProductCallback, state: FSMContext, user: User):
    try:
        lang = get_user_language(user)
        await state.clear()  # FIX BUG-SEC-002: clear any leaked FSM state
        if not permission_service.has_permission(user.role, "manage_products"):
            return await callback.answer(get_text("err_no_permission", lang), show_alert=True)
        prod_id = callback_data.product_id
        cat_id = callback_data.category_id
        builder = InlineKeyboardBuilder()
        product = await admin_product_service.get_product_details(prod_id)
        # [P3-V2 / AD-2] شارة «مُدار بالمزود» فوق واجهة التحرير/الحذف —
        # الأدمن يعرف أن المزامنة تملك مصدر هذا المنتج (يغلق AD-03 جزء التحذير).
        title = get_text("adm_prod_edit_title", lang, id=prod_id)
        if product and getattr(product, "provider_code", None):
            title += "\n" + get_text("adm_managed_badge", lang)
        builder.row(InlineKeyboardButton(text=get_text("adm_prod_edit_name", lang), callback_data=f"pedit_name_{prod_id}"))
        builder.row(InlineKeyboardButton(text=get_text("adm_prod_edit_price", lang), callback_data=f"pedit_price_{prod_id}"))

        if product and product.has_auto_inventory:
            from utils.callback_factories import InventoryCallback
            builder.row(InlineKeyboardButton(text=get_text("adm_prod_edit_auto_inv", lang), callback_data=InventoryCallback(action="manage", product_id=prod_id).pack()))
        else:
            builder.row(InlineKeyboardButton(text=get_text("adm_prod_edit_stock", lang), callback_data=f"pedit_stock_{prod_id}"))

        builder.row(InlineKeyboardButton(text=get_text("adm_prod_edit_toggle", lang), callback_data=f"pedit_toggle_{prod_id}"))
        builder.row(InlineKeyboardButton(text=get_text("adm_prod_edit_delete", lang), callback_data=f"pedit_delete_{prod_id}"))
        back_data = CategoryCallback(action="list_prods", category_id=cat_id).pack() if cat_id else AdminMenuCallback(action="categories").pack()
        builder.row(InlineKeyboardButton(text=get_text("btn_back", lang), callback_data=back_data))
        await callback.message.edit_text(
            title,
            reply_markup=builder.as_markup(), parse_mode="HTML"
        )
        await callback.answer()
    except Exception as e:
        logger.error(f"خطأ في admin_product_edit_menu: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


@router.callback_query(F.data.startswith("pedit_toggle_"))
async def admin_product_toggle(callback: CallbackQuery, state: FSMContext, user: User):
    try:
        lang = get_user_language(user)
        if not permission_service.has_permission(user.role, "manage_products"):
            return await callback.answer(get_text("adm_prod_toggle_denied", lang), show_alert=True)
        prod_id = int(callback.data.split("_")[-1])
        success, msg = await admin_product_service.toggle_product(prod_id, user.telegram_id)
        await callback.answer(f"{'✅' if success else '❌'} {msg}", show_alert=True)
        if success:
            # [P3-V2 / AD-7 / AD-09-8] القسم الحقيقي لا 0 — زر الرجوع في
            # الشاشة المعاد رسمها كان يقفز لمستوى الأقسام الرئيسية (ميت
            # عن قائمة منتجات القسم التي أتى منها الأدمن).
            product = await admin_product_service.get_product_details(prod_id)
            real_cat = int(getattr(product, "category_id", 0) or 0)
            await admin_product_edit_menu(callback, ProductCallback(action="edit", product_id=prod_id, category_id=real_cat), state, user)
    except Exception as e:
        logger.error(f"خطأ في admin_product_toggle: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


@router.callback_query(F.data.startswith("pedit_delete_"))
async def admin_product_delete_confirm(callback: CallbackQuery, user: User):
    """عرض تأكيد قبل حذف المنتج"""
    try:
        lang = get_user_language(user)
        if not permission_service.has_permission(user.role, "manage_products"):
            return await callback.answer(get_text("err_no_permission", lang), show_alert=True)
        prod_id = int(callback.data.split("_")[-1])
        # [NAV-CAT v3.0 / المرحلة 5 — 5.7/P-48] زر الإلغاء يمرر القسم الحقيقي
        # لا 0 — كان منطق السقوط عند admin_products_fsm.py:299 يقفز لجذور
        # الأقسام بدل قائمة منتجات القسم التي أتى منها الأدمن.
        product = await admin_product_service.get_product_details(prod_id)
        real_cat = int(getattr(product, "category_id", 0) or 0) if product else 0
        builder = InlineKeyboardBuilder()
        builder.row(InlineKeyboardButton(text=get_text("adm_prod_delete_confirm_btn", lang), callback_data=f"prod_del_confirmed_{prod_id}"))
        builder.row(InlineKeyboardButton(text=get_text("adm_cancel_btn", lang), callback_data=ProductCallback(action="edit", product_id=prod_id, category_id=real_cat).pack()))
        # [P3-V2 / AD-2] منتج مزود ← تحذير الحذف لا يلتصق (يستنسخه المزامنة).
        confirm_title = get_text("adm_prod_delete_confirm_title", lang, id=prod_id)
        if product and getattr(product, "provider_code", None):
            confirm_title += "\n\n" + get_text("adm_managed_delete_warning", lang)
        await callback.message.edit_text(
            confirm_title,
            reply_markup=builder.as_markup(),
            parse_mode="HTML"
        )
        await callback.answer()
    except Exception as e:
        logger.error(f"خطأ في admin_product_delete_confirm: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


@router.callback_query(F.data.startswith("prod_del_confirmed_"))
async def admin_product_delete_execute(callback: CallbackQuery, user: User):
    """تنفيذ الحذف بعد التأكيد"""
    try:
        lang = get_user_language(user)
        if not permission_service.has_permission(user.role, "manage_products"):
            return await callback.answer(get_text("adm_prod_delete_denied", lang), show_alert=True)
        prod_id = int(callback.data.split("_")[-1])
        # [5.17] القسم قبل الحذف — لإعادة رسم شاشته بعد الحسم.
        product = await admin_product_service.get_product_details(prod_id)
        cat_id = int(getattr(product, "category_id", 0) or 0) if product else 0
        success, msg = await admin_product_service.delete_product(prod_id, user.telegram_id)
        await callback.answer(f"{'✅' if success else '❌'} {msg}", show_alert=True)
        if success:
            # [NAV-CAT v3.0 / المرحلة 5 — 5.17/P-73] إعادة رسم شاشة منتجات
            # القسم بأزرارها (كانت رسالة نجاح نصية بلا أزرار — AD-09-8
            # عالج التفعيل فقط وبقي الحذف).
            try:
                from .admin import _render_admin_category_products
                if cat_id:
                    await _render_admin_category_products(
                        callback, user, cat_id, 0)
                else:
                    from .admin import _render_admin_products_page
                    await _render_admin_products_page(callback, user, 0)
            except Exception:
                try:
                    await callback.message.edit_text(f"✅ {msg}")
                except Exception:
                    await callback.message.answer(f"✅ {msg}")
    except Exception as e:
        logger.error(f"خطأ في admin_product_delete_execute: {e}")
        await callback.answer(get_text("adm_prod_delete_error", get_user_language(user)))


# ─── تعديل حقول المنتج (اسم/سعر/مخزون) ──────────────────────────────────────
@router.callback_query(F.data.startswith("pedit_name_"))
async def admin_product_edit_name_start(callback: CallbackQuery, state: FSMContext, user: User):
    # [FINAL-FIX MOD-005] فحص صلاحية in-handler.
    if not permission_service.has_permission(user.role, "manage_products"):
        await state.clear()
        return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
    try:
        lang = get_user_language(user)
        prod_id = int(callback.data.split("_")[-1])
        await state.update_data(product_id=prod_id)
        await state.set_state(ProductFieldEditState.waiting_for_name)
        # [5.6] إلغاء inline + رجوع لشاشة تحرير المنتج.
        await callback.message.answer(
            get_text("adm_prod_edit_name_prompt", lang),
            reply_markup=_admin_prompt_keyboard(
                lang, back_callback=ProductCallback(
                    action="edit", product_id=prod_id, category_id=0)))
        await callback.answer()
    except Exception as e:
        logger.error(f"خطأ في admin_product_edit_name_start: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


@router.message(ProductFieldEditState.waiting_for_name)
async def admin_product_edit_name_finish(message: Message, state: FSMContext, user: User):
    # [FINAL-FIX MOD-005] فحص صلاحية in-handler.
    if not permission_service.has_permission(user.role, "manage_products"):
        await state.clear()
        return await message.answer(get_text("err_no_permission", get_user_language(user)))
    try:
        lang = get_user_language(user)
        data = await state.get_data()
        success, msg = await admin_product_service.update_product(
            product_id=data["product_id"], name=message.text.strip(), admin_id=user.telegram_id
        )
        # [NAV-CAT v3.0 / المرحلة 5 — 5.20/P-75] رسائل الخدمة الخام عبر
        # مفاتيح ترجمة (ثنائية اللغة) لا لصق النص الخام.
        await message.answer(get_text(
            "adm_op_done" if success else "adm_op_failed_reason",
            lang, **({} if success else {"reason": msg})))
        await state.clear()
    except Exception as e:
        logger.error(f"خطأ في admin_product_edit_name_finish: {e}")
        await message.answer(get_text("adm_prod_edit_failed", lang))
        await state.clear()


@router.callback_query(F.data.startswith("pedit_price_"))
async def admin_product_edit_price_start(callback: CallbackQuery, state: FSMContext, user: User):
    # [FINAL-FIX MOD-005] فحص صلاحية in-handler.
    if not permission_service.has_permission(user.role, "manage_products"):
        await state.clear()
        return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
    try:
        lang = get_user_language(user)
        prod_id = int(callback.data.split("_")[-1])
        await state.update_data(product_id=prod_id)
        await state.set_state(ProductFieldEditState.waiting_for_price)
        # [5.6] إلغاء inline + رجوع لشاشة تحرير المنتج.
        await callback.message.answer(
            get_text("adm_prod_edit_price_prompt", lang),
            reply_markup=_admin_prompt_keyboard(
                lang, back_callback=ProductCallback(
                    action="edit", product_id=prod_id, category_id=0)))
        await callback.answer()
    except Exception as e:
        logger.error(f"خطأ في admin_product_edit_price_start: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)))


@router.message(ProductFieldEditState.waiting_for_price)
async def admin_product_edit_price_finish(message: Message, state: FSMContext, user: User):
    # [FINAL-FIX MOD-005] فحص صلاحية in-handler.
    if not permission_service.has_permission(user.role, "manage_products"):
        await state.clear()
        return await message.answer(get_text("err_no_permission", get_user_language(user)))
    try:
        lang = get_user_language(user)
        data = await state.get_data()
        try:
            price_cents = _parse_money_to_cents(message.text)
            if price_cents <= 0:
                raise ValueError
        except ValueError:
            await message.answer(get_text("adm_prod_edit_price_invalid", lang))
            return
        success, msg = await admin_product_service.update_product(
            product_id=data["product_id"], price_cents=price_cents, admin_id=user.telegram_id
        )
        # [5.20] رسائل الخدمة الخام عبر مفاتيح ترجمة.
        await message.answer(get_text(
            "adm_op_done" if success else "adm_op_failed_reason",
            lang, **({} if success else {"reason": msg})))
        await state.clear()
    except Exception as e:
        logger.error(f"خطأ في admin_product_edit_price_finish: {e}")
        await message.answer(get_text("adm_prod_edit_failed", lang))
        await state.clear()


@router.callback_query(F.data.startswith("pedit_stock_"))
async def admin_product_edit_stock_start(callback: CallbackQuery, state: FSMContext, user: User):
    # [FINAL-FIX MOD-005] فحص صلاحية in-handler.
    if not permission_service.has_permission(user.role, "manage_products"):
        await state.clear()
        return await callback.answer(get_text("err_no_permission", get_user_language(user)), show_alert=True)
    try:
        lang = get_user_language(user)
        prod_id = int(callback.data.split("_")[-1])
        await state.update_data(product_id=prod_id)
        await state.set_state(ProductFieldEditState.waiting_for_stock)
        # [5.6] إلغاء inline + رجوع لشاشة تحرير المنتج.
        await callback.message.answer(
            get_text("adm_prod_edit_stock_prompt", lang),
            reply_markup=_admin_prompt_keyboard(
                lang, back_callback=ProductCallback(
                    action="edit", product_id=prod_id, category_id=0)))
        await callback.answer()
    except Exception as e:
        logger.error(f"خطأ في admin_product_edit_stock_start: {e}")


@router.message(ProductFieldEditState.waiting_for_stock)
async def admin_product_edit_stock_finish(message: Message, state: FSMContext, user: User):
    # [FINAL-FIX MOD-005] فحص صلاحية in-handler.
    if not permission_service.has_permission(user.role, "manage_products"):
        await state.clear()
        return await message.answer(get_text("err_no_permission", get_user_language(user)))
    try:
        data = await state.get_data()
        lang = get_user_language(user)
        try:
            stock = int(message.text.strip())
        except ValueError:
            await message.answer(get_text("adm_prod_edit_stock_invalid", lang))
            return
        success, msg = await admin_product_service.update_product(
            product_id=data["product_id"], stock=stock, admin_id=user.telegram_id
        )
        # [5.20] رسائل الخدمة الخام عبر مفاتيح ترجمة.
        await message.answer(get_text(
            "adm_op_done" if success else "adm_op_failed_reason",
            lang, **({} if success else {"reason": msg})))
        await state.clear()
    except Exception as e:
        logger.error(f"خطأ في admin_product_edit_stock_finish: {e}")
        await message.answer(get_text("adm_prod_edit_failed", lang))
        await state.clear()
