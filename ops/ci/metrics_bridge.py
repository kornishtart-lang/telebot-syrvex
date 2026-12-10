#!/usr/bin/env python3
"""ops/ci/metrics_bridge.py — [V4 Phase F / PLAN_V4 / ADR-0021]

CI-only Prometheus metrics bridge for the staging stack.

WHY IT EXISTS
-------------
``backup_last_success_timestamp`` and its siblings are normally exposed by the
BOT's auth-protected /metrics endpoint (monitoring/health.py, VULN-6.13) —
prometheus.yml's ``telegram_bot`` job scrapes ``bot:8080``. The CI staging
stack EXCLUDES the bot (ADR-0021: fake-token polling noise would poison the
log-scan gate), so this bridge keeps the metric flowing WITHOUT a bot:

  * it serves ``render_backup_metrics()`` — the REAL production render path
    (monitoring/backup_metrics.py) reading the sidecar's secret-free state
    files on the read-only /backups mount — identical metric semantics;
  * it runs on :8080 with the compose network ALIAS ``bot``, so the UNCHANGED
    monitoring/prometheus.yml scrape job keeps working (no CI prometheus
    config fork);
  * it starts NO aiogram client, makes NO Telegram calls, polls nothing —
    the ADR-0021 noise rationale is preserved.

Security posture (deliberate, documented): this is a CI-only, throwaway,
in-network process serving ALREADY-PUBLIC gauges (R11: state files carry
names/sizes/timestamps only). It is unauthenticated BY DESIGN and must never
run in production. The production bot's VULN-6.13 /metrics auth is untouched.

Run (compose service `metrics` in docker-compose.ci.yml):
    python /ci/metrics_bridge.py     # PYTHONPATH is preset by the compose
                                     # service to the app image's WORKDIR;
                                     # /backups is mounted read-only
"""
from __future__ import annotations

import sys

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# The REAL production render path — the import resolves because the compose
# service presets PYTHONPATH to the app image's WORKDIR. If this import
# fails the bridge
# serves an explicit error metric instead of crashing (a dead bridge must be
# VISIBLE in prometheus, not silent — same philosophy as the gauges).
try:
    from monitoring.backup_metrics import render_backup_metrics

    _RENDER_OK = True
except Exception as exc:  # pragma: no cover - import-failure path
    _RENDER_OK = False
    _IMPORT_ERROR = f"metrics_bridge import failed: {exc}"
    render_backup_metrics = None  # type: ignore[assignment]


class _BridgeHandler(BaseHTTPRequestHandler):
    """Minimal GET /metrics + /health handler. Per-request access logs are
    silenced (the staging log-scan gate greps for ERROR — a chatty bridge
    would add noise, not signal)."""

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        path = self.path.split("?", 1)[0]
        if path == "/metrics":
            self._serve_metrics()
        elif path == "/health":
            body = b'{"status":"ci-metrics-bridge","deployment_id":"ci-staging"}\n'
            self._respond(200, body, "application/json")
        else:
            self._respond(404, b"not found\n", "text/plain")

    def _serve_metrics(self) -> None:
        try:
            if _RENDER_OK and render_backup_metrics is not None:
                body = render_backup_metrics().encode("utf-8")
            else:  # import failed — render an explicit zero/error surface
                body = (
                    "# HELP metrics_bridge_up bridge render availability\n"
                    "# TYPE metrics_bridge_up gauge\n"
                    "metrics_bridge_up 0\n"
                ).encode("utf-8")
        except Exception as exc:  # never let /metrics 500 (house rule)
            body = (
                f"# metrics_bridge render error: {exc}\n"
                "metrics_bridge_up 0\n"
            ).encode("utf-8")
        self._respond(200, body, "text/plain; version=0.0.4; charset=utf-8")

    def _respond(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return  # silence per-request logs


def main() -> int:
    port = 8080
    server = ThreadingHTTPServer(("0.0.0.0", port), _BridgeHandler)
    print(f"[ci-metrics-bridge] listening on :{port} (/metrics /health)", flush=True)
    if not _RENDER_OK:
        print(f"[ci-metrics-bridge] WARNING: {_IMPORT_ERROR}", file=sys.stderr, flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
