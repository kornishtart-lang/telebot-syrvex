"""
smm_user_input — تأكيد الشراء + عرض/تحديث/إلغاء/تعبئة الطلب.

[PHASE_14] نمط modules/sms/handlers/sms_user_input.py بحقول SMM (خطة
§3.4-8→14):
  - ``smm_confirm_purchase``: حاجز idempotency (user:service:link:qty) +
    قفل سعر 60 ثانية + execute_purchase بمعالجة كل الفروع.
  - ``smm_order_view``: بطاقة الطلب.
  - ``smm_refresh``: تحديث فردي عبر المحرك الموحَّد (نفسه المستخدم من
    المراقب — منع double-spend تحديث+مراقب).
  - ``smm_cancel``: إلغاء بمصالحة الحالة قبل حرمان المستخدم من الاسترداد
    (نمط SMS حرفياً).
  - ``smm_refill``: نافذة 30 يوماً + تبريد 24 ساعة + حاجز idempotency خفيف.

ملاحظة القفل (Lock Ordering):
  في كل مسارات الاسترداد يُطبَّق ترتيب قفل موحَّد ``User → SmmOrder``
  داخل smm_service (apply_* / _refund_and_cancel) — لا يُغيَّر أبداً.
"""
import logging
from datetime import datetime, timezone

from aiogram import F, Bot
from aiogram.types import CallbackQuery, InlineKeyboardButton
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.utils.keyboard import InlineKeyboardBuilder

from utils.translations import get_text
from utils.callback_factories import SmmOrderCallback
from utils.idempotency import get_idempotency_guard
from utils.i18n import fetch_user_language
from utils.callback_answers import answer_once
from utils.state_hygiene import _clear_journey_state

from modules.smm.handlers.smm_states import SmmState

# استيراد الـ router الموحَّد والمساعدات المشتركة
from .smm_user_handlers import router
from .smm_user_handlers import _read_price_lock_seconds
from .smm_user_validators import (
    REFILL_COOLDOWN_HOURS,
    REFILL_WINDOW_DAYS,
    _check_smm_enabled,
    _get_user_order,
    _provider_for_order,
    _notify_admins_low_balance,
)
from .smm_user_keyboards import (
    _show_active_order, _order_card, build_active_order_keyboard,
    build_balance_error_keyboard, build_retry_keyboard, build_orders_end_keyboard,
)

logger = logging.getLogger(__name__)


# ── 8) تأكيد الشراء ───────────────────────────────────────────────────────

