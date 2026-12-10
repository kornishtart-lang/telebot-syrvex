"""
services/provider_catalog_service.py — مزامنة كتالوج المزود والتسعير الطبقي
[PHASE_9 / T9].

المسؤولية الكاملة لرحلة الكتالوج من المزود إلى المتجر:
  1) القائمة المسموحة/المحجوبة — [PHASE_11/MP2 — ADR-0022] إعداد لكل
     مزود (KV ‏``{pid}_allowed_codes`` …): ثوابت ALU القائمة بقيت قيم
     افتراضية لمزود aluu حصراً ولا تحكم غيره (يغلق N7)؛ المزود الجديد
     يبدأ فارغاً (فشل مغلق — لا مزامنة قبل ضبط قوائمه من اللوحة MP5).
  2) ضمان القسمين الأبوين «شحن الألعاب» و«تطبيقات الدردشة»
     (is_provider_managed=TRUE) وقسم فرعي لكل لعبة مسموحة.
  3) upsert منتج لكل باقة (بلا حذف أبداً — الاختفاء إخفاء is_active=FALSE
     فقط حماية للطلبات والسجل التاريخي).
  4) صيغة الهامش الطبقي (قسم اللعبة ← أول أب له هامش ← العام من الإعدادات)
     بـ Decimal حصراً وROUND_HALF_UP (الخط الأحمر 8).

حوكمة CORE-020 (لا نداء HTTP داخل معاملة مفتوحة): المزامنة تعمل بمرحلتين —
جمع كل بيانات ALU أولاً (get_games ثم get_products لكل لعبة) خارج أي جلسة
DB، ثم جلسة كتابة واحدة للمزامنة المحلية بلا أي نداء شبكة داخلها.

عقد الواجهة (مجمّد للجزء 3 — STATE.md §4): ``sync_provider_catalog(provider=None)``
يعيد dict ملخص؛ زر «زامن الآن» في لوحة الأدمن يستدعيها كما هي.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import select

from database.manager import db_manager
from database.models import Category, Product
from services.providers import (
    BaseProvider,
    get_default_provider,
)

logger = logging.getLogger(__name__)

# ── 1) القائمة المسموحة / المحجوبة (صلبة في الكود — شاشة الجزء 3 تعرضها) ────

#: ألعاب قسم «شحن الألعاب» — متوافقة مع حسابات سوريا/الشرق الأوسط (المواصفة §7).
#: [PHASE_10 / 1-4 — E-04] تصحيح كود روبلوكس: المواصفة الأصلية أوردت
#: ``roblox`` بينما الكود الفعلي لدى المزود في رد /games هو ``rubolx``
#: (خطأ إملائي ثابت عند المزود) — سطر واحد يعيد 17 باقة إلى المتجر.
ALLOWED_GAME_CODES_GAMES: frozenset[str] = frozenset({
    "pubgm", "freefire_me", "freefire_global", "bloodstrikeme", "yalla_ludo",
    "mlbb", "8_ball_pool", "rubolx", "genshin_un",
})

#: خدمات قسم «تطبيقات الدردشة».
ALLOWED_GAME_CODES_APPS: frozenset[str] = frozenset({
    "telegram", "bigo", "likee", "popolive", "imo",
})

#: كل ما يسمح بمزامنته (قسما الألعاب والتطبيقات معاً).
ALLOWED_GAME_CODES: frozenset[str] = ALLOWED_GAME_CODES_GAMES | ALLOWED_GAME_CODES_APPS

#: محجوبة دائماً — بادئات (تُرفض ولو وُجدت في رد ALU أو طُلبت يدوياً):
#: إصدارات إقليمية غير متوافقة مع حسابات المنطقة (المواصفة §7).
BLOCKED_GAME_PREFIXES: tuple[str, ...] = (
    "bgmi_instant",            # نسخة PUBG الهندية فقط
    "codm_sgmy",               # CODM سنغافورة/ماليزيا فقط
    "valorant_",               # مناطق SEA فقط
    "wild_rift_",              # مناطق SEA فقط
    "league_of_legends_",      # مناطق SEA فقط
    "eafcmobile_",             # مناطق SEA فقط
)


def is_game_blocked(game_code: str) -> bool:
    """هل اللعبة محجوبة؟ (قائمة بادئات — الحجب يسبق الترخيص دائماً)."""
    code = (game_code or "").strip().lower()
    return any(code.startswith(prefix) for prefix in BLOCKED_GAME_PREFIXES)


def is_game_allowed(game_code: str) -> bool:
    """هل اللعبة مسموح مزامنتها؟ المحجوب مرفوض دائماً حتى لو وُجد في المسموح."""
    code = (game_code or "").strip().lower()
    if is_game_blocked(code):
        return False
    return code in ALLOWED_GAME_CODES


# ── 2) أسماء العرض العربية للألعاب المسموحة (الباقي بالإنجليزية من ALU) ─────

GAME_NAMES_AR: dict[str, str] = {
    "pubgm": "شحن ببجي موبايل",
    "freefire_me": "شحن فري فاير الشرق الأوسط",
    "freefire_global": "شحن فري فاير عالمي",
    "bloodstrikeme": "شحن بلود سترايك",
    "yalla_ludo": "شحن يلا لودو",
    "mlbb": "شحن موبايل ليجندز",
    "8_ball_pool": "شحن 8 بول بول",
    "rubolx": "شحن روبلوكس",
    "genshin_un": "شحن جينشن إمباكت",
    "telegram": "شحن تيليجرام بريميوم",
    "bigo": "شحن بيغو لايف",
    "likee": "شحن لايكي",
    "popolive": "شحن بوبو لايف",
    "imo": "شحن ايمو",
}

# ── 2.5) [PHASE_11/MP2 — ADR-0022] إعدادات النطاق لكل مزود ────────────────

#: المزود الافتراضي للسلوك القائم (كل الثوابت أعلاه قيمه الافتراضية).
DEFAULT_PROVIDER_ID = "aluu"


def settings_key_allowed_codes(provider_id: str) -> str:
    """مفتاح KV للقائمة المسموحة — JSON ``{"games": [...], "apps": [...]}``."""
    return f"{provider_id}_allowed_codes"


def settings_key_blocked_prefixes(provider_id: str) -> str:
    """مفتاح KV لبادئات الحجب — JSON قائمة نصوص."""
    return f"{provider_id}_blocked_prefixes"


def settings_key_game_names_ar(provider_id: str) -> str:
    """مفتاح KV لأسماء العرض العربية — JSON قاموس كود←اسم."""
    return f"{provider_id}_game_names_ar"


def default_margin_settings_key(provider_id: str) -> str:
    """مفتاح KV للهامش العام — ``{pid}_default_margin_percent`` (قالب ADR-0022
    — قيمة aluu مطابقة للثابت القائم حرفياً فلا هجرة)."""
    return f"{provider_id}_default_margin_percent"


@dataclass(frozen=True)
class ProviderScoping:
    """نطاق مزود واحد: قوائمه وأسماؤه — كل حكم المزامنة يمر من هنا.

    الثوابت القائمة (ALLOWED_GAME_CODES … GAME_NAMES_AR) بقيت **قيم
    افتراضية لمزود aluu حصراً** ولا تحكم غيره (يغلق N7).
    """

    provider_id: str
    allowed_games: frozenset = frozenset()
    allowed_apps: frozenset = frozenset()
    blocked_prefixes: tuple = ()
    names_ar: dict = field(default_factory=dict)

    def is_blocked(self, game_code: str) -> bool:
        code = (game_code or "").strip().lower()
        return any(code.startswith(p) for p in self.blocked_prefixes)

    def is_allowed(self, game_code: str) -> bool:
        code = (game_code or "").strip().lower()
        if self.is_blocked(code):
            return False
        return code in self.allowed_games or code in self.allowed_apps

    def display_name(self, game_code: str, provider_name: str | None) -> str:
        """اسم عرض اللعبة: الترجمة العربية لهذا المزود ثم اسم المزود الحرفي."""
        return self.names_ar.get(game_code) or (provider_name or game_code)

    def is_games_section(self, game_code: str) -> bool:
        return (game_code or "").strip().lower() in self.allowed_games


def _aluu_default_scoping() -> ProviderScoping:
    """قيم aluu الافتراضية من الثوابت القائمة (توافق خلفي حرفي)."""
    return ProviderScoping(
        provider_id=DEFAULT_PROVIDER_ID,
        allowed_games=frozenset(ALLOWED_GAME_CODES_GAMES),
        allowed_apps=frozenset(ALLOWED_GAME_CODES_APPS),
        blocked_prefixes=tuple(BLOCKED_GAME_PREFIXES),
        names_ar=dict(GAME_NAMES_AR),
    )


def _parse_json_mapping(raw: str | None) -> dict | list | None:
    if raw is None or not str(raw).strip():
        return None
    try:
        parsed = json.loads(str(raw))
        return parsed if isinstance(parsed, (dict, list)) else None
    except Exception:
        return None


async def load_provider_scoping(provider_id: str) -> ProviderScoping:
    """قراءة نطاق المزود من إعدادات KV — الافتراضي: ثوابت aluu لمزود aluu،
    وفارغ لكل مزود آخر (فشل مغلق: لا مزامنة قبل ضبط قوائمه — تحرير اللوحة
    في MP5). القيمة المعطوبة تسقط إلى الافتراض بتحذير (لا تكسر الدورة).
    """
    from services.settings_service import settings_service

    if provider_id == DEFAULT_PROVIDER_ID:
        scoping = _aluu_default_scoping()
    else:
        scoping = ProviderScoping(provider_id=provider_id)

    raw_allowed = await settings_service.get_setting(
        settings_key_allowed_codes(provider_id))
    parsed = _parse_json_mapping(raw_allowed)
    if isinstance(parsed, dict):
        games = {str(c).strip().lower()
                 for c in (parsed.get("games") or []) if str(c).strip()}
        apps = {str(c).strip().lower()
                for c in (parsed.get("apps") or []) if str(c).strip()}
        scoping = ProviderScoping(
            provider_id=provider_id,
            allowed_games=frozenset(games),
            allowed_apps=frozenset(apps),
            blocked_prefixes=scoping.blocked_prefixes,
            names_ar=scoping.names_ar,
        )
    elif parsed is not None:
        logger.warning("[CATALOG] قيمة %s غير قابلة للتحليل — الافتراض",
                       settings_key_allowed_codes(provider_id))

    raw_blocked = await settings_service.get_setting(
        settings_key_blocked_prefixes(provider_id))
    parsed = _parse_json_mapping(raw_blocked)
    if isinstance(parsed, list):
        prefixes = tuple(str(p).strip().lower() for p in parsed if str(p).strip())
        scoping = ProviderScoping(
            provider_id=provider_id,
            allowed_games=scoping.allowed_games,
            allowed_apps=scoping.allowed_apps,
            blocked_prefixes=prefixes,
            names_ar=scoping.names_ar,
        )

    raw_names = await settings_service.get_setting(
        settings_key_game_names_ar(provider_id))
    parsed = _parse_json_mapping(raw_names)
    if isinstance(parsed, dict):
        names = {str(k).strip().lower(): str(v)
                 for k, v in parsed.items() if str(k).strip() and str(v).strip()}
        scoping = ProviderScoping(
            provider_id=provider_id,
            allowed_games=scoping.allowed_games,
            allowed_apps=scoping.allowed_apps,
            blocked_prefixes=scoping.blocked_prefixes,
            names_ar=names,
        )
    return scoping


# ── 3) القسمان الأبوان المُداران بالمزود (مطابقة بالنطاق — MP2) ────────────

PROVIDER_GAMES_SECTION_NAME = "شحن الألعاب"
PROVIDER_APPS_SECTION_NAME = "تطبيقات الدردشة"

#: قيم stockStatus التي تعني النفاد (إخفاء لا حذف). أي قيمة أخرى = متوفر.
_OUT_OF_STOCK_VALUES = frozenset({
    "out_of_stock", "outofstock", "out of stock", "sold_out", "soldout",
})

_CENTS = Decimal("100")
_ONE = Decimal("1")


def _to_cents(value) -> int:
    """دولار (من JSON) ← سنتات int بـ ROUND_HALF_UP — Decimal حصراً."""
    return int((Decimal(str(value)) * _CENTS).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def price_with_margin(provider_cost_cents: int, margin_percent: Decimal) -> int:
    """صيغة الهامش الطبقي الحرفية من الخطة (T9.3):

    price_cents = (provider_cost_cents * (1 + margin/100))
                  .quantize(Decimal("1"), ROUND_HALF_UP)
    """
    cost = Decimal(int(provider_cost_cents))
    factor = _ONE + (margin_percent / _CENTS)
    return int((cost * factor).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


async def resolve_margin_percent(
    category: Category, session=None
) -> Decimal:
    """سلسلة الهامش الطبقي: قسم اللعبة ← أول أب له margin_percent ← العام.

    القسم الأب هنا كل سلسلة الأسلاف (الألعاب/التطبيقات ثم أي جد أعلى) —
    أول ancestor يحمل margin_percent غير NULL يفوز؛ وإلا الإعداد العام
    ``aluu_default_margin_percent`` (افتراضي "10").
    """
    # سلسلة الأسلاف: نمشي بالـ parent داخل نفس الجلسة — مع التقاط مزود
    # الجذر ([PHASE_11/MP2 — ADR-0022]: الهامش العام يقرأ من إعداد مزود
    # جذر السلسلة ``{pid}_default_margin_percent``؛ لقيم aluu المطابقة
    # حرفياً للثابت القائم — لا تغيير سلوك إطلاقاً).
    current = category
    root_provider_code = None
    depth = 0
    while current is not None and depth < 10:  # حرس عمق ضد دورات نظرية
        margin = getattr(current, "margin_percent", None)
        if margin is not None:
            try:
                return Decimal(str(margin))
            except Exception:  # pragma: no cover — قيمة Numeric سليمة دائماً
                pass
        if current.parent_id is None:
            root_provider_code = getattr(current, "provider_code", None)
            break
        if session is not None:
            current = (await session.execute(
                select(Category).where(Category.id == current.parent_id)
            )).scalar_one_or_none()
        else:  # pragma: no cover — الاستدعاء الحقيقي دائماً بجلسة
            break
        depth += 1
    # العام من إعدادات مزود الجذر؛ بلا جذر مُدار (قسم يدوي) يقرأ إعداد
    # المزود الافتراضي — السلوك القائم محفوظ حرفياً.
    from services.settings_service import settings_service
    from services.providers import get_default_provider
    pid = root_provider_code
    if not pid:
        default_provider = get_default_provider()
        pid = (default_provider.provider_id if default_provider is not None
               else DEFAULT_PROVIDER_ID)
    raw = await settings_service.get_setting(
        default_margin_settings_key(pid), "10")
    try:
        return Decimal(str(raw))
    except Exception:
        return Decimal("10")


def _game_display_name(game_code: str, provider_name: str | None) -> str:
    """اسم عرض اللعبة: الترجمة العربية إن وجدت وإلا اسم ALU الحرفي."""
    return GAME_NAMES_AR.get(game_code) or (provider_name or game_code)


def _is_out_of_stock(stock_status) -> bool:
    if stock_status is None:
        return False
    normalized = str(stock_status).strip().lower().replace("-", "_").replace(" ", "_")
    return normalized in _OUT_OF_STOCK_VALUES


async def _gather_provider_catalog(
    provider: BaseProvider, scoping: ProviderScoping,
) -> tuple[list[dict], dict[str, list[dict]], list[str]]:
    """مرحلة الجمع (CORE-020): كل نداءات ALU هنا — قبل فتح أي جلسة DB.

    تعيد (ألعاب مسموحة، باقات لكل لعبة، أخطاء). لعبة تفشل باقاتها تُسجَّل
    بالأخطاء وتُتجاهل في هذه الدورة (لا تُخفي منتجاتها — الإخفاء قرار مزامنة
    موجبة، لا غياب رد).
    """
    games_raw = await provider.get_games()
    allowed_games: list[dict] = []
    for g in games_raw:
        code = str(g.get("gamecode") or g.get("gameCode") or "").strip()
        if not code:
            continue
        if scoping.is_blocked(code):
            logger.info("[CATALOG] لعبة محجوبة تُتجاهل من المزامنة: %s", code)
            continue
        if not scoping.is_allowed(code):
            continue
        allowed_games.append({"gamecode": code, "name": g.get("Name") or code})

    products_by_game: dict[str, list[dict]] = {}
    errors: list[str] = []
    for game in allowed_games:
        code = game["gamecode"]
        try:
            products_by_game[code] = await provider.get_products(code)
        except Exception as exc:
            errors.append(f"products:{code}:{exc}")
            logger.error("[ALU-CATALOG] فشل جلب باقات %s: %s", code, exc)
    return allowed_games, products_by_game, errors


async def _get_or_create_provider_root(session, name: str,
                                        provider_id: str) -> Category:
    """ضمان وجود القسم الأب المُدار **لمزوده** — مطابقة بالنطاق [MP2].

    [P3-V2 / AD-2] المزامنة لا تفعّل قسماً عطّله الأدمن إدارياً
    (‎`admin_disabled`) — إعادة التفعيل مقصورة على الأقسام غير المعطلة
    إدارياً (قرار الأدمن يبقى فوق المزامنة حرفية أمر AD-2).

    [PHASE_11/MP2 — ADR-0022] المطابقة بـ (الاسم + جذر + مُدار +
    provider_code). القسم القائم من قبل الترقية (provider_code NULL —
    كل الإنتاج القائم) يُتبنّى برحلة مفتاح واحدة: يوسم بمزوده ولا
    يُستنسخ (سلوك الإنتاج بعد الترقية مطابق بالبايت). مزود ثانٍ ينشئ
    جذوره الخاصة — لا يشارك جذور aluu.
    """
    existing = (await session.execute(
        select(Category).where(
            Category.name == name,
            Category.parent_id.is_(None),
            Category.is_provider_managed.is_(True),
            Category.provider_code == provider_id,
        )
    )).scalar_one_or_none()
    if existing is None:
        # [MP2] تبنّي القديم العام (قبل 0009) — لا استنساخ مزدوج.
        legacy = (await session.execute(
            select(Category).where(
                Category.name == name,
                Category.parent_id.is_(None),
                Category.is_provider_managed.is_(True),
                Category.provider_code.is_(None),
            )
        )).scalar_one_or_none()
        if legacy is not None:
            legacy.provider_code = provider_id
            logger.info("[CATALOG] تُبُنّي القسم الأب القائم لمزوده %s: %s",
                        provider_id, name)
            existing = legacy
    if existing is not None:
        if not existing.admin_disabled and not existing.is_active:
            existing.is_active = True
        return existing
    root = Category(
        name=name,
        is_active=True,
        parent_id=None,
        is_provider_managed=True,
        provider_code=provider_id,
        description_ar=f"قسم مُدار بمزامنة المزود — {name}",
        description_en=f"Provider-managed section — {name}",
    )
    session.add(root)
    await session.flush()
    logger.info("[CATALOG] أُنشئ القسم الأب المُدار لمزود %s: %s (id=%s)",
                provider_id, name, root.id)
    return root


async def _get_or_create_game_category(
    session, parent: Category, game_code: str, display: str,
    provider_id: str,
) -> Category:
    """ضمان وجود قسم اللعبة لمزوده — مطابقة بـ (الأب + المزود + كود اللعبة)
    [PHASE_11/MP2 — يغلق MP-04/N9].

    المطابقة بالاسم القديمة كانت تتصادم: لعبة واحدة من مزودين تلتقي على
    نفس القسم (إخفاء متبادل — K5)، وتحرير الاسم العربي يكسر الـupsert
    (قسم مستنسخ). الآن: كود اللعبة لدى المزود (external_code) هو الهوية
    تحت جذر المزود، والاسم عرضٌ حرّ يُحدَّث دون كسر المزامنة. القسم القائم
    من قبل الترقية (external_code NULL) يُتبنّى بالمطابقة بالاسم القديمة
    رحلة مفتاح واحدة (يوسم بالمزود والكود ولا يُستنسخ).
    """
    existing = (await session.execute(
        select(Category).where(
            Category.parent_id == parent.id,
            Category.is_provider_managed.is_(True),
            Category.provider_code == provider_id,
            Category.external_code == game_code,
        )
    )).scalar_one_or_none()
    if existing is None:
        # [MP2] تبنّي القديم (قبل 0009 — بلا external_code): مطابقة الاسم
        # القديمة داخل الأب المُدار ثم الوسم بالمزود والكود.
        legacy = (await session.execute(
            select(Category).where(
                Category.name == display,
                Category.parent_id == parent.id,
                Category.is_provider_managed.is_(True),
                Category.external_code.is_(None),
            )
        )).scalar_one_or_none()
        if legacy is not None:
            legacy.provider_code = provider_id
            legacy.external_code = game_code
            logger.info(
                "[CATALOG] تُبُنّي قسم اللعبة القائم لمزود %s: %s (code=%s)",
                provider_id, display, game_code)
            existing = legacy
    if existing is not None:
        # [P3-V2 / AD-2] لا تفعيل لقسم عطّله الأدمن إدارياً (admin_disabled)
        # — إعادة التفعيل للمعطّل بالحجب العابر فقط (كان مخفياً لايتم قرار إداري).
        if not existing.admin_disabled and not existing.is_active:
            existing.is_active = True
        return existing
    game_cat = Category(
        name=display,
        is_active=True,
        parent_id=parent.id,
        is_provider_managed=True,
        provider_code=provider_id,
        external_code=game_code,
        description_ar=f"شحن فوري وآمن لـ {display}",
        description_en=f"Instant top-up for {game_code}",
    )
    session.add(game_cat)
    await session.flush()
    logger.info("[CATALOG] أُنشئ قسم اللعبة لمزود %s: %s (code=%s, id=%s)",
                provider_id, display, game_code, game_cat.id)
    return game_cat


async def sync_provider_catalog(provider: BaseProvider | None = None) -> dict:
    """مزامنة كتالوج المزود كاملة (القسمان الأبوان ← أقسام الألعاب ← المنتجات).

    العقد (مجمّد للجزء 3): ``sync_provider_catalog(provider=None) -> dict``
    يعيد ملخص الدورة::

        {
            "ok": bool,                 # False فقط لو فشل فادح (لا مزود/لا ألعاب)
            "games_synced": int,        # ألعاب مُزامنة فعلياً
            "products_upserted": int,   # منتجات أُنشئت أو حُدِّثت
            "products_hidden": int,     # باقات اختفت/نفدت ← is_active=False
            "games_hidden": int,        # ألعاب مُدارة اختفت من رد المزود ← إخفاء
            "errors": list[str],        # أخطاء مرحلة الجمع (لعبة فشلت باقاتها)
        }

    Idempotent بحكم التصميم: تشغيلها مرتين متتاليتين يترك نفس الحالة النهائية
    (upsert بالمفتاح: القسم + external_game_code + external_denom).

    [PHASE_11/MP2 — ADR-0022] كل الدورة بنطاق مزودها: القوائم من
    ``load_provider_scoping`` والجذور وأقسام الألعاب تخص مزودها
    (provider_code/external_code — ترحيل 0009) والإخفاء لا يعبر المزود.
    """
    summary = {
        "ok": False, "games_synced": 0, "products_upserted": 0,
        "products_hidden": 0, "games_hidden": 0, "errors": [],
    }
    if provider is None:
        provider = get_default_provider()
    if provider is None:
        summary["errors"] = ["no_provider: لا مزود مسجل في السجل"]
        logger.error("[ALU-CATALOG] لا مزود مسجل — تعذّرت المزامنة")
        return summary

    # ── المرحلة 1: جمع بيانات ALU كاملة (CORE-020 — بلا أي جلسة DB هنا) ──
    try:
        scoping = await load_provider_scoping(provider.provider_id)
        allowed_games, products_by_game, errors = await \
            _gather_provider_catalog(provider, scoping)
    except Exception as exc:
        summary["errors"] = [f"get_games:{exc}"]
        logger.error("[ALU-CATALOG] فشل جلب قائمة الألعاب: %s", exc)
        return summary
    summary["errors"] = list(errors)
    if not allowed_games:
        # لا نلمس قاعدة البيانات إطلاقاً إذا لم يصل أي شيء مسموح — حماية من
        # إخفاء الكتالوج كله بسبب رد مزود فارغ/معطل.
        summary["errors"].append("no_allowed_games: رد المزود خالٍ من الألعاب المسموحة")
        logger.error("[ALU-CATALOG] لا ألعاب مسموحة في رد المزود — تُركت البيانات كما هي")
        return summary

    # ── المرحلة 2: كتابة محلية ذرية (جلسة واحدة، صفر نداءات شبكة) ──────────
    async with db_manager.get_session() as session:
        pid = provider.provider_id
        games_root = await _get_or_create_provider_root(
            session, PROVIDER_GAMES_SECTION_NAME, pid)
        apps_root = await _get_or_create_provider_root(
            session, PROVIDER_APPS_SECTION_NAME, pid)

        seen_game_category_ids: list[int] = []
        for game in allowed_games:
            code = game["gamecode"]
            # لعبة فشل جلب باقاتها (مرحلة الجمع) ← تُتخطى كلياً هذه الدورة:
            # الإخفاء قرار مزامنة موجبة، لا غياب رد (منتجاتها تبقى كما هي).
            if code not in products_by_game:
                continue
            parent = (games_root if scoping.is_games_section(code)
                      else apps_root)
            game_cat = await _get_or_create_game_category(
                session, parent, code,
                scoping.display_name(code, game.get("name")), pid)
            seen_game_category_ids.append(game_cat.id)

            packs = products_by_game.get(code) or []
            margin = await resolve_margin_percent(game_cat, session=session)

            seen_product_ids: list[int] = []
            for pack in packs:
                denom = pack.get("Pack")
                if denom is None or str(denom).strip() == "":
                    continue  # باقة بلا Pack لا يمكن طلبها عند create — تجاهل
                denom = str(denom)
                pack_name = str(pack.get("name") or f"{game['name']} {denom}")
                cost_cents = _to_cents(pack.get("price", 0))
                price_cents = price_with_margin(cost_cents, margin)
                out_of_stock = _is_out_of_stock(pack.get("stockStatus"))

                product = (await session.execute(
                    select(Product).where(
                        Product.category_id == game_cat.id,
                        Product.provider_code == provider.provider_id,
                        Product.external_game_code == code,
                        Product.external_denom == denom,
                    )
                )).scalar_one_or_none()
                if product is None:
                    product = Product(
                        category_id=game_cat.id,
                        provider_code=provider.provider_id,
                        external_game_code=code,
                        external_denom=denom,
                        stock_quantity=-1,
                    )
                    session.add(product)
                summary["products_upserted"] += 1

                # [P3-V2 / AD-2] الاسم/الوصف: مقارنة قبل الكتابة — لا كتابة
                # عمياء كل دورة (قيمة واردة ≠ مخزنة ← اكتب؛ وإلا اترك التحرير
                # اليدوي والتغييرات الطارئة كما هي حرفية الأمر).
                if product.name != pack_name:
                    product.name = pack_name
                _desc_ar = f"{pack_name} — {game_cat.name}"
                if product.description_ar != _desc_ar:
                    product.description_ar = _desc_ar
                _desc_en = f"{pack_name} — {game.get('name') or code}"
                if product.description_en != _desc_en:
                    product.description_en = _desc_en
                # [P3-V2 / AD-2] سعر يدوي محفوظ (price_override_cents) ←
                # المزامنة لا تلغيه (يغلق بند STATE §7.4)؛ بلا override تُحدَّث
                # من سلسلة الهوامش كالعادة.
                if product.price_override_cents is None:
                    product.price_usd = price_cents
                product.provider_cost_cents = cost_cents
                product.requires_player_id = bool(pack.get("requiresUserId", False))
                product.requires_server_id = bool(pack.get("requiresServerId", False))
                product.requires_charname = bool(pack.get("requiresCharName", False))
                product.has_auto_inventory = False
                product.is_inventory_managed = False
                product.stock_quantity = -1  # غير محدود دائماً لمنتجات المزود
                # [P3-V2 / AD-2] صيغة الحسم: قرار الأدمن فوق المزامنة —
                # is_active = (لا نفاد عند المزود) AND (لا تعطيل إداري).
                # النفاد يظل يحجب، وتعطيل الأدمن يبقى فوق كل دورة.
                product.is_active = (not out_of_stock) and (not product.admin_disabled)
                # flush لكل باقة: يعبّئ product.id للمنتجات الجديدة قبل فحص
                # الإخفاء أدناه (بلا flush يبقى id=None فيُخفى الخطأُ منتجاً جديداً).
                await session.flush()
                seen_product_ids.append(product.id)

            # باقات اختفت من رد هذه اللعبة ← إخفاء (لا حذف أبداً).
            hide_stmt = select(Product).where(
                Product.category_id == game_cat.id,
                Product.provider_code == provider.provider_id,
                Product.is_active.is_(True),
            )
            for existing_prod in (await session.execute(
                    hide_stmt)).scalars().all():
                if existing_prod.id not in seen_product_ids:
                    existing_prod.is_active = False
                    summary["products_hidden"] += 1
            summary["games_synced"] += 1

        # ألعاب مُدارة اختفت من رد المزود (كانت مُزامنة سابقاً) ← إخفاء القسم.
        # [PHASE_11/MP2 — يغلق K5/MP-04] استعلام الإخفاء مقيّد بمزود
        # المزامنة حصراً: اختفاء لعبة من رد مزود لا يلمس أقسام غيره —
        # جذور هذا المزود نفسه مقيّدة إضافية (عمق دفاعي).
        managed_game_cats = (await session.execute(
            select(Category).where(
                Category.is_provider_managed.is_(True),
                Category.parent_id.in_([games_root.id, apps_root.id]),
                Category.provider_code == pid,
            )
        )).scalars().all()
        for cat in managed_game_cats:
            if cat.id not in seen_game_category_ids and cat.is_active:
                cat.is_active = False
                summary["games_hidden"] += 1
                logger.warning(
                    "[ALU-CATALOG] لعبة مُدارة اختفت من المزود — أُخفي القسم: %s",
                    cat.name)

        await session.commit()

    summary["ok"] = True
    logger.info(
        "[ALU-CATALOG] اكتملت المزامنة: games=%s products=%s hidden=%s/%s",
        summary["games_synced"], summary["products_upserted"],
        summary["products_hidden"], summary["games_hidden"],
    )
    return summary


__all__ = [
    "DEFAULT_PROVIDER_ID",
    "ProviderScoping",
    "load_provider_scoping",
    "settings_key_allowed_codes",
    "settings_key_blocked_prefixes",
    "settings_key_game_names_ar",
    "default_margin_settings_key",
    "ALLOWED_GAME_CODES",
    "ALLOWED_GAME_CODES_APPS",
    "ALLOWED_GAME_CODES_GAMES",
    "BLOCKED_GAME_PREFIXES",
    "GAME_NAMES_AR",
    "PROVIDER_APPS_SECTION_NAME",
    "PROVIDER_GAMES_SECTION_NAME",
    "is_game_allowed",
    "is_game_blocked",
    "price_with_margin",
    "resolve_margin_percent",
    "sync_provider_catalog",
]
