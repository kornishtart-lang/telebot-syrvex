import logging
from html import escape
from typing import List, Any, Optional
from aiogram.types import (
    InlineKeyboardMarkup, InlineKeyboardButton
)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from utils.translations import get_text
from database.models import Category, Product
from database.constants import UserRole
from utils.callback_factories import (
    MainMenuCallback, AdminMenuCallback, CategoryCallback,
    ProductCallback, WalletCallback,
    DepositMethodCallback, DepositAdminCallback,
    LanguageCallback,
    CancelCallback,
    WalletHistoryCallback,
)
from services.permission_service import permission_service

logger = logging.getLogger(__name__)

#: [NAV-CAT v3.0 / المرحلة 2 — P-16] حجم صفحة قائمة باقات القسم للزبون —
#: 12 زراً بالصفحة (قوائم تُقرأ: صف تنقل + رقائق فرز + زر بحث فوقها).
#: تاريخياً 40 (F4-أ — هامش أمان تحت حد أزرار تيليجرام): الاختباران
#: المثبِّتان للقيمة القديمة (test_phase10_p3v2_f9.py:60 و
#: test_phase10_p3v2_f4.py:169) حُدّثا في نفس التغيير (قاعدة RK-11).
PRODUCTS_PAGE_SIZE = 12


# [PHASE_10.P3v2 / F6-ب — F-15] get_main_menu حُذفت — طبقة كيبورد الرد
# الميتة: صفر مستدعين في المستودع كله (القائمة الحية get_inline_main_menu
# أدناه). وبنمطها حُذفت get_cart_keyboard (كانت كذلك بلا مستدعٍ).


# ── [NAV-CAT v3.0 / P0-0.1] التذييل الموحَّد get_nav_footer ────────────

def get_nav_footer(
    lang: str = "ar",
    back_callback: Any = None,
    include_home: bool = True,
    include_cancel: bool = False,
    cancel_action: str = "general",
) -> List[List[InlineKeyboardButton]]:
    """صفوف التذييل الموحَّد لكل شاشات المتجر (R1/R2/R3):

    - صف أخير ثابت: [⬅️ رجوع][🏠 الرئيسية] — الرجوع عديم الحالة: وجهته
      مشفّرة في الزر نفسه مع الصفحة (``back_callback`` — مصنع CallbackData
      أو نص كولباك جاهز)، والرئيسية عبر ``MainMenuCallback(action=
      "back_to_main")`` القائم (معالجه في handlers/navigation.py يمسح
      الحالة قبل العرض).
    - صف [❌ إلغاء] اختياري قبل الأخير لأنماط الإدخال (``include_cancel``)
      عبر ``CancelCallback`` القائم (معالجه جاهز في handlers/cancel.py).

    يعيد قائمة صفوف أزرار (كل صف قائمة أزرار) — تُدمج في أي
    InlineKeyboardBuilder عبر ``append_nav_footer`` أو ``builder.row(*row)``.
    """
    rows: List[List[InlineKeyboardButton]] = []
    if include_cancel:
        rows.append([InlineKeyboardButton(
            text=get_text("btn_cancel", lang),
            callback_data=CancelCallback(action=cancel_action).pack(),
        )])
    last_row: List[InlineKeyboardButton] = []
    if back_callback is not None:
        cb_data = back_callback.pack() if hasattr(back_callback, "pack") \
            else back_callback
        last_row.append(InlineKeyboardButton(
            text=get_text("btn_nav_back", lang),
            callback_data=str(cb_data)[:64],
        ))
    if include_home:
        last_row.append(InlineKeyboardButton(
            text=get_text("btn_nav_home", lang),
            callback_data=MainMenuCallback(action="back_to_main").pack(),
        ))
    if last_row:
        rows.append(last_row)
    return rows


def append_nav_footer(
    builder: InlineKeyboardBuilder,
    lang: str = "ar",
    back_callback: Any = None,
    include_home: bool = True,
    include_cancel: bool = False,
    cancel_action: str = "general",
) -> InlineKeyboardBuilder:
    """إلحاق صفوف get_nav_footer بلوحة قائمة (خط الاستهلاك القياسي).

    يعيد نفس اللوحة بعد الإلحاق — يسمح بسلسلة نداء واحدة في المستدعين.
    """
    for row in get_nav_footer(
        lang=lang,
        back_callback=back_callback,
        include_home=include_home,
        include_cancel=include_cancel,
        cancel_action=cancel_action,
    ):
        builder.row(*row)
    return builder


def get_home_button(lang: str = "ar") -> InlineKeyboardButton:
    """زر [🏠 الرئيسية] وحده — لشاشات العمق ≥2 التي تملك صف رجوعها الخاص
    (R3): يُلحق صفاً كاملاً بعد صف الرجوع القائم دون ازدواج أزرار الرجوع."""
    return InlineKeyboardButton(
        text=get_text("btn_nav_home", lang),
        callback_data=MainMenuCallback(action="back_to_main").pack(),
    )


