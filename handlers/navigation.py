"""
معالجات التنقل الرئيسية - Navigation Handlers
يستخدم InlineKeyboard فقط لتجنب ازدواجية الأزرار.

[NAV-CAT v3.0 / P0-0.11 — عقد التسجيل/الظل]: حذف معالجات النص الخمسة
المكررة (المتجر/المحفظة/طلباتي/الدعم/لوحة التحكم) التي كانت مسجَّلة هنا
قبل راوتر المستخدم في main.py (310 مقابل 326) فتُظلِّل نظائرها في
modules/users/handlers/user.py — المعالجات الأخيرة (بتصفيح الميزات
وفحص SMS/SMM) صارت المصدر الوحيد وكلها تقبل state وتنظف FSM قبل
العرض. البقاء هنا: «القائمة الرئيسية» (لا نظير لها في user.py) وكل
معالجات الكولباك + render_my_orders_screen المشترك.
"""
import logging
from html import escape
from aiogram import Router, F
from aiogram.types import Message, CallbackQuery
from aiogram.fsm.context import FSMContext
from database.models import User
from utils.keyboards import get_inline_main_menu, get_back_button, get_my_account_keyboard, get_cart_count
from utils.translations import get_text, get_user_language
from utils.callback_factories import MainMenuCallback
from utils.state_hygiene import _clear_journey_state
from services.referral_service import referral_service

router = Router()
logger = logging.getLogger(__name__)


@router.message(F.text.in_(["🏠 القائمة الرئيسية", "🏠 Main Menu"]))
async def main_menu_command(message: Message, state: FSMContext, user: User):
    """العودة للقائمة الرئيسية من زر الكيبورد"""
    try:
        # [NAV-CAT v3.0 / R12] مسح بحفظ صريح (selected_provider_id محمي — P-37)
        # بدل state.clear() العمياء.
        await _clear_journey_state(state)
        lang = get_user_language(user)
        welcome_text = get_text("welcome_msg", lang, name=escape(user.first_name or ""))
        cart_count = await get_cart_count(user.telegram_id)
        await message.answer(
            welcome_text,
            reply_markup=get_inline_main_menu(user.role, lang, cart_count=cart_count),
            parse_mode="HTML"
        )
    except Exception as e:
        logger.error(f"خطأ في main_menu_command: {e}")


@router.callback_query(MainMenuCallback.filter(F.action == "back_to_main"))
async def back_to_main_callback(callback: CallbackQuery, state: FSMContext, user: User):
    try:
        # [NAV-CAT v3.0 / R12] مسح بحفظ صريح بدل state.clear() العمياء —
        # زر [🏠 الرئيسية] وجهة كل شاشات العمق (R3).
        await _clear_journey_state(state)
        lang = get_user_language(user)
        cart_count = await get_cart_count(user.telegram_id)
        try:
            await callback.message.edit_text(
                get_text("welcome_msg", lang, name=escape(user.first_name or "")),
                reply_markup=get_inline_main_menu(user.role, lang, cart_count=cart_count),
                parse_mode="HTML"
            )
        except Exception as edit_err:
            if "message is not modified" not in str(edit_err).lower():
                raise
        await callback.answer()
    except Exception as e:
        logger.error(f"خطأ في back_to_main_callback: {e}")
        await callback.answer(get_text("err_back_to_main", get_user_language(user)))


@router.callback_query(MainMenuCallback.filter(F.action == "store"))
async def store_router_callback(callback: CallbackQuery, user: User):
    try:
        from modules.products.handlers.products import show_categories
        await show_categories(callback, user)
    except Exception as e:
        logger.error(f"خطأ في store_router_callback: {e}")
        await callback.answer(get_text("err_generic_short", get_user_language(user)))


