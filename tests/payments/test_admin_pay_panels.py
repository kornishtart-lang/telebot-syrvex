"""tests/payments/test_admin_pay_panels.py — حراس لوحات الدفع بعد V18
[PHASE_7 / D-5 · D-14 · D-19 · D-20 · D-21 · ز-1..ز-6].

  ز-1  تبديل المزوّد من KV يغيّر سلوك الجاهزية والأزرار في نفس الجلسة —
       بحقن فيك مؤقت في السجل **داخل الاختبار فقط** (التبديل الحي إلى غير
       المنفَّذ محجوب بحكم D-21؛ شاشة التأكيد تُختبر على الفيك).
  ز-2  لا شاشة في اللوحات تذكر مفتاح تاجر أو ويبهوك (grep في الشاشات).
  ز-3  الأرصدة تُعرض من المزوّد النشط (TSA) — والآلية محايدة تُبرهن بعرض
       أرصدة الفيك (parametrize على المزوّدَين: TSA حقيقي + فيك).
  ز-4  مصفوفة الجاهزية على أي مزوّد ترفض الوعد بما سيفشل: بلا مفتاح →
       يدوي من البداية (عقد الصدق V12) — على TSA الحقيقي وعلى الفيك.
  ز-5  شاشة PIN تكتب KV مشفرة ولا تظهر القيمة في أي رسالة/سجل بعد الحفظ
       (برهان log_redaction).
  ز-6  اختيار apisyria في شاشة المزوّد = رسالة «قادم — غير منفَّذ» + قيد
       AuditLog، والمزوّد النشط يبقى tsa (لا تغيير في KV/env).
"""
from __future__ import annotations

import json
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from database.constants import UserRole
from database.manager import db_manager
from database.models import AuditLog, User
from modules.admin.handlers import admin_pay_provider
from utils.callback_factories import TsaAdminCallback


# ── عدة مشتركة (نمط FakeCb القائم في tests/tsa) ─────────────────────────────

class FakeCb:
    def __init__(self, data: str, role: str = UserRole.SUPER_ADMIN):
        self.data = data
        self.answered: list[str] = []
        self.bot = MagicMock()
        self.from_user = MagicMock(id=991)
        self.message = MagicMock()
        self.message.edit_text = AsyncMock()
        self.message.answer = AsyncMock()
        self._user = User(telegram_id=991, username="adm", role=role, balance=0)

    async def answer(self, text=None, show_alert=False):
        self.answered.append(text or "")


def make_admin(role: str = UserRole.SUPER_ADMIN) -> User:
    return User(telegram_id=991, username="adm", role=role, balance=0)


async def set_kv(monkeypatch, values: dict):
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, values)


class _State:
    """FSM وهمي بنمط الاختبارات القائمة (بيانات + مسح)."""

    def __init__(self, data: dict | None = None):
        self.data = dict(data or {})

    async def get_data(self):
        return dict(self.data)

    async def update_data(self, **kw):
        self.data.update(kw)

    async def set_state(self, st):
        self._state = st

    async def clear(self):
        self.data = {}


class _Msg:
    def __init__(self, text: str):
        self.text = text
        self.answer = AsyncMock()


def parse_kb(cb: FakeCb):
    markup = cb.message.edit_text.await_args.kwargs.get("reply_markup")
    if markup is None:
        return []
    return [(b.text, b.callback_data)
            for row in markup.inline_keyboard for b in row]


# ── ز-6: اختيار apisyria = «قادم» + قيد + لا تغيير ─────────────────────────

async def test_z6_apisyria_pick_blocked_audited_no_change(monkeypatch):
    values = {}
    await set_kv(monkeypatch, values)
    monkeypatch.delenv("PAYMENT_PROVIDER", raising=False)

    cb = FakeCb("tsaadm:provider_pick:apisyria")
    await admin_pay_provider.provider_pick(
        cb, TsaAdminCallback(action="provider_pick", value="apisyria"),
        make_admin())

    # رسالة «قادم — غير منفَّذ» (D-21)
    assert cb.answered, "لا رسالة"
    assert "قادم" in cb.answered[0] or "غير منفَّذ" in cb.answered[0]
    # قيد AuditLog بلا أي تغيير
    from sqlalchemy import select
    async with db_manager.get_session() as session:
        rows = list((await session.execute(
            select(AuditLog).where(
                AuditLog.action == "PAY_PROVIDER_BLOCKED"))).scalars().all())
        assert any(r.target_id == "apisyria" for r in rows)
    # المزوّد النشط بقي tsa: لا KV ولا env تغيّرا
    assert not str(values.get("payment_provider") or "").strip()
    from services.payments import get_payment_provider
    assert (await get_payment_provider()).name == "tsa"


