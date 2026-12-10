"""tests/test_phase6_one_answer.py — [NAV-CAT v3.0 / المرحلة 6 — 6.6-أ]

اختبار «إجابة واحدة» التحسسي (القاعدة الحاكمة R14 / جذر P-57):
تيليجرام تجيز ``callback.answer()`` واحدة لكل استعلام — أي مسارين
قابلين للتنفيذ على نفس الاستعلام داخل معالج واحد يكسر إعادة إرسال SMS
وإلغاء SMM (رفع TelegramBadRequest عند الإجابة الثانية ← وسيط الأخطاء
يمحو حالة FSM ويبلّغ «🚨 خطأ فني»).

الجرد آلي (AST + CFG على مستوى العبارات):
  * كل معالج callback_query في ``modules/`` **و``handlers/``** (السلة
    والتنقل مسارات زبون أيضاً — أوسع من نص الخطة عمداً).
  * يُنسب كل ``<callback>.answer(...)`` إلى أعمق عبارة حاوية (ast.Expr)
    — العبارات المركبة (if/try) عُقد تدفق لا تحمل أجوبة.
  * CFG عادي (بلا حواف استثنائية): حافتا if/elif/else حصريتان، وكل
    فرع ينتهي بـ return/raise يقطع المسار. المسارَان «قابلان للتنفيذ
    معاً» فقط إذا وصل أحدهما للآخر عبر التدفق العادي.
  * الاستدعاء الملفوف في ``answer_once(...)`` معفي — هو عقد الإجابة
    الواحدة (utils/callback_answers.py).
  * ``try``/``except`` المتتاليان (جواب في try وجواب في except) ليسا
    «معاً» في نفس التشغيل: الإجابة في except لا تصل إلا إذا فشلت
    الأولى أصلاً — هذا النمط يوثَّق هنا كقرار تحليل مدروس.

اختبار ذاتي: أنماط اصطناعية (bad/good/branch/guarded) تثبت دقة المحلل
قبل جرد المستودع — المحلل الذي لا يكشف العينة السيئة عديم القيمة.
"""
from __future__ import annotations

import ast
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCAN_DIRS = ("modules", "handlers")


# ════════════════════════════════════════════════════════════════════════════
# محلل CFG (نفس منطق المسبار المعتمد في المرحلة 6 — بلا محتوى مستودع)
# ════════════════════════════════════════════════════════════════════════════

def _is_callback_handler(fn: ast.AsyncFunctionDef) -> bool:
    """هل الدالة معالج callback_query (زخرفة *.callback_query)؟"""
    for dec in fn.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        parts: list[str] = []
        node = target
        while isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        if isinstance(node, ast.Name):
            parts.append(node.id)
        if ".".join(reversed(parts)).endswith("callback_query"):
            return True
    return False


class _CFG:
    """statement-level CFG — التدفق العادي (حافة حصرية للفروع، قطع عند
    return/raise، حلقة تصل لما بعدها)."""

    def __init__(self):
        self.succ: dict[int, set[int]] = {}
        self.stmts: list[ast.stmt] = []

    def _edge(self, a, b):
        if b is None or a is b:
            return
        self.succ.setdefault(id(a), set()).add(id(b))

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
                body_ends = self.build(stmt.body, [stmt])
                # خروج الحلقة: كل عبارات الجسم تصل للعبارة التالية بعد الحلقة
                for deep in self._deep(stmt):
                    for p in ([stmt] + body_ends):
                        self._edge(p, deep)
                prev = [stmt]
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                prev = self.build(stmt.body, [stmt])
            elif isinstance(stmt, ast.Try):
                ends = self.build(stmt.body, [stmt])
                for exc in stmt.handlers:
                    ends += self.build(exc.body, [stmt])
                if stmt.orelse:
                    ends += self.build(stmt.orelse, ends or [stmt])
                if stmt.finalbody:
                    prev = self.build(stmt.finalbody, ends or [stmt])
                else:
                    prev = ends
        return prev

    def _deep(self, node):
        out = []
        for st in ast.walk(node):
            if isinstance(st, ast.stmt) and st is not node:
                out.append(st)
        return out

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


def _raw_answers(stmt: ast.stmt, cb_name: str) -> list[ast.Call]:
    """استدعاءات <cb_name>.answer( الخام داخل العبارة — ما عدا داخل
    answer_once(...) (معفي بعقد R14)."""
    found: list[ast.Call] = []
    for node in ast.walk(stmt):
        if (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "answer"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == cb_name):
            found.append(node)
    if not found:
        return []
    wrapped: set[int] = set()
    for node in ast.walk(stmt):
        if (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "answer_once"):
            for sub in ast.walk(node):
                wrapped.add(id(sub))
    return [f for f in found if id(f) not in wrapped]


