import logging
from html import escape
from typing import Any
from aiogram import Router, types, F
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from services.payment_service import payment_service
from services.permission_service import permission_service
from utils.translations import get_text, get_user_language
from modules.admin.handlers.admin_panel import admin_panel

router = Router()
logger = logging.getLogger(__name__)

class PaymentMethodStates(StatesGroup):
    waiting_for_name = State()
    waiting_for_details = State()
    waiting_for_code = State()          # [PLAN_TSA / ج-9] الخطوة الرابعة: نوع الطريقة
    # [V21.2/FIX-EN-STEP] حالة مخصصة لخطوة الإنجليزية في **مسار الإضافة** —
    # كانت تُعيد استخدام waiting_for_edit_details (حالة التحرير) فيبتلعها
    # معالج التحرير الأب (معالجات الأب تُفحص قبل معالجات الأبناء في aiogram)
    # فيرى «لا يوجد method_id» ويصرخ «انتهت صلاحية العملية» — جذر بلاغ
    # الميدان: كل محاولة إتمام إضافة طريقة يدوية بالنص كانت تفشل، والتخطي
    # وحده ينجو (الكولباك لا يمر عبر معالجات الرسائل).
    waiting_for_en = State()
    waiting_for_edit_name = State()
    waiting_for_edit_details = State()
    waiting_for_edit_status = State()
    waiting_for_edit_code = State()    # [PLAN_TSA / ج-9] زر [⚙️ نوع الطريقة] عند التحرير

