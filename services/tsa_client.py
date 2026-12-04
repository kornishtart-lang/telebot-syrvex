"""services/tsa_client.py — عميل TSA الموحد (المحافظ المحلية + الكريبتو)
[PLAN_TSA v2.0 / PHASE_15 — 15-ب-2].

المرجع الحاكم لسلوك TSA: docs/api/TSA_API_AGENT_SPEC.md؛ وللدمج:
PLAN_TSA_PAYMENTS v2.0. لا SDK لـ TSA (لا شيء على PyPI) — httpx.AsyncClient
حصراً (الخط الأحمر 1) بفتحة transport= (نمط aluu.py:106-146 حرفياً).

الهيدران ونظاما المصادقة منفصلان داخلياً (D2 — أشهر أخطاء الدمج):
  * X-Api-Key       على https://tsa-api.com/api/v1 — المحافظ المحلية
    (شام/سيريتيل: find_tx/balance/resolve/transfer/mobile_recharge).
  * merchant_api_key على https://tsa-api.com — بوابة الكريبتو
    (POST /v1/payment/white-label + توقيع webhook HMAC-SHA512).

قراءة المفاتيح (عقد aluu): DB المشفرة (settings: tsa_api_key /
tsa_merchant_api_key — Fernet وفق ADR-0010) ثم env — **قراءة طازجة عند كل
استخدام بلا كاش** (تحترم التدوير الفوري من لوحة الأدمن بلا إعادة تشغيل).

أنواع TSA المختلطة (D18): كل قراءة Decimal(str(value)) مهما كان النوع
الظاهري (لا float مطلقاً — القاعدة الذهبية 7).

التبريد الداخلي (ب-6): sham balance/logs وسيريتيل balance نداء كل ≥30ث.
كل طلب/رد يمر عبر redact_sensitive (ب-8) — لا مفاتيح/PIN في السجلات (5).
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Optional

import httpx

from services.tsa_errors import (
    TsaAuthError,
    TsaForbiddenError,
    TsaNotFoundError,
    TsaPermanentError,
    TsaRateLimitedError,
    TsaTransientError,
    TsaUpstreamError,
)
from utils.log_redaction import redact_sensitive
# [PHASE_16] الكريبتو mixin — العقد العام محفوظ بالوراثة (أسماء §11)
from services.tsa_crypto_mixin import TsaCryptoMixin

logger = logging.getLogger(__name__)

# ── مفاتيح settings في DB (مشفرة Fernet — لوحة الأدمن تديرها بـ probe حي) ──
SETTINGS_KEY_TSA_API_KEY = "tsa_api_key"
SETTINGS_KEY_TSA_MERCHANT_API_KEY = "tsa_merchant_api_key"

# ── الثوابت الحاكمة (خطة §11 — العقود المثبتة) ─────────────────────────────
TSA_TIMEOUT_SECONDS = 30.0
TSA_FIND_ATTEMPTS_PER_HOUR = 6        # حارس محاولات find_tx لكل مستخدم/ساعة
TSA_NOT_FOUND_TRIES = 3               # المحاولات قبل التحويل اليدوي النهائي
TSA_CIRCUIT_THRESHOLD = 5             # 502/503 متتالية → قاطع الدائرة (D10)
TSA_CIRCUIT_TTL_S = 3600              # TTL عدّاد القاطع في Redis (ساعة)
TSA_RECONCILE_MIN_AGE_S = 120         # أقدم عمر صف PENDING يعيد عليه reconcile
TSA_ABANDON_HOURS = 48                # مهمل النظافة: PENDING بلا مرجع يُرفض بعدها
TSA_CRYPTO_EXPIRY_GRACE_MIN = 5       # مهلة سماح انتهاء صلاحية عنوان الكريبتو
TSA_WEBHOOK_SILENCE_MIN = 60          # صمت webhook يُنذر عنده (مع معلقين >30د)
TSA_TX_ID_MIN_LEN = 4                 # طول رقم العملية الأدنى
TSA_TX_ID_MAX_LEN = 64                # الأقصى
TSA_LIFETIME_MIN = 15                 # مدى صلاحية العنوان بالدقائق (D17)
TSA_LIFETIME_MAX = 2880
TSA_COVERAGE_MIN = 0                  # مدى تغطية الناقص % (D17)
TSA_COVERAGE_MAX = 60
PENDING_PAGE_SIZE = 8                 # ترقيم طوابير الأدمن

# تبريد الموارد المقيدة (ب-6 — من الوثائق الحية حرفياً)
_BALANCE_COOLDOWN_S = 30.0


def _settings_str(name: str, env_var: str, default: str = "") -> str:
    """قراءة إعداد نصي من config.settings بأمان (نمط aluu._settings_str —
    config.settings مُحاكى في الاختبارات؛ لا يُقبل إلا str حقيقياً)."""
    try:
        from config import settings as _settings

        value = getattr(_settings, name, default)
        if isinstance(value, str):
            return value
    except Exception:  # pragma: no cover
        pass
    import os
    return os.getenv(env_var, default)


def _to_decimal(value: Any) -> Decimal:
    """D18 — المبالغ تعود نصوصاً أو أرقاماً حسب المورد: Decimal(str(v))
    حصراً مهما كان النوع الظاهري (لا float أبداً — القاعدة الذهبية 7)."""
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal("0")


def _parse_ts(value: Any) -> Optional[datetime]:
    """تحليل طابع زمني من TSA (ISO أو نص حر) → datetime واعي UTC أو None."""
    if not value:
        return None
    try:
        from dateutil import parser as _dp
        dt = _dp.parse(str(value))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


@dataclass(frozen=True)
class TsaTx:
    """عملية واردة موثَّقة من find_tx (D12/D18)."""
    tran_id: str
    amount: Decimal
    currency: str
    datetime_text: str
    from_name: str
    dt: Optional[datetime] = None


def _decrypt_db_credential(encrypted_value: Any, key_name: str) -> Optional[str]:
    """فك قيمة مخزنة مشفرة؛ الفارغة/المفقودة → None (نمط aluu الحرفي —
    DecryptionError fail-closed: خطأ صاخب ثم None والسقوط إلى env)."""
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
            "TSA: فشل فك تشفير المفتاح %s من DB (قيمة تالفة أو مفتاح تشفير "
            "خاطئ) — السقوط إلى env. %s", key_name, redact_sensitive(exc))
        return None


class TsaClient(TsaCryptoMixin):
    """عميل TSA الموحد — خدمة دفع مستقلة (D1: خارج عقد providers المجمد).

    يرث TsaCryptoMixin (white-label + webhook) — العقد المثبت §11 كامل
    على TsaClient نفسها.
    """

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        merchant_api_key: Optional[str] = None,
        sham_address: Optional[str] = None,
        syriatel_gsm: Optional[str] = None,
        base_url_local: str = "https://tsa-api.com/api/v1",
        base_url_crypto: str = "https://tsa-api.com",
        timeout: float = TSA_TIMEOUT_SECONDS,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._explicit_api_key = api_key
        self._explicit_merchant_key = merchant_api_key
        self._api_key: Optional[str] = api_key
        self._merchant_api_key: Optional[str] = merchant_api_key
        # [V7-PANEL-DRIVEN-CONFIG] وجهتا الاستقبال: صريحتان (اختبارات) أو KV
        # (اللوحة — تُقرأ طازجة عند كل نداء) ثم env.
        self._explicit_dests = (sham_address is not None, syriatel_gsm is not None)
        self._sham_address: str = (
            sham_address if sham_address is not None
            else _settings_str("TSA_SHAM_ADDRESS", "TSA_SHAM_ADDRESS"))
        self._syriatel_gsm: str = (
            syriatel_gsm if syriatel_gsm is not None
            else _settings_str("TSA_SYRIATEL_GSM", "TSA_SYRIATEL_GSM"))
        self._base_url_local = base_url_local
        self._base_url_crypto = base_url_crypto
        self._timeout = timeout
        self._transport = transport
        self._clock = clock
        self._client: Optional[httpx.AsyncClient] = None
        self._crypto_client: Optional[httpx.AsyncClient] = None
        self._creds_resolved: bool = api_key is not None
        # ب-6: نتيجة مخزنة لكل نداء مقيد بالتبريد {key: (ts, value)}
        self._cooldown_cache: dict[str, tuple[float, Any]] = {}
        # D12: سبب آخر رفض لسيريتيل (للإداري: "outgoing" / status=N)
        self.last_reject_reason: Optional[str] = None

    # ── المفاتيح: DB المشفرة ثم env — قراءة طازجة (عقد aluu) ────────────

    async def reload_credentials(self) -> None:
        """إعادة قراءة المفاتيح من مصادريها — تستدعيها لوحة الأدمن بعد
        التدوير (بلا إعادة تشغيل: القراءة طازجة أصلاً عند كل استخدام)."""
        self._explicit_api_key = None
        self._explicit_merchant_key = None
        await self._resolve_credentials(force=True)
        await self._resolve_destinations()

    async def _resolve_destinations(self) -> None:
        """[V7-PANEL-DRIVEN-CONFIG] وجهتا الاستقبال KV-أولاً (ضُبطتا من اللوحة)
        ثم env — قراءة طازجة قبل كل نداء موظف لوجهة (الرصيد/find_tx).
        القيم الصريحة من المشيد (الاختبارات) لا تُستبدل أبداً."""
        if all(self._explicit_dests):
            return
        try:
            from services.settings_service import settings_service
            if not self._explicit_dests[0]:
                self._sham_address = await settings_service.get_tsa_sham_address()
            if not self._explicit_dests[1]:
                self._syriatel_gsm = await settings_service.get_tsa_syriatel_gsm()
        except Exception as exc:  # DB معطلة أثناء الإقلاع — env يبقى حياً
            logger.warning(
                "TSA: تعذّرت قراءة وجهات الاستقبال من KV — الاحتياط env (%s)",
                redact_sensitive(exc))

    async def _resolve_credentials(self, *, force: bool = False) -> None:
        if self._creds_resolved and not force:
            return
        api_key: Optional[str] = None
        merchant_key: Optional[str] = None
        try:
            from services.settings_service import settings_service

            enc_api = await settings_service.get_setting(SETTINGS_KEY_TSA_API_KEY)
            enc_merchant = await settings_service.get_setting(
                SETTINGS_KEY_TSA_MERCHANT_API_KEY)
        except Exception as exc:  # DB معطلة أثناء الإقلاع — env يبقى حياً
            logger.warning(
                "TSA: تعذّرت قراءة المفاتيح من DB — الاحتياط env (%s)",
                redact_sensitive(exc))
        else:
            api_key = _decrypt_db_credential(enc_api, SETTINGS_KEY_TSA_API_KEY)
            merchant_key = _decrypt_db_credential(
                enc_merchant, SETTINGS_KEY_TSA_MERCHANT_API_KEY)
        if not api_key:
            api_key = _settings_str("TSA_API_KEY", "TSA_API_KEY") or None
        if not merchant_key:
            merchant_key = (
                _settings_str("TSA_MERCHANT_API_KEY", "TSA_MERCHANT_API_KEY")
                or None)
        self._api_key = api_key
        self._merchant_api_key = merchant_key
        self._creds_resolved = True

    # ── طبقة النقل ────────────────────────────────────────────────────────

    def _get_local_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url_local, timeout=self._timeout,
                transport=self._transport)
        return self._client

    def _get_crypto_client(self) -> httpx.AsyncClient:
        if self._crypto_client is None:
            self._crypto_client = httpx.AsyncClient(
                base_url=self._base_url_crypto, timeout=self._timeout,
                transport=self._transport)
        return self._crypto_client

    async def aclose(self) -> None:
        for client in (self._client, self._crypto_client):
            if client is not None:
                await client.aclose()
        self._client = None
        self._crypto_client = None

    def _check_status(self, response: httpx.Response) -> httpx.Response:
        """مصفوفة الأخطاء ← شجرة tsa_errors بدقة (ب-1)."""
        code = response.status_code
        if 200 <= code < 300:
            return response
        redacted = redact_sensitive(response.text[:500])
        try:
            raw: Any = response.json()
        except Exception:
            raw = response.text
        if code == 400 or code == 405:
            raise TsaPermanentError(
                f"TSA {code}: {redacted}", status_code=code, raw=raw)
        if code == 401:
            raise TsaAuthError(
                f"TSA 401 (مفتاح غير صالح): {redacted}",
                status_code=code, raw=raw)
        if code == 403:
            raise TsaForbiddenError(
                f"TSA 403 (حساب موقوف/اشتراك منتهٍ): {redacted}",
                status_code=code, raw=raw)
        if code == 404:
            raise TsaNotFoundError(
                f"TSA 404: {redacted}", status_code=code, raw=raw)
        if code == 429:
            retry_after = 0
            if isinstance(raw, dict):
                try:
                    retry_after = int(raw.get("retry_after", 0) or 0)
                except (TypeError, ValueError):
                    retry_after = 0
            raise TsaRateLimitedError(
                f"TSA 429 (حد المعدل — أعد بعد {retry_after}ث): {redacted}",
                retry_after=retry_after, status_code=code, raw=raw)
        if code in (502, 503):
            # يغذي عدّاد القاطع (D10) — المستدعي (deposit_auto_service) يعدّ
            raise TsaUpstreamError(
                f"TSA {code} (مزود الدفع معطل): {redacted}",
                status_code=code, raw=raw)
        raise TsaTransientError(
            f"TSA {code} (فشل عابر): {redacted}", status_code=code, raw=raw)

    @staticmethod
    def _parse_json(response: httpx.Response) -> dict[str, Any]:
        try:
            body = response.json()
        except Exception as exc:
            raise TsaTransientError(
                f"جسم رد TSA غير قابل للتحليل JSON ({response.status_code})",
                status_code=response.status_code) from exc
        return body if isinstance(body, dict) else {"_list": body}

    async def _send_local(
        self,
        params: dict[str, Any],
        *,
        method: str = "GET",
        json_body: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """نداء على قاعدة المحافظ المحلية بهيدر X-Api-Key حصراً (لا مفتاح
        في الروابط أبداً — الخط الأحمر 5)."""
        await self._resolve_credentials()
        if not self._api_key:
            raise TsaAuthError(
                "مفتاح TSA_API_KEY غير متوفر لا في DB (tsa_api_key) ولا في "
                "env — لا يمكن إرسال أي طلب للمحافظ المحلية")
        headers = {"X-Api-Key": self._api_key}
        raw_body = b""
        if json_body is not None:
            raw_body = json.dumps(
                json_body, separators=(",", ":"), ensure_ascii=False
            ).encode("utf-8")
            headers["Content-Type"] = "application/json"
        client = self._get_local_client()
        logger.debug("TSA -> %s %s body=%s", method, redact_sensitive(str(params)),
                     redact_sensitive(raw_body.decode("utf-8", "replace") or ""))
        try:
            # [RUNTIME-FIX-2] العنوان **المطلق** الصريح: دمج httpx لـ base_url
            # مع مسار فارغ ("") يولّد شرطة مائلة زائدة (/api/v1/) — والبوابة
            # الحية تعيد 307 بجسم فارغ لذلك المسار وhttpx لا يتبع التحويلات
            # افتراضياً → كان **كل نداء محلي يفشل** بـ TsaTransientError(307)
            # (فشل probe المفاتيح = «الربط مع المزود يفشل»). المواصفة §3:
            # GET /api/v1?resource=... بلا شرطة — العنوان المطلق يتجاوز دمج
            # base_url في httpx حصراً فتبقى الصيغة الحرفية للوثائق.
            response = await client.request(
                method, self._base_url_local,
                params={k: str(v) for k, v in params.items()},
                headers=headers, content=raw_body or None)
        except httpx.HTTPError as exc:
            raise TsaTransientError(
                f"فشل شبكة/مهلة في نداء TSA المحلي: {redact_sensitive(exc)}"
            ) from exc
        logger.debug("TSA <- %s %s", response.status_code,
                     redact_sensitive(response.text[:500]))
        return self._parse_json(self._check_status(response))

    # ── ب-3: الفحص والحسابات (المحلي) ────────────────────────────────────

    async def health_check(self) -> dict[str, Any]:
        """probe المفاتيح: GET ?resource=status — يعيد user + limits (ب-3)."""
        return await self._send_local({"resource": "status"})

    async def list_accounts(self) -> list[dict[str, Any]]:
        """الحسابات المرتبطة (عنوان شام؟ أي GSM سيريتيل؟ — يُعرض في اللوحة)."""
        body = await self._send_local(
            {"resource": "accounts", "action": "list"})
        items = body.get("data") if isinstance(body.get("data"), list) else []
        return [x for x in items if isinstance(x, dict)]

    # ── ب-4: find_tx (الشرط الثلاثي D12) ──────────────────────────────────

    async def find_sham_tx(self, tx_id: str) -> Optional[TsaTx]:
        """[POLICY:fail-fast] بحث عملية شام واردة — يبحث الوارد حصراً (تأكيد
        حي) فيُقبل بشرطين: found + عملة قابلة للتحويل. HTTP 200 مع found=false
        عند عدم الوجود (لا 404) → None."""
        await self._resolve_destinations()
        body = await self._send_local({
            "resource": "shamcash", "action": "find_tx",
            "account_address": self._sham_address, "tx": tx_id})
        if not body.get("found") and str(body.get("found")).lower() != "true":
            return None
        data = body.get("data") if isinstance(body.get("data"), dict) else body
        return TsaTx(
            tran_id=str(data.get("tran_id") or tx_id),
            amount=_to_decimal(data.get("amount")),
            currency=str(data.get("currency") or ""),
            datetime_text=str(data.get("datetime") or ""),
            from_name=str(data.get("from_name") or ""),
            dt=_parse_ts(data.get("datetime")),
        )

    async def find_syriatel_tx(self, tx_id: str,
                               gsm: Optional[str] = None) -> Optional[TsaTx]:
        """[POLICY:fail-fast] الشرط الثلاثي حرفياً (D12 — CRITICAL): find_tx
        سيريتيل يبحث الوارد والصادر معاً — عملية صادرة (سحب سابق!) يجب ألا
        تُقيَّد إيداعاً أبداً. found **و** status=="1" **و**
        history_type=="incoming"؛ أي إخفاق يوثَّق في last_reject_reason.

        [V8-JOURNEY-FIX] ``gsm`` اختياري — حساب التناوب الذي اختير للرحلة
        (بلا قيمة: وجهة KV الرئيسية كما كان)."""
        await self._resolve_destinations()
        dest_gsm = gsm if gsm else self._syriatel_gsm
        body = await self._send_local({
            "resource": "syriatel", "action": "find_tx",
            "gsm": dest_gsm, "tx": tx_id})
        if not body.get("found") and str(body.get("found")).lower() != "true":
            self.last_reject_reason = None  # غير موجودة — ليست رفضاً منظماً
            return None
        data = body.get("data") if isinstance(body.get("data"), dict) else body
        if str(data.get("history_type") or "") != "incoming":
            self.last_reject_reason = "outgoing"
            return None
        if str(data.get("status")) != "1":
            self.last_reject_reason = f"status={data.get('status')}"
            return None
        self.last_reject_reason = None
        return TsaTx(
            tran_id=str(data.get("tran_id") or tx_id),
            amount=_to_decimal(data.get("amount")),
            currency=str(data.get("currency") or ""),
            datetime_text=str(data.get("datetime") or ""),
            from_name=str(data.get("from_name") or ""),
            dt=_parse_ts(data.get("datetime")),
        )

    # ── ب-6: الأرصدة (مقيدة بالتبريد الداخلي) ─────────────────────────────

    async def _coalesced(self, cache_key: str, factory: Callable[[], Any]) -> Any:
        """[POLICY:fail-fast] تبريد داخلي لحدود المورد: sham balance/logs
        وسيريتيل balance نداء واحد كل ≥30ث — إعادة النتيجة المخزنة بدل
        النداء (مهم لمراقب الرصيد 60د + زر تحديث الأدمن)."""
        now = self._clock()
        cached = self._cooldown_cache.get(cache_key)
        if cached is not None and (now - cached[0]) < _BALANCE_COOLDOWN_S:
            logger.debug("TSA cooldown (%s): نتيجة مخزنة <30ث — لا نداء", cache_key)
            return cached[1]
        result = await factory()
        self._cooldown_cache[cache_key] = (now, result)
        return result

    async def sham_balance(self) -> Decimal:
        """رصيد شام — يعود أرقاماً JSON (مثل 0.05) → Decimal(str()) (D18)."""
        await self._resolve_destinations()

        async def _call() -> dict[str, Any]:
            return await self._send_local(
                {"resource": "shamcash", "action": "balance",
                 "account_address": self._sham_address})
        body = await self._coalesced("sham_balance", _call)
        data = body.get("data") if isinstance(body.get("data"), dict) else body
        return _to_decimal(data.get("balance", 0) if isinstance(data, dict) else 0)

    async def syriatel_balance(self) -> Decimal:
        """رصيد سيريتيل — يعود نصاً ("482500") → Decimal(str()) (D18)."""
        await self._resolve_destinations()

        async def _call() -> dict[str, Any]:
            return await self._send_local(
                {"resource": "syriatel", "action": "balance",
                 "gsm": self._syriatel_gsm})
        body = await self._coalesced("syriatel_balance", _call)
        data = body.get("data") if isinstance(body.get("data"), dict) else body
        return _to_decimal(data.get("balance", 0) if isinstance(data, dict) else 0)


# ── Singleton كسول (نمط الوحدات الخدمية القائمة) ────────────────────────────
_tsa_client: Optional[TsaClient] = None


def get_tsa_client() -> TsaClient:
    """[PHASE_15] العميل المشترك — يُنشأ كسولاً عند أول استخدام ويعاد
    استخدامه (المفاتيح تُقرأ طازجة عند كل استخدام فعلي داخلياً)."""
    global _tsa_client
    if _tsa_client is None:
        _tsa_client = TsaClient()
    return _tsa_client


async def reload_tsa_credentials() -> None:
    """تدوير المفاتيح من اللوحة → إعادة القراءة بلا إعادة تشغيل."""
    if _tsa_client is not None:
        await _tsa_client.reload_credentials()


async def close_tsa_client() -> None:
    global _tsa_client
    if _tsa_client is not None:
        await _tsa_client.aclose()
        _tsa_client = None
