"""services/tsa_client.py — عميل TSA الموحد [PLAN_TSA v2.0 / 15-ب-2].

المرجع الحاكم: docs/api/TSA_API_AGENT_SPEC.md · PLAN_TSA_PAYMENTS v2.0.
لا SDK — httpx.AsyncClient بفتحة transport= (الخط الأحمر 1 — نمط aluu).

الهيدران منفصلان داخلياً (D2 — أشهر أخطاء الدمج): X-Api-Key على
/api/v1 للمحافظ المحلية (شام/سيريتيل) حصراً [V18/PHASE_4: بوابة الكريبتو white-label حُذفت]
(white-label + webhook HMAC-SHA512 للكريبتو).

قراءة المفاتيح (عقد aluu): DB المشفرة (Fernet/ADR-0010) ثم env — طازجة
عند كل استخدام بلا كاش (التدوير من اللوحة يسري فوراً). أنواع TSA المختلطة
(D18) ومساعدات غلاف الرد الحي: ``services/tsa_parse.py`` [V15-SPLIT].
التبريد (ب-6): balance كل ≥30ث · كل رد عبر redact_sensitive."""

from __future__ import annotations

import json
import logging
import time
from decimal import Decimal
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
# [V15-SPLIT] أدوات التحليل المنتقلة حرفياً إلى services/tsa_parse.py (حد
# الـ500 — لا تغيير سلوكي) — تعاد تسميتها هنا للأسماء القديمة لأن مستوردين
# قائمين (tsa_transfers واختبارات قديمة) يستوردونها من tsa_client.
from services.tsa_parse import (  # noqa: F401 — إعادة تصدير توافقي
    TsaTx,
    envelope_data as _envelope_data_fn,
    extract_tx_envelope as _extract_tx_envelope_fn,
    tsa_tx_from_row as _tsa_tx_from_row_fn,
    to_decimal as _to_decimal,
    parse_ts as _parse_ts,
)

logger = logging.getLogger(__name__)


async def client_aclose_safe(client: httpx.AsyncClient) -> None:
    """إغلاق آمن لعميل النقل (أفضل جهد — الأخطاء تُسجَّل ولا تُرفع)."""
    try:
        await client.aclose()
    except Exception as exc:  # pragma: no cover
        logger.debug("TSA: تعذر إغلاق عميل النقل: %s", exc)

# ── مفاتيح settings في DB (مشفرة Fernet — لوحة الأدمن تديرها بـ probe حي) ──
SETTINGS_KEY_TSA_API_KEY = "tsa_api_key"
# [V18/PHASE_7/D-19] الاسم المحايد الجديد أولاً بسقوط توافقي للقديم —
# الكتابة الجديدة (شاشة المفتاح الواحد) تذهب للجديد والقديم يظل مقروءاً
# (من ضبط مفتاحه من اللوحة سابقاً يستمر عمله — بلا هجرة بيانات إلزامية).
SETTINGS_KEY_PAYMENT_API_KEY = "payment_api_key_tsa"
# [V18/PHASE_4] مفتاح التاجر tsa_merchant_api_key حُذف مع بوابة white-label

# ── الثوابت الحاكمة (خطة §11 — العقود المثبتة) ─────────────────────────────
TSA_TIMEOUT_SECONDS = 30.0
# [V18/PHASE_10/D-3] ثوابت سياسة المحرك السبعة انتقلت حرفياً إلى بيتها
# المحايد services/payments/policy.py (تحكم المحرك/المصالحة/القاطع — ليست
# خصوصية العميل) — تُعاد هنا بالأسماء نفسها توافقاً مع كل مستورد قائم
# (نمط ADR-0003 · المستوردون التشغيليون يستوردونها من هناك مباشرة).
from services.payments.policy import (  # noqa: F401,E402
    TSA_ABANDON_HOURS,
    TSA_CIRCUIT_THRESHOLD,
    TSA_CIRCUIT_TTL_S,
    TSA_FIND_ATTEMPTS_PER_HOUR,
    TSA_JOURNEY_STALE_MIN,
    TSA_NOT_FOUND_TRIES,
    TSA_RECONCILE_MIN_AGE_S,
)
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


