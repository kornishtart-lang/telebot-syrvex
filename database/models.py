import enum

from sqlalchemy import BigInteger, Column, DateTime, ForeignKey, Integer, Numeric, String, Text, Boolean, Enum, Index, text
from sqlalchemy.orm import DeclarativeBase, relationship
from sqlalchemy.sql import func
from database.constants import OrderStatus, CouponType, DepositStatus, InventoryStatus

# Type-safe enum for FinancialLog.type.
# Previously the column was free-form String, allowing typos like "REFUND" vs
# "REFUNDED". Now the DB enforces a closed set. Values were collected by
# auditing every call site that writes FinancialLog.type across the codebase
# (services/*, modules/*/services/*, modules/*/tasks/*, modules/*/handlers/*).
# Migration: ops/db/migrations/0003_types_and_indexes.sql sanitizes existing
# rows then ALTERs the column type to the native PG enum (Phase B baseline;
# originally migration_phase13_audit_log_indexes.sql — retired).
class FinancialLogType(str, enum.Enum):
    DEPOSIT = "DEPOSIT"
    DEPOSIT_APPROVED = "DEPOSIT_APPROVED"
    PURCHASE = "PURCHASE"
    CART_PURCHASE = "CART_PURCHASE"
    REFUND = "REFUND"
    COMMISSION = "COMMISSION"
    REFERRAL_COMMISSION = "REFERRAL_COMMISSION"
    REFERRAL_SIGNUP_BONUS = "REFERRAL_SIGNUP_BONUS"
    SIGNUP_BONUS = "SIGNUP_BONUS"
    REFERRAL_DEPOSIT_COMMISSION = "REFERRAL_DEPOSIT_COMMISSION"
    COMMISSION_CLAWBACK = "COMMISSION_CLAWBACK"
    WITHDRAWAL = "WITHDRAWAL"
    ADMIN_ADJUST = "ADMIN_ADJUST"
    ADJUSTMENT = "ADJUSTMENT"

# updated_at Column helper — يضيف عمود updated_at قابل
# للقيم الفارغة مع onupdate=func.now(). يجب إضافة migration SQL لتطبيق العمود
# فعلياً في قاعدة البيانات (SQLAlchemy لا يُعدِّل schema تلقائياً). مثال:
# ALTER TABLE users ADD COLUMN updated_at TIMESTAMPTZ;
# حتى تُضاف الـ migration، العمود هنا nullable فلا يُكسر INSERTs القديمة.
def _updated_at_column():
    return Column(DateTime(timezone=True), onupdate=func.now(), nullable=True)

class Base(DeclarativeBase):
    """الفئة الأساسية لنماذج قاعدة البيانات"""
    pass

class User(Base):
    """نموذج المستخدم"""
    __tablename__ = 'users'
    id = Column(Integer, primary_key=True, autoincrement=True)
    telegram_id = Column(BigInteger, unique=True, nullable=False, index=True)
    username = Column(String, nullable=True)
    first_name = Column(String, nullable=True)
    last_name = Column(String, nullable=True)
    balance = Column(BigInteger, default=0, nullable=False) # الرصيد بالسنتات
    role = Column(String, default='USER', nullable=False)
    language = Column(String, default='ar', nullable=False)
    is_blocked = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = _updated_at_column()  # 

    orders = relationship('Order', back_populates='user')
    cart_items = relationship('CartItem', back_populates='user')
    financial_logs = relationship('FinancialLog', back_populates='user')

