"""tests/tsa/test_v20_clean_journey.py — [PLAN_V20 «الرحلة النظيفة»] الحراس
G-1→G-5 (واجهة رحلة الشحن عند الزبون + معاملاتي + نظافة الطابور).

كل حارس يفحص عقد خطة V20 حرفياً (المرجع: بلاغات الميدان C1→C8/A7/A8
وقرارات المالك O-1→O-9 — الجذر في جدول §1 من الخطة):
  * G-1 قائمة الطرق: ترويستان نصيتان + شارة ⚡ على زر الجاهز حقيقةً فقط
    (O-4/D-4 — بلاغا C1/C2).
  * G-2 تثبيت البطاقة على الرحلة + مصطلحات V-1 المقفلة (O-1/O-2/O-3/
    D-2/D-3 — بلاغ C3/C4).
  * G-3 بطاقة واحدة للخطأ: صفر رسائل جديدة في خطوة الرقم (O-5/D-1 —
    بلاغ C5).
  * G-4 عدّاد not_found الموحد + إغلاق 3x (O-7/D-5/D-6 — بلاغ A7).
  * G-5 تعقيم أسباب الإيداع التلقائي في «معاملاتي» (O-6/D-9 — بلاغ C6).

العدة: نمط test_v8_journey_fix.py الحرفي (FakeCb/FakeState/FakeMsg +
patch_settings_store) — بلا شبكة إطلاقاً.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from database.constants import UserRole
from database.models import User


async def set_kv(monkeypatch, values: dict):
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, values)


def make_customer(uid: int = 911):
    return User(telegram_id=uid, username="cust", language="ar",
                role=UserRole.USER, balance=0)


def make_admin(uid: int = 777):
    return User(telegram_id=uid, username="adm", language="ar",
                role=UserRole.SUPER_ADMIN, balance=0)


class FakeCb:
    def __init__(self, data: str):
        self.data = data
        self.answered: list[str] = []
        self.message = MagicMock()
        self.message.edit_text = AsyncMock()

    async def answer(self, text=None, show_alert=False):
        self.answered.append(text or "")


class FakeMsg:
    def __init__(self, text=None):
        self.text = text
        self.answer = AsyncMock()
        self.bot = MagicMock()          # بطاقة الرحلة عبر bot.edit_message_text
        self.chat = MagicMock()
        self.chat.id = 50
        self.message_id = 700


class FakeState:
    def __init__(self, data=None, st=None):
        self.data = dict(data or {})
        self._st = st
        self.states: list = []

    async def get_data(self):
        return self.data

    async def update_data(self, **kw):
        self.data.update(kw)

    async def set_state(self, st):
        self._st = st
        self.states.append(st)

    async def clear(self):
        self._st = None
        self.data = {}


class _Method:
    def __init__(self, mid, name, code):
        self.id, self.name, self.code = mid, name, code
        self.description_ar = self.description_en = ""


# ══ G-1: قائمة طرق الشحن — ترويستان نصيتان + الشارة على زر الجاهز ══════════

async def test_g1_methods_list_structure(monkeypatch):
    """[V20-P1/O-4/D-4 — بلاغا C1/C2] بنية قائمة الطرق:

    (أ) الترويستان (⚡/🧾) نصاً في رسالة الشاشة — صفر أزرار ترويسة noop
        في الكيبورد (كل صف زر في تيليغرام يبدو زر طريقة قابلاً للنقر).
    (ب) شارة ⚡ على زر الطريقة التلقائية **الجاهزة حقيقةً** فقط
        (auto_ready_ids — نفس مقياس توجيه deposit_step2) — غير الجاهزة
        ذات الكود واليدوية بلا شارة (يدوي صريح F-5 — لا وعد كاذب).
    (ج) الدليل المُعرض يطابق الشكل النهائي («الأزرار بشارة ⚡ = …»)."""
    from modules.wallet.handlers import wallet as wallet_mod

    methods = [_Method(5, "سيريتيل كاش", "syriatel_cash"),
               _Method(6, "شام كاش", "sham_cash"),
               _Method(7, "حوالة يدوية", None)]

    async def _methods(only_active=True):
        return methods
    monkeypatch.setattr(wallet_mod.payment_service, "get_all_payment_methods",
                        staticmethod(_methods))

    from services import deposit_auto_service

    async def _ready(provider):
        return provider == "tsa_syriatel"
    monkeypatch.setattr(deposit_auto_service, "is_auto_journey_ready", _ready)

    cb = FakeCb("wallet:deposit")
    await wallet_mod.deposit_step1(cb, FakeState(), make_customer())

    text = cb.message.edit_text.await_args.args[0]
    kb = cb.message.edit_text.await_args.kwargs["reply_markup"]
    texts = [b.text for row in kb.inline_keyboard for b in row]
    cbs = [b.callback_data for row in kb.inline_keyboard for b in row]

    # (أ) الترويستان نصاً — لا أزرار noop في الكيبورد (بلاغ C1 حرفياً)
    assert "dep_method_group_none" not in cbs
    assert "دفع فوري تلقائي" in text and "دفع يدوي" in text
    assert not any("دفع فوري تلقائي" in t for t in texts)
    assert not any("دفع يدوي" in t for t in texts)
    # ترتيب الترويستين في النص: ⚡ أولاً (عرف O-8 القائم)
    assert text.index("دفع فوري تلقائي") < text.index("دفع يدوي")

    # (ب) الشارة على زر الجاهز حقيقةً فقط — غير الجاهز بلا شارة (C2)
    assert "سيريتيل كاش ⚡" in texts
    assert "شام كاش" in texts and "شام كاش ⚡" not in texts
    assert "حوالة يدوية" in texts
    badged = [t for t in texts if t.endswith("⚡")]
    assert badged == ["سيريتيل كاش ⚡"]
    # الجاهز أولاً ثم غير الجاهز واليدوي — وزر الرجوع موجود
    assert texts.index("سيريتيل كاش ⚡") < texts.index("حوالة يدوية")
    assert "wallet:main" in cbs

    # (ج) الدليل يطابق الشكل النهائي (الشارة على الزر — مصطلح «أزرار»)
    assert "الأزرار بشارة" in text and "اعتماد الإدارة" in text


async def test_g1_single_group_no_orphan_header(monkeypatch):
    """[V20-P1/D-4] مجموعة واحدة فقط = ترويسة واحدة فقط (لا ترويسة يتيمة
    لمجموعة فارغة) — وطرق بلا جاهز تلقائي حصراً تحمل ترويسة اليدوي وحدها."""
    from modules.wallet.handlers import wallet as wallet_mod

    async def _methods(only_active=True):
        return [_Method(7, "حوالة يدوية", None)]
    monkeypatch.setattr(wallet_mod.payment_service, "get_all_payment_methods",
                        staticmethod(_methods))
    from services import deposit_auto_service

    async def _ready(provider):
        return False
    monkeypatch.setattr(deposit_auto_service, "is_auto_journey_ready", _ready)
    cb = FakeCb("wallet:deposit")
    await wallet_mod.deposit_step1(cb, FakeState(), make_customer())
    text = cb.message.edit_text.await_args.args[0]
    assert "دفع يدوي" in text
    # لا **ترويسة** مجموعة ⚡ (الدليل نفسه يذكر المصطلح — نفرّق بالوسم)
    assert "<b>⚡ دفع فوري تلقائي</b>" not in text   # لا ترويسة ⚡ يتيمة


async def test_g1_old_header_button_answered_gently():
    """[V20-P1/R13] زر الترويسة القديم العالق في محادثات الزبائن (عهد
    V19) يُجاب شاهد قبر بلطف — لا انهيار ولا alert مضلل (توافق خلفي)."""
    from modules.wallet.handlers import wallet as wallet_mod
    cb = FakeCb("dep_method_group_none")
    await wallet_mod._dep_method_group_header_tombstone(cb)
    assert cb.answered == [""]                 # صمت لطيف (answer بلا نص alert)


# ══ G-2: بطاقة مثبتة للرحلة + مصطلحات V-1 المقفلة (O-1/O-2/O-3) ═══════════

async def test_g2_one_pick_per_journey_same_literal_code(monkeypatch):
    """[V20-P2/D-2 · مُحدَّث V21.3/D-1] بطاقة مثبتة للرحلة: أول عرض يقرأ
    الأكواد المؤهلة ويسجّلها (tsa_codes + tsa_gsm + tsa_code) في FSM؛
    **إعادة العرض داخل نفس الرحلة** يعيد القائمة المخزّنة نفسها (لا تناوب
    داخلي). التناوب الأحادي (pick_syriatel_account) تقاعد مع عرض كل الأكواد
    — صفر استدعاءات له (عهد V21.3: الزبون يرى الكود(الأكواد) كلها)."""
    from modules.wallet.handlers import deposit_auto_intro as intro
    from services import deposit_auto_service as das

    calls = {"n": 0}

    async def _fake_pick():
        calls["n"] += 1
        return ("0992601782", "00293687")
    monkeypatch.setattr(das, "pick_syriatel_account", _fake_pick)

    from services import deposit_readiness as dr

    async def _one_account():
        return [("0992601782", "00293687")]
    monkeypatch.setattr(dr, "syriatel_eligible_accounts", _one_account)

    await set_kv(monkeypatch, {"dollar_rate": "1250000"})
    method = _Method(5, "سيريتيل كاش", "syriatel_cash")
    st = FakeState()

    cb1 = FakeCb("dep_method:5")
    await intro.show_auto_intro("tsa_syriatel", method, cb1, st, make_customer())
    first = cb1.message.edit_text.await_args.args[0]
    assert "00293687" in first and "0992601782" not in first   # الكود لا الرقم
    assert st.data["tsa_gsm"] == "0992601782"
    assert st.data["tsa_code"] == "00293687"
    assert st.data["tsa_codes"] == ["00293687"]

    # إعادة عرض **داخل نفس الرحلة** (زر تغيير المبلغ يستدعي نفس الدالة)
    cb2 = FakeCb("wallet:amount")
    await intro.show_auto_intro("tsa_syriatel", method, cb2, st, make_customer())
    second = cb2.message.edit_text.await_args.args[0]
    assert "00293687" in second
    assert calls["n"] == 0                     # التناوب تقاعد (V21.3/D-1)
    assert st.data["tsa_gsm"] == "0992601782"  # الثنائي لم يتبدل
    assert st.data["tsa_codes"] == ["00293687"]


async def test_g2_amount_change_button_reuses_stored_pair(monkeypatch):
    """[V20-P2/D-2 — عقد بوابة الخطة G-2(ب)] زر «✏️ تغيير المبلغ» يعيد
    عرض الافتتاحية **بنفس الثنائي المخزَّن** حرفياً (لا إعادة اختيار من
    دقيقة أخرى — جذر ثغرة C3: مال الزبون ذهب للبطاقة الأولى بينما
    tsa_gsm تغيّر للثانية → found=false إلى الأبد)."""
    from modules.wallet.handlers import wallet as wallet_mod
    from services import deposit_auto_service as das

    calls = {"n": 0}

    async def _fake_pick():
        calls["n"] += 1
        return ("0955112233", "99887766")     # بطاقة «أخرى» لو استُدعي
    monkeypatch.setattr(das, "pick_syriatel_account", _fake_pick)
    await set_kv(monkeypatch, {"dollar_rate": "1250000"})

    st = FakeState({"tsa_path": "auto", "tsa_provider": "tsa_syriatel",
                    "method_id": 5, "method_name": "سيريتيل كاش",
                    "tsa_gsm": "0992601782", "tsa_code": "00293687",
                    "tsa_nf_attempt": 0, "tsa_cards_note": False})
    cb = FakeCb("wallet:amount")
    await wallet_mod.deposit_back_to_amount(cb, st, make_customer())
    text = cb.message.edit_text.await_args.args[0]
    assert "00293687" in text                 # نفس الكود الحرفي المخزَّن
    assert "99887766" not in text             # لا تبديل لبطاقة أخرى
    assert calls["n"] == 0                    # صفر إعادة اختيار (D-2 حرفياً)
    assert st.data["tsa_gsm"] == "0992601782"


async def test_g2_cards_note_only_when_multiple_accounts(monkeypatch):
    """[V20-P2/D-3 · مُحدَّث V21.3/D-1 — طلب المالك 2026-12-09] عند تعدد
    الحسابات المؤهلة (≥2): الافتتاحية تُظهر **كل** الأكواد معاً (كل كود
    في سطره الخاص) وسطر الشفافية الجديد «يمكنك التحويل إلى أي كود —
    التحقق يتعرّف تلقائياً...» تحت كتلة الأكواد مباشرة؛ حساب واحد =
    افتتاحية الكود الواحد بلا سطر شفافية (لا ضجيج نصي). عبار التناوب
    القديم («قد يختلف كود المتجر بين الزيارات») سقط مع عقده."""
    from modules.wallet.handlers import deposit_auto_intro as intro
    from services import deposit_auto_service as das
    from services import deposit_readiness as dr

    async def _fake_pick():
        return ("0992601782", "00293687")
    monkeypatch.setattr(das, "pick_syriatel_account", _fake_pick)
    await set_kv(monkeypatch, {"dollar_rate": "1250000"})
    method = _Method(5, "سيريتيل كاش", "syriatel_cash")

    # حساب واحد → افتتاحية الكود الواحد بلا سطر شفافية (لا ضجيج نصي)
    async def _one():
        return [("0992601782", "00293687")]
    monkeypatch.setattr(dr, "syriatel_eligible_accounts", _one)
    cb = FakeCb("dep_method:5")
    st = FakeState()
    await intro.show_auto_intro("tsa_syriatel", method, cb, st, make_customer())
    text = cb.message.edit_text.await_args.args[0]
    assert "الأكواد أعلاه" not in text and "قد يختلف" not in text
    assert st.data["tsa_cards_note"] is False
    assert st.data["tsa_codes"] == ["00293687"]

    # حسابان → كل الأكواد + السطر الجديد تحت الكتلة مباشرة
    async def _two():
        return [("0992601782", "00293687"), ("0995556677", "11336699")]
    monkeypatch.setattr(dr, "syriatel_eligible_accounts", _two)
    cb2 = FakeCb("dep_method:5")
    st2 = FakeState()
    await intro.show_auto_intro("tsa_syriatel", method, cb2, st2, make_customer())
    text2 = cb2.message.edit_text.await_args.args[0]
    assert "00293687" in text2 and "11336699" in text2      # كل الأكواد ظاهرة
    assert "0992601782" not in text2 and "0995556677" not in text2   # لا أرقام
    assert "الأكواد أعلاه" in text2 and "قد يختلف" not in text2  # السطر الجديد
    lines = [ln for ln in text2.split("\n")]
    last_code_idx = max(i for i, ln in enumerate(lines)
                        if "11336699" in ln or "00293687" in ln)
    note_idx = next(i for i, ln in enumerate(lines) if "الأكواد أعلاه" in ln)
    assert note_idx == last_code_idx + 1          # تحت كتلة الأكواد مباشرة
    assert st2.data["tsa_cards_note"] is True
    assert st2.data["tsa_codes"] == ["00293687", "11336699"]
    assert st2.data["tsa_gsm"] == "0992601782"    # المفضل أولاً (TH-4)


async def test_g2_v1_locked_terms_in_journey_texts():
    """[V20-P2/O-1 · O-2 — إقفال V-1] مصطلحات تطبيق سيريتيل كاش الحرفية
    في نصوص الرحلة: تحويل يدوي حصراً · الوجهة «كود المتجر» (لا «بطاقة»)
    — في العربية والإنجليزية معاً.

    [V21-NOVA-PARITY — تحديث التوقع بإسناد قرار المالك 2026-12-09 («هكذا
    يجب أن يكون عنا السيريتيل كاش» بلقطة بوت نوفا المرجعي)، لا تمرير فشل]:
    بطاقة الافتتاح تُبنى بمعاملات نوفا (code/rate/min_usd/min_syp — بلا
    menu_transfer/menu_to_card/{example}: مسار القوائم حُذف مع المفتاحين)؛
    يبقى عقد المصطلحات المقفلة حرفياً (يدوي حصراً · كود المتجر · لا بطاقة)."""
    from utils.translations import get_text
    intro = get_text("tsa_dep_intro_syriatel", "ar", code="00293687",
                     rate="12500", min_usd="0.10", min_syp="1,250.00")
    assert "كود المتجر" in intro and "بطاقة" not in intro
    assert "تحويل يدوي حصراً" in intro
    assert "00293687" in intro and "12500" in intro
    assert "0.10" in intro and "1,250.00" in intro       # الحد الأدنى دولار+ل.س
    not_found = get_text("tsa_dep_not_found", "ar", attempt="2")
    assert "كود المتجر الصحيح" in not_found and "بطاقة" not in not_found

    intro_en = get_text("tsa_dep_intro_syriatel", "en", code="00293687",
                        rate="12500", min_usd="0.10", min_syp="1,250.00")
    assert "Store code" in intro_en and "card" not in intro_en.lower()
    assert "manual transfer only" in intro_en
    assert "00293687" in intro_en and "12500" in intro_en


# ══ G-3: بطاقة واحدة للخطأ — صفر رسائل في خطوة الرقم (O-5/D-1) ═══════════

def _patch_tx_engine(monkeypatch, outcome: str, deposit_id: int = 77):
    """عدة موحّدة لخطوة رقم العمللة: صف فيك + علامة فيك + محرك نتيجة مسيَّرة."""
    from types import SimpleNamespace

    from database.manager import db_manager as _dbm
    from services import deposit_auto_service as das

    async def _fake_dep(**kw):
        return SimpleNamespace(id=deposit_id, **kw)

    async def _fake_mark(*a, **kw):
        return None

    async def _fake_verify(deposit, raw, user, bot=None, attempt=1,
                           client=None, gsm=None):
        return das.AutoVerifyResult(outcome=outcome, attempt=attempt,
                                    retry_after=90)

    monkeypatch.setattr(_dbm, "get_or_create_auto_deposit",
                        lambda *a, **kw: _fake_dep(**kw))
    monkeypatch.setattr(_dbm, "mark_deposit_queue_reason", _fake_mark)
    monkeypatch.setattr(das, "verify_and_credit", _fake_verify)


def _tx_msg_and_bot():
    msg = FakeMsg("288100001")
    bot = MagicMock()
    bot.edit_message_text = AsyncMock()
    return msg, bot


async def test_g3_wrong_number_zero_messages_one_card(monkeypatch):
    """[V20-P3/O-5 · D-1 — بلاغ C5] رقم خاطئ: صفر رسائل جديدة من البوت
    (``msg.answer`` بلا استدعاء واحد) + حالة الخطأ **سطر داخل بطاقة
    الرحلة** (تحرير في المكان) + الكيبورد بلا تبدل (إعادة المحاولة
    متاحة). التحريض: «جارٍ التحقق» ثم «لم نعثر… (المحاولة 1 من 3)» —
    تحريران على البطاقة ذاتها لا كومة رسائل متراكبة."""
    from modules.wallet.handlers import deposit_auto as da

    _patch_tx_engine(monkeypatch, "NOT_FOUND")
    msg, bot = _tx_msg_and_bot()
    st = FakeState({"tsa_provider": "tsa_sham", "amount_usd": "10",
                    "method_name": "شام كاش", "tsa_nf_attempt": 0,
                    "journey_card_chat_id": 555, "journey_card_msg_id": 999})
    await da.tsa_auto_tx_step(msg, st, make_customer(), bot=bot)

    assert msg.answer.await_args_list == []      # صفر رسائل جديدة (C5)
    edits = bot.edit_message_text.await_args_list
    assert len(edits) == 2                       # جارٍ التحقق ← لم نعثر
    err_text = edits[-1].kwargs["text"]
    assert "لم نعثر" in err_text and "من 3" in err_text
    assert "إيداع #77" in err_text               # هوية الرحلة نفسها
    # الكيبورد بلا تبدل — نفس أزرار الرحلة في التحريرين (D-1)
    def _cbs(kb):
        return [b.callback_data for r in kb.inline_keyboard for b in r]
    assert _cbs(edits[0].kwargs["reply_markup"]) == _cbs(
        edits[-1].kwargs["reply_markup"])
    assert "wallet:amount" in _cbs(edits[-1].kwargs["reply_markup"])
    assert st.data["tsa_nf_attempt"] == 1        # العدّاد يتقدم (R13)


async def test_g3_third_attempt_closes_card_with_support(monkeypatch):
    """[V20-P3/D-1 — بوابة الخطة G-3(ج)] الثالثة: البطاقة الختامية تحوي
    «أُغلق» و«الدعم» + سطر التذكير (🔢) مُسقط (الرحلة انتهت) + كيبورد
    ختامي بلا «تغيير المبلغ» + حالات FSM صُفِّرت."""
    from modules.wallet.handlers import deposit_auto as da

    _patch_tx_engine(monkeypatch, "NOT_FOUND_FINAL")
    msg, bot = _tx_msg_and_bot()
    st = FakeState({"tsa_provider": "tsa_sham", "amount_usd": "10",
                    "method_name": "شام كاش", "tsa_nf_attempt": 2,
                    "journey_card_chat_id": 555, "journey_card_msg_id": 999})
    await da.tsa_auto_tx_step(msg, st, make_customer(), bot=bot)

    assert msg.answer.await_args_list == []      # صفر رسائل (O-5)
    edits = bot.edit_message_text.await_args_list
    assert edits
    final_text = edits[-1].kwargs["text"]
    assert "أُغلق" in final_text and "الدعم" in final_text
    assert "أرسل «رقم العملية»" not in final_text   # التذكير مُسقط
    kb = edits[-1].kwargs["reply_markup"]
    cbs = [b.callback_data for r in kb.inline_keyboard for b in r]
    assert "wallet:amount" not in cbs            # الرحلة انتهت
    assert "wallet:main" in cbs
    assert not st.data and st.states == []       # FSM صُفِّرت


async def test_g3_invalid_format_is_card_status_not_message(monkeypatch):
    """[V20-P3/D-1] صيغة غير صالحة: سطر حالة داخل البطاقة بهوية الرحلة
    المحفوظة من خطوة المبلغ (tsa_deposit_id) — بلا جلب صف ولا تحقق ولا
    رسالة جديدة."""
    from modules.wallet.handlers import deposit_auto as da

    msg, bot = _tx_msg_and_bot()
    msg.text = "ab"                              # أقصر من 4 محارف
    st = FakeState({"tsa_provider": "tsa_sham", "amount_usd": "10",
                    "method_name": "شام كاش", "tsa_nf_attempt": 0,
                    "tsa_deposit_id": 77,
                    "journey_card_chat_id": 555, "journey_card_msg_id": 999})
    await da.tsa_auto_tx_step(msg, st, make_customer(), bot=bot)
    assert msg.answer.await_args_list == []
    edits = bot.edit_message_text.await_args_list
    assert len(edits) == 1                       # لا «جارٍ التحقق» أصلاً
    assert "غير صالح" in edits[0].kwargs["text"]
    assert "إيداع #77" in edits[0].kwargs["text"]       # الهوية من خطوة المبلغ


async def test_g3_double_send_status_in_card(monkeypatch):
    """[V20-P3/D-1 — P3/3] الإرسال المزدوج (حارس tx_submit): حالة «تم
    استلامه بالفعل» داخل البطاقة — المفتاح نفسه محتوى حالة، صفر رسائل."""
    from modules.wallet.handlers import deposit_auto as da

    class _FakeRedis:
        async def set(self, key, val, nx=True, ex=60):
            return None                          # موجود مسبقاً → acquire False

    from utils import idempotency as _idem
    monkeypatch.setattr(_idem, "get_idempotency_redis",
                        lambda: _FakeRedis())
    msg, bot = _tx_msg_and_bot()
    st = FakeState({"tsa_provider": "tsa_sham", "amount_usd": "10",
                    "method_name": "شام كاش", "tsa_nf_attempt": 0,
                    "tsa_deposit_id": 77,
                    "journey_card_chat_id": 555, "journey_card_msg_id": 999})
    await da.tsa_auto_tx_step(msg, st, make_customer(), bot=bot)
    assert msg.answer.await_args_list == []
    text = bot.edit_message_text.await_args_list[-1].kwargs["text"]
    assert "تم استلام رقم العملية بالفعل" in text
    assert "إيداع #77" in text


async def test_g3_admin_queue_branches_settle_card_once(monkeypatch):
    """[V20-P3/D-1 · الخط الأحمر 8] فروع قرار الإدارة الخمسة (تحت الحد/
    قديم/يورو/فوق السقف/الظل): مساراتها وأدلتها كما هي — سطح العرض وحده
    توحَّد: حالة المستخدم سطراً داخل بطاقة ختامية واحدة (صفر رسائل)."""
    from modules.wallet.handlers import deposit_auto as da

    for outcome, marker in (
            ("UNDERPAID_MIN", "أقل من الحد الأدنى"),
            ("OLD_TX", "أقدم من"),
            ("EUR_MANUAL", "اليورو"),
            ("OVER_CAP", "حد الإيداع الفوري"),
            ("SHADOW", "قيد المراجعة السريعة")):
        _patch_tx_engine(monkeypatch, outcome)
        msg, bot = _tx_msg_and_bot()
        st = FakeState({"tsa_provider": "tsa_sham", "amount_usd": "10",
                        "method_name": "شام كاش", "tsa_nf_attempt": 0,
                        "journey_card_chat_id": 555,
                        "journey_card_msg_id": 999})
        await da.tsa_auto_tx_step(msg, st, make_customer(), bot=bot)
        assert msg.answer.await_args_list == [], f"{outcome}: رسالة جديدة ظهرت"
        edits = bot.edit_message_text.await_args_list
        assert edits, f"{outcome}: البطاقة لم تُحرَّر"
        final_text = edits[-1].kwargs["text"]
        assert marker in final_text, f"{outcome}: نص الحالة المطلوب غائب"
        assert "أرسل «رقم العملية»" not in final_text, (
            f"{outcome}: التذكير بقي — البطاقة الختامية تقفل الرحلة")
        assert not st.data, f"{outcome}: FSM لم يُصفَّر"
        kb = edits[-1].kwargs["reply_markup"]
        cbs = [b.callback_data for r in kb.inline_keyboard for b in r]
        assert "wallet:amount" not in cbs, f"{outcome}: زر مبلغ بعد الإغلاق"


# ══ G-5: تعقيم أسباب الإيداع التلقائي في «معاملاتي» (O-6/D-9/D-10) ═══════

async def test_g5_auto_deposit_reason_written_friendly():
    """[V20-P4/D-9 كتابةً — بلاغ C6] سبب السجل المالي للإيداع التلقائي
    المكتمل يحمل الاسم الودّي («شام كاش») ولا يحمل كود المزوّد الخام
    («tsa_sham») — كود تقني في بيانات الزبون كان سيظهر في أي عرض أسباب."""
    from sqlalchemy import select

    from database.manager import db_manager
    from database.models import FinancialLog

    async with db_manager.get_session() as session:
        session.add(User(telegram_id=951, username="g951", balance=0))
        await session.commit()
    dep = await db_manager.get_or_create_auto_deposit(
        user_id=951, provider="tsa_sham", amount_cents=100,
        method_name="شام كاش", currency="USD", raw_amount_text="1")
    ok, _msg = await db_manager.complete_auto_verified_deposit(
        deposit_id=dep.id, final_amount_cents=100, provider="tsa_sham",
        tx_id="G5WRITE", raw_amount_text="1", fx_rate_used="")
    assert ok
    async with db_manager.get_session() as session:
        rows = list((await session.execute(select(FinancialLog).where(
            FinancialLog.user_id == 951))).scalars().all())
    assert rows and rows[-1].type == "DEPOSIT_APPROVED"
    reason = str(rows[-1].reason)
    assert "شام كاش" in reason and "tsa_sham" not in reason, reason
    assert "G5WRITE" in reason                    # رقم العملية سياقاً


async def test_g5_display_sanitizes_historical_raw_codes():
    """[V20-P4/D-9 قراءةً] سجل تاريخي سببه يحمل كوداً خاماً (tsa_syriatel /
    tsa_sham من الإنتاج القديم) يُعرض باسم ودّي — التنظيف عند العرض لا
    بترحيل (D-11: 0018 آخر ترحيل)."""
    from types import SimpleNamespace

    from modules.wallet.handlers import wallet_history as wh
    log = SimpleNamespace(
        type="DEPOSIT_APPROVED", amount=500,
        created_at=None,
        reason="إيداع تلقائي tsa_syriatel (عملية #288100001)")
    line = wh._row_line(log, "ar")
    assert "سيريتيل كاش" in line and "tsa_syriatel" not in line, line
    assert "288100001" in line                    # السياق بقي

    log2 = SimpleNamespace(
        type="DEPOSIT_APPROVED", amount=500,
        created_at=None,
        reason="إيداع تلقائي tsa_sham (عملية #77)")
    line2 = wh._row_line(log2, "ar")
    assert "شام كاش" in line2 and "tsa_sham" not in line2, line2


async def test_g5_context_line_shown_for_all_types():
    """[V20-P4/D-10 — O-6] سطر السياق 💬 (السبب المخزَّن) يظهر لكل الأنواع
    عند وجوده — كان للتسويات حصراً · بلا سبب = لا سطر سياق (لا ضجيج)."""
    from types import SimpleNamespace

    from modules.wallet.handlers import wallet_history as wh
    # إيداع مع سبب → سطر سياق
    dep = SimpleNamespace(type="DEPOSIT_APPROVED", amount=500,
                          created_at=None, reason="إيداع تلقائي شام كاش ⚡ (عملية #9)")
    assert "💬" in wh._row_line(dep, "ar")
    # شراء مع سبب → سطر سياق (كان محجوباً)
    pur = SimpleNamespace(type="PURCHASE", amount=-300,
                          created_at=None, reason="شراء منتج (طلب #123)")
    line = wh._row_line(pur, "ar")
    assert "💬" in line and "طلب #123" in line
    # بلا سبب → صف نظيف بلا سطر سياق
    bare = SimpleNamespace(type="DEPOSIT_APPROVED", amount=500,
                            created_at=None, reason="")
    assert "💬" not in wh._row_line(bare, "ar")


async def test_g5_history_screen_clean_end_to_end():
    """[V20-P4 — بوابة الخطة G-5(ب)] شاشة «معاملاتي» نفسها: سجل تاريخي
    خام السبب يُعرض نظيفاً (لا tsa_* في أي مكان) + السطر الواحد المضغوط."""
    from unittest.mock import MagicMock
    from database.manager import db_manager
    from database.models import FinancialLog
    from modules.wallet.handlers import wallet_history as wh
    from utils.callback_factories import WalletHistoryCallback

    async with db_manager.get_session() as session:
        session.add(User(telegram_id=952, username="g952", balance=0))
        await session.commit()
        session.add(FinancialLog(
            user_id=952, amount=500, balance_before=0, balance_after=500,
            type="DEPOSIT_APPROVED",
            reason="إيداع تلقائي tsa_syriatel (عملية #288100001)"))
        await session.commit()
    cb = FakeCb("whis:0:all")
    user = MagicMock(telegram_id=952, language="ar")
    await wh.wallet_history_screen(
        cb, WalletHistoryCallback(page=0, flt="all"), user)
    text = cb.message.edit_text.await_args.args[0]
    assert "tsa_syriatel" not in text                # صفر أكواد خام (C6)
    assert "سيريتيل كاش" in text
    assert "288100001" in text                       # السياق ظاهر
    # صف الإيداع سطر واحد مضغوط (لا سطر تاريخ منفصل تحت الإيداع)
    assert "— إيداع ·" in text


# ══ G-4: عدّاد not_found الموحّد على الصف + إغلاق 3x (O-7/D-5/D-6) ═══════

async def test_g4_bump_counter_closes_at_three_and_not_rechecked():
    """[V20-P5/D-5·D-6 — بلاغ A7] (أ) bump 1→2→3 على ثلاث نداءات فاشلة
    ثم الصف REJECTED بعلامة tsa_not_found_3x · (ب) الصف المنتهي لا يعود
    في قائمة المعلقة (لا يُفحص مجدداً) · العلامة امتدت NF{n} حرفياً."""
    from database.constants import DepositStatus
    from database.manager import db_manager
    from database.models import PendingDeposit
    from services.deposit_auto_notify import close_not_found_3x

    async with db_manager.get_session() as session:
        session.add(User(telegram_id=961, username="g961", balance=0))
        await session.commit()
    dep = await db_manager.get_or_create_auto_deposit(
        user_id=961, provider="tsa_sham", amount_cents=100,
        method_name="شام كاش", currency="USD", raw_amount_text="1")
    await db_manager.mark_deposit_queue_reason(dep.id, "TXTRY|G4TX")

    n1 = await db_manager.bump_txtry_not_found(dep.id, "G4TX")
    n2 = await db_manager.bump_txtry_not_found(dep.id, "G4TX")
    n3 = await db_manager.bump_txtry_not_found(dep.id, "G4TX")
    assert (n1, n2, n3) == (1, 2, 3), (n1, n2, n3)
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, dep.id)
    assert row.admin_message == "TXTRY|G4TX|NF3"      # العلامة امتدت (D-5)

    # (أ) عند بلوغ 3 → الإغلاق بنفس مسار المصالحة (D-6 — bot=None: بلا قناة)
    ok = await close_not_found_3x(row, None, "G4TX")
    assert ok
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, dep.id)
    assert row.status == DepositStatus.REJECTED
    assert "tsa_not_found_3x" in str(row.admin_message)

    # (ب) الصف المنتهي لا يعود في قائمة المعلقة (لا يُعاد فحصه)
    pending = await db_manager.list_pending_auto_deposits(limit=50)
    assert dep.id not in [p.id for p in pending]


async def test_g4_pre_write_keeps_counter_across_resubmissions():
    """[V20-P5/D-5 — جذر A7] الوسم القبلي يحفظ عدّاد NF عند إعادة تقديم
    نفس الرقم (لا تصفير العدّاد داخل الرحلة) — رقم جديد داخل الرحلة يُبقي
    عدّاد الصف (عدّاد صف لا رقم)."""
    from database.manager import db_manager
    from database.models import PendingDeposit

    async with db_manager.get_session() as session:
        session.add(User(telegram_id=962, username="g962", balance=0))
        await session.commit()
    dep = await db_manager.get_or_create_auto_deposit(
        user_id=962, provider="tsa_sham", amount_cents=100,
        method_name="شام كاش", currency="USD", raw_amount_text="1")
    # رقمان مختلفان في رحلة واحدة — العدّاد عدّاد الصف (D-5)
    await db_manager.mark_deposit_txtry(dep.id, "111")
    await db_manager.bump_txtry_not_found(dep.id, "111")     # NF1
    await db_manager.mark_deposit_txtry(dep.id, "222")       # يحفظ NF1
    async with db_manager.get_session() as session:
        row = await session.get(PendingDeposit, dep.id)
    assert row.admin_message == "TXTRY|222|NF1"
    n2 = await db_manager.bump_txtry_not_found(dep.id, "222")
    assert n2 == 2


def test_g4_marker_parsing_new_and_legacy():
    """[V20-P5/D-5 — بوابة الخطة G-4(ج)] _tx_of_marker وextract_tx_from_marker
    يعيدان الرقم الحقيقي من العلامة الجديدة (ثلاث قطع مع NF) ومن القديمة
    (قطعتان) على السواء — split("|")[1] حصراً."""
    from types import SimpleNamespace

    from database.repositories.tsa_deposits_repository import (
        extract_tx_from_marker,
    )
    from modules.admin.handlers.admin_pay_queues import _tx_of_marker

    def _d(marker):
        return SimpleNamespace(admin_message=marker)

    assert _tx_of_marker(_d("TXTRY|ABC|NF2")) == "ABC"      # جديدة
    assert _tx_of_marker(_d("TXTRY|ABC")) == "ABC"          # قديمة
    assert _tx_of_marker(_d("TSAV|over_cap|5000|888100001")) == "888100001"
    assert _tx_of_marker(_d(None)) == ""
    assert extract_tx_from_marker("TXTRY|ABC|NF2") == "ABC"
    assert extract_tx_from_marker("TXTRY|ABC") == "ABC"
    assert extract_tx_from_marker("TSAV|over_cap|5000|888100001") == "888100001"
    assert extract_tx_from_marker("") == ""


async def test_g4_queue_card_shows_failure_progress():
    """[V20-P5/D-5 — بوابة الخطة G-4(د)] بطاقة الصف في تبويب «تحقق تلقائي»
    تُلحق «· فشل {n}/3» من عدّاد العلامة — رؤية الأدمن لسبب الاختفاء
    القادم؛ صف TXTRY بلا عدّاد = بلا اللاحقة (لا ضجيج)."""
    from database.manager import db_manager
    from modules.admin.handlers import admin_pay_queue_tabs as tabs

    async with db_manager.get_session() as session:
        session.add(User(telegram_id=963, username="g963", balance=0))
        session.add(User(telegram_id=964, username="g964", balance=0))
        await session.commit()
    dep = await db_manager.get_or_create_auto_deposit(
        user_id=963, provider="tsa_sham", amount_cents=100,
        method_name="شام كاش", currency="USD", raw_amount_text="1")
    dep2 = await db_manager.get_or_create_auto_deposit(
        user_id=964, provider="tsa_sham", amount_cents=100,
        method_name="شام كاش", currency="USD", raw_amount_text="1")
    await db_manager.mark_deposit_queue_reason(dep.id, "TXTRY|G4A|NF2")
    await db_manager.mark_deposit_queue_reason(dep2.id, "TXTRY|G4B")

    cb = FakeCb("tsaadm:pending")
    user = MagicMock(telegram_id=963, language="ar")
    await tabs._render_pending_queue(cb, user, "waiting", 0)
    text = cb.message.edit_text.await_args.args[0]
    assert "فشل 2/3" in text                          # من العلامة NF2 (د)
    # الصف بلا عدّاد: بلا لاحقة فشل (لا ضجيج)
    assert "فشل 0/3" not in text and "فشل 1/3" not in text


async def test_g4_reconcile_closes_row_after_three_failed_cycles(monkeypatch):
    """[V20-P5/D-6 — بوابة الخطة G-4(أ) عبر المصالحة] ثلاث دورات مصالحة
    بfound=false تُغلق الصف (tsa_not_found_3x) خلال ≤2 دقيقة لكل دورة —
    الصف يختفي من «تحقق تلقائي» (بلاغ الميدان A7 حرفياً) + الرابع لا
    يُفحص (منتهٍ)."""
    from datetime import datetime, timedelta, timezone

    import httpx

    from database.constants import DepositStatus
    from database.manager import db_manager
    from database.models import PendingDeposit
    from scheduler.tsa_jobs import reconcile_pending_tsa_deposits
    from tests.tsa.conftest import make_client

    await set_kv(monkeypatch, {"tsa_shadow_mode": "false",
                               "dollar_rate": "1250000"})
    async with db_manager.get_session() as session:
        session.add(User(telegram_id=965, username="g965", balance=0))
        await session.commit()
    dep = await db_manager.get_or_create_auto_deposit(
        user_id=965, provider="tsa_sham", amount_cents=100,
        method_name="شام كاش", currency="USD", raw_amount_text="1")
    await db_manager.mark_deposit_queue_reason(dep.id, "TXTRY|G4R")
    old = datetime.now(timezone.utc) - timedelta(minutes=10)
    from sqlalchemy import update
    async with db_manager.get_session() as session:
        await session.execute(
            update(PendingDeposit).where(PendingDeposit.id == dep.id)
            .values(created_at=old))
        await session.commit()

    from services.payments.providers.tsa import TSAProvider
    _client = make_client(lambda r: httpx.Response(
        200, json={"found": False}))          # found=false صريح بلا سبب
    _prov = TSAProvider()
    _prov._client = lambda c=_client: c
    import services.payments as _pp

    async def _fake_get_provider():
        return _prov
    monkeypatch.setattr(_pp, "get_payment_provider", _fake_get_provider)

    bot = MagicMock()
    for _cycle in range(3):                    # ثلاث دورات فاشلة
        await reconcile_pending_tsa_deposits(bot)
        async with db_manager.get_session() as session:
            row = await session.get(PendingDeposit, dep.id)
        if row.status == DepositStatus.REJECTED:
            break
    assert row.status == DepositStatus.REJECTED, (
        "ثلاث دورات found=false لم تُغلق الصف — A7 قائم")
    assert "tsa_not_found_3x" in str(row.admin_message)
    # (ب) الرابع لا يُعاد فحصه (idempotent — الصف منتهٍ)
    await reconcile_pending_tsa_deposits(bot)
    async with db_manager.get_session() as session:
        row2 = await session.get(PendingDeposit, dep.id)
    assert row2.status == DepositStatus.REJECTED
    assert str(row2.admin_message) == str(row.admin_message)
