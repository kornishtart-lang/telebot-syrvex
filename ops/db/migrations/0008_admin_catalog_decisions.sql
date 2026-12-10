-- ═══════════════════════════════════════════════════════════════════════════
-- 0008_admin_catalog_decisions.sql — [PHASE_10 / P3-V2 / AD-2] احترام قرارات
-- الأدمن فوق مزامنة الكتالوج (يغلق AD-02/AD-03 وبند STATE §7.4 المعروف).
-- ═══════════════════════════════════════════════════════════════════════════
-- The catalog sync overwrote every admin decision each cycle (AD-02):
--   is_active  = not out_of_stock   ← an admin-disabled pack came BACK on the
--                                      next sync; stock reset to -1; name and
--                                      description blindly rewritten.
--   roots/game categories were force-reactivated (is_active = True) even when
--   the admin had hidden them deliberately.
--   price      = cost + margin      ← a manual single-product price edit was
--                                      reverted by the next sync (STATE §7.4).
--
-- Three data-only columns separate WHY something is hidden and WHO owns the
-- price, so the sync composes with admin decisions instead of fighting them:
--   products.admin_disabled     — the admin's own off-switch: sync computes
--                                 is_active = (not out_of_stock) AND
--                                 (not admin_disabled) — the admin decision
--                                 always survives; provider out-of-stock
--                                 still hides.
--   categories.admin_disabled   — the same pattern for provider-managed
--                                 sections: sync never re-activates an
--                                 admin-disabled category.
--   products.price_override_cents — a manual price a admin set from the panel:
--                                 while set, the sync does NOT touch
--                                 price_usd (the bulk-reprice button is the
--                                 explicit operator tool that recomputes from
--                                 margins and clears the override — its
--                                 confirmation warning already says so).
--
-- NO new ForeignKeys (plan red line 4/11 — data columns only).
-- Mirrored in database/models.py (Product/Category) — the frozen snapshot
-- ops/db/migrate_schema.py + ops/tests/test_migrations.py keep them lockstep.
--
-- Idempotent (R-B3, the 0002/0005/0006/0007 pattern): IF NOT EXISTS everywhere.
-- The runner owns transactions: no BEGIN/COMMIT in this file (ADR-0014).
-- ═══════════════════════════════════════════════════════════════════════════

-- products — تعطيل إداري (مستقل عن نفاد المزود) + سعر يدوي تحترمه المزامنة
ALTER TABLE products ADD COLUMN IF NOT EXISTS admin_disabled       BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE products ADD COLUMN IF NOT EXISTS price_override_cents BIGINT  NULL;

-- categories — إخفاء إداري لقسم (المزامنة لا تفعّله من جديد)
ALTER TABLE categories ADD COLUMN IF NOT EXISTS admin_disabled BOOLEAN NOT NULL DEFAULT FALSE;
