"""
utils/money.py — دوال مشتركة لمعالجة القيم المالية
TECH-01: استخراج _parse_money_to_cents من admin_products_fsm.py و admin_users_handler.py
"""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


def parse_money_to_cents(raw_value: str) -> int:
    """
    تحويل قيمة مالية نصية إلى سنتات (int) باستخدام Decimal — لا float أبداً.

    أمثلة:
        "10" → 1000
        "10.5" → 1050
        "10,99" → 1099 (الفاصلة تُعامَل كنقطة عشرية)

    يرفع ValueError عند إدخال غير صالح أو قيمة سالبة.
    """
    normalized = (raw_value or "").strip().replace(",", ".")
    try:
        amount = Decimal(normalized)
    except InvalidOperation as exc:
        raise ValueError("invalid monetary amount") from exc
    if amount < 0:
        raise ValueError("negative monetary amount")
    return int((amount * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def format_cents_as_usd(cents) -> str:
    """
    [NAV-CAT v3.0 / المرحلة 2 — R7] تنسيق سنتات إلى دولار للعرض — Decimal
    دائماً (لا float أبداً)، بمنزلتين عشريتين وفواصل آلاف:
    550 → '5.50' · 123456 → '1,234.56' · None/سالب صفر → '0.00'.

    تُستهلك من ترويسة «ابتداءً من X$» في شاشات الأقسام (products.py)
    — نفس عقد عرض الأسعار في keyboards.py حرفياً.
    """
    amount = Decimal(cents or 0) / Decimal(100)
    return f"{amount:,.2f}"


def validate_positive_decimal(raw_value: str) -> str:
    """
    التحقق من أن القيمة النصية عدد عشري موجب — يُعيد القيمة المُطبَّعة.
    يرفع ValueError عند إدخال غير صالح أو قيمة صفر/سالبة.
    """
    normalized = (raw_value or "").strip().replace(",", ".")
    try:
        amount = Decimal(normalized)
    except InvalidOperation as exc:
        raise ValueError("invalid decimal amount") from exc
    if amount <= 0:
        raise ValueError("decimal amount must be positive")
    return normalized
