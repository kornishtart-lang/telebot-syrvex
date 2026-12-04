-- ═══════════════════════════════════════════════════════════════════════════
-- 0007_provider_product_unique.sql — [PHASE_10 / P3-V2 / AD-1] قيد فريد
-- لباقات المزود + فهرس المزود (يغلق AD-01 وجزء MP-11).
-- ═══════════════════════════════════════════════════════════════════════════
-- The sync upsert is a SELECT-then-INSERT pattern (provider_catalog_service)
-- with NO uniqueness guard: two concurrent syncs (manual «sync now» button +
-- the 04:00 daily job, or two admins) both read "not exists" and both
-- INSERT → a duplicated product that is displayed and can be purchased
-- twice (AD-01). The daily job is wrapped in an advisory lock but the manual
-- button called sync_provider_catalog() directly.
--
-- This migration adds the DB-level backstop (the lock wrapper for the button
-- lands in code in the same task):
--   uq_products_provider_pack — PARTIAL UNIQUE on the sync upsert key
--       (category_id, provider_code, external_game_code, external_denom)
--       WHERE provider_code IS NOT NULL. Manual/inventory products
--       (provider_code NULL) are exempt — SQLite/PG both skip NULL rows via
--       the partial predicate. An IntegrityError from a genuine race is
--       re-delivered as a safely-failed sync cycle (transaction rollback —
--       no partial writes); the V2 workorder explicitly keeps the simple
--       SELECT-then-INSERT (no ON CONFLICT DO UPDATE).
--   ix_products_provider — plain index on products(provider_code): the
--       per-pack upsert lookup is currently a seq scan with catalog growth
--       (MP-11, closed partially here ahead of PHASE_11).
--
-- Mirrored in database/models.py (Product.__table_args__, both
-- postgresql_where and sqlite_where so create_all carries them on the test
-- SQLite too — the AD-1 race test relies on exactly this).
--
-- Indexes only — NO new columns, NO new ForeignKeys (plan red line 4/11:
-- data-only, the orders ↔ inventory_items cycle must not gain members).
--
-- Idempotent (R-B3, the 0002/0005/0006 pattern): IF NOT EXISTS everywhere.
-- The runner owns transactions: no BEGIN/COMMIT in this file (ADR-0014).
-- ═══════════════════════════════════════════════════════════════════════════

-- قيد فريد جزئي على مفتاح upsert المزامنة (باقات المزود حصراً)
CREATE UNIQUE INDEX IF NOT EXISTS uq_products_provider_pack
    ON products(category_id, provider_code, external_game_code, external_denom)
    WHERE provider_code IS NOT NULL;

-- فهرس مزود المنتجات (بحث upsert لكل باقة في كل مزامنة — MP-11 جزئياً)
CREATE INDEX IF NOT EXISTS ix_products_provider
    ON products(provider_code);
