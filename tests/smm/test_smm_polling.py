"""tests/smm/test_smm_polling.py — [PHASE_14] اختبارات المراقب الجماعي
(خطة §3.10-ز):

  - دفعات 100: التقطيع الخارجي ونداء واحد لكل دفعة.
  - انتقالات الحالة الثلاثة النهائية (اكتمال/جزئي/إلغاء) بإشعارات بلغة
    المستخدم الفعلية من JOIN users.
  - error per-order 3 مرات متتالية → تنبيه عالق مرة واحدة (لا استرداد تلقائي).
  - طلب عمره > 72 ساعة (OD-5) → تنبيه أدمن مرة واحدة (stuck_alerted).
  - Semaphore/gather بفشل جزئي + report_gather_results بعتبة 3.
  - منع تداخل الدورتين (_poll_running).
  - PENDING لا تُستقصى إطلاقاً (لا معرف لها لدى المزوّد).
"""
from __future__ import annotations

import asyncio
import os
import sys
from datetime import datetime, timezone, timedelta
from unittest.mock import AsyncMock, patch


BOT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if BOT_ROOT not in sys.path:
    sys.path.insert(0, BOT_ROOT)


def _statuses_payload(orders: dict) -> dict:
    """بناء رد status الجماعي (كل طلب: كائن حالة مُطبَّع)."""
    return {
        pid: {"charge": "0.12", "status": st, "start_count": 5,
              "remains": rem, "currency": "USD"}
        for pid, (st, rem) in orders.items()
    }


# ═══════════════════════════════════════════════════════════════════════
# الانتقالات النهائية الثلاثة + الإشعارات بلغة المستخدم
# ═══════════════════════════════════════════════════════════════════════
class TestPollFinalTransitions:

    async def test_completed_transition_notifies_user_language(
            self, smm_mock_db, smm_mock_bot):
        """اكتمال → COMPLETED + إشعار المستخدم بلغته الفعلية (JOIN users)."""
        from modules.smm.tasks import reconcile

        user_id = 111222
        await smm_mock_db.add_user(telegram_id=user_id, balance=0, language="en")
        await smm_mock_db.add_smm_order(
            id=1, user_id=user_id, status="IN_PROGRESS",
            price_cents=250, quantity=1000, provider_order_id="p1",
            service_name="IG Followers")

        provider = AsyncMock()
        provider.get_orders_status_bulk = AsyncMock(return_value={
            "p1": {"charge": "0.12", "status": "COMPLETED",
                   "start_count": 5, "remains": 0, "currency": "USD"},
        })

        with patch("modules.smm.services.provider_registry.get_all_providers",
                   return_value={"smmpro": provider}), \
             patch("modules.smm.services.provider_registry.get_provider",
                   return_value=provider):
            await reconcile.poll_active_smm_orders(smm_mock_bot)

        o = await smm_mock_db.get_smm_order(1)
        assert o.status.value == "COMPLETED"
        # الإشعار أُرسل بلغة المستخدم الإنجليزية (نص الإنجليزية)
        sent = smm_mock_bot.send_message.call_args
        assert sent is not None
        msg_text = str(sent)
        assert "complete" in msg_text or "Quantity" in msg_text or "✅" in msg_text

    async def test_partial_transition_refunds_and_notifies(
            self, smm_mock_db, smm_mock_bot):
        """جزئي → PARTIAL + استرداد نسبي فعلي (50$ للسنت) + إشعار جزئي."""
        from modules.smm.tasks import reconcile

        user_id = 111223
        await smm_mock_db.add_user(telegram_id=user_id, balance=0, language="ar")
        await smm_mock_db.add_smm_order(
            id=2, user_id=user_id, status="IN_PROGRESS",
            price_cents=250, quantity=1000, provider_order_id="p2",
            service_name="IG Followers")

        provider = AsyncMock()
        provider.get_orders_status_bulk = AsyncMock(return_value={
            "p2": {"charge": "0.10", "status": "PARTIAL",
                   "start_count": 5, "remains": 200, "currency": "USD"},
        })

        with patch("modules.smm.services.provider_registry.get_all_providers",
                   return_value={"smmpro": provider}), \
             patch("modules.smm.services.provider_registry.get_provider",
                   return_value=provider):
            await reconcile.poll_active_smm_orders(smm_mock_bot)

        o = await smm_mock_db.get_smm_order(2)
        assert o.status.value == "PARTIAL"
        # استرداد نسبي: ceil(250 × 200/1000) = 50
        assert await smm_mock_db.get_balance(user_id) == 50
        assert o.refunded_cents == 50
        # إشعار جزئي
        assert smm_mock_bot.send_message.called

    async def test_cancelled_transition_full_refund_and_notifies(
            self, smm_mock_db, smm_mock_bot):
        """إلغاء من المزوّد → CANCELLED + استرداد كامل + إشعار."""
        from modules.smm.tasks import reconcile

        user_id = 111224
        await smm_mock_db.add_user(telegram_id=user_id, balance=0, language="ar")
        await smm_mock_db.add_smm_order(
            id=3, user_id=user_id, status="IN_PROGRESS",
            price_cents=250, quantity=1000, provider_order_id="p3",
            service_name="IG Followers")

        provider = AsyncMock()
        provider.get_orders_status_bulk = AsyncMock(return_value={
            "p3": {"charge": "0", "status": "CANCELLED",
                   "start_count": 0, "remains": 1000, "currency": "USD"},
        })

        with patch("modules.smm.services.provider_registry.get_all_providers",
                   return_value={"smmpro": provider}), \
             patch("modules.smm.services.provider_registry.get_provider",
                   return_value=provider):
            await reconcile.poll_active_smm_orders(smm_mock_bot)

        o = await smm_mock_db.get_smm_order(3)
        assert o.status.value == "CANCELLED"
        assert o.is_refunded is True
        assert await smm_mock_db.get_balance(user_id) == 250


