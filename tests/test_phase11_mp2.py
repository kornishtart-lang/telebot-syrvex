"""اختبارات PHASE_11 / MP2 — مخطط الكتالوج متعدد المزودين (ترحيل 0009).

معايير القبول الحرفية من أمر العمل:
  * مزامنتان وهميتان بمزودين يتشاركان لعبة pubgm → قسمان منفصلان ولا
    إخفاء متبادل.
  * مزامنة ALU (الوحيدة القائمة) تعمل بلا انحراف — تغطيتها اختبارات
    test_phase9_catalog_sync/AD-1/AD-2/CAT القائمة (خضراء بلا تعديل في
    منطقها — جذر متبنّى تلقائياً).
  * up/down نظيفان (بوابات test_migrations الثابتة + مرآة create_all
    هنا) ومرايا models.py كاملة.

القرار التصنيفي 2 حُسم بالتوصية (أ — خيارات سعرية داخل بطاقة اللعبة):
دمج البطاقة عرضٌ يحتاج سياسة التوجيه (تصميم MP6 — تنفيذ ما بعد
PHASE_11)؛ عزل البيانات المطلوب لتحقيقه هو ما تثبته هذه الاختبارات
(قسمان منفصلان لكل مزود — الخيار الأول بمعيار القبول).
"""
from __future__ import annotations

import json

from sqlalchemy import select

from database.manager import db_manager
from database.models import Category, Product
from services.provider_catalog_service import (
    PROVIDER_GAMES_SECTION_NAME,
    ProviderScoping,
    default_margin_settings_key,
    load_provider_scoping,
    settings_key_allowed_codes,
    settings_key_blocked_prefixes,
    settings_key_game_names_ar,
    sync_provider_catalog,
)
from services.settings_service import settings_service


# ── كعبا مزودين (عقد الجزء 1 — get_games/get_products فقط) ─────────────────

class StubProvider:
    def __init__(self, provider_id, display_name, games, products_by_game):
        self._pid = provider_id
        self._display = display_name
        self._games = games
        self._products = products_by_game

    @property
    def provider_id(self):
        return self._pid

    @property
    def display_name(self):
        return self._display

    async def get_games(self):
        return self._games

    async def get_products(self, game_code):
        return self._products.get(game_code, [])


def _game(code, name):
    return {"gamecode": code, "Name": name}


def _pack(denom, price=1.0, **kw):
    return {"Pack": denom, "name": f"pack {denom}", "price": price, **kw}


def aluu_stub(with_pubgm=True):
    games = ([_game("pubgm", "PUBG Mobile UC")] if with_pubgm else [])
    return StubProvider("aluu", "ALU API", games,
                        {"pubgm": [_pack("60", 0.9), _pack("325", 4.5)]})


def provb_stub(with_pubgm=True):
    games = ([_game("pubgm", "PUBGM coins")] if with_pubgm else [])
    return StubProvider("provb", "Provider B", games,
                        {"pubgm": [_pack("60", 0.8)]})


async def _set_provider_scoping(pid, games=(), apps=(), blocked=(), names=None):
    await settings_service.set_setting(
        settings_key_allowed_codes(pid),
        json.dumps({"games": sorted(games), "apps": sorted(apps)}))
    if blocked:
        await settings_service.set_setting(
            settings_key_blocked_prefixes(pid), json.dumps(list(blocked)))
    if names:
        await settings_service.set_setting(
            settings_key_game_names_ar(pid), json.dumps(names))


async def _roots(pid):
    async with db_manager.get_session() as session:
        rows = (await session.execute(
            select(Category).where(
                Category.parent_id.is_(None),
                Category.is_provider_managed.is_(True),
                Category.provider_code == pid)
        )).scalars().all()
        return {r.name: r.id for r in rows}


async def _game_sections(pid, external_code="pubgm"):
    async with db_manager.get_session() as session:
        return (await session.execute(
            select(Category).where(
                Category.is_provider_managed.is_(True),
                Category.provider_code == pid,
                Category.external_code == external_code)
        )).scalars().all()


# ═════════════════════════════════════════════════════════════════════════════
# مرآة create_all (SQLite) — عمودا 0009 على جدول الأقسام
# ═════════════════════════════════════════════════════════════════════════════

async def test_create_all_carries_0009_columns():
    """مرآة models.py كاملة: العمودان موجودان على SQLite (بيئة الاختبار)."""
    from sqlalchemy import inspect
    async with db_manager.engine.connect() as conn:
        cols = await conn.run_sync(
            lambda sync: {c["name"] for c in inspect(sync).get_columns("categories")})
    assert "provider_code" in cols
    assert "external_code" in cols


