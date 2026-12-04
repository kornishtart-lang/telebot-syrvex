# QA — Logs Review (24h Staging Window)

> **Living template** — Phase 10.8 (§10.8.2): error/warning scan, scheduler
> cadence, memory trend, triage. Fill every table from the **staging** instance
> over the full 24-hour window before writing the verdict line.
>
> **Protocol (PROMPT_PHASE_10.8 §10.8.2):** error/warning scans at
> **+1h, +6h, +12h, +24h** — all four runs recorded below; memory trend as
> **6 samples, one every 4 hours**; every ERROR triaged (gate G-P); after the
> first 2 samples (warm-up) memory drift ≤10% (gate G-Q).
> **The 24-hour clock is real** — it starts when the stack is Up and the 12
> checks begin (check 12's restart is the clean T0); any later restart resets
> it to zero and every reset is documented.
>
> **DEV-10.8-C — container name:** the contract's example commands address
> `test_bot-bot-1` (Compose's default `<project>-<service>-<n>` naming).
> The staging stack ships `docker-compose.test-bot.yml` with **explicit**
> `container_name: test_bot-bot` (the Phase-10.7 isolation fix), so the real
> name is `test_bot-bot` — the commands below use it. Everything else is the
> contract's command verbatim. (`verify_soak.sh --logs-scan` runs them for you
> and saves `bringup/errs_<HH>.log` per scan.)

---

## 0. Soak window bookkeeping

| Event | Timestamp (UTC) | Note |
|---|---|---|
| 24h clock start (T0) — stack Up + 12 checks began | ___ | T0 stamped by `verify_soak.sh --restart-check` (check 12) |
| Reset #1 (reason: ___) | ___ | a restart = clock back to zero |
| Reset #2 (reason: ___) | ___ | |
| Window closed (+24h after the LAST T0) | ___ | |

## 1. Error / warning scans — the four mandated runs

Commands (each run; `--since` matches the interval since the last scan — the
contract's +1h form shown; use `--since 5h` / `--since 6h` / `--since 12h` /
`--since 24h` at the later stops as appropriate so nothing falls between scans):

```bash
docker logs test_bot-bot --since 1h 2>&1 | grep -iE "error|exception|traceback|critical" > errs_$(date +%H).log
# scheduler behavior: confirm each registered job fired at its cadence
docker logs test_bot-bot 2>&1 | grep -iE "scheduler|job" | tail -50
```

Scan results (fill ALL FOUR — one row per run; a blank row = the scan did not
happen = gate G-P not met):

| Run | Timestamp (UTC) | grep hits (error/exception/traceback/critical) | errs_<HH>.log saved? | All hits triaged below? |
|---|---|---|---|---|
| +1h | ___ | ___ | yes / no | yes / no |
| +6h | ___ | ___ | yes / no | yes / no |
| +12h | ___ | ___ | yes / no | yes / no |
| +24h | ___ | ___ | yes / no | yes / no |

Stack-side scans (db2 / redis2 must stay quiet too — run at +24h at minimum):

```bash
docker logs test_bot-db2 --since 24h 2>&1 | grep -iE "error|fatal" | tail -50
docker logs test_bot-redis2 --since 24h 2>&1 | grep -iE "warn|error" | tail -50
```

| Container | Hits (24h) | Triaged? |
|---|---|---|
| `test_bot-db2` | ___ | yes / no |
| `test_bot-redis2` | ___ | yes / no |

**Gate G-P: zero unresolved ERROR** — every one triaged: bug → fix + restart
(and the 24h clock resets); known-noise → documented in §4.

## 2. Scheduler cadence table

Expected intervals verified from the code (`scheduler/registration.py`,
`scheduler/referral_jobs.py`, `services/daily_report_service.py`,
`utils/lifecycle.py`: `LOCK_RENEWAL_SECONDS=15`, `LOCK_TTL_SECONDS=60`).
Verify the observed cadence from the +24h log timestamps — a job that silently
stops firing (or fires in bursts) is a finding, not noise.

| Job (log marker) | Expected interval | Expected marker / effect | Observed cadence (fill in) |
|---|---|---|---|
| instance-lock renewal (`[LOCK]` lines) | every 15 s (TTL 60 s) | lock stays held; `[FENCING] Rejected stale write` must NOT appear | ___ |
| `commission_reconcile_missing` | every 5 min | reconcile pass runs (`[Commission-Reconcile] …` only when something was reconciled — silence is normal on a clean DB), `max_instances=1` keeps single-flight | ___ |
| `daily_report` | daily at 08:00 UTC (11:00 Saudi) | report lands in the `ADMIN_REPORT_CHANNEL_ID` test channel | ___ |

## 3. Memory trend (6 samples × 4 h — gate G-Q)

One sample every 4 hours, same command each time (the contract's verbatim
command; `verify_soak.sh --mem-sample` runs it, stamps UTC time and appends to
`bringup/soak_mem_samples.log` so the six samples accumulate verifiably):

```bash
docker stats --no-stream --format "{{.Name}}: {{.MemUsage}}" | grep test_bot
```

**Warm-up rule (gate G-Q):** samples 1–2 are warm-up; the gate is drift ≤10%
across samples 3–6 **relative to sample 2** (end of warm-up):
`drift% = (sample_i − sample_2) / sample_2 × 100`. A monotonic climb across
all 6 samples = leak suspicion → triage row required regardless of the %.

| # | Timestamp (UTC) | bot container MEM USAGE / % | Drift % vs sample 2 |
|---|---|---|---|
| 1 (warm-up) | ___ | ___ | — |
| 2 (warm-up end — baseline) | ___ | ___ | — |
| 3 | ___ | ___ | ___ |
| 4 | ___ | ___ | ___ |
| 5 | ___ | ___ | ___ |
| 6 | ___ | ___ | ___ |

**Gate G-Q:** max |drift| samples 3–6 vs sample 2 = ___% → PASS (≤10%) / FAIL.

## 3b. [Phase F] DB-subsystem soak health (per scan stop — `verify_soak.sh --db-health`)

> PROMPT_PHASE_F STEP F.5: every scan stop also records the backup/drill state
> ages, the `[WATCHDOG]` counter and the scheduled-backup attribution. Thresholds
> are parity-locked with `scheduler/watchdog_jobs.py` (backup 🟠 > 25 h / 🔴 > 32 h;
> drill 🟡 > 192 h). Gate F-3 requires **0 `[WATCHDOG]` lines across the whole
> window** — the check-18 negative test is the ONLY sanctioned non-zero window,
> and it happens OUTSIDE the soak window or is documented as a reset.

| Stop | backup_state last_success age (h) | drill_state last_run age (h) | `[WATCHDOG]` lines (total) | triggered_by | plaintext residue |
|---|---|---|---|---|---|
| +1h | ___ | ___ | ___ (expect 0) | ___ | none / FOUND → triage |
| +6h | ___ | ___ | ___ (expect 0) | ___ (schedule after the first 02:00) | none / ___ |
| +12h | ___ | ___ | ___ (expect 0) | ___ | none / ___ |
| +24h | ___ | ___ | ___ (expect 0) | ___ | none / ___ |

Sidecar log scan (check 14's Telegram-upload evidence — at +24h at minimum):

```bash
docker logs test_bot-backup --since 24h 2>&1 | grep -E "HTTP 200|sendDocument" | tail -5
docker logs test_bot-backup --since 24h 2>&1 | grep -iE "error|fatal" | tail -10
```

| Container | Hits (24 h) | Triaged? |
|---|---|---|
| `test_bot-backup` | ___ | yes / no |

## 4. Triage log — every ERROR line gets a row

| ERROR line (abbreviated, timestamped) | Count | Root cause | Fix / justification for acceptance |
|---|---|---|---|
| ___ | ___ | ___ | ___ |
| ___ | ___ | ___ | ___ |
| ___ | ___ | ___ | ___ |

Acceptance rule: an ERROR is "resolved" only with a code/config fix verified by a
re-run; "justified" only with a written reason (e.g. an intentional fail-fast
probe during a health test). Silence is neither. A fix that restarts the bot
resets the 24h clock (§0).

## 5. Final verdict (keep exactly ONE line, filled at Phase 10.8 exit)

```
Log review → CLEAN | ISSUES RESOLVED | BLOCKED
```

- `CLEAN` — zero CRITICAL, zero untriaaged ERROR across all four scans.
- `ISSUES RESOLVED` — errors occurred, every triage row closed with a verified fix.
- `BLOCKED` — any CRITICAL or an unresolved triage row → `BLOCKER_REPORT.md` (R9).
