"""tests/test_phase6_zero_dead_screens.py — [NAV-CAT v3.0 / المرحلة 6 — 6.2]

اختبار جرد «صفر شاشات ميتة» لمسارات متجر الزبون (SMM/SMS/الألعاب/السلة/
الشراء): كل شاشة رسالة (``message.answer``/``message.edit_text``) بعد
عملية نهاية أو خطأ يجب أن تحمل ``reply_markup`` — لا نص ميت بلا أزرار
(شاشة النهاية الميتة كانت علة مكررة: P-74/P-12 وغيرها).

التعريفات (تحليلية، AST + CFG):
  * «شاشة رسالة»: ``answer``/``edit_text`` مستقبلها كائن رسالة (``message``
    أو ``*.message``) — toast الكولباك (``callback.answer``) واستجابة
    inline (``query.answer``) ليستا شاشات، وتحرير داخل ``try/except: pass``
    عابر مقبول عرفاً.
  * «بعد عملية نهاية/خطأ»: الاستدعاء داخل معالج ``except``، أو عبارة
    الاستدعاء يليها ``return``/``raise`` مباشرة في كتلتها (نهاية مسار)،
    أو يسبقها ``state.clear()``/``set_state(None)`` في نفس الفرع.

قائمة الاستثناءات الموثقة (DOCUMENTED_EXCLUSIONS) — مواضع مقصودة بلا
لوحة، كلٌّ بسبب مسجَّل. أي موضع جديد بلا لوحة وغير مدرج = فشل البوابة.
المواضع المدرجة كلها من صنف «إعادة مطالبة إدخال حية»: حالة FSM باقية
(الرحلة لم تنتهِ) والمستخدم يكمل الكتابة — رسالة المطالبة الأصلية بأزرار
الإلغاء (R2) ما تزال ظاهرة أعلى المحادثة، فالرسالة الجديدة تلميح خطأ
للمدخلة الأخيرة لا شاشة نهاية.
"""
from __future__ import annotations

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent

#: ملفات مسارات متجر الزبون (SMM/SMS/الألعاب/السلة/رحلة الشراء).
CUSTOMER_FILES = (
    "modules/smm/handlers/smm_catalog_handlers.py",
    "modules/smm/handlers/smm_user_handlers.py",
    "modules/smm/handlers/smm_user_input.py",
    "modules/sms/handlers/sms_catalog_handlers.py",
    "modules/sms/handlers/sms_user_handlers.py",
    "modules/sms/handlers/sms_user_input.py",
    "modules/products/handlers/products.py",
    "handlers/cart.py",
    "modules/orders/handlers/purchase_handlers.py",
)

