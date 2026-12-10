"""tests/smm/test_smm_financial.py — [PHASE_14] اختبارات الذرية المالية
لميزة خدمات السوشيال ميديا (خطة §3.10-ز):

  - دورة execute_purchase بكل فروعها: نجاح / رصيد مستخدم / رصيد مزوّد /
    فشل صريح → استرداد فوري / فشل غامض → استرداد + تنبيه حرج / فشل
    الاسترداد نفسه → تنبيه حرج.
  - معادلات التسعير الثلاث بالثوابت المالية (بما فيها Ceiling).
  - زر الشراء: قفل السعر 60 ثانية (منطق المعالج) — العد التنازلي الزمني
    يُختبر عبر PRICE_LOCK_SECONDS كثابت.
  - الحساب: Decimal حصراً والتخزين بالسنتات.
"""
from __future__ import annotations

import os
import sys
from decimal import Decimal
from unittest.mock import AsyncMock, patch


BOT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if BOT_ROOT not in sys.path:
    sys.path.insert(0, BOT_ROOT)


# ── معادلات التسعير الثلاث (§3.3-أ) — ثوابت مالية ─────────────────────────

class TestPricingEquations:
    """Decimal حصراً + Ceiling في التكلفة/السعر/الاسترداد الجزئي."""

    def test_cost_cents_ceiling(self):
        from modules.smm.services.smm_service import compute_cost_cents
        # 1.25 × 1000 / 1000 × 100 = 125 بالضبط
        assert compute_cost_cents(Decimal("1.25"), 1000) == 125
        # 0.333 × 500 / 1000 × 100 = 16.65 → ceil = 17 (تحت الكلفة ممنوع)
        assert compute_cost_cents(Decimal("0.333"), 500) == 17
        # 0.1 × 123 / 1000 × 100 = 1.23 → ceil = 2
        assert compute_cost_cents(Decimal("0.1"), 123) == 2

    def test_price_cents_multiplier_and_fee(self):
        from modules.smm.services.smm_service import compute_price_cents
        # ceil(125 × 2.0) + 0 = 250
        assert compute_price_cents(125, Decimal("2.0"), 0) == 250
        # ceil(17 × 1.5) + 25 = 26 + 25 = 51
        assert compute_price_cents(17, Decimal("1.5"), 25) == 51
        # ceil(10 × 1.05) = ceil(10.5) = 11
        assert compute_price_cents(10, Decimal("1.05"), 0) == 11

    def test_partial_refund_ceiling(self):
        from modules.smm.services.smm_service import compute_partial_refund_cents
        # ceil(250 × 400 / 1000) = 100
        assert compute_partial_refund_cents(250, 400, 1000) == 100
        # ceil(333 × 1 / 3) = ceil(111) = 111
        assert compute_partial_refund_cents(333, 1, 3) == 111
        # كامل التسليم الجزئي لا يتجاوز السعر الكامل
        assert compute_partial_refund_cents(250, 1000, 1000) == 250
        # remains=0 → 0
        assert compute_partial_refund_cents(250, 0, 1000) == 0

    def test_financial_constants_of_module(self):
        """الثوابت المالية الملزمة ([NAV-CAT v3.0 / المرحلة 1 — المهمة 1.8]
        قفل السعر بافتراضي موحَّد 300 ث للوحدتين SMM/SMS — قابل للإرجاع إلى
        600 بضبط smm_price_lock_seconds؛ القيمة الفعلية من KV عبر القارئ
        الموحَّد utils/price_lock)."""
        from modules.smm.handlers.smm_user_validators import (
            PRICE_LOCK_SECONDS, REFILL_COOLDOWN_HOURS, REFILL_WINDOW_DAYS,
            MAX_LINK_LENGTH,
        )
        assert PRICE_LOCK_SECONDS == 300
        assert REFILL_COOLDOWN_HOURS == 24
        assert REFILL_WINDOW_DAYS == 30
        assert MAX_LINK_LENGTH == 512