def append_home_row(builder: InlineKeyboardBuilder, lang: str = "ar") -> InlineKeyboardBuilder:
    """إلحاق صف [🏠 الرئيسية] الكامل للوحة (R3 — الصيغة الأبسط للاستهلاك)."""
    builder.row(get_home_button(lang))
    return builder


def get_inline_main_menu(
    user_role: str,
    lang: str = "ar",
    cart_count: int = 0,
) -> InlineKeyboardMarkup:
    """
     القائمة الرئيسية المُعاد هيكلتها:
      [🛍 المتجر] [🛒 السلة (N)]
      [👤 حسابي]
      [🆘 الدعم]
      [🌍 اللغة]
    cart_count=0 → "🛒 السلة"
    cart_count>0 → "🛒 السلة (N)"
    backward compatible: لا تأثير على استدعاءات بدون cart_count.
    """
    builder = InlineKeyboardBuilder()

    # --- صف 1: المتجر + السلة مع عداد حي ---
    cart_base = get_text("btn_cart_base", lang)
    cart_label = (
        f"🛒 {cart_base} ({cart_count})" if cart_count > 0 else f"🛒 {cart_base}"
    )
    builder.row(
        InlineKeyboardButton(
            text=get_text("btn_store", lang),
            callback_data=CategoryCallback(action="browse").pack()
        ),
        InlineKeyboardButton(text=cart_label, callback_data="cart")
    )

    # --- صف 2: حسابي ---
    # [PHASE_13 / عيب 3] زر «📱 أرقام مؤقتة» انتقل إلى شاشة المتجر
    # (get_categories_keyboard — الدخول من «🛍 المتجر» لا من القائمة
    # الرئيسية) بأمر المشغّل — الانحراف الموثق U1.
    builder.row(
        InlineKeyboardButton(
            text=get_text("btn_my_account", lang),
            callback_data=MainMenuCallback(action="my_account").pack()
        )
    )

    # --- صف 3: الدعم ---
    builder.row(
        InlineKeyboardButton(
            text=get_text("btn_support", lang),
            callback_data=MainMenuCallback(action="support").pack()
        )
    )

    # --- صف 4: اللغة ---
    builder.row(
        InlineKeyboardButton(
            text=get_text("btn_language", lang),
            callback_data=LanguageCallback(lang_code="select").pack()
        )
    )

    # --- صف الأدمن (مشروط) ---
    if user_role in [UserRole.SUPER_ADMIN, UserRole.OPERATOR, UserRole.ADMIN, UserRole.SUPPORT]:
        builder.row(InlineKeyboardButton(
            text=get_text("btn_admin_panel", lang),
            callback_data=AdminMenuCallback(action="main").pack()
        ))

    return builder.as_markup()