#: الاستثناءات الموثقة: (ملف، رقم السطر) -> السبب. تحدَّث عند تحرير
#: الملفات المجاورة (الأرقام حساسة للتحرير — هذا مقصود: يجبر مراجعة
#: الالتزام عند كل تغيير).
DOCUMENTED_EXCLUSIONS: dict[tuple[str, int], str] = {
    # ── إعادة مطالبة بحث فارغ (SMM) — حالة انتظار البحث حية ──────────
    ("modules/smm/handlers/smm_catalog_handlers.py", 687):
        "إعادة مطالبة بحث فارغ — SmmState.waiting_search_query باقية "
        "ورسالة المطالبة الأصلية (بزر إلغاء R2) ظاهرة أعلاها",
    # ── رابط غير صالح (SMM) — رحلة الشراء حية ─────────────────────────
    ("modules/smm/handlers/smm_user_handlers.py", 424):
        "تلميح رابط غير صالح — SmmState.waiting_link باقية والرحلة تكمل",
    # ── كمية غير صالحة (SMM) — رحلة الشراء حية ────────────────────────
    ("modules/smm/handlers/smm_user_handlers.py", 544):
        "تلميح كمية غير صالحة — SmmState.waiting_quantity باقية",
    # ── إعادة مطالبة بحث فارغ (SMS) ────────────────────────────────────
    ("modules/sms/handlers/sms_catalog_handlers.py", 313):
        "إعادة مطالبة بحث فارغ — SmsState.waiting_search_query باقية",
    # ── بحث المتجر: مدخل غير نصي ───────────────────────────────────────
    ("modules/products/handlers/products.py", 79):
        "تلميح «أرسل نصاً» — حالة FSM للبحث باقية (رحلة حية)",
    # ── رفض المدخل غير النصي في رحلة الشراء (S7) ──────────────────────
    ("modules/orders/handlers/purchase_handlers.py", 109):
        "_reject_non_text — تلميح أثناء حالة PurchaseFSM حية (الرحلة "
        "لا تُقتل — هذا إصلاح S-07 نفسه)",
    # ── معرف لاعب غير صالح (الرحلة حية) ────────────────────────────────
    ("modules/orders/handlers/purchase_handlers.py", 397):
        "معرف لاعب غير صالح — PurchaseFSM.waiting_for_player_id باقية",
    ("modules/orders/handlers/purchase_handlers.py", 402):
        "معرف لاعب طويل — نفس الحالة الباقية",
    ("modules/orders/handlers/purchase_handlers.py", 407):
        "معرف لاعب بصيغة مرفوضة — نفس الحالة الباقية",
    # ── سيرفر غير صالح (الرحلة حية) ────────────────────────────────────
    ("modules/orders/handlers/purchase_handlers.py", 1127):
        "سيرفر غير صالح — PurchaseFSM.waiting_for_server_id باقية",
    ("modules/orders/handlers/purchase_handlers.py", 1144):
        "زون MLBB غير مطابق — نفس الحالة الباقية (قرار M-09 الموثّق)",
    # ── اسم لاعب غير صالح (الرحلة حية) ────────────────────────────────
    ("modules/orders/handlers/purchase_handlers.py", 1179):
        "اسم لاعب غير صالح — PurchaseFSM.waiting_for_player_name باقية",
}

MSG_NAMES = {"message", "msg"}


def _is_message_screen(call: ast.Call) -> bool:
    """شاشة رسالة (ليست toast كولباك ولا استجابة inline)."""
    base = call.func.value
    if isinstance(base, ast.Attribute) and base.attr in ("message", "event"):
        return True
    if (isinstance(base, ast.Attribute)
            and isinstance(base.value, ast.Attribute)
            and base.value.attr in ("message", "event")):
        return True
    if isinstance(base, ast.Name) and base.id in MSG_NAMES:
        return True
    return False


class _Parents(ast.NodeVisitor):
    def __init__(self):
        self.parent: dict[int, ast.AST] = {}

    def generic_visit(self, node):
        for child in ast.iter_child_nodes(node):
            self.parent[id(child)] = node
        super().generic_visit(node)


def _ancestors(tree: ast.AST, node: ast.AST) -> list[ast.AST]:
    pm = _Parents()
    pm.visit(tree)
    chain: list[ast.AST] = []
    cur: ast.AST | None = node
    while cur is not None:
        chain.append(cur)
        cur = pm.parent.get(id(cur))
    return chain


def _in_except(ancestors: list[ast.AST]) -> bool:
    return any(isinstance(a, ast.ExceptHandler) for a in ancestors)


def _terminated_after(ancestors: list[ast.AST], stmt: ast.stmt) -> bool:
    """عبارة الاستدعاء يليها return/raise مباشرة في كتلتها (نهاية مسار)."""
    idx = next(i for i, a in enumerate(ancestors) if a is stmt)
    for anc in ancestors[idx:]:
        for field in ("body", "orelse", "finalbody"):
            body = getattr(anc, field, None)
            if isinstance(body, list) and stmt in body:
                i = body.index(stmt)
                if i + 1 < len(body) and isinstance(
                        body[i + 1], (ast.Return, ast.Raise)):
                    return True
        if isinstance(anc, ast.ExceptHandler) and stmt in anc.body:
            i = anc.body.index(stmt)
            if i + 1 < len(anc.body) and isinstance(
                    anc.body[i + 1], (ast.Return, ast.Raise)):
                return True
    return False


