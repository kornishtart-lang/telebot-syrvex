# Runbook — PostgreSQL Monitoring User (Phase D / PLAN_V3 §Step D.1)

[OPERATOR] one-time provisioning of the read-only monitoring role used by the
`postgres-exporter` service (docker-compose.yml). The exporter connects as
**`bot_monitor`**, a login role granted **`pg_monitor` ONLY** (R-D1):

- it can read statistics views (`pg_stat_*`, `pg_statistic`, …) — that is what
  postgres_exporter v0.15.0 needs;
- it can NOT read application tables, can NOT write, can NOT create objects.

## 1. Create the role (once, on the live DB)

Run inside the `db2` container:

```bash
docker exec -it telegram_shop_db2 psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"
```

```sql
-- <generated> — substitute a strong generated password (see §2).
CREATE ROLE bot_monitor LOGIN PASSWORD '<generated>';
GRANT pg_monitor TO bot_monitor;
```

Nothing else. Do **not** grant `SELECT` on any application table, do **not**
add the role to `POSTGRES_USER`'s group, do **not** grant `pg_read_all_data`
(that would expose user rows — R-D1 violation).

## 2. Generate the password

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(24))"
```

Put the generated values in `.env` on the host (never in compose files, never
in dashboards JSON, never in git — the Grafana admin password keeps its
fail-fast `:?` pattern, and so do these):

```dotenv
PG_MONITOR_USER=bot_monitor
PG_MONITOR_PASSWORD=<the generated value>
```

`.env.example` documents both keys with an empty default. Compose passes them
to the exporter service **only** through the scoped `environment:` block
(`DATA_SOURCE_NAME=postgresql://…@db2:5432/…?sslmode=disable`) — the service
deliberately does **not** use `env_file`, so the credentials never leak into
the bot or sidecar containers.

## 3. Verify

After `docker compose up -d postgres-exporter`:

```bash
# exporter is up and answering on 9187
docker exec telegram_shop_pg_exporter wget -qO- http://localhost:9187/metrics | head -5
# Prometheus target page shows postgres-exporter UP
curl -s 'http://127.0.0.1:9090/api/v1/targets' | grep -o '"postgres-exporter[^"]*"\|"health":"[a-z]*"' | head
```

Prove least privilege (should fail with "permission denied"):

```bash
docker exec -it telegram_shop_db2 psql -U bot_monitor -d "$POSTGRES_DB" \
  -c 'SELECT count(*) FROM users;'
```

## 4. Rotating the password

1. `ALTER ROLE bot_monitor LOGIN PASSWORD '<new generated>';` in `psql`.
2. Update `PG_MONITOR_PASSWORD` in `.env`.
3. `docker compose up -d postgres-exporter` (recreates the container with the
   new `DATA_SOURCE_NAME`).

## 5. Notes

- `sslmode=disable` is intentional: the exporter talks to `db2` over the
  private compose bridge network (`shop_network`), never over the internet.
- The exporter's resource footprint is capped (128M / 0.25 CPU / 50 pids) —
  same convention as `node-exporter`.
- Prometheus scrape job name: `postgres-exporter` (monitoring/prometheus.yml),
  15 s interval inherited from the global default.
