"""tests/tsa/test_v7_panel_config.py — [V7-PANEL-DRIVEN-CONFIG]
حارس الضبط من اللوحة (قرار المالك الموثَّق 2026-12-03).

سيناريو المشغّل الحقيقي الذي كان يفشل قبل V7: كل شيء يُضبط من لوحة البوت
(المفتاح من 🔑 المفاتيح، الرقم/العنوان — بلا أي متغير .env) → التلقائي لا
يُفعَّل أبداً لأن خطة أ-9 كانت تشترط علم env **و** KV ووجهات env حصراً.
الاختبارات هنا تُثبّت العقد الجديد: KV أولاً (فوري) ثم env احتياطاً.
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx

from database.constants import UserRole
from database.models import User
from services.settings_service import SettingsService

_ROOT = Path(__file__).resolve().parent.parent.parent


async def set_kv(monkeypatch, values: dict):
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, values)


# ── 1: العقد الموحّد KV-أولاً ثم env ───────────────────────────────────────

async def test_1_master_flag_kv_first_env_fallback(monkeypatch):
    """KV `tsa_auto_deposit_enabled` يغلب env (الزر 🤖 يسري فوراً)."""
    await set_kv(monkeypatch, {"tsa_auto_deposit_enabled": "true"})
    assert await SettingsService.is_tsa_auto_deposit_enabled() is True

    await set_kv(monkeypatch, {"tsa_auto_deposit_enabled": "false"})
    assert await SettingsService.is_tsa_auto_deposit_enabled() is False

    # لا KV → env يقرر (توافق خلفي لمن يفضّل الملف)
    await set_kv(monkeypatch, {})
    monkeypatch.setenv("TSA_AUTO_DEPOSIT_ENABLED", "true")
    assert await SettingsService.is_tsa_auto_deposit_enabled() is True
    monkeypatch.delenv("TSA_AUTO_DEPOSIT_ENABLED")
    assert await SettingsService.is_tsa_auto_deposit_enabled() is False


async def test_2_provider_enable_from_panel_only_no_env(monkeypatch):
    """جوهر شكوى المشغّل: master KV + provider KV **بلا أي env** → مفعّل."""
    monkeypatch.delenv("TSA_AUTO_DEPOSIT_ENABLED", raising=False)
    await set_kv(monkeypatch, {"tsa_auto_deposit_enabled": "true",
                               "tsa_syriatel_enabled": "true"})
    assert await SettingsService.is_tsa_syriatel_enabled() is True
    await set_kv(monkeypatch, {"tsa_auto_deposit_enabled": "true",
                               "tsa_sham_enabled": "true"})
    assert await SettingsService.is_tsa_sham_enabled() is True


async def test_3_destinations_kv_first_env_fallback(monkeypatch):
    """وجهات الاستقبال KV-أولاً (شاشة ⚙️) ثم env."""
    await set_kv(monkeypatch, {"tsa_sham_address": "0xPANEL",
                               "tsa_syriatel_gsm": "0991112223"})
    assert await SettingsService.get_tsa_sham_address() == "0xPANEL"
    assert await SettingsService.get_tsa_syriatel_gsm() == "0991112223"

    await set_kv(monkeypatch, {})
    monkeypatch.setenv("TSA_SHAM_ADDRESS", "0xENV")
    monkeypatch.setenv("TSA_SYRIATEL_GSM", "0994445556")
    assert await SettingsService.get_tsa_sham_address() == "0xENV"
    assert await SettingsService.get_tsa_syriatel_gsm() == "0994445556"


async def test_4_is_auto_journey_ready_full_panel_setup(monkeypatch):
    """مقياس التوجيه الموحّد: ضبط لوحة كامل (رقم + كود عرض) → الجاهزية true.

    [V8-JOURNEY-FIX] سيريتيل تتطلب **كود عرض** أيضاً: الرقم 09XXXXXXXX وحده
    لا يكفي — قاعدة المالك: الرقم لا يظهر للزبون أبداً، فبلا كود لا وجهة
    قابلة للعرض → رحلة يدوية (عقد الخصوصية).
    [V12-PAYMENT-HUB] الجاهزية تتطلب أيضاً **مفتاح TSA** — بلا مفتاح كانت
    الرحلة تُعد جاهزة وتموت عند التحقق (TsaAuthError → يدوي في منتصفها):
    المفتاح هنا من env (os.getenv) تماماً كمن ضبطه من 🔑 المفاتيح في DB."""
    from services import deposit_auto_service
    monkeypatch.delenv("TSA_AUTO_DEPOSIT_ENABLED", raising=False)
    monkeypatch.setenv("TSA_API_KEY", "tsa-key-for-test")
    await set_kv(monkeypatch, {
        "tsa_auto_deposit_enabled": "true", "tsa_syriatel_enabled": "true",
        "tsa_syriatel_gsm": "0992601782",
        "tsa_syriatel_cash_code": "00293687",
        "tsa_auto_paused": "false"})
    assert await deposit_auto_service.is_auto_journey_ready("tsa_syriatel") is True

    # [V8] رقم بلا كود → غير جاهز (يدوي — لا وعد ⚡ كاذب ولا كشف رقم)
    await set_kv(monkeypatch, {
        "tsa_auto_deposit_enabled": "true", "tsa_syriatel_enabled": "true",
        "tsa_syriatel_gsm": "0992601782"})
    assert await deposit_auto_service.is_auto_journey_ready("tsa_syriatel") is False

    # بلا وجهة → غير جاهز (رحلة يدوية — لا وعد ⚡ كاذب)
    await set_kv(monkeypatch, {
        "tsa_auto_deposit_enabled": "true", "tsa_syriatel_enabled": "true"})
    assert await deposit_auto_service.is_auto_journey_ready("tsa_syriatel") is False

    # القاطع مفتوح → غير جاهز (F-5)
    await set_kv(monkeypatch, {
        "tsa_auto_deposit_enabled": "true", "tsa_syriatel_enabled": "true",
        "tsa_syriatel_gsm": "0992601782",
        "tsa_syriatel_cash_code": "00293687", "tsa_auto_paused": "true"})
    assert await deposit_auto_service.is_auto_journey_ready("tsa_syriatel") is False

    # [V12] بلا مفتاح TSA → غير جاهز (رحلة كانت ستموت عند التحقق)
    monkeypatch.delenv("TSA_API_KEY", raising=False)
    await set_kv(monkeypatch, {
        "tsa_auto_deposit_enabled": "true", "tsa_syriatel_enabled": "true",
        "tsa_syriatel_gsm": "0992601782",
        "tsa_syriatel_cash_code": "00293687",
        "tsa_auto_paused": "false"})
    assert await deposit_auto_service.is_auto_journey_ready("tsa_syriatel") is False


# ── 2: العميل يقرأ وجهات KV طازجة (الأرصدة/find_tx يعملان من اللوحة) ──────

async def test_5_client_find_tx_uses_kv_destination(monkeypatch):
    """find_tx سيريتيل يرسل GSM من KV (ضُبط من اللوحة) لا من env المنشئ."""
    from services.tsa_client import TsaClient
    await set_kv(monkeypatch, {"tsa_syriatel_gsm": "0992601782"})
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["params"] = dict(request.url.params)
        return httpx.Response(200, json={
            "found": True, "history_type": "incoming", "status": "1",
            "tran_id": "T7", "amount": "1000", "currency": "SYP",
            "datetime": "2026-12-03 10:00:00", "from_name": "x"})

    client = TsaClient(api_key="k", transport=httpx.MockTransport(handler))
    await client.find_syriatel_tx("T7")
    await client.aclose()
    assert captured["params"].get("gsm") == "0992601782"


async def test_6_client_balance_uses_kv_destination(monkeypatch):
    """رصيد شام يُقرأ بوجهة KV — شكوى «الأرصدة لا تعمل» كانت وجهة فارغة."""
    from services.tsa_client import TsaClient
    await set_kv(monkeypatch, {"tsa_sham_address": "0xPANELADDR"})
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["params"] = dict(request.url.params)
        return httpx.Response(200, json={"data": {"balance": 0.05}})

    client = TsaClient(api_key="k", transport=httpx.MockTransport(handler))
    bal = await client.sham_balance()
    await client.aclose()
    assert captured["params"].get("account_address") == "0xPANELADDR"
    assert str(bal) == "0.05"


# ── 3: شاشات الضبط من اللوحة ───────────────────────────────────────────────

class FakeCb:
    def __init__(self, data: str):
        self.data = data
        self.answered: list[str] = []
        self.bot = MagicMock()
        self.message = MagicMock()
        self.message.edit_text = AsyncMock()

    async def answer(self, text=None, show_alert=False):
        self.answered.append(text or "")


def make_admin():
    return User(telegram_id=777, username="adm",
                role=UserRole.SUPER_ADMIN, balance=0)


async def test_7_master_toggle_button_flips_kv_and_audits(monkeypatch):
    """زر 🤖 يقلب KV tsa_auto_deposit_enabled + AuditLog — بلا env/إقلاع."""
    from modules.admin.handlers import admin_pay_setup
    values = {"tsa_auto_deposit_enabled": "false"}
    await set_kv(monkeypatch, values)
    cb = FakeCb("tsaadm:toggle_master")
    await admin_pay_setup.tsa_toggle_master(
        cb, None, make_admin(), None)
    assert values["tsa_auto_deposit_enabled"] == "true"
    from database.manager import db_manager
    from database.models import AuditLog
    from sqlalchemy import select
    async with db_manager.get_session() as session:
        rows = list((await session.execute(select(AuditLog))).scalars().all())
    assert any(r.action == "TSA_SETTINGS_UPDATED"
               and "tsa_auto_deposit_enabled" in str(r.details)
               for r in rows)


async def test_8_provider_screen_shows_destination_and_setup_button(monkeypatch):
    """شاشة المزوّد تعرض الوجهة الحالية + زر رجوع.

    [V23-HUB — تحديث التوقع بإسناد قرار المالك 2026-12-10 «مسار الوصول
    الصعب + واجهة غريبة»]: سيريتيل لا تمر عبر شاشة مزوّد وسيطة بعد الآن —
    provider:syriatel يفتح لوحة الحسابات الموحّدة (وجهة الاستقبال الداخلية
    معروضة في ترويستها + أزرار الإضافة/التفعيل/المزامنة داخلها — لا زر
    ⚙️ ضبط يقفز لمطالبة FSM نصية)."""
    from modules.admin.handlers import admin_pay_setup
    from utils.callback_factories import TsaAdminCallback
    await set_kv(monkeypatch, {"tsa_syriatel_gsm": "0992601782"})
    cb = FakeCb("tsaadm:provider:syriatel")
    await admin_pay_setup.tsa_provider_screen(
        cb, TsaAdminCallback(action="provider", value="syriatel"),
        make_admin(), None)
    text = cb.message.edit_text.await_args.args[0]
    markup = cb.message.edit_text.await_args.kwargs.get("reply_markup")
    buttons = [(b.text, b.callback_data)
               for row in markup.inline_keyboard for b in row]
    assert "0992601782" in text                     # الوجهة الداخلية للأدمن
    assert any("tsaadm:acc_add" in c for _, c in buttons)   # [V23] الإضافة داخل اللوحة
    assert not any("setup_syriatel" in c for _, c in buttons)  # [V23] لا مطالبة FSM
    assert any("عودة" in t for t, _ in buttons)     # زر الرجوع (btn_back)


async def test_9_setup_gsm_validation_and_save(monkeypatch):
    """FSM الضبط: رقم خاطئ يُرفض؛ رقم صحيح يُحفظ في KV + تحيّة الإكمال."""
    from modules.admin.handlers import admin_pay_setup
    values = {}
    await set_kv(monkeypatch, values)

    class Msg:
        def __init__(self, text):
            self.text = text
            self.answer = AsyncMock()

    class State:
        def __init__(self, st):
            self._st = st

        async def get_state(self):
            return self._st

        async def clear(self):
            self._st = None

        async def set_state(self, st):
            self._st = st

        async def update_data(self, **kw):
            pass

    # رقم غير صالح → رفض ورفض حفظ
    bad = Msg("12345")
    await admin_pay_setup.tsa_setup_save(
        bad, State(admin_pay_setup.TsaSetupState.waiting_syriatel_gsm),
        make_admin())
    assert "tsa_syriatel_gsm" not in values
    assert bad.answer.await_count == 1

    # رقم صحيح → KV يُحفظ؛ [V8] يُطلب بعده كود العرض (خطوة 2 — الخصوصية)
    good = Msg("0992601782")
    await admin_pay_setup.tsa_setup_save(
        good, State(admin_pay_setup.TsaSetupState.waiting_syriatel_gsm),
        make_admin())
    assert values["tsa_syriatel_gsm"] == "0992601782"
    # probe فشل (لا مفتاح) → رسالة «حُفظ» لا استثناء + طلب الكود يليها
    args = " ".join(str(a) for a in good.answer.await_args_list)
    assert "حُفظ" in args
    assert "كود" in args  # tsaadm_setup_code_prompt: «أرسل الآن كود سيريتيل كاش»


# ── 4: الشارة والتوجيه من مقياس واحد (إصلاح الاختلاط) ──────────────────────

async def test_10_badge_only_for_auto_ready_methods(monkeypatch):
    """شارة ⚡ للطرق الجاهزة حصراً — طريقة ذات كود غير مضبوطة = بلا شارة.

    [V20-P1/O-4/D-4 — تحديث التوقع بإسناد المالك O-4 (العناوين نصية)،
    لا تمرير فشل]: الترويستان صارتا نصاً في رسالة الشاشة
    (deposit_methods_screen_text) — الأزرار طرق حصراً (بلاغ الميدان C1:
    زر الترويسة كان يبدو زر طريقة قابلاً للنقر بلا فعل noop). الشارة ⚡
    تعود على **زر** الطريقة الجاهزة حقيقةً (auto_ready_ids) — غير
    الجاهزة واليدوية بلا شارة (يدوي صريح F-5)."""
    from utils.keyboards import (deposit_methods_screen_text,
                                 get_deposit_methods_keyboard)

    class M:
        def __init__(self, mid, name, code):
            self.id, self.name, self.code = mid, name, code

    methods = [M(1, "سيريتيل كاش", "syriatel_cash"),
               M(2, "شام كاش", "sham_cash"),
               M(3, "حوالة يدوية", None)]
    kb = get_deposit_methods_keyboard(methods, "ar",
                                      auto_ready_ids={1})
    texts = [b.text for row in kb.inline_keyboard for b in row]
    cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
    # الأزرار = الطرق + الرجوع حصراً — صفر أزرار ترويسة noop (C1)
    assert "dep_method_group_none" not in cbs
    assert not any("دفع فوري تلقائي" in t for t in texts)   # لا ترويسة زراً
    assert not any("دفع يدوي" in t for t in texts)
    # الشارة على زر الجاهز حقيقةً فقط (O-4) — الجاهز أولاً (O-8)
    assert "سيريتيل كاش ⚡" in texts
    assert texts.index("سيريتيل كاش ⚡") == 0
    assert "dep_method:1" in cbs
    # غير الجاهزة + اليدوية بلا شارة
    assert "شام كاش" in texts and "شام كاش ⚡" not in texts
    assert "حوالة يدوية" in texts
    assert not any(t.endswith("⚡") for t in texts
                   if t != "سيريتيل كاش ⚡")
    # الترويستان نصاً في شاشة القائمة (نفس التقسيم — مصدر واحد)
    screen = deposit_methods_screen_text(methods, {1}, "ar")
    assert "دفع فوري تلقائي" in screen and "دفع يدوي" in screen
    assert screen.index("دفع فوري تلقائي") < screen.index("دفع يدوي")
    assert "الأزرار بشارة" in screen                    # الدليل مطابق (O-4)


async def test_11_balances_screen_has_back_and_cards(monkeypatch):
    """شاشة الأرصدة: بطاقات لكل مزوّد + زر رجوع (كانت بلا كيبورد إطلاقاً).

    [V18/PHASE_7/ز-3] القراءة عبر الواجهة حصراً (get_payment_provider) —
    الرقع على مالك الشيفرة الفعلي (admin_pay_balances) بمزوّد فيك بنفس
    عقد الواجهة؛ التوقعات الحرفية (وجهة/رصيد/بطاقات/رجوع) كما هي."""
    # [V15-SPLIT] شاشة الأرصدة انتقلت حرفياً إلى admin_pay_balances —
    # الرقع على مالك الشيفرة الفعلي (facade queues يعيد التصدير فقط).
    from decimal import Decimal

    from modules.admin.handlers import admin_pay_balances
    from modules.admin.handlers import admin_pay_queues
    from services.payments.base import AccountBalance
    from utils.callback_factories import TsaAdminCallback
    await set_kv(monkeypatch, {"tsa_syriatel_gsm": "0992601782"})

    class _FakeProv:
        name = "tsa"
        balances_errors: dict = {}

        async def balances(self):
            return [AccountBalance(
                account="syriatel", currency="SYP",
                balance=Decimal("482500"))]

    async def _fake_get():
        return _FakeProv()

    monkeypatch.setattr(admin_pay_balances, "get_payment_provider",
                        _fake_get)
    monkeypatch.setattr(admin_pay_balances, "reset_provider_cache",
                        lambda: None)
    cb = FakeCb("tsaadm:balances")
    await admin_pay_queues.tsa_balances(
        cb, TsaAdminCallback(action="balances"), make_admin())
    text = cb.message.edit_text.await_args.args[0]
    markup = cb.message.edit_text.await_args.kwargs.get("reply_markup")
    assert markup is not None, "شاشة الأرصدة بلا كيبورد (المشغّل عالق)"
    buttons = [b.callback_data
               for row in markup.inline_keyboard for b in row]
    assert any(c.startswith("tsaadm:main") for c in buttons)  # زر الرجوع
    assert "0992601782" in text                    # وجهة سيريتيل معروضة
    assert "482,500" in text                      # الرصيد منسقاً
    assert "شام كاش" in text                       # بطاقة شام (غير مضبوطة)


async def test_12_deposit_step2_routes_to_auto_from_panel_kv(monkeypatch):
    """التوجيه: كل شيء من اللوحة (KV) → show_auto_intro — قبل V7 كان يقع
    للمسار اليدوي رغم اكتمال ضبط اللوحة.

    [V8-JOURNEY-FIX] عقد الخصوصية: شاشة سيريتيل تعرض **الكود** فقط
    (00293687) — الرقم الحقيقي 0992601782 لا يظهر للزبون أبداً."""
    from modules.wallet.handlers import wallet as wallet_mod
    from utils.callback_factories import DepositMethodCallback
    monkeypatch.delenv("TSA_AUTO_DEPOSIT_ENABLED", raising=False)
    monkeypatch.setenv("TSA_API_KEY", "tsa-key-for-test")
    await set_kv(monkeypatch, {
        "tsa_auto_deposit_enabled": "true", "tsa_syriatel_enabled": "true",
        "tsa_syriatel_gsm": "0992601782",
        "tsa_syriatel_cash_code": "00293687",
        "tsa_auto_paused": "false",
        "dollar_rate": "1250000"})

    class Method:
        id, name, code = 5, "سيريتيل كاش", "syriatel_cash"
        description_ar, description_en = "", ""

    async def fake_get_by_id(mid):
        return Method()

    monkeypatch.setattr(wallet_mod.payment_service, "get_payment_method_by_id",
                        staticmethod(fake_get_by_id))

    cb = FakeCb("depmethod:5")
    cb.message = MagicMock()
    cb.message.edit_text = AsyncMock()
    cb.answer = AsyncMock()

    class State:
        data = {}

        # [V20-P2/D-2 — تحديث العدة بإسناد تثبيت البطاقة]: show_auto_intro
        # يقرأ بيانات FSM (get_data) للثنائي المخزَّن — نفس عقد FSMContext.
        async def get_data(self):
            return dict(self.data)

        async def update_data(self, **kw):
            self.data.update(kw)

        async def set_state(self, st):
            pass

    await wallet_mod.deposit_step2(
        cb, DepositMethodCallback(method_id=5), State(), make_admin())
    text = cb.message.edit_text.await_args.args[0]
    assert "00293687" in text               # [V8] الكود هو ما يظهر للزبون
    assert "0992601782" not in text         # [V8] الرقم الحقيقي محجوب دوماً


async def test_13_my_deposits_back_button_goes_to_wallet(monkeypatch):
    """إيداعاتي: زر الرجوع إلى المحفظة (كان يقفز إلى معاملاتي بفلتر)."""
    from modules.wallet.handlers import wallet_history as wh
    user = MagicMock(telegram_id=918, language="ar")
    cb = FakeCb("wallet:my_deposits")
    await wh.my_deposits_screen(cb, user)
    markup = cb.message.edit_text.await_args.kwargs.get("reply_markup")
    cbs = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert "wallet:main" in cbs


async def test_14_queue_reason_friendly(monkeypatch):
    """طابور التحقق يعرض سبباً مفهوماً بدل TSAV|over_cap الخام."""
    from database.manager import db_manager
    from modules.admin.handlers import admin_pay_queues as q
    from utils.callback_factories import TsaAdminCallback
    from database.models import PendingDeposit, DepositStatus  # noqa: F401

    async with db_manager.get_session() as session:
        session.add(User(telegram_id=919, username="u19", balance=0))
        await session.commit()
    dep = await db_manager.get_or_create_auto_deposit(
        user_id=919, provider="tsa_sham", amount_cents=500,
        method_name="شام", currency="USD", raw_amount_text="5")
    await db_manager.mark_deposit_queue_reason(dep.id, "TSAV|over_cap|5000")
    cb = FakeCb("tsaadm:review")
    await q.tsa_review_queue(cb, TsaAdminCallback(action="review"),
                             make_admin())
    text = cb.message.edit_text.await_args.args[0]
    assert "فوق سقف" in text
    assert "TSAV|" not in text


def test_15_i18n_panel_keys_present_and_parity():
    """مفاتيح V7 موجودة بالعربية والإنجليزية معاً (بوابة i18n تتكفل بالعدد)."""
    ar = json.loads((_ROOT / "utils/locales/ar.json").read_text(encoding="utf-8"))
    en = json.loads((_ROOT / "utils/locales/en.json").read_text(encoding="utf-8"))
    for key in ("tsaadm_row_master", "btn_tsa_setup", "tsaadm_setup_saved",
                "tsaadm_balances_need_setup", "wh_today",
                "tsaadm_shadow_explained", "tsaadm_keys_help"):
        assert key in ar and key in en, f"{key} مفقود"
    # مفتاحا تشخيص env القديمان أُزيلتا (لا تعليمات env بعد V7)
    assert "tsaadm_diag_env_missing" not in ar
    assert "tsaadm_balance_row" not in ar