def get_admin_main_menu(lang: str = "ar", user_role: str = UserRole.ADMIN) -> InlineKeyboardMarkup:
    """إنشاء لوحة تحكم المشرف الرئيسية باستخدام CallbackData — تصفية الأزرار بحسب دور المستخدم"""
    builder = InlineKeyboardBuilder()
    if permission_service.has_permission(user_role, "manage_products"):
        builder.row(InlineKeyboardButton(text=get_text("adm_btn_categories", lang),
                                         callback_data=AdminMenuCallback(action="categories").pack()))
        builder.row(InlineKeyboardButton(text=get_text("adm_btn_products", lang),
                                         callback_data=AdminMenuCallback(action="products").pack()))
    if permission_service.has_permission(user_role, "manage_orders"):
        builder.row(InlineKeyboardButton(text=get_text("adm_btn_orders", lang),
                                         callback_data=AdminMenuCallback(action="orders").pack()))
    if permission_service.has_permission(user_role, "manage_users"):
        builder.row(InlineKeyboardButton(text=get_text("adm_btn_users", lang),
                                         callback_data=AdminMenuCallback(action="users").pack()))
    if permission_service.has_permission(user_role, "manage_settings"):
        builder.row(InlineKeyboardButton(text=get_text("adm_btn_settings", lang),
                                         callback_data=AdminMenuCallback(action="settings").pack()))
    if permission_service.has_permission(user_role, "broadcast"):
        builder.row(InlineKeyboardButton(text=get_text("adm_btn_broadcast", lang),
                                         callback_data=AdminMenuCallback(action="broadcast").pack()))
    if permission_service.has_permission(user_role, "manage_coupons"):
        builder.row(InlineKeyboardButton(text=get_text("adm_btn_coupons", lang),
                                         callback_data=AdminMenuCallback(action="coupons").pack()))
    if permission_service.has_permission(user_role, "view_stats"):
        builder.row(InlineKeyboardButton(text=get_text("adm_btn_stats", lang),
                                         callback_data=AdminMenuCallback(action="stats").pack()))
        builder.row(
            InlineKeyboardButton(text=get_text("btn_report_24h", lang),
                                 callback_data=AdminMenuCallback(action="report_24h").pack()),
            InlineKeyboardButton(text=get_text("btn_export_users", lang),
                                 callback_data=AdminMenuCallback(action="export_users").pack())
        )
    # [PHASE_13 / عيب 1] زر adm_btn_sms حُذف من اللوحة الرئيسية بأمر
    # المشغّل (الانحراف U4) — الدخول الإداري الوحيد للقسم عبر
    # «⚙️ المزودون» ← صف SMSPool ← لوحة القسم (admin_providers.py).
    # [PHASE_9 / T10] «⚙️ المزودون» — لوحة إدارة المزودين (حالة/رصيد، مفاتيح
    # SUPER_ADMIN حصراً، هوامش، مزامنة، طلبات معلقة بحسم يدوي، قائمة الحجب).
    # صلاحية الدخول = manage_products (ADMIN فأعلى)؛ المفاتيح تُخفى داخل
    # اللوحة عن غير SUPER_ADMIN. يُضاف قبل زر قاعدة البيانات (الأكثر امتيازاً
    # يبقى آخر زر قبل صف العودة الختامي — حارس TestKeyboardWiring في
    # tests/core/test_admin_database).
    if permission_service.has_permission(user_role, "manage_products"):
        builder.row(InlineKeyboardButton(text=get_text("adm_btn_providers", lang),
                                         callback_data=AdminMenuCallback(action="providers").pack()))

    # [PLAN_TSA v2.0 / PHASE_15 — 15-د-3] «💳 الدفع التلقائي» — لوحة TSA
    # (حالة المزودين/الأرصدة/الطوابير/المفاتيح بـ probe حي) — **بعد صف
    # المزودين مباشرة** (خطة §7-د زر 1). صلاحية الدخول manage_store — نفس ما
    # يفحصه الميدلوير (PREFIX_PERMISSION_MAP: 'admin_menu:tsa').
    if permission_service.has_permission(user_role, "manage_store"):
        builder.row(InlineKeyboardButton(text=get_text("btn_tsaadm_panel", lang),
                                         callback_data=AdminMenuCallback(action="tsa").pack()))

    # [PHASE_10.P3v2 / AD-3] «📋 سجل العمليات» — أول مصدِّر لشاشة adm_audit
    # القائمة (كانت بلا أي زر ولا أمر — ميزة امتثال ميتة AD-04). صلاحيتها
    # view_audit_logs (SUPER_ADMIN وADMIN). كولباك نصي قائم («adm_audit»)
    # مثل admin_db_open — قبل زر قاعدة البيانات (قاعدة الأكثر امتيازاً
    # أخيراً مع حارس TestKeyboardWiring).
    if permission_service.has_permission(user_role, "view_audit_logs"):
        builder.row(InlineKeyboardButton(text=get_text("adm_btn_audit", lang),
                                         callback_data="adm_audit"))

    # [Phase E / PLAN_V3 §Step E.1] "🗄 قاعدة البيانات" section — the most
    # privileged panel surface (backup trigger / VACUUM / stuck-order
    # cleanup), gated by manage_settings (SUPER_ADMIN today), appended
    # BEFORE the closing back button per the current layout.
    if permission_service.has_permission(user_role, "manage_settings"):
        builder.row(InlineKeyboardButton(text=get_text("admin.db.title", lang),
                                         callback_data="admin_db_open"))

    builder.row(InlineKeyboardButton(text=get_text("btn_back", lang),
                                     callback_data=MainMenuCallback(action="back_to_main").pack()))
    return builder.as_markup()


