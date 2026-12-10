"""handlers/payments_code.py — [V20-P6/D-8 — O-8] **شواهد قبر مسار
«نوع الطريقة»** (كان «الخطوة الرابعة» عند الإضافة + زر ⚙️ عند التحرير).

[V20-P6 حذف نهائي بإسناد قرار المالك O-8 / D-8]: مسار اختيار نوع الطريقة
كاملاً حُذف — تحويل نوع طريقة قائمة = محرم: **الطريقة تولد من مسارها
الصحيح وتعيش فيه** (الإضافة اليدوية من ap_kind_manual · القدرة التلقائية
من شاشة المزوّد apa_screen/apa_create_*) — جذر بلاغ الميدان A8 («خيارات
تشبه اليدوي وتحويلات متشنجة لا تلائم منطق التلقائي»: شاشة تحرير مشتركة
كانت تعرض تعليمات ميتة للتلقائي + زر نوع بتسميات مبتورة).

الباقي هنا (R13 — أزرار الرسائل القديمة العالقة تُجاب بلطف لا بانهيار):
  * ``ap_add_cancel`` — **حي**: زر الإلغاء على شاشة تعليمات الإنجليزية
    للمسار اليدوي (payments_manual) — يعيد للشاشة المجمَّعة.
  * ``ap_code_edit`` — شاهد قبر: زر «⚙️ نوع الطريقة» من رسائل ما قبل V20
    يُجاب بلطف ويُعاد للشاشة المجمَّعة (مسار الكود غير موجود أصلاً).
"""
import logging
from typing import Any

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext

from handlers.payments import _display_payment_methods_list
from services.permission_service import permission_service
from utils.translations import get_text, get_user_language

router = Router()
logger = logging.getLogger(__name__)


def get_user_language_of(user):
    return get_user_language(user)


@router.callback_query(F.data == "ap_add_cancel")
async def admin_add_pay_cancel(callback: types.CallbackQuery, state: FSMContext, user: Any):
    """إلغاء إضافة طريقة الدفع (زر حي على شاشة تعليمات الإنجليزية اليدوية)
    — لا يُحفظ شيء والعودة للشاشة المجمَّعة."""
    await state.clear()
    await _display_payment_methods_list(callback, user, edit_message=True)
    await callback.answer()


@router.callback_query(F.data == "ap_code_edit")
async def admin_edit_pay_code_tombstone(callback: types.CallbackQuery, user: Any):
    """[V20-P6/D-8 — R13] شاهد قبر: زر «⚙️ نوع الطريقة» حُذف نهائياً
    (تحويل نوع طريقة قائمة = محرم — الطريقة تولد من مسارها الصحيح).
    الأزرار العالقة في رسائل ما قبل V20 تُجاب بلطف وتُعاد للشاشة
    المجمَّعة — لا انهيار ولا alert مضلل."""
    lang = get_user_language_of(user)
    if not permission_service.has_permission(user.role, "manage_payment_methods"):
        return await callback.answer(get_text("err_no_permission", lang), show_alert=True)
    await callback.answer(get_text("adm_paym_stale_flow", lang), show_alert=True)
    await _display_payment_methods_list(callback, user, edit_message=True)
