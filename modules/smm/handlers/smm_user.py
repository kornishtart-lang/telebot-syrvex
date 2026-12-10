"""smm_user — Facade لإعادة تصدير دوال موديول SMM من الملفات الأربعة.

[PHASE_14] نمط modules/sms/handlers/sms_user.py الحرفي: التقسيم إلى ملفات
متخصصة (validators/keyboards/handlers/input) + هذا الـ Facade لإعادة تصدير
كل الدوال والـ ``router`` الموحَّد — يضمن عدم كسر أي استيراد خارجي
(مثل ``from modules.smm.handlers import smm_user`` في ``main.py``).

الملفات الأربعة:
  1. ``smm_user_validators.py`` — الثوابت + المُصادِقات + مساعدات DB/provider.
  2. ``smm_user_keyboards.py``  — بطاقة التأكيد + بطاقة الطلب النشط + السجل.
  3. ``smm_user_handlers.py``  — الشاشة الرئيسية + اختيار المزوّد + البحث
     inline + إدخال الرابط/الكمية + السجل + ``router``.
  4. ``smm_user_input.py``      — تأكيد الشراء + عرض/تحديث/إلغاء/تعبئة الطلب.
"""
# إعادة تصدير كل الدوال العامة من الملفات الأربعة
from .smm_user_validators import *  # noqa: F401,F403
from .smm_user_keyboards import *   # noqa: F401,F403
from .smm_user_handlers import *   # noqa: F401,F403
from .smm_user_input import *      # noqa: F401,F403
from .smm_catalog_handlers import *  # noqa: F401,F403  [HOTFIX-3]

# استيراد صريح للـ router والدوال الرئيسية لضمان توافرها كـ attributes
from .smm_user_handlers import (
    router, POPULAR_PLATFORMS,
    smm_main, smm_select_provider,
    smm_inline_search, smm_chosen_service,
    smm_receive_link, smm_receive_quantity,
    smm_change_link, smm_history, smm_history_page,
)
from .smm_user_input import (
    smm_confirm_purchase, smm_order_view,
    smm_refresh, smm_cancel, smm_refill,
)
from .smm_catalog_handlers import (
    smm_browse, smm_browse_platforms_page, smm_browse_categories,
    smm_browse_services, smm_service_buy, smm_service_view,
    smm_search_open, smm_search_receive, smm_search_results_page,
    smm_search_service_view, smm_quantity_preset, smm_change_quantity,
)
from .smm_user_keyboards import (
    STATUS_ICONS, build_confirm_keyboard, build_history_keyboard,
    build_quantity_presets_keyboard, order_status_text, build_active_order_keyboard,
    _order_card, _show_active_order,
)
from .smm_user_validators import (
    PRICE_LOCK_SECONDS, REFILL_COOLDOWN_HOURS, REFILL_WINDOW_DAYS,
    MAX_LINK_LENGTH, ABSOLUTE_MAX_QUANTITY, _URL_PATTERN,
    _is_valid_link, _is_valid_quantity, _mask_link,
    _check_smm_enabled, is_smm_section_enabled,
    _get_user_order, _provider_for_order, _notify_admins_low_balance,
)

__all__ = [
    # Router (يُستورَد من main.py: dp.include_router(smm_user.router))
    "router",
    # Constants
    "PRICE_LOCK_SECONDS",
    "REFILL_COOLDOWN_HOURS",
    "REFILL_WINDOW_DAYS",
    "MAX_LINK_LENGTH",
    "ABSOLUTE_MAX_QUANTITY",
    "_URL_PATTERN",
    "STATUS_ICONS",
    "POPULAR_PLATFORMS",
    # Validators / helpers
    "_is_valid_link",
    "_is_valid_quantity",
    "_mask_link",
    "_check_smm_enabled",
    "is_smm_section_enabled",
    "_get_user_order",
    "_provider_for_order",
    "_notify_admins_low_balance",
    # Keyboards / views
    "build_confirm_keyboard",
    "build_history_keyboard",
    "build_quantity_presets_keyboard",
    "order_status_text",
    "build_active_order_keyboard",
    "_order_card",
    "_show_active_order",
    # Main handlers
    "smm_main",
    "smm_select_provider",
    "smm_inline_search",
    "smm_chosen_service",
    "smm_receive_link",
    "smm_receive_quantity",
    "smm_change_link",
    "smm_history",
    "smm_history_page",
    # Catalog browse + in-bot search [HOTFIX-3]
    "smm_browse",
    "smm_browse_platforms_page",
    "smm_browse_categories",
    "smm_browse_services",
    "smm_service_buy",
    "smm_service_view",
    "smm_search_open",
    "smm_search_receive",
    "smm_search_results_page",
    "smm_search_service_view",
    "smm_quantity_preset",
    "smm_change_quantity",
    # Confirm purchase + order actions
    "smm_confirm_purchase",
    "smm_order_view",
    "smm_refresh",
    "smm_cancel",
    "smm_refill",
]
