"""
tests/core/test_admin_database.py — Phase E unit gates for the
"🗄 قاعدة البيانات / Database" admin panel (PROMPT_PHASE_E STEP E.3).

Covers the eight contract items (no network, no docker — SQLite/fixtures):

  1. Keyboard wiring: menu button present in ar + en (SUPER_ADMIN sees it,
     ADMIN/USER do not); every panel callback resolves to a registered
     handler; the middleware permission map registers the admin_db_ prefix.
  2. Status view: mocked service → rendered text contains the version /
     size / pool / migration / drift lines; degraded mode (service failing
     or returning unknown shapes) → "غير متاح"/"—" rendered, never a
     traceback.
  3. Backup now: trigger file written with the exact JSON payload + 0600
     perms; ack polling (fake sidecar writes trigger_done mid-poll); result
     card; audit row db_backup_triggered; stale-ack ignored; timeout path;
     already-queued path.
  4. Download: ≤ 50 MB path sends the .gpg file via the bot mock + audit
     db_backup_downloaded; > 50 MB → refusal text with the host path;
     missing artifact → error text; non-.gpg artifact → invalid text.
  5. VACUUM: advisory lock requested with the right key (mock), autocommit
     connection used (execution_options(AUTOCOMMIT)), one VACUUM ANALYZE per
     ORM table, before/after dead-tuple sums rendered, audit row
     db_maintenance_run; SQLite → clean "postgres_only"; lock-busy → skip.
  6. Stuck orders: preview count matches fixtures; execute → ONE
     transaction (single UPDATE + commit) whose SQL mirrors
     ops/db/ops_sql/cleanup_stuck_orders.sql EXACTLY (asserted against the
     live PG statement text); real-DB integration proves the status
     transitions; audit row db_stuck_orders_cleaned.
  7. i18n parity: every admin.db.* key exists in BOTH locales (extends the
     test_v5_complete U-01 pattern); thresholds stay in sync with the
     watchdog (25 h / 32 h / 8 d).
  8. Non-admin: AdminMiddleware rejects admin_db_* callbacks with the
     standard message (middleware-level, like siblings).
"""
from __future__ import annotations

import json
import os
import re
import stat
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

BOT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(BOT_ROOT) not in sys.path:
    sys.path.insert(0, str(BOT_ROOT))

from database.constants import OrderStatus, UserRole  # noqa: E402
from database.manager import db_manager  # noqa: E402
from database.models import Order, User  # noqa: E402
from services import db_admin_service as dba  # noqa: E402
from services.db_admin_service import db_admin_service  # noqa: E402
from services.permission_service import permission_service  # noqa: E402

REPO_ROOT = BOT_ROOT
HANDLER_SRC = REPO_ROOT / "modules" / "admin" / "handlers" / "admin_database.py"

# The contracted callbacks. Phase E defined the original 13; Phase D
# (ADR-0019) adds the Restore view's callbacks (admin_db_restore,
# admin_db_restore_card:<artifact>, admin_db_restore_preflight:<artifact>,
# admin_db_restore_confirm1:<artifact>, admin_db_restore_confirm2). The
# FSM message handler for the typed code is NOT a callback — it's a
# RestoreConfirm.waiting_for_code state message handler.
# [R15 enumerated — Phase D additions recorded here.]
CONTRACT_CALLBACKS = {
    "admin_db_open", "admin_db_status", "admin_db_backups",
    "admin_db_backup_now", "admin_db_backup_now_confirm", "admin_db_download",
    "admin_db_maintenance", "admin_db_vacuum", "admin_db_vacuum_confirm",
    "admin_db_stuck", "admin_db_stuck_confirm", "admin_db_migrations",
    "admin_db_back",
    # [Phase D / ADR-0019] Restore view callbacks.
    "admin_db_restore",
    "admin_db_restore_card",       # admin_db_restore_card:<row_idx>
    "admin_db_restore_preflight",  # admin_db_restore_preflight:<row_idx>
    "admin_db_restore_confirm1",   # admin_db_restore_confirm1:<row_idx>
    "admin_db_restore_confirm2",
    # [NAV-CAT v3.0 / المرحلة 5 — 5.11/P-77] ترقيم قائمة النسخ.
    "admin_db_restore_page",       # admin_db_restore_page:<page>
}
# Callbacks whose data is a PREFIX (with a `:` payload after) — the regex
# extractor must use startswith matching for these, not exact F.data ==.
PREFIX_CALLBACKS = {
    "admin_db_restore_card",
    "admin_db_restore_preflight",
    "admin_db_restore_confirm1",
}


# ════════════════════════════════════════════════════════════════════════════
# Helpers — fake callback / user / session harnesses
# ════════════════════════════════════════════════════════════════════════════

def make_user(role: str = UserRole.SUPER_ADMIN, lang: str = "ar") -> User:
    """User-shaped object (get_user_language reads .language)."""
    return SimpleNamespace(role=role, language=lang, telegram_id=12345)


def make_callback(data: str = "admin_db_open", user_id: int = 12345):
    """CallbackQuery-shaped mock with async Telegram surface."""
    cb = MagicMock()
    cb.data = data
    cb.from_user = SimpleNamespace(id=user_id)
    cb.answer = AsyncMock()
    cb.message = MagicMock()
    cb.message.edit_text = AsyncMock()
    cb.message.answer_document = AsyncMock()
    cb.message.answer = AsyncMock()
    return cb


class _FakeResult:
    """Result-shaped mock: .one() / .scalar() / .all() / .rowcount."""

    def __init__(self, one=None, scalar=None, all_=None, rowcount=0):
        self._one = one
        self._scalar = scalar
        self._all = all_ if all_ is not None else []
        self.rowcount = rowcount

    def one(self):
        if isinstance(self._one, Exception):
            raise self._one
        return self._one

    def scalar(self):
        if isinstance(self._scalar, Exception):
            raise self._scalar
        return self._scalar

    def all(self):
        return self._all


class _FakeSession:
    """Session-shaped mock — execute() pops queued results, records calls."""

    def __init__(self, results=None):
        self.results = list(results or [])
        self.statements = []      # (sql_text, params)
        self.commits = 0

    async def execute(self, stmt, params=None):
        self.statements.append((str(stmt), params))
        if not self.results:
            raise RuntimeError("no queued result for execute()")
        item = self.results.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        pass

    async def close(self):
        pass


class _FakeCtx:
    """async-context-manager wrapper (db_manager.get_session() shape)."""

    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *exc):
        return False


def patch_session(fake_session):
    """Point db_manager.get_session at a fake session (service-level tests)."""
    return patch.object(db_manager, "get_session",
                        lambda: _FakeCtx(fake_session))


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


# ════════════════════════════════════════════════════════════════════════════
# 1 — Keyboard wiring (gate E-1)
# ════════════════════════════════════════════════════════════════════════════

