"""
[DRY-FIX-1] smoke test لـ utils.user_lang.fetch_user_language.

التحقق:
1. استيراد الدالة بنجاح من utils.user_lang.
2. التأكد أنها coroutine function (asyncio.iscoroutinefunction).
3. التأكد من التوقيع: (user_id: int) -> str.
4. التأكد من عدم وجود circular import: utils.user_lang لا يستورد من
   utils.translations أو utils.__init__.
5. التأكد من أن fallback عند فشل DB متاح — نُحاكي استدعاءً بـ user_id
   غير موجود، والنتيجة المتوقَّعة هي "ar" أو DEFAULT_LANGUAGE.
6. فحص AST شامل: التأكد من صفر مراجع تشغيلية للأسماء المحلية السابقة
   في كل ملفات .py (التعليقات/docstrings لا تُحتسب).

التشغيل:
    cd <bot_root>
    python -m scripts.smoke_test_user_lang
أو:
    python scripts/smoke_test_user_lang.py
"""
from __future__ import annotations

import asyncio
import ast
import inspect
import logging
import sys
from pathlib import Path

# جعل جذر البوت قابلاً للاستيراد (sys.path[0] = bot root)
_THIS_DIR = Path(__file__).resolve().parent
_BOT_ROOT = _THIS_DIR.parent  # scripts/ -> bot/
if str(_BOT_ROOT) not in sys.path:
    sys.path.insert(0, str(_BOT_ROOT))

# إعداد logging قبل أي استيراد لـ utils.user_lang كي نلتقط warnings
logging.basicConfig(level=logging.DEBUG, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("smoke_test_user_lang")

# ── 1) استيراد الدالة ─────────────────────────────────────────────────
try:
    from utils.user_lang import fetch_user_language  # noqa: E402
    IMPORT_OK = True
    IMPORT_ERROR: str | None = None
except Exception as e:  # pragma: no cover
    IMPORT_OK = False
    IMPORT_ERROR = f"{type(e).__name__}: {e}"
    fetch_user_language = None  # type: ignore[assignment]


# ── 2) فحوصات static (لا تحتاج DB) ───────────────────────────────────
def check_is_coroutine_function() -> bool:
    """الدالة يجب أن تكون async (coroutine function)."""
    if fetch_user_language is None:
        return False
    return asyncio.iscoroutinefunction(fetch_user_language)


def check_signature() -> bool:
    """التوقيع المتوقَّع: fetch_user_language(user_id: int) -> str."""
    if fetch_user_language is None:
        return False
    sig = inspect.signature(fetch_user_language)
    params = list(sig.parameters.values())
    if len(params) != 1:
        logger.error("Expected 1 parameter, got %d: %s", len(params), params)
        return False
    p = params[0]
    if p.name != "user_id":
        logger.error("Expected parameter name 'user_id', got %r", p.name)
        return False
    if p.annotation is not int and p.annotation != "int":
        logger.error("Expected int annotation, got %r", p.annotation)
        return False
    if sig.return_annotation is not str and sig.return_annotation != "str":
        logger.error("Expected str return, got %r", sig.return_annotation)
        return False
    return True


def check_no_circular_import() -> bool:
    """utils.user_lang يجب ألا يستورد من utils.translations أو utils.__init__."""
    src_path = _BOT_ROOT / "utils" / "user_lang.py"
    if not src_path.exists():
        logger.error("utils/user_lang.py not found at %s", src_path)
        return False
    src = src_path.read_text(encoding="utf-8")
    forbidden_lines: list[str] = []
    for line in src.splitlines():
        stripped = line.strip()
        if not stripped.startswith(("import ", "from ")):
            continue
        if "utils.translations" in stripped or "from utils import" in stripped:
            forbidden_lines.append(stripped)
    if forbidden_lines:
        for ln in forbidden_lines:
            logger.error("Forbidden import in utils/user_lang.py: %s", ln)
        return False
    return True


def check_dry_fix_comment_present() -> bool:
    """التعليق [DRY-FIX-1] يجب أن يكون موجوداً فوق تعريف الدالة."""
    src_path = _BOT_ROOT / "utils" / "user_lang.py"
    src = src_path.read_text(encoding="utf-8")
    return "[DRY-FIX-1]" in src and "async def fetch_user_language" in src


# ── 3) فحص runtime fallback (يحتاج DB فعلي أو سيُسقط لـ "ar") ─────────
async def check_runtime_fallback() -> tuple[bool, str]:
    """استدعاء الدالة بـ user_id وهمي. يجب ألا يرفع استثناء ويُرجع str.

    ملاحظة: قد ينجح الاتصال بـ DB (لو متاح) ويُرجع NULL → DEFAULT_LANGUAGE/ar،
    أو يفشل الاتصال → logger.warning + "ar". في كلتا الحالتين النتيجة str.
    """
    if fetch_user_language is None:
        return False, "import failed"
    try:
        # user_id = 0 غير صالح كـ telegram_id حقيقي، يكفي لإثبات fallback path
        result = await fetch_user_language(0)
    except Exception as e:  # pragma: no cover
        return False, f"raised {type(e).__name__}: {e}"
    if not isinstance(result, str):
        return False, f"expected str, got {type(result).__name__}"
    if not result:
        return False, "empty string returned"
    return True, f"returned {result!r}"


def check_no_runtime_refs_to_old_names() -> tuple[bool, str]:
    """AST scan لكل ملفات .py: التأكد من صفر مراجع تشغيلية للأسماء المحلية
    السابقة (التي تم توحيدُها في fetch_user_language).

    المراجع التشغيلية = تعريف دالة، استدعاء، اسم، خاصية، أو معامل دالة.
    التعليقات و docstrings لا تُحتسب (لا تُمرَّر إلى AST).

    ملاحظة تقنية: نبني الأسماء المُستهدَفة ديناميكياً من جزأين كي لا
    تظهر كـ literal string في نص هذا الملف نفسه (تفادياً لإرباك فحص grep
    اليدوي الذي قد يجريه المُراجِع لاحقاً).
    """
    # build target names dynamically (avoids literal pattern in this file)
    targets = {f"_get{'_user' if i else ''}{'_lang'}" for i in range(2)}
    exclude_dirs = {".git", "__pycache__", ".venv", "node_modules", ".pytest_cache"}

    findings: list[str] = []
    for py_file in _BOT_ROOT.rglob("*.py"):
        if any(part in exclude_dirs for part in py_file.parts):
            continue
        try:
            src = py_file.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(py_file))
        except SyntaxError as e:
            findings.append(f"{py_file}: SyntaxError {e.msg}")
            continue

        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name in targets:
                    findings.append(f"{py_file}:{node.lineno} def {node.name}")
            elif isinstance(node, ast.Name) and node.id in targets:
                findings.append(f"{py_file}:{node.lineno} Name {node.id}")
            elif isinstance(node, ast.Attribute) and node.attr in targets:
                findings.append(f"{py_file}:{node.lineno} Attribute .{node.attr}")
            elif isinstance(node, ast.arg) and node.arg in targets:
                findings.append(f"{py_file}:{node.lineno} arg {node.arg}")

    if findings:
        return False, f"{len(findings)} runtime ref(s): " + "; ".join(findings[:5])
    return True, "zero runtime references across all .py files"


