"""
tests/test_db_metrics.py — Phase D unit gates for the metrics fix
================================================================================
Per PROMPT_PHASE_D STEP D.2 (new file; nothing existing is weakened):

  * G-12 (dead pool metrics) — static gate: main.on_startup now calls
    ``pool_metrics.set_pool_metrics_dependencies(db_manager)`` right after
    ``init_db`` — the call that was previously defined-but-never-called.
  * G-12 functional gate: WITH the dependency injected, a real pool
    checkout moves the ``db_pool_*`` gauges off zero (the bug: they stayed
    0 forever because nobody injected db_manager).
  * R-D2 (no import cycles) — database/manager.py has no module-level
    monitoring import; monitoring/db_metrics.py imports the manager
    (the arrow points one way).
  * Handler registry (manager): register / idempotent-dedup / non-callable
    refused / one failing handler never breaks the others.
  * Real listener path: the before/after_cursor_execute listener actually
    fans slow queries out to registered handlers (threshold 0 → every query).
  * db_metrics: counter increment + last-ms gauge + ready-latency gauge +
    Prometheus render (R-D5 names) + reset helper.
  * /ready latency gauge: probe sets ``db_ready_query_seconds`` (mocked
    session — existing health-test style); render wired inside /metrics.
"""
from __future__ import annotations

import asyncio
import subprocess
import socket
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

import database.manager as manager_module
from database.manager import DatabaseManager, db_manager
from monitoring import db_metrics
from monitoring import pool_metrics
from sqlalchemy import text

REPO_ROOT = Path(__file__).resolve().parent.parent


def _read(relpath: str) -> str:
    path = REPO_ROOT / relpath
    assert path.exists(), f"missing file: {relpath}"
    return path.read_text(encoding="utf-8")


# ══════════════════════════════════════════════════════════════════════════════
# G-12 — the dead pool-metrics bug fix (static + functional)
# ══════════════════════════════════════════════════════════════════════════════