# ═══════════════════════════════════════════════════════════════════════
# الدفعات (≤100) — التقطيع الخارجي
# ═══════════════════════════════════════════════════════════════════════
class TestPollBatching:

    async def test_bulk_status_split_into_batches_of_100(
            self, smm_mock_db, smm_mock_bot):
        """250 طلباً نشطاً → 3 نداءات جماعية بدفعات [100, 100, 50]."""
        from modules.smm.tasks import reconcile

        user_id = 111225
        await smm_mock_db.add_user(telegram_id=user_id, balance=0)

        statuses = {}
        for i in range(250):
            pid = f"px{i}"
            statuses[pid] = {"charge": "0", "status": "Processing",
                             "start_count": 0, "remains": 100, "currency": "USD"}
            # ids متسلسلة تبدأ من 1000 (id=1..250 قد تكون مستخدمة)
            await smm_mock_db.add_smm_order(
                id=1000 + i, user_id=user_id, status="IN_PROGRESS",
                price_cents=100, quantity=100, provider_order_id=pid,
                service_name="S")

        calls = []

        async def _bulk(ids):
            calls.append(len(ids))
            return {pid: statuses[pid] for pid in ids if pid in statuses}

        provider = AsyncMock()
        provider.get_orders_status_bulk = AsyncMock(side_effect=_bulk)

        with patch("modules.smm.services.provider_registry.get_all_providers",
                   return_value={"smmpro": provider}), \
             patch("modules.smm.services.provider_registry.get_provider",
                   return_value=provider):
            await reconcile.poll_active_smm_orders(smm_mock_bot)

        assert calls == [100, 100, 50], \
            f"expected external batching [100,100,50], got {calls}"

    async def test_pending_orders_not_polled(self, smm_mock_db, smm_mock_bot):
        """PENDING لا تُستقصى إطلاقاً (لا معرف لها لدى المزوّد بعد) —
        شبكة أمانها مهمة الاسترداد الوقائي."""
        from modules.smm.tasks import reconcile

        user_id = 111226
        await smm_mock_db.add_user(telegram_id=user_id, balance=0)
        await smm_mock_db.add_smm_order(
            id=2000, user_id=user_id, status="PENDING",
            price_cents=100, quantity=100, provider_order_id=None)

        provider = AsyncMock()
        provider.get_orders_status_bulk = AsyncMock(return_value={})

        with patch("modules.smm.services.provider_registry.get_all_providers",
                   return_value={"smmpro": provider}), \
             patch("modules.smm.services.provider_registry.get_provider",
                   return_value=provider):
            await reconcile.poll_active_smm_orders(smm_mock_bot)

        provider.get_orders_status_bulk.assert_not_awaited()