async def _display_payment_methods_list(update_obj: types.Message | types.CallbackQuery, user: Any, edit_message: bool = False):
    """[V20-P6/D-8 — O-8] الشاشة المجمَّعة: **مجموعتان منفصلتان** —
    ⚡ تلقائي (صف لكل قدرة مزوّد: زرّها يقود لشاشة المزوّد حصراً — لا
    تحرير اسم/تعليمات للتلقائي في أي سطح جديد: تعليماتها ميتة أصلاً لأن
    رحلة الزبون لا تقرؤها قط، جذر بلاغ A8) · 🧾 يدوي (تحرير + حذف كما
    كان). زرّا الإضافة منفصلان: «➕ طريقة يدوية» (مسار ap_kind_manual)
    و«➕ طريقة تلقائية» (شاشة المزوّد apa_screen) — القائمة المسطحة
    المختلطة انتهت (بلاغ الميدان A8: «خيارات تشبه اليدوي وتحويلات
    متشنجة لا تلائم منطق التلقائي»).

    نص الشاشة: حالة كل قدرة تلقائية **بمقياس deposit_readiness** (نفس
    مقياس التوجيه والشارة — لا وعد كاذب) + اليدوية بحالتها (نشطة/معطلة).
    """
    try:
        lang = get_user_language(user)
        methods = await payment_service.get_all_payment_methods(only_active=False)

        from handlers.payments_auto import _AUTO_CAPABILITIES, _auto_status
        from utils.callback_factories import TsaAdminCallback

        builder = InlineKeyboardBuilder()
        lines = [get_text("adm_paym_title", lang),
                 get_text("adm_paym_group_auto", lang)]
        by_code = {m.code: m for m in methods if getattr(m, "code", None)}

        # ── مجموعة ⚡ التلقائية: صف لكل قدرة → شاشة المزوّد مباشرة ──
        for provider, code, name_key, label_key, which in _AUTO_CAPABILITIES:
            existing = by_code.get(code)
            status = await _auto_status(provider, lang)
            # [V21.1/FIX-T3 — بلاغ ميداني: «إعدادات المزوّد 3 مرات»] كان
            # النص واحداً لكل القدرات (سيريتيل/شام/USDT) — ثلاثة أزرار
            # متطابقة النص لمهام مختلفة. كل زر يحمل الآن اسم قدرته.
            provider_btn = types.InlineKeyboardButton(
                text=get_text("apa_provider_btn_named", lang,
                              name=get_text(name_key, lang)),
                callback_data=TsaAdminCallback(
                    action="keys" if provider == "tsa_crypto"
                    else "provider", value=which).pack())
            if existing:
                mark = "✅" if existing.is_active else "🚫"
                lines.append(
                    f"{mark} {get_text(label_key, lang)} — "
                    + get_text("apa_row_exists", lang, status=status))
            else:
                # [D-8] حالة الجاهزية تظهر للقدرة أياً كان وجود صف الزبائن —
                # الأدمن يرى النواقص قبل إنشاء الطريقة أصلاً.
                lines.append(
                    f"➖ {get_text(label_key, lang)} — "
                    + get_text("apa_row_missing", lang)
                    + " · " + status)
            builder.row(provider_btn)

        # ── مجموعة 🧾 اليدوية: تحرير + حذف كما كان (R13) ──
        lines.append(get_text("adm_paym_group_manual", lang))
        for m in methods:
            if getattr(m, "code", None):
                continue          # التلقائي يُدار من المزوّد حصراً (D-8)
            # [NAV-CAT v3.0 / 5.16/P-72-ب] زر الحذف يقود لشاشة تأكيد
            # (ap_del_ask_) — كان الحذف فورياً من أول ضغطة.
            # [D-8] قائمة اليدوية بحالتها نصاً + أزرار (تحرير + حذف — R13)
            if m.is_active:
                lines.append(f"✅ {escape(m.name)}")
                builder.row(
                    types.InlineKeyboardButton(text=f"✅ {escape(m.name)}", callback_data=f"ap_edit_{m.id}"),
                    types.InlineKeyboardButton(text=get_text("adm_paym_delete_btn", lang), callback_data=f"ap_del_ask_{m.id}")
                )
            else:
                lines.append(f"🚫 {escape(m.name)} "
                             f"({get_text('adm_paym_disabled_label', lang)})")
                # FIX BUG-SEC-004: طريقة معطّلة — زر تعديل + زر حذف نهائي
                builder.row(
                    types.InlineKeyboardButton(text=f"🚫 {escape(m.name)} ({get_text('adm_paym_disabled_label', lang)})", callback_data=f"ap_edit_{m.id}"),
                    types.InlineKeyboardButton(text=get_text("adm_paym_delete_final_btn", lang), callback_data=f"ap_del_ask_{m.id}")
                )

        # زرّا الإضافة المنفصلان (مساران منفصلان تماماً — D-8)
        builder.row(
            types.InlineKeyboardButton(
                text=get_text("ap_choose_manual", lang),
                callback_data="ap_kind_manual"),
            types.InlineKeyboardButton(
                text=get_text("ap_choose_auto", lang),
                callback_data="apa_screen"))
        builder.row(types.InlineKeyboardButton(text=get_text("btn_back", lang), callback_data="adm_main_back"))

        text = "\n".join(lines)
        if edit_message and isinstance(update_obj, types.CallbackQuery):
            await update_obj.message.edit_text(text, reply_markup=builder.as_markup(), parse_mode="HTML")
        elif isinstance(update_obj, types.Message):
            await update_obj.answer(text, reply_markup=builder.as_markup(), parse_mode="HTML")
        elif isinstance(update_obj, types.CallbackQuery):
            await update_obj.message.answer(text, reply_markup=builder.as_markup(), parse_mode="HTML")
    except Exception as e:
        logger.error(f"Error in _display_payment_methods_list: {e}")
        if isinstance(update_obj, types.CallbackQuery):
            await update_obj.answer(get_text("err_internal_error", get_user_language(user)), show_alert=True)
        elif isinstance(update_obj, types.Message):
            await update_obj.answer(get_text("err_internal_error", get_user_language(user)))

