"""
monitoring/health.py — نقاط فحص الصحة الحقيقية


خادم aiohttp خفيف يعمل على port 8080 ضمن lifecycle البوت
ويُقدم أربعة endpoints:
  /health  → liveness:   "هل البوت يعمل؟"  (Docker HEALTHCHECK) — PUBLIC
  /ready   → readiness:  "هل DB وRedis متصلان فعلاً؟"        — AUTH REQUIRED (VULN-6.13)
  /metrics → Prometheus format (عدد الطلبات، حالة الـ DB، الذاكرة) — AUTH REQUIRED (VULN-6.13)
  /webhook/{provider_id} → مستقبل webhook شحن عام لكل مزود
                  [PHASE_9/T6 · PHASE_11/MP4] — استراتيجية التوقيع مفوَّضة
                  لمزود المسار (ALU: HMAC-SHA256 على f"{ts}."+الجسم الخام
                  بالسر {provider_id}_secret_key)؛ مسار مزود يسجل عند ضبط
                  رابط الـwebhook الخاص به (aluu توافقياً: ALU_WEBHOOK_URL)
                  (خارج _auth_middleware عمداً؛ لا مسار بلا مزود مسجل)

VULN-6.12: endpoints لا تُسرِّب تفاصيل الأخطاء الداخلية (DB DSN, Redis host:port).
           الاستثناءات تُسجَّل كاملة server-side، ويُعاد generic status فقط.
VULN-6.13: /ready و /metrics يتطلبان هيدر X-Health-API-Key يطابق HEALTH_API_KEY
           (أو Authorization: Bearer بنفس المفتاح — G0fix6 لـ Prometheus
           v2.54.0: لا يدعم هيدرات مخصصة في الـ scrape، فيكون Bearer هو النقل القياسي).
           /health يبقى عاماً لفحوصات load balancer.
           /webhook/aluu ليس داخله أصلاً: الوسيط يبوّب /metrics و/ready فقط،
           فأمن المسار هو توقيع HMAC على البايتات الخام (المواصفة §4) —
           توثيق صريح: [PHASE_9 / T6].
"""
import asyncio
import hmac
import json
import logging
import os
import time
from typing import Optional

logger = logging.getLogger(__name__)

# [PHASE_9 / T6 · PHASE_11 / MP4] مستقبل الـ webhook العام — POST /webhook/{pid}.
# شرط التشغيل (قرار المشغل — poller-only عند الإطلاق): مسار كل مزود لا
# يُسجَّل على التطبيق إلا إذا ضُبط رابط الـwebhook الخاص به ({pid}_webhook_url
# KV؛ ولمزود aluu توافقاً ALU_WEBHOOK_URL env كما كان حرفياً). بدونه يتواجد
# صامتاً ويرد aiohttp 404 لأي نداء خارجي (سلوك صامت مقصود — لا يظن الطرف
# المرسل النطاق ميتاً).
WEBHOOK_PATH = "/webhook/aluu"
#: قالب المسار العام [MP4] — {pid} هو معرف المزود المسجل.
WEBHOOK_PATH_TEMPLATE = "/webhook/{provider_id}"
#: نافذة إعادة الإرسال (المواصفة §4 — 5 دقائق) — قيمة صيغة توقيع ALU
#: (تُستهلك داخل استراتيجية المزود AluuProvider.verify_webhook؛ مثبتة هنا
#: للحفاظ على توثيق المواصفة التاريخي).
WEBHOOK_MAX_SKEW_SECONDS = 300

#: الحالات النهائية التي يتجاهل معها الـ webhook الطلب بهدوء (idempotency).
_WEBHOOK_TERMINAL_ORDER_STATUSES = ("COMPLETED", "REFUNDED", "CANCELLED", "FAILED")


def _webhook_enabled() -> bool:
    """المسار مشروط بـ ALU_WEBHOOK_URL حصراً (خارج نطاق _auth_middleware)."""
    try:
        from config import settings as _settings

        value = getattr(_settings, "ALU_WEBHOOK_URL", "")
        if isinstance(value, str) and value.strip():
            return True
    except Exception:  # pragma: no cover — استيراد settings لا يفشل عملياً
        pass
    return bool(os.getenv("ALU_WEBHOOK_URL", "").strip())


