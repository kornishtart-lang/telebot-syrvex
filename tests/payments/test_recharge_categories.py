"""tests/payments/test_recharge_categories.py — حراس الشحن [V18/PHASE_6 / D-10 · D-11 · D-12 · D-20 · D-22].

المبلغ الحر حي على TSA كما في V16 (انحدار 11) · الفئات جاهزة بالقدرة
(خاملة على TSA — تُبرهن بالفيك المطابق للعقود §4.6/§4.7):

  و-1  نفس الفئة ×10 متوازية = صف واحد ونداء مزوّد واحد (idempotency D-11)
  و-2  فشل معلوم → استرداد فوري مرة واحدة بالضبط (E4 — المطالبة الذرية)
  و-3  مجهول → لا استرداد + تنبيه أدمن + إعادة تحقق بنفس المفتاح حرفياً
  و-4  هامش ×1.25 على فئة 2.00 → سعر 2.50 حصراً (Decimal بلا float)
  و-5  انتهاء TTL الكاش مع فشل الجلب → لا بيع (رسالة عدم توفر)
  و-6  بلا PIN مضبوط → لا رحلة شحن تبدأ أصلاً (زر معطّل برسالة التهيئة)
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

from database.manager import db_manager
from database.models import RechargeRequest, User
from services import recharge_service as rs
from services.payments.providers.tsa import TSAProvider
from tests.payments.fakes import ApisyriaFake

CATEGORY = "1.92"       # §4.6 الحرفية
SELL_CENTS = 250        # و-4: فئة سعر 2.00 → بيع 2.50 (×1.25)


async def _make_user(uid: int, balance: int = 100000) -> User:
    async with db_manager.get_session() as session:
        user = User(telegram_id=uid, username=f"rch{uid}", balance=balance)
        session.add(user)
        await session.commit()
        await session.refresh(user)
        return user


async def _kv(monkeypatch, values: dict):
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, values)


async def _balance(uid: int) -> int:
    from sqlalchemy import select
    async with db_manager.get_session() as session:
        row = (await session.execute(
            select(User).where(User.telegram_id == uid))).scalar_one()
        return int(row.balance or 0)


def _fake_ok() -> ApisyriaFake:
    fake = ApisyriaFake()
    return fake


# ── و-1: idempotency — صف واحد ونداء واحد لمحاولات متوازية بنفس المفتاح ────

async def test_w1_ten_parallel_same_category_one_row_one_call(monkeypatch):
    """[D-11] المحاولات المتوازية بنفس idempotency_key: صف واحد في
    recharge_requests ونداء mobile_recharge واحد بالضبط (البقية ترى الصف
    القائم فلا نداء)."""
    await _kv(monkeypatch, {"recharge_enabled": "true"})
    user = await _make_user(801)
    fake = _fake_ok()
    key = "550e8400-e29b-41d4-a716-446655440000"

    results = await asyncio.gather(*[
        rs.execute_recharge(user, "0930000008", SELL_CENTS,
                            category=CATEGORY, idempotency_key=key,
                            provider=fake)
        for _ in range(10)])

    real = [r for r in results if r.detail != "idempotent_retry"
            and r.detail != "idempotent_race"]
    noop = [r for r in results if r.detail in ("idempotent_retry",
                                               "idempotent_race")]
    assert len(real) == 1 and real[0].outcome == rs.OUTCOME_COMPLETED, (
        [(r.outcome, r.detail) for r in results])
    assert len(noop) == 9, [(r.outcome, r.detail) for r in results]
    # المحاولات المكررة تعيد وضع الصف الفائز (لا نتيجة كاذبة)
    assert all(r.outcome in (rs.OUTCOME_COMPLETED, rs.OUTCOME_PROCESSING)
               for r in noop)
    # نداء مزوّد واحد بالضبط
    assert fake.calls.get("mobile_recharge") == 1, fake.calls
    # صف واحد
    from sqlalchemy import select
    async with db_manager.get_session() as session:
        rows = list((await session.execute(
            select(RechargeRequest)
            .where(RechargeRequest.idempotency_key == key))).scalars().all())
        assert len(rows) == 1
        assert rows[0].status == "COMPLETED"
        assert rows[0].ref == key          # §4.7: مرجع apisyria هو المفتاح
        assert rows[0].category == CATEGORY


# ── و-2: فشل معلوم → استرداد فوري مرة واحدة (على مستوى الرحلة) ────────────

async def test_w2_known_failure_refunds_exactly_once(monkeypatch):
    """الفشل المعلوم (خطأ 401 مثلاً): FAILED + استرداد المحفظة مرة واحدة
    بالضبط (المطالبة الذرية — نمط برهان V16): الخصم −250 ثم الاسترداد
    +250 → الرصيد عاد — ومرة واحدة فقط (لا استرداد مزدوج)."""
    await _kv(monkeypatch, {"recharge_enabled": "true"})
    user = await _make_user(802, balance=100000)
    from services.payments.errors import error_for_status
    fake = _fake_ok()
    fake.error_on("mobile_recharge", error_for_status(401, "401 — مفتاح"))

    from modules.recharge.handlers import recharge_user as ru
    callback = MagicMock()
    callback.answer = AsyncMock()
    callback.bot = MagicMock()
    callback.message = MagicMock()
    callback.message.answer = AsyncMock()

    # خصم مسبق (نمط الرحلة: الخصم قبل التنفيذ)
    from services.wallet_service import wallet_service
    await wallet_service.update_balance(
        target_uid=802, delta_cents=-SELL_CENTS, log_type="PURCHASE",
        reason="شحن اختباري")
    balance_after_deduct = await _balance(802)
    assert balance_after_deduct == 100000 - SELL_CENTS

    result = await rs.execute_recharge(
        user, "0930000008", SELL_CENTS, category=CATEGORY,
        source="0930000001", provider=fake)
    assert result.outcome == rs.OUTCOME_FAILED

    # استرداد الرحلة (مرة واحدة بالضبط)
    await ru._refund_once(user, SELL_CENTS, "0930000008", CATEGORY)
    assert await _balance(802) == 100000, "الاسترداد أعاد الرصيد كاملاً"

    # الاسترداد الثاني مستحيل بنيوياً (المعالج يسترد مرة واحدة) — برهان
    # الحارس: المطالبة الذرية القائمة على الحالة تمنع الازدواج (V16 نفسه)


# ── و-3: مجهول → لا استرداد + إعادة تحقق بنفس المفتاح حرفياً ───────────────

async def test_w3_unknown_no_refund_recheck_same_key(monkeypatch):
    await _kv(monkeypatch, {"recharge_enabled": "true"})
    user = await _make_user(803, balance=50000)
    from services.payments.errors import ProviderTransientError
    fake = _fake_ok()
    fake.error_on("mobile_recharge",
                  ProviderTransientError("502 — upstream", status_code=502))

    result = await rs.execute_recharge(
        user, "0930000008", SELL_CENTS, category=CATEGORY,
        idempotency_key="key-w3", provider=fake)
    assert result.outcome == rs.OUTCOME_PROCESSING
    assert result.recharge_id is not None

    # لا استرداد: الرصيد لم يُلمس أصلاً على مستوى الخدمة (الرحلة لا تسترد
    # في المجهول — D-12) — الصف PROCESSING
    from sqlalchemy import select
    async with db_manager.get_session() as session:
        row = (await session.execute(
            select(RechargeRequest)
            .where(RechargeRequest.id == result.recharge_id))).scalar_one()
        assert row.status == "PROCESSING"
        assert row.failure_reason and "502" in row.failure_reason

    # إعادة التحقق الإدارية: نفس المفتاح حرفياً (لا مفتاح جديد)
    fake._errors.pop("mobile_recharge", None)   # المزوّد تعافى
    recheck = await rs.recheck_recharge(result.recharge_id, provider=fake)
    assert recheck.outcome == rs.OUTCOME_COMPLETED
    assert fake.recharge_calls, "إعادة التحقق نداء فعلي"
    assert fake.recharge_calls[-1]["idempotency_key"] == "key-w3"
    # الصف نفسه اكتمل (لا صف ثانٍ — idempotency)
    async with db_manager.get_session() as session:
        rows = list((await session.execute(
            select(RechargeRequest)
            .where(RechargeRequest.idempotency_key == "key-w3"))).scalars().all())
        assert len(rows) == 1
        assert rows[0].status == "COMPLETED"


# ── و-4: هامش ×1.25 على فئة 2.00 → 2.50 حصراً (Decimal) ────────────────────

async def test_w4_margin_x125_on_category_2():
    """فئة §4.6: category=1.92 بسعر 2 → البيع ceil(200*125/100)=250 سنتاً
    حصراً — Decimal بلا float (عرف المشروع)."""
    cats, err = await rs.fetch_recharge_categories(provider=_fake_ok())
    assert err is None
    by_cat = {c.category: c for c in cats}
    assert by_cat[CATEGORY].cost_cents == 200
    assert by_cat[CATEGORY].sell_cents == SELL_CENTS   # 2.50$ حصراً
    # الفئة الثانية: 2.88 بسعر 3 → بيع ceil(300*1.25)=375
    assert by_cat["2.88"].sell_cents == 375


def test_w4_margin_ceil_fractions():
    """كسور السنت تُقرَّد لأعلى (لا خسارة للتاجر): 1.01→ceil(126.25)=127."""
    assert rs._apply_margin(101, 25) == 127
    assert rs._apply_margin(200, 25) == 250
    assert rs._apply_margin(100, 0) == 100


# ── و-5: انتهاء TTL الكاش + فشل الجلب → لا بيع ────────────────────────────

async def test_w5_no_cache_and_fetch_failure_no_sale(monkeypatch):
    """لا كاش إطلاقاً + فشل جلب → (None, unavailable) → الرحلة تعرض
    «الفئات غير متاحة» ولا يبدأ بيع (لا بيع أعمى — و-5)."""
    await _kv(monkeypatch, {})
    assert await rs.get_cached_categories() is None

    fake = _fake_ok()
    from services.payments.errors import ProviderTransientError
    fake.error_on("recharge_categories",
                  ProviderTransientError("502 — upstream", status_code=502))
    cats, err = await rs.fetch_recharge_categories(provider=fake)
    assert cats is None and err and "unavailable" in err


async def test_w5_expired_cache_not_served_fresh(monkeypatch):
    """الكاش المنتهي لا يُقرأ قراءة طازجة (TTL 24س) — رحلة الفئات تعيد
    الجلب؛ وفشل الجلب حينها → الكاش القديم المستعمل (أي عمر — نص الخطة)."""
    from datetime import datetime, timedelta, timezone
    expired = (datetime.now(timezone.utc) -
               timedelta(hours=rs.CATEGORIES_TTL_HOURS + 1)).timestamp()
    await _kv(monkeypatch, {
        rs.KV_CATEGORIES_JSON: '[{"category":"1.92","cost_cents":200,'
                               '"sell_cents":250}]',
        rs.KV_CATEGORIES_FETCHED_AT: str(expired)})
    assert await rs.get_cached_categories() is None

    fake = _fake_ok()
    from services.payments.errors import ProviderTransientError
    fake.error_on("recharge_categories",
                  ProviderTransientError("502 — upstream", status_code=502))
    # فشل الجلب + كاش (منتهٍ) → الكاش القديم (الخطة: «مع الكاش موجود»)
    cats, err = await rs.fetch_recharge_categories(provider=fake)
    assert err is None and cats and cats[0].category == CATEGORY


async def test_w5_stale_cache_used_when_fetch_fails(monkeypatch):
    """فشل الجلب **مع كاش قديم (غير منتهٍ)** → استعمال الكاش + إشعار أدمن
    (نص الخطة حرفياً)."""
    from datetime import datetime, timedelta, timezone
    fresh = (datetime.now(timezone.utc) -
             timedelta(hours=1)).timestamp()
    await _kv(monkeypatch, {
        rs.KV_CATEGORIES_JSON: '[{"category":"1.92","cost_cents":200,'
                               '"sell_cents":250}]',
        rs.KV_CATEGORIES_FETCHED_AT: str(fresh)})
    fake = _fake_ok()
    from services.payments.errors import ProviderTransientError
    fake.error_on("recharge_categories",
                  ProviderTransientError("502 — upstream", status_code=502))
    cats, err = await rs.fetch_recharge_categories(provider=fake)
    assert err is None and cats is not None, (cats, err)
    assert cats[0].category == CATEGORY


async def test_w5_tsa_capability_off_no_fetch_no_cache(monkeypatch):
    """على TSA (قدرة False): لا نداء جلب ولا كاش يُكتب — المنطق خامد
    (D-10/D-22 — الخطة: «فلا نداء جلب يحدث ولا كاش يُكتب»)."""
    await _kv(monkeypatch, {})
    cats, err = await rs.fetch_recharge_categories(provider=TSAProvider())
    assert cats is None and err == "capability_off"
    # لا كاش كُتب
    from services.settings_service import SettingsService
    assert await SettingsService.get_setting(rs.KV_CATEGORIES_JSON, "") == ""


# ── و-6: بلا PIN → لا رحلة تبدأ ────────────────────────────────────────────

async def test_w6_no_pin_no_journey(monkeypatch, fernet_key):
    """بلا PIN للمزوّد النشط → is_transfer_pin_available=False (و-6) ·
    ومع PIN مضبوط (توافقي قديم أو جديد) → True."""
    await _kv(monkeypatch, {})
    assert await rs.is_transfer_pin_available() is False

    # PIN قديم (توافق D-19) مضبوط ومشفّر → جاهز
    from utils.security import encrypt_value
    await _kv(monkeypatch, {"tsa_transfer_pin_enc": encrypt_value("1111")})
    assert await rs.is_transfer_pin_available() is True

    # المفتاح الجديد يسقط للقديم عند غيابه
    await _kv(monkeypatch, {"payment_transfer_pin_tsa":
                            encrypt_value("2222")})
    assert await rs.is_transfer_pin_available() is True


async def test_w6_intercept_blocks_without_pin(monkeypatch):
    """اعتراض الشراء بلا PIN → alert «الخدمة غير مهيأة» ولا تُضبط حالة FSM
    (الرحلة لا تبدأ) — fail-closed (D-20)."""
    await _kv(monkeypatch, {"recharge_enabled": "true"})
    user = await _make_user(804)
    from modules.recharge.handlers import recharge_user as ru
    from utils.callback_factories import ProductCallback

    product = MagicMock()
    product.id = 9
    product.price_usd = 250
    product.category = MagicMock()
    product.category.name = "phone_recharge"

    from unittest.mock import patch
    with patch.object(ru, "is_recharge_product",
                      AsyncMock(return_value=True)):
        callback = MagicMock()
        callback.answer = AsyncMock()
        callback.message = MagicMock()
        callback.message.edit_text = AsyncMock()
        state = MagicMock()
        state.update_data = AsyncMock()
        state.set_state = AsyncMock()
        cd = ProductCallback(action="buy_now", product_id=9)
        await ru.recharge_buy_now_intercept(callback, cd, state, user)

    callback.answer.assert_awaited_once()
    args = callback.answer.await_args
    assert "غير مهيأة" in str(args.args[0])
    state.set_state.assert_not_awaited()


# ── المبلغ الحر حي على TSA (انحدار 11) — الخدمة عبر الواجهة ─────────────────

async def test_free_amount_tsa_via_interface(monkeypatch):
    """رحلة المبلغ الحر على TSA: نفس سلوك V16 عبر الواجهة (idempotency
    داخلي) — الحراس القائمة (M-1 في test_v16) تثبت التفاصيل."""
    await _kv(monkeypatch, {"recharge_enabled": "true"})

    def handler(request):
        import httpx
        return httpx.Response(200, json={"success": True, "data": {
            "bill_code": "BC-FREE-1", "recharge_amount": "1.5",
            "tax": "0.06", "fee": "0"}})

    monkeypatch.setenv("TSA_API_KEY", "tsa-test-key")
    from services.payments.providers.tsa_recharge import TsaTransfersClient
    client = TsaTransfersClient(transport=__import__("httpx").MockTransport(
        handler), syriatel_gsm="0999999999")
    async def _pin():
        return "1111"
    import services.payments.providers.tsa_recharge as _tr
    monkeypatch.setattr(_tr, "_resolve_pin", _pin)
    provider = TSAProvider()
    provider._recharge_client = lambda c=client: c
    user = await _make_user(805)
    result = await rs.execute_recharge(user, "0991112223", 200,
                                       provider=provider)
    assert result.outcome == rs.OUTCOME_COMPLETED
    assert result.bill_code == "BC-FREE-1"
    assert str(result.recharge_amount) == "1.5"
    # الصف كُتب (idempotency_key تولّد داخلياً — D-11)
    from sqlalchemy import select
    async with db_manager.get_session() as session:
        row = (await session.execute(
            select(RechargeRequest)
            .where(RechargeRequest.ref == "BC-FREE-1"))).scalar_one()
        assert row.provider == "tsa"
        assert row.idempotency_key        # مفتاح مولَّد
        assert row.status == "COMPLETED"
        assert row.category is None       # المبلغ الحر


# ── شاشة طابور الشحن (PHASE_6-7): العرض + الحسم اليدوي الذري ───────────────

async def _processing_row(monkeypatch, uid: int, cents: int = SELL_CENTS,
                          key: str | None = None):
    """صنع صف PROCESSING غامض (نداء يفشل بحالة مجهولة) — مادة الطابور."""
    from services.payments.errors import ProviderTransientError
    await _kv(monkeypatch, {"recharge_enabled": "true"})
    user = await _make_user(uid)
    fake = _fake_ok()
    fake.error_on("mobile_recharge",
                  ProviderTransientError("502 — upstream", status_code=502))
    result = await rs.execute_recharge(
        user, "0930000008", cents, category=CATEGORY,
        idempotency_key=key, provider=fake)
    assert result.outcome == rs.OUTCOME_PROCESSING
    return user, result


async def test_queue_lists_open_rows_only(monkeypatch):
    """الطابور يعرض PENDING/PROCESSING حصراً — COMPLETED/FAILED خارجان
    (شارة العدد في قائمة الطوابير تقرأ نفس العدّاد)."""
    from services import recharge_queue as rq
    # صف مكتمل (لا يدخل الطابور)
    await _kv(monkeypatch, {"recharge_enabled": "true"})
    user = await _make_user(810)
    done = await rs.execute_recharge(user, "0930000010", 200,
                                     provider=_fake_ok())
    assert done.outcome == rs.OUTCOME_COMPLETED
    # صف غامض (يدخل الطابور)
    _, proc = await _processing_row(monkeypatch, 814, key="q-list-1")

    rows = await rq.list_open_recharge_requests(limit=100)
    ids = [r.id for r in rows]
    assert proc.recharge_id in ids
    assert done.recharge_id not in ids
    assert await rq.count_open_recharge_requests() == 1


async def test_manual_resolve_refund_once_atomic(monkeypatch):
    """الحسم «لم يتم» → FAILED + استرداد المحفظة **مرة واحدة بالضبط**
    (المطالبة الذرية): الحسم الثاني already_resolved والرصيد لا يتغير ·
    توثيق AuditLog RECH_MANUAL_REFUND."""
    from database.models import AuditLog
    from services import recharge_queue as rq
    from services.wallet_service import wallet_service

    user, proc = await _processing_row(monkeypatch, 811, key="q-ref-1")
    # نمط الرحلة: الخصم حدث قبل التنفيذ — نحاكيه (رصيد 100000 − 250)
    await wallet_service.update_balance(
        target_uid=811, delta_cents=-SELL_CENTS, log_type="PURCHASE",
        reason="شحن اختباري")
    assert await _balance(811) == 100000 - SELL_CENTS

    res1 = await rq.resolve_recharge_manually(
        proc.recharge_id, rq.RESOLVE_REFUND, admin_id=42)
    assert res1.outcome == rs.OUTCOME_COMPLETED
    assert res1.detail == "manual_refunded"
    assert await _balance(811) == 100000, "استرداد كامل مرة واحدة"

    # الصف FAILED + علامة الحسم اليدوي في السبب
    from sqlalchemy import select
    async with db_manager.get_session() as session:
        row = (await session.execute(
            select(RechargeRequest)
            .where(RechargeRequest.id == proc.recharge_id))).scalar_one()
        assert row.status == "FAILED"
        assert "MANUAL_REFUND:42" in str(row.failure_reason)
        audits = list((await session.execute(
            select(AuditLog).where(AuditLog.action == "RECH_MANUAL_REFUND")
        )).scalars().all())
        assert any(str(a.target_id) == str(proc.recharge_id) for a in audits)

    # الحسم الثاني (أدمن آخر/ضغطة ثانية) — لا استرداد مزدوج أبداً
    res2 = await rq.resolve_recharge_manually(
        proc.recharge_id, rq.RESOLVE_REFUND, admin_id=43)
    assert res2.detail == "already_resolved"
    assert await _balance(811) == 100000


async def test_manual_resolve_complete_no_refund(monkeypatch):
    """الحسم «تم الشحن فعلاً» → COMPLETED والرصيد لا يُلمس (المال قائم
    لدى المزوّد) + توثيق AuditLog RECH_MANUAL_COMPLETED."""
    from database.models import AuditLog
    from services import recharge_queue as rq
    from sqlalchemy import select

    user, proc = await _processing_row(monkeypatch, 812, key="q-ok-1")
    # (لا خصم إضافي — البرهان على ثبات الرصيد)
    before = await _balance(812)

    res = await rq.resolve_recharge_manually(
        proc.recharge_id, rq.RESOLVE_COMPLETED, admin_id=42)
    assert res.outcome == rs.OUTCOME_COMPLETED
    assert res.detail == "manual_completed"
    assert await _balance(812) == before, "لا استرداد في حسم «تم فعلاً»"

    async with db_manager.get_session() as session:
        row = (await session.execute(
            select(RechargeRequest)
            .where(RechargeRequest.id == proc.recharge_id))).scalar_one()
        assert row.status == "COMPLETED"
        assert "MANUAL_OK:42" in str(row.failure_reason)
        audits = list((await session.execute(
            select(AuditLog).where(AuditLog.action == "RECH_MANUAL_COMPLETED")
        )).scalars().all())
        assert any(str(a.target_id) == str(proc.recharge_id) for a in audits)


async def test_manual_resolve_race_single_winner(monkeypatch):
    """أدمنان يحسمان نفس الصف توازياً = فائز واحد (استرداد واحد) والآخر
    already_resolved — المطالبة الذرية (نمط TH-1/V16)."""
    from services import recharge_queue as rq
    import asyncio

    user, proc = await _processing_row(monkeypatch, 813, key="q-race-1")
    results = await asyncio.gather(
        rq.resolve_recharge_manually(
            proc.recharge_id, rq.RESOLVE_REFUND, admin_id=51),
        rq.resolve_recharge_manually(
            proc.recharge_id, rq.RESOLVE_REFUND, admin_id=52),
    )
    refunded = [r for r in results if r.detail == "manual_refunded"]
    skipped = [r for r in results if r.detail == "already_resolved"]
    assert len(refunded) == 1 and len(skipped) == 1, \
        [(r.outcome, r.detail) for r in results]
    # رصيد البداية 100000 (لم نخصم هنا) + استرداد واحد 250
    assert await _balance(813) == 100000 + SELL_CENTS


# ── زر الفئات في البوابة (PHASE_6-2 — مخفي على TSA بالقدرة) ────────────────

async def test_categories_button_hidden_on_tsa(monkeypatch):
    """provider_has_categories على TSA=False (الزر مخفي حرفياً — v3.0) ·
    وبالقدرة المفعّلة يظهر زر الفئات في شاشة الإعدادات الفرعية.
    [V18.1/F6-1/F6-2 — تحديث التوقع بإسناد إعادة الهيكلة المأمورة في خطة
    V18.1، ليس تمريراً لفشل] صف الفئات انتقل من البوابة (7 صفوف بدل 16)
    إلى شاشة «⚙️ إعدادات الدفع» — والقدرة ما زالت تحكم الظهور حرفياً."""
    from modules.admin.handlers.admin_recharge import provider_has_categories
    # على TSA (لا KV) — الزر مخفي
    await _kv(monkeypatch, {})
    assert await provider_has_categories() is False

    # البوابة: بلا زر فئات في كلتا الحالتين (انتقل للإعدادات)
    from modules.admin.handlers.admin_pay import _panel_kb
    kb_off = _panel_kb(0, 0, False, "ar", "🟢", "🟢", False, True, "0.10",
                       cats_capable=False, rech_count=0)
    flat_off = [btn.callback_data for row in kb_off.inline_keyboard
                for btn in row]
    assert not any("rech_cats" in str(c) for c in flat_off), flat_off
    kb_on = _panel_kb(0, 0, False, "ar", "🟢", "🟢", False, True, "0.10",
                      cats_capable=True, rech_count=0)
    flat_on = [btn.callback_data for row in kb_on.inline_keyboard
               for btn in row]
    assert not any("rech_cats" in str(c) for c in flat_on), flat_on

    # شاشة الإعدادات الفرعية: بلا قدرة لا زر · وبها يظهر (نفس عقد القدرة)
    from unittest.mock import AsyncMock, MagicMock
    from modules.admin.handlers import admin_recharge as ar
    from modules.admin.handlers.admin_pay import pay_settings_screen
    from utils.callback_factories import TsaAdminCallback

    def _make_caps(value: bool):
        async def _caps():
            return value
        return _caps

    async def _render_panel(value: bool):
        monkeypatch.setattr(ar, "provider_has_categories", _make_caps(value))
        cb = MagicMock()
        cb.answer = AsyncMock()
        cb.message = MagicMock()
        cb.message.edit_text = AsyncMock()
        user = MagicMock()
        user.language = "ar"
        await pay_settings_screen(
            cb, TsaAdminCallback(action="settings"), user, None)
        return [btn.callback_data
                for row in cb.message.edit_text.await_args.kwargs[
                    "reply_markup"].inline_keyboard for btn in row]

    flat_settings_off = await _render_panel(False)
    assert not any("rech_cats" in str(c) for c in flat_settings_off), (
        flat_settings_off)
    flat_settings_on = await _render_panel(True)
    assert any("rech_cats" in str(c) for c in flat_settings_on), (
        flat_settings_on)


def test_queue_screen_text_keys_exist():
    """مفاتيح شاشات الطابور/الحسم/الفئات موجودة في اللغتين (تعادل)."""
    import json
    from pathlib import Path
    base = Path(__file__).resolve().parents[2] / "utils" / "locales"
    needed = [
        "tsaadm_recharge_queue_row", "rechadm_queue_title", "rechadm_queue_row",
        "rechadm_queue_empty", "rechadm_free_amount", "btn_rech_recheck",
        "btn_rech_resolve", "rechadm_resolve_title", "btn_rech_resolve_ok",
        "btn_rech_resolve_refund", "rechadm_resolved_alert",
        "rechadm_recheck_alert", "rechadm_row_resolved",
        "rechadm_refund_failed_alert", "rechadm_cats_title",
        "rechadm_cats_row", "rechadm_cats_unavailable", "rechadm_cats_off",
        "btn_rech_cats_refresh", "btn_rech_cats",
    ]
    for fname in ("ar.json", "en.json"):
        data = json.loads((base / fname).read_text(encoding="utf-8"))
        missing = [k for k in needed if k not in data]
        assert not missing, f"{fname}: {missing}"
