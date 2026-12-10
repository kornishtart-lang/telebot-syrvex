from typing import Tuple, List, Optional
from sqlalchemy.future import select
from database.constants import UserRole
from database.manager import db_manager
from database.models import User
import logging

logger = logging.getLogger(__name__)

class PermissionService:
    """خدمة إدارة الصلاحيات والرتب"""

    # خريطة الصلاحيات لكل رتبة
    # [phase-0.T0.14] manage_store split: store-management callbacks (settings,
    #   mode, emergency stop, referrals, force-join, display options, support
    #   contact) moved from manage_settings to manage_store. Granted to
    #   SUPER_ADMIN + ADMIN — ADMIN can now manage their store's settings
    #   without holding the operator-only manage_settings (which governs the
    #   DB panel, backup/restore, migrations — SUPER_ADMIN = operator alone).
    PERMISSIONS = {
        UserRole.SUPER_ADMIN: {
            'manage_products': True,
            'manage_payment_methods': True,
            'manage_orders': True,
            'manage_users': True,
            'manage_coupons': True,
            'view_stats': True,
            'broadcast': True,
            'manage_settings': True,
            'manage_store': True,
            'view_audit_logs': True,
            'manage_roles': True,
            'emergency_stop': True,
            'adm_main': True
        },
        UserRole.ADMIN: {
            'manage_products': True,
            'manage_payment_methods': True,
            'manage_orders': True,
            'manage_users': True,
            'manage_coupons': True,
            'view_stats': True,
            # VULN-6.14: was False — ADMIN+ can broadcast (was inverted with OPERATOR).
            'broadcast': True,
            'manage_settings': False,
            'manage_store': True,
            'view_audit_logs': True,
            'manage_roles': False,
            'emergency_stop': False,
            'adm_main': True
        },
        UserRole.OPERATOR: {
            'manage_products': True,
            'manage_payment_methods': False,
            'manage_orders': True,
            'manage_users': False,
            'manage_coupons': False,
            'view_stats': False,
            # VULN-6.14: was True — OPERATOR must NOT broadcast (ADMIN+ only).
            'broadcast': False,
            'manage_settings': False,
            'manage_store': False,
            'view_audit_logs': False,
            'manage_roles': False,
            'emergency_stop': False,
            'adm_main': True
        },
        UserRole.SUPPORT: {
            'manage_products': False,
            'manage_payment_methods': False,
            'manage_orders': True,
            'manage_users': False,
            'manage_coupons': False,
            'view_stats': False,
            'broadcast': False,
            'manage_settings': False,
            'manage_store': False,
            'view_audit_logs': False,
            'manage_roles': False,
            'emergency_stop': False,
            'adm_main': True
        },
        UserRole.USER: {
            'manage_products': False,
            'manage_payment_methods': False,
            'manage_orders': False,
            'manage_users': False,
            'manage_coupons': False,
            'view_stats': False,
            'broadcast': False,
            'manage_settings': False,
            'manage_store': False,
            'view_audit_logs': False,
            'manage_roles': False,
            'emergency_stop': False,
            'adm_main': False
        }
    }

    # خريطة ربط الـ Callback Data بالصلاحية المطلوبة
    PREFIX_PERMISSION_MAP = {
        # New CallbackData Prefixes
        'admin_menu:products': 'manage_products',
        'admin_menu:categories': 'manage_products',
        'admin_menu:orders': 'manage_orders',
        'admin_menu:users': 'manage_users',
        'admin_menu:settings': 'manage_store',
        'admin_menu:broadcast': 'broadcast',
        'admin_menu:coupons': 'manage_coupons',
        'admin_menu:stats': 'view_stats',
        'admin_menu:report_24h': 'view_stats',
        'admin_menu:export_users': 'manage_users',
        # [RBAC-FIX 2026-11-24 / commit 6d685aa] لوحة «⚙️ المزودون»
        # كانت غائبة عن الخريطة — فكان زر الدخول للوحة يُرفض بـ UNKNOWN_CALLBACK
        # ("⚠️ هذا الإجراء غير متاح.") حتى لـ SUPER_ADMIN. الصلاحية المطلوبة
        # هي manage_products (نفس ما يفحصه المعالج داخلياً في admin_providers.py).
        'admin_menu:providers': 'manage_products',
        # [PLAN_TSA v2.0 / PHASE_15 — 15-د-3] زر «💳 الدفع التلقائي» في القائمة
        # الرئيسية — manage_store (نفس ما يفحصه المعالج في admin_pay.py).
        'admin_menu:tsa': 'manage_store',
        # بادئة ProviderCallback (utils/callback_factories.py:70 prefix="adm_prov").
        # تسجيل البادئة وحدها كافٍ لأن get_permission_for_callback يطبق
        # longest-prefix-match، فتشمل كل الأفعال: root | aluu_menu |
        # aluu_status | aluu_keys | aluu_keys_rotate | aluu_margins |
        # aluu_margin_default | aluu_margin_categories | aluu_margin_cat_page |
        # aluu_margin_cat_edit | aluu_sync | aluu_sync_now | aluu_reprice_confirm
        # | aluu_reprice_run | aluu_pending | aluu_pending_update |
        # aluu_pending_refund | aluu_pending_complete | aluu_blocklist |
        # aluu_resume_dispatch | disabled.
        # صلاحية manage_products تطابق ما يفحصه كل معالج داخلياً (ADMIN فأعلى)،
        # ما عدا aluu_keys_rotate الذي يفرض SUPER_ADMIN صراحةً داخل المعالج.
        'adm_prov:': 'manage_products',
        'category:': 'manage_products',
        'category:browse': None,    # تصفح الأقسام — مفتوح للجميع
        'category:view': None,      # عرض منتجات قسم — مفتوح للجميع
        'product:view': None,       # عرض تفاصيل منتج — مفتوح للجميع
        'product:edit': 'manage_products',
        'product:delete': 'manage_products',
        
        # Legacy Prefixes
        'ao_v_': 'manage_orders',
        'ao_': 'manage_orders',
        'ord_rj_': 'manage_orders',
        'ord_ap_': 'manage_orders',
        'adm_ords': 'manage_orders',
        'adm_prods': 'manage_products',
        'adm_cats': 'manage_products',
        'adm_cat_add': 'manage_products',
        'adm_cat_': 'manage_products',
        'adm_paym': 'manage_payment_methods',
        'adm_pmethods': 'manage_payment_methods',
        'apm_': 'manage_payment_methods',
        'adm_users': 'manage_users',
        'adm_usrs': 'manage_users',
        'adm_u_': 'manage_users',
        'adm_stats': 'view_stats',
        'adm_stats_details': 'view_stats',
        'adm_st_': 'view_stats',
        'adm_brdcst': 'broadcast',
        'adm_bcst': 'broadcast',
        'adm_br_': 'broadcast',
        'adm_coup': 'manage_coupons',
        'adm_sett': 'manage_store',
        'adm_mode': 'manage_store',
        'adm_sm_': 'manage_store',
        'adm_team': 'manage_roles',
        'adm_te': 'manage_store',
        'adm_sr': 'manage_store',
        'adm_rate': 'manage_store',
        'adm_set_': 'manage_store',
        'adm_main': 'adm_main',
        'admin_main': 'adm_main',
        'ac_': 'manage_products',
        'ap_': 'manage_payment_methods',
        'ap_add': 'manage_payment_methods',      # كانت غائبة → تمر بدون فحص صلاحيات
        'ap_del_': 'manage_payment_methods',     #
        'ap_edit_': 'manage_payment_methods',    #
        # [V19/PHASE_4/D-7 — RBAC-SYNC] شاشات الطرق المنفصلة: apa_* (شاشة
        # الطرق التلقائية وزر إنشاء طريقة الزبائن) — بادئة مستقلة عن ap_
        # (المعالج يفحص manage_payment_methods داخلياً بنفسه — تطابق حرفي).
        'apa_': 'manage_payment_methods',
        # [V19/PHASE_4/D-7 — RBAC-SYNC] زر ترويسة مجموعة قائمة طرق الدفع
        # للزبون (dep_method_group_none) — placeholder غير قابل للنقر بنمط
        # noop/none: معالجه يجيب ضغطة صامتة فقط (لا فعل إداري).
        'dep_method_group_none': None,
        'coupon_': 'manage_coupons',
        'adm_m_': 'manage_store',
        'dep_admin:': 'manage_users',
        'adm_audit': 'view_audit_logs',
        'adm_btn_broadcast': 'broadcast',
        'adm_supp_edit': 'manage_store',
        'dep_meth_': 'manage_payment_methods',    # legacy prefix — kept for backward compat
        # مسار شحن الرصيد — مفتوح لجميع المستخدمين المسجلين
        'wallet:': None,       # wallet:main, wallet:deposit — مفتوح للجميع
        'dep_method:': None,   # اختيار طريقة الدفع — مفتوح للجميع (prefix الصحيح من DepositMethodCallback)
        'team_': 'manage_roles',
        'promote_': 'manage_roles',
        # callbacks إدارية ناقصة — إعادة طبقة الحماية الأولى في الميدلوير
        'adm_force_join':           'manage_store',
        'adm_force_join_set':       'manage_store',
        'adm_force_join_disable':   'manage_store',
        'adm_referral_commission':  'manage_store',
        'adm_signup_bonus':         'manage_store',
        'adm_cleanup_stuck_orders': 'manage_orders',
        'adm_categories_back':      'manage_products',
        'confirm_broadcast':        'broadcast',
        # adm_view_user_ callback — كان غير مُسجَّل فكان IDOR متاح لأي مستخدم
        'adm_view_user_':                       'manage_users',
        # تسجيل callbacks user-facing كانت تعتمد على fail-open —
        # بعد تحويل sentinel لـ UNKNOWN_CALLBACK يجب تسجيلها صراحةً كـ PUBLIC (None)
        # لمنع كسرها. الإغفال السابق كان يعمل فقط لأن fail-open كان يمررها.
        'cart':                None,   # عرض السلة
        'cart_':               None,   # cart_checkout / cart_clear / cart_coupon
        'check_channel_subscription': None,  # فحص الاشتراك بالقناة (force-join)
        'noop':                None,   # placeholder غير قابل للنقر
        'none':                None,   # placeholder غير قابل للنقر
        'cat_parent_none':     'manage_products',  # زار إداري معطل في form الأقسام
        # admin_menu:main — زر "العودة للقائمة الإدارية الرئيسية"
        # كان غير مُسجَّل فكان يُرفض بـ UNKNOWN_CALLBACK رغم أنه زر تنقُّل إداري أساسي.
        'admin_menu:main':     'adm_main',   # زر العودة للوحة الإدارة — يتطلب adm_main
        # [Phase E / PLAN_V3 §Step E.1] لوحة "قاعدة البيانات" (admin_db_*)
        # — القسم الأكثر حساسية في البوت (نسخ احتياطي/VACUUM/تنظيف طلبات)،
        # لذا تُبطَّل بـ manage_settings (SUPER_ADMIN فقط اليوم) مثل قسم
        # الإعدادات. تسجيل البادئة يمنع رفضها بـ UNKNOWN_CALLBACK.
        'admin_db_':           'manage_settings',
        # callbacks إدارية كانت تعتمد على fail-open — تسجيل صريح
        'inv_type_auto':       'manage_products',  # اختيار نوع المخزون (تلقائي)
        'inv_type_manual':     'manage_products',  # اختيار نوع المخزون (يدوي)
        'prod_pid_no':         'manage_products',  # product player_id prompt
        'prod_pid_yes':        'manage_products',

        # ──────────────────────────────────────────────────────────────────────
        # [RBAC-SYNC-FIX 2026-11] تسجيل callbacks لها أزرار ومعالجات موجودة
        # أصلاً لكنها لم تُسجَّل في هذه الخريطة — فكان الميدلوير يرفضها بـ
        # UNKNOWN_CALLBACK حتى لـ SUPER_ADMIN (fail-closed)، وبدت كأزرار ميتة:
        # إضافة المنتجات للسلة، تفاصيل الطلب وأزرار التنفيذ/الرفض عند الأدمن،
        # إدارة المخزون التلقائي، تعديل المنتجات والأقسام، تعديل الأرصدة...
        # هذا تسجيل صريح فقط (لا تغيير منطق) — كل معالج يفحص نفس الصلاحية
        # داخلياً عبر has_permission، لذا القيم هنا تطابق ما يفحصه المعالج.
        # ──────────────────────────────────────────────────────────────────────
        'product:add_to_cart': None,              # إضافة منتج للسلة — مفتوح للجميع
        # [PHASE_10.P3v2 / S1 — عائد الفحص S-01] أزرار قائمة السيرفرات
        # (serverMode="select" من إصلاح E-06): srvopt:{index} لاختيار السيرفر
        # وsrvpage:{page} لترقيم الصفحات — كانت غير مسجلة فكان الميدلوير
        # يرفض الضغطة بـ UNKNOWN_CALLBACK («⚠️ هذا الإجراء غير متاح.») قبل
        # وصولها للمعالج أصلاً، فانكسر مسار الشراء لكل الألعاب ذات قوائم
        # السيرفرات حتى لـ SUPER_ADMIN. التسجيل PUBLIC يطابق كون المعالجين
        # (handle_server_page / handle_server_option_selected) يعملان ضمن
        # FSM رحلة شراء المستخدم نفسه بلا أي فعل إداري.
        'srvopt:':   None,   # اختيار سيرفر من القائمة — مفتوح للجميع
        'srvpage:':  None,   # تنقل صفحات قائمة السيرفرات — مفتوح للجميع
        # [NAV-CAT v3.0 / المرحلة 4 — RBAC-SYNC-FIX] زر [⬅️ رجوع] في خطوات
        # المعرف/السيرفر/الاسم (purchase_back:{coupon|player_id|server}) —
        # انتقال خلفي داخل FSM رحلة شراء المستخدم نفسه بلا أي فعل إداري
        # (مسجل هنا وفي USER_BROWSE_PREFIXES معاً كما في S1).
        'purchase_back:': None,   # رجوع خطوة برحلة الشراء — مفتوح للجميع
        # [NAV-CAT v3.0 / المرحلة 4 — 4.4] أزرار كمية السلة [-]/[+] عبر
        # CartCallback(qty_inc/qty_dec) — أول استخدام للمصنع وفق قرار
        # المرحلة 0. البادئة 'cart:' أخص من 'cart' القائمة أصلاً (كلاهما
        # عام) — تسجيل صريح بنمط RBAC-SYNC-FIX.
        'cart:':     None,   # أزرار كمية السلة (CartCallback) — مفتوح للجميع
        # [PHASE_10.P3 / F3 — الخط الأحمر 12/عرف RBAC-SYNC-FIX] شاشات
        # «طلباتي» الموحدة: ترقيم الصفحات myord:{page} وشاشة التفاصيل
        # my_order:{id}:{page} — مفتوح للجميع (الملكية تُفحص داخل المعالج:
        # order.user_id == user.telegram_id — الطلب يعود لمالك الحساب حصراً).
        'myord:':    None,   # ترقيم صفحات قائمة «طلباتي» — مفتوح للجميع
        'my_order:': None,   # شاشة تفاصيل طلب الزبون (فحص الملكية داخل المعالج)
        # [PHASE_10.P3 / F4 — الخط الأحمر 12/عرف RBAC-SYNC-FIX] ترقيم
        # صفحات قائمة باقات القسم: prods:{category_id}:{page} و
        # [NAV-CAT v3.0 / المرحلة 2 — P-20] الصيغة الموسعة بالفرز
        # prods:{category_id}:{page}:{sort} — تصفح متجر عام بلا أي فعل
        # إداري (مسجل في الخريطتين معاً كما في S1).
        'prods:':    None,   # تنقل صفحات قائمة الباقات — مفتوح للجميع
        # [PHASE_10.P3v2 / CAT — الخط الأحمر 12/عرف RBAC-SYNC-FIX] بحث
        # الألعاب: فتح الحالة وإلغاؤها — مستخدم عادي بلا أي فعل إداري
        # (مسجل في الخريطتين معاً كما في S1/F3/F4).
        'search_open':   None,   # فتح بحث الألعاب — مفتوح للجميع
        'search_cancel': None,   # إلغاء البحث والعودة للأقسام — مفتوح للجميع
        # [PHASE_10.P3 / F5-أ — الخط الأحمر 12] ترقيم صفحات شاشات منتجات
        # الأدمن — نفس صلاحية فتح الشاشة نفسها (فحص مزدوج داخل المعالج).
        'adm_prods_':     'manage_products',   # شاشة كل المنتجات (مرقّمة)
        'adm_cat_prods_': 'manage_products',   # شاشة منتجات قسم (مرقّمة)
        # [PHASE_10.P3v2 / AD-3 — الخط الأحمر 12] تنقل صفحات سجل العمليات
        # (adm_audit_p{page}) — نفس صلاحية الشاشة نفسها (فحص مزدوج داخل
        # المعالج المشترك _render_audit_page).
        'adm_audit_p':    'view_audit_logs',   # ترقيم سجل العمليات
        'adm_coup_delconf_':    'manage_coupons',   # [P3-V2/AD-5] تنفيذ حذف كوبون بعد التأكيد
        'inv_clear_conf_':      'manage_products',  # [P3-V2/AD-5] تنفيذ مسح المخزون بعد التأكيد
        'adm_ord_detail_':      'manage_orders',  # عرض تفاصيل طلب من لوحة الطلبات
        'adm_ord_approve_':     'manage_orders',  # تنفيذ الطلب وإرسال بيانات التسليم
        'adm_ord_reject_':      'manage_orders',  # رفض الطلب واسترداد الرصيد للمستخدم
        'adm_ord_cancel_':      'manage_orders',  # إلغاء طلب NEW
        'adm_ord_confirm_pay_': 'manage_orders',  # تأكيد دفع طلب NEW
        'inventory:':           'manage_products',  # InventoryCallback — إدارة المخزون التلقائي
        # [V10-DEAD-BUTTONS] أُزيل 'pay_admin:' — المصنع ميت بلا معالج ولا باني
        'pedit_':               'manage_products',  # تعديل منتج (اسم/سعر/كمية/تفعيل/حذف)
        'prod_del_confirmed_':  'manage_products',  # تأكيد حذف منتج
        'cat_delete_confirmed_':'manage_products',  # تأكيد حذف قسم
        'cat_parent_':          'manage_products',  # اختيار القسم الأب لقسم فرعي
        'adm_add_sub_':         'manage_products',  # إضافة قسم فرعي
        'adm_edit_bal_':        'manage_users',    # تعديل رصيد مستخدم يدوياً
        'adm_dep_cancel':       'manage_users',    # [P3-V2/F6/M-05] إلغاء إدخال المبلغ النهائي للإيداع
        'adm_toggle_block_':    'manage_users',    # حظر / إلغاء حظر مستخدم
        'adm_set:':             'manage_store',   # AdminSettingsCallback (مكافآت الإحالة)
        'preview_broadcast':    'broadcast',      # معاينة البث قبل الإرسال

        # ──────────────────────────────────────────────────────────────────────
        # [PHASE_12 — ميزة الأرقام المؤقتة] أزيلت قيم legacy الـ 19 لمزود SMS
        # (كانت كلها None للـ legacy_buttons router) واستُبدلت بالخريطة
        # الحقيقية من المصدر: مداخل الأدمن محمية بصلاحياتها، ومداخل المستخدم
        # عامة (None) — راوترات الميزة الحية تلتقطها الآن (modules/sms/).
        # ──────────────────────────────────────────────────────────────────────
        # لوحة أدمن SMS (sms_admin.py) — نفس خريطة المصدر
        'sms_admin_main':            'manage_settings',
        'sms_admin_enable':          'manage_settings',
        'sms_admin_disable':         'manage_settings',
        'sms_admin_set_markup':      'manage_settings',
        'sms_admin_set_threshold':   'manage_settings',
        'sms_admin_stats':           'view_stats',
        # [PHASE_13] مفاتيح SMSPool (نمط adm_prov_keys): بوابة الوسيط
        # manage_settings + فحص is_super_admin إضافي داخل المعالجات (حرس مزدوج)
        'sms_admin_keys':            'manage_settings',
        'sms_admin_keys_rotate':     'manage_settings',
        # مداخل المستخدم للميزة — مفتوحة للجميع (الملكية تُفحص داخل المعالجات)
        'sms_pick_ctr|':             None,   # اختيار دولة SMS
        'sms_back_to_countries|':    None,   # العودة لقائمة دول SMS
        'sms_main':                  None,   # الشاشة الرئيسية للميزة
        'sms_history':               None,   # «طلباتي» SMS
        'sms_prov:':                 None,   # SmsProviderCallback — اختيار المزود
        'sms_ord:':                  None,   # SmsOrderCallback — refresh/resend/cancel/view/phone/code
        'sms_countries|':            None,   # legacy backcompat
        'smsprice|':                 None,   # legacy backcompat
        'sms_confirm_purchase':      None,   # تأكيد الشراء (وراء حاجز idempotency داخل المعالج)
        'sms_refresh|':              None,   # legacy backcompat
        'sms_resend|':               None,   # legacy backcompat
        'sms_cancel|':               None,   # legacy backcompat
        # [NAV-CAT v3.0 / المرحلة 3] تصفّح/بحث/سجل الأرقام داخل البوت —
        # نفس عرف مداخل SMM (HOTFIX-3): مفتوحة للجميع، الملكية تُفحص داخل
        # المعالجات (منتقي الدول يمر عبر sms_pick_ctr| بحارسه القائم).
        'sms_browse':                None,   # جذر تصفّح الخدمات المرقّم
        'sms_cat:':                  None,   # SmsCatalogCallback — svc/ctr
        'sms_ctr:':                  None,   # SmsCountriesCallback — ترقيم منتقي الدول
        'sms_search':                None,   # بدء البحث النصي داخل البوت
        'sms_search:':               None,   # SmsSearchCallback — page/view
        'sms_hist:':                 None,   # SmsHistoryCallback — ترقيم السجل

        # ──────────────────────────────────────────────────────────────────────
        # [PHASE_14 — ميزة خدمات السوشيال ميديا (modules/smm/)] خريطة الصلاحيات
        # نفس بنية SMS أعلاه (خطة §4-7): مداخل الأدمن محمية بصلاحياتها،
        # ومداخل المستخدم عامة (الملكية تُفحص داخل المعالجات).
        # ──────────────────────────────────────────────────────────────────────
        # لوحة أدمن SMM (smm_admin.py)
        'smm_admin_main':            'manage_settings',
        'smm_admin_enable':          'manage_settings',
        'smm_admin_disable':         'manage_settings',
        'smm_admin_set_markup':      'manage_settings',
        'smm_admin_set_threshold':   'manage_settings',
        'smm_admin_pending':         'manage_settings',
        'smm_admin_pending_refund':  'manage_settings',
        'smm_admin_pending_complete': 'manage_settings',
        'smm_admin_stats':           'view_stats',
        'smm_admin_keys':            'manage_settings',
        'smm_admin_keys_rotate':     'manage_settings',
        'smm_apend:':                'manage_settings',   # SmmPendingCallback — refund/complete/page
        # مداخل المستخدم للميزة — مفتوحة للجميع (الملكية تُفحص داخل المعالجات)
        'smm_main':                  None,   # الشاشة الرئيسية للميزة
        'smm_history':               None,   # «طلباتي» SMM
        'smm_confirm_purchase':      None,   # تأكيد الشراء (وراء حاجز idempotency داخل المعالج)
        'smm_change_link':           None,   # تغيير الرابط قبل التأكيد
        'smm_change_qty':            None,   # [HOTFIX-3] تغيير الكمية قبل التأكيد (حرس الحالة داخل المعالج)
        'smm_prov:':                 None,   # SmmProviderCallback — اختيار المزوّد
        'smm_ord:':                  None,   # SmmOrderCallback — view/refresh/cancel/refill
        'smm_browse':                None,   # [HOTFIX-3] جذر تصفّح الكتالوج المنظَّم
        'smm_cat:':                  None,   # [HOTFIX-3] SmmCatalogCallback — plat/cat/svc/view/buy
        'smm_search':                None,   # [HOTFIX-3] بدء البحث النصي داخل البوت
        'smm_search:':               None,   # [HOTFIX-3] SmmSearchCallback — page/view/buy
        'smm_qty:':                  None,   # [HOTFIX-3] SmmQtyCallback — أزرار الكميات الجاهزة (حرس الحالة داخل المعالج)
        'smm_hist:':                 None,   # [HOTFIX-3] SmmHistoryCallback — ترقيم السجل
        'smm_buy:':                  None,   # [HOTFIX-3] بدء الشراء من بطاقة الخدمة (حرس الحالة داخل المعالج)
        # [PLAN_TSA v2.0 / PHASE_15 — 15-د-2 / الخط الأحمر 11/G-13] لوحة «💳 الدفع
        # التلقائي» الإدارية — manage_store عبر الميدلوير (longest-prefix يغطي
        # كل الأفعال: toggle_*/resume/keys/balances/health/pending/review/
        # retry/wd). الأفعال الحساسة تعاد فحصها داخل المعالج (نمط FINAL-FIX
        # MOD-005): keys/keys_local/keys_crypto → SUPER_ADMIN · retry →
        # تحت advisory ‏0x75A1.
        'tsaadm:':                   'manage_store',
        # [PLAN_TSA / PHASE_15 — ج-10] مداخل المستخدم العامة (الملكية تُفحص
        # داخل المعالجات — عرف my_order) — مسجلة هنا وفي USER_BROWSE_PREFIXES
        # معاً (عرف RBAC-SYNC-FIX).
        'tsa_net:':                  None,   # TsaNetCallback — اختيار شبكة الكريبتو (BEP20/ERC20/SOL)
        'depcry:':                   None,   # [V18/PHASE_4] متقاعدة (رحلة white-label حُذفت) — يسقطها fallback_buttons برسالة انتهاء الصلاحية
        'whis:':                     None,   # WalletHistoryCallback — معاملاتي (فحص الملكية داخل المعالج)
        # [RBAC-SYNC-FIX — فخ V3-N1 عينهما] كولباكا نصيان حرفيان داخل FSM
        # المستخدم نفسه (رحلة الإيداع التلقائي ورحلة الشحن) — مسجلان هنا وفي
        # USER_BROWSE_PREFIXES معاً:
        'tsa_fallback_photo':         None,   # زر «إرسال صورة الإيصال» بعد 502/503 (F-4 — تحويل يدوي بنفس الصف)
        'rech_go':                    None,   # تأكيد شحن الرصيد الهاتفي المزدوج (18-ط — داخل FSM المستخدم)
        # [V13-CURRENCY-NATIVE] زرّا اختيار عملة شام كاش (ل.س/$) — داخل FSM
        # المستخدم (الحارس الحقيقي: سياق tsa_sham داخل المعالج) — مسجلة هنا
        # وفي USER_BROWSE_PREFIXES معاً كعرف RBAC-SYNC-FIX.
        'tsa_curr_syp':               None,   # زر «ل.س» في خطوة اختيار العملة
        'tsa_curr_usd':               None,   # زر «$» في خطوة اختيار العملة
        # [V21-NOVA-PARITY] زر «✅ تحقق من الدفعة» في افتتاحية سيريتيل —
        # نقطة تحوّل رحلة داخل FSM المستخدم (الحارس الحقيقي: سياق
        # tsa_syriatel داخل المعالج) — مسجل هنا وفي USER_BROWSE_PREFIXES
        # معاً كعرف RBAC-SYNC-FIX.
        'tsa_verify_payment':         None,   # «تحقق من الدفعة» — افتتاحية نوفا (سيريتيل)
        # [V18 / PHASE_9 / R-3] مدخلا wd:/wdadm: أُزيلا مع صيد legacy_buttons
        # (كما تنص الخطة) — الضغطات القديمة يسقطها حرس الكولباكات اليتيمة.
        # [V18/PHASE_4] رحلة USDT-TXID: أزرار المستخدم العامة داخل رحلته
        # (الملكية/الحالة تُفحص داخل المعالجات — عرف RBAC-SYNC-FIX).
        'txidcopy:':                 None,   # نسخ عنوان المحفظة (toast)
        'txidret':                   None,   # إعادة إدخال رقم العملية
        # [V18/PHASE_6] رحلة فئات الشحن (قدرة المزوّد — خاملة على TSA)
        'rechcat:':                  None,   # RechCatCallback — اختيار الفئة
        'proxy_main':                 None,   # legacy_buttons router
        'proxy:':                     None,   # legacy_buttons router
        'proxy_buy:':                 None,   # legacy_buttons router
        'proxy_act:':                 None,   # legacy_buttons router
        'proxy_pg:':                  None,   # legacy_buttons router
        'proxyc:':                    None,   # legacy_buttons router
        'proxyi:':                    None,   # legacy_buttons router
        'admin_menu:proxy_admin_':    None,   # legacy_buttons router (paginated)
        # [PHASE_12] 'admin_menu:sms_' أزيلت مع بقايا legacy لمزود SMS —
        # راوترات الميزة الحية (modules/sms/) تلتقط مداخلها المسجلة أعلاه.

        # ──────────────────────────────────────────────────────────────────────
        # [RBAC-SYNC-FIX 2026-12 / V3-N1 — إصلاح تقرير التدقيق 02 §5] تسجيل
        # أسطح المرحلة 5 التي بُنيت أزرارها ومعالجاتها ولم تُسجَّل هنا: كان
        # الميدلوير fail-closed يرفضها بـ UNKNOWN_CALLBACK («⚠️ هذا الإجراء
        # غير متاح.») حتى لـ SUPER_ADMIN — فماتت مسارات: الحسم المالي للطلبات
        # (شاشات التأكيد + التنفيذ النهائي)، بحث الطلبات برقمها، بحث منتجات
        # الأدمن، محرر اللائحة البيضاء، ترقيم منتقي القسم الأب، وزر المستخدم
        # [🔄 إعادة حساب السعر]. تسجيل فقط (لا تغيير منطق) — كل معالج يفحص
        # نفس الصلاحية داخلياً عبر has_permission، فالقيم هنا تطابق فحصه.
        # ──────────────────────────────────────────────────────────────────────
        # بحث الطلبات برقمها (admin_orders.py:133) — نفس صلاحية لوحة الطلبات.
        'adm_osearch':          'manage_orders',
        # شاشات تأكيد الحسم المالي (payask/rejask/cnlask) — بوابة 5.14/P-70
        # + أزرار التنفيذ النهائي (payconf/cnlconf/rejconf). معالجاتها
        # (admin_orders.py:483/:497/:467/:513/:574/:707) تفحص manage_orders.
        'adm_ord_payask_':      'manage_orders',
        'adm_ord_rejask_':      'manage_orders',
        'adm_ord_cnlask_':      'manage_orders',
        'adm_ord_payconf_':     'manage_orders',
        'adm_ord_cnlconf_':     'manage_orders',
        'adm_ord_rejconf_':     'manage_orders',
        # بحث منتجات الأدمن: الجذر والفلتر بالقسم (admin.py:159/:166) وترقيم
        # نتائج المصنع AdminProductSearchCallback (admin.py:301) — كلها
        # تفحص manage_products داخلياً.
        'adm_psearch':          'manage_products',
        'adm_psearch_cat_':     'manage_products',
        'adm_psrch:':           'manage_products',
        # محرر اللائحة البيضاء (ProviderWlCallback — كل الأفعال
        # view/page/toggle/name)؛ المعالجات (admin_providers.py:1837/:1919/
        # :1966) تفحص manage_products.
        'adm_wl:':              'manage_products',
        # ترقيم منتقي القسم الأب في تدفق إنشاء قسم (admin_categories_fsm.py:470)
        # — ضمن مسار manage_products المحكوم بمعالج الشاشة الأم.
        'adm_catpar_pg:':       'manage_products',
        # زر المستخدم [🔄 إعادة حساب السعر] في شاشة انتهاء صلاحية قفل السعر
        # (من إصلاح P-58 نفسه) — تصفح عام داخل FSM المستخدم نفسه (مسجل هنا
        # وفي USER_BROWSE_PREFIXES معاً كعرف RBAC-SYNC-FIX).
        'smm_recalc_price':     None,
    }
    
    def has_permission(self, user_role: str, permission: str) -> bool:
        """التحقق من امتلاك رتبة معينة لصلاحية محددة"""
        if user_role not in self.PERMISSIONS:
            return False
        return self.PERMISSIONS[user_role].get(permission, False)
    
    def get_permission_for_callback(self, callback_data: str) -> Optional[str]:
        """تحديد الصلاحية المطلوبة بناءً على بداية نص الـ Callback Data.
         إرجاع القيمة الفعلية من الخريطة (None تعني 'PUBLIC' — مسموح للجميع).
         إرجاع 'UNKNOWN_CALLBACK' sentinel للـ callbacks غير المُسجَّلة في الخريطة —
        يجبر AdminMiddleware على الرفض (fail-closed) بدل التمرير (fail-open) لمنع تصعيد الصلاحيات الكامن.
        """
        # البحث عن أطول بادئة مطابقة أولاً لضمان الدقة (category:browse قبل category:)
        best_match_prefix = None
        best_match_len = 0
        for prefix in self.PREFIX_PERMISSION_MAP:
            if callback_data.startswith(prefix) and len(prefix) > best_match_len:
                best_match_prefix = prefix
                best_match_len = len(prefix)

        if best_match_prefix is not None:
            # قيمة الخريطة: None = PUBLIC، أو اسم صلاحية للإدارية
            return self.PREFIX_PERMISSION_MAP[best_match_prefix]
        # غير مُسجَّل في الخريطة — sentinel يجبر المُتصل على الرفض
        return "UNKNOWN_CALLBACK"

    def is_staff(self, user_role: str) -> bool:
        """التحقق من أن المستخدم ينتمي للطاقم الإداري (أي رتبة أعلى من مستخدم عادي)"""
        return user_role in [UserRole.SUPER_ADMIN, UserRole.ADMIN, UserRole.OPERATOR, UserRole.SUPPORT]

    def is_super_admin(self, user_role: str) -> bool:
        """التحقق من أن المستخدم يحمل رتبة مشرف خارق"""
        return user_role == UserRole.SUPER_ADMIN

    def is_regular_user(self, user_role: str) -> bool:
        """التحقق مما إذا كان المستخدم يحمل رتبة مستخدم عادي فقط"""
        return user_role == UserRole.USER

    async def promote_user(self, target_id: int, new_role: str, admin_id: int) -> bool:
        """ترقية مستخدم إلى رتبة جديدة

         فحص صلاحية manage_roles في الـ service layer —
        الـ callers في الـ handlers يفحصون أيضاً عبر AdminMiddleware/PREFIX_PERMISSION_MAP،
        لكن هذه طبقة دفاع ثانية تمنع أي caller داخلي (cron, scripts, tests) من
        ترقية بدون صلاحية. نأخذ admin_user من DB بدل تمرير role string صراحة
        لضمان عدم ability to spoof.
        """
        # التحقق من صلاحية caller قبل الترقية
        try:
            admin_user = await db_manager.get_user(admin_id)
            if admin_user is None:
                logger.warning(f"promote_user: admin_id={admin_id} غير موجود في DB — رفض")
                return False
            if not self.has_permission(admin_user.role, "manage_roles"):
                logger.warning(
                    f"promote_user: admin_id={admin_id} (role={admin_user.role}) "
                    f"ليس لديه manage_roles — رفض ترقية target={target_id} إلى {new_role}"
                )
                return False
        except Exception as e:
            logger.error(f"promote_user: فشل فحص صلاحية caller: {e}")
            return False

        # قائمة بيضاء للأدوار — متوافقة مع set_user_role لضمان الاتساق المعماري
        if new_role not in [UserRole.ADMIN, UserRole.OPERATOR, UserRole.SUPPORT]:
            logger.warning(f"promote_user: رتبة غير صالحة '{new_role}' طُلبت من admin_id={admin_id}")
            return False
        try:
            await db_manager.update_user_role_atomic(target_id, new_role)
            await db_manager.add_audit_log(admin_id, "PROMOTE_USER", "USER", str(target_id), f"الرتبة الجديدة: {new_role}")
            return True
        except Exception as e:
            logger.error(f"خطأ في PermissionService.promote_user: {e}")
            return False

    async def demote_user(self, target_id: int, admin_id: int) -> bool:
        """تخفيض رتبة مستخدم إلى مستخدم عادي"""
        try:
            # [VULN-8.11] Asymmetric protection: promote_user
            # blocks SUPER_ADMIN promotion via the role whitelist (only ADMIN,
            # OPERATOR, SUPPORT allowed). set_user_role rejects SUPER_ADMIN
            # explicitly. demote_user had NO such check — a manage_roles holder
            # could demote the super admin and lock the system out. Add the
            # same SUPER_ADMIN rejection here for symmetry.
            target_user = await db_manager.get_user(target_id)
            if target_user is None:
                logger.warning(
                    f"demote_user: target_id={target_id} غير موجود في DB — رفض"
                )
                return False
            if target_user.role == UserRole.SUPER_ADMIN:
                logger.warning(
                    f"رفض تخفيض رتبة SUPER_ADMIN uid={target_id} "
                    f"(caller admin_id={admin_id})"
                )
                return False
            await db_manager.update_user_role_atomic(target_id, UserRole.USER)
            await db_manager.add_audit_log(admin_id, "DEMOTE_USER", "USER", str(target_id), "الرتبة الجديدة: USER")
            return True
        except Exception as e:
            logger.error(f"خطأ في PermissionService.demote_user: {e}")
            return False

    async def set_user_role(self, target_tg_id: int, new_role: str, admin_id: int) -> Tuple[bool, str]:
        """تغيير رتبة المستخدم بشكل مباشر مع توثيق العملية.

         فحص صلاحية manage_roles داخلياً — طبقة دفاع
        ثانية beyond AdminMiddleware. الـ handlers تُمرِّر admin_id من المستخدم
        الحالي، لكن لا ضمان أن الـ handler نفسه فحص الصلاحية (مثلاً مسار جديد،
        cron job، أو سكربت إداري). الآن نتحقق صراحةً من أن admin_id يملك
        manage_roles قبل السماح بالتغيير. هذا يمنع تصعيد الصلاحيات الكامن
        إذا التُقِطَت الدالة من سياق غير محمي.
        """
        # فحص صلاحية caller قبل أي تغيير.
        try:
            admin_user = await db_manager.get_user(admin_id)
            if admin_user is None:
                logger.warning(
                    f"set_user_role: admin_id={admin_id} غير موجود في DB — رفض"
                )
                return False, "المستدعي غير موجود"
            if not self.has_permission(admin_user.role, "manage_roles"):
                logger.warning(
                    f"set_user_role: admin_id={admin_id} (role={admin_user.role}) "
                    f"ليس لديه manage_roles — رفض تغيير رتبة target={target_tg_id} إلى {new_role}"
                )
                return False, "لا تملك صلاحية تغيير الرتب"
        except Exception as e:
            logger.error(f"set_user_role: فشل فحص صلاحية caller: {e}")
            return False, f"فشل التحقق من الصلاحية: {e}"

        if new_role == UserRole.SUPER_ADMIN:
            logger.warning(f"[SECURITY] محاولة رفع رتبة SUPER_ADMIN مرفوضة — admin_id={admin_id}, target={target_tg_id}")
            return False, "لا يمكن تعيين رتبة SuperAdmin عبر هذه الدالة"
        if new_role not in [UserRole.USER, UserRole.SUPPORT, UserRole.OPERATOR, UserRole.ADMIN]:
            return False, "رتبة غير صالحة"

        try:
            # نُمرِّر admin_id إلى update_user_role_atomic
            # لتطبق طبقة دفاع ثالثة في database/manager.py (تحقق صلاحية إضافي).
            await db_manager.update_user_role_atomic(target_tg_id, new_role, actor_id=admin_id)
            await db_manager.add_audit_log(admin_id, "ROLE_CHANGE", "USER", str(target_tg_id), f"الرتبة الجديدة: {new_role}")
            return True, "تم تغيير الرتبة بنجاح"
        except PermissionError as pe:
            # update_user_role_atomic يرفع PermissionError
            # إذا فشل فحص الصلاحية الداخلي. نُعيد رسالة واضحة بدل stack trace.
            logger.warning(f"set_user_role: رفض داخلي من update_user_role_atomic: {pe}")
            return False, str(pe) or "لا تملك صلاحية تغيير الرتب"
        except Exception as e:
            logger.error(f"خطأ في PermissionService.set_user_role: {e}")
            return False, f"فشل تغيير الرتبة: {str(e)}"

    async def get_staff_members(self) -> List[User]:
        """جلب قائمة جميع أعضاء فريق العمل من قاعدة البيانات"""
        async with db_manager.get_session() as session:
            stmt = select(User).where(User.role != UserRole.USER)
            result = await session.execute(stmt)
            return result.scalars().all()

permission_service = PermissionService()