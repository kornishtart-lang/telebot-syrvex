"""middlewares/throttle_financial.py — [V19/PHASE_1/D-3 · PHASE_6/D-12 — O-5]

Debounce مالي إداري (3 ثوانٍ لكل أدمن×كولباك): الضغطة الثانية المتقاربة
على أي زر مالي (اعتماد/رفض/إعادة تحقق/حسم) تُجاب بـ«⏳ جارٍ التنفيذ…»
بلا تنفيذ مزدوج — البلاغ الميداني: «النقر المزدوج والتحويل المزدوج».

[D-12] نفس الحارس يضمن ألا يُطلق callback بوابة الدفع الرسم مرتين
(قفل per-(admin, callback) أثناء التحرير — ينهي «اللوحة تظهر مرتين»).

فشل الذاكرة (لا Redis) = fail-open: يمر الاستدعاء كما كان (الحارس
تحسين UX/حصانة سباق فوق الحصانات الذرية القائمة في المستودع —
المطالبة الذرية TH-1 تبقى خط الدفاع المالي الحقيقي دائماً).

مسجل في main.py قبل راوترات الاعتماد — أصغر تدخل: لا يمس غير القائمة.
"""
from __future__ import annotations

import logging
import time

from aiogram import BaseMiddleware

logger = logging.getLogger(__name__)

DEBOUNCE_SECONDS = 3.0

# الأفعال المالية الإدارية التي يحميها الحارس (بادئة القيم لا الكامل —
# approve* يلتقط approve/approve_fixed/approve_tx_ask/approve_bare…).
# القائمة مقصودة وحصرية: أزرار العرض/التنقل لا تُخنق.
PROTECTED_ACTION_PREFIXES = (
    "dep_admin:approve",     # DepositAdminCallback — قبول/مخصص/برقم/تخطٍّ
    "dep_admin:reject",      # DepositAdminCallback — رفض
    "tsaadm:retry",          # TsaAdminCallback — إعادة تحقق (نداء مزوّد)
    "tsaadm:approve",        # TsaAdminCallback — حسم يدوي (لوحة الشحن)
    "tsaadm:close_journey",  # TsaAdminCallback — إغلاق رحلة (كتابة قاعدة)
    "tsaadm:dest_sync",      # [V18.1/F4] مزامنة الوجهات (نداء مزوّد)
)

_last_seen: dict[tuple[int, str], float] = {}


def _matches(callback_data: str) -> bool:
    # [V19-DEV] None/فارغ = غير محمي (حارس test_matches_protected_prefixes —
    # الكولباك المجهول يمر كما كان، لا AttributeError).
    if not callback_data:
        return False
    return any(callback_data.startswith(p) for p in PROTECTED_ACTION_PREFIXES)


class ThrottleFinancialMiddleware(BaseMiddleware):
    """debounce 3ث لكل (admin, callback) مالي — الضغطة الثانية toast فقط."""

    async def __call__(self, handler, event, data):
        cb = getattr(event, "data", None) if event is not None else None
        if not cb or not _matches(str(cb)):
            return await handler(event, data)
        user_id = getattr(getattr(event, "from_user", None), "id", None)
        if user_id is None:
            return await handler(event, data)
        key = (int(user_id), str(cb))
        now = time.monotonic()
        last = _last_seen.get(key)
        if last is not None and (now - last) < DEBOUNCE_SECONDS:
            try:
                await event.answer("⏳ جارٍ التنفيذ…")
            except Exception:  # pragma: no cover — سباق answer مزدوج
                pass
            return None  # يُسقط التحديث — لا تنفيذ مزدوج (D-12)
        _last_seen[key] = now
        # تنظيف خفيف دوري (نمو محدود بحجم القائمة المحمية)
        if len(_last_seen) > 512:
            cutoff = now - DEBOUNCE_SECONDS
            for k, ts in list(_last_seen.items()):
                if ts < cutoff:
                    _last_seen.pop(k, None)
        return await handler(event, data)
