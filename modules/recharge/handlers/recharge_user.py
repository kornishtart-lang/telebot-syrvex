"""modules/recharge/handlers/recharge_user.py — رحلة منتج شحن الرصيد الهاتفي
[PLAN_TSA v2.0 / PHASE_18 — 18-ط / R-1 / OD-14].

منتج متجر عادي من جدول products (نوع رقمي بلا جرد) يفتح رحلة FSM مصغرة
عند الشراء (اعتراض زر «اشترِ الآن» لمنتجات فئة phone_recharge حصراً —
SkipHandler لغيرها: الشراء القائم يعمل كما هو):

  rech_enter_phone (رقم سيريتيل 10 أرقام يبدأ 09) → rech_confirm (الرقم +
  المبلغ الذي **سيُخصم كاملاً** + سطر rech_amount_note) → تأكيد مزدوج →
  خصم wallet كامل (PURCHASE القائم عبر execute_purchase) → تنفيذ الشحن →
  فشل → استرداد فوري (نمط E4).

الفولفيل يتعرف على منتجات الفئة من الثابت ``PHONE_RECHARGE_CATEGORY``
(قرار مشغّل عند الإنشاء الأول — R-3): اسم الفئة يُطابَق تطبيعاً (أحرف
صغيرة وشرطات سفلية).
"""
from __future__ import annotations

import logging
import re

from aiogram import F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from services.catalog_service import catalog_service
from utils.callback_factories import ProductCallback
from utils.money import format_cents_as_usd
from utils.security import esc
from utils.translations import get_text

router = Router()
logger = logging.getLogger(__name__)

# [R-3] الفئة الثابتة لمنتجات شحن الرصيد (قرار مشغّل عند الإنشاء الأول)
PHONE_RECHARGE_CATEGORY = "phone_recharge"

_GSM_RE = re.compile(r"^09\d{8}$")


class RechState(StatesGroup):
    """رحلة FSM مصغرة لمنتج الشحن (18-ط — StatesGroup مستقل للموديول)."""
    waiting_for_phone = State()
    waiting_for_confirm = State()


def _lang_of(user) -> str:
    from config.settings import DEFAULT_LANGUAGE
    return user.language if user and user.language else DEFAULT_LANGUAGE


def _normalize(name: str) -> str:
    return re.sub(r"[\s\-]+", "_", str(name or "").strip().lower())


async def is_recharge_product(product) -> bool:
    """[R-3] الفولفيل لا يعمل إلا لمنتجات فئة phone_recharge — بلا هارد كود
    للمنتجات: الفئة تُنشأ من لوحة المنتجات القائمة ويُطابَق اسمها بالثابت."""
    if product is None:
        return False
    category = getattr(product, "category", None)
    if category is not None and _normalize(
            getattr(category, "name", "")) == PHONE_RECHARGE_CATEGORY:
        return True
    # المنتج بلا علاقة محمَّلة — مطابقة عبر الفئة بالمعرف
    cat_id = getattr(product, "category_id", None)
    if not cat_id:
        return False
    try:
        category = await catalog_service.get_category_details(cat_id)
        return category is not None and _normalize(
            getattr(category, "name", "")) == PHONE_RECHARGE_CATEGORY
    except Exception:
        return False


@router.callback_query(ProductCallback.filter(F.action == "buy_now"))
async def recharge_buy_now_intercept(callback: CallbackQuery,
                                     callback_data: ProductCallback,
                                     state: FSMContext, user):
    """اعتراض الشراء لمنتجات الشحن حصراً — SkipHandler لغيرها (الشراء القائم
    يعمل كما هو: هذا المعالج مسجَّل قبل راوتر الشراء في main.py)."""
    lang = _lang_of(user)
    try:
        product = await catalog_service.get_product_details(
            int(callback_data.product_id or 0))
        if not await is_recharge_product(product):
            raise SkipHandler  # منتج عادي — الشراء القائم كما هو
        from services import recharge_service
        if not await recharge_service.is_recharge_enabled():
            await callback.answer(
                get_text("rech_not_enabled", lang), show_alert=True)
            return
        from services.settings_service import settings_service
        if await settings_service.is_emergency_stop():
            return await callback.answer(
                get_text("wallet_emergency_stop", lang), show_alert=True)
        await state.update_data(
            rech_product_id=int(product.id),
            rech_price_cents=int(product.price_usd or 0),
            rech_category_id=callback_data.category_id,
            rech_page=callback_data.page or 0)
        await state.set_state(RechState.waiting_for_phone)
        kb = InlineKeyboardBuilder()
        kb.row(InlineKeyboardButton(
            text=get_text("btn_cancel", lang),
            callback_data=ProductCallback(
                action="view", product_id=int(product.id),
                category_id=callback_data.category_id,
                page=callback_data.page or 0).pack()))
        await callback.message.edit_text(
            get_text("rech_enter_phone", lang),
            reply_markup=kb.as_markup())
        await callback.answer()
    except SkipHandler:
        raise
    except Exception as exc:
        logger.error("Error in recharge_buy_now_intercept: %s", exc)
        await callback.answer(get_text("err_generic_short", lang))


