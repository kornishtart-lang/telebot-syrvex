"""
tests/core/test_migrate_runner.py — منطق عدّاء الترحيلات بمُنفّذ psql وهمي
==========================================================================
Per PROMPT_PHASE_B Step B.4: runner-logic unit tests with a FAKE executor
injected at the `_run_psql()` seam (checksum ordering · tamper refusal with
exit 2 and nothing applied · baseline refuses / never stamps 0004 · down
refusal when an irreversible migration blocks the requested depth · env-file
parsing · password hygiene · JSON output). No database and no docker needed.

FakePsql يفهم لغة الـ SQL التي يُصدِرها العدّاء نفسه (DDL الجدول، SELECT
السجلات، معاملات BEGIN/INSERT/COMMIT و BEGIN/DELETE/COMMIT، وطلاسم استعلامات
verify) ويحافظ على "عالم" صغير: جداول/أعمدة/فهارس/triggers — بحيث تتغيّر
نتائج verify تبعًا لما طُبّق فعلًا، تمامًا كما على قاعدة حقيقية.
"""
from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent  # tests/core → project root


# ══════════════════════════════════════════════════════════════════════════════
# Loading the runner (ops/db/ is not a package — load by path) + fixtures
# [V4 Phase B / PLAN_V4] runner relocated scripts/ → ops/db/; this file was
# NOT in the contract's enumerated test list (B.2.7) — discovered broken by
# the Phase-B interim battery; mechanical path-string fix only, stays
# host-side (moves are enumerated; recorded in the execution log).
# ══════════════════════════════════════════════════════════════════════════════