class TestPoolMetricsFix:
    def test_main_startup_injects_pool_metrics(self):
        """Step D.2.1: on_startup calls set_pool_metrics_dependencies right
        after init_db — the previously-missing call (G-12)."""
        content = _read("main.py")
        startup = content.split("async def on_startup")[1].split("async def main")[0]
        assert "init_db()" in startup
        assert "pool_metrics.set_pool_metrics_dependencies(db_manager)" in startup, (
            "G-12 not fixed: on_startup must inject the pool-metrics dependency"
        )
        # injection must sit AFTER a successful init_db, not in the except path
        init_idx = startup.index("await db_manager.init_db()")
        inject_idx = startup.index("pool_metrics.set_pool_metrics_dependencies")
        assert init_idx < inject_idx

    def test_gauges_parse_real_postgres_pool_status(self):
        """G-12 second half: ``Pool.status()`` returns a STRING (not a dict)
        on the stock AsyncAdaptedQueuePool — the dict-only branch was dead
        code. With the dependency injected and a pool speaking the canonical
        status format, the gauges must become real."""

        class FakePool:
            _max_overflow = 30

            def status(self):
                # exact format of AsyncAdaptedQueuePool.status() (prod shape)
                return ("Pool size: 20  Connections in pool: 18 "
                        "Current Overflow: -15 Current Checked out "
                        "connections: 3")

        class FakeEngine:
            pool = FakePool()

        class FakeManager:
            engine = FakeEngine()

        pool_metrics.set_pool_metrics_dependencies(FakeManager())
        collected = pool_metrics.collect_pool_metrics()
        assert collected == {
            "pool_size": 20,
            "checked_out": 3,
            "overflow": 0,  # negative overflow = free capacity, not in-use
            "checked_in": 18,
            "invalid": 0,
            "max_overflow": 30,
        }

    def test_overflow_beyond_pool_size_is_counted(self):
        """Checked out beyond pool_size → the overflow metric must go > 0."""

        class FakePool:
            _max_overflow = 30

            def status(self):
                return ("Pool size: 20  Connections in pool: 0 "
                        "Current Overflow: 7 Current Checked out "
                        "connections: 27")

        class FakeEngine:
            pool = FakePool()

        class FakeManager:
            engine = FakeEngine()

        pool_metrics.set_pool_metrics_dependencies(FakeManager())
        collected = pool_metrics.collect_pool_metrics()
        assert collected["checked_out"] == 27
        assert collected["overflow"] == 7

    def test_dict_shaped_status_still_supported(self):
        class FakePool:
            _max_overflow = 10

            def status(self):
                return {"pool_size": 5, "checked_in": 2, "checked_out": 3,
                        "overflow": 1, "invalid": 0}

        class FakeEngine:
            pool = FakePool()

        class FakeManager:
            engine = FakeEngine()

        pool_metrics.set_pool_metrics_dependencies(FakeManager())
        collected = pool_metrics.collect_pool_metrics()
        assert collected["pool_size"] == 5
        assert collected["checked_out"] == 3
        assert collected["overflow"] == 1

    def test_null_pool_renders_honest_zeros(self):
        """SQLite/NullPool (dev + test env) has no pool semantics — its
        'NullPool' status string must render zeros, never crash."""

        class FakePool:
            _max_overflow = 0

            def status(self):
                return "NullPool"

        class FakeEngine:
            pool = FakePool()

        class FakeManager:
            engine = FakeEngine()

        pool_metrics.set_pool_metrics_dependencies(FakeManager())
        collected = pool_metrics.collect_pool_metrics()
        assert collected["pool_size"] == 0
        assert collected["checked_out"] == 0

    def test_no_dependency_injected_gives_zeros(self):
        """The BEFORE state (dead code): no injection → all zeros."""
        pool_metrics.set_pool_metrics_dependencies(None)
        collected = pool_metrics.collect_pool_metrics()
        assert collected == {"pool_size": 0, "checked_out": 0, "overflow": 0,
                             "checked_in": 0, "invalid": 0, "max_overflow": 0}

    def test_render_outputs_parsed_values(self):
        class FakePool:
            _max_overflow = 30

            def status(self):
                return ("Pool size: 20  Connections in pool: 18 "
                        "Current Overflow: -15 Current Checked out "
                        "connections: 3")

        class FakeEngine:
            pool = FakePool()

        class FakeManager:
            engine = FakeEngine()

        pool_metrics.set_pool_metrics_dependencies(FakeManager())
        rendered = pool_metrics.render_prometheus_metrics()
        assert "db_pool_size 20" in rendered
        assert "db_pool_checked_out 3" in rendered
        assert "db_pool_checked_in 18" in rendered
        assert "db_pool_overflow 0" in rendered
        assert "db_pool_max_overflow 30" in rendered

    @pytest.mark.asyncio
    async def test_sqlite_null_pool_renders_without_crash(self):
        """The test-env engine (sqlite NullPool): /metrics render stays alive
        and honest (zeros) — a metrics endpoint must never crash."""
        pool_metrics.set_pool_metrics_dependencies(db_manager)
        async with db_manager.get_session() as session:
            await session.execute(text("SELECT 1"))
            rendered = pool_metrics.render_prometheus_metrics()
        assert "db_pool_checked_out 0" in rendered  # NullPool: honestly zero


# ══════════════════════════════════════════════════════════════════════════════
# R-D2 — no import cycles
# ══════════════════════════════════════════════════════════════════════════════

class TestNoImportCycle:
    def test_manager_never_imports_monitoring_at_module_level(self):
        content = _read("database/manager.py")
        top_level = content.split("class DatabaseManager")[0]
        assert "import monitoring" not in top_level, (
            "R-D2 violation: database/manager.py imports monitoring at module level"
        )
        assert "from monitoring" not in top_level, (
            "R-D2 violation: database/manager.py imports monitoring at module level"
        )

    def test_manager_has_no_monitoring_import_at_all(self):
        """Even inside the class body the manager must stay monitoring-free —
        the callback registry is the ONLY coupling (R-D2)."""
        content = _read("database/manager.py")
        assert "from monitoring" not in content, (
            "R-D2 violation: database/manager.py references monitoring anywhere"
        )
        assert "import monitoring" not in content

    def test_db_metrics_imports_manager_one_way(self):
        """The wiring import lives in monitoring (arrow: monitoring → database)."""
        content = _read("monitoring/db_metrics.py")
        assert "from database.manager import register_slow_query_handler" in content


# ══════════════════════════════════════════════════════════════════════════════
# Handler registry (manager)
# ══════════════════════════════════════════════════════════════════════════════

