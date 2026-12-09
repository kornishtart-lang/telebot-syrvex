import enum

class OrderStatus(enum.Enum):
    """حالات الطلبات في النظام"""
    NEW = "NEW"                 # طلب جديد
    PENDING = "PENDING"         # قيد الانتظار
    PAID = "PAID"               # تم الدفع
    IN_PROGRESS = "IN_PROGRESS" # جاري التنفيذ
    COMPLETED = "COMPLETED"     # مكتمل
    CANCELLED = "CANCELLED"     # ملغي
    REFUNDED = "REFUNDED"       # مسترجع
    FAILED = "FAILED"           # فاشل

class StoreMode:
    """أوضاع تشغيل المتجر"""
    # AUTO removed — وضع AUTO بلا منطق تجاري فعلي، يُضلل المشرف
    MANUAL = "MANUAL"           # يدوي (مراجعة المشرف)
    MAINTENANCE = "MAINTENANCE" # وضع الصيانة
    EMERGENCY = "EMERGENCY"     # وضع الطوارئ (إيقاف شامل)

class UserRole:
    """رتب المستخدمين وصلاحياتهم"""
    SUPER_ADMIN = "SUPER_ADMIN" # مدير خارق (صلاحيات كاملة)
    ADMIN = "ADMIN"             # مدير (إدارة المنتجات والطلبات)
    OPERATOR = "OPERATOR"       # مشغل (إدارة الطلبات والمنتجات فقط)
    SUPPORT = "SUPPORT"         # دعم فني (مشاهدة الطلبات فقط)
    USER = "USER"               # مستخدم عادي

class ProductType:
    """أنواع المنتجات وطريقة تسليمها"""
    AUTOMATIC = "AUTOMATIC"     # تسليم تلقائي عبر API
    MANUAL = "MANUAL"           # تسليم يدوي من قبل الإدارة
    DISABLED = "DISABLED"       # منتج معطل حالياً

class CouponType(enum.Enum):
    """أنواع كوبونات الخصم"""
    PERCENT = "PERCENT"         # خصم نسبة مئوية
    # alias PERCENTAGE = "PERCENT" حُذِف — يُسبِّب التباس
    # في iteration: list(CouponType) يُرجِع عضوين بنفس القيمة، مما يكسر UI/admin
    # dropdowns ويُربك المطور. لا يوجد كود يستخدم CouponType.PERCENTAGE حالياً.
    FIXED = "FIXED"             # خصم مبلغ ثابت

class DepositStatus(enum.Enum):
    """حالات عمليات شحن الرصيد"""
    PENDING = "PENDING"         # قيد الانتظار
    APPROVED = "APPROVED"       # تمت الموافقة (بانتظار التأكيد المالي)
    COMPLETED = "COMPLETED"     # مكتملة (تمت إضافة الرصيد)
    REJECTED = "REJECTED"       # مرفوضة

class InventoryStatus(enum.Enum):
    """حالات عناصر المخزون التلقائي"""
    AVAILABLE = "AVAILABLE"     # متاح للبيع
    SOLD = "SOLD"               # تم بيعه
    RESERVED = "RESERVED"       # محجوز مؤقتاً (أثناء عملية الشراء)
    DISABLED = "DISABLED"       # معطل من قبل الإدارة

# [PHASE_12 / SMS] حالات طلبات الأرقام المؤقتة — منقولة حرفياً من
# bot_phase25_clean/database/constants.py (خطة نقل الميزة §5 - المرحلة 1).
# ترحيل 0010_sms_orders.sql ينشئ الـ enum المقابل smsorderstatus في PG
# (0004 أسقط النوع القديم مع الجدول القديم — 0010 ينشئه من جديد).
class SmsOrderStatus(str, enum.Enum):
    """حالات طلبات الأرقام المؤقتة (SmsOrder.status)"""
    PENDING = "PENDING"               # قيد الإنشاء قبل استدعاء المزود
    WAITING_SMS = "WAITING_SMS"       # الرقم مُخصَّص، بانتظار وصول الكود
    COMPLETED = "COMPLETED"           # وصل الكود واكتمل الطلب
    CANCELLED = "CANCELLED"           # أُلغي (يدوياً أو من المزود)
    EXPIRED = "EXPIRED"               # انتهت صلاحية الرقم دون وصول كود
    REFUNDED = "REFUNDED"             # (legacy) — نستخدم is_refunded flag الآن
    # أضفنا FAILED التي فاتت Phase 8 — لتحديد طلبات SMS
    # التي فشلت نهائياً (مثلاً provider error لا يمكن استرجاعه). migration_phase10
    # يُضيف القيمة إلى PostgreSQL ENUM.
    FAILED = "FAILED"                 # فشل الطلب نهائياً


