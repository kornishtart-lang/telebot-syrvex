-- ═══════════════════════════════════════════════════════════════════════════
-- 0002_financial_guards.sql — financial invariants (baseline)
-- ═══════════════════════════════════════════════════════════════════════════
-- Merged from (retired by Phase B, PLAN_V3 §Phase B, Appendix B):
--   * scripts/migration_proxy_v2_fixes.sql — users CHECK (the only live object
--     in that file; its other targets were the removed proxy_orders table)
--   * scripts/migration_phase8.sql — partial UNIQUE index on
--     referral_commissions (PHASE8C-FIX H10: DB-level double-signup-bonus guard)
--   * scripts/migration_phase2_proxy_atomicity.sql — is_clawed_back column
--     (VULN-2.10) + partial clawback index
--
-- Objects created (semantically identical to the sources — R-B2):
--   * constraint check_users_balance_nonnegative: CHECK (balance >= 0) on users
--   * column referral_commissions.is_clawed_back BOOLEAN NOT NULL DEFAULT FALSE
--     (fresh installs get it from create_all via the ORM model; ADD COLUMN IF
--     NOT EXISTS covers pre-model databases — no-op when present)
--   * partial UNIQUE INDEX ux_referral_commissions_signup_bonus
--     ON referral_commissions (referral_id, commission_type)
--     WHERE commission_type LIKE 'signup_bonus%'
--     (one signup bonus per referral per type; purchase_percentage commissions
--     stay unrestricted)
--   * partial INDEX idx_referral_commissions_order_clawed
--     ON referral_commissions (order_id) WHERE is_clawed_back = FALSE
--     (clawback lookups: WHERE order_id = ? AND is_clawed_back = FALSE)
--
-- Idempotency (R-B3): drop-if-exists + add for the CHECK (the phase13 pattern,
-- as specified in Appendix B); IF NOT EXISTS for the column and both indexes.
--
-- The runner owns transactions: this file contains no BEGIN/COMMIT.
--
-- Pre-application duplicate check (informational, from the phase8 source —
-- kept as a comment because migrations are schema-only; run it in the ops
-- runbook if you suspect duplicated signup bonuses on an old database):
--   SELECT referral_id, commission_type, COUNT(*)
--     FROM referral_commissions
--    WHERE commission_type LIKE 'signup_bonus%'
--    GROUP BY referral_id, commission_type HAVING COUNT(*) > 1;
-- If it returns rows, deduplicate manually BEFORE applying (CREATE UNIQUE
-- INDEX fails with a clear error otherwise — intentional, never weaken).
-- ═══════════════════════════════════════════════════════════════════════════

-- ── 1. users.balance must never go negative ─────────────────────────────────
ALTER TABLE users DROP CONSTRAINT IF EXISTS check_users_balance_nonnegative;
ALTER TABLE users ADD CONSTRAINT check_users_balance_nonnegative CHECK (balance >= 0);

-- ── 2. VULN-2.10: clawback bookkeeping column ───────────────────────────────
ALTER TABLE referral_commissions
    ADD COLUMN IF NOT EXISTS is_clawed_back BOOLEAN NOT NULL DEFAULT FALSE;

-- ── 3. PHASE8C-FIX H10: one signup bonus per referral per type ──────────────
CREATE UNIQUE INDEX IF NOT EXISTS ux_referral_commissions_signup_bonus
    ON referral_commissions (referral_id, commission_type)
    WHERE commission_type LIKE 'signup_bonus%';

-- ── 4. Clawback lookup index (unclawed commissions by order) ────────────────
CREATE INDEX IF NOT EXISTS idx_referral_commissions_order_clawed
    ON referral_commissions (order_id)
    WHERE is_clawed_back = FALSE;
