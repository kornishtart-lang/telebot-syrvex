"""G0fix6 — Prometheus scrape auth regression tests.

Root cause (G0 acceptance, fresh deployment g0-test): the bot's /metrics
requires the shared HEALTH_API_KEY (VULN-6.13), but monitoring/prometheus.yml
never authenticated its scrape — the telegram_bot target went 401 DOWN the
moment a production-mode deployment generated a key. Prometheus is pinned at
prom/prometheus:v2.54.0 (VULN-6.9), which cannot send custom scrape headers
(http_headers only exists in 3.x), so the fix transports the SAME key as
Authorization: Bearer (RFC 6750), rendered into prometheus.yml at deploy time
by ops/provision/new_deployment.sh.
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


# ── static guards: the scrape config must authenticate ──────────────────────

class TestPrometheusScrapeAuthConfig:
    def test_telegram_bot_job_has_authorization_block(self):
        content = _read("monitoring/prometheus.yml")
        assert "authorization:" in content, (
            "G0fix6: telegram_bot scrape has no authorization block — "
            "the target will 401 in production (VULN-6.13)"
        )
        assert "type: Bearer" in content

    def test_repo_template_uses_placeholder_not_secret(self):
        """The repo/release template must stay secret-free — only
        new_deployment.sh renders the real key into the deployed copy."""
        content = _read("monitoring/prometheus.yml")
        assert "credentials: __HEALTH_API_KEY__" in content, (
            "G0fix6: expected the __HEALTH_API_KEY__ placeholder in the template"
        )

    def test_health_py_accepts_bearer_transport(self):
        content = _read("monitoring/health.py")
        assert "_extract_health_key" in content, (
            "G0fix6: health.py must extract the key via _extract_health_key"
        )
        assert 'startswith("bearer ")' in content
        assert "X-Health-API-Key" in content, (
            "VULN-6.13: X-Health-API-Key must stay supported (runbooks/curl)"
        )
        assert "hmac.compare_digest" in content

    def test_new_deployment_renders_the_key(self):
        content = _read("ops/provision/new_deployment.sh")
        assert "s|__HEALTH_API_KEY__|" in content, (
            "G0fix6: new_deployment.sh must render the scrape key at deploy time"
        )
        assert "grep -q '__HEALTH_API_KEY__'" in content, (
            "G0fix6: render must fail fast if the placeholder survives"
        )


# ── functional: the middleware honours both transports ──────────────────────

class TestAuthMiddlewareBothTransports:
    @pytest.mark.asyncio
    async def test_metrics_auth_matrix(self, monkeypatch):
        from aiohttp import web
        from aiohttp.test_utils import TestServer

        from monitoring.health import _auth_middleware

        monkeypatch.setenv("HEALTH_API_KEY", "k-g0fix6-test")
        monkeypatch.delenv("ENVIRONMENT", raising=False)
        monkeypatch.delenv("APP_ENV", raising=False)

        async def metrics_stub(request):
            return web.Response(text="# mock metrics\n")

        app = web.Application(middlewares=[_auth_middleware])
        app.router.add_get("/metrics", metrics_stub)
        server = TestServer(app)
        await server.start_server()
        try:
            import aiohttp

            async def get(headers=None):
                async with aiohttp.ClientSession() as sess:
                    async with sess.get(
                        str(server.make_url("/metrics")), headers=headers
                    ) as resp:
                        return resp.status

            assert await get() == 401, "no credentials must be rejected"
            assert await get({"Authorization": "Bearer wrong"}) == 401, (
                "wrong bearer key must be rejected"
            )
            assert await get({"X-Health-API-Key": "k-g0fix6-test"}) == 200, (
                "X-Health-API-Key (runbooks/curl) must keep working"
            )
            assert await get({"Authorization": "Bearer k-g0fix6-test"}) == 200, (
                "G0fix6: prometheus sends Authorization: Bearer — must be accepted"
            )
        finally:
            await server.close()
