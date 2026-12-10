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
from aiogram.filters.callback_data import CallbackData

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
    """رحلة FSM مصغرة لمنتج الشحن (18-ط — StatesGroup مستقل للموديول).
    [V18/PHASE_6] waiting_for_category لرحلة الفئات (قدرة المزوّد)."""
    waiting_for_category = State()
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
        # [V18/PHASE_6/D-20/و-6] جاهزية PIN قبل أي رحلة: بلا PIN للمزوّد
        # النشط لا يبدأ الشحن أصلاً (fail-closed — لا بيعاً أعمى).
        if not await recharge_service.is_transfer_pin_available():
            await callback.answer(
                get_text("rech_unready", lang), show_alert=True)
            return
        # [V18/PHASE_6/D-10/D-22] الفئات قدرة: مزوّد يملكها → رحلة الفئات
        # (خاملة على TSA — تُبرهن بالفيك) · وإلا المبلغ الحر كما في V16.
        if await _provider_has_categories():
            return await _categories_entry(
                callback, state, user, product, callback_data, lang)
        await state.update_data(
            rech_product_id=int(product.id),
            rech_price_cents=int(product.price_usd or 0),
            rech_category_id=callback_data.category_id,
            rech_page=callback_data.page or 0,
            rech_mode="free")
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
    # [V18/PHASE_6] إعادة تسمية btn_wd_confirm → btn_rech_confirm (إخلاء
    # ذمة عائلة wd_* بالكامل — توثق في STATE.md)
    kb.row(InlineKeyboardButton(
        text=get_text("btn_rech_confirm", lang),
        callback_data="rech_go"))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data=ProductCallback(
            action="view", product_id=int(data.get("rech_product_id") or 0),
            category_id=data.get("rech_category_id"),
            page=data.get("rech_page") or 0).pack()))
    if data.get("rech_mode") == "categories":
        # شاشة تأكيد الفئات (الفئة · السعر · الرقم · الحساب المصدر)
        await message.answer(
            get_text(
                "rech_confirm_cat", lang, phone=esc(phone),
                category=esc(str(data.get("rech_cat_name") or "")),
                amount=format_cents_as_usd(cents),
                source_note=get_text(
                    "rech_source_note", lang,
                    source=esc(str(data.get("rech_source") or "—")))),
            reply_markup=kb.as_markup(), parse_mode="HTML")
        return
    await message.answer(
        get_text(
            "rech_confirm", lang, phone=esc(phone),
            amount=format_cents_as_usd(cents),
            amount_note=get_text("rech_amount_note", lang,
                                 recharge_amount=format_cents_as_usd(cents))),
        reply_markup=kb.as_markup(), parse_mode="HTML")


def _success_ref_line(result, lang: str) -> str:
    """[V18.1/F1-5 — قرار F-O5] سطر المرجع في رسالة نجاح الشحن:
    ``bill_code`` إن حضر (توافق خلفي مع رد V16 الحرفي)، وإلا رقم الطلب
    الداخلي ``#‏{recharge_id}`` (الرد الحي لـ mobile_recharge لا يحمل
    bill_code أصلاً — كان يُعرض مرجع فارغاً في كل عمليات النجاح)."""
    if result and getattr(result, "bill_code", None):
        return get_text("rech_ref_bill", lang,
                        bill_code=esc(str(result.bill_code)))
    rid = getattr(result, "recharge_id", None) if result else None
    if rid:
        return get_text("rech_ref_order", lang, recharge_id=int(rid))
    return ""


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
    if data.get("rech_mode") == "categories":
        return await _categories_execute(callback, state, user, data, lang)
    if not product_id or not phone or cents <= 0:
        await state.clear()
        await callback.answer(get_text("err_generic_short", lang))
        return
    # [V11-FIN-5] المسح قبل التنفيذ — الضغطة الثانية لا تلتقط المعالج
    await state.clear()
    await callback.answer(get_text("rech_processing", lang))
    order = None  # [F5-FIX] مهيأ — يستثمره except بأمان حتى لو فشل الشراء مبكراً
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
            user, phone, cents,
            category=None,   # المبلغ الحر — V16 حرفياً (idempotency داخلي D-11)
        )
        if result.outcome == "COMPLETED":
            await state.clear()
            await callback.message.answer(get_text(
                "rech_success", lang, phone=esc(phone),
                ref_line=_success_ref_line(result, lang)))
            return
        if result.outcome == "PROCESSING":
            # [M-1-FIX] حالة مجهولة (مهلة/انقطاع بعد وصول الطلب للمزوّد) —
            # الشحن ربما نُفِّذ فعلاً: **لا استرداد تلقائي** (كان الاسترداد
            # الفوري يوقّع شحناً مجانياً على حساب التاجر). قرار أدمن يدوي
            # موثق + المستخدم يُعلَم أن معالجته قيد الحسم.
            from services.notification_service import notification_service as _ns
            from services.notifications._state import NotificationPriority
            try:
                await _ns.notify_admins(
                    callback.bot,
                    get_text("rechadm_unknown_alert", "ar",
                             user=esc(str(user.telegram_id)), phone=esc(phone),
                             amount=f"{cents / 100:.2f}",
                             reason=str(result.detail or "")[:120]),
                    priority=NotificationPriority.CRITICAL)
            except Exception as _exc:
                logger.error("RECHARGE: فشل تنبيه الحالة المجهولة: %s", _exc)
            await state.clear()
            await callback.message.answer(get_text(
                "rech_unknown_processing", lang, phone=esc(phone)))
            return
        # فشل الشحن المعلوم → استرداد فوري E4 (نمط واحد)
        from services.order_payment_service import order_payment_service
        await order_payment_service.refund_order(order.id)
        await state.clear()
        await callback.message.answer(get_text(
            "rech_failed_refunded", lang,
            reason=str(result.detail or result.outcome)[:120],
            amount=format_cents_as_usd(cents)))
    except Exception as exc:
        logger.error("Error in recharge_execute: %s", exc)
        # [F5-FIX] استثناء داخلي بعد نجاح الشراء (فشل refund/إشعار مثلاً) —
        # كان يترك الطلب مدفوعاً بلا شحن ولا استرداد. الآن: محاولة استرداد
        # الطلب إن وُجد (مرة واحدة بلا رفع — الاستثناء الأصلي يُوثَّق أعلاه).
        try:
            if order is not None and order.id is not None:
                from services.order_payment_service import order_payment_service
                await order_payment_service.refund_order(order.id)
        except Exception as refund_exc:
            logger.error(
                "RECHARGE: فشل الاسترداد الاحتياطي للطلب #%s: %s — تحقق يدوي "
                "عاجل (المستخدم دفع بلا شحن)", order.id if order else "?",
                refund_exc)
        await state.clear()
        await callback.message.answer(get_text("err_generic_short", lang))


