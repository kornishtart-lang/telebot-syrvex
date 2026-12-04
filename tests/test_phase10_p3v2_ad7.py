"""
tests/test_phase10_p3v2_ad7.py — [PHASE_10.P3v2 / الموجة 5 / AD-7] حزمة صلابة
الوحة (أمر V2 §6/AD-7 — يغلق AD-09 ببنوده 1→14؛ البند 11 أُغلق في AD-5).

معيار القبول: جرد آلي (grep/AST) يثبت زوال الأنماط المذكورة + اختبار لكل
بند أمني (الصلاحيات). البنود مغطاة:

  1)  فحوص الصلاحية المفقودة: إعادة تسمية قسم + وصفه · إضافة عناصر مخزون ·
      معالجات وسائل الدفع الخمسة (كولباك ورسالتا FSM والقلب).
  2)  وسائل الدفع: جلب القيم الحالية لا لقطة FSM القديمة (lost update) +
      فقدان method_id رسالة لا KeyError.
  3)  مسارات النجاح بلا callback.answer (7 معالجات) — دوّار دائم.
  4)  رسائل غير نصية في خطوات FSM (كوبونات/دفع/فريق/إعدادات).
  5)  /skip في تعديل وصف القسم = إبقاء صريح (لا «لا توجد تغييرات»).
  6)  حظر/فك حظر: AuditLog + قفل بجلسة واحدة + إشعار المستهدف.
  7)  expires_at للكوبون: خطوة FSM جديدة (أيام أو دائم).
  8)  زر الرجوع بعد تفعيل/تعطيل منتج: القسم الحقيقي لا 0.
  9)  بحث المستخدمين: order_by + تنبيه القص عند 20.
  10) إحصاء المعلقين COUNT + تسريب probe.aclose عند فشل التحقق.
  12) زر الطوارئ يخفى لغير المصرح (لا زر يوهم ثم يرفض).
  13) الحالات/المعالجات/الأوامر الميتة زالت (جرد آلي).
  14) تحديث المعلقين بعد حسم يدوي يبقى في نفس الصفحة.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from sqlalchemy import select

from database.constants import OrderStatus
from database.manager import db_manager
from database.models import AuditLog, Category, Coupon, Order, Product, User

ROOT = Path(__file__).resolve().parent.parent


# ── أدوات ────────────────────────────────────────────────────────────────────

class _FakeMessage:
    def __init__(self, text=None):
        self.text = text
        self.bot = SimpleNamespace(name="FakeBot")
        self.forward_from = None
        self.sent: list = []

    async def answer(self, text, reply_markup=None, parse_mode=None):
        self.sent.append((text, reply_markup))

    async def edit_text(self, text, reply_markup=None, parse_mode=None):
        self.sent.append((text, reply_markup))


class _FakeCallback:
    def __init__(self, data: str = "", from_user_id: int = 4242):
        self.data = data
        self.message = _FakeMessage()
        self.answered: list = []
        self.bot = SimpleNamespace(name="FakeBot")
        self.from_user = SimpleNamespace(id=from_user_id)

    async def answer(self, text=None, show_alert=False):
        self.answered.append(text)


def _admin(role="ADMIN", tid=4242):
    return SimpleNamespace(telegram_id=tid, role=role, language="ar",
                           id=42)


def make_state(data: dict | None = None) -> FSMContext:
    return FSMContext(storage=MemoryStorage(),
                      key=StorageKey(bot_id=1, chat_id=1, user_id=1))


def _buttons(kb):
    return [(b.text, b.callback_data)
            for row in kb.inline_keyboard for b in row]


async def _seed(methods=False):
    async with db_manager.get_session() as session:
        if methods:
            from database.models import PaymentMethod
            m = PaymentMethod(name="شحن كريمي", description_ar="وصف",
                              is_active=True)
            session.add(m)
            await session.flush()
            mid = m.id
            await session.commit()
            return mid
        return None


# ═════════════════════════════════════════════════════════════════════════════
# البند 1 — فحوص الصلاحية المفقودة (اختبار لكل بند أمني)
# ═════════════════════════════════════════════════════════════════════════════

class TestMissingPermissionChecks:

    async def test_category_rename_fsm_denied_without_permission(self):
        from modules.admin.handlers import admin_categories_fsm as fsm

        async with db_manager.get_session() as session:
            cat = Category(name="قسم")
            session.add(cat)
            await session.commit()
            cat_id = cat.id

        state = make_state()
        await state.set_data({"category_id": cat_id,
                              "prompt_message_id": None,
                              "prompt_chat_id": None})
        msg = _FakeMessage("اسم جديد")
        await fsm.process_edit_category(msg, state, _admin(role="SUPPORT"))

        assert msg.sent and "ليس لديك" in msg.sent[0][0]
        async with db_manager.get_session() as session:
            fresh = (await session.execute(
                select(Category).where(Category.id == cat_id))).scalar_one()
            assert fresh.name == "قسم", "SUPPORT أعد تسمية قسم — البند 1 مكسور"

    async def test_inventory_add_fsm_denied_without_permission(self):
        from modules.admin.handlers import admin_inventory as inv

        state = make_state()
        await state.set_data({"product_id": 1})
        msg = _FakeMessage("CODE-1\n---\nCODE-2")
        await inv.admin_inventory_add_items(msg, state, _admin(role="SUPPORT"))
        assert msg.sent and "ليس لديك" in msg.sent[0][0]

    async def test_payments_five_handlers_denied_without_permission(self):
        from handlers import payments

        mid = await _seed(methods=True)
        cb = _FakeCallback("ap_edit_name")
        state = make_state()
        await payments.admin_edit_pay_name_prompt(cb, state, _admin(role="SUPPORT"))
        assert cb.answered and "ليس لديك" in (cb.answered[0] or "")

        msg_state = make_state()
        await msg_state.set_data({"method_id": mid})
        msg = _FakeMessage("اسم جديد")
        await payments.admin_edit_pay_name_process(
            msg, msg_state, _admin(role="SUPPORT"))
        assert "ليس لديك" in msg.sent[0][0]

        cb2 = _FakeCallback("ap_edit_details")
        await payments.admin_edit_pay_details_prompt(
            cb2, make_state(), _admin(role="SUPPORT"))
        assert cb2.answered and "ليس لديك" in (cb2.answered[0] or "")

        msg_state2 = make_state()
        await msg_state2.set_data({"method_id": mid})
        msg2 = _FakeMessage("وصف جديد")
        await payments.admin_edit_pay_details_process(
            msg2, msg_state2, _admin(role="SUPPORT"))
        assert "ليس لديك" in msg2.sent[0][0]

        cb3 = _FakeCallback("ap_toggle_status")
        st3 = make_state()
        await st3.set_data({"method_id": mid})
        await payments.admin_toggle_pay_status(cb3, st3, _admin(role="SUPPORT"))
        assert cb3.answered and "ليس لديك" in (cb3.answered[0] or "")


# ═════════════════════════════════════════════════════════════════════════════
# البند 2 — وسائل الدفع: lost update + فقدان الحالة
# ═════════════════════════════════════════════════════════════════════════════

class TestPaymentsLostUpdateAndStateLoss:

    async def test_name_edit_keeps_concurrent_details_change(self):
        """أدمن (أ) فتح التحرير · أدمن (ب) غيّر الوصف · (أ) غيّر الاسم ←
        تعديل (ب) يبقى (كانت اللقطة القديمة تدفنه)."""
        from handlers import payments
        from database.models import PaymentMethod

        async with db_manager.get_session() as session:
            m = PaymentMethod(name="الأصلي", description_ar="الوصف الأصلي",
                              is_active=True)
            session.add(m)
            await session.flush()
            mid = m.id
            await session.commit()

        # أدمن (أ) يفتح شاشة التحرير (لقطة FSM قديمة تُخزن):
        state_a = make_state()
        await state_a.set_data({
            "method_id": mid, "original_name": "الأصلي",
            "original_details": "الوصف الأصلي", "original_is_active": True})

        # أدمن (ب) يغيّر الوصف مباشرة (مسار آخر):
        async with db_manager.get_session() as session:
            current = (await session.execute(
                select(PaymentMethod).where(
                    PaymentMethod.id == mid))).scalar_one()
            current.description_ar = "وصف (ب) الجديد"
            await session.commit()

        # أدمن (أ) يغيّر الاسم — بجلب القيم الحالية لا اللقطة:
        msg = _FakeMessage("اسم (أ) الجديد")
        await payments.admin_edit_pay_name_process(msg, state_a, _admin())

        async with db_manager.get_session() as session:
            fresh = (await session.execute(
                select(PaymentMethod).where(
                    PaymentMethod.id == mid))).scalar_one()
            assert fresh.name == "اسم (أ) الجديد"
            assert fresh.description_ar == "وصف (ب) الجديد", (
                "تعديل (ب) دُفن بلقطة FSM القديمة — lost update ما زال قائماً")

    async def test_missing_method_id_polite_not_keyerror(self):
        from handlers import payments

        state = make_state()  # فارغة — الحالة فُقدت
        msg = _FakeMessage("اسم جديد")
        # قبل الإصلاح: KeyError خام داخل data["method_id"].
        await payments.admin_edit_pay_name_process(msg, state, _admin())
        assert msg.sent and "انتهت صلاحية" in msg.sent[0][0]

    async def test_toggle_reads_current_status_not_snapshot(self):
        """القلب يقرأ الحالة الحالية: لقطة قديمة (نشط) والحقيقة معطلة ←
        النتيجة نشط (لا انعكاس مزدوج للقيمة القديمة)."""
        from handlers import payments
        from database.models import PaymentMethod

        async with db_manager.get_session() as session:
            m = PaymentMethod(name="طريقة", description_ar="وصف",
                              is_active=False)
            session.add(m)
            await session.flush()
            mid = m.id
            await session.commit()

        state = make_state()
        await state.set_data({
            "method_id": mid, "original_name": "طريقة",
            "original_details": "وصف", "original_is_active": True})  # لقطة قديمة

        cb = _FakeCallback("ap_toggle_status")
        await payments.admin_toggle_pay_status(cb, state, _admin())
        async with db_manager.get_session() as session:
            fresh = (await session.execute(
                select(PaymentMethod).where(
                    PaymentMethod.id == mid))).scalar_one()
            assert fresh.is_active is True, (
                "القلب انعكس على اللقطة القديمة لا الحالة الحالية")


# ═════════════════════════════════════════════════════════════════════════════
# البند 3 — مسارات النجاح تجيب الضغطة (7 معالجات)
# ═════════════════════════════════════════════════════════════════════════════

class TestSuccessPathsAnswer:

    async def test_five_modes_handlers_answer_on_success(self):
        from modules.admin.handlers import admin_modes as modes

        super_admin = _admin(role="SUPER_ADMIN")
        cases = [
            ("adm_mode", lambda cb: modes.show_store_modes(cb, super_admin)),
            ("adm_rate", lambda cb: modes.dollar_settings_main(
                cb, super_admin, make_state())),
            ("adm_sr", lambda cb: modes.set_rate_start(
                cb, make_state(), super_admin)),
            ("adm_set_supp", lambda cb: modes.support_settings_main(
                cb, super_admin, make_state())),
            ("adm_supp_edit", lambda cb: modes.set_support_start(
                cb, make_state(), super_admin)),
        ]
        for data, invoke in cases:
            cb = _FakeCallback(data)
            await invoke(cb)
            assert cb.answered, f"{data}: مسار النجاح لا يجيب الضغطة"

    async def test_stats_details_answers_on_success(self, monkeypatch):
        from modules.admin.handlers import admin_stats as stats_mod

        async def fake_top(limit=5):
            return []
        async def fake_activity():
            return {}
        monkeypatch.setattr(
            stats_mod.analytics_service, "get_top_products", fake_top)
        monkeypatch.setattr(
            stats_mod.analytics_service, "get_user_activity", fake_activity)

        cb = _FakeCallback("adm_stats_details")
        await stats_mod.show_stats_details(cb, _admin())
        assert cb.answered, "show_stats_details: مسار النجاح لا يجيب الضغطة"

    async def test_broadcast_start_answers_on_success(self):
        from modules.admin.handlers import admin_broadcast as brd

        cb = _FakeCallback("")
        await brd.start_broadcast(cb, make_state(), _admin())
        assert cb.answered, "start_broadcast: مسار النجاح لا يجيب الضغطة"


# ═════════════════════════════════════════════════════════════════════════════
# البند 4 — رسائل غير نصية في خطوات FSM
# ═════════════════════════════════════════════════════════════════════════════

class TestNonTextGuards:

    async def test_coupon_code_step_survives_sticker(self):
        from modules.admin.handlers import admin_coupons as coupons

        state = make_state()
        await state.set_state(coupons.CouponStates.waiting_for_code)
        msg = _FakeMessage(None)  # ملصق
        await coupons.admin_coupon_code_received(msg, state, _admin())
        assert msg.sent and "نصاً فقط" in msg.sent[0][0]
        # الحالة لم تُمسح (الخطوة ما زالت مفتوحة):
        assert await state.get_state() is not None

    async def test_payments_edit_survives_sticker(self):
        from handlers import payments

        state = make_state()
        await state.set_data({"method_id": 1})
        msg = _FakeMessage(None)
        await payments.admin_edit_pay_name_process(msg, state, _admin())
        assert "نصاً فقط" in msg.sent[0][0]

    async def test_team_promote_survives_sticker(self):
        from modules.admin.handlers import admin_team as team

        msg = _FakeMessage(None)  # لا forward ولا نص
        state = make_state()
        await state.set_state(team.TeamState.waiting_for_admin_id)
        await team.team_add_process(msg, state, _admin(role="SUPER_ADMIN"))
        assert msg.sent and "نصاً فقط" in msg.sent[0][0]

    async def test_settings_int_none_caught(self):
        from modules.admin.handlers import admin_settings as settings

        msg = _FakeMessage(None)
        state = make_state()
        # قبل الإصلاح: TypeError من int(None) خارج except ValueError.
        await settings.admin_set_referral_commission_percentage(
            msg, state, _admin(role="SUPER_ADMIN"))
        assert msg.sent and ("نسبة" in msg.sent[0][0] or "غير صالحة" in msg.sent[0][0])


# ═════════════════════════════════════════════════════════════════════════════
# البند 5 — /skip في تعديل الوصف
# ═════════════════════════════════════════════════════════════════════════════

class TestSkipDescriptionEdit:

    async def test_skip_keeps_description_with_clear_message(self):
        from modules.admin.handlers import admin_categories_fsm as fsm

        async with db_manager.get_session() as session:
            cat = Category(name="قسم", description_ar="الوصف الأصلي")
            session.add(cat)
            await session.commit()
            cat_id = cat.id

        state = make_state()
        await state.set_data({"category_id": cat_id,
                              "prompt_message_id": None,
                              "prompt_chat_id": None})
        msg = _FakeMessage("/skip")
        await fsm.process_edit_category_description(msg, state, _admin())

        assert msg.sent and "أُبقي" in msg.sent[0][0], (
            "رسالة الإبقاء الصريحة غائبة (كانت «لا توجد تغييرات»)")
        async with db_manager.get_session() as session:
            fresh = (await session.execute(
                select(Category).where(Category.id == cat_id))).scalar_one()
            assert fresh.description_ar == "الوصف الأصلي"


# ═════════════════════════════════════════════════════════════════════════════
# البند 6 — حظر/فك حظر: AuditLog + إشعار + قفل
# ═════════════════════════════════════════════════════════════════════════════

class TestBlockUnblock:

    async def test_block_writes_audit_and_notifies_target(self, monkeypatch):
        from modules.admin.handlers import admin_users_handler as users

        async with db_manager.get_session() as session:
            session.add(User(telegram_id=7001, balance=0, language="en",
                             first_name="هدف"))
            await session.commit()

        captured: list[tuple[int, str]] = []

        async def fake_notify_user(bot, user_id, message, **kw):
            captured.append((user_id, message))

        from services.notifications._service import NotificationService
        monkeypatch.setattr(NotificationService, "notify_user",
                            staticmethod(fake_notify_user))

        cb = _FakeCallback("adm_toggle_block_7001")
        await users.admin_toggle_block(cb, _admin(role="SUPER_ADMIN"))

        # إشعار المستهدف بلغته:
        assert captured and captured[0][0] == 7001
        assert "blocked" in captured[0][1], f"الإشعار ليس بلغة المستهدف: {captured}"

        # AuditLog مكتوب:
        async with db_manager.get_session() as session:
            audit = (await session.execute(
                select(AuditLog).where(
                    AuditLog.action == "BLOCK_USER"))).scalars().all()
            assert audit and audit[-1].target_id == "7001"

        # والمستهدف محظور فعلاً:
        async with db_manager.get_session() as session:
            u = (await session.execute(
                select(User).where(User.telegram_id == 7001))).scalar_one()
            assert u.is_blocked is True

    async def test_unblock_reverses_with_audit(self, monkeypatch):
        from modules.admin.handlers import admin_users_handler as users

        async with db_manager.get_session() as session:
            session.add(User(telegram_id=7002, balance=0, language="ar",
                             first_name="هدف", is_blocked=True))
            await session.commit()

        async def fake_notify_user(bot, user_id, message, **kw):
            pass

        from services.notifications._service import NotificationService
        monkeypatch.setattr(NotificationService, "notify_user",
                            staticmethod(fake_notify_user))

        cb = _FakeCallback("adm_toggle_block_7002")
        await users.admin_toggle_block(cb, _admin(role="SUPER_ADMIN"))
        async with db_manager.get_session() as session:
            u = (await session.execute(
                select(User).where(User.telegram_id == 7002))).scalar_one()
            assert u.is_blocked is False
            audit = (await session.execute(
                select(AuditLog).where(
                    AuditLog.action == "UNBLOCK_USER"))).scalars().all()
            assert audit


# ═════════════════════════════════════════════════════════════════════════════
# البند 7 — انتهاء صلاحية الكوبون
# ═════════════════════════════════════════════════════════════════════════════

class TestCouponExpiry:

    async def test_full_flow_with_expiry_days(self):
        """رحلة الإنشاء الكاملة بخطوة الانتهاء: 30 يوماً ← expires_at
        مضبوط فعلاً (كان كل كوبون خالداً)."""
        from modules.admin.handlers import admin_coupons as coupons

        # code
        msg = _FakeMessage("AD7EXP")
        state = make_state()
        await coupons.admin_coupon_code_received(msg, state, _admin())
        # type (percent)
        cb = _FakeCallback("adm_coup_type_percent")
        await coupons.admin_coupon_type_received(cb, state, _admin())
        # value
        msg = _FakeMessage("10")
        await coupons.admin_coupon_value_received(msg, state, _admin())
        # max_uses
        msg = _FakeMessage("100")
        await coupons.admin_coupon_max_uses_received(msg, state, _admin())
        # min_amount (رسالة نصية «0» — مسار message الموحد للدالة المساعدة)
        msg = _FakeMessage("0")
        await coupons.admin_coupon_min_amount_received(msg, state, _admin())
        # expiry: 30 يوماً
        msg = _FakeMessage("30")
        await coupons.admin_coupon_expiry_received(msg, state, _admin())

        async with db_manager.get_session() as session:
            coupon = (await session.execute(
                select(Coupon).where(Coupon.code == "AD7EXP"))).scalar_one()
            assert coupon.expires_at is not None, "expires_at ما زال NULL — الكوبون خالد"
            delta = coupon.expires_at.replace(tzinfo=timezone.utc) - \
                datetime.now(timezone.utc)
            assert timedelta(days=29) < delta <= timedelta(days=31)

    async def test_skip_expiry_creates_permanent_coupon(self):
        from modules.admin.handlers import admin_coupons as coupons

        msg = _FakeMessage("AD7PERM")
        state = make_state()
        await coupons.admin_coupon_code_received(msg, state, _admin())
        cb = _FakeCallback("adm_coup_type_percent")
        await coupons.admin_coupon_type_received(cb, state, _admin())
        msg = _FakeMessage("5")
        await coupons.admin_coupon_value_received(msg, state, _admin())
        msg = _FakeMessage("10")
        await coupons.admin_coupon_max_uses_received(msg, state, _admin())
        msg = _FakeMessage("0")
        await coupons.admin_coupon_min_amount_received(msg, state, _admin())
        msg = _FakeMessage("/skip")
        await coupons.admin_coupon_expiry_received(msg, state, _admin())

        async with db_manager.get_session() as session:
            coupon = (await session.execute(
                select(Coupon).where(Coupon.code == "AD7PERM"))).scalar_one()
            assert coupon.expires_at is None

    async def test_invalid_expiry_rejected(self):
        from modules.admin.handlers import admin_coupons as coupons

        msg = _FakeMessage("AD7BAD")
        state = make_state()
        await coupons.admin_coupon_code_received(msg, state, _admin())
        cb = _FakeCallback("adm_coup_type_percent")
        await coupons.admin_coupon_type_received(cb, state, _admin())
        msg = _FakeMessage("5")
        await coupons.admin_coupon_value_received(msg, state, _admin())
        msg = _FakeMessage("10")
        await coupons.admin_coupon_max_uses_received(msg, state, _admin())
        msg = _FakeMessage("0")
        await coupons.admin_coupon_min_amount_received(msg, state, _admin())
        msg = _FakeMessage("0")  # خارج النطاق
        await coupons.admin_coupon_expiry_received(msg, state, _admin())
        assert msg.sent and "غير صالحة" in msg.sent[-1][0]

        async with db_manager.get_session() as session:
            exists = (await session.execute(
                select(Coupon).where(Coupon.code == "AD7BAD"))).scalar_one_or_none()
            assert exists is None, "كوبون أُنشئ رغم قيمة انتهاء غير صالحة"


# ═════════════════════════════════════════════════════════════════════════════
# البند 8 — زر الرجوع بعد تفعيل/تعطيل منتج
# ═════════════════════════════════════════════════════════════════════════════

class TestToggleBackButton:

    async def test_toggle_rerenders_with_real_category(self):
        from modules.admin.handlers import admin_products_fsm as fsm

        async with db_manager.get_session() as session:
            cat = Category(name="قسم حقيقي")
            session.add(cat)
            await session.flush()
            p = Product(category_id=cat.id, name="منتج", price_usd=100,
                        stock_quantity=-1)
            session.add(p)
            await session.commit()
            pid = p.id

        cb = _FakeCallback(f"pedit_toggle_{pid}")
        await fsm.admin_product_toggle(cb, make_state(), _admin())

        # الشاشة المعاد رسمها تحمل كولباك رجوع لقائمة منتجات القسم الحقيقي
        # (category:list_prods:{real_id} — لا القسم 0):
        assert cb.message.sent
        _, kb = cb.message.sent[-1]
        back = [cd for _, cd in _buttons(kb)
                if "list_prods:" in cd]
        assert back, "زر رجوع قائمة منتجات القسم غائب"
        assert not back[0].endswith(":0"), (
            f"زر الرجوع ما زال بقسم 0: {back}")


# ═════════════════════════════════════════════════════════════════════════════
# البند 9 — بحث المستخدمين
# ═════════════════════════════════════════════════════════════════════════════

class TestUserSearch:

    async def test_search_deterministic_order_and_truncation_notice(self):
        from modules.admin.handlers import admin_users_handler as users

        async with db_manager.get_session() as session:
            for i in range(25):
                session.add(User(telegram_id=8000 + i, balance=0,
                                 first_name=f"مشترك{i}"))
            await session.commit()

        state = make_state()
        msg = _FakeMessage("مشترك")
        await users.process_user_search(msg, state, _admin())

        assert msg.sent
        text, kb = msg.sent[0]
        # تنبيه القص عند 20 ظاهر:
        assert "أول 20" in text, f"تنبيه القص غائب: {text[:200]}"
        # زر لكل نتيجة (20 لا 25):
        user_btns = [cd for _, cd in _buttons(kb)
                     if cd.startswith("adm_view_user_")]
        assert len(user_btns) == 20

    async def test_service_order_by_deterministic(self):
        from services.user_service import user_service

        async with db_manager.get_session() as session:
            for i in range(5):
                session.add(User(telegram_id=9000 + i, balance=0,
                                 first_name="تكرار"))
            await session.commit()

        r1 = await user_service.search_users_advanced("تكرار")
        r2 = await user_service.search_users_advanced("تكرار")
        assert [u.telegram_id for u in r1] == [u.telegram_id for u in r2]
        assert [u.telegram_id for u in r1] == sorted(u.telegram_id for u in r1)


# ═════════════════════════════════════════════════════════════════════════════
# البند 10 — probe.aclose عند فشل التحقق + COUNT
# ═════════════════════════════════════════════════════════════════════════════

class TestProbeCloseAndCount:

    async def test_probe_closed_when_verification_fails(self, monkeypatch):
        """فشل تحقق الزوج ← probe.aclose() استُدعي رغم الاستثناء (فخ V2-16)."""
        from modules.admin.handlers import admin_providers as panel

        closed: list[bool] = []

        class _FailingProbe:
            def __init__(self, **kw):
                pass

            async def get_balance(self):
                raise RuntimeError("401 unauthorized")

            async def aclose(self):
                closed.append(True)

        # [MP5 — تحديث معلم موثق] عميل التحقق يُبنى الآن من صنف المزود
        # الحي (type(live)(api_key=, secret_key=)) — نرقع get_provider
        # بمثيل من صنف الكعب فيصار التحقق عبره.
        live_probe = _FailingProbe()
        monkeypatch.setattr(
            "services.providers.get_provider", lambda pid: live_probe)

        state = make_state()
        await state.set_data({"new_api_key": "x" * 20})
        msg = _FakeMessage("s" * 20)
        await panel.aluu_keys_receive_secret_and_verify(
            msg, state, _admin(role="SUPER_ADMIN"))

        assert closed, "probe.aclose() لم يُستدع عند فشل التحقق — تسريب عميل"
        assert msg.sent and "فشل" in msg.sent[0][0]

    async def test_pending_count_uses_sql_count(self):
        """[جرد آلي] _pending_orders ما عادت تجلب كل المعرفات."""
        src = (ROOT / "modules/admin/handlers/admin_providers.py").read_text(
            encoding="utf-8")
        assert "select(Order.id).where(" not in src, (
            "نمط جلب كل المعرفات ما زال قائماً (كان select(Order.id) ثم len)")
        assert "select(func.count(Order.id))" in src


# ═════════════════════════════════════════════════════════════════════════════
# البند 12 — زر الطوارئ مخفي لغير المصرح
# ═════════════════════════════════════════════════════════════════════════════

class TestEmergencyButtonVisibility:

    def test_hidden_for_admin_visible_for_super_admin(self):
        from modules.admin.handlers.admin_modes import get_modes_keyboard

        kb_admin = get_modes_keyboard("MANUAL", False, "ar", "ADMIN")
        cbs = [cd for _, cd in _buttons(kb_admin)]
        assert "adm_te" not in cbs, "زر الطوارئ ظاهر لأدمن عادي ثم يُرفض دائماً"

        kb_super = get_modes_keyboard("MANUAL", False, "ar", "SUPER_ADMIN")
        cbs2 = [cd for _, cd in _buttons(kb_super)]
        assert "adm_te" in cbs2


# ═════════════════════════════════════════════════════════════════════════════
# البند 13 — جرد آلي: زوال الحالات/المعالجات/الأوامر الميتة
# ═════════════════════════════════════════════════════════════════════════════

class TestDeadCodeGone:

    def test_dead_fsm_states_removed(self):
        src = (ROOT / "modules/admin/handlers/admin_states.py").read_text(
            encoding="utf-8")
        # الجرد الآلي: لا تعريفات State() لهذه الأسماء (لا استخدامات إطلاقاً):
        for name in ("waiting_for_reject_reason",
                     "waiting_for_signup_bonus_recipient"):
            assert f"{name} = State()" not in src, (
                f"الحالة الميتة {name} ما زالت معرفة")
        assert "class ProductEditState" not in src

    def test_dead_entry_callbacks_removed(self):
        for rel, needle in [
            ("modules/admin/handlers/admin_panel.py",
             'F.data == "admin_main"'),
            ("modules/admin/handlers/admin_broadcast.py",
             'F.data == "adm_brdcst"'),
            ("modules/admin/handlers/admin_coupons.py",
             'F.data == "adm_coup"'),
        ]:
            src = (ROOT / rel).read_text(encoding="utf-8")
            assert needle not in src, f"الديكوريتور الميت باقٍ في {rel}"
            # لا مصدر يصدر هذه الكولباكات في أي كيبورد:
        kb_src = (ROOT / "utils/keyboards.py").read_text(encoding="utf-8")
        for dead in ('"admin_main"', '"adm_brdcst"', '"adm_coup"'):
            assert dead not in kb_src

    def test_dead_command_permissions_emptied(self):
        src = (ROOT / "middlewares/auth.py").read_text(encoding="utf-8")
        assert '"/admin"' not in src
        assert '"/stats"' not in src
        assert 'ADMIN_COMMAND_PERMISSIONS = {}' in src


# ═════════════════════════════════════════════════════════════════════════════
# البند 14 — صفحة المعلقين بعد حسم يدوي
# ═════════════════════════════════════════════════════════════════════════════

class TestPendingPagePreserved:

    async def test_action_buttons_carry_current_page(self):
        """أزرار الأفعال في صفحة 2 تحمل page=2 — الحسم لا يرمي للصفحة 0."""
        from utils.callback_factories import ProviderCallback

        cb_data = ProviderCallback(action="aluu_pending", page=2)
        packed = cb_data.pack()
        assert "page:2" in packed or ":2" in packed.replace("adm_prov:", "")
        # والمعالج يعيد رسم الصفحة نفسها بعد الحسم (تحليل المصدر):
        src = (ROOT / "modules/admin/handlers/admin_providers.py").read_text(
            encoding="utf-8")
        # [MP5 — تحديث معلم موثق] الاستدعاء صار يحمل الصفحة ومزود الزر معاً.
        assert "page=int(callback_data.page or 0)," in src, (
            "تحديث المعلقين ما عاد يحمل صفحة الأصل")
        assert "provider_id=_pid_of(callback_data))" in src, (
            "إعادة الرسم بمزود الزر (MP5)")

    async def test_refresh_message_renders_given_page(self):
        from modules.admin.handlers import admin_providers as panel

        async with db_manager.get_session() as session:
            user_row = User(telegram_id=6001, balance=0, first_name="زبون")
            session.add(user_row)
            await session.flush()
            cat = Category(name="لعبة")
            session.add(cat)
            await session.flush()
            prod = Product(category_id=cat.id, name="باقة",
                           price_usd=100, stock_quantity=-1)
            session.add(prod)
            await session.flush()
            # 12 طلباً معلقاً = صفحتان (8/صفحة):
            for i in range(12):
                session.add(Order(
                    user_id=6001, product_id=prod.id, price_usd=100,
                    status=OrderStatus.IN_PROGRESS,
                    provider_code="aluu",
                    created_at=datetime.now(timezone.utc) - timedelta(
                        minutes=10 + i)))
            await session.commit()

        cb = _FakeCallback("")
        await panel.aluu_pending_refresh_message(cb, _admin(), page=1)
        assert cb.message.sent
        _, kb = cb.message.sent[0]
        # الصفحة 2 تعرض أحدث 4 طلبات (12 - 8) وليس صفحة 0:
        update_btns = [cd for _, cd in _buttons(kb)
                       if "aluu_pending_update" in cd]
        assert len(update_btns) == 4, (
            f"الصفحة المعاد رسمها ليست الثانية: {len(update_btns)} أزرار")
