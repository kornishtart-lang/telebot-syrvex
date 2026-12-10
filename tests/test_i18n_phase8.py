"""tests/test_i18n_phase8.py — حراس تطهير i18n [V18 / PHASE_8].

  1. صفر مفاتيح يتيمة (بالمسح الآلي المستثني سكربتات v*_texts — نص
     الخطة حرفياً) — الماسح نفسه هو المرجع (scripts/scan_orphan_keys.py).
  2. صفر ذكر «TSA» في نصوص رحلات الزبون (التحييد — نص الخطة: أسماء
     المفاتيح تبقى R13 والنص الظاهر للزبون يُحيَّد حصراً).
  3. التعادل الصارم بين اللغتين (يعاد برهانه هنا لا الاعتماد على عدّ
     رقمي مقدس).
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# عائلات وجه الزبون (رحلات الزبون الحية) — نصوصها محايدة بلا ذكر المزوّد
CUSTOMER_NAMESPACES = (
    "wallet_", "rech", "txid_", "purchase_", "cart_", "welcome_",
    "deposit_", "my_", "btn_", "err_", "tsa_dep_", "sms_", "smm_",
)


def _load_scanner():
    spec = importlib.util.spec_from_file_location(
        "scan_orphan_keys", PROJECT_ROOT / "scripts" / "scan_orphan_keys.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["scan_orphan_keys"] = module
    spec.loader.exec_module(module)
    return module


def test_zero_orphan_keys():
    """المسح الآلي (المستثني سكربتات v*_texts التاريخية + القائمة البيضاء
    الديناميكية الموثقة) يعيد صفر يتامى — بوابة PHASE_8/PHASE_9."""
    scanner = _load_scanner()
    ar = json.loads(
        (scanner.LOCALES_DIR / "ar.json").read_text(encoding="utf-8"))
    corpus = scanner.scan_corpus()
    orphans = sorted(
        key for key in ar
        if key not in scanner.DYNAMIC_WHITELIST
        and f'"{key}"' not in corpus and f"'{key}'" not in corpus)
    assert not orphans, f"مفاتيح يتيمة: {orphans}"


def test_no_customer_facing_tsa_mentions():
    """صفر ذكر «TSA» في قيم مفاتيح وجه الزبون (التحييد v3.0 — المزوّد
    الحي اسمه محايد أمام الزبون)."""
    for lang in ("ar", "en"):
        data = json.loads(
            (PROJECT_ROOT / "utils" / "locales" / f"{lang}.json")
            .read_text(encoding="utf-8"))
        offenders = sorted(
            key for key, value in data.items()
            if key.startswith(CUSTOMER_NAMESPACES) and "TSA" in str(value))
        assert not offenders, f"{lang}: {offenders}"


def test_strict_parity_ar_en():
    """تعادل صارم: نفس المفاتيح حرفياً في اللغتين (لا العدد وحده)."""
    ar = json.loads(
        (PROJECT_ROOT / "utils" / "locales" / "ar.json")
        .read_text(encoding="utf-8"))
    en = json.loads(
        (PROJECT_ROOT / "utils" / "locales" / "en.json")
        .read_text(encoding="utf-8"))
    assert set(ar) == set(en), (
        f"فرق المفاتيح: ar-only={sorted(set(ar) - set(en))[:8]} "
        f"en-only={sorted(set(en) - set(ar))[:8]}")
    assert len(ar) == len(en)
