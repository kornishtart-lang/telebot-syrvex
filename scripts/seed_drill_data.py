#!/usr/bin/env python3
"""scripts/seed_drill_data.py — Phase 11 backup/restore drill data seeder.

Creates the schema through the bot's OWN path (DatabaseManager.init_db →
Base.metadata.create_all) and seeds real-ish, referentially-consistent rows
into every live table, so the backup drill has something with non-trivial
row counts to back up and compare.

Also plants the PII probe required by PROMPT_PHASE_11.md Step 11.3 (item 4):
a phone number encrypted with the bot code path (utils.security.encrypt_value,
ENCRYPTION_KEYS) stored in `settings` under key 'drill_pii_probe_phone'.
The live schema (v2.1) has no encrypted user column yet — migrate_encryption_key.py
TARGETS is empty by design — so the probe rides the settings key/value store
(DEV-11-C, documented in the archived phase-11 report — v2.1 evidence chain
retired by owner decision, recoverable from git history at tag ``pre-phase-a``).
When real encrypted columns are added, extend
this seeder and the drill check to them.

Usage (repo root, with a .env pointing at the drill/test DB):
    python scripts/seed_drill_data.py           # refuses if users already exist
    python scripts/seed_drill_data.py --force   # DROPs the schema first
"""
import asyncio
import sys
from pathlib import Path

# Make the bot root importable when launched as `python scripts/seed_drill_data.py`
BOT_ROOT = Path(__file__).resolve().parent.parent
if str(BOT_ROOT) not in sys.path:
    sys.path.insert(0, str(BOT_ROOT))

from database.manager import db_manager  # noqa: E402
from database.models import (  # noqa: E402
    AuditLog, Base, CartItem, Category, Coupon, FinancialLog, InventoryItem,
    Order, PaymentMethod, PendingDeposit, Product, Referral, ReferralCommission,
    Setting, User,
)
from database.constants import (  # noqa: E402
    CouponType, DepositStatus, InventoryStatus, OrderStatus,
)
from database.models import FinancialLogType  # noqa: E402
from utils.security import encrypt_value  # noqa: E402

PII_PROBE_KEY = "drill_pii_probe_phone"
PII_PROBE_PHONE = "+963-991-234-567"


