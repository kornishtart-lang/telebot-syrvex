"""
sms_user_input — تأكيد الشراء + عرض/تحديث/إعادة إرسال/إلغاء الطلب.

يحتوي هذا الملف على معالجات الـ callback الخاصة بالطلبات النشطة:
  - ``sms_confirm_purchase``: تأكيد عملية شراء رقم SMS (يستخدم
    ``StateFilter(SmsState.waiting_confirm)``).
  - ``sms_order_view``: بطاقة الطلب من السجل ([NAV-CAT v3.0 / المرحلة 3]).
  - ``sms_reveal_phone``: إظهار الرقم الكامل في popup عابر
    ([NAV-CAT v3.0 / المرحلة 3 — 3.8/P-55]).
  - ``sms_reveal_code``: إعادة عرض كود طلب مكتمل في popup عابر
    ([NAV-CAT v3.0 / المرحلة 3 — 3.9/P-64]).
  - ``sms_refresh``: تحديث حالة الطلب وجلب الكود من المزود.
  - ``sms_resend``: طلب إعادة إرسال الكود من المزود.
  - ``sms_cancel``: إلغاء الطلب واسترداد الرصيد.

[NAV-CAT v3.0 / المرحلة 3 — 3.11/3.12] نقل أنماط المرحلة 1 المثبتة في
smm_user_input (HOTFIX-3):
  - تحرير حاجز idempotency عند كل مسار فشل عبر ``guard.release()`` —
    لا يُحجب المستخدم 10 دقائق بعد فشل رصيد/سعر/مزود (P-58/P-60).
  - صورة الرحلة قبل المسح واسترجاعها عند الفشل النهائي — أزرار
    [💳 اشحن]/[🔄 إعادة المحاولة] تعمل فوراً بعد الفشل (P-10).
  - الإجابة الواحدة (answer_once) في كل المسارات — أي إجابة ثانية على
    نفس الاستعلام ترفع TelegramBadRequest فيظهر «خطأ فني» (P-57).
  - شاشات نهاية حية: انتهاء السعر → [🔄 إعادة جلب السعر]+[رجوع]
    (3.7/P-40)، والإلغاء الناجح → [طلب جديد]+[رجوع] (3.7/P-41).

ملاحظة مهمة حول القفل (Lock Ordering):
  في ``sms_refresh`` و ``sms_cancel``، يُطبَّق ترتيب قفل موحَّد
  ``User → SmsOrder`` عبر ``SELECT ... FOR UPDATE`` داخل نفس الجلسة.
  هذا الترتيب مُعلَّم بـ ```` ويجب الحفاظ عليه
  لمنع deadlock مع ``execute_purchase`` (الذي يستخدم نفس الترتيب).
  لا تغيِّر ترتيب القفل أبداً.
"""
import logging
from datetime import datetime, timezone

from aiogram import F, Bot
from aiogram.types import CallbackQuery, InlineKeyboardButton
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.utils.keyboard import InlineKeyboardBuilder

from database.manager import db_manager
from database.models import User, SmsOrder
from sqlalchemy import select, func

from utils.translations import get_text
from utils.security import encrypt_value
from utils.callback_factories import SmsOrderCallback
from utils.idempotency import get_idempotency_guard, DEFAULT_TTL_SECONDS
# [DRY-FIX-1 + Round3 i18n] مساعد اللغة الموحَّد عبر utils.i18n
from utils.i18n import fetch_user_language
from utils.callback_answers import answer_once
# [NAV-CAT v3.0 / P0-0.3 — R12] مسح الرحلة بحفظ صريح بدل state.clear().
from utils.state_hygiene import _clear_journey_state

# SmsState يُستورَد هنا (في أعلى الموديول) لأنه مطلوب لـ StateFilter decorator.
# نفس النمط المتبع في الكود الأصلي (السطر 70 من sms_user.py قبل التقسيم).
from modules.sms.handlers.sms_states import SmsState

# استيراد الـ router الموحَّد والمساعدات المشتركة
from .sms_user_handlers import router
from .sms_user_validators import (
    _check_sms_enabled,
    _get_user_order,
    _provider_for_order,
    _notify_admins_low_balance,
)
from .sms_user_keyboards import (
    _show_active_order,
    build_balance_error_keyboard,
    build_retry_keyboard,
    build_orders_end_keyboard,
)
# [NAV-CAT v3.0 / المرحلة 1 — المهمة 1.8] قفل السعر عبر القارئ الموحّد
# (مفتاح KV القائم smm_price_lock_seconds — نفس مفتاح SMM).
from utils.price_lock import read_price_lock_seconds

