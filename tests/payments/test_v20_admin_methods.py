"""tests/payments/test_v20_admin_methods.py — [PLAN_V20 «الرحلة النظيفة»]
حارس G-6: شاشة 💳 طرق الدفع للأدمن — **مجموعتان منفصلتان** (O-8/D-7/D-8).

جذر بلاغ الميدان A8: «إضافة طريقة تلقائية: خيارات تشبه اليدوي وتحويلات
متشنجة لا تلائم منطق التلقائي» — القائمة المسطحة المختلطة وشاشة التحرير
المشتركة (بزر «⚙️ نوع الطريقة» وتعليمات ميتة للتلقائي) انتهت:
  * (أ) الشاشة المجمَّعة: مجموعتا ⚡/🧾 في نصها + أزرار القدرات تحمل
    كولباك شاشة المزوّد الصحيح (provider/keys) + زرّا الإضافة المنفصلان.
  * (ب) شاشة تحرير طريقة يدوية: لا زر «نوع الطريقة».
  * (ج) show_code_choice غير مستدعٍ من أي مسار (grep حارس — المسار حُذف).
  * (د) شاهد قبر ap_code_edit يُجاب بلطف ويعيد للشاشة المجمَّعة (R13).
  * (هـ) تحرير طريقة تلقائية (ذات كود) → تحال لشاشة المزوّد حصراً (D-7).
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from database.constants import UserRole
from database.models import User


def make_admin(uid: int = 991):
    return User(telegram_id=uid, username="adm", language="ar",
                role=UserRole.SUPER_ADMIN, balance=0)


async def set_kv(monkeypatch, values: dict):
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, values)


class _State:
    def __init__(self, data=None):
        self.data = dict(data or {})

    async def get_data(self):
        return dict(self.data)

    async def update_data(self, **kw):
        self.data.update(kw)

    async def set_state(self, st):
        pass

    async def clear(self):
        self.data = {}


def _agg_cb(data: str = "adm_paym"):
    """كولباك بمواصفات CallbackQuery — بوابة isinstance في الشاشة تقبله."""
    from aiogram import types as _aiogram_types
    cb = MagicMock(spec=_aiogram_types.CallbackQuery)
    cb.data = data
    cb.answer = AsyncMock()
    cb.message = MagicMock()
    cb.message.edit_text = AsyncMock()
    return cb


def _method(mid, name, code, active=True):
    return SimpleNamespace(id=mid, name=name, code=code, is_active=active,
                           description_ar="وصف", description_en="desc")


# ── (أ) الشاشة المجمَّعة: مجموعتان نصاً + أزرار المزوّد + زرّا الإضافة ──────

async def test_g6_aggregated_screen_two_groups(monkeypatch):
    """مجموعتا ⚡ تلقائي/🧾 يدوي في **نص** الشاشة: حالة كل قدرة بمقياس
    deposit_readiness + اليدوية بحالتها · أزرار القدرات = شاشة المزوّد
    حصراً (لا تحرير اسم للتلقائي) · زرّا إضافة منفصلان (ap_kind_manual /
    apa_screen — لا شاشة اختيار نوع)."""
    from handlers import payments as pay_mod

    await set_kv(monkeypatch, {})
    monkeypatch.delenv("TSA_API_KEY", raising=False)
    methods = [
        _method(5, "سيريتيل كاش", "syriatel_cash"),
        _method(7, "حوالة يدوية", None),
        _method(8, "حوالة قديمة", None, active=False),
    ]

    async def _methods(only_active=False):
        return methods
    monkeypatch.setattr(pay_mod.payment_service, "get_all_payment_methods",
                        staticmethod(_methods))
    cb = _agg_cb()
    await pay_mod._display_payment_methods_list(cb, make_admin(),
                                                edit_message=True)
    text = cb.message.edit_text.await_args.args[0]
    # المجموعتان في النص (D-8)
    assert "الدفع الفوري" in text and "المزوّد" in text
    assert "الطرق اليدوية" in text and "صورة الإيصال" in text
    # اليدوية بحالتها نصاً
    assert "✅ حوالة يدوية" in text and "🚫 حوالة قديمة" in text

    kb = cb.message.edit_text.await_args.kwargs["reply_markup"]
    buttons = [(b.text, b.callback_data)
               for row in kb.inline_keyboard for b in row]
    cbs = [c for _, c in buttons]
    # أزرار القدرات الثلاث → شاشات المزوّد الصحيحة (provider/keys)
    assert any("provider:syriatel" in c for c in cbs)
    assert any("provider:sham" in c for c in cbs)
    assert any("keys" in c for c in cbs)                  # USDT → المفاتيح
    # صفر زر تحرير/حذف للطرق التلقائية في الشاشة المجمَّعة (D-7: المزوّد
    # حصراً) — أزرار ap_edit_/ap_del_ask_ لليدوية فقط
    edit_ids = [c for c in cbs if c.startswith("ap_edit_")]
    del_ids = [c for c in cbs if c.startswith("ap_del_ask_")]
    assert edit_ids == ["ap_edit_7", "ap_edit_8"], edit_ids
    assert del_ids == ["ap_del_ask_7", "ap_del_ask_8"], del_ids
    # زرّا الإضافة المنفصلان — لا شاشة اختيار نوع (ap_add)
    assert "ap_kind_manual" in cbs and "apa_screen" in cbs
    assert "ap_add" not in cbs and "ap_kind_auto" not in cbs


# ── (ب) شاشة تحرير يدوية: لا زر «نوع الطريقة» ──────────────────────────────

async def test_g6_manual_edit_screen_has_no_type_button(monkeypatch):
    from handlers import payments as pay_mod

    await set_kv(monkeypatch, {})
    manual = _method(7, "حوالة يدوية", None)

    async def _get(mid):
        return manual
    monkeypatch.setattr(pay_mod.payment_service, "get_payment_method_by_id",
                        staticmethod(_get))
    cb = _agg_cb("ap_edit_7")
    await pay_mod.admin_edit_pay_start(cb, _State({"method_id": 7}),
                                       make_admin())
    markup = cb.message.edit_text.await_args.kwargs["reply_markup"]
    buttons = [(b.text, b.callback_data)
               for row in markup.inline_keyboard for b in row]
    texts = " ".join(t for t, _ in buttons)
    assert "نوع الطريقة" not in texts                  # الزر حُذف (D-8)
    assert "ap_code_edit" not in " ".join(c for _, c in buttons)
    # أزرار التحرير الحية كما هي (اسم/تعليمات/تفعيل/رجوع — R13)
    cbs = " ".join(c for _, c in buttons)
    assert "ap_edit_name" in cbs and "ap_edit_details" in cbs
    assert "ap_toggle_status" in cbs


# ── (هـ) تحرير طريقة تلقائية → شاشة المزوّد حصراً (D-7) ────────────────────

async def test_g6_auto_method_edit_redirects_to_provider(monkeypatch):
    """طريقة ذات كود: لا شاشة تحرير إطلاقاً — إجابة لطيفة + إحالة لشاشة
    المزوّد (الوجهة والتعليمات الحية هناك — تحرير الاسم/التعليمات محرم
    للتلقائي في كل سطح: تعليماتها ميتة أصلاً، جذر A8)."""
    from modules.admin.handlers import admin_pay_setup
    from handlers import payments as pay_mod

    await set_kv(monkeypatch, {})
    auto = _method(5, "سيريتيل كاش", "syriatel_cash")

    async def _get(mid):
        return auto
    monkeypatch.setattr(pay_mod.payment_service, "get_payment_method_by_id",
                        staticmethod(_get))
    provider_screen = AsyncMock()
    monkeypatch.setattr(admin_pay_setup, "tsa_provider_screen",
                        provider_screen)
    cb = _agg_cb("ap_edit_5")
    await pay_mod.admin_edit_pay_start(cb, _State({"method_id": 5}),
                                       make_admin())
    # أُجيب بلطف (تحويل الطريقة) وحُلّ لشاشة المزوّد — لا شاشة تحرير
    assert cb.answer.await_count >= 1
    provider_screen.assert_awaited_once()
    assert cb.message.edit_text.await_count == 0     # لم تُعرض شاشة تحرير


# ── (د) شاهد قبر ap_code_edit يعيد للشاشة المجمَّعة ─────────────────────────

async def test_g6_ap_code_edit_tombstone_gentle(monkeypatch):
    """زر «⚙️ نوع الطريقة» القديم العالق في رسائل ما قبل V20 يُجاب بلطف
    (تنبيه أن المسار انتهى) ويعيد للشاشة المجمَّعة — لا انهيار (R13)."""
    from handlers import payments_code
    from handlers import payments as pay_mod

    await set_kv(monkeypatch, {})
    monkeypatch.delenv("TSA_API_KEY", raising=False)

    async def _no_methods(only_active=False):
        return []
    monkeypatch.setattr(pay_mod.payment_service, "get_all_payment_methods",
                        staticmethod(_no_methods))
    cb = _agg_cb("ap_code_edit")
    await payments_code.admin_edit_pay_code_tombstone(cb, make_admin())
    assert cb.answer.await_count == 1               # إجابة لطيفة واحدة
    assert cb.message.edit_text.await_count == 1    # الشاشة المجمَّعة عادت


async def test_g6_ap_add_tombstone_renders_aggregated(monkeypatch):
    """زر «➕ إضافة» القديم (كان يقود لشاشة اختيار النوع — حُذفت) يعيد
    للشاشة المجمَّعة مباشرة: زرّا الإضافة فيها يبدآن المسارين الصحيحين."""
    from handlers import payments as pay_mod

    await set_kv(monkeypatch, {})
    monkeypatch.delenv("TSA_API_KEY", raising=False)

    async def _no_methods(only_active=False):
        return []
    monkeypatch.setattr(pay_mod.payment_service, "get_all_payment_methods",
                        staticmethod(_no_methods))
    cb = _agg_cb("ap_add")
    await pay_mod.admin_add_pay_tombstone(cb, make_admin())
    assert cb.message.edit_text.await_count == 1
    markup = cb.message.edit_text.await_args.kwargs["reply_markup"]
    cbs = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert "ap_kind_manual" in cbs and "apa_screen" in cbs


# ── (ج) show_code_choice غير مستدعٍ من أي مسار (grep حارس) ─────────────────

def test_g6_code_choice_path_gone_from_source():
    """مسار اختيار نوع الطريقة (show_code_choice/admin_add_pay_code/
    ap_code_edit الحي) غير موجود في مصدر handlers/*.py حرفياً — التحول
    بين مساري التلقائي/اليدوي محرم: الطريقة تولد من مسارها الصحيح (O-8)."""
    from pathlib import Path
    handlers_dir = (Path(__file__).resolve().parents[2] / "handlers")
    banned_live_refs = ("show_code_choice", "admin_add_pay_code",
                        "_ap_code_choice_kb", "_AP_CODE_CHOICES",
                        "_auto_readiness_followup")
    offenders = []
    for path in sorted(handlers_dir.glob("payments*.py")):
        text = path.read_text(encoding="utf-8")
        for token in banned_live_refs:
            if token in text:
                offenders.append((path.name, token))
    assert not offenders, offenders
    # زر ap_code_edit بقي شاهد قبر فقط (إجابة لطيفة — لا شاشة اختيار)
    code_src = (handlers_dir / "payments_code.py").read_text(encoding="utf-8")
    assert "ap_code_edit" in code_src
    assert "tombstone" in code_src