# ═════════════════════════════════════════════════════════════════════════════
# معيار القبول الحرفي: مزودان يتشاركان pubgm — قسمان منفصلان + لا إخفاء متبادل
# ═════════════════════════════════════════════════════════════════════════════

async def test_two_providers_same_game_separate_sections():
    """مزامنتان بمزودين يتشاركان pubgm → قسمان منفصلان (كلٌّ تحت جذور مزوده)
    ومنتجات كلٍّ معزولة — لا تصادم أسماء ولا اقتسام."""
    await _set_provider_scoping("provb", games=["pubgm"])

    summary_a = await sync_provider_catalog(aluu_stub())
    summary_b = await sync_provider_catalog(provb_stub())
    assert summary_a["ok"] and summary_a["games_synced"] == 1
    assert summary_b["ok"] and summary_b["games_synced"] == 1

    roots_a = await _roots("aluu")
    roots_b = await _roots("provb")
    assert PROVIDER_GAMES_SECTION_NAME in roots_a
    assert PROVIDER_GAMES_SECTION_NAME in roots_b
    assert roots_a[PROVIDER_GAMES_SECTION_NAME] != roots_b[PROVIDER_GAMES_SECTION_NAME]

    sections_a = await _game_sections("aluu")
    sections_b = await _game_sections("provb")
    assert len(sections_a) == 1 and len(sections_b) == 1
    assert sections_a[0].id != sections_b[0].id
    assert sections_a[0].is_active and sections_b[0].is_active

    # منتجات كل مزود في قسمه (مفتاح upsert 0007 معزول بالقسم والمزود)
    async with db_manager.get_session() as session:
        prods = (await session.execute(select(Product))).scalars().all()
    assert {(p.provider_code, p.external_denom) for p in prods} == {
        ("aluu", "60"), ("aluu", "325"), ("provb", "60")}


async def test_no_mutual_hiding_between_providers():
    """إخفاء متبادل مستحيل: اختفاء pubgm من رد مزود B يخفي قسم B فقط —
    قسم aluu وأرقامه لا تُمس (يغلق K5/MP-04)."""
    await _set_provider_scoping("provb", games=["pubgm", "freefire_me"])
    await sync_provider_catalog(aluu_stub())
    await sync_provider_catalog(provb_stub())

    # B يختفي pubgm من رده ← قسم B يُخفى وقسم aluu يبقى نشطاً
    summary = await sync_provider_catalog(provb_stub(with_pubgm=False))
    # لا ألعاب مسموحة في رد B — حماية الرد الفارغ تمنع الدورة (لا إخفاء)
    assert summary["ok"] is False
    assert any("no_allowed_games" in e for e in summary["errors"])
    sections_a = await _game_sections("aluu")
    sections_b = await _game_sections("provb")
    assert sections_a[0].is_active is True   # لم يُمس
    assert sections_b[0].is_active is True   # حماية الرد الفارغ حفظته

    # رد B فيه لعبة أخرى مسموحة (وليس pubgm) ← دورة موجبة تخفي قسم pubgm
    # الخاص بـ B وحده، وقسم aluu يبقى.
    stub_b2 = StubProvider("provb", "Provider B",
                           [_game("freefire_me", "Free Fire")],
                           {"freefire_me": [_pack("100", 0.5)]})
    summary2 = await sync_provider_catalog(stub_b2)
    assert summary2["ok"] is True
    assert summary2["games_hidden"] == 1
    sections_a = await _game_sections("aluu")
    sections_b = await _game_sections("provb")
    assert sections_a[0].is_active is True, "قسم aluu أُخفي بمزامنة مزود آخر!"
    assert sections_b[0].is_active is False


async def test_sync_idempotent_across_both_providers():
    """مزامنة متكررة للاثنين لا تكرر أقساماً ولا منتجات (مفاتيح النطاق)."""
    await _set_provider_scoping("provb", games=["pubgm"])
    for _ in range(2):
        await sync_provider_catalog(aluu_stub())
        await sync_provider_catalog(provb_stub())
    async with db_manager.get_session() as session:
        sections = (await session.execute(
            select(Category).where(Category.external_code == "pubgm"))
        ).scalars().all()
        prods = (await session.execute(select(Product))).scalars().all()
    assert len(sections) == 2  # قسم لكل مزود — لا ازدواج
    assert len(prods) == 3     # 2 (aluu) + 1 (provb)


