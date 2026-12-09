"""
ops/tests/test_migrations.py — Phase B static gates + schema sync + functional flow
================================================================================
[V4 Phase B / PLAN_V4 §Step B.5] relocated tests/test_migrations.py →
ops/tests/ (git mv; mechanical path updates only — R-B4/R15).

Per PROMPT_PHASE_B Step B.4:
  * Static gates: exactly 4 files in ops/db/migrations/ matching NNNN_*.sql;
    no BEGIN/COMMIT inside any of them; 0004 matches the legacy-drop semantics;
    runner modules have no third-party imports; down-file rules; baseline
    fidelity spot-checks (R-B2).
  * Schema sync: migrate_schema.EXPECTED_SCHEMA must match database.models
    column-for-column, family-for-family (guards the frozen snapshot the
    stdlib-only runner relies on — host-side integration point: the sibling
    project adapts this import to ITS own models; see ops/README.md).
  * Functional (docker-marked, auto-skip without docker — mirrors
    test_backup_and_reports.py skip pattern): full fresh flow against a
    throwaway postgres:15.19-alpine: init_db → up → verify → down 3 → verify
    shows drift → up again → verify clean → tamper → refusal (exit 2).
"""
from __future__ import annotations

import ast
import asyncio
import json
import re
import shutil
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
MIGRATIONS_DIR = ROOT / "ops" / "db" / "migrations"

# The Phase-B baseline set. Future phases extend this list (one line).
EXPECTED_UP_FILES = {
    "0001_auditing.sql",
    "0002_financial_guards.sql",
    "0003_types_and_indexes.sql",
    "0004_drop_legacy_tables.sql",
    "0005_aluu_provider.sql",  # [PHASE_9 / T3]
    "0006_purchase_journey_fixes.sql",  # [PHASE_10 / المرحلة الأولى — E-01/E-03]
    "0007_provider_product_unique.sql",  # [PHASE_10 / P3-V2 / AD-1 — قيد فريد باقات المزود]
    "0008_admin_catalog_decisions.sql",  # [PHASE_10 / P3-V2 / AD-2 — قرارات الأدمن فوق المزامنة]
    "0009_category_provider_scoping.sql",  # [PHASE_11 / MP2 — نطاق المزود للأقسام (ADR-0022)]
    "0010_sms_orders.sql",  # [PHASE_12 — جدول طلبات الأرقام المؤقتة (ميزة SMSPool)]
    "0011_smm_orders.sql",  # [PHASE_14 — جدول طلبات خدمات السوشيال ميديا (SMM PRO — v2)]
    "0012_smm_order_capabilities.sql",  # [NAV-CAT v3.0 / المرحلة 1 — عمودا قدرة الخدمة على الطلب (P-56 refill)]
    "0013_category_icon.sql",  # [NAV-CAT v3.0 / المرحلة 5 — أيقونة عرض القسم (P-25)]
    "0014_tsa_auto_deposits.sql",  # [PLAN_TSA v2.0 / PHASE_15 — أعمدة الدفع التلقائي + كود طرق الدفع (D3/D4)]
    "0015_withdrawals.sql",  # [PLAN_TSA v2.0 / PHASE_18 — جدول طلبات السحب (ADR-0025)]
    "0016_pending_deposit_gsm.sql",  # [TH-4-FIX / V16 — عمود حساب سيريتيل المختار للتناوب]
    "0017_payment_provider_neutral.sql",  # [V18/PHASE_5 — recharge_requests + إسقاط السحب + تنظيف white-label]
    "0018_fx_rate_pinned.sql",  # [V19/PHASE_2 — سعر الصرف المثبّت للرحلة (D-4)]
}
EXPECTED_DOWN_FILES = {
    "0001_auditing.down.sql",
    "0002_financial_guards.down.sql",
    "0003_types_and_indexes.down.sql",
    "0005_aluu_provider.down.sql",  # [PHASE_9 / T3] (0004 بلا down بسياسة الإسقاط)
    "0006_purchase_journey_fixes.down.sql",  # [PHASE_10] (قابل للاسترجاع — data-only)
    "0007_provider_product_unique.down.sql",  # [PHASE_10 / P3-V2 / AD-1] (فهرسان قابلان للإسقاط)
    "0008_admin_catalog_decisions.down.sql",  # [PHASE_10 / P3-V2 / AD-2] (أعمدة data-only قابلة للإسقاط)
    "0009_category_provider_scoping.down.sql",  # [PHASE_11 / MP2] (عمودا بيانات قابلان للإسقاط)
    "0010_sms_orders.down.sql",  # [PHASE_12] (الجدول والنوع قابلان للإسقاط — القاعدة المالية للتراجع موثقة في الملف)
    "0011_smm_orders.down.sql",  # [PHASE_14] (الجدول والنوع قابلان للإسقاط — القاعدة المالية موثقة في الملف)
    "0012_smm_order_capabilities.down.sql",  # [NAV-CAT v3.0 / المرحلة 1] (عمودا بيانات قابلان للإسقاط)
    "0013_category_icon.down.sql",  # [NAV-CAT v3.0 / المرحلة 5] (عمود عرض قابل للإسقاط)
    "0014_tsa_auto_deposits.down.sql",  # [PLAN_TSA v2.0 / PHASE_15] (أعمدة/فهارس قابلة للإسقاط)
    "0015_withdrawals.down.sql",  # [PLAN_TSA v2.0 / PHASE_18] (الجدول وفهرساه قابلان للإسقاط)
    "0016_pending_deposit_gsm.down.sql",  # [TH-4-FIX / V16] (عمود بيانات قابل للإسقاط)
    "0017_payment_provider_neutral.down.sql",  # [V18/PHASE_5] (عكس كامل — عرف 0015)
    "0018_fx_rate_pinned.down.sql",  # [V19/PHASE_2] (عمود بيانات قابل للإسقاط — عرف 0016)
}
RUNNER_MODULES = [
    ROOT / "ops" / "db" / "migrate.py",
    ROOT / "ops" / "db" / "migrate_schema.py",
    ROOT / "ops" / "db" / "migrate_verify.py",
    ROOT / "ops" / "db" / "migrate_preflight.py",  # [V18.1/F7-2/F7-3] preflight+rebaseline (شقيق stdlib-only)
]
# psql-transaction statements owned by the RUNNER, forbidden inside files
# (plpgsql bare BEGIN/END blocks never match: they carry no semicolon here).
TXN_STATEMENT_RE = re.compile(
    r"^\s*(BEGIN|COMMIT|START\s+TRANSACTION)(\s+(TRANSACTION|WORK))?\s*;\s*$",
    re.IGNORECASE,
)


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


# ══════════════════════════════════════════════════════════════════════════════
# STATIC GATES
# ══════════════════════════════════════════════════════════════════════════════