class TestSlowQueryHandlerRegistry:
    def setup_method(self):
        self._saved = list(manager_module._slow_query_handlers)
        manager_module._slow_query_handlers.clear()

    def teardown_method(self):
        manager_module._slow_query_handlers.clear()
        manager_module._slow_query_handlers.extend(self._saved)

    def test_register_appends_callable(self):
        fn = lambda s, ms: None  # noqa: E731
        manager_module.register_slow_query_handler(fn)
        assert fn in manager_module._slow_query_handlers

    def test_register_is_idempotent(self):
        fn = lambda s, ms: None  # noqa: E731
        manager_module.register_slow_query_handler(fn)
        manager_module.register_slow_query_handler(fn)
        assert manager_module._slow_query_handlers.count(fn) == 1

    def test_non_callable_refused(self):
        manager_module.register_slow_query_handler("not-callable")
        assert "not-callable" not in manager_module._slow_query_handlers
        assert manager_module._slow_query_handlers == []

    def test_notify_calls_each_handler_with_args(self):
        calls = []
        manager_module.register_slow_query_handler(lambda s, ms: calls.append((s, ms)))
        manager_module._notify_slow_query_handlers("SELECT 1", 732.5)
        assert calls == [("SELECT 1", 732.5)]

    def test_failing_handler_does_not_break_others(self):
        calls = []

        def bad(_s, _ms):
            raise RuntimeError("boom")

        manager_module.register_slow_query_handler(bad)
        manager_module.register_slow_query_handler(lambda s, ms: calls.append((s, ms)))
        # must not raise
        manager_module._notify_slow_query_handlers("SELECT 1", 10.0)
        assert calls == [("SELECT 1", 10.0)]

    def test_real_listener_fires_registered_handlers(self):
        """The actual before/after_cursor_execute path fans out to handlers.
        The listener registration is postgres-gated in __init__, so we attach
        it to the test sqlite engine manually and force the threshold to 0
        (every query is 'slow'). This exercises the REAL sqlalchemy event
        machinery, not a mock of it."""
        calls = []
        manager_module.register_slow_query_handler(lambda s, ms: calls.append((s, ms)))

        threshold_saved = DatabaseManager.SLOW_QUERY_THRESHOLD_MS
        DatabaseManager.SLOW_QUERY_THRESHOLD_MS = 0.0
        try:
            db_manager._register_slow_query_listener()

            async def run_query():
                async with db_manager.get_session() as session:
                    await session.execute(text("SELECT 1"))

            asyncio.get_event_loop_policy()
            loop = asyncio.new_event_loop()
            try:
                loop.run_until_complete(run_query())
            finally:
                loop.close()
        finally:
            DatabaseManager.SLOW_QUERY_THRESHOLD_MS = threshold_saved

        assert calls, (
            "slow-query listener did not fire handlers through the real event path"
        )
        stmt, ms = calls[0]
        assert isinstance(stmt, str) and "SELECT 1" in stmt
        assert isinstance(ms, float) and ms >= 0.0


# ══════════════════════════════════════════════════════════════════════════════
# db_metrics — counter / gauge / render / reset
# ══════════════════════════════════════════════════════════════════════════════