# ═════════════════════════════════════════════════════════════════════════════
# تبنّي الإنتاج القائم (قبل 0009) — لا انحراف في مزامنة aluu الحقيقية
# ═════════════════════════════════════════════════════════════════════════════

async def test_legacy_sections_adopted_not_duplicated():
    """الأقسام القائمة (provider_code NULL — إنتاج ما قبل 0009) تُتبنّى
    برحلة مفتاح واحدة: تُوسم بالمزود والكود ولا تُستنسخ."""
    async with db_manager.get_session() as session:
        # جذور ما قبل الترقية: بلا provider_code (كما أنشأتها T9 القديمة)
        games_root = Category(name=PROVIDER_GAMES_SECTION_NAME, is_active=True,
                              parent_id=None, is_provider_managed=True)
        session.add(games_root)
        await session.flush()
        legacy_game_cat = Category(name="شحن ببجي موبايل", is_active=True,
                                   parent_id=games_root.id,
                                   is_provider_managed=True)
        session.add(legacy_game_cat)
        await session.commit()
        legacy_ids = (games_root.id, legacy_game_cat.id)

    summary = await sync_provider_catalog(aluu_stub())
    assert summary["ok"] is True and summary["games_synced"] == 1

    # القسمان القديمان نفسيهما — موسومان لا مكرران
    roots = await _roots("aluu")
    assert roots[PROVIDER_GAMES_SECTION_NAME] == legacy_ids[0]
    sections = await _game_sections("aluu")
    assert len(sections) == 1
    assert sections[0].id == legacy_ids[1]
    assert sections[0].provider_code == "aluu"
    assert sections[0].external_code == "pubgm"
    async with db_manager.get_session() as session:
        all_roots = (await session.execute(
            select(Category).where(
                Category.name == PROVIDER_GAMES_SECTION_NAME,
                Category.parent_id.is_(None))
        )).scalars().all()
    assert len(all_roots) == 1, "استُنسخ الجذر القائم بدل تبنّيه"


# ═════════════════════════════════════════════════════════════════════════════
# إعدادات النطاق لكل مزود (يغلق N7 — الثوابت لا تحكم إلا aluu)
# ═════════════════════════════════════════════════════════════════════════════

async def test_aluu_defaults_from_constants():
    """مزود aluu بلا إعدادات KV = الثوابت القائمة حرفياً (توافق خلفي)."""
    scoping = await load_provider_scoping("aluu")
    assert scoping.is_allowed("pubgm")
    assert scoping.is_allowed("telegram")  # قسم التطبيقات
    assert not scoping.is_allowed("unknown_game")
    assert scoping.is_blocked("bgmi_instant")
    assert scoping.display_name("pubgm", None) == "شحن ببجي موبايل"
    assert scoping.is_games_section("pubgm")
    assert not scoping.is_games_section("telegram")


async def test_unknown_provider_starts_empty_fail_closed():
    """مزود جديد بلا إعدادات = قوائم فارغة (فشل مغلق): لا مزامنة شيء
    قبل ضبط قوائمه — ثوابت ALU لا تحكم غيره (يغلق N7)."""
    scoping = await load_provider_scoping("provb")
    assert not scoping.is_allowed("pubgm")
    assert not scoping.is_blocked("bgmi_instant")
    assert scoping.display_name("pubgm", "Some Name") == "Some Name"

    # المزامنة لا تلمس قاعدة البيانات إطلاقاً (لا ألعاب مسموحة)
    summary = await sync_provider_catalog(provb_stub())
    assert summary["ok"] is False
    assert any("no_allowed_games" in e for e in summary["errors"])
    async with db_manager.get_session() as session:
        count = len((await session.execute(select(Category))).scalars().all())
    assert count == 0


async def test_kv_allowed_codes_override_aluu():
    """إعداد KV يحكم قائمة aluu (تحرير اللوحة في MP5 يكتب هذه المفاتيح)."""
    await settings_service.set_setting(
        settings_key_allowed_codes("aluu"), json.dumps({"games": ["mlbb"]}))
    scoping = await load_provider_scoping("aluu")
    assert not scoping.is_allowed("pubgm"), "القيمة القديمة يجب أن تُستبدل"
    assert scoping.is_allowed("mlbb")


