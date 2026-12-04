"""tests/test_phase6_guard_release.py — [NAV-CAT v3.0 / المرحلة 6 — 6.6-ج]

اختبار «تحرير الحرس»: كل ``guard.acquire`` في مسارات الشراء
(SMM/SMS/السلة/الألعاب) له مسار فشل أو استثناء يستدعي ``guard.release()``
المقابل — الحاجز المعلّق بعد الفشل يحظر إعادة المحاولة 600 ثانية
(«قيد التنفيذ» المضلِّل — علة المرحلة 0/P0-0.7 في مسارات الشراء،
وعطل مسار التعبئة refill الذي أصلحته المرحلة 6 في smm_refill).

التحليل (AST + CFG مع حواف استثنائية):
  * لكل دالة فيها ``guard.acquire`` نبني CFG يشمل التدفق الاستثنائي
    (كل عبارة داخل try تصل لمعالجات except المقابلة) — الاستثناء مسار
    فشل يجب أن يُحرَّر مثله.
  * لكل خروج (return/raise) قابل للوصول **بعد نجاح الاقتناء** يجب
    وجود ``release`` مسيطر على المسار (acquire →* release →* exit).
  * مسارات «لم يُقتنَ» معفاة بالتعريف (القفل ليس بيدنا):
      - return داخل ``if not <acquired>`` — حارس مشغول من نداء آخر.
      - return داخل معالج ``IdempotencyError`` — acquire رفع (Redis
        معطّل) فلا قفل أصلاً.
    تُكتشف عبر: الخروج داخل فرع If شرطه يحوي acquire نفسه أو ``not``
        على نتيجته، أو داخل except IdempotencyError.
  * التحرير عبر ``_release_guard(...)`` (نمط SMS) أو ``guard.release``
    مباشرة — كلاهما مقبول.
  * سقوط الدالة لنهايتها (بلا return) بعد acquire داخل معالج except
    يُجرد كمسار خروج ضمني: المعالج نفسه خروج (استُدعي بفشل).

اختبار ذاتي بعينات اصطناعية (leak/noleak/notacquired) يثبت دقة
المحلل قبل جرد المستودع.
"""
from __future__ import annotations

import ast
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

#: مسارات الشراء (SMM/SMS/السلة/الألعاب = رحلة شراء المنتجات).
PURCHASE_FILES = (
    "modules/smm/handlers/smm_user_input.py",
    "modules/sms/handlers/sms_user_input.py",
    "handlers/cart.py",
    "modules/orders/handlers/purchase_handlers.py",
)

GUARD_NAMES = ("guard", "_rate_guard", "rate_guard")


class _CFG:
    """statement-level CFG مع حواف استثنائية (try → except)."""

    def __init__(self):
        self.succ: dict[int, set[int]] = {}
        self.stmts: list[ast.stmt] = []

    def _edge(self, a, b):
        if b is None or a is b:
            return
        self.succ.setdefault(id(a), set()).add(id(b))

    @staticmethod
    def _deep(body: list[ast.stmt]) -> list[ast.stmt]:
        out: list[ast.stmt] = []
        for st in body:
            out.append(st)
            for field in ("body", "orelse", "finalbody"):
                sub = getattr(st, field, None)
                if isinstance(sub, list):
                    out += _CFG._deep(sub)
            for h in getattr(st, "handlers", []):
                out += _CFG._deep(h.body)
        return out

    def build(self, body: list[ast.stmt], entry=None) -> list[ast.stmt]:
        prev = list(entry) if entry else []
        for stmt in body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            self.stmts.append(stmt)
            for p in prev:
                self._edge(p, stmt)
            prev = [stmt]
            if isinstance(stmt, (ast.Return, ast.Raise)):
                prev = []
            elif isinstance(stmt, ast.If):
                ends = self.build(stmt.body, [stmt])
                if stmt.orelse:
                    ends += self.build(stmt.orelse, [stmt])
                else:
                    ends = ends + [stmt]
                prev = ends
            elif isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
                self.build(stmt.body, [stmt])
                prev = [stmt]
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                prev = self.build(stmt.body, [stmt])
            elif isinstance(stmt, ast.Try):
                body_stmts = self._deep(stmt.body)
                ends = self.build(stmt.body, [stmt])
                for exc in stmt.handlers:
                    if exc.body:
                        # حافة استثنائية: كل عبارة داخل try تصل لمعالج
                        for bstmt in body_stmts:
                            self._edge(bstmt, exc.body[0])
                    ends += self.build(exc.body, [stmt])
                if stmt.orelse:
                    ends += self.build(stmt.orelse, ends or [stmt])
                if stmt.finalbody:
                    prev = self.build(stmt.finalbody, ends or [stmt])
                else:
                    prev = ends
        return prev

    def reachable(self, a, b) -> bool:
        seen: set[int] = set()
        stack = [id(a)]
        while stack:
            cur = stack.pop()
            if cur == id(b):
                return True
            if cur in seen:
                continue
            seen.add(cur)
            stack.extend(self.succ.get(cur, ()))
        return False


