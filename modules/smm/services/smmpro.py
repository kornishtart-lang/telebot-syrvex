"""
SMM PRO API Client — طبقة تكامل نقية مع لوحات SMM Panel API v2
[PHASE_14] ميزة جديدة بُنيت من الصفر على عقد المالك الموثَّق (خطة §1.2/§3.2).
النمط حرفياً بنية modules/sms/services/smspool.py القائم لكن بفروقات العقد v2:

  - نقطة نهاية واحدة POST {base_url} لكل الأفعال (services/add/status/
    refill/balance) — لا مسارات متعددة.
  - كل الطلبات POST بترميز form-urlencoded (data=) — المفتاح **معامل
    ``key`` في الجسم دائماً** لا هيدر Bearer ولا URL param (عقد v2).
  - سياسة retry تتبع التكافؤية لا الفعل HTTP: القراءات فقط
    (services/balance/status فردي وجماعي) تُعاد ×3 بـ backoff 2^attempt
    على 429/5xx/جسم غير JSON/أخطاء شبكة؛ الكتابة (add/refill/cancel)
    **لا retry أبداً** (غير تكافؤية — قد تُنشئ طلبات مزدوجة).

المسؤوليات:
  - التواصل مع لوحة SMM v2 فقط (Base URL قابل للضبط — إعداد smmpro_base_url
    ثم env SMMPRO_BASE_URL ثم الثابت الافتراضي — أي لوحة v2 أخرى
    تعمل بتغيير إعدادين فقط: Base URL + المفتاح).
  - كاش خدمات TTL 3600 خلف asyncio.Lock بفحص مزدوج.
  - ترجمة حالات المزوّد الحرفية عبر خريطة §2.4 (لا اجتهاد).
  - تحويل أخطاء API لاستثناء SmmProError واحد.

القواعد الصارمة:
  - لا منطق مالي هنا
  - لا تعامل مع DB
  - لا استخدام float في المبالغ المالية الداخلية (Decimal حصراً)
  - لا HTTP داخل معاملة DB نشطة (CORE-020)

حل مفتاح الـ API (نمط smspool.py — عرف ADR-0022 §2/§4): التخزين الأساسي
في DB عبر settings_service بمفتاح ``smmpro_api_key`` مشفَّراً Fernet، مع
fallback إلى متغير البيئة SMMPRO_API_KEY. يُحل عند أول استخدام ويمكن
إعادة قراءته عبر reload_credentials(). المنشئ يقبل مفتاحاً صريحاً
لعميل probe مؤقت (تدوير المفاتيح من اللوحة — نمط PHASE_13).
"""
import asyncio
import logging
import os
import time
from decimal import Decimal, InvalidOperation
from typing import Optional

import httpx

from utils.log_redaction import redact_sensitive

logger = logging.getLogger(__name__)

# مفتاح settings_service في DB (قيمة مشفَّرة Fernet) — نفس نمط smspool.
SETTINGS_KEY_SMMPRO_API_KEY = "smmpro_api_key"
# مفتاح إعداد نقطة النهاية (خطة §3.9) — أي لوحة v2 أخرى بتغييره.
SETTINGS_KEY_SMMPRO_BASE_URL = "smmpro_base_url"


class SmmProError(Exception):
    """استثناء مخصص لأخطاء SMM PRO API (الاستثناء الوحيد المُطلق للخارج)"""
    pass


# خريطة ترجمة حالات المزوّد الحرفية (خطة §2.4 — لا اجتهاد):
# Pending/Processing/In progress → IN_PROGRESS · Completed → COMPLETED
# Partial → PARTIAL · Canceled → CANCELLED. أي قيمة أخرى → None (تجاهل
# مع تسجيل تحذير من المستدعي).
PROVIDER_STATUS_MAP = {
    "Pending":     "IN_PROGRESS",
    "Processing":  "IN_PROGRESS",
    "In progress":  "IN_PROGRESS",
    "Completed":   "COMPLETED",
    "Partial":     "PARTIAL",
    "Canceled":    "CANCELLED",
}