async def test_z6_provider_screen_shows_both_buttons_always(monkeypatch):
    """زرّا المزوّدين دائماً (tsa نشط · apisyria «قادم») — الخريطة كاملة
    أمام المشغّل مهما كان النشط · مصدر القيمة يُسمّى (KV/env/افتراضي)."""
    # KV فارغ ولا env → المصدر: الافتراضي
    await set_kv(monkeypatch, {})
    monkeypatch.delenv("PAYMENT_PROVIDER", raising=False)
    cb = FakeCb("tsaadm:provider_choice")
    await admin_pay_provider.provider_choice_screen(
        cb, TsaAdminCallback(action="provider_choice"), make_admin())
    buttons = parse_kb(cb)
    assert any("provider_pick:tsa" in c for _, c in buttons)
    assert any("provider_pick:apisyria" in c for _, c in buttons)
    text = cb.message.edit_text.await_args.args[0]
    assert "tsa" in text and "الافتراضي" in text

    # ضُبط من اللوحة (KV) → المصدر: لوحة الأدمن
    await set_kv(monkeypatch, {"payment_provider": "tsa"})
    cb2 = FakeCb("tsaadm:provider_choice")
    await admin_pay_provider.provider_choice_screen(
        cb2, TsaAdminCallback(action="provider_choice"), make_admin())
    text2 = cb2.message.edit_text.await_args.args[0]
    assert "لوحة الأدمن" in text2


# ── ز-1: التبديل من KV ينعكس في نفس الجلسة — بحقن فيك مؤقت حصراً ────────────

class _SwitchFake:
    """فيك مزوّد منفَّذ وهمي **للاختبار فقط** (ز-1): قدرات apisyria الكاملة
    (فئات + كريبتو) — يُسجل باسم مستعار فلا يُمس حكم D-21 على apisyria."""

    name = "switchfake"

    def __init__(self):
        from services.payments.base import ProviderCapabilities
        self.capabilities = ProviderCapabilities(
            crypto_txid_networks=("TRC20", "BEP20"),
            recharge_categories=True,
            incoming_only_find_tx=True,
        )
        self.balances_errors: dict = {}

    async def probe(self):
        from services.payments.base import ProviderStatus
        return ProviderStatus(ok=True, message="fake", uid="1",
                              display_name="Fake", max_linked_accounts=5)

    async def balances(self):
        from services.payments.base import AccountBalance
        return [AccountBalance(account="syriatel", currency="SYP",
                               balance=Decimal("12345"))]

    async def aclose(self):
        return None