logger = logging.getLogger(__name__)


async def _release_guard(guard, order_id, user_id: int, action: str) -> None:
    """تحرير حاجز idempotency عند الفشل — يستدعي ``release()`` القائمة
    في utils/idempotency.py:114 (لا تعريف جديد). الفشل غير حرج (سينتهي
    بالـ TTL تلقائياً) — نسجِّل التحذير فقط، نفس عقد release نفسها."""
    if not guard:
        return
    try:
        await guard.release(order_id=order_id, user_id=user_id, action=action)
    except Exception as rel_err:
        logger.warning(f"sms: guard release failed ({action}): {rel_err}")


# ── 8) تأكيد الشراء ───────────────────────────────────────────────────────

#: حقول رحلة شراء الرقم — تُلتقط صورة منها قبل المسح وتُسترجع عند الفشل
#: النهائي كي تعمل أزرار [🔄 إعادة المحاولة] و[🌍 تغيير الدولة]
#: ([NAV-CAT v3.0 / المرحلة 3 — 3.11/3.12 بنمط P-10 في SMM]).
_JOURNEY_KEYS = (
    "service_id", "service_name", "country_id", "country_name",
    "cost_cents", "price_cents", "price_lock_ts",
    "sms_picker_page", "sms_picker_back",
)


@router.callback_query(F.data == "sms_confirm_purchase", StateFilter(SmsState.waiting_confirm))
async def sms_confirm_purchase(callback: CallbackQuery, state: FSMContext, bot: Bot):
    if not await _check_sms_enabled(callback):
        return
    user_id = callback.from_user.id
    lang    = await fetch_user_language(user_id)
    # قراءة state.get_data() قبل guard.acquire —
    # الكود القديم استخدم service_id في guard.acquire قبل تعيينه → UnboundLocalError على كل نقرة شراء
    data        = await state.get_data()
    service_id  = data.get("service_id")
    country_id  = data.get("country_id", "")
    price_cents = data.get("price_cents")
    cost_cents  = data.get("cost_cents")
    if not service_id or price_cents is None or cost_cents is None:
        await answer_once(callback, get_text("sms_session_expired", lang), show_alert=True)
        # [NAV-CAT v3.0 / R12] مسح بحفظ صريح بدل state.clear() العمياء.
        await _clear_journey_state(state)
        return
    guard = get_idempotency_guard()
    # مفتاح idempotency deterministic مبني من محتوى العملية —
    # hash() بايثون مُملَّح لكل عملية (PYTHONHASHSEED) فلا يُحفظ عبر إعادة التشغيل
    idem_key_str = f"{user_id}:{service_id}:{country_id}"
    if guard and not await guard.acquire(order_id=idem_key_str, user_id=user_id, action="sms_purchase"):
        await answer_once(callback, get_text("sms_idempotency_in_progress", lang), show_alert=True)
        return

    # [NAV-CAT v3.0 / المرحلة 3 — 3.7/3.11-أ] قفل السعر يُفحص **قبل** مسح
    # الرحلة: شاشة انتهاء الصلاحية تحتاج service_id/country_id حية في FSM
    # كي يعمل [🔄 إعادة جلب السعر] (نقل P0-0.7 من SMM). الفشل يحرّر
    # الحاجز فوراً — إعادة المحاولة لا تُحجب 10 دقائق (P-58).
    lock_ts_str = data.get("price_lock_ts")
    if lock_ts_str:
        lock_ts = datetime.fromisoformat(lock_ts_str)
        # [NAV-CAT v3.0 / المرحلة 1 — المهمة 1.8] القفل الزمني من KV عبر
        # القارئ الموحّد (مفتاح smm_price_lock_seconds القائم — افتراضي موحّد
        # 300 قابل للإرجاع إلى 600 من الإعدادات) بدل الثابت المحلي 60.
        if (datetime.now(timezone.utc) - lock_ts).total_seconds() \
                > await read_price_lock_seconds():
            await _release_guard(guard, idem_key_str, user_id, "sms_purchase")
            await answer_once(callback, get_text("sms_price_expired_alert", lang), show_alert=True)
            # [المرحلة 3 — 3.7/P-40] شاشة نهاية حية: [🔄 إعادة جلب السعر]
            # (نفس خدمة/دولة عبر sms_pick_ctr القائم → شاشة تأكيد بسعر حي)
            # + [⬅️ رجوع] لمنتقي الدول — بدل نص ميت بلا مخرج.
            builder = InlineKeyboardBuilder()
            builder.row(InlineKeyboardButton(
                text=get_text("sms_refetch_price_btn", lang),
                callback_data=f"sms_pick_ctr|{service_id}|{country_id}"))
            builder.row(InlineKeyboardButton(
                text=get_text("btn_back", lang),
                callback_data=f"sms_back_to_countries|{service_id}"))
            try:
                await callback.message.edit_text(
                    get_text("sms_price_expired_msg", lang),
                    reply_markup=builder.as_markup())
            except Exception:
                pass
            return

    # [NAV-CAT v3.0 / المرحلة 3 — 3.11/3.12] صورة الرحلة قبل المسح:
    # الفشل النهائي (رصيد/مزوّد) ليس فشل رحلة — تُسترجع الصورة كي تعمل
    # أزرار [💳 اشحن]/[🔄 إعادة المحاولة] فوراً بعد الفشل بلا حجب.
    journey_snapshot = {k: data[k] for k in _JOURNEY_KEYS if k in data}
    await _clear_journey_state(state)

    # منع فتح أكثر من طلب SMS نشط في نفس الوقت
    # TOCTOU — الكود القديم يفحص active_count في جلسة منفصلة ثم يُغلقها،
    # فمستخدمان متزامنان يرى كلاهما active_count=0 ويُكملان. الآن نُطبِّق atomicity عبر قفل صف
    # المستخدم + SELECT FOR UPDATE على الطلبات النشطة داخل نفس معاملة execute_purchase.
    # نترك الفحص هنا كـ soft-check سريع لتحسين UX (رد فوري بدل انتظار الخصم)،
    # لكن منع السباق الحقيقي يحدث داخل execute_purchase عبر القفل على User والتحقق داخل المعاملة.
    async with db_manager.get_session() as chk_session:
        active_count_res = await chk_session.execute(
            select(func.count(SmsOrder.id)).where(
                SmsOrder.user_id == user_id,
                SmsOrder.status == 'WAITING_SMS'
            )
        )
        active_count = active_count_res.scalar() or 0
    if active_count >= 1:
        # [المرحلة 3 — 3.11-أ/P-58] مسار فشل: تحرير الحاجز — لا يُحجب
        # المستخدم 10 دقائق لمجرد وجود طلب نشط.
        await _release_guard(guard, idem_key_str, user_id, "sms_purchase")
        await answer_once(callback, get_text("sms_active_order_exists", lang), show_alert=True)
        return

    await answer_once(callback)
    try:
        await callback.message.edit_text(get_text("sms_processing", lang))
    except Exception:
        pass
    from modules.sms.services.sms_service import sms_service, PurchaseStatus
    result = await sms_service.execute_purchase(
        user_id=user_id, service_id=service_id,
        service_name=data.get("service_name", service_id),
        country_id=data.get("country_id",""), country_name=data.get("country_name",""),
        price_cents=price_cents, cost_cents=cost_cents,
        provider_id=data.get("selected_provider_id"),
    )

    async def _restore_journey() -> None:
        """استرجاع رحلة التأكيد بعد فشل نهائي — [🔄 إعادة المحاولة]
        يعيد نفس الشراء فوراً (بعد الشحن مثلاً) بلا إعادة رحلة كاملة."""
        await state.update_data(**journey_snapshot)
        await state.set_state(SmsState.waiting_confirm)

    if result.status == PurchaseStatus.SUCCESS:
        await _show_active_order(callback.message, result.order_id, user_id)
    elif result.status == PurchaseStatus.INSUFFICIENT_PROVIDER_BALANCE:
        # [المرحلة 3 — 3.11-أ/P-60] فشل نهائي: تحرير الحاجز كي لا تُحظر
        # إعادة المحاولة بـ«قيد التنفيذ» حتى انتهاء الـ TTL.
        await _release_guard(guard, idem_key_str, user_id, "sms_purchase")
        extra = result.extra
        await _notify_admins_low_balance(bot, extra.get("provider_balance",0), extra.get("required",0))
        # [المرحلة 3 — 3.12/P-10] شاشة فشل سياقية: [🔄 إعادة المحاولة] +
        # [🏠 الرئيسية] مع استرجاع الرحلة — بدل نص ميت بلا أزرار.
        await _restore_journey()
        try:
            await callback.message.edit_text(
                get_text(result.error_i18n_key, lang),
                reply_markup=build_retry_keyboard(lang, "sms_confirm_purchase"))
        except Exception:
            await callback.message.answer(
                get_text(result.error_i18n_key, lang),
                reply_markup=build_retry_keyboard(lang, "sms_confirm_purchase"))
    elif result.status == PurchaseStatus.INSUFFICIENT_USER_BALANCE:
        # [المرحلة 3 — 3.11-أ/P-60] نفس العقد — تحرير عند الفشل.
        await _release_guard(guard, idem_key_str, user_id, "sms_purchase")
        extra = result.extra
        text = get_text("sms_no_balance", lang,
            price=extra.get("price",price_cents)/100, balance=extra.get("balance",0)/100)
        # [المرحلة 3 — 3.12/P-10] شاشة سياقية: [💳 اشحن الرصيد] +
        # [🔄 إعادة المحاولة] + [🏠 الرئيسية] مع استرجاع الرحلة — إعادة
        # المحاولة بعد الشحن مباشرة بلا حجب 10 دقائق (كان الزر مفقوداً
        # والقفل يمنع المحاولة 10 دقائق).
        await _restore_journey()
        markup = build_balance_error_keyboard(lang)
        try:
            await callback.message.edit_text(text, parse_mode="HTML",
                                             reply_markup=markup)
        except Exception:
            await callback.message.answer(text, parse_mode="HTML",
                                          reply_markup=markup)
    elif result.status == PurchaseStatus.PROVIDER_ERROR and result.error_i18n_key == "err_provider_unavailable":
        # [المرحلة 3 — 3.11-أ] تحرير الحاجز عند فشل المزوّد.
        await _release_guard(guard, idem_key_str, user_id, "sms_purchase")
        # [NAV-CAT v3.0 / P0-0.10 — R14/10a] نداء المزوّد البطيء حصل —
        # الإجابة الواحدة استُهلكت في بداية المعالج؛ answer_once يبتلع
        # أي إجابة لاحقة بأمان (كان callback.answer الخام يرفع
        # TelegramBadRequest فتُبتلع إعادة التوجيه لـ sms_main أدناه).
        await answer_once(callback, get_text("err_provider_unavailable", lang), show_alert=True)
        await state.update_data(selected_provider_id=None)
        # sms_main معرَّفة في sms_user_handlers.py وتُستورَد هنا لاستدعاء fallback.
        from .sms_user_handlers import sms_main
        return await sms_main(callback, state)
    else:
        # [المرحلة 3 — 3.11-أ/P-60] فشل عام: تحرير الحاجز أيضاً.
        await _release_guard(guard, idem_key_str, user_id, "sms_purchase")
        # [المرحلة 3 — 3.12/P-10] شاشة فشل سياقية مع استرجاع الرحلة.
        await _restore_journey()
        text = get_text(result.error_i18n_key or "sms_purchase_error", lang)
        markup = build_retry_keyboard(lang, "sms_confirm_purchase")
        try:
            await callback.message.edit_text(text, reply_markup=markup)
        except Exception:
            await callback.message.answer(text, reply_markup=markup)