def _violations_of(fn: ast.AsyncFunctionDef) -> list[tuple[int, int]]:
    """أزواج (سطر، سطر) لإجابتين خام قابلتين للتنفيذ على نفس الاستعلام."""
    cb = fn.args.args[0].arg if fn.args.args else ""
    if not cb:
        return []
    cfg = _CFG()
    cfg.build(fn.body)
    holders = [s for s in cfg.stmts
               if isinstance(s, ast.Expr) and _raw_answers(s, cb)]
    pairs: list[tuple[int, int]] = []
    for i in range(len(holders)):
        for j in range(i + 1, len(holders)):
            s1, s2 = holders[i], holders[j]
            if cfg.reachable(s1, s2) or cfg.reachable(s2, s1):
                pairs.append((s1.lineno, s2.lineno))
    return pairs


def _repo_violations() -> list[str]:
    out: list[str] = []
    for d in SCAN_DIRS:
        for path in sorted((ROOT / d).rglob("*.py")):
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if (isinstance(node, ast.AsyncFunctionDef)
                        and _is_callback_handler(node)):
                    for a, b in _violations_of(node):
                        out.append(
                            f"{path.relative_to(ROOT)}::{node.name} "
                            f"(def@{node.lineno}): raw callback.answer() "
                            f"عند {a} و{b} — مساران قابلان للتنفيذ معاً "
                            f"(R14/P-57) — استخدم answer_once()")
    return out


def _count_handlers() -> int:
    total = 0
    for d in SCAN_DIRS:
        for path in (ROOT / d).rglob("*.py"):
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if (isinstance(node, ast.AsyncFunctionDef)
                        and _is_callback_handler(node)):
                    total += 1
    return total


# ════════════════════════════════════════════════════════════════════════════
# 1 — الاختبار الذاتي للمحلل (عيّنات اصطناعية تحبس دقته)
# ════════════════════════════════════════════════════════════════════════════

_SYNTH = textwrap.dedent('''
    router = Router()

    @router.callback_query(lambda c: c.data)
    async def bad_sequential(callback, state):
        await callback.answer()
        result = await provider_call()
        if not result:
            await callback.answer("err")
            return
        await callback.message.edit_text("ok")

    @router.callback_query(lambda c: c.data)
    async def good_answer_once(callback, state):
        await answer_once(callback)
        result = await provider_call()
        if not result:
            await answer_once(callback, "err")
            return

    @router.callback_query(lambda c: c.data)
    async def branch_exclusive(callback, state):
        if flag:
            await callback.answer("a")
        else:
            await callback.answer("b")
            return
        await callback.message.edit_text("x")

    @router.callback_query(lambda c: c.data)
    async def guarded_early_return(callback, state):
        if not ok:
            await callback.answer("no")
            return
        await callback.message.edit_text("y")
        await answer_once(callback)

    @router.callback_query(lambda c: c.data)
    async def bad_after_if_fallthrough(callback, state):
        await callback.answer()
        if not result:
            await callback.answer("err")
        await callback.message.edit_text("x")
''')


class TestAnalyzerSelfCheck:

    @pytest.fixture(scope="class")
    def synth_tree(self):
        return ast.parse(_SYNTH)

    def _fn(self, tree, name):
        for node in ast.walk(tree):
            if isinstance(node, ast.AsyncFunctionDef) and node.name == name:
                return node
        raise KeyError(name)

    def test_detects_sequential_double_answer(self, synth_tree):
        pairs = _violations_of(self._fn(synth_tree, "bad_sequential"))
        assert pairs, "المحلل يجب أن يكشف الإجابتين المتتاليتين (نمط P-57)"

    def test_detects_fallthrough_after_if(self, synth_tree):
        pairs = _violations_of(self._fn(synth_tree, "bad_after_if_fallthrough"))
        assert pairs, "إجابة بعد إجابة داخل if بلا return — كلاهما ينفذ"

    def test_answer_once_exempt(self, synth_tree):
        assert _violations_of(self._fn(synth_tree, "good_answer_once")) == []

    def test_exclusive_branches_ok(self, synth_tree):
        assert _violations_of(self._fn(synth_tree, "branch_exclusive")) == []

    def test_guarded_early_return_ok(self, synth_tree):
        assert _violations_of(self._fn(synth_tree, "guarded_early_return")) == []


# ════════════════════════════════════════════════════════════════════════════
# 2 — الجرد الفعلي للمستودع (البوابة)
# ════════════════════════════════════════════════════════════════════════════

class TestRepoOneAnswer:

    def test_handlers_inventory_is_not_empty(self):
        """الجرد يغطي فعلاً معالجات (وليس مجرد ملفات فارغة)."""
        count = _count_handlers()
        assert count > 200, f"متوقع 200+ معالج callback_query — وجد {count}"

    def test_no_handler_answers_twice_on_same_query(self):
        """R14/P-57: لا معالج فيه مسارا إجابة خام قابلا التنفيذ معاً.

        يشمل المواضع السبعة المصلحة من P-57 (SMS resend/cancel + شاشات
        كتالوج SMM) — أي تراجع جديد يظهر هنا بالاسم والسطر.
        """
        violations = _repo_violations()
        assert violations == [], (
            "انتهاكات «إجابة واحدة» (استخدم answer_once من "
            "utils/callback_answers.py):\n" + "\n".join(violations))