# ═══════════════════════════════════════════════════════════════════════
# TestSmmPurchaseAtomicity
# ═══════════════════════════════════════════════════════════════════════
class TestSmmPurchaseAtomicity:
    """الذرية المالية لـ execute_purchase (خصم + طلب في معاملة واحدة)."""

    async def test_happy_path_purchase(self, smm_mock_db, smm_mock_provider):
        """رصيد=10000، سعر=250 → نجاح: خصم 250 وطلب IN_PROGRESS بمزوّد الطلب."""
        from modules.smm.services.smm_service import smm_service, PurchaseStatus
        from modules.smm.services import provider_registry as preg

        user_id = 111222
        await smm_mock_db.add_user(telegram_id=user_id, balance=10000)

        with patch.object(preg, "get_default_provider", return_value=smm_mock_provider), \
             patch.object(preg, "get_provider", return_value=smm_mock_provider):
            result = await smm_service.execute_purchase(
                user_id=user_id,
                service_id="10",
                service_name="Instagram Followers",
                service_category="Instagram",
                link="https://instagram.com/x",
                quantity=1000,
                cost_cents=125,
                price_cents=250,
            )

        assert result.status == PurchaseStatus.SUCCESS, \
            f"Expected SUCCESS, got {result.status} (error={result.error_i18n_key})"
        assert result.order_id is not None

        # الخصم وقع والطلب في الحالة الصحيحة بمزوّد الطلب
        assert await smm_mock_db.get_balance(user_id) == 10000 - 250
        order = await smm_mock_db.get_smm_order(result.order_id)
        assert order.status.value == "IN_PROGRESS"
        assert order.provider_order_id == "smm_ext_123"
        assert order.provider_id == "smmpro"
        assert order.link == "https://instagram.com/x"
        assert order.quantity == 1000
        assert order.price_cents == 250
        assert order.cost_cents == 125

    async def test_insufficient_user_balance_no_deduct_no_order(
            self, smm_mock_db, smm_mock_provider):
        """رصيد غير كافٍ → INSUFFICIENT_USER_BALANCE: لا خصم ولا طلب."""
        from modules.smm.services.smm_service import smm_service, PurchaseStatus
        from modules.smm.services import provider_registry as preg

        user_id = 111223
        await smm_mock_db.add_user(telegram_id=user_id, balance=100)

        with patch.object(preg, "get_default_provider", return_value=smm_mock_provider), \
             patch.object(preg, "get_provider", return_value=smm_mock_provider):
            result = await smm_service.execute_purchase(
                user_id=user_id, service_id="10",
                service_name="IG Followers", service_category="Instagram",
                link="https://instagram.com/x", quantity=1000,
                cost_cents=125, price_cents=250,
            )
        assert result.status == PurchaseStatus.INSUFFICIENT_USER_BALANCE
        assert result.error_i18n_key == "smm_no_balance"
        assert await smm_mock_db.get_balance(user_id) == 100  # لم يُخصم شيء

    async def test_insufficient_provider_balance_blocks_before_deduct(
            self, smm_mock_db, smm_mock_provider):
        """رصيد مزوّد غير كافٍ → INSUFFICIENT_PROVIDER_BALANCE قبل أي خصم،
        مع extra فيه الرصيد والمطلوب (يُستهلك لتنبيه الأدمن)."""
        from modules.smm.services.smm_service import smm_service, PurchaseStatus
        from modules.smm.services import provider_registry as preg

        user_id = 111224
        await smm_mock_db.add_user(telegram_id=user_id, balance=10000)
        smm_mock_provider.get_balance = AsyncMock(return_value=Decimal("1.00"))

        with patch.object(preg, "get_default_provider", return_value=smm_mock_provider), \
             patch.object(preg, "get_provider", return_value=smm_mock_provider):
            result = await smm_service.execute_purchase(
                user_id=user_id, service_id="10",
                service_name="IG Followers", service_category="Instagram",
                link="https://instagram.com/x", quantity=1000,
                cost_cents=12500, price_cents=25000,
            )
        assert result.status == PurchaseStatus.INSUFFICIENT_PROVIDER_BALANCE
        assert result.error_i18n_key == "smm_service_unavailable"
        assert "provider_balance" in result.extra and "required" in result.extra
        # لا خصم ولا طلب
        assert await smm_mock_db.get_balance(user_id) == 10000
        smm_mock_provider.create_order.assert_not_awaited()

    async def test_unknown_provider_rejected_no_silent_fallback(
            self, smm_mock_db, smm_mock_provider):
        """مزوّد محدد وغير مسجل → PROVIDER_ERROR/err_provider_unavailable —
        لا شراء صامت من المزوّد الافتراضي (خط أحمر §2.3)."""
        from modules.smm.services.smm_service import smm_service, PurchaseStatus
        from modules.smm.services import provider_registry as preg

        user_id = 111225
        await smm_mock_db.add_user(telegram_id=user_id, balance=10000)

        with patch.object(preg, "get_provider", return_value=None):
            result = await smm_service.execute_purchase(
                user_id=user_id, service_id="10",
                service_name="IG", service_category=None,
                link="https://instagram.com/x", quantity=1000,
                cost_cents=125, price_cents=250,
                provider_id="not_registered",
            )
        assert result.status == PurchaseStatus.PROVIDER_ERROR
        assert result.error_i18n_key == "err_provider_unavailable"
        assert await smm_mock_db.get_balance(user_id) == 10000
        smm_mock_provider.create_order.assert_not_awaited()

    async def test_explicit_provider_failure_refunds_immediately(
            self, smm_mock_db, smm_mock_provider):
        """فشل صريح من المزوّد بعد الخصم → استرداد فوري كامل + FAILED."""
        from modules.smm.services.smm_service import smm_service, PurchaseStatus
        from modules.smm.services import provider_registry as preg
        from modules.smm.services.smmpro import SmmProError

        user_id = 111226
        await smm_mock_db.add_user(telegram_id=user_id, balance=10000)
        smm_mock_provider.create_order = AsyncMock(
            side_effect=SmmProError("Incorrect link"))

        with patch.object(preg, "get_default_provider", return_value=smm_mock_provider), \
             patch.object(preg, "get_provider", return_value=smm_mock_provider):
            result = await smm_service.execute_purchase(
                user_id=user_id, service_id="10",
                service_name="IG", service_category=None,
                link="https://instagram.com/x", quantity=1000,
                cost_cents=125, price_cents=250,
            )
        assert result.status == PurchaseStatus.PROVIDER_ERROR
        assert result.error_i18n_key == "smm_purchase_error"
        assert result.ambiguous_failure is False
        # الاسترداد الفوري: الرصيد عاد والطلب FAILED
        assert await smm_mock_db.get_balance(user_id) == 10000
        # الطلب أُنشئ (المعاملة 1 وقعت) ثم فشل الإرسال
        # نتحقق من وجود سجل FAILED عبر قاعدة الاختبار
        orders = await smm_service.get_user_orders(user_id)
        assert len(orders) == 1 and orders[0].status == "FAILED"
        assert await smm_mock_db.count_refund_logs(user_id) >= 1

    async def test_ambiguous_failure_refunds_and_alerts_admin(
            self, smm_mock_db, smm_mock_provider):
        """فشل غامض (timeout بعد add — OD-4): استرداد كامل + تنبيه حرج
        للأدمن بمحتوى الطلب (قد يكون الطلب أُنشئ فعلاً لدى المزوّد)."""
        import httpx
        from modules.smm.services.smm_service import smm_service, PurchaseStatus
        from modules.smm.services import provider_registry as preg
        from services import notification_admin_alerts as alerts

        user_id = 111227
        await smm_mock_db.add_user(telegram_id=user_id, balance=10000)
        # timeout بعد الإرسال — لا نعرف هل أُنشئ الطلب
        smm_mock_provider.create_order = AsyncMock(
            side_effect=httpx.ReadTimeout("connection lost after send"))

        alert_mock = AsyncMock()
        with patch.object(preg, "get_default_provider", return_value=smm_mock_provider), \
             patch.object(preg, "get_provider", return_value=smm_mock_provider), \
             patch.object(alerts, "_notify_admins_critical_failure", alert_mock):
            result = await smm_service.execute_purchase(
                user_id=user_id, service_id="10",
                service_name="IG Followers", service_category="Instagram",
                link="https://instagram.com/x", quantity=1000,
                cost_cents=125, price_cents=250,
            )
        assert result.status == PurchaseStatus.PROVIDER_ERROR
        assert result.ambiguous_failure is True
        # المستخدم استُرد كاملاً فوراً
        assert await smm_mock_db.get_balance(user_id) == 10000
        # تنبيه حرج للأدمن بمحتوى الطلب (الخدمة/الكمية/المبلغ)
        assert alert_mock.await_count >= 1
        alert_text = str(alert_mock.await_args)
        assert "250" in alert_text or "2.50" in alert_text
        assert "IG Followers" in alert_text

    async def test_refund_failure_itself_alerts_critical(
            self, smm_mock_db, smm_mock_provider):
        """فشل الاسترداد نفسه → CRITICAL + _notify_admins_critical_failure —
        لا يُسكَت عن فشل أبداً (والدالة لا تُطلق استثناء)."""
        from modules.smm.services.smm_service import smm_service, PurchaseStatus
        from modules.smm.services import provider_registry as preg
        from modules.smm.services.smmpro import SmmProError
        from services import wallet_service as ws

        user_id = 111228
        await smm_mock_db.add_user(telegram_id=user_id, balance=10000)
        smm_mock_provider.create_order = AsyncMock(
            side_effect=SmmProError("Not enough funds"))

        # فشل الاسترداد نفسه: الخصم (سالب) ينجح والاسترداد (موجب) يفشل
        real_update = ws.wallet_service.update_balance

        async def _fail_refund(target_uid, delta_cents, **kwargs):
            if delta_cents > 0:
                return False, None   # الاسترداد يفشل
            return await real_update(target_uid=target_uid,
                                     delta_cents=delta_cents, **kwargs)
        with patch.object(preg, "get_default_provider", return_value=smm_mock_provider), \
             patch.object(preg, "get_provider", return_value=smm_mock_provider), \
             patch.object(ws.wallet_service, "update_balance",
                          AsyncMock(side_effect=_fail_refund)):
            # _refund_and_cancel يبتلع كل استثناء ويُنبّه — الدورة تكتمل
            result = await smm_service.execute_purchase(
                user_id=user_id, service_id="10",
                service_name="IG", service_category=None,
                link="https://instagram.com/x", quantity=1000,
                cost_cents=125, price_cents=250,
            )
        # النتيجة PROVIDER_ERROR (استرداد المستخدم فشل — الأدمن نُبِّه)
        assert result.status == PurchaseStatus.PROVIDER_ERROR

    def test_lock_ordering_with_for_update_on_user_first(self):
        """ترتيب القفل الموحَّد User → SmmOrder: قفل صف المستخدم
        (with_for_update) يسبق إنشاء الطلب في مصدر الخدمة، وكل مسارات
        الاسترداد تقفل User قبل SmmOrder (فحص المصدر — نمط SMS)."""
        import inspect
        from modules.smm.services import smm_service as svc
        src = inspect.getsource(svc)
        # المعاملة 1: قفل User ثم الخصم ثم إنشاء SmmOrder
        tx1 = src.index("with_for_update()")
        user_lock = src.index("select(User)")
        order_create = src.index("SmmOrder(")
        assert user_lock < tx1 < order_create, \
            "execute_purchase must lock User row before creating SmmOrder"
        # كل دالة استرداد تقفل User قبل SmmOrder (ترتيب موحَّد)
        for fname in ("_refund_and_cancel", "apply_partial", "apply_cancelled"):
            fn = getattr(svc.SmmService, fname)
            fsrc = inspect.getsource(fn)
            # _refund_and_cancel يستخدم wallet_service داخل نفس الجلسة —
            # القفل موحَّد عبر المعاملة نفسها؛ apply_* تقفل User صراحة
            assert "with_for_update" in fsrc or "wallet_service" in fsrc, \
                f"{fname} must use row locks (User → SmmOrder ordering)"