# ── [V18/PHASE_6/D-10/D-22] رحلة الفئات (خاملة على TSA — تُبرهن بالفيك) ────

async def _provider_has_categories() -> bool:
    """قدرة المزوّد النشط: recharge_categories=True (TSA=False حرفياً)."""
    from services.payments import get_payment_provider
    try:
        provider = await get_payment_provider()
    except (RuntimeError, ValueError):
        return False
    return bool(provider.capabilities.recharge_categories)


class RechCatCallback(CallbackData, prefix="rechcat"):
    """اختيار فئة الشحن (قيمة معدّة: index في قائمة الكاش المعروضة)."""
    index: int


async def _categories_entry(callback, state, user, product,
                            callback_data, lang: str):
    """[T-C-1] أزرار الفئات: سعر البيع النهائي حصراً (هامش الربح مطبَّق
    عند الجلب) · الكاش أولاً (TTL 24س) · فشل الجلب مع كاش → الكاش القديم ·
    فشل ولا كاش → «الفئات غير متاحة» (لا بيع أعمى — و-5)."""
    from services import recharge_service
    cats, err = await recharge_service.fetch_recharge_categories()
    if cats is None:
        # capability_off لا يصل هنا أصلاً (الفحص قبل الاستدعاء)
        await callback.answer(
            get_text("rech_categories_unavailable", lang), show_alert=True)
        return
    await state.update_data(
        rech_product_id=int(product.id),
        rech_mode="categories",
        rech_cats=[(c.category, c.sell_cents, c.cost_cents) for c in cats],
        rech_category_id=callback_data.category_id,
        rech_page=callback_data.page or 0,
        rech_source=await _active_source())
    await state.set_state(RechState.waiting_for_category)
    kb = InlineKeyboardBuilder()
    for i, cat in enumerate(cats):
        kb.row(InlineKeyboardButton(
            text=get_text("rech_cat_btn", lang,
                          category=cat.category,
                          price=format_cents_as_usd(cat.sell_cents)),
            callback_data=RechCatCallback(index=i).pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data=ProductCallback(
            action="view", product_id=int(product.id),
            category_id=callback_data.category_id,
            page=callback_data.page or 0).pack()))
    await callback.message.edit_text(
        get_text("rech_pick_category", lang),
        reply_markup=kb.as_markup())
    await callback.answer()


async def _active_source() -> str:
    """الحساب المصدر المعروض في التأكيد (كود كاش أو وجهة المزوّد — D-17)."""
    from services import recharge_service
    try:
        return str(await recharge_service._default_source(
            await _get_active_provider()) or "—")
    except Exception:
        return "—"


async def _get_active_provider():
    from services.payments import get_payment_provider
    return await get_payment_provider()


