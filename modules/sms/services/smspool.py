"""
SMSPool API Client — طبقة تكامل نقية مع SMSPool API
[PHASE_12] أُعيدت كتابته من aiohttp إلى httpx (عرف المشروع الجديد —
نفس أداة services/providers/aluu.py) مع الحفاظ على نفس سطح الـ API
والسلوك حرفياً (خطة النقل §4.1).

المسؤوليات:
  - التواصل مع SMSPool API فقط
  - Caching للدول والخدمات (ساعة واحدة)
  - تحويل أخطاء API لاستثناءات واضحة
القواعد الصارمة:
  - لا منطق مالي هنا
  - لا تعامل مع DB
  - لا استخدام float في المبالغ المالية الداخلية (Decimal حصراً)

حل مفتاح الـ API (نمط aluu.py — عرف الوجهة): التخزين الأساسي في DB عبر
settings_service بمفتاح ``smspool_api_key`` مشفَّراً Fernet، مع fallback
إلى متغير البيئة SMSPOOL_API_KEY. يُحل المفتاح عند أول استخدام ويمكن
إعادة قراءته عبر reload_credentials().

[PHASE_13] تدوير المفتاح من لوحة الأدمن (مفاتيح API ← تدوير) — المنشئ
يقبل مفتاحاً صريحاً للعميل المؤقت.
"""
import asyncio
import logging
import os
import time
from decimal import Decimal
from typing import Optional

import httpx

from utils.log_redaction import redact_sensitive

logger = logging.getLogger(__name__)

# مفتاح settings_service في DB (قيمة مشفَّرة Fernet) — نفس نمط aluu.
SETTINGS_KEY_SMSPOOL_API_KEY = "smspool_api_key"


class SMSPoolError(Exception):
    """استثناء مخصص لأخطاء SMSPool API"""
    pass