async def _webhook_enabled_for(provider_id: str) -> bool:
    """[PHASE_11/MP4] تفعيل مسار مزود: رابط الـwebhook الخاص به
    ``{pid}_webhook_url`` (KV)؛ ولمزود aluu توافقاً ALU_WEBHOOK_URL env
    (سلوك T6 القائم حرفياً — دون أي قراءة DB)."""
    if provider_id == "aluu" and _webhook_enabled():
        return True
    try:
        from services.settings_service import settings_service

        value = await settings_service.get_setting(
            f"{provider_id}_webhook_url")
        return bool(str(value or "").strip())
    except Exception:
        # DB غير جاهزة — فشل مغلق: المسار لا يسجل (المراقب ضمانة الحسم).
        return False


async def _enabled_webhook_provider_ids() -> list[str]:
    """[MP4] معرفات المزودين المسجلين الذين ضُبط رابط الـwebhook لهم."""
    try:
        from services.providers import get_all_providers
    except Exception:  # pragma: no cover — حرس
        return []
    enabled: list[str] = []
    for pid in get_all_providers():
        if await _webhook_enabled_for(pid):
            enabled.append(pid)
    return enabled


async def _resolve_webhook_secret(provider_id: str = "aluu") -> Optional[str]:
    """[PHASE_11/MP4 — توافق خلفي] سر توقيع الـ webhook يُحل الآن داخل مزوده
    (استراتيجية التوقيع مفوَّضة — AluuProvider._webhook_secret: DB المشفرة
    ``{pid}_secret_key`` ثم env بنفس أولوية مفاتيح المزود، قراءة طازجة لكل
    حدث). هذا المدخل يبقى للعقد القائم ويوجّه لمزوده؛ يعيد None إن لم يتوفر
    سر (المسار يرد 401 دائماً)."""
    try:
        from services.providers import get_provider

        provider = get_provider(provider_id)
    except Exception:  # pragma: no cover — حرس
        return None
    resolver = getattr(provider, "_webhook_secret", None)
    if not callable(resolver):
        return None
    try:
        return await resolver()
    except Exception:  # pragma: no cover — حرس
        return None


def _mask_order_reference(text: str) -> str:
    """تقنيع بيانات اللاعب في سجلات الـ webhook (لا بيانات لاعبين كاملة)."""
    from utils.log_redaction import redact_sensitive

    try:
        return redact_sensitive(text)
    except Exception:  # pragma: no cover — السجل لا يكسر المسار
        return text[:120]


def _webhook_provider_id(request) -> str:
    """[MP4] معرف المزود من مسار الطلب — POST /webhook/{pid} (مسار مسجل
    بمطابقة تامة لكل مزود مفعَّل، فالبادئة هنا كافية وآمنة)."""
    return request.path.removeprefix("/webhook/").strip("/")


