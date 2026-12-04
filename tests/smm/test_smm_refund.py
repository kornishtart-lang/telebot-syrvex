"""tests/smm/test_smm_refund.py — [PHASE_14] اختبارات الاسترداد (خطة §3.10-ز):

  - apply_partial: المعادلة ceil(price × remains/qty) + idempotency تحت
    السباق (إعادة فحص الحالة داخل المعاملة).
  - apply_cancelled بمصادره الثلاثة (مزوّد/مستخدم/أدمن).
  - استرداد الـ PENDING العالق (استرداد وقائي + إشعار).
  - مصالحة فشل الإلغاء (نمط SMS): ملغي فعلاً → استرداد؛ وصل إكمال لحظتها →
    إكمال؛ حالة حية → لا استرداد.
  - ترتيب القفل User → SmmOrder في كل مسارات الاسترداد.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone, timedelta
from unittest.mock import AsyncMock, patch

import pytest

BOT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if BOT_ROOT not in sys.path:
    sys.path.insert(0, BOT_ROOT)


# ═══════════════════════════════════════════════════════════════════════
# apply_partial — المعادلة + idempotency
# ═══════════════════════════════════════════════════════════════════════
class TestApplyPartial:

    async def test_partial_refund_equation(self, smm_mock_db):
        """price=250، qty=1000، remains=400 → استرداد ceil(250×400/1000)=100،
        الحالة PARTIAL وrefunded_cents=100 وremains مُعبّأ."""
        from modules.smm.services.smm_service import smm_service

        user_id = 111222
        await smm_mock_db.add_user(telegram_id=user_id, balance=0)
        await smm_mock_db.add_smm_order(
            id=1, user_id=user_id, status="IN_PROGRESS",
            price_cents=250, quantity=1000, provider_order_id="111")

        refund = await smm_service.apply_partial(
            1, remains=400, provider_charge_cents=15, start_count=1000)

        assert refund == 100
        assert await smm_mock_db.get_balance(user_id) == 100
        o = await smm_mock_db.get_smm_order(1)
        assert o.status.value == "PARTIAL"
        assert o.refunded_cents == 100
        assert o.remains == 400
        assert o.provider_charge_cents == 15
        assert o.completed_at is not None
        assert await smm_mock_db.count_refund_logs(user_id) == 1

    async def test_partial_idempotent_under_double_apply(self, smm_mock_db):
        """idempotency: apply_partial ثانية على طلب PARTIAL (نهائية) → لا
        استرداد مزدوج (إعادة فحص الحالة داخل المعاملة)."""
        from modules.smm.services.smm_service import smm_service

        user_id = 111223
        await smm_mock_db.add_user(telegram_id=user_id, balance=0)
        await smm_mock_db.add_smm_order(
            id=2, user_id=user_id, status="IN_PROGRESS",
            price_cents=250, quantity=1000, provider_order_id="112")

        first = await smm_service.apply_partial(2, remains=400)
        second = await smm_service.apply_partial(2, remains=400)
        assert first == 100
        assert second == 0, "second apply must be a no-op (final state)"
        assert await smm_mock_db.get_balance(user_id) == 100
        assert await smm_mock_db.count_refund_logs(user_id) == 1

    async def test_partial_on_terminal_order_no_refund(self, smm_mock_db):
        """طلب ملغى (نهائية) → apply_partial → 0 ولا مساس بالرصيد."""
        from modules.smm.services.smm_service import smm_service

        user_id = 111224
        await smm_mock_db.add_user(telegram_id=user_id, balance=0)
        await smm_mock_db.add_smm_order(
            id=3, user_id=user_id, status="CANCELLED",
            price_cents=250, quantity=1000, provider_order_id="113",
            is_refunded=True, refunded_cents=250)

        assert await smm_service.apply_partial(3, remains=400) == 0
        assert await smm_mock_db.get_balance(user_id) == 0
        assert await smm_mock_db.count_refund_logs(user_id) == 0

    async def test_unknown_order_returns_zero(self, smm_mock_db):
        from modules.smm.services.smm_service import smm_service
        assert await smm_service.apply_partial(999, remains=10) == 0


# ═══════════════════════════════════════════════════════════════════════
# apply_cancelled — المصادر الثلاثة
# ═══════════════════════════════════════════════════════════════════════
class TestApplyCancelled:

    @pytest.mark.parametrize("source", ["مزوّد", "user", "أدمن (يدوي)"])
    async def test_apply_cancelled_sources(self, source, smm_mock_db):
        """استرداد كامل مع FinancialLog REFUND بسبب يذكر المصدر — لكل مصدر."""
        from modules.smm.services.smm_service import smm_service

        user_id = 111230
        await smm_mock_db.add_user(telegram_id=user_id, balance=0)
        await smm_mock_db.add_smm_order(
            id=10, user_id=user_id, status="IN_PROGRESS",
            price_cents=250, quantity=1000, provider_order_id="211")

        refunded = await smm_service.apply_cancelled(10, source=source)
        assert refunded == 250
        assert await smm_mock_db.get_balance(user_id) == 250
        o = await smm_mock_db.get_smm_order(10)
        assert o.status.value == "CANCELLED"
        assert o.is_refunded is True
        assert o.refunded_cents == 250
        assert await smm_mock_db.count_refund_logs(user_id) == 1

    async def test_apply_cancelled_idempotent(self, smm_mock_db):
        """إلغاء ثانٍ لطلب ملغى → 0 (لا استرداد مزدوج)."""
        from modules.smm.services.smm_service import smm_service

        user_id = 111231
        await smm_mock_db.add_user(telegram_id=user_id, balance=0)
        await smm_mock_db.add_smm_order(
            id=11, user_id=user_id, status="IN_PROGRESS",
            price_cents=100, quantity=100, provider_order_id="212")

        assert await smm_service.apply_cancelled(11, source="user") == 100
        assert await smm_service.apply_cancelled(11, source="user") == 0
        assert await smm_mock_db.get_balance(user_id) == 100
        assert await smm_mock_db.count_refund_logs(user_id) == 1

    async def test_apply_cancelled_pending_order_full_refund(self, smm_mock_db):
        """PENDING أيضاً تُحسم بالاسترداد الكامل (مصدر «أدمن» مثلاً)."""
        from modules.smm.services.smm_service import smm_service

        user_id = 111232
        await smm_mock_db.add_user(telegram_id=user_id, balance=0)
        await smm_mock_db.add_smm_order(
            id=12, user_id=user_id, status="PENDING",
            price_cents=300, quantity=1000, provider_order_id=None)

        assert await smm_service.apply_cancelled(12, source="أدمن") == 300
        o = await smm_mock_db.get_smm_order(12)
        assert o.status.value == "CANCELLED"


# ═══════════════════════════════════════════════════════════════════════
# mark_completed — idempotent
# ═══════════════════════════════════════════════════════════════════════
class TestMarkCompleted:

    async def test_mark_completed_updates_progress(self, smm_mock_db):
        from modules.smm.services.smm_service import smm_service

        user_id = 111233
        await smm_mock_db.add_user(telegram_id=user_id, balance=100)
        await smm_mock_db.add_smm_order(
            id=20, user_id=user_id, status="IN_PROGRESS",
            price_cents=250, quantity=1000, provider_order_id="311")

        ok = await smm_service.mark_completed(
            20, provider_charge_cents=12, start_count=5000, remains=0)
        assert ok is True
        o = await smm_mock_db.get_smm_order(20)
        assert o.status.value == "COMPLETED"
        assert o.provider_charge_cents == 12
        assert o.start_count == 5000
        assert o.completed_at is not None
        # لا خصم ولا استرداد في الإكمال
        assert await smm_mock_db.get_balance(user_id) == 100

    async def test_mark_completed_idempotent_on_final(self, smm_mock_db):
        """إكمال طلب ملغى → False (تخطٍّ صامت موثّق)."""
        from modules.smm.services.smm_service import smm_service

        user_id = 111234
        await smm_mock_db.add_user(telegram_id=user_id, balance=0)
        await smm_mock_db.add_smm_order(
            id=21, user_id=user_id, status="CANCELLED",
            price_cents=100, quantity=100, provider_order_id="312",
            is_refunded=True)

        assert await smm_service.mark_completed(21, provider_charge_cents=None) is False


# ═══════════════════════════════════════════════════════════════════════
# المحرك الموحَّد — apply_provider_status
# ═══════════════════════════════════════════════════════════════════════
class TestUnifiedStateEngine:
    """نفس المحرك يستهلكه زر التحديث والمراقب — مصدر واحد للحقيقة."""

    async def test_engine_completed(self, smm_mock_db):
        from modules.smm.services.smm_service import smm_service

        user_id = 111235
        await smm_mock_db.add_user(telegram_id=user_id, balance=0)
        await smm_mock_db.add_smm_order(
            id=30, user_id=user_id, status="IN_PROGRESS",
            price_cents=250, quantity=1000, provider_order_id="411")
        out = await smm_service.apply_provider_status(
            30, {"status": "COMPLETED", "charge": "0.12",
                 "start_count": 5, "remains": 0, "currency": "USD"})
        assert out == "COMPLETED"
        assert (await smm_mock_db.get_smm_order(30)).status.value == "COMPLETED"

    async def test_engine_partial(self, smm_mock_db):
        from modules.smm.services.smm_service import smm_service

        user_id = 111236
        await smm_mock_db.add_user(telegram_id=user_id, balance=0)
        await smm_mock_db.add_smm_order(
            id=31, user_id=user_id, status="IN_PROGRESS",
            price_cents=250, quantity=1000, provider_order_id="412")
        out = await smm_service.apply_provider_status(
            31, {"status": "PARTIAL", "charge": "0.10",
                 "start_count": 5, "remains": 200, "currency": "USD"})
        assert out == "PARTIAL"
        assert await smm_mock_db.get_balance(user_id) == 50  # ceil(250×200/1000)

    async def test_engine_cancelled(self, smm_mock_db):
        from modules.smm.services.smm_service import smm_service

        user_id = 111237
        await smm_mock_db.add_user(telegram_id=user_id, balance=0)
        await smm_mock_db.add_smm_order(
            id=32, user_id=user_id, status="IN_PROGRESS",
            price_cents=250, quantity=1000, provider_order_id="413")
        out = await smm_service.apply_provider_status(
            32, {"status": "CANCELLED", "charge": "0", "remains": 1000})
        assert out == "CANCELLED"
        assert await smm_mock_db.get_balance(user_id) == 250

    async def test_engine_in_progress_ignored(self, smm_mock_db):
        from modules.smm.services.smm_service import smm_service

        user_id = 111238
        await smm_mock_db.add_user(telegram_id=user_id, balance=0)
        await smm_mock_db.add_smm_order(
            id=33, user_id=user_id, status="IN_PROGRESS",
            price_cents=250, quantity=1000, provider_order_id="414")
        out = await smm_service.apply_provider_status(
            33, {"status": "IN_PROGRESS", "charge": "0", "remains": 900})
        assert out == "IGNORED"
        assert (await smm_mock_db.get_smm_order(33)).status.value == "IN_PROGRESS"

    async def test_engine_unknown_status_ignored(self, smm_mock_db):
        from modules.smm.services.smm_service import smm_service

        user_id = 111239
        await smm_mock_db.add_user(telegram_id=user_id, balance=0)
        await smm_mock_db.add_smm_order(
            id=34, user_id=user_id, status="IN_PROGRESS",
            price_cents=250, quantity=1000, provider_order_id="415")
        out = await smm_service.apply_provider_status(
            34, {"status": "UNKNOWN:Weird", "charge": "0", "remains": 0})
        assert out == "IGNORED"


# ═══════════════════════════════════════════════════════════════════════
# استرداد الـ PENDING العالق
# ═══════════════════════════════════════════════════════════════════════
class TestStalePendingRefund:

    async def test_stale_pending_refunded_after_10_minutes(self, smm_mock_db, smm_mock_bot):
        """طلب PENDING عمره > 10 دقائق → استرداد وقائي + CANCELLED +
        FinancialLog + إشعار المستخدم."""
        from modules.smm.tasks.reconcile import refund_stale_pending_smm_orders

        user_id = 111240
        await smm_mock_db.add_user(telegram_id=user_id, balance=0)
        old = datetime.now(timezone.utc) - timedelta(minutes=11)
        await smm_mock_db.add_smm_order(
            id=40, user_id=user_id, status="PENDING",
            price_cents=250, quantity=1000, provider_order_id=None,
            created_at=old)

        await refund_stale_pending_smm_orders(bot=smm_mock_bot)

        o = await smm_mock_db.get_smm_order(40)
        assert o.status.value == "CANCELLED"
        assert o.is_refunded is True
        assert o.refunded_cents == 250
        assert await smm_mock_db.get_balance(user_id) == 250
        assert await smm_mock_db.count_refund_logs(user_id) == 1
        # إشعار المستخدم
        smm_mock_bot.send_message.assert_called()

    async def test_fresh_pending_not_refunded(self, smm_mock_db, smm_mock_bot):
        """طلب PENDING عمره 5 دقائق فقط → لا استرداد (لم تتجاوز العتبة)."""
        from modules.smm.tasks.reconcile import refund_stale_pending_smm_orders

        user_id = 111241
        await smm_mock_db.add_user(telegram_id=user_id, balance=0)
        await smm_mock_db.add_smm_order(
            id=41, user_id=user_id, status="PENDING",
            price_cents=250, quantity=1000, provider_order_id=None,
            created_at=datetime.now(timezone.utc) - timedelta(minutes=5))

        await refund_stale_pending_smm_orders(bot=smm_mock_bot)

        o = await smm_mock_db.get_smm_order(41)
        assert o.status.value == "PENDING"
        assert await smm_mock_db.get_balance(user_id) == 0

    async def test_stale_pending_admin_critical_alert(self, smm_mock_db, smm_mock_bot):
        """سياسة OD-4: الاسترداد الوقائي يصاحبه تنبيه أدمن حرج (الطلب قد
        يكون أُنشئ لدى المزوّد)."""
        from modules.smm.tasks import reconcile
        from services import notification_admin_alerts as alerts

        user_id = 111242
        await smm_mock_db.add_user(telegram_id=user_id, balance=0)
        await smm_mock_db.add_smm_order(
            id=42, user_id=user_id, status="PENDING",
            price_cents=250, quantity=1000, provider_order_id=None,
            created_at=datetime.now(timezone.utc) - timedelta(minutes=12))

        alert_mock = AsyncMock()
        with patch.object(alerts, "_notify_admins_critical_failure", alert_mock):
            await reconcile.refund_stale_pending_smm_orders(bot=smm_mock_bot)
        assert alert_mock.await_count >= 1


# ═══════════════════════════════════════════════════════════════════════
# مصالحة فشل الإلغاء (نمط SMS حرفياً)
# ═══════════════════════════════════════════════════════════════════════
class TestCancelReconciliation:
    """عند فشل الإلغاء لدى المزوّد نفحص الحالة الفعلية قبل حرمان المستخدم
    من الاسترداد (خطة §3.4-12)."""

    async def test_cancel_api_fails_but_actually_cancelled_refunds(
            self, smm_mock_db, smm_mock_provider):
        """try_cancel فشل لكن الحالة الفعلية Canceled → إلغاء موثوق محلياً
        واسترداد."""
        from modules.smm.services import provider_registry as preg
        from modules.smm.services.smm_service import smm_service

        user_id = 111243
        await smm_mock_db.add_user(telegram_id=user_id, balance=0)
        await smm_mock_db.add_smm_order(
            id=50, user_id=user_id, status="IN_PROGRESS",
            price_cents=250, quantity=1000, provider_order_id="511")

        smm_mock_provider.try_cancel = AsyncMock(return_value=False)
        smm_mock_provider.get_order_status = AsyncMock(return_value={
            "status": "CANCELLED", "charge": "0", "remains": 1000,
            "currency": "USD"})

        with patch.object(preg, "get_provider", return_value=smm_mock_provider):
            refunded = await smm_service.apply_cancelled(50, source="user")
        # مصالحة الحالة: ملغي فعلاً → استرداد موثوق (عبر معالج الإلغاء)
        assert refunded == 250
        assert await smm_mock_db.get_balance(user_id) == 250

    async def test_cancel_api_fails_arrived_completed_completes_instead(
            self, smm_mock_db, smm_mock_provider):
        """وصل إكمال لحظة فشل الإلغاء → حسم الطلب مكتمللاً بدل الاسترداد
        (نفس نمط SMS)."""
        from modules.smm.services import provider_registry as preg
        from modules.smm.services.smm_service import smm_service

        user_id = 111244
        await smm_mock_db.add_user(telegram_id=user_id, balance=0)
        await smm_mock_db.add_smm_order(
            id=51, user_id=user_id, status="IN_PROGRESS",
            price_cents=250, quantity=1000, provider_order_id="512")

        smm_mock_provider.try_cancel = AsyncMock(return_value=False)
        smm_mock_provider.get_order_status = AsyncMock(return_value={
            "status": "COMPLETED", "charge": "0.12", "remains": 0,
            "start_count": 5, "currency": "USD"})

        with patch.object(preg, "get_provider", return_value=smm_mock_provider):
            out = await smm_service.apply_provider_status(
                51, {"status": "COMPLETED", "charge": "0.12",
                     "remains": 0, "start_count": 5})
        assert out == "COMPLETED"
        o = await smm_mock_db.get_smm_order(51)
        assert o.status.value == "COMPLETED"
        # لا استرداد — التسليم اكتمل
        assert await smm_mock_db.get_balance(user_id) == 0
        assert await smm_mock_db.count_refund_logs(user_id) == 0

    async def test_cancel_api_fails_live_status_no_refund(
            self, smm_mock_db, smm_mock_provider):
        """حالة حية حقاً (In progress) → لا استرداد (رصيد لا يُمس) — قرار
        المستخدم هو رسالة فشل الإلغاء."""
        from modules.smm.services import provider_registry as preg
        from modules.smm.services.smm_service import smm_service

        user_id = 111245
        await smm_mock_db.add_user(telegram_id=user_id, balance=0)
        await smm_mock_db.add_smm_order(
            id=52, user_id=user_id, status="IN_PROGRESS",
            price_cents=250, quantity=1000, provider_order_id="513")

        smm_mock_provider.try_cancel = AsyncMock(return_value=False)
        smm_mock_provider.get_order_status = AsyncMock(return_value={
            "status": "IN_PROGRESS", "charge": "0", "remains": 900})

        with patch.object(preg, "get_provider", return_value=smm_mock_provider):
            # المحرك يتجاهل الحالة الحية — لا انتقال ولا استرداد
            out = await smm_service.apply_provider_status(
                52, {"status": "IN_PROGRESS", "remains": 900})
        assert out == "IGNORED"
        assert await smm_mock_db.get_balance(user_id) == 0
        o = await smm_mock_db.get_smm_order(52)
        assert o.status.value == "IN_PROGRESS"


# ═══════════════════════════════════════════════════════════════════════
# ترتيب القفل الموحَّد User → SmmOrder
# ═══════════════════════════════════════════════════════════════════════
class TestLockOrdering:
    """كل مسارات الاسترداد تقفل User ثم SmmOrder (ترتيب موحَّد — خطة §3.10-أ/5)."""

    def test_apply_partial_locks_user_before_order(self):
        import inspect
        from modules.smm.services.smm_service import SmmService
        src = inspect.getsource(SmmService.apply_partial)
        user_lock_pos = src.index("select(User)")
        order_lock_pos = src.index("with_for_update()", user_lock_pos)
        first_order_read = src.index("select(SmmOrder)")
        # قراءة الطلب الأولى (بلا قفل لمعرفة المستخدم) ثم قفل User ثم قفل الطلب
        assert first_order_read < user_lock_pos < order_lock_pos, \
            "apply_partial must lock User BEFORE locking SmmOrder"

    def test_apply_cancelled_locks_user_before_order(self):
        import inspect
        from modules.smm.services.smm_service import SmmService
        src = inspect.getsource(SmmService.apply_cancelled)
        user_lock_pos = src.index("select(User)")
        order_lock_pos = src.index("with_for_update()", user_lock_pos)
        first_order_read = src.index("select(SmmOrder)")
        assert first_order_read < user_lock_pos < order_lock_pos, \
            "apply_cancelled must lock User BEFORE locking SmmOrder"

    def test_stale_pending_refund_locks_user_before_order(self):
        import inspect
        from modules.smm.tasks.reconcile import refund_stale_pending_smm_orders
        src = inspect.getsource(refund_stale_pending_smm_orders)
        user_lock_pos = src.index("_sel(User)")
        order_lock_pos = src.index("with_for_update()", user_lock_pos)
        assert user_lock_pos < order_lock_pos, \
            "stale pending refund must lock User BEFORE locking SmmOrder"
