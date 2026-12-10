-- ═══════════════════════════════════════════════════════════════════════════
-- 0014_tsa_auto_deposits.down.sql — [PLAN_TSA v2.0 / PHASE_15 — 15-أ]
-- عكس كامل: إسقاط الفهارس الثلاثة ثم الأعمدة الثمانية + عمود code
-- (الأعمدة كلها بيانات عرض/توجيه — إسقاطها آمن مالياً: الحقيقة المالية
-- في amount_cents/final_amount_cents القائمة).
-- ═══════════════════════════════════════════════════════════════════════════

DROP INDEX IF EXISTS uq_payment_methods_code;
ALTER TABLE payment_methods DROP COLUMN IF EXISTS code;

DROP INDEX IF EXISTS idx_pending_deposits_track_id;
DROP INDEX IF EXISTS uq_pending_deposits_external_tx_id;

ALTER TABLE pending_deposits DROP COLUMN IF EXISTS expires_at;
ALTER TABLE pending_deposits DROP COLUMN IF EXISTS crypto_address;
ALTER TABLE pending_deposits DROP COLUMN IF EXISTS track_id;
ALTER TABLE pending_deposits DROP COLUMN IF EXISTS fx_rate_used;
ALTER TABLE pending_deposits DROP COLUMN IF EXISTS raw_amount_text;
ALTER TABLE pending_deposits DROP COLUMN IF EXISTS currency;
ALTER TABLE pending_deposits DROP COLUMN IF EXISTS external_tx_id;
ALTER TABLE pending_deposits DROP COLUMN IF EXISTS provider;
