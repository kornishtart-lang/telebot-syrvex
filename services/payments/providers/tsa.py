"""services/payments/providers/tsa.py — مزوّد TSA (المنفَّذ الوحيد في V18)
[V18 / PHASE_2 / O-3 / O-7 / D-4 / D-10 / D-21].

غلاف فوق ``tsa_client.py`` المُجرَّب **بلا أي تغيير سلوكه** (بوابة الانحدار
11 — TSA يعمل كما في V16 حرفياً):
  * find_syriatel_tx: الشرط الثلاثي D12 (found + status=1 + incoming) يعيش
    داخل tsa_client منذ V14/V16 — يُطبَّع هنا إلى NormalizedIncomingTx
    (يعيد None للصادر/غير المحسوم — D-4: التطبيع داخل المزوّد).
  * find_usdt_tx: يرفع ProviderNotFoundError دائماً (قدرة فارغة — D-10:
    TSA لا يملك نقطة find_tx للكريبتو أصلاً → زر USDT مخفي على TSA).
  * recharge_categories: قائمة فارغة (مبلغ حر).
  * mobile_recharge: يفوّض إلى tsa_recharge (العقد الباقي بعد بتر الصادر)
    ويرجع النتيجة الموحدة — [V18.1/F1-3 — استبدال A-1] دلالة نجاح TSA
    الحديثة: مظروف ``success:true`` = مكتمل فوراً (bill_code إن حضر
    يُخزّن إضافياً — والرد الحي لا يحمله أصلاً) · المهلة/5xx/جسم فاسد =
    حالة مجهولة (لا استرداد — D-12). قاعدة bill_code (M-1) تقاعدت لمسار
    الشحن بقرار F-O5 — كانت ميراثاً من transfer_cash المحذوف (O-1).

أخطاء TSA تُترجم عبر errors.to_provider_error إلى الشجرة الموحدة (التي
تزدوج بالوراثة مع أصناف TSA القائمة فكل except قائم يبقى صحيحاً).

المفاتيح (D-6/D-19): KV أولاً مشفرة Fernet ثم env — داخل tsa_client/
tsa_recharge كما هو قائم (payment_api_key_tsa يسقط توافقياً إلى
tsa_api_key القديم — يسري من PHASE_7 مع شاشة المفتاح الموحدة).
"""
from __future__ import annotations

import logging
from decimal import Decimal
from typing import Optional

from services.payments.base import (
    AccountBalance,
    LinkedAccount,
    NormalizedIncomingTx,
    NormalizedRechargeResult,
    NormalizedUsdtTx,
    PaymentProvider,
    ProviderCapabilities,
    ProviderStatus,
    RECHARGE_COMPLETED,
    RECHARGE_UNKNOWN,
)
from services.payments.errors import (
    ProviderNotFoundError,
    to_provider_error,
)
from services.tsa_errors import TsaError

logger = logging.getLogger(__name__)


def _norm_amount(value) -> Optional[Decimal]:
    """تطبيع مبلغ «نص أو رقم» (§4.0/2) → Decimal | None (null تبقى None)."""
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except Exception:  # pragma: no cover — برهان الفيك ج-1
        return None


