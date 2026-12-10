"""tests/tsa/test_v12_payment_hub.py — [V12-PAYMENT-HUB] بوابة الدفع الموحّدة.

بلاغ المالك الحرفي (2026-12-04): «حتى لو فعّلت الشحن التلقائي وأضفت كود
سريتيل كاش لا يوجد شحن تلقائي للطريقة» + «الدفع معقد جدا: طرق الدفع في
الإعدادات والدفع التلقائي لوحة أخرى بآلاف الأزرار — يجب كل الدفع في مكان
واحد». العقود المثبَّتة هنا:
  1. المقياس الواحد: auto_journey_blockers == أصل is_auto_journey_ready
     (التوجيه/الشارة/المصفوفة/الإرشاد يقرؤون الشيء نفسه — قبله كان
     تشخيص اللوحة يقيس tsa_syriatel_gsm الرئيسي حصراً فيكذب «جاهز»).
  2. مصفوفة البوابة: جاهز/غير مفعّل (بلا ضجيج نواقص)/معطّل مع النواقص
     المسمّاة — بمقياس التوجيه نفسه حرفياً.
  3. كل الدفع في البوابة: صف الطرق (adm_paym) + باب الإعدادات يقود
     للبوابة نفسها (admin_menu:tsa) + الطوابير الثلاثة بقائمة واحدة.
  4. إرشاد إضافة/تحرير الطريقة: مزوّد ناقص → رسالة فورية تسمّي النواقص
     بأزرار إكمالها (لا مفاجأة «الشحن التلقائي غير متاح» من جهة الزبون).
  5. الإدخال الموحّد للحساب: «الرقم • الكود» برسالة واحدة (المسار
     التسلسلي القائم يعمل كما هو).
"""
from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

from database.constants import UserRole
from database.models import User
from modules.admin.handlers import admin_pay
from services.tsa_client import SETTINGS_KEY_TSA_API_KEY
from utils.security import encrypt_value


def make_admin(role: str = UserRole.SUPER_ADMIN) -> User:
    return User(telegram_id=777, username="adm", role=role, balance=0)


class FakeCb:
    def __init__(self, data: str):
        self.data = data
        self.answered: list[str] = []
        self.bot = MagicMock()
        self.message = MagicMock()
        self.message.edit_text = AsyncMock()
        self.message.answer = AsyncMock()

    async def answer(self, text=None, show_alert=False):
        self.answered.append(text or "")


def parse_kb(cb: FakeCb):
    markup = cb.message.edit_text.await_args.kwargs.get("reply_markup")
    if markup is None:
        return []
    return [(b.text, b.callback_data)
            for row in markup.inline_keyboard for b in row]


async def set_kv(monkeypatch, values: dict):
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, values)


# ── 1: المقياس الواحد — blockers هي أصل الجاهزية حرفياً ────────────────────

async def test_1_blockers_are_the_single_measure(monkeypatch):
    from services import deposit_auto_service as das
    from services.deposit_readiness import auto_journey_blockers
    monkeypatch.delenv("TSA_API_KEY", raising=False)
    combos = [
        {},
        {"tsa_auto_deposit_enabled": "true", "tsa_syriatel_enabled": "true"},
        {"tsa_auto_deposit_enabled": "true", "tsa_sham_enabled": "true"},
        {"tsa_auto_deposit_enabled": "true", "tsa_syriatel_enabled": "true",
         "tsa_syriatel_gsm": "0992601782"},
        {"tsa_auto_deposit_enabled": "true", "tsa_syriatel_enabled": "true",
         "tsa_syriatel_gsm": "0992601782",
         "tsa_syriatel_cash_code": "00293687"},
        {"tsa_auto_deposit_enabled": "true", "tsa_syriatel_enabled": "true",
         "tsa_syriatel_accounts": json.dumps(
             [{"gsm": "0991112223", "code": "7788"}])},
        {"tsa_auto_paused": "true", "tsa_auto_deposit_enabled": "true",
         "tsa_syriatel_enabled": "true", "tsa_syriatel_gsm": "0992601782",
         "tsa_syriatel_cash_code": "00293687"},
    ]
    for values in combos:
        await set_kv(monkeypatch, dict(values))
        for provider in ("tsa_sham", "tsa_syriatel", "tsa_crypto"):
            blockers = await auto_journey_blockers(provider)
            ready = await das.is_auto_journey_ready(provider)
            assert ready == (not blockers), f"اختلاف المقياس: {values} {provider}"
            # المفتاح الغائب عائق لشام/سيريتيل (رحلة بلا مفتاح تموت عند التحقق)
            if provider in ("tsa_sham", "tsa_syriatel"):
                assert ("tsaadm_diag_key_missing" in blockers
                        or not ready or blockers == ["tsaadm_diag_key_missing"])