@router.message(RechState.waiting_for_phone)
async def recharge_phone_step(message: Message, state: FSMContext, user):
    """رقم سيريتيل (10 أرقام يبدأ 09) — تحقق صارم قبل المتابعة."""
    lang = _lang_of(user)
    phone = (message.text or "").strip()
    if not _GSM_RE.match(phone):
        await message.answer(get_text("rech_invalid_phone", lang))
        return
    data = await state.get_data()
    cents = int(data.get("rech_price_cents") or 0)
    await state.update_data(rech_phone=phone)
    await state.set_state(RechState.waiting_for_confirm)
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text=get_text("btn_wd_confirm", lang),
        callback_data="rech_go"))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data=ProductCallback(
            action="view", product_id=int(data.get("rech_product_id") or 0),
            category_id=data.get("rech_category_id"),
            page=data.get("rech_page") or 0).pack()))
    await message.answer(
        get_text(
            "rech_confirm", lang, phone=esc(phone),
            amount=format_cents_as_usd(cents),
            amount_note=get_text("rech_amount_note", lang,
                                 recharge_amount=format_cents_as_usd(cents))),
        reply_markup=kb.as_markup(), parse_mode="HTML")


@router.callback_query(F.data == "rech_go", RechState.waiting_for_confirm)
async def recharge_execute(callback: CallbackQuery, state: FSMContext, user):
    """التأكيد المزدوج → الخصم (execute_purchase القائم — PURCHASE + كل
    الحرس) → تنفيذ الشحن → فشل: استرداد فوري (نمط E4).

    [V11-FIN-5 / صنف V9-FIN-3] حارس الضغطة المزدوجة: الحالة تُمسح
    **قبل** تنفيذ الشراء والشحن لا بعدهما — نداءا كولباك متزامنان (ضغط
    مزدوج/تأخير تيليغرام) كانا كليهما يعبران فلتر الحالة وينفّذان
    execute_purchase مرتين = شراءان وشحن رصيد مرتين (إنفاق مزدوج حقيقي
    عند رصيد كافٍ). المسار القياسي يحمي نفسه بـ IdempotencyGuard (HIGH-02)
    لكن حارس Redis fail-open — المسح هنا deterministic بلا اعتماد Redis
    (نفس عرف wd_confirm_execute الموثق V9-FIN-3)."""
    lang = _lang_of(user)
    data = await state.get_data()
    product_id = int(data.get("rech_product_id") or 0)
    phone = str(data.get("rech_phone") or "")
    cents = int(data.get("rech_price_cents") or 0)
    if not product_id or not phone or cents <= 0:
        await state.clear()
        await callback.answer(get_text("err_generic_short", lang))
        return
    # [V11-FIN-5] المسح قبل التنفيذ — الضغطة الثانية لا تلتقط المعالج
    await state.clear()
    await callback.answer(get_text("rech_processing", lang))
    try:
        from services.order_creation_service import order_creation_service
        ok, msg, order = await order_creation_service.execute_purchase(
            user_id=user.telegram_id, product_id=product_id, player_id=phone)
        if not ok or order is None:
            await state.clear()
            await callback.message.answer(str(msg))
            return
        from services import recharge_service
        result = await recharge_service.execute_recharge(
            user, phone, cents)
        if result.outcome == "COMPLETED":
            await state.clear()
            await callback.message.answer(get_text(
                "rech_success", lang, phone=esc(phone),
                bill_code=esc(result.bill_code or "")))
            return
        # فشل الشحن → استرداد فوري E4 (نمط واحد)
        from services.order_payment_service import order_payment_service
        await order_payment_service.refund_order(order.id)
        await state.clear()
        await callback.message.answer(get_text(
            "rech_failed_refunded", lang,
            reason=str(result.detail or result.outcome)[:120],
            amount=format_cents_as_usd(cents)))
    except Exception as exc:
        logger.error("Error in recharge_execute: %s", exc)
        await state.clear()
        await callback.message.answer(get_text("err_generic_short", lang))
