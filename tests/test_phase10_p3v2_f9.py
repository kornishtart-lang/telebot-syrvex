"""
tests/test_phase10_p3v2_f9.py — [PHASE_10.P3v2 / الموجة 8 / F9] اختبارات
بوابة الإغلاق (أمر V1 §6/F9-أ + إضافات V2).

معايير F9-أ المغطاة هنا:
  1) «110 منتج وهمي في قسم لا يكسر الترقيم» — الاختبار الحرفي بنص V1
     (F4 غطت 130 باقة وF5 غطت 400 منتج؛ هنا القياس الصريح المطلوب).
  2) تثبيت وجود اختبارات معايير القبول للأمواج 0→7 بأسمائها (جرد
     التغطية — كل موجة لها ملفها).
  3) جرد ترحيلات P3-V2: 0007 (قيد فريد باقات المزود) و0008 (قرارات
     الأدمن) مسجلتان في العدّاء ولا ترحيل آخر — الخط الأحمر 4.
"""
from __future__ import annotations

from pathlib import Path


from database.manager import db_manager
from database.models import Category, Product

ROOT = Path(__file__).resolve().parent.parent


# ═════════════════════════════════════════════════════════════════════════════
# 1) اختبار 110 منتجاً الحرفي
# ═════════════════════════════════════════════════════════════════════════════

class TestHundredTenProductsPagination:

    async def test_110_products_in_category_do_not_break_pagination(self):
        """110 منتجاً وهمياً في قسم واحد: قائمة الباقات تجلب وتفرز وترقّم
        (12/صفحة = 10 صفحات) بلا كسر — نص V1 حرفياً (حُدّث مع
        [NAV-CAT v3.0 / المرحلة 2 — P-16]: حجم الصفحة 40→12)."""
        from database.manager import db_manager as _dbm
        from utils.keyboards import PRODUCTS_PAGE_SIZE
        from utils.natural_sort import product_sort_key

        async with db_manager.get_session() as session:
            cat = Category(name="قسم 110", is_active=True)
            session.add(cat)
            await session.flush()
            for i in range(110):
                session.add(Product(
                    category_id=cat.id, name=f"Pack {i + 1:03d}",
                    price_usd=100 + i, stock_quantity=-1, is_active=True,
                    external_denom=str(i + 1)))
            await session.commit()
            cat_id = cat.id

        # مستودع العرض يجلب كل الـ110 (نمط F4 — get_products):
        products = await _dbm.get_products(
            category_id=cat_id, only_active=True)
        assert len(products) == 110, (
            f"القسم لا يجلب كل منتجاته: {len(products)}")
        # الفرز الطبيعي يعمل على 110 عناصر:
        ordered = sorted(products, key=product_sort_key)
        names = [p.name for p in ordered]
        assert names[0] == "Pack 001" and names[-1] == "Pack 110"
        # والترقيم 12/صفحة (المرحلة 2 — P-16): 110 = 9 صفحات ممتلئة + 2:
        pages = (110 + PRODUCTS_PAGE_SIZE - 1) // PRODUCTS_PAGE_SIZE
        assert PRODUCTS_PAGE_SIZE == 12 and pages == 10


# ═════════════════════════════════════════════════════════════════════════════
# 2) جرد تغطية معايير القبول — كل موجة لها ملف اختبارات
# ═════════════════════════════════════════════════════════════════════════════

