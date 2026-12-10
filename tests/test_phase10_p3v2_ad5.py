"""
tests/test_phase10_p3v2_ad5.py — [PHASE_10.P3v2 / الموجة 5 / AD-5] تأكيدات
الحذف والتدقيق (أمر V2 §6/AD-5 — يغلق AD-07 وAD-09/7 و11).

معايير قبول AD-5 المغطاة:

  1) حذف كوبون يتطلب ضغطة تأكيد ثانية ويسجل AuditLog (كان ينفذ من الضغطة
     الأولى بلا تأكيد وبلا سجل، و«ينجح» لمعرف غير موجود).
  2) مسح مخزون يعرض عدداً قبل التنفيذ (شاشة تأكيد بعدد العناصر التي
     ستُحذف — ثم التنفيذ بزر ثانٍ).
  3) toggle_coupon_status يمرر user.telegram_id (لا PK الداخلي user.id).
"""
from __future__ import annotations

from types import SimpleNamespace

from sqlalchemy import select

from database.manager import db_manager
from database.constants import CouponType, InventoryStatus
from database.models import Category, Coupon, InventoryItem, Product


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


def _admin(role="ADMIN"):
    return SimpleNamespace(telegram_id=777, role=role, language="ar",
                           id=42)  # PK داخلي مختلف عمداً عن telegram_id


def _buttons(kb):
    return [(b.text, b.callback_data)
            for row in kb.inline_keyboard for b in row]


async def _seed_coupon(code="SAVE10") -> int:
    async with db_manager.get_session() as session:
        coupon = Coupon(code=code, type=CouponType.PERCENT, value=10,
                        min_amount=0, max_uses=100, is_active=True)
        session.add(coupon)
        await session.commit()
        return coupon.id


async def _seed_inventory(count: int = 7) -> int:
    async with db_manager.get_session() as session:
        cat = Category(name="قسم")
        session.add(cat)
        await session.flush()
        product = Product(category_id=cat.id, name="بطاقة", price_usd=100,
                          stock_quantity=-1, is_inventory_managed=True)
        session.add(product)
        await session.flush()
        for i in range(count):
            session.add(InventoryItem(
                product_id=product.id, item_data=f"CODE-{i}",
                status=InventoryStatus.AVAILABLE))
        await session.commit()
        return product.id


# ═════════════════════════════════════════════════════════════════════════════
# معيار 1 — حذف الكوبون: تأكيد ثانٍ + AuditLog
# ═════════════════════════════════════════════════════════════════════════════

class TestCouponDeleteConfirmation:

    async def test_first_press_shows_confirmation_and_deletes_nothing(self):
        from modules.admin.handlers import admin_coupons as coupons

        coupon_id = await _seed_coupon("FIRST10")
        cb = _FakeCallback(f"adm_coup_del_{coupon_id}_0")
        await coupons.admin_coupon_delete(cb, _admin())

        # شاشة تأكيد ظهرت:
        assert cb.message.sent, "لم تظهر شاشة التأكيد"
        text, kb = cb.message.sent[0]
        assert "FIRST10" in text and "متأكد" in text
        btns = _buttons(kb)
        assert any(cd == f"adm_coup_delconf_{coupon_id}_0"
                   for _, cd in btns), "زر التأكيد الثاني غائب"
        assert any(cd == "adm_coup_list_0" for _, cd in btns)

        # ولا شيء حُذف بعد الضغطة الأولى:
        async with db_manager.get_session() as session:
            still = (await session.execute(
                select(Coupon).where(Coupon.id == coupon_id))).scalar_one()
            assert still is not None

    async def test_second_press_deletes_and_writes_auditlog(self):
        from modules.admin.handlers import admin_coupons as coupons
        from database.models import AuditLog

        coupon_id = await _seed_coupon("SECOND10")
        cb = _FakeCallback(f"adm_coup_delconf_{coupon_id}_0")
        await coupons.admin_coupon_delete_execute(cb, _admin())

        assert cb.answered and "بنجاح" in (cb.answered[0] or "")
        async with db_manager.get_session() as session:
            gone = (await session.execute(
                select(Coupon).where(Coupon.id == coupon_id))).scalar_one_or_none()
            assert gone is None, "الكوبون لم يُحذف بعد التأكيد"
            audit = (await session.execute(
                select(AuditLog).where(
                    AuditLog.action == "DELETE_COUPON"))).scalars().all()
        assert audit, "لا AuditLog لحذف الكوبون"
        assert audit[-1].admin_id == 777, (
            f"المسجل {audit[-1].admin_id} — يجب أن يكون telegram_id (777)")
        assert "SECOND10" in (audit[-1].details or "")

    async def test_missing_coupon_returns_false_no_audit(self):
        from database.models import AuditLog

        ok = await db_manager.delete_coupon(999999, admin_id=777)
        assert ok is False, "حذف معرف غير موجود كان يعيد True (نجاح وهمي)"
        async with db_manager.get_session() as session:
            audits = (await session.execute(
                select(AuditLog).where(
                    AuditLog.action == "DELETE_COUPON"))).scalars().all()
        assert not audits


