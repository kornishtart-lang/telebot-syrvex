"""tests/core/test_router_wiring_guard.py — [V19.1/BOOT-FIX] حارس تسلسل الراوترات.

الخلفية (حادثة إقلاع V19):
    أُسقط البوت قبل Start polling بـ«RuntimeError: Router is already
    attached» مرتين على التوالي: أولاً payments_manual (أُصلح في 0068a78)
    ثم admin_pay_queue_tabs. السبب الجذري: عرف المشروع يُعلّق راوتر
    الملف المنفصل على راوتر أبيه **عند الاستيراد** (handlers/payments.py
    يُلحق payments_code/payments_manual/payments_auto؛ admin_pay_queues.py
    يُلحق admin_pay_queue_tabs/admin_pay_balances/admin_recharge — عرف
    V10-SPLIT/ADR-0003)، بينما أضاف V19 لهذه الأبناء تسجيلاً مباشراً
    ثانياً في main.py — والراوتر في aiogram له أب واحد مدى الحياة.

الحارس يقرأ main.py من مصدره مباشرة (لا نسخة يدوية تتقادم مثل قائمة
test_v10_dead_buttons) ويغطي الاتجاهين:
    1. إعادة تشغيل تسلسل dp.include_router كاملاً بنفس الترتيب على
       Dispatcher جديد — أي تسجيل مزدوج يفشل الاختبار برسالة تحدد
       الراوتر ورقم السطر قبل أن يصل أحد إلى مرحلة الإقلاع.
    2. التحقق أن كل أبناء عرف الفصل ظاهرون فعلاً في الشجرة (يمنع
       النقيض: راوتر يتيم لا يلتقط شيئاً فتسقط أزراره في fallback).
    3. رفض نصي مبكر لأي تسجيل مباشر في main.py لراورت معلّقة على أب.
"""
from __future__ import annotations

import ast
import importlib
from pathlib import Path

import pytest
from aiogram import Dispatcher, Router

MAIN_PY = Path(__file__).resolve().parents[2] / "main.py"

# ── الأبناء المعلّقون على آبائهم عند الاستيراد (عرف V10-SPLIT/ADR-0003).
# عند إضافة فصل جديد (ملف يتجاوز 500 سطر) أدرج راوتره هنا ليُحمى من اليُتم.
AGGREGATED_CHILDREN = (
    # handlers/payments.py يُلحق أبناءه (نمط payments_code القائم)
    "handlers.payments_code",
    "handlers.payments_manual",
    "handlers.payments_auto",
    "handlers.payments_edit",
    # modules/admin/handlers/admin_pay_queues.py يُلحق أبناءه
    "modules.admin.handlers.admin_pay_queue_tabs",
    "modules.admin.handlers.admin_pay_balances",
    "modules.admin.handlers.admin_recharge",
    # modules/admin/handlers/admin_pay_setup.py يُلحق أبناءه
    "modules.admin.handlers.admin_pay_accounts",
    "modules.admin.handlers.admin_pay_limits",
    "modules.admin.handlers.admin_pay_provider",
    "modules.admin.handlers.admin_pay_dest_sync",
    # modules/wallet/handlers/wallet.py يُلحق أبناءه
    "modules.wallet.handlers.deposit_auto",
    "modules.wallet.handlers.deposit_crypto",
    "modules.wallet.handlers.wallet_history",
    "modules.wallet.handlers.deposit_manual",
    "modules.wallet.handlers.wallet_admin_deps",
    # أبناء الدرجة الثانية
    "modules.wallet.handlers.deposit_auto_intro",  # ابن deposit_auto
    "modules.wallet.handlers.deposit_auto_tx",    # ابن deposit_auto [V20-P3-SPLIT]
    "modules.wallet.handlers.wallet_admin_tx",     # ابن wallet_admin_deps
)

