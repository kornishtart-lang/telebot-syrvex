"""utils/natural_sort.py — الفرز الطبيعي لعرض الباقات
=====================================================

[PHASE_10.P3 / F4-ب — F-09] جذر «التسلس العشوائي»: قائمة باقات القسم كانت
تُعرض بترتيب الإدراج (ترتيب رد المزود) بلا أي فرز — الترتيب الطبيعي
(الأرقام داخل النص تُقارن رقمياً: «86» < «172» < «1290» — وليس معجمياً
«1290» < «172» < «86») يُطبَّق في طبقة العرض على القائمة الجُمعت — بلا
عمود DB جديد وبلا ترحيل (نص V1 حرفياً).

[إضافة V2 رقم 1] نفس دالة المفتاح تُستهلك من شاشات الأدمن (F5) — لا نسخ
منطق: الاستيراد من هنا حصراً.

الترتيب داخل اللعبة (نص V1): الباقات الرقمية تصاعدياً، ثم غير الرقمية
(تمريرات/أكواد) أبجدياً.
"""
from __future__ import annotations

import re
from typing import Any, Tuple

_NUM_SPLIT = re.compile(r"(\d+)")
_LEADING_NUM = re.compile(r"^(\d+)")


def natural_sort_key(value: Any) -> Tuple[tuple, ...]:
    """مفتاح الفرز الطبيعي لسلسلة نصية.

    كل جزء يُمثَّل بثلاثية (نوع، رقم، نص) متجانسة الأنواع دائماً — لا
    انفجار TypeError بين int وstr في المقارنات (الخطأ الكلاسيكي في
    الفرز الطبيعي البسيط):
      «86 Diamonds»    → ((1, 86, ''), (0, 0, ' diamonds'))
      «172 Diamonds»   → ((1, 172, ''), (0, 0, ' diamonds'))
      «Twilight Pass»  → ((0, 0, 'twilight pass'))
    الأرقام تُقارن رقمياً داخل النص («86» < «172» < «1290») والباقي
    معجمياً غير حساس لحالة الأحرف.
    """
    parts = _NUM_SPLIT.split(str(value))
    key = []
    for part in parts:
        if not part:
            continue
        if part.isdigit():
            key.append((1, int(part), ""))
        else:
            key.append((0, 0, part.lower()))
    return tuple(key)


def product_sort_key(product: Any) -> tuple:
    """مفتاح ترتيب عرض الباقات (F4-ب — نص V1 حرفياً).

    الباقات الرقمية أولاً تصاعدياً (الرقم المعياري من `external_denom`
    إن كان رقماً صرفاً، وإلا الرقم البادئ من الاسم)، ثم غير الرقمية
    (تمريرات/أكواد) أبجدياً بالفرز الطبيعي.
    """
    denom = str(getattr(product, "external_denom", "") or "").strip()
    name = str(getattr(product, "name", "") or "").strip()
    if denom.isdigit():
        return (0, int(denom), 0, natural_sort_key(name))
    lead = _LEADING_NUM.match(name)
    if lead:
        return (0, int(lead.group(1)), 0, natural_sort_key(name))
    return (1, 0, 0, natural_sort_key(name))


def normalize_products_sort(value: Any) -> str:
    """[NAV-CAT v3.0 / المرحلة 2 — P-20] تطبيع قيمة فرز الباقات إلى n/a/d —
    أي قيمة أخرى (بما فيها None) → 'n' (نفس عقد ``normalize_sort`` في SMM:
    توافق خلفي R13 — كولباكات ``prods:{cat}:{page}`` القديمة بلا حقل الفرز
    تُفك بالافتراضي 'n').
    """
    key = str(value or "n").strip().lower()[:1]
    return key if key in ("a", "d") else "n"


def sort_products(products: Any, sort: str = "n") -> list:
    """[NAV-CAT v3.0 / المرحلة 2 — P-20] فرز قائمة باقات القسم (n/a/d):

    - 'n' الافتراضي: الفرز الطبيعي القائم (``product_sort_key``).
    - 'a' الأرخص / 'd' الأغلى: بالسعر (``price_usd`` سنتات) — فرز مستقر
      فوق الفرز الطبيعي: الباقات المتساوية سعراً تحافظ على ترتيبها
      الطبيعي. الفرز في طبقة العرض على القائمة الجُمعة — بلا عمود DB
      وبلا ترحيل (نفس فلسفة F4-ب).
    """
    ordered = sorted(products, key=product_sort_key)
    if sort == "a":
        return sorted(
            ordered, key=lambda p: int(getattr(p, "price_usd", 0) or 0))
    if sort == "d":
        return sorted(
            ordered, key=lambda p: -int(getattr(p, "price_usd", 0) or 0))
    return ordered
