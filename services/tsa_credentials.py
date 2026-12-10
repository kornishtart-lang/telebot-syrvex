"""services/tsa_credentials.py — قراءة مفتاح TSA الفعّال
[V18 / PHASE_7 / D-6 · D-19].

فُصلت من ``tsa_client.py`` احتراماً لحد الـ500 سطر (بعد إضافة السقوط
التوافقي D-19) — قراءة **واحدة مشتركة** للمستهلكين الثلاثة
(tsa_client._resolve_credentials · tsa_recharge._resolve_local_api_key ·
settings_service.is_tsa_local_key_available) بدل ثلاث نسخ مكررة من نفس
السلسلة (الجديد ثم القديم ثم env).
"""
from __future__ import annotations

import logging
from typing import Optional

from utils.log_redaction import redact_sensitive

logger = logging.getLogger(__name__)


async def read_active_api_key() -> Optional[str]:
    """مفتاح API الفعّال [D-19]: KV المشفرة **الجديدة أولاً**
    (``payment_api_key_tsa``) بسقوط توافقي للقديمة (``tsa_api_key``) —
    أول قيمة قابلة لفك التشفير تفوز (القيمة التالفة لا تحجب سليمة
    تحتها) — ثم env ``TSA_API_KEY`` · عقد V16: DB معطلة → env يبقى حياً
    (أفضل جهد لا رفع).
    """
    from services.tsa_client import (
        SETTINGS_KEY_PAYMENT_API_KEY,
        SETTINGS_KEY_TSA_API_KEY,
        _decrypt_db_credential,
        _settings_str,
    )
    try:
        from services.settings_service import settings_service
        for kv_key in (SETTINGS_KEY_PAYMENT_API_KEY,
                       SETTINGS_KEY_TSA_API_KEY):
            enc = await settings_service.get_setting(kv_key)
            if not (enc and str(enc).strip()):
                continue
            key = _decrypt_db_credential(str(enc).strip(), kv_key)
            if key:
                return key
    except Exception as exc:
        logger.warning(
            "TSA: تعذّرت قراءة المفاتيح من DB — الاحتياط env (%s)",
            redact_sensitive(exc))
    return _settings_str("TSA_API_KEY", "TSA_API_KEY") or None