class TestStaticGates:
    """تتحقق من شكل مخزن الترحيلات نفسه — لا DB مطلوبة."""

    def test_exactly_four_numbered_migrations(self):
        files = {p.name for p in MIGRATIONS_DIR.iterdir() if p.is_file()}
        ups = {f for f in files if re.fullmatch(r"\d{4}_[a-z0-9_]+\.sql", f)}
        downs = {f for f in files if re.fullmatch(r"\d{4}_[a-z0-9_]+\.down\.sql", f)}
        assert ups == EXPECTED_UP_FILES, f"up files drifted: {ups ^ EXPECTED_UP_FILES}"
        assert downs == EXPECTED_DOWN_FILES, f"down files drifted: {downs ^ EXPECTED_DOWN_FILES}"
        assert files == (EXPECTED_UP_FILES | EXPECTED_DOWN_FILES), \
            f"unexpected extra files in migrations/: {files - EXPECTED_UP_FILES - EXPECTED_DOWN_FILES}"

    def test_no_begin_commit_inside_migration_files(self):
        """R-B3: الملفات لا تملك معاملات — العدّاء يغلّف كل ملف بمعاملته."""
        offenders = []
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            for lineno, line in enumerate(
                    path.read_text(encoding="utf-8").splitlines(), 1):
                if TXN_STATEMENT_RE.match(line):
                    offenders.append(f"{path.name}:{lineno}: {line.strip()}")
        assert not offenders, "transaction statements found in files: " + "; ".join(offenders)

    def test_0004_is_verbatim_legacy_drop_semantics(self):
        """R-B2: 0004 يتبنى منطق إسقاط v2.1 حرفيًا — 4 عبارات محمية ولا شيء غيرها."""
        content = _read("ops/db/migrations/0004_drop_legacy_tables.sql")
        for stmt in (
            "DROP TABLE IF EXISTS proxy_orders CASCADE;",
            "DROP TABLE IF EXISTS sms_orders CASCADE;",
            "DROP TYPE IF EXISTS proxyorderstatus;",
            "DROP TYPE IF EXISTS smsorderstatus;",
        ):
            assert stmt in content, f"missing statement: {stmt}"
        code = [ln.strip() for ln in content.splitlines()
                if ln.strip() and not ln.strip().startswith("--")]
        drops = [ln for ln in code if ln.upper().startswith("DROP ")]
        others = [ln for ln in code if not ln.upper().startswith("DROP ")]
        assert len(drops) == 4, f"expected exactly 4 DROP statements, got {len(drops)}"
        assert not others, f"non-drop statements in 0004: {others}"

    def test_0004_has_no_down_file_by_policy(self):
        """الإسقاط غير قابل للاسترجاع بالسياسة — مسار التعافي هو النسخة الاحتياطية."""
        assert not (MIGRATIONS_DIR / "0004_drop_legacy_tables.down.sql").exists()
        header = _read("ops/db/migrations/0004_drop_legacy_tables.sql")
        assert "NO .down.sql is provided, by policy" in header

    def test_0005_fidelity_aluu_provider_columns_and_indexes(self):
        """[PHASE_9 / T3] الأعمدة الثلاثة عشر + الفهرسان الجزئيان حرفيًا،
        وبلا أي ForeignKey جديد (الخط الأحمر 11: أعمدة بيانات فقط)."""
        content = _read("ops/db/migrations/0005_aluu_provider.sql")
        for fragment in (
            # products
            "ADD COLUMN IF NOT EXISTS provider_code        VARCHAR(32)  NULL",
            "ADD COLUMN IF NOT EXISTS external_game_code   VARCHAR(64)  NULL",
            "ADD COLUMN IF NOT EXISTS external_denom       VARCHAR(64)  NULL",
            "ADD COLUMN IF NOT EXISTS requires_server_id   BOOLEAN      NOT NULL DEFAULT FALSE",
            "ADD COLUMN IF NOT EXISTS requires_charname    BOOLEAN      NOT NULL DEFAULT FALSE",
            "ADD COLUMN IF NOT EXISTS provider_cost_cents  BIGINT       NULL",
            # categories
            "ADD COLUMN IF NOT EXISTS is_provider_managed BOOLEAN NOT NULL DEFAULT FALSE",
            "ADD COLUMN IF NOT EXISTS margin_percent      NUMERIC(5,2) NULL",
            # orders
            "ADD COLUMN IF NOT EXISTS server_id           VARCHAR(64)  NULL",
            "ADD COLUMN IF NOT EXISTS provider_code       VARCHAR(32)  NULL",
            "ADD COLUMN IF NOT EXISTS provider_order_id   VARCHAR(128) NULL",
            "ADD COLUMN IF NOT EXISTS partner_order_id    VARCHAR(64)  NULL",
            "ADD COLUMN IF NOT EXISTS provider_cost_cents BIGINT       NULL",
            # indexes — عقد idempotency + عمل المراقب الدوري
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_orders_partner_order_id",
            "WHERE partner_order_id IS NOT NULL",
            "CREATE INDEX IF NOT EXISTS ix_orders_inprogress_provider",
            "WHERE status = 'IN_PROGRESS'",
        ):
            assert fragment in content, f"0005 missing: {fragment}"
        # no new ForeignKeys — data columns only
        assert "REFERENCES" not in content.upper(), \
            "0005 must not add ForeignKeys (plan red line 11)"

    def test_0005_down_reverses_everything(self):
        """[PHASE_9 / T3] الـ down يحذف الفهرسين وكل الأعمدة الثلاثة عشر بالعكس."""
        content = _read("ops/db/migrations/0005_aluu_provider.down.sql")
        for column in (
            "provider_cost_cents", "partner_order_id", "provider_order_id",
            "provider_code", "server_id", "margin_percent",
            "is_provider_managed", "requires_charname", "requires_server_id",
            "external_denom", "external_game_code",
        ):
            assert f"DROP COLUMN IF EXISTS {column}" in content, \
                f"0005.down missing column: {column}"
        assert "DROP INDEX IF EXISTS uq_orders_partner_order_id" in content
        assert "DROP INDEX IF EXISTS ix_orders_inprogress_provider" in content

    def test_0006_fidelity_purchase_journey_columns(self):
        """[PHASE_10 / المرحلة الأولى] العمودان data-only حرفياً وبلا أي
        ForeignKey جديد (الخط الأحمر 11 يبقى محفوظاً) + down يعكسهما بالعكس."""
        content = _read("ops/db/migrations/0006_purchase_journey_fixes.sql")
        for fragment in (
            "ADD COLUMN IF NOT EXISTS charname          VARCHAR(64)   NULL",
            "ADD COLUMN IF NOT EXISTS verified_nickname VARCHAR(128)  NULL",
        ):
            assert fragment in content, f"0006 missing: {fragment}"
        assert "REFERENCES" not in content.upper(), \
            "0006 must not add ForeignKeys (plan red line 11)"
        # يطابق أعمدة النموذج الحية (لقطة المخطط المجمدة تتضمنهما أيضاً):
        schema = _read("ops/db/migrate_schema.py")
        assert '"charname": _S' in schema and '"verified_nickname": _S' in schema
        # down يعكسهما بالعكس (verified_nickname أولاً ثم charname):
        down = _read("ops/db/migrations/0006_purchase_journey_fixes.down.sql")
        drop_lines = [ln.strip() for ln in down.splitlines()
                      if ln.strip().startswith("ALTER TABLE")]
        assert drop_lines == [
            "ALTER TABLE orders DROP COLUMN IF EXISTS verified_nickname;",
            "ALTER TABLE orders DROP COLUMN IF EXISTS charname;",
        ]

    def test_0007_fidelity_provider_product_unique(self):
        """[PHASE_10 / P3-V2 / AD-1] الفهرس الفريد الجزئي على مفتاح upsert
        المزامنة + فهرس المزود حرفياً — بلا أعمدة جديدة وبلا أي ForeignKey
        (الخط الأحمر 4/11: فهارس فقط) + المرآة في Product.__table_args__."""
        content = _read("ops/db/migrations/0007_provider_product_unique.sql")
        for fragment in (
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_products_provider_pack",
            "ON products(category_id, provider_code, external_game_code, external_denom)",
            "WHERE provider_code IS NOT NULL",
            "CREATE INDEX IF NOT EXISTS ix_products_provider",
            "ON products(provider_code)",
        ):
            assert fragment in content, f"0007 missing: {fragment}"
        assert "ALTER TABLE" not in content.upper(), \
            "0007 must not add columns (indexes only, plan red line 4)"
        assert "REFERENCES" not in content.upper(), \
            "0007 must not add ForeignKeys (plan red line 11)"
        # المرآة الحية في النموذج (create_all على SQLite/PG تحمل الفهرسين):
        models = _read("database/models.py")
        assert "uq_products_provider_pack" in models
        assert "ix_products_provider" in models
        assert "sqlite_where=text('provider_code IS NOT NULL')" in models
        # down يحذف الفهرسين حرفياً وبلا شيء آخر:
        down = _read("ops/db/migrations/0007_provider_product_unique.down.sql")
        assert "DROP INDEX IF EXISTS ix_products_provider;" in down
        assert "DROP INDEX IF EXISTS uq_products_provider_pack;" in down
        code = [ln.strip() for ln in down.splitlines()
                if ln.strip() and not ln.strip().startswith("--")]
        assert code == [
            "DROP INDEX IF EXISTS ix_products_provider;",
            "DROP INDEX IF EXISTS uq_products_provider_pack;",
        ], f"0007.down must contain exactly the two DROP INDEX lines: {code}"

    def test_0008_fidelity_admin_catalog_decisions(self):
        """[PHASE_10 / P3-V2 / AD-2] الأعمدة الثلاثة data-only حرفياً (تعطيل
        إداري للمنتج والقسم + سعر يدوي) وبلا أي ForeignKey (الخط الأحمر 4/11)
        + المرآة في models واللقطة المجمدة + down يعكسها بالعكس."""
        content = _read("ops/db/migrations/0008_admin_catalog_decisions.sql")
        for fragment in (
            "ADD COLUMN IF NOT EXISTS admin_disabled       BOOLEAN NOT NULL DEFAULT FALSE",
            "ADD COLUMN IF NOT EXISTS price_override_cents BIGINT  NULL",
            "ALTER TABLE categories ADD COLUMN IF NOT EXISTS admin_disabled BOOLEAN NOT NULL DEFAULT FALSE",
        ):
            assert fragment in content, f"0008 missing: {fragment}"
        # فهرس/قيد جديد ممنوع هنا (فهارس 0007 حصراً — الخط الأحمر 4):
        assert "CREATE" not in content.upper().replace("-- [PHASE_10", ""), \
            "0008 must not create indexes (only AD-1's 0007 is licensed)"
        assert "REFERENCES" not in content.upper(), \
            "0008 must not add ForeignKeys (plan red line 11)"
        # المرآة الحية في النماذج + لقطة المخطط المجمدة:
        models = _read("database/models.py")
        assert models.count("admin_disabled = Column(Boolean, nullable=False, default=False)") == 2
        assert "price_override_cents = Column(BigInteger, nullable=True)" in models
        schema = _read("ops/db/migrate_schema.py")
        assert '"admin_disabled": _O' in schema
        assert '"price_override_cents": _B' in schema
        # down يحذف الثلاثة بالعكس (قسم ثم منتج×2):
        down = _read("ops/db/migrations/0008_admin_catalog_decisions.down.sql")
        drop_lines = [ln.strip() for ln in down.splitlines()
                      if ln.strip().startswith("ALTER TABLE")]
        assert drop_lines == [
            "ALTER TABLE categories DROP COLUMN IF EXISTS admin_disabled;",
            "ALTER TABLE products DROP COLUMN IF EXISTS price_override_cents;",
            "ALTER TABLE products DROP COLUMN IF EXISTS admin_disabled;",
        ]

    def test_0009_fidelity_category_provider_scoping(self):
        """[PHASE_11 / MP2 — ADR-0022] عمودا نطاق المزود للأقسام حرفياً
        (provider_code + external_code — بيانات فقط بلا FK وبلا فهرس:
        جدول الأقسام صغير والبحث مقيّد بالأب أصلاً) + تعبئة المُدار القائم
        لمزود aluu + المرآة في models واللقطة المجمدة + down يعكسها."""
        content = _read("ops/db/migrations/0009_category_provider_scoping.sql")
        for fragment in (
            "ALTER TABLE categories ADD COLUMN IF NOT EXISTS provider_code VARCHAR(32) NULL",
            "ALTER TABLE categories ADD COLUMN IF NOT EXISTS external_code VARCHAR(64) NULL",
            "UPDATE categories",
            "SET provider_code = 'aluu'",
            "WHERE is_provider_managed = TRUE",
        ):
            assert fragment in content, f"0009 missing: {fragment}"
        assert "REFERENCES" not in content.upper(), \
            "0009 must not add ForeignKeys (plan red line 11)"
        # فحص أسطر الكود فقط (التعليقات تذكر create_all تعليمياً):
        code_lines = [ln.strip().upper() for ln in content.splitlines()
                      if ln.strip() and not ln.strip().startswith("--")]
        assert not [ln for ln in code_lines if ln.startswith("CREATE ")], \
            "0009 must not create indexes/constraints (columns + backfill only)"
        # المرآة الحية في النموذج + اللقطة المجمدة:
        models = _read("database/models.py")
        assert "provider_code = Column(String(32), nullable=True)" in models
        assert "external_code = Column(String(64), nullable=True)" in models
        schema = _read("ops/db/migrate_schema.py")
        assert '"provider_code": _S' in schema
        assert '"external_code": _S' in schema
        # down يسقط العمودين بالعكس (ترتيب الإضافة معكوساً):
        down = _read("ops/db/migrations/0009_category_provider_scoping.down.sql")
        drop_lines = [ln.strip() for ln in down.splitlines()
                      if ln.strip().startswith("ALTER TABLE")]
        assert drop_lines == [
            "ALTER TABLE categories DROP COLUMN IF EXISTS external_code;",
            "ALTER TABLE categories DROP COLUMN IF EXISTS provider_code;",
        ]

    def test_0010_fidelity_sms_orders(self):
        """[PHASE_12] جدول sms_orders بأعمدته الـ 19 والنوع smsorderstatus
        والفهارس الأربعة حرفياً + FK إلى users(telegram_id) + المرآة في
        migrate_schema + down يسقط الجدول والنوع."""
        content = _read("ops/db/migrations/0010_sms_orders.sql")
        # النوع بسبع قيم بترتيب الـ enum
        for fragment in (
            "CREATE TYPE smsorderstatus AS ENUM",
            "'PENDING'", "'WAITING_SMS'", "'COMPLETED'", "'CANCELLED'",
            "'EXPIRED'", "'REFUNDED'", "'FAILED'",
            "CREATE TABLE IF NOT EXISTS sms_orders",
            "user_id            BIGINT        NOT NULL REFERENCES users(telegram_id)",
            "smspool_order_id   VARCHAR       NULL",
            "provider_id        VARCHAR       NULL DEFAULT 'smspool'",
            "provider_order_id  VARCHAR       NULL",
            "phone_number       VARCHAR       NULL",
            "sms_code           VARCHAR       NULL",
            "full_sms           VARCHAR       NULL",
            "cost_cents         INTEGER       NOT NULL",
            "price_cents        INTEGER       NOT NULL",
            "status             smsorderstatus NOT NULL DEFAULT 'PENDING'",
            "is_refunded        BOOLEAN       NOT NULL DEFAULT FALSE",
            "created_at         TIMESTAMPTZ   NOT NULL DEFAULT now()",
            "expires_at         TIMESTAMPTZ   NULL",
            "completed_at       TIMESTAMPTZ   NULL",
            "updated_at         TIMESTAMPTZ   NULL",
            # الفهارس الأربعة (تطابق index=True في الـ ORM)
            "CREATE INDEX IF NOT EXISTS ix_sms_orders_user_id          ON sms_orders(user_id)",
            "CREATE INDEX IF NOT EXISTS ix_sms_orders_smspool_order_id ON sms_orders(smspool_order_id)",
            "CREATE INDEX IF NOT EXISTS ix_sms_orders_provider_order_id ON sms_orders(provider_order_id)",
            "CREATE INDEX IF NOT EXISTS ix_sms_orders_status           ON sms_orders(status)",
        ):
            assert fragment in content, f"0010 missing: {fragment}"
        # FK إلى users — جدول جديد (لا صلة بخط الأحمر 11 الخاص بجداول قائمة)
        assert "REFERENCES users(telegram_id)" in content
        # المرآة المجمدة: الجدول مسجَّل بكل أعمدته
        schema = _read("ops/db/migrate_schema.py")
        assert '"sms_orders"' in schema
        assert '"provider_order_id": _S' in schema
        assert '"is_refunded": _O' in schema
        # النموذج الحي: SmsOrder معرَّف في ملف الموديول ويُعاد تصديره من
        # database/models.py (نمط ProxyOrder التاريخي). نُطابق أجزاء سطر
        # إعادة التصدير فقط — بوابة R13 تمنع أي مرجع host-package نصي
        # كامل (modules.*) داخل ملفات ops/.
        models = _read("database/models.py")
        assert "import SmsOrder" in models, \
            "database/models.py must re-export SmsOrder (module-file pattern)"
        assert "sms_order" in models, \
            "database/models.py must import SmsOrder from the sms module file"
        # down يسقط الجدول ثم النوع (ترتيب معكوس)
        down = _read("ops/db/migrations/0010_sms_orders.down.sql")
        assert "DROP TABLE IF EXISTS sms_orders CASCADE;" in down
        assert "DROP TYPE IF EXISTS smsorderstatus;" in down

    def test_0011_fidelity_smm_orders(self):
        """[PHASE_14] جدول smm_orders بأعمدته الـ 23 والنوع smmorderstatus
        والفهارس الثلاثة حرفياً + FK إلى users(telegram_id) + المرآة في
        migrate_schema + down يسقط الجدول والنوع (نمط فحوص 0010)."""
        content = _read("ops/db/migrations/0011_smm_orders.sql")
        # النوع بست قيم بترتيب الـ enum (خطة §3.7 — لا WAITING_SMS: آلة حالات SMM مختلفة)
        for fragment in (
            "CREATE TYPE smmorderstatus AS ENUM",
            "'PENDING'", "'IN_PROGRESS'", "'COMPLETED'", "'PARTIAL'",
            "'CANCELLED'", "'FAILED'",
            "CREATE TABLE IF NOT EXISTS smm_orders",
            "user_id               BIGINT          NOT NULL REFERENCES users(telegram_id)",
            "provider_id           VARCHAR         NULL DEFAULT 'smmpro'",
            "provider_order_id     VARCHAR         NULL",
            "service_id            VARCHAR         NOT NULL",
            "service_name          VARCHAR         NOT NULL",
            "service_category      VARCHAR         NULL",
            "link                  VARCHAR(512)    NOT NULL",
            "quantity              INTEGER         NOT NULL",
            "cost_cents            INTEGER         NOT NULL",
            "price_cents           INTEGER         NOT NULL",
            "provider_charge_cents INTEGER         NULL",
            "refunded_cents        INTEGER         NOT NULL DEFAULT 0",
            "status                smmorderstatus  NOT NULL DEFAULT 'PENDING'",
            "is_refunded           BOOLEAN         NOT NULL DEFAULT FALSE",
            "start_count           INTEGER         NULL",
            "remains               INTEGER         NULL",
            "refill_count          INTEGER         NOT NULL DEFAULT 0",
            "last_refill_at        TIMESTAMPTZ     NULL",
            "stuck_alerted         BOOLEAN         NOT NULL DEFAULT FALSE",
            "created_at            TIMESTAMPTZ     NOT NULL DEFAULT now()",
            "completed_at          TIMESTAMPTZ     NULL",
            "updated_at            TIMESTAMPTZ     NULL",
            # الفهارس الثلاثة (تطابق index=True في الـ ORM)
            "CREATE INDEX IF NOT EXISTS ix_smm_orders_user_id           ON smm_orders(user_id)",
            "CREATE INDEX IF NOT EXISTS ix_smm_orders_provider_order_id ON smm_orders(provider_order_id)",
            "CREATE INDEX IF NOT EXISTS ix_smm_orders_status            ON smm_orders(status)",
        ):
            assert fragment in content, f"0011 missing: {fragment}"
        # FK إلى users — جدول جديد كلياً (لا صلة بخط الأحمر 11 الخاص بجداول قائمة)
        assert "REFERENCES users(telegram_id)" in content
        # المرآة المجمدة: الجدول مسجَّل بكل أعمدته
        schema = _read("ops/db/migrate_schema.py")
        assert '"smm_orders"' in schema
        assert '"stuck_alerted": _O' in schema
        assert '"refunded_cents": _I' in schema
        # النموذج الحي: SmmOrder معرَّف في ملف الموديول ويُعاد تصديره من
        # database/models.py (نمط SmsOrder الحرفي).
        models = _read("database/models.py")
        assert "import SmmOrder" in models, \
            "database/models.py must re-export SmmOrder (module-file pattern)"
        assert "smm_order" in models, \
            "database/models.py must import SmmOrder from the smm module file"
        # down يسقط الجدول ثم النوع (ترتيب معكوس)
        down = _read("ops/db/migrations/0011_smm_orders.down.sql")
        assert "DROP TABLE IF EXISTS smm_orders CASCADE;" in down
        assert "DROP TYPE IF EXISTS smmorderstatus;" in down

    def test_0012_fidelity_smm_order_capabilities(self):
        """[NAV-CAT v3.0 / المرحلة 1 — المهمة 1.10] عمودا قدرة الخدمة على صف
        طلب SMM حرفياً (service_refill/service_cancel — بيانات عرض فقط بلا
        منطق مالي وبلا FK وبلا فهرس) + المرآة في النموذج واللقطة المجمدة +
        down يعكسهما (نمط فحوص 0009 — data-only)."""
        content = _read("ops/db/migrations/0012_smm_order_capabilities.sql")
        for fragment in (
            "ALTER TABLE smm_orders ADD COLUMN IF NOT EXISTS service_refill BOOLEAN NOT NULL DEFAULT FALSE",
            "ALTER TABLE smm_orders ADD COLUMN IF NOT EXISTS service_cancel BOOLEAN NOT NULL DEFAULT FALSE",
        ):
            assert fragment in content, f"0012 missing: {fragment}"
        assert "REFERENCES" not in content.upper(), \
            "0012 must not add ForeignKeys (data-only columns)"
        code_lines = [ln.strip().upper() for ln in content.splitlines()
                      if ln.strip() and not ln.strip().startswith("--")]
        assert not [ln for ln in code_lines if ln.startswith(("CREATE ", "UPDATE "))], \
            "0012 must be columns only (no indexes/constraints/backfill)"
        # المرآة الحية في النموذج + اللقطة المجمدة:
        order_model = _read("modules/smm/models/smm_order.py")
        assert "service_refill      = Column(Boolean, default=False, nullable=False)" in order_model
        assert "service_cancel      = Column(Boolean, default=False, nullable=False)" in order_model
        schema = _read("ops/db/migrate_schema.py")
        assert '"service_refill": _O' in schema
        assert '"service_cancel": _O' in schema
        # down يسقط العمودين بالعكس (ترتيب الإضافة معكوساً):
        down = _read("ops/db/migrations/0012_smm_order_capabilities.down.sql")
        drop_lines = [ln.strip() for ln in down.splitlines()
                      if ln.strip().startswith("ALTER TABLE")]
        assert drop_lines == [
            "ALTER TABLE smm_orders DROP COLUMN IF EXISTS service_cancel;",
            "ALTER TABLE smm_orders DROP COLUMN IF EXISTS service_refill;",
        ]

    def test_0013_fidelity_category_icon(self):
        """[NAV-CAT v3.0 / المرحلة 5 — المهمة 5.3] عمود أيقونة القسم حرفياً
        (VARCHAR(8) NULL — بيانات عرض فقط بلا FK وبلا فهرس) + المرآة في
        النموذج واللقطة المجمدة + down يعكسه (نمط فحوص 0012 — data-only)."""
        content = _read("ops/db/migrations/0013_category_icon.sql")
        assert ("ALTER TABLE categories ADD COLUMN IF NOT EXISTS icon "
                "VARCHAR(8) NULL") in content, "0013 missing icon column"
        assert "REFERENCES" not in content.upper(), \
            "0013 must not add ForeignKeys (data-only column)"
        code_lines = [ln.strip().upper() for ln in content.splitlines()
                      if ln.strip() and not ln.strip().startswith("--")]
        assert not [ln for ln in code_lines if ln.startswith(("CREATE ", "UPDATE "))], \
            "0013 must be a column only (no indexes/constraints/backfill)"
        # المرآة الحية في النموذج + اللقطة المجمدة:
        models = _read("database/models.py")
        assert "icon = Column(String(8), nullable=True)" in models, \
            "database/models.py must mirror categories.icon (0013)"
        schema = _read("ops/db/migrate_schema.py")
        assert '"icon": _S' in schema
        # down يسقط العمود:
        down = _read("ops/db/migrations/0013_category_icon.down.sql")
        drop_lines = [ln.strip() for ln in down.splitlines()
                      if ln.strip().startswith("ALTER TABLE")]
        assert drop_lines == [
            "ALTER TABLE categories DROP COLUMN IF EXISTS icon;",
        ]

    def test_0014_fidelity_tsa_auto_deposits(self):
        """[PLAN_TSA v2.0 / PHASE_15 — 15-أ-3 / D3/D4 / G-6] الأعمدة الثمانية
        على pending_deposits + عمود code على payment_methods + الفهرس الفريد
        الجزئي على external_tx_id (خط الدفاع الأخير ضد الائتمان المزدوج) +
        فهرس track_id + الفهرس الفريد الجزئي على code — بلا FK جديد (عرف
        0013) + المرآة في النموذج واللقطة المجمدة + down يعكس كل شيء."""
        content = _read("ops/db/migrations/0014_tsa_auto_deposits.sql")
        for fragment in (
            "ALTER TABLE pending_deposits ADD COLUMN IF NOT EXISTS provider VARCHAR(32) NOT NULL DEFAULT 'manual'",
            "ALTER TABLE pending_deposits ADD COLUMN IF NOT EXISTS external_tx_id VARCHAR(128) NULL",
            "ALTER TABLE pending_deposits ADD COLUMN IF NOT EXISTS currency VARCHAR(16) NULL",
            "ALTER TABLE pending_deposits ADD COLUMN IF NOT EXISTS raw_amount_text VARCHAR(32) NULL",
            "ALTER TABLE pending_deposits ADD COLUMN IF NOT EXISTS fx_rate_used VARCHAR(32) NULL",
            "ALTER TABLE pending_deposits ADD COLUMN IF NOT EXISTS track_id VARCHAR(128) NULL",
            "ALTER TABLE pending_deposits ADD COLUMN IF NOT EXISTS crypto_address VARCHAR(128) NULL",
            "ALTER TABLE pending_deposits ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ NULL",
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_pending_deposits_external_tx_id",
            "ON pending_deposits(external_tx_id) WHERE external_tx_id IS NOT NULL",
            "CREATE INDEX IF NOT EXISTS idx_pending_deposits_track_id",
            "ON pending_deposits(track_id) WHERE track_id IS NOT NULL",
            "ALTER TABLE payment_methods ADD COLUMN IF NOT EXISTS code VARCHAR(32) NULL",
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_payment_methods_code",
            "ON payment_methods(code) WHERE code IS NOT NULL",
        ):
            assert fragment in content, f"0014 missing: {fragment}"
        assert "REFERENCES" not in content.upper(), \
            "0014 must not add ForeignKeys (data-only columns + indexes)"
        assert "BEGIN" not in content.upper() or "--" in content  # الـrunner يملك المعاملات
        # المرآة الحية في النموذج + اللقطة المجمدة:
        models = _read("database/models.py")
        assert "provider = Column(String(32), nullable=False, default='manual')" in models
        assert "external_tx_id = Column(String(128), nullable=True)" in models
        assert "crypto_address = Column(String(128), nullable=True)" in models
        assert "code = Column(String(32), nullable=True)" in models
        schema = _read("ops/db/migrate_schema.py")
        assert '"provider": _S' in schema
        assert '"external_tx_id": _S' in schema
        assert '"crypto_address": _S' in schema
        assert '"expires_at": _T' in schema
        assert '"code": _S' in schema
        # down يعكس كل شيء (الفهارس ثم الأعمدة الثمانية + code)
        down = _read("ops/db/migrations/0014_tsa_auto_deposits.down.sql")
        for fragment in (
            "DROP INDEX IF EXISTS uq_payment_methods_code",
            "ALTER TABLE payment_methods DROP COLUMN IF EXISTS code",
            "DROP INDEX IF EXISTS idx_pending_deposits_track_id",
            "DROP INDEX IF EXISTS uq_pending_deposits_external_tx_id",
            "ALTER TABLE pending_deposits DROP COLUMN IF EXISTS provider",
            "ALTER TABLE pending_deposits DROP COLUMN IF EXISTS external_tx_id",
            "ALTER TABLE pending_deposits DROP COLUMN IF EXISTS expires_at",
        ):
            assert fragment in down, f"0014 down missing: {fragment}"

    def test_0015_fidelity_withdrawals(self):
        """[PLAN_TSA v2.0 / PHASE_18 — 18-ج / ADR-0025] جدول withdrawal_requests
        بأعمدته الـ13 حرفياً + FK واحد إلى users (عرف 0011) + الفهران — الحالة
        نص بلا enum أصلي (أسهل عكساً في down) + المرآة واللقطة + down يسقط
        الفهرسين ثم الجدول."""
        content = _read("ops/db/migrations/0015_withdrawals.sql")
        for fragment in (
            "CREATE TABLE IF NOT EXISTS withdrawal_requests",
            "user_id       BIGINT NOT NULL REFERENCES users(telegram_id)",
            "amount_cents  BIGINT NOT NULL CHECK (amount_cents > 0)",
            "provider      VARCHAR(32) NOT NULL",
            "destination   VARCHAR(128) NOT NULL",
            "resolved_name VARCHAR(128)",
            "tx_ref        VARCHAR(128)",
            "status        VARCHAR(16) NOT NULL DEFAULT 'PENDING'",
            "admin_id      BIGINT",
            "failure_reason TEXT",
            "processed_at  TIMESTAMPTZ",
            "created_at    TIMESTAMPTZ NOT NULL DEFAULT now()",
            "CREATE INDEX IF NOT EXISTS ix_withdrawals_user_status_created",
            "CREATE INDEX IF NOT EXISTS ix_withdrawals_status_created",
        ):
            assert fragment in content, f"0015 missing: {fragment}"
        assert "CREATE TYPE" not in content.upper(), \
            "0015 status is text by design (easier down reversal — 18-ج)"
        # [V18/PHASE_5/0017] الجدول يسقط في 0017 (النص التاريخي للسلسلة يبقى
        # بلا مساس — عرف append-only O-2) · المرآة الحية تحمل RechargeRequest
        # واللقطة المجمدة (17 جدولاً) تحمل recharge_requests.
        # down يسقط الفهرسين ثم الجدول
        down = _read("ops/db/migrations/0015_withdrawals.down.sql")
        down_lines = [ln.strip() for ln in down.splitlines()
                      if ln.strip().startswith(("DROP",))]
        assert down_lines == [
            "DROP INDEX IF EXISTS ix_withdrawals_status_created;",
            "DROP INDEX IF EXISTS ix_withdrawals_user_status_created;",
            "DROP TABLE IF EXISTS withdrawal_requests;",
        ]


    def test_0017_fidelity_payment_provider_neutral(self):
        """[V18 / PHASE_5 / O-1 · O-2 · D-13] جدول recharge_requests بأعمدته
        الـ14 حرفياً (provider منذ اليوم الأول · idempotency_key UNIQUE D-11)
        + إسقاط withdrawal_requests + تنظيف عمودي white-label من
        pending_deposits + المرآة الحية (RechargeRequest) واللقطة المجمدة
        (17 جدولاً — recharge بدل withdrawal) + down عكس كامل."""
        content = _read("ops/db/migrations/0017_payment_provider_neutral.sql")
        for fragment in (
            "CREATE TABLE IF NOT EXISTS recharge_requests",
            "user_id          BIGINT NOT NULL REFERENCES users(telegram_id)",
            "provider         VARCHAR(32) NOT NULL",
            "source           VARCHAR(32)",
            "category         VARCHAR(16)",
            "charged_cents    BIGINT NOT NULL CHECK (charged_cents > 0)",
            "cost_amount      NUMERIC(14,2)",
            "target_gsm       VARCHAR(16) NOT NULL",
            "idempotency_key  VARCHAR(64) UNIQUE",
            "ref              VARCHAR(128)",
            "status           VARCHAR(16) NOT NULL DEFAULT 'PENDING'",
            "failure_reason   TEXT",
            "created_at       TIMESTAMPTZ NOT NULL DEFAULT now()",
            "processed_at     TIMESTAMPTZ",
            "CREATE INDEX IF NOT EXISTS ix_recharge_user_status_created",
            "CREATE INDEX IF NOT EXISTS ix_recharge_status_created",
            # إسقاط السحب (فهرساه أولاً — عرف 0015)
            "DROP INDEX IF EXISTS ix_withdrawals_status_created",
            "DROP TABLE IF EXISTS withdrawal_requests",
            # تنظيف white-label
            "DROP INDEX IF EXISTS idx_pending_deposits_track_id",
            "ALTER TABLE pending_deposits DROP COLUMN IF EXISTS track_id",
            "ALTER TABLE pending_deposits DROP COLUMN IF EXISTS expires_at",
        ):
            assert fragment in content, f"0017 missing: {fragment}"
        assert "CREATE TYPE" not in content.upper(), "0017 status نص بعرف 0015"
        # المرآة الحية + اللقطة المجمدة
        models = _read("database/models.py")
        assert "class RechargeRequest(Base)" in models
        assert "class WithdrawalRequest(Base)" not in models
        schema = _read("ops/db/migrate_schema.py")
        assert '"recharge_requests"' in schema
        assert '"withdrawal_requests"' not in schema
        # عمودا white-label لم يعودا في المرآة الحية
        pd_section = models[models.index("class PendingDeposit"):models.index("class RechargeRequest")]
        assert "track_id = Column" not in pd_section
        assert "expires_at = Column" not in pd_section
        # down عكس كامل (عرف المشروع — يعيد الحالة السابقة)
        down = _read("ops/db/migrations/0017_payment_provider_neutral.down.sql")
        for fragment in (
            "ALTER TABLE pending_deposits ADD COLUMN IF NOT EXISTS track_id",
            "ALTER TABLE pending_deposits ADD COLUMN IF NOT EXISTS expires_at",
            "CREATE TABLE IF NOT EXISTS withdrawal_requests",
            "DROP TABLE IF EXISTS recharge_requests",
        ):
            assert fragment in down, f"0017 down missing: {fragment}"

    def test_0018_fidelity_fx_rate_pinned(self):
        """[V19 / PHASE_2 / D-4] عمود السعر المثبّت للرحلة — نمط 0016 حرفياً:
        ADD COLUMN IF NOT EXISTS + مرآة حية (models.py) + لقطة مجمدة
        (migrate_schema.py) + down عكس كامل."""
        content = _read("ops/db/migrations/0018_fx_rate_pinned.sql")
        for fragment in (
            "ALTER TABLE pending_deposits ADD COLUMN IF NOT EXISTS fx_rate_pinned VARCHAR(32) NULL",
        ):
            assert fragment in content, f"0018 missing: {fragment}"
        # لا معاملات داخل الملف (ADR-0014 — العدّاء يملكها)
        for line in content.splitlines():
            assert not TXN_STATEMENT_RE.match(line), \
                f"0018 owns a transaction statement: {line!r}"
        # المرآة الحية + اللقطة المجمدة
        models = _read("database/models.py")
        assert "fx_rate_pinned = Column(String(32), nullable=True)" in models
        schema = _read("ops/db/migrate_schema.py")
        assert '"fx_rate_pinned": _S' in schema
        # down عكس كامل
        down = _read("ops/db/migrations/0018_fx_rate_pinned.down.sql")
        assert ("ALTER TABLE pending_deposits DROP COLUMN IF EXISTS "
                "fx_rate_pinned") in down

    def test_runner_modules_have_no_third_party_imports(self):
        """العدّاء stdlib فقط (+ وحدات الرفيق المحلية migrate_schema/_verify)."""
        allowed_local = {"migrate", "migrate_schema", "migrate_verify",
                         "migrate_preflight"}  # [V18.1/F7] رفيق العدّاء الجديد
        for path in RUNNER_MODULES:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    names = [node.module]
                for name in names:
                    root = name.split(".")[0]
                    assert root in sys.stdlib_module_names or root in allowed_local, \
                        f"{path.name}: non-stdlib import '{name}'"

    def test_0001_fidelity_pgcrypto_hash_and_immutability(self):
        """R-B2: كل كائنات زوج phase6 موجودة في 0001."""
        content = _read("ops/db/migrations/0001_auditing.sql")
        for fragment in (
            "CREATE EXTENSION IF NOT EXISTS pgcrypto",
            "CREATE OR REPLACE FUNCTION compute_audit_hash()",
            "CREATE TRIGGER audit_hash_trigger",
            "CREATE OR REPLACE FUNCTION prevent_audit_modify()",
            "CREATE TRIGGER prevent_audit_update",
            "CREATE TRIGGER prevent_audit_delete",
            "CREATE TRIGGER prevent_audit_truncate",
            "REVOKE UPDATE, DELETE, TRUNCATE ON audit_logs FROM PUBLIC",
            "ADD COLUMN IF NOT EXISTS prev_hash CHAR(64)",
            "ADD COLUMN IF NOT EXISTS row_hash  CHAR(64)",
            "DROP COLUMN IF EXISTS updated_at",
        ):
            assert fragment in content, f"0001 missing: {fragment}"

    def test_0002_fidelity_financial_guards(self):
        """R-B2: CHECK الرصيد + الفهرسان الجزئيان (phase8/phase2) + العمود."""
        content = _read("ops/db/migrations/0002_financial_guards.sql")
        for fragment in (
            "DROP CONSTRAINT IF EXISTS check_users_balance_nonnegative",
            "ADD CONSTRAINT check_users_balance_nonnegative CHECK (balance >= 0)",
            "ADD COLUMN IF NOT EXISTS is_clawed_back BOOLEAN NOT NULL DEFAULT FALSE",
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_referral_commissions_signup_bonus",
            "WHERE commission_type LIKE 'signup_bonus%'",
            "CREATE INDEX IF NOT EXISTS idx_referral_commissions_order_clawed",
            "WHERE is_clawed_back = FALSE",
        ):
            assert fragment in content, f"0002 missing: {fragment}"

    def test_0003_fidelity_enum_settings_and_final_index_set(self):
        """R-B2: enum + settings unique + مجموعة الفهارس النهائية الموحّدة."""
        content = _read("ops/db/migrations/0003_types_and_indexes.sql")
        for fragment in (
            "CREATE TYPE financiallogtype AS ENUM",
            "ALTER TABLE financial_logs ALTER COLUMN type TYPE financiallogtype",
            "ALTER TABLE financial_logs ALTER COLUMN type SET NOT NULL",
            "DROP CONSTRAINT IF EXISTS settings_key_unique",
            "ADD CONSTRAINT settings_key_unique UNIQUE (key)",
            # KEEP set (six indexes):
            "CREATE INDEX IF NOT EXISTS ix_auditlog_created_at",
            "CREATE INDEX IF NOT EXISTS ix_auditlog_admin_id",
            "CREATE INDEX IF NOT EXISTS ix_financiallog_user_id_created_at",
            "CREATE INDEX IF NOT EXISTS ix_financiallog_type",
            "CREATE INDEX IF NOT EXISTS ix_orders_created_at",
            "CREATE INDEX IF NOT EXISTS ix_orders_coupon_code",
            # DROP set (the phase13-vs-phase18 duplication resolution):
            "DROP INDEX IF EXISTS ix_financial_log_user_id",
            "DROP INDEX IF EXISTS ix_audit_logs_created_at",
        ):
            assert fragment in content, f"0003 missing: {fragment}"
        # the header must enumerate + justify the final index set (contract B.1)
        assert "FINAL INDEX SET" in content
        assert "phase13-vs-phase18" in content

    def test_retired_loose_sql_files_are_gone(self):
        """بوابة B-4: glob القديم يعيد لا شيء + cleanup انتقل إلى ops/db/ops_sql."""
        assert not list((ROOT / "scripts").glob("migration_*.sql")), \
            "loose scripts/migration_*.sql files still present"
        assert (ROOT / "ops" / "db" / "ops_sql" / "cleanup_stuck_orders.sql").is_file()
        assert not (ROOT / "scripts" / "cleanup_stuck_orders.sql").exists()

    def test_db_setup_script_exists_and_runs_new_flow(self):
        path = ROOT / "ops" / "db" / "db_setup.sh"
        assert path.is_file() and path.stat().st_mode & 0o111, "db_setup.sh missing/not executable"
        content = path.read_text(encoding="utf-8")
        assert "set -euo pipefail" in content
        assert "migrate.py\" up" in content or "migrate.py up" in content
        assert "verify" in content
        assert "init_db()" in content

    def test_ci_has_migrations_job_on_real_postgres(self):
        content = _read(".github/workflows/ci.yml")
        assert "migrations:" in content
        assert "postgres:15.19-alpine" in content
        assert "pg_isready" in content
        assert "ops/db/migrate.py up" in content
        assert "ops/db/migrate.py verify" in content

    def test_requirements_has_no_alembic(self):
        """ADR-0014: الـ pin غير المستخدم أُزيل (التعليقات لا تُحسب)."""
        pins = [ln for ln in _read("requirements.txt").splitlines()
                if ln.strip() and not ln.strip().startswith("#")]
        assert not any("alembic" in ln for ln in pins), \
            f"alembic still pinned: {[ln for ln in pins if 'alembic' in ln]}"


