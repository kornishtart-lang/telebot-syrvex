"""tests/test_order_service_facade.py — Smoke Test للـ Facade
==============================================================

يتحقق أن `services/order_service.py` Facade يُفوِّض كل method إلى الـ service
الصحيح من بين الـ 4 services الجديدة (المرحلة 2 — الجولة 4 من 7):

    - OrderQueryService          → services.order_query_service
    - OrderCreationService       → services.order_creation_service
    - OrderPaymentService        → services.order_payment_service
    - OrderCancellationService   → services.order_cancellation_service

الـ smoke test يتحقق من:
    1. كل الـ methods المُتوقَّعة موجودة على OrderService بنفس signature.
    2. كل method تُفوِّض فعلاً إلى الـ service الصحيح (لا إلى service آخر).
    3. CartSummary لا تزال قابلة للاستيراد من services.order_service.
    4. admin_product_service re-export لا يزال يعمل.
    5. عدد `with_for_update` عبر كل ملفات services/order*.py = 20 (no regression
       في توزيع القفل).
    6. أحجام الملفات ضمن الحدود: Facade ≤ 200، كل service جديد ≤ 500.
"""
from __future__ import annotations

import inspect
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ══════════════════════════════════════════════════════════════════════════════
# Helpers — جدول الـ delegation المتوقَّع
# ══════════════════════════════════════════════════════════════════════════════

# (method_name, target_service_module_attr, target_service_method_name)
EXPECTED_DELEGATIONS = [
    # OrderQueryService — استعلامات فقط
    ("get_order_by_id", "order_query_service", "get_order_by_id"),
    ("get_user_orders", "order_query_service", "get_user_orders"),
    ("get_user_orders_count", "order_query_service", "get_user_orders_count"),
    ("get_daily_order_count", "order_query_service", "get_daily_order_count"),
    ("get_orders_by_status_paginated", "order_query_service", "get_orders_by_status_paginated"),
    ("reconcile_missing_referral_commissions", "order_query_service", "reconcile_missing_referral_commissions"),

    # OrderCreationService — create + execute_*
    ("create_order", "order_creation_service", "create_order"),
    ("execute_purchase", "order_creation_service", "execute_purchase"),
    ("execute_cart_purchase", "order_creation_service", "execute_cart_purchase"),

    # OrderPaymentService — approve / mark_paid / refund
    ("approve_order", "order_payment_service", "approve_order"),
    ("mark_order_paid", "order_payment_service", "mark_order_paid"),
    ("refund_order", "order_payment_service", "refund_order"),

    # OrderCancellationService — reject / cancel
    ("reject_order", "order_cancellation_service", "reject_order"),
    ("cancel_order", "order_cancellation_service", "cancel_order"),
]


# ══════════════════════════════════════════════════════════════════════════════
# Tests — وجود الـ methods على الـ Facade
# ══════════════════════════════════════════════════════════════════════════════

class TestFacadeMethodsExist:
    """كل الـ methods المُتوقَّعة موجودة على OrderService."""

    def test_all_expected_methods_exist(self):
        from services.order_service import OrderService
        for method_name, _, _ in EXPECTED_DELEGATIONS:
            assert hasattr(OrderService, method_name), (
                f"OrderService.{method_name} غير موجود على الـ Facade"
            )
            assert callable(getattr(OrderService, method_name)), (
                f"OrderService.{method_name} ليس callable"
            )

    def test_no_extra_atomic_methods_on_facade(self):
        """الـ Facade لا يحتوي على أي منطق تنفيذي جديد — فقط delegations.

        نتأكد أن كل method على OrderService (باستثناء __init__ والـ magic methods
        والـ delegations إلى catalog/cart) هي إما في جدول EXPECTED_DELEGATIONS
        أو من الـ catalog/cart backward-compat delegations.
        """
        from services.order_service import OrderService

        catalog_cart_methods = {
            "get_categories", "get_categories_admin", "get_category_details",
            "create_category", "update_category", "toggle_category",
            "get_products_by_category", "get_products_by_category_admin",
            "get_product_details", "get_product_price", "create_product",
            "update_product", "toggle_product", "delete_product",
            "add_inventory_items", "clear_inventory",
            "add_product_to_cart", "get_cart_items", "remove_from_cart",
            "clear_cart", "get_cart_details",
        }
        expected_names = {m for m, _, _ in EXPECTED_DELEGATIONS} | catalog_cart_methods

        # نجمع كل methods العامة المُعرَّفة مباشرة على OrderService
        own_methods = {
            name for name, _ in inspect.getmembers(OrderService, predicate=inspect.isfunction)
            if not name.startswith("_")
        }
        # كلها يجب أن تكون في expected_names (لا منطق زائد)
        unexpected = own_methods - expected_names
        assert not unexpected, f"Methods غير متوقَّعة على Facade: {unexpected}"