async def _handle_provider_webhook(request):
    """[PHASE_9 / T6 · PHASE_11 / MP4] مستقبل webhook عام — POST /webhook/{pid}.

    خارج نطاق _auth_middleware عمداً: الوسيط يبوّب /metrics و/ready فقط،
    فمسار الـwebhook خارج تلقائياً — الأمان هنا توقيع استراتيجية المزود
    (على البايتات الخام) لا HEALTH_API_KEY (VULN-6.13 لا تنطبق على هذا
    المسار).

    [MP4] استراتيجية التوقيع مفوَّضة لمزود المسار حصراً
    (``provider.verify_webhook(headers, raw) -> bool`` — ALU: الصيغة
    الحرفية: نافذة 5 دقائق على X-Webhook-Timestamp ثم HMAC-SHA256 للسر
    على f"{ts}." + الجسم الخام بـ compare_digest؛ السر {pid}_secret_key
    DB المشفرة ثم env). التحقق قبل أي json.loads — على البايتات الخام
    حصراً.

    [MP4 — يغلق N18] فحص هوية الطلب: الطلب يعود لمزود المسار حصراً — حدث
    موقّع صحيحاً من مزود B لطلب مزود A يُتجاهل بهدوء برمز سجل صريح
    (PROVIDER_MISMATCH) بلا أي حسم.

    رد 200 {"success": true} دائماً بعد التوقيع الصحيح (وحتى للطلب غير
    المعروف) خلال <10 ثوانٍ — المزود قد لا يضمن إعادة الإرسال، والمراقب
    الدوري (T7، كل 60 ث) هو ضمانة الحسم لا هذا المسار (تحسين زمني فقط).

    انتبه: توقيع بوابة الكريبتو المستقبلية لـ ALU مختلف — هيدر صغير
    x-webhook-signature على الجسم وحده بلا طابع زمني ولا نقطة فاصلة —
    خارج النطاق الآن ولا يُخلط مع هذا المسار (ملحق ب من أمر المرحلة).
    """
    from aiohttp.web import Response

    def _json(status: int, payload: dict) -> Response:
        return Response(
            text=json.dumps(payload), content_type="application/json",
            status=status)

    pid = _webhook_provider_id(request)
    from services.providers import get_provider
    provider = get_provider(pid)
    if provider is None or not callable(getattr(provider, "verify_webhook", None)):
        # مسار بلا مزود مسجل (تسجيل سابق لمزود حُذف من PROVIDERS) — 404 هادئ.
        logger.warning("[WEBHOOK] مسار %s بلا مزود مسجل — 404",
                       _mask_order_reference(pid))
        return _json(404, {"success": False, "error": "unknown_provider"})

    # ── 1) التوقيع (استراتيجية المزود) على البايتات الخام قبل json.loads ──
    raw = await request.read()
    try:
        signature_ok = await provider.verify_webhook(request.headers, raw)
    except Exception as exc:
        logger.error("[%s-WEBHOOK] فشل استراتيجية التوقيع: %s",
                     _mask_order_reference(pid), exc)
        return _json(401, {"success": False, "error": "invalid_signature"})
    if not signature_ok:
        # صيغة الرفض (طابع/توقيع/سر) تُفصَّل في سجل استراتيجية المزود — هنا
        # رفض موحد بلا تسريب السبب التفصيلي.
        logger.warning(
            "[%s-WEBHOOK] حدث مرفوض (توقيع/طابع/سر) ip=%s",
            _mask_order_reference(pid), request.remote)
        return _json(401, {"success": False, "error": "invalid_signature"})

    # ── 2) جسم سليم؟ — رد 200 دائماً بعد التوقيع الصحيح ──────────────────
    try:
        body = json.loads(raw.decode("utf-8"))
        if not isinstance(body, dict):
            raise ValueError("not an object")
    except Exception:
        # موقّع من المزود لكن الجسم غير مفهوم — 200 بهدوء (لا إعادة إرسال
        # مضمونة).
        logger.warning("[%s-WEBHOOK] جسم غير قابل للتحليل بعد توقيع صالح",
                       _mask_order_reference(pid))
        return _json(200, {"success": True})

    data = body.get("data") if isinstance(body.get("data"), dict) else {}
    # الحالة من data.status حصراً لا من message (الخط الأحمر 6).
    status = str(data.get("status") or "")
    orderid = str(data.get("orderid") or "")

    logger.info(
        "[%s-WEBHOOK] وصل حدث status=%s orderid=%s",
        _mask_order_reference(pid), _mask_order_reference(status),
        _mask_order_reference(orderid))

    # ── 3) Idempotency: طلب منتهٍ أو غير معروف ← 200 بهدوء ──────────────
    order_id: Optional[int] = None
    try:
        # orderid هو partner_orderid المقدس "ORD-{order.id}".
        if orderid.startswith("ORD-"):
            order_id = int(orderid[4:])
    except (TypeError, ValueError):
        order_id = None
    if order_id is None:
        # غير معروف لنا — 200 دائماً (حتى لا يعيد المزود المحاولة عبثاً).
        return _json(200, {"success": True})

    from sqlalchemy import select

    from database.manager import db_manager
    from database.models import Order
    try:
        async with db_manager.get_session() as session:
            order = (await session.execute(
                select(Order).where(Order.id == order_id))
            ).scalar_one_or_none()
            current = str(order.status.value) if order is not None else ""
            order_provider = str(order.provider_code) if order is not None else ""
    except Exception as exc:
        logger.error("[%s-WEBHOOK] فشل قراءة الطلب %s: %s",
                     _mask_order_reference(pid), order_id, exc)
        return _json(200, {"success": True})

    if not current:
        # الطلب غير موجود عندنا — 200 بهدوء.
        return _json(200, {"success": True})

    # ── [MP4 — N18] فحص هوية الطلب: الطلب يعود لمزود المسار حصراً ─────────
    if order_provider != pid:
        logger.warning(
            "[%s-WEBHOOK] PROVIDER_MISMATCH: الطلب %s يعود لمزود %s — حدث "
            "مزود آخر يُتجاهل بهدوء (لا حسم)",
            _mask_order_reference(pid), order_id,
            _mask_order_reference(order_provider))
        return _json(200, {"success": True})

    if current in _WEBHOOK_TERMINAL_ORDER_STATUSES:
        # مكرر لطلب منتهٍ — تجاهل بهدوء (رد 200، لا مسار إنهاء موازٍ).
        logger.info(
            "[%s-WEBHOOK] الطلب %s منتهٍ (%s) — تجاهل المكرر",
            _mask_order_reference(pid), order_id, current)
        return _json(200, {"success": True})

    # ── 4) المعالجة عبر دالة الإنهاء الموحدة (STATE.md §4.7) ─────────────
    # بلا مسار إنهاء موازٍ؛ الحالات النهائية المعروفة فقط تُمرَّر، وغير
    # المعروف داخل finalize يبقى IN_PROGRESS (المراقب يحسم). notify=True مع
    # البوت الحقيقي ليصل الزبونَ إشعارُه — لكن المسار يعمل حتى بلا بوت.
    try:
        from services.provider_dispatch_service import finalize_provider_order
        bot = _get_webhook_bot()
        await finalize_provider_order(
            order_id, status, provider_payload=dict(data), bot=bot,
            notify=bot is not None)
    except Exception as exc:
        # الفشل هنا غير مميت: المراقب الدوري (كل 60 ث) ضمانة الحسم — 200.
        logger.error(
            "[%s-WEBHOOK] فشل إنهاء الطلب %s (%s) — المراقب الدوري يحسم",
            _mask_order_reference(pid), order_id, exc, exc_info=True)
    return _json(200, {"success": True})


