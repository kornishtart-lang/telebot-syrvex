"""tests/tsa/test_v22_capacity.py — [V22-CAP] سعة استقبال سيريتيل كاش.

شرح المالك الحاكم (2026-12-10 — «انت هناك شيء لا تفهم سأفهمك اياهم»):
كل حساب سيريتيل كاش (رقم 09XXXXXXXX + كود عرض) يستوعب رصيداً أقصى
**15000 ل.س** (بعد تحديث سيريتيل 2025 — كان 5500) لذا يضيف التجار عدة
حسابات/أكواد (نمط بوت نوفا): الزبون يرى الأكواد كلها ويحوّل إلى أيٍّ منها،
والكود الممتلئ يُعلَّم له. الحساب التجاري (أوراق رسمية/دفع يدوي) بلا سقف.

الحراس:
  * C-1 الحساب الموحّد للسعة: full/near/ok/unknown · سقف خاص (0=تجاري)
    · السقف الافتراضي 15000 · سقف الرئيسي الخاص.
  * C-2 علامات الزبون: الكود الممتلئ ⛔ والنص «حوّل إلى كود آخر» · كل
    الأكواد ممتلئة → سطر صريح · الرقم الحقيقي لا يظهر للزبون أبداً (D-17).
  * C-3 الائتمان المحلي: verify_and_credit يرفع رصيد الحساب القابض بلا
    نداء API (عقد نصي + وحدة) · حساب مجهول الرصيد يبقى مجهولاً.
  * C-4 شاشة الأدمن الموحّدة: سطر الرصيد/السقف/الحالة لكل حساب ·
    المعاينة = كتلة الأكواد بلا أي رقم حقيقي (برهان الخصوصية).
  * C-5 الإدخال الموحّد «رقم • كود • سقف؟» يحفظ السقف الخاص · تحرير
    كود الرئيسي/حساب إضافي · سقف المتجر الافتراضي.
  * C-5b فشل الكتابة → فشل صريح لا نجاح كاذب (V22.1/V23.1).
  * C-5c النجاح يؤكد عدد الأكواد التي سيراها الزبائن (V23.2 — «كوداً
    واحداً / كودين / N أكواد» من مقياس شاشة الزبون نفسه).
  * C-6 محرك المزامنة: يقرأ عبر syriatel_balance_for بإيقاع · 429 يوقف
    الجولة · المهمة المجدولة تُسجَّل (عقد نصي).
  * C-7 i18n: كل المفاتيح الجديدة بالعربية والإنجليزية.

العدة: نمط test_v21_nova_journey.py الحرفي (FakeCb/FakeMsg/FakeState +
patch_settings_store) — بلا شبكة إطلاقاً.
"""
from __future__ import annotations

import inspect
import json
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

from database.constants import UserRole
from database.models import User


async def set_kv(monkeypatch, values: dict):
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, values)


def make_customer(uid: int = 911):
    return User(telegram_id=uid, username="cust", language="ar",
                role=UserRole.USER, balance=0)


def make_admin(uid: int = 991):
    return User(telegram_id=uid, username="adm", language="ar",
                role=UserRole.ADMIN, balance=0)


class FakeCb:
    def __init__(self, data: str):
        self.data = data
        self.answered: list[str] = []
        self.message = MagicMock()
        self.message.edit_text = AsyncMock()
        self.message.chat = MagicMock()
        self.message.chat.id = 50
        self.message.message_id = 700
        self.bot = MagicMock()

    async def answer(self, text=None, show_alert=False):
        self.answered.append(text or "")


class FakeMsg:
    def __init__(self, text=None):
        self.text = text
        self.answer = AsyncMock()
        self.bot = MagicMock()
        self.chat = MagicMock()
        self.chat.id = 50
        self.message_id = 700


class FakeState:
    def __init__(self, data=None):
        self.data = dict(data or {})
        self.states: list = []

    async def get_data(self):
        return self.data

    async def update_data(self, **kw):
        self.data.update(kw)

    async def set_state(self, st):
        self.states.append(st)

    async def clear(self):
        self.data = {}


