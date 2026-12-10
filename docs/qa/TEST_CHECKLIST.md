# QA — Functional Test Checklist (Staging)

> **Living template** — Phase 10.8 (§10.8.1): one row per functional check.
> Run it against the staging bot built with `docs/qa/SETUP_TEST_BOT.md`.
> **Gate: 12/12 — a single Fail blocks Phase 10.8 exit** (no partial passes).
>
> ✅ **2026-10-30 reconciliation (Phase 10.8 entry):** `PROMPT_PHASE_10.8.md`
> IS now attached — its §10.8.1 table is the **binding** 12-check list and the
> Phase-10.8 table below was reconciled to it row-for-row (this resolved the
> "reconstruct from the live v2.0 feature set" note from Phase 10.6). The four
> 10.6-reconstructed rows that the contract does NOT include were moved — not
> dropped — to the "supplementary coverage" section below the gate.
> Executor split per the contract's [OPERATOR] protocol: **checks 1–8, 10, 12**
> are executed by the [OPERATOR] (Telegram + one SQL query each; the agent
> wrote the exact SQL/commands and verifies the pasted evidence itself);
> **checks 9 and 11** are agent-driven (scheduler invocation path / crafted
> callback via test) with the operator only observing.

---

## Phase 10.7 — boot verification (rows 1–4, gate G-N)

> Added in Phase 10.7: PROMPT_PHASE_10.7 defines ITS OWN rows 1–4 (boot · `/start`
> renders · language switch · health endpoint) and requires them filled with
> evidence (timestamps, log excerpts) as exit gate G-N. They are recorded here,
> ABOVE the Phase 10.8 gate, so the two row-numberings never get confused:
> **10.7 rows 1–4 = this section; 10.8 rows 1–12 = the table below.**
> Bring-up procedure: `bringup/OPERATOR_RUNBOOK.md` (isolation contract §10.7.1
> enforced by `bringup/verify_bringup.sh --preflight` BEFORE `up -d`).
> Evidence is produced by `bringup/verify_bringup.sh` (default / `--sql` /
> `--after-soak`) — paste its timestamped output blocks; screenshots for the
> Telegram-side rows.

| # | Check | Steps | Expected | Evidence (timestamp / log excerpt / SQL / screenshot) | Pass/Fail |
|---|---|---|---|---|---|
| 1 | Boot | Step 7 of the runbook (`docker compose -f docker-compose.yml -f docker-compose.test-bot.yml -p test_bot up -d --build`), then `bash bringup/verify_bringup.sh` | all `test_bot-*` containers Up; `test_bot-bot`, `test_bot-db2`, `test_bot-redis2` `(healthy)`; single-instance lock acquired (one `[LOCK] Acquired` log line); scheduler started | ___ [OPERATOR-PENDING] | ___ |
| 2 | `/start` renders | from the TEST account, send `/start` to the new test bot; then `bash bringup/verify_bringup.sh --sql` | Arabic welcome + main keyboard; `users` row created with `language='ar'` for the test telegram_id | ___ [OPERATOR-PENDING] | ___ |
| 3 | Language switch | press the language button → choose English → `/start` again; re-run `--sql` | all UI strings switch to English; `users.language='en'` persisted for the same telegram_id | ___ [OPERATOR-PENDING] | ___ |
| 4 | Health endpoint | `bash bringup/verify_bringup.sh --after-soak` (≥15 min after boot) | `docker exec` probe of `http://127.0.0.1:8080/health` inside `test_bot-bot` → HTTP **200** `{"status": "ok"...}`; first-15-min log scan = **0** ERROR/traceback lines | ___ [OPERATOR-PENDING] | ___ |

**Phase 10.7 gate line (fill at 10.7 exit, after the [OPERATOR] run):**

```
Boot verification → 4/4 Pass | <n>/4 Pass — BLOCKED (see BLOCKER_REPORT.md)
```

**Isolation checklist (§10.7.1 — must be all ✅ BEFORE `up -d`; recorded per row in worklog):**

