"""tests/tsa/test_v10_journey_dispatcher.py — [V10-JOURNEY-GUARD]

حارس دائم لفصل رحلات الإيداع عبر **dispatcher حقيقي** (لا استدعاء معالجات
مباشر): راوتر المحفظة كاملاً بتضمينه الحقيقي (deposit_auto → deposit_crypto
→ wallet_history → withdraw_user → deposit_manual → wallet_admin_deps —
نفس ترتيب wallet.py) داخل Dispatcher بذاكرة FSM حقيقية + بوت مسجِّل —
ثم تغذية Update حقيقية كما يفعل تيليغرام.

لماذا هذا الحارس: اختبارات V8/V9 تستدعي المعالجات مباشرة فلا تثبت أن
**سلسلة التوجيه الكاملة** تفصل المسارات — عكس بلاغ المالك الحرفي:
«أدخلت رقم عملية التحويل فرفضها البوت برسالة الحد الأقصى 10000$» و
«الرحلات متداخلة: اليدوي يطلب تسلساً» و «الرقم الحقيقي يظهر للزبون».

السيناريوهات (كلها عبر feed_update حقيقية):
  G1  يدوي: طريقة بلا كود → مبلغ → طلب صورة إيصال (لا طلب رقم عملية).
  G2  تلقائي سيريتيل: شاشة التعليمات تعرض **الكود** لا الرقم الحقيقي.
  G3  تلقائي سيريتيل: المبلغ بالليرة (V13) → S-4 تطلب رقم العملية → إدخاله
      يستدعي التحقق بحساب التناوب — ولا رسالة سقف 10000$ في أي رد.
  G4  رقم عملية أُرسل مكان المبلغ → إرشاد «أرسل المبلغ بالليرة أولاً» (لا
      سقف) — الحارس بعتبة 9 خانات (V13) لأن مبالغ ل.س المشروعة 8 خانات.
  G5  كريبتو: اختيار الشبكة → المبلغ → بطاقة العنوان.
  G6  إدخال نصي في خطوة الإيصال → تلميح + أزرار (لا تجاهل صامت).
  G7  طريقة ذات كود غير جاهزة (سيريتيل بلا كود عرض) → يدوي بإشعار صريح.
"""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import (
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

TOKEN = "100000:V10-JOURNEY-GUARD"
CHAT_ID = 55911
USER_TG = 911

# KV المشغّل: كل الضبط من اللوحة (صفر env) — سيناريو المالك الحرفي
PANEL_KV = {
    "emergency_stop": "false",
    "dollar_rate": "1250000",           # 12500 ل.س/$ (مخزَّن ×100)
    "min_deposit": "100",
    "tsa_auto_deposit_enabled": "true", # 🤖 من اللوحة
    "tsa_syriatel_enabled": "true",
    "tsa_sham_enabled": "true",
    "tsa_syriatel_gsm": "0992601782",   # الرقم الحقيقي — داخلي حصراً
    "tsa_syriatel_cash_code": "00293687",  # كود العرض للزبون
    "tsa_shadow_mode": "false",
}


# ── عدة المحاكاة ─────────────────────────────────────────────────────────────

class RecordingBot(Bot):
    """بوت يسجّل كل نداء (SendMessage/EditMessageText/AnswerCallbackQuery)
    ويرد بردود صالحة — لا شبكة إطلاقاً."""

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
                chat=Chat(id=CHAT_ID, type="private"),
            )
        return True

    def texts(self) -> list[str]:
        return [p.get("text", "") for _, p in self.calls]


def _tg_user() -> TgUser:
    return TgUser(id=USER_TG, is_bot=False, first_name="Cust")


def make_update_message(text: str, update_id: int) -> Update:
    msg = Message(
        message_id=update_id + 10_000,
        date=datetime.now(timezone.utc),
        chat=Chat(id=CHAT_ID, type="private"),
        from_user=_tg_user(),
        text=text,
    )
    return Update(update_id=update_id, message=msg)


def make_update_callback(data: str, update_id: int) -> Update:
    base_msg = Message(
        message_id=999,
        date=datetime.now(timezone.utc),
        chat=Chat(id=CHAT_ID, type="private"),
        from_user=_tg_user(),
        text="screen",
    )
    cb = CallbackQuery(
        id=str(update_id), from_user=_tg_user(), chat_instance="ci",
        data=data, message=base_msg)
    return Update(update_id=update_id, callback_query=cb)


def make_customer() -> User:
    return User(telegram_id=USER_TG, username="cust", language="ar",
                role=UserRole.USER, balance=0)


