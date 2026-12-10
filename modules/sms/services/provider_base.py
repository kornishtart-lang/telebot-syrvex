"""
modules/sms/services/provider_base.py
الواجهة التجريدية لكل مزودي SMS.
أي مزود مستقبلي يرث من SmsProviderBase ويُنفِّذ هذه الدوال.
رفع دوال catalog و status التي يستدعيها الـ handlers إلى abstract —
إلا أننا نُقدِّم تنفيذات افتراضية تُطلق NotImplementedError بدل AttributeError غامض،
للحفاظ على التوافق مع الخلف (SmspoolProvider يُنفِّذها بالفعل).
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Optional, List


@dataclass
class ProviderNumberResult:
    """نتيجة جلب رقم مؤقت من أي مزود."""
    phone_number:      str
    external_order_id: str
    raw_response:      dict               = field(default_factory=dict)
    expires_at:        Optional[datetime] = None  # [BUG-10 FIX]


class SmsProviderBase(ABC):
    """الواجهة التجريدية الموحدة لكل مزودي SMS."""

    @property
    @abstractmethod
    def provider_id(self) -> str:
        """معرف فريد للمزود: 'smspool', 'smshub', ..."""

    @property
    @abstractmethod
    def display_name(self) -> str:
        """الاسم المعروض في لوحة التحكم."""

    @abstractmethod
    async def get_balance(self) -> Decimal:
        """جلب الرصيد المتبقي لدى المزود."""

    @abstractmethod
    async def get_number(self, service_id: str, country_id: str) -> ProviderNumberResult:
        """شراء رقم مؤقت جديد."""

    @abstractmethod
    async def get_sms(self, external_order_id: str) -> Optional[str]:
        """فحص وصول كود SMS. يُعيد None إذا لم يصل بعد."""

    @abstractmethod
    async def cancel_order(self, external_order_id: str) -> bool:
        """إلغاء الطلب. يُعيد True عند النجاح."""

    @abstractmethod
    async def resend_sms(self, external_order_id: str) -> bool:
        """طلب إعادة إرسال SMS. يُعيد True عند النجاح."""

    # دوال catalog و status التي يستدعيها الـ handlers —
    # كانت غير مُعرَّفة في الواجهة الأساسية فأي مزود جديد ينساها يُطلق AttributeError
    # في الإنتاج. الآن مُلزمة بتنفيذها صراحةً (تُطلق NotImplementedError كـ safety net).
    async def get_services(self, country_id: Optional[str] = None) -> List[dict]:
        """جلب قائمة الخدمات. يجب على كل مزود تنفيذها."""
        raise NotImplementedError(f"{self.provider_id}: get_services not implemented")

    async def get_countries(self) -> List[dict]:
        """جلب قائمة الدول. يجب على كل مزود تنفيذها."""
        raise NotImplementedError(f"{self.provider_id}: get_countries not implemented")

    async def search_services(self, query: str) -> List[dict]:
        """بحث نصي في الخدمات. يجب على كل مزود تنفيذها."""
        raise NotImplementedError(f"{self.provider_id}: search_services not implemented")

    async def get_service_price(self, country_id: str, service_id: str) -> int:
        """جلب سعر خدمة/dولة. يجب على كل مزود تنفيذها."""
        raise NotImplementedError(f"{self.provider_id}: get_service_price not implemented")

    async def get_service_prices(self, service_id: str) -> List[dict]:
        """[NAV-CAT v3.0 / المرحلة 3 — 3.4] أسعار كل دولة لخدمة (سعر
        ابتدائي لأزرار الدول). التنفيذ اختياري: الافتراضي قائمة فارغة
        يعني «المزود لا يوفرها» فيتراجع المنتقي للسعر عند الضغط —
        لا NotImplementedError لأن الغياب حالة مشروعة لا عطل."""
        return []

    async def check_sms(self, external_order_id: str) -> dict:
        """فحص حالة الطلب والكود. يجب على كل مزود تنفيذها.

        المُرجَع: {"status": int, "sms": str, "full_sms": str}
        """
        raise NotImplementedError(f"{self.provider_id}: check_sms not implemented")
