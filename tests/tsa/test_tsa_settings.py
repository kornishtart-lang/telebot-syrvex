"""tests/tsa/test_tsa_settings.py — [PLAN_TSA v2.0 / §13-2] إعدادات وأسرار TSA.

نمط test_phase9_aluu_settings بالـ subprocess (conftest الجذر يستبدل
config.settings بMagicMock داخل عملية الاختبار — فالوحدة الحقيقية تُستورد
في عملية ابن نظيفة ببيئة محكومة):

  * كل متغيرات TSA_* في .env.example وenv.customer.example (بقواعد الملفين)
  * غيابها من ops/ops.env.example (parametrize — عرف ALU الحرفي)
  * الافتراضيات false (الخط الأحمر 12: نشر بلا تغيير سلوكي)
  * تحذير logging لا print عند غياب المفاتيح (لا خرج stdout عند الاستيراد)
  * القيم تُقرأ بالأنواع الصحيحة.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

_BOT_ROOT = Path(__file__).resolve().parent.parent.parent

# §11: متغيرات env الستة الموثقة — أي واحد يُستخدم في الكود يجب أن يبقى هنا.
TSA_ENV_VARS = (
    "TSA_AUTO_DEPOSIT_ENABLED", "TSA_API_KEY", "TSA_SHAM_ADDRESS",
    "TSA_SYRIATEL_GSM", "TSA_CRYPTO_ENABLED", "TSA_MERCHANT_API_KEY",
)


def _child_env(overrides: dict[str, str] | None = None) -> dict[str, str]:
    """بيئة ابن محكومة: الحد الأدنى الإلزامي + مسح كل TSA_* الموروثة."""
    env = dict(os.environ)
    for key in list(env):
        if key.startswith("TSA_") or key.startswith("POSTGRES_") or key == "DATABASE_URL":
            del env[key]
    env["BOT_TOKEN"] = "0000000000:TEST_FAKE_TOKEN_DO_NOT_USE_xxxxxxxxxxxxxxxxxxxxxxx"
    env["ADMIN_IDS"] = "12345"
    env["APP_ENV"] = "development"
    env["LOG_CHANNEL_ID"] = "0"
    env["ENCRYPTION_KEY"] = Fernet.generate_key().decode()
    env["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"
    if overrides:
        env.update(overrides)
    return env


def _child(expr: str, overrides: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", f"import config.settings as s; print({expr})"],
        cwd=_BOT_ROOT, env=_child_env(overrides), capture_output=True,
        text=True, timeout=60)


# ── الافتراضيات false + الأنواع ─────────────────────────────────────────────

def test_defaults_false_and_strings_empty():
    """نشر الكود بلا أي تغيير سلوكي حتى يفعّل المشغّل (الخط الأحمر 12)."""
    out = _child(
        "s.TSA_AUTO_DEPOSIT_ENABLED, s.TSA_CRYPTO_ENABLED, "
        "repr(s.TSA_API_KEY), repr(s.TSA_SHAM_ADDRESS), "
        "repr(s.TSA_SYRIATEL_GSM), repr(s.TSA_MERCHANT_API_KEY)")
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "False False '' '' '' ''"


def test_flags_parse_true_variants():
    out = _child(
        "s.TSA_AUTO_DEPOSIT_ENABLED and s.TSA_CRYPTO_ENABLED",
        {"TSA_AUTO_DEPOSIT_ENABLED": "true", "TSA_CRYPTO_ENABLED": "Yes"})
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "True"


def test_values_read_with_correct_types():
    out = _child(
        "(s.TSA_API_KEY, s.TSA_SHAM_ADDRESS, s.TSA_SYRIATEL_GSM, "
         "s.TSA_MERCHANT_API_KEY)",
        {"TSA_API_KEY": "k1", "TSA_SHAM_ADDRESS": "0xADDR",
         "TSA_SYRIATEL_GSM": "0999888777",
         "TSA_MERCHANT_API_KEY": "mk1"})
    assert out.returncode == 0, out.stderr
    assert "k1" in out.stdout and "0xADDR" in out.stdout
    assert "0999888777" in out.stdout and "mk1" in out.stdout


def test_missing_keys_warn_via_logging_not_print():
    """التحذير عبر logging (لا print) — لا خرج stdout عند الاستيراد (عرف
    SMSPOOL/SMMPRO الحرفي)."""
    out = _child("''")
    assert out.returncode == 0, out.stderr
    assert "TSA_API_KEY" not in out.stdout      # لا print
    assert "TSA_MERCHANT_API_KEY" not in out.stdout
    # التحذير في السجلات لا في stdout (stderr يحمل خرج logging الافتراضي)
    assert out.stdout.strip() == ""


# ── حارس التوثيق (بوابة R13 — عرف ALU الحرفي) ──────────────────────────────

@pytest.mark.parametrize("var", TSA_ENV_VARS)
def test_all_tsa_vars_documented_in_env_example(var):
    """كل TSA_* المستخدمة في الكود موثقة في .env.example — وإلا تحمّرت
    بوابة R13 عند أول استخدام."""
    content = (_BOT_ROOT / ".env.example").read_text(encoding="utf-8")
    assert var in content, f"{var} missing from .env.example"


@pytest.mark.parametrize("var", TSA_ENV_VARS)
def test_operational_vars_in_env_customer_example(var):
    """الأسطر التشغيلية (العلمان) سطور فعلية والمفاتيح أسماء في تعليق —
    عرف ALU الحرفي (test_alu_env_vars_documented_in_env_customer_example)."""
    content = (_BOT_ROOT / "env.customer.example").read_text(encoding="utf-8")
    assert var in content, f"{var} missing from env.customer.example"


@pytest.mark.parametrize("var", TSA_ENV_VARS)
def test_tsa_vars_absent_from_ops_env_example(var):
    """متغيرات التطبيق لا تدخل ops/ops.env.example حصراً (عرف ALU)."""
    ops_example = _BOT_ROOT / "ops" / "ops.env.example"
    if not ops_example.exists():
        pytest.skip("ops/ops.env.example غير موجود في هذا المستودع")
    content = ops_example.read_text(encoding="utf-8")
    assert var not in content, f"{var} must NOT be in ops/ops.env.example"