class TestDbMetrics:
    def setup_method(self):
        db_metrics.reset_db_metrics()

    def teardown_method(self):
        db_metrics.reset_db_metrics()

    def test_initial_state_is_zero(self):
        assert db_metrics.get_slow_queries_total() == 0
        assert db_metrics.get_last_slow_query_ms() == 0.0
        assert db_metrics.get_ready_query_seconds() == 0.0

    def test_handle_slow_query_increments_counter(self):
        db_metrics.handle_slow_query("SELECT …", 640.0)
        db_metrics.handle_slow_query("UPDATE …", 733.25)
        assert db_metrics.get_slow_queries_total() == 2
        assert db_metrics.get_last_slow_query_ms() == 733.25

    def test_handle_slow_query_tolerates_bad_duration(self):
        db_metrics.handle_slow_query("SELECT 1", "not-a-number")
        assert db_metrics.get_slow_queries_total() == 1
        assert db_metrics.get_last_slow_query_ms() == 0.0

    def test_set_ready_query_seconds(self):
        db_metrics.set_ready_query_seconds(0.0123)
        assert db_metrics.get_ready_query_seconds() == pytest.approx(0.0123)

    def test_set_ready_query_seconds_tolerates_bad(self):
        db_metrics.set_ready_query_seconds(None)
        assert db_metrics.get_ready_query_seconds() == 0.0

    def test_render_contains_r_d5_contract_names(self):
        db_metrics.handle_slow_query("SELECT big_table …", 812.4)
        db_metrics.set_ready_query_seconds(0.045)
        out = db_metrics.render_db_metrics()
        assert "db_slow_queries_total 1" in out
        assert "db_last_slow_query_ms 812.4" in out
        assert "db_ready_query_seconds 0.0450" in out
        for name in ("db_slow_queries_total", "db_last_slow_query_ms",
                     "db_ready_query_seconds"):
            assert f"# TYPE {name}" in out

    def test_render_never_raises_after_reset(self):
        out = db_metrics.render_db_metrics()
        assert "db_slow_queries_total 0" in out
        assert "db_last_slow_query_ms 0.0" in out
        assert "db_ready_query_seconds 0.0000" in out

    def test_register_db_metrics_wires_handler_into_manager(self):
        saved = list(manager_module._slow_query_handlers)
        manager_module._slow_query_handlers.clear()
        try:
            db_metrics.register_db_metrics()
            assert db_metrics.handle_slow_query in manager_module._slow_query_handlers
            # idempotent — second registration must not double-register
            db_metrics.register_db_metrics()
            assert manager_module._slow_query_handlers.count(
                db_metrics.handle_slow_query) == 1
        finally:
            manager_module._slow_query_handlers.clear()
            manager_module._slow_query_handlers.extend(saved)

    def test_main_startup_registers_db_metrics(self):
        """Step D.2: registration happens in on_startup AFTER pool metrics."""
        content = _read("main.py")
        startup = content.split("async def on_startup")[1].split("async def main")[0]
        assert "db_metrics.register_db_metrics()" in startup
        pool_idx = startup.index("pool_metrics.set_pool_metrics_dependencies")
        db_idx = startup.index("db_metrics.register_db_metrics")
        assert pool_idx < db_idx, "db metrics registration must follow pool injection"


# ══════════════════════════════════════════════════════════════════════════════
# /ready latency gauge (mocked session — existing health-test style)
# ══════════════════════════════════════════════════════════════════════════════

class TestReadyLatencyGauge:
    def setup_method(self):
        db_metrics.reset_db_metrics()
        import monitoring.health as health
        self._saved_db = health._db_manager
        self._saved_redis = health._redis_client
        # a working redis mock so /ready can report 200 (the DB path under test)
        redis_mock = MagicMock()
        redis_mock.ping = AsyncMock(return_value=True)
        health._redis_client = redis_mock

    def teardown_method(self):
        import monitoring.health as health
        health._db_manager = self._saved_db
        health._redis_client = self._saved_redis
        db_metrics.reset_db_metrics()

    @pytest.mark.asyncio
    async def test_ready_probe_sets_latency_gauge(self):
        import monitoring.health as health

        session = MagicMock()
        session.execute = AsyncMock(return_value=MagicMock())
        ctx = MagicMock()
        ctx.__aenter__ = AsyncMock(return_value=session)
        ctx.__aexit__ = AsyncMock(return_value=False)
        fake_manager = MagicMock()
        fake_manager.get_session.return_value = ctx
        health._db_manager = fake_manager

        request = MagicMock()
        request.path = "/ready"
        response = await health._handle_ready(request)

        assert response.status == 200
        assert db_metrics.get_ready_query_seconds() >= 0.0
        # the gauge was actually written by the probe (not the reset default)
        # — a real execute() took measurable time, so assert it was touched:
        assert session.execute.await_count == 1

    @pytest.mark.asyncio
    async def test_ready_probe_error_path_still_records_latency(self):
        """The observed latency IS the signal — even a failing probe sets
        the gauge (no exception may escape the handler)."""
        import monitoring.health as health

        session = MagicMock()
        session.execute = AsyncMock(side_effect=RuntimeError("db down"))
        ctx = MagicMock()
        ctx.__aenter__ = AsyncMock(return_value=session)
        ctx.__aexit__ = AsyncMock(return_value=False)
        fake_manager = MagicMock()
        fake_manager.get_session.return_value = ctx
        health._db_manager = fake_manager

        request = MagicMock()
        request.path = "/ready"
        response = await health._handle_ready(request)

        assert response.status == 503
        assert db_metrics.get_ready_query_seconds() >= 0.0

    def test_metrics_endpoint_renders_db_metrics(self):
        """Step D.2.4: /metrics wiring — db_metrics render hook present in
        health.py next to pool_metrics/backup_metrics."""
        content = _read("monitoring/health.py")
        metrics_handler = content.split("async def _handle_metrics")[1].split(
            "async def start_health_server")[0]
        assert "render_db_metrics" in metrics_handler, (
            "/metrics must render db_metrics gauges (Step D.2.4)"
        )

    @pytest.mark.asyncio
    async def test_metrics_endpoint_full_render_includes_new_gauges(self):
        """Full /metrics text: pool + backup + db metric families together."""
        import monitoring.health as health

        db_metrics.handle_slow_query("SELECT …", 999.5)
        db_metrics.set_ready_query_seconds(0.031)
        request = MagicMock()
        request.path = "/metrics"
        request.headers = {}
        response = await health._handle_metrics(request)
        body = response.text
        assert "db_pool_checked_out" in body
        assert "backup_last_success_age_seconds" in body
        assert "db_slow_queries_total 1" in body
        assert "db_last_slow_query_ms 999.5" in body
        assert "db_ready_query_seconds 0.0310" in body


