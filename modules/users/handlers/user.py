# ─── modules/users/handlers/user.py - v4.7 FIXED ─────────────────────────────
import asyncio
import logging
from html import escape
from typing import Optional
from aiogram import Bot
from aiogram import Router, types, F
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext

from database.models import User
from services.settings_service import settings_service
from services.permission_service import permission_service
from services.order_service import order_service
from services.catalog_service import catalog_service
from utils.keyboards import get_admin_main_menu, get_categories_keyboard
from utils.translations import get_text, get_user_language
from utils.state_hygiene import _clear_journey_state
from handlers.language import show_language_selection

router = Router()
logger = logging.getLogger(__name__)


@router.message(CommandStart())
async def cmd_start(
        message: types.Message,
        state: FSMContext,
        user: Optional[User] = None,
        is_new_user: bool = False,
        referrer_id: Optional[int] = None,
):
    """معالج أمر البداية /start"""
    user_id = message.from_user.id
    logger.info(f"استلام أمر /start من المستخدم: {user_id}")

    # fallback من نص الرسالة مباشرة
    if not referrer_id:
        text = message.text or ''
        if ' ' in text:
            param = text.split(' ', 1)[1].strip()
            if param.startswith('ref_'):
                try:
                    referrer_id = int(param.replace('ref_', ''))
                except ValueError:
                    pass

    try:
        await state.clear()

        if not user:
            from database.manager import db_manager
            result = await db_manager.get_or_create_user(
                user_id,
                username=message.from_user.username,
                first_name=message.from_user.first_name
            )
            if isinstance(result, tuple):
                user, is_new_user = result
            else:
                user = result
                is_new_user = False

        is_new = is_new_user
        if not is_new and referrer_id:
            await message.answer(get_text(
                "start_referral_inapplicable",
                get_user_language(user)))

        # معالجة مكافأة التسجيل في الخلفية لضمان سرعة الاستجابة
        if is_new and referrer_id:
            async def _process_bonus_bg(b: Bot, r_id: int, u_id: int):
                from services.referral_service import referral_service
                # [BUG-03-FIX] فصل توزيع المكافأة عن الإشعار — كل منهما في try/except مستقل
                # حتى لو فشل التوزيع، يصل الإشعار للمحيل على أي حال
                actual_bonus = 0
                try:
                    bonus_cents = await referral_service.distribute_signup_bonus(r_id, u_id, bot=b)
                    actual_bonus = bonus_cents if bonus_cents else 0
                    logger.info(f"✅ توزيع مكافأة التسجيل: المحيل {r_id}, الجديد {u_id}, المبلغ {actual_bonus}")
                except Exception as bonus_err:
                    logger.error(f"❌ خطأ في توزيع مكافأة التسجيل: {bonus_err}", exc_info=True)
                try:
                    await referral_service.notify_referrer_new_signup(
                        bot=b, referrer_id=r_id, referred_id=u_id, signup_bonus=actual_bonus
                    )
                except Exception as notify_err:
                    logger.error(f"❌ خطأ في إشعار المحيل عند تسجيل الجديد: {notify_err}", exc_info=True)

            asyncio.create_task(_process_bonus_bg(message.bot, referrer_id, user_id))

        # 4. [PHASE_10.P3v2 / F6-أ — F-14] اللغة المحفوظة ← القائمة الرئيسية
        # مباشرة (الترحيب + get_inline_main_menu — نفس مسار set_language)؛
        # شاشة اللغة للمستخدم الجديد أو غير المضبوط حصراً. زر اللغة في
        # القائمة يبقى للتغيير الدائم.
        saved_lang = (getattr(user, "language", None) or "").strip().lower()
        if saved_lang in ("ar", "en"):
            from utils.keyboards import get_inline_main_menu
            from html import escape as _esc
            from utils.translations import get_text as _gt
            welcome_text = _gt("welcome_msg", saved_lang,
                               name=_esc(user.first_name or ""))
            await message.answer(
                welcome_text,
                reply_markup=get_inline_main_menu(user.role, saved_lang),
                parse_mode="HTML")
        else:
            # نستخدم الاستدعاء المباشر للدالة بدلاً من محاكاة الكولباك التي كانت تسبب تعليقاً
            await show_language_selection(message, user)

        logger.info(f"تمت معالجة /start بنجاح للمستخدم: {user_id}")

    except Exception as e:
        logger.error(f"خطأ فادح في معالج cmd_start للمستخدم {user_id}: {e}", exc_info=True)
        await message.answer(get_text(
            "err_technical_retry", "ar"))


# ─── معالجات أزرار الكيبورد الرئيسية ─────────────────────────────────────────