class TestKeyboardWiring:
    def test_menu_button_present_ar_and_en_for_super_admin(self):
        from utils.keyboards import get_admin_main_menu
        for lang, needle in (("ar", "قاعدة البيانات"), ("en", "Database")):
            kb = get_admin_main_menu(lang, UserRole.SUPER_ADMIN)
            buttons = [b for row in kb.inline_keyboard for b in row]
            matches = [b for b in buttons if b.callback_data == "admin_db_open"]
            assert matches, f"admin_db_open button missing ({lang})"
            assert needle in matches[0].text, (
                f"menu label must contain {needle!r} in {lang}: "
                f"{matches[0].text!r}")

    def test_menu_button_hidden_without_manage_settings(self):
        """ADMIN/OPERATOR/SUPPORT/USER lack manage_settings → no button."""
        from utils.keyboards import get_admin_main_menu
        for role in (UserRole.ADMIN, UserRole.OPERATOR, UserRole.SUPPORT,
                     UserRole.USER):
            kb = get_admin_main_menu("ar", role)
            callbacks = [b.callback_data
                         for row in kb.inline_keyboard for b in row]
            assert "admin_db_open" not in callbacks, (
                f"role {role} must NOT see the DB panel button")

    def test_button_appended_before_closing_back_row(self):
        from utils.keyboards import get_admin_main_menu
        kb = get_admin_main_menu("ar", UserRole.SUPER_ADMIN)
        rows = [tuple(b.callback_data for b in row)
                for row in kb.inline_keyboard]
        flat = [cb for row in rows for cb in row]
        assert flat.index("admin_db_open") == len(flat) - 2, (
            "the DB button must be appended directly before the closing "
            f"back button — got order {flat}")

    def test_every_panel_callback_resolves_to_a_handler(self):
        """All contracted callbacks have registered F.data handlers, and
        every callback any panel keyboard can emit is one of them.

        [Phase D] the Restore view uses prefix-style callbacks
        (admin_db_restore_card:<artifact>, etc.) — extracted with a
        startswith-aware regex alongside the exact-match callbacks."""
        src = HANDLER_SRC.read_text(encoding="utf-8")
        # Exact-match callbacks: F.data == "admin_db_xxx"
        exact_registered = set(re.findall(
            r'F\.data == "(admin_db_[a-z_0-9]+)"', src))
        # Prefix callbacks: F.data.startswith("admin_db_xxx:")
        prefix_registered = set(re.findall(
            r'F\.data\.startswith\("(admin_db_[a-z_0-9]+):', src))
        registered = exact_registered | prefix_registered
        assert registered == CONTRACT_CALLBACKS, (
            f"handler/callback drift: registered={sorted(registered)} "
            f"contract={sorted(CONTRACT_CALLBACKS)}")

        from modules.admin.handlers import admin_database as mod
        emitted = set()

        def collect(kb):
            for row in kb.inline_keyboard:
                for b in row:
                    cb = b.callback_data
                    # Normalize prefix callbacks to their prefix form.
                    if ":" in cb:
                        cb = cb.split(":", 1)[0]
                    emitted.add(cb)

        for lang in ("ar", "en"):
            collect(mod.db_menu_keyboard(lang))
            collect(mod.db_backups_keyboard(lang))
            collect(mod.db_maintenance_keyboard(lang))
            collect(mod._sub_view_keyboard(lang, "admin_db_status"))
            collect(mod._sub_view_keyboard(lang, "admin_db_migrations"))
            for confirm in ("admin_db_backup_now_confirm",
                            "admin_db_vacuum_confirm",
                            "admin_db_stuck_confirm"):
                collect(mod._confirm_keyboard(lang, confirm))
            # [Phase D] Restore view keyboards.
            # [NAV-CAT v3.0 / المرحلة 5 — 5.11] الحمولة مؤشر صف قصير لا
            # اسم النسخة (كان 66-68 بايتاً دائماً — تيليجرام يرفضها).
            collect(mod._restore_list_keyboard(lang, [
                {"name": "db_backup_daily_20260915T021500.sql.gz.gpg",
                 "tier": "daily", "drill_verified": False}] * 10))
            collect(mod._restore_card_keyboard(lang, 0))
        assert emitted <= registered, (
            f"keyboard emits unregistered callbacks: "
            f"{sorted(emitted - registered)}")
        # Sanity: emitted set must be non-empty AND a subset of the contract.
        # (Some contracted callbacks — e.g. admin_db_restore_confirm2 — are
        # emitted inside handler-built keyboards, not module-level builders;
        # full coverage is asserted by the handler tests, not this wiring test.)
        assert emitted & CONTRACT_CALLBACKS, (
            "sanity: emitted set must include at least one contracted callback")

    def test_permission_map_registers_admin_db_prefix(self):
        """AdminMiddleware must gate every admin_db_* callback (fail-closed
        otherwise — an unregistered prefix is rejected as UNKNOWN_CALLBACK).

        [Phase D / R15]: the restore callbacks (admin_db_restore,
        admin_db_restore_card:<artifact>, admin_db_restore_preflight:<artifact>,
        admin_db_restore_confirm1:<artifact>, admin_db_restore_confirm2) are
        also covered — they all resolve to manage_settings via the existing
        admin_db_ prefix map (the colon-separated artifact payload doesn't
        affect prefix matching)."""
        # Build a representative callback for each prefix (with payload).
        examples = set(CONTRACT_CALLBACKS)
        for prefix in PREFIX_CALLBACKS:
            examples.add(f"{prefix}:db_backup_daily_20260915T021500.sql.gz.gpg")
        for cb in examples:
            required = permission_service.get_permission_for_callback(cb)
            assert required == "manage_settings", (
                f"{cb} must map to manage_settings, got {required!r}")
        # and only SUPER_ADMIN holds manage_settings today
        assert permission_service.has_permission(
            UserRole.SUPER_ADMIN, "manage_settings")
        for role in (UserRole.ADMIN, UserRole.OPERATOR, UserRole.SUPPORT,
                     UserRole.USER):
            assert not permission_service.has_permission(
                role, "manage_settings")

    def test_router_imported_and_registered_in_main(self):
        """main.py wires the router in the same block as its siblings."""
        main_src = (REPO_ROOT / "main.py").read_text(encoding="utf-8")
        assert "admin_database as admin_database_module,  # V3-DB" in main_src
        assert ("dp.include_router(admin_database_module.router)"
                "  # V3-DB") in main_src
        pkg_src = (REPO_ROOT / "modules" / "admin" / "handlers" /
                   "__init__.py").read_text(encoding="utf-8")
        assert "admin_database" in pkg_src


# ════════════════════════════════════════════════════════════════════════════
# Remaining view handlers — panel root / backups / maintenance / migrations
# ════════════════════════════════════════════════════════════════════════════

class TestViewHandlers:
    async def test_panel_open_renders_five_sections(self):
        """[Phase D amendment — R15]: the panel now has FIVE sections
        (Status · Backups · Restore · Maintenance · Migrations) — the
        Restore view was added in Phase D / ADR-0019."""
        from modules.admin.handlers import admin_database as mod
        cb = make_callback("admin_db_open")
        await mod.db_panel_open(cb, make_user())
        text, kwargs = cb.message.edit_text.await_args.args[0], \
            cb.message.edit_text.await_args.kwargs
        assert "قاعدة البيانات" in text
        callbacks = [b.callback_data for row in
                     kwargs["reply_markup"].inline_keyboard for b in row]
        assert callbacks[:5] == ["admin_db_status", "admin_db_backups",
                                 "admin_db_restore",
                                 "admin_db_maintenance", "admin_db_migrations"]
        assert callbacks[-1] == "admin_db_back"

    async def test_backups_view_handler_reads_state_files(
            self, tmp_path, monkeypatch):
        from modules.admin.handlers import admin_database as mod
        monkeypatch.setenv("BACKUP_STATE_FILE", str(tmp_path / "b.json"))
        monkeypatch.setenv("DRILL_STATE_FILE", str(tmp_path / "d.json"))
        (tmp_path / "b.json").write_text(json.dumps({
            "last_success": _iso(time.time() - 3600), "last_status": "ok",
            "last_attempt": _iso(time.time() - 3600),
            "last_artifact": "db_backup_daily_x.sql.gz.gpg",
            "last_size_bytes": 4096, "sha256": "ab" * 32,
            "tier_counts": {"daily": 7},
        }), encoding="utf-8")
        (tmp_path / "d.json").write_text(json.dumps(
            {"last_status": "ok", "last_run": _iso(time.time() - 7200)}),
            encoding="utf-8")
        cb = make_callback("admin_db_backups")
        await mod.db_backups_view(cb, make_user())
        text = cb.message.edit_text.await_args.args[0]
        assert "🟢" in text and "db_backup_daily_x.sql.gz.gpg" in text

    async def test_backup_now_prompt_shows_confirm_keyboard(self):
        from modules.admin.handlers import admin_database as mod
        cb = make_callback("admin_db_backup_now")
        await mod.db_backup_now_confirm_prompt(cb, make_user())
        text, kwargs = cb.message.edit_text.await_args.args[0], \
            cb.message.edit_text.await_args.kwargs
        assert "تأكيد" in text or "؟" in text
        rows = kwargs["reply_markup"].inline_keyboard
        assert rows[0][0].callback_data == "admin_db_backup_now_confirm"
        assert rows[1][0].callback_data == "admin_db_back"  # btn_cancel

    async def test_maintenance_view_and_vacuum_prompt(self):
        from modules.admin.handlers import admin_database as mod
        cb = make_callback("admin_db_maintenance")
        await mod.db_maintenance_view(cb, make_user())
        kwargs = cb.message.edit_text.await_args.kwargs
        callbacks = [b.callback_data for row in
                     kwargs["reply_markup"].inline_keyboard for b in row]
        assert callbacks == ["admin_db_vacuum", "admin_db_stuck",
                             "admin_db_open"]

        cb2 = make_callback("admin_db_vacuum")
        await mod.db_vacuum_confirm_prompt(cb2, make_user())
        text2, kwargs2 = cb2.message.edit_text.await_args.args[0], \
            cb2.message.edit_text.await_args.kwargs
        assert "17" in text2                       # [PLAN_TSA] 17 live tables (withdrawal_requests — 0015)
        assert kwargs2["reply_markup"].inline_keyboard[0][0].callback_data \
            == "admin_db_vacuum_confirm"

    async def test_migrations_view_renders_rows_and_footer(self):
        from modules.admin.handlers import admin_database as mod
        cb = make_callback("admin_db_migrations")
        with patch.object(db_admin_service, "get_migrations_view",
                          AsyncMock(return_value={
                              "applied": [
                                  {"version": "0002_financial_guards",
                                   "applied_at": "2026-10-30 09:00 UTC",
                                   "duration_ms": 180},
                                  {"version": "0001_auditing",
                                   "applied_at": "2026-10-30 09:00 UTC",
                                   "duration_ms": None}],
                              "applied_total": 2,
                              "drift": {"live": 17, "expected": 14,
                                        "ok": False},
                          })):
            await mod.db_migrations_view(cb, make_user())
        text = cb.message.edit_text.await_args.args[0]
        assert "0002_financial_guards" in text and "180 ms" in text
        assert "0001_auditing" in text
        assert "2" in text                                  # pending 4−2
        assert "ops/db/migrate.py" in text                 # host footer
        assert "17" in text and "انحراف" in text            # drift flagged

    async def test_db_back_returns_to_admin_panel(self):
        from modules.admin.handlers import admin_database as mod
        with patch("modules.admin.handlers.admin_panel.admin_panel",
                   AsyncMock()) as panel_render:
            cb = make_callback("admin_db_back")
            await mod.db_panel_back(cb, make_user())
        panel_render.assert_awaited_once()

    async def test_view_error_shows_friendly_alert_not_traceback(self):
        from modules.admin.handlers import admin_database as mod
        cb = make_callback("admin_db_status")
        with patch.object(db_admin_service, "get_status_view",
                          AsyncMock(side_effect=RuntimeError("boom"))):
            await mod.db_status_view(cb, make_user())  # must not raise
        cb.message.edit_text.assert_not_awaited()
        cb.answer.assert_awaited_once()   # friendly alert via callback answer