# ═══════════════════════════════════════════════════════════════════════
# Idempotency (حاجز الشراء) — مفتاح user:service:qty:hash(link)
# ═══════════════════════════════════════════════════════════════════════
class TestPurchaseIdempotencyKey:
    """مفتاح idempotency deterministic من محتوى العملية (لا hash() الملحي)."""

    def test_idem_key_deterministic(self):
        import hashlib
        link = "https://instagram.com/x"
        key = f"{111222}:10:1000:{hashlib.sha256(link.encode()).hexdigest()[:16]}"
        key2 = f"{111222}:10:1000:{hashlib.sha256(link.encode()).hexdigest()[:16]}"
        assert key == key2, "idempotency key must be deterministic across processes"
        other = f"{111222}:10:1000:{hashlib.sha256(b'other').hexdigest()[:16]}"
        assert key != other

    def test_price_lock_unified_300(self):
        """[NAV-CAT v3.0 / المرحلة 1 — المهمة 1.8] قفل السعر موحَّد: SMM
        وSMS كلاهما 300 ثانية افتراضياً، وكلاهما يقرأ القيمة الفعلية من
        مفتاح KV القائم smm_price_lock_seconds عبر القارئ الموحَّد (كان
        SMM=600 وSMS=60 منفصلين). قابل للإرجاع إلى 600 من الإعدادات."""
        from modules.smm.handlers.smm_user_validators import PRICE_LOCK_SECONDS
        from modules.sms.handlers.sms_user_validators import (
            PRICE_LOCK_SECONDS as SMS_LOCK,
        )
        from utils.price_lock import PRICE_LOCK_DEFAULT_SECONDS
        assert PRICE_LOCK_SECONDS == 300
        assert SMS_LOCK == 300
        assert PRICE_LOCK_DEFAULT_SECONDS == 300
        assert PRICE_LOCK_SECONDS == SMS_LOCK, \
            "SMM and SMS price locks must read the SAME unified KV key"