async def test_1b_account_extras_count_in_blockers(monkeypatch):
    """[جذر بلاغ المالك] الحساب الإضافي المكتمل يغني عن الرئيسي — المقياس
    القديم للوحة كان يفحص الرئيسي حصراً فيقول ناقص بينما الرحلة جاهزة."""
    from services.deposit_readiness import auto_journey_blockers
    monkeypatch.setenv("TSA_API_KEY", "tsa-key-for-test")
    await set_kv(monkeypatch, {
        "tsa_auto_deposit_enabled": "true", "tsa_syriatel_enabled": "true",
        "tsa_auto_paused": "false",
        "tsa_syriatel_accounts": json.dumps(
            [{"gsm": "0992601782", "code": "00293687"}])})
    assert await auto_journey_blockers("tsa_syriatel") == []


# ── 2: مصفوفة البوابة — جاهز/غير مفعّل بلا ضجيج/معطّل بالنواقص ─────────────

async def test_2_matrix_blocked_names_exact_items(monkeypatch):
    """مزوّد مفعّل العلم لكنه ناقص → النواقص المسمّاة حرفياً في المصفوفة
    (مفتاح/حساب) — لا «غير مهيأ» الصامتة القديمة."""
    monkeypatch.delenv("TSA_API_KEY", raising=False)
    await set_kv(monkeypatch, {"tsa_auto_deposit_enabled": "true",
                               "tsa_syriatel_enabled": "true"})
    cb = FakeCb("tsaadm:main")
    await admin_pay.tsa_admin_main(cb, make_admin())
    text = cb.message.edit_text.await_args.args[0]
    assert "رقم سيريتيل" in text
    assert "مفتاح TSA" in text
    buttons = [t for t, _ in parse_kb(cb)]
    assert any("❌" in t and "سيريتيل" in t for t in buttons)


async def test_3_matrix_ready_line(monkeypatch):
    """ضبط كامل → 🟢 «التلقائي يعمل فوراً» بمقياس التوجية نفسه."""
    monkeypatch.setenv("TSA_API_KEY", "tsa-key-for-test")
    await set_kv(monkeypatch, {
        "tsa_auto_deposit_enabled": "true", "tsa_syriatel_enabled": "true",
        "tsa_auto_paused": "false",
        "tsa_syriatel_gsm": "0992601782",
        "tsa_syriatel_cash_code": "00293687"})
    cb = FakeCb("tsaadm:main")
    await admin_pay.tsa_admin_main(cb, make_admin())
    text = cb.message.edit_text.await_args.args[0]
    assert "التلقائي يعمل فوراً" in text
    buttons = [t for t, _ in parse_kb(cb)]
    assert any("🟢" in t and "سيريتيل" in t for t in buttons)


async def test_4_matrix_disabled_means_no_noise(monkeypatch):
    """قاتل الضجيج: مزوّد غير مفعّل عمداً ⏸ بلا سرد نواقصه (بلاغ المالك:
    بانر «عنوان شام كاش» كان يظهر لمن يستخدم سيريتيل حصراً)."""
    monkeypatch.setenv("TSA_API_KEY", "tsa-key-for-test")
    await set_kv(monkeypatch, {"tsa_auto_deposit_enabled": "true"})
    cb = FakeCb("tsaadm:main")
    await admin_pay.tsa_admin_main(cb, make_admin())
    text = cb.message.edit_text.await_args.args[0]
    assert "عنوان شام كاش" not in text        # لا نواقص لمزوّد لا يستخدمه
    assert "غير مفعّل" in text


# ── 3: كل الدفع في البوابة — الطرق + باب الإعدادات + الطوابير الدمج ───────