# ══════════════════════════════════════════════════════════════════════════════
# SCHEMA SYNC — migrate_schema.py vs the real ORM models
# ══════════════════════════════════════════════════════════════════════════════

class TestSchemaSync:
    """العدّاء stdlib-only لا يستطيع استيراد النماذج — هذه المزامنة تحرس اللقطة
    المجمدة: أي تغيير في database/models.py دون تحديث migrate_schema.py يفشل هنا."""

    @staticmethod
    def _load_migrate_schema():
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "migrate_schema_sync_test", ROOT / "ops" / "db" / "migrate_schema.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    @staticmethod
    def _sa_family(col_type) -> str:
        from sqlalchemy import BigInteger, Boolean, DateTime, Integer, String, Text
        from sqlalchemy import Enum as SAEnum
        if isinstance(col_type, SAEnum):
            return "enum"
        if isinstance(col_type, BigInteger):  # before Integer (subclass!)
            return "bigint"
        if isinstance(col_type, Integer):
            return "int"
        if isinstance(col_type, Boolean):
            return "bool"
        if isinstance(col_type, DateTime):
            return "timestamp"
        if isinstance(col_type, (String, Text)):
            return "text"
        return type(col_type).__name__.lower()

    def test_expected_schema_matches_orm_exactly(self):
        from database.models import Base
        ms = self._load_migrate_schema()
        orm_tables = {t.name: t for t in Base.metadata.sorted_tables}
        assert set(orm_tables) == set(ms.EXPECTED_SCHEMA), (
            f"table drift: ORM-only={set(orm_tables) - set(ms.EXPECTED_SCHEMA)}, "
            f"snapshot-only={set(ms.EXPECTED_SCHEMA) - set(orm_tables)}")
        for name, table in orm_tables.items():
            orm_cols = {c.name: self._sa_family(c.type) for c in table.columns}
            assert orm_cols == ms.EXPECTED_SCHEMA[name], (
                f"column drift on {name}: "
                f"ORM-only={set(orm_cols) ^ set(ms.EXPECTED_SCHEMA[name])}, "
                f"diff={ {k: (orm_cols.get(k), ms.EXPECTED_SCHEMA[name].get(k)) for k in set(orm_cols) | set(ms.EXPECTED_SCHEMA[name]) if orm_cols.get(k) != ms.EXPECTED_SCHEMA[name].get(k)} }")

    def test_expected_tables_constant_consistent(self):
        ms = self._load_migrate_schema()
        assert ms.EXPECTED_TABLES == set(ms.EXPECTED_SCHEMA)
        assert len(ms.EXPECTED_TABLES) == 17  # [V18/PHASE_5] withdrawal→recharge (0017 — نفس العدد)