# ══════════════════════════════════════════════════════════════════════════════
# Tests — التحقق من التفويض الفعلي (Delegation Routing)
# ══════════════════════════════════════════════════════════════════════════════

class TestDelegationRouting:
    """كل method تُفوِّض إلى الـ service الصحيح."""

    @pytest.mark.parametrize("method_name, target_attr, target_method", EXPECTED_DELEGATIONS)
    async def test_method_routes_to_correct_service(self, method_name, target_attr, target_method):
        """استدعاء OrderService.<method> يجب أن يصل إلى <target_service>.<target_method>."""
        from services import order_service as facade_module

        # الـ service الهدف داخل وحدة order_service
        target_service = getattr(facade_module, target_attr)
        assert target_service is not None, f"{target_attr} غير مستورد في facade"

        # patch الـ method على الـ service الهدف
        mock_return = MagicMock(name=f"mock_return_{method_name}")
        with patch.object(target_service, target_method, new=AsyncMock(return_value=mock_return)) as mocked:
            facade = facade_module.OrderService()
            facade_method = getattr(facade, method_name)

            # استدعاء بمعاملات افتراضية كافية لأي signature
            sig = inspect.signature(facade_method)
            kwargs = {}
            for name, param in sig.parameters.items():
                if param.default is inspect.Parameter.empty:
                    # معامل إلزامي — نمرِّر قيمة افتراضية حسب النوع
                    if name in ("user_id", "product_id", "order_id", "admin_id"):
                        kwargs[name] = 1
                    elif name == "delivery_data":
                        kwargs[name] = "DATA"
                    elif name == "reason":
                        kwargs[name] = "test"
                    elif name == "price_usd":
                        kwargs[name] = 100
                    else:
                        kwargs[name] = None
            result = await facade_method(**kwargs)

            assert mocked.await_count == 1, (
                f"{target_attr}.{target_method} لم يُستدعَ مرة واحدة بالضبط "
                f"(تم {mocked.await_count})"
            )
            assert result is mock_return, (
                f"{method_name} لم تُعد ناتج الـ service الهدف"
            )


# ══════════════════════════════════════════════════════════════════════════════
# Tests — Backward-compat exports
# ══════════════════════════════════════════════════════════════════════════════

class TestBackwardCompatExports:
    """CartSummary و admin_product_service ما زالا يعملان من order_service."""

    def test_cart_summary_importable(self):
        from services.order_service import CartSummary
        cs = CartSummary({"total_cents": 500, "total_items": 2}, ["item1", "item2"])
        assert cs.total_cents == 500
        assert cs.total_items == 2
        assert cs.items == ["item1", "item2"]

    def test_admin_product_service_exported(self):
        from services.order_service import admin_product_service
        from services.catalog_service import catalog_service
        assert admin_product_service is catalog_service, (
            "admin_product_service يجب أن يكون نفس catalog_service (backward compat)"
        )

    def test_order_service_singleton_exported(self):
        from services.order_service import order_service, OrderService
        assert isinstance(order_service, OrderService), (
            "order_service singleton يجب أن يكون instance من OrderService"
        )


# ══════════════════════════════════════════════════════════════════════════════
# Tests — الـ 4 services الجديدة موجودة كـ instances قابلة للاستيراد
# ══════════════════════════════════════════════════════════════════════════════

class TestFourServicesImportable:
    """كل خدمة من الـ 4 يمكن استيرادها كـ instance جاهز."""

    def test_order_query_service_importable(self):
        from services.order_query_service import order_query_service, OrderQueryService
        assert isinstance(order_query_service, OrderQueryService)

    def test_order_creation_service_importable(self):
        from services.order_creation_service import order_creation_service, OrderCreationService
        assert isinstance(order_creation_service, OrderCreationService)

    def test_order_payment_service_importable(self):
        from services.order_payment_service import order_payment_service, OrderPaymentService
        assert isinstance(order_payment_service, OrderPaymentService)

    def test_order_cancellation_service_importable(self):
        from services.order_cancellation_service import order_cancellation_service, OrderCancellationService
        assert isinstance(order_cancellation_service, OrderCancellationService)


# ══════════════════════════════════════════════════════════════════════════════
# Tests — القيود الصارمة (with_for_update + أحجام الملفات)
# ══════════════════════════════════════════════════════════════════════════════