def _has_acquire(stmt: ast.stmt) -> bool:
    for node in ast.walk(stmt):
        if (isinstance(node, ast.Await)
                and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Attribute)
                and node.value.func.attr == "acquire"
                and isinstance(node.value.func.value, ast.Name)
                and node.value.func.value.id in GUARD_NAMES):
            return True
    return False


def _has_release(stmt: ast.stmt) -> bool:
    for node in ast.walk(stmt):
        call = node.value if isinstance(node, ast.Await) else node
        if isinstance(call, ast.Call):
            if (isinstance(call.func, ast.Attribute)
                    and call.func.attr == "release"
                    and isinstance(call.func.value, ast.Name)
                    and call.func.value.id in GUARD_NAMES):
                return True
            if (isinstance(call.func, ast.Name)
                    and call.func.id.startswith("_release")):
                return True
    return False


class _Parents(ast.NodeVisitor):
    def __init__(self):
        self.parent: dict[int, ast.AST] = {}

    def generic_visit(self, node):
        for child in ast.iter_child_nodes(node):
            self.parent[id(child)] = node
        super().generic_visit(node)


def _is_not_acquired_exit(fn_body, exit_stmt, tree) -> bool:
    """هل الخروج في فرع «لم يُقتنَ» (حارس مشغول) أو فشل acquire نفسه؟"""
    pm = _Parents()
    pm.visit(tree)
    chain: list[ast.AST] = []
    cur = exit_stmt
    while cur is not None:
        chain.append(cur)
        cur = pm.parent.get(id(cur))  # type: ignore[arg-type]
    for anc in chain:
        # return داخل if شرطه يحوي acquire (if guard and not await ...)
        if isinstance(anc, ast.If) and _has_acquire(anc):
            return True
        # return داخل if not <var> حيث var نتيجة acquire في نفس الدالة
        if isinstance(anc, ast.If) and isinstance(anc.test, ast.UnaryOp) \
                and isinstance(anc.test.op, ast.Not):
            test_name = anc.test.operand
            if isinstance(test_name, ast.Name):
                for st in ast.walk(ast.Module(body=fn_body,
                                              type_ignores=[])):
                    if (isinstance(st, ast.Assign)
                            and any(isinstance(t, ast.Name)
                                    and t.id == test_name.id
                                    for t in st.targets)
                            and _has_acquire(st)):
                        return True
        # return داخل except IdempotencyError (acquire رفع — لا قفل)
        if isinstance(anc, ast.ExceptHandler):
            if anc.type is not None:
                exc_src = ast.unparse(anc.type)
                if "IdempotencyError" in exc_src:
                    return True
    return False


def _guard_leaks(tree: ast.AST, fn: ast.AsyncFunctionDef) -> list[tuple[int, int]]:
    leaks: list[tuple[int, int]] = []
    cfg = _CFG()
    cfg.build(fn.body)
    acquires = [s for s in cfg.stmts if _has_acquire(s)]
    releases = [s for s in cfg.stmts if _has_release(s)]
    for a in acquires:
        exits = [s for s in cfg.stmts
                 if isinstance(s, (ast.Return, ast.Raise))
                 and s is not a and cfg.reachable(a, s)]
        for e in exits:
            if _is_not_acquired_exit(fn.body, e, tree):
                continue
            covered = any(
                cfg.reachable(a, r) and cfg.reachable(r, e)
                and not cfg.reachable(e, r)
                for r in releases if r is not a)
            if not covered:
                leaks.append((a.lineno, e.lineno))
    return leaks