# ── 10) عرض بطاقة الطلب ───────────────────────────────────────────────────

@router.callback_query(SmsOrderCallback.filter(F.action == "view"))
async def sms_order_view(callback: CallbackQuery, callback_data: SmsOrderCallback):
    """بطاقة الطلب من السجل — نقل لنمط smm_order_view (المرحلة 1/P-14):
    ``page`` تُمرَّر للبطاقة كي يعيد [رجوع] لنفس صفحة السجل (P-15)."""
    if not await _check_sms_enabled(callback):
        return
    user_id = callback.from_user.id
    lang = await fetch_user_language(user_id)
    order = await _get_user_order(callback_data.order_id, user_id)
    if not order:
        return await answer_once(callback, get_text("sms_service_unavailable", lang))
    await answer_once(callback)
    await _show_active_order(callback.message, callback_data.order_id, user_id,
                             hist_page=callback_data.page)


# ── 10-ب) إظهار الرقم/الكود في popup عابر ─────────────────────────────────

@router.callback_query(SmsOrderCallback.filter(F.action == "phone"))
async def sms_reveal_phone(callback: CallbackQuery, callback_data: SmsOrderCallback):
    """[👁 إظهار الرقم] — الرقم الكامل في callback popup عابر فقط
    ([NAV-CAT v3.0 / المرحلة 3 — 3.8/P-55]).

    الرقم كان مقنَّعاً حصراً في الرسالة الدائمة ولا يوجد أي مسار يعرضه
    كاملاً قبل وصول الكود (التعليق القديم كان يَعِد بـpopup غير موجود) —
    الآن الزر موجود من لحظة نجاح الشراء. لا يُكتب الرقم في أي نص دائم."""
    if not await _check_sms_enabled(callback):
        return
    user_id = callback.from_user.id
    lang = await fetch_user_language(user_id)
    order = await _get_user_order(callback_data.order_id, user_id)
    if not order or not order.phone_number:
        return await answer_once(callback, get_text("sms_service_unavailable", lang))
    await answer_once(
        callback,
        get_text("sms_phone_popup", lang, phone=order.phone_number)[:200],
        show_alert=True)


