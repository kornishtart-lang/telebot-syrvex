import logging
from html import escape
from aiogram import Router, F
from aiogram.types import Message, CallbackQuery, InlineKeyboardButton
from aiogram.fsm.context import FSMContext
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy.future import select
from sqlalchemy import func

from database.manager import db_manager
from database.models import User, InventoryItem
from database.constants import InventoryStatus
from services.permission_service import permission_service
from services.catalog_service import catalog_service as admin_product_service
from utils.callback_factories import InventoryCallback, ProductCallback
from utils.translations import get_text, get_user_language
# استخدام InventoryAddState المستقل بدل ProductAddState.waiting_for_inventory_items
from modules.admin.handlers.admin_states import InventoryAddState

router = Router()
logger = logging.getLogger(__name__)

@router.callback_query(InventoryCallback.filter(F.action == "manage"))
async def admin_inventory_manage(callback: CallbackQuery, callback_data: InventoryCallback, user: User):
    lang = get_user_language(user)
    try:
        if not permission_service.has_permission(user.role, "manage_products"):
            return await callback.answer(get_text("err_no_permission", lang), show_alert=True)
            
        product_id = callback_data.product_id
        product = await admin_product_service.get_product_details(product_id)
        
        if not product:
            return await callback.answer(get_text("adm_product_not_found", lang))
            
        # جلب إحصائيات المخزون
        async with db_manager.get_session() as session:
            stmt = select(
                InventoryItem.status, 
                func.count(InventoryItem.id)
            ).where(InventoryItem.product_id == product_id).group_by(InventoryItem.status)
            results = await session.execute(stmt)
            stats = {status: count for status, count in results.all()}
            
        available = stats.get(InventoryStatus.AVAILABLE, 0)
        sold = stats.get(InventoryStatus.SOLD, 0)
        
        text = (
            get_text("adm_inventory_title", lang) + f": {escape(product.name)}\n\n" +
            f"{get_text('adm_inventory_available', lang)}: <code>{available}</code>\n" +
            f"{get_text('adm_inventory_sold', lang)}: <code>{sold}</code>\n" +
            f"{get_text('adm_inventory_total', lang)}: <code>{available + sold}</code>\n\n" +
            get_text("adm_inventory_choose_action", lang)
        )
        
        builder = InlineKeyboardBuilder()
        builder.row(InlineKeyboardButton(text=get_text("adm_inventory_add_btn", lang), callback_data=InventoryCallback(action="add", product_id=product_id).pack()))
        builder.row(InlineKeyboardButton(text=get_text("adm_inventory_clear_btn", lang), callback_data=InventoryCallback(action="clear", product_id=product_id).pack()))
        builder.row(InlineKeyboardButton(text=get_text("btn_back", lang), callback_data=ProductCallback(action="edit", product_id=product_id, category_id=product.category_id).pack()))
        
        await callback.message.edit_text(text, reply_markup=builder.as_markup(), parse_mode="HTML")
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in admin_inventory_manage: {e}")
        await callback.answer(get_text("err_internal_error", lang))

@router.callback_query(InventoryCallback.filter(F.action == "add"))
async def admin_inventory_add_start(callback: CallbackQuery, callback_data: InventoryCallback, state: FSMContext, user: User):
    lang = get_user_language(user)
    try:
        if not permission_service.has_permission(user.role, "manage_products"):
            return await callback.answer(get_text("err_no_permission", lang), show_alert=True)

        await state.update_data(product_id=callback_data.product_id)
        # استخدام InventoryAddState المستقل بدل ProductAddState
        # — يمنع cross-talk بين تدفق إضافة المنتج الجديد وتدفق إضافة عناصر لمخزون موجود.
        await state.set_state(InventoryAddState.waiting_for_items)

        await callback.message.answer(
            get_text("adm_inventory_add_prompt", lang),
            parse_mode="HTML"
        )
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in admin_inventory_add_start: {e}")
        await callback.answer(get_text("err_internal_error", lang))