def _kv_world() -> dict:
    """عالم KV كامل: رئيسي + 3 إضافيين (بلا سقف خاص · سقف خاص 0 تجاري ·
    بلا سقف خاص) وأرصدة مقروءة للرئيسي وأول إضافيين:
    15000/15000 ممتلئ · 14500/15000 يقترب · تجاري بلا سقف رصيد 18000 → ok."""
    accounts = [
        {"gsm": "0992603456", "code": "00293699"},
        {"gsm": "0992607777", "code": "00293755", "cap": 0},
        {"gsm": "0992608888", "code": "00293888"},
    ]
    balances = {
        "0992601782": {"bal": "15000", "ts": 1_700_000_000.0},
        "0992603456": {"bal": "14500", "ts": 1_700_000_000.0},
        "0992607777": {"bal": "18000", "ts": 1_700_000_000.0},
    }
    return {
        "tsa_syriatel_gsm": "0992601782",
        "tsa_syriatel_cash_code": "00293687",
        "tsa_syriatel_accounts": json.dumps(accounts),
        "tsa_syriatel_balances": json.dumps(balances),
        "tsa_syriatel_capacity_syp": "15000",
    }


# ══ C-1: مقياس الحالة الموحّد ═══════════════════════════════════════════════

async def test_c1_account_states_matrix(monkeypatch):
    """[V22-CAP] الحساب الموحّد: الرئيسي ممتلئ (15000/15000) · الإضافي
    الأول «يقترب» (14500/15000 — المتبقي 500 ≤ 15%) · الثاني تجاري بلا
    سقف (سقف خاص 0 + رصيد 18000 → ok) · الثالث مجهول الرصيد (لا علامة)."""
    from services import syriatel_capacity as cap
    await set_kv(monkeypatch, _kv_world())
    rows = await cap.account_states()
    assert [r["code"] for r in rows] == ["00293687", "00293699",
                                         "00293755", "00293888"]
    by_code = {r["code"]: r for r in rows}
    assert by_code["00293687"]["state"] == cap.STATE_FULL
    assert by_code["00293687"]["primary"] is True
    assert by_code["00293699"]["state"] == cap.STATE_NEAR
    assert by_code["00293699"]["cap"] == 15000          # سقف المتجر الافتراضي
    assert by_code["00293755"]["state"] == cap.STATE_OK  # تجاري بلا سقف
    assert by_code["00293755"]["cap"] == 0
    assert by_code["00293888"]["state"] == cap.STATE_UNKNOWN
    assert by_code["00293888"]["bal"] is None
    # الرصيد المتبقي للممتلئ ≤ 0 وللقريب صغير
    assert by_code["00293687"]["remaining"] <= 0
    assert by_code["00293699"]["remaining"] == 500
    # عمر القراءة يظهر (طابع ثابت في العالم)
    assert by_code["00293687"]["bal_age_min"] is not None


async def test_c1_primary_custom_cap_and_default(monkeypatch):
    """[V22-CAP] سقف خاص بالرئيسي (KV tsa_syriatel_primary_cap) يسري عليه
    وحده · غيابه = سقف المتجر · والافتراضي عند غياب KV = 15000."""
    from services import syriatel_capacity as cap
    world = _kv_world()
    world.pop("tsa_syriatel_balances")
    world["tsa_syriatel_primary_cap"] = "5000"
    world["tsa_syriatel_balances"] = json.dumps(
        {"0992601782": {"bal": "4600", "ts": 1_700_000_000.0}})
    await set_kv(monkeypatch, world)
    rows = await cap.account_states()
    by_code = {r["code"]: r for r in rows}
    assert by_code["00293687"]["cap"] == 5000
    # 4600/5000 → المتبقي 400 ≤ 750 (15%) → يقترب
    assert by_code["00293687"]["state"] == cap.STATE_NEAR
    # الافتراضي عند غياب كل KV
    await set_kv(monkeypatch, {"dollar_rate": "1300000"})
    assert await cap.account_states() == []  # لا حسابات مؤهلة بلا كود


# ══ C-2: علامات الزبون في الافتتاحية ═══════════════════════════════════════

