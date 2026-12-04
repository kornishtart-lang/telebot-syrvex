# CI Staging Runbook — GitHub Actions as the pre-launch test bed

**Scope:** [V4 Phase F / ADR-0021] The owner has no local Docker and no
server — GitHub Actions runs the REAL subsystem stack (postgres, redis,
backup sidecar + rclone → MinIO, postgres-exporter, prometheus, grafana,
node-exporter) and the full backup chain end-to-end on every push/PR to
`main`/`develop`, weekly (Sunday 03:00 UTC), and on demand.

**Files that make this work:**

| File | Role |
|---|---|
| `.github/workflows/staging.yml` | the workflow (subsystem · soak · smoke-gate · live-bot-smoke) |
| `docker-compose.ci.yml` | the CI override (`ci_bot-*`, bot EXCLUDED, MinIO added, only MinIO's loopback port published) |
| `docker-compose.ci-smoke.yml` | the live-bot-smoke isolation (`ci_smoke-*`, bot + db + redis only, zero ports) |
| `ops/ci/render_ci_env.sh` | per-run throwaway `.env` (600) — no real secrets, ever |
| `ops/ci/ci_bootstrap.sh` | monitor role · MinIO bucket · ephemeral in-container GPG keypair |
| `ops/ci/staging_run.sh` | the 10-step assert chain (hard-fails; `==>` step markers) |
| `ops/ci/soak_run.sh` | the soak loop (drift ≤ 10 %, 3 log checkpoints) |
| `ops/ci/assert_ci_merge.py` | the compose-merge contract check (gate F-2) |
| `ops/ci/harness/` | the agent-side fake-docker harness (gate F-3) |

---

## [OPERATOR] First run (closes gate F-5 — R14)

1. **Create a PRIVATE GitHub repository** (the code must not be public).
2. **Push the branch** (from the Phase-F tree):

   ```bash
   git remote add origin git@github.com:<you>/<repo>.git
   git push -u origin v4.0/phase-f --tags
   ```

   (Push the tag `pre-phase-f` too — it is the rollback point.)

3. **Optional — live bot smoke.** Create a *test* bot via @BotFather (never a
   production token) and set TWO repository secrets
   (*Settings → Secrets and variables → Actions*):

   - `TELEGRAM_TEST_TOKEN` — the test bot token
   - `TELEGRAM_TEST_ADMIN_ID` — your numeric Telegram ID (the bot's ADMIN_IDS)

   Without these the `live-bot-smoke` job simply skips (by design); the
   `subsystem` job is the authoritative gate.

4. **Run the workflow.** It fires automatically on push to `main`/`develop`;
   for the FIRST evidence run use a manual dispatch:
   *Actions → staging → Run workflow* (leave `soak_minutes` at 50, or run a
   second dispatch with a short value if you only want the soak path).
   To get the push trigger without merging, the branch must match
   `main`/`develop` — otherwise use **Run workflow** on the branch.

5. **Paste the run URL** back to the agent (e.g.
   `https://github.com/<you>/<repo>/actions/runs/<id>`). The agent then reads
   the log and verifies every gate line: green conclusion, the ten `==>`
   markers, the injection refusals, `targets.cloud == ok`, artifacts
   uploaded. Only after that verification is the `phase-f-done` tag created
   (R-F4: the agent never tags on its own local green alone).

### Reading a run

- The `subsystem` job must show, in order: `==> manual backup (trigger
  protocol)` … `==> log scan (zero unresolved ERROR)` and finish with
  **`STAGING RUN: ALL 10 STEPS GREEN`**.
- Any red step prints a `STAGING-FAIL [<step>]: …` line — that is the exact
  assert that fired (R-F3). Paste the failing step + the ~30 lines around it
  for the agent.
- Artifacts: `staging-subsystem-state` (backup/drill/cloud/restore state
  JSONs + compose logs, 7-day retention) — download them for the agent if
  the run is red.
- **If the run reveals environment-specific issues:** the fixes land on
  `v4.0/phase-f` and the run repeats — the tag waits for a green run.

### Token hygiene (R-F1)

The workflow never needs a real GPG key or cloud credentials: the GPG
keypair is generated inside the ephemeral sidecar (`ci_gnupg` volume,
destroyed by `down -v`), MinIO credentials are generated per run, and
`TELEGRAM_TEST_TOKEN` exists only in the optional smoke job — masked from
its first step, never echoed, never in artifacts or the summary.

## The weekly soak

`schedule: Sun 03:00 UTC` (runs against the default branch) — bring-up +
one real backup + ~50 min loop: 5 memory samples of `ci_bot-backup` and
`ci_bot-db2`, drift ≤ 10 % after a 120 s warm-up, log scans at 3
checkpoints. A manual dispatch with `soak_minutes` overrides the window.
The **24 h soak remains a Phase-G (real VPS) gate** — this is the treadmill
between releases.

## Local/agent-side verification (no docker needed)

```bash
python3 ops/ci/assert_ci_merge.py --files docker-compose.yml docker-compose.ci.yml --expect ci
actionlint .github/workflows/staging.yml
bash ops/ci/harness/run_harness.sh          # 20/20: clean green + planted failures
python -m pytest tests/test_phase_f2_staging_gates.py tests/test_phase_f2_staging_harness.py
```
