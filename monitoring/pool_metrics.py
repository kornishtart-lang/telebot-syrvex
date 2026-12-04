"""
monitoring/pool_metrics.py — connection pool
monitoring + sync metrics لـ Prometheus.

يُقدِّم دوال لجمع metrics عن:
  - SQLAlchemy connection pool (checked-out, overflow, size, checked-in).
  - notify_admins counters (total + failed per priority) من notification_service.
  - DOC 04 cron job metrics (sync_active_proxies, auto_extend, notify_expiring).

يُستدعى من monitoring/health.py::start_health_server عبر endpoint /metrics.
"""
import logging
import re
from typing import Dict, Any, List

logger = logging.getLogger(__name__)

# مرجع global لـ db_manager (يُحقَن من main.py عبر set_dependencies).
_db_manager = None


def set_pool_metrics_dependencies(db_manager) -> None:
    """يُستدعى من main() لتمرير مرجع db_manager."""
    global _db_manager
    _db_manager = db_manager


def _safe_getattr(obj: Any, attr: str, default: Any = None) -> Any:
    """getattr آمن — يُرجع default لو attr غير موجود أو يُطلق استثناء."""
    try:
        return getattr(obj, attr, default)
    except Exception:
        return default


# [Phase D / G-12 second half] Canonical SQLAlchemy Pool.status() string:
#   "Pool size: 20  Connections in pool: 3 Current Overflow: -17
#    Current Checked out connections: 0"
# Stable public format (sqlalchemy/pool/impl.py QueuePool.status()) — parsed
# defensively: any mismatch returns None and the caller keeps zeros.
_POOL_STATUS_RE = re.compile(
    r"Pool size:\s*(\d+)\s+Connections in pool:\s*(\d+)\s+"
    r"Current Overflow:\s*(-?\d+)\s+Current Checked out connections:\s*(\d+)"
)


def _parse_pool_status_string(status: str) -> Any:
    """يحلّ نص ``Pool.status()`` القانوني إلى dict metrics.

    Returns:
        dict {pool_size, checked_in, checked_out, overflow} أو None لو النص
        لا يطابق الصيغة (مثل "NullPool" — بلا pool semantics).
    """
    match = _POOL_STATUS_RE.search(status)
    if match is None:
        return None
    pool_size, checked_in, overflow_raw, checked_out = (
        int(g) for g in match.groups()
    )
    return {
        "pool_size": pool_size,
        "checked_in": checked_in,
        "checked_out": checked_out,
        # overflow() is negative while the pool still has free capacity — the
        # metric counts connections BEYOND pool_size actually in use.
        "overflow": max(0, overflow_raw),
    }


def collect_pool_metrics() -> Dict[str, Any]:
    """يجمع connection pool metrics من SQLAlchemy engine.

    [Phase D / G-12 second half] ``Pool.status()`` returns a STRING on every
    stock SQLAlchemy pool (``"Pool size: 20  Connections in pool: 0 Current
    Overflow: -20 Current Checked out connections: 0"``) — the previous
    dict-only branch was dead code, so the gauges rendered 0 even WITH the
    dependency injected. The parser below accepts both shapes: the canonical
    status string (dict-shaped statuses from custom pool classes still work)
    and the individual ``size()/checkedin()/checkedout()/overflow()`` methods
    as a last resort. ``NullPool`` (SQLite dev/test) has no pool semantics —
    its "NullPool" status string honestly renders as zeros.

    Returns:
        dict يحوي:
          - pool_size (int): الحجم الثابت للـ pool.
          - checked_out (int): connections قيد الاستخدام حالياً.
          - overflow (int): connections إضافية فوق pool_size (مقيدة بـ 0).
          - checked_in (int): connections متاحة في الـ pool.
          - invalid (int): connections invalidated.
          - max_overflow (int): الحد الأقصى للـ overflow.
    """
    metrics: Dict[str, Any] = {
        "pool_size": 0,
        "checked_out": 0,
        "overflow": 0,
        "checked_in": 0,
        "invalid": 0,
        "max_overflow": 0,
    }
    if _db_manager is None:
        return metrics
    try:
        engine = _safe_getattr(_db_manager, "engine")
        if engine is None:
            return metrics
        # SQLAlchemy async engine يكشف pool عبر engine.pool.
        pool = _safe_getattr(engine, "pool")
        if pool is None:
            return metrics
        # AsyncAdaptedQueuePool status().
        status = _safe_getattr(pool, "status", None)
        if callable(status):
            try:
                s = pool.status()
                if isinstance(s, dict):
                    # dict-shaped status (custom pool classes / future SQLAlchemy)
                    metrics["pool_size"] = int(s.get("pool_size", 0))
                    metrics["checked_in"] = int(s.get("checked_in", 0))
                    metrics["checked_out"] = int(s.get("checked_out", 0))
                    metrics["overflow"] = max(0, int(s.get("overflow", 0)))
                    metrics["invalid"] = int(s.get("invalid", 0))
                elif isinstance(s, str):
                    # Canonical SQLAlchemy Pool.status() string — this is what
                    # AsyncAdaptedQueuePool (PostgreSQL prod) actually returns.
                    parsed = _parse_pool_status_string(s)
                    if parsed is not None:
                        metrics.update(parsed)
            except Exception as e:
                logger.debug(f"pool.status() failed: {e}")
        # Fallback: individual accessor methods (present on QueuePool family;
        # harmless no-ops when the string parse already filled real values —
        # only fill ZEROS, never overwrite a parsed non-zero value).
        if metrics["pool_size"] == 0:
            size_fn = _safe_getattr(pool, "size", None)
            if callable(size_fn):
                try:
                    metrics["pool_size"] = int(size_fn())
                except Exception as e:
                    logger.debug(f"pool.size() failed: {e}")
        if metrics["checked_out"] == 0:
            co_fn = _safe_getattr(pool, "checkedout", None)
            if callable(co_fn):
                try:
                    metrics["checked_out"] = int(co_fn())
                except Exception as e:
                    logger.debug(f"pool.checkedout() failed: {e}")
        if metrics["checked_in"] == 0:
            ci_fn = _safe_getattr(pool, "checkedin", None)
            if callable(ci_fn):
                try:
                    metrics["checked_in"] = int(ci_fn())
                except Exception as e:
                    logger.debug(f"pool.checkedin() failed: {e}")
        if metrics["overflow"] == 0:
            ov_fn = _safe_getattr(pool, "overflow", None)
            if callable(ov_fn):
                try:
                    # overflow() is negative while the pool has free capacity —
                    # the metric counts connections BEYOND pool_size in use.
                    metrics["overflow"] = max(0, int(ov_fn()))
                except Exception as e:
                    logger.debug(f"pool.overflow() failed: {e}")
        # max_overflow من pool._pool أو engine args.
        metrics["max_overflow"] = int(_safe_getattr(pool, "_max_overflow", 0) or 0)
        return metrics
    except Exception as e:
        logger.debug(f"collect_pool_metrics error: {e}")
        return metrics


