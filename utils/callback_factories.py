from aiogram.filters.callback_data import CallbackData
from typing import Optional

class MainMenuCallback(CallbackData, prefix="main_menu"):
    """CallbackData لأزرار القائمة الرئيسية"""
    action: str

class AdminMenuCallback(CallbackData, prefix="admin_menu"):
    """CallbackData لأزرار لوحة تحكم المشرف"""
    action: str
    # [VULN-8.10] Add page field for pagination.
    page: int = 0

class CategoryCallback(CallbackData, prefix="category"):
    """CallbackData لأزرار الأقسام

    [NAV-CAT v3.0 / المرحلة 5 — 5.3] أفعال لوحة القسم الجديدة (منتقي
    الأيقونة والتحريك) تستخدم كولباكات نصية مستقلة (adm_cat_icon:* /
    adm_cat_move:*) كي لا يتغير packing هذا المصنع المستهلك في كل شاشات
    الزبون (اختبار المرحلة 2 يثبّت «category:view:{id}» حرفياً).
    """
    action: str # 'view', 'edit', 'delete', 'add_product', 'list_prods'
    category_id: Optional[int] = None

class ProductCallback(CallbackData, prefix="product"):
    """CallbackData لأزرار المنتجات"""
    action: str # 'view', 'add_to_cart', 'buy_now', 'edit', 'delete'
    product_id: Optional[int] = None
    category_id: Optional[int] = None # لإعادة التوجيه بعد العملية
    # [PHASE_10.P3 / F4 — إضافة V2 رقم 2] صفحة قائمة الباقات التي فُتح
    # منها المنتج — الرجوع من التفاصيل يعود لنفس الصفحة (prods:{cat}:{page}).
    # توافق خلفي كامل: الكولباكات القديمة بلا الحقل تُفك بنفسها (None).
    page: Optional[int] = None

class CartCallback(CallbackData, prefix="cart"):
    """CallbackData لأزرار سلة التسوق"""
    action: str # 'remove', 'checkout', 'clear', 'apply_coupon'
    product_id: Optional[int] = None # للمنتجات الفردية في السلة

class WalletCallback(CallbackData, prefix="wallet"):
    """CallbackData لأزرار المحفظة"""
    action: str # 'main', 'deposit', 'withdraw'

class DepositMethodCallback(CallbackData, prefix="dep_method"):
    """CallbackData لاختيار طريقة الشحن"""
    method_id: int

class DepositAdminCallback(CallbackData, prefix="dep_admin"):
    """CallbackData لإجراءات المشرف على طلبات الشحن"""
    action: str # 'approve', 'reject', 'approve_fixed'
    deposit_id: int
    amount: Optional[int] = None

# [V10-DEAD-BUTTONS] أُزيل PaymentMethodAdminCallback (prefix="pay_admin")
# — بلا أي معالج في المستودع كله وبلا أي بناء أزرار حي (الدالة الوحيدة
# التي بنتها أُزيلت من keyboards.py — دالة ميتة بلا مستدعٍ). الإدارة
# الحية لطرق الدفع ببادئة ap_ (handlers/payments.py).

class LanguageCallback(CallbackData, prefix="lang"):
    """CallbackData لاختيار اللغة"""
    lang_code: str

class CancelCallback(CallbackData, prefix="cancel"):
    """CallbackData لأزرار الإلغاء العامة"""
    action: str # 'general', 'deposit', 'admin_action', 'purchase'

class InventoryCallback(CallbackData, prefix="inventory"):
    """CallbackData لإدارة المخزون التلقائي"""
    action: str # 'manage', 'add', 'delete', 'view', 'clear'
    product_id: int
    item_id: Optional[int] = None
    page: int = 0

class AdminSettingsCallback(CallbackData, prefix="adm_set"):
    """ CallbackData لأزرار إعدادات مكافأة التسجيل"""
    action: str  # set_referrer_bonus | set_referred_bonus | set_recipient_type | save_recipient_type
    value: Optional[str] = None  # يُستخدم عند save_recipient_type لحفظ القيمة المختارة


