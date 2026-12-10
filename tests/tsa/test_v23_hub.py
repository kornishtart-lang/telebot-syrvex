"""tests/tsa/test_v23_hub.py — [V23-HUB] لوحة حسابات سيريتيل كاش الموحّدة.

شرح المالك الحاكم (2026-12-10 — «هذا النظام ضعيف جداً وغير متطور مقارنة
ببوت النوفا خصوصاً لوحة الأدمن التي بدأت تصبح عشوائية وملبكة في سريتيل
كاش» + «اضافة رقم حساب في بوتي معقدة... واجهة غريبة» + «في المتجر يظهر
ارقامي الحقيقة كأمثلة وتعليمات افتراضية»):

  * G-1 (جذر التسريب): لا رقم/كود حقيقي للمالك (0992601782 · 00293687)
    في **أي** نص من نصوص البوت — الأمثلة صيغ عامة حصراً.
  * G-2 (الملاحة): provider:syriatel وsetup_syriatel وزر الوجهات تفتح
    كلها لوحة الحسابات — لا مطالبة FSM رقم→كود بعد الآن · زر رجوع
    اللوحة يعيد للبوابة.
  * G-3 (أول حساب = الرئيسي): «الرقم • الكود» على متجر فارغ يعيّن
    الرئيسي مباشرة (KV gsm+code) والإضافيون فارغون (نمط Store Pro).
  * G-4 (تحديث الرئيسي): إعادة رقم الرئيسي بكود جديد تحدّثه ولا تكرّره
    في الإضافيين.
  * G-5 (استبدال الرئيسي كاملاً): «رقم • كود • سقف» من تحرير الرئيسي
    يستبدل الثلاثة معاً.
  * G-6 (توست الانتقال): setup_syriatel القديم يجيب بتوست يشرح أن
    الإدارة انتقلت للوحة الحسابات (زر عابر من رسالة قديمة لا يموت 404).

العدة: نمط test_v22_capacity.py الحرفي (FakeCb/FakeMsg/FakeState +
patch_settings_store) — بلا شبكة إطلاقاً.
"""
from __future__ import annotations

import json

from database.constants import UserRole
from database.models import User


async def set_kv(monkeypatch, values: dict):
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, values)


def make_admin(uid: int = 991):
    return User(telegram_id=uid, username="adm", language="ar",
                role=UserRole.ADMIN, balance=0)


class FakeCb:
    def __init__(self, data: str):
        self.data = data
        self.answered: list[str] = []
        from unittest.mock import AsyncMock, MagicMock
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
        from unittest.mock import AsyncMock, MagicMock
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


# ══ G-1: لا أرقام حقيقية في أي نص (جذر بلاغ «أرقامي كأمثلة») ═════════════