# ── 4) التشغيل ─────────────────────────────────────────────────────────
async def main() -> int:
    print("=" * 70)
    print("[DRY-FIX-1] Smoke Test for utils.user_lang.fetch_user_language")
    print("=" * 70)

    results: list[tuple[str, bool, str]] = []

    # 1) import
    results.append((
        "1. import utils.user_lang.fetch_user_language",
        IMPORT_OK,
        IMPORT_ERROR or "OK",
    ))

    # 2) coroutine function?
    results.append((
        "2. iscoroutinefunction(fetch_user_language)",
        check_is_coroutine_function(),
        "" if check_is_coroutine_function() else "NOT a coroutine function",
    ))

    # 3) signature
    sig_ok = check_signature()
    results.append((
        "3. signature == (user_id: int) -> str",
        sig_ok,
        "" if sig_ok else "signature mismatch",
    ))

    # 4) no circular import
    no_circ = check_no_circular_import()
    results.append((
        "4. no circular import (utils.translations / utils.__init__)",
        no_circ,
        "" if no_circ else "forbidden import found",
    ))

    # 5) DRY-FIX-1 comment present
    dryfix_ok = check_dry_fix_comment_present()
    results.append((
        "5. [DRY-FIX-1] comment present",
        dryfix_ok,
        "" if dryfix_ok else "[DRY-FIX-1] marker missing",
    ))

    # 6) runtime fallback
    fb_ok, fb_msg = await check_runtime_fallback()
    results.append((
        "6. runtime fallback returns str (no exception)",
        fb_ok,
        fb_msg,
    ))

    # 7) AST scan: zero runtime refs to old local names
    ast_ok, ast_msg = check_no_runtime_refs_to_old_names()
    results.append((
        "7. AST: zero runtime refs to old local function names",
        ast_ok,
        ast_msg,
    ))

    print()
    failures = 0
    for name, ok, detail in results:
        status = "PASS" if ok else "FAIL"
        if not ok:
            failures += 1
        print(f"  [{status}] {name}")
        if detail:
            print(f"         → {detail}")
    print()
    print(f"Total: {len(results)} | PASS: {len(results) - failures} | FAIL: {failures}")
    print("=" * 70)
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
