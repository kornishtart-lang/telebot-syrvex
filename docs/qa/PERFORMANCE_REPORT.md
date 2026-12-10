# QA — Performance Report (Staging Baseline)

> **Living template** — Phase 10.8 (§10.8.3): measured staging numbers.
> Measure everything on the staging bot (built per `docs/qa/SETUP_TEST_BOT.md`),
> idle unless stated. Each row: value, measurement method, verdict vs baseline.
> Verdicts: `OK` (within baseline) · `DEGRADED` (worse — triage) · `N/A`.
>
> **v1.x baseline availability (INPUT-1, recurring):** `PLAN_V2.1.md` is not
> attached to any v2.1 phase run, and `BASELINE.md` (the repo's v1.x baseline
> record) contains dependency-resolution analysis only — **no v1.x `/start`
> latency, RAM, boot or log-volume numbers exist in this tree**. Per the
> contract ("compare against v1.x numbers **if available**") the comparison
> column is `N/A — no v1.x record` for this run, and **this run's measured
> values become the recorded baseline** for future phases. The contract's
> blocker rule stays armed: a >30% regression in `/start` latency or RAM
> **against any recorded baseline** → `BLOCKER_REPORT.md` (R9).
>
> `verify_soak.sh --perf` collects rows 2–5 automatically (never prints
> secrets); row 1 is the operator's stopwatch.

---

## 1. `/start` latency (5 samples, median)

From the **test account**, time the round-trip from tapping `/start` to the full
welcome message being rendered (Telegram client stopwatch or message-timestamp
delta). Take 5 samples ≥ 30 s apart; report the **median**, not the mean.

| Sample | 1 | 2 | 3 | 4 | 5 | Median |
|---|---|---|---|---|---|---|
| Latency (s) | ___ | ___ | ___ | ___ | ___ | ___ |

| Metric | Value | Method | Baseline | Verdict |
|---|---|---|---|---|
| `/start` median latency | ___ s | 5 samples, test account, message-timestamp delta / stopwatch | N/A — no v1.x record; **this run becomes the baseline** | ___ |

## 2. Idle RAM

| Metric | Value | Method | Baseline | Verdict |
|---|---|---|---|---|
| Bot container idle RAM | ___ MiB | `docker stats --no-stream --format "{{.Name}}: {{.MemUsage}}" \| grep test_bot` — read from the §LOGS_REVIEW memory samples (use sample 2+, post-warm-up, on an idle stack) | N/A — no v1.x record; **this run becomes the baseline** | ___ |
| Host free RAM during idle | ___ MiB | `free -m` on the staging host | N/A | ___ |

## 3. Boot-to-ready

"Ready" markers, in order of appearance in `docker logs test_bot-bot`
(`utils/lifecycle.py`, `main.py`): `[LOCK] Acquired single-instance lock (TTL=60s, …)`
→ `Scheduler started.`. Primary method = container start → first
`[LOCK] Acquired` line (both docker-timestamped). Cross-check (optional):
`/ready` answers DB+Redis OK with `X-Health-API-Key` (the key stays inside
the container env — `verify_soak.sh --perf` probes it without printing it).

