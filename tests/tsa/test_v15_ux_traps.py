"""tests/tsa/test_v15_ux_traps.py — [V15-FSM-ESCAPE + MIN-AUTO + BAL-DIAG]

حرّاس طلبات المالك الحرفية 2026-12-06:

  E-خلاصة البلاغ: «أرسلت /start خمس مرات فردّ البوت: رقم عملية غير صالح»
  (بلقطتا شاشة مرفقتان) — راوتر المحفظة مسجَّل قبل راوتر /start فمعالجات
  الحالة تبتلع الأوامر. الحارس هنا يثبت عبر **dispatcher حقيقي** أن:
    E1  /start داخل waiting_for_tx_id يصل لمعالج /start (SkipHandler) —
        لا رسالة «رقم عملية غير صالح».
    E2  /cancel (وأي أمر) يمسح الرحلة ويعيد واجهة المحفظة — لا صمت.
    E3  الرسائل غير الأمرية تمر للرحلة كما كانت (لا انحدار).
    E5  نفس المخرج في رحلة السحب (WithdrawState.waiting_for_amount).

  M-الحد الأدنى التلقائي المنفصل (طلب: «اليدوي ممتاز لا تلمسه — التلقائي
  يحتاج تعديل مثل 0.1$ لأجرب بنفسي»):
    M1  الافتراضي 10 سنتات؛ min_deposit اليدوي ($1) لا يُطبق على التلقائي.
    M2  1250 ل.س (=0.10$ بسعر 12500) تُقبل رغم أن min_deposit=$1 ·
        1000 ل.س (=0.08$) تُرفض برسالة الحد التلقائي.
    M3  شاشة الضبط: عرض → إدخال 0.25 → يُحفظ KV=25 → الحد الجديد يسري.
    M4  إدخال فاسد/خارج المدى → رسائل إعادة إدخال لا رفض صامت.

  B/P/Q: تصنيف أخطاء الأرصدة + مقبض السحب + أعمار الطوابير (وحدات مباشرة).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import (
    AnswerCallbackQuery,
    EditMessageText,
    SendMessage,
)
from aiogram.types import (
    CallbackQuery,
    Chat,
    Message,
    Update,
    User as TgUser,
)

from database.constants import UserRole
from database.models import User

TOKEN = "100000:V15-UX-TRAPS"
CHAT_ID = 55977
USER_TG = 977

KV = {
    "emergency_stop": "false",
    "dollar_rate": "1250000",             # 12500 ل.س/$ (مخزَّن ×100)
    "min_deposit": "100",                  # اليدوي $1 — يجب ألا يُطبق على التلقائي
    "tsa_auto_deposit_enabled": "true",
    "tsa_syriatel_enabled": "true",
    "tsa_syriatel_gsm": "0992601782",
    "tsa_syriatel_cash_code": "00293687",
    "tsa_shadow_mode": "false",
}


# ── عدة المحاكاة (نمط test_v10_journey_dispatcher الحرفي) ───────────────────

class RecordingBot(Bot):
    def __init__(self):
        super().__init__(token=TOKEN)
        self.calls: list[tuple[str, dict]] = []

    async def __call__(self, method, request_timeout=None):  # noqa: D102
        name = type(method).__name__
        payload = method.model_dump(exclude_none=True)
        self.calls.append((name, payload))
        if isinstance(method, (SendMessage, EditMessageText)):
            return Message(
                message_id=len(self.calls),
                date=datetime.now(timezone.utc),
                chat=Chat(id=CHAT_ID, type="private"))
        return True

    def texts(self) -> list[str]:
        return [str(p.get("text", "")) for _, p in self.calls]

    def alerts(self) -> list[str]:
        return [str(p.get("text", "")) for n, p in self.calls
                if n == AnswerCallbackQuery.__name__]


def _tg_user() -> TgUser:
    return TgUser(id=USER_TG, is_bot=False, first_name="Cust")


def make_update_message(text: str, update_id: int) -> Update:
    msg = Message(
        message_id=update_id + 10_000,
        date=datetime.now(timezone.utc),
        chat=Chat(id=CHAT_ID, type="private"),
        from_user=_tg_user(),
        text=text)
    return Update(update_id=update_id, message=msg)


def make_update_callback(data: str, update_id: int) -> Update:
    base_msg = Message(
        message_id=999, date=datetime.now(timezone.utc),
        chat=Chat(id=CHAT_ID, type="private"),
        from_user=_tg_user(), text="screen")
    cb = CallbackQuery(id=str(update_id), from_user=_tg_user(),
                       chat_instance="ci", data=data, message=base_msg)
    return Update(update_id=update_id, callback_query=cb)


def make_customer() -> User:
    return User(telegram_id=USER_TG, username="cust", language="ar",
                role=UserRole.USER, balance=0)


class _Method:
    def __init__(self, mid: int, name: str, code: str | None):
        self.id = mid
        self.name = name
        self.code = code
        self.description_ar = ""
        self.description_en = ""


METHODS = [_Method(2, "سيريتيل كاش", "syriatel_cash")]

DEPOSIT_ID = 7777


def _fake_deposit_row() -> SimpleNamespace:
    return SimpleNamespace(
        id=DEPOSIT_ID, user_id=USER_TG, amount_cents=1000,
        provider="tsa_syriatel", method_name="سيريتيل كاش",
        currency="SYP", status="PENDING",
        created_at=datetime.now(timezone.utc))


@pytest.fixture
async def rig(monkeypatch, fernet_key):
    from tests.tsa.conftest import patch_settings_store
    from services.tsa_client import SETTINGS_KEY_TSA_API_KEY
    from utils.security import encrypt_value

    kv = dict(KV)
    kv[SETTINGS_KEY_TSA_API_KEY] = encrypt_value("v15-tsa-key")
    patch_settings_store(monkeypatch, kv)

    from services import payment_service as ps_mod
    monkeypatch.setattr(
        ps_mod.payment_service, "get_all_payment_methods",
        AsyncMock(return_value=METHODS))
    monkeypatch.setattr(
        ps_mod.payment_service, "get_payment_method_by_id",
        AsyncMock(side_effect=lambda mid: next(
            (m for m in METHODS if m.id == int(mid)), None)))

    from database import manager as dbm
    monkeypatch.setattr(dbm.db_manager, "get_or_create_auto_deposit",
                        AsyncMock(side_effect=lambda **kw: _fake_deposit_row()))
    monkeypatch.setattr(dbm.db_manager, "count_pending_auto_deposits",
                        AsyncMock(return_value=0))
    monkeypatch.setattr(dbm.db_manager, "list_pending_auto_deposits",
                        AsyncMock(return_value=[]))
    monkeypatch.setattr(dbm.db_manager, "add_audit_log",
                        AsyncMock(return_value=None))

    from services import deposit_auto_service as das
    recorded: dict = {}

    async def fake_verify(deposit, tx_id, user, bot=None, attempt=1,
                          client=None, gsm=None):
        recorded["tx_id"] = tx_id
        recorded["gsm"] = gsm
        return das.AutoVerifyResult(
            outcome=das.OUTCOME_COMPLETED, deposit_id=deposit.id,
            final_cents=1000, tx_id=tx_id, currency="SYP",
            raw_amount_text="125000", verified=True, attempt=attempt)

    monkeypatch.setattr(das, "verify_and_credit", fake_verify, raising=True)

    from modules.wallet.handlers import wallet as wallet_module
    customer = make_customer()
    dp = Dispatcher(storage=MemoryStorage())

    @dp.update.outer_middleware
    async def _inject(handler, event, data):
        data["user"] = customer
        return await handler(event, data)

    wallet_module.router._parent_router = None  # noqa: SLF001
    dp.include_router(wallet_module.router)

    # لوحة الأدمن (بوابة الدفع + الطوابير/الأرصدة) بعد المحفظة — كترتيب main.py
    from modules.admin.handlers import (
        admin_pay, admin_pay_queues, admin_pay_setup,
    )
    admin_pay.router._parent_router = None        # noqa: SLF001
    admin_pay_setup.router._parent_router = None  # noqa: SLF001
    admin_pay_queues.router._parent_router = None  # noqa: SLF001
    dp.include_router(admin_pay.router)
    dp.include_router(admin_pay_setup.router)
    dp.include_router(admin_pay_queues.router)

    bot = RecordingBot()
    try:
        yield SimpleNamespace(
            dp=dp, bot=bot, customer=customer, recorded=recorded,
            kv=kv, monkeypatch=monkeypatch)
    finally:
        await bot.session.close()
        admin_pay.router._parent_router = None        # noqa: SLF001
        admin_pay_setup.router._parent_router = None  # noqa: SLF001
        admin_pay_queues.router._parent_router = None  # noqa: SLF001


async def _feed(rig, update: Update) -> None:
    await rig.dp.feed_update(rig.bot, update)


async def press(rig, data: str, update_id: int) -> None:
    await _feed(rig, make_update_callback(data, update_id))


async def say(rig, text: str, update_id: int) -> None:
    await _feed(rig, make_update_message(text, update_id))


async def _enter_tx_step(rig) -> None:
    """دخول رحلة سيريتيل التلقائية حتى خطوة رقم العملية (S-4).

    [V21-NOVA — تحديث بإسناد قرار المالك 2026-12-09]: لا خطوة مبلغ
    لسيريتيل — دخول الرحلة بضغط زر «✅ تحقق من الدفعة» (نقطة التحول
    بنمط نوفا) — لا إدخال مبلغ نصي."""
    await press(rig, "wallet:deposit", 1)
    await press(rig, "dep_method:2", 2)
    await press(rig, "tsa_verify_payment", 3)   # [V21-NOVA] زر التحقق


# ── E: مخرج طوارئ FSM (بلاغ المالك ×2 بلقطات شاشة) ─────────────────────────
# [آلية الإصلاح] استدعاء ``cmd_start`` الحقيقي مباشرة من المعالج — ليس
# SkipHandler: ``raw_state`` يُقرأ مرة واحدة لكل تحديث فأي «امسح ثم مرّر»
# يعيد مطابقة معالجات الرحلة نفسها بـ raw_state القديم ويبتلع الأمر مجدداً
# (أثبتته المحاكاة أولاً) — الاستدعاء المباشر حتمي 100%.

async def test_e1_start_inside_tx_step_reaches_start_handler(rig):
    await _enter_tx_step(rig)
    rig.bot.calls.clear()
    await say(rig, "/start", 4)
    texts = rig.bot.texts()
    # قائمة البداية الحقيقية (cmd_start: الترحيب بلغة المستخدم)
    assert any("أهلاً بك" in t for t in texts), (
        f"قائمة البداية الحقيقية لم تُعرض بعد /start: {texts}")
    assert not any("رقم عملية غير صالح" in t for t in texts), (
        f"فخ FSM ما زال يبتلع /start (بلاغ المالك): {texts}")


async def test_e2_cancel_clears_journey_and_shows_wallet(rig):
    await _enter_tx_step(rig)
    rig.bot.calls.clear()
    await say(rig, "/cancel", 4)
    texts = rig.bot.texts()
    assert any("تم إلغاء العملية" in t for t in texts), (
        f"إشعار الإلغاء غائب: {texts}")
    assert any("محفظتك" in t or "رصيدك" in t for t in texts), (
        f"واجهة المحفظة لم تُعد بعد الإلغاء: {texts}")
    assert not any("رقم عملية غير صالح" in t for t in texts), (
        f"/cancel قُرئ مدخلاً للرحلة: {texts}")
    # الحالة مسحت: رسالة مبلغ تالية لا تُبتلع برحلة رقم العملية
    rig.bot.calls.clear()
    await say(rig, "10", 5)
    assert not any("رقم العملية" in t for t in rig.bot.texts()), (
        "الحالة لم تُمسح فعلاً بعد الإلغاء")


async def test_e3_plain_tx_number_still_reaches_engine(rig):
    await _enter_tx_step(rig)
    rig.bot.calls.clear()
    await say(rig, "288100001", 4)
    assert rig.recorded.get("tx_id") == "288100001", (
        f"رقم العملية الطبيعي لم يصل المحرك (انحدار!): {rig.recorded}")


# [V18 / PHASE_1 / O-1] حارس E5 (بدء /start داخل رحلة السحب) حُذف — لا رحلة
# سحب بعد اليوم (كولباك wd:withdraw يصطاده legacy_buttons برسالة الإيقاف).


# ── M: الحد الأدنى التلقائي المنفصل ────────────────────────────────────────

async def test_m1_default_auto_min_is_10_cents():
    from services.settings_service import SettingsService
    assert await SettingsService.get_tsa_min_auto_cents() == 10


async def test_m2_syp_below_auto_min_rejected_low_amount_passes(rig):
    """[V21-NOVA — تحديث التوقع بإسناد قرار المالك 2026-12-09، لا تمرير
    فشل]: لا رفض عند الإدخال بعد اليوم — لا خطوة مبلغ لسيريتيل أصلاً؛
    الوعد يظهر على بطاقة الافتتاح نفسها (نمط نوفا): الحد الأدنى بالدولار
    + مكافئه بالليرة بعملة الزبون. الرفع الفعلي تحت الحد انتقل للمحرك
    (UNDERPAID_MIN → طابور قرار إدارة) — يحرسه عقد V20/G-4 في محلّه
    (tests/tsa/test_v20_clean_journey.py::test_g4_*)."""
    await press(rig, "wallet:deposit", 1)
    await press(rig, "dep_method:2", 2)
    texts = rig.bot.texts()
    # 0.10$ × 12500 ل.س/$ = 1,250.00 ل.س — الحد الأدنى بعملة الزبون
    assert any("الحد الأدنى للإرسال" in t and "1,250.00 ل.س" in t for t in texts), (
        f"الحد الأدنى بعملة الزبون غائب عن بطاقة نوفا: {texts}")
    assert any("1 دولار = 12,500 ليرة سورية" in t for t in texts), (
        f"سطر السعر بعملة الزبون غائب: {texts}")


async def test_m3_admin_min_auto_screen_and_save(rig):
    await press(rig, "tsaadm:min_auto:", 1)      # شاشة الحد
    texts = rig.bot.texts()
    assert any("الحد الأدنى للإيداع التلقائي" in t for t in texts), (
        f"شاشة الحد الأدني لم تُعرض: {texts}")
    assert any("0.10" in t for t in texts), "القيمة الحالية (0.10$) غائبة"
    await press(rig, "tsaadm:min_auto_input:", 2)   # بدء الإدخال
    await say(rig, "0.25", 3)                      # قيمة جديدة
    assert rig.kv.get("tsa_min_auto_cents") == "25", (
        f"KV لم يُحفظ: {rig.kv.get('tsa_min_auto_cents')}")
    # الحد الجديد يسري فوراً: 3000 ل.س = 0.24$ (رفض) · 3125 ل.س = 0.25$ (قبول)
    await press(rig, "wallet:deposit", 4)
    await press(rig, "dep_method:2", 5)
    await say(rig, "3000", 6)
    assert any("الحد الأدنى" in t for t in rig.bot.texts()), "0.24$ قُبلت"
    await say(rig, "3125", 7)
    assert any("رقم العملية" in t for t in rig.bot.texts()), (
        "0.25$ رُفضت والحد الجديد لم يسري")


async def test_m4_invalid_and_out_of_range_inputs(rig):
    await press(rig, "tsaadm:min_auto_input:", 1)
    await say(rig, "abc", 2)
    assert any("غير مفهومة" in t for t in rig.bot.texts()), (
        "الإدخال الفاسد بلا رسالة إرشاد")
    rig.bot.calls.clear()
    await press(rig, "tsaadm:min_auto_input:", 3)
    await say(rig, "0.05", 4)      # تحت الحد الأدنى للمدى (0.10$)
    assert any("المدى" in t for t in rig.bot.texts()), (
        "خارج-المدى بلا رسالة إرشاد")
    assert rig.kv.get("tsa_min_auto_cents") is None, "قيمة فاسدة حُفظت!"


# ── B: تصنيف أخطاء الأرصدة ────────────────────────────────────────────────

def test_b1_balance_error_classification_texts():
    from modules.admin.handlers.admin_pay_queues import _classify_balance_error
    from services.tsa_errors import (
        TsaAuthError, TsaForbiddenError, TsaRateLimitedError,
        TsaUpstreamError,
    )
    assert "401" in _classify_balance_error(
        TsaAuthError("TSA 401"), "ar")
    assert "403" in _classify_balance_error(
        TsaForbiddenError("TSA 403"), "ar")
    assert "18" in _classify_balance_error(
        TsaRateLimitedError("TSA 429", retry_after=18), "ar")
    assert "502" in _classify_balance_error(
        TsaUpstreamError("TSA 502"), "ar")
    assert "شبكة" in _classify_balance_error(
        RuntimeError("connection timed out"), "ar")


def test_b6_client_tracks_last_success(monkeypatch):
    """[V15] طابع آخر قراءة ناجحة: يُضبط عند النجاح ويبقى None عند الفشل."""
    import httpx
    from services.tsa_client import TsaClient

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "success": True,
            "data": {"gsm": "0992601782", "balance": "482500"}})

    ok_client = TsaClient(api_key="k", syriatel_gsm="0992601782",
                           transport=httpx.MockTransport(handler))
    assert ok_client.last_balance_ok_ts is None
    import asyncio
    value = asyncio.run(ok_client.syriatel_balance())
    assert value == 482500 and ok_client.last_balance_ok_ts is not None

    def fail_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"success": False})

    bad_client = TsaClient(api_key="k", syriatel_gsm="0992601782",
                           transport=httpx.MockTransport(fail_handler))
    with pytest.raises(Exception):
        asyncio.run(bad_client.syriatel_balance())
    assert bad_client.last_balance_ok_ts is None


async def test_b7_refresh_alert_is_classified_not_cooldown(rig):
    """زر التحديث عند الفشل يسمّي السبب — لا تنبيه التبريد المضلل."""
    from services import tsa_client as tc_mod

    async def failing_balances():
        from services.tsa_errors import TsaAuthError
        raise TsaAuthError("TSA 401 (مفتاح غير صالح)")

    async def failing_syr():
        from services.tsa_errors import TsaAuthError
        raise TsaAuthError("TSA 401 (مفتاح غير صالح)")

    monkeypatch = rig.monkeypatch
    monkeypatch.setattr(tc_mod.get_tsa_client(), "sham_balances",
                        failing_balances, raising=False)
    monkeypatch.setattr(tc_mod.get_tsa_client(), "syriatel_balance",
                        failing_syr, raising=False)
    await press(rig, "tsaadm:refresh_bal:", 1)
    alerts = rig.bot.alerts()
    assert any("401" in a for a in alerts), (
        f"التنبيه لا يسمّي سبب 401: {alerts}")
    assert not any("30" in a and "ثانية" in a and "401" not in a
                   for a in alerts), (
        f"تنبيه التبريد المضلل ما زال يظهر: {alerts}")


# [V18 / PHASE_1 / O-1] قسم P (مقبض تفعيل السحب) حُذف مع الميزة.

# ── Q: أعمار صفوف الطوابير ────────────────────────────────────────────────

def test_q1_age_of_formats():
    from modules.admin.handlers.admin_pay_queues import _age_of
    now = datetime.now(timezone.utc)
    row = SimpleNamespace(created_at=now - timedelta(minutes=30))
    assert "30" in _age_of(row, "ar")
    row2 = SimpleNamespace(created_at=now - timedelta(hours=3))
    assert "3" in _age_of(row2, "ar")
    row3 = SimpleNamespace(created_at=None)
    assert _age_of(row3, "ar") == "—"


# ── i18n: المفاتيح الجديدة كاملة الطرفين ──────────────────────────────────

def test_i18n_new_keys_render_both_locales():
    from utils.translations import get_text
    # [V18/PHASE_1] tsaadm_payout_row حُذف مع صف تفعيل السحب
    for key in ("wallet_fsm_cancelled", "tsaadm_min_auto_row",
                "tsaadm_bal_err_auth", "tsaadm_bal_err_alert",
                "tsaadm_shadow_explained",
                "tsaadm_balances_error"):
        for lang in ("ar", "en"):
            assert get_text(key, lang), f"{key}/{lang} فارغ"
    # قالب الخطأ يقبل provider/reason
    out = get_text("tsaadm_balances_error", "ar",
                   provider="شام كاش", reason="اختبار")
    assert "شام كاش" in out and "اختبار" in out