class SmmProClient:
    DEFAULT_BASE_URL = "https://smmpro.one/api/v2"
    CACHE_TTL = 3600     # ساعة واحدة
    MAX_RETRIES = 3      # القراءات فقط (services/balance/status)
    REQUEST_TIMEOUT = 15.0  # ثوان

    def __init__(self, api_key: Optional[str] = None,
                 base_url: Optional[str] = None):
        self._services_cache: list = []
        self._cache_time: float = 0.0
        self._client: Optional[httpx.AsyncClient] = None
        self._cache_lock: asyncio.Lock = asyncio.Lock()
        self._session_lock: asyncio.Lock = asyncio.Lock()
        # حل المفتاح عند أول استخدام (DB المشفرة ثم env).
        # api_key صريح = عميل تحقق مؤقت (probe) بنمط PHASE_13 — القيمة
        # None (الافتراضي) تحافظ على حل المفتاح الكامل.
        self._api_key: Optional[str] = api_key
        self._creds_resolved: bool = api_key is not None
        # base_url صريح = عميل probe/اختبار بنقطة معرفة؛ وإلا يُحل
        # (إعداد DB ثم env ثم الثابت الافتراضي — نفس سلسلة حل المفتاح).
        self._base_url_override: Optional[str] = base_url
        self._base_url_resolved: bool = base_url is not None

    # ── حل المفتاح وBase URL: DB ثم env (نمط smspool.py) ─────────────────

    async def reload_credentials(self) -> None:
        """إعادة قراءة المفتاح من مصادره (DB ثم env) — تُستدعى بعد تدوير
        المفتاح من لوحة الأدمن أو في الاختبارات. تُعيد حل Base URL أيضاً
        (تدوير اللوحة كلها بتغيير إعدادين)."""
        self._creds_resolved = False
        self._base_url_resolved = False
        await self._resolve_credentials()

    async def _resolve_credentials(self) -> None:
        if not self._creds_resolved:
            if self._api_key is None:
                self._api_key = await self._resolve_api_key()
            self._creds_resolved = True

    @staticmethod
    async def _resolve_api_key() -> Optional[str]:
        """حل المفتاح: DB المشفرة (الأولية العليا) ثم env."""
        api_key: Optional[str] = None
        # 1) قاعدة البيانات المشفرة (الأولية العليا)
        try:
            from services.settings_service import settings_service

            enc_key = await settings_service.get_setting(
                SETTINGS_KEY_SMMPRO_API_KEY)
        except Exception as exc:  # DB معطلة أثناء الإقلاع مثلاً — env يبقى حياً
            logger.warning(
                "SmmPro: تعذّرت قراءة المفتاح من DB (smmpro_api_key) — "
                "الاحتياط env: %s", redact_sensitive(exc),
            )
        else:
            api_key = SmmProClient._decrypt_db_credential(enc_key)
        # 2) متغير البيئة كاحتياط
        if not api_key:
            api_key = os.getenv("SMMPRO_API_KEY", "") or None
        return api_key

    @staticmethod
    def _decrypt_db_credential(encrypted_value) -> Optional[str]:
        """فك قيمة مخزنة مشفرة؛ الفارغة/المفقودة → None.
        فشل فك التشفير = خطأ صاخب في السجل ثم None — السقوط إلى env بدل
        تعطيل الخدمة بصمت (نفس عقد smspool._decrypt_db_credential)."""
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
                "SmmPro: فشل فك تشفير المفتاح smmpro_api_key من DB (قيمة "
                "تالفة أو مفتاح تشفير خاطئ أو نص صريح غير مُرحَّل) — السقوط "
                "إلى env. %s", redact_sensitive(exc),
            )
            return None

    async def _resolve_base_url(self) -> str:
        """حل نقطة النهاية: override الصريح ثم إعداد DB ثم env ثم الافتراضي
        (نفس سلسلة حل المفتاح — خطة §2.2-9)."""
        if self._base_url_override:
            return self._base_url_override
        if self._base_url_resolved:
            return self.DEFAULT_BASE_URL
        # 1) إعداد DB
        url: Optional[str] = None
        try:
            from services.settings_service import settings_service

            url = await settings_service.get_setting(SETTINGS_KEY_SMMPRO_BASE_URL)
        except Exception as exc:
            logger.warning(
                "SmmPro: تعذّرت قراءة smmpro_base_url من DB: %s",
                redact_sensitive(exc),
            )
        url = (str(url).strip() if url else "") or None
        # 2) env ثم 3) الثابت الافتراضي
        if not url:
            url = os.getenv("SMMPRO_BASE_URL", "").strip() or None
        self._base_url_resolved = True
        return url or self.DEFAULT_BASE_URL

    # ── طبقة النقل ────────────────────────────────────────────────────────

    async def _get_session(self) -> httpx.AsyncClient:
        # قفل لمنع إنشاء session يتيم عند الاستدعاء المتزامن (نمط smspool)
        async with self._session_lock:
            if self._client is None or self._client.is_closed:
                self._client = httpx.AsyncClient(
                    timeout=httpx.Timeout(self.REQUEST_TIMEOUT))
            return self._client

    async def close(self):
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()

    async def aclose(self) -> None:
        """اسم عرف الوجهة (عقد aclose في provider_base) — نفس الإغلاق."""
        await self.close()

    def _check_error_payload(self, data) -> None:
        """عقد أخطاء v2: أي رد يحوي مفتاح error = فشل صريح مهما كان كود
        HTTP (غالباً 200) — يُترجم SmmProError(نص الخطأ)."""
        if isinstance(data, dict) and "error" in data:
            raise SmmProError(str(data.get("error") or "خطأ غير معروف من المزوّد"))

    async def _post_action(self, action: str, params: Optional[dict] = None,
                           retriable: bool = False) -> dict | list:
        """دالة الطلب الموحَّدة: POST form-urlencoded إلى {base_url} بحقول
        key + action + معاملات الفعل. المفتاح في الجسم حصراً — لا يوضع في
        URL ولا في هيدر ولا يُسجَّل (redact_sensitive يحرس كل مسار تسجيل).

        retriable=True (القراءات فقط): 3 محاولات بـ backoff 2^attempt على
        429/5xx/جسم غير JSON/أخطاء شبكة (نفس خوارزمية _get في smspool).
        retriable=False (الكتابة add/refill/cancel): فشل واحد يُطلق فوراً
        — لا retry أبداً (غير تكافؤية)."""
        session = await self._get_session()
        url = await self._resolve_base_url()
        await self._resolve_credentials()
        body = {"key": self._api_key or "", "action": action}
        if params:
            body.update(params)
        last_exc: Optional[Exception] = None
        for attempt in range(self.MAX_RETRIES if retriable else 1):
            try:
                # data= وليس json= — ترميز form-urlencoded (عقد v2)
                resp = await session.post(url, data=body)
                if resp.status_code != 200:
                    if retriable and (resp.status_code == 429 or resp.status_code >= 500) \
                            and attempt < self.MAX_RETRIES - 1:
                        wait_sec = 2 ** attempt
                        logger.warning(
                            "SmmPro action=%s returned %s (attempt %s/%s) — retrying in %ss",
                            action, resp.status_code, attempt + 1, self.MAX_RETRIES, wait_sec,
                        )
                        await asyncio.sleep(wait_sec)
                        continue
                    raise SmmProError(f"HTTP {resp.status_code} من Smm Pro على action={action}")
                try:
                    data = resp.json()
                except (ValueError, httpx.HTTPError) as e:
                    body_preview = resp.text[:200]
                    if retriable and attempt < self.MAX_RETRIES - 1:
                        # استجابة HTML بدل JSON — قد تكون صفحة وسيطة مؤقتة
                        logger.warning(
                            "SmmPro action=%s non-JSON (attempt %s/%s): %r — retrying",
                            action, attempt + 1, self.MAX_RETRIES, body_preview,
                        )
                        await asyncio.sleep(2 ** attempt)
                        continue
                    raise SmmProError(
                        f"SmmPro returned non-JSON on action={action}: {e} body={body_preview!r}"
                    ) from e
                # عقد الأخطاء: error في الجسم = فشل صريح (لا retry عليه —
                # خطأ منطقي من اللوحة مثل Incorrect link يتكرر حتماً).
                self._check_error_payload(data)
                return data
            except SmmProError:
                raise
            except httpx.HTTPError as e:
                last_exc = e
                if retriable and attempt < self.MAX_RETRIES - 1:
                    logger.warning(
                        "SmmPro action=%s client error (attempt %s/%s): %s — retrying",
                        action, attempt + 1, self.MAX_RETRIES, e,
                    )
                    await asyncio.sleep(2 ** attempt)
                    continue
                raise SmmProError(f"خطأ في الاتصال بـ Smm Pro: {e}") from e
            except Exception as e:
                last_exc = e
                if retriable and attempt < self.MAX_RETRIES - 1:
                    logger.warning(
                        "SmmPro action=%s unexpected error (attempt %s/%s): %s — retrying",
                        action, attempt + 1, self.MAX_RETRIES, e,
                    )
                    await asyncio.sleep(2 ** attempt)
                    continue
                raise SmmProError(f"Unexpected error from Smm Pro on action={action}: {e}") from e
        # استنفدنا المحاولات — أطلق آخر استثناء
        raise SmmProError(
            f"SmmPro unreachable after {self.MAX_RETRIES} retries on action={action}: {last_exc}")

    # ── الكاش (نمط _refresh_cache في smspool: تحديث واحد خلف القفل) ──────

    def _is_cache_valid(self) -> bool:
        return (time.time() - self._cache_time) < self.CACHE_TTL

    async def _refresh_cache(self):
        """تحديث كاش الخدمات [asyncio.Lock لمنع race condition + فحص مزدوج]

        [NAV-CAT v3.0 / المرحلة 1 — P-62] انقطاع صادق: فشل التحديث مع كاش
        **فارغ** يرفع SmmProError (تلتقطه مسارات الخطأ القائمة في المعالجات
        فتعرض «الخدمة غير متاحة مؤقتاً») بدل إعادة كاش فارغ صامت يظهر
        للعميل كـ«0 منصة · صفحة 1/1». فشل التحديث مع كاش قديم **غير فارغ**
        يُبقي الكاش القديم (متاح قديم أفضل من لا شيء) مع تحذير — ولا
        يُحدَّث ``_cache_time`` فتُعاد محاولة التحديث في النداء التالي.
        """
        async with self._cache_lock:
            if self._is_cache_valid():  # double-check بعد اكتساب القفل
                return
            try:
                services = await self._post_action("services", retriable=True)
                if not isinstance(services, list):
                    # كائن غير متوقع — استجابة مكسورة = فشل تحديث (لا كاش
                    # فارغ يُوسَم صالحاً كما كان يحدث)
                    raise SmmProError(
                        f"SmmPro services: استجابة غير قائمة ({type(services).__name__})")
                self._services_cache = services
                self._cache_time = time.time()
                logger.info("[SmmPro] Cache مُحدَّث: %d خدمة", len(self._services_cache))
            except SmmProError as e:
                if self._services_cache:
                    logger.warning(
                        f"[SmmPro] فشل تحديث الـ Cache — تقديم الكاش القديم "
                        f"({len(self._services_cache)} خدمة): {e}")
                    return
                # كاش فارغ + فشل تحديث = انقطاع فعلي — إشارة فشل صادقة
                logger.warning(f"[SmmPro] فشل تحديث الـ Cache والكاش فارغ — انقطاع: {e}")
                raise

    # ── نقاط النهاية (السطح الكامل — لا يجوز إسقاط واحدة) ────────────────

    async def get_services(self) -> list[dict]:
        """جلب قائمة الخدمات مع Cache (TTL 3600)"""
        if not self._is_cache_valid():
            await self._refresh_cache()
        return self._services_cache

    async def search_services(self, query: str) -> list[dict]:
        """بحث نصي محلي في الخدمات — فلترة substring على name + category
        معاً (اللوحات تضع المنصة في الفئة)."""
        services = await self.get_services()
        query_lower = query.lower()
        return [
            s for s in services
            if query_lower in str(s.get("name", "")).lower()
            or query_lower in str(s.get("category", "")).lower()
        ]

    async def get_balance(self) -> Decimal:
        """جلب رصيد حساب المزوّد بالدولار — الفشل يعيد Decimal("0") لا
        استثناء (نمط smspool: الرصيد صفر عرضاً مع سطر تنبيه مستقل)."""
        data = await self._post_action("balance", retriable=True)
        try:
            return Decimal(str(data.get("balance", 0)))
        except (ValueError, TypeError, InvalidOperation):
            return Decimal("0")

    async def create_order(self, service_id: str, link: str,
                           quantity: int) -> dict:
        """إنشاء طلب (action=add) — كتابة: لا retry أبداً.
        المُرجَع: {"order_id": str, "charge": Decimal أو None}
        يرفع SmmProError إن وُجد error أو غاب order (تحقق صريح قبل
        الإرجاع — نمط purchase_number)."""
        params = {"service": service_id, "link": link, "quantity": quantity}
        data = await self._post_action("add", params=params, retriable=False)
        if not isinstance(data, dict) or "order" not in data or data.get("order") in (None, ""):
            raise SmmProError(f"استجابة ناقصة من SmmPro: order مفقود. raw={data!r}")
        charge: Optional[Decimal] = None
        try:
            charge = Decimal(str(data.get("charge")))
        except (ValueError, TypeError, InvalidOperation):
            charge = None
        # الرابط لا يُسجَّل خاماً أبداً — المفتاح والرابط مقنّعان في كل السجلات
        logger.info(
            "[SmmPro] create_order service=%s qty=%s → provider_order_id=%s (link مقنّع)",
            service_id, quantity, redact_sensitive(str(data.get("order"))),
        )
        return {"order_id": str(data.get("order")), "charge": charge}

    async def get_order_status(self, provider_order_id: str) -> dict:
        """حالة طلب واحد (action=status&order=…) — قراءة تكافؤية.
        المُرجَع: {"status": str (الحالة الداخلية المترجمة §2.4),
        "charge": Decimal, "start_count": int أو None,
        "remains": int أو None, "currency": str}."""
        params = {"order": provider_order_id}
        data = await self._post_action("status", params=params, retriable=True)
        if not isinstance(data, dict):
            raise SmmProError(f"استجابة غير متوقعة من SmmPro على status: {data!r}")
        raw_status = str(data.get("status", ""))
        internal_status = PROVIDER_STATUS_MAP.get(raw_status)
        if internal_status is None:
            # قيمة مجهولة — تُمرَّر كما هي بعد علمها UNKNOWN ليقررها
            # المستدعي (تجاهل مع تسجيل تحذير — خطة §2.4)
            logger.warning(
                "[SmmPro] حالة مزوّد غير معروفة %r للطلب %s — تجاهل",
                raw_status, redact_sensitive(str(provider_order_id)),
            )
            internal_status = f"UNKNOWN:{raw_status}"
        try:
            charge = Decimal(str(data.get("charge", 0)))
        except (ValueError, TypeError, InvalidOperation):
            charge = Decimal("0")
        try:
            start_count = int(data.get("start_count")) if data.get("start_count") is not None else None
        except (ValueError, TypeError):
            start_count = None
        try:
            remains = int(data.get("remains")) if data.get("remains") is not None else None
        except (ValueError, TypeError):
            remains = None
        return {
            "status": internal_status,
            "charge": charge,
            "start_count": start_count,
            "remains": remains,
            "currency": str(data.get("currency", "USD")),
        }

    async def get_orders_status_bulk(self, provider_order_ids: list) -> dict:
        """حالة دفعة طلبات (action=status&orders=CSV — ≤100 خارجياً) —
        قراءة تكافؤية. كل مفتاح: إما كائن حالة مُطبَّع كما الفردي أو
        {"error": ...} تُمرَّر كما هي (المستدعي يقرر)."""
        orders_csv = ",".join(str(o) for o in provider_order_ids)
        params = {"orders": orders_csv}
        data = await self._post_action("status", params=params, retriable=True)
        if not isinstance(data, dict):
            raise SmmProError(f"استجابة غير متوقعة من SmmPro على status الجماعي: {data!r}")
        normalized: dict = {}
        for key, value in data.items():
            if isinstance(value, dict) and "error" in value:
                # طلب مجهول لدى المزوّد — يُمرَّر كما هو
                normalized[key] = {"error": str(value.get("error", ""))}
                continue
            if not isinstance(value, dict):
                normalized[key] = {"error": f"استجابة غير صالحة: {value!r}"}
                continue
            raw_status = str(value.get("status", ""))
            internal_status = PROVIDER_STATUS_MAP.get(raw_status)
            if internal_status is None:
                logger.warning(
                    "[SmmPro] حالة مزوّد غير معروفة %r في status الجماعي للطلب %s",
                    raw_status, redact_sensitive(str(key)),
                )
                internal_status = f"UNKNOWN:{raw_status}"
            try:
                charge = Decimal(str(value.get("charge", 0)))
            except (ValueError, TypeError, InvalidOperation):
                charge = Decimal("0")
            try:
                start_count = int(value.get("start_count")) if value.get("start_count") is not None else None
            except (ValueError, TypeError):
                start_count = None
            try:
                remains = int(value.get("remains")) if value.get("remains") is not None else None
            except (ValueError, TypeError):
                remains = None
            normalized[key] = {
                "status": internal_status,
                "charge": charge,
                "start_count": start_count,
                "remains": remains,
                "currency": str(value.get("currency", "USD")),
            }
        return normalized

    async def request_refill(self, provider_order_id: str) -> bool:
        """طلب تعبئة (action=refill) — كتابة: لا retry.
        {"refill": "1"} → True؛ أي خطأ → False مع تسجيل (يبتلع
        SmmProError — نمط resend_sms)."""
        try:
            params = {"order": provider_order_id}
            data = await self._post_action("refill", params=params, retriable=False)
            if isinstance(data, dict) and str(data.get("refill", "")) == "1":
                return True
            logger.warning(
                "[SmmPro] refill رد غير معروف للطلب %s: %r",
                redact_sensitive(str(provider_order_id)), data,
            )
            return False
        except SmmProError as e:
            logger.warning(
                "[SmmPro] فشل طلب التعبئة للطلب %s: %s",
                redact_sensitive(str(provider_order_id)), e,
            )
            return False

    async def try_cancel(self, provider_order_id: str) -> bool:
        """إلغاء (action=cancel — غير موثَّق في صفحة SMM PRO) — كتابة: لا
        retry. **مختبَر خلف علم ``smm_cancel_enabled``**: العلم false →
        يعيد False فوراً بلا نداء (OD-2). true → يرسل ويفسّر الرد (بعض
        اللوحات تعيد {"cancel": ...} وأخرى خطأ)."""
        try:
            enabled_raw = "false"
            try:
                from services.settings_service import settings_service

                enabled_raw = await settings_service.get_setting("smm_cancel_enabled", "false")
            except Exception:
                enabled_raw = "false"
            if str(enabled_raw or "false").lower() != "true":
                return False
            params = {"order": provider_order_id}
            data = await self._post_action("cancel", params=params, retriable=False)
            if isinstance(data, dict) and ("cancel" in data or "order" in data):
                return True
            return False
        except SmmProError as e:
            logger.warning(
                "[SmmPro] فشل الإلغاء للطلب %s: %s",
                redact_sensitive(str(provider_order_id)), e,
            )
            return False


# Singleton instance
smmpro_client = SmmProClient()
