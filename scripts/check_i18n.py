#!/usr/bin/env python3
"""
scripts/check_i18n.py
يتحقق من أن ar.json و en.json متزامنان — نفس المفاتيح، هيكل مسطّح، لا قيم متداخلة.

الاستخدام:
    python3 scripts/check_i18n.py                # فحص
    python3 scripts/check_i18n.py --fix          # إصلاح بإضافة [[NEEDS_TRANSLATION]]
    python3 scripts/check_i18n.py --json         # إخراج JSON للـ CI/CD
"""
import json
import sys
import argparse
from pathlib import Path

SCRIPT_DIR   = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
LOCALES_DIR  = PROJECT_ROOT / "utils" / "locales"
SUPPORTED    = ["ar", "en"]


def load(lang: str) -> dict:
    path = LOCALES_DIR / f"{lang}.json"
    if not path.exists():
        print(f"❌ ملف مفقود: {path}")
        sys.exit(1)
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save(lang: str, data: dict) -> None:
    path = LOCALES_DIR / f"{lang}.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"  💾 حُفظ: {path}")


def check(fix: bool = False, json_out: bool = False) -> bool:
    data = {lang: load(lang) for lang in SUPPORTED}
    all_keys = set()
    for d in data.values():
        all_keys.update(d.keys())

    missing = {lang: sorted(all_keys - set(data[lang].keys())) for lang in SUPPORTED}
    nested  = {lang: [k for k, v in data[lang].items() if isinstance(v, dict)]
               for lang in SUPPORTED}
    non_str = {lang: [k for k, v in data[lang].items() if not isinstance(v, str)]
               for lang in SUPPORTED}

    has_errors = (
        any(v for v in missing.values()) or
        any(v for v in nested.values())  or
        any(v for v in non_str.values())
    )

    if json_out:
        import json as _json
        print(_json.dumps({
            "ok": not has_errors,
            "total_keys": len(all_keys),
            "missing": missing,
            "nested_errors": nested,
            "non_string_values": non_str,
        }, ensure_ascii=False, indent=2))
        return not has_errors

    if not has_errors:
        print(f"✅ All keys in sync — {len(all_keys)} مفتاحاً في {len(SUPPORTED)} لغات")
        return True

    print(f"\n{'='*60}")
    print("⚠️  أخطاء i18n مكتشفة")
    print(f"{'='*60}")

    for lang, keys in missing.items():
        if keys:
            print(f"\n❌ مفاتيح ناقصة في {lang}.json ({len(keys)}):")
            for k in keys:
                ref = next((f"  ← من {ol}: \"{data[ol][k][:60]}\""
                            for ol in SUPPORTED if ol != lang and k in data[ol]), "")
                print(f"   • \"{k}\"{ref}")

    for lang, keys in nested.items():
        if keys:
            print(f"\n🔴 قيم متداخلة (خطأ هيكلي) في {lang}.json:")
            for k in keys:
                print(f"   • \"{k}\" — يجب أن تكون نصاً مباشراً")

    for lang, keys in non_str.items():
        if keys:
            print(f"\n🟠 قيم غير نصية في {lang}.json:")
            for k in keys:
                print(f"   • \"{k}\": {type(data[lang][k]).__name__}")

    if fix and any(v for v in missing.values()):
        print(f"\n{'='*60}")
        print("🔧 وضع الإصلاح — إضافة [[NEEDS_TRANSLATION]]")
        for lang, keys in missing.items():
            if keys:
                for k in keys:
                    ref_val = next((data[ol][k] for ol in SUPPORTED
                                    if ol != lang and k in data[ol]), None)
                    data[lang][k] = (f"[[NEEDS_TRANSLATION: {ref_val}]]"
                                     if ref_val else "[[NEEDS_TRANSLATION]]")
                save(lang, data[lang])
        print("\n⚠️  أضف الترجمات الصحيحة قبل النشر!")

    return False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--fix",  action="store_true")
    parser.add_argument("--json", action="store_true", dest="json_out")
    args = parser.parse_args()
    sys.exit(0 if check(fix=args.fix, json_out=args.json_out) else 1)


if __name__ == "__main__":
    main()