def get_categories_keyboard(
    categories: List[Category],
    lang: str = "ar",
    sms_enabled: bool = True,
    smm_enabled: bool = True,
) -> InlineKeyboardMarkup:
    """عرض الأقسام الرئيسية فقط (parent_id IS NULL)

    [PHASE_13 / عيب 3] زر «📱 أرقام مؤقتة» داخل شاشة المتجر — صف كامل
    العرض بعد زر البحث وقبل صفوف الأقسام (طلب المشغّل). sms_enabled=False
    يخفي الزر (القسم معطّل من لوحة الأدمن — نفس فلسفة only_active
    للأقسام). القراءة في المستدعي عبر is_sms_section_enabled() كي تبقى
    الدالة نقية متزامنة (عقد CAT/F4 الموضعي محفوظ: البحث أولاً).

    [PHASE_14 / OD-11-أ] زر «📈 خدمات السوشيال ميديا» — صف كامل العرض بعد
    صف «أرقام مؤقتة» وقبل صفوف الأقسام (نفس ترتيب الإضافة التاريخي).
    smm_enabled=False يخفي الزر (القسم معطّل من لوحة الأدمن — نمط
    PHASE_13/عيب-3 حرفياً). القراءة في المستدعي عبر is_smm_section_enabled().
    """
    builder = InlineKeyboardBuilder()
    # [PHASE_10.P3v2 / CAT] زر البحث في رأس قائمة الأقسام الجذرية.
    builder.row(InlineKeyboardButton(
        text=get_text("btn_search", lang),
        callback_data="search_open"))
    if sms_enabled:
        builder.row(InlineKeyboardButton(
            text=get_text("btn_sms_numbers", lang),
            callback_data="sms_main"))
    # [PHASE_14 / OD-11-أ] صف خدمات السوشيال ميديا بعد صف الأرقام المؤقتة
    if smm_enabled:
        builder.row(InlineKeyboardButton(
            text=get_text("btn_smm_services", lang),
            callback_data="smm_main"))
    for cat in categories:
        # عرض أيقونة مختلفة إذا كان للقسم وصف
        icon = "🗂" if getattr(cat, 'description_ar', None) or getattr(cat, 'description_en', None) else "📁"
        # [PHASE_10.P3 / F4-د — F-13] اسم القسم مهرب: الاسم مصدره مزامنة
        # المزود/إدخال أدمن — قوس < فيه كان يكسر الرسالة (parse_mode HTML)
        # ويُبتلع الخطأ في except العام.
        builder.row(InlineKeyboardButton(
            text=f"{icon} {escape(cat.name)}",
            callback_data=CategoryCallback(action="view", category_id=cat.id).pack()
        ))
    builder.row(InlineKeyboardButton(
        text=get_text('btn_back', lang),
        callback_data=MainMenuCallback(action="back_to_main").pack()
    ))
    return builder.as_markup()


def get_products_sort_chips(
    category_id: int, lang: str = "ar", sort: str = "n",
) -> List[InlineKeyboardButton]:
    """[NAV-CAT v3.0 / المرحلة 2 — P-20] رقائق فرز الباقات — صف واحد
    [⬆️ الأرخص][⬇️ الأغلى][🔤 الافتراضي] بترميز ``prods:{cat}:{page}:{s}``
    حيث s ∈ {n,a,d} (نمط رقائق SMM P-23): تبديل الفرز يعيد للصفحة 0،
    وأزرار التنقل تحمل الفرز المختار كي تبقى القائمة على نفسه.

    توافق خلفي (R13): كولباكات ``prods:{cat}:{page}`` القديمة ثلاثية
    الأجزاء (بلا الفرز) تُفك في products_page_handler بالافتراضي 'n'.
    """
    return [
        InlineKeyboardButton(
            text=get_text("products_sort_cheapest_btn", lang),
            callback_data=f"prods:{category_id}:0:a"),
        InlineKeyboardButton(
            text=get_text("products_sort_expensive_btn", lang),
            callback_data=f"prods:{category_id}:0:d"),
        InlineKeyboardButton(
            text=get_text("products_sort_default_btn", lang),
            callback_data=f"prods:{category_id}:0:n"),
    ]


