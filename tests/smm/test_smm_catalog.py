"""tests/smm/test_smm_catalog.py — [HOTFIX-3] اختبارات محرك الكتالوج المنظَّم.

يغطي جذرَي عيوب الإطلاق الكارثيين:
  1. «البحث المبعثر»: الكتالوج منظَّم (منصات → فئات → خدمات) بفرز طبيعي
     وبحث مرتَّب متعدد الكلمات مع مرادفات عربية (tokenize_query +
     search_ranked + build_catalog).
  2. «نسبة الأرباح لا تُطبَّق»: كل أسعار العرض أسعار بيع محسوبة بالهامش
     (compute_unit_sell_cents) — سعر المزوّد الخام لا يظهر للعميل.
"""
from __future__ import annotations

from decimal import Decimal


# ── عينة خدمات مزوّد خام (بترتيب مبعثر عمداً) ──────────────────────────────

SERVICES = [
    {"service": "11", "name": "Instagram Likes [Fast]", "category": "Instagram Likes",
     "rate": "0.20", "min": "50", "max": "50000", "refill": False, "cancel": True},
    {"service": "10", "name": "Instagram Followers [Real]", "category": "Instagram Followers",
     "rate": "1.25", "min": "100", "max": "100000", "refill": True, "cancel": False},
    {"service": "30", "name": "TikTok Views Instant", "category": "TikTok Views",
     "rate": "0.05", "min": "100", "max": "10000000", "refill": False, "cancel": False},
    {"service": "25", "name": "TikTok Followers HQ", "category": "TikTok Followers",
     "rate": "1.10", "min": "50", "max": "20000", "refill": True, "cancel": False},
    {"service": "42", "name": "YouTube Views HQ", "category": "YouTube Views",
     "rate": "0.80", "min": "500", "max": "500000", "refill": False, "cancel": False},
    {"service": "77", "name": "عضوات قناة تليجرام [عرب]", "category": "Telegram Members",
     "rate": "1.50", "min": "100", "max": "50000", "refill": False, "cancel": False},
]


# ══════════════════════════════════════════════════════════════════════════════
# 1 — استنتاج المنصة
# ══════════════════════════════════════════════════════════════════════════════

class TestDerivePlatform:

    def test_known_platform_from_category(self):
        from modules.smm.services.catalog import derive_platform
        assert derive_platform({"category": "Instagram Followers"}) == "Instagram"
        assert derive_platform({"category": "TikTok Views"}) == "TikTok"
        assert derive_platform({"category": "youtube subscribers"}) == "YouTube"

    def test_unknown_platform_falls_back_to_first_word(self):
        from modules.smm.services.catalog import derive_platform
        assert derive_platform({"category": "Zora Channel Members"}) == "Zora"

    def test_missing_category_uses_name(self):
        from modules.smm.services.catalog import derive_platform
        assert derive_platform({"name": "Spotify Plays"}) == "Spotify"

    def test_empty_service_is_safe(self):
        from modules.smm.services.catalog import derive_platform
        assert derive_platform({}) == "Other"


# ══════════════════════════════════════════════════════════════════════════════
# 2 — الفهرس المنظَّم (منصات → فئات → خدمات)
# ══════════════════════════════════════════════════════════════════════════════

class TestBuildCatalog:

    def test_platforms_sorted_alphabetically(self):
        from modules.smm.services.catalog import build_catalog
        catalog = build_catalog(SERVICES)
        platforms = [node["platform"] for node in catalog]
        assert platforms == sorted(platforms, key=str.lower), \
            f"platforms must be alphabetized, got {platforms}"

    def test_categories_within_platform_sorted(self):
        from modules.smm.services.catalog import build_catalog
        catalog = build_catalog(SERVICES)
        for node in catalog:
            cats = [c["name"] for c in node["categories"]]
            assert cats == sorted(cats, key=str.lower), \
                f"categories under {node['platform']} must be sorted: {cats}"

    def test_all_services_present_exactly_once(self):
        from modules.smm.services.catalog import build_catalog
        catalog = build_catalog(SERVICES)
        flat = [svc for node in catalog for cat in node["categories"]
                for svc in cat["services"]]
        assert len(flat) == len(SERVICES), "no service lost or duplicated"
        assert {s["service"] for s in flat} == {s["service"] for s in SERVICES}

    def test_platform_groups_categories(self):
        from modules.smm.services.catalog import build_catalog
        catalog = build_catalog(SERVICES)
        by_platform = {node["platform"]: node for node in catalog}
        ig = by_platform["Instagram"]
        assert {c["name"] for c in ig["categories"]} == {
            "Instagram Likes", "Instagram Followers"}
        tt = by_platform["TikTok"]
        assert {c["name"] for c in tt["categories"]} == {
            "TikTok Views", "TikTok Followers"}

    def test_find_category_services_index_lookup(self):
        from modules.smm.services.catalog import build_catalog, find_category_services
        catalog = build_catalog(SERVICES)
        # أول منصة أبجدياً: Instagram — أول فئة: Followers
        node = find_category_services(catalog, 0, 0)
        assert node is not None and node["platform"] == "Instagram"
        assert len(node["services"]) == 1
        assert node["services"][0]["name"] == "Instagram Followers [Real]"

    def test_out_of_range_indexes_return_none(self):
        from modules.smm.services.catalog import build_catalog, find_category_services
        catalog = build_catalog(SERVICES)
        assert find_category_services(catalog, 99, 0) is None
        assert find_category_services(catalog, 0, 99) is None
        assert find_category_services(catalog, -1, 0) is None

    def test_empty_and_garbage_inputs_are_safe(self):
        from modules.smm.services.catalog import build_catalog
        assert build_catalog([]) == []
        assert build_catalog(None) == []
        # خدمة بلا معرف/اسم/فئة — لا انهيار: تُحشد تحت Other
        catalog = build_catalog([{"junk": 1}, {"name": "", "category": ""}])
        assert isinstance(catalog, list)  # بلا استثناء
        flat = [svc for node in catalog for cat in node["categories"]
                for svc in cat["services"]]
        assert len(flat) == 2, "garbage entries are grouped, not lost or crashing"


