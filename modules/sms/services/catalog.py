"""
modules/sms/services/catalog.py — محرك تنظيم وعرض خدمات الأرقام المؤقتة.

[NAV-CAT v3.0 / المرحلة 3 — 3.2] نقل مباشر لنمط ``modules/smm/services/
catalog.py`` (HOTFIX-3) مكيَّفاً على شكل خدمات SMSPool:

  - خدمة SMSPool مسطّحة: ``{"ID": 1209, "name": "TikTok/Douyin", ...}``
    (بلا فئة/منصة) — لذا لا يوجد فهرس منصات→فئات؛ الخدمات نفسها هي
    «فئات المزود» وتُرتَّب طبيعياً وتُرقَّم 10/صفحة في المعالجات.
  - ``search_ranked`` منقول حرفياً (من catalog.py:203-242 في SMM) مع
    مرادفات عربية لمنصات خدمات الأرقام (واتساب، تليجرام، جوجل...).

القواعد الصارمة (نفس عقد SMM):
  - لا منطق مالي هنا إلا حساب سعر البيع للعرض.
  - لا DB ولا Telegram — دوال نقية تُختبر مباشرة.
  - كل الفرز عبر utils.natural_sort.natural_sort_key.
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Dict, List, Optional

from utils.natural_sort import natural_sort_key

# ── مرادفات عربية → إنجليزية (البحث بلغة العميل) ──────────────────────────
# منقول من خريطة SMM مع إضافة منصات خاصة بخدمات الأرقام (واتساب/جوجل/
# مايكروسوفت/باي بال...) — تُطبَّق قبل التقطيع ثم لكل توكن منفرد.

_AR_PHRASES: List[tuple] = [
    ("تيك توك", "tiktok"), ("تيكتوك", "tiktok"),
    ("آي تيونز", "itunes"),
]

_AR_TOKENS: Dict[str, str] = {
    # منصات شائعة في خدمات الأرقام المؤقتة
    "انستغرام": "instagram", "انستجرام": "instagram", "إنستغرام": "instagram",
    "انستا": "instagram", "إنستا": "instagram", "انستقرام": "instagram",
    "تيك": "tiktok",
    "يوتيوب": "youtube", "يوتوب": "youtube",
    "فيسبوك": "facebook", "فيس": "facebook", "فيسبوک": "facebook",
    "تيليجرام": "telegram", "تليجرام": "telegram", "تلجرام": "telegram",
    "تغرام": "telegram", "تيليغرام": "telegram",
    "تويتر": "twitter",
    "سنابشات": "snapchat", "سناب": "snapchat",
    "واتساب": "whatsapp", "واتس": "whatsapp", "واتساب+": "whatsapp",
    "جوجل": "google",
    "مايكروسوفت": "microsoft",
    "ابل": "apple",
    "امازون": "amazon",
    "نتفليكس": "netflix",
    "ديسكورد": "discord",
    "اوبر": "uber",
    "باي": "paypal", "بايبال": "paypal",
    "فايبر": "viber",
    "سيجنال": "signal", "سينال": "signal",
    "ويشات": "wechat", "ويتشات": "wechat",
    "تايندر": "tinder",
    "لينكد": "linkedin", "لينكدإن": "linkedin",
    "بينتريست": "pinterest",
    "ريديت": "reddit",
    "سبوتيفاي": "spotify", "سبوتفاي": "spotify",
    "تويتش": "twitch",
    "لاين": "line",
    "ويبو": "weibo",
    "بينانس": "binance",
    "كريبتو": "crypto",
}

_SPLIT_RE = re.compile(r"[\s,/|·•—\-–:()\[\]]+")


def normalize_text(value) -> str:
    """تطبيع نص للعرض/المقارنة: lower + إزالة الفراغات الزائدة."""
    return re.sub(r"\s+", " ", str(value or "")).strip().lower()


def _service_field(svc: dict, *names: str):
    """أول حقل موجود من الأسماء البديلة (ID/id، name...)."""
    for n in names:
        if svc.get(n) is not None:
            return svc.get(n)
    return None


def service_id_of(svc: dict) -> str:
    """معرّف خدمة SMSPool نصاً (ID/id)."""
    return str(_service_field(svc, "ID", "id", "service") or "")


def service_name_of(svc: dict) -> str:
    """اسم خدمة SMSPool نصاً."""
    return str(_service_field(svc, "name") or service_id_of(svc))


def tokenize_query(query: str) -> List[str]:
    """تقطيع استعلام البحث إلى توكنات إنجليزية موحَّدة — نقل مباشر من
    SMM: استبدال العبارات العربية متعددة الكلمات ثم التقطيع ثم ترجمة
    كل توكن عربي مفرد. الاستعلام الفارغ يُعيد قائمة فارغة."""
    if not query:
        return []
    text = str(query).strip().lower()
    for ar, en in _AR_PHRASES:
        text = text.replace(ar, en)
    tokens: List[str] = []
    for raw in _SPLIT_RE.split(text):
        token = raw.strip()
        if not token:
            continue
        token = _AR_TOKENS.get(token, token)
        if token not in tokens:
            tokens.append(token)
    return tokens


# ── البحث المرتَّب (متعدد الكلمات + مرادفات عربية) ────────────────────────
# [NAV-CAT v3.0 / المرحلة 3 — 3.2] نقل مباشر من modules/smm/services/
# catalog.py:203-242 — نفس بنية النقاط والفرز؛ حقل الفئة فارغ دائماً
# لخدمات SMSPool المسطّحة (بلا فئات) فتبقى نقاط الاسم/المنصة.

def search_ranked(services: List[dict], query: str,
                  limit: int = 30) -> List[dict]:
    """بحث AND على كل التوكنات (الاسم) مع ترتيب بالنقاط:

    - توكن داخل الاسم: +10 · داخل الاسم المستعار (الكلمات داخل
      «/» كـ TikTok/Douyin): +4
    - الاسم يبدأ بأول توكن: +8 · الاسم يساوي الاستعلام كاملاً: +15

    أي خدمة لا تحوي كل التوكنات تُستبعد (AND صارم). التعادل يُحسم
    بالفرز الطبيعي للاسم (لا عشوائية المزوّد)."""
    tokens = tokenize_query(query)
    if not tokens or not isinstance(services, list):
        return []
    scored: List[tuple] = []
    for svc in services:
        if not isinstance(svc, dict):
            continue
        name = normalize_text(_service_field(svc, "name"))
        alias = normalize_text(_service_field(svc, "description"))
        score = 0
        ok = True
        for token in tokens:
            in_name = token in name
            in_alias = token in alias
            if not (in_name or in_alias):
                ok = False
                break
            score += (10 if in_name else 0) + (4 if in_alias else 0)
        if not ok:
            continue
        if name.startswith(tokens[0]):
            score += 8
        if name == " ".join(tokens):
            score += 15
        scored.append((score, svc))
    scored.sort(key=lambda pair: (
        -pair[0], natural_sort_key(service_name_of(pair[1]))))
    return [svc for _, svc in scored[:max(1, limit)]]


# ── فرز وعرض ──────────────────────────────────────────────────────────────

def sort_services_natural(services: List[dict]) -> List[dict]:
    """فرز طبيعي للخدمات بالاسم — قائمة جديدة (لا تعديل المدخلة)."""
    items = [s for s in (services or []) if isinstance(s, dict)]
    items.sort(key=lambda s: natural_sort_key(service_name_of(s)))
    return items


def truncate(text: str, limit: int = 60) -> str:
    """قص نص لعرض زر (إضافة … عند القص) — نقل مباشر من SMM."""
    s = str(text or "").strip()
    return s if len(s) <= limit else s[: limit - 1].rstrip() + "…"


def format_cents(cents: int) -> str:
    """سنتات → نص دولار برقمين: 125 → '1.25' — نقل مباشر من SMM."""
    return f"{int(cents) / 100:.2f}"


# ── سعر البيع للعرض (لا يُعرض سعر المزوّد الخام للعميل أبداً) ───────────────

#: حقول سعر محتملة في كائن خدمة SMSPool الخام (بالدولار نصاً عادةً).
#: القائمة دفاعية: الجرد الفعلي لواجهة /service/retrieve_all غير موثَّق
#: حقول أسعار بصورة ثابتة — أي حقل غير موجود يُتجاهل بهدوء.
_SERVICE_PRICE_FIELDS = ("price_1", "price", "min_price", "cost")


def service_cost_cents(svc: dict) -> Optional[int]:
    """أول حقل سعر صالح في كائن الخدمة (دولار → سنتات) أو None.

    الفشل الصامت متعمد: غياب السعر لا يكسر القوائم — الوصف يتراجع
    للنص الإرشادي القائم (السعر عند الضغط)."""
    if not isinstance(svc, dict):
        return None
    for field in _SERVICE_PRICE_FIELDS:
        raw = svc.get(field)
        if raw is None or raw == "":
            continue
        try:
            value = Decimal(str(raw))
        except (InvalidOperation, ValueError, TypeError):
            continue
        if value <= 0:
            continue
        return int(value * 100)
    return None


def compute_sell_cents(cost_cents, multiplier, fixed_fee_cents: int) -> int:
    """سعر البيع بالسنتات — نفس معادلة sms_user_handlers الحرفية:
    ``int(Decimal(cost) × multiplier) + fixed_fee``."""
    try:
        mult = Decimal(str(multiplier))
    except (InvalidOperation, ValueError, TypeError):
        mult = Decimal("2.0")
    if mult < Decimal("1.0"):
        mult = Decimal("1.0")
    try:
        fee = int(fixed_fee_cents or 0)
    except (ValueError, TypeError):
        fee = 0
    return int(Decimal(str(cost_cents)) * mult) + fee


#: صيغة لاحقة السعر في وصف نتائج البحث inline — عبر i18n عند المستدعين
#: (مفتاح sms_inline_price_from) وهذه القيمة النقية الافتراضية للدالة.
DEFAULT_FROM_PRICE_TPL = "من {price}$"


def service_price_hint(svc: dict, multiplier, fixed_fee_cents: int,
                       price_tpl: str = DEFAULT_FROM_PRICE_TPL) -> Optional[str]:
    """وصف سعر ابتدائي لنتيجة خدمة («من X.XX$») أو None عند غياب السعر
    (المستدعي يتراجع للنص الإرشادي القائم) — [المرحلة 3 — 3.4/P-23]."""
    cost = service_cost_cents(svc)
    if cost is None:
        return None
    try:
        return str(price_tpl).format(price=format_cents(
            compute_sell_cents(cost, multiplier, fixed_fee_cents)))
    except (KeyError, IndexError, ValueError):
        return None


__all__ = [
    "normalize_text",
    "service_id_of",
    "service_name_of",
    "tokenize_query",
    "search_ranked",
    "sort_services_natural",
    "truncate",
    "format_cents",
    "service_cost_cents",
    "compute_sell_cents",
    "service_price_hint",
]
