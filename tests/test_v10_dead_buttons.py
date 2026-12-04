"""tests/test_v10_dead_buttons.py — [V10-DEAD-BUTTON-GUARD] ماسح الأزرار الميتة.

يعيد استخدام جامع عينات حارس RBAC (test_rbac_guard_v3n1 — نفس العينات
الـ380+ التي تختبر الصلاحيات) ويتحقق أن **كل عينة** يلتقطها معالج حقيقي
في شجرة راوترات كاملة بترتيب main.py — عبر فحص فلاتر كل معالج حرفياً
(HandlerObject.check) مع كل حالات FSM المكتشفة + بلا حالة.

لماذا: حارس RBAC يثبت أن الميدلوير لا يرفض (صلاحيات)، وهذا الحارس يثبت
أن ثمّة معالجاً أصلاً — كولباك مسموحٌ لكنه بلا معالج = زر ميت يظهر
للمستخدم «انتهت صلاحية هذه العملية» (فخ V3-N1 الذي قتل 13 مساراً في
المرحلة 5، وبلغ المالك «انتهت صلاحية الجلسة» في عدة أماكن).
"""
from __future__ import annotations

import importlib
import inspect
from datetime import datetime, timezone
from pathlib import Path

import pytest
from aiogram import Dispatcher
from aiogram.filters import StateFilter
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, Chat, Message, User

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _all_fsm_states() -> list:
    """كل قيم كل مجموعات الحالات المكتشفة + None (بلا حالة)."""
    states: list = [None]
    seen_classes = set()
    for py in PROJECT_ROOT.rglob("*.py"):
        parts = set(py.parts)
        if parts & {".git", "tests", "htmlcov", "docs", "scripts"}:
            continue
        rel = py.relative_to(PROJECT_ROOT).with_suffix("")
        mod_name = ".".join(rel.parts)
        if not any(k in mod_name for k in
                   ("state", "handlers", "purchase", "recharge")):
            continue
        try:
            mod = importlib.import_module(mod_name)
        except Exception:
            continue
        for attr in vars(mod).values():
            if (inspect.isclass(attr) and issubclass(attr, StatesGroup)
                    and attr not in seen_classes
                    and attr.__module__ == mod_name):
                seen_classes.add(attr)
                states.extend(attr)
    return states


def _build_full_dispatcher() -> Dispatcher:
    """شجرة الراوترات بترتيب main.py الحرفي (كل ما يستورده main)."""
    dp = Dispatcher(storage=MemoryStorage())

    from handlers import cancel, cart, language, navigation, payments
    from handlers.legacy_buttons import router as legacy_router
    from modules.admin.handlers import (
        admin as admin_module,  # noqa: F401
        admin_panel as admin_panel_module,
        admin_settings as admin_settings_module,
        admin_users_handler as admin_users_module,
        admin_categories_fsm as admin_categories_fsm_module,
        admin_products_fsm as admin_products_fsm_module,
        admin_stats as admin_stats_module,
        admin_broadcast as admin_broadcast_module,
        admin_orders as admin_orders_module,
        admin_coupons as admin_coupons_module,
        admin_inventory as admin_inventory_module,
        admin_modes as admin_modes_module,
        admin_team as admin_team_module,
        admin_audit as admin_audit_module,
        admin_database as admin_database_module,
    )
    from modules.admin.handlers import (
        admin_providers as admin_providers_module,
        admin_tsa as admin_tsa_module,
        admin_tsa_queues as admin_tsa_queues_module,
        admin_tsa_setup as admin_tsa_setup_module,
        admin_withdraw as admin_withdraw_module,
    )
    from modules.orders.handlers import purchase_handlers as purchase_module
    from modules.products.handlers import products
    from modules.recharge.handlers import recharge_user
    from modules.sms.handlers import sms_admin, sms_user
    from modules.smm.handlers import smm_admin, smm_user
    from modules.users.handlers import user as user_module
    from modules.wallet.handlers import wallet as wallet_module

    order = [
        language.router, navigation.router, cancel.router, payments.router,
        cart.router, products.router, wallet_module.router,
        admin_panel_module.router, admin_settings_module.router,
        admin_users_module.router, admin_categories_fsm_module.router,
        admin_products_fsm_module.router,
        admin_module.router if hasattr(admin_module, "router") else None,
        user_module.router, recharge_user.router, purchase_module.router,
        sms_user.router, sms_admin.router,
        smm_user.router, smm_admin.router,
        admin_stats_module.router, admin_broadcast_module.router,
        admin_orders_module.router, admin_coupons_module.router,
        admin_inventory_module.router, admin_modes_module.router,
        admin_team_module.router, admin_audit_module.router,
        admin_database_module.router, admin_providers_module.router,
        admin_tsa_module.router, admin_tsa_queues_module.router,
        admin_tsa_setup_module.router, admin_withdraw_module.router,
        legacy_router,
    ]

    attached = 0
    for r in order:
        if r is None:
            continue
        r._parent_router = None  # noqa: SLF001 — عزل تركيبي (لا أب من اختبار سابق)
        dp.include_router(r)
        attached += 1
    assert attached >= 25, f"شجرة ناقصة: {attached} راوتراً فقط"
    return dp


