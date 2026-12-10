"""services/payments/providers/apisyria.py — سقالة API SYRIA [V18 / D-21 / O-7].

⚠️ **سقالة (scaffold) — لا شبكة ولا مفاتيح ولا مكتبة نقل في هذا الملف
في V18** (حارس ج-4: مسح نصي لأدوات الشبكة والترويسات → صفر). الصنف يحقق
الواجهة
كاملة (توافق التواقيع مثبت زمن الفحص) و**كل نداء يرفع
ProviderNotImplementedError** — بحيث يكون تنفيذ التفعيل المستقبلي «ملء
داخل السقالة» لا «بناء من صفر».

المرجعان لهذا الملف يوم التفعيل:
  1. ``docs/api/APISYRIA_AGENT_SPEC.md`` (D-23) — المواصفة المجمدة.
  2. ``docs/runbooks/apisyria-activation.md`` (D-23) — runbook اليوم صفر.

القاعدة قبل أي ملء (خطوة 1 في runbook — إلزامية): إعادة التحقق من كل
عقد مجمّد أدناه ضد نسخة توثيق API SYRIA السارية حينها — أي تغيير يُعكس
في الفيك أولاً ثم هنا (R-9).

العقود الحرفية المجمّدة (§4 من الخطة — نقل من توثيق apisyria):
  * العنوان الأساس: https://apisyria.com/api/v1 · المصادقة: ترويسة
    المفتاح (الموصى بها — المعامل api_key في الرابط ممنوع) · الغلاف
    {"success": bool, ...}.
  * الترميز (D-18): العمليات المالية POST بجسم x-www-form-urlencoded
    (pin_code في الجسم حصراً) · نداءات الربط POST بجسم JSON · resource
    وaction في الرابط دائماً.
  * الأنواع: الأرقام والمبالغ والتواريخ «نصاً أو رقماً» → Decimal(str()).
  * أخطاء HTTP (§4.8): 400/401/403/404/405/429 = فشل معلوم ·
    500/502/503/مهلة/انقطاع = حالة مجهولة (D-12).
"""
from __future__ import annotations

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
    RechargeCategory,
)
from services.payments.errors import ProviderNotImplementedError

# اسم KV للمفتاح (D-19): مشفر Fernet — payment_api_key_apisyria
# (احتياط env: APISYRIA_API_KEY — الأفضل KV من اللوحة).
# اسم KV لرمز PIN (D-20): payment_transfer_pin_apisyria (Fernet حصراً).
KV_API_KEY = "payment_api_key_apisyria"
KV_TRANSFER_PIN = "payment_transfer_pin_apisyria"
ENV_BASE_URL = "https://apisyria.com/api/v1"

# حد المعدل التحفظي (D-16 — يُطبَّق داخل المزوّد يوم التنفيذ ثم يُضبط
# من السلوك الفعلي): 10 نداءات find_tx/دقيقة لكل حساب.
FIND_TX_RATE_LIMIT_PER_MIN = 10