class ProviderCallback(CallbackData, prefix="adm_prov"):
    """[PHASE_9 / T10 · PHASE_11 / MP5] CallbackData لأزرار لوحة «⚙️ المزودون».

    أفعال الجذر والقائمة: root | aluu_menu | aluu_status | aluu_keys |
    aluu_keys_rotate | aluu_margins | aluu_margin_default |
    aluu_margin_categories | aluu_margin_cat_page | aluu_margin_cat_edit |
    aluu_sync | aluu_sync_now | aluu_reprice_confirm | aluu_reprice_run |
    aluu_pending | aluu_pending_update | aluu_pending_refund |
    aluu_pending_complete | aluu_blocklist | aluu_resume_dispatch.

    [NAV-CAT v3.0 / المرحلة 5 — 5.5/5.15] الفعل ``aluu_pending_refund``
    (استرجاع مالي عكسي) يعرض شاشة تأكيد الآن، والتنفيذ الفعلي عبر
    ``aluu_refund_go`` (الكولباكات القديمة في الرسائل المعلقة تقود للتأكيد
    أيضاً — لا تنفيذ مالي بلا تأكيد من أي سطح). أسوأ حالة
    «adm_prov:refgo:xxxx…32:9999:99999999:» = 61 بايت أسوأ حالة (فعل قصير عمداً — يبقى ضمن الحد مع أطول معرف مزود) — ضمن حد 64.

    [MP5] الحقل ``provider_id`` يعمم اللوحة على كل مزود مسجل (السجل مصدر
    الحقيقة؛ أسماء الأفعال aluu_* تاريخية وتخدم كل المزودين). الأزرار
    القديمة (بلا الحقل) لا تُفك بعد الترقية — حارس الكولباكات اليتيمة
    (F6/M-02) يرد عليها برسالة انتهاء الصلاحية.
    """
    action: str
    provider_id: str = "aluu"        # [MP5] معرف المزود المستهدف
    page: int = 0                 # صفحة الطلبات المعلقة
    order_id: Optional[int] = None  # طلب معلّق بعينه (تحديث/استرجاع/إكمال)
    category_id: Optional[int] = None  # قسم مُدار (عرض/تعديل هامش)


class SmsProviderCallback(CallbackData, prefix="sms_prov"):
    """
    لاختيار مزود SMS.

    prefix="sms_prov" (8 أحرف) — آمن مع كل إصدارات aiogram.

    [NAV-CAT v3.0 / المرحلة 5 — 5.10/P-08] الحقل ``admin``: صف المزود في
    جذر لوحة المزودين يفتح لوحة القسم الإدارية (sms_admin_main) بدل
    منتقي المزود للزبون. ``admin=1`` من صف الأدمن، ``admin=0`` (الافتراضي)
    من واجهة الزبون — معالج الزبون القائم مقيَّد بـ F.admin == 0 فلا
    يلتقط ضغطات الأدمن. توافق خلفي كامل: كولباكات الرسائل القديمة
    (بلا الحقل) تُفك بـ 0. أسوأ حالة «sms_prov:xxxxxxxxxxxxxxxx:1» ≈ 23.
    """
    provider_id: str
    admin: int = 0


class SmsOrderCallback(CallbackData, prefix="sms_ord"):
    """
    يستبدل النمط الهش:
        f"sms_refresh|{order.id}" ← ينكسر مع split("|")[1]

    القيم المسموحة لـ action:
      'refresh', 'resend', 'cancel', 'view',
      'phone'  — [NAV-CAT v3.0 / المرحلة 3 — P-55] إظهار الرقم الكامل في
                 popup عابر (لا يبقى في الرسالة الدائمة).
      'code'   — [NAV-CAT v3.0 / المرحلة 3 — P-64] إعادة عرض كود طلب مكتمل
                 في popup عابر (مخزَّن مشفَّراً في DB أصلاً).

    [NAV-CAT v3.0 / المرحلة 3 — P-15 بنمط SMM] الحقل ``page`` (صفحة السجل
    التي فُتحت منها البطاقة): [رجوع] في بطاقة الطلب يعود للسجل بنفس الصفحة.
    توافق خلفي كامل (R13): كولباكات الرسائل القديمة بلا الحقل تُفك بـ 0.

    ⚠️ prefix="sms_ord" (7 أحرف) — أقصر من "sms_order" لضمان
       عدم تجاوز حد 64 حرف للـ callback_data الكاملة.
       أسوأ حالة «sms_ord:phone:999999999:999999» ≤ 64 بايت.
    """
    action:   str
    order_id: int
    page:     int = 0


