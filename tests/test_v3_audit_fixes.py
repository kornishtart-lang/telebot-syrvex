"""
test_v3_audit_fixes.py — حارس إصلاحات تقرير التدقيق 02 (V3-N2→N10)
====================================================================

اختبارات مرجعية مركّزة لإصلاحات تدقيق NAV-CAT v3.0 (02-تقرير-التحقق-
من-التنفيذ §5) عدا V3-N1 (له ملفه الخاص test_rbac_guard_v3n1.py):
كل اختبار هنا يثبت أن العطل الموصوف بالتقرير لم يعد قائماً وأن الإصلاح
لا يتراجع بصمت في أي refactor مستقبلي.
"""

import re
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent


# ═════════════════════════════════════════════════════════════════════════════
# V3-N2 — وجهة زر [إلغاء] الصحيحة لكل سياق في لوحة المزود
# ═════════════════════════════════════════════════════════════════════════════

class TestN2CancelKeyboardDestinations:
    """كانت _cancel_keyboard تحشو aluu_keys دائماً — كل موضع استدعاء يمرر
    وجهته الآن (والوجهات المسجلة في RBAC أصلاً)."""

    def _cb_data(self, markup) -> str:
        return markup.inline_keyboard[0][0].callback_data

    def test_default_keys_rotation_destination(self):
        from modules.admin.handlers.admin_providers import _cancel_keyboard
        # تدوير المفاتيح: الوجهة الأصلية تبقى صحيحة (شاشة المفاتيح)
        assert self._cb_data(_cancel_keyboard("ar", "aluu")).startswith(
            "adm_prov:aluu_keys:aluu")

    def test_margin_default_destination_is_margins_screen(self):
        from modules.admin.handlers.admin_providers import _cancel_keyboard
        cb = self._cb_data(_cancel_keyboard("ar", "aluu",
                                            action="aluu_margins"))
        assert cb.startswith("adm_prov:aluu_margins:"), cb

    def test_margin_category_destination_is_categories_list(self):
        from modules.admin.handlers.admin_providers import _cancel_keyboard
        cb = self._cb_data(_cancel_keyboard("ar", "aluu",
                                            action="aluu_margin_categories"))
        assert cb.startswith("adm_prov:aluu_margin_categories:"), cb

    def test_pending_proof_destination_keeps_page(self):
        from modules.admin.handlers.admin_providers import _cancel_keyboard
        cb = self._cb_data(_cancel_keyboard("ar", "aluu",
                                            action="aluu_pending", page=3))
        assert cb.startswith("adm_prov:aluu_pending:aluu:3"), cb

    def test_call_sites_pass_explicit_action(self):
        """مواضع الاستدعاء الخمسة: مسارا المفاتيح (افتراضي aluu_keys — وجهته
        الأصلية الصحيحة) + ثلاثة تمرر وجهة صريحة — فحص نصي كنمط حارس ad3."""
        src = (PROJECT_ROOT / "modules/admin/handlers/admin_providers.py") \
            .read_text(encoding="utf-8")
        # الوجهات الصريحة الثلاث الجديدة (هوامش/أقسام هوامش/معلقون بصفحة)
        assert 'action="aluu_margins"' in src
        assert 'action="aluu_margin_categories"' in src
        assert 'action="aluu_pending"' in src
        # ومواضع الاستدعاء الكلية = 5 (لا رابع بوجهة ضمنية خاطئة)
        calls = re.findall(r"_cancel_keyboard\(", src)
        assert len(calls) == 6, (  # 5 استدعاءات + التعريف نفسه
            f"expected 5 call sites + def, got {len(calls)}")
        # الحشو الثابت داخل دالة الإلغاء نفسها يجب ألا يعود (الفحص على جسم
        # الدالة حصراً — زر aluu_keys في لوحة الجذر استخدام مشروع آخر):
        fn_idx = src.find("def _cancel_keyboard(")
        fn_end = src.find("\ndef ", fn_idx + 10)
        fn_end2 = src.find("\n@router", fn_idx)
        fn_body = src[fn_idx:min(x for x in (fn_end, fn_end2) if x != -1)]
        assert 'action="aluu_keys", provider_id=provider_id' not in fn_body, (
            "الحشو الثابت aluu_keys عاد داخل _cancel_keyboard (V3-N2)")