async def test_c2_intro_markers_and_privacy(monkeypatch):
    """[V22-CAP] افتتاحية سيريتيل المتعددة: الكود الممتلئ يُعلَّم ⛔ مع
    «حوّل إلى كود آخر» · المتاح ✅ · الرقم الحقيقي لا يظهر للزبون أبداً
    (D-17 — برهان نصي على البطاقة كاملة)."""
    from modules.wallet.handlers import deposit_auto_intro as intro
    from services import deposit_readiness as dr

    entries = [("0992601782", "00293687"), ("0992603456", "00293699")]

    async def _entries():
        return entries
    monkeypatch.setattr(dr, "syriatel_eligible_accounts", _entries)
    await set_kv(monkeypatch, _kv_world())
    # 15000/15000 ممتلئ · 14500/15000 يقترب
    cb = FakeCb("dep_method:5")
    st = FakeState()
    await intro.show_auto_intro(
        "tsa_syriatel", _Method(5, "سيريتيل كاش"), cb, st, make_customer())
    text = cb.message.edit_text.await_args.args[0]
    assert "00293687" in text and "00293699" in text
    assert "ممتلئ" in text and "كود آخر" in text     # علامة الممتلئ
    assert "يقترب" in text                            # علامة القريب
    # الخصوصية: لا رقم حقيقي في نص الزبون (عقد D-17)
    for gsm in ("0992601782", "0992603456"):
        assert gsm not in text


class _Method:
    def __init__(self, mid, name):
        self.id, self.name = mid, name


async def test_c2_intro_all_full_note(monkeypatch):
    """[V22-CAP] كل الأكواد ممتلئة (بقراءات معروفة) → سطر صريح للزبون
    يشرح الوضع ووجهته (لا وعد ⚡ كاذب)."""
    from modules.wallet.handlers import deposit_auto_intro as intro
    from services import deposit_readiness as dr

    entries = [("0992601782", "00293687"), ("0992603456", "00293699")]

    async def _entries():
        return entries
    monkeypatch.setattr(dr, "syriatel_eligible_accounts", _entries)
    world = _kv_world()
    world["tsa_syriatel_balances"] = json.dumps({
        "0992601782": {"bal": "15000", "ts": 1_700_000_000.0},
        "0992603456": {"bal": "15000", "ts": 1_700_000_000.0},
    })
    world["tsa_syriatel_accounts"] = json.dumps(
        [{"gsm": "0992603456", "code": "00293699"}])
    await set_kv(monkeypatch, world)
    cb = FakeCb("dep_method:5")
    await intro.show_auto_intro(
        "tsa_syriatel", _Method(5, "سيريتيل كاش"), cb, FakeState(),
        make_customer())
    text = cb.message.edit_text.await_args.args[0]
    assert "كل الأكواد ممتلئة" in text
    assert "0992601782" not in text and "0992603456" not in text


async def test_c2_intro_unknown_has_no_marker(monkeypatch):
    """[V22-CAP] رصيد غير مقروء = لا علامة تخمينية: البطاقة تُعرض كما
    كانت (نص V21.3 حرفياً بلا أي علامة امتلاء)."""
    from modules.wallet.handlers import deposit_auto_intro as intro
    from services import deposit_readiness as dr

    entries = [("0992601782", "00293687")]

    async def _entries():
        return entries
    monkeypatch.setattr(dr, "syriatel_eligible_accounts", _entries)
    await set_kv(monkeypatch, {
        "tsa_syriatel_gsm": "0992601782",
        "tsa_syriatel_cash_code": "00293687",
        "dollar_rate": "1300000"})
    cb = FakeCb("dep_method:5")
    await intro.show_auto_intro(
        "tsa_syriatel", _Method(5, "سيريتيل كاش"), cb, FakeState(),
        make_customer())
    text = cb.message.edit_text.await_args.args[0]
    assert "ممتلئ" not in text and "يقترب" not in text
    assert "0992601782" not in text


# ══ C-3: الائتمان المحلي بعد التحقق ════════════════════════════════════════