def _real_factory_packs() -> dict[str, str]:
    """pack() حقيقية من مواضع الاستخدام في الكود: كل نداء
    ``SomeCallback(field=<literal>, ...)`` يُبنى بقيَمه الحرفية — يقي الأزرار
    الميتة من إيجابيات كاذبة للهياكل الوهمية (``lang:x`` لا يطابق معالج
    ``F.lang_code.in_({"ar","en"})`` لكن ``lang:ar`` يطابقه). يعيد
    ``{pack: اسم_الصنف}`` لقاعدة حياة الصنف."""
    import ast as _ast
    import utils.callback_factories as cf

    classes = {n: c for n, c in vars(cf).items()
               if inspect.isclass(c) and c.__module__ == "utils.callback_factories"}
    packs: dict[str, str] = {}
    for d in ("modules", "handlers", "utils", "services", "middlewares",
              "monitoring", "scheduler"):
        for py in (PROJECT_ROOT / d).rglob("*.py"):
            try:
                tree = _ast.parse(
                    py.read_text(encoding="utf-8", errors="replace"))
            except (OSError, SyntaxError):
                continue
            for node in _ast.walk(tree):
                if not isinstance(node, _ast.Call):
                    continue
                func = node.func
                name = (func.id if isinstance(func, _ast.Name)
                        else getattr(func, "attr", None))
                cls = classes.get(name or "")
                if cls is None:
                    continue
                kw = {}
                for item in node.keywords:
                    v = item.value
                    if isinstance(v, _ast.Constant):
                        kw[item.arg] = v.value
                if not kw:
                    continue
                try:
                    packs[cls(**kw).pack()] = name
                except Exception:
                    continue
    return packs


def _numeric_variant(data: str) -> list[str]:
    """بدائل رقمية للهياكل الوهمية: ``x`` → ``1`` وكل ``9`` وهمي → ``0``/``1``
    (حقول int المقيدة بفلتر قيم — مثل ``F.admin == 0`` — ترفض الوهمي 9)."""
    from itertools import product as _product
    segs = data.split(":")
    options = []
    for seg in segs:
        if seg == "x":
            options.append(["1"])
        elif seg == "9":
            options.append(["0", "1"])
        else:
            options.append([seg])
    return [":".join(combo) for combo in _product(*options)]


def _walk_callback_handlers(dp: Dispatcher) -> list:
    """كل معالجات callback_query في الشجرة (BFS من الجذر)."""
    seen, queue, out = set(), [dp], []
    while queue:
        r = queue.pop(0)
        if id(r) in seen:
            continue
        seen.add(id(r))
        out.extend(r.callback_query.handlers)
        queue.extend(getattr(r, "sub_routers", []))
    return out