def _get_webhook_bot():
    """البوت المشترك للإشعارات من الـ webhook — Singleton الأدمن القائم."""
    try:
        from services.admin_notifier import _get_admin_notifier_bot

        return _get_admin_notifier_bot()
    except Exception:  # pragma: no cover — حرس
        return None


# متغيرات حالة عالمية يُحدّثها البوت
_start_time: float = time.time()
_db_manager = None
_redis_client = None
_health_runner: Optional[object] = None

# VULN-6.13: lazily-loaded API key (read once at request time so env updates take effect
# without restart). Empty string means "no auth required" (development mode).
def _get_health_api_key() -> str:
    return os.getenv("HEALTH_API_KEY", "").strip()


# [V4 Phase E / PLAN_V4 §Step E.1] Deployment identity — display-only metadata
# (never a secret, never a credential — R-E2). Read lazily at request time so
# the same fail-fast validation config.settings performs at boot can never
# wedge a running health endpoint, and so tests (which mock config.settings)
# still see the live values. Defaults: "main" / "".
def _get_deployment_identity() -> dict:
    return {
        "deployment_id": os.getenv("DEPLOYMENT_ID", "main"),
        "customer_label": os.getenv("CUSTOMER_LABEL", ""),
    }


def set_dependencies(db_manager, redis_client) -> None:
    """يُستدعى من main() لتمرير المراجع إلى DB وRedis."""
    global _db_manager, _redis_client
    _db_manager = db_manager
    _redis_client = redis_client


def get_process_uptime_seconds() -> float:
    """[Phase E] Seconds since the bot process started (mirror of the
    /health ``uptime_seconds`` field). Pure read for the daily digest's
    Ops Health section — never raises, 0.0 on a skewed clock."""
    try:
        return max(0.0, time.time() - _start_time)
    except Exception:  # pragma: no cover — defensive, display-only
        return 0.0


# ── VULN-6.13: Auth middleware ───────────────────────────────────────────────
# aiohttp @web.middleware gates /ready and /metrics behind a shared secret.
# /health is left open so Docker HEALTHCHECK and external load balancers can
# probe liveness without credentials. In production, also bind to 127.0.0.1
# (network-level isolation) but defense-in-depth requires API key too.