async def test_c3_apply_local_credit_bump_and_full_flip(monkeypatch):
    """[V22-CAP] الائتمان المحلي: الحساب القابض يرتفع رصيده بمقدار العملية
    بلا نداء API، والحساب المجهول يبقى مجهولاً (لا نضيف فوق مجهول)."""
    from services import syriatel_capacity as cap
    world = _kv_world()
    world["tsa_syriatel_balances"] = json.dumps({
        "0992601782": {"bal": "14000", "ts": 1_700_000_000.0}})
    values = dict(world)
    await set_kv(monkeypatch, values)
    await cap.apply_local_credit("0992601782", Decimal("1100"))
    bumped = json.loads(values["tsa_syriatel_balances"])
    assert bumped["0992601782"]["bal"] == "15100"
    rows = await cap.account_states()
    by_code = {r["code"]: r for r in rows}
    assert by_code["00293687"]["state"] == cap.STATE_FULL  # عبر 15000 الآن
    # المجهول لا يُلمس
    await cap.apply_local_credit("0992608888", Decimal("5000"))
    bumped2 = json.loads(values["tsa_syriatel_balances"])
    assert "0992608888" not in bumped2


async def test_c3_engine_wires_local_credit_text_contract():
    """[V22-CAP — عقد نصي بنمط test_v181_text_contract] المحرك يستهلك
    الائتمان المحلي داخل مسار المروحة (apply_local_credit داخل
    verify_and_credit) — جذر سلوك «اللوح يرى الامتلاء حال وقوعه»."""
    from services import deposit_auto_service as das
    source = inspect.getsource(das)
    assert "apply_local_credit" in source
    from scheduler import registration as reg
    reg_source = inspect.getsource(reg)
    assert "tsa_syriatel_capacity_sync" in reg_source


# ══ C-4: شاشة الأدمن الموحّدة + معاينة الخصوصية ═══════════════════════════

async def test_c4_ops_screen_rows_and_preview_privacy(monkeypatch):
    """[V22-CAP] شاشة الأدمن: سطر رصيد/سقف/حالة لكل حساب + سقف المتجر
    الافتراضي + التذييل · معاينة شاشة الزبون تحمل الأكواد والعلامات **بلا
    أي رقم حقيقي** (برهان خصوصية D-17 على المسارين معاً)."""
    from modules.admin.handlers import admin_pay_accounts as ap
    await set_kv(monkeypatch, _kv_world())
    text, kb = await ap._ops_screen_payload("ar")
    assert "00293687" in text and "0992601782" in text   # الأدمن يرى الرقم الداخلي
    assert "15000 / 15000" in text or "15,000 / 15,000" in text
    assert "ممتلئ" in text and "يقترب" in text
    assert "الرصيد غير مقروء" in text                    # الحساب المجهول
    assert "بلا سقف (تجاري)" in text                      # السقف الخاص 0
    assert "سقف الحساب الافتراضي" in text
    flat = [b.callback_data for row in kb.inline_keyboard for b in row]
    assert "tsaadm:acc_add" in " ".join(flat)
    assert "tsaadm:acc_sync" in " ".join(flat)
    assert "tsaadm:acc_preview" in " ".join(flat)
    assert "tsaadm:acc_cap" in " ".join(flat)

    # المعاينة: شاشة الزبون بلا رقم حقيقي إطلاقاً
    cb = FakeCb("tsaadm:acc_preview")
    from utils.callback_factories import TsaAdminCallback
    await ap.tsa_accounts_preview(
        cb, TsaAdminCallback(action="acc_preview"), make_admin())
    ptext = cb.message.edit_text.await_args.args[0]
    assert "00293687" in ptext and "00293699" in ptext
    for gsm in ("0992601782", "0992603456", "0992607777", "0992608888"):
        assert gsm not in ptext
    assert "ممتلئ" in ptext