@pytest.mark.asyncio
async def test_no_dead_buttons_full_tree():
    """كل كولباك مبني في المستودعة له معالج في الشجرة الكاملة."""
    import sys
    root = str(PROJECT_ROOT)
    tests_dir = str(Path(__file__).resolve().parent)
    # حارس الظلّ: tests/middlewares حزمة اختبارات تظلل الحقيقية عند فتح
    # مسار tests — الجذر يُدرج قبلها ويُثبَّت middlewares.auth الحقيقي أولاً.
    if tests_dir not in sys.path:
        sys.path.insert(0, tests_dir)
    if root not in sys.path:
        sys.path.insert(0, root)
    else:
        sys.path.remove(root)
        sys.path.insert(0, root)
    import middlewares.auth  # noqa: F401 — تثبيت الحقيقي قبل فتح مسار الحارس
    from test_rbac_guard_v3n1 import _collect_samples, _runtime_files

    samples = _collect_samples(_runtime_files())
    assert len(samples) > 300, (
        f"جامع العينات تعفّن — {len(samples)} فقط (كان ~380): راجع الحارس")
    real_packs = _real_factory_packs()
    assert len(real_packs) > 30, (
        f"جامع pack الحقيقية تعفّن — {len(real_packs)} فقط: راجع الحارس")

    dp = _build_full_dispatcher()
    handlers = _walk_callback_handlers(dp)
    assert len(handlers) > 100, (
        f"شجرة الراوترات ناقصة — {len(handlers)} معالجاً فقط")

    states = _all_fsm_states()

    tg_user = User(id=1, is_bot=False, first_name="U")
    base_msg = Message(
        message_id=1, date=datetime.now(timezone.utc),
        chat=Chat(id=1, type="private"), from_user=tg_user)

    # تمييز المعالجات المقيدة بحالة عن الحرة — الفلتر قد يكون StateFilter
    # أو كائن State عارياً (نمط @router.cb(F.data==.., MyState.waiting))
    # أو صنف StatesGroup — الثلاثة تعتمد على الحالة.
    def _is_state_dependent(cb) -> bool:
        if isinstance(cb, StateFilter):
            return True
        if isinstance(cb, State):
            return True
        return inspect.isclass(cb) and issubclass(cb, StatesGroup)

    def _has_state_filter(h) -> bool:
        return any(_is_state_dependent(getattr(f, "callback", None))
                   for f in (h.filters or []))

    free_handlers = [h for h in handlers if not _has_state_filter(h)]
    state_handlers = [h for h in handlers if _has_state_filter(h)]

    # StateFilter يقرأ raw_state (الصيغة النصية "المسار:الحالة") لا state
    raw_states = [None] + [st.state for st in states if st is not None]

    dead = []
    all_samples = sorted(set(samples) | set(real_packs))
    for data in all_samples:
        # عينة واحدة منطقية: البيانات نفسها أو بديلها الرقمي (هياكل وهمية)
        candidates = [data]
        if data in samples and "x" in data:
            candidates.append(_numeric_variant(data))
        cb = CallbackQuery(
            id="1", from_user=tg_user, chat_instance="ci",
            data=data, message=base_msg)
        alive = False
        for h in free_handlers:
            try:
                ok, _ = await h.check(cb, raw_state=None,
                                      event_from_user=tg_user, bot=None)
            except Exception:
                continue
            if ok:
                alive = True
                break
        if not alive:
            for h in state_handlers:
                for raw in raw_states:
                    try:
                        ok, _ = await h.check(cb, raw_state=raw,
                                              event_from_user=tg_user,
                                              bot=None)
                    except Exception:
                        continue
                    if ok:
                        alive = True
                        break
                if alive:
                    break
        if not alive and len(candidates) > 1:
            for variant in _numeric_variant(data):
                cb2 = CallbackQuery(
                    id="1", from_user=tg_user, chat_instance="ci",
                    data=variant, message=base_msg)
                for h in handlers:
                    try:
                        ok, _ = await h.check(cb2, raw_state=None,
                                              event_from_user=tg_user,
                                              bot=None)
                    except Exception:
                        continue
                    if ok:
                        alive = True
                        break
                if alive:
                    break
        if not alive:
            dead.append((data, samples.get(data, "real-usage-pack")))

    # قاعدة حياة الصنف: هيكل وهمي (artifact لاختبار الصلاحيات حصراً) لا
    # يُعد ميتاً إن طابقت أي عينة **حقيقية** لنفس صنف المصنع — المصنع حي.
    alive_classes: set[str] = set()
    for pack, cls_name in real_packs.items():
        if any(pack == d for d, _ in dead):
            continue
        cb3 = CallbackQuery(
            id="1", from_user=tg_user, chat_instance="ci",
            data=pack, message=base_msg)
        for h in handlers:
            try:
                ok, _ = await h.check(cb3, raw_state=None,
                                      event_from_user=tg_user, bot=None)
            except Exception:
                continue
            if ok:
                alive_classes.add(cls_name)
                break
    dead = [
        (d, src) for d, src in dead
        if not (src.startswith("factory:")
                and src.split(":")[1] in alive_classes)]

    assert not dead, (
        f"أزرار ميتة ({len(dead)}) — كولباك بلا أي معالج في الشجرة الكاملة "
        f"(زر يعرض «انتهت صلاحية هذه العملية»):\n"
        + "\n".join(f"   - {d}  [{src}]" for d, src in dead))
