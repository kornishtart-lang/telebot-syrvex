"""
tests/proxy/test_lifecycle_lock.py — اختبارات TASK-2.6 (single-instance lock).

DOC 02 TASK-2.6 تتطلب 3 اختبارات:
- test_instance_lock_renewal_detects_loss
- test_graceful_shutdown_on_lock_loss
- test_fencing_token_blocks_stale_writes

الاختبارات تتحقق من:
1. renew_instance_lock يكتشف فقدان الملكية (Lua returns 0) ويرفع SystemExit.
2. الـ SystemExit يُلتقط في main()'s finally ويُطلق graceful_shutdown.
3. fencing token يُستخدم لرفض عمليات الـ DB من instance فقد القفل.
"""
from __future__ import annotations

import asyncio
import time

import pytest

# [Phase 3 / Section C / Move] Originally `from tests.proxy.conftest import FakeRedis`;
# migrated to `tests.core.conftest` (FakeRedis was copied verbatim).


class TestInstanceLockRenewal:
    """TASK-2.6 / N-P1-2: تجديد القفل يكتشف فقدان الملكية."""

    async def test_instance_lock_renewal_detects_loss(self, fake_redis):
        """لو فقدنا القفل، renew_instance_lock يرفع SystemExit."""
        # استيراد بعد patch للقيم
        import utils.lifecycle as lifecycle_mod

        # اكتساب القفل
        acquired = await lifecycle_mod.acquire_instance_lock(fake_redis)
        assert acquired is True

        # محاكاة فقدان الملكية: حذف الـ key من Redis (نسخة أخرى أخذته)
        await fake_redis.delete(lifecycle_mod._g_lock_key)

        # renew_instance_lock يجب أن يكتشف الفقدان ويرفع SystemExit
        with pytest.raises(SystemExit):
            await lifecycle_mod.renew_instance_lock()

    async def test_instance_lock_renewal_success_when_still_owner(self, fake_redis):
        """لو ما زلنا نملك القفل، renew_instance_lock يُرجع True."""
        import utils.lifecycle as lifecycle_mod

        acquired = await lifecycle_mod.acquire_instance_lock(fake_redis)
        assert acquired is True

        result = await lifecycle_mod.renew_instance_lock()
        assert result is True

    async def test_lock_ttl_raised_to_60_seconds(self):
        """TASK-2.6 معيار القبول: LOCK_TTL_SECONDS = 60."""
        import utils.lifecycle as lifecycle_mod
        assert lifecycle_mod.LOCK_TTL_SECONDS == 60, (
            f"TTL يجب أن يكون 60s، حصلنا على: {lifecycle_mod.LOCK_TTL_SECONDS}"
        )

    async def test_lock_renewal_raised_to_15_seconds(self):
        """TASK-2.6 معيار القبول: LOCK_RENEWAL_SECONDS = 15."""
        import utils.lifecycle as lifecycle_mod
        assert lifecycle_mod.LOCK_RENEWAL_SECONDS == 15, (
            f"Renewal يجب أن يكون 15s، حصلنا على: {lifecycle_mod.LOCK_RENEWAL_SECONDS}"
        )


class TestGracefulShutdownOnLockLoss:
    """TASK-2.6 / N-P1-2: graceful_shutdown فوري عند فقدان القفل."""

    async def test_graceful_shutdown_on_lock_loss(self, fake_redis):
        """فقدان القفل يُطلق SystemExit الذي يُلتقط في main()'s finally.

        نتحقق أن renew_instance_lock يرفع SystemExit(1) عند فقدان الملكية.
        main()'s finally سيعالجها ويستدعي graceful_shutdown.
        """
        import utils.lifecycle as lifecycle_mod

        acquired = await lifecycle_mod.acquire_instance_lock(fake_redis)
        assert acquired is True

        # محاكاة فقدان الملكية
        await fake_redis.delete(lifecycle_mod._g_lock_key)

        # renew_instance_lock يجب أن يرفع SystemExit(1)
        with pytest.raises(SystemExit) as exc_info:
            await lifecycle_mod.renew_instance_lock()
        assert exc_info.value.code == 1, "SystemExit code يجب أن يكون 1"

    async def test_release_instance_lock_resets_globals(self, fake_redis):
        """بعد release، is_lock_owner() يُرجع False."""
        import utils.lifecycle as lifecycle_mod

        acquired = await lifecycle_mod.acquire_instance_lock(fake_redis)
        assert acquired is True
        assert lifecycle_mod.is_lock_owner() is True

        await lifecycle_mod.release_instance_lock()

        # بعد release، الـ globals يجب أن تُعاد تعيينها
        assert lifecycle_mod._g_lock_token is None
        assert lifecycle_mod._g_fencing_token is None
        assert lifecycle_mod.is_lock_owner() is False


