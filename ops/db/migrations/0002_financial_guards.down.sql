-- ═══════════════════════════════════════════════════════════════════════════
-- 0002_financial_guards.down.sql — revert 0002_financial_guards.sql
-- ═══════════════════════════════════════════════════════════════════════════
-- Drops both indexes and the balance CHECK constraint.
--
-- Deliberately NOT reverted (data-bearing): referral_commissions.is_clawed_back
-- stays — the ORM model declares it (models.py) and dropping it would destroy
-- clawback bookkeeping (double-clawback risk, VULN-2.10).
--
-- WARNING: removing check_users_balance_nonnegative re-enables negative
-- balances at the DB level; the service layer still guards them, but the
-- defense-in-depth layer is gone. Emergency use only.
--
-- Idempotent (R-B3): DROP ... IF EXISTS everywhere.
-- The runner owns transactions: no BEGIN/COMMIT in this file.
-- ═══════════════════════════════════════════════════════════════════════════

DROP INDEX IF EXISTS ux_referral_commissions_signup_bonus;
DROP INDEX IF EXISTS idx_referral_commissions_order_clawed;

ALTER TABLE users DROP CONSTRAINT IF EXISTS check_users_balance_nonnegative;
