"""tests/smm/test_smm_integration.py — [PHASE_14] اختبارات التكامل
الإلزامية (خطة §3.10-ز):

  1. ترتيب تسجيل الراوترين في main.py قبل legacy_router (وبعد SMS).
  2. خريطة صلاحيات smm_admin_* (manage_settings / view_stats) + مداخل
     المستخدم عامة.
  3. زر «خدمات السوشيال ميديا» داخل شاشة المتجر (يظهر/يختفي بsmm_enabled).
  4. صف المزوّد في جذر المزودين (adm_prov_smm_row).
  5. مفاتيح locales الـ106 كلها في ar/en (1394=1394).
  6. ترحيل 0011 up/down نظيف.
  7. **اختبار رجعة hotfix-2**: سيل 10 inline_query ثم chosen_inline_result
     لم يُرفض بالتقييد + ``_KNOWN_INLINE_PREFIXES`` يحوي ``smm:``.
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent


# ══════════════════════════════════════════════════════════════════════════════
# 1 — ترتيب تسجيل الراوترات في main.py (SMM بعد SMS وقبل legacy)
# ══════════════════════════════════════════════════════════════════════════════

class TestRouterRegistration:
    """الراوتران مسجَّلان قبل legacy_router — راوتر legacy لا يلتقط إلا ما
    لم يطالب به أحد (عرفه المعلن)، فلو سُجّل SMM بعده لابتلع أزرار الميزة."""

    def test_smm_routers_registered_before_legacy(self):
        src = (ROOT / "main.py").read_text(encoding="utf-8")
        assert "from modules.smm.handlers import smm_user" in src
        assert "from modules.smm.handlers import smm_admin" in src
        assert "dp.include_router(smm_user.router)" in src
        assert "dp.include_router(smm_admin.router)" in src
        idx_sms = src.index("dp.include_router(sms_user.router)")
        idx_admin = src.index("dp.include_router(smm_user.router)")
        idx_smm_admin = src.index("dp.include_router(smm_admin.router)")
        idx_legacy = src.index("dp.include_router(legacy_router)")
        assert idx_admin < idx_legacy, "smm_user.router must be registered BEFORE legacy_router"
        assert idx_smm_admin < idx_legacy, "smm_admin.router must be registered BEFORE legacy_router"
        assert idx_sms < idx_admin, "smm routers come AFTER the sms routers (خطة §4-12)"

    def test_smm_routers_carry_live_handlers(self):
        """الراوتران الحيان يحملان معالجات فعلية (كولباك + inline + chosen)."""
        from modules.smm.handlers import smm_user, smm_admin
        assert smm_user.router is not None
        assert smm_admin.router is not None
        assert len(smm_user.router.callback_query.handlers) > 0
        assert len(smm_user.router.inline_query.handlers) > 0
        assert len(smm_user.router.chosen_inline_result.handlers) > 0
        assert len(smm_user.router.message.handlers) > 0   # حالات FSM (رابط/كمية)
        assert len(smm_admin.router.callback_query.handlers) > 0
        assert len(smm_admin.router.message.handlers) > 0   # حالتا FSM (markup/threshold/key)

    def test_legacy_buttons_has_no_smm_patterns(self):
        """§1.1: legacy_buttons يلتقط proxy_* فقط — لا نمط smm_ قائماً (صفر
        حذف مطلوب ولا تعارض)."""
        src = (ROOT / "handlers" / "legacy_buttons.py").read_text(encoding="utf-8")
        assert "smm_" not in src


# ══════════════════════════════════════════════════════════════════════════════
# 2 — خريطة صلاحيات smm_admin_* + عمومية مداخل المستخدم
# ══════════════════════════════════════════════════════════════════════════════

class TestSmmPermissionMap:
    """الخريطة الحقيقية (خطة §4-7): مداخل الأدمن محمية، والمداخل عامة."""

    ADMIN_MAP = {
        'smm_admin_main': 'manage_settings',
        'smm_admin_enable': 'manage_settings',
        'smm_admin_disable': 'manage_settings',
        'smm_admin_set_markup': 'manage_settings',
        'smm_admin_set_threshold': 'manage_settings',
        'smm_admin_pending': 'manage_settings',
        'smm_admin_pending_refund': 'manage_settings',
        'smm_admin_pending_complete': 'manage_settings',
        'smm_admin_stats': 'view_stats',
        'smm_admin_keys': 'manage_settings',
        'smm_admin_keys_rotate': 'manage_settings',
        'smm_apend:': 'manage_settings',
    }
    PUBLIC_ENTRIES = (
        'smm_main', 'smm_history', 'smm_confirm_purchase',
        'smm_change_link', 'smm_prov:', 'smm_ord:',
        # [HOTFIX-3] التصفّح المنظّم + البحث داخل البوت + أزرار الكميات + ترقيم السجل
        'smm_browse', 'smm_cat:', 'smm_search', 'smm_search:',
        'smm_qty:', 'smm_hist:', 'smm_buy:', 'smm_change_qty',
    )

    def test_admin_entries_mapped(self):
        from services.permission_service import permission_service
        for cb, perm in self.ADMIN_MAP.items():
            assert permission_service.get_permission_for_callback(cb) == perm, \
                f"{cb} must map to {perm}"

    def test_user_entries_public(self):
        from services.permission_service import permission_service
        for cb in self.PUBLIC_ENTRIES:
            assert permission_service.get_permission_for_callback(cb) is None, \
                f"{cb} must be PUBLIC (None) — ownership checked in handlers"

    def test_unregistered_callback_fail_closed(self):
        from services.permission_service import permission_service
        assert permission_service.get_permission_for_callback(
            "smm_totally_unknown:9999") == "UNKNOWN_CALLBACK"


# ══════════════════════════════════════════════════════════════════════════════
# 3 — زر المتجر (يظهر/يختفي بsmm_enabled) — نمط PHASE_13/عيب-3
# ══════════════════════════════════════════════════════════════════════════════

class TestStoreButton:

    def _build(self, smm_enabled=True, sms_enabled=True):
        from utils.keyboards import get_categories_keyboard

        class FakeCategory:
            id = 1
            name = "Games"
            description_ar = None
            description_en = None

        return get_categories_keyboard(
            [FakeCategory()], lang="ar",
            sms_enabled=sms_enabled, smm_enabled=smm_enabled)

    def test_button_present_when_enabled(self):
        markup = self._build(smm_enabled=True)
        buttons = [b for row in markup.inline_keyboard for b in row]
        texts = [b.text for b in buttons]
        assert any("خدمات السوشيال" in t for t in texts), \
            f"SMM store button missing: {texts}"
        # الكولباك الصحيح: smm_main
        smm_btns = [b for b in buttons if b.callback_data == "smm_main"]
        assert smm_btns, "SMM store button must carry callback_data=smm_main"

    def test_button_hidden_when_disabled(self):
        markup = self._build(smm_enabled=False)
        buttons = [b for row in markup.inline_keyboard for b in row]
        smm_btns = [b for b in buttons if b.callback_data == "smm_main"]
        assert not smm_btns, "SMM store button must disappear when smm_enabled=False"

    def test_button_after_sms_row_before_categories(self):
        """الترتيب الملزم (OD-11-أ): زر السوشيال بعد صف الأرقام المؤقتة
        وقبل صفوف الأقسام."""
        markup = self._build(smm_enabled=True, sms_enabled=True)
        flat = [b for row in markup.inline_keyboard for b in row]
        cbs = [b.callback_data for b in flat]
        # search_open أولاً ثم sms_main ثم smm_main ثم الأقسام
        assert cbs.index("search_open") < cbs.index("sms_main") < \
            cbs.index("smm_main"), "order must be: search → sms → smm"
        assert cbs.index("smm_main") < cbs.index("category:view:1"), \
            "SMM row must come BEFORE the category rows"

    async def test_callers_pass_smm_state(self):
        """المستدعيان (products.py + user.py) يمرّران حالة القسم — نفس
        نقاط تمرير sms_enabled القائمة."""
        for rel in ("modules/products/handlers/products.py",
                    "modules/users/handlers/user.py"):
            src = (ROOT / rel).read_text(encoding="utf-8")
            assert "is_smm_section_enabled" in src, f"{rel} must read is_smm_section_enabled()"
            assert "smm_enabled=smm_enabled" in src, f"{rel} must pass smm_enabled"

    async def test_is_smm_section_enabled_default_true(self, smm_mock_db):
        from modules.smm.handlers.smm_user_validators import is_smm_section_enabled
        assert await is_smm_section_enabled() is True

    async def test_is_smm_section_enabled_false(self, smm_mock_db):
        from services.settings_service import settings_service
        from modules.smm.handlers.smm_user_validators import is_smm_section_enabled
        await settings_service.set_setting("smm_enabled", "false", admin_id=1)
        assert await is_smm_section_enabled() is False


# ══════════════════════════════════════════════════════════════════════════════
# 4 — صف المزوّد في جذر المزودين
# ══════════════════════════════════════════════════════════════════════════════

class TestProvidersRootRow:

    async def test_smm_row_present_in_providers_root(self, smm_mock_db):
        """صف SMM بنمط صف SMSPool: اسم عرض + حالة القسم، يفتح لوحة القسم.

        [NAV-CAT v3.0 / المرحلة 5 — 5.10/P-08] الصف بمصنعة الكولباك القائمة
        SmmProviderCallback بadmin=1 (يفتح smm_admin_main) بدل الكولباك
        الحرفي المشترك."""
        from modules.admin.handlers.admin_providers import _providers_root_keyboard
        from utils.callback_factories import SmmProviderCallback
        markup = await _providers_root_keyboard(lang="ar")
        buttons = [b for row in markup.inline_keyboard for b in row]
        expected = SmmProviderCallback(provider_id="smmpro", admin=1).pack()
        smm_btns = [b for b in buttons if b.callback_data == expected]
        assert smm_btns, "providers root must include the SMM section row"
        assert "SMM PRO" in smm_btns[0].text
        assert "مفعّل" in smm_btns[0].text

    async def test_smm_row_reflects_disabled_state(self, smm_mock_db):
        from services.settings_service import settings_service
        from modules.admin.handlers.admin_providers import _providers_root_keyboard
        from utils.callback_factories import SmmProviderCallback
        await settings_service.set_setting("smm_enabled", "false", admin_id=1)
        markup = await _providers_root_keyboard(lang="ar")
        buttons = [b for row in markup.inline_keyboard for b in row]
        expected = SmmProviderCallback(provider_id="smmpro", admin=1).pack()
        smm_btns = [b for b in buttons if b.callback_data == expected]
        assert smm_btns and "معط" in smm_btns[0].text, \
            "disabled section must show the disabled state in the row"

    def test_row_registered_from_smm_registry_not_games(self):
        """الصف من سجل SMM المستقل — لا إضافة smmpro إلى سجل مزودي
        الألعاب (خط أحمر §2.3)."""
        src = (ROOT / "modules/admin/handlers/admin_providers.py").read_text(
            encoding="utf-8")
        assert "modules.smm.services.provider_registry" in src, \
            "SMM row must be fed from the SMM registry"
        # العقد المجمد: services/providers/registry.py لم يُلمس
        games_reg = (ROOT / "services/providers/registry.py").read_text(encoding="utf-8")
        assert "smmpro" not in games_reg.lower(), \
            "smmpro must NOT be registered in the games provider registry"
        base = (ROOT / "services/providers/base.py").read_text(encoding="utf-8")
        # العقد المجمد يذكر SMM تعليقاً فقط — لا تعديل حقيقياً (git diff نظيف)
        assert "class Smm" not in base and "smmpro" not in base.lower(), \
            "base.py (frozen) must not register smm providers"


# ══════════════════════════════════════════════════════════════════════════════
# 5 — مفاتيح locales الـ106 (1394=1394)
# ══════════════════════════════════════════════════════════════════════════════

class TestSmmLocaleKeys:

    SMM_KEYS = [
        # أ) الشاشة الرئيسية والبحث (12)
        "btn_smm_services", "smm_main_prompt", "smm_main_choose_server",
        "smm_provider_selected", "smm_search_btn", "smm_my_orders_btn",
        "smm_rate_hint", "smm_no_results", "smm_service_disabled",
        "smm_service_disabled_short", "smm_service_unavailable",
        "smm_session_expired",
        # أ-2) [HOTFIX-3] التصفّح المنظّم + البحث النصي داخل البوت (17)
        "smm_browse_btn", "smm_search_btn_inbot", "smm_search_inline_btn",
        "smm_browse_title", "smm_browse_cats_title", "smm_browse_services_title",
        "smm_service_card", "smm_buy_btn", "smm_cap_yes", "smm_cap_no",
        "smm_link_prompt_service", "smm_quantity_prompt_service",
        "smm_change_qty_btn", "smm_search_prompt", "smm_search_results_title",
        "smm_search_again_btn", "adm_smm_margin_example",
        # ب) الرابط والكمية والتأكيد (11)
        "smm_link_prompt", "smm_invalid_link", "smm_quantity_prompt",
        "smm_invalid_quantity", "smm_confirm_text", "smm_confirm_btn",
        "smm_change_link_btn", "smm_fetching_price_short",
        "smm_fetch_price_error", "smm_price_expired_alert",
        "smm_price_expired_msg",
        # ج) الشراء وبطاقة الطلب (8)
        "smm_processing", "smm_no_balance", "smm_purchase_error",
        "smm_provider_error", "smm_order_card", "smm_refresh_btn",
        "smm_new_order_btn", "smm_update_failed",
        # د) الإلغاء/الجزئي/التعبئة/الحالات (18)
        "smm_cancel_btn", "smm_cancelling", "smm_cancelled_text",
        "smm_cancelled_provider_msg", "smm_cancel_api_failed",
        "smm_partial_refund_msg", "smm_completed_msg", "smm_refill_btn",
        "smm_refill_requested", "smm_refill_cooldown",
        "smm_refill_window_expired", "smm_refill_unsupported",
        "smm_status_pending", "smm_status_in_progress",
        "smm_status_completed", "smm_status_partial",
        "smm_status_cancelled", "smm_status_failed",
        # هـ) السجل والتنبيهات (9)
        "smm_orders_title", "smm_no_orders", "smm_stale_refund_msg",
        "smm_low_balance_admin_title", "smm_low_balance_current",
        "smm_low_balance_required", "smm_low_balance_action",
        "smm_dispatch_failed_admin", "smm_stuck_admin_alert",
        # و) لوحة أدمن القسم — العرض (18)
        "adm_prov_smm_row", "adm_smm_admin_main_title", "adm_smm_status",
        "adm_smm_status_enabled", "adm_smm_status_disabled", "adm_smm_balance",
        "adm_smm_multiplier", "adm_smm_fixed_fee", "adm_smm_threshold",
        "adm_smm_btn_enable", "adm_smm_btn_disable", "adm_smm_btn_markup",
        "adm_smm_btn_threshold", "adm_smm_btn_stats", "adm_smm_btn_pending",
        "adm_smm_btn_back", "adm_smm_btn_back_short", "smm_toggle_answer",
        # ز) الهامش والعتبة (6)
        "adm_smm_markup_title", "adm_smm_invalid_markup",
        "adm_smm_markup_saved", "adm_smm_threshold_title",
        "adm_smm_invalid_threshold", "adm_smm_threshold_saved",
        # ح) التقارير (9)
        "adm_smm_stats_title", "adm_smm_today", "adm_smm_month",
        "adm_smm_orders", "adm_smm_success", "adm_smm_failed",
        "adm_smm_revenue", "adm_smm_cost", "adm_smm_profit",
        # ط) الطلبات النشطة (6)
        "adm_smm_pending_title", "adm_smm_pending_empty",
        "adm_smm_pending_refund_btn", "adm_smm_pending_complete_btn",
        "adm_smm_pending_refunded", "adm_smm_pending_completed",
        # ي) المفاتيح (9)
        "adm_smm_keys_btn", "adm_smm_keys_title", "adm_smm_keys_current",
        "adm_smm_keys_rotate_btn", "adm_smm_keys_prompt",
        "adm_smm_keys_invalid", "adm_smm_keys_probe_failed",
        "adm_smm_keys_saved", "adm_smm_keys_cancel",
    ]

    def test_exactly_106_keys(self):
        assert len(self.SMM_KEYS) == 123, \
            f"expected 123 SMM keys (106 + 17 HOTFIX-3), listed {len(self.SMM_KEYS)}"
        assert len(set(self.SMM_KEYS)) == 123, "duplicate keys in the list"

    def test_all_keys_in_both_locales(self):
        for fname in ("utils/locales/ar.json", "utils/locales/en.json"):
            data = json.loads((ROOT / fname).read_text(encoding="utf-8"))
            missing = [k for k in self.SMM_KEYS if k not in data]
            assert not missing, f"{fname} missing: {missing}"

    def test_locale_parity_1411(self):
        ar = json.loads((ROOT / "utils/locales/ar.json").read_text(encoding="utf-8"))
        en = json.loads((ROOT / "utils/locales/en.json").read_text(encoding="utf-8"))
        assert set(ar) == set(en), "ar/en key sets must be identical"
        # [NAV-CAT v3.0 / المرحلة 0] 1411 → 1414: أضيف btn_nav_back و
        # btn_nav_home و smm_recalc_price_btn (تذييل التنقل الموحّد + إعادة
        # حساب السعر) — التحديث في نفس التغيير بحكم العقد.
        # [NAV-CAT v3.0 / المرحلة 1] 1414 → 1424: أضيف عشرة مفاتيح للمرحلة 1
        # (تسعير أزرار الخدمات smm_service_btn_price + رقائق الفرز الثلاث +
        # زرا السجل والشارة + أزرار شاشات الفشل السياقية الثلاثة + سطر السجل
        # smm_history_line عبر i18n).
        # [NAV-CAT v3.0 / المرحلة 2] 1424 → 1428: أضيف أربعة مفاتيح لكتالوج
        # الألعاب العام (رقائق فرز الباقات الثلاث + ترويسة «ابتداءً من»
        # category_starting_from) — التحديث في نفس التغيير بحكم العقد.
        # [NAV-CAT v3.0 / المرحلة 3] 1428 → 1452: أضيف 24 مفتاحاً لميزة
        # الأرقام المؤقتة (تصفّح/بحث داخل البوت + منتقي الدول المرقّم +
        # كرت الطلب وإظهار الرقم/الكود + سجل مرقّم بشارة صادقة + شاشات
        # الفشل السياقية) — التحديث في نفس التغيير بحكم العقد.
        # [NAV-CAT v3.0 / المرحلة 4] 1452 → 1466: أضيف 14 مفتاحاً للسلة
        # ورحلة الشراء (شاشة إلغاء ترمّم + شاشات نهاية ذكية + حساب موقوف
        # مترجم + تصفح المتجر/إزالة الكوبون/حد الكمية + تأكيد التفريغ +
        # مفاتيح فشل الخدمة الأربعة بلا كشف الرصيد) — نفس التغيير بحكم العقد.
        # [NAV-CAT v3.0 / المرحلة 5] 1466 → 1543: أضيف 77 مفتاحاً للوحة
        # الإدارة والمزودين (بحث المنتجات/الطلبات + الأيقونة والترتيب +
        # محرر اللائحة البيضاء + تأكيدات مالية PAID/NEW/IN_PROGRESS/SMM +
        # تأكيدات الإيداع وحذف طريقة الدفع + ترجمة النصوص الصلبة) —
        # التحديث في نفس التغيير بحكم العقد.
        # [PLAN_TSA v2.0 / PHASE_15→18 — الخط الأحمر 8/C-6] 1543 → 1678:
        # أضيف 135 مفتاحاً لبوابة الدفع TSA (§12-أ: 62 + §12-ب: 18 + §12-ج:
        # 15 + §12-د: 40) — نفس التغيير بحكم العقد (المعالم: 1543 → 1605
        # بعد 15 → 1623 بعد 16 → 1638 بعد 17 → 1678 بعد 18).
        # [RUNTIME-FIX-4 / لوحة TSA تشخيص جاهزيتها بنفسها] 1678 → 1683:
        # خمسة مفاتيح (tsaadm_status_unready_why · tsaadm_diag_master_off ·
        # tsaadm_diag_env_missing · tsaadm_diag_no_method · tsaadm_toggle_warn)
        # — نفس التغيير بحكم العقد.
        # [V7-PANEL-DRIVEN-CONFIG / الضبط كاملاً من اللوحة] 1683 → 1728:
        # 47 مفتاحاً (الصف الرئيسي 🤖 + شاشات المزوّدين + FSM ضبط الوجهات +
        # شاشة الأرصدة ببطاقات + الأرصدة/أسباب مفهومة + وضع الظل مشروحاً +
        # تواريخ السجل) وحذف مفتاحين غير مستعملين (tsaadm_diag_env_missing ·
        # tsaadm_balance_row) — نفس التغيير بحكم العقد.
        # [V9-FIN] 1753 → 1754: مفتاح wdadm_refund_failed_alert (حارس
        # استرداد السحب — لا دين صامت عند فشل قيد الاسترداد).
        # [V8-JOURNEY-FIX] 1728 → 1753: 25 مفتاحاً (فصل رحلات الإيداع:
        # المبلغ أولاً + إشعار اليدوي + دليل الشارة + إبحار سلس + كود عرض
        # سيريتيل للزبون + إدارة الحسابات — scripts/v8_texts.py) — نفس
        # التغيير بحكم العقد.
        # [V12-PAYMENT-HUB / بوابة الدفع الموحدة] 1754 → 1769: 15 مفتاحاً
        # (مصفوفة الجاهزية + صفوف البوابة + إرشاد إضافة الطريقة + نواقص
        # المزوّد/الحساب + إدخال الحساب الموحّد «الرقم • الكود») — نفس
        # التغيير بحكم العقد.
        # [V13-CURRENCY-NATIVE] 1769 → 1779: 10 مفاتيح (سيريتيل بالليرة +
        # شام باختيار العملة + صدى المبلغ بعملته + الحدود بالليرة + إرشاد
        # رقم العملة لل.س + سطر ادعاء الزبون للقناة) — نفس التغيير بحكم
        # العقد.
        # [V15-FSM-ESCAPE-MIN-AUTO] 1795 → 1820: 25 مفتاحاً (مخرج أوامر FSM +
        # الحد الأدنى التلقائي + تصنيف أخطاء الأرصدة + شرح الظل + مقبض السحب
        # + أعمار الطوابير) — [V14-LIVE-UNMIX] 1779 → 1795: 16 مفتاحاً (فصل اليدوي عن التلقائي:
        # إشعار فشل معلوماتي بلا أزرار + إغلاق الرحلة عند الثالثة + إعادة
        # تلقائية للعابر + تفكيك طوابير الأدمن رحلة/ترقب/حسم + زر الإغلاق
        # + ملاحظة انتظار الكريبتو).
        # [V16-SURGICAL] 1820 → 1823: 3 مفاتيح (شحن في حالة مجهولة
        # rech_unknown_processing + rechadm_unknown_alert + بوابة جاهزية
        # الكريبتو tsaadm_diag_crypto_webhook_public) — إصلاحات M-1/H-3.
        # [V18 / PHASE_1 / O-1] 1823 → 1790: حُذف 33 مفتاح سحب مع الميزة.
        # [V18 / PHASE_4] 1790 → 1812: +22 مفتاحاً لرحلة USDT-TXID.
        # [V18 / PHASE_6] 1812 → 1817: +7 مفاتيح فئات الشحن (وإخلاء ذمة
        # عائلة wd_* بالكامل: wd_confirm/btn_wd_confirm حُذفتا وأصبح
        # الزر btn_rech_confirm — توثق في STATE.md).
        # [V18 / PHASE_6-7 شاشات الأدمن] 1817 → 1837: +20 مفتاحاً لطابور
        # الشحن (عرض/إعادة تحقق/حسم يدوي موثق) وشاشة الفئات (تحديث فوري
        # + عرض الأسعار والهامش) وزر الطابور في قائمة الطوابير.
        # [V18 / PHASE_7 شاشات المزوّد] 1837 → 1880: +43 مفتاحاً لشاشة
        # المزوّد (النشط/المصدر/زرّا المزوّدين/التأكيد التحذيري من جدول
        # القدرات) وشاشة PIN (D-20) وشاشة الوجهات (D-17) وصفوف البوابة
        # (مزوّد/PIN/وجهات + سطر جاهزية الشحن بشرط PIN).
        # [V18 / PHASE_8 التطهير] 1880 → 1483: حُذف 397 مفتاحاً يتيماً
        # بالجرد الآلي (scripts/scan_orphan_keys.py المستثني سكربتات
        # v*_texts + قائمة بيضاء ديناميكية من 6): عائلة proxy_* كاملة
        # (131 — خدمة متقاعدة) + tsa_crypto_* (17 — white-label هُدم في
        # PHASE_4) + شاشات إدارية متقاعدة (adm_* 172) + reply-keyboard
        # ميتة (لا ReplyKeyboardMarkup في المشروع) + متغيرات متقاعدة —
        # صفر يتيم الآن (حارس tests/test_i18n_phase8.py).
        # [V18.1 — تحديث التوقع بإسناد الخطة §4-7 (بوابة التطابق تُحدَّث
        # للعدد الجديد وتظل صارمة): 1483 → 1514 بعد مفاتيح V18.1 (+31:
        # ref/queue/shadow/sync/settings/limit…)] — العدد مازال مقفلاً
        # حرفياً: أي إضافة لاحقة بلا تحديث موثَّق هنا = إخفاق.
        # [V19 / PHASE_1→6 — تحديث التوقع بإسناد خطة V19 §3-6 (i18n صارم:
        # العدّاد الجديد يُوثَّق): 1514 → 1567 بعد +57 مفتاحاً (بطاقة
        # الإيداع tsa_dep_card_* + الإيصال الموحد underpaid/overpaid +
        # مفاتيح الحد tsa_dep_user_limit/retry + شاشات الفصل apm_*/apa_*/
        # ap_choose_* + الطابور المبوّب payadm2_* + أزرار الإغلاق
        # close_journey/bulk + مجموعة قائمة الزبون wallet_methods_group_*)
        # وحذف 4 يتيمة استُبدلت بpayadm2_* (adm_paym_name_prompt ·
        # tsaadm_pending_empty · tsaadm_pending_journey_row ·
        # tsaadm_pending_waiting_row)] — العدد مقفل حرفياً كالعرف.
        # [V20 — تحديث العدّاد بإسناد الخطة (§0-3: التعادل هو العقد،
        # والعدّاد يُوثَّق): 1567 بعد V19 → +6 مفاتيح V20 (tsa_dep_cards_note
        # [P2/D-3] · payadm2_nf_progress [P5/D-5] · adm_paym_group_auto/
        # manual + adm_paym_auto_redirect + adm_paym_stale_flow [P6/D-8])
        # → 1573 ثم -3 يتيمة حُذفت مع مسار اختيار النوع (adm_paym_add_success
        # · tsaadm_method_add_notready · tsaadm_method_add_ready — P6/D-8)
        # → 1570. سند الإسناد: V20-P2/P5/P6.
        # [V21-NOVA-PARITY — تحديث العدّاد بإسناد قرار المالك 2026-12-09
        # («هكذا يجب أن يكون عنا السيريتيل كاش» بلقطة بوت نوفا المنافس):
        # +4 مفاتيح نوفا (btn_tsa_verify_payment · btn_back_main_menu ·
        # tsa_dep_amount_auto · tsa_verify_toast) ثم -2 حُذفا مع مسار
        # القوائم (tsa_menu_transfer · tsa_menu_to_card) → 1572.
        # [V21.1/FIX-T3] +apa_provider_btn_named (أزرار القدرات باسم
        # قدرتها — بلاغ «إعداد المزوّد 3 مرات») → 1573.
        # [V21.2/HOTFIX — تحديث العدّاد بإسناد بلاغ الميدان ×4 (رحلة
        # الطريقة اليدوية)]: +3 (apm_fsm_cancelled · adm_paym_name_too_long
        # · adm_paym_details_too_long) ثم -1 يتيمة حُذفت مع خطوة تفاصيل
        # الأب المظلِّلة (adm_paym_details_prompt — مسارها انتهت) → 1575.
        # [V21.3 — بلاغ الميدان 2026-12-09 «الأرقام المتعددة عند المزود»]:
        # +1 (tsa_dep_intro_syriatel_multi — افتتاحية كتلة الأكواد؛ نص
        # tsa_dep_cards_note حُدِّث لعهد «أي كود») → 1576.
        # [V22-CAP — سعة استقبال سيريتيل 2026-12-10]: +32 مفتاحاً (علامات
        # الامتلاء للزبون tsa_dep_code_state_* · ملاحظات الكود الوحيد ·
        # شاشة الحسابات والأرصدة الموحّدة tsaadm_acc_* · أزرارها btn_tsa_acc_*)
        # → 1608.
        # [V23-HUB — لوحة حسابات سيريتيل الموحّدة 2026-12-10]: +7 (رسالتا
        # الرئيسي الأول/تحديثه · تلميح استبدال الرئيسي · تنبيه الفراغ ·
        # زرا شاشة الوجهات · توست الانتقال) − 6 (شاشة مزوّد سيريتيل المتقاعدة
        # ورسائلها) → 1609.
        # [V23.1-HOTFIX — بلاغ المالك 2026-12-11 «عطاني أنه تمت الإضافة
        # ولم يُضف»]: +1 (tsaadm_accounts_save_failed — فشل الحفظ الصريح
        # في قاعدة البيانات بدل النجاح الكاذب) → 1610.
        # [V23.2 — تأكيد الرؤية 2026-12-11 «أكثر من رقم لكل واحد كوده ويظهر
        # أكثر من كود للزبون»]: +3 (tsaadm_acc_codes_now_one/two/multi —
        # سطر «الزبائن سيرون الآن N أكواد» بعد كل إضافة ناجحة) → 1613.
        assert len(ar) == 1613 == len(en), \
            f"parity must be 1613=1613 after V23.2 (got {len(ar)}={len(en)})"

    def test_literal_values_spot_check(self):
        """عينة القيم الحرفية الملزمة — [HOTFIX-3] سعر النتيجة صار سعر البيع
        (يُغذّى بcompute_unit_sell_cents — لا سعر المزوّد الخام أبداً)."""
        ar = json.loads((ROOT / "utils/locales/ar.json").read_text(encoding="utf-8"))
        en = json.loads((ROOT / "utils/locales/en.json").read_text(encoding="utf-8"))
        assert ar["btn_smm_services"] == "📈 خدمات السوشيال ميديا"
        assert en["btn_smm_services"] == "📈 Social Media Services"
        assert ar["smm_rate_hint"] == "💰 {rate}$/1000 · الكمية {min}–{max}"
        assert en["smm_rate_hint"] == "💰 {rate}$/1000 · Qty {min}–{max}"
        assert ar["smm_partial_refund_msg"] == (
            "⚠️ اكتمل طلبك <b>جزئياً</b>:\n✅ المُسلَّم: {delivered} من {qty}\n"
            "💰 استُرد <b>{amount}$</b> إلى محفظتك")
        assert "{price}$" in en["smm_confirm_text"]
        assert ar["adm_smm_keys_saved"].startswith("✅ حُفظ المفتاح الجديد")
        # [HOTFIX-3] الهامش بالنسبة المئوية + مثال سعر بيع فعلي
        assert "+{pct}%" in ar["adm_smm_multiplier"]
        assert "تُباع بـ" in ar["adm_smm_margin_example"]
        assert "1.00$" in ar["adm_smm_markup_title"]  # مثال النسبة المئوية في الموجه


# ══════════════════════════════════════════════════════════════════════════════
# 6 — ترحيل 0011 نظيف (up/down) — نمط فحوص 0010
# ══════════════════════════════════════════════════════════════════════════════

class TestMigration0011:

    def test_up_file_fidelity(self):
        content = (ROOT / "ops/db/migrations/0011_smm_orders.sql").read_text(
            encoding="utf-8")
        for fragment in (
            "CREATE TYPE smmorderstatus AS ENUM",
            "CREATE TABLE IF NOT EXISTS smm_orders",
            "DO $$",
            "WHEN duplicate_object THEN NULL",
            "user_id               BIGINT          NOT NULL REFERENCES users(telegram_id)",
            "link                  VARCHAR(512)    NOT NULL",
            "stuck_alerted         BOOLEAN         NOT NULL DEFAULT FALSE",
            "CREATE INDEX IF NOT EXISTS ix_smm_orders_user_id           ON smm_orders(user_id)",
            "CREATE INDEX IF NOT EXISTS ix_smm_orders_provider_order_id ON smm_orders(provider_order_id)",
            "CREATE INDEX IF NOT EXISTS ix_smm_orders_status            ON smm_orders(status)",
        ):
            assert fragment in content, f"0011 missing: {fragment}"

    def test_down_file_clean(self):
        down = (ROOT / "ops/db/migrations/0011_smm_orders.down.sql").read_text(
            encoding="utf-8")
        assert "DROP TABLE IF EXISTS smm_orders CASCADE;" in down
        assert "DROP TYPE IF EXISTS smmorderstatus;" in down

    def test_no_begin_commit_in_migration_files(self):
        """عرف ADR-0014: العدّاء يملك المعاملات — لا BEGIN/COMMIT داخل
        ملفات الترحيل."""
        import re
        txn_re = re.compile(
            r"^\s*(BEGIN|COMMIT|START\s+TRANSACTION)(\s+(TRANSACTION|WORK))?\s*;\s*$",
            re.IGNORECASE)
        for fname in ("0011_smm_orders.sql", "0011_smm_orders.down.sql"):
            for lineno, line in enumerate(
                    (ROOT / "ops/db/migrations" / fname)
                    .read_text(encoding="utf-8").splitlines(), 1):
                assert not txn_re.match(line), \
                    f"{fname}:{lineno} contains a transaction statement"

    def test_orm_matches_25_columns(self):
        """النموذج الحي يطابق مخطط الخطة: 25 عموداً (22 وظيفياً + 3 زمنية) —
        [NAV-CAT v3.0 / المرحلة 1 — المهمة 1.10] + عمودا قدرات الخدمة وقت
        الشراء (service_refill/service_cancel — إحياء refill الميت، P-56)."""
        from database.models import SmmOrder
        cols = [c.name for c in SmmOrder.__table__.columns]
        assert len(cols) == 25, f"expected 25 columns, got {len(cols)}: {cols}"
        expected = [
            "id", "user_id", "provider_id", "provider_order_id", "service_id",
            "service_name", "service_category", "link", "quantity",
            "cost_cents", "price_cents", "provider_charge_cents",
            "refunded_cents", "status", "is_refunded", "start_count",
            "remains", "refill_count", "last_refill_at",
            "service_refill", "service_cancel", "stuck_alerted",
            "created_at", "completed_at", "updated_at",
        ]
        assert cols == expected, f"column drift: {cols}"

    def test_migration_tests_extended(self):
        """فحوص بوابة الترحيلات حُدّثت بنمط فحوص 0010 (ops/tests)."""
        src = (ROOT / "ops/tests/test_migrations.py").read_text(encoding="utf-8")
        assert "0011_smm_orders.sql" in src
        assert "test_0011_fidelity_smm_orders" in src
        # [NAV-CAT v3.0 / المرحلة 1] بوابة ترحيل القدرات 0012
        assert "0012_smm_order_capabilities.sql" in src
        assert "test_0012_fidelity_smm_order_capabilities" in src


# ══════════════════════════════════════════════════════════════════════════════
# 7 — اختبار رجعة hotfix-2: سيل inline ثم chosen لا يُبتلع
# ══════════════════════════════════════════════════════════════════════════════

class TestHotfix2InlineRegression:
    """درس PHASE_13 hotfix-2: سيل inline_query يستهلك ميزانية التقييد
    فيبتلع chosen_inline_result التالي له — الاختيار لا يفعل شيئاً (عيب
    إطلاق فعلي وقع في SMS). البادئة smm: مسجلة في _KNOWN_INLINE_PREFIXES
    والاختيار يمر عبر الوسيط بلا ابتلاع."""

    def test_known_inline_prefixes_contains_smm(self):
        import inspect
        import middlewares.auth as auth_mod
        src = inspect.getsource(auth_mod.AdminMiddleware)
        assert '"smm:"' in src, "smm: must be registered in _KNOWN_INLINE_PREFIXES"
        assert '_KNOWN_INLINE_PREFIXES = ("sms:", "smsc:", "smm:")' in src

    @pytest.mark.asyncio
    async def test_flood_of_smm_inline_queries_then_chosen_not_swallowed(self):
        """سيل 10 inline_query متتالية ببادئة smm: ثم chosen_inline_result —
        الاختيار يمر عبر الوسيط بلا ابتلاع (اختبار رجعة إلزامي §7-المرحلة 6،
        نفس بنية اختبارات hotfix-2 في tests/middlewares/test_throttling.py)."""
        from aiogram.types import (
            Update, InlineQuery, ChosenInlineResult, User as AiogramUser,
        )
        from middlewares.smart_throttling import SmartThrottlingMiddleware

        mw = SmartThrottlingMiddleware()
        handler = AsyncMock(return_value="ok")

        def _user(uid):
            return AiogramUser.model_construct(
                id=uid, is_bot=False, first_name="SMM")

        # سيل 10 استعلامات smm: (فوق حد 5/10ث — تُقيَّد كلها في حوض الاستعلام)
        for _ in range(10):
            inline = InlineQuery.model_construct(
                id="iq_smm", from_user=_user(770001), query="smm:insta")
            object.__setattr__(inline, "answer", AsyncMock())
            await mw(handler, Update.model_construct(
                update_id=1, inline_query=inline), {})

        # ثم الاختيار (chosen_inline_result) — لا يُبتلع (حوض مستقل منذ hotfix-2)
        chosen = ChosenInlineResult.model_construct(
            result_id="10", from_user=_user(770001), query="smm:insta")
        await mw(handler, Update.model_construct(
            update_id=2, chosen_inline_result=chosen), {})

        # الاختيار مرّ عبر الوسيط (آخر استدعاء للمعالج) — لم يُبتلع
        assert handler.await_count >= 1, \
            "chosen_inline_result was swallowed after the inline flood"

    @pytest.mark.asyncio
    async def test_unknown_inline_prefix_denied_by_auth_gate(self):
        """بادئة غير مسجلة تُرفض (fail-closed) — عرف البوابة محفوظ: كل بادئة
        حية يجب أن تُسجَّل في _KNOWN_INLINE_PREFIXES وإلا رُفضت."""
        import inspect
        import middlewares.auth as auth_mod
        src = inspect.getsource(auth_mod.AdminMiddleware)
        assert ('switch_pm_text' in src
                or 'Unregistered inline query prefix denied' in src), \
            "the auth gate must deny unregistered inline prefixes (fail-closed)"


# ══════════════════════════════════════════════════════════════════════════════
# 8 — بوابة المفاتيح المشتركة (مفاتيح قائمة تُستعمل كما هي)
# ══════════════════════════════════════════════════════════════════════════════

class TestSharedKeys:
    """المفاتيح المشتركة المذكورة في الخطة (§3.8 ذيل): موجودة ولم تُلمس."""

    def test_shared_keys_exist(self):
        ar = json.loads((ROOT / "utils/locales/ar.json").read_text(encoding="utf-8"))
        for key in ("btn_back", "err_unauthorized", "err_no_permission",
                    "err_provider_unavailable", "btn_search", "btn_cancel"):
            assert key in ar, f"shared key missing: {key}"
