-- ═══════════════════════════════════════════════════════════════════════════
-- 0017_payment_provider_neutral.down.sql — [V18 / PHASE_5]
-- عكس كامل (عرف المشروع): 1) إعادة عمودي white-label لpending_deposits ·
-- 2) إعادة جدول السحب (بنية 0015 حرفياً) · 3) إسقاط جدول الشحن الجديد
-- (فهرساه ثم الجدول — جدول ميزة مستقل).
-- ═══════════════════════════════════════════════════════════════════════════

-- 1) إعادة عمودي white-label (بنية 0014 حرفياً)
ALTER TABLE pending_deposits ADD COLUMN IF NOT EXISTS track_id VARCHAR(64) NULL;
ALTER TABLE pending_deposits ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ NULL;
CREATE INDEX IF NOT EXISTS idx_pending_deposits_track_id
    ON pending_deposits(track_id) WHERE track_id IS NOT NULL;

-- 2) إعادة جدول السحب (0015 حرفياً)
CREATE TABLE IF NOT EXISTS withdrawal_requests (
    id            SERIAL PRIMARY KEY,
    user_id       BIGINT NOT NULL REFERENCES users(telegram_id),
    amount_cents  BIGINT NOT NULL CHECK (amount_cents > 0),
    provider      VARCHAR(32) NOT NULL,
    destination   VARCHAR(128) NOT NULL,
    resolved_name VARCHAR(128),
    tx_ref        VARCHAR(128),
    status        VARCHAR(16) NOT NULL DEFAULT 'PENDING',
    admin_id      BIGINT,
    failure_reason TEXT,
    processed_at  TIMESTAMPTZ,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS ix_withdrawals_user_status_created
    ON withdrawal_requests(user_id, status, created_at);
CREATE INDEX IF NOT EXISTS ix_withdrawals_status_created
    ON withdrawal_requests(status, created_at);

-- 3) إسقاط جدول الشحن
DROP INDEX IF EXISTS ix_recharge_status_created;
DROP INDEX IF EXISTS ix_recharge_user_status_created;
DROP TABLE IF EXISTS recharge_requests;
