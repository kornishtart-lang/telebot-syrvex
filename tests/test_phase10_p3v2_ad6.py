"""
tests/test_phase10_p3v2_ad6.py — [PHASE_10.P3v2 / الموجة 5 / AD-6] سير عمل
الطلبات اليدوية (أمر V2 §6/AD-6 — يغلق AD-06).

معايير قبول AD-6 المغطاة:
  1) موافقة على طلب → زبونه يعلم (مغطى ومثبت في اختبارات F2-ج: إشعار
     COMPLETED ببيانات التسليم + إشعار PAID عند تأكيد الدفع — هنا نثبت
     التغطية موجودة بالاسم).
  2) تنظيف جماعي → كل متأثر أُشعر وسُجل operator_id (الأداة الموحدة:
     لوحة قاعدة البيانات — معاينة+تأكيد ثم إشعار كل زبون خارج المعاملة).
  3) توحيد الأداتين (قرار تنفيذي موثق): زر لوحة الطلبات يوجّه للأداة
     الموحدة ولا يلغي شيئاً بنفسه (كان تنفيذاً فورياً بلا معاينة ولا
     إشعار ولا operator_id — أداتان متعارضتان).
  4) سير NEW يبقى مع توثيق (قرار المشغل 6 بالتوصية): الأزرار القائمة
     (تأكيد الدفع/إلغاء) تعمل كما هي — لا حذف منطق قائم.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from sqlalchemy import select

from database.constants import OrderStatus
from database.manager import db_manager
from database.models import Order, User


# ── أدوات ────────────────────────────────────────────────────────────────────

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
        self.bot = SimpleNamespace(name="FakeBot")
        self.from_user = SimpleNamespace(id=4242)

    async def answer(self, text=None, show_alert=False):
        self.answered.append(text)


def _admin(role="SUPER_ADMIN"):
    return SimpleNamespace(telegram_id=4242, role=role, language="ar")


async def _seed_stuck(languages=("en", "ar")) -> list[int]:
    """طلبات عالقة (PENDING/NEW >45 يوماً) لزبونين بلغتين مختلفتين."""
    async with db_manager.get_session() as session:
        ids = []
        for i, lang in enumerate(languages, start=1):
            session.add(User(telegram_id=100 + i, balance=0, language=lang))
        await session.flush()
        old = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=45)
        for i, lang in enumerate(languages, start=1):
            order = Order(
                user_id=100 + i, price_usd=100 + i,
                status=(OrderStatus.PENDING if i % 2 else OrderStatus.NEW),
                created_at=old)
            session.add(order)
            await session.flush()
            ids.append(order.id)
        await session.commit()
        return ids


# ═════════════════════════════════════════════════════════════════════════════
# معيار 2 — الأداة الموحدة: كل متأثر أُشعر وسُجل operator_id
# ═════════════════════════════════════════════════════════════════════════════

class TestUnifiedCleanupNotifiesAndRecords:

    async def test_db_panel_cleanup_notifies_every_affected_customer(
            self, monkeypatch):
        """لوحة قاعدة البيانات: التنفيذ ← إشعار CANCELED لكل زبون بلغته
        + operator_id مسجل على كل طلب (معيار القبول الحرفي)."""
        from modules.admin.handlers import admin_database as admin_db

        await _seed_stuck(("en", "ar"))

        captured: list[dict] = []

        async def fake_notify(bot, user_id, order_id, status,
                              details=None, user_lang="ar", **kw):
            captured.append({
                "user_id": user_id, "order_id": order_id,
                "status": status, "details": details, "lang": user_lang})

        from services.notifications._service import NotificationService
        monkeypatch.setattr(NotificationService, "notify_order_status_change",
                            staticmethod(fake_notify))

        cb = _FakeCallback("admin_db_stuck_confirm")
        await admin_db.db_stuck_execute(cb, _admin())

        # كل متأثر أُشعر (زبونان بلغتين):
        assert len(captured) == 2, f"المُشعَرون: {captured}"
        by_user = {c["user_id"]: c for c in captured}
        assert set(by_user) == {101, 102}
        assert by_user[101]["status"] == "CANCELED"
        assert by_user[101]["lang"] == "en"
        assert by_user[102]["lang"] == "ar"
        # السبب بلغة الزبون في تفاصيل الإشعار:
        from utils.translations import get_text
        assert by_user[101]["details"] == get_text(
            "adm_db_stuck_reason", "en", days=30)
        assert by_user[102]["details"] == get_text(
            "adm_db_stuck_reason", "ar", days=30)

        # operator_id على كل طلب ملغى (من from_user.id للمعالج = 4242):
        async with db_manager.get_session() as session:
            orders = (await session.execute(select(Order))).scalars().all()
        assert orders and all(o.operator_id == 4242 for o in orders)
        assert all(o.status == OrderStatus.CANCELLED for o in orders)

    async def test_notification_failure_does_not_break_cleanup(
            self, monkeypatch):
        """فشل إشعار واحد لا يوقف الباقي ولا يفشل التنظيف (كل زبون
        مستقل — نمط fail-open للإشعارات)."""
        from modules.admin.handlers import admin_database as admin_db

        await _seed_stuck(("en", "ar"))

        calls: list[int] = []

        async def flaky_notify(bot, user_id, order_id, status,
                               details=None, user_lang="ar", **kw):
            calls.append(user_id)
            if user_id == 101:
                raise RuntimeError("telegram flood")

        from services.notifications._service import NotificationService
        monkeypatch.setattr(NotificationService, "notify_order_status_change",
                            staticmethod(flaky_notify))

        cb = _FakeCallback("admin_db_stuck_confirm")
        await admin_db.db_stuck_execute(cb, _admin())

        assert sorted(calls) == [101, 102], "الزبون الثاني لم يُشعر بعد فشل الأول"
        assert cb.message.sent, "شاشة النتيجة لم تظهر رغم نجاح التنظيف"


# ═════════════════════════════════════════════════════════════════════════════
# معيار 3 — توحيد الأداتين: زر لوحة الطلبات يوجّه ولا ينفذ
# ═════════════════════════════════════════════════════════════════════════════

class TestOrdersPanelToolRedirects:

    async def test_orders_panel_cleanup_button_redirects_only(self):
        """الزر يعرض شاشة توجيه (عدد الطلبات العالقة بالدلالة الموحدة
        30 يوماً + المسار) ولا يلغي أي طلب."""
        from modules.admin.handlers import admin_orders as aord

        await _seed_stuck(("en", "ar"))

        cb = _FakeCallback("adm_cleanup_stuck_orders")
        await aord.admin_cleanup_stuck_orders(cb, _admin(role="ADMIN"))

        assert cb.message.sent, "شاشة التوجيه لم تظهر"
        text, kb = cb.message.sent[0]
        assert "قاعدة البيانات" in text and "2" in text
        # لا تنفيذ: كل الطلبات كما هي:
        async with db_manager.get_session() as session:
            orders = (await session.execute(select(Order))).scalars().all()
        assert all(o.status in (OrderStatus.PENDING, OrderStatus.NEW)
                   for o in orders), "الأداة الموجَّهة ألغت طلبات — الانحياز مكسور"

    async def test_redirect_preview_uses_unified_30d_semantics(self):
        """عدد المعاينة بالدلالة الموحدة (PENDING+NEW>30) لا القديمة
        (NEW>7) — طلب PENDING عالق يُحتسب، وحديث لا يُحتسب."""
        from modules.admin.handlers import admin_orders as aord

        async with db_manager.get_session() as session:
            session.add(User(telegram_id=150, balance=0, language="ar"))
            await session.flush()
            old = datetime.now(timezone.utc).replace(
                tzinfo=None) - timedelta(days=45)
            recent = datetime.now(timezone.utc).replace(
                tzinfo=None) - timedelta(days=2)
            session.add(Order(user_id=150, price_usd=100,
                              status=OrderStatus.PENDING, created_at=old))
            session.add(Order(user_id=150, price_usd=200,
                              status=OrderStatus.NEW, created_at=recent))
            await session.commit()

        cb = _FakeCallback("adm_cleanup_stuck_orders")
        await aord.admin_cleanup_stuck_orders(cb, _admin(role="ADMIN"))
        text, _kb = cb.message.sent[0]
        assert "1" in text and "2" not in text.split("المؤهلة")[0]


# ═════════════════════════════════════════════════════════════════════════════
# معيار 1+4 — إشعارات الحسم القائمة مثبتة + سير NEW باقٍ
# ═════════════════════════════════════════════════════════════════════════════

class TestExistingVerdictNotificationsPinned:

    def test_f2_tests_cover_approve_and_mark_paid_notifications(self):
        """معيار القبول 1 («موافقة على طلب ← زبونه يعلم») مثبت باسمه في
        اختبارات F2-ج — نتحقق من وجود الاختبارين حرفياً (لا إعادة كتابة)."""
        from pathlib import Path

        src = (Path(__file__).resolve().parent /
               "test_phase10_p3v2_f2.py").read_text(encoding="utf-8")
        assert "test_mark_paid_notifies_customer" in src
        assert "test_approve_notifies_completed_with_delivery" in src

    async def test_new_order_buttons_still_wired(self):
        """معيار القبول 4 (قرار المشغل 6): أزرار سير NEW (تأكيد الدفع +
        الإلغاء) باقية تعمل — لا حذف منطق قائم (الإبقاء مع التوثيق)."""
        from pathlib import Path
        import re

        src = (Path(__file__).resolve().parent.parent /
               "modules/admin/handlers/admin_orders.py").read_text(
                   encoding="utf-8")
        assert re.search(
            r'F\.data\.startswith\("adm_ord_confirm_pay_"\)', src), (
            "معالج تأكيد دفع NEW مفقود — سير NEW مكسور")
        assert re.search(
            r'F\.data\.startswith\("adm_ord_cancel_"\)', src), (
            "معالج إلغاء NEW مفقود — سير NEW مكسور")
        # والزران يصدران من شاشة الطلب:
        assert "adm_ord_confirm_pay_" in src and "adm_ord_cancel_" in src
