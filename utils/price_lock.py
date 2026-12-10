"""utils/price_lock.py — قفل السعر الزمني الموحَّد عبر KV (NAV-CAT v3.0 / المرحلة 1).

[المهمة 1.8 — توحيد قفل السعر] وحدتا SMM وSMS كانتا تقرآن القفل الزمني
للسعر من قيمتين منفصلتين: SMM يقرأ مفتاح KV القائم ``smm_price_lock_seconds``
(بافتراضي ثابت من smm_user_validators) بينما SMS كان يقرأ الثابت المحلي
``PRICE_LOCK_SECONDS = 60`` فقط — انفصال خفي: تغيير الإعداد يعدّل سلوك وحدة
ويترك الأخرى على القيمة القديمة.

العقد الموحَّد هنا (مصدر واحد للحقيقة):
  - المفتاح: ``smm_price_lock_seconds`` القائم (نفس المفتاح — لا مفتاح جديد).
  - الافتراضي الموحَّد: 300 ثانية (5 دقائق) نافذة واقعية لقرار العميل في
    الوحدتين معاً — **قابل للإرجاع إلى 600** (قيمة HOTFIX-3) بضبط الإعداد
    ``smm_price_lock_seconds = 600`` من لوحة الأدمن بلا أي تغيير كود.
  - السقف والحد الأدنى: 60–3600 ثانية (نفس حدود القارئ القائم).

الوحدتان تستهلكان ``read_price_lock_seconds()`` نفسها — لا قراءة إعداد
مباشرة في المعالجات (منع الانفصال مجدداً).
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

#: المفتاح القائم في KV (قُرئ في smm_user_handlers قبل التوحيد — نفسه).
PRICE_LOCK_SETTING_KEY = "smm_price_lock_seconds"

#: الافتراضي الموحَّد 300 ثانية (كان SMM=600 وSMS=60) — قابل للإرجاع إلى 600
#: من الإعدادات: ``smm_price_lock_seconds = 600`` (موثَّق في المهمة 1.8).
PRICE_LOCK_DEFAULT_SECONDS = 300

#: حد السقف المشترك (قابل للضبط 60–3600 — نفس حدود القارئ القائم).
PRICE_LOCK_MIN_SECONDS = 60
PRICE_LOCK_MAX_SECONDS = 3600


async def read_price_lock_seconds(default: int = PRICE_LOCK_DEFAULT_SECONDS) -> int:
    """قراءة قفل السعر الزمني من KV — الوحدتان (SMM وSMS) عبر هذه الدالة وحدها.

    الفشل في قراءة الإعداد يعيد الافتراضي الموحَّد (لا يكسر مسار الشراء)،
    والقيمة تُقص إلى [60, 3600] ثانية.
    """
    try:
        from services.settings_service import settings_service

        raw = await settings_service.get_setting(
            PRICE_LOCK_SETTING_KEY, str(default))
        value = int(str(raw))
    except (ValueError, TypeError, ArithmeticError):
        return int(default)
    except Exception as exc:  # فشل طبقة الإعدادات — الافتراضي الموحَّد
        logger.warning("read_price_lock_seconds: فشل قراءة الإعداد: %s", exc)
        return int(default)
    return max(PRICE_LOCK_MIN_SECONDS, min(value, PRICE_LOCK_MAX_SECONDS))


__all__ = [
    "PRICE_LOCK_SETTING_KEY",
    "PRICE_LOCK_DEFAULT_SECONDS",
    "PRICE_LOCK_MIN_SECONDS",
    "PRICE_LOCK_MAX_SECONDS",
    "read_price_lock_seconds",
]