class SmsCatalogCallback(CallbackData, prefix="sms_cat"):
    """
    [NAV-CAT v3.0 / المرحلة 3 — 3.1] تصفّح خدمات الأرقام المؤقتة داخل
    البوت على نمط SmmCatalogCallback — خدمات المزود مرقّمة، ثم منتقي الدول.

    القيم المسموحة لـ action:
      'svc' — صفحة قائمة الخدمات المرقّمة (page)
      'ctr' — منتقي دول الخدمة رقم ``svc`` (page = صفحة المنتقي،
              ``ppage`` = صفحة الخدمات التي فُتح منها المنتقي — رجوع واعٍ)

    ⚠️ أسوأ حالة «sms_cat:ctr:99999:999:999» ≈ 26 بايت — ضمن حد 64.
    """
    action: str
    svc:    int = 0
    page:   int = 0
    ppage:  int = 0


class SmsCountriesCallback(CallbackData, prefix="sms_ctr"):
    """
    [NAV-CAT v3.0 / المرحلة 3 — 3.3] ترقيم صفحات منتقي الدول — الدولة تُختار
    بمعرّف الخدمة الخام (يعمل من مساري التصفّح والبحث معاً ومن الرسائل
    القديمة): 10 دول مرقّمة بالصفحة بأعلام.

    ⚠️ أسوأ حالة «sms_ctr:9999999999:9999» ≈ 23 بايت — ضمن حد 64.
    """
    srv:  str
    page: int = 0


class SmsSearchCallback(CallbackData, prefix="sms_search"):
    """
    [NAV-CAT v3.0 / المرحلة 3 — 3.2] نتائج البحث النصي داخل البوت
    (search_ranked) — الفهارس إلى قائمة نتائج مخزّنة في FSM
    (sms_search_ids) على نمط SmmSearchCallback.

    القيم المسموحة لـ action:
      'page' — صفحة نتائج البحث
      'view' — فتح منتقي الدول لخدمة من النتائج (idx داخل قائمة النتائج،
               page = صفحة النتائج التي فُتح منها المنتقي — رجوع واعٍ)
    """
    action: str
    idx:    int = 0
    page:   int = 0


class SmsHistoryCallback(CallbackData, prefix="sms_hist"):
    """
    [NAV-CAT v3.0 / المرحلة 3 — 3.4] ترقيم صفحات سجل طلبات الأرقام
    («طلباتي») — 8 طلبات بالصفحة بنمط SmmHistoryCallback.
    """
    page: int


# ── [PHASE_14 / SMM] مصانع كولباك ميزة خدمات السوشيال ميديا (خطة §4-3) ────

class SmmProviderCallback(CallbackData, prefix="smm_prov"):
    """
    [PHASE_14] لاختيار مزوّد SMM (عند تعدد المزودين).

    prefix="smm_prov" (8 أحرف) — آمن مع كل إصدارات aiogram.

    [NAV-CAT v3.0 / المرحلة 5 — 5.10/P-08] الحقل ``admin`` كنمط
    SmsProviderCallback: صف المزود في جذر لوحة المزودين يفتح لوحة القسم
    الإدارية (smm_admin_main). أسوأ حالة ≈ 23 بايت — ضمن حد 64.
    """
    provider_id: str
    admin: int = 0


class SmmOrderCallback(CallbackData, prefix="smm_ord"):
    """
    [PHASE_14] أفعال طلب SMM من بطاقة الطلب النشط.

    القيم المسموحة لـ action: 'view', 'refresh', 'cancel', 'refill'

    [NAV-CAT v3.0 / المرحلة 1 — P-15] الحقل ``page`` (صفحة السجل التي فُتحت
    منها البطاقة): [رجوع] في بطاقة الطلب يعود للسجل **بنفس الصفحة** بدل
    تكرار smm_main ([طلب جديد] وحده يذهب لـ smm_main). توافق خلفي كامل
    (R13): كولباكات الرسائل القديمة بلا الحقل تُفك بـ 0 — السجل صفحة 0.

    ⚠️ prefix="smm_ord" (7 أحرف) — أقصر من "smm_order" لضمان
       عدم تجاوز حد 64 حرف للـ callback_data الكاملة.
    """
    action:   str
    order_id: int
    page:    int = 0


class SmmPendingCallback(CallbackData, prefix="smm_apend"):
    """
    [PHASE_14] أفعال أدمن على الطلبات النشطة من لوحة القسم
    (smm_admin_pending): استرجاع/إكمال يدوي + ترقيم الصفحات.

    القيم المسموحة لـ action: 'refund', 'complete', 'page'

    ⚠️ prefix="smm_apend" (9 أحرف) — ضمن حد 64 حرف للـ callback_data
       الكاملة مع order_id/page.
    """
    action:   str
    order_id: int = 0
    page: int = 0