def get_products_keyboard(
    products: List[Product], category_id: int, lang: str = "ar",
    page: int = 0, total_pages: int = 1,
    back_to_category_id: int = None,
    sort: str = "n",
) -> InlineKeyboardMarkup:
    """قائمة باقات القسم — بنّاء صفحة واحدة (F4-أ — F-09).

    `products` = شريحة هذه الصفحة فقط (مرتّبة في طبقة العرض قبل التمرير —
    utils/natural_sort.py). صف تنقل «السابق N/M / التالي» بنمط
    srvpage/adm_ords القائم عبر `prods:{category_id}:{page}:{sort}` + زر
    رجوع للقسم الأب (F4-ج — F-10) بدل جذور المتجر.

    [NAV-CAT v3.0 / المرحلة 2 — P-20/P-CAT] رقائق الفرز أعلى القائمة
    (n/a/d — قائمة بخيار واحد بلا رقائق، نمط SMM) + زر [🔍 بحث] في رأس
    الشاشة (عُمّم على كل شاشات الأقسام — كان الجذور المُدارة فقط).

    توافق خلفي: الوسيط `sort` اختياري بلافتراضي 'n' — النداءات القائمة
    بلاه تعمل بالفرز الافتراضي القائم.
    """
    builder = InlineKeyboardBuilder()
    from decimal import Decimal
    # [NAV-CAT v3.0 / المرحلة 2 — P-CAT/2.3] زر البحث في رأس شاشة الباقات.
    builder.row(InlineKeyboardButton(
        text=get_text("btn_search", lang),
        callback_data="search_open"))
    # رقائق الفرز أعلى القائمة (خيار واحد — لا رقائق، نمط SMM).
    if len(products) > 1 or total_pages > 1:
        builder.row(*get_products_sort_chips(category_id, lang, sort))
    for p in products:
        # Decimal division بدل float division لتفادي
        # أخطاء التقريب المالي عند تحويل السنتات إلى دولار للعرض.
        price_usd = Decimal(p.price_usd) / Decimal(100)
        btn_text = f"{escape(p.name)} - {price_usd:,.2f}$"
        builder.row(InlineKeyboardButton(
            text=btn_text,
            callback_data=ProductCallback(
                action="view", product_id=p.id, category_id=category_id,
                page=page,
            ).pack()
        ))

    if total_pages > 1:
        nav_row = []
        if page > 0:
            nav_row.append(InlineKeyboardButton(
                text=get_text("btn_prev", lang),
                callback_data=f"prods:{category_id}:{page - 1}:{sort}"))
        nav_row.append(InlineKeyboardButton(
            text=f"{page + 1}/{total_pages}",
            callback_data=f"prods:{category_id}:{page}:{sort}"))
        if page + 1 < total_pages:
            nav_row.append(InlineKeyboardButton(
                text=get_text("btn_next", lang),
                callback_data=f"prods:{category_id}:{page + 1}:{sort}"))
        builder.row(*nav_row)

    # [F4-ج — F-10] الرجوع للقسم الأب لا لجذور المتجر — قفز مستويين كان
    # يفرض على الزبون إعادة الدخول من الجذور لكل قسم.
    if back_to_category_id:
        back_cb = CategoryCallback(
            action="view", category_id=back_to_category_id).pack()
    else:
        back_cb = CategoryCallback(action="browse").pack()
    builder.row(InlineKeyboardButton(
        text=get_text('btn_back', lang), callback_data=back_cb))
    # [NAV-CAT v3.0 / P0-0.2 — R3] شاشة العمق ≥2 (متجر → قسم → باقات):
    # صف [🏠 الرئيسية] بعد صف الرجوع — مسار للرئيسية ضمن نقرتين.
    append_home_row(builder, lang)
    return builder.as_markup()


def get_product_detail_keyboard(product_id: int, category_id: int, lang: str = "ar", is_provider_product: bool = False, from_page: int = 0) -> InlineKeyboardMarkup:
    """إنشاء أزرار التحكم في صفحة تفاصيل المنتج باستخدام CallbackData

    [PHASE_9 / T5.4] منتج مزود (is_provider_product=True): زر «أضف للسلة» لا
    يظهر أصلاً — شراء مباشر فقط (منتجات المزود خارج السلة كلياً).
    [PHASE_10.P3 / F4 — إضافة V2 رقم 2] زر الرجوع يعود لقائمة باقات نفس
    القسم **بنفس الصفحة** (`prods:{cat}:{page}`) بدل إعادة فتح القسم من
    صفحته الأولى — نفس صنف F-10.
    """
    builder = InlineKeyboardBuilder()
    if is_provider_product:
        builder.row(
            InlineKeyboardButton(text=get_text('btn_buy_now', lang),
                                 callback_data=ProductCallback(action="buy_now", product_id=product_id,
                                                               category_id=category_id,
                                                               page=from_page).pack()),
        )
    else:
        builder.row(
            InlineKeyboardButton(text=get_text('btn_add_to_cart', lang),
                                 callback_data=ProductCallback(action="add_to_cart", product_id=product_id,
                                                               category_id=category_id).pack()),
            InlineKeyboardButton(text=get_text('btn_buy_now', lang),
                                 callback_data=ProductCallback(action="buy_now", product_id=product_id,
                                                               category_id=category_id,
                                                               page=from_page).pack())
        )
    # [إضافة V2 رقم 2] الرجوع لقائمة باقات نفس القسم بنفس الصفحة التي
    # فُتح منها المنتج — prods:{cat}:{page} (لو القسم مجهول → سلوك
    # القديم: فتح القسم من أول صفحة).
    # [NAV-CAT v3.0 / المرحلة 4 — 4.1] buy_now يحمل الصفحة أيضاً — شاشة
    # إلغاء الشراء تعيد لبطاقة المنتج وتحفظ صفحة القائمة (P-06).
    if category_id:
        back_cb = f"prods:{category_id}:{from_page}"
    else:
        back_cb = CategoryCallback(action="browse").pack()
    builder.row(InlineKeyboardButton(text=get_text("btn_back", lang),
                                     callback_data=back_cb))
    # [NAV-CAT v3.0 / P0-0.2 — R3] بطاقة الباقة (متجر → قسم → باقات → بطاقة):
    # صف [🏠 الرئيسية] بعد صف الرجوع للقائمة.
    append_home_row(builder, lang)
    return builder.as_markup()