| Metric | Value | Method | Baseline | Verdict |
|---|---|---|---|---|
| Boot-to-ready (cold, check-12 restart) | ___ s | `docker inspect --format '{{.State.StartedAt}}'` → first `[LOCK] Acquired` log timestamp (check 12's restart is the measured cold boot) | N/A — no v1.x record; **this run becomes the baseline** | ___ |
| Restart-to-ready (warm) | ___ s | same probe on a second `restart` (outside the soak window if used) | N/A | ___ |

## 4. Log volume

| Metric | Value | Method | Baseline | Verdict |
|---|---|---|---|---|
| Log volume / 24 h | ___ MB | `docker logs test_bot-bot 2>&1 \| wc -c` → bytes → MB (run at +24h; the collector prints both) | N/A — no v1.x record; **this run becomes the baseline** | ___ |

## 5. DB row counts (after the functional checklist run)

The contract's verbatim query (4 core tables):

```sql
SELECT 'users', count(*) FROM users
UNION ALL SELECT 'products', count(*) FROM products
UNION ALL SELECT 'orders', count(*) FROM orders
UNION ALL SELECT 'cart_items', count(*) FROM cart_items;
```

Fuller census (the 14 v2.0 tables — numbers must match what the 12 checklist
rows actually produced **plus the restored snapshot's seed rows**; a
mismatch vs the checklist actions means a flow wrote somewhere it should not
have — remember this DB was restored from a prod snapshot, so counts start
non-zero and the DELTA is what the checklist explains):

| Table | Count at T0 (post-restore) | Count at +24h | Delta consistent with checklist? |
|---|---|---|---|
| `users` | ___ | ___ | ___ |
| `categories` | ___ | ___ | ___ |
| `products` | ___ | ___ | ___ |
| `coupons` | ___ | ___ | ___ |
| `orders` | ___ | ___ | ___ |
| `financial_logs` | ___ | ___ | ___ |
| `audit_logs` | ___ | ___ | ___ |
| `cart_items` | ___ | ___ | ___ |
| `settings` | ___ | ___ | ___ |
| `pending_deposits` | ___ | ___ | ___ |
| `payment_methods` | ___ | ___ | ___ |
| `inventory_items` | ___ | ___ | ___ |
| `referrals` | ___ | ___ | ___ |
| `referral_commissions` | ___ | ___ | ___ |

## 5b. [Phase F] DB-subsystem performance (sidecar + drill)

> PROMPT_PHASE_F STEP F.5.5: capture alongside the §10.8.3 metrics; the same
> >30%-regression blocker rule applies against any recorded baseline.

| Metric | Value | Method | Baseline | Verdict |
|---|---|---|---|---|
| Backup sidecar idle RAM | ___ MiB | `docker stats --no-stream --format "{{.Name}}: {{.MemUsage}}" \| grep test_bot-backup` | N/A — first recorded baseline (Phase F) | ___ |
| Manual backup duration | ___ s | `drill_state.json` sibling: `backup_state.json` `duration_seconds` / result card | N/A | ___ |
| Drill duration | ___ s | `/backups/drill_state.json` `duration_seconds` (via `docker exec test_bot-backup cat`) | N/A — first recorded baseline (Phase F) | ___ |
| Scheduled backup artifact size | ___ KB | `ls -l /backups` newest `*_daily.sql.gz.gpg` | N/A | ___ |
| postgres-exporter scrape health | up / down | Prometheus `/api/v1/targets` (`verify_bringup.sh --db-subsystem` check 17b) | N/A | ___ |

## 6. Test-suite numbers (repo gate — re-run on the release tree)

Reference baseline (Phase 10.7 exit, re-confirmed at Phase 10.8 entry):
**335 passed · 5 skipped · 0 failed · coverage 38.05% ≥ 35%**.
Phase 10.8 entry re-run **with the new agent-driven verdict tests**
(`tests/test_phase10_8_verdict_checks.py`, 15 tests for checks 5/9/11) —
measured 2026-10-30 in the pinned toolchain (ruff 0.5.0, vulture 2.11,
Python 3.12.16, aiogram 3.7.0):

| Metric | Value | Method | Baseline | Verdict |
|---|---|---|---|---|
| Collected | 355 | `python -m pytest -q` on the release tree | 340 | +15 (the Phase-10.8 verdict tests) |
| Passed | **350** | `pytest -q` | 335 | +15, 0 failed |
| Skipped | 5 | `pytest -q` | 5 | unchanged |
| Failed | **0** | `pytest -q` | 0 (gate: 0) | OK |
| Coverage % | **39.67%** | `pytest -q` coverage line | 38.05% (gate ≥ 35%) | OK (↑) |
| ruff F401/F811/F841 | 0 findings | `ruff check . --select F401,F811,F841 --exclude .venv` | 0 | OK |
| vulture (prod, conf ≥80) | 0 | `vulture . --min-confidence 80 --exclude .venv \| grep -vE "^tests/" \| wc -l` | 0 | OK |

## 7. Summary verdict (fill at Phase 10.8 exit)

```
Performance → OK (all rows OK) | DEGRADED (list rows) | BLOCKED
```

- `OK` — every measured row within its baseline (or recorded as the first baseline).
- `BLOCKED` — >30% regression in `/start` latency or RAM vs a recorded
  baseline → `BLOCKER_REPORT.md` (R9).