class SmmCatalogCallback(CallbackData, prefix="smm_cat"):
    """
    [HOTFIX-3] تصفّح كتالوج الخدمات المنظَّم (منصات → فئات → خدمات):
    كل حقل فهرس رقمي مضغوط داخل الفهرس المعاد بناؤه من كاش المزوّد.

    القيم المسموحة لـ action:
      'plat' — صفحة قائمة المنصات (page)
      'cat'  — صفحة فئات منصة (plat, page)
      'svc'  — صفحة خدمات فئة (plat, cat, page)
      'view' — بطاقة خدمة (plat, cat, svc)
      'buy'  — بدء شراء خدمة (plat, cat, svc)

    ⚠️ prefix="smm_cat" (8 أحرف) — أطول كولباك ممكن
    "smm_cat:svc:12:3:0:0" ≈ 22 حرفاً — ضمن حد 64 بأمان.

    [NAV-CAT v3.0 / P0-0.5 — P-01/P-02] الحقل ``ppage`` (صفحة الأب): يرمَّز
    في الزر نفسه لتعيّن الرجوع الواعي بالصفحة — فئة تفتح منصات صفحة P،
    وخدمات تفتح فئات صفحة C (R4: الرجوع يعيد لنفس الصفحة لا للصفحة 0).
    توافق خلفي كامل (R13): كولباكات الرسائل القديمة بلا الحقل تُفك بـ 0 —
    سلوك الرجوع للصفحة 0 القائم.

    [NAV-CAT v3.0 / المرحلة 1 — P-23] الحقل ``sort`` (فرز خدمات الفئة):
    'n' افتراضي (فرز طبيعي) / 'a' الأرخص / 'd' الأغلى — رقائق الفرز أعلى
    قائمة الخدمات تعيد فتح الشاشة بالفرز المختار، والفرز يُطبَّق على
    القائمة المجمّعة في الذاكرة. توافق خلفي كامل (R13): كولباكات الرسائل
    القديمة بلا الحقل تُفك بـ 'n' — الفرز الافتراضي القائم. أسوأ حالة
    «smm_cat:view:999999:999999:999999:999999:999999:d» ≤ 64 بايت.
    """
    action: str
    plat:   int = 0
    cat:    int = 0
    svc:    int = 0
    page:   int = 0
    ppage:  int = 0
    sort:   str = "n"


class SmmSearchCallback(CallbackData, prefix="smm_search"):
    """
    [HOTFIX-3] نتائج البحث داخل البوت (بحث نصي مرتَّب) — الفهارس إلى
    قائمة نتائج مخزّنة في بيانات FSM للمستخدم (smm_search_ids).

    القيم المسموحة لـ action: 'page' (صفحة نتائج), 'view' (بطاقة خدمة),
    'buy' (بدء شراء خدمة من النتائج).
    """
    action: str
    idx:    int = 0
    page:   int = 0


class SmmQtyCallback(CallbackData, prefix="smm_qty"):
    """
    [HOTFIX-3] أزرار الكميات الجاهزة في خطوة إدخال الكمية (اختيار بضغطة
    واحدة بدل الكتابة) — الكمية مُتحقَّقة داخل المعالج ضد حدود الخدمة.
    """
    quantity: int


class SmmHistoryCallback(CallbackData, prefix="smm_hist"):
    """
    [HOTFIX-3] ترقيم صفحات سجل طلبات SMM («طلباتي») — 8 طلبات بالصفحة.
    """
    page: int


# ── [NAV-CAT v3.0 / المرحلة 5 — لوحة الإدارة والمزودين] ─────────────────────

class AdminProductSearchCallback(CallbackData, prefix="adm_psrch"):
    """
    [NAV-CAT v3.0 / المرحلة 5 — 5.1/P-27] ترقيم نتائج بحث منتجات الأدمن
    (زر [🔍 بحث] في شاشة المنتجات). الاستعلام نفسه محفوظ في FSM
    (adm_psearch_query/adm_psearch_cat) — الزر يعيد فتح نفس البحث بصفحته.

    القيم المسموحة لـ action: 'page' (صفحة نتائج)

    ⚠️ أسوأ حالة «adm_psrch:page:9999» ≈ 16 بايت — ضمن حد 64.
    """
    action: str
    page: int = 0