@router.callback_query(F.data == "smm_confirm_purchase", StateFilter(SmmState.waiting_confirm))
async def smm_confirm_purchase(callback: CallbackQuery, state: FSMContext, bot: Bot):
    if not await _check_smm_enabled(callback):
        return
    user_id = callback.from_user.id
    lang = await fetch_user_language(user_id)
    # قراءة بيانات FSM **قبل** حاجز idempotency (ترتيب مقصود)
    data = await state.get_data()
    service_id = data.get("service_id")
    target_link = data.get("target_link")
    quantity = data.get("quantity")
    price_cents = data.get("price_cents")
    cost_cents = data.get("cost_cents")
    if (not service_id or not target_link or quantity is None
            or price_cents is None or cost_cents is None):
        await answer_once(callback, get_text("smm_session_expired", lang),
                          show_alert=True)
        # [NAV-CAT v3.0 / R12] مسح بحفظ صريح بدل state.clear() العمياء.
        await _clear_journey_state(state)
        return

    # حاجز idempotency: مفتاح user:service:link:qty — deterministic من
    # محتوى العملية (hash() الملحي غير مستخدم — sha256 قصير للثبات)
    import hashlib
    link_hash = hashlib.sha256(str(target_link).encode("utf-8")).hexdigest()[:16]
    idem_key_str = f"{user_id}:{service_id}:{quantity}:{link_hash}"
    guard = get_idempotency_guard()
    if guard and not await guard.acquire(order_id=idem_key_str, user_id=user_id,
                                         action="smm_purchase"):
        # مفتاح مشترك قائم من ميزة SMS (خارج جدول الـ106 — عرف المفاتيح المشتركة)
        await answer_once(callback, get_text("sms_idempotency_in_progress", lang),
                          show_alert=True)
        return

    # [NAV-CAT v3.0 / P0-0.7 — P-59] قفل السعر يُفحص **قبل** مسح الرحلة:
    # انتهاء الصلاحية يعرض [🔄 إعادة حساب السعر] ويحتاج بيانات الرحلة
    # (الكمية/السعر المرجعي) حية في FSM — المسح قبل الفحص كان يقتلها.
    lock_ts_str = data.get("price_lock_ts")
    if lock_ts_str:
        lock_ts = datetime.fromisoformat(lock_ts_str)
        if (datetime.now(timezone.utc) - lock_ts).total_seconds() \
                > await _read_price_lock_seconds():
            # تحرير الحاجز فوراً — إعادة المحاولة/إعادة الحساب لا تُحظر
            # بـ«قيد التنفيذ» (نفس عقد purchase_handlers.release).
            if guard:
                try:
                    await guard.release(order_id=idem_key_str, user_id=user_id,
                                         action="smm_purchase")
                except Exception as rel_err:
                    logger.warning(
                        f"[NAV-CAT/P0-0.7] فشل تحرير حاجز انتهاء الصلاحية: {rel_err}")
            await answer_once(callback, get_text("smm_price_expired_alert", lang),
                              show_alert=True)
            try:
                builder = InlineKeyboardBuilder()
                builder.row(InlineKeyboardButton(
                    text=get_text("smm_recalc_price_btn", lang),
                    callback_data="smm_recalc_price"))
                await callback.message.edit_text(
                    get_text("smm_price_expired_msg", lang),
                    reply_markup=builder.as_markup())
            except Exception:
                pass
            return

    # [NAV-CAT v3.0 / P0-0.7] المسح بعد بوابة الصلاحية — الرحلة إما تنفذ
    # (تُمسح) أو تنتهي صلاحيتها (تبقى لإعادة الحساب) — لا غير.
    #
    # [NAV-CAT v3.0 / المرحلة 1 — P-10/P-39] صورة الرحلة قبل المسح: الفشل
    # النهائي (رصيد/مزوّد) ليس فشل رحلة — تعمل أزرار [رجوع للخدمة] و
    # [🔄 إعادة المحاولة] بعد المسح باسترجاع الصورة (النجاح وحده يترك
    # الرحلة ممسوحة كما في P0-0.7).
    _view_keys = ("smm_view_cb", "smm_search_ids", "smm_search_names",
                  "smm_search_svcs", "smm_search_query")
    _journey_keys = _view_keys + (
        "service_id", "service_name", "service_category", "service_rate",
        "service_min", "service_max", "service_refill", "service_cancel",
        "target_link", "quantity", "cost_cents", "price_cents",
        "price_lock_ts")
    view_snapshot = {k: data[k] for k in _view_keys if k in data}
    journey_snapshot = {k: data[k] for k in _journey_keys if k in data}

    await _clear_journey_state(state)

    await answer_once(callback)
    try:
        await callback.message.edit_text(get_text("smm_processing", lang))
    except Exception:
        pass

    from modules.smm.services.smm_service import smm_service, PurchaseStatus
    result = await smm_service.execute_purchase(
        user_id=user_id,
        service_id=service_id,
        service_name=data.get("service_name", service_id),
        service_category=data.get("service_category"),
        link=target_link,
        quantity=int(quantity),
        cost_cents=int(cost_cents),
        price_cents=int(price_cents),
        provider_id=data.get("selected_provider_id"),
        # [NAV-CAT v3.0 / المرحلة 1 — P-56] تجميد قدرتي الخدمة على صف الطلب
        # (بيانات عرض — لا منطق مالي) كي تُبنى أزرار التعبئة/الإلغاء من
        # بيانات الطلب لا من قيمة يدوية.
        service_refill=bool(data.get("service_refill")),
        service_cancel=bool(data.get("service_cancel")),
    )

    async def _restore_journey(full: bool) -> None:
        """استرجاع بيانات الرحلة بعد فشل نهائي (P-10) — كاملة (مع إعادة
        الانتظار للتأكيد) لإعادة المحاولة، أو وجهة العرض فقط ([رجوع
        للخدمة] شاشة الرصيد)."""
        await state.update_data(
            **(journey_snapshot if full else view_snapshot))
        if full:
            await state.set_state(SmmState.waiting_confirm)

    if result.status == PurchaseStatus.SUCCESS:
        await _show_active_order(callback.message, result.order_id, user_id)
    elif result.status == PurchaseStatus.INSUFFICIENT_PROVIDER_BALANCE:
        # [NAV-CAT v3.0 / P0-0.7 — P-60] فشل نهائي: تحرير الحاجز كي لا
        # تُحظر إعادة المحاولة بـ«قيد التنفيذ» حتى انتهاء الـTTL.
        if guard:
            try:
                await guard.release(order_id=idem_key_str, user_id=user_id,
                                    action="smm_purchase")
            except Exception as rel_err:
                logger.warning(f"[NAV-CAT/P0-0.7] فشل تحرير الحاجز: {rel_err}")
        extra = result.extra
        await _notify_admins_low_balance(
            bot, extra.get("provider_balance", 0), extra.get("required", 0))
        # [NAV-CAT v3.0 / المرحلة 1 — P-10] فشل مزوّد سياقي: استرجاع الرحلة
        # + [🔄 إعادة المحاولة] (إعادة تنفيذ الشراء نفسه) + [🏠 الرئيسية].
        await _restore_journey(full=True)
        try:
            await callback.message.edit_text(
                get_text(result.error_i18n_key, lang),
                reply_markup=build_retry_keyboard(lang, "smm_confirm_purchase"))
        except Exception:
            await callback.message.answer(
                get_text(result.error_i18n_key, lang),
                reply_markup=build_retry_keyboard(lang, "smm_confirm_purchase"))
    elif result.status == PurchaseStatus.INSUFFICIENT_USER_BALANCE:
        # [NAV-CAT v3.0 / P0-0.7 — P-60] نفس العقد — تحرير عند الفشل.
        if guard:
            try:
                await guard.release(order_id=idem_key_str, user_id=user_id,
                                    action="smm_purchase")
            except Exception as rel_err:
                logger.warning(f"[NAV-CAT/P0-0.7] فشل تحرير الحاجز: {rel_err}")
        extra = result.extra
        text = get_text(
            "smm_no_balance", lang,
            price=(extra.get("price", price_cents)) / 100,
            balance=(extra.get("balance", 0)) / 100)
        # [NAV-CAT v3.0 / المرحلة 1 — P-10] شاشة سياقية: [💳 اشحن المحفظة]
        # (WalletCallback deposit القائم) + [رجوع للخدمة] بوجهة بطاقة الخدمة
        # (استرجاع وجهة العرض فقط — لا حالة تأكيد: الشحن يخرج من الرحلة
        # ثم يعاد الدخول من البطاقة بسعر حي).
        await _restore_journey(full=False)
        markup = build_balance_error_keyboard(lang, view_snapshot.get("smm_view_cb"))
        try:
            await callback.message.edit_text(text, parse_mode="HTML",
                                             reply_markup=markup)
        except Exception:
            await callback.message.answer(text, parse_mode="HTML",
                                          reply_markup=markup)
    elif (result.status == PurchaseStatus.PROVIDER_ERROR
          and result.error_i18n_key == "err_provider_unavailable"):
        # [NAV-CAT v3.0 / P0-0.10 — R14/10a] نداء المزوّد البطيء حصل —
        # الإجابة الواحدة استُهلكت في بداية المعالج؛ أي answer ثانٍ كان
        # يرفع TelegramBadRequest فيبتلعه وسيط الأخطاء فلا يُنفَّذ استعادة
        # الحالة أدناه أبداً. answer_once يبتلع بأمان والسطور التالية تنفذ.
        if guard:
            try:
                await guard.release(order_id=idem_key_str, user_id=user_id,
                                    action="smm_purchase")
            except Exception as rel_err:
                logger.warning(f"[NAV-CAT/P0-0.7] فشل تحرير الحاجز: {rel_err}")
        await answer_once(callback, get_text("err_provider_unavailable", lang),
                          show_alert=True)
        await state.update_data(selected_provider_id=None)
        from .smm_user_handlers import smm_main
        return await smm_main(callback, state)
    else:
        # [NAV-CAT v3.0 / P0-0.7 — P-60] فشل عام: تحرير الحاجز أيضاً.
        if guard:
            try:
                await guard.release(order_id=idem_key_str, user_id=user_id,
                                    action="smm_purchase")
            except Exception as rel_err:
                logger.warning(f"[NAV-CAT/P0-0.7] فشل تحرير الحاجز: {rel_err}")
        # [NAV-CAT v3.0 / المرحلة 1 — P-10] فشل مزوّد سياقي: استرداد المال
        # تم داخل execute_purchase — استرجاع الرحلة + [🔄 إعادة المحاولة]
        # (نفس الشراء) + [🏠 الرئيسية] بدل نص ميت بلا أزرار.
        await _restore_journey(full=True)
        text = get_text(result.error_i18n_key or "smm_purchase_error", lang)
        markup = build_retry_keyboard(lang, "smm_confirm_purchase")
        try:
            await callback.message.edit_text(text, reply_markup=markup)
        except Exception:
            await callback.message.answer(text, reply_markup=markup)


