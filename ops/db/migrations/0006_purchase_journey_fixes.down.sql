-- ═══════════════════════════════════════════════════════════════════════════
-- 0006_purchase_journey_fixes.down.sql — عكس هجرة رحلة الشراء [PHASE_10].
-- يحذف العمودين data-only بترتيب عكسي (لا فهارس هنا أصلاً).
-- ═══════════════════════════════════════════════════════════════════════════

ALTER TABLE orders DROP COLUMN IF EXISTS verified_nickname;
ALTER TABLE orders DROP COLUMN IF EXISTS charname;