async def test_5_hub_rows_methods_queues_no_bloat(monkeypatch):
    """صف 📋 طرق الدفع داخل البوابة + الطوابير بقائمة واحدة + صف تحديث
    الأرصدة المستقل أُزيل (التحديث داخل شاشة الأرصدة) — تقليص الأزرار."""
    await set_kv(monkeypatch, {})
    cb = FakeCb("tsaadm:main")
    await admin_pay.tsa_admin_main(cb, make_admin())
    callbacks = [c for _, c in parse_kb(cb)]
    # [V18.1/F6-1 — تحديث التوقع بإسناد إعادة الهيكلة المأمورة في خطة
    # V18.1 (F6-2)، ليس تمريراً لفشل] الطرق والمفاتيح انتقلا من البوابة
    # إلى شاشة «⚙️ إعدادات الدفع» الفرعية (7 صفوف بدل 16 — شكوى ميدانية 6)
    assert "adm_paym" not in callbacks          # الطرق صارت في الإعدادات
    assert any("tsaadm:settings" in c for c in callbacks)  # باب الإعدادات
    assert any("queues" in c for c in callbacks)
    assert any("tsaadm:balances" in c for c in callbacks)
    assert not any("refresh_bal" in c for c in callbacks)   # دُمج داخل الأرصدة
    assert not any("pending" in c for c in callbacks)       # دُمج في الطوابير
    assert not any(":wd" in c for c in callbacks)
    # والشاشة الفرعية تفتح الطرق والمفاتيح
    from utils.callback_factories import TsaAdminCallback
    cb2 = FakeCb("tsaadm:settings")
    await admin_pay.pay_settings_screen(
        cb2, TsaAdminCallback(action="settings"), make_admin(), None)
    sub = [c for _, c in parse_kb(cb2)]
    assert "adm_paym" in sub                   # الطرق داخل الإعدادات
    assert any("tsaadm:keys" in c for c in sub)  # المفاتيح داخل الإعدادات


async def test_5b_queues_menu_lists_two_queues(monkeypatch):
    """قائمة الطوابير تفتح الاثنين القائمة (معلقة/تحقق) بلا تغيير سلوكي
    في شاشاتها. [V18/PHASE_1/O-1] طابور السحب الثالث حُذف مع الميزة."""
    from utils.callback_factories import TsaAdminCallback
    from modules.admin.handlers import admin_pay as mod
    await set_kv(monkeypatch, {})
    cb = FakeCb("tsaadm:queues")
    await mod.tsa_queues_menu(
        cb, TsaAdminCallback(action="queues"), make_admin())
    callbacks = [c for _, c in parse_kb(cb)]
    assert any("tsaadm:pending" in c for c in callbacks)
    assert any("tsaadm:review" in c for c in callbacks)
    assert not any("tsaadm:wd" in c for c in callbacks)  # حُذف مع السحب
    assert any("tsaadm:main" in c for c in callbacks)


async def test_6_settings_row_points_to_hub():
    """باب الإعدادات يقود إلى البوابة نفسها (admin_menu:tsa) — بابان
    ووجهة واحدة (طلب المالك: «كل الدفع في مكان واحد»)."""
    from modules.admin.handlers.admin_settings import _admin_settings_keyboard
    kb = _admin_settings_keyboard("ar", make_admin()).as_markup()
    flat = [b.callback_data for row in kb.inline_keyboard for b in row]
    assert any("admin_menu:tsa" in c for c in flat)   # الصيغة المرصوفة بلاحقة فهرس


# ── 4: إرشاد إضافة الطريقة — لا مفاجأة من جهة الزبون ────────────────────────

class _State:
    def __init__(self, data):
        self._data = dict(data)
        self.states: list = []

    async def get_data(self):
        return self._data

    async def clear(self):
        self._data = {}

    async def set_state(self, st):
        self.states.append(st)

    async def update_data(self, **kw):
        self._data.update(kw)




def _agg_screen_cb():
    """كولباك بمواصفات CallbackQuery الحقيقية — بوابة isinstance في
    _display_payment_methods_list (edit_message=True) تقبلها (عدة V20-P6)."""
    from aiogram import types as _aiogram_types
    from unittest.mock import MagicMock
    cb = MagicMock(spec=_aiogram_types.CallbackQuery)
    cb.data = "adm_paym"
    cb.message = MagicMock()
    cb.message.edit_text = AsyncMock()
    return cb