async def seed(force: bool = False) -> None:
    async with db_manager.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with db_manager.get_session() as session:
        from sqlalchemy import func, select
        n_users = (await session.execute(
            select(func.count()).select_from(User))).scalar() or 0
        if n_users and not force:
            print(f"refusing to seed: users table already has {n_users} rows "
                  "(use --force to drop and reseed)")
            return
        if force:
            await session.execute(AuditLog.__table__.delete())
            for t in (ReferralCommission, Referral, FinancialLog, CartItem,
                      Order, InventoryItem, PendingDeposit, Coupon, Setting):
                await session.execute(t.__table__.delete())
            for t in (Product, Category, PaymentMethod, User):
                await session.execute(t.__table__.delete())
            await session.commit()

        # ── users (12) ────────────────────────────────────────────────────
        roles = ["SUPER_ADMIN", "ADMIN"] + ["USER"] * 10
    users = []
    names = [
        ("أبو_محمد", "محمد", "الأسمر"),
        ("sara_h", "Sara", "Haddad"),
        ("omar_99", "عمر", "خالد"),
        ("lina.shop", "Lina", "Ibrahim"),
        ("youssef_t", "يوسف", "طه"),
        ("maya_k", "Maya", "Kassem"),
        ("kareem_d", "كريم", "دلال"),
        ("nour_2026", "نور", "العلي"),
        ("fadi_b", "Fadi", "Bakr"),
        ("rand_s", "رند", "سليم"),
        ("hadi_m", "هادي", "منصور"),
        ("tara_q", "Tara", "Qasem"),
    ]
    for i, ((uname, first, last), role) in enumerate(zip(names, roles), start=1):
        users.append(User(
            telegram_id=100000000 + i,
            username=uname, first_name=first, last_name=last,
            balance=100000 * (i % 7),  # cents, deterministic spread
            role=role, language="ar" if i % 3 else "en",
        ))
    session.add_all(users)
    await session.flush()

    # ── categories (3) + products (8) ───────────────────────────────────
    cats = [Category(name=c, sort_order=i) for i, c in
            enumerate(["بطاقات رقمية", "اشتراكات", "ألعاب"], start=1)]
    session.add_all(cats)
    await session.flush()

    prods = [
        Product(category_id=cats[0].id, name=f"بطاقة رقمية {v}",
                price_usd=500 * v, stock_quantity=-1,
                is_inventory_managed=True, has_auto_inventory=True,
                inventory_item_type="TEXT")
        for v in (1, 2, 5, 10)
    ] + [
        Product(category_id=cats[1].id, name=f"اشتراك {m} شهر",
                price_usd=300 * m, stock_quantity=100 - m)
        for m in (1, 3, 6, 12)
    ]
    session.add_all(prods)
    await session.flush()

    # ── inventory_items (30) ─────────────────────────────────────────────
    inv = []
    for i in range(30):
        inv.append(InventoryItem(
            product_id=prods[i % 4].id,           # auto-inventory products
            item_data=f"CODE-{1000 + i}:XXXX-XXXX-XXXX",
            status=InventoryStatus.AVAILABLE,
        ))
    session.add_all(inv)
    await session.flush()

    # ── orders (15) ─────────────────────────────────────────────────────
    statuses = [OrderStatus.COMPLETED] * 6 + [OrderStatus.PAID] * 3 + \
               [OrderStatus.PENDING, OrderStatus.IN_PROGRESS,
                OrderStatus.CANCELLED, OrderStatus.REFUNDED,
                OrderStatus.FAILED, OrderStatus.NEW]
    orders = []
    for i, st in enumerate(statuses, start=1):
        u = users[(i % len(users))]
        p = prods[i % len(prods)]
        item = inv[i - 1] if i <= 10 else None
        orders.append(Order(
            user_id=u.telegram_id, product_id=p.id,
            price_usd=p.price_usd, status=st,
            player_id=f"player_{u.telegram_id}" if i % 2 else None,
            discount_amount=100 if i % 4 == 0 else 0,
            inventory_item_id=item.id if item else None,
        ))
    session.add_all(orders)
    await session.flush()
    # close the circular FK: sold items point back at their order
    for i in range(1, 11):
        inv[i - 1].status = InventoryStatus.SOLD
        inv[i - 1].order_id = orders[i - 1].id

    # ── cart_items (5) ──────────────────────────────────────────────────
    session.add_all([
        CartItem(user_id=users[7].telegram_id, product_id=prods[0].id, quantity=2),
        CartItem(user_id=users[8].telegram_id, product_id=prods[4].id, quantity=1),
        CartItem(user_id=users[9].telegram_id, product_id=prods[5].id, quantity=3),
        CartItem(user_id=users[10].telegram_id, product_id=prods[6].id, quantity=1),
        CartItem(user_id=users[11].telegram_id, product_id=prods[7].id, quantity=2),
    ])

    # ── coupons (4) ─────────────────────────────────────────────────────
    session.add_all([
        Coupon(code="SAVE10", type=CouponType.PERCENT, value=10,
               max_uses=100, used_count=7, is_active=True),
        Coupon(code="SAVE25", type=CouponType.PERCENT, value=25,
               max_uses=50, used_count=3, is_active=True),
        Coupon(code="FLAT2", type=CouponType.FIXED, value=200,
               max_uses=200, used_count=12, is_active=True),
        Coupon(code="EXPIRED", type=CouponType.PERCENT, value=15,
               max_uses=10, used_count=10, is_active=False),
    ])

    # ── pending_deposits (6) ────────────────────────────────────────────
    deps = []
    for i in range(6):
        deps.append(PendingDeposit(
            user_id=users[i + 2].telegram_id,
            amount_cents=2500 * (i + 1),
            method_name=["whatsapp", "usdt", "local_transfer"][i % 3],
            proof_photo_id=f"photo_{9000 + i}",
            status=[DepositStatus.PENDING, DepositStatus.APPROVED,
                    DepositStatus.COMPLETED, DepositStatus.REJECTED][i % 4],
            admin_message_id=f"msg_{5000 + i}",
        ))
    session.add_all(deps)
    await session.flush()

    # ── payment_methods (3) ─────────────────────────────────────────────
    session.add_all([
        PaymentMethod(name="whatsapp", description_ar="تحويل عبر واتساب", is_active=True),
        PaymentMethod(name="usdt", description_ar="عملة رقمية USDT", is_active=True),
        PaymentMethod(name="local_transfer", description_ar="حوالة محلية", is_active=False),
    ])

    # ── financial_logs (25) ─────────────────────────────────────────────
    types_cycle = [FinancialLogType.DEPOSIT, FinancialLogType.PURCHASE,
                   FinancialLogType.REFUND, FinancialLogType.COMMISSION,
                   FinancialLogType.ADMIN_ADJUST]
    for i in range(25):
        u = users[i % len(users)]
        amount = (1000 * (i + 1)) - 5000 if i % 4 == 3 else 1000 * (i + 1)
        session.add(FinancialLog(
            user_id=u.telegram_id, amount=amount,
            balance_before=100000 * (i % 7), balance_after=100000 * (i % 7) + amount,
            type=types_cycle[i % len(types_cycle)],
            reason=f"drill entry {i}",
            admin_id=users[0].telegram_id if types_cycle[i % 5] ==
            FinancialLogType.ADMIN_ADJUST else None,
        ))

    # ── audit_logs (10) ─────────────────────────────────────────────────
    actions = ["login", "toggle_product", "approve_deposit", "reject_deposit",
               "broadcast", "export_users", "adjust_balance", "coupon_create",
               "coupon_disable", "user_block"]
    for i, a in enumerate(actions):
        session.add(AuditLog(
            admin_id=users[i % 2].telegram_id, action=a,
            target_type=["user", "product", "deposit", "coupon"][i % 4],
            target_id=str(100 + i), details=f"drill audit {i}",
        ))

    # ── referrals (5) + commissions (5) ─────────────────────────────────
    refs = []
    for i in range(5):
        refs.append(Referral(
            referrer_id=users[i].telegram_id,
            referred_id=users[i + 5].telegram_id,
        ))
    session.add_all(refs)
    await session.flush()
    for i, r in enumerate(refs):
        session.add(ReferralCommission(
            referral_id=r.id, order_id=orders[i].id,
            amount=100 * (i + 1),
            commission_type=["ORDER", "DEPOSIT"][i % 2],
            is_clawed_back=(i == 4),
        ))

    # ── settings (7): four restore-gate defaults plus metadata and PII probe
    ciphertext = encrypt_value(PII_PROBE_PHONE)  # bot code path, ENCRYPTION_KEYS
    session.add_all([
        Setting(key="dollar_rate", value="1250000"),
        Setting(key="emergency_stop", value="false"),
        Setting(key="store_mode", value="MANUAL"),
        Setting(key="min_deposit", value="100"),
        Setting(key="maintenance_message", value="نحتاج دقيقة للصيانة"),
        Setting(key="support_username", value="support_bot"),
        Setting(key=PII_PROBE_KEY, value=ciphertext),
    ])

    await session.commit()

    # ── report ──────────────────────────────────────────────────────────
    tables = ["users", "categories", "products", "inventory_items", "orders",
              "cart_items", "coupons", "financial_logs", "audit_logs",
              "referrals", "referral_commissions", "settings",
              "pending_deposits", "payment_methods"]
    print("seeded row counts:")
    from sqlalchemy import func, select
    async with db_manager.get_session() as s2:
        for t in tables:
            table = Base.metadata.tables.get(t)
            if table is None:
                raise RuntimeError(f"drill table is not present in ORM metadata: {t}")
            n = (await s2.execute(
                select(func.count()).select_from(table)
            )).scalar_one()
            print(f"  {t}: {n}")
    print(f"PII probe stored: settings[{PII_PROBE_KEY}] = {ciphertext[:24]}… "
          f"(len={len(ciphertext)})")
    await db_manager.close()


if __name__ == "__main__":
    asyncio.run(seed(force="--force" in sys.argv))
