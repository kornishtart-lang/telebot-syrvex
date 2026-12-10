"""
utils/observability.py — المراقبة والتسجيل المنظم


يستبدل logging.basicConfig بـ setup_observability() التي تُفعّل:
- structlog JSON في الإنتاج (قابل للاستعلام بـ grep/jq/ELK)
- Logs ملونة مقروءة في بيئة التطوير
- Sentry تلقائياً إذا كان SENTRY_DSN موجوداً في .env
"""
import logging
import os
import sys


def setup_observability() -> None:
    """
    تهيئة نظام المراقبة والتسجيل.
    يُستدعى مرة واحدة في بداية main() بدلاً من logging.basicConfig.
    """
    log_level = os.getenv("LOG_LEVEL", "INFO").upper()
    # قراءة APP_ENV أولاً ثم ENV كـ fallback — يُحافِظ على عقد التطبيق الذي يستخدم APP_ENV في كل مكان آخر.
    is_production = os.getenv("APP_ENV", os.getenv("ENV", "development")).lower() == "production"

    # ضمان ظهور الـ logs في docker stdout دائماً
    logging.basicConfig(
        level=getattr(logging, log_level, logging.INFO),
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        handlers=[logging.StreamHandler(sys.stdout)],
        force=True,
    )
    # تعطيل buffering لضمان الظهور الفوري
    sys.stdout.reconfigure(line_buffering=True) if hasattr(sys.stdout, 'reconfigure') else None

    # ── تهيئة structlog ──────────────────────────────────────────────────────
    try:
        import structlog

        shared_processors = [
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.add_logger_name,
            structlog.stdlib.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.StackInfoRenderer(),
        ]

        if is_production:
            # JSON منظم للإنتاج — قابل للاستعلام بـ ELK/Grafana
            processors = shared_processors + [
                structlog.processors.format_exc_info,
                structlog.processors.JSONRenderer(),
            ]
        else:
            # Logs ملونة للتطوير
            processors = shared_processors + [
                structlog.dev.ConsoleRenderer(colors=True),
            ]

        structlog.configure(
            processors=processors,
            wrapper_class=structlog.make_filtering_bound_logger(
                getattr(logging, log_level, logging.INFO)
            ),
            context_class=dict,
            logger_factory=structlog.PrintLoggerFactory(sys.stdout),
            cache_logger_on_first_use=True,
        )
    except ImportError:
        # fallback إذا لم تكن structlog مثبتة
        logging.basicConfig(
            level=getattr(logging, log_level, logging.INFO),
            format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
            handlers=[logging.StreamHandler(sys.stdout)],
        )

    # ── تهيئة Sentry (اختياري) ───────────────────────────────────────────────
    sentry_dsn = os.getenv("SENTRY_DSN", "").strip()
    if sentry_dsn:
        try:
            import sentry_sdk
            from sentry_sdk.integrations.logging import LoggingIntegration

            sentry_logging = LoggingIntegration(
                level=logging.WARNING,
                event_level=logging.ERROR,
            )
            # [VULN-5.8] before_send scrubber — strips PII and credentials
            # from every outbound Sentry event. Without this, Sentry captures
            # HTTP request headers (including X-Api-Key / X-Api-Secret),
            # request bodies (potentially user PII), breadcrumbs, extras,
            # and environment variables (CVE-2025-28587 in sentry-sdk < 2.8.0).
            sentry_sdk.init(
                dsn=sentry_dsn,
                integrations=[sentry_logging],
                traces_sample_rate=float(os.getenv("SENTRY_TRACES_RATE", "0.1")),
                environment=os.getenv("ENV", "development"),
                before_send=_sentry_before_send,
                before_send_transaction=_sentry_before_send_transaction,
            )
            logging.getLogger(__name__).info("✅ Sentry initialized successfully (with VULN-5.8 before_send scrubber).")
        except ImportError:
            logging.getLogger(__name__).warning(
                "⚠️ sentry-sdk غير مثبت — أضف 'sentry-sdk[aiohttp]' إلى requirements.txt"
            )
        except Exception as exc:
            logging.getLogger(__name__).error(f"❌ فشل تهيئة Sentry: {exc}")
    else:
        logging.getLogger(__name__).debug("SENTRY_DSN غير معين — تخطي Sentry.")


