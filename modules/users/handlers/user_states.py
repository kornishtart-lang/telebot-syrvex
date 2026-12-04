"""modules/users/handlers/user_states.py — حالات FSM لرحلات الزبون.

[NAV-CAT v3.0 / P0-0.9 — قرار تفعيل CancelCallback] CartStates انتقلت من
modules/admin/handlers/admin_states.py إلى ملف حالات المستخدم — رحلة كوبون
السلة رحلة **زبون** لا إدارية؛ إقامتها في ملف الأدمن كانت تكسر عرف
«حالات كل موديول في ملف حالاته». نفس الحالتين بلا تغيير في المنطق
(خطة النقل: تحديث الاستيراد في handlers/cart.py وحده — الصدق الوحيد).
"""
from aiogram.fsm.state import State, StatesGroup


class CartStates(StatesGroup):
    """منقولة من admin_states.py — المصدر الوحيد للحقيقة"""
    waiting_for_coupon = State()
