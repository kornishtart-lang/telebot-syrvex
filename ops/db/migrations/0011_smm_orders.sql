-- ═══════════════════════════════════════════════════════════════════════════
-- 0011_smm_orders.sql — [PHASE_14] جدول طلبات خدمات السوشيال ميديا (smm_orders)
-- ═══════════════════════════════════════════════════════════════════════════
-- ميزة «خدمات السوشيال ميديا» (متابعين/إعجابات/مشاهدات...) بمزوّد SMM PRO
-- عبر عقد SMM Panel API v2 (خطة PHASE_14 §3.7). جدول مستقل كلياً — لا يُشارك
-- orders ولا sms_orders (الخط الأحمر §2.3). النمط حرفياً بنية 0010_sms_orders.
--
-- الأعمدة الـ 23 (20 وظيفياً + 3 طوابع زمنية): id, user_id (FK→
-- users.telegram_id), provider_id (default 'smmpro'), provider_order_id,
-- service_id, service_name, service_category, link (VARCHAR 512 — تخزين
-- صريح OD-3 مع إخفاء بالسجلات), quantity, cost_cents, price_cents,
-- provider_charge_cents, refunded_cents, status (enum), is_refunded,
-- start_count, remains, refill_count, last_refill_at, stuck_alerted,
-- created_at, completed_at, updated_at.
--
-- ملاحظات:
--   * الحالة PARTIAL جديدة كلياً على النظام — تسليم جزئي باسترداد نسبي
--     ceil(price × remains / qty) — معادلة §3.3-أ.
--   * provider_order_id هو المعرف الموحَّد لدى المزوّد (لا يوجد معرف
--     legacy هنا — الميزة جديدة كلياً).
--   * FK إلى users(telegram_id) — جدول جديد كلياً فلا صلة بالخط الأحمر 11
--     الخاص بدورة orders↔inventory_items (قيد على جداول قائمة فقط).
--
-- Idempotent (R-B3, نمط 0002/0005/0010): IF NOT EXISTS في كل مكان — no-op
-- على تثبيتات جديدة يُنشئ init_db (create_all) الجدول نفسه مسبقاً.
-- العدّاء يملك المعاملات: لا BEGIN/COMMIT في هذا الملف (ADR-0014).
-- ═══════════════════════════════════════════════════════════════════════════

-- ── 1. الـ enum (القيم الست — خطة §3.7 / ترجمة المزوّد §2.4) ──────────────
-- [HOTFIX-5] CREATE TYPE لا يدعم IF NOT EXISTS في PostgreSQL (أي إصدار) —
-- كان يفشل التطبيق بخطأ نحوي rc=3. التغليف ببلوك DO مع التقاط
-- duplicate_object يعطي نفس الدلالة تماماً: إنشاء إن لم يوجد، وتجاهل
-- رشيق إن وُجد (نفس نمط 0010). بلوك plpgsql عارٍ (BEGIN بلا فاصلة
-- منقوطة) لا يتعارض مع عرف ADR-0014 — العدّاء يملك المعاملات
-- (انظر ops/tests/test_migrations.py سطر 72).
DO $$
BEGIN
    CREATE TYPE smmorderstatus AS ENUM (
        'PENDING',        -- أُنشئ الطلب وخُصم الرصيد، نداء المزوّد لم يكتمل
        'IN_PROGRESS',    -- المزوّد قبِل الطلب (Pending/Processing/In progress)
        'COMPLETED',      -- تسليم كامل
        'PARTIAL',        -- تسليم جزئي (remains > 0) — استرداد نسبي
        'CANCELLED',      -- أُلغي (من المزوّد أو المستخدم) — استرداد كامل
        'FAILED'          -- فشل الإرسال بعد الخصم — استرداد فوري كامل
    );
EXCEPTION
    WHEN duplicate_object THEN NULL;  -- النوع موجود أصلاً — no-op (idempotent)
END
$$;

-- ── 2. الجدول ─────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS smm_orders (
    id                    SERIAL          PRIMARY KEY,
    user_id               BIGINT          NOT NULL REFERENCES users(telegram_id),
    provider_id           VARCHAR         NULL DEFAULT 'smmpro',
    provider_order_id     VARCHAR         NULL,            -- رقم الطلب لدى المزوّد
    service_id            VARCHAR         NOT NULL,        -- رقم الخدمة v2
    service_name          VARCHAR         NOT NULL,
    service_category      VARCHAR         NULL,            -- فئة المزوّد (Instagram Followers…)
    link                  VARCHAR(512)    NOT NULL,        -- الرابط المستهدف (OD-3: صريح + إخفاء بالسجلات)
    quantity              INTEGER         NOT NULL,        -- > 0 — السعر دالة الكمية
    cost_cents            INTEGER         NOT NULL,        -- تكلفة المزوّد المقدّرة وقت الشراء
    price_cents           INTEGER         NOT NULL,        -- سعر البيع
    provider_charge_cents INTEGER         NULL,            -- التكلفة الفعلية من status (للأرباح)
    refunded_cents        INTEGER         NOT NULL DEFAULT 0,  -- مجمع الاستردادات الفعلية
    status                smmorderstatus  NOT NULL DEFAULT 'PENDING',
    is_refunded           BOOLEAN         NOT NULL DEFAULT FALSE,
    start_count           INTEGER         NULL,            -- العداد الابتدائي
    remains               INTEGER         NULL,            -- الكمية غير المسلّمة
    refill_count          INTEGER         NOT NULL DEFAULT 0,
    last_refill_at        TIMESTAMPTZ     NULL,
    stuck_alerted         BOOLEAN         NOT NULL DEFAULT FALSE,  -- منع تكرار تنبيه الطلب العالق (OD-5)
    created_at            TIMESTAMPTZ     NOT NULL DEFAULT now(),
    completed_at          TIMESTAMPTZ     NULL,
    updated_at            TIMESTAMPTZ     NULL
);

-- ── 3. الفهارس (تطابق index=True في الـ ORM) ──────────────────────────────
CREATE INDEX IF NOT EXISTS ix_smm_orders_user_id           ON smm_orders(user_id);
CREATE INDEX IF NOT EXISTS ix_smm_orders_provider_order_id ON smm_orders(provider_order_id);
CREATE INDEX IF NOT EXISTS ix_smm_orders_status            ON smm_orders(status);
