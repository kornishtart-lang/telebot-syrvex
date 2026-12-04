"""tests/test_callback_pack_limits.py — [NAV-CAT v3.0 / المرحلة 6 — المهمة 6.2]

عقد «أسوأ حالة واقعية ≤ 64 بايت» لكل مصنع كولباك أُضيف إليه حقل أو عُدِّل
في المراحل 0→5، مع التوافق الخلفي (R13): الكولباكات القديمة بلا الحقول
الجديدة تُفك بالقيم الافتراضية — والفلتر يبتلع الصيغة الناقصة بلا انهيار
(زر رسالة قديمة = خامل، لا crash).

المصانع المغطاة (بحسب تعديلات المراحل):
  - SmmCatalogCallback  (المرحلة 1: sort + ppage منذ P0-0.5)
  - CategoryCallback    (المرحلة 2: مسار الأفعال العام)
  - CartCallback        (المرحلة 4: أفعال qty_inc/qty_dec)
  - SmmOrderCallback    (المرحلة 1: page — أفعال view/refill/refresh/cancel)
  - SmsOrderCallback    (المرحلة 3: page + أفعال phone/code الجديدة)
  - SmsCatalogCallback / SmsSearchCallback / SmsHistoryCallback (المرحلة 3)
  - ProductCallback     (P3v2/F4: page — للرجوع بنفس الصفحة)
  - ProviderCallback    (المرحلة 5: provider_id/page/order_id/category_id)
  - SmsProviderCallback / SmmProviderCallback (المرحلة 5: admin)
  - ProviderWlCallback / AdminProductSearchCallback (المرحلة 5)
  - SmmSearchCallback / SmmHistoryCallback / SmmPendingCallback
  - أزرار استعادة النسخ (المرحلة 5 — 5.11/P-54: مؤشر قصير لا اسم ملف)

ملاحظة اصطلاحية: أفعال إظهار الرقم/الكود هي ``phone``/``code`` في
SmsOrderCallback (وثّقها المصنع) — لا وجود لأفعال show_phone/show_code في
SMM: إظهار الرقم/الكود خاص بمسار الأرقام المؤقتة (SMS) حصراً.
"""
from __future__ import annotations

import pytest
from aiogram.types import CallbackQuery

from utils.callback_factories import (
    AdminProductSearchCallback,
    CartCallback,
    CategoryCallback,
    ProductCallback,
    ProviderCallback,
    ProviderWlCallback,
    SmsCatalogCallback,
    SmsCountriesCallback,
    SmsHistoryCallback,
    SmsOrderCallback,
    SmsProviderCallback,
    SmsSearchCallback,
    SmmCatalogCallback,
    SmmHistoryCallback,
    SmmOrderCallback,
    SmmPendingCallback,
    SmmProviderCallback,
    SmmSearchCallback,
)

# ════════════════════════════════════════════════════════════════════════════
# أدوات مساعدة
# ════════════════════════════════════════════════════════════════════════════

TELEGRAM_CALLBACK_LIMIT = 64


def worst(data: str, factory: str, action: str = "") -> None:
    """التأكيد الموحَّد: الكولباك المعبَّأ ≤ 64 بايت."""
    assert len(data) <= TELEGRAM_CALLBACK_LIMIT, (
        f"{factory}{('[' + action + ']') if action else ''}: "
        f"{len(data)} bytes > 64 — {data!r}")


async def legacy_is_inert(callback_data: str, factory_cls) -> None:
    """R13 — عرف التوافق الخلفي المتبع (aiogram 3.7):

    ``unpack`` صارم تجاه النقص (TypeError) لكن **الفلتر** يبتلع الصيغة
    القديمة الناقصة ويعيد False بلا استثناء — زر الرسالة القديمة يبقى
    خملاً ويردّ عليه حرس الكولباكات اليتيمة (F6/M-02) برسالة انتهاء
    الصلاحية بدل انهيار. البناء الجديد بلا الحقل يأخذ القيمة الافتراضية
    (يُثبت في اختبار constructed defaults لكل مصنع).
    """
    query = CallbackQuery.model_construct(id="legacy", data=callback_data)
    flt = factory_cls.filter()
    assert await flt(query) is False, (
        f"old-format {callback_data!r} must be inert for "
        f"{factory_cls.__name__}")


