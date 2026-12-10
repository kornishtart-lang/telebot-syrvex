"""tests/payments/fakes.py — فيك العقود المطابق حرفياً لـ§4 [V18 / PHASE_3 / D-22].

**محرك برهان كل الرحلات الخاملة** (كريبتو TXID · فئات الشحن): يعيد الأشكال
الحرفية المجمّدة من §4 من الخطة (نقل توثيق apisyria) بحالاتها كلها:

  * found=true / found=false (كائن account يعود في الحالتين — §4.3/§4.4)
  * amount=null في شام (لا ائتمان آلي — §4.4)
  * count=0 (لم تصل بعد — §4.5) · عنصر واحد (قيد ذري) · تعدد عناصر
    لنفس TXID (غموض ambiguous_txid — §4.5)
  * فئات §4.6 الحرفية الثلاث · شحن §4.7 بلا billcode
  * أخطاء HTTP 400/401/403/404/405/429/500/502/503 عبر شجرة الأخطاء (§4.8)
  * الغلاف الناقص (نجاح بلا data) والمهلة/الانقطاع (حالتان مجهولتان)

⚠️ **لا يُسجَّل في السجل أبداً** (D-21) — حقن مباشر في الاختبارات حصراً.
القدرات المُعادة = قدرات apisyria الحرفية (D-10/D-22) — عليها تُبرهن
الرحلات الخاملة فتظهر للمرة الأولى يوم تفعيل مزوّد يملك القدرة بلا أي
سطر كود جديد.

الثلاث نسخ لنص واحد (عرف الخطة): قواعد التطبيع هنا = docstring السقالة =
APISYRIA_AGENT_SPEC.md §3 — أي تعديل يوم التفعيل يُعكس في الثلاث معاً
(R-9: الفيك أولاً).
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any, Optional

import httpx

from services.payments.base import (
    AccountBalance,
    LinkedAccount,
    NormalizedIncomingTx,
    NormalizedRechargeResult,
    NormalizedUsdtTx,
    PaymentProvider,
    ProviderCapabilities,
    ProviderStatus,
    RechargeCategory,
    RECHARGE_COMPLETED,
    RECHARGE_FAILED_KNOWN,
    RECHARGE_UNKNOWN,
)
from services.payments.errors import (
    ProviderAuthError,
    ProviderBadRequestError,
    ProviderError,
    ProviderForbiddenError,
    ProviderNotFoundError,
    ProviderRateLimitedError,
    ProviderTransientError,
    ProviderUnknownStateError,
)

# ── القيم الحرفية من §4 (البيانات التجريبية الموثقة) ───────────────────────

PROBE_LITERAL = {
    "success": True, "message": "API is working.",
    "user": {"uid": "A123456", "name": "Demo Developer",
             "email": "developer@example.com"},
    "limits": {"max_linked_accounts": 10},
}

ACCOUNTS_LITERAL = {
    "success": True,
    "data": {
        "syriatel": [{"gsm": "0930000001", "cash_code": "123456"}],
        "shamcash": [{"account_address": "a1b2c3d4e5f60718293a4b5c6d7e8f90"}],
        "usdt-bep20": [{"network": "bep20", "address": "0x1111111111111111111111111111111111111111"}],
        "usdt-trc20": [{"network": "trc20", "address": "TJRabPrwbZy45sbavfcjinPJC18kjpRTv8"}],
        "tron": [{"network": "trx", "address": "TJRabPrwbZy45sbavfcjinPJC18kjpRTv8"}],
        "mtn": [{"phone": "0940000001", "wallet_number": "8078000000000001"}],
        "binance": [{"binance_uid": "12345678"}],
    },
}

SYRIATEL_TX_FOUND = {
    "success": True,
    "data": {
        "found": True,
        "transaction": {"transaction_no": "600000001",
                        "date": "2026-05-01 11:20:00",
                        "from": "0930000002", "to": "0930000001",
                        "amount": "25000"},
        "account": {"gsm": "0930000001", "cash_code": "123456"},
    },
}

SHAM_TX_FOUND = {
    "success": True,
    "data": {
        "found": True,
        "transaction": {"tran_id": "700000001", "from_name": "Demo Customer",
                        "to_name": "Demo Merchant", "currency": "SYP",
                        "amount": 25000, "datetime": "2026-05-01 10:15:00",
                        "account": "f0e1d2c3b4a596870102030405060708",
                        "note": "Order 1001"},
        "account": {"account_address": "a1b2c3d4e5f60718293a4b5c6d7e8f90"},
    },
}

# حالة §4.4 الموثقة: amount قد تكون null صراحة — لا ائتمان آلي
SHAM_TX_AMOUNT_NULL = {
    "success": True,
    "data": {
        "found": True,
        "transaction": {"tran_id": "700000002", "from_name": "Demo Customer",
                        "to_name": "Demo Merchant", "currency": "SYP",
                        "amount": None, "datetime": "2026-05-01 10:20:00",
                        "account": "f0e1d2c3b4a596870102030405060708",
                        "note": ""},
        "account": {"account_address": "a1b2c3d4e5f60718293a4b5c6d7e8f90"},
    },
}

USDT_TX_FOUND = {
    "success": True,
    "data": {
        "network": "bep20", "token": "USDT",
        "address": "0x1111111111111111111111111111111111111111",
        "transactions": [{"txid": "0xabab8bdc5e9f0123456789abcdef0123456789abcdef0123456789abcdef012345",
                          "from": "0x2222222222222222222222222222222222222222",
                          "to": "0x1111111111111111111111111111111111111111",
                          "amount": "13.7", "token": "USDT", "network": "bep20",
                          "datetime": "2026-05-01 10:15:00"}],
        "count": 1, "range": None,
    },
}

# تعدد عناصر لنفس TXID (§4.5): عدة تحويلات داخل عملية واحدة = غموض
USDT_TX_MULTI = {
    "success": True,
    "data": {
        "network": "bep20", "token": "USDT",
        "address": "0x1111111111111111111111111111111111111111",
        "transactions": [
            {"txid": "0xabab8bdc5e9f0123456789abcdef0123456789abcdef0123456789abcdef012345",
             "from": "0x2222222222222222222222222222222222222222",
             "to": "0x1111111111111111111111111111111111111111",
             "amount": "13.7", "token": "USDT", "network": "bep20",
             "datetime": "2026-05-01 10:15:00"},
            {"txid": "0xabab8bdc5e9f0123456789abcdef0123456789abcdef0123456789abcdef012345",
             "from": "0x3333333333333333333333333333333333333333",
             "to": "0x1111111111111111111111111111111111111111",
             "amount": "2.3", "token": "USDT", "network": "bep20",
             "datetime": "2026-05-01 10:15:00"},
        ],
        "count": 2, "range": None,
    },
}

USDT_TX_EMPTY = {
    "success": True,
    "data": {"network": "bep20", "token": "USDT",
             "address": "0x1111111111111111111111111111111111111111",
             "transactions": [], "count": 0, "range": None},
}

RECHARGE_CATEGORIES_LITERAL = {
    "success": True,
    "data": {"items": [
        {"category": "1.92", "price": "2"},
        {"category": "2.88", "price": "3"},
        {"category": "3.84", "price": "4"},
    ]},
}

RECHARGE_SUCCESS = {
    "success": True,
    "data": {
        "source_account": {"gsm": "0930000001"}, "target_gsm": "0930000008",
        "selected_category": "1.92", "sent_amount": "2",
        "recharge_amount": "1.92", "fee_amount": "0", "tax": "0.08",
        "message": "تم الشحن بنجاح",
    },
}

BALANCES_LITERAL = {
    "success": True,
    "data": {"balances": [
        {"currency": "USD", "balance": 12.5},
        {"currency": "SYP", "balance": "482500"},
    ]},
}


def _dec(value: Any) -> Optional[Decimal]:
    """قاعدة §4.0/2: «نصاً أو رقماً» → Decimal(str()) · null تبقى None."""
    if value is None or value == "":
        return None
    return Decimal(str(value))


# ── فيك المزوّد (الرحلات تستهلكه مباشرة) ───────────────────────────────────

class ApisyriaFake(PaymentProvider):
    """فيك مطابق للعقود المجمّدة §4 — قدرات apisyria الحرفية.

    الاستعمال (حقن مباشر — لا تسجيل في السجل أبداً D-21):
        fake = ApisyriaFake()
        fake.sham_rows["700000001"] = SHAM_TX_FOUND   # سيناريو شام
        fake.error_on("find_sham_tx", error_for_status(429, "طلبات كثيرة"))
    """

    name = "apisyria"
    capabilities = ProviderCapabilities(
        crypto_txid_networks=("TRC20", "BEP20"),
        recharge_categories=True,
        incoming_only_find_tx=True,
    )

    def __init__(self) -> None:
        # سيناريوهات قابلة للضبط لكل اختبار:
        self.syriatel_rows: dict[str, dict] = {}      # tx → جسم حرفي
        self.sham_rows: dict[str, dict] = {}
        self.usdt_rows: dict[tuple[str, str], dict] = {}  # (network,txid) → جسم
        self.categories_body: dict = RECHARGE_CATEGORIES_LITERAL
        self.recharge_body: dict = RECHARGE_SUCCESS
        self.balances_body: dict = BALANCES_LITERAL
        self._errors: dict[str, ProviderError] = {}
        # عدادات الاستدعاء (للبراهين: نداء واحد لكل صف — D-11)
        self.calls: dict[str, int] = {}
        self.recharge_calls: list[dict] = []

    # ── حقن الأخطاء (حالات §4.8 الثماني) ─────────────────────────────

    def error_on(self, method: str, exc: ProviderError) -> None:
        self._errors[method] = exc

    def _gate(self, method: str) -> None:
        self.calls[method] = self.calls.get(method, 0) + 1
        err = self._errors.get(method)
        if err is not None:
            raise err

    # ── الواجهة ──────────────────────────────────────────────────────

    async def probe(self) -> ProviderStatus:
        self._gate("probe")
        return ProviderStatus(
            ok=True, message=PROBE_LITERAL["message"],
            uid=PROBE_LITERAL["user"]["uid"],
            display_name=PROBE_LITERAL["user"]["name"],
            max_linked_accounts=PROBE_LITERAL["limits"]["max_linked_accounts"])

    async def list_accounts(self) -> list[LinkedAccount]:
        """نستهلك حصراً: syriatel/shamcash/usdt-bep20/usdt-trc20 (§4.2/2)."""
        self._gate("list_accounts")
        out: list[LinkedAccount] = []
        data = ACCOUNTS_LITERAL["data"]
        for row in data.get("syriatel", []):
            out.append(LinkedAccount(
                kind="syriatel", network="", address=str(row["gsm"]),
                cash_code=(str(row["cash_code"])
                           if row.get("cash_code") is not None else None)))
        for row in data.get("shamcash", []):
            out.append(LinkedAccount(
                kind="shamcash", network="",
                address=str(row["account_address"])))
        for row in data.get("usdt-bep20", []):
            out.append(LinkedAccount(
                kind="usdt", network="BEP20", address=str(row["address"])))
        for row in data.get("usdt-trc20", []):
            out.append(LinkedAccount(
                kind="usdt", network="TRC20", address=str(row["address"])))
        return out

    async def balances(self) -> list[AccountBalance]:
        self._gate("balances")
        out: list[AccountBalance] = []
        for row in self.balances_body.get("data", {}).get("balances", []):
            out.append(AccountBalance(
                account="apisyria", currency=str(row["currency"]),
                balance=_dec(row["balance"]) or Decimal("0")))
        return out

    async def find_syriatel_tx(self, tx: str,
                               gsm: str) -> Optional[NormalizedIncomingTx]:
        """§4.3: بحث وارد حصراً — لا status ولا history_type في الرد
        أصلاً (لا شرط ثلاثي — D-4). gsm رقم أو كود كاش (D-17)."""
        self._gate("find_syriatel_tx")
        body = self.syriatel_rows.get(tx)
        if not body:
            return None  # found=false حرفياً (كائن account يعود لكن لا حاجة له)
        trow = body["data"]["transaction"]
        return NormalizedIncomingTx(
            tx_id=str(trow["transaction_no"]),
            amount=_dec(trow["amount"]),
            currency="SYP",
            datetime_text=str(trow["date"]),
            from_info=str(trow["from"]))

    async def find_sham_tx(self, tx: str,
                           account_address: str) -> Optional[NormalizedIncomingTx]:
        """§4.4: amount قد تكون null → amount=None (لا ائتمان آلي —
        السبب amount_null عند المحرك). الحقل tran_id (لا transaction_no)."""
        self._gate("find_sham_tx")
        body = self.sham_rows.get(tx)
        if not body:
            return None
        trow = body["data"]["transaction"]
        return NormalizedIncomingTx(
            tx_id=str(trow["tran_id"]),
            amount=_dec(trow["amount"]),
            currency=str(trow["currency"]),
            datetime_text=str(trow["datetime"]),
            from_info=str(trow["from_name"]))

    async def find_usdt_tx(
            self, network: str, address: str,
            txid: str) -> list[NormalizedUsdtTx]:
        """§4.5: count=0 → [] · count≥1 → عناصر NormalizedUsdtTx كاملة
        (المحرك يقرر: عنصر واحد = قيد ذري · تعدد = ambiguous_txid)."""
        self._gate("find_usdt_tx")
        key = (network.upper(), txid.lower().removeprefix("0x"))
        body = self.usdt_rows.get(key, USDT_TX_EMPTY)
        data = body.get("data", {})
        return [NormalizedUsdtTx(
            txid=str(t["txid"]), from_address=str(t["from"]),
            to_address=str(t["to"]), amount=_dec(t["amount"]) or Decimal("0"),
            token=str(t["token"]), network=str(t["network"]),
            datetime_text=str(t["datetime"]))
            for t in data.get("transactions", [])]

    async def recharge_categories(self) -> list[RechargeCategory]:
        """§4.6 الحرفي: ثلاث فئات (1.92/2.88/3.84 بأسعار 2/3/4)."""
        self._gate("recharge_categories")
        items = self.categories_body.get("data", {}).get("items", [])
        return [RechargeCategory(category=str(i["category"]),
                                 price=_dec(i["price"]) or Decimal("0"))
                for i in items]

    async def mobile_recharge(
            self, *, source: str, target_gsm: str, category: Optional[str],
            amount: Optional[Decimal],
            idempotency_key: Optional[str],
    ) -> NormalizedRechargeResult:
        """§4.7: نجاح = success:true بلا billcode — ref هو idempotency_key
        المُرسل من عندنا (D-4/D-11)."""
        self._gate("mobile_recharge")
        self.recharge_calls.append({
            "source": source, "target_gsm": target_gsm,
            "category": category, "amount": amount,
            "idempotency_key": idempotency_key})
        data = self.recharge_body.get("data", {})
        if self.recharge_body.get("success") is False:
            return NormalizedRechargeResult(
                outcome=RECHARGE_FAILED_KNOWN,
                detail=str(self.recharge_body.get("error") or ""))
        return NormalizedRechargeResult(
            outcome=RECHARGE_COMPLETED,
            ref=str(idempotency_key or ""),
            recharge_amount=_dec(data.get("recharge_amount")),
            sent_amount=_dec(data.get("sent_amount")),
            tax=_dec(data.get("tax")),
            fee=_dec(data.get("fee_amount")),
            detail=str(data.get("message") or ""))

    async def aclose(self) -> None:
        return None

    # ── مساعدو سيناريوهات الاختبارات (لا عقد من §4 — عدة فقط) ───────

    def add_syriatel_found(self, tx: str, amount: Any = "25000") -> None:
        from datetime import datetime, timedelta, timezone
        fresh = (datetime.now(timezone.utc) - timedelta(minutes=1)
                 ).strftime("%Y-%m-%d %H:%M:%S")
        self.syriatel_rows[tx] = {
            "success": True, "data": {
                "found": True,
                "transaction": {"transaction_no": tx,
                                "date": fresh,
                                "from": "0930000002", "to": "0930000001",
                                "amount": amount},
                "account": {"gsm": "0930000001", "cash_code": "123456"}}}

    def add_sham_found(self, tx: str, amount: Any = 25000) -> None:
        from datetime import datetime, timedelta, timezone
        fresh = (datetime.now(timezone.utc) - timedelta(minutes=1)
                 ).strftime("%Y-%m-%d %H:%M:%S")
        self.sham_rows[tx] = {
            "success": True, "data": {
                "found": True,
                "transaction": {"tran_id": tx, "from_name": "Demo Customer",
                                "to_name": "Demo Merchant", "currency": "SYP",
                                "amount": amount,
                                "datetime": fresh,
                                "account": "f0e1d2c3", "note": "Order 1001"},
                "account": {"account_address": "a1b2c3d4"}}}

    def add_usdt_single(self, network: str, txid: str,
                        amount: str = "13.7") -> None:
        from datetime import datetime, timedelta, timezone
        fresh = (datetime.now(timezone.utc) - timedelta(minutes=1)
                 ).strftime("%Y-%m-%d %H:%M:%S")
        clean = txid.lower().removeprefix("0x")
        self.usdt_rows[(network.upper(), clean)] = {
            "success": True, "data": {
                "network": network.lower(), "token": "USDT",
                "address": "0x1111",
                "transactions": [{"txid": f"0x{clean}", "from": "0x2222",
                                  "to": "0x1111", "amount": amount,
                                  "token": "USDT", "network": network.lower(),
                                  "datetime": fresh}],
                "count": 1, "range": None}}

    def add_usdt_multi(self, network: str, txid: str) -> None:
        clean = txid.lower().removeprefix("0x")
        self.usdt_rows[(network.upper(), clean)] = USDT_TX_MULTI


# ── فيك مستوى HTTP (برهان ج-1: الغلاف الحرفي عبر envelope) ──────────────────

def apisyria_mock_handler(literal: dict,
                          status: int = 200) -> httpx.MockTransport:
    """شبكة وهمية تعيد جسم §4 الحرفي (لبرهان فك الغلاف — جدول ج-1)."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json=literal)
    return httpx.MockTransport(handler)


