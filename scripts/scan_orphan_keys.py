#!/usr/bin/env python3
"""scripts/scan_orphan_keys.py — [V18/PHASE_8] جرد مفاتيح i18n اليتامى آلياً.

مفتاح لا يُستهلك في أي ملف `.py` (نصاً مقتبساً) = مرشح حذف — الحذف بقائمة
بيضاء بعد تدقيق يدوي في STATE.md (لا حذف أعمى — نص الخطة PHASE_8-2).

⚠️ استبعاد إلزامي (الخطة): سكربتات الإضافة التاريخية `scripts/v*_texts.py`
(مثل v9_texts.py الذي يذكر wdadm_* كنصوص إدخال تاريخية لا استهلاكاً) —
تُستثنى من جسم المسح وإلا نجا مفتاح يتيم من الكشف.

الاستخدام:
    python3 scripts/scan_orphan_keys.py            # جرد المرشحين
    python3 scripts/scan_orphan_keys.py --json     # آلي للبوابات
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
LOCALES_DIR = PROJECT_ROOT / "utils" / "locales"

# مجلات المسح: كل .py في المشروع ما عدا (نص الخطة):
#   - scripts/v*_texts.py — سكربتات إدخال تاريخية (استبعاد إلزامي)
#   - بيئات/مخرجات بناء
EXCLUDED_DIRS = {".venv", "venv", "htmlcov", "__pycache__", ".git",
                 ".pytest_cache", "build", "dist", "node_modules"}
HISTORICAL_TEXT_SCRIPTS = re.compile(r"^v\d+_texts\.py$")

# [PHASE_8 تدقيق يدوي] مفاتيح تُستهلك **ديناميكياً** (f-string بلاحقات
# محصورة) — المسح الحرفي يرى أنها يتامى وهي حية:
#   * tsaadm_setup_{which}_prompt / tsaadm_setup_what_{which} —
#     admin_pay_setup.tsa_setup_prompt/save (which ∈ sham حصراً من الواجهة
#     [V23-HUB]، وsyriatel باقٍ لرحلات FSM منتصفة العمر حصراً)
#   * [V23-HUB] tsaadm_provider_screen_syriatel + tsaadm_setup_syriatel_prompt
#     + btn_tsa_accounts حُذفت من اللغات — مسار «ضبط سيريتيل» تقاعد كله
#     (سيريتيل تُدار من لوحة الحسابات الموحّدة admin_pay_accounts).
DYNAMIC_WHITELIST = {
    "tsaadm_setup_sham_prompt",
    "tsaadm_setup_what_sham",
    "tsaadm_setup_what_syriatel",
}


def scan_corpus() -> str:
    """كل نص .py المستهلك للمفاتيح (باستثناء المذكور أعلاه)."""
    chunks: list[str] = []
    for path in sorted(PROJECT_ROOT.rglob("*.py")):
        rel = path.relative_to(PROJECT_ROOT)
        if any(part in EXCLUDED_DIRS for part in rel.parts):
            continue
        if (len(rel.parts) > 1 and rel.parts[-2] == "scripts"
                and HISTORICAL_TEXT_SCRIPTS.match(rel.parts[-1])):
            continue  # استبعاد إلزامي — نصوص إدخال تاريخية لا استهلاك
        try:
            chunks.append(path.read_text(encoding="utf-8"))
        except Exception:
            continue
    return "\n".join(chunks)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true", dest="json_out")
    args = parser.parse_args()

    ar = json.loads((LOCALES_DIR / "ar.json").read_text(encoding="utf-8"))
    en = json.loads((LOCALES_DIR / "en.json").read_text(encoding="utf-8"))
    corpus = scan_corpus()

    orphans = sorted(
        key for key in ar
        if f'"{key}"' not in corpus and f"'{key}'" not in corpus)

    if args.json_out:
        print(json.dumps({"total": len(ar), "orphans": orphans},
                         ensure_ascii=False, indent=2))
    else:
        print(f"إجمالي المفاتيح: {len(ar)} (تعادل en: {len(en)})")
        print(f"مرشحو اليتم (بلا استهلاك في أي .py): {len(orphans)}")
        for key in orphans:
            print(f"  • {key}")
    # رمز الخروج 0 دائماً — الجرد تقرير والحذف قرار يدوي موثق
    return 0


if __name__ == "__main__":
    sys.exit(main())
