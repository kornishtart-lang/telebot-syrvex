"""
monitoring/db_metrics.py — [Phase D / PLAN_V3 §Step D.2]
[V4 Phase E / PLAN_V4 §Step E.2] rolling 24h slow-query window added for the
daily digest (get_slow_queries_24h) — the Prometheus contract (R-D5) is
untouched: db_slow_queries_total still counts since start.
Slow-query counter + ready-latency gauge for Prometheus.

Closes G-13 (query-latency metrics: slow queries previously only hit
``logger.warning``) and exports the new gauges next to pool_metrics inside the
existing auth-protected ``/metrics`` endpoint (no new endpoint; VULN-6.13
auth unchanged).

R-D2 (no import cycles): ``database/manager.py`` must NOT import monitoring
at module level. The slow-query hook is a *callback registry* living in the
manager; this module registers its handler from the bot side
(``register_db_metrics`` — called by ``main.on_startup`` AFTER the pool
metrics injection), so the dependency arrow always points monitoring →
database, never the other way.

Metric names are a contract (R-D5) — consumed by dashboards, the watchdog,
the admin panel (Phase E) and QA scripts (Phase F):

  * ``db_slow_queries_total``   — counter: slow queries observed since start
  * ``db_last_slow_query_ms``   — gauge: duration of the most recent slow query
  * ``db_ready_query_seconds``  — gauge: last /ready SELECT 1 probe latency

Design mirrors monitoring/pool_metrics.py / backup_metrics.py: module-level
state, plain functions, and a render hook that never raises — a metrics
glitch must never take the /metrics endpoint down.
"""
from __future__ import annotations

import logging
import time
from collections import deque
from typing import Deque, List

logger = logging.getLogger(__name__)

# ── module state (single-writer: manager listener → handle_slow_query;
# /ready probe → set_ready_query_seconds) ────────────────────────────────────
_slow_queries_total: int = 0
_last_slow_query_ms: float = 0.0
_last_ready_query_seconds: float = 0.0

# [V4 Phase E / PLAN_V4 §Step E.2] rolling 24h window for the daily digest's
# "slow queries (24h)" line. The Phase-D counter above counts since start;
# on a stable deployment it only ever grows, which would mislead a DAILY
# digest. Pure in-memory (R-E1: no persistence, no queries — same tradeoff
# as the watchdog's 24h alert counter; a restart loses the window, which is
# acceptable for an informational digest line).
SLOW_QUERY_WINDOW_S = 24 * 3600.0
_slow_query_event_times: Deque[float] = deque()


# ── write path ───────────────────────────────────────────────────────────────

def handle_slow_query(statement_preview: str, duration_ms: float) -> None:
    """Slow-query callback — registered into ``database.manager`` by
    ``register_db_metrics()`` and invoked by the manager's
    before/after_cursor_execute listener whenever a query exceeds the
    ``DB_SLOW_QUERY_MS`` threshold.

    Never raises (the manager guards each call too — defense in depth: one
    bad observer must not break the slow-query logging path).
    """
    global _slow_queries_total, _last_slow_query_ms
    _slow_queries_total += 1
    _slow_query_event_times.append(time.time())
    logger.debug("[DB-METRICS] slow query counted (%.1fms): %s",
                 duration_ms, statement_preview)
    try:
        _last_slow_query_ms = float(duration_ms)
    except (TypeError, ValueError):
        _last_slow_query_ms = 0.0


def set_ready_query_seconds(seconds: float) -> None:
    """Record the latest /ready DB probe latency (one sample per probe —
    a gauge, no histogram). Called from monitoring/health.py."""
    global _last_ready_query_seconds
    try:
        _last_ready_query_seconds = float(seconds)
    except (TypeError, ValueError):
        _last_ready_query_seconds = 0.0


# ── read path (watchdog / admin panel / tests) ──────────────────────────────

def get_slow_queries_total() -> int:
    return _slow_queries_total


def get_last_slow_query_ms() -> float:
    return _last_slow_query_ms


def get_ready_query_seconds() -> float:
    return _last_ready_query_seconds


def get_slow_queries_24h(now: float | None = None) -> int:
    """[Phase E] Count of slow queries in the last 24 h (lazy-pruned).

    The since-start total (``get_slow_queries_total``) stays untouched —
    Prometheus consumers keep their exact metric contract (R-D5).
    """
    _now = time.time() if now is None else now
    cutoff = _now - SLOW_QUERY_WINDOW_S
    while _slow_query_event_times and _slow_query_event_times[0] <= cutoff:
        _slow_query_event_times.popleft()
    return len(_slow_query_event_times)


def reset_db_metrics() -> None:
    """Test helper — restore the pristine zero state."""
    global _slow_queries_total, _last_slow_query_ms, _last_ready_query_seconds
    _slow_queries_total = 0
    _last_slow_query_ms = 0.0
    _last_ready_query_seconds = 0.0
    _slow_query_event_times.clear()


# ── wiring (R-D2: the monitoring → database import lives HERE) ──────────────

def register_db_metrics() -> None:
    """Register the slow-query handler into database.manager's callback
    registry. Called from ``main.on_startup`` right after
    ``pool_metrics.set_pool_metrics_dependencies`` (PLAN_V3 §Step D.2).

    Idempotent: a double registration (e.g. tests re-running on_startup)
    never double-counts — the manager's registry de-dupes by identity.
    """
    from database.manager import register_slow_query_handler

    register_slow_query_handler(handle_slow_query)
    logger.debug("[DB-METRICS] slow-query handler registered into manager.")


# ── render (Prometheus text format; never raises) ───────────────────────────

def render_db_metrics() -> str:
    """Render the Phase D gauges in Prometheus text format.

    Wired into ``/metrics`` by monitoring/health.py next to pool_metrics —
    same contract: this function must never raise.
    """
    lines: List[str] = []
    lines.append("# HELP db_slow_queries_total Slow queries observed since bot start (threshold: DB_SLOW_QUERY_MS)")
    lines.append("# TYPE db_slow_queries_total counter")
    lines.append(f"db_slow_queries_total {_slow_queries_total}")
    lines.append("# HELP db_last_slow_query_ms Duration in ms of the most recent slow query")
    lines.append("# TYPE db_last_slow_query_ms gauge")
    lines.append(f"db_last_slow_query_ms {_last_slow_query_ms:.1f}")
    lines.append("# HELP db_ready_query_seconds Last /ready DB SELECT 1 probe latency in seconds")
    lines.append("# TYPE db_ready_query_seconds gauge")
    lines.append(f"db_ready_query_seconds {_last_ready_query_seconds:.4f}")
    return "\n".join(lines) + "\n"