async def test_kv_blocked_prefixes_and_names_per_provider():
    """بادئات الحجب وأسماء العرض لكل مزود من إعداداته (لا من ثوابت ALU)."""
    await _set_provider_scoping(
        "provb", games=["pubgm", "evilclone"],
        blocked=["evil"], names={"pubgm": "ببجي من المزود B"})
    scoping = await load_provider_scoping("provb")
    assert scoping.is_allowed("pubgm")
    assert scoping.is_blocked("evilclone"), "بادئة الحجب الخاصة بالمزود"
    assert scoping.display_name("pubgm", "raw") == "ببجي من المزود B"

    # aluu لا يتأثر بإعدادات provb (عزل الإعدادات)
    scoping_a = await load_provider_scoping("aluu")
    assert not scoping_a.is_blocked("evilclone")
    assert scoping_a.display_name("pubgm", "raw") == "شحن ببجي موبايل"


# ═════════════════════════════════════════════════════════════════════════════
# الهامش العام من إعداد مزود جذر السلسلة (قالب {pid}_default_margin_percent)
# ═════════════════════════════════════════════════════════════════════════════

async def test_margin_fallback_reads_root_provider_setting():
    """سلسلة بلا هامش ← العام من إعداد مزود الجذر — لقيم aluu مطابق
    حرفياً للثابت القائم، ولكل مزود آخر إعداده الخاص."""
    from services.provider_catalog_service import resolve_margin_percent
    from decimal import Decimal

    await _set_provider_scoping("provb", games=["pubgm"])
    await sync_provider_catalog(aluu_stub())
    await sync_provider_catalog(provb_stub())

    await settings_service.set_setting("aluu_default_margin_percent", "10")
    await settings_service.set_setting("provb_default_margin_percent", "25")

    async with db_manager.get_session() as session:
        sec_a = (await _game_sections("aluu"))[0]
        sec_b = (await _game_sections("provb"))[0]
        cat_a = (await session.execute(
            select(Category).where(Category.id == sec_a.id))).scalar_one()
        cat_b = (await session.execute(
            select(Category).where(Category.id == sec_b.id))).scalar_one()
        assert await resolve_margin_percent(cat_a, session=session) == Decimal("10")
        assert await resolve_margin_percent(cat_b, session=session) == Decimal("25")

    # مفتاح القالب يطابق الثابت القائم لمزود aluu (صفر هجرة)
    assert default_margin_settings_key("aluu") == "aluu_default_margin_percent"


# ═════════════════════════════════════════════════════════════════════════════
# تحرير اسم العرض لا يكسر المزامنة (هوية القسم = الكود لا الاسم — N9)
# ═════════════════════════════════════════════════════════════════════════════

async def test_renamed_section_keeps_upsert_identity():
    """تحرير الاسم العربي لقسم لعبة (من اللوحة) لم يعد يكسر المطابقة —
    الكود لدى المزود هو الهوية، فالمزامنة التالية تحدّث ولا تستنسخ."""
    await sync_provider_catalog(aluu_stub())
    async with db_manager.get_session() as session:
        sec = (await _game_sections("aluu"))[0]
        sec_id = sec.id
        sec.name = "ببجي — اسم محرر من اللوحة"
        await session.commit()

    await sync_provider_catalog(aluu_stub())
    sections = await _game_sections("aluu")
    assert len(sections) == 1, "استُنسخ القسم بعد تحرير اسمه!"
    assert sections[0].id == sec_id
    assert sections[0].name == "شحن ببجي موبايل", \
        "الاسم الوارد من المزامنة يستعيده (سلوك upsert القائم)"


# ═════════════════════════════════════════════════════════════════════════════
# عقد ProviderScoping — الحكم القاطع للقوائم
# ═════════════════════════════════════════════════════════════════════════════

def test_scoping_dataclass_predicates():
    """الحجب يسبق الترخيص دائماً — نفس عقد الدوال القائمة حرفياً."""
    scoping = ProviderScoping(
        provider_id="x",
        allowed_games=frozenset({"pubgm"}),
        allowed_apps=frozenset({"telegram"}),
        blocked_prefixes=("bgmi_",),
    )
    assert scoping.is_blocked("bgmi_instant")
    assert not scoping.is_allowed("bgmi_instant"), "المحجوب مرفوض دائماً"
    assert scoping.is_allowed("pubgm") and scoping.is_allowed("telegram")
    assert scoping.is_games_section("pubgm")
    assert not scoping.is_games_section("telegram")
    assert not scoping.is_allowed("  "), "كود فارغ مرفوض"