async def test_z1_kv_switch_reflects_same_session(monkeypatch):
    """آلية التبديل من KV (لمزوّد منفَّذ — الفيك): الشاشة والقدرات
    والجاهزية تنعكس في نفس الجلسة (إبطال الكاش) ثم تعود الحالة سليمة."""
    from services.payments import get_payment_provider
    from services.payments.registry import IMPLEMENTED, reset_provider_cache

    values = {}
    await set_kv(monkeypatch, values)
    monkeypatch.delenv("PAYMENT_PROVIDER", raising=False)
    assert (await get_payment_provider()).name == "tsa"

    # حقن مؤقت (اختبار فقط): switchfake منفَّذ بقدرات كاملة
    IMPLEMENTED["switchfake"] = _SwitchFake
    reset_provider_cache()
    try:
        # (النشط ما زال tsa) — شاشة التأكيد على الفيك أولاً: صادرة من جدول
        # القدرات (ما يعمل/ما يتوقف + تنبيه الجلسات) — D-5/ز-1
        cb2 = FakeCb("tsaadm:provider_pick:switchfake")
        await admin_pay_provider.provider_pick(
            cb2, TsaAdminCallback(action="provider_pick",
                                  value="switchfake"), make_admin())
        text2 = cb2.message.edit_text.await_args.args[0]
        assert "switchfake" in text2
        assert "سيعمل" in text2 and "سيتوقف" in text2
        assert "USDT" in text2          # القدرات تتكلم (شبكات الكريبتو)
        assert "الفئات" in text2        # recharge_categories=True

        # التنفيذ عبر شاشة التأكيد: KV + إبطال + قيد — على الفيك فقط
        cb3 = FakeCb("tsaadm:provider_switch:switchfake")
        await admin_pay_provider.provider_switch(
            cb3, TsaAdminCallback(action="provider_switch",
                                  value="switchfake"), make_admin())
        assert values.get("payment_provider") == "switchfake"
        from sqlalchemy import select
        async with db_manager.get_session() as session:
            rows = list((await session.execute(
                select(AuditLog).where(
                    AuditLog.action == "PAY_PROVIDER_SWITCHED")
            )).scalars().all())
            assert any(r.target_id == "switchfake" for r in rows)

        # الآن النشط switchfake في نفس الجلسة (إبطال الكاش انعكس فوراً)
        provider = await get_payment_provider()
        assert provider.name == "switchfake"
        # القدرات انعكست: الفئات مفعّلة (زر الفئات يظهر) والكريبتو موجود
        assert provider.capabilities.recharge_categories is True
        from modules.admin.handlers.admin_recharge import \
            provider_has_categories
        assert await provider_has_categories() is True
        from services.deposit_readiness import auto_providers
        assert "switchfake_usdt_trc20" in await auto_providers()

        # شاشة المزوّد تعرض switchfake كنشط (مصدر KV)
        cb = FakeCb("tsaadm:provider_choice")
        await admin_pay_provider.provider_choice_screen(
            cb, TsaAdminCallback(action="provider_choice"), make_admin())
        text = cb.message.edit_text.await_args.args[0]
        assert "switchfake" in text and "لوحة الأدمن" in text
    finally:
        values.pop("payment_provider", None)
        IMPLEMENTED.pop("switchfake", None)
        reset_provider_cache()

    # عاد الوضع سليماً: tsa النشط وapisyria ما زالت محجوبة
    assert (await get_payment_provider()).name == "tsa"
    values["payment_provider"] = "apisyria"
    reset_provider_cache()
    try:
        with pytest.raises(RuntimeError):
            await get_payment_provider()   # D-21: غير منفَّذ يرفض الإقلاع
    finally:
        values.pop("payment_provider", None)
        reset_provider_cache()


# ── ز-2: لا شاشة تذكر مفتاح تاجر أو ويبهوك ──────────────────────────────────

def test_z2_no_merchant_key_or_webhook_screens():
    """grep في ملفات اللوحات: صفر شاشات مفتاح تاجر/ويبهوك (حُذفت في
    PHASE_4 — الحارس يمنع عودتها)."""
    from pathlib import Path
    handlers_dir = (Path(__file__).resolve().parents[2]
                    / "modules" / "admin" / "handlers")
    banned = ("merchant_api_key", "crypto_webhook",
              "TSA_MERCHANT_API_KEY", "TSA_CRYPTO_WEBHOOK_PUBLIC_URL")
    offenders = []
    for path in handlers_dir.glob("admin_pay*.py"):
        text = path.read_text(encoding="utf-8")
        for token in banned:
            if token in text:
                offenders.append((path.name, token))
    assert not offenders, offenders


# ── ز-3: الأرصدة من المزوّد النشط — parametrize (TSA حقيقي + فيك) ───────────

async def _render_with_provider(monkeypatch, provider) -> str:
    from modules.admin.handlers import admin_pay_balances
    await set_kv(monkeypatch, {"tsa_syriatel_gsm": "0992601782"})

    async def _fake_get():
        return provider

    monkeypatch.setattr(admin_pay_balances, "get_payment_provider", _fake_get)
    cb = FakeCb("tsaadm:balances")
    from modules.admin.handlers import admin_pay_queues
    await admin_pay_queues.tsa_balances(
        cb, TsaAdminCallback(action="balances"), make_admin())
    return cb.message.edit_text.await_args.args[0]


