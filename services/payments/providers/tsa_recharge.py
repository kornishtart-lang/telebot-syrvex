"""services/payments/providers/tsa_recharge.py — شحن رصيد الموبايل عبر TSA
[PLAN_TSA v2.0 / PHASE_18 — 18-د] · [V18/PHASE_1 — منتقل من
services/tsa_transfers.py قصّاً ولصقاً بلا إعادة كتابة (تحديث الاستيرادات
حصراً) مع بتر نداءات الصادر الأربعة (resolve_sham_recipient ·
sham_transfer · syriatel_transfer_cash · find_outgoing_tx) — مسار السحب
حُذف نهائياً (O-1) ولا مسار مال صادر من البوت سوى الشحن].

نفس بنية TsaClient (D12: keyword-only · transport · clock · قراءة طازجة
للمفاتيح وPIN: DB-Fernet ثم env · redact_sensitive على كل طلب/رد · الأرقام
تعود نصوصاً/أرقاماً → Decimal(str())) — عميل منفصل يبقي tsa_client.py تحت
ميزانية الأسطر (خطة §6).

العقد (المواصفة §3.4 — [V18.1/F1-1] مصحح بدليل ميداني 2026-12-08،
الانحراف #V18.1-DEV-1): رد ``mobile_recharge`` الحي الذي رصدته تجربة
المالك على مزوّد TSA حقيقي هو **مظروف** ``success`` + ``data`` بلا
``bill_code`` أصلاً، والعمولة فيه ``fee_amount`` لا ``fee``:
  * mobile_recharge — POST ?action=mobile_recharge + جسم {gsm, to_gsm,
    amount: str, pin_code} → مظروف {success, data:{recharge_amount,
    tax, fee_amount, (bill_code اختياري)}} — amount هو الكامل المخصوم
    شاملاً الضريبة (E13) · النجاح يُقرأ من مظروف success:true حصراً
    (قرار F-O5/استبدال A-1) · مظروف success:false مع HTTP 200 = فشل
    أعمال معلوم → TsaPermanentError برسالة المزوّد (لا مجهولة أبداً).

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
    _to_decimal,
)
from services.tsa_errors import (
    TsaAuthError,
    TsaPermanentError,
    TsaTransientError,
)
from utils.log_redaction import redact_sensitive

logger = logging.getLogger(__name__)

# KV المشفرة لـ PIN التحويلات (OD-18 — يُدخل من لوحة المفاتيح SUPER_ADMIN)
SETTINGS_KEY_TSA_TRANSFER_PIN = "tsa_transfer_pin_enc"
# [V18/PHASE_7/D-19/D-20] الاسم المحايد الجديد أولاً (شاشة PIN تكتب هنا)
# بسقوط توافقي للقديم — القراءة الجديدة→القديمة في _resolve_pin أدناه.
SETTINGS_KEY_PAYMENT_TRANSFER_PIN = "payment_transfer_pin_tsa"


@dataclass(frozen=True)
class TsaRechargeResult:
    """[E13] نتيجة شحن رصيد هاتفي — amount المخصوم كامل شامل الضريبة والعمولة.

    [V18.1/F1-2] ``success``/``message`` حقلان جديدان بقيمتين افتراضيتين
    آمنتين (استبدال A-1): النجاح يُقرأ من مظروف الرد لا من حضور
    bill_code (الرد الحي لا يحمله أصلاً — دليل ميداني 2026-12-08)."""
    bill_code: str
    recharge_amount: Decimal
    tax: Decimal
    fee: Decimal
    success: bool = True
    message: str = ""


async def _resolve_local_api_key() -> Optional[str]:
    """قراءة طازجة لمفتاح المحافظ المحلية: القراءة الموحدة المشتركة
    [D-19] (tsa_credentials.read_active_api_key — الجديد ثم القديم ثم env)."""
    from services.tsa_credentials import read_active_api_key
    return await read_active_api_key()


async def _resolve_pin() -> Optional[str]:
    """[POLICY:fail-closed] [E10] قراءة طازجة لـ PIN: KV المشفرة حصراً
    ([D-19] الجديد payment_transfer_pin_tsa أولاً ثم القديم
    tsa_transfer_pin_enc — Fernet). لا يسقط إلى env أبداً (سر مالي صرف
    يُدخل من لوحة الأدمن فقط) ولا يدخل أي سجل."""
    try:
        from services.settings_service import settings_service
        from utils.security import DecryptionError, decrypt_value

        for kv_key in (SETTINGS_KEY_PAYMENT_TRANSFER_PIN,
                       SETTINGS_KEY_TSA_TRANSFER_PIN):
            enc = await settings_service.get_setting(kv_key)
            if not enc or not str(enc).strip():
                continue
            try:
                return decrypt_value(str(enc).strip())
            except DecryptionError:
                logger.error(
                    "TSA: فشل فك تشفير PIN التحويلات (%s) — مسار الصادر "
                    "fail-closed", kv_key)
                continue
        return None
    except Exception as exc:
        logger.error("TSA: تعذّرت قراءة PIN التحويلات: %s", redact_sensitive(exc))
        return None


class TsaTransfersClient:
    """عميل شحن TSA — نفس عقد TsaClient (D12). [V18] الصادر بُتر (O-1)."""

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

    # [V18 / PHASE_1 / O-1] نداءات الصادر الأربعة (resolve_sham_recipient ·
    # sham_transfer · syriatel_transfer_cash · find_outgoing_tx) حُذفت مع
    # مسار السحب — لم يبقَ في هذا العميل سوى الشحن (منتج مباع لا سحباً).

    # ── E13: شحن الرصيد الهاتفي ───────────────────────────────────────────

    async def mobile_recharge(self, to_gsm: str, amount: Decimal) -> TsaRechargeResult:
        """[POLICY:fail-closed] POST mobile_recharge — amount هو المبلغ المخصوم
        **كاملاً شاملاً الضريبة والعمولة** (عقد المواصفة §3.3)؛ الرد يوثّق
        recharge_amount الحقيقية + tax + fee.

        [V18.1/F1-2 — استبدال A-1] النجاح يُقرأ من مظروف ``success`` في جذر
        الرد (بسقوط توافقي إلى ``data.success`` إن وُجد) — الرد الحي لا يحمل
        ``bill_code`` أصلاً (دليل ميداني 2026-12-08). ``fee`` تُقرأ من
        ``fee_amount`` أولاً ثم ``fee`` (توافق خلفي مع رد V16 الحرفي).
        مظروف ``success:false`` مع HTTP 200 = **فشل أعمال معلوم** → رفع
        TsaPermanentError برسالة المزوّد (يُترجم فشلاً معلوماً → استرداد
        فوري آمن E4 — لا يصنَّف مجهولاً أبداً)."""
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
        # [V18.1/F1-2] مظروف success من الجذر أولاً بسقوط توافقي إلى data
        success_raw = body.get("success", data.get("success", True))
        success = str(success_raw).strip().lower() not in ("false", "0", "no")
        if not success:
            # فشل أعمال معلوم داخل HTTP 200 — رسالة المزوّد إن وُجدت
            message = str(
                body.get("message") or data.get("message") or "")[:200]
            raise TsaPermanentError(
                f"فشل الشحن لدى المزوّد (success:false)"
                f"{f': {message}' if message else ''}")
        return TsaRechargeResult(
            bill_code=str(data.get("bill_code") or ""),
            recharge_amount=_to_decimal(data.get("recharge_amount")),
            tax=_to_decimal(data.get("tax")),
            fee=_to_decimal(data.get("fee_amount")
                            if data.get("fee_amount") is not None
                            else data.get("fee")),
            success=True,
            message=str(body.get("message") or "")[:200])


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
