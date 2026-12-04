"""
[PHASE_12 / SMS] SmsOrder model — co-located with the sms module.

منقول حرفياً من bot_phase25_clean/database/models.py (تعريف SmsOrder —
خطة نقل الميزة §5 - المرحلة 1: نفس 19 عموداً بنفس الأسماء والقيود
والتعليقات). النموذج ما زال مسجلاً في نفس Base.metadata، فكل الاستعلامات
القديمة تعمل دون تغيير.

مسار الاستيراد القديم ``from database.models import SmsOrder`` يستمر
بالعمل عبر إعادة التصدير أسفل database/models.py — نفس نمط ProxyOrder
التاريخي في المصدر.
"""
from sqlalchemy import BigInteger, Boolean, Column, DateTime, Enum, ForeignKey, Integer, String
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from database.constants import SmsOrderStatus
from database.models import Base, _updated_at_column


class SmsOrder(Base):
    """طلبات الأرقام المؤقتة"""
    __tablename__ = 'sms_orders'
    id               = Column(Integer, primary_key=True, autoincrement=True)
    user_id          = Column(BigInteger, ForeignKey('users.telegram_id'), nullable=False, index=True)
    service_id       = Column(String, nullable=False)
    service_name     = Column(String, nullable=False)
    country_id       = Column(String, nullable=False)
    country_name     = Column(String, nullable=False)
    smspool_order_id  = Column(String, nullable=True, index=True)   # حقل legacy — لا يُحذَف قبل أسبوع من المرحلة 5
    # حقول طبقة تجريد المزودين
    provider_id       = Column(String, nullable=True, default="smspool")   # المزود المستخدم
    provider_order_id = Column(String, nullable=True, index=True)          # معرف الطلب لدى المزود
    phone_number     = Column(String, nullable=True)
    sms_code         = Column(String, nullable=True)
    full_sms         = Column(String, nullable=True)
    cost_cents       = Column(Integer, nullable=False)
    price_cents       = Column(Integer, nullable=False)
    # [FINAL-FIX CORE-032] تغيير عمود status من String(50) إلى Enum(SmsOrderStatus)
    # ليطابق نمط Order.status (Enum(OrderStatus)). يوفر type-safety ويمنع إدراج
    # قيم غير معرَّفة. migration_final.sql يحتوي على أوامر SQL اللازمة لتحويل
    # العمود في قاعدة البيانات (CREATE TYPE + ALTER COLUMN).
    status           = Column(Enum(SmsOrderStatus), default=SmsOrderStatus.PENDING, nullable=False, index=True)
    is_refunded      = Column(Boolean, default=False, nullable=False)
    created_at       = Column(DateTime(timezone=True), server_default=func.now())
    expires_at       = Column(DateTime(timezone=True), nullable=True)
    completed_at     = Column(DateTime(timezone=True), nullable=True)
    # [FINAL-FIX CORE-038] إضافة updated_at للجدول الناقص.
    updated_at       = _updated_at_column()
    user = relationship('User')
