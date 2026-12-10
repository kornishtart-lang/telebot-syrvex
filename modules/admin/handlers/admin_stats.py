from utils.callback_factories import AdminMenuCallback


from aiogram import Router, types, F
from services.analytics_service import analytics_service
from services.permission_service import permission_service
from utils.translations import get_text, get_user_language
from database.models import User
import logging
from html import escape

router = Router()
logger = logging.getLogger(__name__)


STATS_TEMPLATE_KEY = "adm_stats_template"

@router.callback_query(F.data == "adm_stats")
async def show_stats(callback: types.CallbackQuery, user: User, **kwargs):
    """عرض الإحصائيات الشاملة"""

    if not permission_service.has_permission(user.role, "view_stats"):
        return await callback.answer(get_text("adm_stats_denied", get_user_language(user)), show_alert=True)

    lang = get_user_language(user)
    
    try:


        stats = await analytics_service.get_dashboard_stats()
        if not stats:
            return await callback.answer(get_text("adm_stats_fetch_failed", lang), show_alert=True)
        
        financial_status = get_text('adm_stats_financial_healthy', lang) if stats.get('is_financial_healthy') else get_text('adm_stats_financial_gap', lang, amount=stats.get('reconciliation_diff'))
        
        text = get_text(STATS_TEMPLATE_KEY, lang,
            title=get_text("adm_stats_title", lang),
            total_users=stats.get('total_users', 0),
            new_users_today=stats.get('new_users_today', 0),
            blocked_users=stats.get('blocked_users', 0),
            total_orders=stats.get('total_orders', 0),
            orders_today=stats.get('orders_today', 0),
            completed_orders=stats.get('completed_orders', 0),
            success_rate=stats.get('success_rate', 0),
            total_revenue=stats.get('total_revenue', 0),
            revenue_today=stats.get('revenue_today', 0),
            avg_order_value=stats.get('avg_order_value', 0),
            total_balance=stats.get('total_balance', 0),
            financial_status=financial_status
        )
        
        builder = types.InlineKeyboardMarkup(inline_keyboard=[
            [types.InlineKeyboardButton(text=get_text("adm_stats_details_btn", lang), callback_data="adm_stats_details")],
            [types.InlineKeyboardButton(text=get_text("adm_refresh_btn", lang), callback_data="adm_stats")],
            [types.InlineKeyboardButton(text=get_text("btn_back", lang), callback_data=AdminMenuCallback(action="main").pack())]
        ])
        
        try:
            await callback.message.edit_text(text, reply_markup=builder, parse_mode="HTML")
        except Exception as e:
            if "message is not modified" in str(e):
                await callback.answer(get_text("adm_data_already_updated", lang))
                return
            raise e
            
        await callback.answer(get_text("adm_updated_done", lang))
        await analytics_service.log_view_stats(admin_id=callback.from_user.id)
        
    except Exception as e:
        logger.error(f"Error showing stats: {e}")
        await callback.answer(get_text("adm_stats_fetch_error", get_user_language(user)))

@router.callback_query(F.data == "adm_stats_details")
async def show_stats_details(callback: types.CallbackQuery, user: User, **kwargs):
    """عرض تفاصيل إضافية للإحصائيات"""

    if not permission_service.has_permission(user.role, "view_stats"):
        return await callback.answer(get_text("adm_stats_denied", get_user_language(user)), show_alert=True)

    lang = get_user_language(user)
    
    try:
        top_products = await analytics_service.get_top_products(limit=5)
        user_activity = await analytics_service.get_user_activity()
        
        text = get_text("adm_stats_details_title", lang) + "\n\n━━━━━━━━━━━━━━━━━━━━\n" + get_text("adm_top_products", lang) + "\n"
        if top_products:
            for i, product in enumerate(top_products, 1):
                name = escape(product.get('name', 'N/A'))
                count = product.get('order_count', 0)
                rev = product.get('total_revenue', 0)
                text += f"{i}. {name}: <code>{count}</code> {get_text('adm_orders_unit', lang)} ({rev:.2f}$)\n"
        else:
            text += get_text("adm_no_data", lang) + "\n"
        
        text += (
            "\n━━━━━━━━━━━━━━━━━━━━\n"
            + get_text("adm_user_activity_title", lang) + "\n"
            + f"• {get_text('adm_active_users_month', lang)}: <code>{user_activity.get('active_users_month', 0)}</code>\n"
            + f"• {get_text('adm_avg_orders_per_user', lang)}: <code>{user_activity.get('avg_orders_per_user', 0)}</code>\n"
        )
        
        builder = types.InlineKeyboardMarkup(inline_keyboard=[
            [types.InlineKeyboardButton(text=get_text("btn_back", lang), callback_data="adm_stats")]
        ])
        
        await callback.message.edit_text(text, reply_markup=builder, parse_mode="HTML")
        # [P3-V2 / AD-7 / AD-09-3] مسار النجاح كان لا يجيب الضغطة ← دوّار دائم.
        await callback.answer()
    except Exception as e:
        logger.error(f"Error showing stats details: {e}")
        await callback.answer(get_text("adm_stats_details_error", get_user_language(user)))