class SMSPoolClient:
    BASE_URL = "https://api.smspool.net"
    CACHE_TTL = 3600  # ساعة واحدة
    # حد المحاولات للـ GET endpoints (retry على 5xx/429/client errors)
    MAX_RETRIES = 3
    # مهلة إجمالية 15 ثانية — نفس aiohttp.ClientTimeout(total=15) في المصدر
    REQUEST_TIMEOUT = 15.0

    def __init__(self, api_key: Optional[str] = None):
        self._countries_cache: list = []
        self._services_cache: list = []
        self._cache_time: float = 0.0
        # [NAV-CAT v3.0 / المرحلة 3 — 3.4] كاش أسعار الدول لكل خدمة:
        # {service_id: (timestamp, rows)} — نفس TTL الكاش الرئيسي.
        self._service_prices_cache: dict = {}
        self._client: Optional[httpx.AsyncClient] = None
        self._cache_lock: asyncio.Lock = asyncio.Lock()  # [BUG-02 FIX]
        self._session_lock: asyncio.Lock = asyncio.Lock()
        # حل المفتاح عند أول استخدام (DB المشفرة ثم env).
        # [PHASE_13] api_key صريح = عميل تحقق مؤقت (probe) بنمط
        # type(live)(api_key=..., secret_key=...) في admin_providers —
        # القيمة None (الافتراضي) تحافظ على سلوك المصدر حرفياً.
        self._api_key: Optional[str] = api_key
        self._creds_resolved: bool = api_key is not None

    # ── حل مفتاح API: DB المشفرة ثم env (نمط aluu.py) ────────────────────

    async def reload_credentials(self) -> None:
        """إعادة قراءة المفتاح من مصادره (DB ثم env) — تُستدعى بعد تدوير
        المفتاح من لوحة الأدمن أو في الاختبارات."""
        self._creds_resolved = False
        await self._resolve_credentials()

    async def _resolve_credentials(self) -> None:
        if self._creds_resolved:
            return
        api_key: Optional[str] = None
        # 1) قاعدة البيانات المشفرة (الأولية العليا)
        try:
            from services.settings_service import settings_service

            enc_key = await settings_service.get_setting(
                SETTINGS_KEY_SMSPOOL_API_KEY)
        except Exception as exc:  # DB معطلة أثناء الإقلاع مثلاً — env يبقى حياً
            logger.warning(
                "SMSPool: تعذّرت قراءة المفتاح من DB (smspool_api_key) — "
                "الاحتياط env: %s", redact_sensitive(exc),
            )
        else:
            api_key = self._decrypt_db_credential(enc_key)
        # 2) متغير البيئة كاحتياط
        if not api_key:
            api_key = os.getenv("SMSPOOL_API_KEY", "") or None
        self._api_key = api_key
        self._creds_resolved = True

    @staticmethod
    def _decrypt_db_credential(encrypted_value) -> Optional[str]:
        """فك قيمة مخزنة مشفرة؛ الفارغة/المفقودة → None.
        فشل فك التشفير = خطأ صاخب في السجل ثم None — السقوط إلى env بدل
        تعطيل الخدمة بصمت (نفس عقد aluu._decrypt_db_credential)."""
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
                "SMSPool: فشل فك تشفير المفتاح smspool_api_key من DB (قيمة "
                "تالفة أو مفتاح تشفير خاطئ أو نص صريح غير مُرحَّل) — السقوط "
                "إلى env. %s", redact_sensitive(exc),
            )
            return None

    # ── طبقة النقل ────────────────────────────────────────────────────────

    async def _get_session(self) -> httpx.AsyncClient:
        # قفل لمنع إنشاء session يتيم عند الاستدعاء المتزامن
        # (ملاحظة: SMS-015 Medium لكن مفتاح لتفادي orphan session في _get/_post)
        async with self._session_lock:
            if self._client is None or self._client.is_closed:
                self._client = httpx.AsyncClient(
                    timeout=httpx.Timeout(self.REQUEST_TIMEOUT))
            return self._client

    async def close(self):
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()

    async def _get(self, path: str, params: dict = None) -> dict | list:
        # استخدام Authorization header بدل إرسال المفتاح كـ URL query param
        # التقاط JSONDecodeError بدل تركها تُطلق ValueError خام
        # Retry على 5xx و429 مع exponential backoff للـ GET endpoints.
        # GET تكافؤي بطبيعته (لا تأثير جانبي) لذا retry آمن. الكود القديم كان يُطلق
        # SMSPoolError فوراً عند أول 503/504 — مما يُسبِّب استرداداً غير ضروري للطلبات
        # النشطة عند فشل عابر في check_sms. الآن نُعيد المحاولة (3 مرات) قبل الإطلاق.
        session = await self._get_session()
        url = f"{self.BASE_URL}{path}"
        headers = await self._auth_headers()
        last_exc: Optional[Exception] = None
        for attempt in range(self.MAX_RETRIES):
            try:
                resp = await session.get(url, params=params, headers=headers)
                if resp.status_code != 200:
                    # retry على 429 و 5xx
                    if (resp.status_code == 429 or resp.status_code >= 500) and attempt < self.MAX_RETRIES - 1:
                        wait_sec = 2 ** attempt
                        logger.warning(
                            f"SMSPool GET {path} returned {resp.status_code} (attempt {attempt+1}/{self.MAX_RETRIES}), "
                            f"retrying in {wait_sec}s"
                        )
                        await asyncio.sleep(wait_sec)
                        continue
                    raise SMSPoolError(f"HTTP {resp.status_code} من SMSPool على {path}")
                try:
                    return resp.json()
                except (ValueError, httpx.HTTPError) as e:
                    # استجابة HTML بدل JSON — نلتقطها بدل traceback مربك
                    body_preview = resp.text[:200]
                    # retry على استجابة non-JSON (قد تكون Cloudflare interstitial مؤقت)
                    if attempt < self.MAX_RETRIES - 1:
                        logger.warning(
                            f"SMSPool GET {path} returned non-JSON (attempt {attempt+1}/{self.MAX_RETRIES}): "
                            f"{body_preview!r} — retrying"
                        )
                        await asyncio.sleep(2 ** attempt)
                        continue
                    raise SMSPoolError(f"SMSPool returned non-JSON on {path}: {e} body={body_preview!r}") from e
            except httpx.HTTPError as e:
                last_exc = e
                # retry على client errors (connection reset, DNS, etc.)
                if attempt < self.MAX_RETRIES - 1:
                    logger.warning(
                        f"SMSPool GET {path} client error (attempt {attempt+1}/{self.MAX_RETRIES}): {e} — retrying"
                    )
                    await asyncio.sleep(2 ** attempt)
                    continue
                raise SMSPoolError(f"خطأ في الاتصال بـ SMSPool: {e}") from e
            except SMSPoolError:
                raise
            except Exception as e:
                last_exc = e
                if attempt < self.MAX_RETRIES - 1:
                    logger.warning(
                        f"SMSPool GET {path} unexpected error (attempt {attempt+1}/{self.MAX_RETRIES}): {e} — retrying"
                    )
                    await asyncio.sleep(2 ** attempt)
                    continue
                raise SMSPoolError(f"Unexpected error from SMSPool on {path}: {e}") from e
        # استنفدنا المحاولات — أطلق آخر استثناء
        raise SMSPoolError(f"SMSPool unreachable after {self.MAX_RETRIES} retries on GET {path}: {last_exc}")

    async def _post(self, path: str, params: dict = None) -> dict:
        # استخدام Authorization header بدل إرسال المفتاح كـ URL query param
        # التقاط JSONDecodeError بدل تركها تُطلق ValueError خام
        # لا retry هنا — POST غير تكافؤي (شراء/إلغاء) وسلوك المصدر حرفياً
        session = await self._get_session()
        url = f"{self.BASE_URL}{path}"
        headers = await self._auth_headers()
        try:
            # data وليس json — نفس ترميز form-urlencoded للمصدر (aiohttp data=)
            resp = await session.post(url, data=params, headers=headers)
            if resp.status_code != 200:
                raise SMSPoolError(f"HTTP {resp.status_code} من SMSPool على {path}")
            try:
                return resp.json()
            except (ValueError, httpx.HTTPError) as e:
                body_preview = resp.text[:200]
                raise SMSPoolError(f"SMSPool returned non-JSON on {path}: {e} body={body_preview!r}") from e
        except httpx.HTTPError as e:
            raise SMSPoolError(f"خطأ في الاتصال بـ SMSPool: {e}") from e
        except SMSPoolError:
            raise
        except Exception as e:
            raise SMSPoolError(f"Unexpected error from SMSPool on {path}: {e}") from e

    async def _auth_headers(self) -> dict:
        """هيدر Authorization: Bearer {key} — المفتاح لا يوضع أبداً في URL
        (متطلب أمني) ولا يُسجَّل (تسجيل الطلبات عبر redact_sensitive)."""
        await self._resolve_credentials()
        return {"Authorization": f"Bearer {self._api_key or ''}"}

    def _is_cache_valid(self) -> bool:
        return (time.time() - self._cache_time) < self.CACHE_TTL

    async def _refresh_cache(self):
        """تحديث cache الدول والخدمات [BUG-02 FIX: asyncio.Lock لمنع race condition]"""
        async with self._cache_lock:
            if self._is_cache_valid():  # double-check بعد اكتساب القفل
                return
            try:
                countries = await self._get("/country/retrieve_all")
                services = await self._get("/service/retrieve_all")
                if isinstance(countries, list):
                    self._countries_cache = countries
                if isinstance(services, list):
                    self._services_cache = services
                self._cache_time = time.time()
                logger.info(f"[SMSPool] Cache مُحدَّث: {len(self._countries_cache)} دولة، {len(self._services_cache)} خدمة")
            except SMSPoolError as e:
                logger.warning(f"[SMSPool] فشل تحديث الـ Cache: {e}")

    async def get_countries(self) -> list[dict]:
        """جلب قائمة الدول مع Cache"""
        if not self._is_cache_valid():
            await self._refresh_cache()
        return self._countries_cache

    async def get_services(self, country_id: str = None) -> list[dict]:
        """جلب قائمة الخدمات مع Cache"""
        if not self._is_cache_valid():
            await self._refresh_cache()
        return self._services_cache

    async def search_services(self, query: str) -> list[dict]:
        """بحث نصي في قائمة الخدمات"""
        services = await self.get_services()
        query_lower = query.lower()
        return [s for s in services if query_lower in s.get("name", "").lower()]

    async def get_balance(self) -> Decimal:
        """جلب رصيد حساب SMSPool بالدولار"""
        # المفتاح الآن في Authorization header (داخل _get) — لا params
        data = await self._get("/request/balance")
        try:
            return Decimal(str(data.get("balance", 0)))
        except (ValueError, TypeError):
            return Decimal("0")

    async def get_service_price(self, country_id: str, service_id: str) -> int:
        """
        تصحيح الـ docstring ليطابق السلواك الفعلي.

        يجلب سعر خدمة في دولة محددة عبر /request/price endpoint
        (Authorization Bearer header — راجع _get لتفاصيل المصادقة).

        الاستجابة قد تكون dict يحتوي "price" أو list من dicts — نتعامل
        مع الحالتين ونتحقق من صحة القيمة قبل الإرجاع.

        المُرجَع: السعر بالسنتات (integer موجب) — لا float في المالية.
        يرفع SMSPoolError عند فشل الاتصال، أو استجابة غير متوقعة، أو سعر ≤ 0.
        """
        # المفتاح في Authorization header — params فقط للبيانات
        params = {
            "country": country_id,
            "service": service_id,
        }
        data = await self._get("/request/price", params=params)
        # تسريب بيانات تسعير تجارية — نُخفيها خلف DEBUG بدل INFO
        logger.debug(f"[SMSPool] price response: country={country_id} service={service_id}")
        # الـ response dict يحتوي على price
        if isinstance(data, dict) and "price" in data:
            price_raw = data["price"]
        elif isinstance(data, list) and len(data) > 0:
            price_raw = data[0].get("price", data[0].get("cost", "0"))
        else:
            raise SMSPoolError(f"استجابة غير متوقعة من SMSPool لطلب السعر: {data}")
        try:
            price_decimal = Decimal(str(price_raw))
            if price_decimal <= 0:
                raise SMSPoolError(f"سعر صفر أو سالب من SMSPool: {price_raw}")
            return int(price_decimal * 100)  # تحويل للسنتات كـ integer
        except (ValueError, TypeError):
            raise SMSPoolError(f"سعر غير صالح من SMSPool: {price_raw}")

    async def get_service_prices(self, service_id: str) -> list[dict]:
        """
        [NAV-CAT v3.0 / المرحلة 3 — 3.4] أسعار ونجاح كل دولة لخدمة واحدة
        عبر POST /request/success_rate (مفتاح service في الـ form — يرجع
        country_id/name/short_name/price بالدولار نصاً).

        مخزَّن مؤقتاً لكل خدمة بنفس CACHE_TTL (ساعة) — نداء واحد لكل
        خدمة لكل ساعة بدل نداء لكل زر دولة.

        المُرجَع: قائمة صفوف الخام كما وردت من المزود.
        يرفع SMSPoolError عند فشل الاتصال أو استجابة غير متوقعة.
        """
        async with self._cache_lock:
            cached = self._service_prices_cache.get(str(service_id))
            if cached and (time.time() - cached[0]) < self.CACHE_TTL:
                return cached[1]
        params = {"service": str(service_id)}
        data = await self._post("/request/success_rate", params=params)
        if not isinstance(data, list):
            raise SMSPoolError(
                f"استجابة غير متوقعة من SMSPool لأسعار الخدمة: {type(data).__name__}")
        async with self._cache_lock:
            self._service_prices_cache[str(service_id)] = (time.time(), data)
        return data

    async def purchase_number(self, country_id: str, service_id: str) -> dict:
        """
        شراء رقم مؤقت من SMSPool.
        المُرجَع: {"order_id": str, "phone": str, "expires_in": int}
        يرفع SMSPoolError عند الفشل.
        """
        # المفتاح في Authorization header — params فقط للبيانات
        params = {
            "country": country_id,
            "service": service_id,
        }
        data = await self._post("/purchase/sms", params=params)

        # التحقق الصارم من schema:
        # success='false' (string) كان يمر لأن not "false" == False لكن "false" == 0 == False أيضاً
        # نعالج كل الحالات المحتملة ونفحص وجود order_id/number صراحةً
        success = data.get("success")
        if success is True or success == 1 or success == "1" or success == "true":
            pass
        else:
            msg = data.get("message", "خطأ غير معروف من SMSPool")
            raise SMSPoolError(f"فشل شراء الرقم: {msg}")

        order_id = data.get("order_id")
        number   = data.get("number")
        if not order_id or not number:
            # KeyError كان يُطلق خاماً لو النجاح بلا order_id/number
            raise SMSPoolError(f"استجابة ناقصة من SMSPool: order_id/number مفقود. raw={data!r}")

        return {
            "order_id": str(order_id),
            "phone": str(number),
            "expires_in": int(data.get("expires_in", 600)),
            "country": data.get("country", ""),
            "service": data.get("service", ""),
        }

    async def check_sms(self, order_id: str) -> dict:
        """
        التحقق من وصول الكود.
        status: 1=انتظار، 3=وصل الكود، 6=ملغي/منتهي
        """
        # المفتاح في Authorization header
        params = {"orderid": order_id}
        data = await self._post("/sms/check", params=params)
        return {
            "status": int(data.get("status", 1)),
            "sms": str(data.get("sms", "")),
            "full_sms": str(data.get("full_sms", "")),
        }

    async def resend_sms(self, order_id: str) -> bool:
        """إعادة إرسال الكود"""
        try:
            # المفتاح في Authorization header
            params = {"orderid": order_id}
            data = await self._post("/sms/resend", params=params)
            return bool(data.get("success"))
        except SMSPoolError:
            return False

    async def cancel_sms(self, order_id: str) -> bool:
        """إلغاء الرقم في SMSPool"""
        try:
            # المفتاح في Authorization header
            params = {"orderid": order_id}
            data = await self._post("/sms/cancel", params=params)
            return bool(data.get("success"))
        except SMSPoolError:
            return False


# Singleton instance
smspool_client = SMSPoolClient()
