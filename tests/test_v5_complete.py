"""
tests/test_v5_complete.py

24 اختباراً مصنّفاً:
  Unit        (U-01 → U-12): وحدات مستقلة بمعزل تام عن البيئة
  Integration (I-01 → I-08): تفاعل مكوّنَين أو أكثر مع بعض
  E2E         (E-01 → E-04): تدفق كامل من callback للاستجابة

التشغيل:
  pytest tests/test_v5_complete.py -v
  pytest tests/test_v5_complete.py -v -k "Unit"
  pytest tests/test_v5_complete.py -v -k "Integration"
  pytest tests/test_v5_complete.py -v -k "E2E"
"""
from __future__ import annotations

import json
import pytest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch


# ══════════════════════════════════════════════════════════════════════════════
# FIXTURES
# ══════════════════════════════════════════════════════════════════════════════

LOCALES = Path(__file__).parent.parent / "utils" / "locales"

@pytest.fixture
def ar_data():
    with open(LOCALES / "ar.json", encoding="utf-8") as f:
        return json.load(f)

@pytest.fixture
def en_data():
    with open(LOCALES / "en.json", encoding="utf-8") as f:
        return json.load(f)

# [Phase 7 / deletion] The `sample_order` and `mock_provider` fixtures were
# removed: they imported from the deleted SMS service module and mocked an
# SMS provider respectively. Both fixtures were only used by the now-deleted
# Phase-1 SMS summary + execute-purchase test classes.

@pytest.fixture
def mock_callback():
    cb = AsyncMock()
    cb.from_user.id         = 111222333
    cb.from_user.first_name = "Ahmed"
    cb.message              = AsyncMock()
    cb.message.edit_text    = AsyncMock()
    cb.message.answer       = AsyncMock()
    cb.answer               = AsyncMock()
    return cb


# ══════════════════════════════════════════════════════════════════════════════
# UNIT TESTS — i18n (U-01 → U-04)
# ══════════════════════════════════════════════════════════════════════════════

class TestUnit_I18n:

    def test_U01_ar_and_en_have_identical_keys(self, ar_data, en_data):
        """U-01: ar.json و en.json يحتويان نفس المفاتيح بالضبط"""
        ar_keys = set(ar_data.keys())
        en_keys = set(en_data.keys())
        only_ar = ar_keys - en_keys
        only_en = en_keys - ar_keys
        assert not only_ar, f"مفاتيح في ar.json فقط: {only_ar}"
        assert not only_en, f"مفاتيح في en.json فقط: {only_en}"

    def test_U02_no_nested_dicts_in_ar(self, ar_data):
        """U-02: ar.json هيكل مسطّح — لا قيم متداخلة"""
        nested = {k for k, v in ar_data.items() if isinstance(v, dict)}
        assert not nested, f"قيم متداخلة في ar.json: {nested}"

    def test_U03_no_nested_dicts_in_en(self, en_data):
        """U-03: en.json هيكل مسطّح — لا قيم متداخلة"""
        nested = {k for k, v in en_data.items() if isinstance(v, dict)}
        assert not nested, f"قيم متداخلة في en.json: {nested}"

    def test_U04_all_values_are_strings(self, ar_data, en_data):
        """U-04: كل القيم نصوص"""
        for k, v in ar_data.items():
            assert isinstance(v, str), f"ar.json[{k}] ليس نصاً: {type(v)}"
        for k, v in en_data.items():
            assert isinstance(v, str), f"en.json[{k}] ليس نصاً: {type(v)}"


# ══════════════════════════════════════════════════════════════════════════════
# UNIT TESTS — Callback Factories (U-07)
# ══════════════════════════════════════════════════════════════════════════════
#
# [Phase 8 / deletion] The Phase-1 SMS order callback factory tests
# (U-05, U-06, U-08) were removed: the underlying class was deleted in
# Phase 8 because no production code imports it anymore.
# [v2.0 / Oct 2026] The SmsProviderCallback test (U-07) was also removed —
# the SmsProviderCallback class itself was deleted along with the rest of
# the legacy CallbackData factories for retired services (see
# utils/callback_factories.py).

# ══════════════════════════════════════════════════════════════════════════════
# [Phase 7 / deleted] The Phase-1 SMS order-summary test suite (U-09 → U-12)
# was removed — it imported a now-deleted SMS-service summary class.
# ══════════════════════════════════════════════════════════════════════════════