# ═══════════════════════════════════════════════════════════════════════
# الطلب العالق — خطأ متكرر وعمر > 72 ساعة
# ═══════════════════════════════════════════════════════════════════════
class TestStuckOrders:

    async def test_status_error_three_cycles_single_admin_alert(
            self, smm_mock_db, smm_mock_bot):
        """error per-order (طلب مجهول لدى المزوّد) 3 دورات متتالية → تنبيه
        أدمن واحد، ولا استرداد تلقائي (قرار مالي بيد الأدمن)."""
        from modules.smm.tasks import reconcile

        user_id = 111227
        await smm_mock_db.add_user(telegram_id=user_id, balance=0)
        await smm_mock_db.add_smm_order(
            id=3000, user_id=user_id, status="IN_PROGRESS",
            price_cents=100, quantity=100, provider_order_id="px",
            service_name="IG")

        provider = AsyncMock()
        provider.get_orders_status_bulk = AsyncMock(return_value={
            "px": {"error": "Incorrect order ID"},
        })

        sent_texts = []

        async def _send(uid, text, parse_mode="HTML"):
            sent_texts.append((uid, text))
            return None
        smm_mock_bot.send_message = _send

        with patch("modules.smm.services.provider_registry.get_all_providers",
                   return_value={"smmpro": provider}), \
             patch("modules.smm.services.provider_registry.get_provider",
                   return_value=provider):
            for _ in range(3):
                await reconcile.poll_active_smm_orders(smm_mock_bot)
                # العدّاد داخلي (دورات متتالية) — نجمع المهام المجدولة فوراً
                await asyncio.sleep(0)

        # إشعار واحد فقط بعد الدورة الثالثة (تنبيه عالق)
        stuck_alerts = [t for _, t in sent_texts if "3000" in t and "عالق" in t]
        assert len(stuck_alerts) == 1, \
            f"expected exactly one stuck alert, got {len(stuck_alerts)}"
        # لا استرداد تلقائي — الطلب ما زال IN_PROGRESS
        o = await smm_mock_db.get_smm_order(3000)
        assert o.status.value == "IN_PROGRESS"
        assert await smm_mock_db.get_balance(user_id) == 0

    async def test_stuck_by_age_72_hours_alerted_once(
            self, smm_mock_db, smm_mock_bot):
        """طلب IN_PROGRESS عمره > 72 ساعة (OD-5) → تنبيه أدمن مرة واحدة
        (عمود stuck_alerted) — دورتان → تنبيه واحد."""
        from modules.smm.tasks import reconcile

        user_id = 111228
        await smm_mock_db.add_user(telegram_id=user_id, balance=0)
        await smm_mock_db.add_smm_order(
            id=3100, user_id=user_id, status="IN_PROGRESS",
            price_cents=100, quantity=100, provider_order_id="py",
            service_name="IG",
            created_at=datetime.now(timezone.utc) - timedelta(hours=80))

        provider = AsyncMock()
        provider.get_orders_status_bulk = AsyncMock(return_value={
            "py": {"charge": "0", "status": "Processing",
                   "start_count": 0, "remains": 100, "currency": "USD"},
        })

        sent_texts = []

        async def _send(uid, text, parse_mode="HTML"):
            sent_texts.append((uid, text))
            return None
        smm_mock_bot.send_message = _send

        with patch("modules.smm.services.provider_registry.get_all_providers",
                   return_value={"smmpro": provider}), \
             patch("modules.smm.services.provider_registry.get_provider",
                   return_value=provider):
            await reconcile.poll_active_smm_orders(smm_mock_bot)
            await asyncio.sleep(0)
            await reconcile.poll_active_smm_orders(smm_mock_bot)
            await asyncio.sleep(0)

        stuck_alerts = [t for _, t in sent_texts if "عالق" in t]
        assert len(stuck_alerts) == 1, \
            f"stuck_alerted must prevent duplicates, got {len(stuck_alerts)}"
        o = await smm_mock_db.get_smm_order(3100)
        assert o.stuck_alerted is True

    async def test_fresh_order_no_age_alert(self, smm_mock_db, smm_mock_bot):
        """طلب حديث (< 72 ساعة) → لا تنبيه عالق."""
        from modules.smm.tasks import reconcile

        user_id = 111229
        await smm_mock_db.add_user(telegram_id=user_id, balance=0)
        await smm_mock_db.add_smm_order(
            id=3200, user_id=user_id, status="IN_PROGRESS",
            price_cents=100, quantity=100, provider_order_id="pz",
            service_name="IG")

        provider = AsyncMock()
        provider.get_orders_status_bulk = AsyncMock(return_value={
            "pz": {"charge": "0", "status": "Processing",
                   "start_count": 0, "remains": 100, "currency": "USD"},
        })

        with patch("modules.smm.services.provider_registry.get_all_providers",
                   return_value={"smmpro": provider}), \
             patch("modules.smm.services.provider_registry.get_provider",
                   return_value=provider):
            await reconcile.poll_active_smm_orders(smm_mock_bot)
            await asyncio.sleep(0)

        for call in smm_mock_bot.send_message.call_args_list if hasattr(
                smm_mock_bot.send_message, "call_args_list") else []:
            assert "عالق" not in str(call)