# ── 8-ب) إعادة حساب السعر بعد انتهاء صلاحيته (P0-0.7) ────────────────────

@router.callback_query(F.data == "smm_recalc_price",
                       StateFilter(SmmState.waiting_confirm))
async def smm_recalc_price(callback: CallbackQuery, state: FSMContext):
    """[NAV-CAT v3.0 / P0-0.7] زر [🔄 إعادة حساب السعر] بعد انتهاء صلاحية
    القفل — نفس الرحلة (رابط/كمية/خدمة) بسعر حي جديد وقفل زمني جديد عبر
    ``_finalize_quantity`` المشترك (يحسنان price_cents/price_lock_ts)."""
    if not await _check_smm_enabled(callback):
        return
    user_id = callback.from_user.id
    lang = await fetch_user_language(user_id)
    data = await state.get_data()
    quantity = data.get("quantity")
    if quantity is None:
        await answer_once(callback, get_text("smm_session_expired", lang),
                          show_alert=True)
        await _clear_journey_state(state)
        return
    await answer_once(callback)
    from .smm_user_handlers import _finalize_quantity
    ok = await _finalize_quantity(callback.message, state, int(quantity), lang)
    if not ok:
        try:
            await callback.message.edit_text(get_text("smm_fetch_price_error", lang))
        except Exception:
            pass


