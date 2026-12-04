"""tests/tsa/test_deposit_crypto.py — [PLAN_TSA v2.0 / §13-6] رحلة إيداع USDT.

السيناريوهات: الطوارئ يحجب البدء · الشبكات الثلاث ولا TRC20 (زر شرطي من
الثابت) · المبلغ بحدوده · فشل الإنشاء → الصف يبقى PENDING بمرجع NULL (زر
إعادة/إلغاء) · نجاح → الصف يحمل track_id/crypto_address/expires_at/
raw_amount_text=pay_amount + order_id=DEP-{id} · العرض: عنوان esc + المبلغ
من الرد · الإلغاء قبل دفعة → REJECTED(سبب) · بلا زر «تحقق» (لا polling).
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock


from database.constants import DepositStatus, TSA_CRYPTO_NETWORKS
from database.manager import db_manager
from database.models import PendingDeposit, User
from modules.wallet.handlers import deposit_crypto as dc


class State:
    def __init__(self, data=None):
        self.data = dict(data or {})

    async def get_data(self):
        return dict(self.data)

    async def update_data(self, **kw):
        self.data.update(kw)

    async def set_state(self, st):
        self.state = st

    async def clear(self):
        self.data = {}


class Msg:
    def __init__(self, text=""):
        self.text = text
        self.answer = AsyncMock()


class Cb:
    def __init__(self):
        self.message = MagicMock()
        self.message.edit_text = AsyncMock()
        self.answer = AsyncMock()


async def set_kv(monkeypatch, values: dict):
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, values)


async def test_emergency_blocks_crypto_start(monkeypatch):
    await set_kv(monkeypatch, {"emergency_stop": "true"})

    class M:
        name = "USDT"
        id = 1
    cb = Cb()
    await dc.show_crypto_networks(M(), cb, State(), MagicMock())
    assert cb.answer.await_args.kwargs.get("show_alert") is True


async def test_network_choice_three_networks_no_trc20(monkeypatch):
    await set_kv(monkeypatch, {"emergency_stop": "false"})
    cb = Cb()

    class M:
        name = "USDT"
        id = 1
    await dc.show_crypto_networks(M(), cb, State(), MagicMock())
    markup = cb.message.edit_text.await_args.kwargs.get("reply_markup")
    buttons = [b.text for row in markup.inline_keyboard for b in row]
    cbs = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert any("BEP20" in t for t in buttons)
    assert any("SOL" in t for t in buttons)
    assert "TRC20" not in "".join(buttons)     # لا TRC20 — غير موجودة في TSA
    # الأزرار تُبنى شرطياً من الثابت (OD-6)
    net_cbs = [c for c in cbs if c.startswith("tsa_net:")]
    assert len(net_cbs) == len(TSA_CRYPTO_NETWORKS) == 3
    text = cb.message.edit_text.await_args.args[0]
    assert "TRC20" in text                     # سطر التحذير الصريح


async def test_amount_then_create_address_success(monkeypatch):
    """نجاح الإنشاء: الصف يحمل track_id/crypto_address/expires_at/
    raw_amount_text=pay_amount (من الرد لا الطلب) + order_id=DEP-{id}."""
    values = {"tsa_shadow_mode": "false", "dollar_rate": "1250000",
              "tsa_crypto_lifetime_minutes": "60"}
    await set_kv(monkeypatch, values)
    async with db_manager.get_session() as session:
        session.add(User(telegram_id=801, username="c1", balance=0))
        await session.commit()
    state = State({"tsa_path": "crypto", "tsa_network": "BEP20",
                   "method_name": "USDT", "tsa_provider": "tsa_crypto"})
    captured = {}

    import httpx

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = __import__("json").loads(request.content)
        return httpx.Response(200, json={
            "track_id": "TRK-X", "crypto_address": "0xAAA",
            "pay_amount": "10.01"})
    from tests.tsa.conftest import make_client
    # الرقعة على الاسم المستورد داخل الموديول (استيراد أعلى الملف)
    monkeypatch.setattr(
        "modules.wallet.handlers.deposit_crypto.get_tsa_client",
        lambda: make_client(handler))
    msg = Msg("10")
    await dc.crypto_amount_step(msg, state, MagicMock(telegram_id=801))
    assert captured["body"]["order_id"].startswith("DEP-")
    assert captured["body"]["network"] == "BEP20"
    assert captured["body"]["lifetime"] == 60
    async with db_manager.get_session() as session:
        from sqlalchemy import select
        row = (await session.execute(
            select(PendingDeposit)
            .where(PendingDeposit.user_id == 801,
                   PendingDeposit.provider == "tsa_crypto")
        )).scalar_one()
        assert row.track_id == "TRK-X"
        assert row.crypto_address == "0xAAA"
        assert row.raw_amount_text == "10.01"   # المبلغ الدقيق من الرد
        assert row.expires_at is not None
        assert row.status == DepositStatus.PENDING


async def test_create_failure_keeps_pending_null_ref_with_retry(monkeypatch):
    """فشل TSA → رسالة create_failed + الصف يبقى PENDING بمرجع NULL (F-17)."""
    values = {"tsa_shadow_mode": "false", "dollar_rate": "1250000"}
    await set_kv(monkeypatch, values)
    async with db_manager.get_session() as session:
        session.add(User(telegram_id=802, username="c2", balance=0))
        await session.commit()
    state = State({"tsa_path": "crypto", "tsa_network": "SOL",
                   "method_name": "USDT"})
    import httpx
    from tests.tsa.conftest import make_client
    monkeypatch.setattr(
        "modules.wallet.handlers.deposit_crypto.get_tsa_client",
        lambda: make_client(lambda r: httpx.Response(500, json={})))
    msg = Msg("10")
    await dc.crypto_amount_step(msg, state, MagicMock(telegram_id=802))
    text = " ".join(str(c) for c in msg.answer.await_args_list)
    assert "تعذّر إنشاء" in text or "create_failed" in text
    async with db_manager.get_session() as session:
        from sqlalchemy import select
        row = (await session.execute(
            select(PendingDeposit)
            .where(PendingDeposit.user_id == 802))).scalar_one()
        assert row.status == DepositStatus.PENDING
        assert row.track_id is None            # مرجع NULL — إعادة محاولة زرية


async def test_cancel_before_payment_rejects(monkeypatch):
    await set_kv(monkeypatch, {})
    async with db_manager.get_session() as session:
        session.add(User(telegram_id=803, username="c3", balance=0))
        await session.commit()
    dep = await db_manager.get_or_create_auto_deposit(
        user_id=803, provider="tsa_crypto", amount_cents=1000,
        method_name="USDT", currency="USDT", raw_amount_text="10")
    from utils.callback_factories import CryptoDepositCallback
    cb = Cb()
    # الصف موجود فعلاً في قاعدة الاختبار — الجلب الحقيقي يعمل بلا رقع
    await dc.crypto_cancel(
        cb, CryptoDepositCallback(action="cancel", deposit_id=dep.id),
        State(), MagicMock())
    async with db_manager.get_session() as s2:
        row = await s2.get(PendingDeposit, dep.id)
        assert row.status == DepositStatus.REJECTED
        assert "tsa_crypto_cancelled" in (row.admin_message or "")


def test_no_polling_button_anywhere():
    """لا زر «تحقق» في أي كيبورد من الموديول (لا polling API موثق — D11)."""
    import inspect
    src = inspect.getsource(dc)
    assert "تحقق من الدفعة" not in src
    assert 'btn_tsa_retry' in src    # زر إعادة المحاولة بعد فشل الإنشاء فقط