@router.callback_query(F.data == "adm_paym")
async def admin_payment_methods_main(callback: types.CallbackQuery, user: Any):
    try:
        lang = get_user_language(user)
        if not permission_service.has_permission(user.role, "manage_payment_methods"):
            return await callback.answer(get_text("err_no_permission", lang), show_alert=True)
        await _display_payment_methods_list(callback, user, edit_message=True)
    except Exception as e:
        logger.error(f"Error in admin_payment_methods_main: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)), show_alert=True)

@router.callback_query(F.data == "ap_add")
async def admin_add_pay_tombstone(callback: types.CallbackQuery, user: Any):
    """[V20-P6/D-8 — O-8 · R13] شاهد قبر: زر «➕ إضافة» القديم كان يقود
    لشاشة **اختيار النوع** (ذلك المسار حُذف نهائياً: تحويل
    نوع طريقة قائمة = محرم، الطريقة تولد من مسارها الصحيح وتعيش فيه).
    الشاشة المجمَّعة تحمل زرّي الإضافة مباشرة — الزر القديم العالق في
    رسائل ما قبل V20 يعيد إليها بلطف (لا انهيار)."""
    try:
        lang = get_user_language(user)
        if not permission_service.has_permission(user.role, "manage_payment_methods"):
            return await callback.answer(get_text("err_no_permission", lang), show_alert=True)
        await _display_payment_methods_list(callback, user, edit_message=True)
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in admin_add_pay_tombstone: {e}")
        await callback.answer(get_text("err_internal_error", get_user_language(user)), show_alert=True)


# ── [V21.2-FSM-ESCAPE — بلاغ الميدان: «/start أصبح اسم الطريقة»] ─────────────
# /start (وأي أمر) أثناء خطوات طرق الدفع كان يُقرأ **مدخلاً للرحلة**: معالج
# الحالة يلتقط أي رسالة (بلا فلتر نص) والراوتر مسجّل في main.py قبل راوتر
# /start — نفس جذر V15-FSM-ESCAPE في المحفظة (نفس النمط الحرفي، والسبب
# نفسه: raw_state يُقرأ مرة عند بدء معالجة التحديث فلا يُمسح ثم يُمرَّر).
# المعالج هنا مسجّل **قبل** معالجات الحالات في هذا الراوتر فيفوز بها جميعاً،
# ويسمّي وجهته بنفسه بشكل حتمي:
#   * /start → استدعاء cmd_start الحقيقي مباشرة (القائمة الرئيسية).
#   * أي أمر آخر → إشعار إلغاء + الشاشة المجمّعة (وجهة الإلغاء المنطقية).
from aiogram.filters import StateFilter  # noqa: E402

_PAYMENT_FSM_STATES = (
    PaymentMethodStates.waiting_for_name,
    PaymentMethodStates.waiting_for_details,
    PaymentMethodStates.waiting_for_code,
    PaymentMethodStates.waiting_for_en,
    PaymentMethodStates.waiting_for_edit_name,
    PaymentMethodStates.waiting_for_edit_details,
    PaymentMethodStates.waiting_for_edit_status,
    PaymentMethodStates.waiting_for_edit_code,
)


@router.message(F.text.startswith("/"), StateFilter(*_PAYMENT_FSM_STATES))
async def payments_fsm_command_escape(message: types.Message, state: FSMContext,
                                      user: Any):
    """[V21.2-FSM-ESCAPE] مخرج طوارئ واحد لكل الأوامر داخل خطوات طرق
    الدفع: مسح الرحلة ثم تسمية الوجهة مباشرة — /start يعطي قائمة البداية
    الحقيقية (cmd_start)، وغيره إشعار إلغاء + الشاشة المجمّعة. لا أدمن
    عالق في رحلة إضافة/تحرير طريقة بعد اليوم مهما كتب."""
    lang = get_user_language(user)
    await state.clear()
    raw = (message.text or "").strip()
    if raw.startswith("/start"):
        try:
            from modules.users.handlers.user import cmd_start
            await cmd_start(message, state, user=user)
            return
        except Exception as exc:  # pragma: no cover — fallback آمن
            logger.error("V21.2-FSM-ESCAPE: تعذر استدعاء cmd_start: %s", exc)
    try:
        await message.answer(get_text("apm_fsm_cancelled", lang))
    except Exception:  # pragma: no cover
        pass
    await _display_payment_methods_list(message, user)


@router.message(PaymentMethodStates.waiting_for_name)
async def admin_add_pay_name(message: types.Message, state: FSMContext, user: Any):
    try:
        lang = get_user_language(user)
        if not permission_service.has_permission(user.role, "manage_payment_methods"):  # [HIGH-6 FIX] فحص صلاحية داخل FSM
            await state.clear()
            return await message.answer(get_text("err_no_permission", lang))
        # [V21.2/FIX-NAME-STEP] توجيه حسب المسار (نفس عرف admin_add_pay_finish):
        # manual → معالج المسار اليدوي (تحقق اسم صارم + ترويسة عربية صريحة)،
        # وإلا رحلة قديمة عالقة بلا ap_mode → شاهد قبر + الشاشة المجمّعة.
        # (كان المعالج القديم هنا يبتلع أي نص بلا تحقق — «/start» أصبح اسم
        # طريقة في الإنتاج — لأن معالج الأب يُفحص قبل معالج الابن فمعالج
        # manual_add_name المحقِّق لم يكن يصل إليها قط.)
        if (await state.get_data()).get("ap_mode") == "manual":
            from handlers.payments_manual import manual_add_name
            return await manual_add_name(message, state, user)
        await state.clear()
        await message.answer(get_text("adm_paym_stale_flow", lang))
        await _display_payment_methods_list(message, user)
    except Exception as e:
        logger.error(f"Error in admin_add_pay_name: {e}")
        await message.answer(get_text("err_internal_error", get_user_language(user)))
        await state.clear()

@router.message(PaymentMethodStates.waiting_for_details)
async def admin_add_pay_finish(message: types.Message, state: FSMContext, user: Any):
    try:
        lang = get_user_language(user)
        if not permission_service.has_permission(user.role, "manage_payment_methods"):  # [HIGH-6 FIX] فحص صلاحية داخل FSM
            await state.clear()
            return await message.answer(get_text("err_no_permission", lang))
        # [V19/PHASE_4/D-7] توجيه حسب المسار: manual → حفظ مباشر بلا
        # شاشة كود (الكود NULL مشتق من المسار).
        # [V20-P6/D-8] بلا ap_mode = رحلة إضافة قديمة عالقة من عهد ما
        # قبل V20 (كانت تقود لشاشة اختيار النوع — ذلك المسار حُذف نهائياً):
        # تُجاب بلطف وتُعاد للشاشة المجمَّعة (شاهد قبر — R13) — زرا
        # الإضافة هناك يبدآن المسارين الصحيحين مباشرة.
        if (await state.get_data()).get("ap_mode") == "manual":
            from handlers.payments_manual import manual_add_details
            return await manual_add_details(message, state, user)
        await state.clear()
        await message.answer(get_text("adm_paym_stale_flow", lang))
        await _display_payment_methods_list(message, user)
    except Exception as e:
        logger.error(f"Error in admin_add_pay_finish: {type(e).__name__}")
        await message.answer(get_text("adm_paym_add_failed", get_user_language(user)))

@router.callback_query(F.data.startswith("ap_del_ask_"))
@router.callback_query(F.data.startswith("ap_del_"))
async def admin_delete_pay_confirm(callback: types.CallbackQuery, state: FSMContext, user: Any):
    """[NAV-CAT v3.0 / المرحلة 5 — 5.16/P-72-ب] شاشة تأكيد قبل حذف طريقة
    الدفع (نمط adm_coup_delconf_ القائم) — الكولباك القديم ap_del_{id} من
    الرسائل المعلقة يقود للتأكيد نفسه (لا حذف فوري من أي سطح)."""
    lang = get_user_language(user)
    if not permission_service.has_permission(user.role, "manage_payment_methods"):
        return await callback.answer(get_text("err_no_permission", lang), show_alert=True)
    try:
        # استخراج المعرف بشكل آمن — ap_del_ask_{id} أو ap_del_{id}
        parts = callback.data.split("_")
        method_id = None
        for part in parts[2:]:
            if part.isdigit():
                method_id = int(part)
                break
        if method_id is None:
            # إذا كان callback داخلي مثل ap_edit_name، نحاول جلبه من state
            data = await state.get_data()
            method_id = data.get("method_id")
        if not method_id:
            return await callback.answer(get_text("adm_paym_delete_failed", lang))
        method = await payment_service.get_payment_method_by_id(method_id)
        name = escape(method.name) if method else str(method_id)
        builder = InlineKeyboardBuilder()
        builder.row(types.InlineKeyboardButton(
            text=get_text("adm_paym_del_confirm_btn", lang),
            callback_data=f"ap_delconf_{method_id}"))
        builder.row(types.InlineKeyboardButton(
            text=get_text("btn_cancel", lang), callback_data="adm_paym"))
        await callback.message.edit_text(
            get_text("adm_paym_del_confirm_title", lang, name=name),
            reply_markup=builder.as_markup(), parse_mode="HTML")
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in admin_delete_pay_confirm: {type(e).__name__}")
        await callback.answer(get_text("adm_paym_delete_failed", lang))


@router.callback_query(F.data.startswith("ap_delconf_"))
async def admin_delete_pay_execute(callback: types.CallbackQuery, state: FSMContext, user: Any):
    """تنفيذ الحذف بعد التأكيد (5.16)."""
    lang = get_user_language(user)
    if not permission_service.has_permission(user.role, "manage_payment_methods"):
        return await callback.answer(get_text("err_no_permission", lang), show_alert=True)
    try:
        # استخراج المعرف بشكل آمن
        parts = callback.data.split("_")
        method_id = None
        for part in parts[2:]:
            if part.isdigit():
                method_id = int(part)
                break
        if method_id is None:
            # إذا كان callback داخلي مثل ap_edit_name، نحاول جلبه من state
            data = await state.get_data()
            method_id = data.get("method_id")
        success = await payment_service.delete_payment_method(method_id, callback.from_user.id)
        if not success:
            return await callback.answer(get_text("adm_paym_delete_failed", lang))
        await callback.answer(get_text("adm_paym_delete_success", lang), show_alert=True)
        await _display_payment_methods_list(callback, user, edit_message=True)
    except Exception as e:
        logger.error(f"Error in admin_delete_pay_execute: {type(e).__name__}")
        await callback.answer(get_text("adm_paym_delete_failed", lang))

@router.callback_query(F.data == "adm_main_back")
async def payment_back_to_admin(callback: types.CallbackQuery, user: Any):
    """العودة للوحة الإدارة من قائمة طرق الدفع"""
    try:
        await admin_panel(callback, user)
    except Exception as e:
        logger.error(f"خطأ في payment_back_to_admin: {e}")
        await callback.answer("❌ خطأ.")

# [ج-9] مسار «نوع الطريقة» (الخطوة الرابعة + التحرير) في handlers/payments_code.py
# (فصل احتراماً لحد الـ500 سطر — الخط الأحمر 9) — يُوصل آخر الملف بعد كل تعريفاته.
from handlers import payments_code  # noqa: E402,F401
router.include_router(payments_code.router)

# [V19/PHASE_4/D-7 — O-7] توصيل راوتري المسارين المنفصلين (نمط
# payments_code القائم): اليدوي بلا خطوة كود، والتلقائي صف لكل قدرة.
from handlers import payments_manual  # noqa: E402
from handlers import payments_auto  # noqa: E402
from handlers import payments_edit  # noqa: E402
router.include_router(payments_manual.router)
router.include_router(payments_auto.router)
router.include_router(payments_edit.router)

# Compatibility aliases for callers and older tests importing handlers here.
admin_edit_pay_back = payments_edit.admin_edit_pay_back
_render_pay_edit_screen = payments_edit._render_pay_edit_screen
admin_edit_pay_start = payments_edit.admin_edit_pay_start
admin_edit_pay_name_prompt = payments_edit.admin_edit_pay_name_prompt
admin_edit_pay_name_process = payments_edit.admin_edit_pay_name_process
admin_edit_pay_details_prompt = payments_edit.admin_edit_pay_details_prompt
admin_edit_pay_details_process = payments_edit.admin_edit_pay_details_process
admin_toggle_pay_status = payments_edit.admin_toggle_pay_status
