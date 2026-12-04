-- ═══════════════════════════════════════════════════════════════════════════
-- 0009_category_provider_scoping.sql — [PHASE_11 / MP2] تأهيل الأقسام
-- لتعدد المزودين (ADR-0022): عمودا بيانات + تعبئة الأقسام المُدارة القائمة.
-- ═══════════════════════════════════════════════════════════════════════════
-- The catalog sync matched game categories BY NAME inside provider-managed
-- roots — two providers listing the same game would collide on the same
-- section (one provider's sync could hide the other's, MP-04/K5) and the
-- allowed/blocked lists were global ALU constants governing any future
-- provider (N7/N9).
--
-- This migration scopes the category tree per provider:
--   categories.provider_code  VARCHAR(32) NULL — the owning provider for
--       provider-managed roots and game sections (matches
--       products.provider_code / orders.provider_code semantics; NULL for
--       manual/admin sections).
--   categories.external_code  VARCHAR(64) NULL — the provider's own game
--       code on a game section. Category matching moves from the display
--       NAME to (parent_id, provider_code, external_code) so the same game
--       from two providers gets two isolated sections and the Arabic
--       display name may differ per provider without breaking the upsert.
--
-- Backfill: every existing provider-managed section belongs to aluu — the
-- only registered provider. This keeps the running catalog byte-identical
-- after the upgrade (the scoped queries match the same rows).
--
-- NO new ForeignKeys (plan red line 11 — data columns only, the
-- orders ↔ inventory_items cycle must not gain members). NO new index: the
-- categories table is small (dozens of rows) and the game-category lookup
-- is parent-scoped already.
--
-- Mirrored in database/models.py (Category) — the frozen snapshot
-- ops/db/migrate_schema.py + ops/tests/test_migrations.py keep them in
-- lockstep.
--
-- Idempotent (R-B3, the 0002/0005/0006 pattern): IF NOT EXISTS / guarded
-- UPDATE — a no-op on fresh installs whose create_all already carries the
-- columns. The runner owns transactions: no BEGIN/COMMIT here (ADR-0014).
-- ═══════════════════════════════════════════════════════════════════════════

-- categories — عمودا نطاق المزود (بيانات فقط بلا FK)
ALTER TABLE categories ADD COLUMN IF NOT EXISTS provider_code VARCHAR(32) NULL;  -- مزود القسم المُدار (NULL = يدوي)
ALTER TABLE categories ADD COLUMN IF NOT EXISTS external_code VARCHAR(64) NULL;  -- كود اللعبة لدى المزود (قسم اللعبة)

-- تعبئة: كل قسم مُدار قائم يخص aluu (المزود المسجل الوحيد) — الإنتاج
-- يبقى مطابقاً بالبايت بعد الترقية (استعلامات النطاق تطابق نفس الصفوف).
UPDATE categories
   SET provider_code = 'aluu'
 WHERE is_provider_managed = TRUE
   AND provider_code IS NULL;