@router.callback_query(InventoryCallback.filter(F.action == "clear"))
async def admin_inventory_clear(callback: CallbackQuery, callback_data: InventoryCallback, user: User):
    """[P3-V2 / AD-5] شاشة تأكيد تعرض عدد العناصر التي ستُحذف قبل المسح —
    كان المسح ينفذ من الضغطة الأولى (AD-07: مسح المخزون بالكامل بلا تأكيد)."""
    lang = get_user_language(user)
    try:
        if not permission_service.has_permission(user.role, "manage_products"):
            return await callback.answer(get_text("err_no_permission", lang), show_alert=True)

        product_id = callback_data.product_id
        count = await admin_product_service.count_available_inventory(product_id)

        builder = InlineKeyboardBuilder()
        builder.row(InlineKeyboardButton(
            text=get_text("adm_inventory_clear_confirm_btn", lang),
            callback_data=f"inv_clear_conf_{product_id}"))
        builder.row(InlineKeyboardButton(
            text=get_text("adm_cancel_btn", lang),
            callback_data=InventoryCallback(
                action="manage", product_id=product_id).pack()))
        await callback.message.edit_text(
            get_text("adm_inventory_clear_confirm_title", lang, count=count),
            reply_markup=builder.as_markup(), parse_mode="HTML")
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in admin_inventory_clear: {e}")
        await callback.answer(get_text("err_internal_error", lang))


@router.callback_query(F.data.startswith("inv_clear_conf_"))
async def admin_inventory_clear_execute(callback: CallbackQuery, user: User):
    """[P3-V2 / AD-5] تنفيذ مسح المخزون بعد التأكيد."""
    lang = get_user_language(user)
    try:
        if not permission_service.has_permission(user.role, "manage_products"):
            return await callback.answer(get_text("err_no_permission", lang), show_alert=True)
        try:
            product_id = int(callback.data.removeprefix("inv_clear_conf_"))
        except ValueError:
            return await callback.answer(
                get_text("err_generic_short", lang), show_alert=True)

        success, deleted_count = await admin_product_service.clear_inventory(
            product_id, user.telegram_id)

        if success:
            await callback.answer(
                get_text("adm_inventory_clear_success", lang, count=deleted_count),
                show_alert=True)
        else:
            await callback.answer(
                get_text("adm_inventory_clear_failed", lang), show_alert=True)
        from utils.callback_factories import InventoryCallback
        await admin_inventory_manage(
            callback, InventoryCallback(action="manage", product_id=product_id),
            user)
    except Exception as e:
        logger.error(f"Error in admin_inventory_clear_execute: {e}")
        await callback.answer(get_text("err_internal_error", lang))


# معالج رسائل مستقل لـ InventoryAddState.waiting_for_items.
# الكود القديم كان يُسجِّل @router.message(ProductAddState.waiting_for_inventory_items)
# في admin_products_fsm.py فقط — وعندما غيّرنا state في admin_inventory_add_start إلى
# InventoryAddState، ما كان هناك handler. هذا المعالج يغطي تدفق "إضافة عناصر لمخزون
# منتج موجود" (من لوحة Inventory). نفس منطق admin_product_add_inventory_items لكن
# على state مستقل.
@router.message(InventoryAddState.waiting_for_items)
async def admin_inventory_add_items(message: Message, state: FSMContext, user: User):
    try:
        lang = get_user_language(user)
        # [P3-V2 / AD-7 / AD-09-1] فحص الصلاحية داخل معالج FSM — كان غائباً
        # (تخفيض رتبة أدمن منتصف التدفق كان يتركه يضيف عناصر مخزون).
        if not permission_service.has_permission(user.role, "manage_products"):
            await message.answer(get_text("err_no_permission", lang))
            await state.clear()
            return
        # [P3-V2 / AD-7 / AD-09-4] رسالة غير نصية (ملصق/صورة) لا تقتل
        # الخطوة: message.text كان None ← AttributeError.
        if not message.text:
            await message.answer(get_text("adm_send_text_only", lang))
            return
        data = await state.get_data()
        product_id = data.get("product_id")
        items_text = message.text.strip()

        lang = get_user_language(user)
        if not items_text:
            await message.answer(get_text("adm_prod_add_inv_items_prompt", lang))
            return

        items = [item.strip() for item in items_text.split('\n---\n') if item.strip()]

        count = await admin_product_service.add_inventory_items(
            product_id=product_id,
            items_data=items,
            admin_id=user.telegram_id
        )

        await message.answer(get_text("adm_prod_add_inv_items_success", lang, count=count))
        await state.clear()
    except Exception as e:
        logger.error(f"Error in admin_inventory_add_items: {e}")
        await message.answer(get_text("adm_prod_add_inv_items_failed", get_user_language(user)))
        await state.clear()