async def test_c4_sync_toast(monkeypatch):
    """[V22-CAP] زر المزامنة: تنبيه صادق يشرح إيقاع سيريتيل (نداءان/
    دقيقة) — لا وعد لحظي كاذب · جولة حية → إجابة «ما زالت تعمل»."""
    from modules.admin.handlers import admin_pay_accounts as ap
    from services import syriatel_capacity as cap
    from utils.callback_factories import TsaAdminCallback
    await set_kv(monkeypatch, {})
    monkeypatch.setattr(cap, "spawn_full_sync", lambda: True)
    cb = FakeCb("tsaadm:acc_sync")
    await ap.tsa_accounts_sync(
        cb, TsaAdminCallback(action="acc_sync"), make_admin())
    assert any("نداءان/دقيقة" in t for t in cb.answered)
    monkeypatch.setattr(cap, "spawn_full_sync", lambda: False)
    cb2 = FakeCb("tsaadm:acc_sync")
    await ap.tsa_accounts_sync(
        cb2, TsaAdminCallback(action="acc_sync"), make_admin())
    assert any("ما زالت تعمل" in t for t in cb2.answered)


# ══ C-5: الإدخال الموحّد والسقوف ═══════════════════════════════════════════

async def test_c5_add_with_cap_and_update(monkeypatch):
    """[V22-CAP] الإدخال الموحّد «رقم • كود • سقف؟»: السقف الخاص يُحفظ ·
    إعادة نفس الرقم تحدّث كوده وسقفه (لا تكرار) · المسار الثنائي كما كان."""
    from modules.admin.handlers import admin_pay_accounts as ap
    from database.manager import db_manager
    monkeypatch.setattr(db_manager, "add_audit_log", AsyncMock())
    world = _kv_world()
    values = dict(world)
    values["tsa_syriatel_accounts"] = "[]"
    await set_kv(monkeypatch, values)

    msg = FakeMsg("0992609999 • 00293999 • 0")
    await ap.tsa_accounts_gsm_save(msg, FakeState(), make_admin())
    accounts = json.loads(values["tsa_syriatel_accounts"])
    assert accounts == [{"gsm": "0992609999", "code": "00293999", "cap": 0}]

    # تحديث نفس الرقم بكود وسقف جديدين (لا تكرار صف)
    msg2 = FakeMsg("0992609999 • 00294000 • 20000")
    await ap.tsa_accounts_gsm_save(msg2, FakeState(), make_admin())
    accounts2 = json.loads(values["tsa_syriatel_accounts"])
    assert accounts2 == [{"gsm": "0992609999", "code": "00294000",
                          "cap": 20000}]

    # المسار الثنائي القائم (بلا سقف) كما كان
    msg3 = FakeMsg("0992611111 • 00294111")
    await ap.tsa_accounts_gsm_save(msg3, FakeState(), make_admin())
    accounts3 = json.loads(values["tsa_syriatel_accounts"])
    assert {"gsm": "0992611111", "code": "00294111"} in accounts3


async def test_c5_edit_primary_and_extra(monkeypatch):
    """[V22-CAP] التحرير: idx=0 → كود الرئيسي + سقفه الخاص (فراغ = العودة
    للافتراضي) · idx≥1 → كود الحساب الإضافي (وسقفه عند كتابته)."""
    from modules.admin.handlers import admin_pay_accounts as ap
    from database.manager import db_manager
    monkeypatch.setattr(db_manager, "add_audit_log", AsyncMock())
    values = dict(_kv_world())
    values["tsa_syriatel_accounts"] = json.dumps(
        [{"gsm": "0992603456", "code": "00293699"}])
    await set_kv(monkeypatch, values)

    st = FakeState({"acc_edit_idx": 0})
    await ap.tsa_accounts_edit_save(FakeMsg("11223344 • 5000"), st, make_admin())
    assert values["tsa_syriatel_cash_code"] == "11223344"
    assert values["tsa_syriatel_primary_cap"] == "5000"

    st2 = FakeState({"acc_edit_idx": 1})
    await ap.tsa_accounts_edit_save(FakeMsg("00293699"), st2, make_admin())
    accounts = json.loads(values["tsa_syriatel_accounts"])
    assert accounts[0]["code"] == "00293699" and "cap" not in accounts[0]

    st3 = FakeState({"acc_edit_idx": 1})
    await ap.tsa_accounts_edit_save(FakeMsg("00293777 • 0"), st3, make_admin())
    accounts2 = json.loads(values["tsa_syriatel_accounts"])
    assert accounts2[0]["cap"] == 0