def _dead_screens() -> list[tuple[str, int, str]]:
    """جرد الشاشات الميتة (سياق نهاية/خطأ بلا reply_markup)."""
    dead: list[tuple[str, int, str]] = []
    for rel in CUSTOMER_FILES:
        path = ROOT / rel
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("edit_text", "answer")
                    and _is_message_screen(node)):
                continue
            if any(kw.arg == "reply_markup" for kw in node.keywords):
                continue
            ancestors = _ancestors(tree, node)
            stmt = next((a for a in ancestors if isinstance(a, ast.stmt)),
                        None)
            if stmt is None:
                continue
            if _in_except(ancestors) or _terminated_after(ancestors, stmt):
                if (rel, node.lineno) not in DOCUMENTED_EXCLUSIONS:
                    dead.append((rel, node.lineno, node.func.attr))
    return dead


def _stale_exclusions() -> list[tuple[str, int]]:
    """استثناءات مدرجة لم يعد موضعها بلا لوحة (تحرير/إصلاح لاحق)."""
    stale: list[tuple[str, int]] = []
    for (rel, lineno) in DOCUMENTED_EXCLUSIONS:
        path = ROOT / rel
        if not path.exists():
            stale.append((rel, lineno))
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        hit = any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("edit_text", "answer")
            and node.lineno == lineno
            and _is_message_screen(node)
            and not any(kw.arg == "reply_markup" for kw in node.keywords)
            for node in ast.walk(tree))
        if not hit:
            stale.append((rel, lineno))
    return stale


class TestZeroDeadScreens:

    def test_customer_paths_have_no_dead_terminal_screens(self):
        """البوابة: لا شاشة نهاية/خطاء بلا أزرار في مسارات الزبون.

        المواضع المصلحة في المرحلة 6 نفسها (أضيفت لها لوحات سياقية):
        فشل بطاقة خدمة SMM (retry+home)، فشل بحث SMM/SMS (رجوع+home)،
        خطأ بحث الألعاب، خطأ عرض السلة، خطأ الكوبون، حظر الحساب،
        المنتج غير المتاح بعد مسح الحالة.
        """
        dead = _dead_screens()
        assert dead == [], (
            "شاشات ميتة (أضف reply_markup أو وثّق الاستثناء في "
            "DOCUMENTED_EXCLUSIONS):\n"
            + "\n".join(f"  {f}:{ln} .{attr}()" for f, ln, attr in dead))

    def test_documented_exclusions_are_still_relevant(self):
        """نظافة القائمة: لا استثناء معلَّق لموضع أصبح يحمل لوحة —
        القائمة عقود حية لا مقبرة."""
        stale = _stale_exclusions()
        assert stale == [], (
            "استثناءات موثقة لم تعد تنطبق (الموضع صار يحمل reply_markup "
            "أو تحرّك — حدّث الأرقام والأسباب):\n"
            + "\n".join(f"  {f}:{ln}" for f, ln in stale))

    def test_scope_covers_all_customer_shop_paths(self):
        """نطاق الجرد يشمل فعلاً كل مسارات متجر الزبون."""
        for rel in CUSTOMER_FILES:
            assert (ROOT / rel).exists(), f"ملف مسار زبون مفقود: {rel}"
        # المسارات الأربعة: SMM، SMS، الألعاب، السلة/الشراء
        assert any("smm" in f for f in CUSTOMER_FILES)
        assert any("sms" in f for f in CUSTOMER_FILES)
        assert any("products" in f for f in CUSTOMER_FILES)
        assert any(("cart" in f or "orders" in f)
                   for f in CUSTOMER_FILES)