def get_wallet_keyboard(lang: str = "ar", user=None) -> InlineKeyboardMarkup:
    """إنشاء أزرار قسم المحفظة باستخدام CallbackData

    [PLAN_TSA v2.0 / PHASE_17 — 17-3] + صف [🧾 معاملاتي] + [💳 إيداعاتي]
    (قراءة فقط). [V18/O-1] زر السحب حُذف نهائياً مع ميزة السحب كاملة.
    """
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text=get_text('btn_deposit', lang),
                                     callback_data=WalletCallback(action="deposit").pack()))
    # [PHASE_17] زر «معاملاتي» — دائماً (قراءة فقط بلا شروط)
    builder.row(InlineKeyboardButton(
        text=get_text('btn_my_transactions', lang),
        callback_data=WalletHistoryCallback(page=0, flt="all").pack()))
    # [PHASE_17] زر «إيداعاتي» — حالة كل طلب إيداع
    builder.row(InlineKeyboardButton(
        text=get_text('my_deposits_title', lang).replace("<b>", "").replace("</b>", ""),
        callback_data=WalletCallback(action="my_deposits").pack()))
    builder.row(InlineKeyboardButton(text=get_text('btn_back', lang),
                                     callback_data=MainMenuCallback(action="back_to_main").pack()))
    return builder.as_markup()


def split_deposit_method_groups(methods: List[Any],
                                auto_ready_ids: Optional[set] = None):
    """[V20-P1/O-4/D-4] التقسيم الموحد لقائمة طرق الشحن (مصدر واحد
    للأزرار ولنص الشاشة): ``(جاهز تلقائي حقيقةً, البقية)``.

    * الجاهز حصراً = نفس مقياس ترويج deposit_step2 (auto_ready_ids + كود)
      — لا وعد كاذب (بلاغ الميدان C1/C2: أزرار بلا اسم طريقة وبلا فعل).
    * البقية = اليدوي أولاً ثم التلقائي غير الجاهز (يظهر بلا شارة =
      يدوي صريح F-5 — رحلته تقع يدوية فعلاً عند عدم الجهوزية)."""
    ready = [m for m in methods
             if (auto_ready_ids is not None and m.id in auto_ready_ids
                 and getattr(m, "code", None))]
    manual = [m for m in methods if m not in ready and not getattr(m, "code", None)]
    not_ready_auto = [m for m in methods if m not in ready and m not in manual]
    return ready, manual + not_ready_auto


def get_deposit_methods_keyboard(methods: List[Any], lang: str = "ar",
                                 auto_ready_ids: Optional[set] = None
                                 ) -> InlineKeyboardMarkup:
    """قائمة طرق شحن الرصيد — [V20-P1/O-4/D-4] **الأزرار = الطرق حصراً**:
    ترويستا المجموعتين صارت نصاً في رسالة الشاشة
    (``deposit_methods_screen_text`` — تُستدعى من deposit_step1) لا أزرار
    noop كاملة العرض (كل صف زر في تيليغرام يبدو زر طريقة قابلاً للنقر —
    بلاغ الميدان C1: الزبون يضغطه ولا شيء يحدث).

    [V20-P1/O-4] شارة ⚡ تعود **على زر كل طريقة تلقائية جاهزة حقيقةً**
    (نفس مقياس auto_ready_ids — «سيريتيل كاش ⚡») · غير الجاهزة واليدوية
    بلا شارة (يدوي صريح F-5 كما هو). معالج ``dep_method_group_none``
    يبقى في wallet.py شاهد قبر للأزرار القديمة العالقة (توافق R13)."""
    ready, rest = split_deposit_method_groups(methods, auto_ready_ids)
    builder = InlineKeyboardBuilder()
    for m in ready:
        builder.row(InlineKeyboardButton(
            text=f"{m.name} ⚡",
            callback_data=DepositMethodCallback(method_id=m.id).pack()))
    for m in rest:
        builder.row(InlineKeyboardButton(
            text=m.name,
            callback_data=DepositMethodCallback(method_id=m.id).pack()))
    builder.row(InlineKeyboardButton(text=get_text("btn_back", lang),
                                     callback_data=WalletCallback(action="main").pack()))
    return builder.as_markup()


def deposit_methods_screen_text(methods: List[Any], auto_ready_ids: Optional[set],
                                lang: str = "ar") -> str:
    """[V20-P1/O-4/D-4] نص شاشة قائمة الطرق: العنوان + ترويستا المجموعتين
    **نصاً** (كل مجموعة عند توفر أعضائها فقط — لا ترويسة يتيمة) + الدليل
    المُعاد صياغته ليطابق الشكل النهائي (الشارة على الزر لا الترويسة)."""
    ready, rest = split_deposit_method_groups(methods, auto_ready_ids)
    parts = [get_text("wallet_choose_method", lang)]
    if ready:
        parts.append(get_text("wallet_methods_group_auto", lang))
    if rest:
        parts.append(get_text("wallet_methods_group_manual", lang))
    parts.append(get_text("wallet_method_legend", lang))
    return "\n\n".join(parts)


