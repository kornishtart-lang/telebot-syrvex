-- ═══════════════════════════════════════════════════════════════════════════
-- 0009_category_provider_scoping.down.sql — [PHASE_11 / MP2]
-- إسقاط عمودي نطاق المزود من الأقسام (قابل للاسترجاع — data-only).
-- الترتيب بالعكس: external_code ثم provider_code (ترتيب الإضافة معكوساً).
-- ═══════════════════════════════════════════════════════════════════════════

ALTER TABLE categories DROP COLUMN IF EXISTS external_code;
ALTER TABLE categories DROP COLUMN IF EXISTS provider_code;
