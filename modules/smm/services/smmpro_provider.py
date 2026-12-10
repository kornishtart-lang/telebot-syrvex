"""
modules/smm/services/smmpro_provider.py
Adapter يُغلِّف smmpro_client الحالي بواجهة SmmProviderBase.
لا يُعدِّل smmpro.py — يُفوِّض فقط.

[PHASE_14] النمط حرفياً بنية modules/sms/services/smspool_provider.py مع
فروقات عقد v2 (خطة §3.2-Adapter): get_service بتحويل صارم (rate نص →
Decimal، min/max نص → int، refill/cancel/dripfeed → bool) — الفشل في
تحويل أي حقل خدمة = SmmProError صريح، لا stub كاذب ولا تجاهل صامت
(التزام ADR-0022 §6-3 بعد التصرف).
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Dict, List

from modules.smm.services.provider_base import (
    SmmProviderBase,
    ProviderSmmOrderResult,
)
from modules.smm.services.smm_types import SmmServiceInfo
from modules.smm.services.smmpro import smmpro_client, SmmProError


class SmmproProvider(SmmProviderBase):
    """Adapter لـ SMM PRO — يُغلِّف smmpro_client بواجهة موحدة."""

    @property
    def provider_id(self) -> str:
        return "smmpro"

    @property
    def display_name(self) -> str:
        return "SMM PRO"

    async def get_balance(self) -> Decimal:
        return await smmpro_client.get_balance()

    async def get_services(self) -> List[dict]:
        return await smmpro_client.get_services()

    async def search_services(self, query: str) -> List[dict]:
        return await smmpro_client.search_services(query)

    async def get_service(self, service_id: str) -> SmmServiceInfo:
        """بطاقة خدمة من الكاش بتحويل صارم — أي حقل تالف يُطلق
        SmmProError صريحاً (لا stub كاذب)."""
        services = await smmpro_client.get_services()
        raw = next(
            (s for s in services if str(s.get("service", s.get("id", ""))) == str(service_id)),
            None,
        )
        if raw is None:
            raise SmmProError(f"خدمة غير موجودة لدى المزوّد: {service_id}")
        try:
            rate = Decimal(str(raw.get("rate")))
        except (ValueError, TypeError, InvalidOperation) as exc:
            raise SmmProError(
                f"rate تالف للخدمة {service_id}: {raw.get('rate')!r}") from exc
        try:
            min_q = int(str(raw.get("min")))
            max_q = int(str(raw.get("max")))
        except (ValueError, TypeError) as exc:
            raise SmmProError(
                f"min/max تالفان للخدمة {service_id}: "
                f"{raw.get('min')!r}/{raw.get('max')!r}") from exc
        return SmmServiceInfo(
            service_id=str(raw.get("service", raw.get("id", service_id))),
            name=str(raw.get("name", service_id)),
            category=(str(raw.get("category")) if raw.get("category") is not None else None),
            rate=rate,
            min_quantity=min_q,
            max_quantity=max_q,
            refill=_to_bool(raw.get("refill")),
            cancel=_to_bool(raw.get("cancel")),
            dripfeed=_to_bool(raw.get("dripfeed")),
        )

    async def create_order(self, service_id: str, link: str,
                           quantity: int) -> ProviderSmmOrderResult:
        result = await smmpro_client.create_order(service_id, link, quantity)
        return ProviderSmmOrderResult(
            provider_order_id=str(result.get("order_id", "")),
            raw_response=result,
        )

    async def get_order_status(self, provider_order_id: str) -> dict:
        # ترجمة الحالة بخريطة §2.4 تتم داخل العميل (get_order_status)
        return await smmpro_client.get_order_status(provider_order_id)

    async def get_orders_status_bulk(self, provider_order_ids: List[str]) -> Dict[str, dict]:
        return await smmpro_client.get_orders_status_bulk(provider_order_ids)

    async def request_refill(self, provider_order_id: str) -> bool:
        return await smmpro_client.request_refill(provider_order_id)

    async def try_cancel(self, provider_order_id: str) -> bool:
        # خلف علم smm_cancel_enabled داخل العميل (OD-2)
        return await smmpro_client.try_cancel(provider_order_id)

    # تفويض aclose() لـ smmpro_client لإغلاق HTTP session (عقد provider_base).
    # هذا يسمح لـ graceful_shutdown بإغلاق كل المزودين عبر get_all_providers().
    async def aclose(self) -> None:
        await smmpro_client.aclose()


def _to_bool(value) -> bool:
    """تحويل صارم لأعلام القدرات: true/"true"/1 → True — أي شيء آخر False."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value == 1
    return str(value).strip().lower() in ("true", "1", "yes")
