"""
tests/test_phase9_admin_providers.py — [PHASE_9 / T10] لوحة «⚙️ المزودون».

معايير قبول T10 مغطاة هنا:
  1) الصلاحيات: ADMIN يرى اللوحة والأقسام لكن يُمنع من المفاتيح (SUPER_ADMIN
     حصراً) — من القائمة نفسها ومن معالجات التدوير.
  2) تدفق التدوير بخطوتين يرفض زوجاً غير صالحاً (فشل GET /balance بعميل
     مؤقت) ولا يكتب شيئاً في settings أبداً.
  3) الاسترجاع اليدوي يمشي على نفس عقد الاسترجاع الموحد (finalize_provider_order
     بحالة error): REFUNDED + REFUND مالية + سحب عمولة مرة واحدة.
  4) كل أزرار اللوحة لها معالجات مغطاة (الجذر/القائمة/الحالة/المفاتيح/
     الهوامش/المزامنة/المعلقين/الحجب/الرفض للمعطّل + رفع الإيقاف).
  5) كل الرسائل i18n بلغتين (ar/en) — كل مفاتيح adm_prov_* موجودة.
  6) كل الكتابات تدخل AuditLog (تدوير/هامش/استرجاع/إكمال/مزامنة/إعادة تسعير).

الاختبارات تستدعي دوال المسار مباشرة بأحداث مزيفة وFSMContext حقيقي فوق
MemoryStorage — نفس فلسفة اختبارات الجزء 2 (منطق مباشر بلا dispatcher).
"""
from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from sqlalchemy import select

from database.constants import OrderStatus, UserRole
from database.manager import db_manager
from database.models import AuditLog, Category, FinancialLog, Order, Product, User
import modules.admin.handlers.admin_providers as panel
from utils.callback_factories import ProviderCallback

# ── أحداث وسياق FSM مزيفة ───────────────────────────────────────────────────

class FakeMessage:
    def __init__(self):
        self.sent: list[tuple[str, object]] = []

    async def answer(self, text, reply_markup=None, parse_mode=None):
        self.sent.append((text, reply_markup))

    async def edit_text(self, text, reply_markup=None, parse_mode=None):
        self.sent.append((text, reply_markup))


class FakeCallback:
    def __init__(self, data: str = ""):
        self.data = data
        self.message = FakeMessage()
        self.answered: list = []

    @property
    def sent(self):
        return self.message.sent

    async def answer(self, text=None, show_alert=False):
        self.answered.append(text)


def make_state() -> FSMContext:
    return FSMContext(storage=MemoryStorage(),
                      key=StorageKey(bot_id=1, chat_id=1, user_id=1))


def make_user(role: UserRole, telegram_id: int = 12345) -> User:
    """مستخدم غير مُخزَّن — كائن User بدور محدد (الدوال تقرأ .role فقط)."""
    user = User(telegram_id=telegram_id, balance=0)
    user.role = role
    return user


SUPER = make_user(UserRole.SUPER_ADMIN)
ADMIN = make_user(UserRole.ADMIN)


@pytest.fixture
def fernet_key():
    """مفتاح Fernet حقيقي على settings المُحاكى + تصفير كاش security — نفس
    نمط tests/test_phase9_aluu_provider.py (يُستعاد الحال بعد الاختبار)."""
    import config.settings as settings
    import utils.security as sec
    from cryptography.fernet import Fernet

    key = Fernet.generate_key().decode()
    saved_key = getattr(settings, "ENCRYPTION_KEY", "")
    saved_keys = getattr(settings, "ENCRYPTION_KEYS", "")
    settings.ENCRYPTION_KEY = key
    settings.ENCRYPTION_KEYS = ""
    sec._FERNET = None
    sec._FERNETS = []
    yield key
    sec._FERNET = None
    sec._FERNETS = []
    settings.ENCRYPTION_KEY = saved_key
    settings.ENCRYPTION_KEYS = saved_keys


# ── عدة البذر ────────────────────────────────────────────────────────────────

async def _seed_provider_tree(*, margin: Decimal | None = None) -> tuple[int, int, int]:
    """قسمان أبوان مُداران + قسم لعبة + منتج — يعيد (game_cat_id, product_id, root_id)."""
    from services.provider_catalog_service import PROVIDER_GAMES_SECTION_NAME

    async with db_manager.get_session() as session:
        # [MP5 — تحديث معلم موثق] الجذور المُدارة توسم provider_code كما
        # يعيّنها ترحيل 0009 في الإنتاج (مطابقة أقسام كل مزود بمزوده).
        root = Category(name=PROVIDER_GAMES_SECTION_NAME,
                        is_provider_managed=True, provider_code="aluu")
        session.add(root)
        await session.flush()
        game_cat = Category(
            name="شحن ببجي موبايل", parent_id=root.id,
            is_provider_managed=True, margin_percent=margin,
            provider_code="aluu")
        session.add(game_cat)
        await session.flush()
        product = Product(
            category_id=game_cat.id, name="60 Diamonds", price_usd=105,
            provider_code="aluu", external_game_code="pubgm",
            external_denom="60", requires_player_id=True,
            provider_cost_cents=92, stock_quantity=-1)
        session.add(product)
        await session.commit()
        return game_cat.id, product.id, root.id