# صيغ التسجيل المباشر المرفوضة في main.py — القيمة: موضع التوصيل الصحيح.
_BANNED_DIRECT_INCLUDES = {
    "dp.include_router(payments_code.router)": "handlers/payments.py",
    "dp.include_router(payments_manual.router)": "handlers/payments.py",
    "dp.include_router(payments_auto.router)": "handlers/payments.py",
    "dp.include_router(payments_edit.router)": "handlers/payments.py",
    "dp.include_router(admin_pay_queue_tabs.router)":
        "modules/admin/handlers/admin_pay_queues.py",
    "dp.include_router(admin_pay_queue_tabs_module.router)":
        "modules/admin/handlers/admin_pay_queues.py",
    "dp.include_router(admin_pay_balances.router)":
        "modules/admin/handlers/admin_pay_queues.py",
    "dp.include_router(admin_recharge.router)":
        "modules/admin/handlers/admin_pay_queues.py",
    "dp.include_router(admin_pay_accounts.router)":
        "modules/admin/handlers/admin_pay_setup.py",
    "dp.include_router(admin_pay_limits.router)":
        "modules/admin/handlers/admin_pay_setup.py",
    "dp.include_router(admin_pay_provider.router)":
        "modules/admin/handlers/admin_pay_setup.py",
    "dp.include_router(admin_pay_dest_sync.router)":
        "modules/admin/handlers/admin_pay_setup.py",
}


