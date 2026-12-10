"""
[PHASE_14 / SMM] SmmOrder model — co-located with the smm module.

نموذج طلبات خدمات السوشيال ميديا (متابعين/إعجابات/مشاهدات...) — ميزة
جديدة بُنيت من الصفر على عقد SMM Panel API v2 (خطة PHASE_14 §3.7).
النمط حرفياً بنيّة SmsOrder (modules/sms/models/sms_order.py) — نفس
Base.metadata و نفس _updated_at_column — لكن بجدول مستقل smm_orders
(الخط الأحمر §2.3: لا يُعاد استخدام orders ولا sms_orders أبداً).

25 عموداً: 22 حقلاً وظيفياً + 3 طوابع زمنية (created/completed/updated).
مسار الاستيراد ``from database.models import SmmOrder`` يعمل عبر إعادة
التصدير أسفل database/models.py (نفس نمط SmsOrder).
"""
from sqlalchemy import BigInteger, Boolean, Column, DateTime, Enum, ForeignKey, Integer, String
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from database.constants import SmmOrderStatus
from database.models import Base, _updated_at_column


class SmmOrder(Base):
    """طلبات خدمات السوشيال ميديا"""
    __tablename__ = 'smm_orders'
    id                  = Column(Integer, primary_key=True, autoincrement=True)
    user_id             = Column(BigInteger, ForeignKey('users.telegram_id'), nullable=False, index=True)
    # المزوّد المستخدم (سجل SMM المستقل — لا سجل مزودي الألعاب)
    provider_id         = Column(String, nullable=True, default="smmpro")
    # رقم الطلب لدى المزوّد (partner-id المقابل في عقد v2)
    provider_order_id   = Column(String, nullable=True, index=True)
    # رقم الخدمة v2 + بيانات العرض
    service_id          = Column(String, nullable=False)
    service_name        = Column(String, nullable=False)
    service_category    = Column(String, nullable=True)     # فئة المزوّد (Instagram Followers…)
    # الرابط المستهدف (OD-3: تخزين صريح — معلومة عامة — مع إخفاء بالسجلات)
    link                = Column(String(512), nullable=False)
    quantity            = Column(Integer, nullable=False)   # > 0 — السعر دالة الكمية
    # المالية (سنتات integers — Decimal داخل التطبيق حصراً)
    cost_cents          = Column(Integer, nullable=False)   # تكلفة المزوّد المقدّرة وقت الشراء
    price_cents         = Column(Integer, nullable=False)   # سعر البيع
    provider_charge_cents = Column(Integer, nullable=True)  # التكلفة الفعلية من status (للأرباح)
    refunded_cents      = Column(Integer, nullable=False, default=0)  # مجمع الاستردادات الفعلية
    # الحالة (آلة الحالات §2.4 — 6 قيم)
    status              = Column(Enum(SmmOrderStatus), default=SmmOrderStatus.PENDING,
                                 nullable=False, index=True)
    is_refunded         = Column(Boolean, default=False, nullable=False)  # true فقط عند استرداد كامل
    # التقدم من المزوّد
    start_count         = Column(Integer, nullable=True)     # العداد الابتدائي
    remains             = Column(Integer, nullable=True)     # الكمية غير المسلّمة
    # التعبئة (refill)
    refill_count        = Column(Integer, default=0, nullable=False)
    last_refill_at      = Column(DateTime(timezone=True), nullable=True)
    # قدرات الخدمة وقت الشراء (NAV-CAT v3.0 / المرحلة 1 — P-56): بيانات عرض
    # فقط — تُجمَّد قدرة الخدمة (refill/cancel) من كتالوج المزوّد وقت
    # execute_purchase كي تبقى بطاقة الطلب صحيحة حتى لو تغيّر الكتالوج لاحقاً.
    # لا منطق مالي هنا أبداً (الاستثناء الموثق في الخطة الشاملة 5.1-3).
    # الطلبات الأقدم من الترحيل 0012 = False (محافظة: الزر لا يظهر).
    service_refill      = Column(Boolean, default=False, nullable=False)
    service_cancel      = Column(Boolean, default=False, nullable=False)
    # منع تكرار تنبيه «طلب عالق» (OD-5: خطأ متكرر أو عمر > 72 ساعة)
    stuck_alerted       = Column(Boolean, default=False, nullable=False)
    # الطوابع الزمنية
    created_at          = Column(DateTime(timezone=True), server_default=func.now())
    completed_at        = Column(DateTime(timezone=True), nullable=True)
    updated_at          = _updated_at_column()
    user = relationship('User')