# ══════════════════════════════════════════════════════════════════════════════
# INTEGRATION TESTS (I-01 → I-08)
# ══════════════════════════════════════════════════════════════════════════════

class TestIntegration_I18nKeys:

    def test_I01_required_phase1_keys_exist(self, ar_data, en_data):
        """I-01: مفاتيح المرحلة 1 موجودة في كلا الملفين"""
        required = ["my_orders_title", "my_orders_empty", "err_back_failed"]
        for k in required:
            assert k in ar_data, f"مفتاح ناقص في ar.json: {k}"
            assert k in en_data, f"مفتاح ناقص في en.json: {k}"

    def test_I02_required_phase4_keys_exist(self, ar_data, en_data):
        """I-02: مفاتيح المرحلة 4 موجودة"""
        required = ["btn_cart_base", "my_account_summary"]
        for k in required:
            assert k in ar_data, f"مفتاح ناقص في ar.json: {k}"
            assert k in en_data, f"مفتاح ناقص في en.json: {k}"

    def test_I03_required_phase5_keys_exist(self, ar_data, en_data):
        """I-03: مفاتيح المرحلة 5 موجودة"""
        required = ["sms_main_choose_server", "sms_provider_selected", "err_provider_unavailable"]
        for k in required:
            assert k in ar_data, f"مفتاح ناقص في ar.json: {k}"
            assert k in en_data, f"مفتاح ناقص في en.json: {k}"

    def test_I04_my_account_summary_has_placeholders(self, ar_data):
        """I-04: my_account_summary يحتوي على placeholders الصحيحة"""
        template = ar_data["my_account_summary"]
        for placeholder in ["{name}", "{user_id}", "{balance}", "{orders_count}"]:
            assert placeholder in template, f"placeholder مفقود: {placeholder}"

    def test_I05_no_lang_comparison_in_values(self, ar_data):
        """I-05: لا توجد مقارنات lang == في قيم ar.json"""
        for k, v in ar_data.items():
            assert 'lang == "en"' not in v, f"مقارنة lang في ar.json[{k}]"
            assert "if lang ==" not in v, f"مقارنة lang في ar.json[{k}]"

    def test_I06_sms_keys_complete(self, ar_data, en_data):
        """I-06: مفاتيح SMS الأساسية موجودة"""
        sms_keys = [
            "sms_main_prompt", "sms_search_btn", "sms_my_orders_btn",
            "sms_confirm_btn", "sms_refresh_btn", "sms_resend_btn", "sms_cancel_btn",
            "sms_orders_title", "sms_no_orders",
        ]
        for k in sms_keys:
            assert k in ar_data, f"sms key ناقص في ar.json: {k}"
            assert k in en_data, f"sms key ناقص في en.json: {k}"

    def test_I07_navigation_keys_complete(self, ar_data, en_data):
        """I-07: مفاتيح التنقل الأساسية موجودة"""
        nav_keys = ["btn_back", "btn_store", "btn_my_account", "btn_my_orders", "btn_my_referrals"]
        for k in nav_keys:
            assert k in ar_data, f"nav key ناقص في ar.json: {k}"
            assert k in en_data, f"nav key ناقص في en.json: {k}"

    def test_I08_error_keys_complete(self, ar_data, en_data):
        """I-08: مفاتيح الأخطاء الحرجة موجودة"""
        error_keys = [
            "err_generic_short", "err_back_failed",
            "err_provider_unavailable", "sms_purchase_error",
        ]
        for k in error_keys:
            assert k in ar_data, f"error key ناقص في ar.json: {k}"
            assert k in en_data, f"error key ناقص في en.json: {k}"


# ══════════════════════════════════════════════════════════════════════════════
# [Phase 7 / deleted] TestE2E_ExecutePurchase (E-01 → E-04) was removed — it
# imported SmsService from sms service (deleted Phase 7), which is gone.
# ══════════════════════════════════════════════════════════════════════════════

# ══════════════════════════════════════════════════════════════════════════════
# TESTS ADDED BY v5-COMPLETION — الإصلاحات المكملة للخطة
# ══════════════════════════════════════════════════════════════════════════════