def _parse_wiring():
    """استخراج (imports, includes) من main.py كما هي مكتوبة الآن.

    يشمل ذلك الاستيرادات داخل main() نفسها (admin_pay_module وأخواته)
    لأن أسماءها لازمة لتقييم تعبيرات include_router.
    """
    src = MAIN_PY.read_text(encoding="utf-8")
    tree = ast.parse(src)
    imports: list[tuple[int, ast.stmt]] = []
    includes: list[tuple[int, ast.expr, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import | ast.ImportFrom):
            imports.append((node.lineno, node))
        elif (isinstance(node, ast.Call)
              and isinstance(node.func, ast.Attribute)
              and node.func.attr == "include_router"
              and isinstance(node.func.value, ast.Name)
              and node.func.value.id == "dp"
              and len(node.args) == 1
              and not node.keywords):
            includes.append((node.lineno, node.args[0],
                             ast.unparse(node.args[0])))
    imports.sort(key=lambda item: item[0])
    includes.sort(key=lambda item: item[0])
    return src, imports, includes


def _bound_names(node: ast.stmt) -> set[str]:
    """الأسماء التي يربطها بيان الاستيراد في النطاق التنفيذي."""
    if isinstance(node, ast.Import):
        return {alias.asname or alias.name.split(".")[0]
                for alias in node.names}
    return {alias.asname or alias.name for alias in node.names}


def _root_name(arg: ast.expr) -> str | None:
    """الاسم الجذري المطلوب لتقييم تعبير include_router."""
    if isinstance(arg, ast.Attribute) and isinstance(arg.value, ast.Name):
        return arg.value.id
    if isinstance(arg, ast.Name):
        return arg.id
    return None


def _replay_on_fresh_dispatcher():
    """إعادة تنفيذ سلسلة include_router كما في main.py حرفياً وبترتيبها.

    تُنفَّذ الاستيرادات اللازمة فقط في نطاق معزول، ثم يُنشأ Dispatcher
    جديد وتُلحق الراوترات بنفس الترتيب. الراوترات singletons على مستوى
    الوحدات، لذا يُفصل أي منها عن dispatcher اختبار سابق قبل الإلحاق
    (نفس عرف tests/tsa/test_v15_ux_traps.py) — لكن يُفصل **فقط** لو كان
    أبوه Dispatcher اختبارياً؛ لو كان أبوه راوتراً عادياً (تجميع مشروعي
    مشروع) نترك الاستثناء ينفجر: هذا هو خطأ التسجيل المزدوج بعينه.
    """
    _src, imports, includes = _parse_wiring()
    required: set[str] = set()
    for _lineno, arg, _unparsed in includes:
        name = _root_name(arg)
        if name:
            required.add(name)

    namespace: dict = {"__name__": "main_wiring_replay"}
    for _lineno, node in imports:
        if required & _bound_names(node):
            exec(compile(ast.Module(body=[node], type_ignores=[]),
                         str(MAIN_PY), "exec"), namespace)
    missing = sorted(required - set(namespace))
    assert not missing, (
        f"main.py يستخدم أسماء راوترات غير مستوردة فيه: {missing}")

    dp = Dispatcher()
    registered: list[tuple[int, str, Router]] = []
    for lineno, arg, unparsed in includes:
        router = eval(compile(ast.Expression(arg), str(MAIN_PY), "eval"),
                      namespace)
        parent = router.parent_router
        if (parent is not None and parent is not dp
                and isinstance(parent, Dispatcher)):
            # بقايا dispatcher اختبار سابق — فكّه (عرف العزل القائم).
            router._parent_router = None  # noqa: SLF001
        try:
            dp.include_router(router)
        except RuntimeError as exc:
            pytest.fail(
                f"main.py:{lineno} — «{unparsed}» معلّق مسبقاً ({exc}): "
                "تسجيل مزدوج يُسقط الإقلاع قبل Start polling. التوصيل "
                "الصحيح داخل الراوتر الأب (عرف V10-SPLIT/ADR-0003) لا "
                "تسجيل مباشر في main.py.")
        registered.append((lineno, unparsed, router))
    return dp, registered


def _reachable_ids(dp: Dispatcher) -> set[int]:
    """معرّفات كل الراوترات في الشجرة (بما فيها أحفاد الأبناء)."""
    ids: set[int] = set()
    stack: list[Router] = [dp]
    while stack:
        current = stack.pop()
        if id(current) in ids:
            continue
        ids.add(id(current))
        stack.extend(current.sub_routers)
    return ids


async def test_boot_wiring_replays_without_double_attach():
    """الحارس 1: تسلسل main.py كاملاً ينفَّذ على dispatcher نظيف بلا
    «Router is already attached» — وهو عين ما كان يُسقط الإقلاع في V19."""
    dp, registered = _replay_on_fresh_dispatcher()
    assert len(registered) >= 25, (
        f"شجرة ناقصة: {len(registered)} راوتراً فقط في main.py "
        "(متوقع 25 على الأقل كما في test_v10_dead_buttons)")

    # legacy ثم fallback آخر اثنين حرفياً (عرف «الحارس الأخير» F6/M-02)
    assert registered[-2][1] == "legacy_router", (
        "legacy_router يجب أن يكون قبل الأخير — قبل fallback_router فقط")
    assert registered[-1][1] == "fallback_router", (
        "fallback_router يجب أن يكون آخر include_router في main.py")

    # كل راوتر مُسجَّل يصل إلى جذر الشجرة (dp) عبر سلسلة آبائه
    for _lineno, unparsed, router in registered:
        hops, node = 0, router
        while node.parent_router is not None and hops < 64:
            node, hops = node.parent_router, hops + 1
        assert node is dp and hops < 64, (
            f"«{unparsed}» لا يصل إلى جذر الـ dispatcher عبر آبائه")


async def test_split_children_are_reachable_not_orphaned():
    """الحارس 2: أبناء عرف الفصل ظاهرون في الشجرة — يمنع النقيض
    (راورت يتيم: معالجاته موجودة لكن أزراره تسقط في fallback)."""
    dp, _registered = _replay_on_fresh_dispatcher()
    reachable = _reachable_ids(dp)

    orphans = []
    for dotted in AGGREGATED_CHILDREN:
        module = importlib.import_module(dotted)
        if id(module.router) not in reachable:
            orphans.append(dotted)
    assert not orphans, (
        f"راوترات معلّقة على آبائها عند الاستيراد لكنها خارج شجرة "
        f"الـ dispatcher (أزرارها ستسقط في fallback رغم وجود المعالجات): "
        f"{orphans} — تأكد أن الراوتر الأب يُلحقها ويُسجَّل في main.py")


async def test_main_never_directly_includes_aggregated_children():
    """الحارس 3: مصدر main.py نفسه — رسالة وضوح مبكرة قبل أن يواجه
    أحدٌ الإقلاع بـ RuntimeError في الإنتاج."""
    src = MAIN_PY.read_text(encoding="utf-8")
    violations = [snippet for snippet in _BANNED_DIRECT_INCLUDES
                  if snippet in src]
    assert not violations, (
        f"تسجيل مباشر مزدوج في main.py: {violations} — هذه الراوترات "
        "معلّقة أصلاً على آبائها عند الاستيراد (انظر خريطة "
        "_BANNED_DIRECT_INCLUDES) وإدراجها هنا يرفع «RuntimeError: "
        "Router is already attached» ويمنع الوصول إلى Start polling")