class Category(Base):
    """نموذج الأقسام"""
    __tablename__ = 'categories'
    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String, nullable=False)
    is_active = Column(Boolean, default=True)
    # حقول الأقسام الفرعية والتوصيف
    parent_id = Column(Integer, ForeignKey('categories.id'), nullable=True, default=None)
    sort_order = Column(Integer, nullable=False, default=0)
    # [NAV-CAT v3.0 / المرحلة 5 — 5.3/P-25] أيقونة عرض القسم (إيموجي واحد
    # يُدار من منتقي الأيقونة في شاشة القسم) — NULL = الأيقونة الافتراضية.
    icon = Column(String(8), nullable=True)
    description_ar = Column(Text, nullable=True)
    description_en = Column(Text, nullable=True)
    subcategories = relationship('Category', back_populates='parent', foreign_keys='Category.parent_id')
    parent = relationship('Category', back_populates='subcategories', remote_side='Category.id', foreign_keys='Category.parent_id')
    products = relationship('Product', back_populates='category')
    # [PHASE_9 / 0005] أعمدة مزود ALU — بيانات فقط بلا FK جديد
    is_provider_managed = Column(Boolean, nullable=False, default=False)  # قسم مُدار بمزامنة المزود (كتالوج الألعاب)
    margin_percent = Column(Numeric(5, 2), nullable=True)  # تجاوز الهامش الطبقي — NULL = يرث الأب ثم العام
    # [PHASE_10 / P3-V2 / AD-2 — ترحيل 0008] إخفاء إداري: المزامنة لا تفعّل
    # قسماً عطّله الأدمن عمداً (يغلق AD-02 لجزء الأقسام).
    admin_disabled = Column(Boolean, nullable=False, default=False)
    # [PHASE_11 / MP2 — ترحيل 0009 / ADR-0022] نطاق المزود للأقسام المُدارة:
    # provider_code يخص القسم بمزوده (مطابق دلالة products.provider_code،
    # NULL للأقسام اليدوية) وexternal_code يحمل كود اللعبة لدى المزود —
    # مطابقة قسم اللعبة تتحول من الاسم إلى (parent_id, provider_code,
    # external_code) فلا تتصادم لعبة مشتركة بين مزودين ولا يخفي أحدهما
    # أقسام الآخر (MP-04/K5). بيانات فقط بلا FK (الخط الأحمر 11).
    provider_code = Column(String(32), nullable=True)
    external_code = Column(String(64), nullable=True)

class Product(Base):
    """نموذج المنتجات"""
    __tablename__ = 'products'
    # [PHASE_10 / P3-V2 / AD-1 — ترحيل 0007] قيد فريد جزئي على مفتاح upsert
    # المزامنة (باقات المزود حصراً — provider_code NOT NULL) + فهرس المزود.
    # المرآة الحرفية للترحيل: sqlite_where/postgresql_where معاً حتى تحملها
    # create_all على SQLite (بيئة الاختبار) وPG على السواء — اختبار سباق AD-1
    # يعتمد عليها حرفياً. منتجات اليدوي/المخزون (provider_code NULL) مستثناة
    # بالمسند الجزئي: ازدواجها المتعمد (نفس الاسم بأقسام مختلفة) مباح كما اليوم.
    __table_args__ = (
        Index(
            'uq_products_provider_pack',
            'category_id', 'provider_code', 'external_game_code',
            'external_denom',
            unique=True,
            postgresql_where=text('provider_code IS NOT NULL'),
            sqlite_where=text('provider_code IS NOT NULL'),
        ),
        Index('ix_products_provider', 'provider_code'),
    )
    id = Column(Integer, primary_key=True, autoincrement=True)
    category_id = Column(Integer, ForeignKey('categories.id'), nullable=False)
    name = Column(String, nullable=False)
    description_ar = Column(Text, nullable=True)
    description_en = Column(Text, nullable=True)
    price_usd = Column(BigInteger, nullable=False) # السعر بالسنتات
    stock_quantity = Column(Integer, default=-1, nullable=False) # -1 تعني كمية غير محدودة
    is_active = Column(Boolean, default=True)
    requires_player_id = Column(Boolean, default=False)
    is_inventory_managed = Column(Boolean, default=False, nullable=False)
    product_type = Column(String, default='digital', nullable=False)
    has_auto_inventory = Column(Boolean, default=False, nullable=False)
    inventory_item_type = Column(String, default="TEXT", nullable=False) # TEXT, JSON
    # [PHASE_9 / 0005] ربط المنتج بمزود ALU — provider_code='aluu' يعني شحناً
    # عبر الطبقة الموحدة؛ NULL = التدفق اليدوي/المخزون القائم كما هو.
    provider_code = Column(String(32), nullable=True)          # 'aluu' أو NULL
    external_game_code = Column(String(64), nullable=True)     # 'pubgm', 'freefire_me', ...
    external_denom = Column(String(64), nullable=True)         # قيمة Pack الحرفية من ALU
    requires_server_id = Column(Boolean, nullable=False, default=False)   # يتطلب serverid (اللعبة/المنطقة)
    requires_charname = Column(Boolean, nullable=False, default=False)    # يتطلب charname (اسم الشخصية)
    provider_cost_cents = Column(BigInteger, nullable=True)    # تكلفة ALU بالسنتات وقت آخر مزامنة
    # [PHASE_10 / P3-V2 / AD-2 — ترحيل 0008] قرارات الأدمن فوق المزامنة:
    # تعطيل إداري مستقل عن نفاد المزود (المزامنة: is_active = النفاد AND NOT
    # admin_disabled) + سعر يدوي محفوظ تحترمه المزامنة (بلا إعادة كتابة price_usd).
    admin_disabled = Column(Boolean, nullable=False, default=False)
    price_override_cents = Column(BigInteger, nullable=True)   # سعر يدوي — المزامنة لا تلغيه
    updated_at = _updated_at_column()  # 

    category = relationship('Category', back_populates='products')
    inventory_items = relationship('InventoryItem', back_populates='product', cascade="all, delete-orphan")
    orders = relationship('Order', back_populates='product')

    @property
    def effective_requires_player_id(self) -> bool:
        if self.has_auto_inventory:
            return False
        return self.requires_player_id or False

