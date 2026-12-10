"""
services/providers/aluu.py — مزود ALU API (aluu.in) [PHASE_9 / T1].

المرجع الحاكم لكل سلوك فعلي: docs/api/ALU_API_AGENT_SPEC.md (حسم التعارض
لصالحها في سلوك ALU). لا SDK لـ ALU على الإطلاق — httpx المثبَّت هو الأداة
الوحيدة (الخط الأحمر 4 في الخطة).

أهم الفخاخ المغطاة هنا (كل واحدة باختبار MockTransport):
  1) فحص الاسم: /api/check/game-check يعيد HTTP 200 للاعب غير الموجود —
     الصلاحية من الحقل فقط (valid == "valid" أو success is True)، بينما
     مسار mlbb-check يعيد 400 لنفس المعنى — كلاهما valid=False بلا استثناء.
  2) 409 ليس خطأ: يعاد ProviderOrderResult من جسم الطلب الموجود (idempotency
     بمفتاح partner_orderid المقدس — الشحن المزدوج مستحيل).
  3) مصفوفة الأخطاء ← شجرة الاستثناءات (exceptions.py) بدقة.
  4) وضع IP-free: توقيع HMAC-SHA256 على "{ts}.{METHOD}.{path_with_query}.{raw_body}"
     بهيدرات X-Timestamp/X-Signature (المواصفة §1.2) — GET جسمه سلسلة فارغة
     (تبقى النقطة الختامية).
  5) كل رد/طلب يُسجل عبر redact_sensitive — لا مفاتيح ولا بيانات لاعبين
     كاملة في السجلات.

قراءة المفاتيح بالأولوية (عقد T2): قاعدة البيانات المشفرة (مفاتيح settings
أدناه، عبر settings_service + utils/security.decrypt_value) ثم متغيرات البيئة
كاحتياط. تُحل عند أول استخدام (لازم__init__ متزامن بينما قراءة DB غير متزامنة،
والسجل يبني المزود وقت الاستيراد) وتُحدَّث عبر reload_credentials() (لوحة
الأدمن — الجزء 3).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import time
from decimal import Decimal
from typing import Any, Callable
from urllib.parse import quote, urlencode

import httpx

from services.providers.base import BaseProvider, PlayerCheckResult, ProviderOrderResult
from services.providers.exceptions import (
    ProviderAuthError,
    ProviderForbiddenError,
    ProviderGoneError,
    ProviderPermanentError,
    ProviderRateLimited,
    ProviderTransientError,
)
from utils.log_redaction import redact_sensitive

logger = logging.getLogger(__name__)

# ── مفاتيح settings في DB (عقد مجمّد للجزء 3 — لوحة الأدمن) ────────────────
# القيمتان الأوليان مشفرتان Fernet عند الكتابة؛ الأخيرتان نصان عاديان.
SETTINGS_KEY_ALUU_API_KEY = "aluu_api_key"
SETTINGS_KEY_ALUU_SECRET_KEY = "aluu_secret_key"
SETTINGS_KEY_ALUU_DEFAULT_MARGIN_PERCENT = "aluu_default_margin_percent"
SETTINGS_KEY_ALUU_LOW_BALANCE_THRESHOLD_USD = "aluu_low_balance_threshold_usd"
DEFAULT_ALUU_MARGIN_PERCENT = "10"
DEFAULT_ALUU_LOW_BALANCE_THRESHOLD_USD = "5"

# حد status/batch للنداء الواحد (المواصفة §2.5).
MAX_BATCH_IDS = 50

#: [PHASE_11/MP4] نافذة إعادة إرسال حدث الـwebhook (المواصفة §4 — 5 دقائق)
#: — جزء من صيغة توقيع ALU (استراتيجية verify_webhook أعلاه).
WEBHOOK_MAX_SKEW_SECONDS = 300


def _settings_str(name: str, env_var: str, default: str = "") -> str:
    """قراءة إعداد نصي من config.settings بأمان.

    في بيئة الاختبار يستبدل conftest.py الوحدة بـMagicMock — لا يُقبل إلا
    str حقيقياً من الوحدة، وإلا سقطنا إلى os.getenv. في الإنتاج تكون القيمة
    من الوحدة الحقيقية دائماً (المصدر الواحد لقواعد التحليل).
    """
    try:
        from config import settings as _settings

        value = getattr(_settings, name, default)
        if isinstance(value, str):
            return value
    except Exception:  # pragma: no cover — استيراد settings لا يفشل عملياً
        pass
    return os.getenv(env_var, default)


def _settings_bool(name: str, env_var: str, default: bool = False) -> bool:
    """قراءة إعداد منطقي من config.settings بأمان (نفس فلسفة _settings_str)."""
    try:
        from config import settings as _settings

        value = getattr(_settings, name, default)
        if isinstance(value, bool):
            return value
    except Exception:  # pragma: no cover
        pass
    raw = os.getenv(env_var, "")
    if not raw:
        return default
    return raw.strip().lower() in ("true", "1", "t", "yes")


class AluuProvider(BaseProvider):
    """عميل ALU API — أول تنفيذ للعقد الموحد."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        secret_key: str | None = None,
        ip_free_mode: bool | None = None,
        webhook_url: str | None = None,
        base_url: str | None = None,
        timeout: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        """الوسائط الصريحة (اختبارات/حقن صريح) تتقدم كل القراءة؛ ما لم يُمرر
        يُحل من DB-ثم-env عند أول استخدام.

        transport: حقن httpx.MockTransport للاختبارات حصراً — لا متغير بيئة
        للاختبار عمداً (درزة العزل بين الإنتاج والاختبار).
        clock: مصدر زمن قابل للحقن — لتوقيع X-Timestamp محدد في اختبار المتجه.
        """
        self._explicit_api_key = api_key
        self._explicit_secret_key = secret_key
        self._api_key: str | None = api_key
        self._secret_key: str | None = secret_key
        self._ip_free_mode: bool = (
            ip_free_mode if ip_free_mode is not None
            else _settings_bool("ALU_IP_FREE_MODE", "ALU_IP_FREE_MODE")
        )
        self._webhook_url: str = (
            webhook_url if webhook_url is not None
            else _settings_str("ALU_WEBHOOK_URL", "ALU_WEBHOOK_URL")
        )
        self._base_url: str = base_url or _settings_str(
            "ALU_BASE_URL", "ALU_BASE_URL", "https://aluu.in") or "https://aluu.in"
        self._timeout = timeout
        self._transport = transport
        self._clock = clock
        self._client: httpx.AsyncClient | None = None
        # حقن صريح = مفتاحان محلولان مسبقاً؛ وإلا يُحلان عند أول طلب.
        self._creds_resolved: bool = api_key is not None

    # ── خصائص العقد ────────────────────────────────────────────────────────

    @property
    def provider_id(self) -> str:
        return "aluu"

    @property
    def display_name(self) -> str:
        return "ALU API"

    # ── المفاتيح: DB المشفرة ثم env ────────────────────────────────────────

    async def reload_credentials(self) -> None:
        """إعادة قراءة المفاتيح من مصادريها (DB ثم env) — تستدعيها لوحة
        الأدمن (الجزء 3) بعد تحديث المفاتيح. الحقن الصريح في المنشئ يُمسح:
        هذه الدالة تعيد دائماً إلى المصادر القانونية."""
        self._explicit_api_key = None
        self._explicit_secret_key = None
        await self._resolve_credentials(force=True)

    async def _resolve_credentials(self, *, force: bool = False) -> None:
        if self._creds_resolved and not force:
            return
        api_key: str | None = None
        secret_key: str | None = None
        # 1) قاعدة البيانات المشفرة (الأولوية العليا).
        try:
            from services.settings_service import settings_service

            enc_api = await settings_service.get_setting(SETTINGS_KEY_ALUU_API_KEY)
            enc_secret = await settings_service.get_setting(SETTINGS_KEY_ALUU_SECRET_KEY)
        except Exception as exc:  # DB معطلة أثناء الإقلاع مثلاً — env يبقى حياً
            logger.warning(
                "ALU: تعذّرت قراءة مفاتيح المزود من DB — الاحتياط env (%s)",
                redact_sensitive(exc),
            )
        else:
            api_key = self._decrypt_db_credential(enc_api, SETTINGS_KEY_ALUU_API_KEY)
            secret_key = self._decrypt_db_credential(enc_secret, SETTINGS_KEY_ALUU_SECRET_KEY)
        # 2) متغيرات البيئة كاحتياط.
        if not api_key:
            api_key = _settings_str("ALU_API_KEY", "ALU_API_KEY") or None
        if not secret_key:
            secret_key = _settings_str("ALU_SECRET_KEY", "ALU_SECRET_KEY") or None
        self._api_key = api_key
        self._secret_key = secret_key
        self._creds_resolved = True

    @staticmethod
    def _decrypt_db_credential(encrypted_value: Any, key_name: str) -> str | None:
        """فك قيمة مخزنة مشفرة؛ الفارغة/المفقودة → None.

        DecryptionError (قيمة تالفة/مفتاح خاطئ/نص صريح غير مُرحَّل): خطأ صاخب
        في السجل ثم None — متجر يظل يعمل عبر env بدل تعطيل كل الشحن بصمت.
        """
        if encrypted_value is None:
            return None
        text = str(encrypted_value).strip()
        if not text:
            return None
        from utils.security import DecryptionError, decrypt_value

        try:
            return decrypt_value(text)
        except DecryptionError as exc:
            logger.error(
                "ALU: فشل فك تشفير المفتاح %s من DB (قيمة تالفة أو مفتاح تشفير "
                "خاطئ أو نص صريح غير مُرحَّل) — السقوط إلى env. %s",
                key_name, redact_sensitive(exc),
            )
            return None

    # ── طبقة النقل: توقيع + إرسال + سجل منقّى ─────────────────────────────

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url, timeout=self._timeout,
                transport=self._transport,
            )
        return self._client

    def _sign_request(self, method: str, path_with_query: str, raw_body: bytes) -> dict[str, str]:
        """توقيع HMAC-SHA256 للوضع IP-free (المواصفة §1.2 حرفياً).

        string_to_sign = f"{timestamp}.{METHOD}.{path_with_query}.{raw_body}"
        — raw_body سلسلة فارغة للـGET (تبقى النقطة الختامية)، ولبايتات JSON
        المرسلة حرفياً للـPOST. الخلاصة hex صغيرة في X-Signature.
        """
        if not self._secret_key:
            # يجب ألا نصل هنا (يفحص في _send أولاً) — حرس مزدوج.
            raise ProviderAuthError(
                "وضع IP-free مفعّل بلا ALU_SECRET_KEY (لا DB ولا env) — لا يمكن "
                "توقيع الطلب الصادر", provider_id=self.provider_id)
        timestamp = str(int(self._clock()))
        body_str = raw_body.decode("utf-8", errors="replace")
        string_to_sign = f"{timestamp}.{method.upper()}.{path_with_query}.{body_str}"
        signature = hmac.new(
            self._secret_key.encode("utf-8"),
            string_to_sign.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return {"X-Timestamp": timestamp, "X-Signature": signature}

    async def _send(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> httpx.Response:
        """يبني ويرسل الطلب الموقّع/المصادَق ويعيد الرد الخام (بلا تفسير حالة).

        سلسلة الاستعلام تُبنى هنا حرفياً (urlencode بأسلوب %20) وتُوقَّع كما
        تُرسل — أي اختلاف بين الموقَّع والمرسل يفسد التوقيع.
        """
        await self._resolve_credentials()
        if not self._api_key:
            raise ProviderAuthError(
                "مفتاح ALU_API_KEY غير متوفر لا في DB (aluu_api_key) ولا في env — "
                "لا يمكن إرسال أي طلب إلى المزود", provider_id=self.provider_id)
        query = ""
        if params:
            pairs = [(k, str(v)) for k, v in params.items() if v not in (None, "")]
            if pairs:
                query = "?" + urlencode(pairs, quote_via=quote)
        url_path = f"{path}{query}"
        raw_body = b""
        headers = {"x-api-key": self._api_key}
        if json_body is not None:
            raw_body = json.dumps(
                json_body, separators=(",", ":"), ensure_ascii=False
            ).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if self._ip_free_mode:
            if not self._secret_key:
                raise ProviderAuthError(
                    "وضع IP-free مفعّل بلا ALU_SECRET_KEY (لا DB ولا env) — لا "
                    "يمكن توقيع الطلب الصادر", provider_id=self.provider_id)
            headers.update(self._sign_request(method, url_path, raw_body))
        client = self._get_client()
        logger.debug(
            "ALU -> %s %s body=%s",
            method, url_path, redact_sensitive(raw_body.decode("utf-8", "replace") or ""),
        )
        try:
            response = await client.request(
                method, url_path, headers=headers, content=raw_body or None
            )
        except httpx.HTTPError as exc:
            # مهلة/فشل شبكة — مكافئ 5xx: آمن إعادة المحاولة بنفس partner_orderid.
            raise ProviderTransientError(
                f"فشل شبكة/مهلة في {method} {path}: {redact_sensitive(exc)}",
                provider_id=self.provider_id,
            ) from exc
        logger.debug(
            "ALU <- %s %s -> %s %s",
            method, url_path, response.status_code, redact_sensitive(response.text),
        )
        return response

    def _check_status(self, response: httpx.Response, *, allow_409: bool = False) -> httpx.Response:
        """مصفوفة الأخطاء ← شجرة الاستثناءات (exceptions.py) بدقة."""
        code = response.status_code
        if 200 <= code < 300:
            return response
        if code == 409 and allow_409:
            return response  # ليس خطأ — مزامنة طلب قائم (create_order فقط)
        redacted = redact_sensitive(response.text)
        raw: Any = None
        try:
            raw = response.json()
        except Exception:
            raw = response.text
        if code in (400, 402, 404):
            raise ProviderPermanentError(
                f"ALU {code}: {redacted}",
                provider_id=self.provider_id, status_code=code, raw=raw)
        if code == 401:
            raise ProviderAuthError(
                f"ALU 401 (مفتاح غير صالح أو توقيع مرفوض): {redacted}",
                provider_id=self.provider_id, status_code=code, raw=raw)
        if code == 403:
            payload = raw if isinstance(raw, dict) else {}
            raise ProviderForbiddenError(
                f"ALU 403 (IP_NOT_ALLOWED/IP_WHITELIST_REQUIRED/حصة): {redacted}",
                provider_id=self.provider_id, status_code=code,
                code=payload.get("code"), ip=payload.get("ip"), raw=raw)
        if code == 410:
            raise ProviderGoneError(
                f"ALU 410 (المعرف غير قابل للاستعلام نهائياً): {redacted}",
                provider_id=self.provider_id, status_code=code, raw=raw)
        if code == 429:
            raise ProviderRateLimited(
                f"ALU 429 (حد المعدل — تراجع أسّي): {redacted}",
                provider_id=self.provider_id, status_code=code, raw=raw)
        if code >= 500:
            raise ProviderTransientError(
                f"ALU {code} (فشل مزود مؤقت — آمن إعادة المحاولة بنفس "
                f"partner_orderid): {redacted}",
                provider_id=self.provider_id, status_code=code, raw=raw)
        raise ProviderTransientError(
            f"ALU حالة HTTP غير متوقعة {code}: {redacted}",
            provider_id=self.provider_id, status_code=code, raw=raw)

    def _parse_json(self, response: httpx.Response) -> dict[str, Any]:
        try:
            body = response.json()
        except Exception as exc:
            raise ProviderTransientError(
                f"جسم رد غير قابل للتحليل JSON ({response.status_code}): "
                f"{redact_sensitive(response.text)}",
                provider_id=self.provider_id, status_code=response.status_code,
            ) from exc
        return body if isinstance(body, dict) else {"_list": body}

    @staticmethod
    def _quota_from_headers(response: httpx.Response) -> int | None:
        """X-Daily-Remaining من هيدرات ردود فحص الاسم (المواصفة §3)."""
        raw = response.headers.get("X-Daily-Remaining")
        if raw is None:
            return None
        try:
            return int(raw)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _is_mlbb(game_code: str) -> bool:
        """mlbb وكل متغيراته (mlbb_*) يستعملون مسار mlbb-check الخاص."""
        return game_code == "mlbb" or game_code.startswith("mlbb_")

    @staticmethod
    def _to_decimal(value: Any) -> Decimal:
        """تحويل مبلغ من JSON إلى Decimal عبر str — أبداً لا float مباشرة
        (الترتيب المالي: الحساب بـDecimal حصراً)."""
        try:
            return Decimal(str(value))
        except Exception:
            return Decimal("0")

    # ── عقد العمل ──────────────────────────────────────────────────────────

    async def get_balance(self) -> Decimal:
        response = await self._send("GET", "/api/v.1/balance")
        response = self._check_status(response)
        body = self._parse_json(response)
        data = body.get("data") if isinstance(body.get("data"), dict) else {}
        return self._to_decimal(data.get("wallet_balance", 0))

    # ── استراتيجية توقيع الـwebhook [PHASE_11 / MP4 — ADR-0022] ──────────────

    async def verify_webhook(self, headers, raw: bytes) -> bool:
        """[PHASE_11/MP4] صيغة ALU الحرفية (المواصفة §4 — كما كانت في
        ``monitoring/health`` قبل MP4 بالنص نفسه):

          1) نافذة 5 دقائق على ``X-Webhook-Timestamp`` (حماية إعادة الإرسال).
          2) HMAC-SHA256 للسر على ``f"{ts}." + الجسم الخام`` (compare_digest).

        السر: ``aluu_secret_key`` DB المشفرة ثم ``ALU_SECRET_KEY`` env (قراءة
        طازجة لكل حدث — تحترم التدوير الفوري، لا كاش المفاتيح).
        """
        ts = str(headers.get("X-Webhook-Timestamp", "") or "")
        sig = str(headers.get("X-Webhook-Signature", "") or "")
        try:
            ts_value = int(ts)
        except (TypeError, ValueError):
            return False
        if abs(time.time() - ts_value) > WEBHOOK_MAX_SKEW_SECONDS:
            return False
        secret = await self._webhook_secret()
        if not secret:
            logger.error(
                "ALU: نداء webhook بلا ALU_SECRET_KEY مضبوط (لا DB ولا env) — "
                "مرفوض")
            return False
        expected = hmac.new(
            secret.encode("utf-8"), f"{ts}.".encode("utf-8") + raw,
            hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            logger.warning("ALU: توقيع webhook غير صالح (ip غير معروف هنا)")
            return False
        return True

    async def _webhook_secret(self) -> str | None:
        """سر توقيع الـwebhook = سر المزود نفسه (نفس أولوية T2: DB المشفرة
        ثم env) — قراءة طازجة لكل حدث كما كان سلوك المستقبل القديم، بلا
        كاش المفاتيح (تحترم التدوير الفوري)."""
        try:
            from services.settings_service import settings_service

            enc_secret = await settings_service.get_setting(
                SETTINGS_KEY_ALUU_SECRET_KEY)
            if enc_secret is not None and str(enc_secret).strip():
                secret = self._decrypt_db_credential(
                    str(enc_secret), SETTINGS_KEY_ALUU_SECRET_KEY)
                if secret:
                    return secret
        except Exception as exc:  # DB معطلة — env يبقى حياً
            logger.warning(
                "ALU: تعذّرت قراءة سر الـwebhook من DB (%s) — الاحتياط env",
                redact_sensitive(exc))
        return _settings_str("ALU_SECRET_KEY", "ALU_SECRET_KEY") or None

    async def check_player(
        self,
        game_code: str,
        user_id: str,
        server_id: str = "",
        charname: str = "",
    ) -> PlayerCheckResult:
        quota: int | None = None
        if self._is_mlbb(game_code):
            # مسار mlbb الخاص: GET /api/check/mlbb-check?user_id=&server_id=
            response = await self._send(
                "GET", "/api/check/mlbb-check",
                params={"user_id": user_id, "server_id": server_id},
            )
            quota = self._quota_from_headers(response)
            if response.status_code == 400:
                # الفخ الثاني (المواصفة §3): mlbb-check يعيد 400 للاعب غير
                # المعروف — لاعب غير صالح، ليس خطأ مزود.
                logger.info(
                    "ALU mlbb-check 400 (لاعب غير معروف) game=%s — valid=False",
                    redact_sensitive(game_code),
                )
                return PlayerCheckResult(valid=False, nickname=None, quota_remaining=quota)
        else:
            # مسار الألعاب الأخرى: GET /api/check/game-check?code=&characterId=
            # (server_code/charname عند الحاجة فقط).
            params: dict[str, str] = {"code": game_code, "characterId": user_id}
            if server_id:
                params["server_code"] = server_id
            if charname:
                params["charname"] = charname
            response = await self._send("GET", "/api/check/game-check", params=params)
            quota = self._quota_from_headers(response)
        response = self._check_status(response)
        body = self._parse_json(response)
        # الفخ الأول: HTTP 200 للاعب غير الموجود — الصلاحية من الحقل حصراً.
        valid = body.get("valid") == "valid" or body.get("success") is True
        nickname: str | None = None
        if valid:
            nickname = body.get("username") or body.get("name") or body.get("nickname")
        return PlayerCheckResult(
            valid=bool(valid),
            nickname=str(nickname) if nickname else None,
            quota_remaining=quota,
        )

    async def create_order(
        self,
        *,
        game_code: str,
        denom: str,
        user_id: str,
        server_id: str = "",
        charname: str = "",
        partner_order_id: str,
        webhook_url: str | None = None,
    ) -> ProviderOrderResult:
        """POST /api/v.1/create — idempotent بمفتاح partner_orderid المقدس.

        webhook_url=None يعني الرابط المضبوط في الإعدادات (ALU_WEBHOOK_URL)
        إن وجد؛ تمرير قيمة صريحة يتقدم عليه. الحقول الشرطية تُرسل فقط عند
        وجودها (userid/serverid/charname حسب متطلبات الباقة).
        """
        payload: dict[str, Any] = {
            "game": game_code,
            "denom": denom,
            "partner_orderid": partner_order_id,
        }
        if user_id:
            payload["userid"] = user_id
        if server_id:
            payload["serverid"] = server_id
        if charname:
            payload["charname"] = charname
        effective_webhook = webhook_url if webhook_url is not None else self._webhook_url
        if effective_webhook:
            payload["partner_webhook_url"] = effective_webhook
        response = await self._send("POST", "/api/v.1/create", json_body=payload)
        # 409 ليس خطأ: جسم الرد يحمل الطلب الموجود — نفس مسار التحليل.
        response = self._check_status(response, allow_409=True)
        body = self._parse_json(response)
        data = body.get("data") if isinstance(body.get("data"), dict) else body
        data = data if isinstance(data, dict) else {}
        status = data.get("status")
        if not isinstance(status, str) or not status:
            # الحالة من data.status حصراً (الخط الأحمر 6) — غيابها عطل بيانات
            # لا تخمين من message.
            raise ProviderTransientError(
                "ALU: جسم الرد بلا data.status — لا تُبنى حالة من message",
                provider_id=self.provider_id,
                status_code=response.status_code,
                raw=body,
            )
        return ProviderOrderResult(
            status=status,
            reference=str(data.get("reference") or data.get("orderid") or ""),
            amount_usd=self._to_decimal(data.get("amount", 0)),
            voucher_codes=data.get("voucher_codes"),
            raw=data,
        )

    async def check_status_batch(
        self, partner_order_ids: list[str]
    ) -> dict[str, dict | None]:
        if not partner_order_ids:
            return {}
        if len(partner_order_ids) > MAX_BATCH_IDS:
            raise ValueError(
                f"status/batch يقبل حتى {MAX_BATCH_IDS} معرفاً للنداء الواحد "
                "(المواصفة §2.5) — قسّم الدفعة في المستدعي"
            )
        response = await self._send(
            "POST", "/api/v.1/status/batch", json_body={"ids": list(partner_order_ids)}
        )
        response = self._check_status(response)
        body = self._parse_json(response)
        results = body.get("results")
        results = results if isinstance(results, dict) else {}
        mapped: dict[str, dict | None] = {}
        for pid in partner_order_ids:
            value = results.get(pid)
            mapped[pid] = value if isinstance(value, dict) else None
        return mapped

    # ── الكتالوج (للمزامنة لاحقاً) ─────────────────────────────────────────

    async def get_games(self) -> list[dict]:
        response = await self._send("GET", "/api/v.1/games")
        response = self._check_status(response)
        body = self._parse_json(response)
        if "_list" in body and isinstance(body["_list"], list):
            return [g for g in body["_list"] if isinstance(g, dict)]
        data = body.get("data")
        return [g for g in data if isinstance(g, dict)] if isinstance(data, list) else []

    async def get_products(self, game_code: str) -> list[dict]:
        response = await self._send("GET", f"/api/v.1/products/{quote(game_code, safe='')}")
        response = self._check_status(response)
        body = self._parse_json(response)
        data = body.get("data")
        return [p for p in data if isinstance(p, dict)] if isinstance(data, list) else []

    async def get_server_options(self, game_code: str) -> dict:
        response = await self._send(
            "POST", "/api/v.1/server-options", json_body={"gamecode": game_code}
        )
        response = self._check_status(response)
        return self._parse_json(response)

    # ── دورة الحياة ────────────────────────────────────────────────────────

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None


__all__ = [
    "AluuProvider",
    "SETTINGS_KEY_ALUU_API_KEY",
    "SETTINGS_KEY_ALUU_SECRET_KEY",
    "SETTINGS_KEY_ALUU_DEFAULT_MARGIN_PERCENT",
    "SETTINGS_KEY_ALUU_LOW_BALANCE_THRESHOLD_USD",
    "DEFAULT_ALUU_MARGIN_PERCENT",
    "DEFAULT_ALUU_LOW_BALANCE_THRESHOLD_USD",
    "MAX_BATCH_IDS",
]