class TestCompletion_MainMenuRestructure:
    """اختبارات إعادة هيكلة القائمة الرئيسية (المرحلة 4 المكتملة)"""

    def test_C01_get_inline_main_menu_accepts_cart_count(self):
        """C-01: get_inline_main_menu تقبل cart_count — backward compatible"""
        import inspect
        from utils.keyboards import get_inline_main_menu
        sig = inspect.signature(get_inline_main_menu)
        params = list(sig.parameters.keys())
        assert "cart_count" in params, "cart_count غير موجود في signature"
        assert sig.parameters["cart_count"].default == 0, "default يجب أن يكون 0"

    def test_C02_cart_label_shows_count_when_positive(self):
        """C-02: زر السلة يعرض العداد عند cart_count > 0"""
        from utils.keyboards import get_inline_main_menu
        markup = get_inline_main_menu(user_role="user", lang="ar", cart_count=5)
        all_buttons = [btn for row in markup.inline_keyboard for btn in row]
        cart_btn = next((b for b in all_buttons if b.callback_data == "cart"), None)
        assert cart_btn is not None, "زر السلة غير موجود"
        assert "5" in cart_btn.text, f"العداد لا يظهر: '{cart_btn.text}'"

    def test_C03_cart_label_no_count_when_zero(self):
        """C-03: زر السلة بدون عداد عند cart_count == 0"""
        from utils.keyboards import get_inline_main_menu
        markup = get_inline_main_menu(user_role="user", lang="ar", cart_count=0)
        all_buttons = [btn for row in markup.inline_keyboard for btn in row]
        cart_btn = next((b for b in all_buttons if b.callback_data == "cart"), None)
        assert cart_btn is not None
        assert "(" not in cart_btn.text, f"العداد يظهر رغم cart_count=0: '{cart_btn.text}'"

    def test_C04_main_menu_6_buttons_regular_user(self):
        """C-04: القائمة الرئيسية للمستخدم العادي.

        [Phase 5 / Decoupling] the 🌐 proxy button was removed. The 5
        buttons after Phase 5 were: 🛍 المتجر، 🛒 السلة، 👤 حسابي، 🆘 الدعم،
        🌍 تغيير اللغة.

        [PHASE_12] «📱 أرقام مؤقتة» عاد للقائمة بصف «حسابي» — فصار العدد
        6 أزرار.

        [PHASE_13 / عيب 3] الزر انتقل إلى شاشة المتجر (get_categories_keyboard
        — الانحراف الموثق U1) — فعاد العدد 5 أزرار (تعديل تبعي موثق في أمر
        عمل PHASE_13، خارج جدول §6.1 الحرفي لكنه حارس التخطيط نفسه).
        """
        from utils.keyboards import get_inline_main_menu
        markup = get_inline_main_menu(user_role="user", lang="ar", cart_count=0)
        total = sum(len(row) for row in markup.inline_keyboard)
        assert total == 5, f"عدد الأزرار: {total} (يجب 5 بعد PHASE_13)"

    def test_C05_btn_balance_not_in_main_menu(self):
        """C-05: btn_balance ليس في القائمة الرئيسية — انتقل لصفحة حسابي"""
        from utils.keyboards import get_inline_main_menu
        from utils.callback_factories import WalletCallback
        markup = get_inline_main_menu(user_role="user", lang="ar", cart_count=0)
        all_data = [btn.callback_data for row in markup.inline_keyboard for btn in row]
        wallet_cb = WalletCallback(action="main").pack()
        assert wallet_cb not in all_data, \
            "btn_balance لا يزال في القائمة الرئيسية — يجب نقله لصفحة حسابي"

    def test_C06_my_account_button_in_main_menu(self):
        """C-06: زر حسابي موجود في القائمة الرئيسية"""
        from utils.keyboards import get_inline_main_menu
        from utils.callback_factories import MainMenuCallback
        markup = get_inline_main_menu(user_role="user", lang="ar", cart_count=0)
        all_data = [btn.callback_data for row in markup.inline_keyboard for btn in row]
        my_account_cb = MainMenuCallback(action="my_account").pack()
        assert my_account_cb in all_data, "زر حسابي غير موجود في القائمة الرئيسية"

    @pytest.mark.asyncio
    async def test_C07_get_cart_count_returns_zero_on_db_error(self):
        """C-07: get_cart_count تُعيد 0 عند فشل DB — لا تكسر القائمة"""
        from utils.keyboards import get_cart_count
        from unittest.mock import MagicMock, AsyncMock
        mock_ctx = MagicMock()
        mock_ctx.__aenter__ = AsyncMock(side_effect=Exception("DB down"))
        mock_ctx.__aexit__ = AsyncMock(return_value=False)
        with patch("database.manager.db_manager.get_session", return_value=mock_ctx):
            count = await get_cart_count(user_id=99999)
        assert count == 0, f"يجب أن يُعيد 0 عند خطأ DB، وليس {count}"