@router.message(F.text.in_([get_text("btn_admin_panel", "ar"), get_text("btn_admin_panel", "en")]))
async def show_admin_panel_from_reply(message: types.Message, state: FSMContext, user: User):
    """عرض لوحة التحكم الإدارية من زر القائمة الرئيسية

    [NAV-CAT v3.0 / P0-0.11] المعالج صار المصدر الوحيد (حُذف نظيره في
    handlers/navigation.py الذي كان يُظلّله بتسجيله الأسبق) — يقبل
    ``state`` وينظف FSM قبل العرض (لا يُستهلك مدخل لاحق بانتظار عتيق).
    """
    try:
        if not permission_service.is_staff(user.role):
            return
        # [NAV-CAT v3.0 / R12] مسح بحفظ صريح قبل العرض.
        await _clear_journey_state(state)
        lang = get_user_language(user)
        keyboard = get_admin_main_menu(lang, user.role)
        await message.answer(get_text("adm_panel_title_short", lang), reply_markup=keyboard, parse_mode="HTML")
    except Exception as e:
        logger.error(f"خطأ في دالة show_admin_panel_from_reply: {e}", exc_info=True)
        await message.answer(get_text("adm_panel_open_failed", get_user_language(user)))


@router.message(F.text.in_([get_text("btn_balance", "ar"), get_text("btn_balance", "en")]))
async def show_wallet_from_reply(message: types.Message, state: FSMContext, user: User):
    """عرض المحفظة من زر القائمة الرئيسية"""
    try:
        # [NAV-CAT v3.0 / P0-0.11] مسح بحفظ صريح قبل العرض (R12).
        await _clear_journey_state(state)
        from modules.wallet.handlers.wallet import handle_wallet_main
        await handle_wallet_main(message, user)
    except Exception as e:
        logger.error(f"خطأ في دالة show_wallet_from_reply: {e}", exc_info=True)
        await message.answer(get_text("wallet_open_failed", get_user_language(user)))


@router.message(F.text.in_([get_text("btn_my_account", "ar"), get_text("btn_my_account", "en")]))
async def show_account(message: types.Message, state: FSMContext, user: User):
    """عرض تفاصيل حساب المستخدم"""
    try:
        # [NAV-CAT v3.0 / P0-0.11] مسح بحفظ صريح قبل العرض (R12).
        await _clear_journey_state(state)
        # v2.1/Phase 10.5: حُذفت `lang` (غير مستخدمة — النص أدناه عربي مثبَّت).
        # ترجمة نص الحساب = future work موثَّقة في تقرير المرحلة 10.5 المؤرشف
        # (يُستعاد من تاريخ git عند الوسم `pre-phase-a`).
        total_orders = await order_service.get_user_orders_count(user.telegram_id)  # [PERF-FIX] COUNT بدل جلب 1000 طلب

        # [PHASE_10.P3v2 / F8 — F-19] نفس مفتاح مسار الكولباك
        # (my_account_summary) — كان تنفيذين متضاربين بنص عربي صلب هنا؛
        # والعرض Decimal منزلتين (الخط الأحمر 5).
        from decimal import Decimal as _Decimal
        from utils.translations import get_text as _gt, \
            get_user_language as _gul2
        _lang = _gul2(user)
        text = _gt(
            "my_account_summary", _lang,
            name=escape(user.first_name or user.username or "—"),
            user_id=user.telegram_id,
            balance=f"{_Decimal(user.balance) / _Decimal(100):,.2f}",
            orders_count=total_orders)
        # [V3-N9 FIX 2026-12 / تقرير التدقيق 02 §5-N9] مسار الرسالة النصية
        # كان يرسل النص بلا reply_markup بينما مسار الكولباك
        # (navigation.py my_account_callback) حصل على لوحته في المرحلة 5 —
        # الآن المساران نفس الشاشة: لوحة get_my_account_keyboard نفسها.
        from utils.keyboards import get_my_account_keyboard as _gmak
        await message.answer(text, parse_mode="HTML",
                             reply_markup=_gmak(_lang))
    except Exception as e:
        logger.error(f"خطأ في دالة show_account: {e}", exc_info=True)


@router.message(F.text.in_([get_text("btn_my_orders", "ar"), get_text("btn_my_orders", "en")]))
async def show_my_orders(message: types.Message, state: FSMContext, user: User):
    """عرض قائمة طلبات المستخدم — [PHASE_10.P3 / F3-أ — F-05/F-06] التنفيذ
    الموحد نفسه الذي يخدم مسار الكولباك (كان هذا المسار نسخة ثانية بخريطة
    حالات ناقصة تعرض نص enum خام لطلبات المزود IN_PROGRESS، وبلا تفاصيل
    ولا ترقيم)."""
    try:
        # [NAV-CAT v3.0 / P0-0.11] مسح بحفظ صريح قبل العرض (R12) — نظيرُه
        # في navigation.py حُذف (كان يُظلّله) فصار هذا المعالج المصدر الوحيد.
        await _clear_journey_state(state)
        from handlers.navigation import render_my_orders_screen
        from utils.translations import get_user_language
        lang = get_user_language(user)
        screen = await render_my_orders_screen(user, lang, 0)
        if screen is None:
            await message.answer(get_text("my_orders_empty", lang))
            return
        text, keyboard = screen
        await message.answer(text, reply_markup=keyboard, parse_mode="HTML")
    except Exception as e:
        logger.error(f"خطأ في دالة show_my_orders: {e}", exc_info=True)


