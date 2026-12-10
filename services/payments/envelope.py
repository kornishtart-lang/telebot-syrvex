"""services/payments/envelope.py — آلية النقل المحايدة لنداءات المزوّدين
[V18 / PHASE_3 / D-16 / D-18].

القواعد الحرفية من التوثيق (§4.0):
  1. الترميز (D-18): **العمليات المالية** تُرسل POST بجسم
     ``x-www-form-urlencoded`` (``pin_code`` في الجسم لا في الرابط أبداً —
     نص التوثيق صريح) · **نداءات الربط** تُرسل POST بجسم JSON.
     ``resource`` و``action`` في الرابط دائماً «حتى في طلبات POST».
  2. الغلاف: ``{"success": bool, ...}`` — النجاح 200 (أو 201 لإنشاء محفظة
     USDT) مع success:true؛ الخطأ success:false + رسالة في ``error``.
  3. المهلة/الانقطاع/5xx = حالة مجهولة (D-12: لا استرداد تلقائي).
  4. 429: تُحترم ترويسة ``Retry-After`` حرفياً (D-16) وتُعاد في الخطأ.

⚠️ هذه الآلية **محايدة**: TSA لا يستعملها اليوم (عميله القائم
tsa_client/tsa_recharge بنقله الخاص المُجرَّب لا يُمس — بوابة الانحدار 11)
— تُبنى كاملة الآن لأنها آلية النقل الوحيدة المسموحة يوم تفعيل API
SYRIA من داخل السقالة (D-21)، ويبرهنها حارس ب-4 بشبكة وهمية تفحص
الطلب المُرسل فعلياً (الترويسة وموقع pin_code).
"""
from __future__ import annotations

import json
import logging
from typing import Any, Optional

import httpx

from services.payments.errors import (
    ProviderError,
    ProviderRateLimitedError,
    ProviderTransientError,
    ProviderUnknownStateError,
    error_for_status,
)
from utils.log_redaction import redact_sensitive

logger = logging.getLogger(__name__)

# حد النجاح الموثق: 200 (و201 عند إنشاء محفظة USDT — §4.0/3)
_SUCCESS_STATUS = frozenset({200, 201})
DEFAULT_HTTP_TIMEOUT_S = 20.0


def settings_timeout_s(default: float = DEFAULT_HTTP_TIMEOUT_S) -> float:
    """قراءة مهلة HTTP الموحدة من env (PAYMENT_HTTP_TIMEOUT_SECONDS) بأمان
    (نمط tsa_client._settings_str — config.settings مُحاكى في الاختبارات)."""
    try:
        from config import settings as _settings

        value = getattr(_settings, "PAYMENT_HTTP_TIMEOUT_SECONDS", default)
        if isinstance(value, (int, float)) and value > 0:
            return float(value)
    except Exception:  # pragma: no cover
        pass
    import os
    raw = os.getenv("PAYMENT_HTTP_TIMEOUT_SECONDS", "")
    try:
        if raw:
            v = float(raw)
            if v > 0:
                return v
    except ValueError:
        pass
    return default


def _parse_retry_after(response: httpx.Response) -> int:
    """Retry-After بالثواني (ترويسة حرفية — D-16)؛ غير الرقمية → 0."""
    try:
        raw = response.headers.get("Retry-After", "")
        return max(0, int(float(str(raw).strip()))) if str(raw).strip() else 0
    except (ValueError, TypeError):
        return 0


def parse_body(response: httpx.Response) -> dict[str, Any]:
    """JSON للجسم بلا رفع عند الفشل (يفكك الغلاف مُحافظاً على الشكل)."""
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def check_status(response: httpx.Response) -> httpx.Response:
    """الحكم على كود HTTP وفق خريطة §4.8 → شجرة الأخطاء الموحدة.

    200/201 = نجاح (يمر). 429 يحمل Retry-After الحرفي. البقية تُصنَّف
    معلوم/مجهول (D-12) برسالة من ``error`` إن وجدت.
    """
    if response.status_code in _SUCCESS_STATUS:
        return response
    body = parse_body(response)
    message = str(body.get("error") or response.text[:200] or
                  f"HTTP {response.status_code}")
    if response.status_code == 429:
        raise ProviderRateLimitedError(
            message, retry_after=_parse_retry_after(response),
            status_code=response.status_code, raw=body)
    raise error_for_status(response.status_code, message, raw=body)


def unwrap_envelope(response: httpx.Response) -> dict[str, Any]:
    """فك غلاف ``{success, data}`` بعد فحص الحالة (D-18 — القاعدة 2).

    يعيد كائن ``data`` إن كان dictاً وإلا جسم الرد كله (توافق الأشكال
    المسطحة — عرف envelope_data القائم). نجاح بلا data = dict فارغ
    (لا KeyError في أي مستهلك — قاعدة الفيك ج-1).
    """
    check_status(response)
    body = parse_body(response)
    if body.get("success") is False:
        # 200 مع success:false (بعض البوابات): خطأ معلوم برسالة error
        raise ProviderError(
            str(body.get("error") or "success:false في الغلاف"),
            status_code=response.status_code, raw=body)
    data = body.get("data")
    if isinstance(data, dict):
        return data
    return body


