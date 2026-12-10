"""tests/tsa/test_v181_rate_guard.py — [V18.1 / PHASE_F3 / F3-5]
حراس حارس التحقق (قرار المالك F-O7 — «20 محاولة/ساعة + وقت متبقٍ حقيقي +
رسالة مستقلة عن رسالة انشغال المزوّد»).

الجذر الميداني (خطة §2 عطل 4): الحارس الداخلي (6/ساعة) كان يضرب المشغّل
المختبر خلال دقائق، و`retry_after=3600` مصلّبة لا تمثل الوقت المتبقي،
والرسالة نفسها («خدمة التحقق مشغولة») تُستخدم لحد المستخدم الداخلي ولحد
المزوّد (429) معاً — توحي بعطل خدمة عام بينما السبب غالباً حدُّ المستخدم.

الحراس الخمسة (خطة F3-5):
  1. retry_after_seconds: وحدات Redis + ذاكرة (الوقت المتبقي الحقيقي
     حتى تحرر أقدم محاولة — لا حجم النافذة).
  2. المحرك يعيد USER_LIMITED بالوقت المتبقي الحقيقي لا 3600.
  3. الرسالتان لا تتقاطعان: سببان مختلفان بنصين مختلفين (حدّي أنا ≠
     الخدمة معطلة).
  4. system=True (المصالحة) لا يزال يتخطى الحارس (H-4 محفوظ).
  5. توكيد الحد الجديد 20 (في gate11) بإسناد القرار.
"""
from __future__ import annotations

import time

import httpx

from database.manager import db_manager
from database.models import PendingDeposit, User


async def _kv(monkeypatch, values: dict):
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, values)


async def _make_user(uid: int) -> User:
    async with db_manager.get_session() as session:
        user = User(telegram_id=uid, username=f"u{uid}", balance=0,
                    language="ar")
        session.add(user)
        await session.commit()
    return user


def _sham_ok_handler():
    from tests.tsa.conftest import make_client
    from datetime import datetime, timedelta, timezone

    # [V21.2 — إصلاح تعفُّن تاريخي] كان التاريخ ثابتاً (2026-12-08 10:00)
    # فيخرج من نافذة الحداثة (24س) بعد يوم من كتابته فتسقط الحراس بـ
    # OLD_TX بلا أي تغيير في الكود. الآن: طابع حديث ديناميكي (قبل دقيقتين).
    _tx_dt = (datetime.now(timezone.utc) - timedelta(minutes=2)
              ).strftime("%Y-%m-%d %H:%M:%S")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "success": True,
            "data": {"found": True, "transaction": {
                "tran_id": "F3", "from_name": "s", "to_name": "m",
                "currency": "SYP", "amount": "8500",
                "datetime": _tx_dt, "account": "a",
                "note": ""}}})
    return make_client(handler)


# ── الحارس 1: retry_after_seconds — Redis + ذاكرة ──────────────────────────

async def test_f31_retry_after_seconds_units(monkeypatch):
    """[F3-5/1] الوقت المتبقي الحقيقي حتى تحرر أقدم عضو في النافذة:
    (أ) الاحتياط الذاكري (ب) Redis عبر fakeredis (ج) مفتاح غير موجود → 0."""
    from utils import rate_limiter

    # (أ) الذاكرة: أقدم محاولة عمرها 500ث في نافذة 3600 → تحرر بعد ≈3100ث
    rate_limiter.reset_in_memory_store()
    key = "unit-test:retry"
    now = time.time()
    async with rate_limiter._in_memory_lock:
        rate_limiter._in_memory_store[key][:] = [now - 500, now - 400, now]
    remaining = await rate_limiter.retry_after_seconds(key, 3600)
    assert 3000 <= remaining <= 3200, (
        f"المتبقي حتى تحرر أقدم عضو (≈3100ث — عمرها 500 من نافذة 3600) "
        f"— حصلنا {remaining}")
    rate_limiter.reset_in_memory_store()

    # مفتاح غير موجود → 0 (غير محدود)
    assert await rate_limiter.retry_after_seconds("unit-test:none", 3600) == 0

    # (ب) Redis حقيقي البنية (fakeredis): نافذة عبر check_rate_limit نفسه
    import fakeredis.aioredis
    import utils.lifecycle as lifecycle
    fake = fakeredis.aioredis.FakeRedis()
    monkeypatch.setattr(lifecycle, "_g_redis", fake, raising=False)
    rkey = "unit-test:redis-retry"
    for _ in range(3):
        assert await rate_limiter.check_rate_limit(rkey, 10, 3600)
    remaining = await rate_limiter.retry_after_seconds(rkey, 3600)
    assert 3500 <= remaining <= 3600, (
        f"أقدم عضو عمره لحظات — المتبقي ≈3600 — حصلنا {remaining}")
    await fake.aclose()


# ── الحارس 2: المحرك يعيد USER_LIMITED بالوقت المتبقي الحقيقي ──────────────