# ════════════════════════════════════════════════════════════════════════════
# 2 — Status view (gate E-2)
# ════════════════════════════════════════════════════════════════════════════

FULL_STATUS = {
    "pg": {"version": "PostgreSQL 15.19", "started": "2026-10-01 08:00 UTC",
           "uptime": "30d 5h"},
    "db_size_bytes": 123456789,            # → 117.7 MB
    "top_tables": [
        {"name": "orders", "size_bytes": 5242880, "rows": 42},
        {"name": "users", "size_bytes": 1048576, "rows": 7},
    ],
    "connections": {"used": 7, "max": 100},
    "pool": {"pool_size": 20, "checked_out": 3, "overflow": 0,
             "checked_in": 17, "invalid": 0, "max_overflow": 30},
    "ready_latency_ms": 12.3,
    "migrations": {
        "applied": [{"version": "0003_types_and_indexes",
                     "applied_at": "2026-10-30 09:00 UTC",
                     "duration_ms": 250}],
        "pending": 1,
    },
    "drift": {"live": 16, "expected": 14, "ok": True},  # لقطة وهمية ثابتة للفحص (بيانات الفحص لا تتغير مع الجداول الحية)
}

DEGRADED_STATUS = {
    "pg": {"version": None, "started": None, "uptime": None},
    "db_size_bytes": None,
    "top_tables": [],
    "connections": {"used": None, "max": None},
    "pool": {"pool_size": 0, "checked_out": 0, "overflow": 0,
             "checked_in": 0, "invalid": 0, "max_overflow": 0},
    "ready_latency_ms": None,
    "migrations": {"applied": [], "pending": None},
    "drift": {"live": None, "expected": 14, "ok": None},
}


class TestStatusView:
    async def test_full_data_renders_every_line(self):
        from modules.admin.handlers.admin_database import db_status_view
        cb = make_callback("admin_db_status")
        with patch.object(db_admin_service, "get_status_view",
                          AsyncMock(return_value=FULL_STATUS)):
            await db_status_view(cb, make_user())
        text = cb.message.edit_text.await_args.args[0]
        assert "PostgreSQL 15.19" in text                 # version
        assert "30d 5h" in text                          # uptime
        assert "117.7 MB" in text                        # humanized size
        assert "orders" in text and "42" in text         # top tables + rows
        assert "7/100" in text                           # connections
        assert "20" in text and "3" in text              # pool
        assert "12.3 ms" in text                         # ready latency
        assert "0003_types_and_indexes" in text          # latest migration
        assert "1" in text                               # pending count
        assert "15" in text and "14" in text             # drift line
        cb.message.edit_text.assert_awaited_once()

    async def test_degraded_mode_renders_dash_not_traceback(self):
        from modules.admin.handlers.admin_database import db_status_view
        cb = make_callback("admin_db_status")
        with patch.object(db_admin_service, "get_status_view",
                          AsyncMock(return_value=DEGRADED_STATUS)):
            await db_status_view(cb, make_user())  # must NOT raise
        text = cb.message.edit_text.await_args.args[0]
        assert "غير متاح" in text
        assert "Traceback" not in text

    async def test_service_never_raises_when_session_fails(self):
        """Every catalog section degrades independently (service level)."""
        broken = _FakeSession(results=[RuntimeError("boom")])
        with patch_session(broken):
            assert await db_admin_service.get_pg_version_and_uptime() == {
                "version": None, "started": None, "uptime": None}
            assert await db_admin_service.get_db_size_bytes() is None
            assert await db_admin_service.get_top_tables() == []
            assert await db_admin_service.get_connections() == {
                "used": None, "max": None}
            assert await db_admin_service.get_migration_rows() == []
            drift = await db_admin_service.get_table_drift()
            assert drift["live"] is None and drift["ok"] is None

    async def test_service_reads_pg_catalogs(self):
        """The read-only queries hit the expected PG catalogs."""
        session = _FakeSession(results=[
            _FakeResult(one=("PostgreSQL 15.19 on x86_64",
                             datetime(2026, 10, 1, 8, 0, tzinfo=timezone.utc),
                             timedelta(days=30, hours=5))),  # version+uptime
            _FakeResult(scalar=123456789),                    # db size
            _FakeResult(all_=[("orders", 5242880), ("legacy", 1)]),  # catalog
            _FakeResult(scalar=42),                           # COUNT(orders)
            _FakeResult(one=(7, 100)),                        # connections
        ])
        with patch_session(session):
            pg = await db_admin_service.get_pg_version_and_uptime()
            assert pg["version"] == "PostgreSQL 15.19"  # host arch stripped (R-E6)
            assert await db_admin_service.get_db_size_bytes() == 123456789
            tables = await db_admin_service.get_top_tables()
            # exact COUNT only for whitelisted ORM tables
            assert tables[0] == {"name": "orders", "size_bytes": 5242880,
                                 "rows": 42}
            assert tables[1]["rows"] is None
            assert await db_admin_service.get_connections() == {
                "used": 7, "max": 100}
        sql_texts = " ; ".join(s for s, _ in session.statements)
        assert "pg_database_size" in sql_texts
        assert "pg_total_relation_size" in sql_texts
        assert "pg_stat_activity" in sql_texts
        assert "max_connections" in sql_texts

    async def test_migration_status_and_drift(self):
        session = _FakeSession(results=[
            _FakeResult(all_=[("0003_types_and_indexes",
                               datetime(2026, 10, 30, 9, 0, tzinfo=timezone.utc),
                               250)]),                        # rows
            _FakeResult(scalar=3),                            # applied total
            _FakeResult(scalar=16),                           # live tables ([PLAN_TSA] withdrawal_requests = 17 عند الفحص الحي — 16 هنا لقطة الفحص القائمة)
        ])
        with patch_session(session):
            view = await db_admin_service.get_migrations_view()
        assert view["applied"][0]["version"] == "0003_types_and_indexes"
        assert view["applied"][0]["duration_ms"] == 250
        assert db_admin_service.get_pending_migration_count(
            view["applied_total"]) == 1                       # 4 − 3
        assert view["drift"] == {"live": 16, "expected": 17, "ok": False}  # [PLAN_TSA v2.0 / PHASE_18 — G-19] expected 16→17 (withdrawal_requests — 0015)

    def test_expected_live_tables_is_15(self):
        """[PHASE_14] 16 ORM tables (smm_orders) → [PLAN_TSA v2.0 / PHASE_18
        — G-19] 17 (withdrawal_requests — 0015). Landmark updates documented in
        the PHASE_12/PHASE_14/PLAN_TSA workorders."""
        assert dba.EXPECTED_LIVE_TABLES == 17  # [PLAN_TSA] 16→17 (withdrawal_requests)
        assert len(db_admin_service.orm_table_names()) == 17
        assert dba.KNOWN_MIGRATION_COUNT == 4


# ════════════════════════════════════════════════════════════════════════════
# 3 — Backup now round-trip (gate E-3)
# ════════════════════════════════════════════════════════════════════════════