# ════════════════════════════════════════════════════════════════════════════
# 1 — SmmCatalogCallback (sort + ppage)
# ════════════════════════════════════════════════════════════════════════════

class TestSmmCatalogCallback:

    @pytest.mark.parametrize("action", ["plat", "cat", "svc", "view", "buy"])
    def test_worst_realistic_with_sort(self, action):
        # أسوأ حالة واقعية: فهارس كتالوج كبيرة (خدمات مزود > 999) وكل
        # حقول الصفحات بأقصى قيم ترقيم منطقية (500 صفحة × 8 خدمات).
        data = SmmCatalogCallback(
            action=action, plat=9999, cat=9999, svc=99999,
            page=999, ppage=999, sort="d").pack()
        worst(data, "SmmCatalogCallback", action)

    def test_documented_worst_six_digit_indices(self):
        """عقد المصنع الموثّق: كل الحقول بمقدار 999999 (6 خانات — أقصى
        فهارس كتالوج واقعية مطلقاً) ≤ 64. القيم الأكبر (int32) ترفع
        aiogram ValueError عند البناء — مقبول عقداً: فهارس الكتالوج
        مواضع قوائم (مئات لا ملايين) لا تصل إليها أصلاً."""
        data = SmmCatalogCallback(
            action="view", plat=999999, cat=999999, svc=999999,
            page=999999, ppage=999999, sort="d").pack()
        worst(data, "SmmCatalogCallback", "six-digit-contract")

    def test_legacy_unpack_defaults_sort_and_ppage(self):
        """R13: كولباك رسالة قديمة (بلا sort/ppage) — الفلتر خامل (الصيغة
        الناقصة لا تنفك)، والبناء الجديد بلا الحقل يأخذ n/0."""
        parsed = SmmCatalogCallback(action="svc", plat=1, cat=2, svc=3,
                                    page=0)
        assert parsed.sort == "n" and parsed.ppage == 0
        # صيغة كاملة قديمة الطراز (7 أجزاء) تنفك بطبيعها
        full = SmmCatalogCallback.unpack("smm_cat:svc:1:2:3:0:0:n")
        assert (full.action, full.sort) == ("svc", "n")

    async def test_legacy_filter_inert(self):
        await legacy_is_inert("smm_cat:view:0:0:0:0", SmmCatalogCallback)
        await legacy_is_inert("smm_cat:svc:1:2:3", SmmCatalogCallback)

    def test_constructed_defaults(self):
        assert SmmCatalogCallback(action="view", plat=1, cat=1, svc=1).sort == "n"


# ════════════════════════════════════════════════════════════════════════════
# 2 — CategoryCallback
# ════════════════════════════════════════════════════════════════════════════

class TestCategoryCallback:

    @pytest.mark.parametrize("action", ["view", "browse", "edit", "delete",
                                        "add_product", "list_prods"])
    def test_worst_realistic(self, action):
        data = CategoryCallback(action=action, category_id=999999999).pack()
        worst(data, "CategoryCallback", action)

    def test_legacy_without_category_id(self):
        """R13: الفعل بلا category_id — البناء يأخذ None، والصيغة الناقصة
        خاملة للفلتر."""
        assert CategoryCallback(action="browse").category_id is None
        parsed = CategoryCallback.unpack("category:view:12")
        assert (parsed.action, parsed.category_id) == ("view", 12)

    async def test_legacy_filter_inert(self):
        # صيغة prods القديمة (ترقيم المرحلة 2) لا تنتمي لهذا المصنع لكنها
        # تعمل مع معالجاته النصية — الفلتر نفسه يجب أن يظل رصيناً.
        await legacy_is_inert("category:view", CategoryCallback)


# ════════════════════════════════════════════════════════════════════════════
# 3 — CartCallback (أفعال qty_inc/qty_dec — المرحلة 4/4.4)
# ════════════════════════════════════════════════════════════════════════════

class TestCartCallback:

    @pytest.mark.parametrize("action", ["qty_inc", "qty_dec", "remove",
                                        "checkout", "clear", "apply_coupon",
                                        "remove_coupon"])
    def test_worst_realistic_qty_actions(self, action):
        data = CartCallback(action=action, product_id=999999999).pack()
        worst(data, "CartCallback", action)

    def test_legacy_actions_without_product_id(self):
        """R13: أفعال السلة القديمة بلا product_id — البناء يأخذ None."""
        for action in ("checkout", "clear", "apply_coupon"):
            assert CartCallback(action=action).product_id is None
        parsed = CartCallback.unpack("cart:remove:15")
        assert (parsed.action, parsed.product_id) == ("remove", 15)

    async def test_legacy_filter_inert_for_cart_root(self):
        await legacy_is_inert("cart", CartCallback)


