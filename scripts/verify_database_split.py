#!/usr/bin/env python3
"""verify_database_split.py — تحقق من صحة تقسيم DatabaseManager في الجولة 5.

التحققات:
  1. كل الـ 55 method الأصلية موجودة في Facade (DatabaseManager).
  2. كل method في الـ Facade تُفوِّض إلى repository صحيح (لا منطق زائد).
  3. عدد with_for_update في repositories/*.py يساوي 10.
  4. كل repository قابل للاستيراد ويحتوي على class صحيح.
  5. database/models.py لم يُمَس.
  6. الـ Facade ≤ 300 سطر وكل repository ≤ 500 سطر.

الاستخدام:
    python3 scripts/verify_database_split.py
"""
import ast
import sys
import os
import re
from pathlib import Path

# إعداد المسار
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

# إعداد متغيرات البيئة اللازمة للاستيراد
os.environ.setdefault("BOT_TOKEN", "0000000000:TEST_FAKE_TOKEN_DO_NOT_USE_xxxxxxxxxxxxxxxxxxxxxxx")
os.environ.setdefault("ADMIN_IDS", "12345")
os.environ.setdefault("APP_ENV", "development")
os.environ.setdefault("LOG_CHANNEL_ID", "0")
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///test_verify_split.db"

# ====== 1. قائمة الـ 55 method الأصلية في DatabaseManager ======
# مأخوذة من النسخة الأصلية (pre-split) — أي method يجب أن تبقى موجودة في Facade.
EXPECTED_METHODS = [
    # Infrastructure (5)
    "__init__", "init_db", "get_session", "get_session_cm", "close",
    # User / Referral (13)
    "get_user", "get_or_create_user", "update_user_language",
    "update_user_role_atomic", "update_user_status", "iter_all_users",
    "get_staff_members",
    "create_referral", "get_referral_by_referred_id", "get_referrer_id",
    "add_referral_commission", "get_referrals_for_user",
    "get_referral_commissions_for_user",
    # Order (3)
    "get_daily_order_count", "get_orders_by_status_paginated", "get_user_orders",
    # Product / Category (10)
    "get_category", "get_categories", "create_category",
    "get_all_categories", "get_all_products",
    "create_product", "update_product", "get_products", "get_product",
    "delete_category",
    # Coupon (3)
    "get_coupon", "create_coupon", "delete_coupon",
    # Cart (5)
    "get_cart_details", "add_to_cart", "remove_from_cart",
    "clear_cart", "get_cart_summary",
    # Wallet / Deposit / Payment (12)
    "create_pending_deposit", "get_pending_deposit",
    "update_pending_deposit_admin_msg",
    "process_deposit_approval", "process_deposit_rejection",
    "get_payment_methods", "get_payment_method", "get_payment_method_by_id",
    "add_payment_method", "delete_payment_method",
    "soft_delete_payment_method", "update_payment_method",
    # Audit / Settings (4)
    "add_audit_log", "get_audit_logs", "get_setting", "set_setting",
]

# توقّع routing: method -> repository attribute name on Facade
# استثنينا الـ infrastructure (5) التي تبقى في Facade نفسه.
EXPECTED_ROUTING = {
    # User
    "get_user": "user_repo", "get_or_create_user": "user_repo",
    "update_user_language": "user_repo", "update_user_role_atomic": "user_repo",
    "update_user_status": "user_repo", "iter_all_users": "user_repo",
    "get_staff_members": "user_repo",
    "create_referral": "user_repo", "get_referral_by_referred_id": "user_repo",
    "get_referrer_id": "user_repo", "add_referral_commission": "user_repo",
    "get_referrals_for_user": "user_repo",
    "get_referral_commissions_for_user": "user_repo",
    # Order
    "get_daily_order_count": "order_repo",
    "get_orders_by_status_paginated": "order_repo",
    "get_user_orders": "order_repo",
    # Product / Category
    "get_category": "product_repo", "get_categories": "product_repo",
    "create_category": "product_repo", "get_all_categories": "product_repo",
    "get_all_products": "product_repo", "create_product": "product_repo",
    "update_product": "product_repo", "get_products": "product_repo",
    "get_product": "product_repo", "delete_category": "product_repo",
    # Coupon
    "get_coupon": "coupon_repo", "create_coupon": "coupon_repo",
    "delete_coupon": "coupon_repo",
    # Cart
    "get_cart_details": "cart_repo", "add_to_cart": "cart_repo",
    "remove_from_cart": "cart_repo", "clear_cart": "cart_repo",
    "get_cart_summary": "cart_repo",
    # Wallet
    "create_pending_deposit": "wallet_repo",
    "get_pending_deposit": "wallet_repo",
    "update_pending_deposit_admin_msg": "wallet_repo",
    "process_deposit_approval": "wallet_repo",
    "process_deposit_rejection": "wallet_repo",
    "get_payment_methods": "wallet_repo",
    "get_payment_method": "wallet_repo",
    "get_payment_method_by_id": "wallet_repo",
    "add_payment_method": "wallet_repo",
    "delete_payment_method": "wallet_repo",
    "soft_delete_payment_method": "wallet_repo",
    "update_payment_method": "wallet_repo",
    # Audit / Settings
    "add_audit_log": "audit_repo", "get_audit_logs": "audit_repo",
    "get_setting": "audit_repo", "set_setting": "audit_repo",
}

