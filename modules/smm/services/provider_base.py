"""
modules/smm/services/provider_base.py
الواجهة التجريدية لكل مزودي SMM (لوحات SMM Panel API v2 القياسية).
أي لوحة مستقبلية متوافقة مع v2 ترث SmmProviderBase وتُنفِّذ هذه الدوال.

[PHASE_14] النمط حرفياً بنية modules/sms/services/provider_base.py لكن
بمفردات SMM (خطة §3.2): لا «لاعب» ولا «دولة» — الخدمة تُعرَّف بـ
رابط + كمية ديناميكية. عقد ADR-0023: مزود خارج الألعاب يمر عبر موديول
مستقل — هذا الملف عقد هذا الموديول حصراً (لا علاقة بسجل مزودي الألعاب
المجمّد).
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Dict, List

from modules.smm.services.smm_types import SmmServiceInfo


@dataclass
class ProviderSmmOrderResult:
    """نتيجة إنشاء طلب SMM لدى أي مزوّد (partner-id المقابل في عقد v2)."""
    provider_order_id: str
    raw_response:       dict = field(default_factory=dict)


class SmmProviderBase(ABC):
    """الواجهة التجريدية الموحدة لكل مزودي SMM."""

    @property
    @abstractmethod
    def provider_id(self) -> str:
        """معرف فريد للمزود: 'smmpro', ..."""

    @property
    @abstractmethod
    def display_name(self) -> str:
        """الاسم المعروض في لوحة التحكم."""

    @abstractmethod
    async def get_balance(self) -> Decimal:
        """جلب الرصيد المتبقي لدى المزود."""

    @abstractmethod
    async def get_services(self) -> List[dict]:
        """جلب قائمة الخدمات الخام من المزوّد (مع الكاش في العميل)."""

    @abstractmethod
    async def search_services(self, query: str) -> List[dict]:
        """بحث نصي محلي في الخدمات (name + category)."""

    @abstractmethod
    async def get_service(self, service_id: str) -> SmmServiceInfo:
        """بطاقة خدمة مُطبَّعة بتحويل صارم (rate/min/max تالف → استثناء صريح)."""

    @abstractmethod
    async def create_order(self, service_id: str, link: str, quantity: int) -> ProviderSmmOrderResult:
        """إنشاء طلب لدى المزوّد."""

    @abstractmethod
    async def get_order_status(self, provider_order_id: str) -> dict:
        """حالة طلب واحد — {"status", "charge", "start_count", "remains", "currency"}."""

    @abstractmethod
    async def get_orders_status_bulk(self, provider_order_ids: List[str]) -> Dict[str, dict]:
        """حالة دفعة طلبات (≤100) — كائن مفهرس بمعرف الطلب."""

    @abstractmethod
    async def request_refill(self, provider_order_id: str) -> bool:
        """طلب تعبئة مجاني للكميات المتساقطة (للخدمات refill=true)."""

    # قدرة اختيارية — فعل cancel غير موثَّق صراحةً في SMM PRO (OD-2):
    # التنفيذ الافتراضي يرفع NotImplementedError (لا نداء إلغاء خفياً).
    async def try_cancel(self, provider_order_id: str) -> bool:
        """إلغاء الطلب لدى المزوّد — قدرة اختيارية خلف علم smm_cancel_enabled."""
        raise NotImplementedError(f"{self.provider_id}: try_cancel not implemented")

    # إغلاق HTTP session — الافتراضي لا شيء (عميل بلا موارد).
    async def aclose(self) -> None:
        """إغلاق موارد المزوّد عند ال shutdown — يُستدعى من graceful_shutdown."""
        return None