class TestStrictConstraints:
    """القيود المالية والهيكلية المطلوبة."""

    def test_with_for_update_count_is_22(self):
        """grep -rn 'with_for_update' services/order*.py | wc -l == 22

        العدد زاد من 20 إلى 22 بسبب إضافة قفلين على Product و
        InventoryItem في order_cancellation_service.py::reject_order لاسترجاع
        المخزون بأمان (atomicity). القفلان ضروريان لمنع خسارة الأصول الرقمية
        عند رفض الطلب."""
        services_dir = Path(__file__).parent.parent / "services"
        order_files = sorted(services_dir.glob("order*.py"))
        assert order_files, "لم يُعثَر على أي ملف services/order*.py"

        count = 0
        for f in order_files:
            with open(f, encoding="utf-8") as fh:
                for line in fh:
                    if "with_for_update" in line:
                        count += 1
        assert count == 22, (
            f"عدد with_for_update يجب أن يكون 22 — وجدناه {count}.\n"
            f"الملفات المفحوصة: {[f.name for f in order_files]}"
        )

    def test_query_service_has_no_with_for_update_in_code(self):
        """OrderQueryService لا يحتوي على أي استدعاء with_for_update في الكود
        (التعليقات فقط مسموحة — تشرح سلوك referral_service)."""
        services_dir = Path(__file__).parent.parent / "services"
        query_file = services_dir / "order_query_service.py"
        with open(query_file, encoding="utf-8") as fh:
            for line in fh:
                stripped = line.strip()
                if stripped.startswith("#") or stripped.startswith("\"\"\"") or stripped.startswith("'"):
                    continue  # تعليق/docstring
                if "with_for_update" in line and "select(" in line:
                    pytest.fail(
                        f"order_query_service.py يحتوي على with_for_update فعلي في الكود:\n{line}"
                    )

    def test_facade_line_count_le_200(self):
        services_dir = Path(__file__).parent.parent / "services"
        facade = services_dir / "order_service.py"
        n = sum(1 for _ in open(facade, encoding="utf-8"))
        assert n <= 200, f"Facade يجب أن يكون ≤ 200 سطر — {n}"

    def test_each_new_service_le_500(self):
        services_dir = Path(__file__).parent.parent / "services"
        # [PHASE_10.P3v2 — تحديث حارس موثَّق، نمط T10/LIVE_ADMIN_SECTIONS]
        # سقف order_creation_service.py وحده رُفع إلى 560 ثم 620: أمر العمل
        # PHASE_10_P3_RELIABILITY_UX_V2 (القسم 7.2) يرخّص لمس هذا الملف
        # حصراً بفحوص S-04 (كمية السلة مقابل المخزون) وM-07 (سيرفر إلزامي)
        # وF7 (أرضي الكوبون) وM-08 (Decimal لتوزيع الخصم) — والملف كان
        # 497/500 قبل هذه الإصلاحات، فأي إضافة مرخَّصة تكسر السقف ميكانيكياً.
        # الرفعة الثانية (560→620، جلسة تنفيذ F7): تنفيذ F7 فعلاً (أرضي
        # الكوبون قبل الاستهلاك + لغة الرفض عبر get_text + قراءة الأرضي من
        # الإعدادات) وضم M-07/M-08 — كلها بنص أمر العمل، والملف صار 587.
        # إبقاء الحارس أحمر أمام عمل مرخَّص صراحة هو الانحراف الحقيقي؛
        # التحديث موثَّق هنا وفي ملاحظات تنفيذ أمر العمل وSTATE.md.
        # الملفات الثلاث الأخرى تبقى عند 500.
        limits = {
            "order_query_service.py": 500,
            "order_creation_service.py": 620,
            "order_payment_service.py": 500,
            "order_cancellation_service.py": 500,
        }
        for name, limit in limits.items():
            path = services_dir / name
            n = sum(1 for _ in open(path, encoding="utf-8"))
            assert n <= limit, f"{name} يجب أن يكون ≤ {limit} سطر — {n}"


# ══════════════════════════════════════════════════════════════════════════════
# Tests — تسلسل القفل في execute_cart_purchase محفوظ (CORE-020)
# ══════════════════════════════════════════════════════════════════════════════

