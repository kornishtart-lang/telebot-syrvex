"""modules/smm/handlers/smm_states.py — حالات FSM لموديول SMM.

[PHASE_14] نمط SmsState (modules/sms/handlers/smm_states.py) بحقول SMM
(خطة §3.4): رحلة رابط → كمية → تأكيد.

[HOTFIX-3] حالة رابعة للبحث النصي داخل البوت (waiting_search_query) —
يستقبل نص البحث ثم تُعرض النتائج المرتبة (بلا حالة — التنقل بالأزرار).
"""
from aiogram.fsm.state import State, StatesGroup


class SmmState(StatesGroup):
    """رحلة شراء خدمة سوشيال: رابط → كمية → تأكيد + بحث نصي"""
    waiting_search_query = State()
    waiting_link = State()
    waiting_quantity = State()
    waiting_confirm = State()