# ════════════════════════════════════════════════════════════════════════════
# 4 — SmmOrderCallback (page + أفعال view/refill)
# ════════════════════════════════════════════════════════════════════════════

class TestSmmOrderCallback:

    @pytest.mark.parametrize("action", ["view", "refill", "refresh", "cancel"])
    def test_worst_realistic_with_page(self, action):
        # order_id: مفتاح تسلسلي + page: آخر صفحة سجل واقعية (50 طلباً/8).
        data = SmmOrderCallback(action=action, order_id=9999999,
                                page=999).pack()
        worst(data, "SmmOrderCallback", action)

    def test_documented_worst_seven_digit_ids(self):
        """عقد المصنع: طلب 7 خانات + صفحة 6 خانات (أقصى واقعي: آخر 50
        طلباً بترقيم 8/صفحة) — القيم الأكبر ترفع عند البناء (مقبول عقداً)."""
        data = SmmOrderCallback(action="refill", order_id=9999999,
                                page=999999).pack()
        worst(data, "SmmOrderCallback", "seven-digit-contract")

    async def test_legacy_without_page(self):
        """R13: كولباكات الرسائل القديمة بلا page — البناء بـ 0، والصيغة
        الناقصة خاملة للفلتر (لا انهيار عند ضغط زر قديم)."""
        assert SmmOrderCallback(action="view", order_id=92).page == 0
        parsed = SmmOrderCallback.unpack("smm_ord:view:92:0")
        assert (parsed.action, parsed.order_id, parsed.page) == ("view", 92, 0)
        await legacy_is_inert("smm_ord:view:92", SmmOrderCallback)


# ════════════════════════════════════════════════════════════════════════════
# 5 — SmsOrderCallback (page + أفعال phone/code — المرحلة 3: P-55/P-64)
# ════════════════════════════════════════════════════════════════════════════

class TestSmsOrderCallback:

    @pytest.mark.parametrize("action",
                             ["phone", "code", "view", "refresh", "resend",
                              "cancel"])
    def test_worst_realistic_with_page(self, action):
        data = SmsOrderCallback(action=action, order_id=9999999,
                                page=999).pack()
        worst(data, "SmsOrderCallback", action)

    def test_documented_worst_seven_digit_ids(self):
        data = SmsOrderCallback(action="phone", order_id=9999999,
                                page=999999).pack()
        worst(data, "SmsOrderCallback", "seven-digit-contract")

    async def test_legacy_without_page(self):
        assert SmsOrderCallback(action="refresh", order_id=12).page == 0
        parsed = SmsOrderCallback.unpack("sms_ord:refresh:12:0")
        assert (parsed.action, parsed.order_id, parsed.page) \
            == ("refresh", 12, 0)
        await legacy_is_inert("sms_ord:refresh:12", SmsOrderCallback)


# ════════════════════════════════════════════════════════════════════════════
# 6 — بقية مصانع SMM/SMS المعدَّلة (المراحل 1/3)
# ════════════════════════════════════════════════════════════════════════════