# ══════════════════════════════════════════════════════════════════════════════
# [Phase 7 / deleted] TestCompletion_SmsProviderSelection (C-08 → C-11) was
# removed — it imported sms user handler (deleted Phase 7), which is gone.
# ══════════════════════════════════════════════════════════════════════════════


# ══════════════════════════════════════════════════════════════════════════════
# PHASE 6 TESTS — UI / Permissions / Legacy handler
# ══════════════════════════════════════════════════════════════════════════════

class TestPhase6_MainMenuAndAdminDecoupling:
    """[Phase 6 / Decoupling] verify the SMS and Proxy sections have been
    fully removed from the user-visible menus and from the admin panel,
    and that the legacy handler picks up any old-button press with a
    friendly retirement message."""

    def test_P60_main_menu_has_no_sms_callbacks(self):
        """P60: get_inline_main_menu() contains NO 'proxy' callback —
        and NO 'sms' callback at all either.

        [PHASE_13 / عيب 3] زر «📱 أرقام مؤقتة» انتقل من صف «حسابي» إلى
        شاشة المتجر (get_categories_keyboard — الدخول من «🛍 المتجر»؛
        الانحراف الموثق U1): القائمة الرئيسية بلا أي كولباك sms_* لكل
        الأدوار؛ البروكسي يبقى متقاعداً.
        """
        from utils.keyboards import get_inline_main_menu
        for role in ("user", "admin", "super_admin", "operator", "support"):
            markup = get_inline_main_menu(user_role=role, lang="ar", cart_count=0)
            all_data = [
                btn.callback_data
                for row in markup.inline_keyboard for btn in row
            ]
            sms_data = [cb for cb in all_data if cb.lower().startswith("sms")]
            assert sms_data == [], (
                f"role={role}: expected zero sms callbacks in the main menu "
                f"(PHASE_13 moved the button to the store screen), "
                f"got {sms_data!r}"
            )
            for cb in all_data:
                assert not cb.lower().startswith("proxy"), (
                    f"role={role}: Proxy callback leaked into main menu: {cb!r}"
                )

    def test_P61_admin_panel_has_no_sms_or_proxy_callbacks(self):
        """P61: get_admin_main_menu() contains NO 'proxy' callback ever,
        and NO 'sms' callback for ANY role.

        [PHASE_13 / عيب 1] زر adm_btn_sms حُذف من اللوحة الرئيسية (U4) —
        الدخول الإداري الوحيد للقسم عبر «⚙️ المزودون» ← صف SMSPool ←
        لوحة القسم (admin_providers.py)؛ لا كولباك sms_* في لوحة الأدمن
        لأي دور إطلاقاً.
        """
        from utils.keyboards import get_admin_main_menu
        for role in ("admin", "super_admin", "operator"):
            markup = get_admin_main_menu(lang="ar", user_role=role)
            all_data = [
                btn.callback_data
                for row in markup.inline_keyboard for btn in row
            ]
            # الأدوار الممررة بحروف صغيرة لا تطابق ثوابت UserRole فلا تحمل
            # أي صلاحية — زر القسم (manage_settings) لا يظهر لأيٍّ منها.
            sms_data = [cb for cb in all_data if cb.lower().startswith("sms")]
            assert not sms_data, (
                f"role={role}: sms section leaked below manage_settings: "
                f"{sms_data!r}"
            )
            for cb in all_data:
                low = cb.lower()
                assert not low.startswith("proxy"), (
                    f"role={role}: Proxy callback leaked into admin panel: {cb!r}"
                )
                assert not low.startswith("admin_menu:proxy_admin_"), (
                    f"role={role}: proxy admin submenu leaked: {cb!r}"
                )
        # [PHASE_13 / عيب 1] الفحص الإيجابي السابق (SUPER_ADMIN يرى
        # sms_admin_main) حُذف — الزر انتقل لجذر المزودين
        # (_providers_root_keyboard — يغطيه test_root_menu_renders).
        from database.constants import UserRole
        markup = get_admin_main_menu(lang="ar", user_role=UserRole.SUPER_ADMIN)
        all_data = [
            btn.callback_data
            for row in markup.inline_keyboard for btn in row
        ]
        sms_data = [cb for cb in all_data if cb.lower().startswith("sms")]
        assert sms_data == [], (
            f"SUPER_ADMIN must see NO sms button in the admin main menu "
            f"(PHASE_13 moved it to the providers root), got {sms_data!r}"
        )

    def test_P62_keyboards_no_longer_imports_sms_callbacks(self):
        """P62: utils/keyboards.py should not import SmsProviderCallback
        anymore — it was only used by the now-removed SMS admin/user
        buttons. Importing it would be dead code.
        [Phase 8 / deletion] The Phase-1 SMS order callback factory class
        was deleted in Phase 8 (no production code imports it); the
        corresponding assertion was removed alongside it."""
        import pathlib
        src = pathlib.Path(
            Path(__file__).parent.parent / "utils" / "keyboards.py"
        ).read_text("utf-8")
        assert "SmsProviderCallback" not in src, (
            "keyboards.py still references SmsProviderCallback — should be removed"
        )

    def test_P63_user_browse_prefixes_excludes_sms(self):
        """P63: middlewares/auth.py USER_BROWSE_PREFIXES should no longer
        include any SMS-related prefix (smsprice|, sms_countries|,
        sms_confirm_purchase, sms_refresh|, sms_cancel|, sms_resend|,
        sms_history, sms_main). They are now PUBLIC (None) in
        PREFIX_PERMISSION_MAP and reach handlers/legacy_buttons.py."""
        import middlewares.auth as auth_mod
        import inspect
        src = inspect.getsource(auth_mod.AdminMiddleware)
        # Find the USER_BROWSE_PREFIXES tuple literal in the source.
        idx = src.find("USER_BROWSE_PREFIXES = (")
        assert idx != -1, "USER_BROWSE_PREFIXES assignment not found"
        # Grab until the closing parenthesis.
        end = src.find(")", idx)
        block = src[idx:end]
        for forbidden in (
            "smsprice|", "sms_countries|", "sms_confirm_purchase",
            "sms_refresh|", "sms_cancel|", "sms_resend|",
            "sms_history", "sms_main",
        ):
            assert forbidden not in block, (
                f"USER_BROWSE_PREFIXES still contains {forbidden!r} — "
                f"should be removed in Phase 6"
            )

    def test_P64_known_inline_prefixes_is_empty(self):
        """P64: AdminMiddleware._KNOWN_INLINE_PREFIXES carries exactly the
        LIVE inline handlers' prefixes — currently the PHASE_12 temporary-
        numbers searches ("sms:" service search + "smsc:" country search,
        modules/sms/handlers/sms_user_handlers.py). Everything else is
        still rejected explicitly with a switch_pm message (fail-closed).

        [Phase 6] the tuple was emptied when the last inline handlers
        (proxyc:/proxyi:) were unregistered. [PHASE_12] the first live
        inline feature since then re-registered its prefixes — the exact
        pattern the source repo used for its own live inline prefixes
        (proxyc:/proxyi:) at this same gate.
        """
        import middlewares.auth as auth_mod
        import inspect
        src = inspect.getsource(auth_mod.AdminMiddleware)
        # [PHASE_14] The live tuple carries the live SMS + SMM prefixes.
        assert '_KNOWN_INLINE_PREFIXES = ("sms:", "smsc:", "smm:")' in src, (
            "_KNOWN_INLINE_PREFIXES must carry exactly the live sms:/smsc:/"
            "smm: inline searches (PHASE_12/PHASE_14)"
        )
        # The old retired proxy tuple must NOT be present.
        assert '("proxyc:", "proxyi:")' not in src, (
            "Old retired proxyc:/proxyi: tuple still present"
        )

    def test_P65_legacy_router_module_imports(self):
        """P65: handlers/legacy_buttons.py exists and exposes a router
        named 'legacy_buttons'."""
        from handlers.legacy_buttons import router
        assert router is not None
        assert router.name == "legacy_buttons"

    def test_P66_legacy_router_registered_last_in_main(self):
        """P66: main.py registers legacy_router via dp.include_router and
        that registration runs after every other business router so it only
        catches what nobody else claims.

        [P3-V2 / F6 / M-02 — تحديث مقصود] راوتر الحارس الأخير
        (fallback_buttons) يُسجَّل بعده حرفياً: يلتقط الكولباكات التي عبرت
        الميدلوير ولم يلتقطها أحد (حالة FSM فُقدت) فيجيبها بدل دوّار
        الأبد — لا يبتلع شيئاً: legacy يظل آخر راوتر أعمال، وfallback
        يليه كخط دفاع ختامي فقط.
        """
        import pathlib
        src = pathlib.Path(
            Path(__file__).parent.parent / "main.py"
        ).read_text("utf-8")
        # The router is imported at module scope.
        assert "from handlers.legacy_buttons import router as legacy_router" in src, (
            "main.py must import legacy_router from handlers.legacy_buttons"
        )
        # And included at dispatcher-build time.
        assert "dp.include_router(legacy_router)" in src, (
            "main.py must call dp.include_router(legacy_router)"
        )
        # legacy must be the last BUSINESS router; only the terminal
        # fallback guard (M-02) may follow it.
        import re
        includes = [m.start() for m in re.finditer(r"dp\.include_router\(", src)]
        legacy_idx = src.find("dp.include_router(legacy_router)")
        fallback_idx = src.find("dp.include_router(fallback_router)")
        assert legacy_idx != -1 and fallback_idx != -1
        assert fallback_idx == includes[-1], (
            "fallback_router must be the very last registered router")
        assert legacy_idx == includes[-2], (
            "legacy_router must be the last business router (before the "
            "terminal fallback guard)")
        assert legacy_idx != -1 and legacy_idx == includes[-2], (
            "dp.include_router(legacy_router) must be the LAST include_router call"
        )

    @pytest.mark.asyncio
    async def test_P67_legacy_callback_handler_answers_retirement_message(self, mock_callback):
        """P67: handle_legacy_callback answers the press and sends a NEW
        message containing 'لم تعد متاحة' (the friendly retirement
        notice). The press should NOT be silently dropped (which would
        leave the button spinning on the user's side).

        [PHASE_12] sms_main لم يعد زراً متقاعداً — الميزة حية مجدداً
        (modules/sms/)؛ الاختبار يقود البروكسي حصراً الآن."""
        from handlers.legacy_buttons import handle_legacy_callback
        # Pretend the user pressed an old proxy_main button.
        mock_callback.data = "proxy_main"
        await handle_legacy_callback(mock_callback)
        # callback.answer() must be called to clear the spinner.
        mock_callback.answer.assert_awaited_once()
        # A new message must be sent with the retirement notice.
        mock_callback.message.answer.assert_awaited_once()
        sent_text = mock_callback.message.answer.await_args.args[0]
        assert "لم تعد متاحة" in sent_text, (
            f"retirement notice missing — got: {sent_text!r}"
        )
        assert "البروكسي" in sent_text, (
            f"service name 'البروكسي' missing for proxy_main callback — got: {sent_text!r}"
        )

    @pytest.mark.asyncio
    async def test_P68_legacy_callback_handler_proxy_admin_button(self, mock_callback):
        """P68: an admin-menu proxy button (admin_menu:proxy_admin_main)
        also routes through the legacy handler and shows 'البروكسي' as
        the service name (this was previously manage_settings-gated;
        the gated handler is gone, so we just show the retirement
        notice)."""
        from handlers.legacy_buttons import handle_legacy_callback
        mock_callback.data = "admin_menu:proxy_admin_main"
        await handle_legacy_callback(mock_callback)
        mock_callback.answer.assert_awaited_once()
        mock_callback.message.answer.assert_awaited_once()
        sent_text = mock_callback.message.answer.await_args.args[0]
        assert "لم تعد متاحة" in sent_text
        assert "البروكسي" in sent_text

    @pytest.mark.asyncio
    async def test_P69_adminmiddleware_rejects_proxyc_inline_with_switch_pm(self):
        """P69: an inline query with prefix 'proxyc:' is now explicitly
        rejected by AdminMiddleware — the answer() call on the inline
        query must include a switch_pm_text so the user sees a friendly
        'هذه الخدمة لم تعد متاحة' button at the top of the (empty)
        inline results panel, instead of just empty results."""
        from unittest.mock import AsyncMock
        from aiogram.types import Update
        from middlewares.auth import AdminMiddleware
        from database.constants import UserRole

        # Build a fake Update with an inline_query. We use spec=Update so
        # that isinstance(event, Update) returns True inside the
        # middleware (otherwise the inline branch is never taken).
        inline_q = MagicMock()
        inline_q.query = "proxyc:US"
        inline_q.from_user.id = 999
        inline_q.answer = AsyncMock()
        update = MagicMock(spec=Update)
        update.inline_query = inline_q
        update.callback_query = None
        update.message = None
        update.edited_message = None

        user = MagicMock()
        user.telegram_id = 999
        user.role = UserRole.USER

        data = {"user": user, "bot": MagicMock()}

        async def _next(event, data):
            # If we get here, AdminMiddleware let the inline query through
            # — which it should NOT for proxyc: in Phase 6.
            raise AssertionError(
                "AdminMiddleware should NOT pass proxyc: through to the next handler"
            )

        mw = AdminMiddleware()
        await mw(_next, update, data)
        # AdminMiddleware must have called inline_q.answer with switch_pm_text.
        inline_q.answer.assert_awaited_once()
        kwargs = inline_q.answer.await_args.kwargs
        assert "switch_pm_text" in kwargs, (
            "AdminMiddleware must include switch_pm_text in the inline rejection"
        )
        assert "لم تعد متاحة" in kwargs["switch_pm_text"], (
            f"switch_pm_text missing the retirement phrase — got: "
            f"{kwargs['switch_pm_text']!r}"
        )

    def test_P70_legacy_prefixes_in_permission_map_are_public(self):
        """P70: all Proxy legacy callback prefixes are registered
        with value None (= PUBLIC) in PREFIX_PERMISSION_MAP so they
        pass AdminMiddleware and reach handlers/legacy_buttons.py.

        v2.0 (October 2026): the map now uses catch-all prefix entries
        (e.g. ``'admin_menu:proxy_admin_'``) instead of listing every
        specific callback. We verify the behavior via
        get_permission_for_callback(), which uses longest-prefix matching.

        [PHASE_12] the SMS legacy entries were REPLACED by the live
        feature's real map (user-facing sms_* PUBLIC for the live routers;
        sms_admin_* gated by manage_settings/view_stats per the source
        map) — asserted separately at the bottom."""
        from services.permission_service import PermissionService
        svc = PermissionService()
        m = PermissionService.PREFIX_PERMISSION_MAP
        # Catch-all prefix entries that MUST be present and PUBLIC (None).
        catch_all_prefixes = [
            'proxy_main',
            'proxy:',                     # ProxyMainCallback
            'proxy_buy:',                 # ProxyBuyCallback
            'proxy_act:',                 # ProxyActionCallback
            'proxy_pg:',                  # ProxyPageCallback
            'proxyc:',
            'proxyi:',
            'admin_menu:proxy_admin_',    # catches all proxy_admin_* (paginated)
        ]
        for prefix in catch_all_prefixes:
            assert prefix in m, f"missing legacy catch-all prefix in map: {prefix!r}"
            assert m[prefix] is None, (
                f"legacy prefix {prefix!r} must map to None (PUBLIC), "
                f"got {m[prefix]!r}"
            )
        # Spot-check: specific legacy callbacks that should resolve to None
        # via the catch-all prefix entries.
        legacy_callbacks = [
            'admin_menu:proxy_admin_main', 'admin_menu:proxy_admin_all_prev',
            'admin_menu:proxy_admin_all_next', 'admin_menu:proxy_admin_stats',
        ]
        for cb in legacy_callbacks:
            perm = svc.get_permission_for_callback(cb)
            assert perm is None, (
                f"legacy callback {cb!r} should resolve to None (PUBLIC), "
                f"got {perm!r}"
            )
        # [PHASE_12] خريطة الميزة الحية: مداخل المستخدم عامة + الأدمن محكوم
        for user_prefix in ('sms_main', 'sms_history', 'sms_prov:', 'sms_ord:',
                            'sms_pick_ctr|', 'sms_back_to_countries|',
                            'smsprice|', 'sms_countries|', 'sms_confirm_purchase',
                            'sms_refresh|', 'sms_resend|', 'sms_cancel|'):
            assert svc.get_permission_for_callback(user_prefix) is None, (
                f"live SMS user entry {user_prefix!r} must be PUBLIC"
            )
        for admin_cb, perm_name in (
            ('sms_admin_main', 'manage_settings'),
            ('sms_admin_enable', 'manage_settings'),
            ('sms_admin_disable', 'manage_settings'),
            ('sms_admin_set_markup', 'manage_settings'),
            ('sms_admin_set_threshold', 'manage_settings'),
            ('sms_admin_stats', 'view_stats'),
        ):
            assert svc.get_permission_for_callback(admin_cb) == perm_name, (
                f"live SMS admin entry {admin_cb!r} must be {perm_name!r}"
            )

    def test_P71_legacy_admin_buttons_no_longer_require_admin_perm(self):
        """P71: the previous 'manage_settings' / 'view_stats' / 'adm_main'
        permission gates for RETIRED-SERVICE admin buttons are removed —
        they are now PUBLIC (None). This is intentional (the gated handlers
        are gone, only legacy_buttons.py catches them, and that router
        is a no-op).

        v2.0 (October 2026): the map now uses catch-all prefix entries
        (e.g. ``'admin_menu:proxy_admin_'``) instead of listing every
        specific callback. We verify the behavior via
        get_permission_for_callback(), which uses longest-prefix matching.

        [PHASE_12] the sms_admin_* buttons are NO LONGER retired — the live
        feature's admin panel is permission-gated again (manage_settings /
        view_stats, per the source map)."""
        from services.permission_service import PermissionService
        svc = PermissionService()
        # Specific legacy admin callbacks that were previously admin-gated
        # and must now resolve to None (PUBLIC) via the catch-all prefix
        # entries in the map.
        previously_admin_callbacks = [
            'admin_menu:proxy_admin_main', 'admin_menu:proxy_admin_stats',
            'admin_menu:proxy_admin_set_markup',
            'admin_menu:proxy_admin_set_fee',
            'admin_menu:proxy_admin_set_threshold',
            'admin_menu:proxy_admin_set_api_key',
            'admin_menu:proxy_admin_toggle',
            'admin_menu:proxy_admin_all_proxies',
            'admin_menu:proxy_admin_all_prev',
            'admin_menu:proxy_admin_all_next',
        ]
        for cb in previously_admin_callbacks:
            perm = svc.get_permission_for_callback(cb)
            assert perm is None, (
                f"{cb!r} should resolve to None (PUBLIC) — was previously "
                f"admin-gated; got {perm!r}"
            )
        # [PHASE_12] مداخل أدمن SMS الحية محكومة بصلاحياتها الحقيقية
        for cb, expected in (
            ('sms_admin_main', 'manage_settings'),
            ('sms_admin_enable', 'manage_settings'),
            ('sms_admin_disable', 'manage_settings'),
            ('sms_admin_set_markup', 'manage_settings'),
            ('sms_admin_set_threshold', 'manage_settings'),
            ('sms_admin_stats', 'view_stats'),
        ):
            perm = svc.get_permission_for_callback(cb)
            assert perm == expected, (
                f"{cb!r} is a LIVE admin entry — expected {expected!r}, "
                f"got {perm!r}"
            )

    def test_P72_non_legacy_admin_perms_unchanged(self):
        """P72: the modification to the SMS/Proxy entries must NOT have
        accidentally downgraded other admin callbacks. Sample a few
        known-admin prefixes and verify they still require their
        permission."""
        from services.permission_service import PermissionService
        m = PermissionService.PREFIX_PERMISSION_MAP
        # Sanity checks — these are NOT legacy and MUST keep their perms.
        assert m['admin_menu:products'] == 'manage_products'
        assert m['admin_menu:orders'] == 'manage_orders'
        assert m['admin_menu:users'] == 'manage_users'
        # [phase-0.T0.14] admin_menu:settings moved manage_settings → manage_store
        # (ADMIN can now manage store settings; SUPER_ADMIN keeps manage_settings
        # for the DB panel only).
        assert m['admin_menu:settings'] == 'manage_store'
        assert m['admin_menu:stats'] == 'view_stats'
        assert m['adm_view_user_'] == 'manage_users'
        assert m['adm_main'] == 'adm_main' or m.get('admin_menu:main') == 'adm_main'
        assert m['confirm_broadcast'] == 'broadcast'