class Coupon(Base):
    """نموذج كوبونات الخصم"""
    __tablename__ = 'coupons'
    id = Column(Integer, primary_key=True, autoincrement=True)
    code = Column(String, unique=True, nullable=False, index=True)
    type = Column(Enum(CouponType), nullable=False)
    value = Column(BigInteger, nullable=False) # القيمة (سنتات أو نسبة مئوية)
    min_amount = Column(BigInteger, default=0) # الحد الأدنى للطلب بالسنتات
    max_uses = Column(Integer, default=1)
    used_count = Column(Integer, default=0)
    is_active = Column(Boolean, default=True)
    expires_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = _updated_at_column()  # 

class Order(Base):
    """نموذج الطلبات"""
    __tablename__ = 'orders'
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey('users.telegram_id'), nullable=False, index=True)  # فهرس لتسريع الاستعلامات المتكررة
    product_id = Column(Integer, ForeignKey('products.id'), nullable=True)
    player_id = Column(String, nullable=True)
    price_usd = Column(BigInteger, nullable=False) # السعر النهائي بالسنتات
    discount_amount = Column(BigInteger, default=0) # قيمة الخصم بالسنتات
    coupon_code = Column(String, nullable=True)
    status = Column(Enum(OrderStatus), default=OrderStatus.PENDING, index=True)  # فهرس لتسريع Scheduler queries كل 15 ثانية
    reject_reason = Column(Text, nullable=True)
    execution_type = Column(String, default="MANUAL", nullable=False)
    operator_id = Column(BigInteger, nullable=True)
    admin_notes = Column(Text, nullable=True)
    delivery_data = Column(Text, nullable=True)
    # [phase-3.T3.1-B] use_alter=True — marks the KNOWN circular dependency
    # orders.inventory_item_id → inventory_items.id ← inventory_items.order_id
    # so create_all/drop_all can sort the two tables without the 'Can't sort
    # tables' SAWarning (verified on SQLite AND PostgreSQL 15.19: same
    # constraint name either way, final schema identical). Mirrors the
    # post_update=True the ORM relationships on this cycle already carry.
    inventory_item_id = Column(Integer, ForeignKey('inventory_items.id', use_alter=True), nullable=True)
    # [PHASE_9 / 0005] حسابات رحلة مزود ALU — أعمدة بيانات فقط بلا FK جديد
    # (الخط الأحمر 11: لا عضو جديد في دائرة orders ↔ inventory_items).
    server_id = Column(String(64), nullable=True)            # معرف السيرفر/المنطقة للعبة الشحن
    provider_code = Column(String(32), nullable=True)        # 'aluu' — NULL للطلبات اليدوية
    provider_order_id = Column(String(128), nullable=True)   # reference من ALU
    partner_order_id = Column(String(64), nullable=True)     # 'ORD-{id}' — مفتاح idempotency المقدس (فريد جزئياً عبر 0005)
    provider_cost_cents = Column(BigInteger, nullable=True)  # تكلفة ALU وقت الشراء — لتتبع الربح الصافي
    # [PHASE_10 / 0006 — E-01+E-03] حقلا رحلة الشراء: اسم اللاعب المُدخل
    # (charname — يُرسل لنداء إنشاء الطلب عند requiresCharName) واللقب الموثّق
    # من فحص الاسم (يُقرأ عند الإنهاء في كل المسارات — مباشر/دفعي/ويب هوك).
    charname = Column(String(64), nullable=True)             # اسم اللاعب كما أدخله الزبون (requiresCharName)
    verified_nickname = Column(String(128), nullable=True)   # اللقب الموثّق من فحص الاسم قبل الخصم
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    # [FINAL-FIX CORE-038] إضافة updated_at للجدول الناقص.
    updated_at = _updated_at_column()

    user = relationship('User', back_populates='orders')
    inventory_item = relationship('InventoryItem', foreign_keys=[inventory_item_id], post_update=True, uselist=False)
    product = relationship('Product', back_populates='orders')

