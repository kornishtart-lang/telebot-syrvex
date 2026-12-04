"""services/tsa_transfers.py — عميل TSA الصادر (تحويل/تحقق صادر/شحن)
[PLAN_TSA v2.0 / PHASE_18 — 18-د].

نفس بنية TsaClient (D12: keyword-only · transport · clock · قراءة طازجة
للمفاتيح وPIN: DB-Fernet ثم env · redact_sensitive على كل طلب/رد · الأرقام
تعود نصوصاً/أرقاماً → Decimal(str())) — عميل منفصل يبقي tsa_client.py تحت
ميزانية الأسطر (خطة §6).

العقود (المواصفة §3.4):
  * resolve_sham_recipient — GET resolve (بلا تبريد) → TsaRecipient
  * sham_transfer — POST ?action=transfer&account_address + جسم JSON
    {to_address, amount: str, currency, note, pin} (العنوان في query والباقي
    في الجسم حرفياً) → TsaTransferResult
  * syriatel_transfer_cash — POST ?action=transfer_cash + جسم JSON
    {gsm, to_gsm, amount: str, pin_code} حصراً → TsaTransferResult
  * mobile_recharge — POST ?action=mobile_recharge + جسم {gsm, to_gsm,
    amount: str, pin_code} → TsaRechargeResult (bill_code/recharge_amount/
    tax/fee — amount هو الكامل المخصوم شاملاً الضريبة — E13)
  * find_outgoing_tx — find_tx بالشرط المعكوس (found + status=1 +
    history_type=outgoing) لزر «تحقق صادر» وكاشف العالق (E5)

⚠️ PIN لا يدخل أي سجل أبداً (الخط الأحمر 5) — يُمرَّر حصرياً داخل جسم
النداءات، وكل تسجيل يمر عبر redact_sensitive.
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable, Optional

import httpx

from services.tsa_client import (
    SETTINGS_KEY_TSA_API_KEY,
    _to_decimal,
    _parse_ts,
)
from services.tsa_errors import (
    TsaAuthError,
    TsaTransientError,
)
from utils.log_redaction import redact_sensitive

logger = logging.getLogger(__name__)

# KV المشفرة لـ PIN التحويلات (OD-18 — يُدخل من لوحة المفاتيح SUPER_ADMIN)
SETTINGS_KEY_TSA_TRANSFER_PIN = "tsa_transfer_pin_enc"


@dataclass(frozen=True)
class TsaRecipient:
    """[E9] مستلم شام محلول قبل التأكيد (الاسم يُعرض في التأكيد المزدوج)."""
    address: str
    name: str
    account_number: str


@dataclass(frozen=True)
class TsaTransferResult:
    """نتيجة تحويل صادر (شام/سيريتيل)."""
    tran_id: str
    amount: Decimal
    currency: str
    destination: str
    fee: Optional[Decimal] = None


@dataclass(frozen=True)
class TsaRechargeResult:
    """[E13] نتيجة شحن رصيد هاتفي — amount المخصوم كامل شامل الضريبة والعمولة."""
    bill_code: str
    recharge_amount: Decimal
    tax: Decimal
    fee: Decimal


async def _resolve_local_api_key() -> Optional[str]:
    """قراءة طازجة لمفتاح المحافظ المحلية: DB المشفرة ثم env (عقد aluu)."""
    from services.tsa_client import _decrypt_db_credential, _settings_str

    api_key = None
    try:
        from services.settings_service import settings_service
        enc = await settings_service.get_setting(SETTINGS_KEY_TSA_API_KEY)
        api_key = _decrypt_db_credential(enc, SETTINGS_KEY_TSA_API_KEY)
    except Exception as exc:
        logger.warning("TSA: تعذّرت قراءة مفتاح المحافظ من DB — env (%s)",
                       redact_sensitive(exc))
    if not api_key:
        api_key = _settings_str("TSA_API_KEY", "TSA_API_KEY") or None
    return api_key


async def _resolve_pin() -> Optional[str]:
    """[POLICY:fail-closed] [E10] قراءة طازجة لـ PIN: KV المشفرة حصراً
    (tsa_transfer_pin_enc — Fernet). لا يسقط إلى env أبداً (سر مالي صرف
    يُدخل من لوحة الأدمن فقط) ولا يدخل أي سجل."""
    try:
        from services.settings_service import settings_service
        from utils.security import DecryptionError, decrypt_value

        enc = await settings_service.get_setting(SETTINGS_KEY_TSA_TRANSFER_PIN)
        if not enc or not str(enc).strip():
            return None
        try:
            return decrypt_value(str(enc).strip())
        except DecryptionError:
            logger.error(
                "TSA: فشل فك تشفير PIN التحويلات — مسار الصادر fail-closed")
            return None
    except Exception as exc:
        logger.error("TSA: تعذّرت قراءة PIN التحويلات: %s", redact_sensitive(exc))
        return None


class TsaTransfersClient:
    """عميل الصادر — نفس عقد TsaClient (D12)."""

    def __init__(
        self,
        *,
        base_url_local: str = "https://tsa-api.com/api/v1",
        timeout: float = 30.0,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        clock: Callable[[], float] = time.time,
        sham_address: Optional[str] = None,
        syriatel_gsm: Optional[str] = None,
    ) -> None:
        self._base_url = base_url_local
        self._timeout = timeout
        self._transport = transport
        self._clock = clock
        self._client: Optional[httpx.AsyncClient] = None
        self._sham_address = sham_address
        self._syriatel_gsm = syriatel_gsm
        self.last_reject_reason: Optional[str] = None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url, timeout=self._timeout,
                transport=self._transport)
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
        self._client = None

    async def _send(
        self,
        params: dict[str, Any],
        *,
        method: str = "GET",
        json_body: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        from services.tsa_client import TsaClient  # خريطة الأخطاء نفسها

        api_key = await _resolve_local_api_key()
        if not api_key:
            raise TsaAuthError(
                "مفتاح TSA_API_KEY غير متوفر (لا DB ولا env) — لا يمكن "
                "إرسال أي طلب صادر")
        headers = {"X-Api-Key": api_key}
        raw_body = b""
        if json_body is not None:
            raw_body = json.dumps(
                json_body, separators=(",", ":"), ensure_ascii=False
            ).encode("utf-8")
            headers["Content-Type"] = "application/json"
        client = self._get_client()
        logger.debug("TSA-X -> %s %s", method, redact_sensitive(str(params)))
        try:
            # [RUNTIME-FIX-2b] نفس علّة tsa_client: المسار الفارغ مع base_url
            # يولّد /api/v1/ (شرطة زائدة) → البوابة تعيد 307 بجسم فارغ → كل
            # نداء صادر يفشل. العنوان المطلق الصريح يعيد الصيغة الحرفية
            # الموثقة (GET/POST /api/v1?resource=...) — نفس إصلاح RUNTIME-FIX-2.
            response = await client.request(
                method, self._base_url,
                params={k: str(v) for k, v in params.items()},
                headers=headers, content=raw_body or None)
        except httpx.HTTPError as exc:
            raise TsaTransientError(
                f"فشل شبكة/مهلة في نداء TSA الصادر: {redact_sensitive(exc)}"
            ) from exc
        logger.debug("TSA-X <- %s %s", response.status_code,
                     redact_sensitive(response.text[:500]))
        checker = TsaClient.__new__(TsaClient)  # _check_status دالة نقية
        parsed = TsaClient._parse_json(TsaClient._check_status(checker, response))
        return parsed

    # ── E9: حل اسم المستلم قبل التأكيد ───────────────────────────────────

    async def resolve_sham_recipient(self, to_address: str) -> Optional[TsaRecipient]:
        """[POLICY:fail-fast] GET resolve (بلا تبريد) — None = فشل الحل: يمنع
        التقدم بلا تخمين (E9: أخطاء العنوان غير القابلة للاسترداد)."""
        body = await self._send({
            "resource": "shamcash", "action": "resolve",
            "account_address": self._sham_address or await _env_sham_address(),
            "to_address": to_address})
        if not body.get("found") and str(body.get("found")).lower() != "true":
            return None
        data = body.get("data") if isinstance(body.get("data"), dict) else body
        return TsaRecipient(
            address=str(data.get("address") or to_address),
            name=str(data.get("name") or ""),
            account_number=str(data.get("account_number") or ""))

    # ── التحويلات الصادرة (E3/E10/E11) ────────────────────────────────────

    async def sham_transfer(self, to_address: str, amount: Decimal,
                            currency: str = "SYP",
                            note: str = "") -> TsaTransferResult:
        """[POLICY:fail-closed] POST transfer — العنوان في query والباقي في
        جسم JSON حرفياً. غير تكافؤية: لا retry أبداً عند انقطاع بعد الإرسال
        (E5 — الحالة المجهولة تُدار بتحقق صادر لا بإعادة)."""
        pin = await _resolve_pin()
        if not pin:
            raise TsaAuthError(
                "PIN التحويلات غير مضبوط (KV tsa_transfer_pin_enc) — مسار "
                "الصادر fail-closed")
        body = await self._send(
            {"resource": "shamcash", "action": "transfer",
             "account_address": self._sham_address or await _env_sham_address()},
            method="POST",
            json_body={"to_address": str(to_address),
                       "amount": str(amount), "currency": currency,
                       "note": note, "pin": pin})
        data = body.get("data") if isinstance(body.get("data"), dict) else body
        return TsaTransferResult(
            tran_id=str(data.get("tran_id") or ""),
            amount=_to_decimal(data.get("amount")),
            currency=str(data.get("currency") or currency),
            destination=str(data.get("to_address") or to_address))

    async def syriatel_transfer_cash(self, to_gsm: str,
                                     amount: Decimal) -> TsaTransferResult:
        """[POLICY:fail-closed] POST transfer_cash — to_gsm/amount/pin_code في
        الجسم حصراً (المواصفة حرفياً)."""
        pin = await _resolve_pin()
        if not pin:
            raise TsaAuthError(
                "PIN التحويلات غير مضبوط (KV tsa_transfer_pin_enc) — مسار "
                "الصادر fail-closed")
        body = await self._send(
            {"resource": "syriatel", "action": "transfer_cash"},
            method="POST",
            json_body={"gsm": self._syriatel_gsm or await _env_syriatel_gsm(),
                       "to_gsm": str(to_gsm), "amount": str(amount),
                       "pin_code": pin})
        data = body.get("data") if isinstance(body.get("data"), dict) else body
        return TsaTransferResult(
            tran_id=str(data.get("tran_id") or ""),
            amount=_to_decimal(data.get("amount")),
            currency="SYP",
            destination=str(data.get("beneficiary_gsm") or to_gsm),
            fee=_to_decimal(data.get("fee")) or None)

    async def find_outgoing_tx(self, provider: str, tx: str):
        """[POLICY:fail-fast] [E5] find_tx بالشرط المعكوس حرفياً: found +
        status=1 + history_type=outgoing — لزر «تحقق صادر» وكاشف العالق."""
        from services.tsa_client import TsaTx

        resource = ("syriatel" if provider == "tsa_syriatel" else "shamcash")
        params = {"resource": resource, "action": "find_tx", "tx": tx}
        if provider == "tsa_syriatel":
            params["gsm"] = self._syriatel_gsm or await _env_syriatel_gsm()
        else:
            params["account_address"] = self._sham_address or await _env_sham_address()
        body = await self._send(params)
        if not body.get("found") and str(body.get("found")).lower() != "true":
            self.last_reject_reason = None
            return None
        data = body.get("data") if isinstance(body.get("data"), dict) else body
        if str(data.get("history_type") or "") != "outgoing":
            self.last_reject_reason = f"history_type={data.get('history_type')}"
            return None
        if str(data.get("status")) != "1":
            self.last_reject_reason = f"status={data.get('status')}"
            return None
        self.last_reject_reason = None
        return TsaTx(
            tran_id=str(data.get("tran_id") or tx),
            amount=_to_decimal(data.get("amount")),
            currency=str(data.get("currency") or ""),
            datetime_text=str(data.get("datetime") or ""),
            from_name=str(data.get("from_name") or ""),
            dt=_parse_ts(data.get("datetime")),
        )

    # ── E13: شحن الرصيد الهاتفي ───────────────────────────────────────────

    async def mobile_recharge(self, to_gsm: str, amount: Decimal) -> TsaRechargeResult:
        """[POLICY:fail-closed] POST mobile_recharge — amount هو المبلغ المخصوم
        **كاملاً شاملاً الضريبة والعمولة** (عقد المواصفة §3.3)؛ الرد يوثّق
        recharge_amount الحقيقية + tax + fee."""
        pin = await _resolve_pin()
        if not pin:
            raise TsaAuthError(
                "PIN التحويلات غير مضبوط (KV tsa_transfer_pin_enc) — الشحن "
                "fail-closed")
        body = await self._send(
            {"resource": "syriatel", "action": "mobile_recharge"},
            method="POST",
            json_body={"gsm": self._syriatel_gsm or await _env_syriatel_gsm(),
                       "to_gsm": str(to_gsm), "amount": str(amount),
                       "pin_code": pin})
        data = body.get("data") if isinstance(body.get("data"), dict) else body
        return TsaRechargeResult(
            bill_code=str(data.get("bill_code") or ""),
            recharge_amount=_to_decimal(data.get("recharge_amount")),
            tax=_to_decimal(data.get("tax")),
            fee=_to_decimal(data.get("fee")))


async def _env_sham_address() -> str:
    """[V7-PANEL-DRIVEN-CONFIG] وجهة شام KV-أولاً (ضُبطت من اللوحة) ثم env
    (احتفظنا بالاسم للحد الأدنى من نقاط اللمس)."""
    try:
        from services.settings_service import settings_service
        return await settings_service.get_tsa_sham_address()
    except Exception:
        from services.tsa_client import _settings_str
        return _settings_str("TSA_SHAM_ADDRESS", "TSA_SHAM_ADDRESS")


async def _env_syriatel_gsm() -> str:
    """[V7] رقم سيريتيل KV-أولاً (اللوحة) ثم env."""
    try:
        from services.settings_service import settings_service
        return await settings_service.get_tsa_syriatel_gsm()
    except Exception:
        from services.tsa_client import _settings_str
        return _settings_str("TSA_SYRIATEL_GSM", "TSA_SYRIATEL_GSM")


# ── Singleton كسول (نفس عرف tsa_client) ────────────────────────────────────
_tsa_transfers: Optional[TsaTransfersClient] = None


def get_tsa_transfers() -> TsaTransfersClient:
    global _tsa_transfers
    if _tsa_transfers is None:
        _tsa_transfers = TsaTransfersClient()
    return _tsa_transfers