# ═════════════════════════════════════════════════════════════════════════════
# معيار 2 — مسح المخزون: عدد قبل التنفيذ + تنفيذ بزر ثانٍ
# ═════════════════════════════════════════════════════════════════════════════

class TestInventoryClearConfirmation:

    async def test_clear_shows_count_and_requires_confirmation(self):
        from modules.admin.handlers import admin_inventory as inv
        from utils.callback_factories import InventoryCallback

        product_id = await _seed_inventory(7)
        cb = _FakeCallback()
        await inv.admin_inventory_clear(
            cb, InventoryCallback(action="clear", product_id=product_id),
            _admin())

        assert cb.message.sent, "شاشة تأكيد المسح لم تظهر"
        text, kb = cb.message.sent[0]
        assert "7" in text, "عدد العناصر التي ستُحذف غائب عن التأكيد"
        btns = _buttons(kb)
        assert (f"inv_clear_conf_{product_id}" in [cd for _, cd in btns])

        # لا شيء حُذف بعد الضغطة الأولى:
        async with db_manager.get_session() as session:
            remaining = (await session.execute(
                select(InventoryItem).where(
                    InventoryItem.product_id == product_id))).scalars().all()
        assert len(remaining) == 7

    async def test_confirmed_clear_deletes_and_notifies_count(self):
        from modules.admin.handlers import admin_inventory as inv

        product_id = await _seed_inventory(5)
        cb = _FakeCallback(f"inv_clear_conf_{product_id}")
        await inv.admin_inventory_clear_execute(cb, _admin())

        assert cb.answered and "5" in (cb.answered[0] or "")
        async with db_manager.get_session() as session:
            remaining = (await session.execute(
                select(InventoryItem).where(
                    InventoryItem.product_id == product_id))).scalars().all()
        assert remaining == []

    async def test_count_available_inventory_service(self):
        from services.catalog_service import catalog_service

        product_id = await _seed_inventory(3)
        assert await catalog_service.count_available_inventory(
            product_id) == 3


# ═════════════════════════════════════════════════════════════════════════════
# معيار 3 — toggle يمرر telegram_id لا PK
# ═════════════════════════════════════════════════════════════════════════════

class TestToggleUsesTelegramId:

    async def test_toggle_passes_telegram_id_not_pk(self, monkeypatch):
        from modules.admin.handlers import admin_coupons as coupons
        from services.coupon_service import coupon_service as svc_instance

        captured: list[int] = []

        async def fake_toggle(coupon_id, admin_id):
            captured.append(admin_id)
            return True, "active"

        monkeypatch.setattr(svc_instance, "toggle_coupon_status", fake_toggle)

        coupon_id = await _seed_coupon("TOG10")
        cb = _FakeCallback(f"adm_coup_tog_{coupon_id}_0")
        await coupons.admin_coupon_toggle(cb, _admin())

        assert captured == [777], (
            f"المارَّر {captured} — يجب أن يكون telegram_id (777) لا PK (42)")


# ═════════════════════════════════════════════════════════════════════════════
# تسجيل RBAC للبادئتين الجديدتين (الخط الأحمر 12)
# ═════════════════════════════════════════════════════════════════════════════

class TestAd5RbacRegistration:

    def test_new_prefixes_registered(self):
        from services.permission_service import permission_service

        assert permission_service.get_permission_for_callback(
            "adm_coup_delconf_5_0") == "manage_coupons"
        assert permission_service.get_permission_for_callback(
            "inv_clear_conf_9") == "manage_products"