| Resource | Production | Test bot (required) | Observed |
|---|---|---|---|
| Bot token | prod token | NEW BotFather token `[OPERATOR]` | ___ |
| Postgres DB | `telegram_shop` volume | separate volume via `--project-name test_bot` (`test_bot_postgres_data`, `POSTGRES_DB=telegram_shop_staging`) | ___ |
| Redis | index 0 | index 1 (`REDIS_DB=1`; separate `test_bot_redis2` instance + `test_bot_redis_data` volume) | ___ |
| Containers | `telegram_shop_*` | `test_bot-*` via `docker-compose.test-bot.yml` override (base file hardcodes prod names — `--project-name` alone cannot re-prefix `container_name`) | ___ |
| `ENCRYPTION_KEYS` | prod key | **SAME key as prod — REQUIRED** so restored PII (encrypted phone etc.) stays decryptable (the one explicitly-allowed shared resource) | ___ |
| Channels | prod log channel | throwaway channel `[OPERATOR]` | ___ |

---

## Phase 10.8 — functional gate (12 rows, contract-verbatim)

> Source of truth: PROMPT_PHASE_10.8 §10.8.1 table. Rows 5, 9, 11 are the
> **verdict checks**. Rows 6, 7, 10 need SQL (exact query in the Steps column —
> **DEV-10.8-A**: the contract's example query for check 6 reads
> `SELECT id, user_id, amount, …`; the live schema column is `amount_cents`
> (`database/models.py :: PendingDeposit`), so the query below uses the real
> column — intent unchanged, query made executable).
> All SQL runs as (values never echoed with the token):
> `docker exec test_bot-db2 psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c '<QUERY>'`
> (with `.env` sourced, per `bringup/OPERATOR_RUNBOOK.md` Step 6's sanity check).
> **Ordering note:** run row 12 (restart) LAST — its restart resets the 24-hour
> clock to zero (the soak window starts from it).

| # | Check | Steps (exact — [OPERATOR] unless marked agent) | Expected | Evidence (screenshot / log line / SQL output) | Pass/Fail |
|---|---|---|---|---|---|
| 1 | `/start` | fresh test user sends `/start`; then scan logs: `docker logs test_bot-bot --since 5m 2>&1 \| grep -icE "traceback\|error"` and SQL: `SELECT telegram_id, language, created_at FROM users ORDER BY created_at DESC LIMIT 3;` | main menu renders **in the user's language** (Arabic default); user row created; **no traceback** in logs for the press | screenshot + log count + SQL row · ___ [OPERATOR-PENDING] | ___ |
| 2 | Language switch ar↔en | press the language button → choose English → `/start` again → switch back to Arabic → `/start` again; SQL as row 1 | UI strings change **and persist across /start** in both directions; `users.language` follows ('en' then 'ar') | 2–3 screenshots + SQL rows · ___ [OPERATOR-PENDING] | ___ |
| 3 | Catalog browse | 🛒 Products → a category **with subcategories** → a subcategory → a product card | categories → subcategories → products render **with prices** (price card shows the product's price; player-ID prompt only where `requires_player_id` is true) | screenshots of the 3 levels · ___ [OPERATOR-PENDING] | ___ |
| 4 | Cart | add a product → add it again → edit quantity (e.g. → 3) → open the cart; SQL: `SELECT ci.id, ci.user_id, ci.product_id, ci.quantity, p.price_usd FROM cart_items ci JOIN products p ON p.id = ci.product_id WHERE ci.user_id = <TEST_TG_ID>;` | item added, quantity edits persist; **cart summary math correct**: line totals = `price_usd × quantity` (cents), grand total = Σ line totals | screenshot + SQL rows (quantity & math) · ___ [OPERATOR-PENDING] | ___ |
| 5 | **Admin panel has NO SMS/Proxy sections** *(verdict)* | admin account opens the admin panel (`/admin` or the admin button); screenshot the whole panel. Agent-side code-path evidence (already green in this tree): `tests/test_v5_complete.py` P60/P61 (no sms/proxy callbacks in any menu, any role) + `tests/test_phase10_8_verdict_checks.py :: test_check5_admin_menu_exact_live_sections` (exact live set) | menu shows **only live sections**: categories, products, orders, users, settings, broadcast, coupons, stats (+ 24h report, export users) — **no SMS section, no Proxy section** | screenshot · ___ [OPERATOR-PENDING] + agent test citation (15/15 green, battery 350 passed) | ___ |
| 6 | Wallet | open 💰 Wallet (balance displays — screenshot); submit a top-up request (e.g. $5 = 500 cents) with a payment method; SQL: `SELECT id, user_id, amount_cents, method_name, status, created_at FROM pending_deposits ORDER BY id DESC LIMIT 3;` | balance renders; top-up request creates a `pending_deposits` row: `user_id=<TEST_TG_ID>`, `amount_cents=500`, `status='PENDING'` (DEV-10.8-A: column is `amount_cents`, not the contract example's `amount`) | screenshot + SQL row · ___ [OPERATOR-PENDING] | ___ |
| 7 | Purchase flow | (prerequisite: sufficient balance — approve the row-6 deposit or top up via admin adjust) buy a product → order created → **admin approves** it; SQL: `SELECT id, user_id, product_id, price_usd, discount_amount, coupon_code, status FROM orders ORDER BY id DESC LIMIT 3;` + `SELECT id, user_id, amount, balance_before, balance_after, type, created_at FROM financial_logs ORDER BY id DESC LIMIT 5;` + `SELECT telegram_id, balance FROM users WHERE telegram_id = <TEST_TG_ID>;` | order row created; **wallet debited correctly (cents math)**: `balance_after − balance_before = −(price_usd − discount_amount)` exactly, `financial_logs.type='PURCHASE'` (or `CART_PURCHASE`) with matching amount; no rounding drift | screenshots + the 3 SQL outputs with the arithmetic check written out · ___ [OPERATOR-PENDING] | ___ |
| 8 | Coupons | admin creates a **%** coupon (e.g. `PERCENT` value `10`) and a **fixed** coupon (e.g. `FIXED` value `200` = $2); user applies each in the cart and checks out; SQL: `SELECT id, code, type, value, min_amount, max_uses, used_count, is_active FROM coupons ORDER BY id DESC LIMIT 5;` + the row-7 orders SQL | **discount exact** — PERCENT: `round_half_up(price × value / 100)` capped at the total; FIXED: `value` capped at the total (`services/coupon_service.calculate_discount`); `orders.coupon_code` recorded; `coupons.used_count` incremented | screenshots + SQL (coupon row + order rows with discount_amount vs formula) · ___ [OPERATOR-PENDING] | ___ |
| 9 | **Manual run of `reconcile_missing_referral_commissions_task`** *(verdict — agent-driven, operator observes)* | agent-authored command, run on the staging host (the same `docker exec` manual-run pattern `services/daily_report_service.py` documents): `docker exec test_bot-bot python -c "import asyncio; from scheduler.referral_jobs import reconcile_missing_referral_commissions_task; asyncio.run(reconcile_missing_referral_commissions_task(None)); print('RECONCILE MANUAL RUN OK')"` ; then `docker logs test_bot-bot --since 10m 2>&1 \| grep -i "Commission-Reconcile" \| tail -5`. Agent-side code-path evidence (green in this tree): `tests/test_phase10_8_verdict_checks.py :: TestCheck9_ManualRunOfReconcileTask` (registration binds the real callable, id `commission_reconcile_missing`, 5-min interval; a seeded missing commission is reconciled 500 = 5% × 10,000; idempotent; clean-DB no-op) | job runs via the scheduler path — **no ImportError/AttributeError**; exit prints `RECONCILE MANUAL RUN OK`; log shows the pass ran (`[Commission-Reconcile] …` line if anything was reconciled, silence + exit 0 otherwise) | exec output + log lines · ___ [OPERATOR-PENDING — staging] + agent test citation | ___ |
| 10 | Referral + admin stats | user B opens A's referral link `https://t.me/<test_bot_username>?start=ref_<A_TG_ID>` and starts (signup bonus); B makes a purchase (row-7 flow) → purchase commission for A; admin panel → 📊 stats; SQL: `SELECT rc.id, r.referrer_id, r.referred_id, rc.order_id, rc.amount, rc.commission_type, rc.is_clawed_back, rc.created_at FROM referral_commissions rc JOIN referrals r ON r.id = rc.referral_id ORDER BY rc.id DESC LIMIT 5;` | **referral credit lands** exactly once per qualifying action (`REFERRAL_SIGNUP_BONUS` + `REFERRAL_COMMISSION` rows; the `ux_referral_commissions_signup_bonus` unique index rejects duplicates); **stats page renders real numbers** consistent with the SQL (users, orders, revenue) | screenshots (B's start, A's credit notification, stats page) + SQL rows · ___ [OPERATOR-PENDING] | ___ |
| 11 | **Legacy button press → "service no longer available"** *(verdict — agent-driven, operator observes)* | agent-driven crafted callback via test (green in this tree): `tests/test_phase10_8_verdict_checks.py :: TestCheck11_LegacyButtonFriendlyRetirement` crafts real aiogram `CallbackQuery(data='sms_main' / 'proxy_main' / 'sms_ord:…')`, drives `handlers/legacy_buttons.handle_legacy_callback`, and asserts the friendly message + PUBLIC permission (no admin-perm rejection). Staging-side confirmation: any real press of an OLD sms/proxy button (or replay of the crafted callback) with `docker logs test_bot-bot --since 5m 2>&1 \| grep "Legacy button pressed"` | old callback data (e.g. `sms_main`) hits the Phase-6 catch-all handler → friendly **«⚠️ هذه الخدمة لم تعد متاحة»** message; log line `Legacy button pressed: callback_data='sms_main' …`; **no admin-perm rejection** (prefix is PUBLIC in `PREFIX_PERMISSION_MAP` — asserted by test) | agent test output (cited) + staging log line / screenshot · ___ [OPERATOR-PENDING — staging] | ___ |
| 12 | Restart resilience | LAST of the 12 — it resets the 24h clock. `bash bringup/verify_soak.sh --restart-check` (runs the corrected command — **DEV-10.8-B**: the contract's literal `docker compose --project-name test_bot restart` loads only the base file whose hardcoded `container_name: telegram_shop_*` would address PRODUCTION containers; the safe command is `docker compose -f docker-compose.yml -f docker-compose.test-bot.yml --project-name test_bot restart`, exactly what the collector runs) | bot re-boots; **re-acquires the singleton lock** (a fresh `[LOCK] Acquired single-instance lock (TTL=60s, …)` line in the post-restart logs); `/health` probe → **200**; the collector stamps T0 (24h clock start) | collector output block (restart timestamps + lock line + health 200) · ___ [OPERATOR-PENDING] | ___ |

**Gate G-O (fill at Phase 10.8 exit — 12/12 or BLOCKER_REPORT.md per R9):**

```
Test checklist → 12/12 Pass | <n>/12 Pass — BLOCKED (see BLOCKER_REPORT.md)
```

---

## Phase F — DB-subsystem gate (rows 13–18; combined gate F-2: 18/18)

> Added in Phase F (PLAN_V3 §Step F.4 / PROMPT_PHASE_F): six NEW checks
> covering the Phase C backup sidecar, Phase D observability and Phase E admin
> DB panel — the subsystems whose hardware proof was deferred from Phases C/D/E
> to staging. Rows 1–12 above stay INTACT and are re-run in the same phase
> (R-F2: any failure → fix → re-run ALL 18 from the top — no partial credit).
> Executor split: rows 13–18 are mostly agent-verified from the staging host
> (docker inspect / logs / SQL / HTTP — the exact commands are in each row);
> the [OPERATOR] participates where a human hand is required (admin panel
> presses, stopwatch) and pastes the evidence back. The scripted halves run
> via `bringup/verify_bringup.sh --db-subsystem` (checks 13–17) and the soak
> scanner `bringup/verify_soak.sh` (check 14 evidence + `[WATCHDOG]` counter
> for check 18's healthy-silent half).
> All state-file reads target the STAGING sidecar's `/backups` volume
> (never prod's): `docker exec test_bot-backup cat /backups/backup_state.json`.

| # | Check | Steps (exact — agent-run on the staging host unless marked [OPERATOR]) | Expected | Evidence (verbatim output / screenshot) | Pass/Fail |
|---|---|---|---|---|---|
| 13 | **Backup sidecar healthy** | `docker inspect --format '{{.State.Health.Status}}' test_bot-backup` ; `docker logs test_bot-backup 2>&1 \| grep -m1 "read crontab"` (supercronic's startup line proving the crontab loaded) ; `docker ps --filter name=test_bot-backup --format '{{.Names}}: {{.Status}}'` | `docker inspect` → **healthy** (compose healthcheck: crontab readable + supercronic process alive); log line `read crontab: /etc/cron.d/backup`-style entry present; status shows `Up … (healthy)` | `docker inspect` output + log line · ___ [OPERATOR-PENDING] | ___ |
| 14 | **Scheduled 02:00 UTC backup fired on its own** (checked during the 24 h soak, after the first 02:00 window) | `docker exec test_bot-backup cat /backups/backup_state.json` ; newest artifact: `docker exec test_bot-backup ls -lt /backups \| head -5` ; Telegram upload evidence: `docker logs test_bot-backup --since 2h 2>&1 \| grep -E "200|sendDocument"` | state JSON valid with `last_success` updated INSIDE the 02:00 window, `last_status:"ok"`, `"triggered_by":"schedule"` (NOT `admin:*`); tiered artifact `db_backup_…_daily.sql.gz.gpg` + `.sig` present and timestamped in the window; Telegram upload HTTP 200 in the sidecar log/history; **no plaintext** `.sql` residue | state JSON + `ls -lt` + log line · ___ [OPERATOR-PENDING] | ___ |
| 15 | **Restore drill green + scratch DB dropped** | `docker compose -f docker-compose.yml -f docker-compose.test-bot.yml --project-name test_bot exec backup /ops/backup/restore_drill.sh` (exit code recorded) ; then `docker exec test_bot-backup cat /backups/drill_state.json` ; `docker exec test_bot-db2 psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT 1 FROM pg_database WHERE datname='shopbot_drill';"` (with `.env` sourced) | script exits **0**; output contains the per-table **row-count table** (drill vs live counts); `drill_state.json` `"status":"ok"`-equivalent with fresh timestamp; `pg_database` query returns **0 rows** (scratch `shopbot_drill` dropped in ALL exit paths — cleanup trap); signature verified BEFORE decrypt in the output | drill output (row-count table) + state JSON + pg_database query result · ___ [OPERATOR-PENDING] | ___ |
| 16 | **Admin DB panel renders real data + Backup-now/Download E2E** | [OPERATOR] in Telegram as SUPER_ADMIN: admin panel → 🗄 Database → Status view (screenshot); → Backups view (screenshot); press **Backup now** → confirm; wait ≤ 90 s for the result card; press **Download** on the newest artifact. Agent verifies afterwards: `docker exec test_bot-backup cat /backup_cmds/trigger_done` ; `docker exec test_bot-backup cat /backups/backup_state.json` ; `docker exec test_bot-db2 psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT action, created_at FROM audit_logs ORDER BY id DESC LIMIT 3;"` | Status view shows REAL data: PG version, DB size, top tables, connections, **pool gauges**, latest migration + pending, drift line — no «غير متاح» on the primary lines; trigger_done ack `"status":"ok"`,`"tier":"manual"`,`"admin_id":<id>`; state JSON `"triggered_by":"admin:<id>"`, `"last_status":"ok"`, artifact + `.sig` present, **no plaintext**; Telegram upload 200 in state history; audit rows `db_backup_triggered` + `db_backup_downloaded`; the `.gpg` document arrives in the admin chat (≤ 50 MB) | screenshots (status/backups/result card/downloaded doc) + ack + state JSON + audit SQL · ___ [OPERATOR-PENDING] | ___ |
| 17 | **/metrics live + postgres-exporter target UP** | `docker exec test_bot-bot python -c "import urllib.request; r=urllib.request.urlopen('http://127.0.0.1:8080/metrics',timeout=5); print(r.read().decode())" \| grep -E "^db_pool_|^backup_"` (metrics endpoint is auth-protected — if a key is required use the in-container env pattern from verify_soak.sh --perf) ; `curl -s http://127.0.0.1:9090/api/v1/targets \| python3 -m json.tool \| grep -A3 postgres-exporter` (Prometheus is bound to 127.0.0.1 on the staging host) | `/metrics` contains **non-zero** `db_pool_size` / `db_pool_checked_out`-family gauges (real pool activity — the Phase D G-12 fix proven on hardware) AND live backup gauges (`backup_last_success_timestamp` > 0 after the first successful backup, `backup_artifact_size_bytes` > 0); Prometheus targets API shows the `postgres-exporter` job with `"health": "up"` | grep output (non-zero values visible) + targets JSON · ___ [OPERATOR-PENDING] | ___ |
| 18 | **Watchdog silent when healthy; fires + recovers on artificially aged state** | Healthy half (during soak): `docker logs test_bot-bot 2>&1 \| grep -c "\[WATCHDOG\]"` → **0**. Negative test (STAGING ONLY, never prod): (a) age the state — `docker exec test_bot-backup sh -c "sed -i 's/\"last_success\":\"[^"]*\"/\"last_success\":\"<now minus 30 h ISO>\"/' /backups/backup_state.json"` (a 2-line SQL-free edit on the staging volume); (b) wait ≤ 15 min (watchdog cadence 15 min): 🟠 alert arrives in the admin channel EXACTLY once; (c) verify dedup on the next cycle: second 15-min window passes with NO repeat alert (Redis TTL 6 h dedup); (d) restore the file (re-run Backup now, or `sed` the timestamp back); (e) within 15 min a 🟢 recovery notice arrives — once, never repeats | healthy stack → zero `[WATCHDOG]` lines in the whole soak; aged state → exactly ONE 🟠 «Backup stale» alert (age > 25 h) within 15 min, no repeat on the next cycle (dedup proven); restored state → exactly ONE 🟢 recovery notice within 15 min; no 🔴 escalation (30 h < 32 h critical threshold) | alert + recovery screenshots with timestamps + `grep -c "\[WATCHDOG\]"` output (0 while healthy; the alert lines visible only during the negative test) · ___ [OPERATOR-PENDING] | ___ |

**Gate F-2 (fill at Phase F exit — 18/18 or fix-and-restart per R-F2):**

```
Test checklist → 18/18 Pass (12 legacy + 6 DB-subsystem) | <n>/18 Pass — BLOCKED (see BLOCKER_REPORT.md)
```

---

## Supplementary coverage — 10.6-reconstructed rows NOT in the §10.8.1 contract

> Preserved from the Phase-10.6 reconstruction (nothing silently dropped).
> **Not part of the 12/12 gate** — run them if time permits on the same stack;
> a Fail here is a triage entry in `docs/qa/LOGS_REVIEW.md`, not a gate breach.

| # | Check | Steps | Expected | Evidence | Pass/Fail |
|---|---|---|---|---|---|
| S1 | Insufficient-balance guard | attempt a purchase with balance < price | purchase refused with a clear Arabic message; **no** order row, **no** balance change | screenshot + SQL count | ___ |
| S2 | Admin auth & product FSM | non-admin sends `/admin` → rejected; admin adds a product via the FSM (name, price, category) | only staff roles pass `auth`; FSM completes; product appears in the catalog at the exact price entered | screenshots (both sides) + SQL | ___ |
| S3 | Refund + commission clawback | admin refunds the check-7 purchase | wallet refunded, order `REFUNDED`, the check-10 commission clawed back exactly once (`is_clawed_back=true`, `COMMISSION_CLAWBACK` log) | SQL: order + wallet + commission rows | ___ |
| S4 | Audit-log immutability | from psql: `UPDATE audit_logs SET action='x';` and `DELETE FROM audit_logs;` | both REJECTED by the DB triggers (`ops/db/migrations/0001_auditing.sql`); `row_hash` chain still verifies | psql error output | ___ |

## Fill-in rules

- **Evidence is mandatory** — a row without screenshot / log line / SQL output is
  a Fail, not a pass "by eye".
- One row = one verdict: `Pass` or `Fail` (never "mostly").
- A Fail goes with a triage entry in `docs/qa/LOGS_REVIEW.md` (triage log) and,
  if it blocks the phase, a `BLOCKER_REPORT.md` per R9. **Phase F (R-F2): the
  re-run unit is ALL 18 rows** (12 legacy + 6 DB-subsystem) from the top — a
  fix on `v3.0/phase-f` never earns partial credit on the other rows.
- A restart for a fix **resets the 24-hour clock** — document every reset
  (the soak procedure was retired with the v3 runbooks — see `docs/history/README.md`).
- Re-run the full 12 rows after any fix that touches a checked flow — partial
  re-runs are not accepted for the gate.
- Gate summary lines (keep exactly one per gate, filled at exit): 10.7 boot
  `4/4` · 10.8 functional `12/12` · **Phase F combined `18/18`**:

```
Test checklist → 12/12 Pass | <n>/12 Pass — BLOCKED (see triage)        # 10.7/10.8 gates
Phase F combined → 18/18 Pass | <n>/18 Pass — BLOCKED (see triage)      # gate F-2 (R-F2)
```
