"""
واجهة مستخدم موديول SMS — المُصادِقات والمساعدات الآمنة.

يحتوي هذا الملف على:
  - الثوابت العددية للموديول: ``PRICE_LOCK_SECONDS`` و ``RESEND_COOLDOWN_SECONDS``.
  - ``_ID_PATTERN`` و ``_is_valid_id``: مُصادِق صارم لـ service_id / country_id
    من callback_data (منع callback forging).
  - ``_mask_phone``: إخفاء جزئي لرقم الهاتف للعرض في الرسائل الدائمة.
  - ``_check_sms_enabled``: فحص موحَّد لتفعيل خدمة SMS.
  - ``_get_user_order`` و ``_provider_for_order`` و ``_notify_admins_low_balance``:
    مساعدات DB/provider صغيرة تُستخدم من عدة معالجات.

ملاحظة: تم نقل هذه الدوال من ``sms_user.py`` الأصلي دون أي تغيير في المنطق
كجزء من المرحلة 2 (الجولة 3) من إعادة الهيكلة — تقسيم ``sms_user.py``
إلى 4 ملفات متخصصة. الـ router الموحَّد يُعرَّف في ``sms_user_handlers.py``.
"""
import logging
import re
from typing import Optional, TYPE_CHECKING

from aiogram.types import CallbackQuery

from services.settings_service import settings_service
from utils.translations import get_text
# [DRY-FIX-1 + Round3 i18n] مساعد اللغة الموحَّد عبر utils.i18n
# (يعيد تصدير get_user_language من utils.translations و fetch_user_language
# من utils.user_lang). استخدام نقطة دخول واحدة يُسهّل الصيانة.
from utils.i18n import fetch_user_language

# [NAV-CAT v3.0 / المرحلة 3] استيراد نوعي فقط — يصلح توطين التوصيف
# (F821) دون استيراد وقت تشغيل (لا حاجة دائرية).
if TYPE_CHECKING:
    from modules.sms.services.provider_base import SmsProviderBase

logger = logging.getLogger(__name__)

# قفل السعر — [NAV-CAT v3.0 / المرحلة 1 — المهمة 1.8] الوحدة تقرأ القيمة الفعلية
# من مفتاح KV القائم ``smm_price_lock_seconds`` عبر القارئ الموحّد
# (utils/price_lock.read_price_lock_seconds — نفس مفتاح SMM القائم) بدل
# الثابت المحلي المنفصل (كان 60 فقط). هذا الثابت هو الافتراضي الاحتياطي فقط
# — الافتراضي الموحّد 300 مع الوحدة الشقيقة، وقابل للإرجاع إلى 600 (قيمة
# SMM في HOTFIX-3) بضبط ``smm_price_lock_seconds = 600`` من الإعدادات.
PRICE_LOCK_SECONDS = 300
RESEND_COOLDOWN_SECONDS = 30

# regex validation لـ service_id و country_id من callback_data.
# المُولِّدات SMSPool تُرجع أرقاماً صحيحة موجبة بطول حتى 10 أرقام. أي قيمة أخرى
# تشير إلى تلاعب (callback forging) أو خطأ برمجي. نرفضها مبكراً قبل تمريرها للمزود.
_ID_PATTERN = re.compile(r"^\d{1,10}$")


def _is_valid_id(value: str) -> bool:
    """تحقق من أن value هو رقم صحيح موجب بطول 1-10 أرقام."""
    if not value:
        return False
    return bool(_ID_PATTERN.match(str(value)))


# إخفاء رقم الهاتف في العرض — لا نُظهر الرقم الكامل
# في الرسالة الدائمة (edit_text). القاعدة: أول 4 أحرف + '•••' + آخر حرفين.
# مثال: +1234567890 → +123•••90. للأسطح القصيرة (< 6 أحرف) نُخفي كل شيء
# ما عدا آخر حرفين.
def _mask_phone(phone: Optional[str]) -> str:
    """إخفاء جزئي لرقم الهاتف للعرض في الرسائل الدائمة.

    مثال: '+1234567890' → '+123•••90'
    للأسطح القصيرة (أقل من 6 أحرف) نُظهر آخر حرفين فقط.
    القيمة الفارغة تُرجع '—'.
    """
    if not phone:
        return "—"
    s = str(phone)
    if len(s) <= 6:
        # قصير جداً — نُظهر آخر حرفين فقط
        if len(s) <= 2:
            return "••"
        return "•" * (len(s) - 2) + s[-2:]
    return s[:4] + "•••" + s[-2:]