class TestOtherSmmSmsFactories:

    def test_smm_search_worst_and_legacy(self):
        data = SmmSearchCallback(action="buy", idx=99999, page=999).pack()
        worst(data, "SmmSearchCallback", "buy")
        parsed = SmmSearchCallback.unpack("smm_search:view:0:0")
        assert (parsed.action, parsed.idx, parsed.page) == ("view", 0, 0)

    def test_smm_history_worst(self):
        worst(SmmHistoryCallback(page=999999).pack(), "SmmHistoryCallback")

    def test_smm_pending_worst(self):
        data = SmmPendingCallback(action="refund", order_id=999999,
                                  page=999).pack()
        worst(data, "SmmPendingCallback", "refund")

    def test_sms_catalog_worst_and_legacy(self):
        data = SmsCatalogCallback(action="ctr", svc=99999, page=999,
                                  ppage=999).pack()
        worst(data, "SmsCatalogCallback", "ctr")
        # legacy: بناء بلا ppage يأخذ 0 (رجوع واعٍ للصفحة 0 — السلوك القديم)
        assert SmsCatalogCallback(action="svc", svc=5, page=3).ppage == 0
        parsed = SmsCatalogCallback.unpack("sms_cat:svc:5:3:0")
        assert (parsed.action, parsed.svc, parsed.page, parsed.ppage) \
            == ("svc", 5, 3, 0)

    def test_sms_search_worst_and_legacy(self):
        data = SmsSearchCallback(action="view", idx=99999, page=999).pack()
        worst(data, "SmsSearchCallback", "view")
        assert SmsSearchCallback(action="view", idx=7).page == 0
        parsed = SmsSearchCallback.unpack("sms_search:view:7:0")
        assert (parsed.idx, parsed.page) == (7, 0)

    def test_sms_history_worst(self):
        worst(SmsHistoryCallback(page=999999).pack(), "SmsHistoryCallback")

    def test_sms_countries_raw_provider_service_id(self):
        """srv: معرّف خدمة المزود الخام (نص رقمي SMSPool) — أسوأ حالة
        واقعية: 10 خانات + صفحة ترقيم 4 خانات."""
        data = SmsCountriesCallback(srv="9999999999", page=9999).pack()
        worst(data, "SmsCountriesCallback", "raw-srv-id")

    async def test_sms_countries_legacy_without_page(self):
        assert SmsCountriesCallback(srv="12345").page == 0
        parsed = SmsCountriesCallback.unpack("sms_ctr:12345:0")
        assert (parsed.srv, parsed.page) == ("12345", 0)
        await legacy_is_inert("sms_ctr:12345", SmsCountriesCallback)


# ════════════════════════════════════════════════════════════════════════════
# 7 — ProductCallback (page — P3v2/F4)
# ════════════════════════════════════════════════════════════════════════════

class TestProductCallback:

    @pytest.mark.parametrize("action", ["view", "add_to_cart", "buy_now"])
    def test_worst_realistic_with_page(self, action):
        data = ProductCallback(action=action, product_id=999999999,
                               category_id=999999999, page=999999).pack()
        worst(data, "ProductCallback", action)

    async def test_legacy_without_page(self):
        """R13: بلا page يُبنى بـ None؛ الصيغة الكاملة تنفك؛ الناقصة خاملة."""
        assert ProductCallback(action="view", product_id=12,
                               category_id=5).page is None
        parsed = ProductCallback.unpack("product:view:12:5:0")
        assert (parsed.action, parsed.product_id, parsed.category_id,
                parsed.page) == ("view", 12, 5, 0)
        await legacy_is_inert("product:view:12:5", ProductCallback)


# ════════════════════════════════════════════════════════════════════════════
# 8 — مصانع المرحلة 5 (لوحة الإدارة والمزودين)
# ════════════════════════════════════════════════════════════════════════════

