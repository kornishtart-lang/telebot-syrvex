"""ops/db/migrate_schema.py — frozen schema snapshot for drift verification.

[Phase B / PLAN_V4] relocated scripts/migrate_schema.py → ops/db/
migrate_schema.py (git mv; docstring paths only — data unchanged).

Data-only module (stdlib-free, import-cost ~0) consumed by ops/db/migrate.py
`verify`: the 15 ORM tables ([PHASE_12] + sms_orders), their column names and LOOSE type families, and
the information_schema.data_type → family mapping.

Why frozen here instead of importing database/models.py: the runner must stay
stdlib-only and runnable on the host's system python3 where SQLAlchemy is not
installed (ADR-0014). Staleness is impossible to miss: ops/tests/
test_migrations.py imports the REAL models inside the project venv and asserts
this snapshot matches column-for-column, family-for-family — any model change
without a matching update here fails the battery.

Type families (deliberately loose, per PLAN_V3 §Step B.2): int, bigint, text,
bool, timestamp, enum, date, numeric, array. Names are compared EXACTLY.
"""
from __future__ import annotations

EXPECTED_TABLES = frozenset({
    "users", "categories", "products", "coupons", "orders", "financial_logs",
    "audit_logs", "cart_items", "settings", "pending_deposits",
    "payment_methods", "inventory_items", "referrals", "referral_commissions",
    # [PHASE_12 — 0010] جدول طلبات الأرقام المؤقتة (ميزة الأرقام المؤقتة + SMSPool)
    "sms_orders",
    # [PHASE_14 — 0011] جدول طلبات خدمات السوشيال ميديا (ميزة SMM PRO — v2)
    "smm_orders",
    # [V18 / PHASE_5 — 0017] جدول طلبات شحن الرصيد (بديل withdrawal_requests)
    "recharge_requests",
})

# Runner-owned bookkeeping table — expected but not part of the ORM set.
AUX_TABLES = frozenset({"schema_migrations"})

_S = "text"
_I = "int"
_B = "bigint"
_T = "timestamp"
_E = "enum"
_O = "bool"
_N = "numeric"  # [PHASE_9 / 0005] categories.margin_percent NUMERIC(5,2)