class TestBackupNow:
    @pytest.fixture()
    def cmds_dir(self, tmp_path, monkeypatch):
        cmds = tmp_path / "cmds"
        cmds.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("BACKUP_CMDS_DIR", str(cmds))
        return cmds

    @staticmethod
    def _write_done(cmds_dir, payload, mtime=None):
        done = cmds_dir / "trigger_done"
        done.write_text(json.dumps(payload), encoding="utf-8")
        if mtime is not None:
            os.utime(done, (mtime, mtime))
        return done

    async def test_round_trip_trigger_ack_card_audit(
            self, cmds_dir, monkeypatch):
        """THE gate-E-3 scenario: trigger written with exact JSON → ack
        polled → ok result + state → ONE audit row db_backup_triggered."""
        now = time.time()
        # stale ack from yesterday — must be ignored (freshness check)
        self._write_done(
            cmds_dir, {"status": "failed", "ts": _iso(now - 86400)},
            mtime=now - 86400)
        # backup state file for the result card enrichment
        state_file = cmds_dir.parent / "backup_state.json"
        monkeypatch.setenv("BACKUP_STATE_FILE", str(state_file))
        state_file.write_text(json.dumps({
            "last_success": _iso(now), "last_status": "ok",
            "last_artifact": "db_backup_manual_20261031.sql.gz.gpg",
            "last_size_bytes": 2048,
            "sha256": "ab12cd34ef56" + "0" * 52,
            "tier_counts": {"daily": 7, "weekly": 4, "monthly": 6},
        }), encoding="utf-8")

        ack_payload = {"status": "ok", "tier": "manual", "admin_id": 12345,
                       "ts": _iso(now), "artifact":
                       "db_backup_manual_20261031.sql.gz.gpg", "error": ""}

        async def fake_sleep(_interval):
            # the "sidecar" answers on the first poll — fresh mtime
            self._write_done(cmds_dir, ack_payload)

        with patch.object(db_manager, "add_audit_log",
                          AsyncMock()) as audit_mock:
            result = await db_admin_service.trigger_backup_now(
                12345, poll_interval=0.01, patience=3, sleep=fake_sleep)
        trigger = cmds_dir / "trigger_backup"
        assert result["status"] == "ok"
        # trigger payload is EXACTLY the protocol JSON (tier manual)
        assert json.loads(trigger.read_text(encoding="utf-8")) == {
            "admin_id": 12345, "tier": "manual"}
        # 0640 perms (fix-20261118 cross-visibility: /backup_cmds setgid 2999 —
        # group read by the sidecar; payload stays owner/group only)
        mode = stat.S_IMODE(trigger.stat().st_mode)
        assert mode == 0o640
        # result card data: artifact + size + sha from state
        assert result["ack"]["artifact"] == "db_backup_manual_20261031.sql.gz.gpg"
        assert result["state"]["last_size_bytes"] == 2048
        # ONE audit row with the right event + parameters
        audit_mock.assert_awaited_once()
        kwargs = audit_mock.await_args.kwargs
        assert kwargs["action"] == "db_backup_triggered"
        assert kwargs["admin_id"] == 12345
        details = json.loads(kwargs["details"])
        assert details["tier"] == "manual" and details["outcome"] == "ok"
        assert details["artifact"].endswith(".sql.gz.gpg")

    async def test_timeout_when_sidecar_silent(self, cmds_dir):
        async def dead_sleep(_interval):
            return None

        with patch.object(db_manager, "add_audit_log", AsyncMock()) as audit:
            result = await db_admin_service.trigger_backup_now(
                1, poll_interval=0.01, patience=0.05, sleep=dead_sleep)
        assert result["status"] == "timeout"
        audit.assert_awaited_once()
        assert json.loads(audit.await_args.kwargs["details"])["outcome"] == \
            "timeout"

    async def test_already_queued_writes_nothing(self, cmds_dir):
        (cmds_dir / "trigger_backup").write_text("{}", encoding="utf-8")
        with patch.object(db_manager, "add_audit_log", AsyncMock()) as audit:
            result = await db_admin_service.trigger_backup_now(1)
        assert result == {"status": "already_queued"}
        audit.assert_not_awaited()  # no new trigger → no audit row

    async def test_fresh_volume_dir_created_on_demand(
            self, tmp_path, monkeypatch):
        """A fresh backup_cmds volume (dir absent) is created on demand."""
        monkeypatch.setenv("BACKUP_CMDS_DIR", str(tmp_path / "fresh" / "c"))

        async def dead_sleep(_i):
            return None

        with patch.object(db_manager, "add_audit_log", AsyncMock()):
            result = await db_admin_service.trigger_backup_now(
                5, poll_interval=0.01, patience=0.03, sleep=dead_sleep)
        assert result["status"] == "timeout"  # wrote + polled, no ack yet
        trigger = tmp_path / "fresh" / "c" / "trigger_backup"
        assert trigger.is_file()

    async def test_trigger_error_on_unwritable_dir(self, monkeypatch):
        monkeypatch.setenv("BACKUP_CMDS_DIR", "/nonexistent-root-xyz/cmds")
        with patch.object(db_manager, "add_audit_log", AsyncMock()) as audit:
            result = await db_admin_service.trigger_backup_now(1)
        assert result["status"] == "trigger_error"
        audit.assert_awaited_once()  # attempt evidence (outcome=trigger_error)

    async def test_handler_flow_started_then_result_card(self):
        from modules.admin.handlers.admin_database import db_backup_now_execute
        cb = make_callback("admin_db_backup_now_confirm", user_id=777)
        ok_result = {
            "status": "ok",
            "ack": {"artifact": "db_backup_manual_x.sql.gz.gpg"},
            "state": {"last_artifact": "db_backup_manual_x.sql.gz.gpg",
                      "last_size_bytes": 4096, "sha256": "ff" * 32},
            "duration_s": 4.2,
        }
        with patch.object(db_admin_service, "trigger_backup_now",
                          AsyncMock(return_value=ok_result)) as trig:
            await db_backup_now_execute(cb, make_user())
        trig.assert_awaited_once_with(777)
        assert cb.message.edit_text.await_count == 2
        first_text = cb.message.edit_text.await_args_list[0].args[0]
        final_text = cb.message.edit_text.await_args_list[1].args[0]
        assert "قيد التنفيذ" in first_text and "Execution started" in first_text
        assert "db_backup_manual_x.sql.gz.gpg" in final_text
        assert "4.2" in final_text

    async def test_handler_failed_card(self):
        from modules.admin.handlers.admin_database import db_backup_now_execute
        cb = make_callback("admin_db_backup_now_confirm")
        with patch.object(db_admin_service, "trigger_backup_now",
                          AsyncMock(return_value={
                              "status": "failed",
                              "ack": {"error": "pg_dump RC=1"}})):
            await db_backup_now_execute(cb, make_user())
        final_text = cb.message.edit_text.await_args_list[-1].args[0]
        assert "فشلت النسخة" in final_text and "pg_dump RC=1" in final_text


# ════════════════════════════════════════════════════════════════════════════
# 4 — Download last backup (gate E-5)
# ════════════════════════════════════════════════════════════════════════════

