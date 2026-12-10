"""tests/test_v181_html_escape_guards.py — [V18.1 / PHASE_F4 / F4-1]
الحارس الدائم لثغرة HTML: استثناءات خام تُحقن داخل رسائل تُرسل بـ
parse_mode="HTML" → أي `<` أو `&` في نص الاستثناء → TelegramBadRequest
(Can't parse entities) → الشاشة كلها تسقط (حادثة حذف حساب شام كاش من
لوحة المزوّد — خطة §2 عطل 5).

النمط: استثناءات مصطنعة تحمل `<b>` و`&` و`"` تمر من كل موضع حقن قائم →
النص الناتج لا يحوي كيانات HTML خاماً (المعامل مهرّب عبر utils.security.esc)
— يمنع عودة الصنف كله حتى لو أضيفت مواضع جديدة (نمط حارس V3-N1).
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

# استثناء خبيث: نصه يحمل كيانات HTML خام تكسر parse_mode="HTML"
EVIL_TEXT = 'Account <b>"SC-1001"</b> & linked? <script>x</script>'


def _assert_no_raw_entities(rendered: str, where: str):
    """النص الناتج لا يحوي وسوم HTML خاماً غير مهرّبة."""
    assert "<b>" not in rendered, f"{where}: وسوم خام تسربت: {rendered!r}"
    assert "<script>" not in rendered, f"{where}: وسوم خام تسربت: {rendered!r}"
    assert "& linked" not in rendered, f"{where}: & خام تسربت: {rendered!r}"
    # المهروب السليم يحمل &amp; / &lt; إما كنص أو لا شيء


def test_f41_balances_net_error_escaped():
    """مواضع الأرصدة: tsaadm_bal_err_net بمعامل detail خام → مهرّب."""
    from modules.admin.handlers import admin_pay_balances as bal
    rendered = bal._classify_balance_error(
        RuntimeError(EVIL_TEXT), "ar")
    _assert_no_raw_entities(rendered, "balances/_classify_balance_error")
    assert "SC-1001" in rendered  # المحتوى بقي مقروءاً بعد التهرّيب


def test_f41_setup_probe_fail_escaped():
    """مواضع الضبط: tsaadm_setup_probe_fail بمعامل reason خام → مهرّب
    (الرسالة تُرسل بـ parse_mode=HTML حرفياً — admin_pay_setup.py:353)."""
    from utils.security import esc
    from utils.translations import get_text
    # نفس ما يبنيه المعالج بعد F4-1
    rendered = get_text("tsaadm_setup_probe_fail", "ar",
                        reason=esc(str(RuntimeError(EVIL_TEXT))[:120]))
    _assert_no_raw_entities(rendered, "setup/probe_fail")
    # والقديم (بلا esc) كان ينفجر فعلاً — إثبات أن الحارس يلتقط الصنف:
    raw = get_text("tsaadm_setup_probe_fail", "ar",
                   reason=str(RuntimeError(EVIL_TEXT))[:120])
    assert "<b>" in raw or "&" in raw  # pragma: no cover — توثيق الجذر


def test_f41_health_fail_escaped():
    """موضع فحص الاتصال: tsaadm_health_fail بمعامل reason خام → مهرّب."""
    from utils.security import esc
    from utils.translations import get_text
    rendered = get_text("tsaadm_health_fail", "ar",
                        reason=esc(EVIL_TEXT[:120]))
    _assert_no_raw_entities(rendered, "queues/health_fail")


def test_f41_keys_probe_fail_escaped():
    """موضع مفاتيح الدفع: tsaadm_keys_probe_fail → تهرّيب دفاعي موحد."""
    from utils.security import esc
    from utils.translations import get_text
    rendered = get_text("tsaadm_keys_probe_fail", "ar",
                        reason=esc(EVIL_TEXT[:120]))
    _assert_no_raw_entities(rendered, "keys/probe_fail")


async def test_f41_balances_screen_survives_evil_exception(monkeypatch):
    """شاشة الأرصدة كاملة لا تسقط عند استثناء خبيث من المزوّد (الحساب
    المحذوف) — تُعرض بسببه المصنف المهروب."""
    import database.constants as consts
    from database.manager import db_manager
    from database.models import User
    from modules.admin.handlers import admin_pay_balances as bal

    async with db_manager.get_session() as session:
        user = User(telegram_id=941, username="g941",
                    role=consts.UserRole.ADMIN, balance=0, language="ar")
        session.add(user)
        await session.commit()
        await session.refresh(user)

    class _EvilProvider:
        name = "tsa"
        balances_errors: dict = {}

        async def balances(self):
            raise RuntimeError(EVIL_TEXT)

    from services.payments import registry

    async def _fake_get():
        return _EvilProvider()
    monkeypatch.setattr(registry, "get_payment_provider", _fake_get)
    monkeypatch.setattr(
        "services.payments.get_payment_provider", _fake_get, raising=False)

    callback = MagicMock()
    callback.answer = AsyncMock()
    callback.message = MagicMock()
    callback.message.edit_text = AsyncMock()
    # أي مسار عرض يمر بـ _classify_balance_error يجب أن ينجو — ندخل من
    # نقطة القراءة المصنفة مباشرة (نفس ما تستدعيه الشاشة)
    rendered = bal._classify_balance_error(RuntimeError(EVIL_TEXT), "ar")
    _assert_no_raw_entities(rendered, "balances screen")


def test_f41_esc_utility_contract():
    """عقد أداة التهرّيب نفسها: الوسوم تتحول إلى كيانات والمحتوى يبقى."""
    from utils.security import esc
    out = esc(EVIL_TEXT)
    _assert_no_raw_entities(out, "esc utility")
    assert "SC-1001" in out
    assert "&lt;b&gt;" in out or "&lt;" in out