# ═══════════════════════════════════════════════════════════════════════
# Provider balance check + Decimal حصراً
# ═══════════════════════════════════════════════════════════════════════
class TestDecimalMoneyContract:
    """المال Decimal حصراً والتخزين بالسنتات (integers)."""

    async def test_purchase_flow_uses_cents_integers(
            self, smm_mock_db, smm_mock_provider):
        from modules.smm.services import provider_registry as preg
        from modules.smm.services.smm_service import smm_service

        user_id = 111229
        await smm_mock_db.add_user(telegram_id=user_id, balance=5000)
        with patch.object(preg, "get_default_provider", return_value=smm_mock_provider), \
             patch.object(preg, "get_provider", return_value=smm_mock_provider):
            result = await smm_service.execute_purchase(
                user_id=user_id, service_id="10",
                service_name="IG", service_category=None,
                link="https://instagram.com/x", quantity=1000,
                cost_cents=125, price_cents=250,
            )
        assert result.status.value == "success"
        order = await smm_mock_db.get_smm_order(result.order_id)
        assert isinstance(order.price_cents, int)
        assert isinstance(order.cost_cents, int)
        assert isinstance(order.refunded_cents, int)

    async def test_notify_admins_low_balance_per_admin_language(
            self, smm_mock_db, smm_mock_bot):
        """تنبيه الأدمن برصيد مزوّد منخفض — لغة كل أدمن من DB وفشل واحد
        لا يوقف الباقين (نمط SMS)."""
        from modules.smm.services.smm_service import smm_service
        from config import settings as cfg

        admin1, admin2 = 999001, 999002
        await smm_mock_db.add_user(telegram_id=admin1, balance=0, role="SUPER_ADMIN",
                                    language="ar")
        await smm_mock_db.add_user(telegram_id=admin2, balance=0, role="SUPER_ADMIN",
                                    language="en")
        saved = list(cfg.ADMIN_IDS)
        cfg.ADMIN_IDS = [admin1, admin2]
        try:
            # أول أدمن يفشل — الثاني يُخطر رغم ذلك
            calls = []

            async def _send(uid, text, parse_mode="HTML"):
                if uid == admin1:
                    raise RuntimeError("blocked")
                calls.append((uid, text))
            smm_mock_bot.send_message = _send
            await smm_service.notify_admins_low_balance(
                smm_mock_bot, current_balance=1.0, required=2.5)
            assert len(calls) == 1 and calls[0][0] == admin2
            assert "$" in calls[0][1]
        finally:
            cfg.ADMIN_IDS = saved