# ══════════════════════════════════════════════════════════════════════════════
# 3 — البحث المرتَّب + المرادفات العربية
# ══════════════════════════════════════════════════════════════════════════════

class TestTokenizeQuery:

    def test_arabic_platform_synonyms(self):
        from modules.smm.services.catalog import tokenize_query
        assert tokenize_query("انستغرام") == ["instagram"]
        assert tokenize_query("تيك توك") == ["tiktok"]
        assert tokenize_query("يوتيوب") == ["youtube"]

    def test_arabic_service_synonyms(self):
        from modules.smm.services.catalog import tokenize_query
        assert tokenize_query("متابعين") == ["followers"]
        assert tokenize_query("لايكات") == ["likes"]
        assert tokenize_query("مشاهدات") == ["views"]

    def test_mixed_arabic_english_query(self):
        from modules.smm.services.catalog import tokenize_query
        tokens = tokenize_query("متابعين انستغرام")
        assert "instagram" in tokens and "followers" in tokens

    def test_english_passthrough_and_dedup(self):
        from modules.smm.services.catalog import tokenize_query
        assert tokenize_query("TikTok tiktok") == ["tiktok"]
        assert tokenize_query("") == []

    def test_punctuation_split(self):
        from modules.smm.services.catalog import tokenize_query
        tokens = tokenize_query("instagram, followers")
        assert tokens == ["instagram", "followers"]


class TestSearchRanked:

    def test_english_multi_word_and_match(self):
        from modules.smm.services.catalog import search_ranked
        results = search_ranked(SERVICES, "instagram followers")
        assert len(results) == 1
        assert results[0]["service"] == "10"

    def test_arabic_query_finds_service(self):
        from modules.smm.services.catalog import search_ranked
        # «متابعين انستغرام» → followers + instagram
        results = search_ranked(SERVICES, "متابعين انستغرام")
        assert any(r["service"] == "10" for r in results), \
            "Arabic synonym search must find Instagram Followers"

    def test_partial_query_matches_many(self):
        from modules.smm.services.catalog import search_ranked
        results = search_ranked(SERVICES, "followers")
        assert {r["service"] for r in results} == {"10", "25"}

    def test_and_semantics_exclude_non_matches(self):
        from modules.smm.services.catalog import search_ranked
        # followers موجود لكن tiktok followers فقط — لا instagram followers
        results = search_ranked(SERVICES, "tiktok followers")
        assert {r["service"] for r in results} == {"25"}, \
            "AND semantics: every token must match somewhere"

    def test_results_are_deterministic(self):
        from modules.smm.services.catalog import search_ranked
        r1 = [r["service"] for r in search_ranked(SERVICES, "views")]
        r2 = [r["service"] for r in search_ranked(SERVICES, "views")]
        assert r1 == r2, "search must be deterministic (no provider-order randomness)"

    def test_name_match_outranks_category_only_match(self):
        from modules.smm.services.catalog import search_ranked
        # likes داخل اسم الخدمة 11 (Instagram Likes) فقط
        results = search_ranked(SERVICES, "likes")
        assert results and results[0]["service"] == "11"

    def test_no_results_on_garbage(self):
        from modules.smm.services.catalog import search_ranked
        assert search_ranked(SERVICES, "zzzznothing") == []
        assert search_ranked(SERVICES, "") == []

    def test_limit_respected(self):
        from modules.smm.services.catalog import search_ranked
        assert len(search_ranked(SERVICES, "views", limit=1)) == 1


