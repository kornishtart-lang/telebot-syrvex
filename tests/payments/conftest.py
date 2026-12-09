"""tests/payments/conftest.py — عدة اختبارات طبقة المدفوعات.

يستورد عدة tests/tsa (fernet_key + patch_settings_store) — نفس عرف
إعادة الاستخدام بين حزم الاختبار (لا تكرار عدة)."""
from tests.tsa.conftest import (  # noqa: F401
    fernet_key,
    make_client,
    patch_settings_store,
)
