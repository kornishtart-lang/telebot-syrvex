"""
tests/test_phase9_aluu_settings.py — [PHASE_9 / T2] إعدادات وأسرار مزود ALU.

معيار قبول T2 (plan-01.md):
  1) settings يقلع بلا أي متغير ALU إطلاقاً (وضع الاختبار) — لا crash عند
     الاستيراد لأن الاختبارات تستورد settings بلا ALU_*.
  2) وضع IP-free بلا سر في env: تحذير صريح فقط (لا crash) — الفحص الفعلي
     للسر (DB ثم env) يقع في AluuProvider عند أول استخدام.
  3) المتغيرات الأربعة ALU_API_KEY/ALU_SECRET_KEY/ALU_IP_FREE_MODE/
     ALU_WEBHOOK_URL تُقرأ من env بالأنواع الصحيحة.

لماذا subprocess؟ conftest.py الجذر يستبدل config.settings بـMagicMock داخل
عملية الاختبار — فالوحدة الحقيقية لا تُستورد داخلية. الاختبار يشغّل عملية
ابن نظيفة تستورد الوحدة الحقيقية ببيئة محكومة تماماً (نفس نمط فحوص
verify_encryption_key.py التي تستورد settings مباشرة).

حارس التوثيق (درس T3.1-fix: البوابة خارج البطارية تتحول إلى انحدار صامت):
  أي متغير ALU_* يُستخدم في الكود يجب أن يظل موثقاً في .env.example
  وenv.customer.example — وإلا تحمّر بوابة R13 عند أول استخدام في العدّة.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

_BOT_ROOT = Path(__file__).resolve().parent.parent

# الأربعة الموثقة في الخطة T2 — أي واحد يُستخدم في الكود يجب أن يبقى هنا.
ALU_ENV_VARS = ("ALU_API_KEY", "ALU_SECRET_KEY", "ALU_IP_FREE_MODE", "ALU_WEBHOOK_URL")


def _child_env(alu_overrides: dict[str, str] | None = None) -> dict[str, str]:
    """بيئة عملية ابن محكومة: الحد الأدنى الإلزامي فقط + قيم ALU الاختيارية.

    تُمسح كل ALU_* وDATABASE_URL/POSTGRES_* الموروثة كي لا يتسرب أي شيء من
    بيئة الاختبار إلى الوحدة الحقيقية المستوردة في الابن.
    """
    env = dict(os.environ)
    for key in list(env):
        if key.startswith("ALU_") or key.startswith("POSTGRES_") or key == "DATABASE_URL":
            del env[key]
    env["BOT_TOKEN"] = "0000000000:TEST_FAKE_TOKEN_DO_NOT_USE_xxxxxxxxxxxxxxxxxxxxxxx"
    env["ADMIN_IDS"] = "12345"
    env["APP_ENV"] = "development"
    env["LOG_CHANNEL_ID"] = "0"
    # كرقة صلاحية فعلية (44 حرفاً) — وإلا رفض _validate_encryption_keys_at_startup
    # الإقلاع (فشل مبكر مقصود في الإنتاج، والابن هنا يقلع ببيئة صحيحة).
    env["ENCRYPTION_KEY"] = Fernet.generate_key().decode()
    # يمنع تحذير fallback إلى SQLite ويبقي مخرجات الابن نظيفة للتحقق منها.
    env["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"
    if alu_overrides:
        env.update(alu_overrides)
    return env


def _import_settings_in_subprocess(alu_overrides: dict[str, str] | None = None,
                                   extra_code: str = "") -> subprocess.CompletedProcess:
    """يشغّل عملية ابن تستورد config.settings الحقيقي ويعيد نتيجتها."""
    code = "import config.settings\n" + extra_code
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(_BOT_ROOT),
        env=_child_env(alu_overrides),
        capture_output=True,
        text=True,
        timeout=60,
    )


# ── 1) الإقلاع بلا أي متغير ALU (معيار قبول T2 الحرفي) ─────────────────────

def test_settings_boots_without_any_alu_vars():
    """settings الحقيقي يقلع بلا أي متغير ALU — ولا حتى تحذير ALU يُطبع."""
    result = _import_settings_in_subprocess()
    assert result.returncode == 0, (
        f"settings crashed without ALU vars:\nstdout={result.stdout}\nstderr={result.stderr}"
    )
    assert "ALU" not in result.stdout, f"unexpected ALU output: {result.stdout!r}"


def test_settings_boots_with_ip_free_mode_and_no_secret():
    """IP-free بلا سر: تحذير صريح فقط — لا crash (السر قد يكون في DB)."""
    result = _import_settings_in_subprocess({"ALU_IP_FREE_MODE": "true"})
    assert result.returncode == 0, (
        f"settings crashed on IP-free without secret:\nstdout={result.stdout}\nstderr={result.stderr}"
    )
    assert "aluu_secret_key" in result.stdout, (
        f"missing explicit warning about the DB secret:\nstdout={result.stdout!r}"
    )


def test_settings_boots_with_all_alu_vars_and_reads_them():
    """المتغيرات الأربعة تُقرأ بالأنواع الصحيحة (IP-free يقبل 1 كذلك)."""
    result = _import_settings_in_subprocess(
        {
            "ALU_API_KEY": "k-test-123",
            "ALU_SECRET_KEY": "s-test-456",
            "ALU_IP_FREE_MODE": "1",
            "ALU_WEBHOOK_URL": "https://shop.example.com/webhook/aluu",
        },
        extra_code=(
            "import config.settings as s\n"
            "assert s.ALU_API_KEY == 'k-test-123', s.ALU_API_KEY\n"
            "assert s.ALU_SECRET_KEY == 's-test-456', s.ALU_SECRET_KEY\n"
            "assert s.ALU_IP_FREE_MODE is True, s.ALU_IP_FREE_MODE\n"
            "assert s.ALU_WEBHOOK_URL == 'https://shop.example.com/webhook/aluu'\n"
            "assert s.ALU_BASE_URL == 'https://aluu.in', s.ALU_BASE_URL\n"
            "print('ALU_SETTINGS_OK')\n"
        ),
    )
    assert result.returncode == 0, (
        f"settings failed with all ALU vars:\nstdout={result.stdout}\nstderr={result.stderr}"
    )
    assert "ALU_SETTINGS_OK" in result.stdout


def test_settings_ip_free_mode_defaults_false():
    """بلا ALU_IP_FREE_MODE: القيمة False (وضع قائمة IP البيضاء الافتراضي)."""
    result = _import_settings_in_subprocess(
        extra_code=(
            "import config.settings as s\n"
            "assert s.ALU_IP_FREE_MODE is False, s.ALU_IP_FREE_MODE\n"
            "assert s.ALU_API_KEY == '' and s.ALU_SECRET_KEY == '' and s.ALU_WEBHOOK_URL == ''\n"
            "print('ALU_DEFAULTS_OK')\n"
        ),
    )
    assert result.returncode == 0, result.stderr
    assert "ALU_DEFAULTS_OK" in result.stdout


# ── 2) حارس التوثيق — المتغيرات الأربعة في ملفي الأمثلة (درس T3.1-fix) ──────

def test_alu_env_vars_documented_in_dotenv_example():
    """.env.example يوثق الأربعة كاملة — أي متغير جديد يُستخدم لاحقاً يُضاف هنا."""
    content = (_BOT_ROOT / ".env.example").read_text(encoding="utf-8")
    for var in ALU_ENV_VARS:
        assert f"\n{var}=" in content, f"{var} missing from .env.example"


def test_alu_env_vars_documented_in_env_customer_example():
    """env.customer.example يوثق الأربعة (السران كتعليق إرشادي — لا أسرار في
    هذا الملف أبداً بقاعدة ترويسته؛ التوثيق الحرفي للأسماء يبقى إلزامياً)."""
    content = (_BOT_ROOT / "env.customer.example").read_text(encoding="utf-8")
    # المتغيران التشغيليان (غير السريان) سطرَي إعداد فعليان:
    for var in ("ALU_IP_FREE_MODE", "ALU_WEBHOOK_URL"):
        assert f"\n{var}=" in content, f"{var} missing from env.customer.example"
    # السران موثقان بالاسم (كتعليم أين يُخزنان — ليس كقيم):
    for var in ("ALU_API_KEY", "ALU_SECRET_KEY"):
        assert var in content, f"{var} not documented in env.customer.example"


@pytest.mark.parametrize("var", ALU_ENV_VARS)
def test_alu_vars_not_leaked_into_ops_env_example(var):
    """متغيرات ALU على مستوى التطبيق (.env) — لا مكان لها في ops/ops.env.example
    (درز ops/ مستقل عن التطبيق؛ لو احتاجتها العدة لاحقاً تُوثق هناك يومها)."""
    ops_example = _BOT_ROOT / "ops" / "ops.env.example"
    content = ops_example.read_text(encoding="utf-8")
    assert f"\n{var}=" not in content, f"{var} leaked into ops/ops.env.example"
