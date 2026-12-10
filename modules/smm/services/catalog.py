"""
modules/smm/services/catalog.py — محرك تنظيم وعرض خدمات السوشيال ميديا.

[HOTFIX-3 / تقرير الإطلاق] جذر «البحث المبعثر»: المسار الوحيد لإيجاد خدمة
كان inline بحث substring خام بترتيب المزوّد وبلا أي تنظيم. هذا الملف هو
مصدر الحقيقة الوحيد لتنظيم الخدمات (منصات → فئات → خدمات بفرز طبيعي)
والبحث المرتَّب متعدد الكلمات (مع مرادفات عربية → إنجليزية) وحساب سعر
البيع المعروض للعميل (سعر المزوّد لا يُعرض للعميل أبداً).

القواعد الصارمة:
  - لا منطق مالي هنا إلا حساب سعر البيع للعرض (نفس معادلات smm_service
    الحرفية عبر compute_unit_sell_cents — لا معادلات مكررة).
  - لا DB ولا Telegram — دوال نقية تُختبر مباشرة.
  - كل الفرز عبر utils.natural_sort.natural_sort_key (الأرقام داخل النص
    تُقارن رقمياً — نفس عرف باقات الألعاب).
"""
from __future__ import annotations

import re
from decimal import Decimal
from typing import Dict, List, Optional

from utils.natural_sort import natural_sort_key

# ── المنصات المعروفة (كلمة مفتاحية → اسم عرض) — بترتيب الشعبية ──────────

_KNOWN_PLATFORMS: List[tuple] = [
    ("instagram",  "Instagram"),
    ("tiktok",     "TikTok"),
    ("youtube",    "YouTube"),
    ("facebook",   "Facebook"),
    ("telegram",   "Telegram"),
    ("twitter",    "Twitter / X"),
    ("snapchat",   "Snapchat"),
    ("spotify",    "Spotify"),
    ("twitch",     "Twitch"),
    ("linkedin",   "LinkedIn"),
    ("pinterest",  "Pinterest"),
    ("reddit",     "Reddit"),
    ("discord",    "Discord"),
    ("soundcloud", "SoundCloud"),
    ("threads",    "Threads"),
    ("vk",         "VK"),
    ("likee",      "Likee"),
    ("kwai",       "Kwai"),
    ("imo",        "IMO"),
    ("quora",      "Quora"),
    ("tumblr",     "Tumblr"),
    ("vimeo",      "Vimeo"),
    ("imdb",       "IMDb"),
    ("shazam",     "Shazam"),
    ("apple music", "Apple Music"),
    ("amazon",     "Amazon"),
    ("netflix",    "Netflix"),
]

# ── مرادفات عربية → إنجليزية (البحث بلغة العميل) ──────────────────────────
# تُطبَّق قبل التقطيع (عبارات متعددة الكلمات) ثم لكل توكن منفرد.

_AR_PHRASES: List[tuple] = [
    ("تيك توك", "tiktok"), ("تيكتوك", "tiktok"), ("تيك توك", "tiktok"),
    ("آي تيونا", "itune"), ("أبل ميوزك", "apple music"),
]

_AR_TOKENS: Dict[str, str] = {
    # منصات
    "انستغرام": "instagram", "انستجرام": "instagram", "إنستغرام": "instagram",
    "انستا": "instagram", "إنستا": "instagram", "انستقرام": "instagram",
    "تيك": "tiktok",
    "يوتيوب": "youtube", "يوتوب": "youtube",
    "فيسبوك": "facebook", "فيس": "facebook",
    "تيليجرام": "telegram", "تليجرام": "telegram", "تلجرام": "telegram",
    "تغرام": "telegram",
    "تويتر": "twitter",
    "سنابشات": "snapchat", "سناب": "snapchat",
    "سبوتيفاي": "spotify", "سبوتفاي": "spotify",
    "تويتش": "twitch",
    "لينكد": "linkedin", "لينكدإن": "linkedin",
    "بينتريست": "pinterest",
    "ريديت": "reddit",
    "ديسكورد": "discord",
    # أنواع الخدمات
    "متابعين": "followers", "متابع": "followers", "متابعات": "followers",
    "فولو": "followers",
    "لايكات": "likes", "لايك": "likes", "إعجابات": "likes", "اعجابات": "likes",
    "مشاهدات": "views", "مشاهدة": "views", "فيوهات": "views",
    "تعليقات": "comments", "كومنتات": "comments", "كومنت": "comments",
    "مشتركين": "subscribers", "مشترك": "subscribers", "سبسكرايبر": "subscribers",
    "إرسال": "share", "ارسال": "share", "مشاركات": "share",
    "حفظ": "save", "سيف": "save",
    "بث": "live", "لايف": "live",
    "ريلز": "reels",
    "ستوري": "story",
    "بلاي": "play", "تشغيل": "play",
    "استماع": "listen", "سامعي": "listeners",
    "تنزيل": "download",
}

