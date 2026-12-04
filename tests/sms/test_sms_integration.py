"""tests/sms/test_sms_integration.py — [PHASE_12 / §7.1] اختبارات التكامل
الإلزامية الجديدة (خطة النقل §5 - المرحلة 7):

  1. تسجيل الراوترين في main.py قبل legacy_router.
  2. خريطة صلاحيات sms_admin_* (manage_settings / view_stats) + مداخل
     المستخدم عامة.
  3. خروج sms_main من legacy_buttons (الميزة حية).
  4. [PHASE_13] زر «أرقام مؤقتة» داخل شاشة المتجر (get_categories_keyboard)
     — لا القائمة الرئيسية؛ والدخول الإداري عبر جذر المزودين.
  5. الـ 13 مفتاحاً في locales (ar + en) وبقيم المصدر الحرفية.
  6. ترحيل 0010 نظيف (up ينشئ الجدول والنوع والفهارس / down يسقطهما /
     لا BEGIN-COMMIT داخل الملف — عرف ADR-0014).
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent

# ══════════════════════════════════════════════════════════════════════════════
# 1 — ترتيب تسجيل الراوترات في main.py (SMS قبل legacy)
# ══════════════════════════════════════════════════════════════════════════════

class TestRouterRegistration:
    """الراوتران مسجَّلان قبل legacy_router — راوتر legacy لا يلتقط إلا ما
    لم يطالب به أحد (عرفه المعلن)، فلو سُجّل SMS بعده لابتلع أزرار الميزة."""

    def test_sms_routers_registered_before_legacy(self):
        src = (ROOT / "main.py").read_text(encoding="utf-8")
        assert "from modules.sms.handlers import sms_user" in src
        assert "from modules.sms.handlers import sms_admin" in src
        assert "dp.include_router(sms_user.router)" in src
        assert "dp.include_router(sms_admin.router)" in src
        idx_sms = src.index("dp.include_router(sms_user.router)")
        idx_admin = src.index("dp.include_router(sms_admin.router)")
        idx_legacy = src.index("dp.include_router(legacy_router)")
        assert idx_sms < idx_legacy, "sms_user.router must be registered BEFORE legacy_router"
        assert idx_admin < idx_legacy, "sms_admin.router must be registered BEFORE legacy_router"

    def test_sms_routers_carry_live_handlers(self):
        """الراوتران الحيان يحملان معالجات فعلية (كولباك + inline)."""
        from modules.sms.handlers import sms_user, sms_admin
        assert sms_user.router is not None
        assert sms_admin.router is not None
        assert len(sms_user.router.callback_query.handlers) > 0
        assert len(sms_user.router.inline_query.handlers) > 0
        assert len(sms_user.router.chosen_inline_result.handlers) > 0
        assert len(sms_admin.router.callback_query.handlers) > 0
        assert len(sms_admin.router.message.handlers) > 0  # حالتا FSM (markup/threshold)


# ══════════════════════════════════════════════════════════════════════════════
# 2 — خريطة صلاحيات sms_admin_* + عمومية مداخل المستخدم
# ══════════════════════════════════════════════════════════════════════════════

class TestSmsPermissionMap:
    """الخريطة الحقيقية من المصدر (§4.3 بند 7) — لا قيم legacy بعد الآن."""

    ADMIN_MAP = {
        "sms_admin_main": "manage_settings",
        "sms_admin_enable": "manage_settings",
        "sms_admin_disable": "manage_settings",
        "sms_admin_set_markup": "manage_settings",
        "sms_admin_set_threshold": "manage_settings",
        "sms_admin_stats": "view_stats",
        # [PHASE_13 / §6.1 بند 7] مدخلا مفاتيح SMSPool (نمط adm_prov_keys)
        "sms_admin_keys": "manage_settings",
        "sms_admin_keys_rotate": "manage_settings",
    }

    USER_PUBLIC = [
        "sms_main", "sms_history",
        "sms_prov:smspool", "sms_ord:refresh:5",
        "sms_pick_ctr|1|2", "sms_back_to_countries|7",
        "smsprice|1|1", "sms_countries|1|Telegram",
        "sms_confirm_purchase", "sms_refresh|5",
        "sms_resend|5", "sms_cancel|5",
    ]

    def test_admin_entries_gated(self):
        from services.permission_service import permission_service
        for cb, perm in self.ADMIN_MAP.items():
            assert permission_service.get_permission_for_callback(cb) == perm, (
                f"{cb!r} must require {perm!r} (source map)"
            )

    def test_user_entries_public(self):
        from services.permission_service import permission_service
        for cb in self.USER_PUBLIC:
            assert permission_service.get_permission_for_callback(cb) is None, (
                f"user-facing {cb!r} must be PUBLIC (None)"
            )

    def test_middleware_browse_prefixes_carry_sms_list(self):
        """§4.3 بند 8: بادئات المستخدم في USER_BROWSE_PREFIXES (الوسيط)."""
        from middlewares.auth import AdminMiddleware
        prefixes = AdminMiddleware.USER_BROWSE_PREFIXES
        for p in ("smsprice|", "sms_countries|", "sms_confirm_purchase",
                  "sms_refresh|", "sms_cancel|", "sms_resend|",
                  "sms_history", "sms_main",
                  "sms_prov:", "sms_ord:",
                  "sms_pick_ctr|", "sms_back_to_countries|"):
            assert p in prefixes, f"USER_BROWSE_PREFIXES missing {p!r}"

    def test_inline_gate_carries_live_sms_prefixes(self):
        """بوابة الـ inline تحمل بادئتي البحث الحيتين (مكافئ تسجيل المصدر
        لبادئاته الحية proxyc:/proxyi: في البوابة نفسها).

        [PHASE_14] بادئة SMM (smm:) أُضيفت للصف (خطة PHASE_14 §4-8) —
        نُثبت وجود البادئتين SMS داخل الصف الجديد بدل الصف الحرفي القديم."""
        import inspect
        import middlewares.auth as auth_mod
        src = inspect.getsource(auth_mod.AdminMiddleware)
        assert '_KNOWN_INLINE_PREFIXES = ("sms:", "smsc:", "smm:")' in src


# ══════════════════════════════════════════════════════════════════════════════
# 3 — خروج أنماط SMS من legacy_buttons
# ══════════════════════════════════════════════════════════════════════════════

class TestLegacyButtonsSmsFree:
    """legacy_buttons لم يعد يلتقط أي كولباك SMS — الميزة حية."""

    def test_no_sms_pattern_in_legacy_router(self):
        import inspect
        import handlers.legacy_buttons as legacy
        src = inspect.getsource(legacy)
        patterns_region = src.split("LEGACY_CALLBACK_PATTERNS")[1]
        assert 'startswith("sms' not in patterns_region, (
            "legacy router must NOT claim any sms_* callback"
        )

    def test_proxy_patterns_kept(self):
        """أنماط البروكسي بقيت كما هي (البند 9: حذف أنماط SMS فقط)."""
        import handlers.legacy_buttons as legacy
        src = legacy.__doc__ or ""
        assert "proxy" in (src + str(legacy.LEGACY_CALLBACK_PATTERNS))


# ══════════════════════════════════════════════════════════════════════════════
# 4 — زر المتجر (PHASE_13 / عيب 3: انتقل من صف «حسابي» إلى شاشة المتجر)
# ══════════════════════════════════════════════════════════════════════════════

class TestMainMenuSmsButton:
    """[PHASE_13 / §6.1 بنود 4-6] حارس الموضع الجديد: الزر داخل كيبورد
    المتجر (get_categories_keyboard) لا القائمة الرئيسية، والدخول الإداري
    عبر جذر المزودين لا لوحة الأدمن."""

    def test_store_keyboard_carries_sms_button(self):
        from utils.keyboards import get_categories_keyboard
        from utils.translations import get_text
        kb = get_categories_keyboard([], "ar")
        # الصف الأول زر البحث (عقد CAT — البحث أولاً دائماً)
        assert [(b.text, b.callback_data) for b in kb.inline_keyboard[0]] == [
            (get_text("btn_search", "ar"), "search_open")
        ]
        # الصف الثاني «📱 أرقام مؤقتة» — صف كامل العرض بعد البحث وقبل الأقسام
        assert [(b.text, b.callback_data) for b in kb.inline_keyboard[1]] == [
            (get_text("btn_sms_numbers", "ar"), "sms_main")
        ]

    def test_sms_button_present_for_all_roles(self):
        from utils.keyboards import get_inline_main_menu, get_categories_keyboard
        for role in ("USER", "ADMIN", "SUPER_ADMIN"):
            markup = get_inline_main_menu(user_role=role, lang="ar", cart_count=0)
            all_cbs = [btn.callback_data for row in markup.inline_keyboard for btn in row]
            assert "sms_main" not in all_cbs, (
                f"role={role}: sms_main must NOT be in the main menu (PHASE_13 / U1)"
            )
        # كيبورد المتجر يحمل الزر (ar/en)
        for lang in ("ar", "en"):
            kb = get_categories_keyboard([], lang)
            cbs = [btn.callback_data for row in kb.inline_keyboard for btn in row]
            assert "sms_main" in cbs, f"lang={lang}: store keyboard missing sms_main"

    async def test_admin_panel_sms_section_button(self):
        from utils.keyboards import get_admin_main_menu
        from database.constants import UserRole
        from modules.admin.handlers.admin_providers import _providers_root_keyboard
        markup = get_admin_main_menu(lang="ar", user_role=UserRole.SUPER_ADMIN)
        all_cbs = [btn.callback_data for row in markup.inline_keyboard for btn in row]
        assert "sms_admin_main" not in all_cbs, (
            "SUPER_ADMIN must NOT see a separate sms button in the admin main menu "
            "(PHASE_13 / U4 — entry via the providers root only)"
        )
        # صف SMSPool داخل جذر المزودين — نفس اللوحة عبر مصنعة الكولباك
        # القائمة ([NAV-CAT v3.0 / المرحلة 5 — 5.10/P-08] admin=1 يفتح
        # sms_admin_main بدل الكولباك الحرفي المشترك).
        from utils.callback_factories import SmsProviderCallback
        root_kb = await _providers_root_keyboard("ar")
        flat = [btn.callback_data for row in root_kb.inline_keyboard for btn in row]
        expected = SmsProviderCallback(provider_id="smspool", admin=1).pack()
        assert expected in flat, (
            "providers root must carry the SMSPool row "
            f"({expected} — was the literal sms_admin_main)"
        )


# ══════════════════════════════════════════════════════════════════════════════
# 5 — الـ 13 مفتاحاً في locales بقيم المصدر الحرفية
# ══════════════════════════════════════════════════════════════════════════════

PLAN_13 = {
    "adm_sms_balance": ("رصيد SMSPool : <b>{balance}</b>",
                        "SMSPool Balance: <b>{balance}</b>"),
    "adm_sms_btn_disable": ("⏸ تعطيل القسم", "⏸ Disable Section"),
    "adm_sms_btn_enable": ("▶️ تفعيل القسم", "▶️ Enable Section"),
    "adm_sms_btn_markup": ("💰 تعديل هامش الربح", "💰 Edit Profit Margin"),
    "adm_sms_btn_stats": ("📊 تقارير SMS", "📊 SMS Reports"),
    "adm_sms_btn_threshold": ("🔔 حد تنبيه الرصيد", "🔔 Balance Alert Threshold"),
    "adm_sms_fixed_fee": ("رسوم ثابتة  : <b>{fee}$</b>",
                          "Fixed Fee      : <b>{fee}$</b>"),
    "adm_sms_multiplier": ("معامل الربح  : <b>×{mult}</b>",
                           "Profit Mult.   : <b>×{mult}</b>"),
    "adm_sms_status": ("الحالة      : {status}", "Status         : {status}"),
    "adm_sms_status_disabled": ("⏸ معطَّل", "⏸ Disabled"),
    "adm_sms_status_enabled": ("✅ مفعّل", "✅ Enabled"),
    "adm_sms_threshold": ("حد التنبيه   : <b>{threshold}$</b>",
                          "Alert Threshold: <b>{threshold}$</b>"),
    "sms_admin_main_title": ("⚙️ <b>إدارة قسم الأرقام المؤقتة</b>",
                             "⚙️ <b>SMS Numbers Management</b>"),
}


class TestLocalesThirteenKeys:
    def test_thirteen_keys_present_with_literal_values(self):
        ar = json.loads((ROOT / "utils/locales/ar.json").read_text(encoding="utf-8"))
        en = json.loads((ROOT / "utils/locales/en.json").read_text(encoding="utf-8"))
        for key, (ar_val, en_val) in PLAN_13.items():
            assert ar.get(key) == ar_val, f"ar.json {key!r} value drift"
            assert en.get(key) == en_val, f"en.json {key!r} value drift"

    def test_full_sms_key_parity_ar_en(self):
        ar = json.loads((ROOT / "utils/locales/ar.json").read_text(encoding="utf-8"))
        en = json.loads((ROOT / "utils/locales/en.json").read_text(encoding="utf-8"))
        assert set(ar) == set(en), "locale parity drift (ar vs en)"


# ══════════════════════════════════════════════════════════════════════════════
# 6 — ترحيل 0010 نظيف (up/down)
# ══════════════════════════════════════════════════════════════════════════════

class TestMigration0010Clean:
    UP = ROOT / "ops/db/migrations/0010_sms_orders.sql"
    DOWN = ROOT / "ops/db/migrations/0010_sms_orders.down.sql"

    def test_files_exist(self):
        assert self.UP.is_file() and self.DOWN.is_file()

    def test_up_creates_table_type_and_indexes(self):
        content = self.UP.read_text(encoding="utf-8")
        assert "CREATE TYPE smsorderstatus AS ENUM" in content
        # [HOTFIX-5] التغليف ببلوك DO لـ idempotency — CREATE TYPE لا يدعم IF NOT EXISTS
        assert "DO $$" in content
        assert "WHEN duplicate_object THEN NULL" in content
        assert "CREATE TABLE IF NOT EXISTS sms_orders" in content
        for idx in ("ix_sms_orders_user_id", "ix_sms_orders_smspool_order_id",
                    "ix_sms_orders_provider_order_id", "ix_sms_orders_status"):
            assert f"CREATE INDEX IF NOT EXISTS {idx}" in content
        assert "REFERENCES users(telegram_id)" in content

    def test_down_drops_table_and_type(self):
        content = self.DOWN.read_text(encoding="utf-8")
        assert "DROP TABLE IF EXISTS sms_orders CASCADE;" in content
        assert "DROP TYPE IF EXISTS smsorderstatus;" in content

    def test_no_transaction_statements_inside(self):
        """عرف ADR-0014: العدّاء يملك المعاملات — لا BEGIN/COMMIT في الملفات."""
        import re
        txn = re.compile(
            r"^\s*(BEGIN|COMMIT|START\s+TRANSACTION)(\s+(TRANSACTION|WORK))?\s*;\s*$",
            re.IGNORECASE)
        for path in (self.UP, self.DOWN):
            for line in path.read_text(encoding="utf-8").splitlines():
                assert not txn.match(line), f"{path.name}: transaction statement found"

    def test_orm_and_migration_column_names_match(self):
        """الأعمدة في الترحيل تطابق أسماء أعمدة الـ ORM حرفياً."""
        from modules.sms.models.sms_order import SmsOrder
        orm_cols = {c.name for c in SmsOrder.__table__.columns}
        content = self.UP.read_text(encoding="utf-8")
        import re
        # الأعمدة داخل كتلة CREATE TABLE فقط
        create_block = content.split("CREATE TABLE IF NOT EXISTS sms_orders")[1]
        create_block = create_block.split(");")[0]
        sql_cols = set()
        for line in create_block.splitlines():
            line = line.strip()
            if not line or line.startswith("--"):
                continue
            match = re.match(r"^([a-z_]+)\s+\w+", line)
            if match:
                sql_cols.add(match.group(1))
        assert orm_cols == sql_cols, (
            f"ORM/migration column drift: only-ORM={orm_cols - sql_cols} "
            f"only-SQL={sql_cols - orm_cols}"
        )