def _load_migrate():
    spec = importlib.util.spec_from_file_location("migrate", ROOT / "ops" / "db" / "migrate.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["migrate"] = mod  # so migrate_verify's lazy `from migrate import` binds HERE
    spec.loader.exec_module(mod)
    return mod


def _load_migrate_schema():
    spec = importlib.util.spec_from_file_location(
        "migrate_schema_runner_test", ROOT / "ops" / "db" / "migrate_schema.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def migrate():
    return _load_migrate()


@pytest.fixture()
def schema():
    return _load_migrate_schema()


AUDIT_TRIGGERS = {"audit_hash_trigger", "prevent_audit_update",
                  "prevent_audit_delete", "prevent_audit_truncate"}
GUARD_INDEXES = {"ux_referral_commissions_signup_bonus",
                 "idx_referral_commissions_order_clawed"}
FINAL_INDEXES = {"ix_auditlog_created_at", "ix_auditlog_admin_id",
                 "ix_financiallog_user_id_created_at", "ix_financiallog_type",
                 "ix_orders_created_at", "ix_orders_coupon_code"}
# [PHASE_9 / 0005] فهرسا عقد idempotency + عمل المراقب الدوري
ALU_INDEXES = {"uq_orders_partner_order_id", "ix_orders_inprogress_provider"}
FAMILY_TO_PG = {"int": "integer", "bigint": "bigint", "text": "character varying",
                "bool": "boolean", "timestamp": "timestamp with time zone",
                "enum": "USER-DEFINED", "date": "date", "numeric": "numeric"}


class FakePsql:
    """منفّذ وهمي عند درزة _run_psql — يفهم SQL العدّاء ويحافظ على حالة عالم."""

    def __init__(self, mode: str = "fresh"):
        ms = _load_migrate_schema()
        self.tables = set(ms.EXPECTED_TABLES) | {"schema_migrations"}
        self.columns = {t: dict(c) for t, c in ms.EXPECTED_SCHEMA.items()}
        self.columns["schema_migrations"] = {
            "version": "text", "checksum": "text", "applied_at": "timestamp",
            "duration_ms": "int", "applied_by": "text"}
        self.extensions: set[str] = set()
        self.triggers: set[str] = set()
        self.indexes: set[str] = set()
        self.constraints: set[str] = set()
        self.types = {"financiallogtype"}  # create_all ينشئه على قاعدة جديدة
        self.applied: dict[str, str] = {}
        self.sql_log: list[str] = []
        self.mode = mode
        if mode == "prod":
            # قاعدة إنتاج قديمة: الكائنات موجودة (طُبّقت تاريخيًا) لكن بلا
            # سجلات schema_migrations + الجداول القديمة ما تزال حية.
            # [PHASE_9 / 0005] تُطبّق تاريخيًا أيضاً — الفرضية أن قاعدة الإنتاج
            # ظلت مواكبة للكائنات عبر مسار الإقلاع (create_all + صيانة يدوية)
            # حتى آخر نسخة قابلة للعيش بلا سجلات؛ وبدونها يفشل verify قبل
            # أن يختم baseline أي شيء.
            self._apply_version("0001")
            self._apply_version("0002")
            self._apply_version("0003")
            self._apply_version("0005")
            self.extras = {"proxy_orders", "sms_orders", "migration_state"}
        else:
            self.extras: set[str] = set()

    # ── world transitions (mirror what each real migration provides) ─────────
    def _apply_version(self, v: str) -> None:
        if v == "0001":
            self.extensions.add("pgcrypto")
            self.triggers |= AUDIT_TRIGGERS
        elif v == "0002":
            self.constraints.add("check_users_balance_nonnegative")
            self.indexes |= GUARD_INDEXES
        elif v == "0003":
            self.types.add("financiallogtype")
            self.constraints.add("settings_key_unique")
            self.indexes |= FINAL_INDEXES
        elif v == "0005":
            self.indexes |= ALU_INDEXES
        elif v == "0004":
            self.extras.discard("proxy_orders")
            self.extras.discard("sms_orders")

    def _revert_version(self, v: str) -> None:
        if v == "0001":
            self.extensions.discard("pgcrypto")
            self.triggers -= AUDIT_TRIGGERS
        elif v == "0002":
            self.constraints.discard("check_users_balance_nonnegative")
            self.indexes -= GUARD_INDEXES
        elif v == "0003":
            self.constraints.discard("settings_key_unique")
            self.indexes -= FINAL_INDEXES
        elif v == "0005":
            self.indexes -= ALU_INDEXES
        elif v == "0004":
            pass  # irreversible by design

    # ── the seam ──────────────────────────────────────────────────────────────
    def __call__(self, sql: str, tuples_only: bool = False):
        self.sql_log.append(sql)
        s = sql.strip()
        if s.startswith("CREATE TABLE IF NOT EXISTS schema_migrations"):
            return 0, "", ""
        if s.startswith("SELECT version, checksum, applied_at, duration_ms"):
            rows = [f"{v}|{c}|2026-10-31 00:00:00+00|12"
                    for v, c in sorted(self.applied.items())]
            return 0, "".join(r + "\n" for r in rows), ""
        if s.startswith("BEGIN;") and "INSERT INTO schema_migrations" in s:
            m = re.search(r"VALUES \('([^']+)', '([0-9a-f]{64})'", s)
            self.applied[m.group(1)] = m.group(2)
            self._apply_version(m.group(1)[:4])
            return 0, "", ""
        if s.startswith("BEGIN;") and "DELETE FROM schema_migrations" in s:
            m = re.search(r"DELETE FROM schema_migrations WHERE version = '([^']+)'", s)
            version = m.group(1)
            self.applied.pop(version, None)
            self._revert_version(version[:4])
            return 0, "", ""
        if s.startswith("UPDATE schema_migrations SET duration_ms"):
            return 0, "", ""
        if s.startswith("INSERT INTO schema_migrations"):  # baseline stamp
            m = re.search(r"VALUES \('([^']+)', '([0-9a-f]{64})'", s)
            self.applied[m.group(1)] = m.group(2)
            return 0, "", ""
        # ── verify queries ────────────────────────────────────────────────────
        if "FROM pg_extension" in s:
            return 0, ("1\n" if "pgcrypto" in self.extensions else ""), ""
        if "FROM pg_trigger" in s:
            return 0, "".join(t + "\n" for t in sorted(self.triggers)), ""
        if "FROM pg_indexes" in s:
            name = re.search(r"indexname = '([^']+)'", s).group(1)
            return 0, ("1\n" if name in self.indexes else ""), ""
        if "FROM pg_constraint" in s:
            name = re.search(r"conname = '([^']+)'", s).group(1)
            return 0, ("1\n" if name in self.constraints else ""), ""
        if "FROM pg_type" in s:
            name = re.search(r"typname = '([^']+)'", s).group(1)
            return 0, ("1\n" if name in self.types else ""), ""
        if "FROM information_schema.tables" in s:
            return 0, "".join(t + "\n" for t in sorted(self.tables | self.extras)), ""
        if "FROM information_schema.columns" in s:
            tname = re.search(r"table_name = '([^']+)'", s).group(1)
            cols = self.columns.get(tname, {})
            return 0, "".join(f"{c}|{FAMILY_TO_PG.get(f, f)}\n"
                              for c, f in sorted(cols.items())), ""
        return 0, "", ""


def _make_store(tmp_path: Path) -> Path:
    store = tmp_path / "migrations"
    store.mkdir()
    files = {
        "0001_alpha.sql": "CREATE TABLE a (id int);",
        "0001_alpha.down.sql": "DROP TABLE a;",
        "0002_beta.sql": "CREATE TABLE b (id int);",
        "0002_beta.down.sql": "DROP TABLE b;",
        "0003_gamma.sql": "CREATE TABLE c (id int);",  # بلا down → غير قابل للاسترجاع
        "0004_drop_legacy_tables.sql": "DROP TABLE IF EXISTS legacy CASCADE;",
        # [PHASE_9 / 0005] قابل للاسترجاع (له down — كالترحيل الحقيقي)
        "0005_delta.sql": "CREATE INDEX dx ON c (id);",
        "0005_delta.down.sql": "DROP INDEX dx;",
    }
    for name, body in files.items():
        (store / name).write_text(body, encoding="utf-8")
    return store


def _wire(migrate, monkeypatch, tmp_path, mode: str = "fresh") -> FakePsql:
    """بيئة محكمة: env وهمي + مخزن tmp + منفّذ وهمي عند الدرزة."""
    for var in ("POSTGRES_CONTAINER", "POSTGRES_HOST", "POSTGRES_PORT",
                "POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("POSTGRES_CONTAINER", "fake_container")
    monkeypatch.setenv("POSTGRES_USER", "postgres")
    monkeypatch.setenv("POSTGRES_PASSWORD", "fake_pw")
    monkeypatch.setenv("POSTGRES_DB", "fakedb")
    monkeypatch.setattr(migrate, "ENV_FILE", tmp_path / "nonexistent.env")
    store = _make_store(tmp_path)
    monkeypatch.setattr(migrate, "MIGRATIONS_DIR", store)
    fake = FakePsql(mode=mode)
    monkeypatch.setattr(migrate, "_run_psql", fake)
    return fake


# ══════════════════════════════════════════════════════════════════════════════
# TESTS
# ══════════════════════════════════════════════════════════════════════════════

class TestDiscovery:
    def test_discovery_orders_by_version_and_binds_downs(self, migrate, tmp_path):
        store = _make_store(tmp_path)
        found = migrate.discover_migrations(store)
        assert [m.key for m in found] == [
            "0001_alpha", "0002_beta", "0003_gamma", "0004_drop_legacy_tables",
            "0005_delta"]
        assert found[0].down_path is not None
        assert found[2].down_path is None          # gamma: irreversible
        assert found[3].down_path is None          # 0004: policy
        assert found[4].down_path is not None      # 0005: reversible [PHASE_9]
        assert all(len(m.checksum) == 64 for m in found)

    def test_duplicate_version_refused(self, migrate, tmp_path):
        store = _make_store(tmp_path)
        (store / "0001_duplicate.sql").write_text("SELECT 1;")
        with pytest.raises(migrate.RunnerError, match="duplicate migration version"):
            migrate.discover_migrations(store)

    def test_empty_store_refused(self, migrate, tmp_path):
        store = tmp_path / "empty"
        store.mkdir()
        with pytest.raises(migrate.RunnerError, match="no NNNN_"):
            migrate.discover_migrations(store)


class TestUp:
    def test_up_applies_in_order_inside_transactions(self, migrate, monkeypatch,
                                                     tmp_path, capsys):
        fake = _wire(migrate, monkeypatch, tmp_path)
        assert migrate.main(["up", "--confirm-drop-legacy", "--force"]) == 0
        assert list(fake.applied) == ["0001_alpha", "0002_beta",
                                      "0003_gamma", "0004_drop_legacy_tables",
                                      "0005_delta"]
        txn = next(s for s in fake.sql_log if s.startswith("BEGIN;"))
        assert txn.rstrip().endswith("COMMIT;")
        assert "CREATE TABLE a (id int);" in txn       # محتوى الملف داخل المعاملة
        assert "INSERT INTO schema_migrations" in txn  # والتسجيل في المعاملة نفسها
        applied_versions = [m.group(1) for m in
                            re.finditer(r"VALUES \('([^']+)', '[0-9a-f]{64}'",
                                        "".join(fake.sql_log))]
        assert applied_versions == ["0001_alpha", "0002_beta",
                                    "0003_gamma", "0004_drop_legacy_tables",
                                    "0005_delta"]

    def test_up_dry_run_applies_nothing(self, migrate, monkeypatch, tmp_path, capsys):
        fake = _wire(migrate, monkeypatch, tmp_path)
        assert migrate.main(["up", "--dry-run"]) == 0
        assert fake.applied == {}
        assert not any(s.startswith("BEGIN;") for s in fake.sql_log)
        out = capsys.readouterr().out
        assert "0001_alpha" in out and "dry run" in out

    def test_up_idempotent_when_all_applied(self, migrate, monkeypatch, tmp_path):
        fake = _wire(migrate, monkeypatch, tmp_path)
        assert migrate.main(["up", "--confirm-drop-legacy", "--force"]) == 0
        begins_before = sum(s.startswith("BEGIN;") for s in fake.sql_log)
        assert migrate.main(["up", "--confirm-drop-legacy", "--force"]) == 0
        begins_after = sum(s.startswith("BEGIN;") for s in fake.sql_log)
        assert begins_after == begins_before  # لا معاملات جديدة

    def test_tamper_refusal_exit2_nothing_applied(self, migrate, monkeypatch,
                                                  tmp_path, capsys):
        fake = _wire(migrate, monkeypatch, tmp_path)
        assert migrate.main(["up", "--confirm-drop-legacy", "--force"]) == 0
        before = dict(fake.applied)
        # ملف مُطبَّق يُعدَّل + ملف معلّق جديد يجب ألا يُطبَّق أيضًا
        # ([PHASE_9 / 0005] الإصدار 0005 صار محجوزاً بهجين المخزن — نزرع 0006)
        (tmp_path / "migrations" / "0002_beta.sql").write_text(
            "CREATE TABLE b (id int, tampered int);")
        (tmp_path / "migrations" / "0006_epsilon.sql").write_text("SELECT 5;")
        rc = migrate.main(["up", "--confirm-drop-legacy", "--force"])
        assert rc == 2, "الملف المُعدَّل يجب أن يُرفض بالكود 2"
        assert fake.applied == before, "لا يجوز تطبيق أي شيء عند الرفض"
        assert "0006_epsilon" not in fake.applied
        err = capsys.readouterr().err
        assert "TAMPER REFUSAL" in err and "NOTHING was applied" in err

    def test_missing_file_for_recorded_version_refused(self, migrate, monkeypatch,
                                                       tmp_path):
        _wire(migrate, monkeypatch, tmp_path)
        assert migrate.main(["up", "--confirm-drop-legacy", "--force"]) == 0
        (tmp_path / "migrations" / "0003_gamma.sql").unlink()
        assert migrate.main(["up", "--confirm-drop-legacy", "--force"]) == 2

    def test_T12_up_refuses_without_confirm_flag_on_legacy_db(
            self, migrate, monkeypatch, tmp_path, capsys):
        """[phase-0.T0.12] Replaces test_up_warns_and_pauses_before_drop_legacy_on_legacy_db.
        The 5-second auto-pause is REMOVED — `up` without --confirm-drop-legacy
        hard-refuses (exit 2) BEFORE touching anything, even on a legacy DB.
        Nothing is applied; no sleep is called."""
        fake = _wire(migrate, monkeypatch, tmp_path, mode="prod")
        fake.applied = {}  # لم يُختم شيء بعد
        sleeps: list[float] = []
        monkeypatch.setattr(migrate.time, "sleep",
                            lambda s: sleeps.append(s))
        # dry-run still bypasses the guard (nothing applied).
        assert migrate.main(["up", "--dry-run"]) == 0
        # real run WITHOUT --confirm-drop-legacy → hard refusal.
        rc = migrate.main(["up"])
        assert rc == 2, (
            "T0.12: up without --confirm-drop-legacy must hard-refuse (exit 2), "
            f"got {rc}"
        )
        # No sleep — the 5s auto-pause was removed.
        assert sleeps == [], (
            f"T0.12: the 5s auto-pause was removed — time.sleep must NOT be "
            f"called; got {sleeps}"
        )
        # Nothing applied — the guard fires BEFORE the apply loop.
        assert fake.applied == {}, (
            f"T0.12: refusal must not apply anything; got {fake.applied}"
        )
        err = capsys.readouterr().err
        assert "REFUSAL" in err, "T0.12: refusal message must mention REFUSAL"
        assert "drop_legacy" in err, (
            "T0.12: refusal message must name the drop_legacy migration"
        )
        assert "--confirm-drop-legacy" in err, (
            "T0.12: refusal message must tell the operator the exact flag to use"
        )
        assert "NOTHING was applied" in err

    def test_T12_up_confirm_with_force_applies_without_sleep(
            self, migrate, monkeypatch, tmp_path):
        """[phase-0.T0.12] Replaces test_up_yes_skips_the_pause. --yes no
        longer pauses (it is deprecated). The new opt-in is
        --confirm-drop-legacy + (--force OR a verified backup_state.json).
        On a clean test env (no backup_state.json), --force is the override.
        The apply succeeds immediately — no sleep, no pause."""
        fake = _wire(migrate, monkeypatch, tmp_path, mode="prod")
        fake.applied = {}
        sleeps: list[float] = []
        monkeypatch.setattr(migrate.time, "sleep",
                            lambda s: sleeps.append(s))
        assert migrate.main(["up", "--confirm-drop-legacy", "--force"]) == 0
        assert sleeps == [], (
            f"T0.12: --confirm-drop-legacy --force must NOT sleep; got {sleeps}"
        )
        assert "0004_drop_legacy_tables" in fake.applied, (
            "T0.12: --confirm-drop-legacy --force must apply 0004"
        )


class TestDown:
    def test_down_reverts_in_reverse_order(self, migrate, monkeypatch, tmp_path, capsys):
        fake = _wire(migrate, monkeypatch, tmp_path)
        assert migrate.main(["up", "--confirm-drop-legacy", "--force"]) == 0
        assert migrate.main(["down", "2"]) == 0
        # gamma و 0004 غير قابلَين للاسترجاع → آخر اثنين قابلَين هما delta ثم beta
        assert list(fake.applied) == ["0001_alpha", "0003_gamma",
                                      "0004_drop_legacy_tables"]
        reverts = [m.group(1) for m in
                   re.finditer(r"DELETE FROM schema_migrations WHERE version = '([^']+)'",
                               "".join(fake.sql_log))]
        assert reverts == ["0005_delta", "0002_beta"]
        err = capsys.readouterr().err
        assert "0003_gamma is irreversible" in err
        assert "0004_drop_legacy_tables is irreversible" in err

    def test_down_refusal_exit3_when_irreversible_blocks_depth(
            self, migrate, monkeypatch, tmp_path, capsys):
        fake = _wire(migrate, monkeypatch, tmp_path)
        assert migrate.main(["up", "--confirm-drop-legacy", "--force"]) == 0
        before = dict(fake.applied)
        assert migrate.main(["down", "99"]) == 3
        assert fake.applied == before, "الرفض لا يسترجع شيئًا"
        err = capsys.readouterr().err
        assert "REFUSAL" in err and "irreversible" in err.lower()

    def test_down_count_must_be_positive(self, migrate, monkeypatch, tmp_path):
        _wire(migrate, monkeypatch, tmp_path)
        assert migrate.main(["down", "0"]) == 2


class TestBaseline:
    def test_baseline_stamps_0001_to_0003_never_0004(self, migrate, monkeypatch,
                                                     tmp_path, capsys):
        fake = _wire(migrate, monkeypatch, tmp_path, mode="prod")
        assert migrate.main(["baseline"]) == 0
        assert set(fake.applied) == {"0001_alpha", "0002_beta", "0003_gamma"}
        out = capsys.readouterr().out
        assert "0004 stays PENDING" in out
        assert "Phase H" in out

    def test_baseline_refuses_on_drift(self, migrate, monkeypatch, tmp_path, capsys):
        fake = _wire(migrate, monkeypatch, tmp_path, mode="prod")
        fake.triggers.clear()  # انحراف: triggers مفقودة
        assert migrate.main(["baseline"]) == 1
        assert fake.applied == {}, "لا ختم عند وجود انحراف"
        err = capsys.readouterr().err
        assert "BASELINE REFUSED" in err and "drift" in err

    def test_baseline_refuses_on_fresh_install(self, migrate, monkeypatch,
                                               tmp_path, capsys):
        _wire(migrate, monkeypatch, tmp_path, mode="fresh")
        # قاعدة نظيفة: كل شيء مفقود → verify يفشل أولاً؛ نجهّز عالمًا نظيفًا
        # تمامًا (init_db + up ثم مسح السجلات) لمحاكاة "نظيف لكن بلا سجلات"
        fake = FakePsql(mode="fresh")
        fake._apply_version("0001")
        fake._apply_version("0002")
        fake._apply_version("0003")
        # [PHASE_9 / 0005] عالم مواكب حتى آخر كائن — وإلا رفض baseline بانحراف
        # قبل فحص "التثبيت النظيف" الذي يختبره هذا الاختبار حصراً.
        fake._apply_version("0004")
        fake._apply_version("0005")
        monkeypatch.setattr(migrate, "_run_psql", fake)
        assert migrate.main(["baseline"]) == 2
        err = capsys.readouterr().err
        assert "fresh install" in err


class TestVerify:
    def test_verify_clean_then_drift_after_world_damage(self, migrate, monkeypatch,
                                                        tmp_path, capsys):
        fake = _wire(migrate, monkeypatch, tmp_path)
        assert migrate.main(["up", "--confirm-drop-legacy", "--force"]) == 0
        assert migrate.main(["verify"]) == 0
        out = capsys.readouterr().out
        assert "checks passed" in out and "clean" in out
        fake.extensions.discard("pgcrypto")       # انحراف 1
        fake.indexes.discard("ix_orders_coupon_code")  # انحراف 2
        fake.columns["users"]["rogue_column"] = "text"  # انحراف 3 (عمود زائد)
        assert migrate.main(["verify"]) == 1
        out = capsys.readouterr().out
        assert "FAIL" in out and "pgcrypto" in out and "+rogue_column" in out

    def test_verify_json_output(self, migrate, monkeypatch, tmp_path, capsys):
        _wire(migrate, monkeypatch, tmp_path)
        assert migrate.main(["up", "--confirm-drop-legacy", "--force"]) == 0
        capsys.readouterr()  # استهلاك مخرجات up قبل وضع JSON
        assert migrate.main(["verify", "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["drift"] is False
        # النمط الموثق: عدد checks يزيد واحداً لكل ترحيل يضيف جدولاً
        # (26→27 الموثق لـ0011): [PLAN_TSA v2.0 / G-19] 27 → 28 بعد 0015
        # (جدول withdrawal_requests — 17 جدولاً؛ 0014 أعمدة فقط بلا جدول).
        assert len(payload["checks"]) == 28


class TestStatusAndJson:
    def test_status_table_and_json(self, migrate, monkeypatch, tmp_path, capsys):
        _wire(migrate, monkeypatch, tmp_path)
        assert migrate.main(["status"]) == 0
        out = capsys.readouterr().out
        assert "0001_alpha" in out and "pending" in out
        assert migrate.main(["--json", "status"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert [m["version"] for m in payload["migrations"]] == [
            "0001_alpha", "0002_beta", "0003_gamma", "0004_drop_legacy_tables",
            "0005_delta"]
        assert all(m["state"] == "pending" for m in payload["migrations"])

    def test_status_flags_checksum_mismatch(self, migrate, monkeypatch, tmp_path, capsys):
        _wire(migrate, monkeypatch, tmp_path)
        assert migrate.main(["up", "--confirm-drop-legacy", "--force"]) == 0
        (tmp_path / "migrations" / "0001_alpha.sql").write_text("SELECT tampered;")
        assert migrate.main(["status"]) == 0
        out = capsys.readouterr().out
        assert "MISMATCH" in out


class TestConfigAndSafety:
    def test_refuses_without_postgres_db(self, migrate, monkeypatch, tmp_path, capsys):
        for var in ("POSTGRES_CONTAINER", "POSTGRES_HOST", "POSTGRES_PORT",
                    "POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB"):
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setattr(migrate, "ENV_FILE", tmp_path / "nonexistent.env")
        assert migrate.main(["status"]) == 2
        assert "POSTGRES_DB" in capsys.readouterr().err

    def test_env_file_parser_quotes_and_equals(self, migrate, monkeypatch, tmp_path):
        env_file = tmp_path / ".env"
        env_file.write_text(
            "# comment\n"
            "POSTGRES_CONTAINER='my db container'\n"
            "POSTGRES_PASSWORD=\"p@ss=with=equals\"\n"
            "POSTGRES_DB=telegram_shop\n"
            "lowercase_ignored=nope\n"
            "MALFORMED-no-equals\n",
            encoding="utf-8")
        for var in ("POSTGRES_CONTAINER", "POSTGRES_PASSWORD", "POSTGRES_DB"):
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setattr(migrate, "ENV_FILE", env_file)
        cfg = migrate.get_config(refresh=True)
        assert cfg.container == "my db container"
        assert cfg.password == "p@ss=with=equals"
        assert cfg.db == "telegram_shop"

    def test_password_travels_via_env_never_argv(self, migrate, monkeypatch):
        monkeypatch.setenv("POSTGRES_CONTAINER", "dbx")
        monkeypatch.setenv("POSTGRES_USER", "postgres")
        monkeypatch.setenv("POSTGRES_PASSWORD", "SECRET_PW_123")
        monkeypatch.setenv("POSTGRES_DB", "db")
        captured: dict = {}

        class FakeProc:
            returncode = 0
            stdout = ""
            stderr = ""

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["env"] = kwargs.get("env")
            return FakeProc()

        monkeypatch.setattr(migrate.subprocess, "run", fake_run)
        rc, _, _ = migrate._run_psql("SELECT 1;")
        assert rc == 0
        assert "SECRET_PW_123" not in " ".join(captured["cmd"])
        assert "PGPASSWORD" not in " ".join(captured["cmd"])
        assert captured["env"]["PGPASSWORD"] == "SECRET_PW_123"

    def test_direct_mode_when_container_empty(self, migrate, monkeypatch):
        monkeypatch.setenv("POSTGRES_CONTAINER", "")
        monkeypatch.setenv("POSTGRES_HOST", "127.0.0.1")
        monkeypatch.setenv("POSTGRES_PORT", "55432")
        monkeypatch.setenv("POSTGRES_USER", "postgres")
        monkeypatch.setenv("POSTGRES_PASSWORD", "pw")
        monkeypatch.setenv("POSTGRES_DB", "db")
        captured: dict = {}

        class FakeProc:
            returncode = 0
            stdout = ""
            stderr = ""

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            return FakeProc()

        monkeypatch.setattr(migrate.subprocess, "run", fake_run)
        migrate._run_psql("SELECT 1;", tuples_only=True)
        cmd = captured["cmd"]
        assert cmd[0] == "psql" and "-h" in cmd and "127.0.0.1" in cmd
        assert "-A" in cmd and "-t" in cmd  # tuples-only flags
        assert "docker" not in cmd