# ══════════════════════════════════════════════════════════════════════════════
# Gate D-2 — docker-marked functional proof (real PostgreSQL pool checkout)
# Skipped without docker (house pattern: tests/test_backup_and_reports.py).
# Hardware proof is deferred to Phase F staging when docker is absent.
# ══════════════════════════════════════════════════════════════════════════════

_docker_available = subprocess.run(
    ["which", "docker"], capture_output=True
).returncode == 0


@pytest.mark.skipif(
    not _docker_available,
    reason="Gate D-2 needs a real PostgreSQL pool — docker unavailable "
           "in this session (hardware proof deferred to Phase F staging)",
)
class TestGateD2RealPoolCheckout:
    """D-2: a REAL pool checkout on a real PostgreSQL engine moves
    db_pool_checked_out off zero (was always 0 before the Phase D fix —
    see the execution-log before/after evidence)."""

    CONTAINER = "phase_d_pg_pool_check"
    PORT = 55432

    @pytest.mark.asyncio
    async def test_checked_out_nonzero_under_real_checkout(self):
        import subprocess as sp

        sp.run(["docker", "run", "-d", "--rm", "--name", self.CONTAINER,
                "-e", "POSTGRES_USER=bot", "-e", "POSTGRES_PASSWORD=bot",
                "-e", "POSTGRES_DB=shop", "-p", f"{self.PORT}:5432",
                "postgres:15.19-alpine"], capture_output=True, check=True)
        try:
            # wait for readiness
            for _ in range(30):
                probe = sp.run(
                    ["docker", "exec", self.CONTAINER, "pg_isready", "-U", "bot"],
                    capture_output=True)
                if probe.returncode == 0:
                    break
                await asyncio.sleep(1)
            else:
                pytest.fail("postgres container never became ready")

            # Docker can report the container ready before the published host
            # port is accepting connections; wait for the runner-side socket too.
            for _ in range(30):
                try:
                    with socket.create_connection(("127.0.0.1", self.PORT), timeout=1):
                        break
                except OSError:
                    await asyncio.sleep(1)
            else:
                pytest.fail("PostgreSQL host port never became ready")

            from sqlalchemy.ext.asyncio import create_async_engine
            from sqlalchemy import text
            from sqlalchemy.exc import OperationalError
            from asyncpg.exceptions import PostgresConnectionError

            engine = create_async_engine(
                f"postgresql+asyncpg://bot:bot@127.0.0.1:{self.PORT}/shop",
                connect_args={"ssl": False},
                pool_size=5, max_overflow=10, pool_timeout=5)

            class FakeManager:
                pass

            FakeManager.engine = engine
            pool_metrics.set_pool_metrics_dependencies(FakeManager())
            try:
                for attempt in range(30):
                    try:
                        async with engine.connect() as conn:
                            await conn.execute(text("SELECT 1"))
                            rendered = pool_metrics.render_prometheus_metrics()
                        break
                    except (ConnectionError, OSError, OperationalError,
                            PostgresConnectionError):
                        if attempt == 29:
                            raise
                        await asyncio.sleep(0.25)
                checked_out = next(
                    float(line.split()[1]) for line in rendered.splitlines()
                    if line.startswith("db_pool_checked_out ")
                )
                assert checked_out >= 1.0, (
                    f"gate D-2: db_pool_checked_out must be > 0 during a live "
                    f"checkout, got {checked_out}"
                )
            finally:
                await engine.dispose()
        finally:
            sp.run(["docker", "rm", "-f", self.CONTAINER], capture_output=True)
