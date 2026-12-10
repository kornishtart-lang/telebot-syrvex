-- ═══════════════════════════════════════════════════════════════════════════
-- 0001_auditing.down.sql — revert 0001_auditing.sql
-- ═══════════════════════════════════════════════════════════════════════════
-- Drops the audit triggers and their functions, and undoes the REVOKE.
--
-- Deliberately NOT reverted (destructive / data-bearing):
--   * prev_hash / row_hash columns stay — they hold the chain evidence;
--   * audit_logs.updated_at stays dropped — re-adding an always-NULL column
--     fabricates state the immutable audit log never had.
--
-- Idempotent (R-B3): DROP TRIGGER IF EXISTS / DROP FUNCTION IF EXISTS;
-- REVOKE→GRANT is a no-op when the privilege is already granted.
-- The runner owns transactions: no BEGIN/COMMIT in this file.
-- ═══════════════════════════════════════════════════════════════════════════

DROP TRIGGER IF EXISTS audit_hash_trigger ON audit_logs;
DROP TRIGGER IF EXISTS prevent_audit_update ON audit_logs;
DROP TRIGGER IF EXISTS prevent_audit_delete ON audit_logs;
DROP TRIGGER IF EXISTS prevent_audit_truncate ON audit_logs;

DROP FUNCTION IF EXISTS compute_audit_hash();
DROP FUNCTION IF EXISTS prevent_audit_modify();

GRANT UPDATE, DELETE, TRUNCATE ON audit_logs TO PUBLIC;
