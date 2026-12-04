"""modules/wallet/handlers/states.py — مجموعات FSM للمحفظة
[PLAN_TSA v2.0 / PHASE_15 — 15-ج-1/ج-3].

فُصلت من modules/wallet/handlers/wallet.py (خطوة سلامة النقل الحرفي 15-ج-1)
لتجنب الاستيراد الدائري بين wallet.py (Facade) والمعالجات المنتقلة
(deposit_manual/deposit_auto/deposit_crypto/withdraw_user) — wallet.py يعيد
تصديرها حرفياً (عرف ADR-0003: كل مستورد قائم يعمل بلا أي تغيير).

[15-ج-3 / D4-map] ``DepositState.waiting_for_tx_id`` هي الحالة الجديدة لرقم
العملية — **ضمن DepositState القائم لا StatesGroup جديد** (خطة §7-ج-3 حرفياً).
"""
from aiogram.fsm.state import State, StatesGroup


class DepositState(StatesGroup):
    waiting_for_method = State()
    waiting_for_amount = State()
    waiting_for_proof = State()
    # [PLAN_TSA v2.0 / PHASE_15 — 15-ج-3] رقم العملية للمسار التلقائي (شام/سيريتيل)
    waiting_for_tx_id = State()
    # [PLAN_TSA v2.0 / PHASE_16 — 16-4] اختيار شبكة الكريبتو (tsa_net:)
    waiting_for_network = State()
    # [V13-CURRENCY-NATIVE] اختيار عملة التحويل لشام كاش (ل.س/$) قبل المبلغ
    waiting_for_currency = State()


# [BLUEPRINT-FIX-2.1] حالة FSM للأدمن عند إدخال المبلغ المخصص
class AdminDepositApprovalState(StatesGroup):
    waiting_for_custom_amount = State()


# [PLAN_TSA v2.0 / PHASE_18 — 18-و] رحلة سحب المستخدم (FSM كامل في الملف)
class WithdrawState(StatesGroup):
    waiting_for_amount = State()
    waiting_for_destination = State()
    waiting_for_confirm = State()
