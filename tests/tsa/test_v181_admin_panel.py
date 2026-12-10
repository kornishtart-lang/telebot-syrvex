"""tests/tsa/test_v181_admin_panel.py — [V18.1 / PHASE_F6 / F6-6]
حراس لوحة أدمن الدفع/الشحن (شكوى ميدانية 6: «ui ux فظيعة وقلة سلاسة»).

الجذر (خطة §2 عطل 6): 16 صفاً متوالياً من الأزرار في شاشة واحدة، أربعة
مداخل منفصلة لإعدادات مترابطة، وتنبيهات-دروس.

الحراس الأربعة (خطة F6-6):
  1. كل أزرار البوابة الجديدة تعمل — مجموع الكولباكات المبنية له معالجات
     (جرد آلي + ماسح V3-N1 يغطي البوابة كلها).
  2. عدد صفوف البوابة ≤ 7 (حارس عددي دائم يمنع التضخم التدريجي — مع
     القاطع المفتوح أيضاً: استئناف يلتحق بصف الطوابير لا صف جديد).
  3. شاشة الإعدادات تفتح كل الشاشات الست.
  4. صف الشحن يعرض أيقونة الحالة الصحيحة (⏳ PENDING ≠ 🔶 PROCESSING).
  (+ F6-4) كل تنبيه إداري في عائلة الدفع ≤ 200 حرف (لا درس في تنبيه).
"""
from __future__ import annotations

import inspect
import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock


from utils.translations import get_text

_ROOT = Path(__file__).resolve().parents[2]


# ── الحارس 2: صفوف البوابة ≤ 7 (دائماً — مع القاطع المفتوح) ───────────────

def test_f61_panel_rows_seven_or_less():
    """[F6-6/2] ≤ 7 صفوف في الحالتين: العادية والقاطع المفتوح (استئناف
    يلتحق بصف الطوابير — لا صف ثامن أبداً)."""
    from modules.admin.handlers.admin_pay import _panel_kb
    for paused in (False, True):
        kb = _panel_kb(3, 1, paused, "ar", "🟢", "⏸", False, True,
                       "0.10", cats_capable=False, rech_count=2)
        assert len(kb.inline_keyboard) <= 7, (
            f"paused={paused}: {len(kb.inline_keyboard)} صفوف — التضخم عاد")
    # الصف الرابع يحمل الأعداد الثلاثة (معلقة · تحقق · شحن)
    kb = _panel_kb(3, 1, False, "ar", "🟢", "🟢", False, True, "0.10",
                   cats_capable=False, rech_count=2)
    flat = [str(b.text) for row in kb.inline_keyboard for b in row]
    assert any("3" in t and "1" in t and "2" in t for t in flat), flat


def test_f61_resume_joins_queues_row_when_paused():
    """[F6-6/2] عند فتح القاطع: زر الاستئناف في صف الطوابور نفسه (لا صف
    جديد) — العدد يبقى ≤ 7 حتى في الطوارئ."""
    from modules.admin.handlers.admin_pay import _panel_kb
    kb = _panel_kb(0, 0, True, "ar", "🟢", "🟢", False, True, "0.10",
                   cats_capable=False, rech_count=0)
    flat = [str(b.callback_data)
            for row in kb.inline_keyboard for b in row]
    assert any("tsaadm:resume" in c for c in flat), flat
    assert len(kb.inline_keyboard) <= 7


# ── الحارس 1: كل كولباك مبني في البوابة له معالج مسجّل ─────────────────────

def test_f62_every_built_panel_callback_has_handler():
    """[F6-6/1 + F6-5] كل زر في البوابة وشاشة الإعدادات يعمل: أي كولباك
    tsaadm:{action} مبني له معالج @router.callback_query بنفس الفعل في
    موديولات عائلة admin_pay* + admin_recharge (لا زر ميت)."""
    import modules.admin.handlers.admin_pay as admin_pay

    src = ""
    for mod in sorted((_ROOT / "modules" / "admin" / "handlers").glob(
            "admin_pay*.py")) + [(_ROOT / "modules" / "admin" / "handlers"
                                  / "admin_recharge.py")]:
        src += mod.read_text(encoding="utf-8")

    handled_actions = set(re.findall(
        r'F\.action\s*==\s*"([a-z_0-9]+)"', src))
    handled_actions |= set(re.findall(
        r'F\.action\.in_\(\[([^\]]+)\]\)', src) and [] or [])
    # أفعال مبنية عبر المصنع في البوابة/الإعدادات
    built = set()
    for name in ("_panel_kb", "pay_settings_screen"):
        obj = dict(inspect.getmembers(admin_pay))
        fn = obj.get(name)
        if fn:
            built |= set(re.findall(
                r'action="([a-z_0-9]+)"', inspect.getsource(fn)))
    # adm_paym سلسلة قديمة مسجلة خارج المصنع (legacy — تعمل من admin.py)
    missing = {a for a in built
               if a not in handled_actions and a != "main"}
    assert not missing, f"أزرار ميتة بلا معالج: {missing}"


