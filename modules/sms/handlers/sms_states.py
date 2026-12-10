"""
modules/sms/handlers/sms_states.py — حالات FSM لموديول SMS.

[PHASE_12] SmsState كانت معرَّفة في المصدر داخل
modules/admin/handlers/admin_states.py — الوجهة لا تملك ملف admin_states،
فتُنقل إلى هذا الملف الجديد (خطة النقل §4.2) ويُحدَّث الاستيراد في
المعالجات (نفس الحالتان، لا تغيير في المنطق).

[NAV-CAT v3.0 / المرحلة 3 — 3.2] حالة ``waiting_search_query`` للبحث
النصي داخل البوت — نقل مباشر لنمط SmmState (HOTFIX-3): يستقبل نص
البحث ثم تُعرض النتائج المرتبة (بلا حالة — التنقل بالأزرار).
"""
from aiogram.fsm.state import State, StatesGroup


class SmsState(StatesGroup):
    """منقولة من sms_user.py — المصدر الوحيد للحقيقة

    [NAV-CAT v3.0 / P0-0.12] ``waiting_search`` حُذفت — حالة ميتة بصفر
    مستدعين في المستودع كله (جرد grep: لا معالج ولا set_state يلمسها؛
    البحث داخل البوت عبر inline لا يمر ب FSM) — نفس صنف الحذف الموثق
    في AdminState أعلاه. أعادتها المرحلة 3 باسم/عقد مختلفين
    (``waiting_search_query`` بنمط SMM) بعد أن صار لها معالج فعلي.
    """
    waiting_search_query = State()
    waiting_confirm = State()