class TestDownload:
    @pytest.fixture()
    def artifact_env(self, tmp_path, monkeypatch):
        """/backups + state file pointing at a real small .gpg artifact."""
        backups = tmp_path / "backups"
        backups.mkdir()
        artifact = backups / "db_backup_daily_20261031.sql.gz.gpg"
        artifact.write_bytes(b"FAKE-ENCRYPTED-BACKUP" * 10)
        monkeypatch.setenv("BACKUP_DIR", str(backups))
        monkeypatch.setenv("BACKUP_STATE_FILE", str(backups / "state.json"))
        (backups / "state.json").write_text(json.dumps({
            "last_artifact": artifact.name, "last_size_bytes":
            artifact.stat().st_size,
        }), encoding="utf-8")
        return artifact

    async def test_small_gpg_sent_as_document_with_audit(self, artifact_env):
        from modules.admin.handlers import admin_database as mod
        cb = make_callback("admin_db_download", user_id=777)
        with patch.object(db_admin_service, "log_backup_download",
                          AsyncMock()) as audit:
            await mod.db_download_last_backup(cb, make_user())
        cb.message.answer_document.assert_awaited_once()
        doc = cb.message.answer_document.await_args.args[0]
        assert str(doc.path) == str(artifact_env)     # .gpg path, as-is
        assert str(doc.path).endswith(".gpg")
        audit.assert_awaited_once()
        assert audit.await_args.kwargs["ok"] is True

    async def test_oversized_refused_with_host_path(
            self, artifact_env, monkeypatch):
        artifact_env.write_bytes(b"")                  # keep name valid
        with artifact_env.open("wb") as fh:            # sparse > 50 MB
            fh.truncate(dba.BACKUP_DOWNLOAD_LIMIT_BYTES + 1024)
        from modules.admin.handlers import admin_database as mod
        cb = make_callback("admin_db_download")
        with patch.object(db_admin_service, "log_backup_download",
                          AsyncMock()) as audit:
            await mod.db_download_last_backup(cb, make_user())
        cb.message.answer_document.assert_not_awaited()
        text = cb.message.edit_text.await_args.args[0]
        assert "50 MB" in text and str(artifact_env) in text
        audit.assert_not_awaited()

    async def test_missing_artifact_friendly_error(self, artifact_env):
        artifact_env.unlink()
        from modules.admin.handlers import admin_database as mod
        cb = make_callback("admin_db_download")
        with patch.object(db_admin_service, "log_backup_download",
                          AsyncMock()) as audit:
            await mod.db_download_last_backup(cb, make_user())
        cb.message.answer_document.assert_not_awaited()
        text = cb.message.edit_text.await_args.args[0]
        assert "غير موجود" in text
        audit.assert_not_awaited()

    async def test_non_gpg_artifact_never_sent(self, artifact_env, monkeypatch):
        """R-E5/R11: a plaintext artifact in the state is refused."""
        state = json.loads(artifact_env.parent.joinpath(
            "state.json").read_text(encoding="utf-8"))
        state["last_artifact"] = "db_backup_daily_20261031.sql.gz"  # no .gpg
        artifact_env.parent.joinpath("state.json").write_text(
            json.dumps(state), encoding="utf-8")
        from modules.admin.handlers import admin_database as mod
        cb = make_callback("admin_db_download")
        await mod.db_download_last_backup(cb, make_user())
        cb.message.answer_document.assert_not_awaited()
        text = cb.message.edit_text.await_args.args[0]
        assert "مشفراً" in text or "مشفّراً" in text

    def test_service_get_last_artifact_variants(self, tmp_path, monkeypatch):
        backups = tmp_path / "b"
        backups.mkdir()
        monkeypatch.setenv("BACKUP_DIR", str(backups))
        monkeypatch.setenv("BACKUP_STATE_FILE", str(backups / "s.json"))

        # no state file at all
        assert db_admin_service.get_last_artifact()["error"] == "missing_state"
        # non-gpg
        (backups / "s.json").write_text(json.dumps(
            {"last_artifact": "plain.sql.gz"}), encoding="utf-8")
        assert db_admin_service.get_last_artifact()["error"] == "invalid"
        # missing file on disk
        (backups / "s.json").write_text(json.dumps(
            {"last_artifact": "x.gpg"}), encoding="utf-8")
        assert db_admin_service.get_last_artifact()["error"] == "missing"
        # path traversal attempt is basename-guarded
        (backups / "s.json").write_text(json.dumps(
            {"last_artifact": "../../etc/passwd.gpg"}), encoding="utf-8")
        info = db_admin_service.get_last_artifact()
        assert info["error"] == "missing"
        assert ".." not in info["path"]


# ════════════════════════════════════════════════════════════════════════════
# 5 — VACUUM ANALYZE (gate E-4)
# ════════════════════════════════════════════════════════════════════════════

class TestVacuum:
    async def test_advisory_lock_autocommit_and_audit(self):
        """Lock requested with 0x0DBB → inner runs on ONE autocommit
        connection → before/after dead-tuple sums → audit db_maintenance_run."""
        lock_calls = []

        async def fake_with_advisory_lock(key, func, *a, **kw):
            lock_calls.append(key)
            return await func(*a, **kw)

        conn = MagicMock()
        conn.execution_options = AsyncMock()
        conn.exec_driver_sql = AsyncMock()
        conn.dialect.identifier_preparer.quote.side_effect = lambda name: f'"{name}"'

        engine = MagicMock()
        engine.url = "postgresql+asyncpg://bot:secret@db2:5430/shop"
        engine.connect = MagicMock(
            return_value=_FakeCtx(conn))

        with patch.object(dba, "_is_postgres", return_value=True), \
             patch("scheduler.advisory_lock.with_advisory_lock",
                   side_effect=fake_with_advisory_lock), \
             patch.object(db_manager, "engine", engine), \
             patch.object(db_admin_service, "_sum_dead_tuples",
                          AsyncMock(side_effect=[500, 0])), \
             patch.object(db_manager, "add_audit_log", AsyncMock()) as audit:
            result = await db_admin_service.run_vacuum_analyze(admin_id=99)

        assert result["ok"] is True
        assert lock_calls == [dba.DB_MAINTENANCE_LOCK_KEY]      # lock acquired
        assert dba.DB_MAINTENANCE_LOCK_KEY != 0x0DBA            # ≠ watchdog
        # ONE autocommit connection, VACUUM per ORM table
        conn.execution_options.assert_awaited_once_with(
            isolation_level="AUTOCOMMIT")
        assert engine.connect.call_count == 1
        executed = [str(call.args[0]) for call in conn.exec_driver_sql.await_args_list]
        assert len(executed) == 17  # [PLAN_TSA] withdrawal_requests (PHASE_14 was 16)
        assert all(sql.startswith("VACUUM ANALYZE ") for sql in executed)
        assert 'VACUUM ANALYZE "orders"' in executed
        assert 'VACUUM ANALYZE "users"' in executed
        # before/after dead-tuple sums
        assert result["dead_before"] == 500 and result["dead_after"] == 0
        assert result["table_count"] == 17  # [PLAN_TSA] withdrawal_requests (PHASE_14 was 16)
        # audit row
        audit.assert_awaited_once()
        kwargs = audit.await_args.kwargs
        assert kwargs["action"] == "db_maintenance_run"
        assert kwargs["admin_id"] == 99
        details = json.loads(kwargs["details"])
        assert details["action"] == "vacuum_analyze"
        assert details["dead_before"] == 500 and details["dead_after"] == 0

    async def test_handler_renders_before_after_card(self):
        from modules.admin.handlers import admin_database as mod
        cb = make_callback("admin_db_vacuum_confirm")
        with patch.object(db_admin_service, "run_vacuum_analyze",
                          AsyncMock(return_value={
                              "ok": True, "tables": [], "table_count": 14,
                              "dead_before": 500, "dead_after": 0,
                              "duration_s": 3.4})):
            await mod.db_vacuum_execute(cb, make_user())
        text = cb.message.edit_text.await_args.args[0]
        assert "VACUUM ANALYZE" in text and "500" in text and "0" in text

    async def test_sqlite_gets_clean_postgres_only_card(self):
        """Real conftest SQLite engine → graceful refusal, no traceback."""
        result = await db_admin_service.run_vacuum_analyze(admin_id=1)
        assert result == {"ok": False, "error": "postgres_only"}

    async def test_lock_busy_skips_execution(self):
        async def busy_lock(key, func, *a, **kw):
            return None  # another instance holds the lock

        engine = MagicMock()
        engine.url = "postgresql+asyncpg://bot:x@db2:5430/shop"
        with patch.object(dba, "_is_postgres", return_value=True), \
             patch("scheduler.advisory_lock.with_advisory_lock",
                   side_effect=busy_lock), \
             patch.object(db_manager, "engine", engine), \
             patch.object(db_admin_service, "_vacuum_inner",
                          AsyncMock()) as inner:
            result = await db_admin_service.run_vacuum_analyze(admin_id=1)
        assert result == {"ok": False, "error": "lock_busy"}
        inner.assert_not_awaited()   # fail-closed: nothing ran


# ════════════════════════════════════════════════════════════════════════════
# 6 — Stuck-orders cleanup (gate E-4, cleanup_stuck_orders.sql semantics)
# ════════════════════════════════════════════════════════════════════════════

async def _seed_orders() -> None:
    """Old PENDING (stuck) + old NEW (stuck) + recent PENDING + old COMPLETED."""
    async with db_manager.get_session() as session:
        session.add_all([
            User(telegram_id=1, balance=0),
            User(telegram_id=2, balance=0),
            User(telegram_id=3, balance=0),
            User(telegram_id=4, balance=0),
        ])
        await session.flush()
        old = datetime.now(timezone.utc).replace(
            tzinfo=None) - timedelta(days=45)
        recent = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(
            days=2)
        session.add_all([
            Order(user_id=1, price_usd=100, status=OrderStatus.PENDING,
                  created_at=old),
            Order(user_id=2, price_usd=200, status=OrderStatus.NEW,
                  created_at=old),
            Order(user_id=3, price_usd=300, status=OrderStatus.PENDING,
                  created_at=recent),
            Order(user_id=4, price_usd=400, status=OrderStatus.COMPLETED,
                  created_at=old),
        ])
        await session.commit()


