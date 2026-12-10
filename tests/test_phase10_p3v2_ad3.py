"""
tests/test_phase10_p3v2_ad3.py — [PHASE_10.P3v2 / الموجة 5 / AD-3] زر سجل
التدقيق في اللوحة الرئيسية + ترقيم الشاشة (أمر V2 §6/AD-3 — يغلق AD-04).

معايير قبول AD-3 المغطاة:

  1) الزر يعمل من اللوحة: «📋 سجل العمليات» ظاهر لمن يملك view_audit_logs
     (SUPER_ADMIN وADMIN) ومخفي لغيرهم؛ يفتح شاشة adm_audit القائمة.
  2) الحارسان أخضران: زر قاعدة البيانات يبقى آخر زر قبل العودة
     (TestKeyboardWiring) ومقاطع admin_menu: كما هي (LIVE_ADMIN_SECTIONS —
     زر التدقيق كولباك نصي قائم مثل admin_db_open).
  3) الترقيم يعمل مع 100 سجل وهمي: 20/صفحة = 5 صفحات، تنقل سابق/تالي
     بنمط adm_ords (adm_audit_p{page})، الصفحة الأخيرة بلا «تالي».
  4) الصلاحية: غير المصرَّح مرفوض داخل معالج الترقيم نفسه + تسجيل
     البادئة adm_audit_p في خريطة الصلاحيات (الخط الأحمر 12).
"""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

from database.manager import db_manager
from database.models import AuditLog


# ── أحداث مزيفة ─────────────────────────────────────────────────────────────

class _FakeMessage:
    def __init__(self):
        self.sent: list = []

    async def answer(self, text, reply_markup=None, parse_mode=None):
        self.sent.append((text, reply_markup))

    async def edit_text(self, text, reply_markup=None, parse_mode=None):
        self.sent.append((text, reply_markup))


class _FakeCallback:
    def __init__(self, data: str = ""):
        self.data = data
        self.message = _FakeMessage()
        self.answered: list = []

    async def answer(self, text=None, show_alert=False):
        self.answered.append(text)


def _admin(role="SUPER_ADMIN"):
    return SimpleNamespace(telegram_id=555, role=role, language="ar")


def _buttons(kb):
    return [(b.text, b.callback_data)
            for row in kb.inline_keyboard for b in row]


async def _seed_audit_logs(count: int = 100) -> None:
    """سجلات تدقيق وهمية — الأحدث أخيراً (الترتيب التصاعدي الطبيعي)."""
    async with db_manager.get_session() as session:
        base = datetime(2026, 11, 25, 12, 0, 0, tzinfo=timezone.utc)
        for i in range(count):
            session.add(AuditLog(
                admin_id=555, action=f"ACTION_{i:03d}",
                target_type="Test", target_id=str(i),
                details=f"سجل وهمي رقم {i}",
                created_at=base.fromtimestamp(
                    base.timestamp() + i * 60, tz=timezone.utc)))
        await session.commit()


# ═════════════════════════════════════════════════════════════════════════════
# معيار 1+2 — الزر في اللوحة والحارسان
# ═════════════════════════════════════════════════════════════════════════════

class TestAuditButtonInMainPanel:

    def test_button_visible_for_audit_roles(self):
        from database.constants import UserRole
        from utils.keyboards import get_admin_main_menu
        from utils.translations import get_text

        for role in (UserRole.SUPER_ADMIN, UserRole.ADMIN):
            kb = get_admin_main_menu("ar", role)
            callbacks = [cb for _, cb in _buttons(kb)]
            assert "adm_audit" in callbacks, f"{role} يفقد زر سجل العمليات"
            # نص الزر من المفتاح المخصص (الشارة 📋):
            texts = [t for t, cb in _buttons(kb) if cb == "adm_audit"]
            assert texts == [get_text("adm_btn_audit", "ar")]

    def test_button_hidden_without_view_audit_logs(self):
        from database.constants import UserRole
        from utils.keyboards import get_admin_main_menu

        for role in (UserRole.OPERATOR, UserRole.SUPPORT, UserRole.USER):
            kb = get_admin_main_menu("ar", role)
            callbacks = [cb for _, cb in _buttons(kb)]
            assert "adm_audit" not in callbacks, f"{role} لا يملك view_audit_logs"

    def test_db_button_still_last_before_back(self):
        """حارس TestKeyboardWiring: الأكثر امتيازاً (قاعدة البيانات) يبقى
        آخر زر قبل صف العودة — زر التدقيق قبله مباشرة لا بعده."""
        from database.constants import UserRole
        from utils.keyboards import get_admin_main_menu

        kb = get_admin_main_menu("ar", UserRole.SUPER_ADMIN)
        flat = [cb for _, cb in _buttons(kb)]
        assert flat.index("admin_db_open") == len(flat) - 2, (
            f"زر قاعدة البيانات لم يعد الأخير قبل العودة: {flat}")
        assert flat.index("adm_audit") < flat.index("admin_db_open")

    def test_audit_button_is_plain_callback_not_admin_menu_action(self):
        """زر التدقيق كولباك نصي قائم (adm_audit) مثل admin_db_open — لا
        يضاف قسم admin_menu: جديداً فتبقى LIVE_ADMIN_SECTIONS كما هي
        (الحارس الأخضر يثبت ذلك في بطاريته)."""
        from database.constants import UserRole
        from utils.keyboards import get_admin_main_menu

        kb = get_admin_main_menu("ar", UserRole.SUPER_ADMIN)
        audit_cbs = [cb for _, cb in _buttons(kb)
                     if cb.startswith("admin_menu:audit")]
        assert not audit_cbs, "استخدم AdminMenuCallback(action='audit') — انحراف عن النمط المقرر"


