-- ═══════════════════════════════════════════════════════════════════════════
-- 0007_provider_product_unique.down.sql — عكس هجرة قيد فريد باقات المزود
-- [PHASE_10 / P3-V2 / AD-1]. يحذف الفهرسين حرفياً (بلا أعمدة هنا أصلاً).
-- ═══════════════════════════════════════════════════════════════════════════

DROP INDEX IF EXISTS ix_products_provider;
DROP INDEX IF EXISTS uq_products_provider_pack;