@router.message(F.text.in_([get_text("btn_store", "ar"), get_text("btn_store", "en")]))
async def show_store(message: types.Message, state: FSMContext, user: User):
    """فتح المتجر وعرض الأقسام المتاحة"""
    try:
        # [NAV-CAT v3.0 / P0-0.11] مسح بحفظ صريح قبل العرض (R12) — نظيرُه
        # في navigation.py حُذف (كان يُظلّله بلا تنظيف FSM وبلا فحص
        # تفعيل الأقسم) فصار هذا المعالج المصدر الوحيد للمسار النصي.
        await _clear_journey_state(state)
        lang = get_user_language(user)
        categories = await catalog_service.get_categories(only_active=True)
        # [PHASE_13 / عيب 3] نفس الشرط في مسار الأمر النصي «المتجر».
        from modules.sms.handlers.sms_user_validators import is_sms_section_enabled
        from modules.smm.handlers.smm_user_validators import is_smm_section_enabled
        sms_enabled = await is_sms_section_enabled()
        smm_enabled = await is_smm_section_enabled()
        keyboard = get_categories_keyboard(categories, lang,
                                            sms_enabled=sms_enabled,
                                            smm_enabled=smm_enabled)
        # [PHASE_10.P3v2 / F6-ج — F-21] نص الشاشة = نص القائمة لا نص الزر
        # (كان يصل الزبون «🛍 المتجر» — عنوان رسالة بلا معنى).
        if categories:
            await message.answer(
                get_text('categories_available', lang),
                reply_markup=keyboard, parse_mode="HTML")
        else:
            await message.answer(
                get_text('no_categories_available', lang),
                reply_markup=keyboard, parse_mode="HTML")
    except Exception as e:
        logger.error(f"خطأ في دالة show_store: {e}", exc_info=True)


@router.message(F.text.in_([get_text("btn_support", "ar"), get_text("btn_support", "en")]))
async def show_support(message: types.Message, state: FSMContext, user: User):
    """عرض معلومات الدعم الفني"""
    try:
        # [NAV-CAT v3.0 / P0-0.11] مسح بحفظ صريح قبل العرض (R12).
        await _clear_journey_state(state)
        lang = get_user_language(user)
        support_contact = await settings_service.get_support_contact()
        # تهريب support_contact قبل الإدراج في HTML
        from html import escape as _html_escape
        text = get_text("support_message", lang).format(contact=_html_escape(str(support_contact or "")))
        await message.answer(text, parse_mode="HTML")
    except Exception as e:
        logger.error(f"خطأ في دالة show_support: {e}", exc_info=True)


# [BLUEPRINT-FIX-3.1] handler التحقق من الاشتراك في القناة الإجبارية
@router.callback_query(F.data == "check_channel_subscription")
async def check_subscription_handler(callback: types.CallbackQuery, user: User, bot: Bot):
    """يتحقق من اشتراك المستخدم ويعيد توجيهه للقائمة الرئيسية عند النجاح"""
    try:
        from services.settings_service import settings_service as _ss
        # VULN-6.15: invalidate the cached membership result so we re-check
        # the Telegram API immediately (user may have just joined the channel).
        from middlewares.auth import (
            _invalidate_channel_membership_cache,
            _check_channel_membership_cached,
            _resolve_channel_join_url,
        )
        _invalidate_channel_membership_cache(user.telegram_id)

        required_channel_id = await _ss.get_required_channel_id()
        if not required_channel_id:
            await callback.answer("✅ لا توجد قناة إلزامية.", show_alert=True)
            return

        # VULN-6.15: use cached helper (will call Telegram API since we just
        # invalidated the cache, but the helper handles errors fail-closed).
        is_member = await _check_channel_membership_cached(bot, user.telegram_id, required_channel_id)
        if is_member:
            await callback.message.edit_text(
                "✅ تم التحقق! يمكنك الآن استخدام البوت."
            )
            from utils.keyboards import get_inline_main_menu, get_cart_count
            cc = await get_cart_count(user.telegram_id)
            await callback.message.answer(
                "القائمة الرئيسية:",
                reply_markup=get_inline_main_menu(user.role, user.language, cart_count=cc)
            )
        else:
            # [FORCE-JOIN-FIX] رابط صالح بدل https://t.me/-100… المكسور
            channel_link = await _resolve_channel_join_url(bot, required_channel_id)
            keyboard = types.InlineKeyboardMarkup(inline_keyboard=[
                [types.InlineKeyboardButton(text="📢 اشترك في القناة", url=channel_link)],
                [types.InlineKeyboardButton(
                    text="✅ تحقق من الاشتراك",
                    callback_data="check_channel_subscription"
                )]
            ])
            await callback.answer("⚠️ لم يتم تأكيد اشتراكك بعد.", show_alert=True)
            await callback.message.edit_text(
                f"⚠️ يجب عليك الاشتراك في القناة أولاً:\n{channel_link}",
                reply_markup=keyboard
            )
    except Exception as e:
        logger.error(f"خطأ في check_subscription_handler: {e}", exc_info=True)
        await callback.answer("❌ حدث خطأ أثناء التحقق.", show_alert=True)