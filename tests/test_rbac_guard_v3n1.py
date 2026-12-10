"""
test_rbac_guard_v3n1.py — حارس RBAC-sync الدائم (الخط الأحمر 12)
================================================================

[V3-N1 — RBAC-SYNC-FIX 2026-12 / إصلاح تقرير التدقيق 02 §5]
الحادث الذي يمنعه هذا الملف: المرحلة 5 بنت أزراراً ومعالجات جديدة ولم
تسجّل بادئاتها في PREFIX_PERMISSION_MAP — فكان AdminMiddleware (fail-closed)
يرفضها بـ sentinel UNKNOWN_CALLBACK («⚠️ هذا الإجراء غير متاح.») حتى
لـ SUPER_ADMIN، فماتت مسارات كاملة: الحسم المالي للطلبات، بحث الطلبات
والمنتجات، محرر اللائحة البيضاء، وزر استرداد السعر للمستخدم. الاختبارات
العادية خضراء لأنها تستدعي المعالجات مباشرة متجاوزةً الميدلوير — وهو
الفخ الموثق في test_phase10_p3v2_ad3.py:213.

هذا الحارس يعمل بالمصدر لا بالمعالجات: يمسح كل ملفات وقت التشغيل
(modules/handlers/middlewares/utils/services/scheduler + main.py)، يجمع
كل كولباك قابل للبناء (سلاسل حرفية + بادئات startswith + رؤوس f-strings
+ المصانع الـ29 مفعّلة بـ .pack() بأفعالها الحقيقية من مواضع الاستخدام)،
ثم يُشغّل خوارزمية قرار الميدلوير حرفياً على كل عينة — أي DENY لأي
عينة ولأي رتبة = فشل الاختبار.

كذلك يتحقق تسجيلياً من البادئات الـ13 نفسها (القيم والصلاحيات)، ومن
أن الماسح نفسه يلتقط عينات V3-N1 (canary) حتى لا يتعفّن بصمت.
"""

import inspect
import re
import typing
from pathlib import Path

import pytest

from database.constants import UserRole
from middlewares.auth import AdminMiddleware
from services.permission_service import permission_service

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# أثر وقت التشغيل حصراً — الاختبارات/الأدوات/الوثائق ليست أسطح بوت
SCAN_DIRS = ("modules", "handlers", "middlewares", "utils", "services",
             "scheduler")
SCAN_FILES = ("main.py",)

# ── 1) التسجيل الصريح للبادئات الـ13 (قيم الخريطة) ─────────────────────

N1_EXPECTED = {
    "adm_osearch": "manage_orders",
    "adm_ord_payask_": "manage_orders",
    "adm_ord_rejask_": "manage_orders",
    "adm_ord_cnlask_": "manage_orders",
    "adm_ord_payconf_": "manage_orders",
    "adm_ord_cnlconf_": "manage_orders",
    "adm_ord_rejconf_": "manage_orders",
    "adm_psearch": "manage_products",
    "adm_psearch_cat_": "manage_products",
    "adm_psrch:": "manage_products",
    "adm_wl:": "manage_products",
    "adm_catpar_pg:": "manage_products",
    "smm_recalc_price": None,
}


class TestN1ExplicitRegistration:
    """البادئات الـ13 مسجلة بالصلاحية نفسها التي يفحصها المعالج داخلياً."""

    @pytest.mark.parametrize("prefix,expected", sorted(N1_EXPECTED.items()))
    def test_prefix_registered(self, prefix: str, expected):
        assert permission_service.get_permission_for_callback(
            prefix) == expected, (
            f"البادئة {prefix!r} غير مسجلة/خاطئة في PREFIX_PERMISSION_MAP — "
            "الميدلوير يرفضها بـ UNKNOWN_CALLBACK (V3-N1)")

    def test_smm_recalc_price_in_user_browse(self):
        """زر المستخدم [🔄 إعادة حساب السعر] — تصفح عام (عرف RBAC-SYNC-FIX
        يسجل في الموضعين: هنا + الخريطة)."""
        assert "smm_recalc_price" in AdminMiddleware.USER_BROWSE_PREFIXES
        assert permission_service.get_permission_for_callback(
            "smm_recalc_price") is None


# ── 2) الحارس العام: صفر DENIED على كل كولباك مبني ──────────────────────