def collect_notify_admins_metrics() -> Dict[str, Dict[str, int]]:
    """يجمع notify_admins metrics من notification_service.

    Returns:
        dict: {"total": {priority: count}, "failed": {priority: count}}
    """
    try:
        from services.notification_service import get_notify_admins_metrics
        return get_notify_admins_metrics()
    except Exception as e:
        logger.debug(f"collect_notify_admins_metrics error: {e}")
        return {"total": {}, "failed": {}}


def render_prometheus_metrics() -> str:
    """يُولِّد Prometheus-formatted metrics text.

    يُستدعى من /metrics endpoint في monitoring/health.py. يُضيف metrics جديدة
    لـ connection pool + notify_admins دون لمس الـ metrics الموجودة.
    """
    lines: List[str] = []
    # ── Connection pool metrics ──
    pool = collect_pool_metrics()
    lines.append("# HELP db_pool_size Configured pool size (固定)")
    lines.append("# TYPE db_pool_size gauge")
    lines.append(f"db_pool_size {pool['pool_size']}")
    lines.append("# HELP db_pool_max_overflow Configured max overflow")
    lines.append("# TYPE db_pool_max_overflow gauge")
    lines.append(f"db_pool_max_overflow {pool['max_overflow']}")
    lines.append("# HELP db_pool_checked_out Connections currently in use")
    lines.append("# TYPE db_pool_checked_out gauge")
    lines.append(f"db_pool_checked_out {pool['checked_out']}")
    lines.append("# HELP db_pool_overflow Connections over pool_size in use")
    lines.append("# TYPE db_pool_overflow gauge")
    lines.append(f"db_pool_overflow {pool['overflow']}")
    lines.append("# HELP db_pool_checked_in Connections available in pool")
    lines.append("# TYPE db_pool_checked_in gauge")
    lines.append(f"db_pool_checked_in {pool['checked_in']}")
    lines.append("# HELP db_pool_invalid Invalidated connections count")
    lines.append("# TYPE db_pool_invalid gauge")
    lines.append(f"db_pool_invalid {pool['invalid']}")

    # ── notify_admins metrics ──
    notif = collect_notify_admins_metrics()
    lines.append("# HELP notify_admins_total Total notify_admins calls per priority")
    lines.append("# TYPE notify_admins_total counter")
    for prio, count in notif.get("total", {}).items():
        lines.append(f'notify_admins_total{{priority="{prio}"}} {count}')
    lines.append("# HELP notify_admins_failed_total Failed notify_admins sends per priority")
    lines.append("# TYPE notify_admins_failed_total counter")
    for prio, count in notif.get("failed", {}).items():
        lines.append(f'notify_admins_failed_total{{priority="{prio}"}} {count}')

    return "\n".join(lines) + "\n"