# ═════════════════════════════════════════════════════════════════════════════
# V3-N5 — الشاشات الفرعية الأربع تمسح الحالة (توقيع state)
# ═════════════════════════════════════════════════════════════════════════════

class TestN5SubScreensAcceptState:
    SUB_SCREENS = ("aluu_margins_view", "aluu_margin_categories_view",
                   "aluu_sync_view", "aluu_blocklist_view")

    @pytest.mark.parametrize("handler_name", SUB_SCREENS)
    def test_sub_screen_signature_has_state(self, handler_name: str):
        import inspect

        from modules.admin.handlers import admin_providers
        fn = getattr(admin_providers, handler_name)
        sig = inspect.signature(fn)
        assert "state" in sig.parameters, (
            f"{handler_name} بلا معامل state — سيناريو P-66 الصامت عاد")

    @pytest.mark.parametrize("handler_name", SUB_SCREENS)
    def test_source_clears_state_before_permission_check(self,
                                                         handler_name: str):
        """المسح قبل فحص الصلاحية (نمط V3-N2) — ترتيب أول ظهور للعلامتين
        داخل كتلة المعالج (من التعريف حتى المعالج/الديكوريتور التالي)."""
        src = (PROJECT_ROOT / "modules/admin/handlers/admin_providers.py") \
            .read_text(encoding="utf-8")
        def_idx = src.find(f"async def {handler_name}(")
        assert def_idx != -1, f"handler {handler_name} غير موجود"
        # نهاية الكتلة: أول ديكوريتور/تعريف تالٍ
        next_def = re.search(r"\n(@router|async def|def )", src[def_idx + 10:])
        block = src[def_idx:def_idx + 10 + (next_def.start() if next_def
                                            else 4000)]
        clear_pos = block.find("admin_cancel_clear(state)")
        perm_pos = block.find('has_permission(user.role, "manage_products")')
        assert clear_pos != -1 and perm_pos != -1, (
            f"{handler_name}: المسح أو الفحص غير موجودين")
        assert clear_pos < perm_pos, (
            f"{handler_name}: المسح يجب أن يسبق فحص الصلاحية (V3-N2/N5)")


# ═════════════════════════════════════════════════════════════════════════════
# V3-N3 — تهريب srv_name في منتقي دول SMS
# ═════════════════════════════════════════════════════════════════════════════

class TestN3EscapeServiceName:

    def test_country_picker_escapes_srv_name(self):
        """اسم مزود يحوي <b> يجب أن يُهرَّب قبل القالب HTML — الفحص نصي
        على الاستدعاء الفعلي داخل باني المحتوى."""
        src = (PROJECT_ROOT /
               "modules/sms/handlers/sms_user_keyboards.py") \
            .read_text(encoding="utf-8")
        m = re.search(
            r'sms_country_picker_title",\s*lang,\s*'
            r'srv_name=([^,]+),', src)
        assert m, "استدعاء sms_country_picker_title غير موجود"
        assert "esc(" in m.group(1), (
            f"srv_name غير مهرَّب: {m.group(1)!r} — حقن HTML محتمل (V3-N3)")

    def test_esc_function_escapes_markup(self):
        from utils.security import esc
        assert esc('<b>&"x') != '<b>&"x'


# ═════════════════════════════════════════════════════════════════════════════
# V3-N4 — مؤشر int في فرع rate-limit للاستعادة
# ═════════════════════════════════════════════════════════════════════════════

