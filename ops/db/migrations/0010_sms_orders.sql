-- ═══════════════════════════════════════════════════════════════════════════
-- 0010_sms_orders.sql — [PHASE_12] جدول طلبات الأرقام المؤقتة (sms_orders)
-- ═══════════════════════════════════════════════════════════════════════════
-- نقل ميزة «الأرقام المؤقتة + SMSPool» من bot_phase25_clean (خطة النقل
-- §5 - المرحلة 1). 0004_drop_legacy_tables.sql أسقط جدول sms_orders القديم
-- والنوع smsorderstatus معه؛ هذا الترحيل يعيد إنشاءهما من جديد بالمخطط
-- الكامل الحالي (19 عموداً + 4 فهارس) — مطابقاً حرفياً لنموذج الـ ORM
-- modules/sms/models/sms_order.py (المرآة: ops/db/migrate_schema.py).
--
-- الأعمدة الـ 19: id, user_id (FK→users.telegram_id), service_id,
-- service_name, country_id, country_name, smspool_order_id (legacy),
-- provider_id (default 'smspool'), provider_order_id, phone_number,
-- sms_code, full_sms, cost_cents, price_cents, status (enum), is_refunded,
-- created_at, expires_at, completed_at, updated_at.
--
-- ملاحظات:
--   * phone_number/sms_code/full_sms تُكتب من التطبيق مشفَّرة Fernet
--     (utils/security.encrypt_value) — العمود نفسه VARCHAR عادي.
--   * smspool_order_id حقل legacy يُحافَظ عليه للتوافق مع الصفوف القديمة؛
--     provider_order_id هو المعرف الموحَّد لدى المزود.
--   * FK إلى users(telegram_id) — جدول جديد كلياً فلا صلة بالخط الأحمر 11
--     الخاص بدورة orders↔inventory_items (قيد على جداول قائمة فقط).
--
-- Idempotent (R-B3, نمط 0002/0005): IF NOT EXISTS في كل مكان — no-op على
-- تثبيتات جديدة يُنشئ init_db (create_all) الجدول نفسه مسبقاً.
-- العدّاء يملك المعاملات: لا BEGIN/COMMIT في هذا الملف (ADR-0014).
-- ═══════════════════════════════════════════════════════════════════════════

-- ── 1. الـ enum (اسم النوع كما كان في المصدر — 0004 أسقطه فيُنشأ من جديد) ──
-- [HOTFIX-5] CREATE TYPE لا يدعم IF NOT EXISTS في PostgreSQL (أي إصدار) —
-- كان يفشل التطبيق بخطأ نحوي rc=3. التغليف ببلوك DO مع التقاط
-- duplicate_object يعطي نفس الدلالة تماماً: إنشاء إن لم يوجد، وتجاهل
-- رشيق إن وُجد (نفس نمط 0002/0005 في الجوانب idempotent). بلوك plpgsql
-- عارٍ (BEGIN بلا فاصلة منقوطة) لا يتعارض مع عرف ADR-0014 — العدّاء
-- يملك المعاملات (انظر ops/tests/test_migrations.py سطر 72).
DO $$
BEGIN
    CREATE TYPE smsorderstatus AS ENUM (
        'PENDING',        -- قيد الإنشاء قبل استدعاء المزود
        'WAITING_SMS',    -- الرقم مُخصَّص، بانتظار وصول الكود
        'COMPLETED',      -- وصل الكود واكتمل الطلب
        'CANCELLED',      -- أُلغي (يدوياً أو من المزود)
        'EXPIRED',        -- انتهت صلاحية الرقم دون وصول كود
        'REFUNDED',       -- (legacy) — نستخدم is_refunded flag الآن
        'FAILED'          -- فشل الطلب نهائياً
    );
EXCEPTION
    WHEN duplicate_object THEN NULL;  -- النوع موجود أصلاً — no-op (idempotent)
END
$$;

-- ── 2. الجدول ─────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS sms_orders (
    id                 SERIAL        PRIMARY KEY,
    user_id            BIGINT        NOT NULL REFERENCES users(telegram_id),
    service_id         VARCHAR       NOT NULL,
    service_name       VARCHAR       NOT NULL,
    country_id         VARCHAR       NOT NULL,
    country_name       VARCHAR       NOT NULL,
    smspool_order_id   VARCHAR       NULL,            -- حقل legacy (يُحافَظ عليه)
    provider_id        VARCHAR       NULL DEFAULT 'smspool',
    provider_order_id  VARCHAR       NULL,            -- المعرف الموحَّد لدى المزود
    phone_number       VARCHAR       NULL,            -- يُخزَّن مشفَّراً Fernet من التطبيق
    sms_code           VARCHAR       NULL,            -- يُخزَّن مشفَّراً Fernet من التطبيق
    full_sms           VARCHAR       NULL,            -- يُخزَّن مشفَّراً Fernet من التطبيق
    cost_cents         INTEGER       NOT NULL,        -- تكلفة المزود بالسنتات
    price_cents        INTEGER       NOT NULL,        -- سعر البيع بالسنتات
    status             smsorderstatus NOT NULL DEFAULT 'PENDING',
    is_refunded        BOOLEAN       NOT NULL DEFAULT FALSE,
    created_at         TIMESTAMPTZ   NOT NULL DEFAULT now(),
    expires_at         TIMESTAMPTZ   NULL,            -- لحظة انتهاء صلاحية الرقم (20 دقيقة من الشراء)
    completed_at       TIMESTAMPTZ   NULL,
    updated_at         TIMESTAMPTZ   NULL
);

-- ── 3. الفهارس (تطابق index=True في الـ ORM) ──────────────────────────────
CREATE INDEX IF NOT EXISTS ix_sms_orders_user_id          ON sms_orders(user_id);
CREATE INDEX IF NOT EXISTS ix_sms_orders_smspool_order_id ON sms_orders(smspool_order_id);
CREATE INDEX IF NOT EXISTS ix_sms_orders_provider_order_id ON sms_orders(provider_order_id);
CREATE INDEX IF NOT EXISTS ix_sms_orders_status           ON sms_orders(status);