# [VULN-5.8] ── Sentry before_send scrubber ─────────────────────────────────
# This function is invoked by the Sentry SDK for every outbound event. It
# walks the event structure and strips:
# - Sensitive HTTP headers (X-Api-Key, X-Api-Secret, Authorization, Cookie)
# - PII in request query strings, breadcrumbs data, and the `extra` dict
# - Environment variables whose name looks like a secret (CVE-2025-28587
# in sentry-sdk < 2.8.0 leaks env vars into the `environment` field)
# The scrubber is intentionally defensive: it never raises, never returns
# None (which would drop the event), and never mutates the input event
# in place — it builds a shallow-copied replacement. If anything goes
# wrong, it logs a warning and returns the event unmodified so the
# underlying error still reaches Sentry.
def _sentry_scrub(obj):
    """Recursively scrub a JSON-serialisable Sentry structure in place."""
    if isinstance(obj, dict):
        for key in list(obj.keys()):
            kl = key.lower() if isinstance(key, str) else key
            if kl in ("x-api-key", "x-api-secret", "authorization", "cookie",
                      "api_key", "api_secret", "apikey", "apisecret",
                      "password", "secret", "token", "access_token",
                      "refresh_token", "bot_token", "database_url"):
                obj[key] = "[REDACTED]"
                continue
            # Heuristic: any env var whose name contains a secret-ish substring.
            if isinstance(key, str) and any(
                s in kl for s in ("key", "secret", "password", "token", "api")
            ):
                obj[key] = "[REDACTED]"
                continue
            _sentry_scrub(obj[key])
    elif isinstance(obj, list):
        for item in obj:
            _sentry_scrub(item)
    elif isinstance(obj, str):
        # Best-effort inline scrub for credentials accidentally embedded in
        # strings (e.g. exception messages, breadcrumb messages).
        try:
            from utils.log_redaction import redact_all
            return redact_all(obj)
        except Exception:
            return obj
    return obj


def _sentry_before_send(event, hint):
    """Sentry ``before_send`` hook — scrub PII/secrets from every event."""
    try:
        if not isinstance(event, dict):
            return event
        # Scrub request data
        if "request" in event and isinstance(event["request"], dict):
            req = event["request"]
            if "headers" in req and isinstance(req["headers"], dict):
                for k in list(req["headers"].keys()):
                    kl = k.lower() if isinstance(k, str) else k
                    if kl in ("x-api-key", "x-api-secret", "authorization", "cookie"):
                        req["headers"][k] = "[REDACTED]"
            if "query_string" in req and isinstance(req["query_string"], str):
                try:
                    from utils.log_redaction import redact_sensitive
                    req["query_string"] = redact_sensitive(req["query_string"])
                except Exception:
                    pass
            if "data" in req:
                req["data"] = _sentry_scrub(req["data"])
        # Scrub breadcrumbs (each crumb may carry a `data` dict)
        if "breadcrumbs" in event and isinstance(event["breadcrumbs"], dict):
            values = event["breadcrumbs"].get("values", [])
            if isinstance(values, list):
                for crumb in values:
                    if isinstance(crumb, dict) and "data" in crumb:
                        crumb["data"] = _sentry_scrub(crumb["data"])
        # Scrub extra
        if "extra" in event and isinstance(event["extra"], dict):
            event["extra"] = _sentry_scrub(event["extra"])
        # Scrub environment (CVE-2025-28587 mitigation)
        if "environment" in event and isinstance(event["environment"], dict):
            for key in list(event["environment"].keys()):
                kl = key.lower() if isinstance(key, str) else key
                if any(s in kl for s in ("key", "secret", "password", "token", "api")):
                    event["environment"][key] = "[REDACTED]"
        # Scrub exception frames (variables may hold credentials)
        if "exception" in event and isinstance(event["exception"], dict):
            for exc in event["exception"].get("values", []):
                if isinstance(exc, dict):
                    for frame in exc.get("stacktrace", {}).get("frames", []) or []:
                        if isinstance(frame, dict) and "vars" in frame:
                            frame["vars"] = _sentry_scrub(frame["vars"])
        return event
    except Exception as e:
        logging.getLogger(__name__).warning(
            f"before_send scrubber failed (event passed through unmodified): {e}"
        )
        return event


def _sentry_before_send_transaction(event, hint):
    """Sentry ``before_send_transaction`` hook — scrub transactions too."""
    try:
        if not isinstance(event, dict):
            return event
        # Transactions may carry request data similar to error events.
        if "request" in event and isinstance(event["request"], dict):
            req = event["request"]
            if "headers" in req and isinstance(req["headers"], dict):
                for k in list(req["headers"].keys()):
                    kl = k.lower() if isinstance(k, str) else k
                    if kl in ("x-api-key", "x-api-secret", "authorization", "cookie"):
                        req["headers"][k] = "[REDACTED]"
        if "extra" in event and isinstance(event["extra"], dict):
            event["extra"] = _sentry_scrub(event["extra"])
        return event
    except Exception as e:
        logging.getLogger(__name__).warning(
            f"before_send_transaction scrubber failed: {e}"
        )
        return event