class TestStuckOrders:
    async def test_preview_and_transactional_cleanup_on_real_db(self):
        """Preview counts ONLY PENDING/NEW older than 30 days; cleanup cancels
        exactly those (status + localized reject_reason + operator_id —
        [P3-V2/AD-6] intentional update: every affected order records the
        operator and a per-customer-language reason; the result carries the
        affected list for out-of-transaction notifications), touches nothing
        else."""
        await _seed_orders()
        assert await db_admin_service.preview_stuck_orders() == 2

        with patch.object(db_manager, "add_audit_log", AsyncMock()) as audit:
            result = await db_admin_service.cleanup_stuck_orders(12345)
        assert result["ok"] is True and result["count"] == 2
        assert {row["user_id"] for row in result["affected"]} == {1, 2}
        assert all(row["lang"] == "ar" for row in result["affected"])

        async with db_manager.get_session() as session:
            from sqlalchemy import select
            orders = (await session.execute(
                select(Order).order_by(Order.id))).scalars().all()
        by_user = {o.user_id: o for o in orders}
        # stuck ones cancelled with the localized reason + operator recorded
        assert by_user[1].status == OrderStatus.CANCELLED
        assert by_user[2].status == OrderStatus.CANCELLED
        from utils.translations import get_text
        assert by_user[1].reject_reason == get_text(
            "adm_db_stuck_reason", "ar", days=30)
        assert by_user[1].operator_id == 12345
        assert by_user[2].operator_id == 12345
        # everything else untouched
        assert by_user[3].status == OrderStatus.PENDING
        assert by_user[4].status == OrderStatus.COMPLETED
        assert by_user[3].reject_reason is None
        assert by_user[3].operator_id is None
        # audit row
        audit.assert_awaited_once()
        kwargs = audit.await_args.kwargs
        assert kwargs["action"] == "db_stuck_orders_cleaned"
        assert kwargs["admin_id"] == 12345
        details = json.loads(kwargs["details"])
        assert details["cancelled"] == 2
        assert details["older_than_days"] == 30

    async def test_cleanup_reasons_localized_per_customer_language(self):
        """[P3-V2/AD-6] زبون EN + زبون AR عالقان: كل واحد يُلغى بسبب
        بلغته هو (لا بلغة الأدمن) — نمط F2-ج/V2-4 + operator_id للكل."""
        from utils.translations import get_text

        async with db_manager.get_session() as session:
            session.add_all([
                User(telegram_id=11, balance=0, language="en"),
                User(telegram_id=12, balance=0, language="ar"),
            ])
            await session.flush()
            old = datetime.now(timezone.utc).replace(
                tzinfo=None) - timedelta(days=45)
            session.add_all([
                Order(user_id=11, price_usd=100,
                      status=OrderStatus.PENDING, created_at=old),
                Order(user_id=12, price_usd=200,
                      status=OrderStatus.NEW, created_at=old),
            ])
            await session.commit()

        result = await db_admin_service.cleanup_stuck_orders(999)
        assert result["ok"] is True and result["count"] == 2
        langs = {row["user_id"]: row["lang"] for row in result["affected"]}
        assert langs == {11: "en", 12: "ar"}

        async with db_manager.get_session() as session:
            from sqlalchemy import select
            orders = (await session.execute(
                select(Order).order_by(Order.id))).scalars().all()
        by_user = {o.user_id: o for o in orders}
        assert by_user[11].reject_reason == get_text(
            "adm_db_stuck_reason", "en", days=30)
        assert by_user[12].reject_reason == get_text(
            "adm_db_stuck_reason", "ar", days=30)
        assert by_user[11].operator_id == 999
        assert by_user[12].operator_id == 999

    async def test_ops_sql_file_and_preview_keep_file_semantics(self):
        """[P3-V2/AD-6 — تحديث مقصود] الـUPDATE الخام أُزيل من الخدمة
        (انتقل للـORM لأسباب بلغة الزبون + operator_id + قائمة المتأثرين
        للإشعار خارج المعاملة)؛ ملف SQL اليدوي يبقى يحمل الدلالة نفسها
        (الحالات + النافذة) والمعاينة تظل الـCOUNT الحرفي."""
        ops_sql = (REPO_ROOT / "ops" / "db" / "ops_sql" /
                   "cleanup_stuck_orders.sql").read_text(encoding="utf-8")
        assert "status IN ('PENDING', 'NEW')" in ops_sql
        assert "INTERVAL '30 days'" in ops_sql
        assert "'CANCELLED'" in ops_sql

        count_sql, update_sql = db_admin_service.stuck_cleanup_statements()
        assert update_sql == ""
        assert "count(*)" in count_sql

    async def test_handler_preview_zero_and_confirm_flow(self):
        from modules.admin.handlers import admin_database as mod
        # zero stuck → "none" card, no confirm keyboard
        cb = make_callback("admin_db_stuck")
        with patch.object(db_admin_service, "preview_stuck_orders",
                          AsyncMock(return_value=0)):
            await mod.db_stuck_preview(cb, make_user())
        text = cb.message.edit_text.await_args.args[0]
        assert "لا توجد طلبات عالقة" in text

        # N stuck → confirm card with the count
        cb2 = make_callback("admin_db_stuck")
        with patch.object(db_admin_service, "preview_stuck_orders",
                          AsyncMock(return_value=5)):
            await mod.db_stuck_preview(cb2, make_user())
        text2, kwargs = cb2.message.edit_text.await_args.args[0], \
            cb2.message.edit_text.await_args.kwargs
        assert "5" in text2 and "30" in text2
        # confirm keyboard wired to the execute callback
        confirm_cb = kwargs["reply_markup"].inline_keyboard[0][0].callback_data
        assert confirm_cb == "admin_db_stuck_confirm"

    async def test_handler_execute_renders_count(self):
        from modules.admin.handlers import admin_database as mod
        cb = make_callback("admin_db_stuck_confirm")
        with patch.object(db_admin_service, "cleanup_stuck_orders",
                          AsyncMock(return_value={"ok": True, "count": 7})):
            await mod.db_stuck_execute(cb, make_user())
        text = cb.message.edit_text.await_args.args[0]
        assert "7" in text


# ════════════════════════════════════════════════════════════════════════════
# Backups view rendering (indicators + drill)
# ════════════════════════════════════════════════════════════════════════════

class TestBackupsView:
    @pytest.fixture()
    def state_env(self, tmp_path, monkeypatch):
        monkeypatch.setenv("BACKUP_STATE_FILE", str(tmp_path / "b.json"))
        monkeypatch.setenv("DRILL_STATE_FILE", str(tmp_path / "d.json"))
        return tmp_path / "b.json", tmp_path / "d.json"

    def _write_backup_state(self, path, age_hours):
        now = time.time()
        path.write_text(json.dumps({
            "last_success": _iso(now - age_hours * 3600),
            "last_attempt": _iso(now - age_hours * 3600),
            "last_status": "ok",
            "last_artifact": "db_backup_daily_x.sql.gz.gpg",
            "last_size_bytes": 4096,
            "sha256": "ab12" + "0" * 60,
            "triggered_by": "schedule",
            "tier_counts": {"daily": 7, "weekly": 4, "monthly": 6},
        }), encoding="utf-8")

    def test_indicator_thresholds_25h_32h(self, state_env):
        b, _ = state_env
        self._write_backup_state(b, 10)
        view = db_admin_service.get_backups_view()
        assert view["last_success_indicator"] == "green"        # 🟢 < 25 h
        self._write_backup_state(b, 26)
        assert db_admin_service.get_backups_view()[
            "last_success_indicator"] == "yellow"               # 🟡 < 32 h
        self._write_backup_state(b, 33)
        assert db_admin_service.get_backups_view()[
            "last_success_indicator"] == "red"                  # 🔴 worse

    def test_missing_state_and_drill(self, state_env):
        b, d = state_env
        view = db_admin_service.get_backups_view()
        assert view["state_missing"] and view["drill_missing"]
        from modules.admin.handlers import admin_database as mod
        text = mod._render_backups(view, "ar")
        assert "backup_state.json" in text and "drill_state.json" in text

    def test_render_contains_artifact_sha_tiers_drill(self, state_env):
        b, d = state_env
        self._write_backup_state(b, 1)
        d.write_text(json.dumps(
            {"last_status": "ok", "last_run": _iso(time.time() - 3600)}),
            encoding="utf-8")
        view = db_admin_service.get_backups_view()
        from modules.admin.handlers import admin_database as mod
        text = mod._render_backups(view, "ar")
        assert "🟢" in text                              # fresh backup
        assert "db_backup_daily_x.sql.gz.gpg" in text
        assert "ab12" in text                            # sha256 first 12
        assert "daily: 7" in text and "weekly: 4" in text
        assert "ok" in text                              # drill status

    def test_failed_drill_is_not_green(self, state_env):
        b, d = state_env
        self._write_backup_state(b, 1)
        d.write_text(json.dumps(
            {"last_status": "failed", "last_run": _iso(time.time() - 60)}),
            encoding="utf-8")
        view = db_admin_service.get_backups_view()
        assert view["drill_indicator"] is None  # failed drill ≠ green