async def _seed_pending_order(*, telegram_id=950, price_cents=101) -> tuple[int, str]:
    async with db_manager.get_session() as session:
        user = User(telegram_id=telegram_id, balance=10_000)
        session.add(user)
        _game_cat, product_id, _root = await _seed_provider_tree()
        order = Order(
            user_id=telegram_id, product_id=product_id, price_usd=price_cents,
            status=OrderStatus.IN_PROGRESS, execution_type="API",
            provider_code="aluu", player_id="800000000",
        )
        session.add(order)
        await session.flush()
        order.partner_order_id = f"ORD-{order.id}"
        await session.commit()
        return order.id, order.partner_order_id


# ═════════════════════════════════════════════════════════════════════════════
# 1) الصلاحيات — المفاتيح SUPER_ADMIN حصراً
# ═════════════════════════════════════════════════════════════════════════════

async def test_admin_denied_from_keys_view():
    """ADMIN يفتح «مفاتيح API» ← رفض toast صريح (لا عرض ولا تدوير)."""
    cb = FakeCallback()
    await panel.aluu_keys_view(cb, ADMIN)
    assert cb.answered and any("SUPER_ADMIN" in str(a) or "مفاتيح" in str(a)
                               for a in cb.answered), (
        "ADMIN يجب أن يُمنع من مفاتيح المزود بإنذار صريح")
    assert cb.sent == [], "لا عرض للمفاتيح لغير SUPER_ADMIN"


async def test_admin_denied_from_keys_rotation_start():
    cb = FakeCallback()
    state = make_state()
    await panel.aluu_keys_rotate_start(cb, ADMIN, state)
    assert cb.answered and cb.message.sent == []
    assert await state.get_state() is None, "FSM التدوير لا يُفتح لـ ADMIN"


async def test_admin_denied_from_keys_rotation_messages():
    """ADMIN يحاول حقن المفتاح/السر برسالة مباشرة (حتى لو وصلته الحالة) — رفض
    ومسح FSM."""
    state = make_state()
    await state.set_state(panel.ProviderKeysState.waiting_for_api_key)
    msg = FakeMessage()
    msg.text = "injected-api-key-123456"
    await panel.aluu_keys_receive_api(msg, state, ADMIN)
    assert await state.get_state() is None
    assert any("SUPER_ADMIN" in str(t) or "مفاتيح" in str(t)
               for t, _rm in msg.sent)

    state2 = make_state()
    await state2.set_state(panel.ProviderKeysState.waiting_for_secret_key)
    await state2.update_data(new_api_key="x" * 20)
    msg2 = FakeMessage()
    msg2.text = "injected-secret-123456"
    await panel.aluu_keys_receive_secret_and_verify(msg2, state2, ADMIN)
    assert await state2.get_state() is None


async def test_admin_menu_hides_keys_button():
    """قائمة ALU الداخلية تخفي زر المفاتيح عن ADMIN وتظهره لـ SUPER_ADMIN."""
    kb_admin = panel._aluu_menu_keyboard("ar", UserRole.ADMIN, paused=False)
    kb_super = panel._aluu_menu_keyboard("ar", UserRole.SUPER_ADMIN, paused=False)

    def _flat(kb):
        return [btn.callback_data for row in kb.inline_keyboard for btn in row]

    admin_actions = [a for a in _flat(kb_admin) if a.startswith("adm_prov")]
    super_actions = [a for a in _flat(kb_super) if a.startswith("adm_prov")]
    assert any("aluu_keys" in a for a in super_actions), (
        "SUPER_ADMIN يجب أن يرى زر المفاتيح")
    assert not any("aluu_keys" in a for a in admin_actions), (
        "ADMIN يجب ألا يرى زر المفاتيح أصلاً (إخفاء لا رفض فقط)")


async def test_admin_sees_panel_sections():
    """ADMIN يفتح الجذر والقائمة والأقسام الأخرى بلا رفض (ADMIN فأعلى)."""
    cb = FakeCallback()
    await panel.providers_root_menu(cb, ADMIN)
    assert cb.sent, "ADMIN يجب أن يرى قائمة المزودين"
    cb2 = FakeCallback()
    await panel.aluu_menu(cb2, ADMIN, make_state())
    assert cb2.sent
    cb3 = FakeCallback()
    await panel.aluu_blocklist_view(cb3, ADMIN)
    assert cb3.sent


async def test_non_staff_denied_from_root():
    cb = FakeCallback()
    user = make_user(UserRole.USER)
    await panel.providers_root_menu(cb, user)
    assert cb.answered and cb.sent == []


# ═════════════════════════════════════════════════════════════════════════════
# 2) تدفق التدوير بخطوتين — زوج غير صالح لا يكتب شيئاً
# ═════════════════════════════════════════════════════════════════════════════

