-- ═══════════════════════════════════════════════════════════════════════════
-- 0005_aluu_provider.sql — [PHASE_9 / T3] أعمدة مزود ALU + فهارس عمل المراقب
-- ═══════════════════════════════════════════════════════════════════════════
-- The ALU provider layer (services/providers/) needs three groups of
-- data-only columns — NO new ForeignKeys anywhere (plan red line 11: the
-- known orders ↔ inventory_items cycle must not gain members; these are
-- plain data columns).
--
--   products  : provider linkage — a product with provider_code='aluu' is
--               fulfilled by the ALU API (external_game_code/external_denom
--               identify the ALU game + Pack); NULL provider_code = the
--               existing manual/inventory flow, untouched.
--   categories: is_provider_managed marks provider-synced game sections;
--               margin_percent is the per-category tiered-margin override
--               (NULL = inherit parent, then the global admin setting).
--   orders    : the provider-journey bookkeeping — server_id (game zone),
--               provider_order_id (ALU reference), partner_order_id
--               (the SACRED idempotency key 'ORD-{order.id}' — unique when
--               present: no double dispatch is representable), and
--               provider_cost_cents (ALU cost at purchase time → net profit).
--
-- Indexes:
--   uq_orders_partner_order_id  — partial UNIQUE (NULLs excluded: manual
--                                 orders keep NULL) — enforces the
--                                 partner_orderid idempotency contract.
--   ix_orders_inprogress_provider — partial index for the Part-2 watchdog
--                                 polling loop (every 60s: WHERE status =
--                                 'IN_PROGRESS' AND provider_code IS NOT
--                                 NULL, in chunks of 50).
--
-- Mirrored in database/models.py (Product/Category/Order) — the frozen
-- snapshot ops/db/migrate_schema.py + ops/tests/test_migrations.py keep
-- them in lockstep. Managed by the admin panel (Part 3).
--
-- Idempotent (R-B3, the 0002 pattern): IF NOT EXISTS everywhere — a no-op
-- on fresh installs whose create_all already carries the columns.
-- The runner owns transactions: no BEGIN/COMMIT in this file (ADR-0014).
-- ═══════════════════════════════════════════════════════════════════════════

-- products — ربط المنتج بالمزود ('aluu' أو NULL ليدوي/مخزون)
ALTER TABLE products ADD COLUMN IF NOT EXISTS provider_code        VARCHAR(32)  NULL;
ALTER TABLE products ADD COLUMN IF NOT EXISTS external_game_code   VARCHAR(64)  NULL;  -- 'pubgm', 'freefire_me', ...
ALTER TABLE products ADD COLUMN IF NOT EXISTS external_denom       VARCHAR(64)  NULL;  -- قيمة Pack الحرفية من ALU
ALTER TABLE products ADD COLUMN IF NOT EXISTS requires_server_id   BOOLEAN      NOT NULL DEFAULT FALSE;
ALTER TABLE products ADD COLUMN IF NOT EXISTS requires_charname    BOOLEAN      NOT NULL DEFAULT FALSE;
ALTER TABLE products ADD COLUMN IF NOT EXISTS provider_cost_cents  BIGINT       NULL;  -- تكلفة ALU وقت آخر مزامنة

-- categories — أقسام المزود المُدارة + تجاوز الهامش الطبقي
ALTER TABLE categories ADD COLUMN IF NOT EXISTS is_provider_managed BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE categories ADD COLUMN IF NOT EXISTS margin_percent      NUMERIC(5,2) NULL;  -- NULL = يرث الأب ثم العام

-- orders — حسابات رحلة المزود
ALTER TABLE orders ADD COLUMN IF NOT EXISTS server_id           VARCHAR(64)  NULL;
ALTER TABLE orders ADD COLUMN IF NOT EXISTS provider_code       VARCHAR(32)  NULL;
ALTER TABLE orders ADD COLUMN IF NOT EXISTS provider_order_id   VARCHAR(128) NULL;     -- reference من ALU
ALTER TABLE orders ADD COLUMN IF NOT EXISTS partner_order_id    VARCHAR(64)  NULL;     -- 'ORD-{id}' (مقدس)
ALTER TABLE orders ADD COLUMN IF NOT EXISTS provider_cost_cents BIGINT       NULL;     -- تكلفة ALU وقت الشراء (ربح الطلب)

-- فهارس عقد idempotency + عمل المراقب الدوري (الجزء 2)
CREATE UNIQUE INDEX IF NOT EXISTS uq_orders_partner_order_id
    ON orders(partner_order_id) WHERE partner_order_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_orders_inprogress_provider
    ON orders(status, provider_code) WHERE status = 'IN_PROGRESS';