async def _send(
    method: str,
    url: str,
    *,
    params: Optional[dict[str, Any]],
    headers: dict[str, str],
    content: Optional[bytes],
    client: Optional[httpx.AsyncClient],
    timeout: float,
    transport: Optional[httpx.AsyncBaseTransport],
) -> httpx.Response:
    """إرسال واحد مع تصنيف مهلة/انقطاع (D-12: كلاهما حالة مجهولة).

    انقطاع الاتصال بلا أي رد (ConnectError) → ProviderUnknownStateError ·
    بقية أخطاء httpx (مهلة قراءة/كتابة، أعطال النقل بعد الإرسال) →
    ProviderTransientError — كلاهما known_failure=False (لا استرداد).
    """
    own_client = client is None
    if own_client:
        client = httpx.AsyncClient(
            timeout=timeout, transport=transport)
    try:
        logger.debug("PAY -> %s %s %s", method, url,
                     redact_sensitive(str(params)))
        response = await client.request(
            method, url, params=params, headers=headers, content=content)
        logger.debug("PAY <- %s %s", response.status_code,
                     redact_sensitive(response.text[:300]))
        return response
    except httpx.ConnectError as exc:
        raise ProviderUnknownStateError(
            f"انقطاع بلا رد (لم يصل المزوّد): {redact_sensitive(exc)}"
        ) from exc
    except httpx.HTTPError as exc:
        raise ProviderTransientError(
            f"فشل شبكة/مهلة بعد إرسال الطلب (الحالة مجهولة): "
            f"{redact_sensitive(exc)}"
        ) from exc
    finally:
        if own_client:
            await client.aclose()


def build_query(url: str, resource: str, action: Optional[str],
                params: Optional[dict[str, Any]]) -> str:
    """توليد الرابط الحرفي: ``resource`` و``action`` في الرابط دائماً
    «حتى في طلبات POST» (§4.0/1) — بقية المعاملات تمر عبر params (GET)
    أو الجسم (POST) حسب العقد."""
    from urllib.parse import urlencode
    query: dict[str, str] = {"resource": resource}
    if action:
        query["action"] = action
    extra = {k: str(v) for k, v in (params or {}).items()} if params else {}
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}{urlencode({**query, **extra})}"


async def post_form(
    url: str,
    resource: str,
    action: Optional[str],
    *,
    fields: dict[str, Any],
    headers: Optional[dict[str, str]] = None,
    api_key: Optional[str] = None,
    client: Optional[httpx.AsyncClient] = None,
    transport: Optional[httpx.AsyncBaseTransport] = None,
    timeout: Optional[float] = None,
) -> dict[str, Any]:
    """POST بجسم ``x-www-form-urlencoded`` (D-18 — العمليات المالية).

    ⚠️ المفتاح في ترويسة ``X-Api-Key`` حصراً (D-6 — الطريقة الموصى بها؛
    المعامل api_key في الرابط يظهر في السجلات — ممنوع) و``pin_code``
    في الجسم لا في الرابط أبداً (نص التوثيق §19). البرهان: حارس ب-4
    (شبكة وهمية تفحص الطلب المُرسل فعلياً).
    """
    hdrs = {"Content-Type": "application/x-www-form-urlencoded"}
    if api_key:
        hdrs["X-Api-Key"] = api_key
    if headers:
        hdrs.update(headers)
    from urllib.parse import urlencode
    content = urlencode({k: str(v) for k, v in fields.items()}).encode()
    target = build_query(url, resource, action, params=None)
    response = await _send(
        "POST", target, params=None, headers=hdrs, content=content,
        client=client, timeout=timeout or settings_timeout_s(),
        transport=transport)
    return unwrap_envelope(response)


async def post_json(
    url: str,
    resource: str,
    action: Optional[str],
    *,
    payload: dict[str, Any],
    headers: Optional[dict[str, str]] = None,
    api_key: Optional[str] = None,
    client: Optional[httpx.AsyncClient] = None,
    transport: Optional[httpx.AsyncBaseTransport] = None,
    timeout: Optional[float] = None,
) -> dict[str, Any]:
    """POST بجسم JSON (D-18 — نداءات الربط). المفتاح في الترويسة حصراً."""
    hdrs = {"Content-Type": "application/json"}
    if api_key:
        hdrs["X-Api-Key"] = api_key
    if headers:
        hdrs.update(headers)
    content = json.dumps(
        payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    target = build_query(url, resource, action, params=None)
    response = await _send(
        "POST", target, params=None, headers=hdrs, content=content,
        client=client, timeout=timeout or settings_timeout_s(),
        transport=transport)
    return unwrap_envelope(response)


async def get(
    url: str,
    resource: str,
    action: Optional[str],
    *,
    params: Optional[dict[str, Any]] = None,
    headers: Optional[dict[str, str]] = None,
    api_key: Optional[str] = None,
    client: Optional[httpx.AsyncClient] = None,
    transport: Optional[httpx.AsyncBaseTransport] = None,
    timeout: Optional[float] = None,
) -> dict[str, Any]:
    """GET بمعاملات في الرابط (find_tx وaccounts والفئات — §4.2→§4.6)."""
    hdrs = {"Accept": "application/json"}
    if api_key:
        hdrs["X-Api-Key"] = api_key
    if headers:
        hdrs.update(headers)
    target = build_query(url, resource, action, params=params)
    response = await _send(
        "GET", target, params=None, headers=hdrs, content=None,
        client=client, timeout=timeout or settings_timeout_s(),
        transport=transport)
    return unwrap_envelope(response)