class TestN4RestoreRateLimitBranch:

    def test_rate_limit_branch_passes_int_index(self):
        """الفروع الثلاثة تمرر مؤشر int — لا اسم نسخة str (فحص سلوكي +
        سلبي: النمط القديم الخاطئ غائب)."""
        src = (PROJECT_ROOT /
               "modules/admin/handlers/admin_database.py") \
            .read_text(encoding="utf-8")
        calls = re.findall(
            r"_restore_card_keyboard\(\s*(?:lang|lg)\s*,\s*([^),]+)",
            src)
        assert len(calls) == 3, f"expected 3 call sites, got {calls}"
        for arg in calls:
            assert arg.strip().startswith("int("), (
                f"معامل ليس int(): {arg!r} — كولباك 66+ بايت (نقض P-54، V3-N4)")
        # النمط القديم الخاطئ حرفياً (اسم النسخة str):
        assert "_restore_card_keyboard(lg, artifact)" not in src

    def test_rate_limit_keyboard_bytes_within_limit(self):
        from modules.admin.handlers.admin_database import _restore_card_keyboard
        kb = _restore_card_keyboard("ar", 999)
        for row in kb.inline_keyboard:
            for btn in row:
                assert len(btn.callback_data.encode()) <= 64


# ═════════════════════════════════════════════════════════════════════════════
# V3-N7 — زر [رجوع] من بحث الطلب (back_code=8) وجهته adm_ords التام
# ═════════════════════════════════════════════════════════════════════════════

class TestN7SearchBackDestination:

    def test_back_destination_root_for_code_8(self):
        src = (PROJECT_ROOT / "modules/admin/handlers/admin_orders.py") \
            .read_text(encoding="utf-8")
        assert 'back_prefix == "adm_ords"' in src, (
            "شرط back_code=8 → الجذر التام غير موجود (V3-N7)")
        # ولا يُبنى «adm_ords_{page}» من مسار التفاصيل بعد الآن
        bad = re.search(r'callback_data=f"\{back_prefix\}_\{back_page\}"', src)
        assert not bad, "الوجهة المرقّمة من الجذر ما زالت تُبنى (V3-N7)"

    def test_no_handler_needed_for_root_page_pattern(self):
        """الوجهة المبنية للجذر يجب أن تكون مطابقة لمعالج قائم: «adm_ords»
        التام (F.data ==) — وليس نمطاً بلا معالج."""
        src = (PROJECT_ROOT / "modules/admin/handlers/admin_orders.py") \
            .read_text(encoding="utf-8")
        assert re.search(r'F\.data == "adm_ords"', src)


# ═════════════════════════════════════════════════════════════════════════════
# V3-N8 — منطق أداة قياس الأساس
# ═════════════════════════════════════════════════════════════════════════════

class TestN8BaselineMeasureTool:

    @staticmethod
    def _write_log(tmp_path, lines):
        p = tmp_path / "bot.log"
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return [p]

    def test_m2_journey_with_double_main_is_not_lost(self, tmp_path):
        """سيناريو المدقق حرفياً: [smm_main, smm_main, smm_view] برحلة
        مكتملة — كان ينتج صفر رحلات (i = j + 1 يُسقط الاستهلال التالي)."""
        from scripts.measure_navcat_baseline import measure
        logs = self._write_log(tmp_path, [
            "2026-12-01 10:00:00 - modules.smm - INFO - [NAV-CAT] screen=smm_main user=42",
            "2026-12-01 10:01:00 - modules.smm - INFO - [NAV-CAT] screen=smm_main user=42",
            "2026-12-01 10:02:00 - modules.smm - INFO - [NAV-CAT] screen=smm_view user=42",
        ])
        m2 = measure(logs)["measured"]["m2_clicks_smm_main_to_priced_card"]
        assert m2["reached_service_card"] == 1, m2
        assert m2["avg_clicks_to_priced_card"] == 1, m2
        # رحلة فارغة (smm_main→smm_main) = ناقصة تُحصى منفصلة
        assert m2["journeys_started"] == 2, m2

    def test_window_filter_excludes_stale_users_from_m1(self, tmp_path):
        """فلتر --window كان no-op حرفياً — مستخدم نشط قبل شهرين يجب ألا
        يدخل مقام M1 عند نافذة 14 يوماً."""
        from scripts.measure_navcat_baseline import measure
        logs = self._write_log(tmp_path, [
            "2026-10-01 10:00:00 - modules.smm - INFO - [NAV-CAT] screen=smm_main user=99",
            "2026-12-01 10:00:00 - modules.smm - INFO - [NAV-CAT] screen=smm_main user=42",
            "2026-12-01 10:05:00 - handlers.fallback_buttons - INFO - [F6/M-02] fallback: 'xx' user=42",
        ])
        m1 = measure(logs, window_days=14)["measured"][
            "m1_expired_per_active_user_per_week"]
        assert len(m1) == 1, f"أسبوع واحد فقط داخل النافذة: {m1}"
        (stats,) = m1.values()
        assert stats["active_users"] == 1, (
            f"user=99 (قبل شهرين) يجب ألا يدخل المقام: {stats}")
        assert stats["expired_msgs"] == 1
        assert stats["rate_per_active_user"] == 1.0