class _Method:
    """طريقة دفع وهمية: id/name/code/descriptions."""

    def __init__(self, mid: int, name: str, code: str | None):
        self.id = mid
        self.name = name
        self.code = code
        self.description_ar = ""
        self.description_en = ""


METHODS = [
    _Method(1, "حوالة يدوية", None),
    _Method(2, "سيريتيل كاش", "syriatel_cash"),
    _Method(3, "شام كاش", "sham_cash"),
    _Method(4, "USDT", "usdt"),
]

DEPOSIT_ID = 4242


def _fake_deposit_row() -> SimpleNamespace:
    return SimpleNamespace(
        id=DEPOSIT_ID, user_id=USER_TG, amount_cents=1000,
        provider="tsa_syriatel", method_name="سيريتيل كاش",
        currency="USD", status="PENDING")


async def _noop_get_or_create(**kwargs):
    return _fake_deposit_row()


@pytest.fixture
async def rig(monkeypatch, fernet_key):
    """يبني dispatcher حقيقياً + يرقّع الخدمات الخارجية (KV/طرق الدفع/المحرك).

    [V12-PAYMENT-HUB] المفتاحان (المحلي/التاجر) في KV **مشفَّرين** — كما
    حفظهما المشغّل من شاشة 🔑 المفاتيح (سيناريو المالك الحرفي يبقى «كل
    الضبط من اللوحة — صفر env»: جاهزية V12 تتطلب مفتاحاً، وإلا كانت
    الرحلة تُعد جاهزة وتموت عند التحقق — الثغرة التي أغلقتها V12)."""
    from tests.tsa.conftest import patch_settings_store
    from services.tsa_client import (
        SETTINGS_KEY_TSA_API_KEY,
        SETTINGS_KEY_TSA_MERCHANT_API_KEY,
    )
    from utils.security import encrypt_value
    kv = dict(PANEL_KV)
    kv[SETTINGS_KEY_TSA_API_KEY] = encrypt_value("dispatcher-tsa-key")
    kv[SETTINGS_KEY_TSA_MERCHANT_API_KEY] = encrypt_value(
        "dispatcher-merchant-key")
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
                        _noop_get_or_create)

    # محرك التحقق: مسجِّل يعيد نتيجة مكتملة ناجحة (نختبر التوجيه لا TSA)
    from services import deposit_auto_service as das
    recorded: dict = {}

    async def fake_verify_and_credit(deposit, tx_id, user, bot=None,
                                     attempt=1, client=None, gsm=None):
        recorded["gsm"] = gsm
        recorded["tx_id"] = tx_id
        recorded["attempt"] = attempt
        return das.AutoVerifyResult(
            outcome=das.OUTCOME_COMPLETED, deposit_id=deposit.id,
            final_cents=1000, tx_id=tx_id, currency="SYP",
            raw_amount_text="125000", verified=True, attempt=attempt)

    monkeypatch.setattr(das, "verify_and_credit", fake_verify_and_credit,
                        raising=True)

    # بناء dispatcher حقيقي بنفس ترتيب wallet.py — راوتر المحفظة singleton
    # على مستوى الوحدة: يُفصل عن dispatcher الاختبار السابق قبل الإلحاق
    # (aiogram يمنع إلحاق راوتر له أب أصلاً).
    from modules.wallet.handlers import wallet as wallet_module
    customer = make_customer()
    dp = Dispatcher(storage=MemoryStorage())

    @dp.update.outer_middleware
    async def _inject(handler, event, data):
        data["user"] = customer
        return await handler(event, data)

    # فصل الراوتر عن dispatcher الاختبار السابق (aiogram يمنع إعادة إلحاق
    # راوتر له أب — الفصل عبر الحقل الداخلي هو الطريق الوحيد للعزل الاختباري)
    wallet_module.router._parent_router = None  # noqa: SLF001
    dp.include_router(wallet_module.router)

    bot = RecordingBot()
    try:
        yield SimpleNamespace(
            dp=dp, bot=bot, customer=customer, recorded=recorded,
            monkeypatch=monkeypatch)
    finally:
        await bot.session.close()


async def _feed(rig, update: Update) -> None:
    await rig.dp.feed_update(rig.bot, update)


async def press(rig, data: str, update_id: int) -> None:
    await _feed(rig, make_update_callback(data, update_id))


async def say(rig, text: str, update_id: int) -> None:
    await _feed(rig, make_update_message(text, update_id))


# ── G1: المسار اليدوي يطلب صورة الإيصال — لا رقم عملية ─────────────────────