_SPLIT_RE = re.compile(r"[\s,/|·•—\-–:()\[\]]+")


def normalize_text(value) -> str:
    """تطبيع نص للعرض/المقارنة: lower + إزالة الفراغات الزائدة."""
    return re.sub(r"\s+", " ", str(value or "")).strip().lower()


def _service_field(svc: dict, *names: str):
    """أول حقل موجود من الأسماء البديلة (service/id، name، category...)."""
    for n in names:
        if svc.get(n) is not None:
            return svc.get(n)
    return None


def derive_platform(svc: dict) -> str:
    """استنتاج المنصة من فئة الخدمة (أو اسمها) — منصات معروفة أولاً ثم
    أول كلمة من الفئة كاسم عرض (Title Case)."""
    category = normalize_text(_service_field(svc, "category"))
    name = normalize_text(_service_field(svc, "name"))
    for source in (category, name):
        if not source:
            continue
        for keyword, display in _KNOWN_PLATFORMS:
            if keyword in source:
                return display
    first = (category or name or "").split(" ")[0] if (category or name) else ""
    return (first.title() or "Other") if first else "Other"


# ── أيقونة نوع الخدمة وشارة الجودة (NAV-CAT v3.0 / المرحلة 1 — P-20) ────────

# كلمة مفتاحية (تُفحص في الاسم ثم الفئة) → أيقونة النوع.
_SERVICE_TYPE_ICONS: List[tuple] = [
    ("follower", "👥"),
    ("like", "❤️"),
    ("view", "👀"),
    ("comment", "💬"),
    ("subscriber", "📣"),
    ("share", "🔁"),
    ("repost", "🔁"),
]

# شارة الجودة من الاسم — [Real]⭐ / [HQ]💎 / [Fast]⚡ عند وجودها.
_SERVICE_BADGES: List[tuple] = [
    ("real", "⭐"),
    ("hq", "💎"),
    ("fast", "⚡"),
]

#: نمط مطابقة كلمة الجودة في الاسم: [Real] المربوطة أو كلمة مستقلة —
#: مُترجَم مسبقاً لكل شارة (بلا re.compile داخل الاستدعاء الساخن).
_SERVICE_BADGE_PATTERNS: Dict[str, "re.Pattern[str]"] = {
    keyword: re.compile(r"\[\s*" + re.escape(keyword) + r"\s*\]"
                        r"|\b" + re.escape(keyword) + r"\b")
    for keyword, _ in _SERVICE_BADGES
}


def derive_service_icon(svc: dict) -> str:
    """أيقونة نوع الخدمة (+ شارة الجودة عند وجودها في الاسم) —

    followers→👥 · likes→❤️ · views→👀 · comments→💬 · subscribers→📣 ·
    share/repost→🔁 · غير ذلك→📦. الشارة تُلحق بالأيقونة عند وجود كلمة
    الجودة في الاسم ([Real]⭐ / [HQ]💎 / [Fast]⚡) — مثال:
    "Instagram Followers [Real]" → "👥⭐". الاسم يُفحص أولاً (أكثر تحديداً
    للنوع) ثم الفئة. دالة نقية — نفس عرف derive_platform.
    """
    category = normalize_text(_service_field(svc, "category"))
    name = normalize_text(_service_field(svc, "name"))
    icon = "📦"
    for source in (name, category):
        if not source:
            continue
        for keyword, emoji in _SERVICE_TYPE_ICONS:
            if keyword in source:
                icon = emoji
                break
        if icon != "📦":
            break
    badge = ""
    if name:
        for keyword, emoji in _SERVICE_BADGES:
            if _SERVICE_BADGE_PATTERNS[keyword].search(name):
                badge = emoji
                break
    return f"{icon}{badge}" if badge else icon


def tokenize_query(query: str) -> List[str]:
    """تقطيع استعلام البحث إلى توكنات إنجليزية موحَّدة: استبدال العبارات
    العربية متعددة الكلمات ثم التقطيع ثم ترجمة كل توكن عربي مفرد.
    الاستعلام الفارغ يُعيد قائمة فارغة."""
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


# ── بناء الفهرس المنظَّم (منصات → فئات → خدمات) ──────────────────────────

