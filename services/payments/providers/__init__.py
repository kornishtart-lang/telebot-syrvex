"""services/payments/providers — تطبيقات المزوّدين [V18 / D-3 / D-21].

  * tsa.py           — غلاف فوق tsa_client.py (المنفَّذ الوحيد والحي في V18)
  * tsa_recharge.py  — mobile_recharge TSA (منتقل من services/tsa_transfers.py
                       في PHASE_1 ببتر نداءات الصادر)
  * apisyria.py      — سقالة D-21: تواقيع كاملة + عقود §4 في docstring +
                       كل نداء يرفع ProviderNotImplementedError — تُملأ يوم
                       تفعيل API SYRIA (runbook apisyria-activation.md).
"""
from services.payments.providers.apisyria import ApisyriaProvider  # noqa: F401
from services.payments.providers.tsa import TSAProvider  # noqa: F401

__all__ = ["TSAProvider", "ApisyriaProvider"]