class TsaClient:
    """عميل TSA الموحد — خدمة دفع مستقلة (D1: خارج عقد providers المج冻).

    [V18 / PHASE_4 / D-7] بوابة الكريبتو white-label (الميكسن + مفتاح
    التاجر + عميل crypto) حُذفت كاملة — الكريبتو في V18 بنموذج TXID
    سحبَ (pull) عبر find_usdt_tx لدى مزوّد يملك القدرة (apisyria يوم
    تفعيلها) — لا ويبهوك ولا عناوين مؤقتة (O-4).
    """

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        sham_address: Optional[str] = None,
        syriatel_gsm: Optional[str] = None,
        base_url_local: str = "https://tsa-api.com/api/v1",
        timeout: float = TSA_TIMEOUT_SECONDS,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._explicit_api_key = api_key
        self._api_key: Optional[str] = api_key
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
        self._timeout = timeout
        self._transport = transport
        self._clock = clock
        self._client: Optional[httpx.AsyncClient] = None
        self._creds_resolved: bool = api_key is not None
        # ب-6: نتيجة مخزنة لكل نداء مقيد بالتبريد {key: (ts, value)}
        self._cooldown_cache: dict[str, tuple[float, Any]] = {}
        # [V15] طابع آخر قراءة رصيد ناجحة (لعرض «آخر قراءة ناجحة: قبل X د»
        # في شاشة الأرصدة — تمييز الفشل العابر عن الحالة الصحية للبوابة).
        self.last_balance_ok_ts: Optional[float] = None
        # D12: سبب آخر رفض لسيريتيل (للإداري: "outgoing" / status=N)
        self.last_reject_reason: Optional[str] = None

    # ── المفاتيح: DB المشفرة ثم env — قراءة طازجة (عقد aluu) ────────────

    async def reload_credentials(self) -> None:
        """إعادة قراءة المفاتيح من مصادريها — تستدعيها لوحة الأدمن بعد
        التدوير (بلا إعادة تشغيل: القراءة طازجة أصلاً عند كل استخدام)."""
        self._explicit_api_key = None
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
        # [D-19] القراءة الموحدة المشتركة (tsa_credentials.read_active_api_key):
        # الجديد payment_api_key_tsa ثم القديم tsa_api_key ثم env.
        from services.tsa_credentials import read_active_api_key
        self._api_key = await read_active_api_key()
        self._creds_resolved = True

    # ── طبقة النقل ────────────────────────────────────────────────────────

    def _get_local_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url_local, timeout=self._timeout,
                transport=self._transport)
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await client_aclose_safe(self._client)
        self._client = None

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
        عند عدم الوجود (لا 404) → None.

        [V14-LIVE-ENVELOPE] الغلاف الحي (توثيق tsa-api.com/api/docs):
        ``{success, data: {found, transaction: {tran_id, from_name, to_name,
        currency, amount, datetime, account, note}, account}}`` — كان القراء
        القديم يقرأ ``found`` من **جذر** الرد فيَعُدّ كل عملية حقيقية
        «غير موجودة» → كل رحلة شام كانت تسقط يدوية بعد 3 محاولات (بلاغ
        المالك). الآن: الغلاف يُفكك حرفياً مع توافق الشكل المسطح."""
        await self._resolve_destinations()
        body = await self._send_local({
            "resource": "shamcash", "action": "find_tx",
            "account_address": self._sham_address, "tx": tx_id})
        found, trow = _extract_tx_envelope_fn(body)
        if not found:
            return None
        return _tsa_tx_from_row_fn(trow, tx_id)

    async def find_syriatel_tx(self, tx_id: str,
                               gsm: Optional[str] = None) -> Optional[TsaTx]:
        """[POLICY:fail-fast] الشرط الثلاثي حرفياً (D12 — CRITICAL): find_tx
        سيريتيل يبحث الوارد والصادر معاً — عملية صادرة (سحب سابق!) يجب ألا
        تُقيَّد إيداعاً أبداً. found **و** status=="1" **و**
        history_type=="incoming"؛ أي إخفاق يوثَّق في last_reject_reason.

        [V8-JOURNEY-FIX] ``gsm`` اختياري — حساب التناوب الذي اختير للرحلة
        (بلا قيمة: وجهة KV الرئيسية كما كان).

        [V14-LIVE-ENVELOPE] الغلاف الحي: ``{success, data: {found,
        transaction: {transaction_no, date, from, to, amount, fee, channel,
        status, history_type}, account}}`` — الشرط الثلاثي يُطبَّق على صف
        العملية الفعلي (data.transaction) لا على الجذر كما كان (نفس علة
        شام: كل عملية كانت تُقرأ غير موجودة)."""
        await self._resolve_destinations()
        dest_gsm = gsm if gsm else self._syriatel_gsm
        body = await self._send_local({
            "resource": "syriatel", "action": "find_tx",
            "gsm": dest_gsm, "tx": tx_id})
        found, trow = _extract_tx_envelope_fn(body)
        if not found:
            self.last_reject_reason = None  # غير موجودة — ليست رفضاً منظماً
            return None
        if str(trow.get("history_type") or "") != "incoming":
            self.last_reject_reason = "outgoing"
            return None
        if str(trow.get("status")) != "1":
            self.last_reject_reason = f"status={trow.get('status')}"
            return None
        self.last_reject_reason = None
        # سيريتيل كاش ل.س حصراً — الرد الحي بلا حقل currency (V14-LIVE)
        return _tsa_tx_from_row_fn(trow, tx_id, default_currency="SYP")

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

    async def sham_balances(self) -> dict[str, Decimal]:
        """[V14-LIVE-ENVELOPE] أرصدة شام بكل عملاته — الوثائق الحية:
        ``data.balances = [{currency, balance}, ...]`` (محفظة شام تحمل
        SYP+USD+EUR معاً). كان القارئ القديم يقرأ ``data.balance`` الواحد
        فيعيد صفراً دائماً — شاشة الأرصدة ومؤشر التحوير كانت عمياء. الشكل
        المسطح القديم (عملة وحيدة) مقبول توافقياً."""
        await self._resolve_destinations()

        async def _call() -> dict[str, Any]:
            return await self._send_local(
                {"resource": "shamcash", "action": "balance",
                 "account_address": self._sham_address})
        body = await self._coalesced("sham_balance", _call)
        data = _envelope_data_fn(body)
        out: dict[str, Decimal] = {}
        rows = (data.get("balances")
                if isinstance(data.get("balances"), list) else None)
        if rows:
            for row in rows:
                if isinstance(row, dict):
                    cur = str(row.get("currency") or "").strip().upper()
                    if cur:
                        out[cur] = _to_decimal(row.get("balance"))
        if not out:
            single = data.get("balance", body.get("balance"))
            if single is not None:
                cur = str(data.get("currency") or body.get("currency")
                          or "SYP").strip().upper()
                out[cur] = _to_decimal(single)
        # [V15] نجاح النداء (ولو رصيداً صفراً) = البوابة والمفتاح والوجهة
        # يعملون — طابع النجاح يُحدّث (تمييز الفشل العابر عن الموت الدائم).
        if out:
            self.last_balance_ok_ts = self._clock()
        return out

    async def sham_balance(self) -> Decimal:
        """رصيد شام بالليرة السورية (توافق المستهلكين القائمين — مؤشر
        التحوير وشاشة الأرصدة): ``sham_balances()['SYP']`` و0 إن لم توجد."""
        return (await self.sham_balances()).get("SYP", Decimal("0"))

    async def syriatel_balance(self, gsm: Optional[str] = None) -> Decimal:
        """رصيد سيريتيل — يعود نصاً ("482500") → Decimal(str()) (D18).

        [V22-CAP] ``gsm`` اختياري: رقم حساب بعينه (الحساب الرئيسي إن
        أُهمل — السلوك القائم حرفياً). التبريد ب-6 مفتاحه **لكل حساب**:
        ``syriatel_balance:{gsm}`` فلا يخنق حساباً بحساب (حد الوثائق
        الحية: نداءان في الدقيقة — ≥30ث بين النداءين)."""
        await self._resolve_destinations()
        dest_gsm = gsm if gsm else self._syriatel_gsm

        async def _call() -> dict[str, Any]:
            return await self._send_local(
                {"resource": "syriatel", "action": "balance",
                 "gsm": dest_gsm})
        cache_key = f"syriatel_balance:{dest_gsm or ''}"
        body = await self._coalesced(cache_key, _call)
        data = body.get("data") if isinstance(body.get("data"), dict) else body
        value = _to_decimal(
            data.get("balance", 0) if isinstance(data, dict) else 0)
        # [V15] نجاح النداء (ولو صفراً) = البوابة/المفتاح/الوجهة يعملون.
        self.last_balance_ok_ts = self._clock()
        return value


# ── Singleton كسول (نمط الوحدات الخدمية القائمة) ────────────────────────────
_tsa_client: Optional[TsaClient] = None


def get_tsa_client() -> TsaClient:
    """[PHASE_15] العميل المشترك — يُنشأ كسولاً عند أول استخدام ويعاد
    استخدامه (المفاتيح تُقرأ طازجة عند كل استخدام فعلي داخلياً).

    [V18 / PHASE_2] العنوان الأساس من env الظاهر TSA_BASE_URL (كان معاملاً
    مدفوناً — القيمة الافتراضية نفسها فصفر تغيير سلوك) بنمط _settings_str
    (config.settings مُحاكى في الاختبارات)."""
    global _tsa_client
    if _tsa_client is None:
        base_url = _settings_str("TSA_BASE_URL", "TSA_BASE_URL",
                                 "https://tsa-api.com/api/v1")
        _tsa_client = TsaClient(base_url_local=base_url)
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