# ── الحارس 3: شاشة الإعدادات تفتح الستة ─────────────────────────────────────

async def test_f63_settings_screen_opens_all_six(monkeypatch):
    """[F6-6/3] شاشة «⚙️ إعدادات الدفع» تحمل المداخل الستة كاملة: المزوّد ·
    PIN · الوجهات (وفيها زر المزامنة F4-2) · المفاتيح · الحد الأدنى ·\n    طرق الدفع — بلا أي تغيير سلوكي في الشاشات المقصودة."""
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, {})
    from modules.admin.handlers import admin_pay as ap
    from utils.callback_factories import TsaAdminCallback

    callback = MagicMock()
    callback.answer = AsyncMock()
    callback.message = MagicMock()
    callback.message.edit_text = AsyncMock()
    user = MagicMock()
    user.language = "ar"
    await ap.pay_settings_screen(
        callback, TsaAdminCallback(action="settings"), user, None)
    kb = callback.message.edit_text.await_args.kwargs["reply_markup"]
    flat = [str(b.callback_data)
            for row in kb.inline_keyboard for b in row]

    def _has(action):
        return any(c == action or c.startswith(action + ":")
                   for c in flat)

    for action in ("tsaadm:provider_choice", "tsaadm:pin",
                   "tsaadm:destinations", "tsaadm:keys", "tsaadm:min_auto"):
        assert _has(action), f"{action} مفقود من الإعدادات: {flat}"
    assert "adm_paym" in flat, flat
    # زر رجوع يعيد للبوابة
    assert _has("tsaadm:main"), flat


# ── الحارس 4: أيقونة حالة صف الشحن ────────────────────────────────────────

async def test_f64_recharge_queue_row_status_icon(monkeypatch):
    """[F6-6/4] صف PENDING يحمل ⏳ وصف PROCESSING يحمل 🔶 — تمييز بصري
    (كانا بنفس الشكل — ضجيج بلا تمييز)."""
    import database.constants as consts
    from database.manager import db_manager
    from database.models import RechargeRequest, User
    from modules.admin.handlers import admin_recharge as ar
    from utils.callback_factories import TsaAdminCallback

    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, {})

    async with db_manager.get_session() as session:
        user = User(telegram_id=961, username="g961",
                    role=consts.UserRole.ADMIN, balance=0, language="ar")
        session.add(user)
        await session.commit()
        r1 = RechargeRequest(user_id=961, provider="tsa", charged_cents=100,
                             target_gsm="0991112223",
                             idempotency_key="k-v181-a", status="PENDING")
        r2 = RechargeRequest(user_id=961, provider="tsa", charged_cents=200,
                             target_gsm="0991112223",
                             idempotency_key="k-v181-b", status="PROCESSING")
        session.add(r1)
        session.add(r2)
        await session.commit()

    callback = MagicMock()
    callback.answer = AsyncMock()
    callback.message = MagicMock()
    callback.message.edit_text = AsyncMock()
    await ar.recharge_queue_screen(
        callback, TsaAdminCallback(action="rech_queue"), user)
    text = str(callback.message.edit_text.await_args.args[0])
    # الصفان متمايزان: لكل حالة أيقونتها (⏳ جديد · 🔶 قيد التأكيد)
    assert text.count("⏳") >= 1, "أيقونة PENDING غائبة"
    assert text.count("🔶") >= 1, "أيقونة PROCESSING غائبة"


# ── (+ F6-4): كل تنبيه إداري في عائلة الدفع ≤ 200 حرف ─────────────────────

def test_f64_admin_alerts_short():
    """[F6-4] تنبيهات عائلة الدفع (تُعرض بـ show_alert) ≤ 200 حرف بأسوأ
    المعاملات الواقعية — لا درس في تنبيه (تنبيه الظل عولج في F2-2)."""
    worst_cases = {
        "rechadm_recheck_alert": {"id": 999999, "result": "X" * 160},
        "rechadm_resolved_alert": {"id": 999999, "result": "X" * 160},
        "tsaadm_health_fail": {"reason": "X" * 120},
        "tsaadm_bal_err_alert": {"provider": "شام كاش شام كاش",
                                 "reason": "X" * 120},
        "tsaadm_balances_cooldown": {"seconds": 3600},
        "tsaadm_journey_closed_alert": {"id": 999999, "reason": "X" * 100},
        "tsaadm_retry_done": {"id": 999999, "result": "X" * 100},
        "payadm_dest_added": {"kind": "شام كاش شام كاش",
                              "value": "X" * 40},
        "rechadm_row_resolved": {},
        "rechadm_cats_off": {},
    }
    for key, params in worst_cases.items():
        for lang in ("ar", "en"):
            text = get_text(key, lang, **params)
            assert len(text) <= 200, (
                f"{key}/{lang}: {len(text)} حرفاً — تنبيه-درس يُقلَّم (F6-4)")