def _extract_health_key(request) -> str:
    """[G0fix6] اقبل المفتاح عبر X-Health-API-Key أو Authorization: Bearer.

    نفس السرّ (HEALTH_API_KEY) عبر نقلين: الهيدر المخصص (curl / runbooks)،
    وBearer القياسي (RFC 6750) لـ Prometheus — النسخة المثبّتة عندنا
    (prom/prometheus:v2.54.0، VULN-6.9 pin) لا تستطيع إرسال هيدرات مخصصة
    في الـ scrape (http_headers أُضيفت في 3.x فقط). لا سرّ ثانٍ ولا صلاحية جديدة.
    """
    header_value = request.headers.get("X-Health-API-Key", "").strip()
    if header_value:
        return header_value
    authz = request.headers.get("Authorization", "").strip()
    if authz.lower().startswith("bearer "):
        return authz[7:].strip()
    return ""


async def _auth_middleware(app, handler):
    """Require X-Health-API-Key (or Authorization: Bearer) on /metrics and /ready."""
    async def middleware(request):
        path = request.path
        # VULN-6.13: only /health stays public for load balancer probes
        if path in ("/metrics", "/ready"):
            expected = _get_health_api_key()
            provided = _extract_health_key(request)
            if not expected:
                # No API key configured — fail closed in production, allow in dev
                env = os.getenv("ENVIRONMENT", os.getenv("APP_ENV", "development")).lower()
                if env == "production":
                    logger.error(
                        f"/metrics or /ready accessed without HEALTH_API_KEY "
                        f"set in production — refusing (path={path}, ip={request.remote})"
                    )
                    from aiohttp.web import Response
                    return Response(status=503, text="Service misconfigured: HEALTH_API_KEY not set")
                # development: allow but log a warning
                logger.warning(
                    f"{path} accessed without auth in development mode "
                    f"(HEALTH_API_KEY not set)"
                )
            elif not hmac.compare_digest(provided, expected):
                logger.warning(
                    f"{path} accessed with invalid API key (ip={request.remote})"
                )
                from aiohttp.web import Response
                return Response(status=401, text="Unauthorized")
        return await handler(request)
    return middleware


async def _handle_health(request):
    """Liveness: هل العملية تعمل؟ (PUBLIC — VULN-6.13)"""
    try:
        from aiohttp.web import Response
        # [Phase E] identity joins the liveness payload — display-only
        # metadata (R-E2): the operator of N deployments can tell one
        # health probe from another without cross-referencing IPs.
        return Response(
            text=json.dumps({
                "status": "ok",
                "uptime_seconds": int(time.time() - _start_time),
                **_get_deployment_identity(),
            }),
            content_type="application/json",
            status=200,
        )
    except Exception:
        # VULN-6.12: log full error server-side, return generic message
        logger.exception("[MODULE] /health handler crashed")
        from aiohttp.web import Response
        return Response(
            text=json.dumps({"status": "error", "detail": "internal_error"}),
            content_type="application/json",
            status=500,
        )


