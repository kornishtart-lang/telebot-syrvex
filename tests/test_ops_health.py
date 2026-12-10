"""
tests/test_ops_health.py — [V4 Phase E / PLAN_V4 §Step E.3]
اختبارات قسم 🩺 صحة التشغيل | Ops Health + هوية النشر.

Contracts under test (STEP E.3 of the binding prompt):
  1. Content contract — planted state files → EVERY field present in the
     rendered ar AND en texts (assert key substrings); values render.
  2. Graceful degradation — missing state files → "لا يوجد / none" lines;
     the section NEVER raises (a digest that crashes on missing state is
     worse than no digest).
  3. Parity — every report.ops.* key exists in BOTH locales; the new
     admin.db.status.identity key exists in BOTH locales.
  4. /health JSON carries deployment_id + customer_label (defaults "main"/"").
  5. Settings validation — invalid DEPLOYMENT_ID fails fast at import
     (subprocess — conftest mocks config.settings in-process, so the real
     validator is exercised the same way the §0.4 import smoke does).
  6. Wiring — daily report header carries [id] + label; the Ops Health
     section is appended to the sent report; a section-build failure never
     drops the report; the panel status footer shows the identity.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

BOT_ROOT = Path(__file__).resolve().parent.parent
if str(BOT_ROOT) not in sys.path:
    sys.path.insert(0, str(BOT_ROOT))

from monitoring.db_metrics import reset_db_metrics  # noqa: E402
from scheduler.watchdog_jobs import reset_watchdog_memory  # noqa: E402
from services.db_admin_service import db_admin_service  # noqa: E402

REPO_ROOT = BOT_ROOT

# The 12 label keys of the section + title — the content contract enumerates
# exactly these; a regression that silently drops a field fails here (R-E3).
SECTION_LABEL_KEYS = (
    "report.ops.title",
    "report.ops.deployment",
    "report.ops.backup",
    "report.ops.drill",
    "report.ops.cloud",
    "report.ops.restore",
    "report.ops.db_size",
    "report.ops.pool",
    "report.ops.slow_queries",
    "report.ops.watchdog",
    "report.ops.migrations",
    "report.ops.uptime",
)


@pytest.fixture(autouse=True)
def _reset_counters():
    """Isolate the in-memory 24h counters between tests (they are module
    state by design — same isolation policy as test_watchdog.py)."""
    reset_db_metrics()
    reset_watchdog_memory()
    yield
    reset_db_metrics()
    reset_watchdog_memory()


def _write_state_files(tmp_path: Path, now: float) -> None:
    """Plant the four secret-free state files with a fresh, healthy fleet."""
    iso = lambda seconds_ago: datetime.fromtimestamp(  # noqa: E731
        now - seconds_ago, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    (tmp_path / "backup_state.json").write_text(json.dumps({
        "last_attempt": iso(5 * 3600), "last_success": iso(5 * 3600),
        "last_status": "ok", "last_error": "",
        "last_artifact": "db_backup_daily_20261101T020000.sql.gz.gpg",
        "last_size_bytes": 12345, "sha256": "ff", "triggered_by": "schedule",
        "targets": {"telegram": "ok", "cloud": "ok"},
        "tier_counts": {"daily": 2, "weekly": 1, "monthly": 3},
        "history": [],
    }, ensure_ascii=False), encoding="utf-8")

    (tmp_path / "drill_state.json").write_text(json.dumps({
        "last_run": iso(26 * 3600), "last_status": "ok", "last_error": "",
        "artifact": "db_backup_daily_20261101T020000.sql.gz.gpg",
        "drill_db": "drill_20261101", "source": "cloud",
        "tables_checked": 14, "tables_ok": 14,
        "audit_chain_ok": "true", "settings_ok": "true", "duration_seconds": 9,
    }, ensure_ascii=False), encoding="utf-8")

    (tmp_path / "cloud_state.json").write_text(json.dumps({
        "last_sync": iso(5.3 * 3600), "last_upload_status": "ok",
        "last_retention_status": "ok", "last_error": "",
        "tiers": {
            "daily": [{"name": "a", "size": 1, "modtime": "x"},
                      {"name": "b", "size": 1, "modtime": "x"}],
            "weekly": [{"name": "c", "size": 1, "modtime": "x"}],
            "monthly": [{"name": "d", "size": 1, "modtime": "x"},
                        {"name": "e", "size": 1, "modtime": "x"},
                        {"name": "f", "size": 1, "modtime": "x"}],
        },
    }, ensure_ascii=False), encoding="utf-8")

    (tmp_path / "restore_state.json").write_text(json.dumps({
        "phase": "done", "ts": iso(3.2 * 3600),
        "admin_id": 123, "artifact": "db_backup_daily_20261101T020000.sql.gz.gpg",
    }, ensure_ascii=False), encoding="utf-8")


def _point_state_env_at(tmp_path: Path, monkeypatch, missing: bool = False):
    """Point the env-overridable state paths at tmp_path (or at nothing)."""
    names = ("BACKUP_STATE_FILE", "DRILL_STATE_FILE",
             "CLOUD_STATE_FILE", "RESTORE_STATE_FILE")
    files = ("backup_state.json", "drill_state.json",
             "cloud_state.json", "restore_state.json")
    for var, name in zip(names, files):
        target = (tmp_path / "nonexistent") if missing else (tmp_path / name)
        monkeypatch.setenv(var, str(target))


def _patch_db_read_helpers(monkeypatch):
    """Plant the db_admin_service read helpers (the panel's data layer —
    on SQLite these PG-only catalogs degrade, so the happy path is planted
    exactly like tests/core/test_admin_database.py plants FULL_STATUS)."""
    monkeypatch.setattr(
        db_admin_service, "get_db_size_bytes",
        AsyncMock(return_value=123456789))
    monkeypatch.setattr(
        db_admin_service, "get_pool_snapshot",
        lambda: {"pool_size": 20, "checked_out": 3, "overflow": 2,
                 "checked_in": 17, "invalid": 0, "max_overflow": 30})
    monkeypatch.setattr(
        db_admin_service, "get_applied_total", AsyncMock(return_value=3))
    monkeypatch.setattr(
        db_admin_service, "get_migration_rows",
        AsyncMock(return_value=[{"version": "0003_types_and_indexes",
                                  "applied_at": "2026-10-30 09:00 UTC",
                                  "duration_ms": 250}]))
    monkeypatch.setattr(
        db_admin_service, "get_pg_version_and_uptime",
        AsyncMock(return_value={"version": "PostgreSQL 15.19",
                                "started": "2026-10-01 08:00 UTC",
                                "uptime": "30d 5h"}))


def _plant_counters():
    from monitoring.db_metrics import handle_slow_query
    from scheduler.watchdog_jobs import record_watchdog_alert_event
    handle_slow_query("SELECT something", 600.0)   # slow query #1
    handle_slow_query("SELECT something", 700.0)   # slow query #2
    record_watchdog_alert_event()                 # watchdog alert #1


# ══════════════════════════════════════════════════════════════════════════
# 1 + 2 — content contract (planted) + graceful degradation (missing)
# ══════════════════════════════════════════════════════════════════════════

class TestOpsHealthContentContract:
    async def test_every_field_present_ar_and_en_planted(self, tmp_path,
                                                         monkeypatch):
        """Content contract: planted state → every label key's AR text AND
        EN text appears in the rendered section (bilingual line style)."""
        from services.ops_health_service import build_ops_health_section
        from utils.translations import get_text

        now = time.time()
        _write_state_files(tmp_path, now)
        _point_state_env_at(tmp_path, monkeypatch)
        _patch_db_read_helpers(monkeypatch)
        _plant_counters()
        monkeypatch.setattr(
            "services.ops_health_service.DEPLOYMENT_ID", "customer-07")
        monkeypatch.setattr(
            "services.ops_health_service.CUSTOMER_LABEL", "متجر الشام")

        section = await build_ops_health_section(now=now)
        for key in SECTION_LABEL_KEYS:
            ar = get_text(key, "ar")
            en = get_text(key, "en")
            assert ar in section, f"missing AR label for {key}"
            assert en in section, f"missing EN label for {key}"

    async def test_planted_values_render(self, tmp_path, monkeypatch):
        """The values the operator reads the digest FOR: ages, statuses,
        the targets matrix, drill source, per-tier cloud counts, restore
        phase, human DB size, pool gauges, both 24h counters, migration
        pending + latest, both uptimes — and the deployment identity."""
        from services.ops_health_service import build_ops_health_section

        now = time.time()
        _write_state_files(tmp_path, now)
        _point_state_env_at(tmp_path, monkeypatch)
        _patch_db_read_helpers(monkeypatch)
        _plant_counters()
        monkeypatch.setattr(
            "services.ops_health_service.DEPLOYMENT_ID", "customer-07")
        monkeypatch.setattr(
            "services.ops_health_service.CUSTOMER_LABEL", "متجر الشام")

        section = await build_ops_health_section(now=now)
        # identity row + freshness indicators
        assert "[customer-07]" in section and "متجر الشام" in section
        assert "🟢" in section                      # fresh backup + drill
        assert "5.0h" in section                    # backup age
        assert "ok" in section                      # backup last_status
        assert "tg:ok" in section and "cloud:ok" in section   # targets matrix
        # drill: result + age + source (cloud per Phase C)
        assert "26.0h" in section and "source:cloud" in section
        # cloud sync: last object age + count per tier
        assert "5.3h" in section
        assert "daily:2" in section and "weekly:1" in section \
            and "monthly:3" in section
        # last restore: phase + age (informational)
        assert "done" in section and "3.2h" in section
        # DB size (human) + pool gauges
        assert "117.7 MB" in section                # humanize_bytes(123456789)
        assert "3/20 (+2)" in section
        # the two 24h counters
        assert "Slow queries (24h): 2" in section
        assert "Watchdog alerts (24h): 1" in section
        # pending migrations + latest applied version
        assert "0003_types_and_indexes" in section
        # uptimes (process + DB)
        assert "30d 5h" in section

    async def test_missing_state_files_render_none_lines(self, tmp_path,
                                                         monkeypatch):
        """Graceful degradation: NO state files → each state line shows the
        bilingual none token; the section still renders every label and
        NEVER raises (a digest that crashes on missing state is worse than
        no digest)."""
        from services.ops_health_service import build_ops_health_section
        from utils.translations import get_text

        _point_state_env_at(tmp_path, monkeypatch, missing=True)
        _patch_db_read_helpers(monkeypatch)
        monkeypatch.setattr(
            "services.ops_health_service.DEPLOYMENT_ID", "main")
        monkeypatch.setattr(
            "services.ops_health_service.CUSTOMER_LABEL", "")

        section = await build_ops_health_section()  # must not raise
        none_token = f"{get_text('report.ops.none', 'ar')} | {get_text('report.ops.none', 'en')}"
        assert none_token in section
        # the four state-file rows (backup, drill, cloud, restore) all none
        assert section.count(none_token) >= 4
        # every label still present — the section never loses a field
        for key in SECTION_LABEL_KEYS:
            assert get_text(key, "ar") in section, f"missing AR label for {key}"

    async def test_no_state_file_corrupt_json_renders_none(self, tmp_path,
                                                           monkeypatch):
        """A corrupt (unparsable) state file is the same as missing for the
        digest — never a traceback."""
        from services.ops_health_service import build_ops_health_section
        from utils.translations import get_text

        for var, name in (("BACKUP_STATE_FILE", "backup_state.json"),
                          ("DRILL_STATE_FILE", "drill_state.json"),
                          ("CLOUD_STATE_FILE", "cloud_state.json"),
                          ("RESTORE_STATE_FILE", "restore_state.json")):
            p = tmp_path / name
            p.write_text("{not valid json!!", encoding="utf-8")
            monkeypatch.setenv(var, str(p))

        section = await build_ops_health_section()
        none_token = f"{get_text('report.ops.none', 'ar')} | {get_text('report.ops.none', 'en')}"
        assert section.count(none_token) >= 4

    async def test_sqlite_dev_renders_unavailable_not_none(self, tmp_path,
                                                           monkeypatch):
        """On SQLite dev the PG-only catalogs degrade — the DB rows show the
        unavailable token (not the missing-state none token): the state
        files exist, the DB reads are the unavailable part."""
        from services.ops_health_service import build_ops_health_section
        from utils.translations import get_text

        now = time.time()
        _write_state_files(tmp_path, now)
        _point_state_env_at(tmp_path, monkeypatch)
        # NOTE: db read helpers NOT planted — the real ones run against the
        # SQLite test DB (get_db_size_bytes → None, pool NullPool → 0/0,
        # schema_migrations absent → None). This is the dev/test reality.

        section = await build_ops_health_section(now=now)
        unavailable = (
            f"{get_text('report.ops.unavailable', 'ar')} | "
            f"{get_text('report.ops.unavailable', 'en')}")
        assert unavailable in section
        assert "117.7 MB" not in section             # no invented numbers
        # the state rows are still there (they exist on disk)
        assert "🟢" in section and "tg:ok" in section

    async def test_stale_and_failed_inputs_show_red(self, tmp_path,
                                                    monkeypatch):
        """Thresholds are the panel's exact semantics (same 25 h / 32 h /
        8 d — parity already locked between db_admin_service and the
        watchdog): 26 h backup → 🟡, 33 h → 🔴, 20 h → 🟢; a failed drill
        is never green; no last_success on record → 🔴."""
        from services.ops_health_service import build_ops_health_section

        now = time.time()
        iso = lambda s: datetime.fromtimestamp(  # noqa: E731
            now - s, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        def plant(backup_age_h, drill_status):
            (tmp_path / "backup_state.json").write_text(json.dumps({
                "last_success": iso(backup_age_h * 3600),
                "last_status": "ok", "targets": {"telegram": "ok", "cloud": "ok"},
            }, ensure_ascii=False), encoding="utf-8")
            (tmp_path / "drill_state.json").write_text(json.dumps({
                "last_run": iso(26 * 3600), "last_status": drill_status,
                "source": "cloud",
            }, ensure_ascii=False), encoding="utf-8")
            monkeypatch.setenv("BACKUP_STATE_FILE", str(tmp_path / "backup_state.json"))
            monkeypatch.setenv("DRILL_STATE_FILE", str(tmp_path / "drill_state.json"))

        for age_hours, expected in ((20.0, "🟢"), (26.0, "🟡"), (33.0, "🔴")):
            plant(age_hours, "ok")
            section = await build_ops_health_section(now=now)
            backup_line = next(ln for ln in section.splitlines()
                               if "Last backup" in ln)
            assert expected in backup_line, (
                f"backup age {age_hours}h must render {expected}: {backup_line}")

        # a failed drill is never green even when fresh
        plant(20.0, "failed")
        section = await build_ops_health_section(now=now)
        drill_line = next(ln for ln in section.splitlines()
                          if "Last restore drill" in ln)
        assert "🔴" in drill_line and "🟢" not in drill_line

        # no last_success on record → red (unknown backup age is never green)
        (tmp_path / "backup_state.json").write_text(json.dumps({
            "last_success": "", "last_status": "failed",
            "targets": {},
        }, ensure_ascii=False), encoding="utf-8")
        section = await build_ops_health_section(now=now)
        backup_line = next(ln for ln in section.splitlines()
                           if "Last backup" in ln)
        assert "🔴" in backup_line


# ══════════════════════════════════════════════════════════════════════════
# 3 — i18n parity (report.ops.* + the new admin.db identity key)
# ══════════════════════════════════════════════════════════════════════════

class TestOpsHealthI18nParity:
    @staticmethod
    def _load(lang):
        with open(REPO_ROOT / "utils" / "locales" / f"{lang}.json",
                  encoding="utf-8") as fh:
            return json.load(fh)

    def test_every_report_ops_key_in_both_locales(self):
        ar = self._load("ar")
        en = self._load("en")
        ar_keys = {k for k in ar if k.startswith("report.ops.")}
        en_keys = {k for k in en if k.startswith("report.ops.")}
        assert ar_keys and ar_keys == en_keys, (
            f"report.ops.* parity broken: only-ar={ar_keys - en_keys} "
            f"only-en={en_keys - ar_keys}")
        for k in ar_keys:  # flat + string values (house structure)
            assert isinstance(ar[k], str) and isinstance(en[k], str)

    def test_admin_db_identity_key_in_both_locales(self):
        """The new admin.db.* identity key (Phase E) resolves in both
        locales — also covered by the admin.db.* sweep in
        tests/core/test_admin_database.py, asserted here explicitly per
        the Phase E contract."""
        ar = self._load("ar")
        en = self._load("en")
        assert "admin.db.status.identity" in ar
        assert "admin.db.status.identity" in en
        assert "{deployment_id}" in ar["admin.db.status.identity"]
        assert "{deployment_id}" in en["admin.db.status.identity"]

    def test_rendered_section_has_no_unresolved_markers(self, tmp_path,
                                                        monkeypatch):
        """Every get_text call the renderer makes resolves (no '[[key]]')."""
        from services.ops_health_service import build_ops_health_section

        _point_state_env_at(tmp_path, monkeypatch, missing=True)
        section = asyncio.run(build_ops_health_section())
        assert "[[" not in section, (
            f"unresolved i18n key: {[ln for ln in section.splitlines() if '[[' in ln]}")


# ══════════════════════════════════════════════════════════════════════════
# 4 — /health JSON identity
# ══════════════════════════════════════════════════════════════════════════

class TestHealthIdentity:
    @staticmethod
    async def _get_health_payload(monkeypatch=None, deployment_id=None,
                                  customer_label=None):
        from monitoring.health import _handle_health
        if monkeypatch is not None:
            monkeypatch.delenv("DEPLOYMENT_ID", raising=False)
            monkeypatch.delenv("CUSTOMER_LABEL", raising=False)
        payload = await _handle_health(SimpleNamespace())
        import json as _json
        from aiohttp.web import Response
        assert isinstance(payload, Response)
        return _json.loads(payload.text)

    async def test_health_json_carries_identity_defaults(self, monkeypatch):
        """/health JSON gains deployment_id + customer_label — defaults
        'main' / '' when the host never set them (the common case)."""
        payload = await self._get_health_payload(monkeypatch)
        assert payload["status"] == "ok"
        assert payload["deployment_id"] == "main"
        assert payload["customer_label"] == ""
        assert "uptime_seconds" in payload  # the pre-existing field survives

    async def test_health_json_reflects_env_lazily(self, monkeypatch):
        """Lazily read at request time (mirrors HEALTH_API_KEY) — env
        updates reach a running endpoint without restart."""
        monkeypatch.setenv("DEPLOYMENT_ID", "customer-07")
        monkeypatch.setenv("CUSTOMER_LABEL", "متجر الشام")
        payload = await self._get_health_payload()
        assert payload["deployment_id"] == "customer-07"
        assert payload["customer_label"] == "متجر الشام"


# ══════════════════════════════════════════════════════════════════════════
# 5 — settings validation (fail-fast on invalid DEPLOYMENT_ID)
# ══════════════════════════════════════════════════════════════════════════

class TestSettingsIdentityValidation:
    """The real config.settings validator runs in a subprocess with dummy
    secrets (the §0.4 import-smoke pattern) — conftest mocks the module
    in-process, so this is the only honest way to test the validation."""

    ENV = {
        "BOT_TOKEN": "1:test",
        "ADMIN_IDS": "1",
        "DATABASE_URL": "sqlite+aiosqlite:///./test_store.db",
        "ENCRYPTION_KEYS": "A" * 43 + "=",
        "APP_ENV": "development",
        "PYTHONPATH": str(REPO_ROOT),
    }

    def _import_settings(self, deployment_id=None, customer_label=None):
        env = dict(self.ENV)
        script = "import config.settings as s; print(s.DEPLOYMENT_ID); print(repr(s.CUSTOMER_LABEL))"
        if deployment_id is not None:
            env["DEPLOYMENT_ID"] = deployment_id
        if customer_label is not None:
            env["CUSTOMER_LABEL"] = customer_label
        return subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True, text=True, env=env, timeout=60,
            cwd=str(REPO_ROOT))

    def test_default_is_main_and_empty(self):
        proc = self._import_settings()
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.splitlines()[0] == "main"
        assert proc.stdout.splitlines()[1] == "''"

    @pytest.mark.parametrize("bad", [
        "Bad_ID",        # uppercase
        "with space",
        "customer_07",   # underscore not in charset
        "شام",           # non-ASCII
        "a" * 33,        # too long
        "",
    ])
    def test_invalid_deployment_id_fails_fast(self, bad):
        proc = self._import_settings(deployment_id=bad)
        assert proc.returncode != 0, f"DEPLOYMENT_ID={bad!r} must fail fast"
        assert "DEPLOYMENT_ID" in (proc.stdout + proc.stderr)

    @pytest.mark.parametrize("good", [
        "main",
        "customer-07",
        "a" * 32,       # boundary: exactly 32
        "0",
        "a-b-c-9",
    ])
    def test_valid_deployment_id_imports(self, good):
        proc = self._import_settings(deployment_id=good)
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.splitlines()[0] == good

    def test_customer_label_truncated_to_64(self):
        """A > 64-char label is truncated, never a crash (display-only)."""
        long_label = "ل" * 80
        proc = self._import_settings(customer_label=long_label)
        assert proc.returncode == 0, proc.stderr
        rendered = proc.stdout.splitlines()[1]
        assert rendered == "'" + "ل" * 64 + "'"


# ══════════════════════════════════════════════════════════════════════════
# 6 — wiring: daily report header + appended section + panel footer
# ══════════════════════════════════════════════════════════════════════════

class TestDailyReportWiring:
    def test_report_header_carries_identity(self, monkeypatch):
        """The header line: [DEPLOYMENT_ID] + label when set — always the
        id (default 'main' included), the label only when set."""
        from services import daily_report_service as drs
        monkeypatch.setattr(drs, "DEPLOYMENT_ID", "customer-07")
        monkeypatch.setattr(drs, "CUSTOMER_LABEL", "متجر الشام")
        text = drs._build_report_text({
            "new_users": 1, "total_orders": 1, "completed_orders": 1,
            "failed_orders": 0, "revenue": 1.0, "deposits_count": 1,
            "deposits_amount": 2.0, "net_balance_change": 1.0,
            "new_referrals_count": 0, "referral_commissions_amount": 0.0,
            "timestamp": datetime.now(timezone.utc),
        })
        assert "🏷️ [customer-07] — متجر الشام" in text
        assert text.index("🏷️") < text.index("📅")  # header, above the date

    def test_report_header_default_identity_without_label(self, monkeypatch):
        from services import daily_report_service as drs
        monkeypatch.setattr(drs, "DEPLOYMENT_ID", "main")
        monkeypatch.setattr(drs, "CUSTOMER_LABEL", "")
        text = drs._build_report_text({
            "new_users": 1, "total_orders": 1, "completed_orders": 1,
            "failed_orders": 0, "revenue": 1.0, "deposits_count": 1,
            "deposits_amount": 2.0, "net_balance_change": 1.0,
            "new_referrals_count": 0, "referral_commissions_amount": 0.0,
            "timestamp": datetime.now(timezone.utc),
        })
        assert "🏷️ [main]" in text
        assert " — " not in text.split("🏷️")[1].split("\n")[0]  # no label part

    async def test_section_appended_to_sent_report(self, tmp_path,
                                                   monkeypatch):
        """send_daily_report appends the Ops Health section to the report
        text it sends (the operator reads ONE digest)."""
        from services import daily_report_service as drs

        full_stats = {
            "new_users": 15, "total_orders": 42, "completed_orders": 38,
            "failed_orders": 4, "revenue": 127.50, "deposits_count": 10,
            "deposits_amount": 200.00, "net_balance_change": 72.50,
            "new_referrals_count": 6, "referral_commissions_amount": 5.25,
            "timestamp": datetime.now(timezone.utc),
        }
        _point_state_env_at(tmp_path, monkeypatch)
        _patch_db_read_helpers(monkeypatch)

        bot = AsyncMock()
        with patch.object(drs, "ADMIN_REPORT_CHANNEL_ID", 123456), \
             patch.object(drs.AnalyticsService, "get_daily_control_report",
                          AsyncMock(return_value=full_stats)):
            await drs.send_daily_report(bot)

        bot.send_message.assert_called_once()
        sent = bot.send_message.call_args.kwargs["text"]
        assert "127.50" in sent               # business stats still there
        assert "🩺" in sent                   # the ops section appended
        assert "Ops Health" in sent
        assert "Last backup" in sent

    async def test_section_failure_never_drops_report(self, tmp_path,
                                                      monkeypatch):
        """A section-build crash must not take the daily report down — the
        report goes out without the section (strictly better than nothing)."""
        from services import daily_report_service as drs

        full_stats = {
            "new_users": 15, "total_orders": 42, "completed_orders": 38,
            "failed_orders": 4, "revenue": 127.50, "deposits_count": 10,
            "deposits_amount": 200.00, "net_balance_change": 72.50,
            "new_referrals_count": 6, "referral_commissions_amount": 5.25,
            "timestamp": datetime.now(timezone.utc),
        }
        bot = AsyncMock()

        async def _explode():
            raise RuntimeError("planted section failure")

        with patch.object(drs, "ADMIN_REPORT_CHANNEL_ID", 123456), \
             patch.object(drs.AnalyticsService, "get_daily_control_report",
                          AsyncMock(return_value=full_stats)), \
             patch("services.ops_health_service.build_ops_health_section",
                   _explode):
            await drs.send_daily_report(bot)  # must not raise

        bot.send_message.assert_called_once()
        sent = bot.send_message.call_args.kwargs["text"]
        assert "127.50" in sent
        assert "🩺" not in sent               # sent without the section


class TestPanelFooterIdentity:
    """The admin DB-status footer carries the identity (E.1 surface 4)."""

    STATUS_VIEW = {
        "pg": {"version": "PostgreSQL 15.19", "started": "2026-10-01 08:00 UTC",
               "uptime": "30d 5h"},
        "db_size_bytes": 123456789,
        "top_tables": [],
        "connections": {"used": 7, "max": 100},
        "pool": {"pool_size": 20, "checked_out": 3, "overflow": 0},
        "ready_latency_ms": 12.3,
        "migrations": {"applied": [{"version": "0003", "applied_at": "t",
                                    "duration_ms": 5}], "pending": 1},
        "drift": {"live": 15, "expected": 14, "ok": True},
    }

    def test_footer_shows_identity_ar_and_en(self, monkeypatch):
        from modules.admin.handlers import admin_database as mod
        monkeypatch.setattr(mod, "DEPLOYMENT_ID", "customer-07")
        monkeypatch.setattr(mod, "CUSTOMER_LABEL", "متجر الشام")
        for lang in ("ar", "en"):
            text = mod._render_status(dict(self.STATUS_VIEW), lang)
            assert "[customer-07]" in text
            assert "متجر الشام" in text
            assert "[[" not in text   # no unresolved markers
            # the footer sits at the very end of the status text
            assert text.rstrip().endswith("متجر الشام")

    def test_footer_without_label_renders_bare_id(self, monkeypatch):
        from modules.admin.handlers import admin_database as mod
        monkeypatch.setattr(mod, "DEPLOYMENT_ID", "main")
        monkeypatch.setattr(mod, "CUSTOMER_LABEL", "")
        for lang in ("ar", "en"):
            text = mod._render_status(dict(self.STATUS_VIEW), lang)
            assert "[main]" in text
            assert "[[" not in text
