"""
واجهة مستخدم موديول SMM — المُصادِقات والمساعدات الآمنة.

[PHASE_14] نمط modules/sms/handlers/sms_user_validators.py بحقول SMM
(خطة §3.4-ثوابت):
  - الثوابت العددية للموديول: PRICE_LOCK_SECONDS (نفس SMS=60) و
    REFILL_COOLDOWN_HOURS و REFILL_WINDOW_DAYS (قابلان للضبط من الإعدادات
    smm_refill_cooldown_hours / smm_refill_window_days) و MAX_LINK_LENGTH.
  - ``_URL_PATTERN`` و ``_is_valid_link``: رابط http/https فقط.
  - ``_is_valid_quantity``: int صريح ضمن حدود الخدمة مع سقف مطلق
    10,000,000 لمنع العبث.
  - ``_mask_link``: نطاق فقط في السجلات (OD-3: تخزين صريح + إخفاء
    بالسجلات — instagram.com/…).
  - ``_check_smm_enabled`` / ``is_smm_section_enabled``: فحص موحَّد
    لتفعيل القسم (إعداد smm_enabled الافتراضي "true").
  - ``_get_user_order`` و ``_provider_for_order`` و ``_notify_admins_low_balance``:
    مساعدات DB/provider تُستخدم من عدة معالجات.
"""
import logging
import re
from typing import Optional

from aiogram.types import CallbackQuery

from services.settings_service import settings_service
from utils.translations import get_text
from utils.i18n import fetch_user_language

logger = logging.getLogger(__name__)

# قفل السعر — الافتراضي الموحّد 300 ثانية (5 دقائق) للوحدتين SMM وSMS عبر
# [NAV-CAT v3.0 / المرحلة 1 — المهمة 1.8]: القيمة الفعلية تُقرأ دائماً من مفتاح
# KV القائم ``smm_price_lock_seconds`` (utils/price_lock.read_price_lock_seconds)
# — هذا الثابت هو الافتراضي الاحتياطي فقط. **قابل للإرجاع إلى 600** (قيمة
# HOTFIX-3) بضبط ``smm_price_lock_seconds = 600`` من الإعدادات بلا تغيير كود
# (كان SMS=60 منفصلاً — وُحّد هنا). التاريخ: [HOTFIX-3] كان 60 ثم 600.
PRICE_LOCK_SECONDS = 300
REFILL_COOLDOWN_HOURS = 24     # قابل للضبط من smm_refill_cooldown_hours
REFILL_WINDOW_DAYS = 30         # من smm_refill_window_days
MAX_LINK_LENGTH = 512
# سقف مطلق للكمية (منع العبث) — فوق أي max مزوّد معقول
ABSOLUTE_MAX_QUANTITY = 10_000_000

# regex validation للرابط المستهدف: http:// أو https:// فقط (خطة §3.4).
_URL_PATTERN = re.compile(r"^https?://[^\s]+$")


def _is_valid_link(value: str) -> bool:
    """تحقق من أن value رابط http/https صالح بطول ≤ MAX_LINK_LENGTH."""
    if not value or len(value) > MAX_LINK_LENGTH:
        return False
    return bool(_URL_PATTERN.match(str(value).strip()))


def _is_valid_quantity(value: str, min_qty: int, max_qty: int) -> bool:
    """تحقق صارم: int صريح ضمن حدود الخدمة [min, max] ومع السقف المطلق."""
    try:
        qty = int(str(value).strip())
    except (ValueError, TypeError):
        return False
    if qty < 1 or qty > ABSOLUTE_MAX_QUANTITY:
        return False
    try:
        lo, hi = int(min_qty), int(max_qty)
    except (ValueError, TypeError):
        return False
    return lo <= qty <= hi


def _mask_link(link: Optional[str]) -> str:
    """إخفاء الرابط للسجلات — نطاق فقط (OD-3): https://instagram.com/abc →
    instagram.com/…. القيمة الفارغة تُرجع '—'."""
    if not link:
        return "—"
    s = str(link).strip()
    # إزالة البروتوكول
    for prefix in ("https://", "http://"):
        if s.startswith(prefix):
            s = s[len(prefix):]
            break
    # النطاق فقط (حتى أول /)
    domain = s.split("/", 1)[0]
    return f"{domain}/…"


async def is_smm_section_enabled() -> bool:
    """حالة قسم خدمات السوشيال من الإعدادات — مشترك بين حارس المدخل
    (_check_smm_enabled) وكيبورد المتجر (get_categories_keyboard يستهلكه
    عبر المستدعين في products.py/user.py). القيمة الافتراضية true."""
    raw = await settings_service.get_setting("smm_enabled", "true")
    return str(raw or "true").lower() != "false"


async def _check_smm_enabled(callback: CallbackQuery) -> bool:
    if not await is_smm_section_enabled():
        lang = await fetch_user_language(callback.from_user.id)
        await callback.answer(get_text("smm_service_disabled", lang), show_alert=True)
        return False
    return True


async def _get_user_order(order_id: int, user_id: int):
    from modules.smm.services.smm_service import smm_service
    return await smm_service.get_user_order(order_id, user_id)


# أداة مساعدة لاختيار المزود الصحيح بناءً على order.provider_id (خطة
# §3.10-ب/22: اختيار مزوّد الطلب دائماً من order.provider_id).
def _provider_for_order(order) -> "SmmProviderBase":  # noqa: F821
    from modules.smm.services.provider_registry import get_provider, get_default_provider
    if order and getattr(order, "provider_id", None):
        p = get_provider(order.provider_id)
        if p:
            return p
    return get_default_provider()


async def _active_provider(state):
    """مزوّد SMM النشط لحالة المستخدم — المصدر الوحيد لكل مسارات الموديول
    (تصفّح/بحث/inline/شراء — [NAV-CAT v3.0 / المرحلة 1 — P-61]):
    ``selected_provider_id`` من FSM إن وُجد (شاشة اختيار المزوّد) وإلا
    المزوّد الافتراضي.

    نُقل من smm_catalog_handlers ليُستهلك من مساري التصفّح وinline معاً
    (كان مسار inline يستورد get_default_provider مباشرة فيشتري على مزوّد
    آخر غير المزوّد المختار). ``state=None`` أو فشل القراءة → الافتراضي.
    """
    from modules.smm.services.provider_registry import (
        get_default_provider, get_provider,
    )
    try:
        data = await state.get_data()
    except Exception:
        data = {}
    provider = get_provider(data.get("selected_provider_id")) \
        if data.get("selected_provider_id") else None
    return provider or get_default_provider()


async def _notify_admins_low_balance(bot, current_balance, required,
                                     provider_id: str = "smmpro") -> None:
    from modules.smm.services.smm_service import smm_service
    await smm_service.notify_admins_low_balance(
        bot=bot, current_balance=current_balance, required=required,
        provider_id=provider_id)


__all__ = [
    "PRICE_LOCK_SECONDS",
    "REFILL_COOLDOWN_HOURS",
    "REFILL_WINDOW_DAYS",
    "MAX_LINK_LENGTH",
    "ABSOLUTE_MAX_QUANTITY",
    "_URL_PATTERN",
    "_is_valid_link",
    "_is_valid_quantity",
    "_mask_link",
    "_check_smm_enabled",
    "is_smm_section_enabled",
    "_get_user_order",
    "_provider_for_order",
    "_active_provider",
    "_notify_admins_low_balance",
    "logger",
]