# [PHASE_14 / SMM] حالات طلبات خدمات السوشيال ميديا — ميزة جديدة بُنيت من
# الصفر على عقد SMM Panel API v2 (خطة PHASE_14 §3.7). تختلف عن SMS في
# IN_PROGRESS (المزود قبل الطلب) وPARTIAL (تسليم جزئي باسترداد نسبي).
# ترجمة حالات المزود الحرفية (خطة §2.4):
#   Pending / Processing / In progress → IN_PROGRESS
#   Completed → COMPLETED · Partial → PARTIAL · Canceled → CANCELLED
# ترحيل 0011_smm_orders.sql ينشئ الـ enum المقابل smmorderstatus في PG.
class SmmOrderStatus(str, enum.Enum):
    """حالات طلبات خدمات السوشيال ميديا (SmmOrder.status)"""
    PENDING = "PENDING"               # أُنشئ الطلب وخُصم الرصيد، نداء المزود لم يكتمل
    IN_PROGRESS = "IN_PROGRESS"       # المزود قبِل الطلب (Pending/Processing/In progress)
    COMPLETED = "COMPLETED"           # تسليم كامل
    PARTIAL = "PARTIAL"               # تسليم جزئي (remains > 0) — استرداد نسبي
    CANCELLED = "CANCELLED"           # أُلغي (من المزود أو المستخدم) — استرداد كامل
    FAILED = "FAILED"                 # فشل الإرسال بعد الخصم — استرداد فوري كامل


# [PLAN_TSA v2.0 / PHASE_15 — 15-أ-6 / D3] أكواد طرق الدفع القابلة للقراءة
# الآلياً (payment_methods.code) → مزوّد الإيداع على صف PendingDeposit.
# الصفوف بلا كود = طرق يدوية كما هي (التوافق الخلفي R13).
PAYMENT_PROVIDER_CODES = {
    "sham_cash": "tsa_sham",        # إيداع شام كاش تلقائي عبر find_tx
    "syriatel_cash": "tsa_syriatel",  # إيداع سيريتيل كاش تلقائي عبر find_tx (الشرط الثلاثي D12)
    "usdt": "tsa_crypto",            # إيداع USDT كريبتو عبر white-label + webhook (PHASE_16)
}

# مزوّد الإيداع اليدوي القائم (كل الصفوف التاريخية والإيداعات اليدوية الجديدة)
PROVIDER_MANUAL = "manual"

# [V20-P4/D-9 — بلاغ الميدان C6 «معاملاتي كأنها مسحوبة من دليل بها أكواد»]
# أسماء عرض ودّية للمزوّدين في أسباب السجل المالي — مصدر واحد لجهتين:
#   * كتابةً: wallet_repository.complete_auto_verified_deposit (السبب الجديد
#     يُكتب بالاسم الودّي منذ الآن)؛
#   * قراءةً/تعقيماً: wallet_history._sanitize_reason (أي كود خام tsa_*
#     تاريخي مخزَّن في بيانات الإنتاج القديمة يُنظَّف **عند العرض** —
#     D-11: صفر ترحيلات في V20).
PROVIDER_DISPLAY_NAMES = {
    "tsa_sham": "شام كاش ⚡",
    "tsa_syriatel": "سيريتيل كاش ⚡",
    "apisyria_sham": "شام كاش ⚡",
    "apisyria_syriatel": "سيريتيل كاش ⚡",
    "tsa_crypto": "USDT",
}

# [V18 / PHASE_4 / D-10] الشبكات الكريبتوية صارت **قدرة مزوّد** تُقرأ من
# ProviderCapabilities.crypto_txid_networks (tsa=() — لا كريبتو على TSA
# بعد هدم الويبهوك · apisyria=("TRC20","BEP20") يوم تفعيلها). الثابت
# القديم حُذف (شبكات white-label ERC20/SOL/BTC/LTC/GRAM سقطت معه — خسارة
# موثقة O-4) — الرحلة الجديدة (TXID) تقرأ الشبكات من القدرات حصراً.

# [V18 / PHASE_4 / §6-أ-3] أكواد مؤهلة بالمزوّد لصفوف PendingDeposit الجديدة
# (القيم القديمة tsa_* تبقى مقروءة — توافق خلفي R13 للصفوف التاريخية).
# الربط code→(provider, method) يجري في طبقة الإيداع (لا في payment_methods).
PROVIDER_DEPOSIT_CODES = {
    ("tsa", "sham"): "tsa_sham",
    ("tsa", "syriatel"): "tsa_syriatel",
    ("apisyria", "sham"): "apisyria_sham",
    ("apisyria", "syriatel"): "apisyria_syriatel",
    ("apisyria", "usdt_trc20"): "apisyria_usdt_trc20",
    ("apisyria", "usdt_bep20"): "apisyria_usdt_bep20",
}