def _middleware_decision(callback_data: str, role: str) -> bool:
    """خوارزمية قرار AdminMiddleware حرفياً (middlewares/auth.py:584-620):
    USER_CALLBACKS → USER_BROWSE_PREFIXES → longest-prefix-match →
    fail-closed UNKNOWN_CALLBACK → has_permission. تعيد True = يمرّ."""
    if callback_data in AdminMiddleware.USER_CALLBACKS:
        return True
    if any(callback_data.startswith(p)
           for p in AdminMiddleware.USER_BROWSE_PREFIXES):
        return True
    required = permission_service.get_permission_for_callback(callback_data)
    if required == "UNKNOWN_CALLBACK":
        return False
    if required is None:
        return True
    return permission_service.has_permission(role, required)


def _runtime_files() -> list:
    files = []
    for d in SCAN_DIRS:
        files.extend((PROJECT_ROOT / d).rglob("*.py"))
    for f in SCAN_FILES:
        p = PROJECT_ROOT / f
        if p.exists():
            files.append(p)
    return sorted(files)


def _collect_samples(files) -> dict:
    """يجمع كل كولباك قابل للبناء: سلاسل حرفية، بادئات startswith، رؤوس
    f-strings، ومصانع CallbackData مفعّلة بأفعالها الحقيقية."""
    samples: dict = {}
    src_all = []
    for path in files:
        rel = str(path.relative_to(PROJECT_ROOT))
        src = path.read_text(encoding="utf-8", errors="replace")
        src_all.append(src)
        for m in re.finditer(r'F\.data\s*==\s*["\']([^"\']+)["\']', src):
            samples.setdefault(m.group(1), f"{rel}:F.data==")
        for m in re.finditer(
                r'F\.data\.startswith\(\s*["\']([^"\']+)["\']', src):
            p = m.group(1)
            samples.setdefault(p, f"{rel}:startswith")
            samples.setdefault(p + "9_9", f"{rel}:startswith+payload")
        # callback_data حرفي (غير f-string)؛ قوالب .format تُختصر لرأسها
        for m in re.finditer(
                r'callback_data\s*=\s*(?<!f["\'])["\']([^"\']+)["\']', src):
            lit = m.group(1)
            if "{" in lit:
                samples.setdefault(lit.split("{")[0],
                                   f"{rel}:cb_literal_template")
            else:
                samples.setdefault(lit, f"{rel}:callback_data")
        # رؤوس f-strings: الجزء الحرفي قبل أول interpolation + حمولة عينة
        for m in re.finditer(r'callback_data\s*=\s*f["\']([^{"\']*)', src):
            head = m.group(1)
            if head:
                samples.setdefault(head + "9_9", f"{rel}:cb_fstring")

    # المصانع: أفعالها الحقيقية من مواضع الاستخدام في كل المصادر
    import utils.callback_factories as cf
    src_all_joined = "\n".join(src_all)
    factory_actions: dict = {}
    for m in re.finditer(
            r'(\w+Callback)\(\s*action\s*=\s*"([^"]+)"', src_all_joined):
        factory_actions.setdefault(m.group(1), set()).add(m.group(2))
    for m in re.finditer(
            r'(\w+Callback)\.filter\(\s*F\.action\s*==\s*"([^"]+)"',
            src_all_joined):
        factory_actions.setdefault(m.group(1), set()).add(m.group(2))
    for m in re.finditer(
            r'(\w+Callback)\.filter\(\s*F\.action\.in_\(\{([^}]+)\}\)',
            src_all_joined):
        for lit in re.findall(r'"([^"]+)"', m.group(2)):
            factory_actions.setdefault(m.group(1), set()).add(lit)

    def dummy_kwargs(cls) -> dict:
        kwargs = {}
        for field, ftype in cls.__annotations__.items():
            if ftype is int:
                kwargs[field] = 9
            elif ftype is str:
                kwargs[field] = "x"
            else:
                origin = typing.get_origin(ftype)
                if origin is not None and None in typing.get_args(ftype):
                    kwargs[field] = None
                elif getattr(cls, field, None) is None:
                    kwargs[field] = None
                else:
                    kwargs[field] = "x"
        return kwargs

    classes = {n: c for n, c in vars(cf).items()
               if inspect.isclass(c) and c.__module__ == "utils.callback_factories"}
    for name, cls in classes.items():
        base = dummy_kwargs(cls)
        real_actions = factory_actions.get(name, set())
        if real_actions:
            for act in sorted(real_actions):
                kw = dict(base)
                if "action" in kw:
                    kw["action"] = act
                try:
                    samples.setdefault(cls(**kw).pack(),
                                       f"factory:{name}:{act}")
                except Exception:
                    pass  # عينة غير قابلة للبناء بهذه القيم — ليست سطحاً
        else:
            try:
                samples.setdefault(cls(**base).pack(),
                                   f"factory:{name}:skeleton")
            except Exception:
                pass

    # قوالب ديناميكية موثقة — فعل يحمله متغير محلي فيجب بسطه يدوياً.
    # (f"adm_ord_{confirm_action}_..." في _render_order_confirm_screen —
    #  أزرار التنفيذ النهائي payconf/cnlconf/rejconf.)
    for head, actions in {
        "adm_ord_": ("payconf", "cnlconf", "rejconf"),
    }.items():
        for act in actions:
            samples.setdefault(f"{head}{act}_9_9_0", f"dynamic:{head}{act}")
    return samples