def get_deposit_verification_keyboard(deposit_id: int, amount_cents: int = 0, lang: str = "ar", provider: str = "") -> InlineKeyboardMarkup:
    """أزرار مراجعة طلب الشحن للمشرفين باستخدام CallbackData

    [V19/PHASE_1/D-1 — O-3] ``provider``: صفوف المزوّدين ذوي قدرة find_tx
    (tsa_sham/tsa_syriatel) تحصل على مسار «اعتماد برقم العملية":
      * ✅ اعتماد برقم العملية — FSM يسأل الرقم ثم يقيّد external_tx_id
        (يغلق ثقب «نفس العملية والرصيد مرتين» في مساره الأخير المتبقي).
      * ✏️ اعتماد بمبلغ مخصص · ❌ رفض — كما كانا (R13).
      * ⏭ اعتماد بلا رقم (غير موصى به) — تخطٍّ صريح موثّق للأدمن.
    الصفوف الأخرى (manual البحت) تبقى بلوحة اليوم حرفياً (R13 — العرف
    القائم: approve_fixed_ask ذو الخطوة التأكيدية ثم القبول بالمبلغ)."""
    builder = InlineKeyboardBuilder()

    is_tsa_find = provider in ("tsa_sham", "tsa_syriatel")
    if is_tsa_find:
        if amount_cents > 0:
            from decimal import Decimal as _D
            amount_display = _D(amount_cents) / _D(100)
            builder.row(
                InlineKeyboardButton(
                    text=get_text("adm_deposit_approve_with_tx", lang,
                                  amount=f"{amount_display:.2f}"),
                    callback_data=DepositAdminCallback(
                        action="approve_tx_ask", deposit_id=deposit_id,
                        amount=amount_cents).pack()))
        builder.row(
            InlineKeyboardButton(
                text=get_text("adm_deposit_approve_custom", lang),
                callback_data=DepositAdminCallback(
                    action="approve", deposit_id=deposit_id).pack()),
            InlineKeyboardButton(
                text=get_text("adm_deposit_reject", lang),
                callback_data=DepositAdminCallback(
                    action="reject", deposit_id=deposit_id).pack()))
        builder.row(
            InlineKeyboardButton(
                text=get_text("adm_deposit_approve_bare", lang),
                callback_data=DepositAdminCallback(
                    action="approve_bare", deposit_id=deposit_id,
                    amount=amount_cents or None).pack()))
        return builder.as_markup()

    # زر القبول المباشر (مفيد جداً للقنوات)
    if amount_cents > 0:
        # Decimal division بدل float division لتفادي
        # أخطاء التقريب المالي في رسالة تأكيد شحن الرصيد.
        from decimal import Decimal
        amount_display = Decimal(amount_cents) / Decimal(100)
        # [NAV-CAT v3.0 / المرحلة 5 — 5.16/P-72-أ] زر القبول بالمبلغ الأصلي
        # يقود لخطوة تأكيد ثانية (approve_fixed_ask) — كان ينفذ فوراً من
        # أول ضغطة (الموافقة المالية تتم عبر شاشة تعرض المبلغ والمستخدم).
        builder.row(
            InlineKeyboardButton(
                text=get_text("adm_deposit_approve_fixed", lang, amount=f"{amount_display:.2f}"),
                callback_data=DepositAdminCallback(action="approve_fixed_ask", deposit_id=deposit_id,
                                                   amount=amount_cents).pack()
            )
        )

    builder.row(
        InlineKeyboardButton(text=get_text("adm_deposit_approve_custom", lang),
                             callback_data=DepositAdminCallback(action="approve", deposit_id=deposit_id).pack()),
        InlineKeyboardButton(text=get_text("adm_deposit_reject", lang),
                             callback_data=DepositAdminCallback(action="reject", deposit_id=deposit_id).pack())
    )
    return builder.as_markup()


# [V10-DEAD-BUTTONS] أُزيلت get_payment_methods_keyboard (طرق الدفع ببادئة
# pay_admin:) — دالة ميتة بلا أي مستدعٍ في المستودع، وأزرارها (pay_admin:add
# / pay_admin:delete:{id}) بلا أي معالج مسجَّل — لو استُدعيت يوماً لظهرت
# «انتهت صلاحية هذه العملية». الإدارة الحية لطرق الدفع: handlers/payments.py
# (بادئة ap_ — إضافة/تحرير/تفعيل/حذف بكود الطريقة D3).


