"""tests/payments/test_tsa_regression_gate11.py — [V18/PHASE_9] بوابة
الانحدار 11: رحلات الزبون الحية على TSA بعد V18 مطابقة لسلوك V16.

خارج الخسارات الموثقة حصراً (السحب — O-1 · الويبهوك — D-7 · تصحيح تسمية
زر تأكيد الشحن من عائلة السحب إلى عائلته — PHASE_6 موثق):

  (1) إيداع شام/سيريتيل: نفس الرحلة والرسائل ونافذة المحاولات والتحقق —
      عبر الواجهة فقط تحت الغطاء.
  (2) الشحن الحر: نفس الرسائل والتسعير القائم (سعر المنتج كما هو) والتحقق
      من الرقم (09x) — ورقة النجاح: نجاح فوري بمرجع (bill_code إن وُجد
      وإلا رقم الطلب الداخلي) [V18.1/F1-7/7 — تحديث التوقع بإسناد استبدال
      A-4 وقرار المالك F-O5 من خطة V18.1، ليس تمريراً لفشل].
  (3) المحفظة والقوائم: لا زر سحب ولا زر كريبتو ولا أي عنصر جديد ظاهر.
  (4) اللوحات الإدارية: نفس الوظائف بأسماء محايدة (D-14) — بلا شاشة
      مفقودة (الشاشات الجديدة إضافية موثقة).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import httpx

from database.constants import UserRole
from database.manager import db_manager
from database.models import User
from modules.recharge.handlers import recharge_user as ru
from utils.callback_factories import ProductCallback


# ── عدة ─────────────────────────────────────────────────────────────────────

async def _kv(monkeypatch, values: dict):
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, values)


def _user(uid=900, role=UserRole.USER):
    return User(telegram_id=uid, username=f"g{uid}", role=role, balance=0,
                language="ar")


class _State:
    def __init__(self):
        self.data: dict = {}
        self.states: list = []

    async def get_data(self):
        return dict(self.data)

    async def update_data(self, **kw):
        self.data.update(kw)

    async def set_state(self, st):
        self.states.append(st)

    async def clear(self):
        self.data = {}


class _Cb:
    def __init__(self):
        self.answered: list[str] = []
        self.bot = MagicMock()
        self.message = MagicMock()
        self.message.edit_text = AsyncMock()
        self.message.answer = AsyncMock()

    async def answer(self, text=None, show_alert=False):
        self.answered.append(text or "")


class _Msg:
    def __init__(self, text: str):
        self.text = text
        self.answer = AsyncMock()


# ── (1) إيداع شام/سيريتيل — الرحلة والرسائل والنافذة عبر الواجهة ───────────

async def test_g11_1_deposit_journey_texts_window_and_engine(monkeypatch):
    """(1) نصوص رحلة الإيداع على عقد نصوص V18.1 [تحديث التوقع بإسناد
    استبدال A-6 وقرارات المالك F-O3/F-O4 من خطة V18.1، ليس تمريراً لفشل]:
    الكود حاضراً بلا رقم حقيقي · صفر ترقيم «الخطوة X من 3» (ملغى كلياً)
    · توجيه «تحويل كاش وليس دفع لحساب» في تعليمات سيريتيل (F-O4 حرفياً)
    · الوعد الصادق «يُغلق الطلب تلقائياً» بدل «مراجعة بصورة الإيصال»
    الكاذبة · ثوابت نافذة V16 (3 محاولات · 20 محاولة/ساعة) + المحرك
    يعمل عبر الواجهة على TSA الحقيقي بنفس حساب C-3."""
    from utils.translations import get_text

    # [V19/PHASE_5/D-10 + O-1 — تحديث التوقع بإسناد، لا تمرير فشل]: بلاغ
    # B-1 → مسار التدفق بمصطلحات التطبيق الحقيقية ({menu_transfer} ←
    # {menu_to_card} ← الكود) و«كود المتجر».
    # [V20-P2/O-1 · O-2 — تحديث التوقع بإسناد إقفال V-1 (قرار المالك
    # الحرفي 2026-12-09)، لا تمرير فشل]: «تحويل إلى حساب سيريتيل كاش» +
    # تحويل يدوي حصراً + الوجهة «كود المتجر» لا «بطاقة».
    # [V21-NOVA — تحديث التوقع بإسناد قرار المالك 2026-12-09 («هكذا يجب
    # أن يكون عنا السيريتيل كاش» بلقطة بوت نوفا المنافس)، لا تمرير فشل]:
    # البطاقة صارت نمط نوفا — الكود + سطر السعر + سطر الحد الأدنى
    # (دولار + مكافئ ل.س) + توجيه زر «✅ تحقق من الدفعة»؛ مسار القوائم
    # (menu_transfer/menu_to_card) حُذف مع المفتاحين نهائياً.
    intro = get_text("tsa_dep_intro_syriatel", "ar", code="00293687",
                     rate="12500", min_usd="0.10", min_syp="1,250.00")
    assert "00293687" in intro and "كود المتجر" in intro, intro
    assert "1 دولار = 12500 ليرة سورية" in intro, intro
    assert "الحد الأدنى للإرسال: 0.10 دولار = 1,250.00 ل.س" in intro, intro
    assert "تحقق من الدفعة" in intro, intro
    assert "تحويل يدوي حصراً" in intro and "بطاقة" not in intro, intro
    assert "الخطوة" not in intro  # [A-6] الترقيم ملغى كلياً
    sham_intro = get_text("tsa_dep_intro_sham", "ar", account="ACC-1",
                          rate="12500")
    assert "ACC-1" in sham_intro and "الخطوة" not in sham_intro
    # [V19/D-8] شاشة رقم العملية صارت بطاقة الرحلة — الوعد انتقل لرسالة
    # الخطأ نفسها (قالب الخطة البند ب: «يكفي في رسالة الخطأ نفسها»)
    enter_tx = get_text("tsa_dep_enter_tx", "ar", amount="10.00")
    assert "رقم العملية" in enter_tx and "3 محاولات" not in enter_tx
    # [A-6/F5-1] الوعد الكاذب القديم («مراجعة يدوية بصورة الإيصال») انتهى —
    # البديل الصادق يعيش في رسالة الخطأ + الرسالة النهائية (F-2)
    assert "بصورة الإيصال" not in enter_tx
    not_found = get_text("tsa_dep_not_found", "ar", attempt="2")
    assert "من 3" in not_found
    final_closed = get_text("tsa_dep_not_found_final_closed", "ar",
                            tries="3", id="9", tx_id="123")
    assert "أُغلق طلب" in final_closed and "الدعم" in final_closed

    from services.tsa_client import (
        TSA_FIND_ATTEMPTS_PER_HOUR,
        TSA_NOT_FOUND_TRIES,
    )
    assert TSA_NOT_FOUND_TRIES == 3          # نافذة V16 حرفياً
    # [V18.1/F3-1 — تحديث التوقع بإسناد استبدال A-3 وقرار المالك F-O7 من
    # خطة V18.1، ليس تمريراً لفشل] الحد رفع من 6 إلى 20 محاولة/ساعة —
    # حارس 6 كان يضرب المشغّل المختبر خلال دقائق.
    assert TSA_FIND_ATTEMPTS_PER_HOUR == 20

    # المحرك عبر الواجهة (TSA حقيقي بعميل بحقن نقل) — نفس مقياس d-4
    await _kv(monkeypatch, {"tsa_shadow_mode": "false",
                            "dollar_rate": "1250000"})
    from database.models import PendingDeposit
    from services import deposit_auto_service as das
    from services.payments.providers.tsa import TSAProvider

    async with db_manager.get_session() as session:
        user = User(telegram_id=901, username="g901", balance=0)
        session.add(user)
        await session.commit()
    dep = await db_manager.get_or_create_auto_deposit(
        user_id=901, provider="tsa_sham", amount_cents=68,
        method_name="شام كاش", currency="SYP", raw_amount_text="8500")

    # [V21.2 — إصلاح تعفُّن تاريخي] كان التاريخ ثابتاً (2026-12-08 10:00)
    # فيصير «قديماً» بعد يوم من كتابته فتسقط البوابة بـ OLD_TX بلا أي
    # تغيير في الكود. الآن: طابع زمني ديناميكي حديث (قبل 5 دقائق) —
    # داخل نافذة الحداثة الافتراضية (24س) أياً كان يوم تشغيل الاختبار.
    _tx_dt = (datetime.now(timezone.utc) - timedelta(minutes=5)
              ).strftime("%Y-%m-%d %H:%M:%S")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "success": True,
            "data": {"found": True, "transaction": {
                "tran_id": "G11SHAM", "from_name": "s", "to_name": "m",
                "currency": "SYP", "amount": "8500",
                "datetime": _tx_dt, "account": "a",
                "note": ""}}})

    from tests.tsa.conftest import make_client
    provider = TSAProvider()
    provider._client = lambda c=make_client(handler): c
    res = await das.verify_and_credit(dep, "G11SHAM", user, bot=None,
                                      client=provider)
    assert res.outcome == "COMPLETED"
    assert res.final_cents == 68
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, dep.id)
        assert row.external_tx_id == "G11SHAM"


# ── (2) الشحن الحر — نفس الرسائل والتسعير والتحقق (V16 حرفياً) ─────────────

async def test_g11_2_free_recharge_journey_flow(monkeypatch, fernet_key):
    """(2) الرحلة كاملة: اعتراض الشراء → إدخال الرقم (تحقق 09x) → شاشة
    التأكيد (زر تأكيد الشحن) → التنفيذ عبر الواجهة → رسالة النجاح بمرجع
    (bill_code — رد V16 الحرفي هنا يحمله). التسعير = سعر المنتج كما في V16
    (لا هامش في المبلغ الحر).
    [V18.1/F1-7/7 — استبدال A-4 بقرار المالك F-O5] ورقة النجاح صارت
    «مرجعاً فورياً»: bill_code إن وُجد وإلا رقم الطلب الداخلي — هذا
    الاختبار يثبت الجهة الأولى (bill_code حاضر) والجهة الثانية (رقم
    الطلب عند غيابه) في test_v181_recharge_envelope.py حارس 1 — تحديث
    التوقع موثق هنا بإسناده، ليس تمريراً لفشل."""
    from utils.security import encrypt_value
    await _kv(monkeypatch, {
        "recharge_enabled": "true",
        "payment_transfer_pin_tsa": encrypt_value("1111"),
        "dollar_rate": "1250000"})

    product = MagicMock()
    product.id = 55
    product.price_usd = 200                    # 2.00$ — كما في V16 بلا هامش
    product.category = MagicMock()
    product.category.name = "phone_recharge"

    from services import catalog_service as catalog_module
    monkeypatch.setattr(catalog_module.catalog_service,
                        "get_product_details",
                        AsyncMock(return_value=product))
    from services.order_creation_service import order_creation_service

    class _Order:
        id = 4210
    monkeypatch.setattr(
        order_creation_service, "execute_purchase",
        AsyncMock(return_value=(True, "ok", _Order())))

    # عميل شحن TSA حقيقي بحقن نقل — رد V16 الحرفي (bill_code)
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": True, "data": {
            "bill_code": "BC-G11", "recharge_amount": "2.0",
            "tax": "0.06", "fee": "0"}})

    from services.payments.providers.tsa import TSAProvider
    from services.payments.providers.tsa_recharge import TsaTransfersClient
    monkeypatch.setenv("TSA_API_KEY", "tsa-key-g11")
    client = TsaTransfersClient(
        transport=httpx.MockTransport(handler), syriatel_gsm="0999999999")

    async def _pin():
        return "1111"
    import services.payments.providers.tsa_recharge as _tr
    monkeypatch.setattr(_tr, "_resolve_pin", _pin)

    provider = TSAProvider()
    provider._recharge_client = lambda c=client: c
    import services.recharge_service as _rs
    _orig_exec = _rs.execute_recharge

    async def _exec(user, to_gsm, cents, **kw):
        return await _orig_exec(user, to_gsm, cents, provider=provider, **kw)
    monkeypatch.setattr(_rs, "execute_recharge", _exec)

    # الخطوة 1: الاعتراض → شاشة إدخال الرقم (رسالة V16 نفسها)
    user = _user(902)
    state = _State()
    cb = _Cb()
    await ru.recharge_buy_now_intercept(
        cb, ProductCallback(action="buy_now", product_id=55), state, user)
    edit_args = cb.message.edit_text.await_args.args
    assert "rech_enter_phone" and edit_args, "شاشة إدخال الرقم"
    assert state.data.get("rech_mode") == "free"
    assert state.data.get("rech_price_cents") == 200

    # رقم خاطئ → رسالة الخطأ القائمة ولا تتقدم الحالة (تحقق 09x)
    bad = _Msg("051234")
    await ru.recharge_phone_step(bad, state, user)
    assert bad.answer.await_count == 1, "رسالة خطأ الرقم"
    assert state.data.get("rech_phone") is None, "لا تقدم برقم خاطئ"

    # رقم صحيح → شاشة التأكيد (زر تأكيد الشحن) والحالة تقدمت
    good = _Msg("0931234567")
    await ru.recharge_phone_step(good, state, user)
    assert state.data.get("rech_phone") == "0931234567"
    assert state.states  # تقدمت الحالة إلى التأكيد

    # الخطوة 3: التنفيذ → رسالة النجاح بـ bill_code (V16 حرفياً)
    state.data["rech_phone"] = "0931234567"
    state.data["rech_price_cents"] = 200
    state.data["rech_product_id"] = 55
    state.data["rech_mode"] = "free"
    cb2 = _Cb()
    await ru.recharge_execute(cb2, state, user)
    answers = [str(c.args[0]) for c in cb2.message.answer.await_args_list]
    assert any("BC-G11" in a for a in answers), answers
    assert any("0931234567" in a for a in answers), answers


# ── (3) المحفظة والقوائم — لا سحب ولا كريبتو ولا عنصر جديد ظاهر ────────────

async def test_g11_3_no_withdrawal_no_crypto_visible(monkeypatch):
    """(3) كيبورد المحفظة = الأزرار الأربعة القائمة حصراً (إيداع/معاملاتي/
    إيداعاتي/رجوع) · طرق الإيداع من قاعدة البيانات حصراً (لا صف كريبتو) ·
    لا بادئة wd:/wdadm: وظيفية في أي كيبورد."""
    from utils.keyboards import get_wallet_keyboard
    kb = get_wallet_keyboard("ar", None)
    flat = [(b.text, str(b.callback_data))
            for row in kb.inline_keyboard for b in row]
    actions = [c for _, c in flat]
    assert len(flat) == 4, flat                     # لا عنصر جديد ظاهر
    assert any(a.startswith("wallet:deposit") for a in actions)
    assert any(a.startswith("whis:") for a in actions)          # معاملاتي
    assert any("my_deposits" in a for a in actions)  # إيداعاتي
    assert any(a.startswith("main_menu:") for a in actions)    # رجوع
    # لا سحب ولا كريبتو في أي نص/كولباك
    for text, action in flat:
        assert "سحب" not in text, text
        assert "wd:" not in action and "wdadm:" not in action
        assert "crypto" not in action.lower() and "usdt" not in action.lower()

    # لا مفاتيح أزرار سحب/كريبتو-وايت-ليبل في اللغتين (طُهرت PHASE_1/4/8)
    import json
    from pathlib import Path
    base = Path(__file__).resolve().parents[2] / "utils" / "locales"
    for lang in ("ar", "en"):
        data = json.loads((base / f"{lang}.json").read_text(encoding="utf-8"))
        assert not [k for k in data if k.startswith(("wd_", "btn_wd",
                                                     "wdadm_"))]
        assert not [k for k in data if k.startswith("tsa_crypto_")]


# ── (4) اللوحات الإدارية — نفس الوظائف بلا شاشة مفقودة (D-14) ──────────────

async def test_g11_4_admin_panels_same_functions_neutral_names(monkeypatch):
    """(4) [V18.1/F6 — تحديث التوقع بإسناد إعادة الهيكلة المأمورة في خطة
    V18.1 (F6-1/F6-2/F-O6)، ليس تمريراً لفشل] بوابة الدفع بـ7 صفوف
    مجموعية تحمل وظائف V16 كلها: التشغيل/المزوّدان/الظل/الطوابير/
    الأرصدة/الفحص مباشرة + البقية (المزوّد/PIN/الوجهات/المفاتيح/
    الحد الأدنى/الطرق) خلف شاشة «⚙️ إعدادات الدفع» الفرعية الجديدة —
    لا شاشة مفقودة (الشاشات الجديدة إضافية موثقة) · قائمة الطوابير:
    الإيداعان القائمان + طابور الشحن — لا طابور سحب."""
    from modules.admin.handlers.admin_pay import _panel_kb
    kb = _panel_kb(0, 0, False, "ar", "🟢", "🟢", False, True, "0.10",
                   cats_capable=False, rech_count=0)
    flat = [str(b.callback_data)
            for row in kb.inline_keyboard for b in row]
    present = set(flat)

    def _has(action: str) -> bool:
        # TsaAdminCallback يضغط إلى «tsaadm:{action}[:{value}]»
        return any(
            c == f"tsaadm:{action}" or c.startswith(f"tsaadm:{action}:")
            or c == action for c in present)

    # [F6-1] الصفوف السبعة — حارس عددي دائم (F6-6/2)
    assert len(kb.inline_keyboard) <= 7, (
        f"بوابة الدفع تضخمت: {len(kb.inline_keyboard)} صفوف")
    # وظائف V16 المباشرة في البوابة
    panel_actions = [
        "toggle_master", "provider:syriatel", "provider:sham",
        "toggle_shadow", "queues", "balances", "health",
    ]
    missing = [a for a in panel_actions if not _has(a)]
    assert not missing, f"شاشة V16 مفقودة من البوابة: {missing}"
    assert _has("settings"), "شاشة الإعدادات الفرعية مفقودة"
    # لا أثر سحب في أي لوحة
    assert not [c for c in present if "wd" in c.lower()], present

    # [F6-2] شاشة الإعدادات الفرعية تفتح الستة + الفئات بالقدرة
    from modules.admin.handlers.admin_pay import pay_settings_screen
    from utils.callback_factories import TsaAdminCallback as _TAC
    cb = _Cb()
    await pay_settings_screen(cb, _TAC(action="settings"),
                              _user(904, UserRole.ADMIN))
    sflat = [str(b.callback_data)
             for row in cb.message.edit_text.await_args.kwargs[
                 "reply_markup"].inline_keyboard for b in row]

    def _shas(action: str) -> bool:
        return any(
            c == f"tsaadm:{action}" or c.startswith(f"tsaadm:{action}:")
            or c == action for c in sflat)

    settings_actions = ["provider_choice", "pin", "destinations", "keys",
                        "min_auto"]
    missing2 = [a for a in settings_actions if not _shas(a)]
    assert not missing2, f"مدخل مفقود من شاشة الإعدادات: {missing2}"
    assert "adm_paym" in sflat, sflat  # طرق الدفع

    # قائمة الطوابير: pending + review + rech_queue — بلا طابور سحب
    from modules.admin.handlers.admin_pay import tsa_queues_menu
    await _kv(monkeypatch, {})
    cb = _Cb()
    await tsa_queues_menu(cb, None, _user(903, UserRole.ADMIN))
    qflat = [str(b.callback_data)
             for row in cb.message.edit_text.await_args.kwargs[
                 "reply_markup"].inline_keyboard for b in row]

    def _qhas(action: str) -> bool:
        return any(
            c == f"tsaadm:{action}" or c.startswith(f"tsaadm:{action}:")
            or c == action for c in qflat)

    assert all(_qhas(a) for a in ("pending", "review", "rech_queue")), qflat
    assert not [c for c in qflat if "wd" in c.lower()], qflat

    # الوحدات الست بأسمائها المحايدة (D-14) تصدّر راوتراتها (التسجيل القائم)
    # — بترتيب استيراد main.py/test_v5_runtime_fixes القائم (setup أخيراً
    # كي تُسحب accounts من داخلها دون استيراد دائري جزئي).
    from modules.admin.handlers import (
        admin_pay,
        admin_pay_balances,
        admin_pay_limits,
        admin_pay_queues,
        admin_pay_setup,
    )
    from modules.admin.handlers import admin_pay_accounts
    for module in (admin_pay, admin_pay_accounts, admin_pay_balances,
                   admin_pay_limits, admin_pay_queues, admin_pay_setup):
        assert getattr(module, "router", None) is not None, module.__name__


_ = datetime  # (طابع V16 القائم في أنماط الاختبار — إبقاء مقصود)
_ = timezone