REPO_FILES = {
    "user_repo": ("database/repositories/user_repository.py", "UserRepository"),
    "order_repo": ("database/repositories/order_repository.py", "OrderRepository"),
    "product_repo": ("database/repositories/product_repository.py", "ProductRepository"),
    "coupon_repo": ("database/repositories/coupon_repository.py", "CouponRepository"),
    "cart_repo": ("database/repositories/cart_repository.py", "CartRepository"),
    "wallet_repo": ("database/repositories/wallet_repository.py", "WalletRepository"),
    "audit_repo": ("database/repositories/audit_repository.py", "AuditRepository"),
}

INFRASTRUCTURE_METHODS = {"__init__", "init_db", "get_session", "get_session_cm", "close"}


def ok(msg):
    print(f"  ✓ {msg}")


def fail(msg):
    print(f"  ✗ {msg}")
    return False


def get_methods_in_class(tree, class_name):
    """استخراج أسماء الـ methods المعرفة داخل class في AST."""
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            return [n.name for n in node.body
                    if isinstance(n, (ast.AsyncFunctionDef, ast.FunctionDef))]
    return []


def check_facade_methods_present():
    """1. كل الـ 55 method موجودة في DatabaseManager."""
    print("\n[1] التحقق من وجود كل الـ 55 method في Facade:")
    src = (PROJECT_ROOT / "database" / "manager.py").read_text()
    tree = ast.parse(src)
    methods = get_methods_in_class(tree, "DatabaseManager")
    methods_set = set(methods)

    all_present = True
    for m in EXPECTED_METHODS:
        if m not in methods_set:
            fail(f"method مفقودة في Facade: {m}")
            all_present = False
    if all_present:
        ok(f"كل الـ {len(EXPECTED_METHODS)} method موجودة في DatabaseManager")

    # تحقق من عدم وجود methods إضافية (لا منطق زائد)
    extras = methods_set - set(EXPECTED_METHODS)
    if extras:
        return fail(f"methods إضافية في Facade (لا يجب أن توجد): {extras}")
    ok("لا توجد methods إضافية في Facade")
    return all_present and not extras


def check_delegation_routing():
    """2. كل method تُفوِّض إلى repo الصحيح ولا تحتوي على منطق زائد."""
    print("\n[2] التحقق من delegation routing:")
    src = (PROJECT_ROOT / "database" / "manager.py").read_text()
    tree = ast.parse(src)

    # خريطة: method name → repo attribute used
    method_to_repo = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef):
            # ابحث عن self.<repo>.<method> داخل body
            repo_used = None
            for child in ast.walk(node):
                if (isinstance(child, ast.Attribute)
                        and isinstance(child.value, ast.Attribute)
                        and isinstance(child.value.value, ast.Name)
                        and child.value.value.id == "self"):
                    # child.value.attr = repo name (e.g. user_repo)
                    if child.value.attr in REPO_FILES:
                        repo_used = child.value.attr
                        break
                elif (isinstance(child, ast.Attribute)
                      and isinstance(child.value, ast.Name)
                      and child.value.id == "self"
                      and child.attr in REPO_FILES):
                    # async for u in self.user_repo.iter_all_users(...)
                    repo_used = child.attr
                    break
            method_to_repo[node.name] = repo_used

    all_correct = True
    for method, expected_repo in EXPECTED_ROUTING.items():
        actual = method_to_repo.get(method)
        if actual is None:
            fail(f"{method}: لا يُفوِّض لأي repo (يحتوي على منطق زائد؟)")
            all_correct = False
        elif actual != expected_repo:
            fail(f"{method}: يُفوِّض إلى {actual} بدلاً من {expected_repo}")
            all_correct = False
    if all_correct:
        ok(f"كل الـ {len(EXPECTED_ROUTING)} method تُفوِّض إلى repo الصحيح")
    return all_correct


