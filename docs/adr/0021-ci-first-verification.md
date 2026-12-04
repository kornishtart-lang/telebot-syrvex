# ADR-0021: CI-First Verification (GitHub Actions as the pre-launch test bed)

**Status:** Accepted (Phase F, PLAN_V4) · **Date:** 2026-11-02
**Supersedes:** the never-executed hardware-staging tail of PLAN_V3 Phases F/G
(absorbed here; real-VPS verification moves to PLAN_V4 Phase G).
**Context:** V-8 + V-9 (no full-stack proof path without a server; CI never
ran the sidecar / a real backup / a drill / retention / failure injections).

## Decision

GitHub Actions becomes the **authoritative pre-launch evidence source**
(PLAN_V4 R14): the owner has no local Docker and no server today, so the
subsystem stack (postgres, redis, backup sidecar + rclone → MinIO,
postgres-exporter, prometheus, grafana, node-exporter) is brought up from
`docker-compose.yml` + `docker-compose.ci.yml` **as compose services on one
network — no GitHub `services:` block** — and driven through the full backup
chain end-to-end (seeded backup → cloud upload → drill local → drill from
cloud → retention purge → failure injections → prometheus scrape assert →
guarded restore → log scan).

Owner decisions recorded here (do not relitigate):

1. **The bot container is EXCLUDED from the main staging job.** A fake-token
   bot polls Telegram forever and poisons the log-scan gate. Bot logic is
   covered by the test battery plus the optional secret-gated
   `live-bot-smoke` job. The exclusion uses compose profiles
   (`bot: profiles: ["disabled"]`), so the merged config shows no bot
   service and zero `telegram_shop_*` names.
2. **MinIO is the S3 stand-in** for the rclone remote (same S3 API as the
   production R2/B2/AWS targets; RELEASE-pinned image, throwaway
   credentials, loopback-only published port — the only published port in
   the whole merge).
3. **The 24 h soak stays a real-VPS gate** (Phase G). CI soaks ~50 min on
   the weekly schedule + manual dispatch: 5 memory samples of the sidecar
   and db, drift ≤ 10 % after warm-up, log scans at 3 checkpoints.
4. **Secrets are ephemeral by construction (R-F1):** the GPG backup keypair
   is generated inside the sidecar into the throwaway `ci_gnupg` volume
   (never a host bind, destroyed by `down -v`); postgres/MinIO/Grafana
   credentials are generated per-run by `ops/ci/render_ci_env.sh`; the only
   real secret — `TELEGRAM_TEST_TOKEN` — exists solely in the optional
   smoke job, is masked from its first step, and never appears in logs,
   artifacts, or the runner summary.

## Consequences

- A metrics bridge (`ops/ci/metrics_bridge.py`, compose service `metrics`
  with the network alias `bot`) re-exports the REAL backup-state gauges via
  `monitoring/backup_metrics.render_backup_metrics()` so the UNCHANGED
  `monitoring/prometheus.yml` `telegram_bot` job keeps working without the
  bot. It is CI-only, unauthenticated-by-design (secret-free gauges on a
  throwaway network), and must never run in production.
- A one-shot app-image helper (`db-init`) provides the boot path
  (`database.manager.init_db`) and the seeder inside the network — it never
  runs `main.py`, so the no-polling-noise rationale holds.
- Local agent-side proof remains: static gates + the fake-docker harness
  (`ops/ci/harness/`) — every planted failure must non-zero the chain
  (R-F3). The FIRST real GitHub run is `[OPERATOR]` (R14): the operator
  pushes, pastes the run URL; the agent verifies every gate line from the
  log; only then does the `phase-f-done` tag exist.
- The trigger protocol, backup chain, and R11 invariants are unchanged; the
  CI-only deviations (tier=daily on the first triggered backup so the drill
  guards have their input; `RESTORE_RATE_LIMIT_MINUTES=0` so two restore
  variants may run back-to-back) are documented in
  `docs/phases/V4_EXECUTION_LOG.md` §Phase F.