def test_g1_no_real_credentials_in_any_text():
    """[V23-G1 — بلاغ المالك «في المتجر يظهر ارقامي الحقيقة كأمثلة
    وتعليمات افتراضية»] الرقم الحقيقي وكود المالك (0992601782 ·
    00293687) لا يجوز أن يظهر في أي قيمة i18n — العربية أو الإنجليزية،
    شاشات الزبون أو الأدمن: الأمثلة صيغ عامة (09XXXXXXXX • 00XXXXXX)."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    for lang in ("ar", "en"):
        data = json.loads(
            (root / "utils" / "locales" / f"{lang}.json").read_text(
                encoding="utf-8"))
        leaked = [k for k, v in data.items()
                  if "0992601782" in str(v) or "00293687" in str(v)]
        assert not leaked, f"{lang}: أرقام حقيقية في {leaked}"


# ══ G-2: الملاحة — لوحة واحدة لكل سيريتيل، لا مطالبة FSM ═══════════════

async def test_g2_provider_syriatel_opens_hub(monkeypatch):
    """provider:syriatel يفتح اللوحة الموحّدة: وجهة داخلية + أزرار
    الإضافة/التفعيل/المزامنة/المعاينة + رجوع للبوابة — ولا زر ضبط
    يقفز لمطالبة نصية."""
    from modules.admin.handlers import admin_pay_setup
    from utils.callback_factories import TsaAdminCallback
    await set_kv(monkeypatch, {"tsa_syriatel_gsm": "0992601782",
                               "tsa_syriatel_cash_code": "11336699"})
    cb = FakeCb("tsaadm:provider:syriatel")
    await admin_pay_setup.tsa_provider_screen(
        cb, TsaAdminCallback(action="provider", value="syriatel"),
        make_admin(), None)
    text = cb.message.edit_text.await_args.args[0]
    kb = cb.message.edit_text.await_args.kwargs["reply_markup"]
    cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
    assert "الحسابات والأرصدة" in text            # عنوان اللوحة
    assert "11336699" in text                      # الكود معروض
    assert any(c.startswith("tsaadm:acc_add") for c in cbs)
    assert any(c.startswith("tsaadm:toggle_syriatel") for c in cbs)
    assert any(c.startswith("tsaadm:main") for c in cbs)      # رجوع → البوابة
    assert not any("setup_syriatel" in c for c in cbs)       # لا مطالبة FSM


async def test_g2_setup_syriatel_redirects_no_fsm(monkeypatch):
    """زر «ضبط سيريتيل» العابر (رسائل قديمة) يفتح اللوحة بلا أي حالة FSM —
    جذر بلاغ «فورا تظهر واجهة غريبة» (مطالبة رقم نصية)."""
    from modules.admin.handlers import admin_pay_setup
    from utils.callback_factories import TsaAdminCallback
    await set_kv(monkeypatch, {})
    cb = FakeCb("tsaadm:setup_syriatel")
    st = FakeState()
    await admin_pay_setup.tsa_setup_prompt(
        cb, TsaAdminCallback(action="setup_syriatel"), make_admin(), st)
    assert st.states == []                        # لا حالة FSM إطلاقاً
    text = cb.message.edit_text.await_args.args[0]
    assert "الحسابات والأرصدة" in text            # اللوحة نفسها
    assert any("انتقلت" in t for t in cb.answered)  # توست الانتقال


async def test_g2_destinations_screen_points_to_hub(monkeypatch):
    """شاشة الوجهات: زر سيريتيل = لوحة الحسابات (لا setup_syriatel) —
    وأزرار الشام لم تُمسّ."""
    from modules.admin.handlers import admin_pay_provider
    from utils.callback_factories import TsaAdminCallback
    await set_kv(monkeypatch, {})
    cb = FakeCb("tsaadm:destinations")
    await admin_pay_provider.destinations_screen(
        cb, TsaAdminCallback(action="destinations"), make_admin())
    kb = cb.message.edit_text.await_args.kwargs["reply_markup"]
    cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
    assert any(c.startswith("tsaadm:accounts") for c in cbs)   # [V23] → اللوحة
    assert any("setup_sham" in c for c in cbs)                 # شام كما كان
    assert not any("setup_syriatel" in c for c in cbs)         # سيريتيل بلا FSM


# ══ G-3: أول حساب = الرئيسي (نمط Store Pro المرجعي) ═══════════════════════

async def test_g3_first_account_becomes_primary(monkeypatch):
    """متجر فارغ + «الرقم • الكود» → الحساب الرئيسي يعمل فوراً (KV gsm +
    code · الإضافيون فارغون · رسالة «الحساب الرئيسي») — لا مسار ضبط منفصل."""
    from modules.admin.handlers import admin_pay_accounts as ap
    await set_kv(monkeypatch, {})
    msg = FakeMsg("0993355777 • 55667788")
    await ap.tsa_accounts_gsm_save(msg, FakeState(), make_admin())
    args = " ".join(str(c.args[0]) for c in msg.answer.await_args_list)
    assert "الحساب الرئيسي" in args


async def test_g3_first_account_kv_world(monkeypatch):
    """نفس الجذر بالقيم: KV gsm/code مضبوطان والإضافيون [] (لا صف مكرر
    كان يخلقه المسار القديم — أول حساب كان يذهب للإضافيين خطأً)."""
    from modules.admin.handlers import admin_pay_accounts as ap
    values: dict = {}
    await set_kv(monkeypatch, values)
    msg = FakeMsg("0993355777 • 55667788 • 12000")
    await ap.tsa_accounts_gsm_save(msg, FakeState(), make_admin())
    assert values["tsa_syriatel_gsm"] == "0993355777"
    assert values["tsa_syriatel_cash_code"] == "55667788"
    assert values["tsa_syriatel_primary_cap"] == "12000"
    assert json.loads(values.get("tsa_syriatel_accounts", "[]")) == []


# ══ G-4: تحديث الرئيسي برقمه (لا تكرار في الإضافيين) ═════════════════════

async def test_g4_primary_update_via_add_no_duplicate(monkeypatch):
    """إعادة رقم الرئيسي بكود/سقف جديدين → تحديث الرئيسي فقط؛ الإضافيون
    بلا صف مكرر بذات الرقم (تنظيف الحالة التاريخية إن وُجدت)."""
    from modules.admin.handlers import admin_pay_accounts as ap
    values = {"tsa_syriatel_gsm": "0992601782",
              "tsa_syriatel_cash_code": "OLDCODE1",
              "tsa_syriatel_accounts": json.dumps(
                  [{"gsm": "0992601782", "code": "DUPOLD"}])}
    await set_kv(monkeypatch, values)
    msg = FakeMsg("0992601782 • NEWCODE9 • 15000")
    await ap.tsa_accounts_gsm_save(msg, FakeState(), make_admin())
    assert values["tsa_syriatel_cash_code"] == "NEWCODE9"
    assert values["tsa_syriatel_primary_cap"] == "15000"
    assert json.loads(values["tsa_syriatel_accounts"]) == []   # لا تكرار
    args = " ".join(str(c.args[0]) for c in msg.answer.await_args_list)
    assert "حُدِّث الحساب الرئيسي" in args


async def test_g4_extra_account_still_works(monkeypatch):
    """رقم مختلف عن الرئيسي → حساب إضافي كما كان (عقد V22-C5 محفوظ)."""
    from modules.admin.handlers import admin_pay_accounts as ap
    values = {"tsa_syriatel_gsm": "0992601782",
              "tsa_syriatel_cash_code": "11336699"}
    await set_kv(monkeypatch, values)
    msg = FakeMsg("0995556677 • 99887766")
    await ap.tsa_accounts_gsm_save(msg, FakeState(), make_admin())
    stored = json.loads(values["tsa_syriatel_accounts"])
    assert stored == [{"gsm": "0995556677", "code": "99887766"}]


# ══ G-5: استبدال الرئيسي كاملاً من التحرير ════════════════════════════════

async def test_g5_edit_primary_full_replace(monkeypatch):
    """تحرير الرئيسي بـ«رقم • كود • سقف» يستبدل الحساب كاملاً — الطريق
    القانوني الوحيد لتغيير رقم الرئيسي بعد تقاعد مطالبة الضبط."""
    from modules.admin.handlers import admin_pay_accounts as ap
    values = {"tsa_syriatel_gsm": "0992601782",
              "tsa_syriatel_cash_code": "11336699"}
    await set_kv(monkeypatch, values)
    st = FakeState({"acc_edit_idx": 0})
    await ap.tsa_accounts_edit_save(
        FakeMsg("0993355777 • 55667788 • 12000"), st, make_admin())
    assert values["tsa_syriatel_gsm"] == "0993355777"
    assert values["tsa_syriatel_cash_code"] == "55667788"
    assert values["tsa_syriatel_primary_cap"] == "12000"


async def test_g5_edit_primary_code_cap_only_unchanged_contract(monkeypatch):
    """«كود • سقف» من تحرير الرئيسي كما كان حرفياً (عقد V22-C5): الرقم
    لا يتغير — التمييز بصيغة الرقم (09XXXXXXXX) حصراً."""
    from modules.admin.handlers import admin_pay_accounts as ap
    values = {"tsa_syriatel_gsm": "0992601782",
              "tsa_syriatel_cash_code": "11336699"}
    await set_kv(monkeypatch, values)
    st = FakeState({"acc_edit_idx": 0})
    await ap.tsa_accounts_edit_save(
        FakeMsg("11223344 • 5000"), st, make_admin())
    assert values["tsa_syriatel_gsm"] == "0992601782"       # الرقم لم يُمسّ
    assert values["tsa_syriatel_cash_code"] == "11223344"
    assert values["tsa_syriatel_primary_cap"] == "5000"


# ══ G-6: زر التفعيل يعيد رسم اللوحة (لا شاشة مزوّد وسيطة) ═════════════════

async def test_g6_toggle_redraws_hub(monkeypatch):
    """تفعيل/تعطيل سيريتيل من اللوحة يعيد رسم اللوحة نفسها (التحويل
    الداخلي شفاف — عقد V23-HUB)."""
    from modules.admin.handlers import admin_pay_setup
    from utils.callback_factories import TsaAdminCallback
    await set_kv(monkeypatch, {"tsa_syriatel_gsm": "0992601782",
                               "tsa_syriatel_cash_code": "11336699"})
    cb = FakeCb("tsaadm:toggle_syriatel")
    await admin_pay_setup.tsa_toggle_syriatel(
        cb, TsaAdminCallback(action="toggle_syriatel"), make_admin(), None)
    text = cb.message.edit_text.await_args.args[0]
    assert "الحسابات والأرصدة" in text


# ══ G-7: وسم «سقف خاص» عند سقف فعلي حصراً (تشويش لوحة V22) ═══════════════

async def test_g7_own_cap_marker_only_when_real(monkeypatch):
    """[بلاغ «اللوحة عشوائية وملبكة»] حساب إضافي بلا سقف خاص لا يُوسم
    «سقف خاص» (كان يوسم بسقف المتجر الافتراضي 15,000 كاذباً في V22) —
    الوسم يظهر عند سقف خاص فعلي فقط (قيمة موجبة أو 0 تجاري)."""
    from modules.admin.handlers import admin_pay_accounts as ap
    accounts = [{"gsm": "0992222222", "code": "00112233"},          # بلا سقف خاص
                {"gsm": "0993333333", "code": "00445566", "cap": 0},
                {"gsm": "0994444444", "code": "00778899",
                 "cap": 20000}]
    await set_kv(monkeypatch, {
        "tsa_syriatel_gsm": "0991111111",
        "tsa_syriatel_cash_code": "00998877",
        "tsa_syriatel_accounts": json.dumps(accounts)})
    text, _kb = await ap._ops_screen_payload("ar")
    lines = text.split("\n")
    acc1 = next(ln for ln in lines if "00112233" in ln)
    idx1 = lines.index(acc1)
    acc3 = next(ln for ln in lines if "00778899" in ln)
    idx3 = lines.index(acc3)
    # حساب 1: لا سطر «سقف خاص» يليه (سقف المتجر الافتراضي يظهر أسفل اللوحة)
    assert "سقف خاص" not in lines[idx1 + 1]
    # حساب 2 (cap=0) وحساب 3 (cap=20000): وسم سقف خاص صادق
    assert "بلا سقف (تجاري)" in "\n".join(
        lines[lines.index(next(ln for ln in lines if "00445566" in ln)):
              lines.index(next(ln for ln in lines if "00778899" in ln))])
    assert "سقف خاص: 20,000" in "\n".join(lines[idx3:idx3 + 3])
