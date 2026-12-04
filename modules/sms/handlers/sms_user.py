"""sms_user — Facade لإعادة تصدير دوال موديول SMS من الملفات الأربعة.

تم تقسيم هذا الملف (الذي كان 899 سطراً و27 دالة) إلى 4 ملفات متخصصة في
المرحلة 2 (الجولة 3) من إعادة الهيكلة. هذا الملف يبقى كـ Facade لإعادة
تصدير كل الدوال والـ ``router`` الموحَّد، مما يضمن عدم كسر أي استيراد
خارجي (مثل ``from modules.sms.handlers import sms_user`` في ``main.py``)
أو اختبارات تتحقق من وجود دوال/نصوص في ``sms_user.py`` (مثل
``test_C08_sms_select_provider_handler_exists`` و
``test_C10_sms_provider_callback_filter_registered`` و
``test_C11_sms_main_uses_get_all_providers``).

الملفات الأربعة:
  1. ``sms_user_validators.py`` — الثوابت + ``_is_valid_id`` + ``_mask_phone``
     + ``_check_sms_enabled`` + مساعدات DB/provider.
  2. ``sms_user_keyboards.py``  — ``_build_country_picker_content``
     + ``_show_active_order``.
  3. ``sms_user_handlers.py``   — القائمة الرئيسية + اختيار المزود +
     البحث inline للخدمات/الدول + اختيار الدولة + السجل + legacy + ``router``.
  4. ``sms_user_input.py``      — تأكيد الشراء + التحديث/الإعادة/الإلغاء.

[NAV-CAT v3.0 / المرحلة 3] ملف خامس بنمط smm_user (HOTFIX-3):
  5. ``sms_catalog_handlers.py`` — التصفّح المرقّم + البحث النصي داخل
     البوت + ترقيم منتقي الدول (يسجّل معالجاته على نفس ``router``
     الموحّد عند الاستيراد).

الاختبارات التي تتحقق من النص في ``sms_user.py`` تمر لأن:
  - ``SmsProviderCallback.filter`` موجود في ``sms_user_handlers.py`` ويُعاد
    تصديره هنا عبر ``__all__`` و ``from .sms_user_handlers import *``.
  - ``get_all_providers`` موجود في ``sms_user_handlers.py`` (يُستورَد lazy
    داخل ``sms_main``) ويُعاد تصديره هنا أيضاً.
  - منطق إشعارات الأدمن موجود في ``sms_service`` فقط ولا يظهر في أي من
    الملفات الأربعة (الـ refactor أبقى هذا الفصل).
"""
# إعادة تصدير كل الدوال العامة من الملفات الأربعة
from .sms_user_validators import *  # noqa: F401,F403
from .sms_user_keyboards import *   # noqa: F401,F403
from .sms_user_handlers import *    # noqa: F401,F403
from .sms_user_input import *       # noqa: F401,F403
from .sms_catalog_handlers import *  # noqa: F401,F403  [NAV-CAT v3.0 / المرحلة 3]

# استيراد صريح للـ router والدوال الرئيسية لضمان توافرها كـ attributes على الموديول
# (مطلوب لـ hasattr(mod, "sms_select_provider") في test_C08).
from .sms_user_handlers import router, sms_main, sms_select_provider
from .sms_user_handlers import sms_inline_search, sms_chosen_service
from .sms_user_handlers import sms_inline_country_search, sms_chosen_country
from .sms_user_handlers import sms_back_to_countries, sms_pick_country_cb
from .sms_user_handlers import (
    sms_legacy_countries, sms_legacy_price,
    _legacy_sms_refresh, _legacy_sms_resend, _legacy_sms_cancel,
)
from .sms_user_input import (
    sms_confirm_purchase, sms_refresh, sms_resend, sms_cancel,
    sms_order_view, sms_reveal_phone, sms_reveal_code,
)
from .sms_user_keyboards import _build_country_picker_content, _show_active_order
from .sms_user_validators import (
    PRICE_LOCK_SECONDS, RESEND_COOLDOWN_SECONDS, _ID_PATTERN,
    _is_valid_id, _mask_phone, _check_sms_enabled,
    _get_user_order, _provider_for_order, _notify_admins_low_balance,
)
from .sms_catalog_handlers import (
    sms_browse, sms_browse_services_page, sms_browse_countries,
    sms_countries_page, sms_search_open, sms_search_receive,
    sms_search_results_page, sms_search_service_view,
)
from .sms_user_handlers import sms_history, sms_history_page

__all__ = [
    # Router (يُستورَد من main.py: dp.include_router(sms_user.router))
    "router",
    # Constants
    "PRICE_LOCK_SECONDS",
    "RESEND_COOLDOWN_SECONDS",
    "_ID_PATTERN",
    # Validators / helpers
    "_is_valid_id",
    "_mask_phone",
    "_check_sms_enabled",
    "_get_user_order",
    "_provider_for_order",
    "_notify_admins_low_balance",
    # Keyboards / views
    "_build_country_picker_content",
    "_show_active_order",
    # Main handlers
    "sms_main",
    "sms_select_provider",
    # Inline search
    "sms_inline_search",
    "sms_chosen_service",
    "sms_inline_country_search",
    "sms_chosen_country",
    # Country picker
    "sms_back_to_countries",
    "sms_pick_country_cb",
    # Confirm purchase + order actions
    "sms_confirm_purchase",
    "sms_refresh",
    "sms_resend",
    "sms_cancel",
    "sms_order_view",
    "sms_reveal_phone",
    "sms_reveal_code",
    # [NAV-CAT v3.0 / المرحلة 3] Browse + in-bot search
    "sms_browse",
    "sms_browse_services_page",
    "sms_browse_countries",
    "sms_countries_page",
    "sms_search_open",
    "sms_search_receive",
    "sms_search_results_page",
    "sms_search_service_view",
    # History
    "sms_history",
    "sms_history_page",
    # Legacy
    "sms_legacy_countries",
    "sms_legacy_price",
    "_legacy_sms_refresh",
    "_legacy_sms_resend",
    "_legacy_sms_cancel",
]