# ── 10) عرض بطاقة الطلب ───────────────────────────────────────────────────

@router.callback_query(SmmOrderCallback.filter(F.action == "view"))
async def smm_order_view(callback: CallbackQuery, callback_data: SmmOrderCallback):
    if not await _check_smm_enabled(callback):
        return
    user_id = callback.from_user.id
    lang = await fetch_user_language(user_id)
    order = await _get_user_order(callback_data.order_id, user_id)
    if not order:
        return await callback.answer(get_text("smm_service_unavailable", lang))
    from services.settings_service import settings_service
    try:
        cancel_enabled = str(await settings_service.get_setting(
            "smm_cancel_enabled", "false") or "false").lower() == "true"
    except Exception:
        cancel_enabled = False
    # [NAV-CAT v3.0 / المرحلة 1 — P-56] القيمة اليدوية order.refill_capable =
    # False أُسقطت — كانت تقتل شرط عرض زر التعبئة والمعالج الكامل (smm_ord:
    # refill) ميت. القدرات تُبنى الآن داخل build_active_order_keyboard من
    # بيانات الطلب نفسها (عمودا 0012 المجمّدان وقت الشراء).
    text = await _order_card(order, lang)
    markup = build_active_order_keyboard(
        lang, order, cancel_enabled, hist_page=callback_data.page)
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)
    except Exception:
        await callback.message.answer(text, parse_mode="HTML", reply_markup=markup)
    await callback.answer()