def build_catalog(services: List[dict]) -> List[dict]:
    """تحويل قائمة خدمات المزوّد الخام إلى فهرس منظَّم:

    [{platform, categories: [{name, services: [svc, ...]}]}, ...]
    - المنصات: أبجدياً.
    - الفئات داخل المنصة: فرز طبيعي.
    - الخدمات داخل الفئة: فرز طبيعي بالاسم (لا ترتيب المزوّد الخام).

    القيمة الفارغة/غير القائمة → فهرس فارغ (لا انهيار).
    """
    if not isinstance(services, list):
        return []
    platforms: Dict[str, Dict[str, List[dict]]] = {}
    for svc in services:
        if not isinstance(svc, dict):
            continue
        platform = derive_platform(svc)
        category = str(_service_field(svc, "category") or derive_platform(svc)).strip()
        platforms.setdefault(platform, {}).setdefault(category, []).append(svc)

    catalog = []
    for platform in sorted(platforms, key=lambda p: (p != "Other", p.lower())):
        categories = [
            {"name": cat, "services": sorted(items, key=lambda s: natural_sort_key(
                str(_service_field(s, "name") or _service_field(s, "service", "id") or "")))}
            for cat, items in platforms[platform].items()
        ]
        categories.sort(key=lambda c: natural_sort_key(c["name"]))
        catalog.append({"platform": platform, "categories": categories})
    return catalog


def find_category_services(catalog: List[dict], plat_idx: int, cat_idx: int) -> Optional[dict]:
    """(منصة، فئة) بالفهارس → {platform, category, services} أو None.
    الفهارس خارج النطاق → None (لا استثناء)."""
    if not isinstance(catalog, list):
        return None
    if 0 <= plat_idx < len(catalog):
        platform_node = catalog[plat_idx]
        cats = platform_node.get("categories", [])
        if 0 <= cat_idx < len(cats):
            return {
                "platform": platform_node["platform"],
                "category": cats[cat_idx]["name"],
                "services": cats[cat_idx]["services"],
            }
    return None


# ── البحث المرتَّب (متعدد الكلمات + مرادفات عربية) ────────────────────────

