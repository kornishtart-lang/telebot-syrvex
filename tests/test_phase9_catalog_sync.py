"""
tests/test_phase9_catalog_sync.py — [PHASE_9 / T9] مزامنة الكتالوج والتسعير الطبقي.

التغطية حسب معايير قبول T9 حرفياً:
  1) الحجب: القائمة المحجوبة (بادئات) ترفض bgmi_instant وغيرها — انحدار.
  2) سلسلة الهوامش: قسم اللعبة ← أول أب له هامش ← العام من الإعدادات.
  3) ROUND_HALF_UP على حالات الحدود (0.005 وما شابه).
  4) upsert لا يكرر منتجاً ولا يكسر تاريخياً (طلب قائم يبقى مرتبطاً).
  5) نفاد المخزون يخفي ولا يحذف.
  6) مزامنة مرتين متتاليتين idempotent (نفس العدد، لا ازدواج).
  +) القسمان الأبوان المُداران وقسمان اللعبة تحت كل أب صحيح، وتصفية
     القائمة المسموحة (اللعبة غير المسموحة لا تُزامن أصلاً).
كل «مزود» هنا كعب مباشر للعقد (لا HTTP — طبقة النقل مختبرة في الجزء 1).
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from database.manager import db_manager
from database.models import Category, Order, Product, User
from database.constants import OrderStatus
from services.provider_catalog_service import (
    ALLOWED_GAME_CODES,
    BLOCKED_GAME_PREFIXES,
    GAME_NAMES_AR,
    PROVIDER_APPS_SECTION_NAME,
    PROVIDER_GAMES_SECTION_NAME,
    is_game_allowed,
    is_game_blocked,
    price_with_margin,
    resolve_margin_percent,
    sync_provider_catalog,
)
from services.providers import SETTINGS_KEY_ALUU_DEFAULT_MARGIN_PERCENT
from services.settings_service import settings_service


# ── كعب المزود (عقد الجزء 1 — get_games/get_products فقط) ───────────────────

class StubProvider:
    """مزود كعب: بيانات كتالوج قابلة للحقن — لا شبكة إطلاقاً."""

    provider_id = "aluu"
    display_name = "ALU API (stub)"

    def __init__(self, games, products_by_game):
        self._games = games
        self._products = products_by_game
        self.get_games_calls = 0
        self.get_products_calls: list[str] = []

    async def get_games(self):
        self.get_games_calls += 1
        return self._games

    async def get_products(self, game_code):
        self.get_products_calls.append(game_code)
        return self._products.get(game_code, [])

    async def aclose(self):
        return None


def _pack(pack, price, game="pubgm", *, requires_user=True, requires_server=False,
          requires_charname=False, stock="in_stock"):
    return {
        "name": f"{pack} Diamonds", "gamecode": game, "Pack": pack,
        "requiresUserId": requires_user, "requiresServerId": requires_server,
        "requiresCharName": requires_charname, "price": price,
        "stockStatus": stock,
    }


def _provider(packs_by_game=None, games=None):
    if games is None:
        games = [
            {"gamecode": "pubgm", "Name": "PUBG Mobile", "totalProducts": 2},
            {"gamecode": "telegram", "Name": "Telegram", "totalProducts": 1},
            # محجوبة/غير مسموحة — يجب تجاهلها كلياً:
            {"gamecode": "bgmi_instant", "Name": "BGMI India", "totalProducts": 9},
            {"gamecode": "valorant_sea", "Name": "Valorant SEA", "totalProducts": 9},
            {"gamecode": "honkai", "Name": "Honkai", "totalProducts": 9},
        ]
    return StubProvider(games, packs_by_game or {
        "pubgm": [_pack("60", 0.92), _pack("385", 5.53)],
        "telegram": [_pack("1m", 3.99, game="telegram", requires_user=True)],
    })


# ── 1) القائمة المسموحة / المحجوبة ──────────────────────────────────────────

def test_blocklist_rejects_bgmi_instant_and_prefixes():
    """انحدار الحجب: bgmi_instant مرفوض حرفياً، والبادئات مرفوضة لأي لاحقة."""
    assert "bgmi_instant" in BLOCKED_GAME_PREFIXES
    assert is_game_blocked("bgmi_instant")
    assert is_game_blocked("valorant_sea")
    assert is_game_blocked("wild_rift_na")
    assert is_game_blocked("league_of_legends_euw")
    assert is_game_blocked("eafcmobile_x")
    assert is_game_blocked("codm_sgmy")
    # المحجوب مرفوض حتى لو زُرع في المسموح (المسار اليدوي المستقبلي):
    assert not is_game_allowed("bgmi_instant")


def test_allowlist_exact_codes():
    assert is_game_allowed("pubgm")
    assert is_game_allowed("freefire_me")
    assert is_game_allowed("genshin_un")
    assert is_game_allowed("imo")
    assert not is_game_allowed("honkai")          # غير مدرجة
    assert not is_game_allowed("")                # فراغ
    # [PHASE_10 / 1-4 — E-04] كود روبلوكس المصحح: rubolx (الخطأ الإملائي
    # الثابت لدى المزود في رد /games) — roblox القديم لم يتزامن أبداً.
    assert ALLOWED_GAME_CODES >= {"mlbb", "8_ball_pool", "rubolx", "telegram", "bigo"}
    assert not is_game_allowed("roblox")          # الكود الخاطئ القديم
    assert GAME_NAMES_AR["rubolx"] == "شحن روبلوكس"


# ── 2) صيغة الهامش وROUND_HALF_UP ───────────────────────────────────────────

def test_price_with_margin_round_half_up():
    """(cost*(1+margin/100)) بـ ROUND_HALF_UP — حالات الحدود x.5 تُقرَّب
    دائماً للأعلى (لا بانكينغ ثنائي HALF_EVEN): 104.5→105 و100.5→101 و5.5→6.
    كذلك تحويل الدولار إلى سنتات (حد 0.005$): 0.5 سنت → 1 سنت."""
    assert price_with_margin(95, Decimal("10")) == 105    # 104.5 → 105
    assert price_with_margin(100, Decimal("0.5")) == 101  # 100.5 → 101
    assert price_with_margin(5, Decimal("10")) == 6       # 5.5 → 6
    assert price_with_margin(1000, Decimal("0")) == 1000
    assert price_with_margin(1000, Decimal("12.5")) == 1125
    # تحويل التكلفة: حد 0.005$ (نصف سنت) — ROUND_HALF_UP لا السقوط.
    from services.provider_catalog_service import _to_cents
    assert _to_cents(0.005) == 1    # 0.5 سنت → 1
    assert _to_cents(0.004) == 0    # 0.4 سنت → 0
    assert _to_cents(1.005) == 101  # 100.5 سنت → 101
    assert _to_cents(0.92) == 92


# ── 3) سلسلة الهامش: قسم ← أب ← عام ────────────────────────────────────────

async def test_margin_chain_game_category_then_parent_then_default():
    async with db_manager.get_session() as session:
        root = Category(name=PROVIDER_GAMES_SECTION_NAME, is_provider_managed=True)
        session.add(root)
        await session.flush()
        game_cat = Category(name="شحن ببجي موبايل", parent_id=root.id, is_provider_managed=True)
        session.add(game_cat)
        await session.flush()

        # لا هامش إطلاقاً ← العام من الإعدادات (نضبطه صراحة).
        await settings_service.set_setting(SETTINGS_KEY_ALUU_DEFAULT_MARGIN_PERCENT, "10")
        assert await resolve_margin_percent(game_cat, session=session) == Decimal("10")

        # هامش الأب ← يتقدم على العام.
        root.margin_percent = Decimal("15")
        await session.flush()
        assert await resolve_margin_percent(game_cat, session=session) == Decimal("15")

        # هامش قسم اللعبة ← الأقوى.
        game_cat.margin_percent = Decimal("22.5")
        await session.flush()
        assert await resolve_margin_percent(game_cat, session=session) == Decimal("22.5")


async def test_margin_chain_bad_global_value_falls_back_to_ten():
    """قيمة عامة غير رقمية في الإعدادات ← الافتراضي 10 (لا crash)."""
    async with db_manager.get_session() as session:
        game_cat = Category(name="x", is_provider_managed=True)
        session.add(game_cat)
        await session.commit()
    await settings_service.set_setting(SETTINGS_KEY_ALUU_DEFAULT_MARGIN_PERCENT, "garbage")
    async with db_manager.get_session() as session:
        fetched = (await session.execute(select(Category).where(
            Category.name == "x"))).scalar_one()
        assert await resolve_margin_percent(fetched, session=session) == Decimal("10")


# ── 4) المزامنة الكاملة ─────────────────────────────────────────────────────

async def test_sync_creates_managed_sections_games_and_products():
    provider = _provider()
    summary = await sync_provider_catalog(provider)
    assert summary["ok"] is True
    assert summary["games_synced"] == 2
    assert summary["products_upserted"] == 3
    assert summary["errors"] == []
    # المحجوب وغير المسموح لم يُطلبا أصلاً:
    assert set(provider.get_products_calls) == {"pubgm", "telegram"}

    async with db_manager.get_session() as session:
        roots = (await session.execute(
            select(Category).where(Category.parent_id.is_(None),
                                   Category.is_provider_managed.is_(True))
        )).scalars().all()
        assert {r.name for r in roots} == {PROVIDER_GAMES_SECTION_NAME, PROVIDER_APPS_SECTION_NAME}

        games_root = next(r for r in roots if r.name == PROVIDER_GAMES_SECTION_NAME)
        apps_root = next(r for r in roots if r.name == PROVIDER_APPS_SECTION_NAME)

        pubgm_cat = (await session.execute(select(Category).where(
            Category.name == "شحن ببجي موبايل"))).scalar_one()
        tg_cat = (await session.execute(select(Category).where(
            Category.name == "شحن تيليجرام بريميوم"))).scalar_one()
        assert pubgm_cat.parent_id == games_root.id
        assert tg_cat.parent_id == apps_root.id
        assert pubgm_cat.is_provider_managed and tg_cat.is_provider_managed

        products = (await session.execute(select(Product))).scalars().all()
        assert len(products) == 3
        by_denom = {p.external_denom: p for p in products}
        p60 = by_denom["60"]
        assert p60.provider_code == "aluu"
        assert p60.external_game_code == "pubgm"
        assert p60.provider_cost_cents == 92          # 0.92$ × 100
        assert p60.price_usd == 101                   # 92 × 1.10 = 101.2 → 101
        assert p60.requires_player_id is True
        assert p60.requires_server_id is False
        assert p60.requires_charname is False
        assert p60.stock_quantity == -1               # غير محدود دائماً
        assert p60.is_active is True
        # الباقة الثانية: 5.53$ → 553 سنتاً → ×1.10 = 608.3 → 608.
        assert by_denom["385"].price_usd == 608
        # telegram: requiresUserId → requires_player_id
        assert by_denom["1m"].requires_player_id is True


async def test_sync_is_idempotent_and_hides_missing_packs_without_delete():
    provider = _provider()
    first = await sync_provider_catalog(provider)
    assert first["ok"]

    async with db_manager.get_session() as session:
        products_before = (await session.execute(select(Product))).scalars().all()
        ids_before = {p.id for p in products_before}
        assert len(products_before) == 3

    # الدورة الثانية: نفس البيانات — idempotent (لا ازدواج، نفس الـ ids).
    second = await sync_provider_catalog(_provider())
    assert second["ok"]
    assert second["products_upserted"] == 3  # تحديث الموجود نفسه
    async with db_manager.get_session() as session:
        products_after = (await session.execute(select(Product))).scalars().all()
        assert {p.id for p in products_after} == ids_before
        assert all(p.is_active for p in products_after)

    # الدورة الثالثة: باقة 385 اختفت و60 نفدت — إخفاء لا حذف.
    provider3 = StubProvider(
        [{"gamecode": "pubgm", "Name": "PUBG Mobile"},
         {"gamecode": "telegram", "Name": "Telegram"}],
        {"pubgm": [_pack("60", 0.92, stock="out_of_stock")],
         "telegram": [_pack("1m", 3.99, game="telegram")]},
    )
    third = await sync_provider_catalog(provider3)
    assert third["ok"]
    assert third["products_hidden"] == 1
    async with db_manager.get_session() as session:
        products = {p.external_denom: p for p in (
            await session.execute(select(Product))).scalars().all()}
        assert set(products) == {"60", "385", "1m"}   # لا حذف أبداً
        assert products["385"].is_active is False     # اختفت من المزود
        assert products["60"].is_active is False      # نفدت
        assert products["1m"].is_active is True


async def test_sync_does_not_break_historical_orders():
    """upsert لا يكسر تاريخياً: طلب قائم على منتج مزود يبقى مرتبطاً بعد
    إعادة المزامنة (تحديث المنتج نفسه لا إنشاء نسخة)."""
    await sync_provider_catalog(_provider())
    async with db_manager.get_session() as session:
        product = (await session.execute(select(Product))).scalars().first()
        user = User(telegram_id=501, balance=10**9)
        session.add(user)
        order = Order(user_id=501, product_id=product.id, price_usd=product.price_usd,
                      status=OrderStatus.COMPLETED, provider_code="aluu",
                      partner_order_id="ORD-777")
        session.add(order)
        await session.commit()
        order_id, product_id = order.id, product.id

    await sync_provider_catalog(_provider())

    async with db_manager.get_session() as session:
        fetched = (await session.execute(select(Order).where(
            Order.id == order_id))).scalar_one()
        assert fetched.product_id == product_id
        assert fetched.partner_order_id == "ORD-777"
        product = (await session.execute(select(Product).where(
            Product.id == product_id))).scalar_one()
        assert product.provider_code == "aluu"


async def test_sync_game_margin_override_applies_to_prices():
    """هامش على قسم اللعبة ← يتقدم على العام في أسعار الباقات."""
    await sync_provider_catalog(_provider())  # ينشئ الأقسام بالعام 10%
    async with db_manager.get_session() as session:
        pubgm_cat = (await session.execute(select(Category).where(
            Category.name == "شحن ببجي موبايل"))).scalar_one()
        pubgm_cat.margin_percent = Decimal("25")
        await session.commit()

    await sync_provider_catalog(_provider())
    async with db_manager.get_session() as session:
        p60 = (await session.execute(select(Product).where(
            Product.external_denom == "60"))).scalar_one()
        assert p60.provider_cost_cents == 92
        assert p60.price_usd == 115  # 92 × 1.25 = 115 بالضبط


async def test_sync_hides_game_section_disappeared_from_provider():
    """لعبة مُدارة اختفت من رد المزود ← إخفاء قسمها (لا حذف)."""
    await sync_provider_catalog(_provider())
    only_pubgm = StubProvider(
        [{"gamecode": "pubgm", "Name": "PUBG Mobile"}],
        {"pubgm": [_pack("60", 0.92)]})
    summary = await sync_provider_catalog(only_pubgm)
    assert summary["ok"]
    assert summary["games_hidden"] == 1
    async with db_manager.get_session() as session:
        tg_cat = (await session.execute(select(Category).where(
            Category.name == "شحن تيليجرام بريميوم"))).scalar_one()
        assert tg_cat.is_active is False
        pubgm_cat = (await session.execute(select(Category).where(
            Category.name == "شحن ببجي موبايل"))).scalar_one()
        assert pubgm_cat.is_active is True


async def test_sync_empty_provider_response_touches_nothing():
    """رد مزود بلا ألعاب مسموحة = فشل مبكر ولا تُلمس البيانات (حماية من
    إخفاء الكتالوج كله بسبب عطل مزود)."""
    await sync_provider_catalog(_provider())
    empty = StubProvider([{"gamecode": "bgmi_instant", "Name": "BGMI"}], {})
    summary = await sync_provider_catalog(empty)
    assert summary["ok"] is False
    assert summary["errors"]
    async with db_manager.get_session() as session:
        assert len((await session.execute(select(Product))).scalars().all()) == 3


async def test_sync_provider_failure_on_one_game_records_error():
    """فشل جلب باقات لعبة واحدة ← تُسجَّل بالأخطاء ولا تُخفي منتجاتها."""
    await sync_provider_catalog(_provider())

    class Flaky(StubProvider):
        async def get_products(self, game_code):
            if game_code == "telegram":
                raise RuntimeError("upstream boom")
            return await super().get_products(game_code)

    summary = await sync_provider_catalog(Flaky(
        [{"gamecode": "pubgm", "Name": "PUBG Mobile"},
         {"gamecode": "telegram", "Name": "Telegram"}],
        {"pubgm": [_pack("60", 0.92)], "telegram": []}))
    assert summary["ok"] is True
    assert summary["games_synced"] == 1
    assert any(e.startswith("products:telegram:") for e in summary["errors"])
    # منتجات telegram السابقة بقيت ظاهرة (الإخفاء قرار موجب لا غياب رد):
    async with db_manager.get_session() as session:
        tg_prod = (await session.execute(select(Product).where(
            Product.external_game_code == "telegram"))).scalar_one()
        assert tg_prod.is_active is True


async def test_sync_requires_server_and_charname_flags_mapped():
    provider = StubProvider(
        [{"gamecode": "mlbb", "Name": "Mobile Legends"},
         {"gamecode": "genshin_un", "Name": "Genshin Impact"}],
        {"mlbb": [_pack("86", 1.2, game="mlbb", requires_server=True)],
         "genshin_un": [_pack("60", 0.99, game="genshin_un",
                              requires_user=True, requires_server=True,
                              requires_charname=True)]})
    summary = await sync_provider_catalog(provider)
    assert summary["ok"]
    async with db_manager.get_session() as session:
        products = {p.external_game_code: p for p in (
            await session.execute(select(Product))).scalars().all()}
        assert products["mlbb"].requires_server_id is True
        assert products["mlbb"].requires_player_id is True
        assert products["genshin_un"].requires_server_id is True
        assert products["genshin_un"].requires_charname is True
        # Denom الحرفي يُخزَّن كما هو:
        assert products["mlbb"].external_denom == "86"


async def test_no_provider_registered_returns_error_summary():
    """لا مزود في السجل ← ملخص فشل نظيف (ok=False) لا استثناء."""
    import services.provider_catalog_service as pcs
    original = pcs.get_default_provider
    pcs.get_default_provider = lambda: None
    try:
        summary = await pcs.sync_provider_catalog()
    finally:
        pcs.get_default_provider = original
    assert summary["ok"] is False
    assert any("no_provider" in e for e in summary["errors"])


async def test_price_uses_literal_pack_string_as_denom():
    """Pack الحرفي يُخزَّن كما أرسله المزود — حتى لو بدا رقماً عشرياً."""
    provider = StubProvider(
        [{"gamecode": "pubgm", "Name": "PUBG Mobile"}],
        {"pubgm": [_pack("8.5", 0.12)]})
    await sync_provider_catalog(provider)
    async with db_manager.get_session() as session:
        product = (await session.execute(select(Product))).scalar_one()
        assert product.external_denom == "8.5"
        assert product.provider_cost_cents == 12
        assert product.price_usd == 13  # 12 × 1.10 = 13.2 → 13