# ── 11) تحديث الطلب (فردي عبر المحرك الموحَّد) ────────────────────────────

@router.callback_query(SmmOrderCallback.filter(F.action == "refresh"))
async def smm_refresh(callback: CallbackQuery, callback_data: SmmOrderCallback):
    # [NAV-CAT v3.0 / المرحلة 6 — 6.5/M3] بصمة محاولة فعل (بلا تغيير سلوك).
    logger.info("[NAV-CAT] action=smm_refresh user=%s order=%s",
                callback.from_user.id, callback_data.order_id)
    if not await _check_smm_enabled(callback):
        return
    order_id = callback_data.order_id
    user_id = callback.from_user.id
    # [NAV-CAT v3.0 / المرحلة 6 — 6.5/M3] بصمة محاولة فعل (بلا تغيير سلوك).
    logger.info("[NAV-CAT] action=smm_refill user=%s order=%s",
                user_id, order_id)
    lang = await fetch_user_language(user_id)
    order = await _get_user_order(order_id, user_id)
    if not order or str(order.status) not in ("PENDING", "IN_PROGRESS"):
        return await callback.answer(get_text("smm_service_unavailable", lang))
    if not order.provider_order_id:
        return await callback.answer(get_text("smm_service_unavailable", lang))
    try:
        provider = _provider_for_order(order)
        status_result = await provider.get_order_status(order.provider_order_id)
        # تمرير الحالة عبر نفس محرك الحالة الموحَّد المستخدم من المراقب —
        # مصدر واحد للحقيقة (منع double-spend تحديث+مراقب)
        from modules.smm.services.smm_service import smm_service
        await smm_service.apply_provider_status(order_id, status_result)
        await _show_active_order(callback.message, order_id, user_id,
                                 hist_page=callback_data.page)
        await callback.answer()
    except Exception as e:
        logger.warning(f"smm_refresh error #{order_id}: {e}")
        await callback.answer(get_text("smm_update_failed", lang))


# ── 12) إلغاء الطلب (بمصالحة الحالة — نمط SMS حرفياً) ─────────────────────

