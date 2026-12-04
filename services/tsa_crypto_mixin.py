"""services/tsa_crypto_mixin.py — الكريبتو (white-label + توقيع webhook)
[PLAN_TSA v2.0 / PHASE_16 — فصل من tsa_client.py احتراماً لحد الـ500 سطر
(الخط الأحمر 9 — «أي وظيفة جديدة لا تدخل ميزانية ملف قائم → ملف جديد»)].

العقد العام محفوظ حرفياً: TsaClient يرث TsaCryptoMixin فتبقى الدالتان
``TsaClient.create_crypto_white_label`` و``TsaClient.verify_crypto_webhook``
بأسمائهما المثبتة (خطة §11).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
from decimal import Decimal
from typing import Any

import httpx

from services.tsa_errors import TsaAuthError, TsaTransientError
from utils.log_redaction import redact_sensitive

logger = logging.getLogger(__name__)


class TsaCryptoMixin:
    """الكريبتو: POST /v1/payment/white-label + HMAC-SHA512 على الجسم الخام."""

    def _get_crypto_client(self) -> httpx.AsyncClient:
        if self._crypto_client is None:
            self._crypto_client = httpx.AsyncClient(
                base_url=self._base_url_crypto, timeout=self._timeout,
                transport=self._transport)
        return self._crypto_client

    async def create_crypto_white_label(
        self,
        amount: Decimal,
        *,
        currency: str = "USDT",
        network: str,
        order_id: str,
        lifetime_minutes: int,
        under_paid_coverage: int,
    ) -> dict[str, Any]:
        """[POLICY:fail-closed] POST /v1/payment/white-label بهيدر
        merchant_api_key حرفياً (ليس Authorization ولا X-Api-Key — D2).
        القيم تُقص قبل الاستدعاء في المستدعي (D17)."""
        await self._resolve_credentials()
        if not self._merchant_api_key:
            raise TsaAuthError(
                "مفتاح TSA_MERCHANT_API_KEY غير متوفر (لا DB ولا env) — لا "
                "يمكن إنشاء عنوان كريبتو")
        body = {
            "amount": str(amount),
            "currency": currency,
            "network": network,
            "order_id": order_id[:100],  # ≤100 محرف (الوثائق الحية)
            "lifetime": int(lifetime_minutes),
            "under_paid_coverage": int(under_paid_coverage),
        }
        raw = json.dumps(body, separators=(",", ":"), ensure_ascii=False)
        client = self._get_crypto_client()
        logger.debug("TSA-CRYPTO -> POST /v1/payment/white-label body=%s",
                     redact_sensitive(raw))
        try:
            response = await client.post(
                "/v1/payment/white-label",
                content=raw.encode("utf-8"),
                headers={"merchant_api_key": self._merchant_api_key,
                         "Content-Type": "application/json"})
        except httpx.HTTPError as exc:
            raise TsaTransientError(
                f"فشل شبكة/مهلة في إنشاء عنوان كريبتو: {redact_sensitive(exc)}"
            ) from exc
        logger.debug("TSA-CRYPTO <- %s %s", response.status_code,
                     redact_sensitive(response.text[:500]))
        parsed = self._parse_json(self._check_status(response))
        data = parsed.get("data") if isinstance(parsed.get("data"), dict) else parsed
        return data

    async def verify_crypto_webhook(self, raw_body: bytes, hmac_header: str) -> bool:
        """[POLICY:fail-closed] عقد TSA الكريبتو: HMAC-SHA512 على الجسم الخام
        بلا طابع زمني (هيدر HMAC). قراءة طازجة للسر (نمط aluu._webhook_secret
        — تحترم التدوير الفوري)."""
        await self._resolve_credentials()
        secret = self._merchant_api_key
        if not secret:
            logger.error(
                "TSA: نداء webhook بلا TSA_MERCHANT_API_KEY (لا DB ولا env) — مرفوض")
            return False
        expected = hmac.new(
            secret.encode("utf-8"), raw_body, hashlib.sha512).hexdigest()
        return hmac.compare_digest(
            expected, (hmac_header or "").strip().lower())