# ══════════════════════════════════════════════════════════════════════════════
# FUNCTIONAL — docker-marked, auto-skip without docker
# (mirrors tests/test_backup_and_reports.py TestFunction skip pattern)
# ══════════════════════════════════════════════════════════════════════════════

_docker_available = subprocess.run(
    ["which", "docker"], capture_output=True
).returncode == 0


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.skipif(
    not _docker_available,
    reason="اختبارات الترحيل الوظيفية تحتاج docker لتشغيل postgres:15.19-alpine مؤقت"
)
class TestMigrationsFunctionalDocker:
    """التدفق الكامل على PG حقيقي: init_db → up → verify → down 3 → انحراف →
    up مجددًا → نظيف → عبث → رفض (exit 2) → استعادة → نظيف."""

    @staticmethod
    def _load_runner():
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "migrate_func_test", ROOT / "ops" / "db" / "migrate.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        sys.modules["migrate"] = mod
        spec.loader.exec_module(mod)
        return mod

    def test_fresh_flow_verify_drift_and_tamper(self, tmp_path, monkeypatch):
        container = f"phaseb-mig-{uuid.uuid4().hex[:10]}"
        port = _free_port()
        password = "phaseb_func_pw"
        db_name = "telegram_shop"
        subprocess.run(
            ["docker", "run", "-d", "--rm", "--name", container,
             "-e", f"POSTGRES_PASSWORD={password}",
             "-e", f"POSTGRES_DB={db_name}",
             "-p", f"{port}:5432", "postgres:15.19-alpine"],
            check=True, capture_output=True)
        try:
            # wait for readiness
            for _ in range(60):
                rc = subprocess.run(
                    ["docker", "exec", container, "pg_isready",
                     "-U", "postgres", "-d", db_name],
                    capture_output=True).returncode
                if rc == 0:
                    break
                time.sleep(1)
            else:
                pytest.fail("postgres container never became ready")

            # Container readiness can precede the published host-port proxy.
            for _ in range(30):
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=1):
                        break
                except OSError:
                    time.sleep(1)
            else:
                pytest.fail("PostgreSQL host port never became ready")

            # 1) boot path: create_all (same call init_db makes; conftest mocks
            #    the host settings module so we drive the engine directly)
            from sqlalchemy.ext.asyncio import create_async_engine
            from sqlalchemy.exc import OperationalError
            from asyncpg.exceptions import PostgresConnectionError
            from database.models import Base

            async def _init():
                engine = create_async_engine(
                    f"postgresql+asyncpg://postgres:{password}"
                    f"@127.0.0.1:{port}/{db_name}",
                    connect_args={"ssl": False})
                try:
                    for attempt in range(30):
                        try:
                            async with engine.begin() as conn:
                                await conn.run_sync(Base.metadata.create_all)
                            break
                        except (ConnectionError, OSError, OperationalError,
                                PostgresConnectionError):
                            if attempt == 29:
                                raise
                            await asyncio.sleep(0.25)
                finally:
                    await engine.dispose()

            asyncio.run(_init())

            # 2) runner against the container (docker-exec mode, prod pattern).
            #    Migrations are COPIED to tmp so the tamper step never touches
            #    the working tree.
            migrate = self._load_runner()
            store = tmp_path / "migrations"
            shutil.copytree(MIGRATIONS_DIR, store)
            monkeypatch.setattr(migrate, "MIGRATIONS_DIR", store)
            monkeypatch.setattr(migrate, "ENV_FILE", tmp_path / "no.env")
            monkeypatch.setenv("POSTGRES_CONTAINER", container)
            monkeypatch.setenv("POSTGRES_USER", "postgres")
            monkeypatch.setenv("POSTGRES_PASSWORD", password)
            monkeypatch.setenv("POSTGRES_DB", db_name)

            assert migrate.main(["status"]) == 0
            # [phase-0.T0.12] 0004_drop_legacy_tables now requires
            # --confirm-drop-legacy + (--force OR a verified backup_state.json).
            # Fresh CI DB has no backup_state.json → --force is the documented
            # override for clean environments.
            assert migrate.main(["up", "--confirm-drop-legacy", "--force"]) == 0
            assert migrate.main(["verify"]) == 0, "fresh flow: verify must be clean"
            # 3) down 3 → drift visible; up again → clean (idempotent re-apply)
            assert migrate.main(["down", "3"]) == 0
            assert migrate.main(["verify"]) == 1, "after down 3: drift expected"
            assert migrate.main(["up", "--confirm-drop-legacy", "--force"]) == 0
            assert migrate.main(["verify"]) == 0, "after re-up: verify must be clean"
            # 4) tamper: modify an applied file → refusal exit 2, nothing applied
            target = store / "0001_auditing.sql"
            backup = target.read_text(encoding="utf-8")
            target.write_text(backup + "\n-- tampered\n", encoding="utf-8")
            assert migrate.main(["up"]) == 2, "tampered file must refuse with exit 2"
            target.write_text(backup, encoding="utf-8")
            assert migrate.main(["up", "--confirm-drop-legacy", "--force"]) == 0
            assert migrate.main(["verify"]) == 0
        finally:
            subprocess.run(["docker", "rm", "-f", container], capture_output=True)