async def test_c5_store_default_cap_fsm(monkeypatch):
    """[V22-CAP] سقف المتجر الافتراضي: حفظ صحيح (0 = تجاري كله) · قيمة
    تالفة → رسالة إرشاد بلا كتابة."""
    from modules.admin.handlers import admin_pay_accounts as ap
    from database.manager import db_manager
    monkeypatch.setattr(db_manager, "add_audit_log", AsyncMock())
    values = {}
    await set_kv(monkeypatch, values)
    await ap.tsa_accounts_cap_save(
        FakeMsg("20000"), FakeState(), make_admin())
    assert values["tsa_syriatel_capacity_syp"] == "20000"
    await ap.tsa_accounts_cap_save(
        FakeMsg("abc"), FakeState(), make_admin())
    assert values["tsa_syriatel_capacity_syp"] == "20000"   # لم تتغير


async def test_c5b_save_failure_no_false_success(monkeypatch):
    """[V22.1-HOTFIX] بلاغ المالك 2026-12-11 («عطاني أنه تمت الإضافة ولم
    يُضف»): فشل الكتابة في قاعدة البيانات → رسالة فشل صريحة — لا رسالة
    «✅ أُضيف الحساب / أصبح الحساب الرئيسي» كاذبة، ولا إعادة رسم لوحة
    تُظهر حساباً غير محفوظ."""
    from modules.admin.handlers import admin_pay_accounts as ap
    from modules.admin.handlers import admin_pay_setup as aps
    from database.manager import db_manager
    from services.settings_service import SettingsService
    from services.settings_service import settings_service as _instance
    monkeypatch.setattr(db_manager, "add_audit_log", AsyncMock())
    values = {"tsa_syriatel_accounts": "[]"}
    await set_kv(monkeypatch, values)

    async def failing_set(key, value, admin_id=None):
        return False  # قاعدة البيانات ترفض الكتابة (يبتلعها set_setting)
    monkeypatch.setattr(SettingsService, "set_setting",
                        staticmethod(failing_set))
    if "set_setting" in vars(_instance):  # ظل instance يسبق رقعة الصنف
        monkeypatch.setattr(_instance, "set_setting",
                            staticmethod(failing_set))

    # الإضافة (لا رئيسي بعد → مسار «أول حساب = الرئيسي»): فشل الكتابة →
    # فشل صريح — لا «أصبح هذا الحساب الرئيسي» كاذبة ولا «أُضيف الحساب».
    msg = FakeMsg("0992609999 • 00293999")
    await ap.tsa_accounts_gsm_save(msg, FakeState(), make_admin())
    args = " ".join(str(c.args[0]) for c in msg.answer.await_args_list)
    assert "أُضيف الحساب" not in args             # لا نجاح كاذب (إضافي)
    assert "أصبح هذا" not in args                 # لا نجاح كاذب (رئيسي)
    assert "حُدِّث الحساب الرئيسي" not in args
    assert "فشل الحفظ في قاعدة البيانات" in args  # فشل صريح
    assert json.loads(values["tsa_syriatel_accounts"]) == []  # لم يُلوَّث

    # الحذف كذلك: فشل الكتابة → تنبيه فشل، لا «حُذف الحساب»
    values["tsa_syriatel_accounts"] = json.dumps(
        [{"gsm": "0992609999", "code": "00293999"}])
    cb = FakeCb("tsaadm:acc_del:1")
    from utils.callback_factories import TsaAdminCallback
    await ap.tsa_accounts_del(
        cb, TsaAdminCallback(action="acc_del", value="1"), make_admin())
    joined = " ".join(cb.answered)
    assert "حُذف الحساب" not in joined
    assert "فشل الحفظ في قاعدة البيانات" in joined

    # زر التفعيل في اللوحة نفسها (_toggle_kv): فشل قلب KV → توست الفشل
    # وحده — لا توست «تم التفعيل/الإيقاف» كاذب.
    cb2 = FakeCb("tsaadm:toggle:syriatel")
    await aps.tsa_toggle_syriatel(
        cb2, TsaAdminCallback(action="toggle_syriatel"), make_admin())
    # توست واحد غير فارغ = الفشل الصريح حصراً (الإقرار الفارغ الختامي
    # callback.answer() المعتاد لا يُحتسب) — لا توست «تم التفعيل» كاذب.
    non_empty = [t for t in cb2.answered if t.strip()]
    assert len(non_empty) == 1
    assert "فشل الحفظ في قاعدة البيانات" in non_empty[0]