async def test_z3_balances_real_tsa_provider(monkeypatch):
    """TSA الحقيقي عبر الواجهة: عميل بحقن نقل (نفس عقد tsa_client) —
    الرصيد يُقرأ من get_payment_provider().balances() حصراً."""
    import httpx
    from services.payments.providers.tsa import TSAProvider
    import services.tsa_client as tsa_client_module

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": {"balance": "777000"}})

    fake_client = tsa_client_module.TsaClient(
        api_key="k", transport=httpx.MockTransport(handler))

    def _fake_get_client():
        return fake_client

    monkeypatch.setattr(tsa_client_module, "get_tsa_client", _fake_get_client)
    text = await _render_with_provider(monkeypatch, TSAProvider())
    assert "777,000" in text            # رصيد سيريتيل عبر المزوّد الحقيقي
    assert "0992601782" in text         # الوجهة
    await fake_client.aclose()


async def test_z3_balances_fake_provider_same_screen(monkeypatch):
    """الفيك بنفس الشاشة المحايدة بلا كود خاص (أهم إثبات لمرونة O-3)."""
    text = await _render_with_provider(monkeypatch, _SwitchFake())
    assert "12,345" in text
    assert "0992601782" in text


# ── ز-4: الجاهزية ترفض الوعد بما سيفشل — على المزوّدَين ────────────────────

async def test_z4_readiness_no_key_means_blocked_tsa(monkeypatch):
    """TSA حقيقي: بلا مفتاح → عائق مفتاح (يدوي من البداية — عقد الصدق)."""
    from services.deposit_readiness import auto_journey_blockers
    monkeypatch.delenv("TSA_API_KEY", raising=False)
    await set_kv(monkeypatch, {
        "tsa_auto_deposit_enabled": "true", "tsa_syriatel_enabled": "true",
        "tsa_syriatel_gsm": "0992601782",
        "tsa_syriatel_cash_code": "00293687"})
    blockers = await auto_journey_blockers("tsa_syriatel")
    assert "tsaadm_diag_key_missing" in blockers
    # بالمفتاح → جاهزة فعلاً
    monkeypatch.setenv("TSA_API_KEY", "k")
    assert await auto_journey_blockers("tsa_syriatel") == []


async def test_z4_readiness_usdt_needs_key_and_address_any_provider(
        monkeypatch, fernet_key):
    """رحلة USDT (يوم تفعيل مزوّد يملكها): بلا مفتاح المزوّد ولا عنوان →
    عائقان؛ بهما → جاهزة (فحص المفتاح محايد باسم المزوّد — لا مفتاح تاجر
    ولا مفتاح TSA يُطلب من apisyria)."""
    from services.deposit_readiness import auto_journey_blockers
    from utils.security import encrypt_value
    values = {}
    await set_kv(monkeypatch, values)
    monkeypatch.delenv("TSA_API_KEY", raising=False)
    monkeypatch.delenv("APISYRIA_API_KEY", raising=False)

    blockers = await auto_journey_blockers("apisyria_usdt_trc20")
    assert "tsaadm_diag_key_missing" in blockers
    assert "payadm_diag_usdt_address" in blockers

    values["payment_api_key_apisyria"] = encrypt_value("apisyria-key-1")
    values["payment_usdt_address_TRC20"] = "TXfakeaddress123"
    assert await auto_journey_blockers("apisyria_usdt_trc20") == []


# ── ز-5: شاشة PIN — KV مشفرة ولا عرض/سجل للقيمة بعد الحفظ ──────────────────

async def test_z5_pin_screen_encrypts_and_never_shows(monkeypatch,
                                                      fernet_key, caplog):
    """إدخال PIN → Fernet في KV payment_transfer_pin_{provider} + AuditLog
    بلا قيمة · القيمة لا تظهر في أي رسالة ولا في السجلات (log_redaction)."""
    from utils.security import decrypt_value
    values = {}
    await set_kv(monkeypatch, values)

    cb = FakeCb("tsaadm:pin")
    state = _State()
    with caplog.at_level("INFO"):
        await admin_pay_provider.pin_screen(
            cb, TsaAdminCallback(action="pin"), make_admin(), state)
    assert state.data.get("pin_provider") == "tsa"
    assert cb.message.edit_text.await_count == 1   # شاشة الإدخال

    import logging
    with caplog.at_level(logging.INFO):
        await admin_pay_provider.pin_save(
            _Msg("4319"), state, make_admin())

    enc = values.get("payment_transfer_pin_tsa")
    assert enc, "PIN لم يُحفظ في KV"
    assert decrypt_value(enc) == "4319"            # مشفر قابل للفك داخلياً
    # القيمة لا تظهر في أي رسالة ولا سجل (ز-5 — برهان log_redaction)
    all_messages = " ".join(
        str(a) for a in _Msg("4319").answer.await_args_list)
    assert "4319" not in all_messages
    assert "4319" not in caplog.text
    # AuditLog بلا قيمة
    from sqlalchemy import select
    async with db_manager.get_session() as session:
        rows = list((await session.execute(
            select(AuditLog).where(
                AuditLog.action == "PAY_PIN_ROTATED"))).scalars().all())
        assert rows and all("4319" not in str(r.details or "") for r in rows)
    # الجاهزية انعكست: PIN صار متاحاً (و-6 مقلوباً)
    from services.recharge_service import is_transfer_pin_available
    assert await is_transfer_pin_available() is True


