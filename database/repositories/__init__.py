"""database.repositories — تقسيم DatabaseManager إلى 7 مستودعات متخصصة.

القائمة:
  - UserRepository       : المستخدمون + الإحالات (Referral)
  - OrderRepository      : الطلبات (استعلامات فقط)
  - ProductRepository    : المنتجات + الأقسام
  - CouponRepository     : الكوبونات
  - CartRepository       : سلة التسوق
  - WalletRepository     : المحفظة + الشحنات (deposits) + طرق الدفع
  - AuditRepository      : سجلات التدقيق + الإعدادات العامة

الـ DatabaseManager في database/manager.py يعمل كـ Facade يفوِّض كل استدعاء
إلى المستودع المناسب بنفس الـ signature، لذلك أي ملف يستدعي:
    from database.manager import db_manager
يعمل دون أي تغيير.
"""
from .user_repository import UserRepository
from .order_repository import OrderRepository
from .product_repository import ProductRepository
from .coupon_repository import CouponRepository
from .cart_repository import CartRepository
from .wallet_repository import WalletRepository
from .audit_repository import AuditRepository

__all__ = [
    "UserRepository",
    "OrderRepository",
    "ProductRepository",
    "CouponRepository",
    "CartRepository",
    "WalletRepository",
    "AuditRepository",
]
