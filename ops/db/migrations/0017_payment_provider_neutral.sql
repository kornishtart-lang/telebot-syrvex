-- ═══════════════════════════════════════════════════════════════════════════
-- 0017_payment_provider_neutral.sql — [V18 / PHASE_5 / O-1 · O-2 · D-2 · D-13]
-- 1) جدول الشحن النظيف recharge_requests (بديل withdrawal_requests لسجلات
--    mobile_recharge) · 2) إسقاط جدول السحب نهائياً (لا مسار سحب بعد اليوم)
-- · 3) تنظيف عمودي white-label من pending_deposits (track_id/expires_at —
--    لا عناوين مؤقتة في V18) مع إبقاء external_tx_id (حارس TH-1 — يمتد
--    لرقوم TXID بD-9) وcrypto_address (العنوان الثابت المعروض) وprovider_gsm
--    (حارس TH-4).
-- ═══════════════════════════════════════════════════════════════════════════
-- عرف 0011/0015 (جدول ميزة مستقل) · FK واحد إلى users بنمط 0015 نفسه ·
-- NO new ForeignKeys على الجداول القائمة (عرف 0013).
-- idempotency_key UNIQUE: D-11 — يُولَّد قبل نداء الشحن ويُعاد إرساله حرفياً
-- عند إعادة التحقق. صفوف التاريخ المنقولة (ملحق ب — اختياري) تحمل NULL
-- (NULL متعدد مسموح في UNIQUE على PG وSQLite معاً).
-- الحالة نص + CHECK (عرف 0015 — أسهل عكساً في down): PENDING | PROCESSING |
-- COMPLETED | FAILED.
-- Idempotent (R-B3): IF EXISTS/DROP IF EXISTS — الـ runner يملك المعاملات
-- (ADR-0014) · المرآة database/models.py (RechargeRequest) +
-- ops/db/migrate_schema.py + ops/tests/test_migrations.py.
-- ═══════════════════════════════════════════════════════════════════════════

-- 1) جدول الشحن النظيف (عمود provider منذ اليوم الأول — التبديل المستقبلي
--    بلا ترحيل قاعدة)
CREATE TABLE IF NOT EXISTS recharge_requests (
    id               SERIAL PRIMARY KEY,
    user_id          BIGINT NOT NULL REFERENCES users(telegram_id),
    provider         VARCHAR(32) NOT NULL,        -- tsa | apisyria
    source           VARCHAR(32),                  -- الحساب المصدر (gsm أو كود كاش) — §4.7/D-17
    category         VARCHAR(16),                  -- فئة الشحن (apisyria) أو NULL (tsa حر المبلغ)
    charged_cents    BIGINT NOT NULL CHECK (charged_cents > 0),   -- المخصوم من محفظة الزبون
    cost_amount      NUMERIC(14,2),                -- sent_amount لدى المزوّد (للتدقيق والربح)
    target_gsm       VARCHAR(16) NOT NULL,
    idempotency_key  VARCHAR(64) UNIQUE,           -- D-11: يُعاد إرساله حرفياً عند إعادة التحقق
    ref              VARCHAR(128),                 -- مرجع المزوّد (bill_code TSA حصراً · idempotency_key apisyria)
    status           VARCHAR(16) NOT NULL DEFAULT 'PENDING',
                     -- PENDING | PROCESSING | COMPLETED | FAILED
    failure_reason   TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    processed_at     TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS ix_recharge_user_status_created
    ON recharge_requests(user_id, status, created_at);   -- سجل المستخدم
CREATE INDEX IF NOT EXISTS ix_recharge_status_created
    ON recharge_requests(status, created_at);            -- طابور الشحن (PHASE_6/7)

-- 2) إسقاط جدول السحب (لا مسار صادر بعد اليوم — O-1/D-2)
DROP INDEX IF EXISTS ix_withdrawals_status_created;
DROP INDEX IF EXISTS ix_withdrawals_user_status_created;
DROP TABLE IF EXISTS withdrawal_requests;

-- 3) تنظيف أعمدة white-label من pending_deposits
DROP INDEX IF EXISTS idx_pending_deposits_track_id;
ALTER TABLE pending_deposits DROP COLUMN IF EXISTS track_id;
ALTER TABLE pending_deposits DROP COLUMN IF EXISTS expires_at;