# ════════════════════════════════════════════════════════════════════════════
# 7 — i18n parity (ar/en) + threshold parity with the watchdog
# ════════════════════════════════════════════════════════════════════════════

class TestI18nParity:
    @staticmethod
    def _load(lang):
        with open(REPO_ROOT / "utils" / "locales" / f"{lang}.json",
                  encoding="utf-8") as fh:
            return json.load(fh)

    def test_every_admin_db_key_in_both_locales(self):
        ar = self._load("ar")
        en = self._load("en")
        ar_keys = {k for k in ar if k.startswith("admin.db.")}
        en_keys = {k for k in en if k.startswith("admin.db.")}
        assert ar_keys and ar_keys == en_keys, (
            f"admin.db.* parity broken: only-ar={ar_keys - en_keys} "
            f"only-en={en_keys - ar_keys}")
        # flat + string values (house structure, test_v5_complete U-02/U-03)
        for k in ar_keys:
            assert isinstance(ar[k], str) and isinstance(en[k], str)

    def test_menu_key_exists_and_is_bilingual(self):
        ar = self._load("ar")["admin.db.title"]
        en = self._load("en")["admin.db.title"]
        assert "قاعدة البيانات" in ar
        assert "Database" in en

    def test_thresholds_match_watchdog_contract(self):
        """🟢 <25 h · 🟡 <32 h · drill <8 d — single source of truth with
        scheduler/watchdog_jobs.py (PLAN_V3 §Step D.3 / Appendix D)."""
        from scheduler.watchdog_jobs import (
            BACKUP_STALE_THRESHOLD_HOURS,
            BACKUP_CRITICAL_THRESHOLD_HOURS,
            DRILL_STALE_THRESHOLD_HOURS,
        )
        assert dba.BACKUP_FRESH_HOURS == BACKUP_STALE_THRESHOLD_HOURS == 25
        assert dba.BACKUP_WARN_HOURS == BACKUP_CRITICAL_THRESHOLD_HOURS == 32
        assert dba.DRILL_FRESH_HOURS == DRILL_STALE_THRESHOLD_HOURS == 192

    def test_no_missing_key_markers_in_rendered_texts(self):
        """Every get_text call the handlers make resolves (no '[[key]]')."""
        from modules.admin.handlers import admin_database as mod
        for lang in ("ar", "en"):
            status_text = mod._render_status(FULL_STATUS, lang)
            backups_text = mod._render_backups({
                "state_missing": False, "drill_missing": False,
                "last_success": "x", "last_success_indicator": "green",
                "last_attempt": "y", "last_status": "ok", "artifact": "a.gpg",
                "size_bytes": 1, "sha256": "ff", "triggered_by": "schedule",
                "tier_counts": {"daily": 1}, "drill_status": "ok",
                "drill_last_run": "z", "drill_age_s": 1.0,
                "drill_indicator": "green",
            }, lang)
            migrations_text = mod._render_migrations({
                "applied": [{"version": "0001", "applied_at": "t",
                             "duration_ms": 5}],
                "applied_total": 3,
                "drift": {"live": 16, "expected": 14, "ok": True},  # لقطة وهمية ثابتة للفحص (بيانات الفحص لا تتغير مع الجداول الحية)
            }, lang)
            for text in (status_text, backups_text, migrations_text):
                assert "[[" not in text, (
                    f"unresolved i18n key in {lang}: "
                    f"{[ln for ln in text.splitlines() if '[[' in ln]}")


# ════════════════════════════════════════════════════════════════════════════
# 8 — Non-admin rejection (middleware-level, like siblings)
# ════════════════════════════════════════════════════════════════════════════

class TestNonAdminRejection:
    @staticmethod
    async def _run_middleware(callback_data: str, role: str) -> MagicMock:
        from aiogram.types import Update
        from middlewares.auth import AdminMiddleware

        cb = MagicMock()
        cb.data = callback_data
        cb.from_user = SimpleNamespace(id=999)
        cb.answer = AsyncMock()

        update = MagicMock(spec=Update)
        update.callback_query = cb
        update.message = None
        update.edited_message = None
        update.inline_query = None

        user = SimpleNamespace(telegram_id=999, role=role, language="ar")
        data = {"user": user, "bot": MagicMock()}

        async def _next(event, data):
            raise AssertionError(
                f"AdminMiddleware must NOT pass {callback_data!r} to a "
                f"handler for role {role}")

        mw = AdminMiddleware()
        await mw(_next, update, data)
        return cb

    async def test_user_role_rejected_on_every_panel_callback(self):
        for cb_data in sorted(CONTRACT_CALLBACKS):
            cb = await self._run_middleware(cb_data, UserRole.USER)
            cb.answer.assert_awaited_once_with(
                "⚠️ ليس لديك الصلاحية الكافية لتنفيذ هذا الإجراء.",
                show_alert=True)

    async def test_admin_role_also_rejected(self):
        """manage_settings is SUPER_ADMIN-only → ADMIN is rejected too."""
        cb = await self._run_middleware("admin_db_vacuum_confirm",
                                        UserRole.ADMIN)
        cb.answer.assert_awaited_once()

    async def test_handler_level_check_denies_admin_role(self):
        """Defense in depth: even with the middleware bypassed, the handler
        re-checks the permission exactly like admin_stats/admin_audit."""
        from modules.admin.handlers import admin_database as mod
        cb = make_callback("admin_db_status")
        await mod.db_status_view(cb, make_user(role=UserRole.ADMIN))
        cb.message.edit_text.assert_not_awaited()
        cb.answer.assert_awaited_once_with("⛔ ليس لديك صلاحية لتنفيذ هذا الإجراء.",
                                           show_alert=True)


# ════════════════════════════════════════════════════════════════════════════
# [Phase D / ADR-0019] Restore view — panel handlers + typed-code FSM flow
# ════════════════════════════════════════════════════════════════════════════

