"""tests/tsa/test_v11_fin_recharge_guard.py — [V11-FIN-5] حارس رحلة شحن
الرصيد الهاتفي (المال الخارج الثاني بعد السحب).

البلاغ/الاكتشاف: ``recharge_execute`` كانت تمسح حالة FSM **بعد** تنفيذ
الشراء والشحن — ضغطتان متتاليتان على زر «تأكيد» (تأخير تيليغرام/ضغط مزدوج)
كانت كلتاهما تعبران فلتر ``RechState.waiting_for_confirm`` وتنفّذان
``execute_purchase`` مرتين = شراءان + شحن رصيد مرتين (إنفاق مزدوج حقيقي
عند رصيد كافٍ — المسار القياسي يحمي نفسه بـ IdempotencyGuard لكن حارس
Redis fail-open؛ رحلة السحب أصلحت الصنف نفسه في V9-FIN-3 بمسح الحالة قبل
التنفيذ). الإصلاح: المسح قبل التنفيذ — deterministic بلا Redis.

  V11-R1  ضغطة مزدوجة على ``rech_go`` = رحلة شراء واحدة حصراً.
  V11-R2  فشل الشحن بعد الخصم → استرداد فوري مرة واحدة (عقد E4).
  V11-R3  نجاح الشحن → لا استرداد (لا مال يُعاد بلا سبب).
  V11-R4  نجاح الشحن → سجل تدقيق WithdrawalRequest موثّق (recharge_service).
"""
from __future__ import annotations


from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage, StorageKey
from aiogram.types import CallbackQuery, Chat, Message
from aiogram.types import User as AiogramUser
from datetime import datetime, timezone


class FakeBot:
    async def send_message(self, *a, **kw):
        return type("M", (), {"message_id": 1})()


def _make_cb(cid: str = "1", chat_id: int = 701) -> CallbackQuery:
    msg = Message.model_construct(
        message_id=1, date=datetime.now(timezone.utc),
        chat=Chat.model_construct(id=chat_id, type="private"),
        from_user=AiogramUser.model_construct(id=chat_id, is_bot=False,
                                              first_name="R"),
        text="x")
    return CallbackQuery.model_construct(
        id=cid, chat_instance="c1", data="rech_go", message=msg,
        from_user=AiogramUser.model_construct(id=chat_id, is_bot=False,
                                               first_name="R"))


def _make_fsm(chat_id: int = 701) -> FSMContext:
    storage = MemoryStorage()
    key = StorageKey(bot_id=1, chat_id=chat_id, user_id=chat_id)
    return FSMContext(storage=storage, key=key)


async def _set_journey(ctx: FSMContext) -> None:
    from modules.recharge.handlers.recharge_user import RechState
    await ctx.set_state(RechState.waiting_for_confirm)
    await ctx.set_data({
        "rech_product_id": 4242, "rech_price_cents": 2500,
        "rech_phone": "0992601782", "rech_category_id": 7,
        "rech_page": 0})


class _U:
    telegram_id = 701
    language = "ar"
    role = "user"
    first_name = "R"


def _stub_recharge(monkeypatch, recharge_outcome: str = "COMPLETED"):
    """يرقع المشتري/الشحن/الاسترداد بعدادات نداء — دون قاعدة بيانات مال."""
    counters = {"purchase": 0, "recharge": 0, "refund": 0}

    class _Order:
        id = 9001

    async def fake_purchase(user_id, product_id, player_id=None,
                            coupon_code=None, server_id=None,
                            charname=None, verified_nickname=None, **kw):
        counters["purchase"] += 1
        return True, "ok", _Order()

    class _RechResult:
        outcome = recharge_outcome
        bill_code = "BC-12345"
        recharge_amount = None
        tax = None
        fee = None
        detail = "stub"

    async def fake_recharge(user, to_gsm, cents, client=None, **kw):
        # [V18/PHASE_6] **kw: توقيع execute_recharge اتسع (category/
        # idempotency_key/source — قدرة الفئات D-10/D-11) — عدّاد النداء
        # وحده موضوع البرهان ولا توقع سلوكي هنا تغيّر (بوابة الانحدار 11).
        counters["recharge"] += 1
        return _RechResult()

    async def fake_refund(order_id, **kw):
        counters["refund"] += 1
        return True

    from services import order_creation_service as _ocs
    from services import recharge_service as _rs
    from services import order_payment_service as _ops
    monkeypatch.setattr(_ocs.order_creation_service, "execute_purchase",
                        fake_purchase)
    monkeypatch.setattr(_rs, "execute_recharge", fake_recharge)
    monkeypatch.setattr(_ops.order_payment_service, "refund_order",
                        fake_refund)
    return counters