def get_language_keyboard() -> InlineKeyboardMarkup:
    """إنشاء قائمة اختيار اللغة باستخدام CallbackData"""
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text="🇸🇦 العربية", callback_data=LanguageCallback(lang_code="ar").pack()),
        InlineKeyboardButton(text="🇺🇸 English", callback_data=LanguageCallback(lang_code="en").pack())
    )
    return builder.as_markup()


def get_back_button(callback_data: Any, lang: str = "ar") -> InlineKeyboardMarkup:
    """زر عودة بسيط بوجهة مخصصة (يدعم CallbackData)"""
    builder = InlineKeyboardBuilder()
    cb_data = callback_data.pack() if hasattr(callback_data, 'pack') else callback_data
    builder.row(InlineKeyboardButton(text=get_text('btn_back', lang), callback_data=cb_data))
    return builder.as_markup()

def get_subcategories_keyboard(subcategories, parent_id: int, lang: str) -> InlineKeyboardMarkup:
    """
     لوحة مفاتيح للأقسام الفرعية.
    تُستدعى من products.py عندما يحتوي القسم الرئيسي على أقسام فرعية.
    """
    builder = InlineKeyboardBuilder()
    for cat in subcategories:
        builder.row(InlineKeyboardButton(
            text=f"📁 {cat.name}",
            callback_data=CategoryCallback(action="view", category_id=cat.id).pack()
        ))
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=CategoryCallback(action="browse", category_id=0).pack()
    ))
    return builder.as_markup()


# ── دوال القائمة الرئيسية المُعاد هيكلتها ────────────────────────────

async def get_cart_count(user_id: int) -> int:
    """
     عدد العناصر في سلة المستخدم.
    يُعيد 0 دائماً عند أي خطأ — لا يكسر القائمة الرئيسية.
    """
    try:
        from database.models import CartItem
        from database.manager import db_manager
        from sqlalchemy import select, func

        async with db_manager.get_session() as session:
            result = await session.execute(
                select(func.count(CartItem.id)).where(CartItem.user_id == user_id)
            )
            return result.scalar() or 0
    except Exception as e:
        logger.warning(f"get_cart_count: فشل لمستخدم {user_id}: {e}")
        return 0


def get_my_account_keyboard(lang: str = "ar") -> InlineKeyboardMarkup:
    """
     3 أزرار + زر رجوع — صفحة حسابي.
    """
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(
            text=get_text("btn_balance", lang),
            callback_data=WalletCallback(action="main").pack()
        ),
        InlineKeyboardButton(
            text=get_text("btn_my_orders", lang),
            callback_data=MainMenuCallback(action="my_orders").pack()
        ),
        InlineKeyboardButton(
            text=get_text("btn_my_referrals", lang),
            callback_data=MainMenuCallback(action="my_referrals").pack()
        )
    )
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=MainMenuCallback(action="back_to_main").pack()
    ))
    return builder.as_markup()


# ── [PHASE_10.P3 / F3 — F-06] «طلباتي» الموحدة: قائمة مرقّمة + تفاصيل ──────

def get_user_orders_keyboard(orders, lang: str, page: int, pages: int) -> InlineKeyboardMarkup:
    """قائمة «طلباتي» للزبون: زر لكل طلب (يفتح شاشة التفاصيل) + صف تنقل
    سابق/تالي على نمط adm_ords القائم + زر عودة للقائمة الرئيسية."""
    builder = InlineKeyboardBuilder()
    for o in orders:
        builder.row(InlineKeyboardButton(
            text=get_text("my_orders_view_btn", lang, id=o.id),
            callback_data=f"my_order:{o.id}:{page}",
        ))
    if pages > 1:
        nav_row = []
        if page > 0:
            nav_row.append(InlineKeyboardButton(
                text=get_text("btn_prev", lang),
                callback_data=f"myord:{page - 1}"))
        nav_row.append(InlineKeyboardButton(
            text=f"{page + 1}/{pages}",
            callback_data=f"myord:{page}"))
        if page + 1 < pages:
            nav_row.append(InlineKeyboardButton(
                text=get_text("btn_next", lang),
                callback_data=f"myord:{page + 1}"))
        builder.row(*nav_row)
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=MainMenuCallback(action="back_to_main").pack()))
    return builder.as_markup()


def get_user_order_detail_keyboard(lang: str, page: int) -> InlineKeyboardMarkup:
    """شاشة تفاصيل طلب الزبون: رجوع لقائمة الطلبات (نفس الصفحة) + الرئيسية."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=f"myord:{page}"))
    builder.row(InlineKeyboardButton(
        text=get_text("btn_main_menu", lang),
        callback_data=MainMenuCallback(action="back_to_main").pack()))
    return builder.as_markup()
