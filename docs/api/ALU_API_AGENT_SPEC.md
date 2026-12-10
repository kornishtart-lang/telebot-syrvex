# ALU API (`aluu.in`) — Complete Technical Reference & Integration Spec for Vibe-Coding Agents

**Target Project:** `telegram-shop-bot` (`phase8-FIXED4` — Python 3.11, `aiogram 3.x`, `SQLAlchemy 2.0` async, `asyncpg`, `httpx`, `aiohttp`, `APScheduler`, `PostgreSQL`, `Redis`)  
**Primary Authoritative Source:** [ALU API Official Documentation](https://aluu.in/docs) & [ALU API Platform](https://aluu.in/) (verified November 2026)  
**Community / Third-Party Audit (GitHub & Reddit):** As of November 2026, `aluu.in` has **no official or third-party public Python SDKs on GitHub/PyPI** and **no technical threads on Reddit**. Do **not** invent or install external packages (such as `aluu-sdk`). Use the project's pre-installed `httpx>=0.27.0` async client directly against the exact REST specification below.

---

## 1. Core Connection & Authentication

- **Base URL:** `https://aluu.in`
- **Format:** JSON over HTTPS (`Content-Type: application/json`)
- **Currency:** All wallet balances and product prices are in **USD** (funded via USDT BEP20 / Binance Pay on the dashboard).
- **Primary Auth Header (required on every authenticated request):**

```http
x-api-key: YOUR_API_KEY
```

- **Secret Key (`ALU_SECRET_KEY`):** Generated once in `Profile → API keys` (shown in full only once). Used to verify incoming webhook signatures (`HMAC-SHA256`), and optionally to sign outgoing requests if IP-free mode is enabled.
- **Security Rule:** Keep `ALU_API_KEY` and `ALU_SECRET_KEY` strictly server-side (encrypted at rest via `utils/security.py` Fernet or via `.env` secrets). Never log raw keys or include them in URLs.

### 1.1 IP Whitelist (Default Mode — Recommended for VPS / Docker)
Every API call (Orders, Name Check, Balance, Crypto) **must originate from a whitelisted public IP** configured in the ALU dashboard profile.

- If whitelist is empty → `403 Forbidden`:
```json
{
  "success": false,
  "message": "IP whitelist required: add your server IP in your profile",
  "code": "IP_WHITELIST_REQUIRED",
  "ip": "203.0.113.10"
}
```
- If server IP is not listed → `403 Forbidden`:
```json
{
  "success": false,
  "message": "IP not allowed",
  "code": "IP_NOT_ALLOWED",
  "ip": "203.0.113.10"
}
```
*(Tip: The error response echoes the exact `ip` seen by ALU, which helps during VPS setup.)*

### 1.2 IP-Free Mode (Optional — Only if Hosting Without a Static IP)
If the server has a dynamic IP, support must enable "IP-free access" on the account via Telegram. Once enabled, every outgoing request must be signed with `HMAC-SHA256`:

```text
string_to_sign = f"{timestamp}.{METHOD}.{path_with_query}.{raw_body}"
signature = hmac.new(secret_key.encode(), string_to_sign.encode(), hashlib.sha256).hexdigest()
```

| Header / Component | Rule |
| :--- | :--- |
| `x-api-key` | Your API key |
| `X-Timestamp` | Current UNIX timestamp in seconds (must be within **5 minutes** of ALU server clock) |
| `X-Signature` | Lowercase hex `HMAC-SHA256` digest |
| `METHOD` | Uppercase HTTP method (`GET`, `POST`) |
| `path_with_query` | Exact path starting at `/api`, including query string (e.g. `/api/check/mlbb-check?user_id=1&server_id=2`) |
| `raw_body` | Exact JSON bytes sent in body; **empty string `""` for `GET`** (note: `string_to_sign` still ends with a trailing dot `.`) |

Signature errors return `401` with `code` in: `SIGNATURE_REQUIRED`, `SIGNATURE_EXPIRED`, `INVALID_SIGNATURE`, `SECRET_KEY_MISSING`.

---

## 2. Products & Orders API (Complete Endpoint Reference)

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` | `/api/v.1/balance` | Check reseller USD wallet balance |
| `GET` | `/api/v.1/games` | List all top-up games (`gamecode`, `Name`, `totalProducts`) |
| `GET` | `/api/v.1/products/:gameCode` | List packs/denominations, live USD prices, stock, and required player fields |
| `GET` | `/api/v.1/giftcards` | List all gift card brands (128 brands) |
| `GET` | `/api/v.1/giftcards/:gameCode` | List denominations & prices for a gift card |
| `GET` | `/api/v.1/gamekeys` | List all redeemable PC/console game keys |
| `GET` | `/api/v.1/gamekeys/:gameCode` | List keys with `platform` and `region` (`GLOBAL`, `ROW`, `MENA`, `AE`, `EU`, etc.) |
| `POST` | `/api/v.1/server-options` | Fetch allowed `server_list` for games requiring `serverid` |
| `POST` | `/api/v.1/create` | Place a top-up, gift card, or game key order |
| `GET` | `/api/v.1/:partner_orderid` | Fetch single order status and details |
| `POST` | `/api/v.1/:partner_orderid/track` | Force refresh order status from upstream provider |
| `POST` | `/api/v.1/status/batch` | Check status of up to **50 orders** in one call |
| `GET` | `/api/v.1/orders` | Cursor-paginated order history (up to 93 days per query, for reconciliation) |

### 2.1 Check Balance — `GET /api/v.1/balance`
```json
{
  "success": true,
  "data": {
    "wallet_balance": 123.456,
    "currency": "USD"
  }
}
```

### 2.2 List Packs for a Game — `GET /api/v.1/products/:gameCode`
**Important:** Always send the returned `Pack` string as `denom` when creating an order. Inspect `requiresUserId`, `requiresServerId`, and `requiresCharName` to know which fields to collect from the Telegram user.

```json
{
  "success": true,
  "gameCode": "mlbb",
  "count": 1,
  "data": [
    {
      "name": "86 Diamonds",
      "image": "/gallery/packlogo.png",
      "gamecode": "mlbb",
      "Pack": "86",
      "requiresUserId": true,
      "requiresServerId": true,
      "requiresCharName": false,
      "price": 1.2,
      "stockStatus": "in_stock",
      "updatedAt": "2026-01-15T10:00:00.000Z",
      "lastRateUpdatedAt": "2026-01-15T10:10:00.000Z"
    }
  ]
}
```

### 2.3 Server Options — `POST /api/v.1/server-options`
Request body: `{"gamecode": "honkai"}`  
Response field `serverMode` dictates UI behavior:
- `"select"` → Show `server_list` array (`[{ "value": "os_euro", "label": "Europe" }]`) as inline buttons and send `value` as `serverid`.
- `"manual"` → Prompt the user to type their own zone/server ID (e.g., Mobile Legends 4–5 digit Zone ID).
- `"none"` → Do not send `serverid`.

### 2.4 Create Order — `POST /api/v.1/create`
**Idempotency Rule:** `partner_orderid` is your unique order ID (use `f"ORD-{order.id}"`). Retrying a timed-out request with the **same** `partner_orderid` will **never double-charge**; ALU returns `409 Conflict` containing the existing order object.

| Field | Type | Required | Description |
| :--- | :--- | :--- | :--- |
| `game` | `string` | Yes | `gamecode` from `/games`, `/giftcards`, or `/gamekeys` |
| `denom` | `string` | Yes | Exact `Pack` value from `/products/:gameCode` |
| `userid` | `string` | Conditional | Required when `requiresUserId: true` (omit for gift cards/keys when `false`) |
| `serverid` | `string` | Conditional | Required when `requiresServerId: true` |
| `charname` | `string` | Conditional | Required when `requiresCharName: true` |
| `partner_orderid` | `string` | Yes | Unique idempotency key from your DB (`ORD-{order.id}`) |
| `partner_webhook_url` | `string` | Conditional | Public HTTPS webhook URL (optional if a default URL is saved in Profile → API keys) |

**Request Example:**
```json
{
  "game": "pubgm",
  "denom": "60",
  "userid": "5123456789",
  "serverid": "",
  "charname": "",
  "partner_orderid": "ORD-10001",
  "partner_webhook_url": "https://your-domain.com/webhook/aluu"
}
```

**Accepted Response (`200 OK`):**
```json
{
  "success": true,
  "message": "Order accepted",
  "data": {
    "orderid": "ORD-10001",
    "reference": "API-XXXXXXXXX",
    "status": "pending",
    "amount": 0.92,
    "username": "PlayerName",
    "provider_order_id": "",
    "game": "pubgm",
    "denom": "60",
    "userid": "5123456789",
    "serverid": "",
    "charname": "",
    "message": "Order created and waiting for confirmation",
    "createdAt": "2026-01-15T10:15:00.000Z",
    "updatedAt": "2026-01-15T10:15:00.000Z"
  }
}
```

**Order Status Values (use `data.status` for logic, never `message`):**
- `"pending"` — Accepted and processing (not final; wait for webhook or poll).
- `"successful"` — Delivered (final). For gift cards/keys, read `data.voucher_codes`.
- `"error"` — Failed and normally refunded to ALU wallet (final; trigger user wallet refund).
- `"cancelled"` — Cancelled and refunded to ALU wallet (final; trigger user wallet refund).

**Gift Cards & Game Keys (`voucher_codes`):**
When ordering gift cards or game keys, a `"successful"` response (in webhook or `GET /api/v.1/:partner_orderid`) includes:
```json
"voucher_codes": [
  { "card_no": "XXXX-XXXX-XXXX-XXXX", "pin": "000000", "raw": "" }
]
```
*(If a code cannot be split into `card_no`/`pin`, the full code is in `raw`. Codes stay online on ALU for only **3 months**, so store them in `orders.delivery_data` immediately. If a webhook arrives before `voucher_codes` is populated, fetch `GET /api/v.1/:partner_orderid`.)*

### 2.5 Batch Status Polling — `POST /api/v.1/status/batch`
Always prefer batch polling over single-order polling (`GET /api/v.1/:partner_orderid` + `/track` are capped at 20 req/min combined, whereas `/status/batch` allows up to 50 IDs per call and 100 req/sec).
```json
// Request
{ "ids": ["ORD-10001", "ORD-10002"] }

// Response (200 OK)
{
  "success": true,
  "results": {
    "ORD-10001": { "orderid": "ORD-10001", "status": "successful", "amount": 0.92 },
    "ORD-10002": null
  },
  "cached_not_found": 0
}
```
**Critical Gotcha:** If a single-order lookup keeps returning `404`, ALU eventually returns **`410 Gone`** — stop polling that ID immediately.

---

## 3. Name Check API (Validate Player ID Before Charging)

Base path: `https://aluu.in/api/check` (all `GET`, same `x-api-key` header, requires IP whitelist).  
**Free Plan Quota:** 100 Name Checks/day (resets daily at **12:00 AM IST / Asia/Kolkata**). Every request passing IP check counts toward quota, including `GET /api/check` and invalid player lookups.

| Endpoint | Required Query Params | Target Games | Rate Limit |
| :--- | :--- | :--- | :--- |
| `GET /api/check` | *(none)* | Check quota (`daily_remaining`, `client_ip`) | — |
| `GET /api/check/mlbb-check` | `user_id`, `server_id` | Mobile Legends (`mlbb`, `mlbb_*`) | 60/min |
| `GET /api/check/mlbb-bonus-check` | `user_id`, `server_id` | MLBB double-diamond first-topup status | 50/min |
| `GET /api/check/game-check` | `code`, `characterId` (+ `server_code` / `charname` if required) | All other games (`pubgm`, `freefire_me`, `yalla_ludo`, `bloodstrikeme`, etc.) | 50/min |

### Critical Gotchas for `GET /api/check/game-check`
1. **HTTP 200 on Invalid Player:** Unlike `/mlbb-check` (which returns `400` for unknown players), `/api/check/game-check` returns **HTTP 200 even when the player does not exist**:
   - Valid: `{"valid": "valid", "name": "PlayerName", "nickname": "PlayerName", "uid": "800000000", "region": "Asia"}` (or `{"success": true, "username": "PlayerName"}` for Genshin/Magic Chess).
   - Invalid: `{"valid": "invalid", "name": "na", "region": "na"}`.
2. **Name Field Extraction:** Treat a lookup as valid **only** when `resp.get("valid") == "valid"` OR `resp.get("success") is True`. Extract the display nickname as:
   ```python
   nickname = resp.get("username") or resp.get("name") or resp.get("nickname")
   ```
3. **Response Quota Headers:** Read `X-Daily-Remaining` and `X-Daily-Limit` from response headers to avoid wasting quota calling `GET /api/check`.

---

## 4. Webhooks & Signature Verification

- **Requirements:** Must be public **HTTPS** (private IPs and `localhost` are rejected). Must respond with any `2xx` within **10 seconds**.
- **No Guaranteed Redelivery:** ALU explicitly warns **not to rely on webhook redelivery**. If your server is down or restarting, you **must** have a scheduled batch polling job (`APScheduler` calling `/api/v.1/status/batch`) to reconcile stuck `IN_PROGRESS` orders.
- **Top-up Webhook Headers & Signing Formula:**
  - `X-Webhook-Timestamp`: UNIX seconds string
  - `X-Webhook-Signature`: lowercase hex `HMAC-SHA256`
  - Formula (computed over **exact raw request bytes** before `json.loads`):
    ```python
    expected = hmac.new(
        secret_key.encode("utf-8"),
        f"{timestamp}.{raw_body}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    ```
  - **Replay Protection:** Reject if `abs(time.time() - int(timestamp)) > 300` (5 minutes). Always compare with `hmac.compare_digest(signature, expected)`.

**Top-up Webhook Payload:**
```json
{
  "success": true,
  "data": {
    "orderid": "ORD-10001",
    "reference": "API-XXXXXXXXX",
    "status": "successful",
    "amount": 1.2,
    "provider_order_id": "PRV-0000000001",
    "game": "mlbb",
    "denom": "86",
    "userid": "12345678",
    "serverid": "1234",
    "charname": "",
    "message": "12345678 1234 . RefId: XXXXXXXXXXXX",
    "createdAt": "2026-01-15T10:15:00.000Z",
    "updatedAt": "2026-01-15T10:17:00.000Z"
  }
}
```
*(Idempotency: Ignore duplicate webhooks if `order.status` is already terminal (`COMPLETED`, `FAILED`, `REFUNDED`, `CANCELLED`).)*

---

## 5. Optional: ALU Built-In USDT (BEP20) Crypto Gateway API

ALU also provides a USDT (BSC/BEP20) payment verification gateway sending funds straight to your own BEP20 address saved in your ALU profile:
- `POST /api/gateway/crypto/create-order` (`{"amount": 5.25, "webhook_url": "..."}`)
- `POST /api/gateway/crypto/verify-tx` (`{"order_id": "AGC-...", "tx_hash": "0x..."}`)
- `POST /api/gateway/crypto/cancel-order` (`{"order_id": "AGC-..."}`)
- `GET /api/gateway/crypto/status/:order_id`

**Critical Nov 11, 2026 Breaking Rules:**
1. **Unique Exact Amount:** `create-order` adds `0.0001–0.0099 USDT` to your requested amount (e.g. `5.25` → `5.2537`). Always display `data.amount` (never `requested_amount`) to the customer, or `verify-tx` fails with `422 Amount mismatch`.
2. **Max 30 Open Orders:** Up to 30 concurrent open payments (`409 OPEN_ORDER_LIMIT_REACHED` above 30). Always call `cancel-order` when a user cancels deposit checkout.
3. **Different Webhook Signature:** Crypto webhooks use lowercase header `x-webhook-signature` signed over **`raw_request_body` ONLY (no timestamp prefix)**.
4. **Fees:** Free plan deducts a small `fee_on_success` (~`$0.04`) from your ALU wallet; any paid plan (`Level 1` starts at `$1/month`) makes the crypto gateway fee-free.

---

## 6. Plans, Rate Limits & Error Code Matrix

### Plans (`GET /api/plans` — public, no key needed)
| Plan | Name Checks / day | Crypto Orders / day | Price (1 mo / 3 mo / 6 mo) |
| :--- | :--- | :--- | :--- |
| **Free** | 100 | Unlimited (small fee) | Free |
| **Level 1** | 700 | 700 (fee-free) | \$1 / \$2 / \$4 |
| **Level 2** | 1,000 | 1,000 (fee-free) | \$2 / \$5 / \$9 |
| **Level 3** | 3,000 | 3,000 (fee-free) | \$3 / \$7 / \$13 |
| **Level 4** | 3,000 | 3,000 (fee-free) | \$5 / \$12 / \$22 |

### HTTP Error Handling Matrix
| HTTP | Meaning | Required Bot Action |
| :--- | :--- | :--- |
| `400` | Invalid field, invalid player, unsafe webhook URL, or low ALU balance | Do **not** retry; mark `FAILED`, auto-refund user, alert admin if low balance |
| `401` | Invalid/missing API key or bad signature | Alert `SUPER_ADMIN` immediately; pause auto-orders |
| `402` | Insufficient ALU wallet balance (BGMI endpoint) | Alert admin to reload ALU wallet; refund user |
| `403` | `IP_NOT_ALLOWED`, `IP_WHITELIST_REQUIRED`, or daily quota reached | Log exact `ip`/`code`; alert admin |
| `404` | Product, order, or player not found | Inform user (invalid ID) or disable stale SKU |
| `409` | Duplicate `partner_orderid` | **Not an error** — parse existing order from response and sync status |
| `410` | Order ID gone / permanently unfindable | Stop polling this order immediately |
| `429` | Rate limit hit | Exponential backoff retry |
| `5xx` | Upstream temporary failure | Safe to retry with the **exact same `partner_orderid`** |

---

## 7. Syria / MENA Game Codes Allowlist & Blocklist

### Recommended Allowlist (Compatible with Syria & Middle East Accounts)
| Game / Service | `gamecode` | Name Check Endpoint | Required Params |
| :--- | :--- | :--- | :--- |
| **PUBG Mobile (Global)** | `pubgm` | `/api/check/game-check` | `code=pubgm`, `characterId` |
| **Free Fire (Middle East)** | `freefire_me` | `/api/check/game-check` | `code=freefire_me`, `characterId` |
| **Free Fire (Global)** | `freefire_global` | `/api/check/game-check` | `code=freefire_global`, `characterId` |
| **Blood Strike MENA** | `bloodstrikeme` | `/api/check/game-check` | `code=bloodstrikeme`, `characterId` |
| **Yalla Ludo** | `yalla_ludo` | `/api/check/game-check` | `code=yalla_ludo`, `characterId` |
| **Mobile Legends (Global)** | `mlbb` | `/api/check/mlbb-check` | `user_id`, `server_id` |
| **Bigo Live Diamonds** | `bigo` | `/api/check/game-check` | `code=bigo`, `characterId` |
| **Likee** | `likee` | `/api/check/game-check` | `code=likee`, `characterId` |
| **Poppo Live** | `poppolive` | `/api/check/game-check` | `code=poppolive`, `characterId` |
| **IMO** | `imo` | `/api/check/game-check` | `code=imo`, `characterId` |
| **Telegram** | `telegram` | `/api/check/game-check` | `code=telegram`, `characterId` |
| **8 Ball Pool** | `8_ball_pool` | `/api/check/game-check` | `code=8_ball_pool`, `characterId` |
| **Roblox** | `roblox` | `/api/check/game-check` | `code=roblox`, `characterId` |
| **Genshin Impact (Unrestricted)** | `genshin_un` | `/api/check/game-check` | `code=genshin_un`, `characterId`, `server_code` (`os_euro`) |
| **Gift Cards (UAE/Global)** | via `/api/v.1/giftcards` | None (`requiresUserId: false`) | Filter for `AE` / `GLOBAL` / `MENA` |

### Blocklist (Do NOT Enable for Syria/MENA Storefront)
- `bgmi_instant` — India-only PUBG variant (incompatible with Global PUBG accounts).
- `codm_sgmy` — Garena Singapore/Malaysia only (incompatible with Activision Global CODM).
- `valorant_*`, `wild_rift_*`, `league_of_legends_*`, `eafcmobile_*` — SEA-only regions on ALU.

---

## 8. Exact Integration Blueprint for `telegram-shop-bot` (`phase8-FIXED4`)

Follow the repository's existing conventions (`docs/AGENT_CONTEXT.md`, `ADR-0014`, `CORE-020`, `VULN-6.13`) strictly:

### 8.1 Database Migration (`ops/db/migrations/0005_aluu_provider.sql` + `.down.sql`)
Per **ADR-0014**, the custom SQL runner (`ops/db/migrate.py`) wraps each migration in a transaction — **do NOT include `BEGIN;` or `COMMIT;`**.
- Add columns to `products`:
  - `provider_code VARCHAR(32) NULL` (e.g. `'aluu'`, `NULL` for manual/inventory)
  - `external_game_code VARCHAR(64) NULL` (e.g. `'pubgm'`, `'freefire_me'`)
  - `external_denom VARCHAR(64) NULL` (exact ALU `Pack` string)
  - `requires_server_id BOOLEAN NOT NULL DEFAULT FALSE`
- Add columns to `orders`:
  - `server_id VARCHAR(64) NULL`
  - `provider_code VARCHAR(32) NULL`
  - `provider_order_id VARCHAR(128) NULL` (ALU `reference` / `provider_order_id`)
  - `partner_order_id VARCHAR(64) UNIQUE NULL` (e.g. `ORD-{order.id}`)
  - Add partial index on `orders(status, provider_code)` where `status = 'IN_PROGRESS'` for fast batch polling.
- Mirror all new columns in `database/models.py` (`Product` and `Order`).

### 8.2 Provider Layer (`services/providers/`)
Create a clean Multi-Provider Adapter structure so future providers (SMM v2, MegaCenter, SMS OTP, Dhru GSM) plug into the exact same interface:
- `services/providers/base.py`: Abstract `BaseProvider` (`get_balance`, `check_player`, `create_order`, `check_status_batch`).
- `services/providers/aluu.py`: `AluuProvider(BaseProvider)` using `httpx.AsyncClient(base_url="https://aluu.in", timeout=30.0)` with `x-api-key` header (and optional HMAC request signing if `ALU_IP_FREE_MODE=true`).
- Store `ALU_API_KEY`, `ALU_SECRET_KEY`, `ALU_WEBHOOK_URL` in `config/settings.py` (and `env.customer.example`). Support optional DB-encrypted override via `utils/security.py` Fernet.

### 8.3 Critical Financial Atomicity & Lock Ordering (`CORE-020`)
**NEVER call ALU HTTP endpoints inside `OrderCreationService.execute_purchase()`'s `async with db_manager.get_session()` block.** Holding PostgreSQL `SELECT ... FOR UPDATE` locks during external network calls causes deadlocks and connection pool exhaustion.
Instead, use a **2-phase execution flow**:
1. **Before Checkout (Optional Name Check):** In the product purchase handler, when the user enters `player_id` (and `server_id` if `product.requires_server_id`), call `aluu.check_player(...)` and show the verified in-game nickname to the user for confirmation before charging.
2. **Phase A — Atomic DB Commit (`execute_purchase`):** Deduct user balance, create `Order` with `execution_type="API"`, `status=OrderStatus.IN_PROGRESS`, `partner_order_id=f"ORD-{order.id}"`, and **commit & close the DB session**.
3. **Phase B — External API Dispatch (After Commit):** Call `aluu.create_order(...)` outside any DB transaction:
   - If ALU returns `status == "successful"` immediately → update order to `COMPLETED` (save `voucher_codes` to `delivery_data` if present) and notify user.
   - If ALU returns `status == "pending"` → save `provider_order_id` (`reference`) and wait for webhook / batch poller.
   - If ALU returns `400/402/404` or `status in ("error", "cancelled")` → atomically mark order `REFUNDED` and call `wallet_service.update_balance(target_uid=order.user_id, delta_cents=+order.price_usd, log_type="REFUND", reason=...)`, then notify user and admin.
   - If network timeout / `5xx` occurs → leave order `IN_PROGRESS` so the `APScheduler` watchdog reconciles it safely using the same `partner_order_id`.

### 8.4 Webhook Receiver & Watchdog Reconciliation
- **Webhook Route (`monitoring/health.py`):** Register `POST /webhook/aluu` on the existing `aiohttp` app (keep `/webhook/aluu` outside `_auth_middleware`'s `X-Health-API-Key` check, and instead enforce `X-Webhook-Timestamp` + `X-Webhook-Signature` HMAC-SHA256 verification directly inside the handler). Always return `200 {"success": true}` within 10 seconds.
- **Fallback Batch Poller (`scheduler/watchdog_jobs.py`):** Every 60 seconds, fetch all `Order` rows with `status == OrderStatus.IN_PROGRESS` and `provider_code == "aluu"` (in chunks of 50), call `POST /api/v.1/status/batch`, and finalize any `successful` (deliver + notify) or `error`/`cancelled` (auto-refund + notify) orders.

### 8.5 Verification Gates Before Merging
Run the repository's mandatory gates after implementing:
1. `ruff check .` (zero lint errors)
2. `pytest` (add unit tests mocking `httpx` for `AluuProvider`: Name Check 200-invalid gotcha, `409` duplicate `partner_orderid`, HMAC webhook verification + replay rejection, and auto-refund on `error`/`cancelled`)
3. `python3 ops/db/migrate.py up` + `python3 ops/db/migrate_verify.py`
4. `bash ops/verify_portability.sh` (ensure any new `ALU_*` env vars are documented in `env.customer.example` so gate R13 stays green).