def search_ranked(services: List[dict], query: str,
                  limit: int = 30) -> List[dict]:
    """بحث AND على كل التوكنات (الاسم/الفئة/المنصة) مع ترتيب بالنقاط:

    - توكن داخل الاسم: +10 · داخل الفئة: +6 · داخل المنصة: +4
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
        category = normalize_text(_service_field(svc, "category"))
        platform = normalize_text(derive_platform(svc))
        score = 0
        ok = True
        for token in tokens:
            in_name = token in name
            in_cat = token in category
            in_platform = token in platform
            if not (in_name or in_cat or in_platform):
                ok = False
                break
            score += (10 if in_name else 0) + (6 if in_cat else 0) \
                + (4 if in_platform else 0)
        if not ok:
            continue
        if name.startswith(tokens[0]):
            score += 8
        if name == " ".join(tokens):
            score += 15
        scored.append((score, svc))
    scored.sort(key=lambda pair: (
        -pair[0], natural_sort_key(str(_service_field(pair[1], "name") or ""))))
    return [svc for _, svc in scored[:max(1, limit)]]


# ── سعر البيع للعرض (لا يُعرض سعر المزوّد الخام للعميل أبداً) ───────────────

def compute_unit_sell_cents(rate, multiplier, fixed_fee_cents: int) -> int:
    """سعر البيع لكل 1000 وحدة بالسنتات — نفس معادلات smm_service
    الحرفية (compute_cost_cents + compute_price_cents بكمية 1000):
    ceil(rate × multiplier) + fixed_fee."""
    from modules.smm.services.smm_service import (
        compute_cost_cents, compute_price_cents,
    )
    cost = compute_cost_cents(Decimal(str(rate)), 1000)
    return compute_price_cents(cost, Decimal(str(multiplier)),
                               int(fixed_fee_cents or 0))


def format_cents(cents: int) -> str:
    """سنتات → نص دولار بق رقمين: 125 → '1.25'."""
    return f"{int(cents) / 100:.2f}"


def truncate(text: str, limit: int = 60) -> str:
    """قص نص لعرض زر (إضافة … عند القص) — بلا كسر HTML."""
    s = str(text or "").strip()
    return s if len(s) <= limit else s[: limit - 1].rstrip() + "…"


# ── زر الخدمة بالسعر (NAV-CAT v3.0 / المرحلة 1 — P-21/P-22) ───────────────────

#: بند 24–28 لسقف اسم الخدمة في زر الخدمة: 28 مع السعر القصير (≤ 8 محارف
#: مثل "1234.56") ويتراجع إلى 24 مع السعر الطويل — السعر يبقى ظاهراً دائماً.
SERVICE_LABEL_NAME_MAX = 28
SERVICE_LABEL_NAME_MIN = 24
#: صيغة لاحقة السعر في زر الخدمة — عبر i18n (مفتاح smm_service_btn_price)
#: عند المستدعين، وبقيمة نقية افتراضية هنا (دالة نقية بلا Telegram).
DEFAULT_PRICE_SUFFIX_TPL = "— {price}$/1k"


def service_button_label(svc: dict, multiplier, fixed_fee_cents: int,
                         price_tpl: str = DEFAULT_PRICE_SUFFIX_TPL) -> str:
    """نص زر خدمة يعرض السعر دائماً: «{أيقونة} {اسم مقصوص} — X.XX$/1k».

    - الاسم يُقص في بند 24–28 حرفاً (بما فيه … عند القص) بحيث يبقى السعر
      ظاهراً دائماً — القص الذكي ليس على حساب السعر أبداً (P-21/P-22).
    - السعر **سعر البيع** من compute_unit_sell_cents بالهامش الحالي —
      سعر المزوّد الخام لا يُعرض للعميل (نفس عقد البطاقة والوصف inline).
    - الأيقونة من derive_service_icon (النوع + شارة الجودة).
    - ``price_tpl``: قالب اللاحقة عبر i18n (يُمرَّر من المعالجات بمفتاح
      smm_service_btn_price بلغة المستخدم) — الافتراضي النقي للدالة فقط.
    - الطول الكلي مضمون ≤ 64 محرفاً (حد نص زر تيليجرام): ميزانية الاسم
      تتراجع تلقائياً مع اللاحقة الطويلة.
    """
    name = str(_service_field(svc, "name")
               or _service_field(svc, "service", "id") or "").strip()
    rate = _service_field(svc, "rate")
    try:
        price_txt = format_cents(
            compute_unit_sell_cents(rate if rate is not None else 0,
                                    multiplier, fixed_fee_cents))
    except (ArithmeticError, ValueError, TypeError):
        # فشل الحساب لا يكسر القائمة — يُعرض صفراً (البطاقة تفصّل الخطأ)
        price_txt = "0.00"
    icon = derive_service_icon(svc)
    try:
        suffix = str(price_tpl).format(price=price_txt)
    except (KeyError, IndexError, ValueError):
        suffix = DEFAULT_PRICE_SUFFIX_TPL.format(price=price_txt)
    # بند 24–28: 28 مع السعر القصير، 24 مع الطويل — ولا يتجاوز حد 64 محرفاً
    budget = SERVICE_LABEL_NAME_MAX if len(price_txt) <= 8 \
        else SERVICE_LABEL_NAME_MIN
    budget = min(budget, 64 - len(icon) - 2 - len(suffix))
    shown = truncate(name, max(8, budget))
    return f"{icon} {shown} {suffix}"


# ── فرز خدمات الفئة (NAV-CAT v3.0 / المرحلة 1 — P-23) ────────────────────────

#: قيم الفرز المسموحة لحقل SmmCatalogCallback.sort — n افتراضي / a أرخص / d أغلى
SORT_VALUES = ("n", "a", "d")


def normalize_sort(value) -> str:
    """تطبيع قيمة الفرز إلى n/a/d — أي قيمة أخرى (بما فيها None) → 'n'
    (توافق خلفي R13: الكولباكات القديمة بلا الحقل تُفك بالافتراضي)."""
    key = str(value or "n").strip().lower()[:1]
    return key if key in ("a", "d") else "n"


def sort_services(services: List[dict], sort, multiplier,
                  fixed_fee_cents: int) -> List[dict]:
    """فرز القائمة المجمّعة في الذاكرة لخدمات الفئة (لا نسخة المزوّد):

    - 'n' الافتراضي: الفرز الطبيعي القائم من build_catalog (لا إعادة فرز).
    - 'a' الأرخص / 'd' الأغلى: بسعر البيع لكل 1000 (compute_unit_sell_cents
      بالهامش الحالي — لا سعر المزوّد الخام)؛ التعادل يُحسم بالفرز الطبيعي
      القائم (sorted مستقر — ترتيب build_catalog محفوظ).

    دالة نقية: لا تعدّل القائمة المدخلة (تُعاد قائمة جديدة). الفشل في حساب
    سعر خدمة يضعها في أول الترتيب (0) — قائمة لا تنهار أبداً.
    """
    items = [s for s in (services or []) if isinstance(s, dict)]
    key = normalize_sort(sort)
    if key == "n":
        return items

    def _unit_sell(svc: dict) -> int:
        rate = _service_field(svc, "rate")
        try:
            return compute_unit_sell_cents(rate if rate is not None else 0,
                                           multiplier, fixed_fee_cents)
        except (ArithmeticError, ValueError, TypeError):
            return 0

    return sorted(items, key=_unit_sell, reverse=(key == "d"))


__all__ = [
    "normalize_text",
    "derive_platform",
    "derive_service_icon",
    "tokenize_query",
    "build_catalog",
    "find_category_services",
    "search_ranked",
    "compute_unit_sell_cents",
    "format_cents",
    "truncate",
    "service_button_label",
    "sort_services",
    "normalize_sort",
    "SORT_VALUES",
    "SERVICE_LABEL_NAME_MAX",
    "SERVICE_LABEL_NAME_MIN",
]
