-- ═══════════════════════════════════════════════════════════════════════════
-- 0008_admin_catalog_decisions.down.sql — عكس هجرة قرارات الأدمن [P3-V2/AD-2].
-- يحذف الأعمدة الثلاثة data-only بالترتيب العكسي (بلا فهارس هنا أصلاً).
-- ═══════════════════════════════════════════════════════════════════════════

ALTER TABLE categories DROP COLUMN IF EXISTS admin_disabled;
ALTER TABLE products DROP COLUMN IF EXISTS price_override_cents;
ALTER TABLE products DROP COLUMN IF EXISTS admin_disabled;