@router.callback_query(SmmOrderCallback.filter(F.action == "cancel"))
async def smm_cancel(callback: CallbackQuery, callback_data: SmmOrderCallback):
    # [NAV-CAT v3.0 / المرحلة 6 — 6.5/M3] بصمة محاولة فعل (بلا تغيير سلوك).
    logger.info("[NAV-CAT] action=smm_cancel user=%s order=%s",
                callback.from_user.id, callback_data.order_id)
    if not await _check_smm_enabled(callback):
        return
    order_id = callback_data.order_id
    user_id = callback.from_user.id
    lang = await fetch_user_language(user_id)
    order = await _get_user_order(order_id, user_id)
    if not order or str(order.status) not in ("PENDING", "IN_PROGRESS"):
        return await callback.answer(get_text("smm_service_unavailable", lang),
                                     show_alert=True)
    await answer_once(callback, get_text("smm_cancelling", lang))
    try:
        provider = _provider_for_order(order)
        external_id = order.provider_order_id
        api_cancelled = bool(external_id and await provider.try_cancel(external_id))
        if not api_cancelled and external_id:
            # مصالحة الحالة قبل حرمان المستخدم من الاسترداد: فحص الحالة
            # الفعلية — ملغي فعلاً → إلغاء موثوق؛ وصل إكمال/جزئي لحظتها →
            # حسم بمساره بدل الاسترداد؛ حالة حية حقاً → رسالة فشل (رصيد
            # لا يُمس — logging.error بوسم [SMM-Cancel]).
            try:
                status_result = await provider.get_order_status(external_id)
                from modules.smm.services.smm_service import smm_service
                actual = str(status_result.get("status", ""))
                if actual == "CANCELLED":
                    api_cancelled = True
                elif actual in ("COMPLETED", "PARTIAL"):
                    # حُسم بمساره (اكتمال/جزئي) بدل الاسترداد
                    await smm_service.apply_provider_status(order_id, status_result)
                    await _show_active_order(callback.message, order_id, user_id,
                                             hist_page=callback_data.page)
                    return
            except Exception as check_exc:
                logger.warning(f"[SMM-Cancel] فشل فحص الحالة #{order_id}: {check_exc}")

        if not api_cancelled:
            logger.error(
                f"[SMM-Cancel] API cancel failed for order #{order_id} — "
                f"رصيد المستخدم لم يُسترد")
            # [NAV-CAT v3.0 / المرحلة 1 — P-74] شاشة نهاية بأزرار: [📦 طلباتي]
            # + [🏠 الرئيسية] — كان نصاً ميتاً بلا مخرج.
            try:
                await callback.message.edit_text(
                    get_text("smm_cancel_api_failed", lang),
                    reply_markup=build_orders_end_keyboard(lang))
            except Exception:
                pass
            return

        # استرداد كامل عبر الخدمة المركزية (ترتيب قفل User → SmmOrder)
        from modules.smm.services.smm_service import smm_service
        refunded = await smm_service.apply_cancelled(order_id, source="user")
        if refunded:
            # [NAV-CAT v3.0 / المرحلة 1 — P-74] نهاية الإلغاء الناجح بأزرار
            # ([📦 طلباتي] + [🏠 الرئيسية]) — كان نصاً بلا مخرج.
            try:
                await callback.message.edit_text(get_text(
                    "smm_cancelled_text", lang,
                    amount=f"{refunded / 100:.2f}"), parse_mode="HTML",
                    reply_markup=build_orders_end_keyboard(lang))
            except Exception:
                pass
        else:
            # حُلَّت بمعاملة متزامنة — إعادة عرض الحالة الفعلية
            await _show_active_order(callback.message, order_id, user_id,
                                     hist_page=callback_data.page)
    except Exception as e:
        logger.error(f"[SMM-Cancel] Cancellation error #{order_id}: {e}")
        # [NAV-CAT v3.0 / P0-0.10 — R14/10b] الإجابة الواحدة استُهلكت أعلاه
        # («جارٍ الإلغاء») — الثانية بعد نداءات المزوّد البطيئة كانت ترفع
        # TelegramBadRequest. answer_once يبتلعها بأمان.
        await answer_once(callback, get_text("smm_update_failed", lang),
                          show_alert=True)


# ── 13) طلب التعبئة (refill) ─────────────────────────────────────────────