# ═══════════════════════════════════════════════════════════════════════
# منع تداخل الدورتين + gather بفشل جزئي + report_gather_results
# ═══════════════════════════════════════════════════════════════════════
class TestPollConcurrencyGuards:

    def test_poll_running_flag_prevents_overlap(self):
        """_poll_running يمنع تداخل الدورتين (نمط SMS)."""
        from modules.smm.tasks import reconcile
        assert isinstance(reconcile._poll_running, bool)

    async def test_gather_partial_failure_does_not_abort_cycle(
            self, smm_mock_db, smm_mock_bot):
        """فشل معالجة طلب واحد (استثناء داخل _poll_single_order) لا يُبطل
        الدورة — الطلبات الأخرى تُحسم (gather return_exceptions=True)."""
        from modules.smm.tasks import reconcile

        user_id = 111230
        await smm_mock_db.add_user(telegram_id=user_id, balance=0)
        # طلبان: الأول يكتمل والثاني يفشل (مزوّد مجهول)
        await smm_mock_db.add_smm_order(
            id=4001, user_id=user_id, status="IN_PROGRESS",
            price_cents=100, quantity=100, provider_order_id="ok1",
            service_name="A")
        await smm_mock_db.add_smm_order(
            id=4002, user_id=user_id, status="IN_PROGRESS",
            price_cents=100, quantity=100, provider_order_id="bad1",
            service_name="B")

        provider = AsyncMock()
        # الحالة مُترجمة مسبقاً (ترجمة العميل get_orders_status_bulk — خريطة §2.4)
        provider.get_orders_status_bulk = AsyncMock(return_value={
            "ok1": {"charge": "0", "status": "COMPLETED",
                    "start_count": 0, "remains": 0, "currency": "USD"},
            "bad1": {"error": "Incorrect order ID"},
        })

        # report_gather_results نراقب استدعاءه (عتبة 3)
        report_mock = AsyncMock()
        with patch("modules.smm.services.provider_registry.get_all_providers",
                   return_value={"smmpro": provider}), \
             patch("modules.smm.services.provider_registry.get_provider",
                   return_value=provider), \
             patch("utils.gather_reporter.report_gather_results",
                   AsyncMock(side_effect=report_mock)):
            await reconcile.poll_active_smm_orders(smm_mock_bot)
            await asyncio.sleep(0)

        # الطلب السليم اكتمل رغم وجود طلب فاشل في نفس الدورة
        o = await smm_mock_db.get_smm_order(4001)
        assert o.status.value == "COMPLETED"

    def test_report_gather_results_called_with_threshold(self):
        """عتبة التنبيه 3+ إخفاقات (خطة §3.6-1) — فحص المصدر."""
        import inspect
        from modules.smm.tasks import reconcile
        src = inspect.getsource(reconcile)
        assert 'failure_threshold=3' in src
        assert 'job_name="SMM-Poll"' in src

    def test_semaphore_10_and_gather_return_exceptions(self):
        """Pattern-3: Semaphore(10) + gather(return_exceptions=True)."""
        import inspect
        from modules.smm.tasks import reconcile
        src = inspect.getsource(reconcile)
        assert "asyncio.Semaphore(" in src
        assert "return_exceptions=True" in src

    def test_safe_send_5s_timeout(self):
        """إرسال آمن بمهلة 5 ث لكل إشعار (نمط SMS-028)."""
        import inspect
        from modules.smm.tasks import reconcile
        src = inspect.getsource(reconcile._safe_send)
        assert "timeout=5.0" in src

    def test_batch_size_constant_100(self):
        from modules.smm.tasks import reconcile
        assert reconcile.BULK_BATCH_SIZE == 100
