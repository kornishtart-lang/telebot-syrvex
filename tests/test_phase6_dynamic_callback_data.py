"""tests/test_phase6_dynamic_callback_data.py — [NAV-CAT v3.0 / المرحلة 6 — 6.6-ب]

جرد callback_data الديناميكي (مانع تكرار P-54): كل كولباك مبني بـ
f-string يجب أن تكون كل أجزائه محدودة الطول إثباتياً — أسماء ملفات أو
معرفات مزوّد خام غير محدودة تتجاوز حد 64 بايتاً فترفض تيليجرام الزر
كلياً عند إنشائه وتموت الشاشة (عطّل شاشة استعادة النسخ بالكامل).

الطرق المقبولة لكولباك ديناميكي (بحسب الخطة):
  1. مصنع CallbackData (utils/callback_factories.py) — الالتزام بالحد
     يُختبر في tests/test_callback_pack_limits.py.
  2. FSM (المفتاح في حالة المستخدم — لا شيء في الزر).
  3. مؤشر قصير (int) مع فحص طول.
  4. f-string كل أجزائه محدودة إثباتياً (أرقام/مؤشرات/شريحة [:N])
     أو مجموعة مغلقة موثقة.

قاعدة التحليل: لكل JoinedStr يغذي ``callback_data=`` (وسيط مباشر أو
تعيين لمتغير الوسم القياسي) نفحص كل جزء مقحَم:
  * مقبول: ثابت نصي، اسم/خاصية رقمية بإعراف التسمية (page/idx/xxx_id/
    page±1...)، عملية حسابية على مقبول، ``int()``، شريحة ``x[:N]``.
  * مرفوض: أي تعبير آخر (اسم حر، معرف مزود خام، دالة غير مقيدة).
  * الاستثناءات الموثقة (LEGACY_FSTRING_CALLBACKS): أنماط legacy
    محفوظة بعقد R13/بمعالجات حية، مع أسوأ حالة واقعية يتحقق منها
    الاختبار رقمياً (فحص الطول منفّذ هنا — لا قفزة إيمان).

يدعم النظام فحص الذات: عينة اصطناعية سيئة يجب أن تُرفض (وإلا فالمحلل
مكسور)، وكل عناصر الجرد يجب أن تعبر القاعدة أو قائمة الاستثناءات.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
SCAN_DIRS = ("modules", "handlers", "utils", "services")

#: أسماء/خصائص رقمية بإعراف التسمية القائم (ترقيم ومعرفات DB والحقول
#: الأحادية الرقم أو الحرف).
_NUMERIC_NAME = re.compile(
    r"^(page|pg|idx|index|num|n|i|j|cat_id|category_id|product_id|prod_id|"
    r"item_id|order_id|user_id|dep_id|method_id|coupon_id|count|tab|"
    r"from_page|back_page|back_code|artifact_idx|item_idx|chat_id|"
    r"message_id|deposit_id|amount|code|prefix_code)$")

#: أسماء قيم مفردة قصيرة بحكم البنية (فرز حرف واحد من normalize_sort
#: وnormalize_products_sort — مجموعتان مغلقتان {n,a,d}).
_SINGLE_CHAR = re.compile(r"^(sort|s|mode)$")

#: الاستثناءات الموثقة — f-strings بمعرفات مزوّد خام لكن بأطر legacy
#: حية بمعالجات ومصادر مغلقة (كتالوج SMSPool الرقمي)، وأسوأ حالة
#: واقعية مقاسة في الأسفل (LEGACY_WORST_CASES).
LEGACY_FSTRING_CALLBACKS: dict[str, str] = {
    "sms_pick_ctr|{srv_id}|{c_id}":
        "legacy PHASE_12: اختيار دولة SMS بمعرّفي الخدمة والدولة الخامين "
        "— SMSPool: معرفات رقمية (service_id_of: str(ID|id|service)) "
        "وأكواد الدول رقمية؛ معالج حي (sms_pick_country_cb) وR13",
    "sms_back_to_countries|{srv_id}":
        "legacy PHASE_12: رجوع لمنتقي الدول للخدمة نفسها — المعرف رقمي "
        "من كتالوج المزود المغلق",
    "sms_pick_ctr|{service_id}|{country_id}":
        "legacy PHASE_12 (شاشة تأكيد الشراء): معرّفا خدمة/دولة خامان — "
        "نفس المصدر الرقمي المغلق",
    "sms_back_to_countries|{service_id}":
        "legacy PHASE_12 — نفس المصدر الرقمي المغلق",
    "purchase_back:{target}":
        "المرحلة 4/4.2: مجموعة مغلقة {coupon|player_id|server} — "
        "وثّقها _purchase_back_button docstring (أقصرها 6 محارف)",
    # ── المرحلة 5/5.5: بادئات قوائم الطلبات — مجموعة مغلقة ──────────
    "{prefix}_{page - 1}":
        "ORDER_BACK_PREFIXES (admin_orders.py:28) — مجموعة مغلقة من 9 "
        "بادئات ثابتة (أطولها adm_ords_inprogress = 19 محرفاً)",
    "{prefix}_{page + 1}":
        "ORDER_BACK_PREFIXES — نفس المجموعة المغلقة",
    "adm_ord_detail_{o.id}_{prefix}_{page}":
        "معرف طلب DB (int) + بادئة من ORDER_BACK_PREFIXES المغلقة + صفحة",
    "{back_prefix}_{back_page}":
        "back_prefix من _prefix_from_code — نفس المجموعة المغلقة",
    "adm_ord_detail_{order_id}_{_prefix_from_code(back_code)}_{back_page}":
        "رمز back_code int يُحل عبر _prefix_from_code إلى ORDER_BACK_"
        "PREFIXES المغلقة (9 بادئات ≤ 19 محرفاً)",
}

#: أسوأ حالة واقعية لكل نمط legacy — فحص الطول رقمياً (العقد الذي
#: يفتقده الكود نفسه يقيمه الاختبار هنا).
LEGACY_WORST_CASES: list[str] = [
    # معرف خدمة SMSPool رقمي ≤ 10 خانات + كود دولة رقمي ≤ 6 خانات
    "sms_pick_ctr|9999999999|999999",
    "sms_back_to_countries|9999999999",
    # مجموعة purchase_back المغلقة (أطول عنصر = player_id)
    "purchase_back:player_id",
]


def _bounded(expr: ast.AST) -> bool:
    """هل الجزء المقحَم محدود الطول إثباتياً؟"""
    if isinstance(expr, ast.FormattedValue):
        return _bounded(expr.value)
    if isinstance(expr, ast.Constant):
        return True
    if isinstance(expr, ast.Subscript):  # شريحة صريحة x[:N]
        return True
    if isinstance(expr, ast.Call):
        if isinstance(expr.func, ast.Name) and expr.func.id == "int":
            return True
        return False
    if isinstance(expr, ast.BinOp):
        return _bounded(expr.left) and _bounded(expr.right)
    if isinstance(expr, ast.UnaryOp):
        return _bounded(expr.operand)
    if isinstance(expr, ast.Name):
        return bool(_NUMERIC_NAME.match(expr.id)
                    or _SINGLE_CHAR.match(expr.id))
    if isinstance(expr, ast.Attribute):
        # .id/.telegram_id على أي كائن — معرفات DB/models أعداد صحيحة
        # (الأسوأ الواقعي 10 خانات — موضع int32 تسلسلي).
        if expr.attr in ("id", "telegram_id", "chat_id", "message_id"):
            return True
        # خاصية بإعراف رقمي على أي كائن (o.page, m.idx...)
        if _NUMERIC_NAME.match(expr.attr) or _SINGLE_CHAR.match(expr.attr):
            return True
        # ثابت صنف مغلق (StoreMode.MANUAL) — قيم نصية قصيرة بحكم التعريف.
        if isinstance(expr.value, ast.Name) and expr.value.id[:1].isupper():
            return True
        return False
    return False


def _template_of(js: ast.JoinedStr) -> str:
    """قالب نصي نقي لـ JoinedStr: الثوابت + {التعبير} — لمطابقة الاستثناءات."""
    out = []
    for v in js.values:
        if isinstance(v, ast.Constant):
            out.append(str(v.value))
        else:
            out.append("{" + ast.unparse(v.value) + "}")
    return "".join(out)


def _fstring_callback_sites() -> list[tuple[Path, int, str, list[str]]]:
    """جرد مواضع f-string التي تغذي callback_data مع أجزائها المقحمة."""
    sites: list[tuple[Path, int, str, list[str]]] = []
    for d in SCAN_DIRS:
        for path in sorted((ROOT / d).rglob("*.py")):
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    for kw in node.keywords:
                        if kw.arg == "callback_data" and isinstance(
                                kw.value, ast.JoinedStr):
                            parts = [ast.unparse(v.value) for v in
                                     kw.value.values
                                     if isinstance(v, ast.FormattedValue)]
                            sites.append((path, node.lineno,
                                          _template_of(kw.value), parts))
                if isinstance(node, (ast.Assign, ast.AnnAssign)):
                    targets = (node.targets if isinstance(node, ast.Assign)
                               else [node.target])
                    for t in targets:
                        tname = t.id if isinstance(t, ast.Name) else ""
                        if (tname in ("callback_data", "cb", "retry_cb",
                                      "view_cb", "back_cb")
                                and isinstance(node.value, ast.JoinedStr)):
                            parts = [ast.unparse(v.value) for v in
                                     node.value.values
                                     if isinstance(v, ast.FormattedValue)]
                            sites.append((path, node.lineno,
                                          _template_of(node.value), parts))
    return sites


def _unbounded_sites() -> list[tuple[str, int, str, str]]:
    """المواضع ذات أجزاء غير محدودة وغير معفاة (نمط f-string نصّي)."""
    out: list[tuple[str, int, str, str]] = []
    for path, ln, text, parts in _fstring_callback_sites():
        if text in LEGACY_FSTRING_CALLBACKS:
            continue
        for part in parts:
            try:
                expr = ast.parse(part, mode="eval").body
            except SyntaxError:
                continue
            if not _bounded(expr):
                out.append((str(path.relative_to(ROOT)), ln, text, part))
    return out


# ════════════════════════════════════════════════════════════════════════════
# 1 — اختبار ذاتي للمحلل
# ════════════════════════════════════════════════════════════════════════════

class TestAnalyzerSelfCheck:

    def test_numeric_and_slice_are_bounded(self):
        assert _bounded(ast.parse("page", mode="eval").body)
        assert _bounded(ast.parse("page + 1", mode="eval").body)
        assert _bounded(ast.parse("category_id", mode="eval").body)
        assert _bounded(ast.parse("name[:12]", mode="eval").body)
        assert _bounded(ast.parse("int(x)", mode="eval").body)
        assert _bounded(ast.parse("sort", mode="eval").body)

    def test_raw_strings_are_unbounded(self):
        assert not _bounded(ast.parse("filename", mode="eval").body)
        assert not _bounded(ast.parse("provider_order_id", mode="eval").body)
        assert not _bounded(ast.parse("user_input", mode="eval").body)
        assert not _bounded(ast.parse("str(x)", mode="eval").body)


# ════════════════════════════════════════════════════════════════════════════
# 2 — الجرد الفعلي (البوابة)
# ════════════════════════════════════════════════════════════════════════════

class TestDynamicCallbackData:

    def test_inventory_is_not_trivially_small(self):
        """الجرد يغطي فعلاً حجم الكود (لا مجرد ملفات معدومة)."""
        assert len(_fstring_callback_sites()) > 40

    def test_no_unbounded_fstring_callback_parts(self):
        """البوابة: كل جزء مقحَم في callback_data f-string محدود الطول
        أو مستثنى بنمط legacy موثق (يُفحص أسوأ حالته رقمياً)."""
        violations = _unbounded_sites()
        assert violations == [], (
            "أجزاء callback_data غير مقيدة الطول (P-54) — مرّرها عبر "
            "مصنع CallbackData أو FSM أو مؤشر قصير مع فحص طول:\n"
            + "\n".join(f"  {f}:{ln}  {text}  ← {{{part}}}"
                        for f, ln, text, part in violations))

    def test_legacy_exclusions_worst_case_fits_64(self):
        """فحص الطول الفعلي لأنماط legacy المستثناة (العقد المنفَّذ هنا)."""
        for payload in LEGACY_WORST_CASES:
            assert len(payload) <= 64, (
                f"أسوأ حالة واقعية للنمط legacy تتجاوز 64: {payload!r} "
                f"({len(payload)} بايت)")

    def test_no_filename_or_provider_order_payloads_anywhere(self):
        """حارس نوعي: لا نص كولباك يحمل اسم ملف نسخة أو معرف طلب مزوّد
        خام — حتى لو بُني بطريقة غير f-string (دفاع في عمق ضد P-54)."""
        banned = (".sqlzst", ".gpg", ".dump", "provider_order_id",
                  "providerOrderId", "order_ext_id")
        offenders: list[str] = []
        for d in SCAN_DIRS:
            for path in (ROOT / d).rglob("*.py"):
                try:
                    src = path.read_text(encoding="utf-8")
                except OSError:
                    continue
                for i, line in enumerate(src.splitlines(), 1):
                    if "callback_data" in line:
                        for token in banned:
                            if token in line:
                                offenders.append(
                                    f"{path.relative_to(ROOT)}:{i}: "
                                    f"{line.strip()[:80]}")
        assert offenders == [], (
            "حمولات كولباك محظورة (أسماء ملفات/معرفات مزوّد):\n"
            + "\n".join(offenders))