async def test_g1_manual_journey_asks_for_photo_not_tx(rig):
    await press(rig, "wallet:deposit", 1)
    await press(rig, "dep_method:1", 2)      # حوالة يدوية (بلا كود)
    await say(rig, "10", 3)                   # المبلغ
    texts = rig.bot.texts()
    assert any("صورة" in t and "الخطوة" not in t for t in texts), (
        f"المسار اليدوي يجب أن يطلب صورة الإيصال: {texts}")
    assert not any("رقم العملية" in t for t in texts), (
        f"اليدوي لا يطلب رقم عملية أبداً (بلاغ التسلس): {texts}")
    # 10$ × 12500 ل.س/$ = 125,000 ل.س — الصيغة المرجعية C-3
    assert any("125000.00" in t for t in texts), (
        f"المعادل المحلي لـ10$ بسعر 12500 (125,000 ل.س) يجب أن يظهر: {texts}")


# ── G2: شاشة سيريتيل التلقائية تعرض الكود لا الرقم ─────────────────────────

async def test_g2_auto_intro_shows_code_hides_number(rig):
    await press(rig, "wallet:deposit", 1)
    await press(rig, "dep_method:2", 2)      # سيريتيل كاش (جاهزة ⚡)
    texts = rig.bot.texts()
    intro = [t for t in texts if "سيريتيل" in t]
    assert intro, f"شاشة تعليمات سيريتيل لم تُعرض: {texts}"
    joined = "\n".join(intro)
    assert "00293687" in joined, f"كود العرض مفقود: {joined}"
    assert "0992601782" not in joined, (
        f"الرقم الحقيقي تسرب للزبون (خصوصية التاجر): {joined}")


# ── G3: الرحلة التلقائية كاملة — رقم العملية يصل المحرك بلا رسالة سقف ──────

async def test_g3_full_auto_journey_tx_reaches_engine(rig):
    await press(rig, "wallet:deposit", 1)
    await press(rig, "dep_method:2", 2)
    await say(rig, "125000", 3)                # المبلغ بالليرة (125,000 ل.س = 10$)
    await say(rig, "288100001", 4)            # رقم العملية
    texts = rig.bot.texts()
    assert rig.recorded.get("tx_id") == "288100001", (
        f"رقم العملية لم يصل المحرك: {rig.recorded}")
    assert rig.recorded.get("gsm") == "0992601782", (
        f"التحقق لم يستخدم حساب التناوب: {rig.recorded}")
    # [V13] صدى المبلغ بعملة الزبون + المكافئ بالدولار في رحلة ل.س
    assert any("125,000 ل.س" in t and "10.00$" in t for t in texts), (
        f"صدى المبلغ بالليرة غائب: {texts}")
    # رسالة السقف الحرفية (لا مجرد "10000" — مثال رقم العملية يحويها عرضاً)
    assert not any("الحد الأقصى للشحن" in t for t in texts), (
        f"رسالة سقف 10000$ ظهرت في رحلة سليمة (بلاغ المالك): {texts}")
    assert any("تم تأكيد إيداعك تلقائياً" in t for t in texts), texts


# ── G4: رقم عملية أُرسل مكان المبلغ → إرشاد لا رسالة سقف ───────────────────

async def test_g4_tx_number_as_amount_gets_guidance(rig):
    await press(rig, "wallet:deposit", 1)
    await press(rig, "dep_method:2", 2)
    await say(rig, "288100001", 3)            # رقم عملية مكان المبلغ!
    texts = rig.bot.texts()
    # [V13] رحلة سيريتيل ل.س: الحارس بعتبة 9 خانات يلتقط رقم العملية
    # الكلاسيكي (9 خانات) → إرشاد «أرسل المبلغ أولاً» (بلغة الليرة)
    assert any("المبلغ بالليرة السورية أولاً" in t for t in texts), (
        f"إرشاد «أرسل المبلغ أولاً» غائب: {texts}")
    assert not any("الحد الأقصى للشحن" in t for t in texts), (
        f"رسالة السقف المضللة ظهرت (جذر بلاغ المالك): {texts}")


# ── G5: الرحلة الكريبتو — شبكة ثم مبلغ ثم بطاقة عنوان ──────────────────────