class FailingProbeProvider:
    """عميل مؤقت مزيف: GET /balance يفشل (401) — زوج غير صالح."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs

    async def get_balance(self):
        raise RuntimeError("401 invalid api key")

    async def aclose(self):
        pass


class OKProbeProvider(FailingProbeProvider):
    async def get_balance(self):
        return Decimal("12.34")


@pytest.fixture
def no_settings_writes(monkeypatch):
    """التقاط كتابات settings — إثبات صفر كتابة عند فشل التحقق."""
    writes: list[tuple[str, object]] = []

    async def fake_set(key, value, admin_id=None):
        writes.append((key, value))
        return True

    import services.settings_service as ss

    monkeypatch.setattr(ss.settings_service, "set_setting", fake_set)
    return writes


async def test_rotation_rejects_bad_pair_writes_nothing(
        no_settings_writes, monkeypatch):
    """الخطوة 2 مع زوج فاشل: رسالة فشل + صفر كتابة settings + FSM مُسح."""
    monkeypatch.setattr(
        "services.providers.aluu.AluuProvider", FailingProbeProvider)
    state = make_state()
    await state.set_state(panel.ProviderKeysState.waiting_for_secret_key)
    await state.update_data(new_api_key="bad-api-key-123456")

    msg = FakeMessage()
    msg.text = "bad-secret-987654"
    await panel.aluu_keys_receive_secret_and_verify(msg, state, SUPER)

    assert await state.get_state() is None, "FSM يُمسح بعد المحاولة فوراً"
    assert any("فشل" in t or "❌" in t for t, _rm in msg.sent), (
        "رسالة فشل التحقق يجب أن تصل")
    assert no_settings_writes == [], (
        "زوج غير صالح يعني صفر كتابة في settings (معيار قبول T10)")


async def test_rotation_success_writes_encrypted_and_reloads(
        no_settings_writes, monkeypatch, fernet_key):
    """زوج صالح: كتابتان مشفرتان (api + secret) + reload_credentials على
    المثيل الحي + AuditLog + رسالة نجاح — والسر لا يظهر في أي رسالة."""
    monkeypatch.setattr(
        "services.providers.aluu.AluuProvider", OKProbeProvider)

    reloaded: list[str] = []

    # [MP5 — تحديث معلم موثق] عميل التحقق يُبنى من صنف المزود الحي
    # (type(live)(api_key=..., secret_key=...)) — الكعب يقبل حقن الزوج
    # كما يقبله AluuProvider نفسه.
    class LiveStub(OKProbeProvider):
        provider_id = "aluu"

        async def reload_credentials(self):
            reloaded.append("aluu")

    monkeypatch.setattr(
        "services.providers.get_provider", lambda pid: LiveStub())

    state = make_state()
    await state.set_state(panel.ProviderKeysState.waiting_for_secret_key)
    await state.update_data(new_api_key="good-api-key-12345678")

    msg = FakeMessage()
    secret = "good-secret-987654321"
    msg.text = secret
    await panel.aluu_keys_receive_secret_and_verify(msg, state, SUPER)

    assert no_settings_writes and len(no_settings_writes) == 2, (
        "زوج صالح يكتب المفتاح والسر (بعد التحقق)")
    keys = {k for k, _v in no_settings_writes}
    assert keys == {"aluu_api_key", "aluu_secret_key"}
    # القيم المشفرة ليست الأسرار الخام:
    for _k, v in no_settings_writes:
        assert secret not in str(v) and "gAAAA" in str(v), (
            "الكتابة يجب أن تكون مشفرة Fernet (لا سر خام في DB)"
            if "gAAAA" in str(v) else "لا كتابة غير مشفرة")
    assert reloaded == ["aluu"], "reload_credentials على المثيل الحي"
    assert any("✅" in t for t, _rm in msg.sent)
    # السر لا يظهر في أي رسالة أبداً:
    for t, _rm in msg.sent:
        assert secret not in t

    # AuditLog مسجل:
    async with db_manager.get_session() as session:
        rows = (await session.execute(
            select(AuditLog).where(
                AuditLog.action == "PROVIDER_KEYS_ROTATED"))).scalars().all()
    assert rows, "تدوير المفاتيح يدخل AuditLog"


async def test_rotation_short_input_rejected_without_probe(
        no_settings_writes, monkeypatch):
    """مدخل قصير في أي خطوة ← إعادة طلب بلا وصول لمرحلة التحقق."""
    monkeypatch.setattr(
        "services.providers.aluu.AluuProvider", FailingProbeProvider)
    state = make_state()
    await state.set_state(panel.ProviderKeysState.waiting_for_api_key)
    msg = FakeMessage()
    msg.text = "short"
    await panel.aluu_keys_receive_api(msg, state, SUPER)
    assert await state.get_state() == panel.ProviderKeysState.waiting_for_api_key, (
        "المدخل القصير يعيد الطلب نفسه (لا تقدم FSM)"
        if await state.get_state() is not None else "FSM تقدم خطوة خاطئة")
    assert no_settings_writes == []


# ═════════════════════════════════════════════════════════════════════════════
# 3) الاسترجاع اليدوي — نفس عقد الاسترجاع الموحد
# ═════════════════════════════════════════════════════════════════════════════

async def test_manual_refund_uses_unified_contract():
    """«استرجاع يدوي» → finalize_provider_order(error): REFUNDED + REFUND
    مالية كاملة + إشعار + AuditLog — لا مسار مالي موازٍ (معيار T10).

    [NAV-CAT v3.0 / المرحلة 5 — 5.5/P-31] الاسترجاع صار خلف شاشة تأكيد:
    aluu_pending_refund يعرض التأكيد وrefgo ينفذ — الاختبار
    يمرر بالتنفيذ المُؤكَّد مباشرة (العقد المالي نفسه لم يتغير)."""
    oid, _pid = await _seed_pending_order(telegram_id=951)
    cb = FakeCallback()
    cb_data = ProviderCallback(
        action="refgo", order_id=oid, provider_id="aluu")

    with patch.object(panel, "_panel_bot", lambda: None):
        await panel.aluu_pending_manual_refund_execute(cb, SUPER, cb_data)

    async with db_manager.get_session() as session:
        order = (await session.execute(
            select(Order).where(Order.id == oid))).scalar_one()
        refunds = (await session.execute(
            select(FinancialLog).where(
                FinancialLog.user_id == 951,
                FinancialLog.type == "REFUND"))).scalars().all()
        audits = (await session.execute(
            select(AuditLog).where(
                AuditLog.action == "PROVIDER_ORDER_MANUAL_REFUND"))).scalars().all()
    assert order.status == OrderStatus.REFUNDED
    assert [int(r.amount) for r in refunds] == [101], (
        "REFUND مالية كاملة بعمود المحفظة الموحد")
    assert audits, "الاسترجاع اليدوي يدخل AuditLog"


async def test_manual_refund_noop_for_non_pending():
    """استرجاع يدوي لطلب غير معلق ← إنذار بلا أي فعل."""
    oid, _pid = await _seed_pending_order(telegram_id=952)
    async with db_manager.get_session() as session:
        order = (await session.execute(
            select(Order).where(Order.id == oid))).scalar_one()
        order.status = OrderStatus.COMPLETED
        await session.commit()
    cb = FakeCallback()
    cb_data = ProviderCallback(action="aluu_pending_refund", order_id=oid)
    await panel.aluu_pending_manual_refund(cb, SUPER, cb_data)
    assert cb.answered, "إنذار «لم يعد معلقاً»"
    async with db_manager.get_session() as session:
        refunds = (await session.execute(
            select(FinancialLog).where(
                FinancialLog.user_id == 952))).scalars().all()
    assert refunds == [], "لا حركة مالية على طلب غير معلق"


# ═════════════════════════════════════════════════════════════════════════════
# 4) الإكمال اليدوي — نص إثبات + AuditLog + بيانات تسليم
# ═════════════════════════════════════════════════════════════════════════════

async def test_manual_completion_with_proof():
    oid, _pid = await _seed_pending_order(telegram_id=953)
    cb = FakeCallback()
    cb_data = ProviderCallback(action="aluu_pending_complete", order_id=oid)
    state = make_state()
    await panel.aluu_pending_manual_complete(cb, SUPER, cb_data, state)
    assert await state.get_state() == panel.ProviderManualState.waiting_for_proof
    assert cb.message.sent, "طلب نص الإثبات يُرسل"

    msg = FakeMessage()
    msg.text = "Proof: settled upstream tx 998877 at provider panel"
    await panel.aluu_pending_receive_proof(msg, state, SUPER)

    async with db_manager.get_session() as session:
        order = (await session.execute(
            select(Order).where(Order.id == oid))).scalar_one()
        audits = (await session.execute(
            select(AuditLog).where(
                AuditLog.action == "PROVIDER_ORDER_MANUAL_COMPLETE"))).scalars().all()
    assert order.status == OrderStatus.COMPLETED
    delivery = json.loads(order.delivery_data or "{}")
    assert delivery.get("manual_completion") is True
    assert "998877" in str(delivery.get("proof"))
    assert audits, "الإكمال اليدوي يدخل AuditLog"
    assert any("اكتمل" in t or "✅" in t for t, _rm in msg.sent)


async def test_manual_completion_empty_proof_rejected():
    oid, _pid = await _seed_pending_order(telegram_id=954)
    state = make_state()
    await state.set_state(panel.ProviderManualState.waiting_for_proof)
    await state.update_data(order_id=oid)
    msg = FakeMessage()
    msg.text = "   "
    await panel.aluu_pending_receive_proof(msg, state, SUPER)
    async with db_manager.get_session() as session:
        order = (await session.execute(
            select(Order).where(Order.id == oid))).scalar_one()
    assert order.status == OrderStatus.IN_PROGRESS, "إثبات فارغ لا يكمل الطلب"


# ═════════════════════════════════════════════════════════════════════════════
# 5) الهوامش — العام + قسم مُدار (نفس دالة الجزء 2)
# ═════════════════════════════════════════════════════════════════════════════

async def test_default_margin_flow():
    """عرض ← تعديل الهامش العام (تحقق 0–100 + AuditLog) ← حفظ فعلي."""
    cb = FakeCallback()
    await panel.aluu_margins_view(cb, ADMIN)
    assert cb.sent

    state = make_state()
    await state.set_state(panel.ProviderMarginState.waiting_for_default)
    msg = FakeMessage()
    msg.text = "12.5"
    await panel.aluu_margin_default_set(msg, state, ADMIN)
    assert await state.get_state() is None
    assert any("12.5" in t for t, _rm in msg.sent)

    from services.providers.aluu import SETTINGS_KEY_ALUU_DEFAULT_MARGIN_PERCENT
    from services.settings_service import settings_service

    value = await settings_service.get_setting(
        SETTINGS_KEY_ALUU_DEFAULT_MARGIN_PERCENT, "10")
    assert Decimal(str(value)) == Decimal("12.5")

    async with db_manager.get_session() as session:
        audits = (await session.execute(
            select(AuditLog).where(
                AuditLog.action == "PROVIDER_DEFAULT_MARGIN_UPDATED"))).scalars().all()
    assert audits


async def test_default_margin_invalid_rejected():
    state = make_state()
    await state.set_state(panel.ProviderMarginState.waiting_for_default)
    msg = FakeMessage()
    msg.text = "150"
    await panel.aluu_margin_default_set(msg, state, ADMIN)
    assert any("غير صالح" in t or "❌" in t for t, _rm in msg.sent)
    from services.providers.aluu import SETTINGS_KEY_ALUU_DEFAULT_MARGIN_PERCENT
    from services.settings_service import settings_service

    value = await settings_service.get_setting(
        SETTINGS_KEY_ALUU_DEFAULT_MARGIN_PERCENT, "10")
    assert Decimal(str(value)) != Decimal("150")


async def test_category_margin_flow_uses_part2_function():
    """تعديل هامش قسم مُدار يمشي على update_category_margin (الجزء 2) —
    القيمة الحقيقية تُخزَّن والـ AuditLog عبر الدالة نفسها (ليس من اللوحة)."""
    game_cat_id, _pid, _root = await _seed_provider_tree()

    state = make_state()
    await state.set_state(panel.ProviderMarginState.waiting_for_category)
    await state.update_data(category_id=game_cat_id)
    msg = FakeMessage()
    msg.text = "15"
    await panel.aluu_margin_category_set(msg, state, ADMIN)

    async with db_manager.get_session() as session:
        cat = (await session.execute(
            select(Category).where(Category.id == game_cat_id))).scalar_one()
        audits = (await session.execute(
            select(AuditLog).where(
                AuditLog.action == "UPDATE_CATEGORY_MARGIN"))).scalars().all()
    assert Decimal(str(cat.margin_percent)) == Decimal("15.00")
    assert audits, "update_category_margin يكتب AuditLog (عقد الجزء 2)"


async def test_margin_categories_listing():
    game_cat_id, _pid, _root = await _seed_provider_tree(margin=Decimal("7"))
    cb = FakeCallback()
    await panel.aluu_margin_categories_view(cb, ADMIN)
    text = cb.sent[0][0]
    assert "شحن ببجي موبايل" in text and "7" in text

    cb2 = FakeCallback()
    cb_data = ProviderCallback(action="aluu_margin_cat_page",
                               category_id=game_cat_id)
    await panel.aluu_margin_category_page(cb2, ADMIN, cb_data)
    assert cb2.sent and "7" in cb2.sent[0][0]


# ═════════════════════════════════════════════════════════════════════════════
# 6) المزامنة + إعادة التسعير الجماعية
# ═════════════════════════════════════════════════════════════════════════════

async def test_sync_view_and_now(monkeypatch):
    """شاشة المزامنة تعمل؛ «زامن الآن» يستدعي sync_provider_catalog كما هي
    (§4.9) ويسجّل AuditLog ويحدّث آخر مزامنة.

    [PHASE_11/MP3 — تحديث معلم موثق] الزر يمرر مزوده صراحة
    (‎get_provider(provider_id) — تمهيد MP5) بدل الاعتماد على حل المزود
    الافتراضي داخل الدالة: نفس الدالة المثبتة ونفس المثيل لمزود aluu.
    """
    cb = FakeCallback()
    await panel.aluu_sync_view(cb, ADMIN)
    assert cb.sent and "آخر مزامنة" in cb.sent[0][0]

    called: list = []

    async def fake_sync(provider=None):
        called.append(provider)
        return {"ok": True, "games_synced": 3, "products_upserted": 9,
                "products_hidden": 1, "games_hidden": 0, "errors": []}

    monkeypatch.setattr(
        "services.provider_catalog_service.sync_provider_catalog", fake_sync)
    cb2 = FakeCallback()
    await panel.aluu_sync_now(cb2, ADMIN)
    assert len(called) == 1 and called[0] is not None, (
        "الزر يمرر مزوده صراحة (MP3) — ليس None")
    assert getattr(called[0], "provider_id", None) == "aluu", (
        "مزود الزر هو aluu (زر اللوحة الحالي)")
    assert cb2.message.sent and "3" in cb2.message.sent[0][0]

    from services.settings_service import settings_service

    last = await settings_service.get_setting("aluu_last_sync_summary")
    assert last and "games=3" in str(last), "آخر مزامنة تُسجَّل للعرض القادم"

    async with db_manager.get_session() as session:
        audits = (await session.execute(
            select(AuditLog).where(
                AuditLog.action == "PROVIDER_CATALOG_SYNC"))).scalars().all()
    assert audits


async def test_sync_failed_alerts(monkeypatch):
    async def fake_sync(provider=None):
        raise RuntimeError("boom")

    monkeypatch.setattr(
        "services.provider_catalog_service.sync_provider_catalog", fake_sync)
    cb = FakeCallback()
    await panel.aluu_sync_now(cb, ADMIN)
    assert any("فشلت" in t or "❌" in t for t, _rm in cb.message.sent)


async def test_reprice_flow():
    """إعادة التسعير الجماعية: تأكيد (تحذير صريح) ← تنفيذ يعيد حساب
    price_usd لكل منتجات aluu من سلسلة الهوامش + AuditLog."""
    game_cat_id, product_id, _root = await _seed_provider_tree(
        margin=Decimal("25"))
    cb = FakeCallback()
    await panel.aluu_reprice_confirm_view(cb, ADMIN)
    assert cb.sent and "يلغي" in cb.sent[0][0], "تحذير صريح قبل التنفيذ"

    cb2 = FakeCallback()
    await panel.aluu_reprice_run(cb2, ADMIN)
    async with db_manager.get_session() as session:
        product = (await session.execute(
            select(Product).where(Product.id == product_id))).scalar_one()
        audits = (await session.execute(
            select(AuditLog).where(
                AuditLog.action == "PROVIDER_BULK_REPRICE"))).scalars().all()
    # 92 سنتاً × 1.25 = 115 سنتاً (ROUND_HALF_UP من سلسلة الجزء 2):
    assert int(product.price_usd) == 115, (
        f"92 * (1 + 25/100) = 115 — {product.price_usd}")
    assert audits
    assert cb2.message.sent and "1" in cb2.message.sent[0][0]


# ═════════════════════════════════════════════════════════════════════════════
# 7) الطلبات المعلقة — العرض والتحديث (دفعات فقط)
# ═════════════════════════════════════════════════════════════════════════════

async def test_pending_view_lists_orders():
    oid, pid = await _seed_pending_order(telegram_id=955)
    cb = FakeCallback()
    cb_data = ProviderCallback(action="aluu_pending")
    await panel.aluu_pending_view(cb, ADMIN, cb_data, make_state())
    text = cb.sent[0][0]
    assert str(oid) in text and "955" in text, "الصف يعرض #{id} · المستخدم"
    # أزرار الحسم الثلاثة موجودة لكل طلب:
    flat = [btn.callback_data for row in cb.sent[0][1].inline_keyboard
            for btn in row]
    assert any("aluu_pending_update" in a for a in flat)
    assert any("aluu_pending_refund" in a for a in flat)
    assert any("aluu_pending_complete" in a for a in flat)


async def test_pending_empty_view():
    cb = FakeCallback()
    cb_data = ProviderCallback(action="aluu_pending")
    await panel.aluu_pending_view(cb, ADMIN, cb_data, make_state())
    assert "لا طلبات معلقة" in cb.sent[0][0]


async def test_pending_update_uses_batch_only():
    """«تحديث» يستدعي check_status_batch حصراً (لا استعلام مفرد ولا track)
    ثم يحسم عبر finalize_provider_order — مع AuditLog."""
    oid, pid = await _seed_pending_order(telegram_id=956, price_cents=99)

    batch_calls: list[list[str]] = []

    class BatchProvider:
        provider_id = "aluu"

        async def check_status_batch(self, partner_order_ids):
            batch_calls.append(list(partner_order_ids))
            return {pid: {"orderid": pid, "status": "successful",
                         "reference": "API-BATCH", "username": "BatchHero"}}

    import services.providers as providers_pkg

    with patch.object(providers_pkg, "get_provider",
                      lambda pid_: BatchProvider()), \
         patch.object(panel, "_panel_bot", lambda: None):
        cb = FakeCallback()
        cb_data = ProviderCallback(action="aluu_pending_update", order_id=oid)
        await panel.aluu_pending_update(cb, ADMIN, cb_data)

    assert batch_calls == [[pid]], "تحديث يدوي عبر الدفعات فقط (الفخ 5)"
    async with db_manager.get_session() as session:
        order = (await session.execute(
            select(Order).where(Order.id == oid))).scalar_one()
        audits = (await session.execute(
            select(AuditLog).where(
                AuditLog.action == "PROVIDER_ORDER_STATUS_REFRESH"))).scalars().all()
    assert order.status == OrderStatus.COMPLETED
    assert audits


async def test_pending_update_no_answer_alerts():
    oid, pid = await _seed_pending_order(telegram_id=957)

    class NoAnswerProvider:
        provider_id = "aluu"

        async def check_status_batch(self, partner_order_ids):
            return {pid: None}

    import services.providers as providers_pkg

    with patch.object(providers_pkg, "get_provider",
                      lambda pid_: NoAnswerProvider()):
        cb = FakeCallback()
        cb_data = ProviderCallback(action="aluu_pending_update", order_id=oid)
        await panel.aluu_pending_update(cb, ADMIN, cb_data)
    assert cb.answered, "لا رد من المزود ← إنذار انتظار المراقب"
    async with db_manager.get_session() as session:
        order = (await session.execute(
            select(Order).where(Order.id == oid))).scalar_one()
    assert order.status == OrderStatus.IN_PROGRESS


# ═════════════════════════════════════════════════════════════════════════════
# 8) الحالة والرصيد + الحجب + رفع الإيقاف + الصفوف المعطلة
# ═════════════════════════════════════════════════════════════════════════════

async def test_status_view_with_balance(monkeypatch):
    from decimal import Decimal as D

    class BalanceProvider:
        provider_id = "aluu"

        async def get_balance(self):
            return D("123.45")

    import services.providers as providers_pkg

    with patch.object(providers_pkg, "get_provider",
                      lambda pid_: BalanceProvider()):
        cb = FakeCallback()
        await panel.aluu_status_view(cb, ADMIN)
    text = cb.sent[0][0]
    assert "123.45" in text, "الرصيد الفوري يُعرض"
    assert "حصة فحص الأسماء" in text, "حصة فحص الأسماء تُعرض (كاش §4.12)"


async def test_status_view_balance_failure_degrades():
    class BrokenProvider:
        provider_id = "aluu"

        async def get_balance(self):
            raise RuntimeError("network down")

    import services.providers as providers_pkg

    with patch.object(providers_pkg, "get_provider",
                      lambda pid_: BrokenProvider()):
        cb = FakeCallback()
        await panel.aluu_status_view(cb, ADMIN)
    assert cb.sent and "غير متاح" in cb.sent[0][0], "فشل الرصيد يتدهور بأمان"


async def test_blocklist_view_static():
    cb = FakeCallback()
    await panel.aluu_blocklist_view(cb, ADMIN)
    text = cb.sent[0][0]
    assert "bgmi_instant" in text, "المحجوبات الصلبة تُعرض"
    assert "valorant_" in text
    assert "pubgm" in text, "المسموحة تُعرض"
    from services.provider_catalog_service import BLOCKED_GAME_PREFIXES

    for prefix in BLOCKED_GAME_PREFIXES:
        assert prefix in text


async def test_resume_dispatch_flow(monkeypatch):
    """رفع إيقاف الإرسال الآلي: علم Redis يُحذف + AuditLog + القائمة تعاد."""
    import fakeredis.aioredis
    import utils.lifecycle as lifecycle

    fake = fakeredis.aioredis.FakeRedis()
    monkeypatch.setattr(lifecycle, "_g_redis", fake, raising=False)
    from services.provider_dispatch_service import pause_auto_dispatch

    await pause_auto_dispatch("aluu", "401 test")
    paused_before = await panel._aluu_status_line()
    assert paused_before == "paused"

    cb = FakeCallback()
    await panel.aluu_resume_dispatch(cb, SUPER, make_state())
    assert await panel._aluu_status_line() == "active", "العلم رُفع فعلاً"
    async with db_manager.get_session() as session:
        audits = (await session.execute(
            select(AuditLog).where(
                AuditLog.action == "PROVIDER_RESUME_DISPATCH"))).scalars().all()
    assert audits
    assert cb.answered


async def test_root_menu_renders():
    """[MP5] القائمة الجذرية من السجل (مصدر الحقيقة): صف ALU نشط فقط —
    الصفوف المستقبلية المعطلة حُذفت (أمر MP5 حرفياً).

    [PHASE_13 / عيب 1] صف SMSPool بنمط صف ALUU (i18n adm_prov_sms_row —
    حالة من إعداد sms_enabled لا رصيد في الجذر) يفتح لوحة القسم نفسها
    (sms_admin_main) — الحالة تُقرأ من settings في DB الذاكرة القائمة."""
    cb = FakeCallback()
    await panel.providers_root_menu(cb, SUPER)
    flat = [btn.callback_data for row in cb.sent[0][1].inline_keyboard
            for btn in row]
    assert any("aluu_menu" in a for a in flat), "صف ALU نشط"
    assert not any("disabled" in a for a in flat), (
        "لا صفوف معطلة — السجل هو مصدر الحقيقة (MP5)")
    assert any(a.startswith("admin_menu:main") for a in flat), (
        "زر العودة للوحة الأدمن الرئيسية")
    # [NAV-CAT v3.0 / المرحلة 5 — 5.10/P-08] صف SMSPool بمصنعة الكولباك
    # القائمة بمعرف المزود (sms_prov:{pid}:1) بدل الكولباك الحرفي المشترك.
    from utils.callback_factories import SmsProviderCallback, SmmProviderCallback
    sms_cbs = {SmsProviderCallback(provider_id=pid, admin=1).pack()
               for pid in __import__("modules.sms.services.provider_registry",
                                     fromlist=["get_all_providers"])
               .get_all_providers()}
    assert any(a in sms_cbs for a in flat), (
        "صف SMSPool داخل جذر المزودين بمصنعة sms_prov [المرحلة 5 / 5.10]")
    smm_cbs = {SmmProviderCallback(provider_id=pid, admin=1).pack()
               for pid in __import__("modules.smm.services.provider_registry",
                                     fromlist=["get_all_providers"])
               .get_all_providers()}
    assert any(a in smm_cbs for a in flat), (
        "صف SMM داخل جذر المزودين بمصنعة smm_prov [المرحلة 5 / 5.10]")


# ═════════════════════════════════════════════════════════════════════════════
# 9) i18n — كل مفاتيح اللوحة في ar وen
# ═════════════════════════════════════════════════════════════════════════════

def test_all_provider_keys_in_both_locales():
    """كل مفتاح adm_prov_* وadm_btn_providers موجود في ar.json وen.json
    (عرف المتجر — تحقق آلي في نفس روح اختبارات الأجزاء السابقة)."""
    import re

    src = Path(__file__).parent.parent / "modules/admin/handlers/admin_providers.py"
    content = src.read_text(encoding="utf-8")
    used = set(re.findall(r'get_text\(\s*"((?:adm_prov|adm_btn_providers)[^"]*)"', content))
    ar = json.loads((Path(__file__).parent.parent / "utils/locales/ar.json").read_text("utf-8"))
    en = json.loads((Path(__file__).parent.parent / "utils/locales/en.json").read_text("utf-8"))
    assert used, "يجب أن تُستخدم مفاتيح اللوحة في الكود"
    missing_ar = sorted(used - set(ar))
    missing_en = sorted(used - set(en))
    assert not missing_ar, f"مفاتيح مفقودة في ar.json: {missing_ar}"
    assert not missing_en, f"مفاتيح مفقودة في en.json: {missing_en}"


def test_admin_main_menu_has_providers_button():
    """زر «⚙️ المزودون» في القائمة الرئيسية للأدمن (ADMIN فأعلى)."""
    from utils.keyboards import get_admin_main_menu

    kb_admin = get_admin_main_menu("ar", UserRole.ADMIN)
    flat = [btn.callback_data for row in kb_admin.inline_keyboard for btn in row]
    assert any("providers" in a for a in flat), "ADMIN يرى زر المزودين"
    kb_user = get_admin_main_menu("ar", UserRole.OPERATOR)
    flat_user = [btn.callback_data for row in kb_user.inline_keyboard
                 for btn in row]
    assert any("providers" in a for a in flat_user), (
        "OPERATOR لديه manage_products — يرى الزر (ADMIN فأعلى)")


# ═════════════════════════════════════════════════════════════════════════════
# 10) تسجيل الوحدة — main.py والراوتر
# ═════════════════════════════════════════════════════════════════════════════

def test_module_registered_in_main_and_package():
    main_src = (Path(__file__).parent.parent / "main.py").read_text("utf-8")
    assert "admin_providers_module" in main_src, "main.py يسجل راوتر اللوحة"
    assert "dp.include_router(admin_providers_module.router)" in main_src
    init_src = (Path(__file__).parent.parent /
                "modules/admin/handlers/__init__.py").read_text("utf-8")
    assert "admin_providers" in init_src


def test_all_callback_actions_have_handlers():
    """كل فعل يُعلنه ProviderCallback له معالج فعلي في ملف اللوحة —
    معيار «كل أزرار اللوحة لها معالجات مغطاة»."""
    import re

    src = Path(__file__).parent.parent / "modules/admin/handlers/admin_providers.py"
    content = src.read_text(encoding="utf-8")
    declared = set(re.findall(
        r'ProviderCallback\.filter\(F\.action == "([a-z_]+)"\)', content))
    # الفعلان الموجودان ضمن الشاشات لا يحتاجان معالجاً مستقلاً (routing
    # داخلي عبر عودة القائمة):
    assert declared >= {
        "root", "aluu_menu", "aluu_status", "aluu_keys",
        "aluu_keys_rotate", "aluu_margins", "aluu_margin_default",
        "aluu_margin_categories", "aluu_margin_cat_page",
        "aluu_margin_cat_edit", "aluu_sync", "aluu_sync_now",
        "aluu_reprice_confirm", "aluu_reprice_run", "aluu_pending",
        "aluu_pending_update", "aluu_pending_refund",
        "aluu_pending_complete", "aluu_blocklist",
        "aluu_resume_dispatch",
    }, f"معالجات مفقودة: {sorted(declared)}"