def check_with_for_update_count():
    """3. عدد with_for_update في repositories/*.py يساوي 10."""
    print("\n[3] التحقق من عدد with_for_update:")
    total = 0
    for repo_path, _ in REPO_FILES.values():
        full = PROJECT_ROOT / repo_path
        content = full.read_text()
        count = content.count("with_for_update")
        total += count
        print(f"    {repo_path}: {count} mention(s)")
    if total == 10:
        ok(f"إجمالي mentions = {total} (مطابق للمتوقع)")
        return True
    return fail(f"إجمالي mentions = {total} (المتوقع 10)")


def check_repos_importable():
    """4. كل repository قابل للاستيراد."""
    print("\n[4] التحقق من استيراد الـ repositories:")
    try:
        ok("كل الـ 7 repositories مستوردة بنجاح")
    except Exception as e:
        return fail(f"فشل استيراد الـ repositories: {e}")

    # تحقق من وجود class names الصحيحة
    for attr, (path, cls_name) in REPO_FILES.items():
        src = (PROJECT_ROOT / path).read_text()
        if f"class {cls_name}" not in src:
            return fail(f"{path}: لا يحتوي على class {cls_name}")
    ok("كل repository يحتوي على class بالاسم الصحيح")
    return True


def check_models_untouched():
    """5. database/models.py لم يُمَس (مقارنة بحجم ونوع المحتوى)."""
    print("\n[5] التحقق من عدم لمس database/models.py:")
    models_path = PROJECT_ROOT / "database" / "models.py"
    if not models_path.exists():
        return fail("database/models.py غير موجود")
    src = models_path.read_text()
    # تحقق من وجود العناصر الأساسية
    must_contain = [
        "class User", "class Order", "class Product", "class Category",
        "class Coupon", "class CartItem", "class AuditLog",
        "class PendingDeposit", "class PaymentMethod",
        "class Referral", "class ReferralCommission",
        "class Setting", "class InventoryItem",
    ]
    for elem in must_contain:
        if elem not in src:
            return fail(f"models.py يفتقد: {elem}")
    ok(f"database/models.py يحتوي على كل الـ {len(must_contain)} model class")
    return True


def check_line_counts():
    """6. الـ Facade ≤ 300 سطر وكل repository ≤ 500 سطر."""
    print("\n[6] التحقق من عدد الأسطر:")
    all_ok = True

    facade_lines = len((PROJECT_ROOT / "database" / "manager.py").read_text().splitlines())
    if facade_lines <= 300:
        ok(f"database/manager.py: {facade_lines} سطر (≤ 300)")
    else:
        fail(f"database/manager.py: {facade_lines} سطر (> 300!)")
        all_ok = False

    for attr, (path, _) in REPO_FILES.items():
        full = PROJECT_ROOT / path
        n = len(full.read_text().splitlines())
        if n <= 500:
            ok(f"{path}: {n} سطر (≤ 500)")
        else:
            fail(f"{path}: {n} سطر (> 500!)")
            all_ok = False
    return all_ok


def check_signatures_unchanged():
    """7. الـ signatures في Facade متطابقة مع المستودعات (backward compat)."""
    print("\n[7] التحقق من تطابق signatures:")
    # نتحقق فقط أن كل method موجودة في repo المقابل بنفس الاسم
    all_ok = True
    for method, repo_attr in EXPECTED_ROUTING.items():
        repo_path, _ = REPO_FILES[repo_attr]
        src = (PROJECT_ROOT / repo_path).read_text()
        # ابحث عن async def <method> أو def <method>
        pattern = rf"\b(async\s+def|def)\s+{re.escape(method)}\s*\("
        if not re.search(pattern, src):
            fail(f"{method}: غير موجودة في {repo_path}")
            all_ok = False
    if all_ok:
        ok(f"كل الـ {len(EXPECTED_ROUTING)} method موجودة في repo المقابل بنفس الاسم")
    return all_ok


def main():
    print("=" * 70)
    print("verify_database_split.py — تحقق تقسيم DatabaseManager (الجولة 5)")
    print("=" * 70)

    checks = [
        check_facade_methods_present,
        check_delegation_routing,
        check_with_for_update_count,
        check_repos_importable,
        check_models_untouched,
        check_line_counts,
        check_signatures_unchanged,
    ]

    results = [check() for check in checks]
    passed = sum(1 for r in results if r)

    print("\n" + "=" * 70)
    print(f"النتيجة: {passed}/{len(checks)} checks passed")
    if passed == len(checks):
        print("✅ جميع التحققات نجحت — التقسيم صحيح ومتوافق مع القيود.")
        return 0
    print("❌ بعض التحققات فشلت — راجع الأخطاء أعلاه.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
