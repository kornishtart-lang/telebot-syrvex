-- ═══════════════════════════════════════════════════════════════════════════
-- 0003_types_and_indexes.down.sql — revert 0003_types_and_indexes.sql
-- ═══════════════════════════════════════════════════════════════════════════
-- Drops the six final-set indexes and the settings unique constraint, and
-- converts financial_logs.type back to free-form VARCHAR.
--
-- Consequences (accepted, emergency use only):
--   * the closed financiallogtype value set is no longer DB-enforced — the
--     application Enum (models.py FinancialLogType) still validates writes;
--   * NOT NULL on financial_logs.type is kept (the ORM requires it);
--   * the phase18 duplicate drops are not undone (they removed redundancy).
--
-- Idempotent (R-B3): DROP ... IF EXISTS; ALTER TYPE to VARCHAR is a no-op when
-- the column is already VARCHAR (USING type::text works for both).
-- The runner owns transactions: no BEGIN/COMMIT in this file.
-- ═══════════════════════════════════════════════════════════════════════════

DROP INDEX IF EXISTS ix_financiallog_type;
DROP INDEX IF EXISTS ix_financiallog_user_id_created_at;
DROP INDEX IF EXISTS ix_auditlog_created_at;
DROP INDEX IF EXISTS ix_auditlog_admin_id;
DROP INDEX IF EXISTS ix_orders_created_at;
DROP INDEX IF EXISTS ix_orders_coupon_code;

ALTER TABLE financial_logs ALTER COLUMN type TYPE VARCHAR USING type::text;
DROP TYPE IF EXISTS financiallogtype;

ALTER TABLE settings DROP CONSTRAINT IF EXISTS settings_key_unique;
