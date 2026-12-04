"""
modules/sms/services/smspool_provider.py
Adapter يُغلِّف smspool_client الحالي بواجهة SmsProviderBase.
لا يُعدِّل smspool.py — يُفوِّض فقط.

[PHASE_12] منقول حرفياً من bot_phase25_clean (خطة النقل §3.2.5) — أُضيف
`aclose()` فقط كاسم عرف الوجهة (نفس عقد services/providers/base.py) يفوِّض
إلى close() نفسها؛ الحفاظ على close() الأصلية (توافق المصدر حرفياً).
"""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
from decimal import Decimal
from typing import Optional

from modules.sms.services.provider_base import SmsProviderBase, ProviderNumberResult
from modules.sms.services.smspool import smspool_client


class SmspoolProvider(SmsProviderBase):
    """Adapter لـ SMSPool — يُغلِّف smspool_client بواجهة موحدة."""

    @property
    def provider_id(self) -> str:
        return "smspool"

    @property
    def display_name(self) -> str:
        return "SMSPool"

    async def get_balance(self) -> Decimal:
        return await smspool_client.get_balance()

    async def get_number(self, service_id: str, country_id: str) -> ProviderNumberResult:
        """
        يستدعي purchase_number من smspool_client ويُعيد النتيجة بتنسيق موحد.
        الحقول المُعادة من smspool: order_id, phone, expires_in
        """
        result = await smspool_client.purchase_number(country_id, service_id)
        # [NAV-CAT v3.0 / المرحلة 3 — 3.10 / P-63] عدّاد انتهاء صادق:
        # expires_at من expires_in الفعلي الذي يعيده المزود
        # (smspool.py purchase_number — بالثواني، افتراضي 600) بدل
        # الثابت 20 دقيقة الذي كان يتجاهل قيمة المزود.
        try:
            expires_in = int(result.get("expires_in", 600) or 600)
        except (ValueError, TypeError):
            expires_in = 600
        if expires_in <= 0:
            expires_in = 600
        return ProviderNumberResult(
            phone_number=result.get("phone", ""),
            external_order_id=str(result.get("order_id", "")),
            raw_response=result,
            expires_at=datetime.now(timezone.utc) + timedelta(seconds=expires_in),
        )

    async def get_sms(self, external_order_id: str) -> Optional[str]:
        """
        يفحص وصول الكود.
        يُعيد الكود إذا وصل (status==3)، أو None في الانتظار، أو "CANCELLED" عند الإلغاء.
        """
        data = await smspool_client.check_sms(external_order_id)
        check_status = data.get("status")
        check_sms    = data.get("sms", "")

        if check_status == 3 and check_sms and check_sms != "0":
            return check_sms
        if check_status == 6:
            return "CANCELLED"
        return None

    async def cancel_order(self, external_order_id: str) -> bool:
        return await smspool_client.cancel_sms(external_order_id)

    async def resend_sms(self, external_order_id: str) -> bool:
        return await smspool_client.resend_sms(external_order_id)

    # ── Catalog methods — delegation to smspool_client [BUG-05 FIX] ──────
    async def get_services(self, country_id: str = None):
        return await smspool_client.get_services(country_id)

    async def get_countries(self):
        return await smspool_client.get_countries()

    async def search_services(self, query: str):
        return await smspool_client.search_services(query)

    async def get_service_price(self, country_id: str, service_id: str):
        return await smspool_client.get_service_price(country_id, service_id)

    async def get_service_prices(self, service_id: str):
        """[NAV-CAT v3.0 / المرحلة 3 — 3.4] أسعار كل دولة لخدمة —
        تفويض لـ /request/success_rate (مخزّن مؤقتاً في العميل)."""
        return await smspool_client.get_service_prices(service_id)

    async def check_sms(self, external_order_id: str):
        return await smspool_client.check_sms(external_order_id)

    async def cancel_sms(self, external_order_id: str) -> bool:
        return await smspool_client.cancel_sms(external_order_id)

    # تفويض close() لـ smspool_client لإغلاق HTTP session.
    # هذا يسمح لـ main.py بإغلاق كل المزودين عبر get_all_providers() بدل
    # استدعاء smspool_client.close() مباشرة.
    async def close(self) -> None:
        await smspool_client.close()

    # [PHASE_12] اسم عرف الوجهة (عقد aclose في services/providers/base.py) —
    # نفس الإغلاق، اسم مستعار فقط؛ graceful_shutdown يستدعيها.
    async def aclose(self) -> None:
        await self.close()