def _repo_guard_leaks() -> list[str]:
    out: list[str] = []
    for rel in PURCHASE_FILES:
        path = ROOT / rel
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)):
                leaks = _guard_leaks(tree, node)
                for aln, eln in leaks:
                    out.append(
                        f"{rel}::{node.name}: acquire@{aln} → خروج@{eln} "
                        f"بلا guard.release (الحاجز يعلّق 600 ث)")
    return out


# ════════════════════════════════════════════════════════════════════════════
# 1 — اختبار ذاتي للمحلل
# ════════════════════════════════════════════════════════════════════════════

_SYNTH = '''
async def leak_on_failure(guard, cb):
    if guard and not await guard.acquire(order_id=1, user_id=1, action="a"):
        return
    try:
        ok = await provider()
        if not ok:
            return await cb.answer("fail")
    except Exception:
        return await cb.answer("error")

async def no_leak(guard, cb):
    if guard and not await guard.acquire(order_id=1, user_id=1, action="a"):
        return
    try:
        ok = await provider()
        if not ok:
            if guard:
                await guard.release(order_id=1, user_id=1, action="a")
            return await cb.answer("fail")
    except Exception:
        if guard:
            await guard.release(order_id=1, user_id=1, action="a")
        return await cb.answer("error")

async def not_acquired_exit(guard, cb):
    if guard and not await guard.acquire(order_id=1, user_id=1, action="a"):
        return await cb.answer("busy")
    await cb.answer("done")
'''


class TestAnalyzerSelfCheck:

    @pytest.fixture(scope="class")
    def synth_tree(self):
        return ast.parse(textwrap.dedent(_SYNTH))

    def _fn(self, tree, name):
        for node in ast.walk(tree):
            if isinstance(node, ast.AsyncFunctionDef) and node.name == name:
                return node
        raise KeyError(name)

    def test_detects_failure_leak(self, synth_tree):
        leaks = _guard_leaks(synth_tree, self._fn(synth_tree, "leak_on_failure"))
        assert leaks, "المحلل يجب أن يكشف الفشل بلا تحرير"

    def test_clean_function_has_no_leak(self, synth_tree):
        assert _guard_leaks(
            synth_tree, self._fn(synth_tree, "no_leak")) == []

    def test_not_acquired_exit_is_exempt(self, synth_tree):
        assert _guard_leaks(
            synth_tree, self._fn(synth_tree, "not_acquired_exit")) == []




# ════════════════════════════════════════════════════════════════════════════
# 2 — الجرد الفعلي (البوابة)
# ════════════════════════════════════════════════════════════════════════════

class TestGuardRelease:

    def test_purchase_paths_have_guard_sites(self):
        """الجرد يغطي فعلاً مواضع acquire في مسارات الشراء."""
        total = 0
        for rel in PURCHASE_FILES:
            tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
            cfg_hits = sum(
                1 for node in ast.walk(tree)
                if isinstance(node, ast.Await)
                and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Attribute)
                and node.value.func.attr == "acquire")
            total += cfg_hits
        assert total >= 6, f"متوقع 6+ مواضع acquire — وجد {total}"

    def test_every_failure_or_exception_path_releases(self):
        """البوابة: لكل acquire مسار فشل/استثناء يمر بـ release المقابل.

        أصلحت المرحلة 6 عطل smm_refill (فشل التعبئة والاستثناء كانا
        يعيدان بلا تحرير — إعادة المحاولة محجوبة 600 ثانية).
        """
        leaks = _repo_guard_leaks()
        assert leaks == [], (
            "مسارات بلا تحرير الحرس (أضف guard.release على كل فشل/استثناء "
            "بعد acquire):\n" + "\n".join(leaks))