async def test_7_method_add_followup_names_missing(monkeypatch):
    """إضافة طريقة سيريتيل مع مزوّد ناقص → النواقص مسمّاة أمام الأدمن.

    [V20-P6/O-8 · D-8 — تحديث التوقع بإسناد حذف مسار اختيار النوع، لا
    تمرير فشل]: إرشاد الجاهزية (رسالة متابعة بعد admin_add_pay_code —
    المسار حُذف نهائياً) صار **ضمنياً في الشاشة المجمَّعة**: حالة كل قدرة
    بمقياس deposit_readiness نفسه تُعرض في نص الشاشة من أول فتح — جذر
    بلاغ المالك قائم (أول إحاطة كانت تصل من رسالة الزبون «الشحن
    التلقائي غير متاح»)."""
    import handlers.payments  # noqa: F401 — الأب أولاً (استيراد دائري معروف)
    from handlers import payments as pay_mod
    monkeypatch.delenv("TSA_API_KEY", raising=False)
    await set_kv(monkeypatch, {})

    async def _no_methods(only_active=False):
        return []
    monkeypatch.setattr(pay_mod.payment_service, "get_all_payment_methods",
                        staticmethod(_no_methods))
    cb = _agg_screen_cb()
    await pay_mod._display_payment_methods_list(cb, make_admin(),
                                               edit_message=True)
    text = cb.message.edit_text.await_args.args[0]
    assert "نواقص" in text                        # مفردات الشاشة المجمَّعة (apa_not_ready)
    assert "مفتاح TSA" in text                    # النواقص مسمّاة (نفس المقياس)
    markup = cb.message.edit_text.await_args.kwargs["reply_markup"]
    buttons = [b.callback_data
               for row in markup.inline_keyboard for b in row]
    assert any("provider:syriatel" in c for c in buttons)   # شاشة المزوّد للاكمال
    assert any("provider:sham" in c for c in buttons)
    assert any("keys" in c for c in buttons)       # USDT → مفاتيح


async def test_8_method_add_followup_ready(monkeypatch):
    """ضبط مكتمل → الشاشة المجمَّعة تقول «جاهزة ⚡» بلا نواقص.

    [V20-P6/O-8 · D-8 — تحديث التوقع بإسناد حذف مسار اختيار النوع]: نفس
    عقد الجاهزية (المقياس الواحد) يُقرأ الآن من نص الشاشة المجمَّعة."""
    import handlers.payments  # noqa: F401 — الأب أولاً (استيراد دائري معروف)
    from handlers import payments as pay_mod
    monkeypatch.setenv("TSA_API_KEY", "tsa-key-for-test")
    await set_kv(monkeypatch, {
        "tsa_auto_deposit_enabled": "true", "tsa_syriatel_enabled": "true",
        "tsa_auto_paused": "false",
        "tsa_syriatel_gsm": "0992601782",
        "tsa_syriatel_cash_code": "00293687"})

    async def _no_methods(only_active=False):
        return []
    monkeypatch.setattr(pay_mod.payment_service, "get_all_payment_methods",
                        staticmethod(_no_methods))
    cb = _agg_screen_cb()
    await pay_mod._display_payment_methods_list(cb, make_admin(),
                                               edit_message=True)
    text = cb.message.edit_text.await_args.args[0]
    assert "جاهزة ⚡" in text and "ينقص" not in text


async def test_8b_method_manual_code_no_followup(monkeypatch):
    """الطرق اليدوية (بلا كود) بلا إرشاد جاهزية — عقد R13 كما هو.

    [V20-P6/O-8 · D-8 — تحديث التوقع بإسناد حذف مسار اختيار النوع]: صف
    اليدوية في الشاشة المجمَّعة يظهر بلا «جاهزة/ينقص» (الجاهزية عقد
    القدرات التلقائية حصراً)."""
    import handlers.payments  # noqa: F401 — الأب أولاً (استيراد دائري معروف)
    from handlers import payments as pay_mod
    from types import SimpleNamespace
    await set_kv(monkeypatch, {})

    manual = SimpleNamespace(
        id=6, name="حوالة يدوية", code=None, is_active=True,
        description_ar="", description_en="")

    async def _manual_only(only_active=False):
        return [manual]
    monkeypatch.setattr(pay_mod.payment_service, "get_all_payment_methods",
                        staticmethod(_manual_only))
    cb = _agg_screen_cb()
    await pay_mod._display_payment_methods_list(cb, make_admin(),
                                               edit_message=True)
    text = cb.message.edit_text.await_args.args[0]
    manual_line = next(ln for ln in text.split("\n") if "حوالة يدوية" in ln)
    assert manual_line.startswith("✅")           # صف اليدوية كما كان
    # لا إرشاد جاهزية على صف اليدوية نفسه (عقد القدرات حصراً — R13)
    assert "نواقص" not in manual_line and "جاهزة" not in manual_line


# ── 5: الإدخال الموحّد للحساب — «الرقم • الكود» برسالة واحدة ──────────────────