@router.callback_query(SmmOrderCallback.filter(F.action == "refill"))
async def smm_refill(callback: CallbackQuery, callback_data: SmmOrderCallback):
    if not await _check_smm_enabled(callback):
        return
    order_id = callback_data.order_id
    user_id = callback.from_user.id
    lang = await fetch_user_language(user_id)
    order = await _get_user_order(order_id, user_id)
    if not order or str(order.status) != "COMPLETED":
        return await callback.answer(get_text("smm_service_unavailable", lang))
    if not order.provider_order_id:
        return await callback.answer(get_text("smm_service_unavailable", lang))

    # نافذة الأهلية: REFILL_WINDOW_DAYS من completed_at (إعداد قابل للضبط)
    from services.settings_service import settings_service
    try:
        window_days = int(await settings_service.get_setting(
            "smm_refill_window_days", str(REFILL_WINDOW_DAYS)))
    except Exception:
        window_days = REFILL_WINDOW_DAYS
    try:
        cooldown_hours = int(await settings_service.get_setting(
            "smm_refill_cooldown_hours", str(REFILL_COOLDOWN_HOURS)))
    except Exception:
        cooldown_hours = REFILL_COOLDOWN_HOURS

    now = datetime.now(timezone.utc)
    if order.completed_at:
        completed_at = order.completed_at
        if completed_at.tzinfo is None:
            completed_at = completed_at.replace(tzinfo=timezone.utc)
        age_days = (now - completed_at).total_seconds() / 86400
        if age_days > window_days:
            return await callback.answer(
                get_text("smm_refill_window_expired", lang), show_alert=True)

    # التبريد: مضى على last_refill_at أقل من cooldown ساعة
    if order.last_refill_at:
        last = order.last_refill_at
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        elapsed_h = (now - last).total_seconds() / 3600
        if elapsed_h < cooldown_hours:
            remaining = cooldown_hours - elapsed_h
            return await callback.answer(
                get_text("smm_refill_cooldown", lang, hours=f"{remaining:.0f}"),
                show_alert=True)

    # حاجز idempotency خفيف
    guard = get_idempotency_guard()
    if guard and not await guard.acquire(order_id=f"smm_refill:{order_id}",
                                         user_id=user_id, action="smm_refill"):
        await callback.answer(get_text("smm_update_failed", lang), show_alert=True)
        return

    try:
        provider = _provider_for_order(order)
        ok = await provider.request_refill(order.provider_order_id)
        if not ok:
            # [NAV-CAT v3.0 / المرحلة 6 — تحرير الحرس] فشل طلب التعبئة يُحرر
            # الحاجز كي لا تُحظر إعادة المحاولة 10 دقائق (عقد purchase/SMS).
            if guard:
                try:
                    await guard.release(order_id=f"smm_refill:{order_id}",
                                         user_id=user_id, action="smm_refill")
                except Exception as rel_err:
                    logger.warning(f"smm_refill: فشل تحرير الحاجز: {rel_err}")
            return await callback.answer(get_text("smm_provider_error", lang),
                                         show_alert=True)
        # نجاح: داخل معاملة refill_count += 1 و last_refill_at = now
        from database.manager import db_manager
        from database.models import SmmOrder
        from sqlalchemy import select
        async with db_manager.get_session() as session:
            result = await session.execute(
                select(SmmOrder).where(SmmOrder.id == order_id).with_for_update())
            o = result.scalar_one_or_none()
            # [NAV-CAT v3.0 / المرحلة 1 — P-56] طباعة الحالة بنمط _summary
            # (str-Enum repr في py3.12 ≠ القيمة — كان str(o.status) لا يطابق
            # "COMPLETED" أبداً فيتحقق العدّاد حتى عند نجاح طلب التعبئة).
            raw_status = o.status if o else None
            status_text = (raw_status.value if hasattr(raw_status, "value")
                           else str(raw_status)) if o else ""
            if o and status_text == "COMPLETED":
                o.refill_count = (o.refill_count or 0) + 1
                o.last_refill_at = now
                await session.commit()
        # التعبئة تتبعها حالات الطلب عبر المراقب — لا نقطة refill_status
        # موثقة (OD-2): fire-and-forget.
        await callback.answer(get_text("smm_refill_requested", lang), show_alert=True)
    except Exception as e:
        logger.error(f"smm_refill error #{order_id}: {e}")
        # [NAV-CAT v3.0 / المرحلة 6 — تحرير الحرس] الاستثناء يُحرر الحاجز
        # كذلك — لا حظر لإعادة المحاولة حتى انتهاء الـTTL.
        if guard:
            try:
                await guard.release(order_id=f"smm_refill:{order_id}",
                                     user_id=user_id, action="smm_refill")
            except Exception as rel_err:
                logger.warning(f"smm_refill: فشل تحرير الحاجز (استثناء): {rel_err}")
        await callback.answer(get_text("smm_provider_error", lang), show_alert=True)


__all__ = [
    "smm_confirm_purchase",
    "smm_recalc_price",
    "smm_order_view",
    "smm_refresh",
    "smm_cancel",
    "smm_refill",
    "logger",
]
