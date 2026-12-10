# ADR-0016: No Alertmanager — alert delivery via bot watchdog + Grafana

- **Status**: Accepted (2026-10-31, Phase D / PLAN_V3 §Step D.4)
- **Context**: PLAN_V3 Phase D needs "backup failures visible" (G-8) and
  Postgres observability (G-11–G-13) *with alerting*, on a single-VPS
  docker-compose stack that already runs: bot, db2, redis2, node-exporter,
  prometheus, grafana, backup sidecar (Phase C), postgres-exporter (Phase D).
- **Decision**: we do **not** add an Alertmanager container. Alert
  *delivery to humans* is the **bot watchdog**
  (`scheduler/watchdog_jobs.py`, every 15 min): it turns stale backups
  (>25 h), stale restore drills (>8 d) and pool saturation (>90 %) into
  admin Telegram messages with 6-hour dedup and one-shot recovery notices.
  Prometheus alerting rules (`monitoring/prometheus-rules.yml`:
  `BackupStale`, `DrillStale`, `DBDown`, `PoolSaturated`, `InstanceDown`)
  still exist — for the Prometheus/Grafana *surface* (alert state visible
  in the UI and on dashboards), not for delivery.
- **Rationale**:
  1. The Telegram admin channel is already the project's alerting spine
     (`notify_admins`, priorities, retries, escalation to LOG_CHANNEL) —
     Alertmanager's email/pager plumbing would duplicate it.
  2. The watchdog speaks the SAME thresholds as the dashboards and the
     `/metrics` gauges (Phase C state registry) — one source of truth,
     observable in-band (a dead sidecar shows up as a stale gauge AND an
     admin message from the still-alive bot).
  3. One more stateful container (Alertmanager needs its own routing,
     silences, persistence) costs more ops surface than it returns on a
     single VPS with two human admins.
  4. Alert rules remain cheap to keep in Prometheus: rules-as-dashboards
     (`ALERTS{alertstate="firing"}`) give a visual firing board at zero
     extra containers.
- **Consequences**:
  - Alert delivery depends on **bot uptime** for the watchdog path (the
    Prometheus UI still shows alert state when the bot is down — that is
    exactly the split: delivery via bot, state via Prometheus).
  - The watchdog must stay observe-only (R-D3): it reads state files and
    pool stats, sends messages — it never executes backups (ADR-0017).
  - Prometheus rules and the watchdog thresholds are deliberately kept in
    sync (25 h / 192 h / 0.9) — a change in one must touch the other
    (both are Phase-F soak checklist entries).
- **Revisit trigger**: alert *routing* rules multiply — e.g. per-severity
  destinations, on-call rotations, escalation chains, or a third-party
  bridge (PagerDuty/OpsGenie). At that point introduce Alertmanager and
  demote the watchdog to a state reader.