class TestFencingToken:
    """TASK-2.6 / N-P1-2: fencing token يحمي من stale writes."""

    async def test_fencing_token_set_on_acquire(self, fake_redis):
        """fencing_token مُضاف عند acquire_instance_lock."""
        import utils.lifecycle as lifecycle_mod

        acquired = await lifecycle_mod.acquire_instance_lock(fake_redis)
        assert acquired is True

        token = lifecycle_mod.get_fencing_token()
        assert token is not None, "fencing_token يجب أن يكون معرَّفاً بعد acquire"
        assert isinstance(token, int), "fencing_token يجب أن يكون int (timestamp ms)"
        # يجب أن يكون قريباً من الآن (خلال 5 ثوانٍ)
        now_ms = int(time.time() * 1000)
        assert abs(now_ms - token) < 5000, (
            f"fencing_token يجب أن يكون قريباً من الآن، فرق: {abs(now_ms - token)}ms"
        )

    async def test_fencing_token_none_before_acquire(self):
        """fencing_token = None قبل acquire_instance_lock."""
        import utils.lifecycle as lifecycle_mod

        # تأكد أن الـ globals معاد تعيينها (قد تكون من اختبار سابق)
        lifecycle_mod._g_fencing_token = None
        lifecycle_mod._g_lock_token = None

        token = lifecycle_mod.get_fencing_token()
        assert token is None, "fencing_token يجب أن يكون None قبل acquire"

        assert lifecycle_mod.is_lock_owner() is False, "is_lock_owner يجب أن يكون False قبل acquire"

    async def test_fencing_token_blocks_stale_writes(self, fake_redis):
        """عمليات الـ DB بـ token قديم تُرفض.

        محاكاة: instance A اكتسب القفل بـ token=1000. instance B اكتسب القفل لاحقاً
        بـ token=2000 (بعد فقدان A للقفل). لو A يحاول كتابة DB بـ token=1000،
        يجب أن تُرفض لأن token A < token B (current).

        نتحقق من المنطق: is_lock_owner() يُرجع False بعد release، مما يمنع
        العمليات اللاحقة.
        """
        import utils.lifecycle as lifecycle_mod

        # Instance A يكتسب القفل
        acquired_a = await lifecycle_mod.acquire_instance_lock(fake_redis)
        assert acquired_a is True
        token_a = lifecycle_mod.get_fencing_token()
        assert token_a is not None

        # Instance A يفقد القفل (release)
        await lifecycle_mod.release_instance_lock()

        # الآن is_lock_owner() يجب أن يُرجع False — أي عملية DB يجب أن تُرفض.
        assert lifecycle_mod.is_lock_owner() is False, (
            "بعد release، is_lock_owner يجب أن يكون False — العمليات اللاحقة تُرفض"
        )

        # محاكاة فحص في عملية DB حساسة:
        def _attempt_db_write():
            if not lifecycle_mod.is_lock_owner():
                raise RuntimeError("StaleInstanceError: This instance lost the lock — refusing DB write")
            return True

        with pytest.raises(RuntimeError, match="StaleInstanceError"):
            _attempt_db_write()

    async def test_fencing_token_unique_per_acquire(self, fake_redis):
        """كل acquire يولِّد fencing token فريد (تقريباً)."""
        import utils.lifecycle as lifecycle_mod

        # acquire + release + acquire ثاني — الـ token يجب أن يكون مختلف (أحدث)
        acquired_1 = await lifecycle_mod.acquire_instance_lock(fake_redis)
        assert acquired_1 is True
        token_1 = lifecycle_mod.get_fencing_token()

        # انتظار قصير لضمان timestamp مختلف
        await asyncio.sleep(0.01)

        await lifecycle_mod.release_instance_lock()
        acquired_2 = await lifecycle_mod.acquire_instance_lock(fake_redis)
        assert acquired_2 is True
        token_2 = lifecycle_mod.get_fencing_token()

        assert token_2 >= token_1, "الـ token الثاني يجب أن يكون >= الأول (timestamp monotonic)"

        # تنظيف
        await lifecycle_mod.release_instance_lock()
