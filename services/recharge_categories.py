"""services/recharge_categories.py — فئات الشحن: الكاش والهامش
[V18 / PHASE_6 / D-10 · D-22].

فُصلت من ``recharge_service.py`` احتراماً لحد الـ500 سطر (عرف «أي وظيفة
جديدة لا تدخل ميزانية ملف قائم → ملف جديد في موديولها») — وواجهة
``recharge_service`` تعيد تصدير كل الأسماء القائمة (نمط ADR-0003 — لا
يكسر مستورداً قائماً ولا اختباراً).

المنطق جاهز كاملاً **وخامد على TSA** (قدرة ``recharge_categories=False``
فلا نداء جلب يحدث ولا كاش يُكتب) ويُبرهن بالفيك المطابق للعقود §4.6
(حراس و-4/و-5 في ``tests/payments/test_recharge_categories.py``):

  * **الكاش:** KV ``recharge_categories_json`` +
    ``recharge_categories_fetched_at`` (TTL 24 ساعة).
  * **فشل الجلب مع كاش موجود** → استعمال الكاش القديم + إشعار أدمن.
  * **فشل الجلب ولا كاش** → (None, "unavailable") — لا بيع أعمى (و-5).
  * **هامش الربح:** KV ``recharge_margin_pct`` (افتراضي 25 = ×1.25) ·
    سعر البيع بالسنت = ceil(price_cents*(100+margin)/100) بـDecimal حصراً
    (عرف المشروع — لا float) · السعر المعروض للزبون سعر البيع النهائي
    حصراً، وcost_cents يخزَّن سعر المزوّد للتدقيق والربح.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_CEILING
from typing import Optional

from services.settings_service import settings_service

logger = logging.getLogger(__name__)

# كاش الفئات (PHASE_6-1): TTL 24 ساعة
CATEGORIES_TTL_HOURS = 24
KV_CATEGORIES_JSON = "recharge_categories_json"
KV_CATEGORIES_FETCHED_AT = "recharge_categories_fetched_at"
KV_MARGIN_PCT = "recharge_margin_pct"
DEFAULT_MARGIN_PCT = 25          # ×1.25 — نمط التسعير المتعارف


@dataclass
class CategoryView:
    """فئة معروضة للزبون: سعر البيع النهائي حصراً (هامش الربح مطبَّق)."""
    category: str
    cost_cents: int          # سعر المزوّد (تدقيق/ربح — لا يُعرض)
    sell_cents: int          # سعر البيع للزبون (المعروض حصراً)


def _apply_margin(price_cents: int, margin_pct: int) -> int:
    """سعر البيع = ceil(price_cents * (100+margin) / 100) — Decimal حصراً
    (عرف المشروع — لا float) · ceil كي لا يخسر التاجر كسور سنت."""
    base = Decimal(int(price_cents)) * (Decimal(100) + Decimal(int(margin_pct)))
    return int((base / Decimal(100)).quantize(Decimal("1"),
                                              rounding=ROUND_CEILING))


async def get_recharge_margin_pct() -> int:
    val = await settings_service.get_setting(
        KV_MARGIN_PCT, str(DEFAULT_MARGIN_PCT))
    try:
        return max(0, min(500, int(val)))
    except (ValueError, TypeError):
        return DEFAULT_MARGIN_PCT


def _parse_categories(raw: str) -> list[CategoryView]:
    """تحليل الكاش — [{"category","price_cents"}] جاهزة العرض (سعر البيع
    محسوب عند الجلب وخزنه — القراءة من الكاش بلا حساب)."""
    out: list[CategoryView] = []
    try:
        rows = json.loads(raw)
        if isinstance(rows, list):
            for row in rows:
                if (isinstance(row, dict) and row.get("category")
                        and row.get("sell_cents") is not None):
                    out.append(CategoryView(
                        category=str(row["category"]),
                        cost_cents=int(row.get("cost_cents") or 0),
                        sell_cents=int(row["sell_cents"])))
    except (ValueError, TypeError):
        return []
    return out


async def get_cached_categories() -> Optional[list[CategoryView]]:
    """الكاش إن صالح (TTL 24 ساعة) وإلا None — القراءة بلا نداء شبكة."""
    raw = await settings_service.get_setting(KV_CATEGORIES_JSON, "")
    fetched_at = await settings_service.get_setting(
        KV_CATEGORIES_FETCHED_AT, "")
    if not raw or not fetched_at:
        return None
    try:
        ts = datetime.fromtimestamp(float(fetched_at), tz=timezone.utc)
    except (ValueError, TypeError, OSError):
        return None
    if (datetime.now(timezone.utc) - ts) > timedelta(
            hours=CATEGORIES_TTL_HOURS):
        return None  # انتهت الصلاحية (و-5)
    cats = _parse_categories(str(raw))
    return cats or None


async def fetch_recharge_categories(provider=None) -> tuple[Optional[list[CategoryView]], Optional[str]]:
    """جلب الفئات من المزوّد وتحديث الكاش (PHASE_6-1).

    يعيد (الفئات, خطأ_أو_None):
      * فشل الجلب **والكاش موجود** → (الكاش القديم, None) + إشعار أدمن
        (استعمال الكاش القديم — الخطة حرفياً).
      * فشل الجلب **ولا كاش** → (None, "unavailable") → الزر يعرض «الفئات
        غير متاحة حالياً» (لا بيع أعمى).
      * النجاح → الكاش الجديد محدَّثاً (أسعار البيع محسوبة ومخزنة).
    على TSA القدرة False → (None, "capability_off") **بلا أي نداء أو كاش**
    (خامد — يُبرهن بالفيك).
    """
    if provider is None:
        from services.payments import get_payment_provider
        try:
            provider = await get_payment_provider()
        except (RuntimeError, ValueError) as exc:
            return None, f"provider_unavailable: {exc}"
    if not provider.capabilities.recharge_categories:
        return None, "capability_off"   # TSA — لا نداء ولا كاش أصلاً (D-10)

    try:
        rows = await provider.recharge_categories()
    except Exception as exc:
        # فشل الجلب — الكاش القديم أولاً (إن وجد)
        stale = await _stale_cache_any_age()
        if stale:
            await _notify_admin_stale_categories()
            return stale, None
        return None, f"unavailable: {exc}"[:200]

    if not rows:
        return None, "empty"

    margin = await get_recharge_margin_pct()
    views = []
    cache_rows = []
    for row in rows:
        cost_cents = int((row.price * Decimal("100")).quantize(Decimal("1")))
        sell_cents = _apply_margin(cost_cents, margin)
        views.append(CategoryView(category=row.category,
                                  cost_cents=cost_cents,
                                  sell_cents=sell_cents))
        cache_rows.append({"category": row.category,
                           "cost_cents": cost_cents,
                           "sell_cents": sell_cents})
    now = datetime.now(timezone.utc)
    await settings_service.set_setting(
        KV_CATEGORIES_JSON, json.dumps(cache_rows, ensure_ascii=False))
    await settings_service.set_setting(
        KV_CATEGORIES_FETCHED_AT, str(now.timestamp()))
    return views, None


async def _stale_cache_any_age() -> Optional[list[CategoryView]]:
    """الكاش مهما كان عمره (فشل الجلب مع كاش قديم → استعمال القديم)."""
    raw = await settings_service.get_setting(KV_CATEGORIES_JSON, "")
    if not raw:
        return None
    return _parse_categories(str(raw)) or None


async def _notify_admin_stale_categories() -> None:
    """إشعار أدمن: جلب الفئات فشل والكاش القديم مستعمل (أفضل جهد)."""
    logger.warning("RECHARGE: فشل جلب الفئات — استعمال الكاش القديم")