class ProviderWlCallback(CallbackData, prefix="adm_wl"):
    """
    [NAV-CAT v3.0 / المرحلة 5 — 5.4/P-30] محرر اللائحة البيضاء في لوحة
    المزود: عرض الألعاب المُزامَنة + تفعيل/إخفاء + تعديل الاسم العربي
    (كتابة KV عبر settings_service — المفاتيح الحاكمة من التنفيذ:
    {pid}_allowed_codes و{pid}_blocked_prefixes و{pid}_game_names_ar).

    القيم المسموحة لـ action:
      'view'  — صفحة قائمة الألعاب (page)
      'page'  — ترقيم القائمة
      'toggle'— تفعيل/إخفاء لعبة (idx داخل قائمة صفحة العرض)
      'name'  — بدء تعديل الاسم العربي (FSM قصير)

    ⚠️ أسوأ حالة «adm_wl:toggle:xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx:999:999»
       = 6+6+1+32+1+3+1+3 = 53 بايت — ضمن حد 64 (بادئة قصيرة عمداً بدل
       adm_prov الطويلة).
    """
    action: str
    provider_id: str = "aluu"
    idx: int = 0    # مؤشر اللعبة داخل قائمة الصفحة
    page: int = 0   # صفحة القائمة


# ── [PLAN_TSA v2.0 / PHASE_15→18 — بوابة الدفع التلقائي TSA] ─────────────────

class TsaAdminCallback(CallbackData, prefix="tsaadm"):
    """[PHASE_15 / 15-ج-8] أفعال لوحة «💳 الدفع التلقائي» الإدارية.

    القيم المسموحة لـ action: main | toggle_sham | toggle_syriatel |
    toggle_crypto | toggle_shadow | resume | keys | keys_local | keys_crypto |
    balances | refresh_bal | health | pending | review | retry | wd
    (+ value اختياري — صفحات الطوابير).

    الصلاحية: manage_store عبر الميدلوير؛ الأفعال المالية الحساسة تعاد
    فحصها داخل المعالج (نمط FINAL-FIX MOD-005): keys/keys_local/keys_crypto
    → SUPER_ADMIN.

    ⚠️ أسوأ حالة «tsaadm:toggle_syriatel» ≈ 21 بايت — ضمن حد 64.
    """
    action: str
    value: Optional[str] = None  # صفحة/معرف (retry:{id} عبر value)


class TsaNetCallback(CallbackData, prefix="tsa_net"):
    """[PHASE_16 / 16-4] اختيار شبكة الكريبتو (BEP20/ERC20/SOL — لا TRC20)."""
    network: str


class CryptoDepositCallback(CallbackData, prefix="depcry"):
    """[PHASE_16 / 16-7] أفعال رحلة الإيداع الكريبتو للمستخدم.

    القيم المسموحة لـ action: 'cancel' (إلغاء الطلب قبل أي دفعة مرصودة) ·
    'retry' (إعادة إنشاء العنوان بعد فشل الإنشاء — F-17).
    """
    action: str
    deposit_id: int


class WalletHistoryCallback(CallbackData, prefix="whis"):
    """[PHASE_17 / 17-1] «🧾 معاملاتي» — ترقيم الصفحات + الفلاتر.

    filter: all | deposits | purchases | refunds (اشتراك بحسب نوع السجل).
    """
    page: int = 0
    flt: str = "all"


class WdCallback(CallbackData, prefix="wd"):
    """[PHASE_18 / 18-و] رحلة سحب المستخدم.

    القيم المسموحة لـ action: 'withdraw' (مدخل السحب) · 'dest_sham' ·
    'dest_syriatel' · 'confirm'.
    """
    action: str


class WdAdminCallback(CallbackData, prefix="wdadm"):
    """[PHASE_18 / 18-ز] طابور سحب الأدمن.

    القيم المسموحة لـ action: approve | do_approve | reject_ask | do_reject |
    check | page.

    ⚠️ أسوأ حالة «wdadm:do_approve:9999999999» ≈ 24 بايت — ضمن حد 64.
    """
    action: str
    value: Optional[int] = None  # معرف طلب السحب / رقم الصفحة



# Note: legacy CallbackData factories for retired services were removed in
# v2.0 (October 2026). The literal string prefixes that those factories
# declared are still matched by handlers/legacy_buttons.py via
# F.data.startswith(...) to serve a "service retired" message to users
# who still have OLD in-message buttons from before the services were
# removed. See handlers/legacy_buttons.py for the full prefix list.