# ═════════════════════════════════════════════════════════════════════════════
# معيار 3 — الترقيم مع 100 سجل وهمي
# ═════════════════════════════════════════════════════════════════════════════

class TestAuditPagination:

    async def test_first_page_of_100_logs(self):
        from modules.admin.handlers import admin_audit as audit

        await _seed_audit_logs(100)
        cb = _FakeCallback("adm_audit")
        await audit.admin_audit_logs_main(cb, _admin())

        assert cb.message.sent, "الشاشة لم تفتح"
        text, kb = cb.message.sent[0]
        # العنوان يحمل الإجمالي والصفحة: 100 عملية · صفحة 1/5
        assert "100" in text and "1/5" in text
        # 20 إدخالاً (20 زر 🔹 لكل سجل):
        assert text.count("🔹") == audit.AUDIT_PAGE_SIZE == 20
        btns = _buttons(kb)
        assert ("التالي ➡️", "adm_audit_p1") in btns
        assert ("⬅️ السابق", "adm_audit_p0") not in btns  # لا سابق في الأولى
        # أحدث سجل أولاً (ترتيب تنازلي):
        assert "ACTION_099" in text

    async def test_last_page_has_prev_only(self):
        from modules.admin.handlers import admin_audit as audit

        await _seed_audit_logs(100)
        cb = _FakeCallback("adm_audit_p4")
        await audit.admin_audit_logs_page(cb, _admin())

        text, kb = cb.message.sent[0]
        assert "5/5" in text
        btns = _buttons(kb)
        assert ("⬅️ السابق", "adm_audit_p3") in btns
        assert all("التالي" not in t for t, _ in btns)

    async def test_middle_page_navigation(self):
        from modules.admin.handlers import admin_audit as audit

        await _seed_audit_logs(100)
        cb = _FakeCallback("adm_audit_p2")
        await audit.admin_audit_logs_page(cb, _admin())
        text, kb = cb.message.sent[0]
        assert "3/5" in text
        btns = _buttons(kb)
        assert ("⬅️ السابق", "adm_audit_p1") in btns
        assert ("التالي ➡️", "adm_audit_p3") in btns

    async def test_oversized_page_clamps_to_last(self):
        from modules.admin.handlers import admin_audit as audit

        await _seed_audit_logs(25)  # صفحتان: 20 + 5
        cb = _FakeCallback("adm_audit_p99")
        await audit.admin_audit_logs_page(cb, _admin())
        text, _kb = cb.message.sent[0]
        assert "2/2" in text
        assert text.count("🔹") == 5

    async def test_empty_logs_message(self):
        from modules.admin.handlers import admin_audit as audit

        cb = _FakeCallback("adm_audit")
        await audit.admin_audit_logs_main(cb, _admin())
        assert cb.message.sent
        assert "لا توجد سجلات" in cb.message.sent[0][0]

    async def test_permission_denied_inside_page_handler(self):
        from modules.admin.handlers import admin_audit as audit
        from utils.translations import get_text

        await _seed_audit_logs(30)
        cb = _FakeCallback("adm_audit_p1")
        await audit.admin_audit_logs_page(cb, _admin(role="SUPPORT"))
        assert cb.answered and cb.answered[0] == get_text(
            "adm_audit_no_permission", "ar")
        assert not cb.message.sent, "غير المصرَّح لا يرى أي شاشة"


# ═════════════════════════════════════════════════════════════════════════════
# معيار 4 — تسجيل RBAC للبادئة الجديدة (الخط الأحمر 12)
# ═════════════════════════════════════════════════════════════════════════════

class TestAuditRbacRegistration:

    def test_adm_audit_p_prefix_registered_with_view_audit_logs(self):
        """فشل تسجيل البادئة = UNKNOWN_CALLBACK من الميدلوير قبل المعالج
        (درس S-01) — التسجيل بنفس صلاحية الشاشة."""
        from services.permission_service import permission_service

        assert permission_service.get_permission_for_callback(
            "adm_audit_p3") == "view_audit_logs"
        # الكولباك الأصلي كما كان:
        assert permission_service.get_permission_for_callback(
            "adm_audit") == "view_audit_logs"

    def test_routers_register_both_handlers(self):
        """المعالجان (الشاشة + الترقيم) مسجلان فعلاً بنص المصدر — نمط
        حارس S-01 (فحص نصي لا استدعاء مباشر يتجاوز الميدلوير)."""
        import re
        from pathlib import Path

        src = (Path(__file__).resolve().parent.parent /
               "modules/admin/handlers/admin_audit.py").read_text(
                   encoding="utf-8")
        assert re.search(
            r'F\.data == "adm_audit"\s*\)', src), "معالج الشاشة غير مسجل"
        assert re.search(
            r'F\.data\.startswith\("adm_audit_p"\)\s*\)', src), (
            "معالج ترقيم الصفحات غير مسجل")
