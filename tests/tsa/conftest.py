"""tests/tsa/conftest.py — عدة اختبارات بوابة الدفع TSA
[PLAN_TSA v2.0 / PHASE_15 — 7-ب-7].

نمط tests/test_phase9_aluu_provider.py الحرفي: ``make_client(handler, **kw)``
بـ httpx.MockTransport (لا شبكة حقيقية — ممنوع respx/pytest-httpx) +
fernet_key fixture حقيقي + عدة إغلاق (aclose) بعد كل اختبار.
"""
from __future__ import annotations

import pytest
import httpx
from cryptography.fernet import Fernet

from services.tsa_client import TsaClient

API_KEY = "tsa-local-key-abc123"
MERCHANT_KEY = "tsa-merchant-key-xyz789"
SHAM_ADDRESS = "0xStoreShamAddress1111111111111111111111111"
SYRIATEL_GSM = "0999999999"


def make_client(handler, **kwargs) -> TsaClient:
    """عميل معزول: مفاتيح صريحة (لا DB ولا env) + MockTransport + ساعة قابلة
    للحقن (للتبريد الداخلي ب-6)."""
    kwargs.setdefault("api_key", API_KEY)
    # [V18/PHASE_4] merchant_api_key حُذف مع بوابة white-label
    kwargs.setdefault("sham_address", SHAM_ADDRESS)
    kwargs.setdefault("syriatel_gsm", SYRIATEL_GSM)
    clock = kwargs.pop("clock", None) or (lambda: 1_700_000_000.0)
    return TsaClient(transport=httpx.MockTransport(handler), clock=clock, **kwargs)


@pytest.fixture
def fernet_key():
    """مفتاح Fernet حقيقي على settings المُحاكى + تصفير كاش security —
    نفس نمط tests/core/test_encryption.py (يُستعاد الحال بعد الاختبار)."""
    import config.settings as settings
    import utils.security as sec

    key = Fernet.generate_key().decode()
    saved_key = getattr(settings, "ENCRYPTION_KEY", "")
    saved_keys = getattr(settings, "ENCRYPTION_KEYS", "")
    settings.ENCRYPTION_KEY = key
    settings.ENCRYPTION_KEYS = ""
    sec._FERNET = None
    sec._FERNETS = []
    yield key
    sec._FERNET = None
    sec._FERNETS = []
    settings.ENCRYPTION_KEY = saved_key
    settings.ENCRYPTION_KEYS = saved_keys


def patch_settings_store(monkeypatch, values: dict) -> None:
    """يرقّع SettingsService.get_setting/set_setting على **الصنف** بمخزن قيم
    في الذاكرة (مفاتيح DB) — الرقعة على الصنف تلقط النداءات الداخلية بين
    getters (is_tsa_shadow_mode وغيرها تستدعي SettingsService.get_setting)."""
    from services.settings_service import SettingsService

    async def fake_get_setting(key, default=None):
        return values.get(key, default)

    async def fake_set_setting(key, value, admin_id=None):
        values[key] = str(value)
        return True

    monkeypatch.setattr(SettingsService, "get_setting",
                        staticmethod(fake_get_setting))
    monkeypatch.setattr(SettingsService, "set_setting",
                        staticmethod(fake_set_setting))
    # اختبارات أخرى (test_phase9_aluu_provider/test_phase11_mp5) ترقع **النسخة
    # المنفردة** — وteardown يترك ظل instance-attr يحجب رقع الصنف. إن وُجد
    # الظل نرقعه مع الصنف (يُستعاد الحال بعد الاختبار).
    from services.settings_service import settings_service as _instance
    if "get_setting" in vars(_instance):
        monkeypatch.setattr(_instance, "get_setting",
                            staticmethod(fake_get_setting))
    if "set_setting" in vars(_instance):
        monkeypatch.setattr(_instance, "set_setting",
                            staticmethod(fake_set_setting))
