-- ═══════════════════════════════════════════════════════════════════════════
-- 0005_aluu_provider.down.sql — revert 0005_aluu_provider.sql
-- ═══════════════════════════════════════════════════════════════════════════
-- Drops both indexes then every 0005 column, in reverse order.
--
-- WARNING — DATA-BEARING COLUMNS: orders.partner_order_id / provider_order_id /
-- provider_cost_cents and products.provider_cost_cents hold per-order
-- bookkeeping (idempotency keys, ALU references, net-profit costs). Dropping
-- them destroys that history — this revert returns the database to its exact
-- pre-PHASE_9 shape (the plan's contract) and is intended for a deliberate
-- phase rollback, not routine operation. Regular schema evolution moves
-- FORWARD with a new migration.
--
-- The ORM mirror (database/models.py) must be reverted together with this
-- file, and ops/db/migrate_schema.py's frozen snapshot likewise.
--
-- Idempotent (R-B3): IF EXISTS everywhere.
-- The runner owns transactions: no BEGIN/COMMIT in this file.
-- ═══════════════════════════════════════════════════════════════════════════

DROP INDEX IF EXISTS ix_orders_inprogress_provider;
DROP INDEX IF EXISTS uq_orders_partner_order_id;

-- orders — بالعكس
ALTER TABLE orders DROP COLUMN IF EXISTS provider_cost_cents;
ALTER TABLE orders DROP COLUMN IF EXISTS partner_order_id;
ALTER TABLE orders DROP COLUMN IF EXISTS provider_order_id;
ALTER TABLE orders DROP COLUMN IF EXISTS provider_code;
ALTER TABLE orders DROP COLUMN IF EXISTS server_id;

-- categories — بالعكس
ALTER TABLE categories DROP COLUMN IF EXISTS margin_percent;
ALTER TABLE categories DROP COLUMN IF EXISTS is_provider_managed;

-- products — بالعكس
ALTER TABLE products DROP COLUMN IF EXISTS provider_cost_cents;
ALTER TABLE products DROP COLUMN IF EXISTS requires_charname;
ALTER TABLE products DROP COLUMN IF EXISTS requires_server_id;
ALTER TABLE products DROP COLUMN IF EXISTS external_denom;
ALTER TABLE products DROP COLUMN IF EXISTS external_game_code;
ALTER TABLE products DROP COLUMN IF EXISTS provider_code;