def http_error_handler(status: int, *,
                       retry_after: int = 0) -> httpx.MockTransport:
    """شبكة وهمية تعيد خطأ §4.8 حرفياً (مع Retry-After عند 429)."""
    def handler(request: httpx.Request) -> httpx.Response:
        headers = {"Retry-After": str(retry_after)} if retry_after else {}
        return httpx.Response(
            status, headers=headers,
            json={"success": False,
                  "error": f"HTTP {status} (سيناريو ج-1)"})
    return httpx.MockTransport(handler)


def timeout_handler() -> httpx.MockTransport:
    """مهلة الشبكة (حالة مجهولة — D-12)."""
    def handler(request: httpx.Request) -> httpx.Response:
        raise TimeoutError("mock timeout")
    return httpx.MockTransport(handler)


# ── الأخطاء الثمانية الموثقة (جدول معاملات ج-1) ────────────────────────────

ALL_HTTP_ERROR_STATUSES = (400, 401, 403, 404, 405, 429, 500, 503)

ERROR_CONSTRUCTORS = {
    400: lambda: ProviderBadRequestError("400 — طلب غير صالح"),
    401: lambda: ProviderAuthError("401 — مفتاح غير صحيح"),
    403: lambda: ProviderForbiddenError("403 — غير مسموح"),
    404: lambda: ProviderNotFoundError("404 — غير موجود"),
    405: lambda: ProviderBadRequestError("405 — طريقة غير مدعومة"),
    429: lambda: ProviderRateLimitedError(
        "429 — طلبات كثيرة", retry_after=30),
    500: lambda: ProviderTransientError("500 — خطأ داخلي"),
    503: lambda: ProviderTransientError("503 — غير متاح"),
}

UNKNOWN_STATE_CONSTRUCTOR = lambda: ProviderUnknownStateError(  # noqa: E731
    "انقطاع بلا رد")


__all__ = [
    "ApisyriaFake",
    "PROBE_LITERAL",
    "ACCOUNTS_LITERAL",
    "SYRIATEL_TX_FOUND",
    "SHAM_TX_FOUND",
    "SHAM_TX_AMOUNT_NULL",
    "USDT_TX_FOUND",
    "USDT_TX_MULTI",
    "USDT_TX_EMPTY",
    "RECHARGE_CATEGORIES_LITERAL",
    "RECHARGE_SUCCESS",
    "BALANCES_LITERAL",
    "apisyria_mock_handler",
    "http_error_handler",
    "timeout_handler",
    "ALL_HTTP_ERROR_STATUSES",
    "ERROR_CONSTRUCTORS",
    "UNKNOWN_STATE_CONSTRUCTOR",
    "RECHARGE_COMPLETED",
    "RECHARGE_FAILED_KNOWN",
    "RECHARGE_UNKNOWN",
]