@router.callback_query(SmsOrderCallback.filter(F.action == "code"))
async def sms_reveal_code(callback: CallbackQuery, callback_data: SmsOrderCallback):
    """[👁 إظهار الكود] — إعادة عرض كود طلب مكتمل في popup عابر
    ([NAV-CAT v3.0 / المرحلة 3 — 3.9/P-64]).

    النص القديم كان يَعِد «اضغط زر التحديث 🔄 لعرضه» بينما التحديث
    يرفض صراحة غير WAITING_SMS والسجل لا يعرض الكود — الكود كان يُفقد
    بعد أول popup. الزر يُبنى للطلبات المكتملة التي بخزن كود (مشفَّراً
    في DB — يُفك عبر SmsOrderSummary)."""
    if not await _check_sms_enabled(callback):
        return
    user_id = callback.from_user.id
    lang = await fetch_user_language(user_id)
    order = await _get_user_order(callback_data.order_id, user_id)
    if not order or not order.sms_code:
        return await answer_once(callback, get_text("sms_service_unavailable", lang))
    await answer_once(
        callback,
        get_text("sms_code_popup", lang, code=order.sms_code)[:200],
        show_alert=True)


@router.callback_query(SmsOrderCallback.filter(F.action == "refresh"))
async def sms_refresh(callback: CallbackQuery, callback_data: SmsOrderCallback):
    order_id = callback_data.order_id
    user_id = callback.from_user.id
    lang = await fetch_user_language(user_id)
    order = await _get_user_order(order_id, user_id)
    if not order or order.status != 'WAITING_SMS':
        return await answer_once(callback, get_text("sms_service_unavailable", lang))
    try:
        # استخدم order.provider_id لاختيار المزود الصحيح.
        # الكود القديم يستخدم _get_sms_client() (= المزود الافتراضي) دائماً، فإذا أضفنا مزوداً
        # ثانياً مستقبلاً تتعطل كل طلباته بصمت. الآن نُرجِّح للمزود الفعلي مع fallback آمن.
        provider = _provider_for_order(order)
        # استخدم provider_order_id الموحَّد مع fallback لـ legacy
        external_id = order.provider_order_id or order.smspool_order_id
        check = await provider.check_sms(external_id) if external_id else None
        if check is None:
            return await answer_once(callback, get_text("sms_idempotency_in_progress", lang))
        check_status = check.get('status')
        check_sms    = check.get('sms','')

        # معالجة كافة حالات smspool وليس فقط 3 و 6:
        # 1,2 = WAITING_SMS (لا شيء)
        # 3   = COMPLETED (وصل الكود)
        # 4   = REFUNDED عند المزود → استرداد محلي
        # 5,7 = EXPIRED عند المزود → استرداد محلي
        # 6   = CANCELLED → استرداد محلي
        STATUS_MAP = {
            1: 'WAITING_SMS', 2: 'WAITING_SMS',
            3: 'COMPLETED',
            4: 'REFUNDED', 5: 'EXPIRED', 6: 'CANCELLED', 7: 'EXPIRED',
        }
        new_local_status = STATUS_MAP.get(check_status, 'WAITING_SMS')

        if new_local_status == 'COMPLETED' and check_sms and check_sms != '0':
            # SELECT FOR UPDATE + إعادة فحص الحالة داخل المعاملة —
            # الكود القديم استخدم UPDATE مباشر دون قفل الصف، فمستخدم يستدعي refresh+cancel
            # معاً يحصل على الكود AND الاسترداد (إنفاق مزدوج)
            async with db_manager.get_session() as session:
                res = await session.execute(
                    select(SmsOrder).where(SmsOrder.id == order_id).with_for_update()
                )
                o = res.scalar_one_or_none()
                if not o or o.status != 'WAITING_SMS':
                    # حُلَّت الحالة بمعاملة متزامنة (cancel/refund/complete) — لا نكتب فوقها
                    await session.rollback()
                    return await answer_once(callback, get_text("sms_service_unavailable", lang))
                o.sms_code     = encrypt_value(check_sms) if check_sms else None  #
                o.full_sms     = encrypt_value(check.get('full_sms')) if check.get('full_sms') else None  #
                o.status       = 'COMPLETED'
                o.completed_at = datetime.now(timezone.utc)
                await session.commit()
            # أظهر الكود في callback.answer منبثق يختفي
            # تلقائياً — لا في edit_text الدائم. النص المُختصَر [:50] كان يقطع الكود
            # أحياناً. الآن نُظهر الكود كاملاً (يصل إلى 200 حرف، والكود عادةً قصير).
            # callback.answer لا يدعم HTML، فنُرسل نصاً عادياً.
            # [NAV-CAT v3.0 / المرحلة 3] نص الكود عبر مفتاح locale (sms_code_popup)
            # بدل الشرط المضمن if lang == "ar".
            # [NAV-CAT v3.0 / P0-0.10 — R14] answer_once: الإجابة الثانية بعد
            # _show_active_order كانت ترفع TelegramBadRequest.
            await answer_once(
                callback,
                get_text("sms_code_popup", lang, code=check_sms)[:200],
                show_alert=True)
            await _show_active_order(callback.message, order_id, user_id,
                                     hist_page=callback_data.page)
        elif new_local_status in ('REFUNDED', 'EXPIRED', 'CANCELLED'):
            # ترتيب قفل موحَّد User → SmsOrder لمنع deadlock مع purchase
            async with db_manager.get_session() as session:
                user_res = await session.execute(
                    select(User).where(User.telegram_id == user_id).with_for_update()
                )
                user_obj = user_res.scalar_one_or_none()
                if not user_obj:
                    await session.rollback()
                    return await answer_once(callback, get_text("err_account_not_found", lang), show_alert=True)
                res = await session.execute(select(SmsOrder).where(SmsOrder.id == order_id).with_for_update())
                o = res.scalar_one_or_none()
                if o and o.status == 'WAITING_SMS' and not o.is_refunded:
                    # الاسترداد داخل نفس الجلسة بدل استدعاء wallet_service
                    # (الذي يفتح جلسة جديدة بقفل User ثانٍ) — تجنب عكس الترتيب.
                    user_obj.balance += o.price_cents
                    from database.models import FinancialLog
                    session.add(FinancialLog(
                        user_id=user_id, amount=o.price_cents,
                        balance_before=user_obj.balance - o.price_cents,
                        balance_after=user_obj.balance,
                        type="REFUND", reason=f"إلغاء من المزود: طلب #{order_id}"
                    ))
                    o.status = 'CANCELLED'
                    o.is_refunded = True
                    o.completed_at = datetime.now(timezone.utc)
                    await session.commit()
                else:
                    await session.rollback()
            await answer_once(callback, get_text("sms_cancelled_provider_msg", lang,
                order_id=order_id, service=order.service_name,
                amount=f"{order.price_cents/100:.2f}")[:200], show_alert=True)
            await callback.message.edit_text(get_text("sms_cancelled_provider_msg", lang,
                order_id=order_id, service=order.service_name,
                amount=f"{order.price_cents/100:.2f}"))
        else:
            await answer_once(callback, get_text("sms_idempotency_in_progress", lang))
    except Exception:
        # [NAV-CAT v3.0 / P0-0.10 — R14] استثناء بعد إجابة سابقة على نفس
        # الاستعلام كان يرفع الثانية — answer_once يبتلعها بأمان.
        await answer_once(callback, get_text("sms_update_failed", lang))