async def test_g5_crypto_journey_network_amount_address(rig):
    rig.monkeypatch.setattr(
        "services.settings_service.SettingsService.is_tsa_crypto_kv_enabled",
        staticmethod(AsyncMock(return_value=True)), raising=True)
    from monitoring import tsa_webhook
    rig.monkeypatch.setattr(
        tsa_webhook, "is_tsa_crypto_webhook_enabled",
        AsyncMock(return_value=True), raising=True)

    class _FakeTsaClient:
        async def create_crypto_white_label(self, amount, **kw):
            return {"track_id": "TRK1",
                    "crypto_address": "0xPayAddr111111111111111111111111",
                    "pay_amount": str(amount)}

    from database import manager as dbm
    rig.monkeypatch.setattr(dbm.db_manager, "mark_crypto_fields",
                            AsyncMock(return_value=True))
    # الرقعة على مساحة أسماء deposit_crypto (استورد get_tsa_client مباشرة
    # عند تحميل الوحدة — رقعة services.tsa_client لا تصله بعد الاستيراد)
    from modules.wallet.handlers import deposit_crypto as dc_mod
    rig.monkeypatch.setattr(dc_mod, "get_tsa_client",
                            lambda: _FakeTsaClient())

    await press(rig, "wallet:deposit", 1)
    await press(rig, "dep_method:4", 2)      # USDT
    texts = rig.bot.texts()
    assert any("USDT" in t for t in texts), f"شاشة الشبكات غائبة: {texts}"
    await press(rig, "tsa_net:BEP20", 3)
    await say(rig, "10", 4)
    texts = rig.bot.texts()
    assert any("0xPayAddr111111111111111111111111" in t for t in texts), (
        f"بطاقة العنوان لم تُعرض: {texts}")


# ── G6: نص في خطوة الإيصال → تلميح لا تجاهل ────────────────────────────────

async def test_g6_proof_step_text_gets_hint(rig):
    await press(rig, "wallet:deposit", 1)
    await press(rig, "dep_method:1", 2)
    await say(rig, "10", 3)
    rig.bot.calls.clear()
    await say(rig, "الرقم غير موجود عندي", 4)   # نص في خطوة الصورة
    texts = rig.bot.texts()
    assert any("صورة" in t for t in texts), (
        f"التلميح لم يُجب على النص في خطوة الإيصال (تجاهل صامت): {texts}")


# ── G7: سيريتيل بلا كود عرض → يدوي بإشعار صريح (لا وعد ⚡ كاذب) ────────────

async def test_g7_unready_coded_method_falls_back_manual_with_notice(rig):
    from services.settings_service import SettingsService
    async def no_code(key, default=None):
        if key == "tsa_syriatel_cash_code":
            return ""
        return None
    # فرّغ كود العرض فقط (KV layer — يمر عبر _kv_or_env_str)
    async def fake_kv_or_env_str(key, env):
        if key == "tsa_syriatel_cash_code":
            return ""
        return await SettingsService.get_setting(key)
    rig.monkeypatch.setattr(
        SettingsService, "_kv_or_env_str",
        staticmethod(fake_kv_or_env_str), raising=True)

    await press(rig, "wallet:deposit", 1)
    await press(rig, "dep_method:2", 2)
    texts = rig.bot.texts()
    assert any("الشحن التلقائي غير متاح حالياً" in t for t in texts), (
        f"إشعار التحويل اليدوي الصريح غائب: {texts}")
    assert not any("00293687" in t for t in texts), texts


# ── G8: أزرار الإبحار في كل خطوة لها معالجات حقيقية ────────────────────────

async def test_g8_navigation_buttons_all_alive(rig):
    """كل كولباك تبنيه شاشات الرحلة يجب أن يجد معالجاً — لا «انتهت صلاحية
    هذه العملية» بعد اليوم (fallback يلتقط ما لا معالج له)."""
    await press(rig, "wallet:deposit", 1)
    await press(rig, "dep_method:2", 2)
    await say(rig, "125000", 3)               # [V13] مبلغ ل.س صحيح (10$)
    # اجمع كل الكولباكات من كيبوردات الردود المسجلة
    import json as _json
    datas: set[str] = set()
    for name, payload in rig.bot.calls:
        markup = payload.get("reply_markup")
        if not markup:
            continue
        raw = markup if isinstance(markup, str) else _json.dumps(
            markup, default=lambda o: o.model_dump() if hasattr(o, "model_dump") else str(o))
        for token in ("wallet:amount", "wallet:deposit", "wallet:main",
                      "tsa_fallback_photo", "depcry:"):
            if token in raw:
                datas.add(token)
    assert {"wallet:amount", "wallet:deposit", "wallet:main"} <= datas, (
        f"أزرار الإبحار لم تُبنَ في الرحلة: {datas}")
    # كل زر منها يجب أن يُجاب (لا استثناء غير معالَج)
    rig.bot.calls.clear()
    await press(rig, "wallet:amount", 4)
    assert rig.bot.calls, "زر ✏️ تغيير المبلغ لم يستجب"
    rig.bot.calls.clear()
    await press(rig, "wallet:main", 5)
    assert any(p.get("text", "").find("المحفظة") >= 0 or p.get("text", "")
               for _, p in rig.bot.calls), (
        f"زر ❌ إلغاء لم يعيد شاشة المحفظة: {rig.bot.texts()}")