EXPECTED_SCHEMA: dict[str, dict[str, str]] = {
    "users": {"id": _I, "telegram_id": _B, "username": _S, "first_name": _S,
              "last_name": _S, "balance": _B, "role": _S, "language": _S,
              "is_blocked": _O, "created_at": _T, "updated_at": _T},
    "categories": {"id": _I, "name": _S, "is_active": _O, "parent_id": _I,
                   "sort_order": _I, "description_ar": _S,
                   "description_en": _S,
                   # [NAV-CAT v3.0 / المرحلة 5 — 5.3] أيقونة عرض القسم
                   "icon": _S,
                   # [PHASE_9 / 0005] ALU provider columns
                   "is_provider_managed": _O, "margin_percent": _N,
                   # [PHASE_10 / P3-V2 / 0008] admin decision columns
                   "admin_disabled": _O,
                   # [PHASE_11 / MP2 — 0009] provider scoping columns
                   "provider_code": _S, "external_code": _S},
    "products": {"id": _I, "category_id": _I, "name": _S, "description_ar": _S,
                 "description_en": _S, "price_usd": _B, "stock_quantity": _I,
                 "is_active": _O, "requires_player_id": _O,
                 "is_inventory_managed": _O, "product_type": _S,
                 "has_auto_inventory": _O, "inventory_item_type": _S,
                 # [PHASE_9 / 0005] ALU provider columns
                 "provider_code": _S, "external_game_code": _S,
                 "external_denom": _S, "requires_server_id": _O,
                 "requires_charname": _O, "provider_cost_cents": _B,
                 # [PHASE_10 / P3-V2 / 0008] admin decision columns
                 "admin_disabled": _O, "price_override_cents": _B,
                 "updated_at": _T},
    "coupons": {"id": _I, "code": _S, "type": _E, "value": _B,
                "min_amount": _B, "max_uses": _I, "used_count": _I,
                "is_active": _O, "expires_at": _T, "created_at": _T,
                "updated_at": _T},
    "orders": {"id": _I, "user_id": _B, "product_id": _I, "player_id": _S,
               "price_usd": _B, "discount_amount": _B, "coupon_code": _S,
               "status": _E, "reject_reason": _S, "execution_type": _S,
               "operator_id": _B, "admin_notes": _S, "delivery_data": _S,
               "inventory_item_id": _I, "created_at": _T, "updated_at": _T,
               # [PHASE_9 / 0005] ALU provider columns (data-only, no FK)
               "server_id": _S, "provider_code": _S,
               "provider_order_id": _S, "partner_order_id": _S,
               "provider_cost_cents": _B,
               # [PHASE_10 / 0006] purchase-journey columns (data-only, no FK)
               "charname": _S, "verified_nickname": _S},
    "financial_logs": {"id": _I, "user_id": _B, "amount": _B,
                       "balance_before": _B, "balance_after": _B, "type": _E,
                       "reason": _S, "admin_id": _B, "created_at": _T,
                       "updated_at": _T},
    "audit_logs": {"id": _I, "admin_id": _B, "action": _S, "target_type": _S,
                   "target_id": _S, "details": _S, "created_at": _T,
                   "prev_hash": _S, "row_hash": _S},
    "cart_items": {"id": _I, "user_id": _B, "product_id": _I, "quantity": _I,
                   "updated_at": _T},
    "settings": {"key": _S, "value": _S, "updated_at": _T},
    "pending_deposits": {"id": _I, "user_id": _B, "amount_cents": _B,
                         "method_name": _S, "proof_photo_id": _S,
                         "admin_id": _B, "processed_at": _T,
                         "admin_message": _S, "admin_message_id": _S,
                         "final_amount_cents": _B, "status": _E,
                         # [PLAN_TSA v2.0 / PHASE_15 — 0014] أعمدة الدفع التلقائي (D4)
                         "provider": _S, "external_tx_id": _S,
                         "currency": _S, "raw_amount_text": _S,
                         "fx_rate_used": _S,
                         # [V18/PHASE_5 — 0017] track_id/expires_at حُذفا مع
                         # white-label · crypto_address = العنوان الثابت (TXID)
                         "crypto_address": _S,
                         # [TH-4-FIX / V16 — 0016] حساب سيريتيل المختار للتناوب
                         "provider_gsm": _S,
                         # [V19 / PHASE_2 / D-4 — 0018] السعر المثبّت للرحلة
                         "fx_rate_pinned": _S,
                         "created_at": _T, "updated_at": _T},
    "payment_methods": {"id": _I, "name": _S, "description_ar": _S,
                        "description_en": _S, "is_active": _O,
                        # [PLAN_TSA v2.0 / PHASE_15 — 0014 / D3] كود الطريقة
                        "code": _S,
                        "updated_at": _T},
    "recharge_requests": {
        "id": _I, "user_id": _B, "provider": _S, "source": _S,
        "category": _S, "charged_cents": _B, "cost_amount": _N,
        "target_gsm": _S, "idempotency_key": _S, "ref": _S,
        "status": _S, "failure_reason": _S,
        "processed_at": _T, "created_at": _T},
    "inventory_items": {"id": _I, "product_id": _I, "item_data": _S,
                        "status": _E, "order_id": _I, "created_at": _T,
                        "sold_at": _T, "updated_at": _T},
    "referrals": {"id": _I, "referrer_id": _B, "referred_id": _B,
                  "created_at": _T, "updated_at": _T},
    "referral_commissions": {"id": _I, "referral_id": _I, "order_id": _I,
                             "deposit_id": _I, "amount": _B,
                             "commission_type": _S, "is_clawed_back": _O,
                             "created_at": _T, "updated_at": _T},
    # [PHASE_12 — 0010] sms_orders — الأعمدة الـ 19 بنفس أسماء الـ ORM
    # (modules/sms/models/sms_order.py). phone_number/sms_code/full_sms
    # أعمدة text عادية — التشفير Fernet يحدث في طبقة التطبيق.
    "sms_orders": {"id": _I, "user_id": _B, "service_id": _S,
                   "service_name": _S, "country_id": _S, "country_name": _S,
                   "smspool_order_id": _S, "provider_id": _S,
                   "provider_order_id": _S, "phone_number": _S,
                   "sms_code": _S, "full_sms": _S, "cost_cents": _I,
                   "price_cents": _I, "status": _E, "is_refunded": _O,
                   "created_at": _T, "expires_at": _T, "completed_at": _T,
                   "updated_at": _T},
    # [PHASE_14 — 0011] smm_orders — الأعمدة (22 وظيفياً + 3 طوابع
    # زمنية) بنفس أسماء الـ ORM (modules/smm/models/smm_order.py). link عمود
    # text عادي — تخزين صريح OD-3 والإخفاء في السجلات عبر _mask_link.
    # [NAV-CAT v3.0 / المرحلة 1 — 0012] + عمودا قدرات الخدمة وقت الشراء
    # (service_refill/service_cancel — بيانات عرض فقط، P-56).
    "smm_orders": {"id": _I, "user_id": _B, "provider_id": _S,
                    "provider_order_id": _S, "service_id": _S,
                    "service_name": _S, "service_category": _S, "link": _S,
                    "quantity": _I, "cost_cents": _I, "price_cents": _I,
                    "provider_charge_cents": _I, "refunded_cents": _I,
                    "status": _E, "is_refunded": _O, "start_count": _I,
                    "remains": _I, "refill_count": _I, "last_refill_at": _T,
                    "service_refill": _O, "service_cancel": _O,
                    "stuck_alerted": _O, "created_at": _T,
                    "completed_at": _T, "updated_at": _T},
}

# information_schema.columns.data_type → loose family. Unknown types map to
# their own lowercased name (never silently "pass").
PG_TYPE_FAMILY: dict[str, str] = {
    "smallint": _I, "integer": _I, "bigint": _B, "boolean": _O,
    "character varying": _S, "text": _S, "character": _S,
    "timestamp without time zone": _T, "timestamp with time zone": _T,
    "date": "date", "user-defined": _E, "array": "array",
    "numeric": "numeric", "decimal": "numeric",
}


def family_of(data_type: str) -> str:
    """Map an information_schema data_type to its loose family."""
    return PG_TYPE_FAMILY.get(data_type.strip().lower(),
                              data_type.strip().lower())
