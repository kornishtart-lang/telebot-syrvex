# admin_states.py — المصدر الوحيد للحقيقة لكل States
# منقول من: admin.py (AdminState) + admin_fsm.py (CategoryEditState, ProductAddState, ProductEditState, ProductFieldEditState)
# المرحلة 1 من خطة إعادة الهيكلة الجراحية

from aiogram.fsm.state import State, StatesGroup


class AdminState(StatesGroup):
    """حالات تدفق العمليات الإدارية (FSM)

    [P3-V2 / AD-7 / AD-09-13] الحالات الميتة حُذفت (معرفة بلا أي معالج):
    waiting_for_reject_reason و waiting_for_signup_bonus_recipient —
    جرد آلي (grep) أثبت صفر مستدعين لهما في المستودع كله.
    """
    # منقول من admin.py سطر 74
    waiting_for_cat_name = State()
    waiting_for_user_id = State()
    waiting_for_new_balance = State()
    waiting_for_referral_commission_percentage = State()
    waiting_for_signup_bonus = State()  # legacy — kept for backward compat
    waiting_for_signup_bonus_referrer_amount = State()  # [BLUEPRINT-UI] مبلغ مكافأة المحيل
    waiting_for_signup_bonus_referred_amount = State()  # [BLUEPRINT-UI] مبلغ مكافأة المستخدم الجديد
    waiting_for_force_join_channel = State()  # [FORCE-JOIN]


class CategoryEditState(StatesGroup):
    # منقول من admin_fsm.py سطر 50
    waiting_for_new_name = State()
    waiting_for_new_description = State()  # تعديل النص التوضيحي
    waiting_for_margin = State()  # [PHASE_9 / T9.3] هامش القسم المُدار بالمزود


class ProductAddState(StatesGroup):
    # منقول من admin_fsm.py سطر 53
    waiting_for_name = State()
    waiting_for_description = State()
    waiting_for_price = State()
    waiting_for_inventory_type = State()  # الحالة الجديدة للتفرع
    waiting_for_stock = State()
    waiting_for_player_id_flag = State()
    waiting_for_inventory_items = State()


# [P3-V2 / AD-7 / AD-09-13] ProductEditState كاملة حُذفت — معرفة بلا أي
# معالج (جرد grep = صفر مستدعين؛ شاشة التحرير الحية عبر pedit_* callbacks).

class ProductFieldEditState(StatesGroup):
    # منقول من admin_fsm.py سطر 66
    waiting_for_name = State()
    waiting_for_price = State()
    waiting_for_stock = State()


# حالات FSM مستقلة لإضافة عناصر المخزون — لا تشارك ProductAddState.
# الكود القديم كان يُعيد استخدام ProductAddState.waiting_for_inventory_items من تدفق
# إضافة المنتج الجديد، مما يُسبب تضارب state عند استخدامه من admin_inventory_add_start
# (products flow vs inventory flow). حالة منفصلة تمنع الـ cross-talk.
class InventoryAddState(StatesGroup):
    """حالات FSM مستقلة لإضافة عناصر مخزون لمنتج موجود."""
    waiting_for_items = State()


# [PHASE_9 / T10] حالات FSM للوحة المزودين — تدوير المفاتيح بخطوتين (مفتاح
# ثم سر)، الهوامش (عام + قسم)، ونص إثبات الإكمال اليدوي للطلبات المعلقة.
class ProviderKeysState(StatesGroup):
    """تدوير مفاتيح API (SUPER_ADMIN): الخطوة 1 المفتاح ← الخطوة 2 السر."""
    waiting_for_api_key = State()
    waiting_for_secret_key = State()


class ProviderMarginState(StatesGroup):
    """هوامش المزود: الافتراضي العام أو قسم مُدار بعينه."""
    waiting_for_default = State()
    waiting_for_category = State()


class ProviderManualState(StatesGroup):
    """الحسم اليدوي للطلب المعلق: نص إثبات التسليم الخارجي (إكمال يدوي)."""
    waiting_for_proof = State()


# [NAV-CAT v3.0 / المرحلة 5 — 5.4/P-30] الاسم العربي للعبة في محرر
# اللائحة البيضاء (كتابة KV عبر settings_service — بلا لمس DB مباشر).
class ProviderWlNameState(StatesGroup):
    """تعديل الاسم العربي للعبة في اللائحة البيضاء."""
    waiting_for_name = State()




class CategoryAddState(StatesGroup):
    """حالات FSM لإضافة قسم جديد (مع دعم الأقسام الفرعية)"""
    waiting_for_name = State()
    waiting_for_parent = State()        # اختيار القسم الأب أو "بدون أب"
    waiting_for_description = State()   # اختياري — /skip للتخطي


# [NAV-CAT v3.0 / المرحلة 5] حالات بحث لوحة الأدمن:
#   - AdminProductSearchState: بحث المنتجات بالاسم الجزئي (5.1/P-27).
#   - AdminOrderSearchState: بحث الطلبات برقمها (5.2/P-28).
class AdminProductSearchState(StatesGroup):
    """بحث منتجات الأدمن — خطوة إدخال واحدة (ILIKE على products.name)."""
    waiting_for_query = State()


class AdminOrderSearchState(StatesGroup):
    """بحث الطلبات برقمها — خطوة إدخال واحدة تفتح شاشة التفاصيل القائمة."""
    waiting_for_order_id = State()

# [NAV-CAT v3.0 / P0-0.9] CartStates انتقلت إلى ملف حالات المستخدم —
# modules/users/handlers/user_states.py (رحلة كوبون السلة رحلة زبون لا
# إدارية)؛ الاستيراد الوحيد المحدَّث في handlers/cart.py.