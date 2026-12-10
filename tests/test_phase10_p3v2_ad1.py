"""
tests/test_phase10_p3v2_ad1.py — [PHASE_10.P3v2 / الموجة 5 / AD-1] قيد فريد
وقفل للمزامنة (أمر V2 §6/AD-1 — يغلق AD-01 وجزء MP-11).

معايير قبول AD-1 المغطاة:

  1) اختبار سباق بجلسات متوازية: نمط SELECT-then-INSERT المتزامن (نافذة
     السباق الحرفية: B يقرأ «غير موجود» قبل commit A) ← الإدراج الثاني
     يرفضه القيد الفريد (IntegrityError) ← صفر منتجات مكررة بعد rollback.
  2) migrate up/down: الترحيل 0007 مسجل في العدّاء (الملفات + fidelity)
     ودورة up→down→up الوظيفية تعمل (فصل دوكر CI — TestMigrationsFunctional
     يشمل 0007 تلقائياً في نسخة المجلد كاملة؛ هنا نتحقق من الشكل والترتيب).
  3) create_all على SQLite يمر والفهرس الجزئي موجود فعلاً في المخطط
     (sqlite_master) بالمسند WHERE — منتجات اليدوي (provider_code NULL)
     مستثناة حرفياً.
  4) زر «زامن الآن» يلتف بـ with_advisory_lock بنفس مفتاح المهمة اليومية
     (ALUU_CATALOG_SYNC_LOCK_KEY) والقفل المشغول = رسالة «مزامنة جارية
     من مهام أخرى» (لا رسالة فشل) — وفشل المزامنة الحقيقي يبقى رسالة فشل.
  5) upsert المزامنة السعيدة فوق القيد الجديد: مزامنتان متتاليتان =
     نفس المفتاح يُحدَّث لا يُكرَّر (الفهرس الفريد لا يكسر idempotence).
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import select, text as sql_text
from sqlalchemy.exc import IntegrityError

from database.manager import db_manager
from database.models import Category, Product


# ── أحداث مزيفة (نمط اختبارات اللوحة) ───────────────────────────────────────

class FakeMessage:
    def __init__(self):
        self.sent: list[tuple[str, object]] = []

    async def answer(self, text, reply_markup=None, parse_mode=None):
        self.sent.append((text, reply_markup))

    async def edit_text(self, text, reply_markup=None, parse_mode=None):
        self.sent.append((text, reply_markup))


class FakeCallback:
    def __init__(self):
        self.message = FakeMessage()
        self.answered: list = []

    async def answer(self, text=None, show_alert=False):
        self.answered.append(text)


ADMIN = SimpleNamespace(telegram_id=555, role="SUPER_ADMIN", language="ar")


# ── أدوات ────────────────────────────────────────────────────────────────────

async def _make_managed_category(name="شحن ببجي موبايل") -> int:
    async with db_manager.get_session() as session:
        root = Category(name="شحن الألعاب", is_provider_managed=True)
        session.add(root)
        await session.flush()
        game = Category(name=name, parent_id=root.id, is_provider_managed=True)
        session.add(game)
        await session.commit()
        return game.id


def _pack_row(cat_id: int, denom: str = "86") -> Product:
    """صف منتج مزود بنمط إدراج المزامنة حرفياً (upsert INSERT arm)."""
    return Product(
        category_id=cat_id,
        name=f"{denom} Diamonds",
        price_usd=101,
        stock_quantity=-1,
        provider_code="aluu",
        external_game_code="pubgm",
        external_denom=denom,
    )


# ═════════════════════════════════════════════════════════════════════════════
# معيار 1 — سباق SELECT-then-INSERT بجلسات متوازية: القيد الفريد يحسم
# ═════════════════════════════════════════════════════════════════════════════

class TestRaceNoDuplicates:

    async def test_interleaved_select_then_insert_second_loses(self):
        """نافذة السباق الحرفية لـAD-01: أدمنان (أو يدوي+يومية) يقرآن
        «غير موجود» ثم يدرجان — قبل 0007 كان المكرر يُعرض ويُشترى مرتين."""
        cat_id = await _make_managed_category()

        # جلسة A: SELECT (لا شيء) ثم INSERT + flush (بلا commit بعد).
        async with db_manager.get_session() as sa:
            found_a = (await sa.execute(
                select(Product).where(
                    Product.category_id == cat_id,
                    Product.provider_code == "aluu",
                    Product.external_game_code == "pubgm",
                    Product.external_denom == "86",
                )
            )).scalar_one_or_none()
            assert found_a is None
            sa.add(_pack_row(cat_id))
            await sa.flush()

            # جلسة B داخل نافذة السباق (قبل commit A): SELECT يرى القديم
            # فقط — «غير موجود» — هذا جوهر الثغرة.
            async with db_manager.get_session() as sb:
                found_b = (await sb.execute(
                    select(Product).where(
                        Product.category_id == cat_id,
                        Product.provider_code == "aluu",
                        Product.external_game_code == "pubgm",
                        Product.external_denom == "86",
                    )
                )).scalar_one_or_none()
                assert found_b is None, "نافذة السباق: B يجب أن يقرأ قبل commit A"

            await sa.commit()  # A يفوز

        # B يحاول الإدراج بعد فوز A: القيد الفريد الجزئي (0007) يرفض.
        async with db_manager.get_session() as sb:
            sa_add = _pack_row(cat_id)
            sb.add(sa_add)
            with pytest.raises(IntegrityError):
                await sb.flush()
            await sb.rollback()  # دورة فاشلة آمنة — لا كتابات جزئية

        # النتيجة النهائية: منتج واحد حصراً لنفس المفتاح.
        async with db_manager.get_session() as session:
            rows = (await session.execute(
                select(Product).where(
                    Product.category_id == cat_id,
                    Product.provider_code == "aluu",
                )
            )).scalars().all()
            assert len(rows) == 1, f"منتجات مكررة رغم 0007: {len(rows)}"

    async def test_null_provider_products_exempt_from_unique(self):
        """منتجات اليدوي/المخزون (provider_code NULL) خارج القيد: ازدواج
        الأسماء المتعمد بين المنتجات اليدوية مباح كما اليوم (مسند جزئي)."""
        async with db_manager.get_session() as session:
            cat = Category(name="قسم يدوي")
            session.add(cat)
            await session.flush()
            session.add(Product(category_id=cat.id, name="بطاقة", price_usd=100,
                                stock_quantity=-1))
            session.add(Product(category_id=cat.id, name="بطاقة", price_usd=250,
                                stock_quantity=-1))
            await session.commit()  # لا IntegrityError

            rows = (await session.execute(
                select(Product).where(Product.category_id == cat.id)
            )).scalars().all()
            assert len(rows) == 2

    async def test_different_denoms_same_game_coexist(self):
        """مفاتيح مختلفة (باقات مختلفة لنفس اللعبة) لا يتصادم — القيد على
        المفتاح المركب حصراً لا على أي عمود منفرد."""
        cat_id = await _make_managed_category()
        async with db_manager.get_session() as session:
            session.add(_pack_row(cat_id, "86"))
            session.add(_pack_row(cat_id, "172"))
            session.add(_pack_row(cat_id, "385"))
            await session.commit()
        async with db_manager.get_session() as session:
            count = len((await session.execute(
                select(Product).where(
                    Product.category_id == cat_id,
                    Product.provider_code == "aluu",
                )
            )).scalars().all())
            assert count == 3


# ═════════════════════════════════════════════════════════════════════════════
# معيار 3 — create_all على SQLite يحمل الفهرس الجزئي فعلاً
# ═════════════════════════════════════════════════════════════════════════════

class TestSqliteCreateAllCarriesIndex:

    async def test_partial_unique_index_in_sqlite_master(self):
        """conftest يبني create_all لكل اختبار — الفهرسان موجودان بالمخطط
        والمسند الجزئي WHERE provider_code IS NOT NULL حرفياً في SQL الفهرس."""
        async with db_manager.get_session() as session:
            rows = (await session.execute(
                sql_text("SELECT name, sql FROM sqlite_master "
                         "WHERE type='index' AND name IN "
                         "('uq_products_provider_pack','ix_products_provider')")
            )).all()
        by_name = {name: (sql or "") for name, sql in rows}
        assert "uq_products_provider_pack" in by_name, "الفهرس الفريد غائب عن create_all"
        assert "ix_products_provider" in by_name, "فهرس المزود غائب عن create_all"
        assert "UNIQUE" in by_name["uq_products_provider_pack"].upper()
        assert "WHERE provider_code IS NOT NULL" in by_name["uq_products_provider_pack"]


# ═════════════════════════════════════════════════════════════════════════════
# معيار 5 — upsert المزامنة فوق القيد الجديد (idempotence محفوظة)
# ═════════════════════════════════════════════════════════════════════════════

class TestSyncUpsertUnderUniqueIndex:

    async def test_two_sequential_syncs_no_duplicates(self):
        """مزامنة كاملة مرتين متتاليتين بنفس الرد: المفتاح نفسه يُحدَّث
        (upsert) لا يُدرج ثانية — القيد الفريد لم يكسر المسار السعيد."""
        from services.provider_catalog_service import sync_provider_catalog

        class StubProvider:
            provider_id = "aluu"
            display_name = "ALU API (stub)"

            def __init__(self):
                self.get_products_calls = 0

            async def get_games(self):
                return [{"gamecode": "pubgm", "Name": "PUBG Mobile",
                         "totalProducts": 2}]

            async def get_products(self, game_code):
                self.get_products_calls += 1
                return [
                    {"name": "60 Diamonds", "gamecode": "pubgm", "Pack": "60",
                     "requiresUserId": True, "requiresServerId": False,
                     "requiresCharname": False, "price": 0.92,
                     "stockStatus": "in_stock"},
                    {"name": "385 Diamonds", "gamecode": "pubgm", "Pack": "385",
                     "requiresUserId": True, "requiresServerId": False,
                     "requiresCharname": False, "price": 5.53,
                     "stockStatus": "in_stock"},
                ]

            async def aclose(self):
                return None

        summary1 = await sync_provider_catalog(StubProvider())
        assert summary1["ok"] is True and summary1["products_upserted"] == 2
        summary2 = await sync_provider_catalog(StubProvider())
        assert summary2["ok"] is True and summary2["products_upserted"] == 2

        async with db_manager.get_session() as session:
            products = (await session.execute(
                select(Product).where(Product.provider_code == "aluu")
            )).scalars().all()
            assert len(products) == 2, (
                f"ازدواج بعد مزامنتين: {len(products)} — القيد/الـupsert مكسور")
            # السعر حُدِّث لا تضاعف (نفس القيمة من نفس الرد):
            denoms = sorted(p.external_denom for p in products)
            assert denoms == ["385", "60"]


# ═════════════════════════════════════════════════════════════════════════════
# معيار 4 — زر «زامن الآن» داخل القفل (نفس مفتاح المهمة اليومية)
# ═════════════════════════════════════════════════════════════════════════════

class TestSyncNowWrappedInAdvisoryLock:

    async def test_busy_lock_returns_none_and_shows_busy_message(
            self, monkeypatch):
        """القفل مشغول (نتيجة None) ← رسالة «مزامنة جارية من مهام أخرى» —
        لا فشل ولا مزامنة متزامنة."""
        import modules.admin.handlers.admin_providers as panel
        from utils.translations import get_text

        captured: dict = {}

        async def fake_lock(lock_key, func, *args, **kwargs):
            captured["key"] = lock_key
            captured["called"] = False
            return None  # القفل مأخوذ

        monkeypatch.setattr(
            "scheduler.advisory_lock.with_advisory_lock", fake_lock)

        called_sync: list = []

        async def fake_sync(provider=None):
            called_sync.append(provider)
            return {"ok": True}

        monkeypatch.setattr(
            "services.provider_catalog_service.sync_provider_catalog",
            fake_sync)

        cb = FakeCallback()
        await panel.aluu_sync_now(cb, ADMIN)

        assert called_sync == [], "القفل المشغول يجب ألا يشغّل المزامنة أصلاً"
        assert cb.message.sent, "لا رسالة للمستخدم"
        msg = cb.message.sent[0][0]
        assert msg == get_text("adm_prov_sync_busy", "ar"), (
            "رسالة الانشغال حرفياً بالمفتاح المخصص — لا رسالة فشل")

    async def test_same_lock_key_as_daily_job(self, monkeypatch):
        """الاستبعاد المتبادل المقصود: الزر يستخدم نفس مفتاح المهمة
        اليومية حرفياً (ALUU_CATALOG_SYNC_LOCK_KEY) لا مفتاحاً جديداً."""
        import modules.admin.handlers.admin_providers as panel
        from scheduler.aluu_jobs import ALUU_CATALOG_SYNC_LOCK_KEY

        captured: dict = {}

        async def fake_lock(lock_key, func, *args, **kwargs):
            captured["key"] = lock_key
            return await func()

        monkeypatch.setattr(
            "scheduler.advisory_lock.with_advisory_lock", fake_lock)

        async def fake_sync(provider=None):
            return {"ok": True, "games_synced": 0, "products_upserted": 0,
                    "products_hidden": 0, "games_hidden": 0, "errors": []}

        monkeypatch.setattr(
            "services.provider_catalog_service.sync_provider_catalog",
            fake_sync)

        cb = FakeCallback()
        await panel.aluu_sync_now(cb, ADMIN)
        assert captured["key"] == ALUU_CATALOG_SYNC_LOCK_KEY, (
            "الزر يستخدم مفتاحاً غير مفتاح المهمة اليومية — لا استبعاد متبادل")

    async def test_real_sync_failure_is_failure_not_busy(self, monkeypatch):
        """فشل المزامنة الحقيقي داخل القفل ← رسالة الفشل القائمة (لا
        «مشغول») — تمييز الفشل عن الانشغال واجب (حرفية أمر AD-1)."""
        import modules.admin.handlers.admin_providers as panel

        async def fake_lock(lock_key, func, *args, **kwargs):
            return await func()  # القفل حُرِّك طبيعياً

        monkeypatch.setattr(
            "scheduler.advisory_lock.with_advisory_lock", fake_lock)

        async def fake_sync(provider=None):
            raise RuntimeError("provider down")

        monkeypatch.setattr(
            "services.provider_catalog_service.sync_provider_catalog",
            fake_sync)

        cb = FakeCallback()
        await panel.aluu_sync_now(cb, ADMIN)
        assert cb.message.sent, "لا رسالة للمستخدم"
        msg = cb.message.sent[0][0]
        assert "مشغولة" not in msg and "جارية" not in msg, (
            f"فشل حقيقي ظهر كانه انشغال: {msg}")
        assert "فشلت" in msg, f"رسالة الفشل المتوقعة غائبة: {msg}"

    async def test_success_path_still_completes(self, monkeypatch):
        """المسار السعيد عبر القفل: ملخص + تسجيل آخر مزامنة + AuditLog —
        نفس سلوك اليوم مغلّفاً بالقفل."""
        import modules.admin.handlers.admin_providers as panel
        from database.models import AuditLog

        async def fake_lock(lock_key, func, *args, **kwargs):
            return await func()

        monkeypatch.setattr(
            "scheduler.advisory_lock.with_advisory_lock", fake_lock)

        async def fake_sync(provider=None):
            return {"ok": True, "games_synced": 3, "products_upserted": 9,
                    "products_hidden": 1, "games_hidden": 0, "errors": []}

        monkeypatch.setattr(
            "services.provider_catalog_service.sync_provider_catalog",
            fake_sync)

        cb = FakeCallback()
        await panel.aluu_sync_now(cb, ADMIN)
        assert cb.message.sent and "3" in cb.message.sent[0][0]

        from services.settings_service import settings_service
        last = await settings_service.get_setting("aluu_last_sync_summary")
        assert last and "games=3" in str(last)

        async with db_manager.get_session() as session:
            audits = (await session.execute(
                select(AuditLog).where(
                    AuditLog.action == "PROVIDER_CATALOG_SYNC"))).scalars().all()
        assert audits


# ═════════════════════════════════════════════════════════════════════════════
# معيار 2 — الترحيل 0007 في العدّاء (الشكل والترتيب — الفحص الوظيفي الكامل
# بدوكر في CI: TestMigrationsFunctionalDocker ينسخ مجلد الترحيلات كاملاً)
# ═════════════════════════════════════════════════════════════════════════════

class TestMigration0007Registered:

    def test_runner_orders_0007_after_0006(self, tmp_path):
        """العدّاء يكتشف 0007/0008 بالترتيب (discover_migrations بنفس
        آلية التشغيل الحقيقية — نسخة tmp كنمط اختبارات العدّاء)."""
        import importlib.util
        import shutil
        import sys
        from pathlib import Path

        spec = importlib.util.spec_from_file_location(
            "migrate_ad1_test",
            Path(__file__).resolve().parent.parent / "ops" / "db" / "migrate.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules["migrate_ad1_test"] = mod
        try:
            spec.loader.exec_module(mod)
            store = tmp_path / "migrations"
            shutil.copytree(mod.MIGRATIONS_DIR, store)
            migrations = mod.discover_migrations(store)
            names = [f"{m.version}_{m.name}" for m in migrations]
        finally:
            sys.modules.pop("migrate_ad1_test", None)

        assert "0007_provider_product_unique" in names
        assert names.index("0006_purchase_journey_fixes") < \
            names.index("0007_provider_product_unique")
        # الترتيب الكامل المتوقع (0008 آخر ترحيلات P3-V2 — AD-2):
        assert names == [
            "0001_auditing", "0002_financial_guards", "0003_types_and_indexes",
            "0004_drop_legacy_tables", "0005_aluu_provider",
            "0006_purchase_journey_fixes", "0007_provider_product_unique",
            "0008_admin_catalog_decisions",
            "0009_category_provider_scoping",  # [PHASE_11/MP2]
            "0010_sms_orders",  # [PHASE_12 — ميزة الأرقام المؤقتة]
            "0011_smm_orders",  # [PHASE_14 — ميزة خدمات السوشيال ميديا]
            "0012_smm_order_capabilities",  # [NAV-CAT v3.0 / المرحلة 1 — P-56]
            "0013_category_icon",  # [NAV-CAT v3.0 / المرحلة 5 — 5.3/P-25]
            "0014_tsa_auto_deposits",  # [PLAN_TSA v2.0 / PHASE_15 — 15-أ-3 (G-19)]
            "0015_withdrawals",  # [PLAN_TSA v2.0 / PHASE_18 — 18-ج (G-19)]
            "0016_pending_deposit_gsm",  # [TH-4-FIX / V16 — حساب التناوب على صف الإيداع]
            "0017_payment_provider_neutral",  # [V18/PHASE_5 — المزوّد المحايد]
            # [V19/PHASE_2/D-4 — تحديث التوقع بإسناد الخطة: عمود سعر الصرف
            # المثبّت fx_rate_pinned على pending_deposits (الترحيل 0018 —
            # إشعار mismatch الكاذب B-3a). ليس تمريراً لفشل.]
            "0018_fx_rate_pinned",
        ]
