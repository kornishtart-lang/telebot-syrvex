-- ═══════════════════════════════════════════════════════════════════════════
-- 0004_drop_legacy_tables.sql — drop the v1.x proxy/sms physical schema
-- ═══════════════════════════════════════════════════════════════════════════
-- Adopted VERBATIM from the retired scripts/migration_v2_1_drop_legacy_tables.sql
-- (Phase 13, v2.1). The only change is structural, not semantic: the source's
-- BEGIN/COMMIT wrapper is removed because the runner owns transactions (R-B3);
-- every statement below is byte-identical to the source.
--
-- On existing production this migration stays PENDING until Phase H (PLAN_V3
-- §Phase H: prod stable >= 7 days post-cutover + verified backup < 24 h).
-- `migrate.py baseline` NEVER stamps it. On fresh installs it is a no-op
-- (neither table nor enum was ever created there).
--
-- NO .down.sql is provided, by policy: dropping is irreversible — recreating
-- the legacy tables as an empty schema would fabricate false history. The
-- recovery path is restore-from-backup, not down-migration. `migrate.py down`
-- hard-refuses (exit 3) for versions without a down file.
--
-- PRECONDITIONS (from the source, PLAN_V2.1 §13): 7-day prod stability +
-- verified backup < 24 h. Enforced procedurally in Phase H, not by this file.
-- ═══════════════════════════════════════════════════════════════════════════

-- migration_v2_1_drop_legacy_tables.sql — Phase 13 (v2.1)
-- Drops the physical tables + ENUM types of the services removed in v2.0 (Phase 7).
-- ORM models were already deleted in Phase 8; nothing in the code references these.
-- PRECONDITIONS (see PLAN_V2.1 §13): 7-day prod stability + verified backup < 24h.
DROP TABLE IF EXISTS proxy_orders CASCADE;
DROP TABLE IF EXISTS sms_orders CASCADE;
DROP TYPE IF EXISTS proxyorderstatus;
DROP TYPE IF EXISTS smsorderstatus;
