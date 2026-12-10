-- ═══════════════════════════════════════════════════════════════════════════
-- 0015_withdrawals.down.sql — [PLAN_TSA v2.0 / PHASE_18 — 18-ج]
-- عكس كامل: إسقاط الفهرسين ثم الجدول (جدول ميزة مستقل — لا شيء يعتمد عليه).
-- ═══════════════════════════════════════════════════════════════════════════

DROP INDEX IF EXISTS ix_withdrawals_status_created;
DROP INDEX IF EXISTS ix_withdrawals_user_status_created;
DROP TABLE IF EXISTS withdrawal_requests;