@router.callback_query(MainMenuCallback.filter(F.action == "my_account"))
async def my_account_callback(callback: CallbackQuery, user: User):
    try:
        lang = get_user_language(user)
        from decimal import Decimal as _Decimal
        # [P3-V2 / F8] عرض مالي Decimal (الخط الأحمر 5).
        balance_usd = _Decimal(user.balance) / _Decimal(100)

        try:
            from services.order_service import order_service
            orders_count = await order_service.get_user_orders_count(user.telegram_id)
        except Exception:
            orders_count = "—"

        text = get_text(
            "my_account_summary", lang,
            # [PHASE_10.P3v2 / S3 — عائد فحص AD-10/first_name] الاسم من
            # بيانات تيليجرام للمستخدم (مصدر خارجي) والقالب يُرسل بـ
            # parse_mode=HTML — بلا تهريب يكسر "<" في الاسم الشاشة كلها.
            name=escape(user.first_name or user.username or "—"),
            user_id=user.telegram_id,
            balance=f"{balance_usd:,.2f}",
            orders_count=orders_count
        )

        try:
            await callback.message.edit_text(
                text,
                reply_markup=get_my_account_keyboard(lang),
                parse_mode="HTML"
            )
        except Exception as edit_err:
            if "message is not modified" not in str(edit_err).lower():
                raise
        await callback.answer()
    except Exception as e:
        logger.error(f"خطأ في my_account_callback: {e}")
        await callback.answer(get_text("err_generic_short", get_user_language(user)))