@router.callback_query(SmsOrderCallback.filter(F.action == "resend"))
async def sms_resend(callback: CallbackQuery, callback_data: SmsOrderCallback):
    order_id = callback_data.order_id
    user_id  = callback.from_user.id
    # [NAV-CAT v3.0 / المرحلة 6 — 6.5/M3] بصمة محاولة فعل (بلا تغيير سلوك)
    # — بسامات معدل «الخطأ الفني» عند إعادة الإرسال/الإلغاء.
    logger.info("[NAV-CAT] action=sms_resend user=%s order=%s",
                user_id, order_id)
    lang     = await fetch_user_language(user_id)
    guard = get_idempotency_guard()
    if guard and not await guard.acquire(order_id=order_id, user_id=user_id, action="sms_resend"):
        # [NAV-CAT v3.0 / المرحلة 3 — 3.11-ب/P-78] رسالة التبريد الصادقة:
        # القيمة الفعلية لقفل الحاجز (DEFAULT_TTL_SECONDS=600 أو قيمة
        # التهيئة) بدل الثابت 30 ثانية القديم — لا وعد كاذب.
        cooldown = int(getattr(guard, "_ttl", None) or DEFAULT_TTL_SECONDS)
        await answer_once(callback, get_text("sms_resend_wait", lang, seconds=cooldown), show_alert=True)
        return
    # [NAV-CAT v3.0 / المرحلة 3 — 3.11-ج/P-57] لا إجابة مبكرة «جاري طلب
    # إعادة الإرسال»: النتيجة الفعلية هي الإجابة الواحدة — الإجابة الأولى
    # ثم الثانية (والثالثة في except) كانت ترفع TelegramBadRequest فيظهر
    # «خطأ فني» رغم نجاح العملية.
    try:
        order = await _get_user_order(order_id, user_id)
        if not order:
            # [المرحلة 3 — 3.11-أ] فشل: تحرير الحاجز كي لا يُحجب 10 دقائق.
            await _release_guard(guard, order_id, user_id, "sms_resend")
            await answer_once(callback, get_text("sms_session_expired", lang), show_alert=True)
            return
        # استخدم provider_order_id الموحَّد مع fallback لـ legacy
        external_id = (order.provider_order_id or order.smspool_order_id) if order else None
        if not external_id:
            await _release_guard(guard, order_id, user_id, "sms_resend")
            await answer_once(callback, get_text("sms_session_expired", lang), show_alert=True)
            return
        # استخدم المزود الفعلي للطلب بدل الافتراضي
        provider = _provider_for_order(order)
        ok = await provider.resend_sms(external_id)
        # [المرحلة 3 — 3.11-ج] الإجابة الواحدة بالنتيجة الفعلية.
        await answer_once(
            callback,
            get_text("sms_resend_done", lang) if ok else get_text("sms_provider_error", lang),
            show_alert=True
        )
    except Exception as e:
        logger.error(f"sms_resend error: {e}")
        # [المرحلة 3 — 3.11-أ] فشل: تحرير الحاجز — إعادة المحاولة متاحة فوراً.
        await _release_guard(guard, order_id, user_id, "sms_resend")
        await answer_once(callback, get_text("sms_generic_error", lang), show_alert=True)