# عينات الكناري: البادئات الـ13 يجب أن تكون داخل المجموعة الملتقطة —
# إن لم تكن، فالماسح تعفّن (refactor غيّر الأنماط) والحارس أعمى.
CANARIES = (
    "adm_osearch", "adm_psearch", "adm_psearch_cat_9_9",
    "adm_psrch:page:9", "adm_wl:toggle:x:9:9", "adm_catpar_pg:9_9",
    "adm_ord_payask_9_9", "adm_ord_rejask_9_9", "adm_ord_cnlask_9_9",
    "adm_ord_payconf_9_9_0", "adm_ord_cnlconf_9_9_0",
    "adm_ord_rejconf_9_9_0", "smm_recalc_price",
)


class TestRbacSyncGuard:
    """المسح الكامل: كل كولباك مبني يمرّ قرار الميدلوير — لكل رتبة تُمنح
    الصلاحية المعنية (وأسوأ حالة: SUPER_ADMIN يجب أن يمرّ دائماً)."""

    def test_zero_denied_for_super_admin(self):
        samples = _collect_samples(_runtime_files())
        assert len(samples) > 300, (
            f"الماسح التقاط {len(samples)} عينة فقط — أشتبه بتعفّن الأنماط")
        denied = sorted(
            cb for cb in samples
            if not _middleware_decision(cb, UserRole.SUPER_ADMIN))
        assert not denied, (
            "كولباكات مبنية يرفضها الميدلوير (UNKNOWN_CALLBACK/بلا صلاحية) "
            "حتى لـ SUPER_ADMIN — سجّل بادئتها في PREFIX_PERMISSION_MAP "
            "(أو USER_BROWSE_PREFIXES إن كانت تصفح مستخدم) ثم أعد "
            f"التشغيل: {denied}")

    def test_zero_denied_for_user_browse_callbacks(self):
        """كولباكات تصفح المستخدم يجب أن تمرّ لرتبة USER أيضاً (سماحية
        التصميم للمداخل العامة None)."""
        samples = _collect_samples(_runtime_files())
        browse_cb = [
            cb for cb in samples
            if any(cb.startswith(p)
                   for p in AdminMiddleware.USER_BROWSE_PREFIXES)
            or cb in AdminMiddleware.USER_CALLBACKS
        ]
        assert browse_cb, "لم تُلتقط أي عينة تصفح — الماسح أعمى"
        denied = sorted(
            cb for cb in browse_cb
            if not _middleware_decision(cb, UserRole.USER))
        assert not denied, (
            f"كولباكات تصفح يرفضها الميدلوير لرتبة USER: {denied}")

    def test_scanner_canaries_present(self):
        """الماسح نفسه يلتقط عينات V3-N1 — ضمان بقاء الحارس مبصراً بعد أي
        refactor مستقبلي (التعفّن الصامت أسوأ من غياب الحارس)."""
        samples = _collect_samples(_runtime_files())
        missing = [c for c in CANARIES if c not in samples]
        assert not missing, (
            f"الماسح لم يلتقط عينات معروفة: {missing} — حدّث أنماط "
            "_collect_samples ليلائم الكود الحالي")

    def test_permission_map_covers_all_built_prefixes_literally(self):
        """فحص مباشر: كل بادئة يعلنها معالج startswith موجودة بالخريطة
        (أو تصفح) — نسخة خفيفة من الحارس العام للقراءة السريعة."""
        samples = _collect_samples(_runtime_files())
        unregistered = sorted(
            cb for cb in samples
            if permission_service.get_permission_for_callback(cb)
            == "UNKNOWN_CALLBACK"
            and cb not in AdminMiddleware.USER_CALLBACKS
            and not any(cb.startswith(p)
                        for p in AdminMiddleware.USER_BROWSE_PREFIXES))
        assert not unregistered, (
            f"بادئات غير مسجلة إطلاقاً: {unregistered}")