async def test_c5c_success_shows_visible_codes_count(monkeypatch):
    """[V23.2 — بلاغ المالك 2026-12-11 «أريد أكثر من رقم لكل واحد كوده
    ويظهر أكثر من كود للزبون»]: كل إضافة ناجحة تؤكد صراحةً عدد الأكواد
    التي سيراها الزبائن في شاشة الدفع — نفس مقياس شاشة الزبون حرفياً
    (syriatel_eligible_accounts) · أول حساب (رئيسي وحيد) → «كوداً واحداً» ·
    إضافة ثانٍ فوق رئيسي قائم → «كودين» · ثالث → «3 أكواد»."""
    from modules.admin.handlers import admin_pay_accounts as ap
    from database.manager import db_manager
    monkeypatch.setattr(db_manager, "add_audit_log", AsyncMock())

    # (أ) متجر فارغ → أول حساب = الرئيسي → الزبائن كودٌ واحد
    values = {}
    await set_kv(monkeypatch, values)
    msg = FakeMsg("0992609999 • 00293999")
    await ap.tsa_accounts_gsm_save(msg, FakeState(), make_admin())
    args = " ".join(str(c.args[0]) for c in msg.answer.await_args_list)
    assert "أصبح هذا" in args                       # مسار الرئيسي الأول
    assert "كوداً واحداً" in args                    # 1 كود للزبائن

    # (ب) إضافة حساب ثانٍ (إضافي) فوق الرئيسي → الزبائن كودان
    msg2 = FakeMsg("0992611111 • 00294111")
    await ap.tsa_accounts_gsm_save(msg2, FakeState(), make_admin())
    args2 = " ".join(str(c.args[0]) for c in msg2.answer.await_args_list)
    assert "أُضيف الحساب" in args2                   # مسار الإضافي
    assert "كودين" in args2
    assert "كوداً واحداً" not in args2

    # (ج) حساب ثالث → الزبائن 3 أكواد (صيغة العدد داخل <b>3</b>)
    msg3 = FakeMsg("0992612222 • 00294222")
    await ap.tsa_accounts_gsm_save(msg3, FakeState(), make_admin())
    args3 = " ".join(str(c.args[0]) for c in msg3.answer.await_args_list)
    assert "أُضيف الحساب" in args3
    assert "<b>3</b>" in args3 and "أكواد" in args3
    # المخزن فعلاً: رئيسي + إضافيان (3 ثنائيات مكتملة)
    from services.settings_service import settings_service as _ss
    entries = []
    pg = await _ss.get_tsa_syriatel_gsm()
    pc = await _ss.get_tsa_syriatel_cash_code()
    if pg and pc:
        entries.append((pg, pc))
    for acc in await _ss.get_tsa_syriatel_accounts():
        entries.append((acc.get("gsm"), acc.get("code")))
    assert len(entries) == 3


# ══ C-6: محرك المزامنة ═════════════════════════════════════════════════════

class _FakeProvider:
    def __init__(self, reads: dict[str, Decimal] | None = None,
                 raise_on: str | None = None, exc: Exception | None = None):
        from services.payments.errors import ProviderRateLimitedError
        self._reads = reads or {}
        self._raise_on = raise_on
        self._exc = exc or ProviderRateLimitedError("429", retry_after=60)
        self.calls: list[str] = []

    async def syriatel_balance_for(self, gsm: str) -> Decimal:
        self.calls.append(gsm)
        if gsm == self._raise_on:
            raise self._exc
        return self._reads.get(gsm, Decimal("0"))