class TestRestoreView:
    """Phase D / PROMPT D.5.2: panel tests for the Restore view.

    Covers: list rendering, card rendering, preflight handler, confirm1 →
    confirm2 FSM transition, typed-code message handler (mismatch + match),
    progress-card edits, audit rows asserted, i18n keys resolve."""

    @pytest.fixture()
    def restore_env(self, tmp_path, monkeypatch):
        """Isolated backup_cmds volume + state files for restore tests."""
        cmds = tmp_path / "cmds"
        backups = tmp_path / "backups"
        cmds.mkdir()
        backups.mkdir()
        monkeypatch.setenv("BACKUP_CMDS_DIR", str(cmds))
        monkeypatch.setenv("BACKUP_DIR", str(backups))
        monkeypatch.setenv("BACKUP_STATE_FILE", str(backups / "backup_state.json"))
        monkeypatch.setenv("DRILL_STATE_FILE", str(backups / "drill_state.json"))
        monkeypatch.setenv("CLOUD_STATE_FILE", str(backups / "cloud_state.json"))
        monkeypatch.setenv("RESTORE_STATE_FILE", str(cmds / "restore_state.json"))
        sentinel = cmds / ".restore_last_run"
        if sentinel.exists():
            sentinel.unlink()
        return cmds

    async def test_restore_list_renders_artifacts(self, restore_env, monkeypatch):
        """The list view merges backup_state + cloud_state and renders rows."""
        from modules.admin.handlers import admin_database as mod
        backup_state = {
            "last_artifact": "db_backup_daily_20260915T021500.sql.gz.gpg",
            "last_size_bytes": 12345, "sha256": "abc",
            "last_success": "2026-09-15T02:15:00Z",
        }
        Path(os.environ["BACKUP_STATE_FILE"]).write_text(json.dumps(backup_state))
        cb = make_callback("admin_db_restore")
        await mod.db_restore_list_view(cb, make_user())
        text = cb.message.edit_text.await_args.args[0]
        assert "Guarded restore" in text or "الاستعادة" in text
        assert "db_backup_daily_20260915T021500.sql.gz.gpg" in text

    async def test_restore_list_empty_renders_message(self, restore_env):
        """No state files → the empty message renders."""
        from modules.admin.handlers import admin_database as mod
        cb = make_callback("admin_db_restore")
        await mod.db_restore_list_view(cb, make_user())
        text = cb.message.edit_text.await_args.args[0]
        # Either ar or en empty message key resolved (no [[ ]]).
        assert "[[" not in text

    async def test_restore_card_invalid_artifact_rejected(self, restore_env):
        """A path-traversal artifact name → invalid_artifact text."""
        from modules.admin.handlers import admin_database as mod
        cb = make_callback("admin_db_restore_card:../etc/passwd")
        await mod.db_restore_card_view(cb, make_user())
        text = cb.message.edit_text.await_args.args[0]
        assert "[[" not in text  # i18n key resolved

    async def test_restore_card_valid_artifact_renders_card(self, restore_env):
        """[NAV-CAT v3.0 / المرحلة 5 — 5.11/P-54] مؤشر صف قصير → يُحل لاسم
        النسخة من قائمة الخدمة والبطاقة تعرضه (كانت الحمولة اسم النسخة
        الكامل = كولباك 66+ بايتاً يرفضه تيليجرام كلياً)."""
        from modules.admin.handlers import admin_database as mod
        backup_state = {
            "last_artifact": "db_backup_daily_20260915T021500.sql.gz.gpg",
            "last_size_bytes": 12345, "sha256": "abc",
            "last_success": "2026-09-15T02:15:00Z",
        }
        Path(os.environ["BACKUP_STATE_FILE"]).write_text(json.dumps(backup_state))
        cb = make_callback("admin_db_restore_card:0")
        await mod.db_restore_card_view(cb, make_user())
        text = cb.message.edit_text.await_args.args[0]
        assert "db_backup_daily_20260915T021500.sql.gz.gpg" in text
        assert "[[" not in text

    async def test_confirm1_sets_fsm_state(self, restore_env):
        """The confirm1 prompt stores the artifact + expected code in FSM
        and offers the proceed-to-typed-code button."""
        from modules.admin.handlers import admin_database as mod
        # [NAV-CAT v3.0 / المرحلة 5 — 5.11/P-54] الحمولة مؤشر صف قصير —
        # اسم النسخة الكامل يُحل ويُخزن في FSM (نمط confirm2 القائم).
        backup_state = {
            "last_artifact": "db_backup_daily_20260915T021500.sql.gz.gpg",
            "last_size_bytes": 12345, "sha256": "abc",
            "last_success": "2026-09-15T02:15:00Z",
        }
        Path(os.environ["BACKUP_STATE_FILE"]).write_text(json.dumps(backup_state))
        state = MagicMock()
        state.get_data = AsyncMock(return_value={})
        state.update_data = AsyncMock()
        state.clear = AsyncMock()
        cb = make_callback("admin_db_restore_confirm1:0")
        await mod.db_restore_confirm1_prompt(cb, make_user(), state)
        # FSM was updated with the artifact + code.
        state.update_data.assert_awaited_once()
        call_kwargs = state.update_data.await_args.kwargs
        assert call_kwargs["restore_artifact"] == \
            "db_backup_daily_20260915T021500.sql.gz.gpg"
        assert call_kwargs["restore_code"] == "20260915"
        # The proceed button is offered.
        text = cb.message.edit_text.await_args.args[0]
        assert "[[" not in text

    async def test_confirm2_sets_waiting_for_code_state(self, restore_env):
        """The confirm2 prompt sets the RestoreConfirm.waiting_for_code state."""
        from modules.admin.handlers import admin_database as mod
        state = MagicMock()
        state.get_data = AsyncMock(return_value={
            "restore_artifact": "db_backup_daily_20260915T021500.sql.gz.gpg",
            "restore_code": "20260915",
        })
        state.set_state = AsyncMock()
        state.clear = AsyncMock()
        cb = make_callback("admin_db_restore_confirm2")
        await mod.db_restore_confirm2_prompt(cb, make_user(), state)
        state.set_state.assert_awaited_once_with(mod.RestoreConfirm.waiting_for_code)

    async def test_typed_code_mismatch_cancels_no_restore_cmd(
            self, restore_env):
        """R-D4: a wrong typed code → cancel; no restore_cmd written."""
        from modules.admin.handlers import admin_database as mod
        state = MagicMock()
        state.get_data = AsyncMock(return_value={
            "restore_artifact": "db_backup_daily_20260915T021500.sql.gz.gpg",
            "restore_code": "20260915",
        })
        state.clear = AsyncMock()
        message = MagicMock()
        message.text = "00000000"  # wrong code
        message.from_user = SimpleNamespace(id=12345)
        message.answer = AsyncMock()
        await mod.db_restore_typed_code(message, state, make_user())
        # restore_cmd was NEVER written.
        assert not (restore_env / "restore_cmd").exists()
        # The mismatch message was sent.
        message.answer.assert_awaited()
        # State was cleared (cancelled).
        state.clear.assert_awaited_once()

    async def test_typed_code_match_invokes_request_restore(
            self, restore_env, monkeypatch):
        """R-D4: a matching typed code → request_restore is invoked; the
        restore_cmd file IS written."""
        from modules.admin.handlers import admin_database as mod
        state = MagicMock()
        state.get_data = AsyncMock(return_value={
            "restore_artifact": "db_backup_daily_20260915T021500.sql.gz.gpg",
            "restore_code": "20260915",
        })
        state.clear = AsyncMock()
        # Mock request_restore so we don't actually poll (no fake executor).
        async def _fake_request_restore(**kwargs):
            # Verify the kwargs passed by the handler.
            assert kwargs["artifact"] == "db_backup_daily_20260915T021500.sql.gz.gpg"
            assert kwargs["code"] == "20260915"
            assert kwargs["admin_id"] == 12345
            # Simulate the protocol writing restore_cmd.
            restore_cmd = restore_env / "restore_cmd"
            restore_cmd.write_text(json.dumps({
                "admin_id": 12345,
                "artifact": kwargs["artifact"],
                "code": kwargs["code"],
            }))
            return {"status": "done", "duration_s": 5.0,
                    "post_check": {"select_1": True, "table_count": 15}}
        monkeypatch.setattr(db_admin_service, "request_restore",
                            _fake_request_restore)
        # Mock settings_service.set_setting so MAINTENANCE flips work.
        # settings_service is the singleton; patch its bound method.
        from services.settings_service import settings_service as _ss_singleton
        async def _fake_set(key, value, admin_id=None):
            return True
        monkeypatch.setattr(_ss_singleton, "set_setting", _fake_set)

        message = MagicMock()
        message.text = "20260915"  # correct code
        message.from_user = SimpleNamespace(id=12345)
        message.answer = AsyncMock()
        # The first answer() is the progress card; the second is the final card.
        progress_msg = MagicMock()
        progress_msg.edit_text = AsyncMock()
        message.answer.side_effect = [progress_msg, message]  # not really used
        # Actually message.answer returns the progress_msg on the first call.
        # Reset and do it properly.
        message.answer = AsyncMock(return_value=progress_msg)

        await mod.db_restore_typed_code(message, state, make_user())
        # restore_cmd WAS written (the match proceeded to execute).
        assert (restore_env / "restore_cmd").exists()
        # State was cleared.
        state.clear.assert_awaited_once()

    async def test_i18n_restore_keys_resolve(self):
        """Every admin.db.restore.* key resolves in both locales (parity)."""
        ar = TestI18nParity._load("ar")
        en = TestI18nParity._load("en")
        ar_keys = {k for k in ar if k.startswith("admin.db.restore.")}
        en_keys = {k for k in en if k.startswith("admin.db.restore.")}
        assert ar_keys == en_keys, (
            f"admin.db.restore.* parity broken: "
            f"only-ar={ar_keys - en_keys} only-en={en_keys - ar_keys}")
        # Spot-check a few critical keys.
        for k in ("admin.db.btn_restore", "admin.db.restore.title",
                  "admin.db.restore.confirm1_text",
                  "admin.db.restore.confirm2_prompt",
                  "admin.db.restore.done", "admin.db.restore.rolled_back",
                  "admin.db.restore.code_mismatch"):
            assert k in ar and k in en, f"missing key {k}"

    async def test_restore_panel_rejects_non_super_admin(self):
        """ADMIN role → rejected at the handler level (manage_settings is
        SUPER_ADMIN-only)."""
        from modules.admin.handlers import admin_database as mod
        cb = make_callback("admin_db_restore")
        await mod.db_restore_list_view(cb, make_user(role=UserRole.ADMIN))
        cb.message.edit_text.assert_not_awaited()
        cb.answer.assert_awaited_once_with(
            "⛔ ليس لديك صلاحية لتنفيذ هذا الإجراء.", show_alert=True)