# ══════════════════════════════════════════════════════════════════════════════
# 4 — أسعار البيع للعرض (الهامش مُطبَّق — لا سعر مزوّد خام)
# ══════════════════════════════════════════════════════════════════════════════

class TestUnitSellPrice:
    """compute_unit_sell_cents = سعر البيع لكل 1000 وحدة (بالسنتات).

    cost لكل 1000 = ceil(rate × 1000/1000 × 100) = rate×100 سنتاً
    sell         = ceil(cost × multiplier) + fixed_fee
    """

    def test_margin_applied_to_display_price(self):
        from modules.smm.services.catalog import compute_unit_sell_cents
        # rate=1.25$/1000 → cost=125س → ×2.0 → 250س = 2.50$ لكل 1000
        assert compute_unit_sell_cents("1.25", "2.0", 0) == 250

    def test_margin_with_fixed_fee(self):
        from modules.smm.services.catalog import compute_unit_sell_cents
        # rate=1.00 → cost=100س → ×1.3 → 130س + 25س رسوم = 155س = 1.55$
        assert compute_unit_sell_cents("1.00", "1.3", 25) == 155

    def test_sell_price_never_equals_raw_provider_rate(self):
        """العقد الحاسم: مع هامش > 1.0 سعر البيع للعرض دائماً أعلى من سعر
        المزوّد الخام — «المتجر يبيع بنفس سعر المزوّد» مستحيل رياضياً."""
        from modules.smm.services.catalog import compute_unit_sell_cents
        for rate in ("0.05", "0.20", "1.25", "13.99"):
            raw_cents = int(Decimal(rate) * 100)
            sell = compute_unit_sell_cents(rate, "1.5", 0)
            assert sell > raw_cents, \
                f"sell {sell} must exceed raw provider price {raw_cents} for rate {rate}"

    def test_format_cents(self):
        from modules.smm.services.catalog import format_cents
        assert format_cents(125) == "1.25"
        assert format_cents(0) == "0.00"

    def test_truncate(self):
        from modules.smm.services.catalog import truncate
        assert truncate("short", 10) == "short"
        assert truncate("a-very-long-service-name-here", 10).endswith("…")
        assert len(truncate("x" * 100, 20)) == 20


# ══════════════════════════════════════════════════════════════════════════════
# 5 — الكميات الجاهزة (اختيار بضغطة)
# ══════════════════════════════════════════════════════════════════════════════

class TestQuantityPresets:

    def test_presets_within_service_bounds(self):
        from modules.smm.handlers.smm_user_keyboards import _quantity_presets
        presets = _quantity_presets(100, 100000)
        assert presets[0] == 100 and presets[-1] == 100000
        assert all(100 <= q <= 100000 for q in presets)

    def test_presets_include_mids(self):
        from modules.smm.handlers.smm_user_keyboards import _quantity_presets
        presets = _quantity_presets(100, 100000)
        assert 1000 in presets and 5000 in presets

    def test_presets_narrow_range(self):
        from modules.smm.handlers.smm_user_keyboards import _quantity_presets
        assert _quantity_presets(50, 300) == [50, 100, 300]

    def test_presets_sorted_dedup(self):
        from modules.smm.handlers.smm_user_keyboards import _quantity_presets
        presets = _quantity_presets(100, 100000)
        assert presets == sorted(set(presets))

    def test_keyboard_builds(self):
        from modules.smm.handlers.smm_user_keyboards import (
            build_quantity_presets_keyboard,
        )
        markup = build_quantity_presets_keyboard("ar", 100, 100000)
        buttons = [b for row in markup.inline_keyboard for b in row]
        qty_buttons = [b for b in buttons if b.callback_data.startswith("smm_qty:")]
        assert qty_buttons, "preset buttons must exist"
        for b in qty_buttons:
            assert b.callback_data == "smm_qty:100".replace("100", b.text.replace(",", ""))
        # زر الرجوع موجود
        assert any(b.callback_data == "smm_main" for b in buttons)


# ══════════════════════════════════════════════════════════════════════════════
# 6 — بطاقة التأكيد: زر تغيير الكمية
# ══════════════════════════════════════════════════════════════════════════════

class TestConfirmKeyboard:

    def test_confirm_keyboard_has_change_qty(self):
        from modules.smm.handlers.smm_user_keyboards import build_confirm_keyboard
        markup = build_confirm_keyboard("ar")
        callbacks = [b.callback_data
                     for row in markup.inline_keyboard for b in row]
        assert "smm_confirm_purchase" in callbacks
        assert "smm_change_qty" in callbacks, \
            "[HOTFIX-3] confirm card must allow changing quantity without restart"
        assert "smm_change_link" in callbacks