@router.callback_query(RechCatCallback.filter(), RechState.waiting_for_category)
async def recharge_category_chosen(callback: CallbackQuery,
                                   callback_data: RechCatCallback,
                                   state: FSMContext, user):
    """[T-C-2] الفئة اختيرت → إدخال الرقم الهدف (نفس نمط التحقق القائم)."""
    lang = _lang_of(user)
    data = await state.get_data()
    cats = list(data.get("rech_cats") or [])
    idx = int(callback_data.index or 0)
    if idx < 0 or idx >= len(cats):
        await callback.answer(get_text("err_generic_short", lang))
        return
    name, sell_cents, cost_cents = cats[idx]
    await state.update_data(rech_cat_name=str(name),
                            rech_price_cents=int(sell_cents),
                            rech_cost_cents=int(cost_cents))
    await state.set_state(RechState.waiting_for_phone)
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data=ProductCallback(
            action="view", product_id=int(data.get("rech_product_id") or 0),
            category_id=data.get("rech_category_id"),
            page=data.get("rech_page") or 0).pack()))
    await callback.message.edit_text(
        get_text("rech_enter_phone", lang),
        reply_markup=kb.as_markup())
    await callback.answer()


async def _categories_execute(callback, state, user, data, lang: str):
    """[T-C-4] تنفيذ رحلة الفئات: UUID قبل النداء + خصم ذري من المحفظة
    (نفس معاملة الشراء القائمة — update_balance PURCHASE) → الواجهة →
    معلوم FAILED + استرداد فوري مرة واحدة · مجهول PROCESSING + تنبيه أدمن
    بلا استرداد (D-12) · idempotency: نفس المفتاح يعاد من الصف عند إعادة
    التحقق (و-1/و-3)."""
    phone = str(data.get("rech_phone") or "")
    cents = int(data.get("rech_price_cents") or 0)
    category = str(data.get("rech_cat_name") or "")
    source = str(data.get("rech_source") or "")
    if not phone or cents <= 0 or not category:
        await state.clear()
        await callback.answer(get_text("err_generic_short", lang))
        return
    # [V11-FIN-5 عينه] المسح قبل التنفيذ — الضغطة الثانية لا تلتقط المعالج
    await state.clear()
    await callback.answer(get_text("rech_processing", lang))
    deducted = False
    try:
        from services.wallet_service import wallet_service
        ok, res = await wallet_service.update_balance(
            target_uid=int(user.telegram_id), delta_cents=-int(cents),
            log_type="PURCHASE",
            reason=f"شحن رصيد {category} → {phone}")
        if not ok:
            await callback.message.answer(str(res))
            return
        deducted = True

        from services import recharge_service
        result = await recharge_service.execute_recharge(
            user, phone, cents, category=category, source=source or None)

        if result.outcome == "COMPLETED":
            await callback.message.answer(get_text(
                "rech_success", lang, phone=esc(phone),
                ref_line=_success_ref_line(result, lang)))
            return
        if result.outcome == "PROCESSING":
            from services.notification_service import notification_service
            from services.notifications._state import NotificationPriority
            try:
                await notification_service.notify_admins(
                    callback.bot,
                    get_text("rechadm_unknown_alert", "ar",
                             user=esc(str(user.telegram_id)), phone=esc(phone),
                             amount=f"{cents / 100:.2f}",
                             reason=str(result.detail or "")[:120]),
                    priority=NotificationPriority.CRITICAL)
            except Exception as _exc:
                logger.error("RECHARGE: فشل تنبيه الحالة المجهولة: %s", _exc)
            await callback.message.answer(get_text(
                "rech_unknown_processing", lang, phone=esc(phone)))
            return
        # فشل معلوم → استرداد فوري مرة واحدة (E4/و-2)
        await _refund_once(user, cents, phone, category)
        await callback.message.answer(get_text(
            "rech_failed_refunded", lang,
            reason=str(result.detail or result.outcome)[:120],
            amount=format_cents_as_usd(cents)))
    except Exception as exc:
        logger.error("Error in _categories_execute: %s", exc)
        if deducted:
            try:
                await _refund_once(user, cents, phone, category)
            except Exception as refund_exc:
                logger.error(
                    "RECHARGE: فشل الاسترداد الاحتياطي (%s): %s — تحقق يدوي "
                    "عاجل (المستخدم دفع بلا شحن)", phone, refund_exc)
        await callback.message.answer(get_text("err_generic_short", lang))


async def _refund_once(user, cents: int, phone: str, category: str) -> None:
    """استرداد فوري مرة واحدة (E4 — نمط واحد · حارس و-2: مرة بالضبط)."""
    from services.wallet_service import wallet_service
    ok, res = await wallet_service.update_balance(
        target_uid=int(user.telegram_id), delta_cents=int(cents),
        log_type="REFUND",
        reason=f"استرداد شحن فاشل {category} → {phone}")
    if not ok:
        logger.error("RECHARGE: فشل الاسترداد لـ %s: %s — تحقق يدوي عاجل",
                     phone, res)