# ══════════════════════════════════════════════════════════════════════════════
# [phase-0.T0.12] 0004_drop_legacy_tables hard refusal + backup-state guard
# ══════════════════════════════════════════════════════════════════════════════

class TestDropLegacyGuard:
    """T0.12: 0004_drop_legacy_tables requires --confirm-drop-legacy + either
    a verified backup_state.json (last_status == 'ok') OR --force. Without the
    flag, the runner hard-refuses (exit 2) BEFORE touching anything — the
    5-second auto-pause is removed. These tests mock _run_psql so they run
    docker-free.
    """

    @staticmethod
    def _load_runner(monkeypatch, tmp_path, *, applied_versions=(),
                     backup_state: dict | None = None):
        """Load a fresh migrate.py with _run_psql mocked to simulate an
        applied/pending state. The migrations dir is copied to tmp so the
        real store is never touched."""
        import importlib.util
        mod_name = "migrate_t12_test"
        spec = importlib.util.spec_from_file_location(
            mod_name, ROOT / "ops" / "db" / "migrate.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
        # Copy migrations to tmp so tamper/restore never touches the real store.
        store = tmp_path / "migrations"
        shutil.copytree(MIGRATIONS_DIR, store)
        monkeypatch.setattr(mod, "MIGRATIONS_DIR", store)
        monkeypatch.setattr(mod, "ENV_FILE", tmp_path / "no.env")
        monkeypatch.setenv("POSTGRES_CONTAINER", "")  # direct psql mode
        monkeypatch.setenv("POSTGRES_HOST", "localhost")
        monkeypatch.setenv("POSTGRES_PORT", "5432")
        monkeypatch.setenv("POSTGRES_USER", "postgres")
        monkeypatch.setenv("POSTGRES_PASSWORD", "pw")
        monkeypatch.setenv("POSTGRES_DB", "testdb")
        # Backup state file: write to tmp_path/backup_state.json and point
        # BACKUP_STATE_FILE at it (None = no file = no verified backup).
        if backup_state is not None:
            state_file = tmp_path / "backup_state.json"
            state_file.write_text(json.dumps(backup_state))
            monkeypatch.setenv("BACKUP_STATE_FILE", str(state_file))
        else:
            monkeypatch.setenv("BACKUP_STATE_FILE", str(tmp_path / "nonexistent.json"))
        # Mock _run_psql: respond to the standard queries.
        applied_set = set(applied_versions)

        def fake_psql(sql, tuples_only=False):
            sql_stripped = sql.strip()
            # schema_migrations DDL — always succeed
            if sql_stripped.startswith("CREATE TABLE IF NOT EXISTS schema_migrations"):
                return 0, "", ""
            # applied-version query
            if "SELECT version, checksum" in sql_stripped and "schema_migrations" in sql_stripped:
                rows = []
                migrations = mod.discover_migrations()
                for m in migrations:
                    if m.key in applied_set:
                        rows.append(f"{m.key}|{m.checksum}|2026-01-01 00:00:00+00|100")
                return 0, "\n".join(rows), ""
            # unexpected-tables query
            if "SELECT table_name FROM information_schema.tables" in sql_stripped:
                return 0, "", ""  # no unexpected tables (fresh install)
            # BEGIN/COMMIT migration apply — succeed and record
            if sql_stripped.startswith("BEGIN;"):
                # extract version from the INSERT statement
                import re as _re
                m = _re.search(r"VALUES \('(\d{4}_[a-z0-9_]+)',", sql_stripped)
                if m:
                    applied_set.add(m.group(1))
                return 0, "", ""
            # duration update — succeed
            if sql_stripped.startswith("UPDATE schema_migrations SET duration_ms"):
                return 0, "", ""
            return 0, "", ""

        monkeypatch.setattr(mod, "_run_psql", fake_psql)
        return mod, applied_set

    def test_T12_up_without_confirm_flag_refuses(self, tmp_path, monkeypatch):
        """`up` without --confirm-drop-legacy when 0004 is pending → exit 2,
        NOTHING applied (0004 stays pending; 0001-0003 also stay pending
        because the guard fires BEFORE the apply loop)."""
        mod, applied = self._load_runner(monkeypatch, tmp_path, applied_versions=())
        rc = mod.main(["up"])
        assert rc == 2, f"expected exit 2 (refusal); got {rc}"
        # 0004 must NOT be applied (the guard fires before any SQL runs).
        assert "0004_drop_legacy_tables" not in applied, (
            f"T0.12: 0004 was applied without --confirm-drop-legacy; "
            f"applied={applied}"
        )

    def test_T12_up_with_confirm_without_backup_or_force_refuses(
            self, tmp_path, monkeypatch):
        """`up --confirm-drop-legacy` without backup_state.json and without
        --force → exit 2, NOTHING applied."""
        mod, applied = self._load_runner(
            monkeypatch, tmp_path, applied_versions=(),
            backup_state=None)  # no backup_state.json
        rc = mod.main(["up", "--confirm-drop-legacy"])
        assert rc == 2, f"expected exit 2 (no verified backup); got {rc}"
        assert "0004_drop_legacy_tables" not in applied, (
            f"T0.12: 0004 was applied without backup or --force; "
            f"applied={applied}"
        )

    def test_T12_up_with_confirm_and_force_applies(self, tmp_path, monkeypatch):
        """`up --confirm-drop-legacy --force` applies 0004 even without
        backup_state.json (clean environment override)."""
        mod, applied = self._load_runner(
            monkeypatch, tmp_path, applied_versions=(),
            backup_state=None)
        rc = mod.main(["up", "--confirm-drop-legacy", "--force"])
        assert rc == 0, f"expected exit 0 (--force override); got {rc}"
        assert "0004_drop_legacy_tables" in applied, (
            f"T0.12: 0004 should have been applied with --confirm-drop-legacy "
            f"--force; applied={applied}"
        )

    def test_T12_up_with_confirm_and_verified_backup_applies(
            self, tmp_path, monkeypatch):
        """`up --confirm-drop-legacy` with backup_state.json last_status=='ok'
        applies 0004 (no --force needed — the verified backup satisfies the
        guard)."""
        mod, applied = self._load_runner(
            monkeypatch, tmp_path, applied_versions=(),
            backup_state={"last_status": "ok", "last_artifact": "db_backup.sql.gz.gpg"})
        rc = mod.main(["up", "--confirm-drop-legacy"])
        assert rc == 0, f"expected exit 0 (verified backup on record); got {rc}"
        assert "0004_drop_legacy_tables" in applied, (
            f"T0.12: 0004 should have been applied with verified backup; "
            f"applied={applied}"
        )

    def test_T12_up_with_confirm_and_failed_backup_refuses(
            self, tmp_path, monkeypatch):
        """`up --confirm-drop-legacy` with backup_state.json last_status!='ok'
        (e.g. 'failed') → exit 2 — the backup must be verified, not just
        present."""
        mod, applied = self._load_runner(
            monkeypatch, tmp_path, applied_versions=(),
            backup_state={"last_status": "failed"})
        rc = mod.main(["up", "--confirm-drop-legacy"])
        assert rc == 2, (
            f"expected exit 2 (backup_state last_status != 'ok'); got {rc}"
        )
        assert "0004_drop_legacy_tables" not in applied, (
            f"T0.12: 0004 was applied with a FAILED backup on record; "
            f"applied={applied}"
        )

    def test_T12_dry_run_bypasses_guard(self, tmp_path, monkeypatch):
        """`up --dry-run` does NOT require --confirm-drop-legacy (nothing is
        applied; the guard only fires on real runs)."""
        mod, applied = self._load_runner(monkeypatch, tmp_path, applied_versions=())
        rc = mod.main(["up", "--dry-run"])
        assert rc == 0, f"expected exit 0 (dry run); got {rc}"
        # Dry run applies nothing.
        assert applied == set(), (
            f"T0.12: dry-run should not apply anything; applied={applied}"
        )

    def test_T12_no_5s_sleep_in_drop_legacy_path(self, tmp_path, monkeypatch):
        """The old 5-second auto-pause is REMOVED for 0004 — the refusal is
        immediate. Verify by patching time.sleep to fail if called."""
        mod, applied = self._load_runner(monkeypatch, tmp_path, applied_versions=())
        import time as _time
        def fail_if_sleep(_s):
            raise AssertionError(
                "T0.12: time.sleep was called in the drop_legacy path — the "
                "5s auto-pause was supposed to be removed."
            )
        monkeypatch.setattr(_time, "sleep", fail_if_sleep)
        rc = mod.main(["up"])  # should refuse immediately, no sleep
        assert rc == 2

    def test_T12_up_with_non_drop_legacy_pending_no_flag_needed(
            self, tmp_path, monkeypatch):
        """If 0004 is already applied but 0001-0003 are pending (unrealistic
        but tests the guard's scope), `up` without --confirm-drop-legacy
        applies them — the guard only fires for drop_legacy migrations."""
        # 0004 already applied, 0001-0003 pending.
        mod, applied = self._load_runner(
            monkeypatch, tmp_path, applied_versions={"0004_drop_legacy_tables"})
        rc = mod.main(["up"])
        # The non-drop_legacy migrations apply without --confirm-drop-legacy.
        assert rc == 0, f"expected exit 0 (no drop_legacy pending); got {rc}"
        # 0001-0003 are now applied (0004 was already applied).
        assert "0001_auditing" in applied, applied
        assert "0002_financial_guards" in applied, applied
        assert "0003_types_and_indexes" in applied, applied


# ── [V18.1/PHASE_F7/F7-6] حراس preflight + rebaseline — نفس عدة T12 ─────────

class TestV181PreflightRebaseline:
    """[V18.1/F7-6] بوابات تشغيلية لمسار الترحيل (شكوى ميدانية 8):
    preflight يطبع الأعلام المطلوبة عند تعليق 0004 · rebaseline يرفض بلا
    العلم الصريح وينجح به مع ختم applied_by · rebaseline على نسخة غير
    مطبَّقة يرفض · سيناريو التعديل-بعد-التطبيق: رفض up ثم rebaseline ثم
    up يمر. نفس عدة TestDropLegacyGuard._load_runner (فيك _run_psql)."""

    def _load(self, monkeypatch, tmp_path, applied_versions=()):
        """نفس عدة T12 — نسخة migrate.py طازجة بمخزن مؤقت وفيك psql."""
        harness = TestDropLegacyGuard()
        return harness._load_runner(
            monkeypatch, tmp_path, applied_versions=applied_versions)

    def test_v181_f76_1_preflight_prints_0004_flags(self, tmp_path,
                                                    monkeypatch, capsys):
        """[F7-6/1] 0004 معلق على قاعدة قائمة → preflight يطبع الأعلام
        المطلوبة حرفياً + الأمر الجاهز للنسخ + حالة checksum — لا تخمين."""
        mod, applied = self._load(monkeypatch, tmp_path,
                                  applied_versions={"0001_auditing"})
        rc = mod.main(["preflight"])
        out = capsys.readouterr().out
        assert rc == 2, f"باب الخروج: تدخل مطلوب — حصلنا {rc}"
        assert "--confirm-drop-legacy" in out, out
        assert "--force" in out, out
        assert "ATTENTION: irreversible migration pending" in out, out
        assert "0004_drop_legacy_tables" in out, out
        assert "ready-to-copy command:" in out, out
        assert "migrate.py up" in out, out
        # قاعدة قائمة (ليست تثبيتاً جديداً) — لا يوصي بـ db_setup.sh
        assert "EXISTING" in out, out

    def test_v181_f76_2_preflight_fresh_install_recommends_db_setup(
            self, tmp_path, monkeypatch, capsys):
        """[F7-6/1-تممة] قاعدة فارغة (تثبيت جديد) → الأمر الجاهز هو
        db_setup.sh حصراً (القاعدة الواحدة F7-4)."""
        mod, _ = self._load(monkeypatch, tmp_path, applied_versions=())
        mod.main(["preflight"])
        out = capsys.readouterr().out
        assert "EMPTY (fresh install path)" in out, out
        assert "bash ops/db/db_setup.sh" in out, out

    def test_v181_f76_2_rebaseline_requires_explicit_flag(self, tmp_path,
                                                           monkeypatch,
                                                           capsys):
        """[F7-6/2] rebaseline بلا العلم الحرفي --i-verified-the-file يرفض
        (exit 2) ولا يمس schema_migrations."""
        mod, applied = self._load(
            monkeypatch, tmp_path,
            applied_versions={"0001_auditing", "0002_financial_guards"})
        rc = mod.main(["rebaseline", "0002"])
        err = capsys.readouterr().err
        assert rc == 2, f"الرفض بلا العلم — حصلنا {rc}"
        assert "REFUSAL" in err and "--i-verified-the-file" in err, err

    def test_v181_f76_2b_rebaseline_with_flag_stamps_checksum_and_by(
            self, tmp_path, monkeypatch, capsys):
        """[F7-6/2] بالعلم الصريح: يُعيد ختم checksum للنسخة المطبَّقة
        الواحدة ويوثّق applied_by — النجاح exit 0."""
        mod, applied = self._load(
            monkeypatch, tmp_path,
            applied_versions={"0001_auditing", "0002_financial_guards"})
        stamped = {}

        def fake_psql(sql, tuples_only=False):
            s = sql.strip()
            if s.startswith("CREATE TABLE IF NOT EXISTS schema_migrations"):
                return 0, "", ""
            if "SELECT version, checksum" in s:
                rows = [f"{m.key}|{m.checksum}|2026-01-01 00:00:00+00|100"
                        for m in mod.discover_migrations()
                        if m.key in applied]
                return 0, "\n".join(rows), ""
            if s.startswith("UPDATE schema_migrations SET checksum"):
                stamped["sql"] = s
                return 0, "", ""
            return 0, "", ""

        monkeypatch.setattr(mod, "_run_psql", fake_psql)
        rc = mod.main(["rebaseline", "0002", "--i-verified-the-file"])
        out = capsys.readouterr().out
        assert rc == 0, f"بالتصريح الصريح يجب أن ينجح — حصلنا {rc}"
        assert "rebased 0002_financial_guards" in out, out
        # الختم يحدّث checksum + applied_by معاً (من أعاد ومتى)
        assert "SET checksum" in stamped["sql"], stamped
        assert "applied_by" in stamped["sql"], stamped
        assert "rebaseline" in stamped["sql"], stamped

    def test_v181_f76_3_rebaseline_pending_version_refuses(self, tmp_path,
                                                            monkeypatch,
                                                            capsys):
        """[F7-6/3] rebaseline على نسخة غير مطبَّقة أصلاً يرفض — إعادة
        الختم للمطبَّق حصراً (المعلق يُطبَّق بـ up)."""
        mod, applied = self._load(monkeypatch, tmp_path,
                                  applied_versions={"0001_auditing"})
        rc = mod.main(["rebaseline", "0005", "--i-verified-the-file"])
        err = capsys.readouterr().err
        assert rc == 2, f"النسخة غير المطبَّقة تُرفض — حصلنا {rc}"
        assert "NOT applied" in err or "not applied" in err, err

    def test_v181_f76_4_tamper_then_rebaseline_then_up_passes(
            self, tmp_path, monkeypatch, capsys):
        """[F7-6/4 — سيناريو HOTFIX-BOOT-MIGRATIONS] تعديل ملف مترحَّل
        مطبَّق: up يرفض (TAMPER REFUSAL) → rebaseline بالعلم → up يمر.
        هذا هو المخرج الموثق الذي كان مفقوداً (إقفال تشغيلي كامل).

        عدة خاصة (لا عدة T12): فيك psql هنا **يثبّت** الـ checksum المسجل
        عند التحميل (عدّاد T12 يعيد حسابه من الملف فيخفي العبث) — التثبيت
        هو ما تفعله القاعدة الحية فعلاً (السجل لا يتغير بتعديل الملف)."""
        import importlib.util
        mod_name = "migrate_v181_tamper_test"
        spec = importlib.util.spec_from_file_location(
            mod_name, ROOT / "ops" / "db" / "migrate.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
        store = tmp_path / "migrations"
        shutil.copytree(MIGRATIONS_DIR, store)
        monkeypatch.setattr(mod, "MIGRATIONS_DIR", store)
        monkeypatch.setattr(mod, "ENV_FILE", tmp_path / "no.env")
        monkeypatch.setenv("POSTGRES_CONTAINER", "")
        monkeypatch.setenv("POSTGRES_HOST", "localhost")
        monkeypatch.setenv("POSTGRES_PORT", "5432")
        monkeypatch.setenv("POSTGRES_USER", "postgres")
        monkeypatch.setenv("POSTGRES_PASSWORD", "pw")
        monkeypatch.setenv("POSTGRES_DB", "testdb")

        applied_keys = {"0001_auditing", "0002_financial_guards",
                        "0003_types_and_indexes", "0004_drop_legacy_tables"}
        # لقطة الـ checksum المسجلة (كما ختمها التطبيق الأصلي) — لا تتغير
        recorded = {m.key: m.checksum
                    for m in mod.discover_migrations()
                    if m.key in applied_keys}
        # جدول المحاكاة: version → (checksum, rebased?)
        table = {k: {"checksum": v, "rebased": False} for k, v in
                 recorded.items()}
        applied_set = set(applied_keys)

        def fake_psql(sql, tuples_only=False):
            s = sql.strip()
            if s.startswith("CREATE TABLE IF NOT EXISTS schema_migrations"):
                return 0, "", ""
            if "SELECT version, checksum" in s:
                rows = [f"{k}|{table[k]['checksum']}|"
                        "2026-01-01 00:00:00+00|100" for k in sorted(table)]
                return 0, "\n".join(rows), ""
            if "SELECT table_name FROM information_schema.tables" in s:
                return 0, "", ""
            if s.startswith("BEGIN;"):
                import re as _re
                mm = _re.search(r"VALUES \('(\d{4}_[a-z0-9_]+)', "
                                r"'([0-9a-f]{64})'", s)
                if mm:
                    applied_set.add(mm.group(1))
                    table[mm.group(1)] = {"checksum": mm.group(2),
                                          "rebased": False}
                return 0, "", ""
            if s.startswith("UPDATE schema_migrations SET duration_ms"):
                return 0, "", ""
            if s.startswith("UPDATE schema_migrations SET checksum"):
                import re as _re
                mm = _re.search(r"checksum = '([0-9a-f]{64})'", s)
                mv = _re.search(r"version = '(\d{4}_[a-z0-9_]+)'", s)
                if mm and mv:
                    table[mv.group(1)]["checksum"] = mm.group(1)
                    table[mv.group(1)]["rebased"] = True
                return 0, "", ""
            return 0, "", ""

        monkeypatch.setattr(mod, "_run_psql", fake_psql)

        # عدّل ملفاً مطبَّقاً (نمط hotfix بعد التطبيق) — checksum الملف يتغير
        target = store / "0002_financial_guards.sql"
        target.write_text(
            target.read_text(encoding="utf-8")
            + "\n-- post-apply hotfix edit (V18.1/F7-6 scenario)\n",
            encoding="utf-8")

        # 1) up يرفض بـ TAMPER (السجل ≠ الملف — exit 2)
        rc = mod.main(["up", "--confirm-drop-legacy", "--force", "--yes"])
        err = capsys.readouterr().err
        assert rc == 2, f"TAMPER REFUSAL متوقع — حصلنا {rc}"
        assert "TAMPER REFUSAL" in err, err
        assert "0002_financial_guards was modified" in err, err

        # 2) rebaseline بلا العلم يرفض أيضاً (البوابة المزدوجة)
        rc = mod.main(["rebaseline", "0002"])
        assert rc == 2

        # 3) rebaseline بالتصريح الصريح يفك القفل (ختم جديد + applied_by)
        rc = mod.main(["rebaseline", "0002", "--i-verified-the-file"])
        out = capsys.readouterr().out
        assert rc == 0, out
        assert table["0002_financial_guards"]["rebased"] is True

        # 4) up يمر الآن (البقية المعلقة تطبَّق بلا رفض)
        rc = mod.main(["up", "--confirm-drop-legacy", "--force", "--yes"])
        out = capsys.readouterr().out
        assert rc == 0, out
        assert "0005_aluu_provider" in applied_set, (
            "السلسلة أكملت بعد فك القفل")