class ApisyriaProvider(PaymentProvider):
    """سقالة مزوّد API SYRIA — ملؤها هو كامل عمل يوم التفعيل (D-21).

    القدرات (D-10/D-22 — معرفة هنا للتوثيق والفيك يعيدها في الاختبارات):
    كريبتو TXID بشبكتي TRC20/BEP20 · فئات شحن True · بحث وارد حصراً
    (لا يعرف الشرط الثلاثي D12 أصلاً — D-4).
    """

    name = "apisyria"
    capabilities = ProviderCapabilities(
        crypto_txid_networks=("TRC20", "BEP20"),
        recharge_categories=True,
        incoming_only_find_tx=True,
    )

    async def probe(self) -> ProviderStatus:
        """العقد (§4.1 — GET ?resource=status):
        ``{"success": true, "message": "API is working.",
           "user": {"uid", "name", "email"},
           "limits": {"max_linked_accounts": 10}}``.
        التطبيع: 200 + success:true → ProviderStatus(ok=True, uid=user.uid,
        display_name=user.name, max_linked_accounts=limits.…). كود HTTP
        غير النجاح → شجرة الأخطاء (§4.8).
        """
        raise ProviderNotImplementedError(
            "apisyria: سقالة V18 — probe يُملأ يوم التفعيل "
            "(runbook apisyria-activation.md خطوة 2)")

    async def list_accounts(self) -> list[LinkedAccount]:
        """العقد (§4.2 — GET ?resource=accounts&action=list):
        ``data`` يحمل مفاتيح نوعية: ``syriatel``: [{"gsm", "cash_code"}] ·
        ``shamcash``: [{"account_address"}] · ``usdt-bep20``/
        ``usdt-trc20``: [{"network", "address"}] · (``tron``/``mtn``/
        ``binance`` تُتجاهل — O-5).
        التطبيع: LinkedAccount(kind="syriatel", address=gsm,
        cash_code=...) — **cash_code قد تكون null** (نص التوثيق) → None.
        فوق حد max_linked_accounts → 403 (فشل معلوم).
        """
        raise ProviderNotImplementedError(
            "apisyria: سقالة V18 — list_accounts يُملأ يوم التفعيل "
            "(لا تكتب هنا زر «جلب من المزوّد» قبل ذلك — D-17)")

    async def balances(self) -> list[AccountBalance]:
        """العقد: رصيد شام (§25 — action=balance) مصفوفة عملات كما هو
        قائم لدى TSA — AccountBalance لكل عملة. سيريتيل عبر §14 balance.
        التطبيع: الأرصدة نص/رقم → Decimal(str()).
        """
        raise ProviderNotImplementedError(
            "apisyria: سقالة V18 — balances يُملأ يوم التفعيل")

    async def find_sham_tx(self, tx: str,
                           account_address: str) -> Optional[NormalizedIncomingTx]:
        """العقد (§4.4 — GET ?resource=shamcash&action=find_tx&tx=..&account_address=..):
        وُجدت: ``{"found": true, "transaction": {"tran_id", "from_name",
        "to_name", "currency", "amount", "datetime", "account", "note"},
        "account": {...}}`` · لم توجد: ``{"found": false, "tran_id": "<المرسل>",
        "account": {...}}`` (كائن account يعود في الحالتين).
        التطبيع: found=true → NormalizedIncomingTx(tx_id=tran_id,
        amount=Decimal(str(amount)), currency, datetime_text=datetime,
        from_info=from_name) · **amount قد تكون null صراحة (موثق) →
        amount=None** — المحرك يرفض الائتمان ويسجل amount_null (لا ائتمان
        مبلغ مجهول أبداً) · found=false → None.
        ⚠️ الحقل tran_id هنا (لا transaction_no كما في سيريتيل).
        """
        raise ProviderNotImplementedError(
            "apisyria: سقالة V18 — find_sham_tx يُملأ يوم التفعيل "
            "(البحث وارد حصراً — لا شرط ثلاثي D-4)")

    async def find_syriatel_tx(self, tx: str,
                               gsm: str) -> Optional[NormalizedIncomingTx]:
        """العقد (§4.3 — GET ?resource=syriatel&action=find_tx&tx=..&gsm=..):
        وُجدت: ``{"found": true, "transaction": {"transaction_no", "date",
        "from", "to", "amount"}, "account": {"gsm", "cash_code"}}`` · لم
        توجد: ``{"found": false, "transaction_no": "<المرسل>", "account":
        {...}}``.
        التطبيع: found=true → NormalizedIncomingTx(tx_id=transaction_no,
        amount=Decimal(str(amount)), currency="SYP", datetime_text=date,
        from_info=from) · found=false → None.
        ⚠️ gsm: **رقم الموبايل أو كود الكاش** (إلزامي — D-17: قيمة
        provider_gsm المخزنة تصلح كما هي). لا يوجد status ولا
        history_type في الرد — البحث وارد حصراً («تبحث عن عملية واردة»)
        يُطبَّع مباشرة بلا أي شرط ثلاثي (D-4).
        """
        raise ProviderNotImplementedError(
            "apisyria: سقالة V18 — find_syriatel_tx يُملأ يوم التفعيل "
            "(البحث وارد حصراً — لا شرط ثلاثي D-4)")

    async def find_usdt_tx(
            self, network: str, address: str,
            txid: str) -> list[NormalizedUsdtTx]:
        """العقد (§4.5 — GET ?resource=usdt&action=find_tx&network=..&address=..&tx=..):
        network: bep20 أو trc20 (إلزامي) · address: المحفظة المرتبطة
        (إلزامي) · tx: رقم العملية بـ64 محرفاً Hex (البادئة 0x اختيارية —
        نص التوثيق).
        وُجدت: ``data.transactions``: [{"txid", "from", "to", "amount",
        "token", "network", "datetime"}] + ``count`` ≥ 1 · لم توجد:
        transactions=[] وcount=0.
        التطبيع: count=0 → قائمة فارغة · count≥1 → [NormalizedUsdtTx(…)
        لكل عنصر] — المحرك يقرر: عنصر واحد مطابق = قيد ذري · تعدد عناصر
        = غموض ambiguous_txid لقرار أدمن حصراً (§4.5/D-9). كل العناصر
        تنتمي لنفس TXID (عملية واحدة قد تحوي عدة تحويلات).
        """
        raise ProviderNotImplementedError(
            "apisyria: سقالة V18 — find_usdt_tx يُملأ يوم التفعيل "
            "(رحلة TXID الجاهزة تعمل بلا أي سطر كود جديد — D-22)")

    async def recharge_categories(self) -> list[RechargeCategory]:
        """العقد (§4.6 — GET ?resource=syriatel&action=recharge_categories):
        ``data.items``: [{"category": "1.92", "price": "2"}, …].
        التطبيع: [RechargeCategory(category=str, price=Decimal(str()))]
        — الكاش وTTL وهامش الربح في طبقة الشحن (PHASE_6) لا هنا.
        """
        raise ProviderNotImplementedError(
            "apisyria: سقالة V18 — recharge_categories يُملأ يوم التفعيل")

    async def mobile_recharge(
            self, *, source: str, target_gsm: str, category: Optional[str],
            amount: Optional[Decimal],
            idempotency_key: Optional[str],
    ) -> NormalizedRechargeResult:
        """العقد (§4.7 — POST بجسم x-www-form-urlencoded حصراً — D-18):
        الحقول في الجسم: idempotency_key (اختياري UUID v4 — D-11: أعد
        المفتاح نفسه عند تكرار الطلب) · gsm (إلزامي: الحساب المصدر —
        رقم موبايل أو كود كاش) · target_gsm (إلزامي) · category (إلزامي من
        recharge_categories — يقبل الاسم البديل recharge_amount) ·
        pin_code (إلزامي — D-20: يحل داخلياً من KV المشفرة، لا يمر في
        الرابط أبداً ولا يدخل سجلاً).
        رد النجاح: ``{"source_account": {"gsm"}, "target_gsm",
        "selected_category", "sent_amount", "recharge_amount", "fee_amount",
        "tax", "message"}`` — **لا حقل billcode في هذا الرد إطلاقاً**.
        التطبيع: نجاح (success:true) → NormalizedRechargeResult(
        outcome="COMPLETED", ref=idempotency_key, recharge_amount=…,
        sent_amount=…, tax=…) · فشل معلوم (§4.8) → outcome="FAILED_KNOWN"
        · مجهول (مهلة/5xx/انقطاع) → outcome="UNKNOWN". دلالة النجاح
        success:true حصراً (لا قاعدة bill_code هنا — D-4).
        """
        raise ProviderNotImplementedError(
            "apisyria: سقالة V18 — mobile_recharge يُملأ يوم التفعيل "
            "(idempotency_key يُعاد إرساله حرفياً عند إعادة التحقق — D-11)")

    async def aclose(self) -> None:
        """إغلاق موارد النقل — لا موارد في السقالة (عملية no-op صريحة
        تُستبدل بإغلاق موارد النقل الحقيقية يوم التفعيل)."""
        return None
