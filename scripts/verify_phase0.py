#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
verify_phase0.py — التحقق الإلزامي للمرحلة 0
============================================
ينفّذ التحققين الإلزاميين قبل تسليم الـ zip:
  1. python3 -m pytest tests/ يجب أن ينتج ≥ 50 PASS
  2. python3 -m py_compile tests/*.py conftest.py يجب أن يمر

الاستخدام:
    python3 scripts/verify_phase0.py
يجب تشغيله من جذر المشروع (المجلد الذي يحتوي على main.py).
"""
from __future__ import annotations

import subprocess
import sys
import re
from pathlib import Path


def find_project_root() -> Path:
    """
    يجد جذر المشروع.
    الأولوية: مجلد الأب للسكربت (scripts/ موجود في جذر المشروع).
    الاحتياطي: cwd إذا وجد main.py أو pytest.ini فيه.
    """
    # scripts/ موجود دائماً في جذر المشروع — نستخدم موقع السكربت نفسه
    script_dir = Path(__file__).resolve().parent
    candidate = script_dir.parent
    if (candidate / "main.py").exists() or (candidate / "pytest.ini").exists():
        return candidate
    # احتياطي: cwd
    cwd = Path.cwd()
    for marker in ("main.py", "pytest.ini"):
        if (cwd / marker).exists():
            return cwd
    return candidate


def run_pytest(project_root: Path) -> tuple[int, int, int]:
    """
    يشغّل pytest tests/ ويعيد (pass_count, fail_count, error_count).
    """
    print("=" * 72)
    print("التحقق 1: python3 -m pytest tests/")
    print("=" * 72)
    result = subprocess.run(
        [
            sys.executable, "-m", "pytest",
            str(project_root / "tests"),
            "--rootdir", str(project_root),
            "-c", str(project_root / "pytest.ini"),
            "-v",
        ],
        capture_output=True,
        text=True,
        cwd=str(project_root),
    )
    # طباعة آخر 30 سطر من stdout
    output_lines = result.stdout.splitlines()
    print("\n".join(output_lines[-30:]))
    print(result.stderr[-500:] if result.stderr else "")

    # استخراج counts من السطر الأخير
    # مثال: "============= 52 passed, 5 failed in 5.61s =============="
    # أو: "============= 52 passed, 5 failed, 12 errors in 5.61s =============="
    summary_line = ""
    for line in reversed(output_lines):
        if "passed" in line or "failed" in line or "error" in line:
            summary_line = line
            break

    pass_count = 0
    fail_count = 0
    error_count = 0

    if summary_line:
        m = re.search(r"(\d+)\s+passed", summary_line)
        if m:
            pass_count = int(m.group(1))
        m = re.search(r"(\d+)\s+failed", summary_line)
        if m:
            fail_count = int(m.group(1))
        m = re.search(r"(\d+)\s+errors?", summary_line)
        if m:
            error_count = int(m.group(1))

    print(f"\n→ PASS: {pass_count} | FAIL: {fail_count} | ERROR: {error_count}")
    return pass_count, fail_count, error_count


def run_py_compile(project_root: Path) -> bool:
    """
    يشغّل py_compile على tests/*.py و conftest.py.
    يعيد True لو نجح، False لو فشل.
    """
    print("\n" + "=" * 72)
    print("التحقق 2: python3 -m py_compile tests/*.py conftest.py")
    print("=" * 72)

    # جمع كل ملفات tests/*.py
    test_files = sorted((project_root / "tests").glob("*.py"))
    conftest = project_root / "conftest.py"

    files_to_check = list(test_files) + [conftest]
    print(f"الملفات المفحوصة ({len(files_to_check)}):")
    for f in files_to_check:
        print(f"  - {f.relative_to(project_root)}")

    result = subprocess.run(
        [sys.executable, "-m", "py_compile"] + [str(f) for f in files_to_check],
        capture_output=True,
        text=True,
        cwd=str(project_root),
    )

    if result.returncode == 0:
        print("\n✓ py_compile نجح بدون أخطاء")
        return True
    else:
        print("\n✗ py_compile فشل:")
        print(result.stderr)
        return False


def main() -> int:
    project_root = find_project_root()
    print(f"جذر المشروع: {project_root}")
    print(f"Python: {sys.executable} ({sys.version.split()[0]})")

    all_good = True

    # التحقق 1: pytest
    pass_count, fail_count, error_count = run_pytest(project_root)
    pytest_pass = pass_count >= 50
    if pytest_pass:
        print(f"\n✓ التحقق 1 PASSED: {pass_count} ≥ 50 PASS")
    else:
        print(f"\n✗ التحقق 1 FAILED: {pass_count} < 50 PASS")
        all_good = False

    # التحقق 2: py_compile
    py_compile_ok = run_py_compile(project_root)
    if py_compile_ok:
        print("\n✓ التحقق 2 PASSED: py_compile نجح")
    else:
        print("\n✗ التحقق 2 FAILED: py_compile فشل")
        all_good = False

    # الملخص النهائي
    print("\n" + "=" * 72)
    print("الملخص النهائي")
    print("=" * 72)
    print(f"  pytest:    {pass_count} PASS / {fail_count} FAIL / {error_count} ERROR  →  {'✓' if pytest_pass else '✗'} ({'≥' if pytest_pass else '<'} 50)")
    print(f"  py_compile: {'✓ PASS' if py_compile_ok else '✗ FAIL'}")
    print()
    if all_good:
        print("🎉 جميع التحققات الإلزامية اجتازت بنجاح!")
        return 0
    else:
        print("⚠️ بعض التحققات فشلت — راجع التفاصيل أعلاه.")
        return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nتم الإلغاء بواسطة المستخدم.", file=sys.stderr)
        sys.exit(130)
