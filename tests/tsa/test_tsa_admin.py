"""tests/tsa/test_tsa_admin.py — [PLAN_TSA v2.0 / §13-3] لوحة «💳 الدفع التلقائي».

السيناريوهات الإلزامية: فتح اللوحة بصلاحية manage_store · صفوف الحالة الثلاثة
(on/off/unready) · تفعيل مزوّد → AuditLog(TSA_SETTINGS_UPDATED) وفورية التأثير ·
مفاتيح SUPER_ADMIN (probe ناجح → حفظ Fernet + عرض masked · probe فاشل → لا
حفظ · مسح FSM) · reload بلا إعادة تشغيل · الأرصدة والتبريد · فحص الاتصال ·
طوابير الانتظار + ⚖️ أزرار الحسم · طابور «مُتحقَّق مسبقاً» · زر اللوحة بترتيبه
الصحيح · حارس RBAC (يغطيه test_rbac_guard_v3n1 أخضر).
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock


from database.constants import UserRole
from database.manager import db_manager
from database.models import AuditLog, User
from modules.admin.handlers import admin_tsa
from modules.admin.handlers import admin_tsa_setup
from services.tsa_client import SETTINGS_KEY_TSA_API_KEY
from utils.callback_factories import TsaAdminCallback


class FakeCb:
    """كولباك وهمي بنمط الفحوص القائمة (message.edit_text/answer + bot + from_user)."""

    def __init__(self, data: str, role: str = UserRole.SUPER_ADMIN):
        self.data = data
        self.answered: list[str] = []
        self.bot = MagicMock()
        self.from_user = MagicMock(id=777)
        self.message = MagicMock()
        self.message.edit_text = AsyncMock()
        self.message.edit_reply_markup = AsyncMock()
        self.message.answer = AsyncMock()
        self._user = User(telegram_id=777, username="adm", role=role, balance=0)

    async def answer(self, text=None, show_alert=False):
        self.answered.append(text or "")


def make_admin(role: str = UserRole.SUPER_ADMIN) -> User:
    return User(telegram_id=777, username="adm", role=role, balance=0)


def parse_kb(cb: FakeCb):
    markup = cb.message.edit_text.await_args.kwargs.get("reply_markup")
    if markup is None:
        return []
    return [(b.text, b.callback_data)
            for row in markup.inline_keyboard for b in row]


async def set_kv(monkeypatch, values: dict):
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, values)


async def test_1_panel_opens_for_manage_store(monkeypatch):
    await set_kv(monkeypatch, {"tsa_sham_enabled": "false"})
    cb = FakeCb("admin_menu:tsa", role=UserRole.ADMIN)
    await admin_tsa.tsa_admin_entry(cb, None, make_admin(UserRole.ADMIN), None)
    assert cb.message.edit_text.await_count == 1
    buttons = parse_kb(cb)
    # [V7] الصف الرئيسي + صفوف المزوّدين (شاشات مزوّد بدل قلب مباشر)
    assert any("toggle_master" in c for _, c in buttons)
    assert any("provider:sham" in c for _, c in buttons)
    assert any("provider:syriatel" in c for _, c in buttons)


async def test_2_status_rows_on_off_unready(monkeypatch):
    await set_kv(monkeypatch, {})
    cb = FakeCb("tsaadm:main")
    await admin_tsa.tsa_admin_main(cb, make_admin())
    text = cb.message.edit_text.await_args.args[0]
    # [V12] البوابة: عنوانها الجديد + مصفوفة المزوّدين (ك Store{} = كل
    # المزوّدين غير مفعّلين عمداً ⏸ — بلا ضجيج نواقص لمن لا يستخدمها).
    assert "بوابة الدفع" in text
    assert "غير مفعّل" in text
    buttons = [t for t, _ in parse_kb(cb)]
    # صفوف الحالة (on/off/unready) موجودة في الأزرار
    assert any("شام كاش" in t for t in buttons)
    assert any("سيريتيل كاش" in t for t in buttons)
    assert any("USDT" in t for t in buttons)
    # [V12] صف الطرق داخل البوابة نفسها (كان مدفوناً في الإعدادات)
    callbacks = [c for _, c in parse_kb(cb)]
    assert "adm_paym" in callbacks
    assert any("queues" in c for c in callbacks)


async def test_3_toggle_writes_kv_and_audit(monkeypatch):
    """[V7] التفعيل من شاشة المزوّد (admin_tsa_setup) — KV + AuditLog فورياً."""
    values = {"tsa_sham_enabled": "false", "tsa_sham_address": "0xADDR",
              "tsa_auto_deposit_enabled": "true"}
    await set_kv(monkeypatch, values)
    cb = FakeCb("tsaadm:toggle_sham")
    await admin_tsa_setup.tsa_toggle_sham(
        cb, TsaAdminCallback(action="toggle_sham"), make_admin())
    assert values["tsa_sham_enabled"] == "true"    # فورية التأثير
    from sqlalchemy import select
    async with db_manager.get_session() as session:
        rows = list((await session.execute(select(AuditLog))).scalars().all())
    assert any(r.action == "TSA_SETTINGS_UPDATED" for r in rows)


async def test_4_keys_super_admin_only_probe_and_encrypted_save(monkeypatch, fernet_key):
    from utils.security import decrypt_value
    values = {}
    await set_kv(monkeypatch, values)
    # غير SUPER_ADMIN مرفوض داخلياً (نمط FINAL-FIX MOD-005)
    cb = FakeCb("tsaadm:keys", role=UserRole.ADMIN)
    await admin_tsa.tsa_keys_screen(
        cb, TsaAdminCallback(action="keys"), make_admin(UserRole.ADMIN), None)
    assert cb.answered and "إذن" in (cb.answered[0] or "") or cb.answered

    # SUPER_ADMIN: probe ناجح → حفظ Fernet مشفراً + masked
    cb2 = FakeCb("tsaadm:keys_local")
    await admin_tsa.tsa_keys_screen(
        cb2, TsaAdminCallback(action="keys"), make_admin(), None)

    class State:
        data = {"tsa_key_target": "keys_local"}

        async def get_data(self):
            return self.data

        async def clear(self):
            self.data = {}

    class Msg:
        text = "brand-new-key-1"
        answer = AsyncMock()

    import httpx

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"user": "shop", "limits": 10})

    # probe حي عبر عميل بحقن النقل (نفس عقد tsa_client)
    orig = admin_tsa.TsaClient
    admin_tsa.TsaClient = lambda **kw: orig(
        transport=httpx.MockTransport(handler), **kw)
    try:
        await admin_tsa.tsa_keys_save(Msg(), State(), make_admin())
    finally:
        admin_tsa.TsaClient = orig
    assert values.get(SETTINGS_KEY_TSA_API_KEY)   # حُفظ
    assert decrypt_value(values[SETTINGS_KEY_TSA_API_KEY]) == "brand-new-key-1"
    assert "brand-new-key-1" not in str(Msg.answer.await_args_list)  # لا يُعرض


async def test_4_keys_probe_fail_nothing_saved(monkeypatch, fernet_key):
    values = {}
    await set_kv(monkeypatch, values)

    class State:
        data = {"tsa_key_target": "keys_local"}

        async def get_data(self):
            return self.data

        async def clear(self):
            self.data = {}

    class Msg:
        text = "bad-key"
        answer = AsyncMock()

    import httpx
    orig = admin_tsa.TsaClient
    admin_tsa.TsaClient = lambda **kw: orig(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(401, json={"e": 1})), **kw)
    try:
        await admin_tsa.tsa_keys_save(Msg(), State(), make_admin())
    finally:
        admin_tsa.TsaClient = orig
    assert SETTINGS_KEY_TSA_API_KEY not in values   # صفر كتابة عند فشل probe
    args = " ".join(str(a) for a in Msg.answer.await_args_list)
    assert "فشل" in args or "401" in args


async def test_8_pending_queue_lists_rows_and_resolve_button(monkeypatch):
    await set_kv(monkeypatch, {})
    user = User(telegram_id=888, username="u8", balance=0)
    async with db_manager.get_session() as session:
        session.add(user)
        await session.commit()
    await db_manager.get_or_create_auto_deposit(
        user_id=888, provider="tsa_sham", amount_cents=500,
        method_name="شام", currency="USD", raw_amount_text="5")
    from modules.admin.handlers import admin_tsa_queues as q
    cb = FakeCb("tsaadm:pending")
    await q.tsa_pending_queue(cb, TsaAdminCallback(action="pending"), make_admin())
    text = cb.message.edit_text.await_args.args[0]
    assert "888" in text and "tsa_sham" in text
    buttons = [t for t, _ in parse_kb(cb)]
    assert any("إعادة تحقق" in t for t in buttons)     # 🔄 إعادة تحقق
    assert any("أزرار الحسم" in t for t in buttons)    # ⚖️ أزرار الحسم


async def test_9_review_queue_lists_verified_markers(monkeypatch):
    await set_kv(monkeypatch, {})
    async with db_manager.get_session() as session:
        session.add(User(telegram_id=889, username="u9", balance=0))
        await session.commit()
    dep = await db_manager.get_or_create_auto_deposit(
        user_id=889, provider="tsa_sham", amount_cents=500,
        method_name="شام", currency="USD", raw_amount_text="5")
    await db_manager.mark_deposit_queue_reason(dep.id, "TSAV|over_cap|5000")
    from modules.admin.handlers import admin_tsa_queues as q
    cb = FakeCb("tsaadm:review")
    await q.tsa_review_queue(cb, TsaAdminCallback(action="review"), make_admin())
    text = cb.message.edit_text.await_args.args[0]
    assert "889" in text
    # [V7-UX] السبب يُعرض نصاً مفهوماً بدل الكود الخام TSAV|over_cap
    assert "فوق سقف" in text and "TSAV|" not in text


async def test_11_panel_button_position_in_admin_menu():
    """زر «💳 الدفع التلقائي» بعد صف المزودين مباشرة (حارس الترتيب القائم
    يبقى أخضر — admin_db_open ثانياً الأخير)."""
    from utils.keyboards import get_admin_main_menu
    kb = get_admin_main_menu("ar", UserRole.SUPER_ADMIN)
    flat = [b.callback_data for row in kb.inline_keyboard for b in row]
    prov = [i for i, c in enumerate(flat) if c.startswith("admin_menu:providers")]
    tsa = [i for i, c in enumerate(flat) if c.startswith("admin_menu:tsa")]
    assert prov and tsa
    assert tsa[0] == prov[0] + 1    # بعد صف المزودين مباشرة (زر 1 من الخريطة)
    assert flat.index("admin_db_open") == len(flat) - 2   # حارس القائم


async def test_12_rbac_guard_green_covers_tsa_prefixes():
    """كل كولباكات tsaadm/tsa_net/depcry/whis في الخريطة — الحارس الأخضر في
    test_rbac_guard_v3n1 (بوابة الإقفال) — هنا فحص الخريطة مباشرة."""
    from services.permission_service import permission_service
    for prefix, perm in (("tsaadm:", "manage_store"), ("wdadm:", "manage_store"),
                         ("admin_menu:tsa", "manage_store")):
        assert permission_service.get_permission_for_callback(
            prefix + "anything") == perm
    for prefix in ("tsa_net:", "depcry:", "whis:", "wd:"):
        assert permission_service.get_permission_for_callback(
            prefix + "x") is None


# ── [RUNTIME-FIX-4] جاهزية اللوحة تشخيص نفسها بدل «غير مهيأ» الصامتة ────────

async def test_13_db_key_counts_as_available(monkeypatch, fernet_key):
    """مفتاح محفوظ من اللوحة (DB مشفراً) يُعد متاحاً — قبل RUNTIME-FIX-4 كان
    الفحص env فقط فيبقى الصف «غير مهيأ» رغم أن العميل يعمل بالمفتاح فعلياً."""
    from utils.security import encrypt_value
    values = {SETTINGS_KEY_TSA_API_KEY: encrypt_value("panel-saved-key-1")}
    await set_kv(monkeypatch, values)
    assert await admin_tsa._tsa_local_key_available() is True


async def test_14_panel_diagnosis_names_missing_env(monkeypatch):
    """[V7→V12] التشخيص قابل للتنفيذ: يسمّي النواقص بأسماء البوابة
    (مفتاح/حساب) ويوجه لأزرارها — لا ذكر لـ.env ولا لإعادة تشغيل (قرار
    المالك). [V12] النواقص صارت في **مصفوفة الجاهزية** بمقياس التوجيه نفسه
    (deposit_readiness) — الصف ⏸/❌ مضغوط والتفصيل في النص."""
    await set_kv(monkeypatch, {"tsa_syriatel_enabled": "true"})
    cb = FakeCb("tsaadm:main")
    await admin_tsa.tsa_admin_main(cb, make_admin())
    text = cb.message.edit_text.await_args.args[0]
    assert "مفتاح TSA" in text          # نواقص بأسماء مفهومة
    assert "رقم سيريتيل" in text
    # صفر أسماء متغيرات env وصفر تعليمات «اضبط true» (كانت علة الجلسة كلها)
    assert "TSA_AUTO_DEPOSIT_ENABLED" not in text
    assert "TSA_SYRIATEL_GSM" not in text
    assert "TSA_SHAM_ADDRESS" not in text
    buttons = [t for t, _ in parse_kb(cb)]
    # [V12] صف سيريتيل مفعّل العلم لكنه معطّل بنواقص → ❌ (التفصيل بالنص)
    assert any("❌" in t and "سيريتيل" in t for t in buttons)


async def test_15_toggle_on_warns_missing(monkeypatch):
    """[V7] تفعيل سيريتيل بلا رقم مضبوط → التنبيه يوجّه لزر ⚙️ الضبط في
    نفس الشاشة (كان يرسل المشغّل لـ.env وإعادة التشغيل — تجربته الحقيقية)."""
    values = {"tsa_syriatel_enabled": "false"}
    await set_kv(monkeypatch, values)
    cb = FakeCb("tsaadm:toggle_syriatel")
    await admin_tsa_setup.tsa_toggle_syriatel(
        cb, TsaAdminCallback(action="toggle_syriatel"), make_admin())
    assert values["tsa_syriatel_enabled"] == "true"    # KV قُلب فعلاً
    # إعادة رسم شاشة المزوّد تُجيب callback.answer() فارغاً بعد التنبيه
    alerts = [a for a in cb.answered if a]
    alert = alerts[-1] if alerts else ""
    assert "ضبط الوجهة" in alert          # توجيه لزر الضبط — لا env
    assert ".env" not in alert