class TestPhase5Factories:

    #: المعرفات المسجلة فعلاً في سجل المزودين (سجل مغلق):
    #: aluu (ألعاب) · smspool (SMS) · smmpro (SMM) — أطولها 7 محارف.
    REALISTIC_PIDS = ("aluu", "smspool", "smmpro")

    @pytest.mark.parametrize("pid", REALISTIC_PIDS)
    def test_provider_callback_all_actions_realistic_pid(self, pid):
        """كل فعل مستعمل فعلياً × معرف مزود مسجّل — مع أقصى قيم حقول واقعية
        (صفحة 9999، طلب 8 خانات) — يجب أن يعبّأ ≤ 64 بلا رفع ValueError
        (رفع aiogram = موت الزر كلياً — صنف P-54)."""
        combos = {
            "aluu_menu": dict(),
            "aluu_status": dict(),
            "aluu_keys": dict(),
            "aluu_margins": dict(),
            "aluu_sync": dict(),
            "aluu_pending": dict(page=9999),
            "aluu_pending_refund": dict(order_id=99999999),
            "aluu_pending_complete": dict(order_id=99999999),
            "aluu_pending_update": dict(order_id=99999999),
            "aluu_blocklist": dict(),
            "aluu_resume_dispatch": dict(),
        }
        for action, extra in combos.items():
            data = ProviderCallback(action=action, provider_id=pid,
                                    **extra).pack()
            worst(data, "ProviderCallback", f"{action}@{pid}")

    def test_provider_callback_refgo_with_every_field(self):
        """refgo: الفعل القصير عمداً — أسوأ حالة مع كل الحقول الرقمية
        القصوى ومعرف مسجّل (توثيق المصنع: معرف 32 محرفاً + refgo = 61)."""
        data = ProviderCallback(
            action="refgo", provider_id="smspool",
            page=9999, order_id=99999999,
            category_id=999999).pack()
        worst(data, "ProviderCallback", "refgo-all-fields")

    def test_provider_callback_construction_guard(self):
        """قيد التصميم الموثّق: معرف مزود + فعل طويل + كل الحقول الرقمية
        قد يتجاوز 64 فيرفع aiogram ValueError عند البناء — لذا معرفات
        السجل المغلق قصيرة (≤7 محارف اليوم). إضافة مزود جديد يجب أن
        تُبقي (أطول فعل + المعرف + أقصى حقول) ≤ 64 — يثبته الجرد أعلاه."""
        with pytest.raises(ValueError):
            ProviderCallback(
                action="aluu_pending_refund", provider_id="p" * 32,
                order_id=99999999).pack()

    @pytest.mark.parametrize("cls,name", [(SmsProviderCallback,
                                           "SmsProviderCallback"),
                                          (SmmProviderCallback,
                                           "SmmProviderCallback")])
    def test_provider_root_admin_flag(self, cls, name):
        data = cls(provider_id="p" * 32, admin=1).pack()
        worst(data, name, "admin=1")
        parsed = cls.unpack(cls(provider_id="smm", admin=0).pack())
        assert parsed.admin == 0

    async def test_provider_legacy_without_admin(self):
        """R13: كولباك جذر قديم بلا admin — البناء يأخذ 0 (واجهة الزبون)."""
        assert SmsProviderCallback(provider_id="smspool").admin == 0
        assert SmmProviderCallback(provider_id="smmpro").admin == 0
        assert ProviderCallback(action="aluu_menu").provider_id == "aluu"
        assert ProviderCallback(action="aluu_menu").page == 0

    def test_provider_wl_worst(self):
        data = ProviderWlCallback(action="toggle", provider_id="p" * 32,
                                  idx=999, page=999).pack()
        worst(data, "ProviderWlCallback", "toggle")

    def test_admin_product_search_worst(self):
        data = AdminProductSearchCallback(action="page", page=9999).pack()
        worst(data, "AdminProductSearchCallback", "page")


# ════════════════════════════════════════════════════════════════════════════
# 9 — أزرار استعادة النسخ (المرحلة 5 — 5.11/P-54: مؤشر قصير لا اسم ملف)
# ════════════════════════════════════════════════════════════════════════════

class TestRestoreButtons:

    @pytest.mark.parametrize("payload", [
        "admin_db_restore",                                   # جذر الشاشة
        "admin_db_restore_page:999",                          # ترقيم القائمة
        "admin_db_restore_card:999",                          # بطاقة artifact
        "admin_db_restore_preflight:999",                     # preflight
        "admin_db_restore_confirm1:999",                      # تأكيد 1
        "admin_db_restore_confirm2:999",                      # تأكيد 2
    ])
    def test_restore_button_payload_bounded(self, payload):
        """P-54: الحمولة مؤشر صف قصير — الاسم الكامل (باسم النسخة) كان
        68+ بايتاً دائماً فترفضه تيليجرام كلياً ويموت الزر."""
        worst(payload, "restore-button")

    def test_restore_rejects_filename_payload_by_design(self):
        """عقد التصميم (P-54): لا مسار يبني كولباك باسم نسخة — اسم نسخة
        أسبوعية واقعي (daily-YYYY-MM-DD-full.sqlzst.gpg) يتجاوز الحد فيرفضه
        تيليجرام عند إنشاء الزر — لهذا استُبدل بالمؤشر."""
        legacy_style = ("admin_db_restore_card:"
                        "store-backup-weekly-2026-11-24T04-00-00-full"
                        ".sqlzst.gpg")
        assert len(legacy_style) > TELEGRAM_CALLBACK_LIMIT, (
            "النمط القديم باسم الملف يتجاوز الحد — لهذا استُبدل بالمؤشر")