class FinancialLog(Base):
    """نموذج سجل العمليات المالية"""
    __tablename__ = 'financial_logs'
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey('users.telegram_id'), nullable=False)
    amount = Column(BigInteger, nullable=False) # المبلغ بالسنتات (موجب للإضافة، سالب للخصم)
    balance_before = Column(BigInteger, nullable=False)
    balance_after = Column(BigInteger, nullable=False)
    # Was Column(String) — free-form, prone to typos.
    # Now Enum(FinancialLogType) — DB-enforced closed set. Backward compatible:
    # existing string literals ("DEPOSIT", "PURCHASE", ...) are coerced to the
    # enum member on flush because FinancialLogType inherits (str, enum.Enum).
    type = Column(Enum(FinancialLogType), nullable=False)
    reason = Column(Text, nullable=True)
    admin_id = Column(BigInteger, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    # [FINAL-FIX CORE-038] إضافة updated_at للجدول الناقص.
    updated_at = _updated_at_column()

    user = relationship('User', back_populates='financial_logs')

    # Indexes for common financial queries.
    # Without these, queries like "all financial logs for user X in the last
    # week" or "all REFUND entries" do full table scans. As the table grows
    # (thousands of rows per day), this becomes a performance bottleneck.
    # Composite index on (user_id, created_at) covers the most common query;
    # single index on type covers aggregation/reporting queries.
    # Migration: ops/db/migrations/0003_types_and_indexes.sql adds these
    # (originally phase13; CONCURRENTLY on legacy prod, plain on fresh installs).
    __table_args__ = (
        Index('ix_financiallog_user_id_created_at', 'user_id', 'created_at'),
        Index('ix_financiallog_type', 'type'),
    )

class AuditLog(Base):
    """نموذج سجل العمليات الإدارية (Audit)

    VULN-6.6 (Phase 6) — Audit log is now IMMUTABLE + tamper-evident:
      - `updated_at` column REMOVED (audit rows must never change).
      - `prev_hash` references the previous audit row's `row_hash` (hash chain).
      - `row_hash` = SHA-256 over (id || admin_id || action || target_type ||
        target_id || details || created_at || prev_hash).
      - DB-level triggers (see ops/db/migrations/0001_auditing.sql — merged
        from the retired phase6 pair) compute row_hash on INSERT
        and RAISE on UPDATE/DELETE.
    """
    __tablename__ = 'audit_logs'
    id = Column(Integer, primary_key=True, autoincrement=True)
    admin_id = Column(BigInteger, ForeignKey('users.telegram_id'), nullable=True)
    action = Column(String, nullable=False)
    target_type = Column(String, nullable=True)
    target_id = Column(String, nullable=True)
    details = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    # VULN-6.6: removed updated_at — audit logs are immutable
    # VULN-6.6: hash chain columns — populated by DB trigger on INSERT
    prev_hash = Column(String(64), nullable=True)   # SHA-256 hex of previous row's row_hash
    row_hash = Column(String(64), nullable=True)    # SHA-256 hex of this row's canonical content

    admin = relationship('User')

    # Indexes for common audit queries.
    # Without these, admin queries like "all actions by admin X in the last
    # week" or "recent audit entries" do full table scans. The audit_logs
    # table grows monotonically (append-only), so it can reach millions of
    # rows in production. These indexes make time-range and admin-scoped
    # queries use index scans instead.
    # Migration: ops/db/migrations/0003_types_and_indexes.sql adds these
    # (originally phase13; CONCURRENTLY on legacy prod, plain on fresh installs).
    __table_args__ = (
        Index('ix_auditlog_created_at', 'created_at'),
        Index('ix_auditlog_admin_id', 'admin_id'),
    )

class CartItem(Base):
    """نموذج عناصر سلة التسوق"""
    __tablename__ = 'cart_items'
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey('users.telegram_id'), nullable=False)
    product_id = Column(Integer, ForeignKey('products.id'), nullable=True)
    quantity = Column(Integer, default=1)
    # [FINAL-FIX CORE-038] إضافة updated_at للجدول الناقص.
    updated_at = _updated_at_column()

    user = relationship('User', back_populates='cart_items')
    product = relationship('Product')

