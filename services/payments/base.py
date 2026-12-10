"""services/payments/base.py — الواجهة المحايدة المجمّدة للمزوّدين
[V18 / PHASE_2 / O-3 / D-3 / D-10 / D-15 / D-21 / D-22].

هذه الواجهة **مجمّدة** في V18: كل كود تشغيلي خارج services/payments/
يتعامل مع PaymentProvider حصراً (D-3 — نقطة العزل الوحيدة). واجهة واحدة
استوعبت (بالترتيب الزمني للخطة):

  1. سلوك TSA الحي كما هو في V16 (المنفَّذ الوحيد — O-7/D-21):
     شام/سيريتيل find_tx بالشرط الثلاثي D12 داخل المزوّد (D-4) ·
     الشحن بمبلغ حر بلا فئات (recharge_categories=[]) · لا كريبتو
     (crypto_txid_networks=()).
  2. عقود API SYRIA المجمّدة §4 (تُملأ السقالة يوم التفعيل — D-21):
     find_tx الوارد حصراً بلا شرط ثلاثي · USDT TRC20/BEP20 بنموذج TXID ·
     فئات الشحن §18 · شحن بمفتاح idempotency §20 بلا billcode.

نقاط الامتداد الموثقة (D-15 — لا كود الآن، O-5):
  * مزوّد ثالث مستقبلاً = صنف جديد في providers/ + سطر في سجل registry.
  * MTN Cash (mtn&action=recharge …): سجل MTN لا يعيد رقم عملية فريداً
    بإسناد التوثيق الحالي → لا إيداع تلقائي بMTN ممكن؛ شحن/صادر/رصيد فقط.
  * Binance Pay: قناة إيداع إضافية (find_order بدل find_tx) — تضاف كقدرة
    جديدة في ProviderCapabilities بلا كسر للواجهة.

القاعدة الحاكمة (D-10/D-22): الرحلات تقرأ كائن القدرات حصراً — يُمنع
أي شرط ``if provider == "apisyria"`` في المحرك أو الرحلات أو اللوحات.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import NamedTuple, Optional

# ── نتائج الشحن الموحدة (تُستعمل من المزوّدين والخدمات معاً) ────────────────

RECHARGE_COMPLETED = "COMPLETED"          # نُفِّذ مؤكداً (ref موثوق)
RECHARGE_FAILED_KNOWN = "FAILED_KNOWN"    # رُفض قبل التنفيذ — الاسترداد آمن (D-12)
RECHARGE_UNKNOWN = "UNKNOWN"              # مهلة/انقطاع/5xx — لا استرداد تلقائي (D-12)


class ProviderCapabilities(NamedTuple):
    """قدرات المزوّد (D-10) — كائن واحد يقرأ منه الجميع.

    القيم الحية الوحيدة في V18 هي قيم TSA؛ قيم apisyria معرفة في السقالة
    للتوثيق ويعيدها فيك العقود في الاختبارات (D-22) — فتظهر رحلتا الكريبتو
    والفئات للمرة الأولى يوم تفعيل مزوّد يملك القدرة بلا سطر كود جديد.
    """

    crypto_txid_networks: tuple[str, ...]   # tsa=() · apisyria=("TRC20","BEP20")
    recharge_categories: bool               # tsa=False (مبلغ حر) · apisyria=True
    incoming_only_find_tx: bool             # معلوماتي للعرض/التشخيص: apisyria=True


@dataclass(frozen=True)
class ProviderStatus:
    """نتيجة probe (فحص الحالة) — §1/§4.1: 200 + success:true هو النجاح."""

    ok: bool
    message: str = ""
    uid: str = ""                     # هوية مالك المفتاح (اختياري للعرض)
    display_name: str = ""            # اسم الحساب إن أعاده المزوّد
    max_linked_accounts: int = 0      # حد الربط (اختياري)


@dataclass(frozen=True)
class LinkedAccount:
    """حساب مربوط واحد من accounts/list (§2/§4.2) — الأنواع المستهلكة حصراً.

    kind: "syriatel" | "shamcash" | "usdt" (الأنواع الأخرى tron/mtn/binance
    تُتجاهل الآن — O-5). address: رقم الموبايل أو عنوان الحساب أو عنوان USDT
    بحسب النوع. cash_code: سيريتيل فقط — **قد يكون None** (نص التوثيق) —
    كود العرض للزبون يبقى كود التاجر من KV دوماً (D-17).
    """

    kind: str
    network: str                      # "" | "TRC20" | "BEP20"
    address: str
    cash_code: Optional[str] = None


@dataclass(frozen=True)
class AccountBalance:
    """رصيد حساب واحد بعملة واحدة (شام متعدد العملات = عدة عناصر)."""

    account: str                      # وصف الحساب للعرض ("شام كاش" / "سيريتيل")
    currency: str                     # "SYP" / "USD" / ...
    balance: Decimal


@dataclass(frozen=True)
class NormalizedIncomingTx:
    """عملية واردة موحّدة من find_tx (D-4 — التطبيع داخل المزوّد).

    amount=None يعني «مبلغ غير معلوم» (شام §4.4: amount قد تعود null) —
    المحرك لا يقيّد مبلغاً مجهولاً أبداً (لا ائتمان آلي؛ صف PENDING بسبب
    amount_null لقرار أدمن).
    """

    tx_id: str
    amount: Optional[Decimal]
    currency: str
    datetime_text: str = ""
    from_info: str = ""
    dt: Optional[datetime] = None


@dataclass(frozen=True)
class NormalizedUsdtTx:
    """تحويل USDT واحد داخل عملية TXID (§4.5 — قائمة العناصر من find_usdt_tx).

    «كل العناصر المعادة تنتمي لنفس الـTXID (عملية واحدة قد تحوي عدة
    تحويلات)»: تعدد العناصر = غموض ambiguous_txid — قرار أدمن حصراً.
    """

    txid: str
    from_address: str
    to_address: str
    amount: Decimal
    token: str = "USDT"
    network: str = ""
    datetime_text: str = ""


@dataclass(frozen=True)
class RechargeCategory:
    """فئة شحن سيريتيل (§4.6): category=التسمية · price=سعر المزوّد بالدولار."""

    category: str                     # "1.92"
    price: Decimal                    # 2


@dataclass(frozen=True)
class NormalizedRechargeResult:
    """نتيجة شحن موحّدة (D-4 — دلالة النجاح داخل المزوّد لا المحرك).

    outcome: RECHARGE_COMPLETED | RECHARGE_FAILED_KNOWN | RECHARGE_UNKNOWN.
    ref: مرجع العملية — bill_code لدى TSA (غيابه = حالة مجهولة M-1) ·
    idempotency_key المُعاد لدى apisyria (الرد بلا billcode أصلاً — §4.7).
    """

    outcome: str
    ref: str = ""
    recharge_amount: Optional[Decimal] = None
    sent_amount: Optional[Decimal] = None
    tax: Optional[Decimal] = None
    fee: Optional[Decimal] = None
    detail: str = ""


class PaymentProvider(ABC):
    """الواجهة المجمّدة لكل مزوّدي الدفع (D-3).

    تطبيقات V18 الثلاثة على هذه الواجهة الواحدة:
      (1) providers/tsa.py — المنفَّذ الوحيد والحي (عليه يعمل البوت).
      (2) providers/apisyria.py — سقالة تحقق التواقيع زمن الفحص (D-21).
      (3) tests/payments/fakes.py — فيك يبرهن الرحلات الخاملة (D-22).

    عقد التطبيع العام (D-4): كل مزوّد يعيد الأنواع الموحّدة أعلاه حصراً؛
    الأرقام «تعود نصاً أو رقماً» (§4.0/2) → Decimal(str(value)) داخل
    المزوّد. أخطاء HTTP تُرفع من شجرة errors.py الموحدة.

    عقد PIN (D-20): ``mobile_recharge`` يحل رمز PIN داخلياً من KV المشفرة
    (payment_transfer_pin_{provider}) — لا يمر عبر الواجهة أبداً ولا يدخل
    سجلاً أبداً (الخط الأحمر 5).
    """

    name: str
    capabilities: ProviderCapabilities

    @abstractmethod
    async def probe(self) -> ProviderStatus:
        """فحص الحالة (§1/§4.1) — نجاح = 200 + success:true."""

    @abstractmethod
    async def list_accounts(self) -> list[LinkedAccount]:
        """الحسابات المرتبطة الفعّالة (§2/§4.2) — نستهلك سيريتيل/شام/USDT."""

    @abstractmethod
    async def balances(self) -> list[AccountBalance]:
        """أرصدة الحسابات (شام متعدد العملات كما هو قائم — §25)."""

    async def syriatel_balance_for(self, gsm: str) -> "Decimal":
        """[V22-CAP] رصيد حساب سيريتيل بعينه (ل.س) — قراءة «السعة» لكل
        حساب على حدة (الرئيسي + الإضافيون). طريقة إضافية غير مجردة: المزوّد
        الذي لا يملك حسابات متعددة (أو فيك الاختبارات) لا ينفذها — المستهلك
        (services/syriatel_capacity) يفحص وجودها بـ getattr قبل النداء ويعدّ
        الرصيد «غير معروف» إن غابت (بلا انفجار)."""
        raise NotImplementedError(
            "syriatel_balance_for is TSA-specific; see providers/tsa.py")

    @abstractmethod
    async def find_sham_tx(self, tx: str,
                           account_address: str) -> Optional[NormalizedIncomingTx]:
        """بحث عملية شام واردة برقم العملية (§4.4) — None = غير موجودة."""

    @abstractmethod
    async def find_syriatel_tx(self, tx: str,
                               gsm: str) -> Optional[NormalizedIncomingTx]:
        """بحث عملية سيريتيل واردة (§4.3) — gsm رقم موبايل أو كود كاش
        (D-17: قيمة provider_gsm المخزنة تصلح كما هي)."""

    @abstractmethod
    async def find_usdt_tx(
            self, network: str, address: str,
            txid: str) -> list[NormalizedUsdtTx]:
        """بحث تحويلات USDT الواردة داخل عملية TXID واحدة (§4.5) — قائمة
        فارغة = لم تصل بعد؛ تعدد عناصر = غموض يقرره الأدمن (D-9/D-22)."""

    @abstractmethod
    async def recharge_categories(self) -> list[RechargeCategory]:
        """فئات الشحن (§4.6) — قائمة فارغة للمزوّد الحر المبلغ (TSA)."""

    @abstractmethod
    async def mobile_recharge(
            self, *, source: str, target_gsm: str, category: Optional[str],
            amount: Optional[Decimal],
            idempotency_key: Optional[str],
    ) -> NormalizedRechargeResult:
        """شحن رصيد موبايل (§4.7/§3.3) — source=الحساب المصدر (gsm أو كود
        كاش) · category=فئة أو None للمبلغ الحر · idempotency_key يُعاد
        إرساله حرفياً عند أي إعادة تحقق (D-11) · PIN داخلياً (D-20)."""

    @abstractmethod
    async def aclose(self) -> None:
        """إغلاق موارد النقل (يُستدعى عند إيقاف البوت)."""