async def _handle_ready(request):
    """Readiness: هل DB وRedis متصلان؟ (AUTH REQUIRED — VULN-6.13)"""
    try:
        from aiohttp.web import Response

        checks = {}

        # فحص قاعدة البيانات
        if _db_manager:
            try:
                # VULN-6.12: wrap with timeout so a hung DB doesn't stall the endpoint
                # [Phase D / PLAN_V3 §Step D.2] the probe now also MEASURES the
                # SELECT 1 latency and records it as db_ready_query_seconds
                # (one sample per probe — a gauge; set even on the failure paths,
                # the observed latency IS the signal).
                import time as _probe_time
                _t0 = _probe_time.monotonic()
                async with _db_manager.get_session() as session:
                    await asyncio.wait_for(
                        session.execute(__import__("sqlalchemy").text("SELECT 1")),
                        timeout=2.0,
                    )
                _elapsed = _probe_time.monotonic() - _t0
                checks["database"] = "ok"
            except asyncio.TimeoutError:
                # VULN-6.12: do NOT leak that it was a timeout (or what query) — generic
                logger.error("[MODULE] /ready DB check timed out after 2s")
                try:
                    _elapsed = _probe_time.monotonic() - _t0
                except Exception:
                    _elapsed = 0.0
                checks["database"] = "error"
            except Exception as e:
                # VULN-6.12: log full error server-side; return generic "error" only
                logger.error(f"[MODULE] /ready DB check failed: {type(e).__name__}: {e}")
                try:
                    _elapsed = _probe_time.monotonic() - _t0
                except Exception:
                    _elapsed = 0.0
                checks["database"] = "error"
            # [Phase D] record the probe latency (never raises — a metrics
            # glitch must not break the readiness endpoint itself).
            try:
                from monitoring.db_metrics import set_ready_query_seconds
                set_ready_query_seconds(_elapsed)
            except Exception as metrics_e:
                logger.debug(f"set_ready_query_seconds failed: {metrics_e}")
        else:
            checks["database"] = "not_configured"

        # فحص Redis
        if _redis_client:
            try:
                await asyncio.wait_for(_redis_client.ping(), timeout=2.0)
                checks["redis"] = "ok"
            except asyncio.TimeoutError:
                logger.error("[MODULE] /ready Redis check timed out after 2s")
                checks["redis"] = "error"
            except Exception as e:
                logger.error(f"[MODULE] /ready Redis check failed: {type(e).__name__}: {e}")
                checks["redis"] = "error"
        else:
            checks["redis"] = "not_configured"

        all_ok = all(v == "ok" for v in checks.values())
        status_code = 200 if all_ok else 503

        return Response(
            text=json.dumps({"status": "ready" if all_ok else "degraded", "checks": checks}),
            content_type="application/json",
            status=status_code,
        )
    except Exception:
        # VULN-6.12: log full error server-side, return generic message
        logger.exception("[MODULE] /ready handler crashed")
        from aiohttp.web import Response
        return Response(
            text=json.dumps({"status": "error", "detail": "internal_error"}),
            content_type="application/json",
            status=500,
        )


async def _handle_metrics(request):
    """Prometheus metrics بسيطة + connection pool + notify_admins.
    (AUTH REQUIRED — VULN-6.13)"""
    try:
        from aiohttp.web import Response
        import psutil

        uptime = int(time.time() - _start_time)
        pid = os.getpid()
        try:
            proc = psutil.Process(pid)
            mem_mb = proc.memory_info().rss / 1024 / 1024
        except Exception:
            mem_mb = 0

        lines = [
            "# HELP bot_uptime_seconds Total uptime in seconds",
            "# TYPE bot_uptime_seconds gauge",
            f"bot_uptime_seconds {uptime}",
            "# HELP bot_memory_mb RSS memory in MB",
            "# TYPE bot_memory_mb gauge",
            f"bot_memory_mb {mem_mb:.2f}",
        ]

        # أضف connection pool + notify_admins metrics.
        try:
            from monitoring.pool_metrics import render_prometheus_metrics
            lines.append(render_prometheus_metrics().rstrip())
        except Exception as pool_e:
            logger.warning(f"render_prometheus_metrics failed: {pool_e}")

        # [Phase C / PLAN_V3 §Step C.3] backup-subsystem gauges (state registry
        # parsed from the read-only /backups mount). Same pattern as
        # pool_metrics: render hook never raises, missing state files render
        # as zeros (a dead sidecar shows up as a stale/zero gauge, not as a
        # crashed /metrics endpoint). No new endpoint — auth stays VULN-6.13.
        try:
            from monitoring.backup_metrics import render_backup_metrics
            lines.append(render_backup_metrics().rstrip())
        except Exception as backup_e:
            logger.warning(f"render_backup_metrics failed: {backup_e}")

        # [Phase D / PLAN_V3 §Step D.2] slow-query counter + ready-latency
        # gauge — rendered next to pool_metrics under the same contract:
        # the render hook never raises.
        try:
            from monitoring.db_metrics import render_db_metrics
            lines.append(render_db_metrics().rstrip())
        except Exception as db_metrics_e:
            logger.warning(f"render_db_metrics failed: {db_metrics_e}")

        return Response(text="\n".join(lines) + "\n", content_type="text/plain", status=200)
    except Exception:
        # VULN-6.12: log full error server-side; return generic message in body
        logger.exception("[MODULE] /metrics handler crashed")
        from aiohttp.web import Response
        return Response(text="# internal_error\n", content_type="text/plain", status=500)