class _Msg:
    def __init__(self, text):
        self.text = text
        self.answer = AsyncMock()


async def test_9_account_combined_single_message(monkeypatch):
    """«0992601782 • 00293687» برسالة واحدة → الحساب يعمل فوراً (يفك
    التباس المالك: أدخل القيمتين متبادلتين في الخطوتين).

    [V23-HUB — تحديث التوقع بإسناد قرار المالك 2026-12-10 «أول حساب
    يصبح الرئيسي تلقائياً»]: العالم هنا بلا رئيسي — الحساب الأول يُحفظ
    **رئيسياً** (KV gsm + code) لا في قائمة الإضافيين، ورسالة التأكيد
    تحمل «الحساب الرئيسي» (نمط Store Pro المرجعي)."""
    import modules.admin.handlers.admin_pay_setup  # noqa: F401 — الأب أولاً
    from modules.admin.handlers import admin_pay_accounts as acc
    values: dict = {}
    await set_kv(monkeypatch, values)
    state = _State({"acc": None})
    msg = _Msg("0992601782 • 00293687")
    await acc.tsa_accounts_gsm_save(msg, state, make_admin())
    assert values["tsa_syriatel_gsm"] == "0992601782"     # [V23] رئيسي لا إضافي
    assert values["tsa_syriatel_cash_code"] == "00293687"
    assert json.loads(values.get("tsa_syriatel_accounts", "[]")) == []
    args = " ".join(str(c.args[0]) for c in msg.answer.await_args_list)
    assert "الحساب الرئيسي" in args


async def test_9b_account_single_number_still_two_steps(monkeypatch):
    """رقم وحيد صحيح → المسار التسلسلي القائم (يطلب الكود) — توافق خلفي."""
    import modules.admin.handlers.admin_pay_setup  # noqa: F401 — الأب أولاً
    from modules.admin.handlers import admin_pay_accounts as acc
    from modules.admin.handlers.admin_pay_setup import TsaSetupState
    values: dict = {}
    await set_kv(monkeypatch, values)
    state = _State({})
    msg = _Msg("0992601782")
    await acc.tsa_accounts_gsm_save(msg, state, make_admin())
    assert state._data.get("acc_gsm") == "0992601782"
    assert state.states == [TsaSetupState.waiting_acc_code]
    args = " ".join(str(c.args[0]) for c in msg.answer.await_args_list)
    assert "كود" in args
    # الحساب لم يُحفظ بعد (ينتظر الكود)
    assert "tsa_syriatel_accounts" not in values


async def test_9c_account_swapped_input_rejected(monkeypatch):
    """بلاغ المالك حرفياً: أرسل الكود مكان الرقم («00293687») → رفض صريح
    (لم يكن يتقدم/يتراجع غامضاً)."""
    import modules.admin.handlers.admin_pay_setup  # noqa: F401 — الأب أولاً
    from modules.admin.handlers import admin_pay_accounts as acc
    values: dict = {}
    await set_kv(monkeypatch, values)
    state = _State({})
    msg = _Msg("00293687")
    await acc.tsa_accounts_gsm_save(msg, state, make_admin())
    args = " ".join(str(c.args[0]) for c in msg.answer.await_args_list)
    assert "غير صالح" in args
    assert "tsa_syriatel_accounts" not in values


# ── 6: توفر المفاتيح — DB المشفرة أولاً ثم env (عقد واحد) ────────────────────

async def test_10_key_availability_db_first_env_fallback(monkeypatch, fernet_key):
    """مفتاح محفوظ في DB (مشفّراً) يُعد متاحاً؛ القيمة التالفة لا تُصدَق؛
    والfallback إلى env يعمل (os.getenv حيّاً — تجربة المشغّل بالملف)."""
    from services.settings_service import SettingsService
    values = {SETTINGS_KEY_TSA_API_KEY: encrypt_value("db-saved-key")}
    await set_kv(monkeypatch, values)
    monkeypatch.delenv("TSA_API_KEY", raising=False)
    assert await SettingsService.is_tsa_local_key_available() is True
    values[SETTINGS_KEY_TSA_API_KEY] = "not-a-fernet-token"
    await set_kv(monkeypatch, values)
    assert await SettingsService.is_tsa_local_key_available() is False
    await set_kv(monkeypatch, {})
    monkeypatch.setenv("TSA_API_KEY", "env-key")
    assert await SettingsService.is_tsa_local_key_available() is True