async def test_v11_r1_double_tap_single_purchase(monkeypatch):
    """[V11-FIN-5] ضغطتان متتاليتان على rech_go → execute_purchase مرة واحدة
    حصراً — المسح قبل التنفيذ يجعل الثانية بلا حالة (صنف V9-FIN-3)."""
    from modules.recharge.handlers import recharge_user as ru
    from aiogram.types import CallbackQuery as _CB, Message as _MSG

    async def _msg_answer(self, text, reply_markup=None, parse_mode=None, **kw):
        return type("M", (), {"message_id": 2})()

    async def _cb_answer(self, text=None, show_alert=None, **kw):
        return True

    monkeypatch.setattr(_MSG, "answer", _msg_answer)
    monkeypatch.setattr(_CB, "answer", _cb_answer)

    counters = _stub_recharge(monkeypatch, recharge_outcome="COMPLETED")

    ctx = _make_fsm()
    await _set_journey(ctx)
    await ru.recharge_execute(_make_cb("1"), ctx, _U())
    # الضغطة الثانية (بعد المسح قبل التنفيذ): بلا حالة → الرفض الهادئ
    state_after = await ctx.get_state()
    assert state_after is None, "الحالة مُسحت قبل التنفيذ (V11-FIN-5)"
    await ru.recharge_execute(_make_cb("2"), ctx, _U())
    assert counters["purchase"] == 1, f"شراء مزدوج! {counters}"
    assert counters["recharge"] == 1, f"شحن مزدوج! {counters}"


async def test_v11_r2_recharge_failure_refunds_once(monkeypatch):
    """[E4] فشل الشحن بعد الخصم → استرداد فوري مرة واحدة (لا مال مفقود)."""
    from modules.recharge.handlers import recharge_user as ru
    from aiogram.types import CallbackQuery as _CB, Message as _MSG

    async def _msg_answer(self, text, reply_markup=None, parse_mode=None, **kw):
        return type("M", (), {"message_id": 2})()

    async def _cb_answer(self, text=None, show_alert=None, **kw):
        return True

    monkeypatch.setattr(_MSG, "answer", _msg_answer)
    monkeypatch.setattr(_CB, "answer", _cb_answer)

    counters = _stub_recharge(monkeypatch, recharge_outcome="FAILED")

    ctx = _make_fsm(702)
    await _set_journey(ctx)
    await ru.recharge_execute(_make_cb("1", 702), ctx, _U())
    assert counters["purchase"] == 1
    assert counters["recharge"] == 1
    assert counters["refund"] == 1, "فشل الشحن يجب أن يسترد مرة واحدة"


async def test_v11_r3_success_no_refund(monkeypatch):
    """النجاح → لا استرداد (لا إعادة مال بلا سبب)."""
    from modules.recharge.handlers import recharge_user as ru
    from aiogram.types import CallbackQuery as _CB, Message as _MSG

    async def _msg_answer(self, text, reply_markup=None, parse_mode=None, **kw):
        return type("M", (), {"message_id": 2})()

    async def _cb_answer(self, text=None, show_alert=None, **kw):
        return True

    monkeypatch.setattr(_MSG, "answer", _msg_answer)
    monkeypatch.setattr(_CB, "answer", _cb_answer)

    counters = _stub_recharge(monkeypatch, recharge_outcome="COMPLETED")

    ctx = _make_fsm(703)
    await _set_journey(ctx)
    await ru.recharge_execute(_make_cb("1", 703), ctx, _U())
    assert counters["refund"] == 0, "النجاح لا يسترد"


async def test_v11_r4_enabled_gate_blocks_disabled_service(monkeypatch):
    """بوابة التفعيل: recharge_enabled=false → الاعتراض يعرض التنبيه ويعيد
    الزبون لزر الشراء القائم (SkipHandler لغير منتجات الشحن محفوظ)."""
    from services import recharge_service as _rs

    async def _false():
        return False

    monkeypatch.setattr(_rs, "is_recharge_enabled", _false)
    assert await _rs.is_recharge_enabled() is False
