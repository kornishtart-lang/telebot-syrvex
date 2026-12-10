-- ═══════════════════════════════════════════════════════════════════════════
-- 0015_withdrawals.sql — [PLAN_TSA v2.0 / PHASE_18 — 18-ج] جدول طلبات السحب
-- (withdrawal_requests) — عرف 0011 (جدول ميزة مستقل).
-- الفجوات: G-9 (لا مسار صادر إطلاقاً — WITHDRAWAL enum معرف وغير مستخدم).
-- NO new ForeignKeys على الجداول القائمة (عرف 0013) — FK واحد إلى users
-- بنمط 0011 نفسه.
-- Idempotent (R-B3) + المرآة database/models.py + ops/db/migrate_schema.py
-- + ops/tests/test_migrations.py. الـ runner يملك المعاملات (ADR-0014).
-- ═══════════════════════════════════════════════════════════════════════════

CREATE TABLE IF NOT EXISTS withdrawal_requests (
    id            SERIAL PRIMARY KEY,
    user_id       BIGINT NOT NULL REFERENCES users(telegram_id),
    amount_cents  BIGINT NOT NULL CHECK (amount_cents > 0),
    provider      VARCHAR(32) NOT NULL,          -- tsa_sham | tsa_syriatel | mobile_recharge
    destination   VARCHAR(128) NOT NULL,          -- to_address (شام) | to_gsm (سيريتيل)
    resolved_name VARCHAR(128),                   -- اسم المستلم المحلول (شام) للعرض
    tx_ref        VARCHAR(128),                   -- مرجع العملية الخارجي (tran_id/billcode)
    status        VARCHAR(16) NOT NULL DEFAULT 'PENDING',
                  -- PENDING | PROCESSING | COMPLETED | FAILED | REJECTED (نص + CHECK
                  -- بدل enum أصلي — أسهل عكساً في down وأبسط في SQLite الاختبارات)
    admin_id      BIGINT,                         -- من اعتمد/رفض (NULL = تلقائي)
    failure_reason TEXT,
    processed_at  TIMESTAMPTZ,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS ix_withdrawals_user_status_created
    ON withdrawal_requests(user_id, status, created_at);   -- الحد اليومي + سجل المستخدم
CREATE INDEX IF NOT EXISTS ix_withdrawals_status_created
    ON withdrawal_requests(status, created_at);            -- طابور المعالج + كاشف العالق