# ═════════════════════════════════════════════════════════════════════════════
# V3-N9 — لوحة «حسابي» النصية
# ═════════════════════════════════════════════════════════════════════════════

class TestN9TextAccountKeyboard:

    def test_text_account_path_has_reply_markup(self):
        src = (PROJECT_ROOT / "modules/users/handlers/user.py") \
            .read_text(encoding="utf-8")
        m = re.search(
            r"async def show_account\(.*?parse_mode=\"HTML\",\s*"
            r"reply_markup=", src, re.DOTALL)
        assert m, "مسار show_account النصي بلا reply_markup (V3-N9)"
        assert "get_my_account_keyboard" in m.group(0), (
            "لوحة حسابي النصية ليست نفس لوحة مسار الكولباك (V3-N9)")


# ═════════════════════════════════════════════════════════════════════════════
# V3-N10 — صفحة قائمة SMM المعلقة تُحفظ عبر شاشات التأكيد
# ═════════════════════════════════════════════════════════════════════════════

class TestN10SmmPendingPagePreserved:

    def test_action_buttons_carry_page(self):
        from modules.smm.handlers import smm_admin
        kb = smm_admin._pending_keyboard("ar", [(7,)], page=2, pages=5)
        flat = [b.callback_data for row in kb.inline_keyboard for b in row]
        complete = [c for c in flat if ":complete:" in c]
        refund = [c for c in flat if ":refund:" in c]
        assert complete and complete[0].endswith(":2"), complete
        assert refund and refund[0].endswith(":2"), refund

    def test_confirm_screens_use_current_page_not_zero(self):
        src = (PROJECT_ROOT / "modules/smm/handlers/smm_admin.py") \
            .read_text(encoding="utf-8")
        # لا زر إلغاء/تنفيذ يصلّب page=0 بعد الآن
        hardened = re.findall(
            r'action="page",\s*page=0', src)
        assert not hardened, f"أزرار تصلّب page=0 باقية: {hardened}"
        assert src.count("cur_page = max(0, int(callback_data.page or 0))") == 2

    def test_redraw_uses_callback_page(self):
        src = (PROJECT_ROOT / "modules/smm/handlers/smm_admin.py") \
            .read_text(encoding="utf-8")
        assert "_smm_redraw_pending(callback, 0, lang)" not in src, (
            "إعادة رسم مُصلَّبة على الصفحة 0 (V3-N10)")


# ═════════════════════════════════════════════════════════════════════════════
# V3-N6 — فاصل أسطر حقيقي في محرر اللائحة البيضاء
# ═════════════════════════════════════════════════════════════════════════════

class TestN6RealNewlineSeparator:

    def test_wl_body_joins_with_real_newline(self):
        src = (PROJECT_ROOT / "modules/admin/handlers/admin_providers.py") \
            .read_text(encoding="utf-8")
        # العطل كان سلاش-ان *حرفياً* في المصدر (سلاشان + n) والإصلاح
        # سلاش واحد + n — نمط regex للسلاش الحرفي يكتب \\n.
        assert re.search(r'body = "\\n"\.join\(rows_lines\)', src), (
            "الفاصل الحقيقي (سلاش+n) غير موجود (V3-N6)")
        assert re.search(r'body = "\\\\n"\.join\(rows_lines\)', src) is None, (
            "الفاصل الحرفي (سلاشان+n) عاد (V3-N6)")