async def test_c6_sync_all_reads_each_account_paced(monkeypatch):
    """[V22-CAP] المزامنة الكاملة: نداء واحد لكل حساب عبر الواجهة
    (syriatel_balance_for) والإيقاع يُحترم بين النداءين (pacing=0 في
    الاختبار) · KV الأرصدة يُكتب لكل قراءة."""
    from services import syriatel_capacity as cap
    values = dict(_kv_world())
    await set_kv(monkeypatch, values)
    fake = _FakeProvider({"0992601782": Decimal("12345"),
                          "0992603456": Decimal("0")})
    ok, fail = await cap.sync_all_accounts(provider=fake, pacing_s=0)
    assert (ok, fail) == (4, 0)                          # كل الحسابات الأربعة
    stored = json.loads(values["tsa_syriatel_balances"])
    assert stored["0992601782"]["bal"] == "12345"
    assert stored["0992603456"]["bal"] == "0"


async def test_c6_sync_stops_on_rate_limit(monkeypatch):
    """[V22-CAP] 429 على حساب يوقف الجولة فوراً (لا نداءات بعده) — حد
    سيريتيل نداءان/دقيقة يُحترم حرفياً."""
    from services import syriatel_capacity as cap
    await set_kv(monkeypatch, _kv_world())
    fake = _FakeProvider(raise_on="0992601782")
    ok, fail = await cap.sync_all_accounts(provider=fake, pacing_s=0)
    assert fake.calls == ["0992601782"]                 # توقف فوراً
    assert ok == 0


async def test_c6_sync_stale_prioritizes_unknown(monkeypatch):
    """[V22-CAP] خطوة المهمة المجدولة: المجهول أولاً ثم الأقدم · حدّها
    حسابان لكل جولة (نداءان/دقيقة)."""
    from services import syriatel_capacity as cap
    await set_kv(monkeypatch, _kv_world())
    fake = _FakeProvider()
    ok, fail = await cap.sync_stale_accounts(provider=fake, limit=2)
    assert ok == 2
    # 0992608888 (مجهول) أولاً ثم الأقدم قراءةً — لا الرئيسي (الأحدث ليس
    # الأقدم إلا بالتساوي؛ الترتيب: مجهول ثم أقدم طابع)
    assert fake.calls[0] == "0992608888"
    assert set(fake.calls[1:]) <= {"0992601782", "0992603456", "0992607777"}


# ══ C-7: تعادل i18n ════════════════════════════════════════════════════════

def test_c7_new_keys_parity_ar_en():
    """[V22-CAP] كل المفاتيح الجديدة موجودة بالعربية والإنجليزية معاً
    (بوابة check_i18n نفسها تُغلق بدونها)."""
    import json
    from pathlib import Path
    locales = Path("utils/locales")
    ar = json.loads((locales / "ar.json").read_text(encoding="utf-8"))
    en = json.loads((locales / "en.json").read_text(encoding="utf-8"))
    keys = [
        "tsa_dep_code_state_full", "tsa_dep_code_state_near",
        "tsa_dep_code_state_ok", "tsa_dep_all_full_note",
        "tsa_dep_single_full_note", "tsa_dep_single_near_note",
        "tsaadm_accounts_title", "tsaadm_accounts_privacy_line",
        "tsaadm_acc_age", "tsaadm_acc_bal_line",
        "tsaadm_acc_cap_default_line", "tsaadm_acc_cap_invalid",
        "tsaadm_acc_cap_prompt", "tsaadm_acc_cap_saved",
        "tsaadm_acc_edit_prompt", "tsaadm_acc_edit_saved",
        "tsaadm_acc_footer", "tsaadm_acc_own_cap_line",
        "tsaadm_acc_own_cap_unlimited", "tsaadm_acc_preview_footer",
        "tsaadm_acc_preview_title", "tsaadm_acc_state_full",
        "tsaadm_acc_state_near", "tsaadm_acc_state_ok",
        "tsaadm_acc_state_unknown", "tsaadm_acc_state_unlimited",
        "tsaadm_acc_sync_running_toast", "tsaadm_acc_sync_toast",
        "tsaadm_acc_codes_now_one", "tsaadm_acc_codes_now_two",
        "tsaadm_acc_codes_now_multi",
        "btn_tsa_acc_sync", "btn_tsa_acc_preview", "btn_tsa_acc_cap",
        "btn_tsa_acc_edit", "btn_tsa_acc_edit_primary",
    ]
    for key in keys:
        assert key in ar, f"مفقود بالعربية: {key}"
        assert key in en, f"missing in English: {key}"