async def render_my_orders_screen(user: User, lang: str, page: int = 0):
    """[PHASE_10.P3 / F3-أ — F-06] شاشة «طلباتي» الموحدة — التنفيذ الوحيد
    الذي تستهلكه كلا نقطتي الدخول (كولباك navigation وزر النص user.py —
    كانا تنفيذين متضاربين: أحدهما بلا حالة أصلاً والآخر بخريطة ناقصة
    تعرض نص enum خام لطلبات المزود).

    تعيد (text, keyboard) أو None إن لم تكن هناك طلبات.
    """
    from services.order_query_service import (
        USER_ORDERS_PAGE_SIZE, order_query_service)
    from utils.keyboards import get_user_orders_keyboard

    page = max(0, int(page))
    orders, total = await order_query_service.get_user_orders_page(
        user.telegram_id, page)
    if not orders:
        return None
    pages = max(1, (total + USER_ORDERS_PAGE_SIZE - 1) // USER_ORDERS_PAGE_SIZE)
    page = min(page, pages - 1)
    text = get_text(
        "my_orders_page_title", lang,
        page=page + 1, pages=pages, total=total)
    text += order_query_service.render_user_orders_text(orders, lang)
    keyboard = get_user_orders_keyboard(orders, lang, page, pages)
    return text, keyboard


@router.callback_query(MainMenuCallback.filter(F.action == "my_orders"))
async def my_orders_callback(callback: CallbackQuery, user: User):
    try:
        lang = get_user_language(user)
        screen = await render_my_orders_screen(user, lang, 0)
        if screen is None:
            return await callback.answer(
                get_text("my_orders_empty", lang), show_alert=True)
        text, keyboard = screen
        try:
            await callback.message.edit_text(
                text, reply_markup=keyboard, parse_mode="HTML")
        except Exception as edit_err:
            if "message is not modified" not in str(edit_err).lower():
                raise
        await callback.answer()
    except Exception as e:
        logger.error(f"خطأ في my_orders_callback: {e}")
        await callback.answer(get_text("err_generic_short", get_user_language(user)))


@router.callback_query(F.data.startswith("myord:"))
async def my_orders_page_callback(callback: CallbackQuery, user: User):
    """[PHASE_10.P3 / F3-أ] ترقيم صفحات «طلباتي» (سابق/تالي)."""
    try:
        lang = get_user_language(user)
        try:
            page = max(0, int(callback.data.split(":")[1]))
        except (ValueError, IndexError):
            page = 0
        screen = await render_my_orders_screen(user, lang, page)
        if screen is None:
            return await callback.answer(
                get_text("my_orders_empty", lang), show_alert=True)
        text, keyboard = screen
        try:
            await callback.message.edit_text(
                text, reply_markup=keyboard, parse_mode="HTML")
        except Exception as edit_err:
            if "message is not modified" not in str(edit_err).lower():
                raise
        await callback.answer()
    except Exception as e:
        logger.error(f"خطأ في my_orders_page_callback: {e}")
        await callback.answer(get_text("err_generic_short", get_user_language(user)))


@router.callback_query(F.data.startswith("my_order:"))
async def my_order_detail_callback(callback: CallbackQuery, user: User):
    """[PHASE_10.P3 / F3-ب — F-06] شاشة تفاصيل طلب الزبون — أول وجود لها
    في المستودع: الباقة + اللعبة + المدفوع + الحالة + بيانات الرحلة
    (معرف/سيرفر/لقب موثّق) + بيانات التسليم وأكواده عند الاكتمال.

    الصلاحية: الطلب يعود لمالك الحساب فقط — طلب غيره يُرفض عرضه.
    """
    try:
        from services.order_query_service import order_query_service
        from utils.keyboards import get_user_order_detail_keyboard

        lang = get_user_language(user)
        parts = callback.data.split(":")
        try:
            order_id = int(parts[1])
            page = max(0, int(parts[2])) if len(parts) > 2 else 0
        except (ValueError, IndexError):
            order_id, page = 0, 0

        if not order_id:
            return await callback.answer(
                get_text("my_order_not_found", lang), show_alert=True)
        order = await order_query_service.get_order_by_id(order_id)
        if order is None:
            return await callback.answer(
                get_text("my_order_not_found", lang), show_alert=True)
        # ملكية الحساب حصراً — لا استثناء حتى للأدمن (لوحة الأدمن مسارها المستقل).
        if order.user_id != user.telegram_id:
            logger.warning(
                "[F3] محاولة وصول لطلب غير مملوك: user=%s order=%s",
                user.telegram_id, order_id)
            return await callback.answer(
                get_text("my_order_access_denied", lang), show_alert=True)

        text = order_query_service.render_user_order_detail(order, lang)
        try:
            await callback.message.edit_text(
                text,
                reply_markup=get_user_order_detail_keyboard(lang, page),
                parse_mode="HTML")
        except Exception as edit_err:
            if "message is not modified" not in str(edit_err).lower():
                raise
        await callback.answer()
    except Exception as e:
        logger.error(f"خطأ في my_order_detail_callback: {e}")
        await callback.answer(get_text("err_generic_short", get_user_language(user)))


# [HIGH-1 FIX] handler "cart" محذوف من هنا — موجود في handlers/cart.py
# cart.router مسجل في main.py بعد navigation.router فيلتقط "cart" مباشرة

@router.callback_query(MainMenuCallback.filter(F.action == "support"))
async def support_callback(callback: CallbackQuery, user: User):
    try:
        from services.settings_service import settings_service
        lang = get_user_language(user)
        support_contact = await settings_service.get_support_contact()
        # تهريب support_contact قبل الإدراج في HTML (نفس الإصلاح في support_reply_handler)
        from html import escape as _html_escape
        text = get_text("support_message", lang).format(contact=_html_escape(str(support_contact or "")))
        await callback.message.edit_text(
            text,
            reply_markup=get_back_button(MainMenuCallback(action="back_to_main"), lang),
            parse_mode="HTML"
        )
        await callback.answer()
    except Exception as e:
        logger.error(f"خطأ في support_callback: {e}")
        await callback.answer(get_text("err_generic_short", get_user_language(user)))

@router.callback_query(MainMenuCallback.filter(F.action == "my_referrals"))
async def my_referrals_callback(callback: CallbackQuery, user: User):
    try:
        lang = get_user_language(user)
        bot_info = await callback.bot.get_me()
        referral_link = f"https://t.me/{bot_info.username}?start=ref_{user.telegram_id}"

        referred_users = await referral_service.get_user_referrals(user.telegram_id)
        total_commissions = sum(c.amount for c in await referral_service.get_user_commissions(user.telegram_id))

        text = get_text("referral_info", lang).format(
            referral_link=escape(referral_link),
            referred_count=len(referred_users),
            total_commissions=f"{total_commissions / 100:.2f}$"
        )

        await callback.message.edit_text(
            text,
            reply_markup=get_back_button(MainMenuCallback(action="back_to_main"), lang),
            parse_mode="HTML"
        )
        await callback.answer()
    except Exception as e:
        logger.error(f"خطأ في my_referrals_callback: {e}")
        await callback.answer(get_text("err_referrals_fetch", get_user_language(user)))