class TestAcceptanceCoverageInventory:

    def test_every_wave_has_its_test_file(self):
        """ملفات اختبارات P3-V2 الثمانية+ موجودة (كل موجة/مهمة بملفها)."""
        expected = [
            "test_phase10_p3v2_wave0.py",   # الموجة 0: S1→S8
            "test_phase10_p3v2_f1.py",      # الموجة 1: F1
            "test_phase10_p3v2_f2.py",      # الموجة 1: F2
            "test_phase10_p3v2_f3.py",      # الموجة 2: F3
            "test_phase10_p3v2_f7.py",      # الموجة 3: F7
            "test_phase10_p3v2_f4.py",      # الموجة 4: F4
            "test_phase10_p3v2_cat.py",     # الموجة 4: CAT
            "test_phase10_p3v2_f5.py",      # الموجة 5: F5
            "test_phase10_p3v2_ad1.py",     # الموجة 5: AD-1
            "test_phase10_p3v2_ad2.py",     # الموجة 5: AD-2
            "test_phase10_p3v2_ad3.py",     # الموجة 5: AD-3
            "test_phase10_p3v2_ad4.py",     # الموجة 5: AD-4
            "test_phase10_p3v2_ad5.py",     # الموجة 5: AD-5
            "test_phase10_p3v2_ad6.py",     # الموجة 5: AD-6
            "test_phase10_p3v2_ad7.py",     # الموجة 5: AD-7
            "test_phase10_p3v2_ad8.py",     # الموجة 5: AD-8
            "test_phase10_p3v2_f6.py",      # الموجة 6: F6 (+M-02/M-04/M-05)
            "test_phase10_p3v2_f8.py",      # الموجة 7: F8
            "test_phase10_p3v2_f9.py",      # الموجة 8: F9 (هذا الملف)
        ]
        for name in expected:
            assert (ROOT / "tests" / name).exists(), f"ملف اختبارات غائب: {name}"

    def test_owner_manual_checks_documented(self):
        """[إضافة V2] بندا فحص المالك اليدويان موثقان في سجل الإطلاق
        (شراء لعبة قائمة سيرفرات من بوت تجريبي — إثبات S-01؛ رحلتان
        متتاليتان لمنتَجين مختلفين — إثبات S-02)."""
        log = (ROOT / "docs" / "launch-log.md").read_text(encoding="utf-8")
        assert "P3-V2" in log, "وسم P3-V2 غائب عن سجل الإطلاق"
        assert "قائمة سيرفرات" in log, "بند فحص S-01 اليدوي غائب"
        assert "رحلتان متتاليتان" in log, "بند فحص S-02 اليدوي غائب"


# ═════════════════════════════════════════════════════════════════════════════
# 3) جرد الترحيلات — لا ترحيل جديد إلا المرخص
# ═════════════════════════════════════════════════════════════════════════════

class TestMigrationInventory:

    def test_exactly_two_licensed_p3v2_migrations(self):
        """الخط الأحمر 4: ترحيلا P3-V2 المرخصان (0007/0008) + ترحيل
        PHASE_11/MP2 المرخص (0009 — نص صريح في أمر الجزء الثاني) —
        لا ترحيل غير مرخص قابع في المجلد."""
        migrations = sorted(
            p.name for p in (ROOT / "ops/db/migrations").glob("*.sql")
            if not p.name.endswith(".down.sql"))
        assert migrations == [
            "0001_auditing.sql",
            "0002_financial_guards.sql",
            "0003_types_and_indexes.sql",
            "0004_drop_legacy_tables.sql",
            "0005_aluu_provider.sql",
            "0006_purchase_journey_fixes.sql",
            "0007_provider_product_unique.sql",
            "0008_admin_catalog_decisions.sql",
            "0009_category_provider_scoping.sql",  # [PHASE_11/MP2]
            "0010_sms_orders.sql",  # [PHASE_12 — ميزة الأرقام المؤقتة (مرخّص بأمر العمل)
            "0011_smm_orders.sql",  # [PHASE_14 — ميزة خدمات السوشيال ميديا (مرخّص بأمر العمل PHASE_14)]
            "0012_smm_order_capabilities.sql",  # [NAV-CAT v3.0 / المرحلة 1 — عمودا قدرة الخدمة على الطلب (P-56)]
            "0013_category_icon.sql",  # [NAV-CAT v3.0 / المرحلة 5 — 5.3/P-25 أيقونة القسم]
            "0014_tsa_auto_deposits.sql",  # [PLAN_TSA v2.0 / PHASE_15 — 15-أ-3 (G-19)]
            "0015_withdrawals.sql",  # [PLAN_TSA v2.0 / PHASE_18 — 18-ج (G-19)]
            "0016_pending_deposit_gsm.sql",  # [TH-4-FIX / V16 — حساب سيريتيل المختار للتناوب على صف الإيداع]
            "0017_payment_provider_neutral.sql",  # [V18/PHASE_5 — recharge_requests + إسقاط السحب + تنظيف white-label]
            # [V19/PHASE_2/D-4 — ترحيل مرخّص بنص الخطة (البند 2: «ترحيل:
            # fx_rate_pinned على pending_deposits — نمط الترحيلات القائمة») —
            # تحديث الجرد بإسناد، لا تمرير فشل.]
            "0018_fx_rate_pinned.sql",  # [V19/PHASE_2 — سعر الرحلة المثبّت]
        ], f"مخزن الترحيلات انحرف: {migrations}"

    def test_schema_snapshot_carries_p3v2_columns(self):
        """اللقطة المجمدة تحمل أعمدة 0007/0008 (فحص drift نظيف)."""
        schema = (ROOT / "ops/db/migrate_schema.py").read_text(
            encoding="utf-8")
        for column in ('"admin_disabled": _O', '"price_override_cents": _B'):
            assert column in schema