async def test_f32_engine_user_limited_real_remaining(monkeypatch):
    """[F3-5/2 — استبدال A-3] عند صد الحارس: USER_LIMITED + retry_after من
    الوقت المتبقي الفعلي (لا 3600 المصلّبة) — نافذة أعمار صناعية تثبت
    أن الرقم المعروض يمثل أقدم محاولة لا حجم النافذة."""
    from services import deposit_auto_service as das
    from services.deposit_auto_service import OUTCOME_USER_LIMITED
    from utils import rate_limiter

    await _kv(monkeypatch, {"tsa_shadow_mode": "false",
                            "dollar_rate": "1250000"})
    rate_limiter.reset_in_memory_store()
    user = await _make_user(1832)

    # نافذة صناعية: 20 محاولة، أقدمها قبل 3500ث → المتبقي الحقيقي ≈100ث
    now = time.time()
    key = f"tsa_find:{user.telegram_id}"
    async with rate_limiter._in_memory_lock:
        rate_limiter._in_memory_store[key][:] = [
            now - 3500] + [now - 60] * 19

    class _Dep:
        id = 999_1832
        amount_cents = 68
        provider = "tsa_sham"

    res = await das.verify_and_credit(_Dep(), "F3X", user, bot=None,
                                      client=_sham_ok_handler())
    assert res.outcome == OUTCOME_USER_LIMITED, res.outcome
    assert 30 <= res.retry_after <= 200, (
        f"الوقت المتبقي الحقيقي (≈100ث) لا 3600 — حصلنا {res.retry_after}")
    rate_limiter.reset_in_memory_store()


# ── الحارس 3: الرسالتان لا تتقاطعان ────────────────────────────────────────

def test_f33_two_messages_two_causes():
    """[F3-5/3] حد المستخدم (tsa_dep_user_limit) ≠ انشغال المزوّد
    (tsa_dep_rate_limited): نصان مختلفان لسببين مختلفين — صفر التباس
    بعدها بين «حدّي أنا» و«الخدمة معطلة»."""
    from utils.translations import get_text
    for lang in ("ar", "en"):
        user_msg = get_text("tsa_dep_user_limit", lang, seconds=99)
        svc_msg = get_text("tsa_dep_rate_limited", lang, seconds=99)
        assert user_msg and svc_msg
        assert user_msg != svc_msg, f"{lang}: الرسالتان متطابقتان!"
        # رسالة المستخدم تذكر حده (20/الساعة) — رسالة الخدمة لا تذكره
        assert ("20 في الساعة" in user_msg) or ("20 per hour" in user_msg), (
            user_msg)
        assert ("20 في الساعة" not in svc_msg) and (
            "20 per hour" not in svc_msg), svc_msg


# ── الحارس 4: system=True يتخطى الحارس (H-4 محفوظ) ────────────────────────

async def test_f34_system_bypasses_user_guard(monkeypatch):
    """[F3-5/4 — H-4 محفوظ] المصالحة (system=True) لا يخنقها حارس المستخدم
    أبداً — «ضمانة الملاذ الأخير» تعمل حتى بعد امتلاء نافذة المستخدم."""
    from services import deposit_auto_service as das
    from services.deposit_auto_service import OUTCOME_COMPLETED
    from utils import rate_limiter

    await _kv(monkeypatch, {"tsa_shadow_mode": "false",
                            "dollar_rate": "1250000"})
    rate_limiter.reset_in_memory_store()
    user = await _make_user(1834)

    # نافذة ممتلئة (20/20) — المستخدم محجوب تماماً
    now = time.time()
    key = f"tsa_find:{user.telegram_id}"
    async with rate_limiter._in_memory_lock:
        rate_limiter._in_memory_store[key][:] = [now] * 20

    async with db_manager.get_session() as session:
        from database.constants import DepositStatus
        dep = PendingDeposit(
            user_id=user.telegram_id, provider="tsa_sham",
            amount_cents=68, method_name="شام كاش", currency="SYP",
            raw_amount_text="8500", status=DepositStatus.PENDING)
        session.add(dep)
        await session.commit()
        dep_id = dep.id

    async with db_manager.get_session() as session:
        dep = await session.get(PendingDeposit, dep_id)

    res = await das.verify_and_credit(
        dep, "F3SYS", user, bot=None, client=_sham_ok_handler(), system=True)
    assert res.outcome == OUTCOME_COMPLETED, (
        f"system=True يجب أن يتخطى الحارس — حصلنا {res.outcome}")
    rate_limiter.reset_in_memory_store()


# ── الحارس 5: توكيد الحد الجديد 20 (إسناد القرار) ──────────────────────────

def test_f35_limit_is_twenty():
    """[F3-5/5 — تحديث التوقع بإسناد استبدال A-3 وقرار المالك F-O7 من خطة
    V18.1، ليس تمريراً لفشل] الحد 20 محاولة/ساعة (كان 6) — الثابت في بيته
    المحايد وعبر إعادة تصدير tsa_client القائم (نمط ADR-0003)."""
    from services.payments.policy import TSA_FIND_ATTEMPTS_PER_HOUR
    from services.tsa_client import (
        TSA_FIND_ATTEMPTS_PER_HOUR as reexported,
    )
    assert TSA_FIND_ATTEMPTS_PER_HOUR == 20
    assert reexported == 20