class TSAProvider(PaymentProvider):
    """تنفيذ الواجهة المحايدة فوق عميل TSA الحي (V16 كما هو)."""

    name = "tsa"
    capabilities = ProviderCapabilities(
        crypto_txid_networks=(),          # لا كريبتو على TSA (D-10)
        recharge_categories=False,        # مبلغ حر (D-10)
        incoming_only_find_tx=False,      # TSA يبحث الوارد والصادر (منطلق D12)
    )
    # [V18/PHASE_4] D12: سبب آخر رفض لسيريتيل (للإداري: "outgoing" / status=N)
    # — يُزامَن من العميل بعد كل find (عقد V16 نفسه — بوابة الانحدار 11).
    last_reject_reason: Optional[str] = None

    # ── وصول مفرد إلى العملاء القائمين (لا عملاء جدد — انحدار 11) ──────

    def _client(self):
        from services.tsa_client import get_tsa_client
        return get_tsa_client()

    def _recharge_client(self):
        from services.payments.providers.tsa_recharge import get_tsa_transfers
        return get_tsa_transfers()

    # ── الواجهة ──────────────────────────────────────────────────────────

    async def probe(self) -> ProviderStatus:
        """GET ?resource=status (§1) — 200 + success:true = نجاح.

        [V18/PHASE_4] الأخطاء **تُرفع** مترجمةً (شجرة payments.errors) لا
        تُبتلع — المستهلك (watch_tsa_health/شاشة فحص الاتصال) يميز 403
        (اشتراك) عن بقية الأعطال بقراءة نوع الخطأ (سلوك V16 نفسه)."""
        try:
            body = await self._client().health_check()
        except TsaError as exc:
            raise to_provider_error(exc) from exc
        user = body.get("user") if isinstance(body.get("user"), dict) else {}
        limits = (body.get("limits")
                  if isinstance(body.get("limits"), dict) else {})
        message = str(body.get("message") or "")
        ok = str(body.get("success", "true")).lower() != "false"
        return ProviderStatus(
            ok=ok, message=message,
            uid=str(user.get("uid") or ""),
            display_name=str(user.get("name") or ""),
            max_linked_accounts=int(limits.get("max_linked_accounts") or 0),
        )

    async def list_accounts(self) -> list[LinkedAccount]:
        """الحسابات المرتبطة كما تعيدها TSA (تُعرض في لوحة الوجهات)."""
        rows = await self._client().list_accounts()
        out: list[LinkedAccount] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            if row.get("gsm") is not None:
                out.append(LinkedAccount(
                    kind="syriatel", network="",
                    address=str(row.get("gsm") or ""),
                    cash_code=(str(row["cash_code"])
                               if row.get("cash_code") is not None else None)))
            elif row.get("account_address") is not None:
                out.append(LinkedAccount(
                    kind="shamcash", network="",
                    address=str(row.get("account_address") or "")))
            elif row.get("address") is not None:
                network = str(row.get("network") or "").upper()
                out.append(LinkedAccount(
                    kind="usdt", network=network,
                    address=str(row.get("address") or "")))
        return out

    # [V18/PHASE_4] أخطاء القراءة لكل حساب على حدة (سلوك V16: شام وسيريتيل
    # مستقلان — فشل أحدهما لا يمنع قراءة الآخر ولا يُخفي تحذيره).
    # [V18/PHASE_7] القيمة كائن الخطأ الموحّد نفسه (ليس نصاً) — المستهلك
    # يصنّفه بالنوع (ProviderAuthError…) أو يعرضه نصاً — لا تغيير سلوكي.
    balances_errors: dict[str, Exception] = {}

    @property
    def last_balance_ok_ts(self) -> Optional[float]:
        """طابع آخر قراءة رصيد ناجحة من العميل المشترك (V15) — وكيل حي
        للمستهلكين المحايدين (شاشة الأرصدة تقرؤه getattr بلا نقطة دخول
        خاصة في الواجهة المجمّدة)."""
        try:
            return getattr(self._client(), "last_balance_ok_ts", None)
        except Exception:
            return None

    async def balances(self) -> list[AccountBalance]:
        """أرصدة شام بكل عملاته (§25 كما هو قائم) + رصيد سيريتيل.

        القراءتان مستقلتان (عرف V16): فشل حساب يُسجَّل في ``balances_errors``
        ولا يمنع قراءة الآخر — النتيجة جزئية والمستهلك يعرض تحذير الحساب
        الفاشل بمعزل عن الناجح (مراقب الرصيد وشاشة الأرصدة)."""
        client = self._client()
        out: list[AccountBalance] = []
        self.balances_errors = {}
        try:
            sham_map = await client.sham_balances()
            for currency, balance in sham_map.items():
                out.append(AccountBalance(
                    account="shamcash", currency=currency, balance=balance))
        except TsaError as exc:
            err = to_provider_error(exc)
            self.balances_errors["shamcash"] = err
            logger.warning("TSA balance (شام كاش): %s", err)
        try:
            out.append(AccountBalance(
                account="syriatel", currency="SYP",
                balance=await client.syriatel_balance()))
        except TsaError as exc:
            err = to_provider_error(exc)
            self.balances_errors["syriatel"] = err
            logger.warning("TSA balance (سيريتيل كاش): %s", err)
        return out

    async def syriatel_balance_for(self, gsm: str) -> Decimal:
        """[V22-CAP] رصيد حساب سيريتيل بعينه (ل.س) — سعة الاستقبال.

        زر مزامنة الأدمن ومهمة السعة المجدولة يقرآن كل حساب على حدة
        (الرئيسي والإضافيون — القبض على «الممتلئ» منها). التبريد الداخلي
        ب-6 مفتاحه لكل gsm فالنداءان المتتاليان على حسابين مختلفين
        مسموحان (حد الوثائق: نداءان/دقيقة). الأخطاء من الشجرة الموحدة
        حصراً (D-4) — 429 يحمل retry_after ويحترمه المستهلك."""
        client = self._client()
        try:
            return await client.syriatel_balance(str(gsm or "").strip() or None)
        except TsaError as exc:
            raise to_provider_error(exc) from exc

    async def find_sham_tx(self, tx: str,
                           account_address: str) -> Optional[NormalizedIncomingTx]:
        """find_tx شام (الوارد حصراً — تأكيد حي) — None = غير موجودة.

        الوجهة تُحل داخلياً من KV/env كما في V16 (بوابة الانحدار 11)؛
        المعامل يُقبل للواجهة ويُوثَّق: TSA يقرأ وجهته من ضبط اللوحة.
        """
        client = self._client()
        try:
            found = await client.find_sham_tx(tx)
        except TsaError as exc:
            raise to_provider_error(exc) from exc
        self.last_reject_reason = getattr(client, "last_reject_reason", None)
        if found is None:
            return None
        amount = _norm_amount(found.amount)
        if amount is None:
            return None
        return NormalizedIncomingTx(
            tx_id=str(found.tran_id or tx),
            amount=amount,
            currency=str(found.currency or "SYP"),
            datetime_text=str(found.datetime_text or ""),
            from_info=str(found.from_name or ""),
            dt=found.dt,
        )

    async def find_syriatel_tx(self, tx: str,
                               gsm: str) -> Optional[NormalizedIncomingTx]:
        """find_tx سيريتيل — الشرط الثلاثي D12 داخل tsa_client (D-4):
        الصادر/غير المحسوم → None (حرفياً كما في V16). gsm = حساب التناوب
        المحفوظ في provider_gsm (TH-4) أو الوجهة الرئيسية."""
        client = self._client()
        try:
            found = await client.find_syriatel_tx(tx, gsm or None)
        except TsaError as exc:
            raise to_provider_error(exc) from exc
        self.last_reject_reason = getattr(client, "last_reject_reason", None)
        if found is None:
            return None
        amount = _norm_amount(found.amount)
        if amount is None:
            return None
        return NormalizedIncomingTx(
            tx_id=str(found.tran_id or tx),
            amount=amount,
            currency=str(found.currency or "SYP"),
            datetime_text=str(found.datetime_text or ""),
            from_info=str(found.from_name or ""),
            dt=found.dt,
        )

    async def find_usdt_tx(
            self, network: str, address: str,
            txid: str) -> list[NormalizedUsdtTx]:
        """TSA لا يملك find_tx للكريبتو — رفض صريح دائماً (قدرة فارغة
        D-10): الرحلة لا تظهر أصلاً على TSA، وأي استدعاء مباشر = خطأ
        معلوم لا صمت ولا تظاهر بعمل."""
        raise ProviderNotFoundError(
            "TSA لا يوفّر find_tx للكريبتو (قدرة فارغة — D-10): زر USDT "
            "مخفي على TSA ويعود يوم تفعيل مزوّد يملك القدرة")

    async def recharge_categories(self):
        """TSA = مبلغ حر — قائمة فارغة (D-10: زر الفئات مخفي)."""
        return []

    async def mobile_recharge(
            self, *, source: str, target_gsm: str, category: Optional[str],
            amount: Optional[Decimal],
            idempotency_key: Optional[str],
    ) -> NormalizedRechargeResult:
        """شحن TSA بمبلغ حر (V16 حرفياً): source/category/idempotency_key
        تُتجاهل (TSA لا يعرفها — الوجهة المصدر من ضبط المزوّد والعقد بلا
        فئات ومفتاح المفتاح APISYRIA §20) — amount إلزامي هنا.

        دلالة النجاح [V18.1/F1-3 — قرار F-O5/استبدال A-1]: مظروف
        ``success:true`` (يقرؤه المحلل من جذر الرد) = مكتمل فوراً —
        ``ref`` = bill_code إن حضر وإلا سليم بمرجع داخلي (رقم الطلب
        يعرضه المحرك). ``success:false`` مع HTTP 200 يرفع المحلل
        TsaPermanentError قبل الوصول هنا (فشل معلوم → استرداد فوري E4).
        الحالة المجهولة تبقى حصراً للمهلة/5xx/جسم غير قابل للتحليل
        (لا استرداد تلقائي — D-12). فشل معلوم آخر = أخطاء TSA المعروفة
        (400/401/403/404/405/429).
        """
        if amount is None:
            raise ProviderNotFoundError(
                "شحن TSA يتطلب مبلغاً حراً (amount) — الفئات قدرة "
                "apisyria حصراً (D-10)")
        client = self._recharge_client()
        try:
            result = await client.mobile_recharge(str(target_gsm), amount)
        except TsaError as exc:
            err = to_provider_error(exc)
            if err.known_failure:
                raise err from exc
            # الحالة المجهولة تُعاد كنتيجة (لا استرداد تلقائي — D-12)
            return NormalizedRechargeResult(
                outcome=RECHARGE_UNKNOWN, detail=str(err)[:200])
        # [V18.1/F1-3] مظروف success:true = مكتمل دائماً — bill_code إن
        # حضر يُخزّن إضافياً (والرد الحي لا يحمله) · غيابه لم يبق مجهولاً.
        return NormalizedRechargeResult(
            outcome=RECHARGE_COMPLETED,
            ref=str(result.bill_code or ""),
            recharge_amount=result.recharge_amount,
            sent_amount=Decimal(str(amount)),
            tax=result.tax,
            fee=result.fee,
        )

    async def aclose(self) -> None:
        """إغلاق عملاء المفرد (نمط V16 القائم)."""
        from services.tsa_client import close_tsa_client
        await close_tsa_client()
        from services.payments.providers.tsa_recharge import (
            get_tsa_transfers)
        client = get_tsa_transfers()
        if client is not None:
            await client.aclose()