async def start_health_server(host: str = "127.0.0.1", port: int = 8080) -> None:
    """
    يُشغّل خادم health في الخلفية.
    يُستدعى من main() قبل dp.start_polling().

    VULN-6.13: default bind changed from 0.0.0.0 to 127.0.0.1 — health server
    should NOT be exposed to the public internet. Override via HEALTH_HOST env
    only behind a front-end load balancer with auth.
    """
    global _health_runner
    # VULN-6.13: allow override but default to loopback only
    host = os.getenv("HEALTH_HOST", host)
    try:
        from aiohttp import web

        # VULN-6.13: register auth middleware
        app = web.Application(middlewares=[_auth_middleware])
        app.router.add_get("/health", _handle_health)
        app.router.add_get("/ready", _handle_ready)
        app.router.add_get("/metrics", _handle_metrics)

        # [PHASE_9 / T6 · PHASE_11 / MP4] مستقبلات الـ webhook — لكل مزود
        # مساره /webhook/{pid} يسجل عند ضبط رابط الـwebhook الخاص به
        # ({pid}_webhook_url KV؛ ولمزود aluu توافقاً ALU_WEBHOOK_URL env —
        # قرار المشغل: الإطلاق poller-only). المسارات خارج _auth_middleware
        # عمداً — أمنها استراتيجية توقيع المزود على البايتات الخام لا
        # HEALTH_API_KEY. بلا رابط مضبوط لمزود يبقى مساره غير مسجل ويرد
        # aiohttp ‏404 لأي نداء خارجي (سلوك صامت مقصود).
        try:
            enabled_pids = await _enabled_webhook_provider_ids()
        except Exception as exc:
            logger.warning(
                "[PHASE_9/MP4] تعذّر جلب مزودي الـwebhook المفعّلين (%s) — "
                "الإطلاق poller-only", exc)
            enabled_pids = []
        for webhook_pid in enabled_pids:
            app.router.add_post(
                f"/webhook/{webhook_pid}", _handle_provider_webhook)
            logger.info(
                f"✅ [PHASE_11/MP4] {webhook_pid} webhook receiver active: "
                f"POST /webhook/{webhook_pid} (provider signature strategy; "
                f"poller remains the guarantee of last resort)")
        if not enabled_pids:
            logger.info(
                "[PHASE_9/MP4] لا روابط webhook مضبوطة لأي مزود (aluu: "
                "ALU_WEBHOOK_URL) — الإطلاق poller-only (المراقب الدوري كل "
                "60 ث هو ضمانة الحسم)")

        # [PLAN_TSA v2.0 / PHASE_16 — 16-2] مسار webhook الكريبتو (TSA
        # white-label): تسجيل شرطي fail-closed (D11) — env TSA_CRYPTO_ENABLED
        # **و** KV tsa_crypto_enabled **و** مفتاح merchant موجود، وإلا يبقى
        # المسار غير مسجل ويرد aiohttp ‏404 (التراجع الكامل §15).
        try:
            from monitoring.tsa_webhook import (
                handle_tsa_crypto_webhook,
                is_tsa_crypto_webhook_enabled,
            )
            if await is_tsa_crypto_webhook_enabled():
                app.router.add_post(
                    "/webhook/tsa-crypto", handle_tsa_crypto_webhook)
                logger.info(
                    "✅ [PHASE_16] TSA crypto webhook active: "
                    "POST /webhook/tsa-crypto (HMAC-SHA512 على الجسم الخام)")
        except Exception as exc:
            logger.warning(
                "[PHASE_16] تعذّر تسجيل مسار webhook الكريبتو (%s) — "
                "الكريبتو معطَّل (fail-closed)", exc)

        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, host, port)
        await site.start()
        _health_runner = runner

        logger.info(f"✅ Health server started on http://{host}:{port} (/health /ready /metrics)")
    except ImportError:
        logger.warning("⚠️ aiohttp غير مثبت — لن يعمل health server. أضف 'aiohttp>=3.9' لـ requirements.txt")
    except Exception as exc:
        logger.error(f"❌ فشل تشغيل health server: {exc}")


async def stop_health_server() -> None:
    """إيقاف الخادم عند إغلاق البوت."""
    global _health_runner
    if _health_runner:
        try:
            await _health_runner.cleanup()
            logger.info("Health server stopped.")
        except Exception as exc:
            logger.error(f"Error stopping health server: {exc}")
        finally:
            _health_runner = None