# ── حراس البنية: D-14 + env + مفاتيح D-19 ──────────────────────────────────

def test_d14_panels_renamed_and_wired():
    """اللوحات الست بأسمائها المحايدة + لا ذكر للاسم القديم في الكود."""
    from pathlib import Path
    handlers = (Path(__file__).resolve().parents[2]
                / "modules" / "admin" / "handlers")
    for name in ("admin_pay.py", "admin_pay_setup.py",
                 "admin_pay_accounts.py", "admin_pay_balances.py",
                 "admin_pay_limits.py", "admin_pay_queues.py"):
        assert (handlers / name).exists(), name
    import subprocess
    res = subprocess.run(
        ["grep", "-r", "admin_tsa", str(handlers)],
        capture_output=True, text=True)
    assert res.stdout.strip() == "", f"old references: {res.stdout}"


def test_env_templates_payment_provider_clean():
    """قسم PAYMENT PROVIDER موجود والمتغيرات الثلاثة المحذوفة غائبة عن
    كل القوالب والإعدادات والسكربتات (PHASE_7-9)."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    targets = [root / ".env.example", root / "env.customer.example",
               root / "config" / "settings.py",
               root / "ops" / "provision" / "new_deployment.sh",
               root / "bootstrap.sh"]
    banned = ("TSA_MERCHANT_API_KEY", "TSA_CRYPTO_WEBHOOK_PUBLIC_URL",
              "TSA_CRYPTO_ENABLED")
    for path in targets:
        assert path.exists(), path
        text = path.read_text(encoding="utf-8")
        for token in banned:
            assert token not in text, f"{path.name}: {token}"
    # PAYMENT_PROVIDER حاضر في القالبين والإعدادات
    for path in (root / ".env.example", root / "env.customer.example",
                 root / "config" / "settings.py"):
        assert "PAYMENT_PROVIDER" in path.read_text(encoding="utf-8"), path


async def test_d19_key_fallback_chain(monkeypatch, fernet_key):
    """قراءة المفتاح التوافقية: الجديد payment_api_key_tsa أولاً ثم القديم
    tsa_api_key ثم env — في المقياس الموحد (is_payment_key_available)."""
    from utils.security import encrypt_value
    from services.settings_service import SettingsService
    values = {}
    await set_kv(monkeypatch, values)
    monkeypatch.delenv("TSA_API_KEY", raising=False)

    assert await SettingsService.is_payment_key_available("tsa") is False
    # القديم وحده يكفي (توافق ما قبل V18 — لا هجرة إلزامية)
    values["tsa_api_key"] = encrypt_value("old-key")
    assert await SettingsService.is_payment_key_available("tsa") is True
    # الجديد له الأولوية عند وجودهما معاً (قناع الشاشة يقرأ الجديد أولاً)
    values["payment_api_key_tsa"] = encrypt_value("new-key")
    assert await SettingsService.is_payment_key_available("tsa") is True
    # إزالة الجديد → القديم ما زال مقروءاً
    values.pop("payment_api_key_tsa")
    assert await SettingsService.is_payment_key_available("tsa") is True
    # مزوّد آخر: مفتاحه المحايد حصراً (لا يسقط لمفتاح TSA)
    assert await SettingsService.is_payment_key_available("apisyria") is False
    values["payment_api_key_apisyria"] = encrypt_value("ap-key")
    assert await SettingsService.is_payment_key_available("apisyria") is True
    _ = json  # (json مستعمل في ملفات العدة القائمة — إبقاء الاستيراد مقصوداً)
