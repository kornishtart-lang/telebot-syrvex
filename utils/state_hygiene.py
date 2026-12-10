"""utils/state_hygiene.py — حرس حالة التنقل الموحَّد (NAV-CAT v3.0 / A.3).

[PHASE_0 / P0-0.3 + P0-0.12] قاعدة R12: كل مسح حالة يحدد قائمة حفظ صريحة —
لا ``state.clear()`` العمياء التي تمسح بيانات حية بلا تمييز (P-37: تمسح
``selected_provider_id`` و``applied_coupon`` وبيانات الكتالوج الجارية).

الدوال:
  - ``_clear_journey_state(state, keep=...)``: مسح بيانات رحلة/شاشة مع حفظ
    مفاتيح صريحة (الافتراضي: ``selected_provider_id`` فقط) + إسقاط حالة
    FSM (``set_state(None)``).
  - ``admin_cancel_clear(state, keep=())``: مساعد مسح حالة الأدمن عند وجهات
    الإلغاء/الرجوع الإدارية (P-66) — نفس الآلية؛ بنيت في المرحلة 0
    ويُستهلك التطبيق الشامل في المهمة 5.12 (المرحلة 5).
"""
import logging

from aiogram.fsm.context import FSMContext

logger = logging.getLogger(__name__)

#: المفاتيح المحفوظة افتراضياً عند مسح رحلة المستخدم:
#: - ``selected_provider_id``: اختيار مزوّد SMM/SMS (P-37 — يُحمى من المسح؛
#:   يُبنى عليه اتجاه inline في المراحل التالية).
DEFAULT_USER_KEEP: tuple = ("selected_provider_id",)


async def _clear_journey_state(state: FSMContext, keep: tuple = DEFAULT_USER_KEEP) -> None:
    """مسح بيانات رحلة المستخدم مع قائمة حفظ صريحة + إسقاط حالة FSM.

    تحل محل ``state.clear()`` العمياء في جذور التنقل (smm_main/sms_main/cart)
    — تُطابقها في التأثير على الحالة، لكنها تحفظ المفاتيح المذكورة في
    ``keep`` فقط (R12). ``state=None`` = no-op آمن (معالجات مستقبلية بلا FSM).
    """
    if state is None:
        return
    try:
        data = await state.get_data()
    except Exception as exc:
        logger.warning("_clear_journey_state: get_data failed: %s", exc)
        data = {}
    preserved = {k: v for k, v in data.items() if k in keep}
    try:
        await state.set_data(preserved)
    except Exception as exc:
        logger.warning("_clear_journey_state: set_data failed: %s", exc)
    try:
        await state.set_state(None)
    except Exception as exc:
        logger.warning("_clear_journey_state: set_state(None) failed: %s", exc)


async def admin_cancel_clear(state: FSMContext, keep: tuple = ()) -> None:
    """مسح حالة الأدمن عند وجهات الإلغاء/الرجوع الإدارية (P-66 / R12).

    النمط المرجعي القائم: ``admin_modes.py:110`` و``admin_settings.py:145``
    (مسح كامل قبل العرض). بنيت هنا كآلية موحَّدة في المرحلة 0؛ التطبيق
    الشامل على كل وجهات الإلغاء الإدارية (كوبونات/مفاتيح/إعدادات/فريق/
    استعادة/لوحتا SMM وSMS) في المهمة 5.12 من المرحلة 5.

    ``keep`` فارغ افتراضياً: إلغاء الأدمن يوقف التدفق كلياً — لا مفاتيح
    تُحفظ إلا ما يمرره المستدعي لاحقاً (مثل ``target_id`` عند الحاجة).
    """
    await _clear_journey_state(state, keep=keep)


__all__ = ["_clear_journey_state", "admin_cancel_clear", "DEFAULT_USER_KEEP"]
