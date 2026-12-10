-- ═══════════════════════════════════════════════════════════════════════════
-- 0003_types_and_indexes.sql — native enum + settings uniqueness + final
-- index set (baseline; resolves the phase13-vs-phase18 overlap explicitly)
-- ═══════════════════════════════════════════════════════════════════════════
-- Merged from (retired by Phase B, PLAN_V3 §Phase B, Appendix B):
--   * scripts/migration_phase13_audit_log_indexes.sql — settings unique
--     constraint, audit/financial indexes, financiallogtype enum conversion
--   * scripts/migration_phase18_drop_duplicate_indexes.sql — duplicate-index
--     cleanup on proxy_orders
--   * scripts/migration_proxy_v2_fixes.sql — live-table indexes that survived
--     the Phase-18 audit (orders/financial_logs/audit_logs)
--
-- FINAL INDEX SET on live tables (keep/drop decision for every candidate):
--   KEEP (created here, IF NOT EXISTS):
--     ix_auditlog_created_at            audit_logs(created_at)
--        — declared in ORM __table_args__ (models.py); admin time-range queries.
--     ix_auditlog_admin_id              audit_logs(admin_id)
--        — declared in ORM __table_args__; admin-scoped queries.
--     ix_financiallog_user_id_created_at financial_logs(user_id, created_at)
--        — declared in ORM __table_args__; covers the dominant "user X in date
--          range" query AND user_id-only lookups (leftmost prefix).
--     ix_financiallog_type              financial_logs(type)
--        — declared in ORM __table_args__; aggregation/reporting queries.
--     ix_orders_created_at              orders(created_at)
--        — from proxy_v2_fixes; admin/reporting ORDER BY created_at.
--     ix_orders_coupon_code             orders(coupon_code)
--        — from proxy_v2_fixes; coupon usage analytics.
--   DROP (IF EXISTS — redundant, resolved in favor of the survivor):
--     ix_financial_log_user_id          financial_logs(user_id)
--        — redundant: leftmost prefix of ix_financiallog_user_id_created_at.
--     ix_audit_logs_created_at          audit_logs(created_at)
--        — duplicate of ix_auditlog_created_at under the phase13/ORM-declared
--          name (proxy_v2_fixes created the differently-named twin; exactly the
--          phase13-vs-phase18 class of duplication this file resolves).
--   NOT CARRIED (legacy table proxy_orders — dropped by 0004, Phase H):
--     ix_proxy_orders_auto_extend_expires, ix_proxy_orders_activation_in_progress
--        (phase13 VULN-283 / proxy_v2_fixes) — meaningless once the table is
--        dropped; not created on fresh installs.
--   ABSORBED as no-op-safe drops (phase18, for databases that still carry the
--   legacy table; on fresh installs proxy_orders does not exist and every
--   statement below is a no-op):
--     ux_proxy_orders_idempotency_key, ix_proxy_orders_idempotency_key,
--     idx_proxy_orders_user_status, ix_proxy_orders_status_created + the
--     defensive non-DESC (status, created_at) sweep. Canonical survivors named
--     in phase18 (ix_proxy_orders_idempotency_key_unique, ix_proxy_orders_user_status,
--     idx_proxy_orders_status_created) die with the table in 0004 anyway.
--
-- CONCURRENTLY note: the phase13 source used CREATE INDEX CONCURRENTLY (online
-- prod change). The runner wraps each migration in one transaction and Postgres
-- forbids CONCURRENTLY inside transaction blocks, so this file uses plain
-- CREATE INDEX IF NOT EXISTS. Safe because (a) on fresh installs the tables are
-- empty at this point, and (b) existing production databases reach this state
-- via `migrate.py baseline` (stamped, never re-run) — the phase13 run already
-- created these indexes online back in the day.
--
-- The runner owns transactions: this file contains no BEGIN/COMMIT.
-- ═══════════════════════════════════════════════════════════════════════════

-- ── 1. financiallogtype: sanitize → create → convert (VULN-13.9 / VULN-123) ─
-- Step 1: any value outside the allowed set becomes 'ADJUSTMENT' (safe
-- catch-all). On fresh installs the column is already the native enum created
-- by create_all and the table is empty — no rows match.
UPDATE financial_logs SET type = 'ADJUSTMENT' WHERE type NOT IN (
    'DEPOSIT', 'DEPOSIT_APPROVED', 'PURCHASE', 'CART_PURCHASE', 'REFUND',
    'COMMISSION', 'REFERRAL_COMMISSION', 'REFERRAL_SIGNUP_BONUS',
    'SIGNUP_BONUS', 'REFERRAL_DEPOSIT_COMMISSION', 'COMMISSION_CLAWBACK',
    'WITHDRAWAL', 'ADMIN_ADJUST', 'ADJUSTMENT'
);

