"""tests/tsa/test_v181_shadow_mode.py — [V18.1 / PHASE_F2 / F2-5]
حراس وضع الظل (قرار المالك F-O6 — «معطل افتراضياً + عرض يشرح نفسه»).

الجذر الميداني (خطة §2 عطل 2): الافتراضي «مفعل» + تنبيه نص-درس طويل لا
يوضح الأثر + التباس قاتل مع العطل 1 (الشحن بلا علاقة بالظل أصلاً) جعل
المشغّل يظن أن «الظل مطلق لا ينطفئ».

الحراس الأربعة (خطة F2-5):
  1. الافتراضي الجديد معطل على قاعدة بلا KV.
  2. قيمة مخزنة "true" تبقى محترمة بعد الترقية (لا نكتب فوق قرار مشغّل).
  3. التنبيه الجديد ≤ 200 حرف (لا درس في تنبيه).
  4. الصدق: مصفوفة الجاهزية لا تعد بجاهزية الشحن (سطر PIN موجود أصلاً —
     يبقى) + سطر «الحالات التي تبقى للمراجعة رغم الإطفاء» يظهر عند
     الإطفاء ولا يظهر عند التفعيل (F2-4).
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from utils.translations import get_text


async def _kv(monkeypatch, values: dict):
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, values)


# ── الحارس 1: الافتراضي الجديد معطل بلا KV ─────────────────────────────────

async def test_f21_shadow_default_off_without_kv(monkeypatch):
    """[F2-5/1 — قرار F-O6] نشر جديد (لا قيمة مخزنة) يبدأ بالظل **معطلاً** —
    الإيداع المتحقق يقيَّد فوراً بلا طابور انتظار موافقة."""
    await _kv(monkeypatch, {})
    from services.settings_service import SettingsService
    assert await SettingsService.is_tsa_shadow_mode() is False, (
        "الافتراضي القديم (مفعل) ما زال حياً — F-O6 غير منفَّذ")


# ── الحارس 2: القيمة المخزنة "true" تبقى محترمة ────────────────────────────

async def test_f22_stored_true_value_respected(monkeypatch):
    """[F2-5/2] من قلّب الظل يوماً بيده تبقى قيمته المخزنة كما هي — الإصلاح
    لا يكتب فوق قرار مشغّل (النشر القائم المظلل لا يتفاجأ بتغيّر وحده)."""
    await _kv(monkeypatch, {"tsa_shadow_mode": "true"})
    from services.settings_service import SettingsService
    assert await SettingsService.is_tsa_shadow_mode() is True
    # والإطفاء المخزن يبقى مطفأ
    await _kv(monkeypatch, {"tsa_shadow_mode": "false"})
    assert await SettingsService.is_tsa_shadow_mode() is False


# ── الحارس 3: التنبيه الجديد ≤ 200 حرف ─────────────────────────────────────

def test_f23_shadow_alert_short():
    """[F2-5/3] تنبيه القلب سطران حصراً (الحالة + الأثر المباشر) — ≤ 200
    حرف في اللغتين (كان درساً كاملاً بأمثلة أكثر من 500 حرف)."""
    for lang in ("ar", "en"):
        for on in (True, False):
            text = get_text(
                "tsaadm_shadow_explained", lang,
                mode=get_text(
                    "tsaadm_shadow_mode_on" if on
                    else "tsaadm_shadow_mode_off", lang),
                effect=get_text(
                    "tsaadm_shadow_effect_on" if on
                    else "tsaadm_shadow_effect_off", lang))
            assert len(text) <= 200, f"{lang}/on={on}: {len(text)} حرفاً"
            assert text.count("\n") == 1, f"سطران حصراً — {lang}/on={on}"


# ── الحارس 4: صدق المصفوفة + سطر الحدود رغم الإطفاء ────────────────────────

async def test_f24_review_despite_shadow_line_and_pin_honesty(monkeypatch):
    """[F2-5/4 + F2-4] (أ) سطر «الحالات التي تبقى للمراجعة رغم إطفاء الظل»
    يظهر في بوابة الدفع عند الإطفاء ولا يظهر عند التفعيل · (ب) مصفوفة
    الجاهزية لا تعد بجاهزية الشحن — سطر PIN موجود أصلاً ويبقى (عقد V12)."""
    import database.constants as consts
    from database.manager import db_manager
    from database.models import User
    from modules.admin.handlers import admin_pay as ap

    async with db_manager.get_session() as session:
        user = User(telegram_id=921, username="g921",
                    role=consts.UserRole.ADMIN, balance=0, language="ar")
        session.add(user)
        await session.commit()
        await session.refresh(user)

    for shadow_val, expect_line in (("false", True), ("true", False)):
        await _kv(monkeypatch, {"tsa_shadow_mode": shadow_val,
                                "tsa_auto_paused": "false"})
        callback = MagicMock()
        callback.answer = AsyncMock()
        callback.message = MagicMock()
        callback.message.edit_text = AsyncMock()
        await ap.tsa_admin_main(callback, user, None)
        text = str(callback.message.edit_text.await_args.args[0])
        if expect_line:
            assert "رغم إطفاء الظل" in text, (
                "سطر الحدود الصادقة غائب عند الإطفاء (F2-4)")
            assert "فوق سقف" in text and "يورو" in text, text
        else:
            assert "رغم إطفاء الظل" not in text, (
                "سطر الحدود لا معنى له عند تفعيل الظل")
        # سطر جاهزية الشحن (PIN) يبقى — الصدق لا يعد بجاهزية شحن بلا PIN
        assert ("الشحن" in text), "سطر جاهزية الشحن اختفى من المصفوفة"