def _flag_from_short(short: Optional[str]) -> str:
    """علم الدولة من رمزها المكوّن من حرفين (ISO 3166-1 alpha-2) عبر
    رموز المؤشرات الإقليمية — يغطي كل دول المزود (~151) بدل خريطة
    الأعلام الثابتة ذات الـ12 دولة القديمة. أي رمز غير صالح → 🌍.

    [NAV-CAT v3.0 / المرحلة 3 — 3.3/P-18] منتقي الدول الكامل المرقّم
    يحتاج علماً لكل دولة لا للشائعة فقط.
    """
    s = str(short or "").strip().upper()
    if len(s) == 2 and s.isalpha() and s.isascii():
        return "".join(chr(0x1F1E6 + ord(ch) - ord("A")) for ch in s)
    return "🌍"


async def _get_user_balance_cents(user_id: int) -> Optional[int]:
    """رصيد المستخدم بالسنتات أو None عند غياب الحساب/خطأ DB —
    لسطر «رصيدك» في شاشة تأكيد الشراء (كان يُمرّر فارغاً دائماً
    فيظهر «رصيدك: $» — [NAV-CAT v3.0 / المرحلة 3 — 3.11/P-65])."""
    try:
        from database.manager import db_manager
        from database.models import User
        from sqlalchemy import select
        async with db_manager.get_session() as session:
            result = await session.execute(
                select(User.balance).where(User.telegram_id == user_id)
            )
            return result.scalar_one_or_none()
    except Exception as exc:
        logger.warning(f"_get_user_balance_cents({user_id}) failed: {exc}")
        return None


async def is_sms_section_enabled() -> bool:
    """[PHASE_13] حالة قسم الأرقام المؤقتة من الإعدادات — مشترك بين حارس
    المدخل (_check_sms_enabled) وكيبورد المتجر (get_categories_keyboard
    يستهلكه عبر المستدعين في products.py/user.py). القيمة الافتراضية true."""
    raw = await settings_service.get_setting("sms_enabled", "true")
    return str(raw or "true").lower() != "false"


async def _check_sms_enabled(callback: CallbackQuery) -> bool:
    if not await is_sms_section_enabled():
        lang = await fetch_user_language(callback.from_user.id)
        await callback.answer(get_text("sms_service_disabled", lang), show_alert=True)
        return False
    return True


async def _get_user_order(order_id: int, user_id: int):
    from modules.sms.services.sms_service import sms_service
    return await sms_service.get_user_order(order_id, user_id)


async def _active_provider(state):
    """مزوّد SMS النشط لحالة المستخدم — نقل لنمط SMM (P-61):
    ``selected_provider_id`` من FSM إن وُجد (شاشة اختيار المزوّد) وإلا
    المزوّد الافتراضي. ``state=None`` أو فشل القراءة → الافتراضي.

    [NAV-CAT v3.0 / المرحلة 3 — 3.1] مسار التصفّح/البحث الجديد يستهلكه
    كي لا يعرض كتالوج مزوّد غير المزوّد المختار."""
    from modules.sms.services.provider_registry import (
        get_default_provider, get_provider,
    )
    try:
        provider_id = (await state.get_data()).get("selected_provider_id")
    except Exception:
        provider_id = None
    if provider_id:
        provider = get_provider(provider_id)
        if provider:
            return provider
    return get_default_provider()


# أداة مساعدة لاختيار المزود الصحيح بناءً على order.provider_id.
# تُرجِع المزود الافتراضي إذا كان provider_id فارغاً أو غير مسجَّل (backward-compatible).
def _provider_for_order(order) -> "SmsProviderBase":
    from modules.sms.services.provider_registry import get_provider, get_default_provider
    if order and getattr(order, "provider_id", None):
        p = get_provider(order.provider_id)
        if p:
            return p
    return get_default_provider()


async def _notify_admins_low_balance(bot, current_balance: float, required: float) -> None:
    from modules.sms.services.sms_service import sms_service
    await sms_service.notify_admins_low_balance(bot=bot, current_balance=current_balance, required=required)


__all__ = [
    "PRICE_LOCK_SECONDS",
    "RESEND_COOLDOWN_SECONDS",
    "_ID_PATTERN",
    "_is_valid_id",
    "_mask_phone",
    "_flag_from_short",
    "_get_user_balance_cents",
    "_check_sms_enabled",
    "is_sms_section_enabled",
    "_get_user_order",
    "_active_provider",
    "_provider_for_order",
    "_notify_admins_low_balance",
    "logger",
]