-- Step 2: create the ENUM type (idempotent via DO block; on fresh installs
-- create_all has already created it → duplicate_object → NULL).
DO $$ BEGIN
    CREATE TYPE financiallogtype AS ENUM (
        'DEPOSIT', 'DEPOSIT_APPROVED', 'PURCHASE', 'CART_PURCHASE', 'REFUND',
        'COMMISSION', 'REFERRAL_COMMISSION', 'REFERRAL_SIGNUP_BONUS',
        'SIGNUP_BONUS', 'REFERRAL_DEPOSIT_COMMISSION', 'COMMISSION_CLAWBACK',
        'WITHDRAWAL', 'ADMIN_ADJUST', 'ADJUSTMENT'
    );
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

-- Step 3: convert the column (no-op when already the enum; converts legacy
-- VARCHAR databases) and enforce NOT NULL (models.py: nullable=False).
ALTER TABLE financial_logs ALTER COLUMN type TYPE financiallogtype
    USING type::text::financiallogtype;
ALTER TABLE financial_logs ALTER COLUMN type SET NOT NULL;

-- ── 2. settings.key explicit UNIQUE (VULN-13.3 / VULN-121) ─────────────────
-- settings.key is already PRIMARY KEY; the explicit constraint documents the
-- guarantee and satisfies ON CONFLICT static analysis. Drop+add = idempotent.
ALTER TABLE settings DROP CONSTRAINT IF EXISTS settings_key_unique;
ALTER TABLE settings ADD CONSTRAINT settings_key_unique UNIQUE (key);

-- ── 3. Final index set — KEEP (see header for justifications) ───────────────
CREATE INDEX IF NOT EXISTS ix_auditlog_created_at
    ON audit_logs (created_at);
CREATE INDEX IF NOT EXISTS ix_auditlog_admin_id
    ON audit_logs (admin_id);
CREATE INDEX IF NOT EXISTS ix_financiallog_user_id_created_at
    ON financial_logs (user_id, created_at);
CREATE INDEX IF NOT EXISTS ix_financiallog_type
    ON financial_logs (type);
CREATE INDEX IF NOT EXISTS ix_orders_created_at
    ON orders (created_at);
CREATE INDEX IF NOT EXISTS ix_orders_coupon_code
    ON orders (coupon_code);

-- ── 4. Final index set — DROP the redundant twins ───────────────────────────
DROP INDEX IF EXISTS ix_financial_log_user_id;
DROP INDEX IF EXISTS ix_audit_logs_created_at;

-- ── 5. phase18 absorption: legacy proxy_orders duplicate cleanup ────────────
-- No-ops on any database without proxy_orders (all fresh installs); removes
-- the phase15-audit duplicates on databases that still carry the legacy table
-- (its eventual drop in 0004 takes the canonical survivors with it).
DROP INDEX IF EXISTS ux_proxy_orders_idempotency_key;
DROP INDEX IF EXISTS ix_proxy_orders_idempotency_key;
DROP INDEX IF EXISTS idx_proxy_orders_user_status;
DROP INDEX IF EXISTS ix_proxy_orders_status_created;

-- Defensive: any (status, created_at) index WITHOUT DESC still lingering under
-- a different name; the DESC variant (idx_proxy_orders_status_created) is the
-- canonical survivor while the table exists.
DO $$
DECLARE
    dup_index_name TEXT;
BEGIN
    SELECT indexname INTO dup_index_name
    FROM pg_indexes
    WHERE tablename = 'proxy_orders'
      AND indexdef LIKE '%status, created_at%'
      AND indexdef NOT LIKE '%status, created_at DESC%'
      AND indexname <> 'idx_proxy_orders_status_created'
    LIMIT 1;

    IF dup_index_name IS NOT NULL THEN
        EXECUTE format('DROP INDEX IF EXISTS %I', dup_index_name);
        RAISE NOTICE '[Phase 18] Dropped extra non-DESC (status, created_at) index: %', dup_index_name;
    ELSE
        RAISE NOTICE '[Phase 18] No extra non-DESC (status, created_at) index found on proxy_orders.';
    END IF;
END $$;