@router.callback_query(SmsOrderCallback.filter(F.action == "cancel"))
async def sms_cancel(callback: CallbackQuery, callback_data: SmsOrderCallback):
    order_id = callback_data.order_id
    user_id  = callback.from_user.id
    # [NAV-CAT v3.0 / المرحلة 6 — 6.5/M3] بصمة محاولة فعل (بلا تغيير سلوك).
    logger.info("[NAV-CAT] action=sms_cancel user=%s order=%s",
                user_id, order_id)
    lang     = await fetch_user_language(user_id)
    order = await _get_user_order(order_id, user_id)
    if not order or order.status != 'WAITING_SMS':
        return await answer_once(callback, get_text("sms_service_unavailable", lang), show_alert=True)
    # [NAV-CAT v3.0 / المرحلة 3 — 3.11-ج/P-57] لا إجابة مبكرة «جاري
    # الإلغاء»: فرع سباق وصول الكود يحتاج خانة الإجابة الواحدة لعرض
    # الكود في popup — الإجابة المبكرة كانت تستهلكها ثم يُجاب ثانيةً
    # (أو ثالثة في except) فيرفع TelegramBadRequest.
    # إذا أعادت واجهة الإلغاء False فقد يكون الطلب بالفعل في حالة طرفية
    # (cancelled/completed) عند المزود — لا يجب أن يبقى المستخدم عالقاً بلا استرداد.
    # الكود القديم يرفض الاسترداد تماماً عند False. الآن نفرق:
    #   - الحالة طرفية عند المزود (3 أو 6) → استرداد محلي آمن
    #   - وصل الكود في نفس اللحظة (3 + sms) → إكمال الطلب بدل الاسترداد
    #   - حالة غير معروفة → نُبقي الرد القديم (sms_cancel_api_failed) مع اقتراح المحاولة لاحقاً
    api_cancelled = True
    # استخدم provider_order_id الموحَّد مع fallback لـ legacy
    external_id = (order.provider_order_id or order.smspool_order_id) if order else None
    if external_id:
        try:
            # استخدم المزود الفعلي للطلب
            provider = _provider_for_order(order)
            api_cancelled = await provider.cancel_order(external_id)
            if not api_cancelled:
                # نفحص الحالة الفعلية قبل رفض الاسترداد
                check = await provider.check_sms(external_id)
                actual_status = check.get("status")
                if actual_status == 6:
                    # ملغي عند المزود فعلاً → آمن أن نُسترد محلياً
                    api_cancelled = True
                elif actual_status == 3 and check.get("sms") and check.get("sms") != "0":
                    # وصل الكود في نفس اللحظة — نُكمل الطلب بدل الاسترداد
                    sms_code = check.get("sms", "")
                    async with db_manager.get_session() as session:
                        res = await session.execute(
                            select(SmsOrder).where(SmsOrder.id == order_id).with_for_update())
                        o = res.scalar_one_or_none()
                        if o and o.status == 'WAITING_SMS':
                            # تشفير sms_code و full_sms قبل التخزين.
                            o.sms_code = encrypt_value(sms_code) if sms_code else None
                            o.full_sms = encrypt_value(check.get('full_sms')) if check.get('full_sms') else None
                            o.status = 'COMPLETED'
                            o.completed_at = datetime.now(timezone.utc)
                            await session.commit()
                    # عرض الكود في popup بدل edit_text الدائم.
                    # [NAV-CAT v3.0 / المرحلة 3] عبر مفتاح locale + الإجابة
                    # الواحدة (كانت الإجابة الثانية بعد «جاري الإلغاء»).
                    await answer_once(
                        callback,
                        get_text("sms_code_popup", lang, code=sms_code)[:200],
                        show_alert=True)
                    await _show_active_order(callback.message, order_id, user_id,
                                             hist_page=callback_data.page)
                    return
        except Exception as e:
            logger.warning(f"API Cancel failed #{order_id}: {e}")
            api_cancelled = False

    if not api_cancelled:
        logger.error(f"[SMS-Cancel] API cancel failed for order #{order_id} — رصيد المستخدم لم يُسترد")
        # [المرحلة 3 — 3.7/P-74] شاشة نهاية بأزرار بدل نص ميت.
        try:
            await callback.message.edit_text(
                get_text("sms_cancel_api_failed", lang),
                reply_markup=build_orders_end_keyboard(lang))
        except Exception:
            pass
        await answer_once(callback)
        return
    try:
        # ترتيب قفل موحَّد User → SmsOrder لمنع deadlock مع purchase
        async with db_manager.get_session() as session:
            user_res = await session.execute(
                select(User).where(User.telegram_id == user_id).with_for_update()
            )
            user_obj = user_res.scalar_one_or_none()
            if not user_obj:
                await session.rollback()
                return await answer_once(callback, get_text("err_account_not_found", lang), show_alert=True)
            res = await session.execute(select(SmsOrder).where(SmsOrder.id == order_id).with_for_update())
            o = res.scalar_one_or_none()
            if o and o.status == 'WAITING_SMS' and not o.is_refunded:
                # تحديث الرصيد داخل نفس الجلسة بدل wallet_service
                user_obj.balance += o.price_cents
                from database.models import FinancialLog
                session.add(FinancialLog(
                    user_id=user_id, amount=o.price_cents,
                    balance_before=user_obj.balance - o.price_cents,
                    balance_after=user_obj.balance,
                    type="REFUND", reason=f"إلغاء طلب #{order_id}"
                ))
                o.status = 'CANCELLED'
                o.is_refunded = True
                o.completed_at = datetime.now(timezone.utc)
                await session.commit()
                # [NAV-CAT v3.0 / المرحلة 3 — 3.7/P-41] نهاية الإلغاء الناجح
                # حية: [🔄 طلب رقم جديد] + [⬅️ رجوع للسجل] — كان نصاً بلا مخرج.
                await callback.message.edit_text(get_text("sms_cancelled_text", lang,
                    amount=f"{o.price_cents/100:.2f}"), parse_mode="HTML",
                    reply_markup=build_orders_end_keyboard(lang))
            else:
                await session.rollback()
                await answer_once(callback, get_text("sms_idempotency_in_progress", lang))
    except Exception as e:
        logger.error(f"Cancellation error #{order_id}: {e}")
        # [NAV-CAT v3.0 / P0-0.10 — R14] استثناء بعد نداءات المزوّد البطيئة —
        # answer_once يبتلع أي إجابة ثانية بأمان.
        await answer_once(callback, get_text("sms_cancel_error", lang), show_alert=True)


__all__ = [
    "sms_confirm_purchase",
    "sms_order_view",
    "sms_reveal_phone",
    "sms_reveal_code",
    "sms_refresh",
    "sms_resend",
    "sms_cancel",
    "logger",
]