class Setting(Base):
    """نموذج إعدادات النظام العامة"""
    __tablename__ = 'settings'
    key = Column(String, primary_key=True)
    value = Column(Text, nullable=True)
    updated_at = _updated_at_column()  # 

class PendingDeposit(Base):
    """نموذج طلبات شحن الرصيد قيد الانتظار

    [PLAN_TSA v2.0 / PHASE_15 — 0014] أعمدة الدفع التلقائي عبر TSA (D4):
    provider/external_tx_id/currency/raw_amount_text/fx_rate_used/crypto_address.
    [V18/PHASE_5/0017] عمودا white-label (track_id/expires_at) حُذفا — لا
    عناوين مؤقتة بعد اليوم (D-7) · crypto_address تخزن العنوان الثابت
    المعروض لرحلة TXID · الفهرس الفريد الجزئي على external_tx_id هو خط
    الدفاع الأخير ضد الائتمان المزدوج تحت أي سباق (find_tx × أدمن يدوي ×
    TXID) — NULL (غير المكتمل) مستثنى بالمسند الجزئي، وD-9 يمدّه لرقوم
    USDT-{NET}:{txid}. المرآة الحرفية للترحيل: postgresql_where/sqlite_where
    معاً — نمط uq_products_provider_pack.
    """
    __tablename__ = 'pending_deposits'
    __table_args__ = (
        Index(
            'uq_pending_deposits_external_tx_id',
            'external_tx_id',
            unique=True,
            postgresql_where=text('external_tx_id IS NOT NULL'),
            sqlite_where=text('external_tx_id IS NOT NULL'),
        ),
        # [V18/PHASE_5] فهرس track_id حُذف مع عمودي white-label
    )
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey('users.telegram_id'), nullable=False)
    amount_cents = Column(BigInteger, nullable=False)
    method_name = Column(String, nullable=True)
    proof_photo_id = Column(String, nullable=True)
    admin_id = Column(BigInteger, nullable=True)
    processed_at = Column(DateTime(timezone=True), nullable=True)
    admin_message = Column(Text, nullable=True)
    admin_message_id = Column(String, nullable=True, unique=True)
    final_amount_cents = Column(BigInteger, nullable=True)
    status = Column(Enum(DepositStatus), default=DepositStatus.PENDING)
    # [PLAN_TSA v2.0 / PHASE_15 — 0014] أعمدة الدفع التلقائي عبر TSA (D4)
    provider = Column(String(32), nullable=False, default='manual')  # tsa_sham | tsa_syriatel | apisyria_usdt_* | manual
    external_tx_id = Column(String(128), nullable=True)   # رقم العملية أو USDT-{NET}:{txid} — UNIQUE جزئي (D-9)
    currency = Column(String(16), nullable=True)           # SYP | USD | EUR | USDT
    raw_amount_text = Column(String(32), nullable=True)     # المبلغ الخام نصاً من المزوّد (D18)
    fx_rate_used = Column(String(32), nullable=True)       # syp_per_usd المستخدم عند الائتمان (D13)
    # [V18/PHASE_5/0017] track_id/expires_at حُذفا مع white-label (D-7)
    crypto_address = Column(String(128), nullable=True)    # عنوان USDT الثابت المعروض (رحلة TXID)
    # [TH-4-FIX / V16 — 0016] حساب سيريتيل المختار للتناوب عند بدء الرحلة —
    # يُحفظ على الصف (كان في FSM حصراً) لتتحقق عليه المصالحة وزر إعادة التحقق
    # لا على الحساب الرئيسي (برهان E: إيداعات حسابات الأصدقاء كانت تُرفض 48س).
    provider_gsm = Column(String(32), nullable=True)
    # [V19 / PHASE_2 / D-4 — 0018] سعر ل.س/$ المثبّت **لحظة إدخال المبلغ** —
    # يُستخدم عند الائتمان خلال نافذة الرحلة (ساعتان) بدل سعر لحظة التحقق:
    # انزياح السعر كان يولّد إشعار mismatch كاذباً (B-3a). NULL (تاريخي/دولار)
    # = السعر الحالي كما كان قبل V19 — R13 توافق خلفي.
    fx_rate_pinned = Column(String(32), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = _updated_at_column()  # 
    
    user = relationship('User')

class RechargeRequest(Base):
    """[V18 / PHASE_5 / 0017 / O-1 · O-2 · D-13] جدول طلبات شحن الرصيد
    (recharge_requests) — بديل withdrawal_requests لسجلات mobile_recharge
    (عمود provider منذ اليوم الأول — التبديل المستقبلي بلا ترحيل قاعدة).

    الحالة نص + CHECK (عرف 0015): PENDING | PROCESSING | COMPLETED | FAILED ·
    idempotency_key UNIQUE (D-11: يُولَّد قبل النداء ويُعاد إرساله حرفياً عند
    إعادة التحقق) · الخصم من المحفظة بمعاملة الشراء القائمة والنداء خارج
    المعاملة (CORE-020).
    """
    __tablename__ = 'recharge_requests'
    __table_args__ = (
        Index('ix_recharge_user_status_created',
              'user_id', 'status', 'created_at'),
        Index('ix_recharge_status_created', 'status', 'created_at'),
    )
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey('users.telegram_id'), nullable=False)
    provider = Column(String(32), nullable=False)      # tsa | apisyria
    source = Column(String(32), nullable=True)          # الحساب المصدر (gsm أو كود كاش — §4.7/D-17)
    category = Column(String(16), nullable=True)        # فئة الشحن (apisyria) أو NULL (tsa حر المبلغ)
    charged_cents = Column(BigInteger, nullable=False)  # المخصوم من محفظة الزبون
    cost_amount = Column(Numeric(14, 2), nullable=True)  # sent_amount لدى المزوّد (تدقيق/ربح)
    target_gsm = Column(String(16), nullable=False)     # الرقم المشحون
    idempotency_key = Column(String(64), nullable=True, unique=True)  # D-11
    ref = Column(String(128), nullable=True)             # bill_code (TSA) · idempotency_key (apisyria)
    status = Column(String(16), nullable=False, default='PENDING')
    failure_reason = Column(Text, nullable=True)
    processed_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    user = relationship('User')