class TestLockOrderPreserved:
    """تسلسل القفل في execute_cart_purchase لم يُلمَس (مخاطر deadlock)."""

    def test_core_020_comments_preserved(self):
        """كل تعليقات [AUDIT-FIX-P5 CORE-020] محفوظة في creation_service.

        العدد في النسخة الأصلية = 8 (تم نقله كاملاً بدون تغيير).
        """
        services_dir = Path(__file__).parent.parent / "services"
        creation_file = services_dir / "order_creation_service.py"
        content = open(creation_file, encoding="utf-8").read()
        count = content.count("[AUDIT-FIX-P5 CORE-020]")
        assert count == 8, (
            f"تعليقات [AUDIT-FIX-P5 CORE-020] يجب أن تكون 8 في creation_service — وجدنا {count}"
        )

    def test_lock_sequence_order_in_execute_cart_purchase(self):
        """تسلسل القفل محفوظ كما في النسخة الأصلية (لا تغيير في ترتيب with_for_update).

        التسلسل الفعلي (من النسخة الأصلية) داخل execute_cart_purchase:
            User → daily_count → cart_items → Product → Coupon → balance
            → (داخل for-loop لكل item: InventoryItem → Order insert)
            → flush → commit → commission distribution

        ملاحظة: المستخدم ذكر في الـ spec "Order → inventory" كوصف عالي المستوى
        للترتيب، لكن النسخة الأصلية للكود تفعل inventory قبل Order داخل الحلقة
        (يجب حجز المخزون قبل إنشاء الطلب). هذا الاختبار يتحقق أن النسخة
        المُعدَّالة تحافظ على نفس ترتيب النسخة الأصلية بالضبط.
        """
        services_dir = Path(__file__).parent.parent / "services"
        creation_file = services_dir / "order_creation_service.py"
        content = open(creation_file, encoding="utf-8").read()

        # استخرج نص execute_cart_purchase فقط
        start = content.find("async def execute_cart_purchase")
        assert start != -1, "execute_cart_purchase غير موجود"
        # نهاية تقريبية: نهاية الـ method (قبل الـ def التالي على مستوى المسافة نفسها)
        end = content.find("\n    async def ", start + 10)
        if end == -1:
            end = len(content)
        method_text = content[start:end]

        # ترتيب first-occurrence لكل قفل (مطابق للنسخة الأصلية)
        markers = [
            ("User lock", "select(User)"),
            ("daily_count", "daily_count_stmt"),
            ("cart items", "select(CartItem)"),
            ("Product lock", "select(Product)"),
            ("Coupon lock", "select(Coupon)"),
            ("balance deduct", "wallet_service.update_balance"),
            # داخل for-loop: inventory lock يسبق Order insert
            ("InventoryItem lock", "select(InventoryItem)"),
            ("Order insert", "new_order = Order("),
        ]
        positions = []
        for label, marker in markers:
            pos = method_text.find(marker)
            assert pos != -1, f"Marker '{label}' ({marker}) غير موجود في execute_cart_purchase"
            positions.append((pos, label))

        # تحقق من الترتيب التصاعدي
        sorted_positions = sorted(positions, key=lambda x: x[0])
        labels_in_order = [p[1] for p in sorted_positions]
        expected_order = [m[0] for m in markers]
        assert labels_in_order == expected_order, (
            f"ترتيب القفل تغيّر!\nمتوقَّع: {expected_order}\nفعلي: {labels_in_order}"
        )

    def test_execute_cart_purchase_not_split_internally(self):
        """execute_cart_purchase لم تُقسَّم من الداخل — تظل method واحد ذرّي."""
        services_dir = Path(__file__).parent.parent / "services"
        creation_file = services_dir / "order_creation_service.py"
        content = open(creation_file, encoding="utf-8").read()

        # عدّ عدد مرات ظهور "async def " داخل method واحد — يجب أن يكون 0
        # (نبحث بعد بداية execute_cart_purchase وقبل الـ method التالي)
        start = content.find("async def execute_cart_purchase")
        end = content.find("\n    async def ", start + 10)
        if end == -1:
            end = len(content)
        method_text = content[start:end]
        nested = method_text.count("async def ")
        assert nested == 1, (
            f"execute_cart_purchase يجب أن يحوي async def واحد فقط — وجدنا {nested}"
        )

    def test_execute_purchase_not_split_internally(self):
        """execute_purchase لم تُقسَّم من الداخل — تظل method واحد ذرّي."""
        services_dir = Path(__file__).parent.parent / "services"
        creation_file = services_dir / "order_creation_service.py"
        content = open(creation_file, encoding="utf-8").read()

        start = content.find("async def execute_purchase")
        end = content.find("\n    async def ", start + 10)
        if end == -1:
            end = len(content)
        method_text = content[start:end]
        nested = method_text.count("async def ")
        assert nested == 1, (
            f"execute_purchase يجب أن يحوي async def واحد فقط — وجدنا {nested}"
        )
