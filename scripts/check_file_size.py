#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
سكربت فحص حجم ملفات Python
==========================

يفحص هذا السكربت جميع ملفات `.py` في المشروع (باستثناء `tests/` و
`__pycache__` وبيئات الافتراضية)، ويرفع `SystemExit(1)` لو تجاوز أي
ملف حد الـ 500 سطر. الهدف منع تضخم الملفات التشغيلية مستقبلاً.

الاستخدام:
    python scripts/check_file_size.py
يجب تشغيله من جذر المشروع (المجلد الذي يحتوي على `main.py`).

يعمل السكربت دون أي اعتماديات خارجية (Python 3.8+).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import List, Tuple

# ════════════════════════════════════════════════════════════════════════
# الإعدادات
# ════════════════════════════════════════════════════════════════════════

MAX_LINES: int = 500
"""الحد الأقصى المسموح به لعدد الأسطر في أي ملف `.py` تشغيلي."""

# المجلدات المستثناة من الفحص (نسبيةً لجذر المشروع)
EXCLUDED_DIRS: Tuple[str, ...] = (
    "tests",
    "__pycache__",
    ".venv",
    "venv",
    "env",
    "ENV",
    ".git",
    ".idea",
    ".vscode",
    "build",
    "dist",
    "node_modules",
    "htmlcov",
    ".pytest_cache",
)

# ملفات tests تُعفى من حد الـ 500 سطر صراحةً (يمكن أن تتجاوز)
TESTS_EXEMPT: bool = True

# رسائل موحّدة (بالعربية والإنجليزية لتسهيل التشخيص)
MSG_HEADER = "فحص حجم ملفات Python — الحد الأقصى: {max} سطر"
MSG_OK = "✓ جميع الملفات التشغيلية ضمن الحد المسموح ({max} سطر)."
MSG_FAIL = "✗ تم اكتشاف {count} ملف يتجاوز الحد المسموح ({max} سطر)."
MSG_HINT = (
    "نصيحة: قسّم الملفات الكبيرة إلى وحدات أصغر، أو أضفها لاستثناءات "
    "tests إن كانت ملفات اختبار."
)


# ════════════════════════════════════════════════════════════════════════
# الدوال المساعدة
# ════════════════════════════════════════════════════════════════════════

def find_project_root() -> Path:
    """
    يحدد جذر المشروع. إن وُجد ملف `main.py` أو `pyproject.toml` أو
    `requirements.txt` في المجلد الحالي نعتبره جذر المشروع؛ وإلا نستخدم
    المجلد الحالي مباشرةً. هذا يجعل السكربت متسامحاً مع طريقة الاستدعاء.
    """
    cwd = Path.cwd()
    markers = ("main.py", "pyproject.toml", "requirements.txt", "setup.py")
    for marker in markers:
        if (cwd / marker).exists():
            return cwd
    # إن لم نجد علامة معروفة، نعود للمجلد الحالي (نفس سلوك الإصدار السابق)
    return cwd


def is_excluded(path: Path, project_root: Path) -> bool:
    """يتحقق هل المسار يقع داخل مجلد مستثنى."""
    try:
        rel_parts = path.relative_to(project_root).parts
    except ValueError:
        return True
    for part in rel_parts:
        if part in EXCLUDED_DIRS:
            return True
    # استثناء صريح لمجلد tests
    if TESTS_EXEMPT and "tests" in rel_parts:
        return True
    return False


def count_lines(file_path: Path) -> int:
    """
    يعدّ أسطر الملف بأمان. يستخدم `errors='replace'` لتفادي انهيار
    السكربت عند وجود ملفات بترميز غير UTF-8.
    """
    try:
        with file_path.open("r", encoding="utf-8", errors="replace") as fh:
            return sum(1 for _ in fh)
    except OSError as exc:
        print(f"تحذير: تعذّر قراءة {file_path}: {exc}", file=sys.stderr)
        return 0


def collect_python_files(project_root: Path) -> List[Path]:
    """يجمع كل ملفات `.py` غير المستثناة في المشروع."""
    files: List[Path] = []
    for dirpath, dirnames, filenames in os.walk(project_root):
        # تعديل dirnames في الموقع لتسريع os.walk وتجاوز المجلدات المستثناة
        dirnames[:] = [
            d for d in dirnames
            if d not in EXCLUDED_DIRS
        ]
        for fname in filenames:
            if not fname.endswith(".py"):
                continue
            full = Path(dirpath) / fname
            if is_excluded(full, project_root):
                continue
            files.append(full)
    return files


def find_violations(project_root: Path) -> List[Tuple[Path, int]]:
    """يعيد قائمة الملفات التي تجاوزت الحد مع عدد أسطرها."""
    violations: List[Tuple[Path, int]] = []
    for py_file in collect_python_files(project_root):
        n = count_lines(py_file)
        if n > MAX_LINES:
            violations.append((py_file, n))
    # ترتيب تنازلي حسب عدد الأسطر (الأخطر أولاً)
    violations.sort(key=lambda x: x[1], reverse=True)
    return violations


def render_table(violations: List[Tuple[Path, int]], project_root: Path) -> str:
    """يُنسّق جدولاً نصياً للملفات المتجاوزة."""
    # حساب عرض الأعمدة
    rel_paths = [str(p.relative_to(project_root)) for p, _ in violations]
    col_path = max(len("الملف"), max((len(p) for p in rel_paths), default=0))
    col_lines = max(len("الأسطر"), len(str(max((n for _, n in violations), default=0))))
    col_over = max(len("التجاوز"), len(str(max((n - MAX_LINES for _, n in violations), default=0))))

    sep = "+" + "-" * (col_path + 2) + "+" + "-" * (col_lines + 2) + "+" + "-" * (col_over + 2) + "+"
    lines = [sep]
    lines.append(
        "| {hdr_path:<{w1}} | {hdr_lines:>{w2}} | {hdr_over:>{w3}} |".format(
            hdr_path="الملف", hdr_lines="الأسطر", hdr_over="التجاوز",
            w1=col_path, w2=col_lines, w3=col_over,
        )
    )
    lines.append(sep)
    for (path, n), rel in zip(violations, rel_paths):
        over = n - MAX_LINES
        lines.append(
            "| {p:<{w1}} | {n:>{w2}} | {o:>{w3}} |".format(
                p=rel, n=n, o=over,
                w1=col_path, w2=col_lines, w3=col_over,
            )
        )
    lines.append(sep)
    return "\n".join(lines)


# ════════════════════════════════════════════════════════════════════════
# نقطة الدخول
# ════════════════════════════════════════════════════════════════════════

def main() -> int:
    project_root = find_project_root()
    print(MSG_HEADER.format(max=MAX_LINES))
    print(f"جذر المشروع: {project_root}")
    print(f"المجلدات المستثناة: {', '.join(EXCLUDED_DIRS)}")
    print()

    violations = find_violations(project_root)

    if not violations:
        print(MSG_OK.format(max=MAX_LINES))
        return 0

    print(MSG_FAIL.format(count=len(violations), max=MAX_LINES))
    print()
    print(render_table(violations, project_root))
    print()
    print(MSG_HINT)
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nتم الإلغاء بواسطة المستخدم.", file=sys.stderr)
        sys.exit(130)