class PaymentMethod(Base):
    """نموذج طرق الدفع المتاحة

    [PLAN_TSA v2.0 / PHASE_15 — 0014 / D3] عمود code القابل للقراءة آلياً:
    sham_cash | syriatel_cash | usdt | NULL — بلا كود = طريقة يدوية كما هي
    (التوافق الخلفي R13 للصفوف القائمة). أساس توجيه deposit_step2.
    """
    __tablename__ = 'payment_methods'
    __table_args__ = (
        Index(
            'uq_payment_methods_code',
            'code',
            unique=True,
            postgresql_where=text('code IS NOT NULL'),
            sqlite_where=text('code IS NOT NULL'),
        ),
    )
    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String, nullable=False)
    description_ar = Column(Text, nullable=True)
    description_en = Column(Text, nullable=True)
    is_active = Column(Boolean, default=True)
    code = Column(String(32), nullable=True)  # sham_cash | syriatel_cash | usdt | NULL=يدوي (D3)
    updated_at = _updated_at_column()  # 

class InventoryItem(Base):
    """نموذج عناصر المخزون التلقائي"""
    __tablename__ = 'inventory_items'
    id = Column(Integer, primary_key=True, autoincrement=True)
    product_id = Column(Integer, ForeignKey('products.id'), nullable=True)
    item_data = Column(Text, nullable=False)
    status = Column(Enum(InventoryStatus), default=InventoryStatus.AVAILABLE, nullable=False)
    order_id = Column(Integer, ForeignKey('orders.id'), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    sold_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = _updated_at_column()  # 
    
    product = relationship('Product', back_populates='inventory_items')
    order = relationship('Order', foreign_keys=[order_id], post_update=True, uselist=False)

    __table_args__ = (
        Index('ix_inventory_product_status', 'product_id', 'status'),
    )

class Referral(Base):
    """نموذج نظام الإحالة"""
    __tablename__ = 'referrals'
    id = Column(Integer, primary_key=True, autoincrement=True)
    referrer_id = Column(BigInteger, ForeignKey('users.telegram_id'), nullable=False, index=True)
    referred_id = Column(BigInteger, ForeignKey('users.telegram_id'), unique=True, nullable=False, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    # [FINAL-FIX CORE-038] إضافة updated_at للجدول الناقص.
    updated_at = _updated_at_column()

    referrer = relationship('User', foreign_keys=[referrer_id], backref='referred_users')
    referred = relationship('User', foreign_keys=[referred_id], backref='referred_by')
    commissions = relationship('ReferralCommission', back_populates='referral')

class ReferralCommission(Base):
    """نموذج سجل عمولات الإحالة"""
    __tablename__ = 'referral_commissions'
    id = Column(Integer, primary_key=True, autoincrement=True)
    referral_id = Column(Integer, ForeignKey('referrals.id'), nullable=False)
    order_id = Column(Integer, ForeignKey('orders.id'), nullable=True)
    deposit_id = Column(Integer, ForeignKey('pending_deposits.id'), nullable=True)
    amount = Column(BigInteger, nullable=False)
    commission_type = Column(String, nullable=False)
    # [VULN-2.10] علامة لاسترجاع العمولة (clawback) عند استرداد الطلب.
    # لو True → العمولة سُحِبَت من محفظة المُحيل بعد استرداد الطلب. يمنع
    # إساءة استخدام: شراء → إحالة نفسه → استلام العمولة → استرداد → الاحتفاظ بالعمولة.
    is_clawed_back = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    # [FINAL-FIX CORE-038] إضافة updated_at للجدول الناقص.
    updated_at = _updated_at_column()

    referral = relationship('Referral', back_populates='commissions')
    order = relationship('Order')
    deposit = relationship('PendingDeposit')


# [PHASE_12 / SMS] SmsOrder moved to modules/sms/models/sms_order.py for
# better cohesion with the sms module (same pattern as the historical
# ProxyOrder move in the source repo). The class is the SAME object (same
# mapper, same Base.metadata registration), just defined in a different
# file. Re-exported here so every existing
# `from database.models import SmsOrder` import keeps working unchanged.
from modules.sms.models.sms_order import SmsOrder  # noqa: E402,F401

# [PHASE_14 / SMM] SmmOrder moved to modules/smm/models/smm_order.py for
# better cohesion with the smm module (same pattern as the historical
# SmsOrder move above). The class is the SAME object (same mapper, same
# Base.metadata registration), just defined in a different file. Re-exported
# here so every `from database.models import SmmOrder` import keeps working
# unchanged.
from modules.smm.models.smm_order import SmmOrder  # noqa: E402,F401

