"""
tests/test_pg_observability.py — Phase D static gates for Postgres
observability (postgres-exporter, Prometheus rules, Grafana provisioning)
================================================================================
Per PROMPT_PHASE_D STEP D.1/D.4 (new file; nothing existing is weakened):

  * Compose static gates: the `postgres-exporter` service exists with the
    PINNED image v0.15.0 (R-D4), scoped env (PG_MONITOR_* interpolation, NO
    env_file — R-D1), healthy depends_on, resource limits (pids in the deploy block),
    no docker socket, and the docker-compose.test-bot.yml mirror.
  * Prometheus gates: scrape job `postgres-exporter` present; rule_files
    wired; the rules file parses and contains the five alert names
    (BackupStale, DrillStale, DBDown, PoolSaturated, InstanceDown).
  * Grafana gates: datasource + dashboard provider provisioning files parse;
    both dashboard JSONs parse and reference ONLY metric names from the
    R-D5 contract + standard postgres_exporter names (no secrets inside
    dashboard JSON — R-D1).
  * Docs/env gates: db-monitoring runbook [OPERATOR] SQL, .env.example
    documents PG_MONITOR_USER/PG_MONITOR_PASSWORD.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

try:  # PyYAML is a dev convenience, not a runtime dep — degrade to regex checks
    import yaml  # type: ignore

    _YAML_OK = True
except Exception:  # pragma: no cover
    _YAML_OK = False

REPO_ROOT = Path(__file__).resolve().parent.parent

# R-D5 — the metric-name contract shared by dashboards, watchdog, admin panel
# (Phase E) and QA scripts (Phase F). Do not rename mid-phase.
CONTRACT_METRIC_NAMES = {
    "db_pool_size",
    "db_pool_checked_out",
    "db_pool_overflow",
    "db_pool_invalid",
    "db_slow_queries_total",
    "db_last_slow_query_ms",
    "db_ready_query_seconds",
    "backup_last_success_timestamp",
    "backup_last_success_age_seconds",
    "backup_artifact_size_bytes",
    "backup_drill_last_success_timestamp",
    "backup_drill_last_success_age_seconds",
}

# Standard postgres_exporter v0.15.0 metric names the dashboards are allowed
# to reference (in addition to the R-D5 contract set above).
STANDARD_PG_METRICS = {
    "pg_stat_activity_count",
    "pg_settings_max_connections",
    "pg_stat_database_blks_hit",
    "pg_stat_database_blks_read",
    "pg_stat_database_xact_commit",
    "pg_stat_database_xact_rollback",
    "pg_stat_user_tables_n_dead_tup",
    "pg_stat_user_tables_n_live_tup",
    "pg_database_size_bytes",
    "instance:pg_database_size_bytes",
    "instance:pg_cache_hit_ratio",
    "instance:pg_connections_total",
    "up",
}

# Pre-existing bot /metrics names (predating Phase D — the R-D5 contract
# list names the Phase-D contract metrics; these siblings already existed
# in monitoring/pool_metrics.py and remain legitimately referenceable).
PRE_EXISTING_BOT_METRICS = {
    "db_pool_max_overflow",
    "db_pool_checked_in",
}

REQUIRED_ALERTS = {
    "BackupStale",
    "DrillStale",
    "DBDown",
    "PoolSaturated",
    "InstanceDown",
}

# PromQL tokens that are language keywords/functions, not metric names.
_PROMQL_KEYWORDS = {
    "by", "without", "on", "ignoring", "group_left", "group_right",
    "offset", "bool", "and", "or", "unless", "avg", "sum", "min",
    "max", "count", "rate", "irate", "increase", "time", "vector",
    "abs", "clamp_max", "clamp_min", "topk", "humanizeDuration",
    "humanizePercentage",
}


def _extract_metric_names(expr: str):
    """Extract metric-name candidates from a PromQL expression.

    Label-selector blocks ({job="…"}) and range selectors ([5m]) are
    stripped first: their contents are label names/values, never metric
    names. Tokens with digits (threshold constants like 90000) are skipped.
    """
    cleaned = re.sub(r"\{[^}]*\}", " ", expr)
    cleaned = re.sub(r"\[[^\]]*\]", " ", cleaned)
    # grouping/matching clauses: by (datname), without (...), on (...), …
    cleaned = re.sub(
        r"\b(?:by|without|on|ignoring|group_left|group_right)\s*\([^)]*\)",
        " ", cleaned)
    for token in re.findall(r"[a-zA-Z_][a-zA-Z0-9_:]*", cleaned):
        if token in _PROMQL_KEYWORDS:
            continue
        if any(ch.isdigit() for ch in token):
            continue
        yield token


def _dashboard_exprs(payload: dict):
    """Walk a parsed Grafana dashboard JSON and yield every panel target expr
    (structure-aware: no regex over escaped JSON strings)."""
    for panel in payload.get("panels", []):
        for target in panel.get("targets", []):
            expr = target.get("expr")
            if isinstance(expr, str) and expr.strip():
                yield expr


def _read(relpath: str) -> str:
    path = REPO_ROOT / relpath
    assert path.exists(), f"missing file: {relpath}"
    return path.read_text(encoding="utf-8")


def _load_yaml(relpath: str):
    text = _read(relpath)
    if _YAML_OK:
        return yaml.safe_load(text)
    pytest.skip("PyYAML not installed — regex gates below still cover the file")


# ══════════════════════════════════════════════════════════════════════════════
# Compose static gates (Step D.1)
# ══════════════════════════════════════════════════════════════════════════════

class TestExporterComposeGates:
    def _exporter_section(self) -> str:
        content = _read("docker-compose.yml")
        assert "postgres-exporter:" in content, (
            "Phase D: `postgres-exporter` service missing from compose"
        )
        # The service block runs from its header to the next top-level service.
        start = content.index("\n  postgres-exporter:")
        nxt = re.search(r"\n  [a-z][a-z0-9-]*:\s*\n", content[start + 1:])
        end = start + 1 + (nxt.start() if nxt else len(content))
        return content[start:end]

    def test_exporter_service_present(self):
        section = self._exporter_section()
        assert "image: prometheuscommunity/postgres-exporter:v0.15.0" in section, (
            "R-D4: exporter image must be pinned to v0.15.0 exactly"
        )

    def test_exporter_image_pinned_not_latest(self):
        section = self._exporter_section()
        image_lines = [ln.strip() for ln in section.splitlines()
                       if ln.strip().startswith("image:")]
        assert image_lines, "exporter service has no image: line"
        for line in image_lines:
            assert ":latest" not in line, (
                "R-D4/R-VULN-6.9: :latest is forbidden"
            )

    def test_exporter_scoped_env_not_env_file(self):
        """R-D1: credentials reach the exporter ONLY through the scoped env."""
        section = self._exporter_section()
        assert "env_file" not in section, (
            "R-D1 violation: exporter must not use env_file (scoped env only)"
        )
        assert "${PG_MONITOR_USER" in section
        assert "${PG_MONITOR_PASSWORD" in section
        assert "DATA_SOURCE_NAME=postgresql://" in section

    def test_exporter_no_hardcoded_credentials(self):
        """R-D1: no literals — only compose interpolation from .env."""
        section = self._exporter_section()
        # Any password literal after the ${...} interpolation would look like
        # PASSWORD:<something-not-a-var>. The contract pattern is
        # ${PG_MONITOR_PASSWORD:?...} — assert the interpolation form.
        assert re.search(
            r"\$\{PG_MONITOR_PASSWORD:\?[^}]*\}", section
        ), "PG_MONITOR_PASSWORD must use the fail-fast :? interpolation"

    def test_exporter_depends_on_db2_healthy(self):
        section = self._exporter_section()
        assert "db2:" in section and "service_healthy" in section

    def test_exporter_resource_limits_and_pids(self):
        """R-D4: limits + pids per house convention (one deploy block)."""
        section = self._exporter_section()
        assert "memory: 128M" in section
        assert "cpus: '0.25'" in section
        # [G0fix2] the pids cap lives inside deploy.resources.limits now — the
        # flat pids_limit form is banned (Docker Compose ≥ v5 rejects the mix)
        assert "pids: 50" in section
        assert "pids_limit" not in section

    def test_no_docker_socket_in_compose(self):
        content = _read("docker-compose.yml")
        assert "/var/run/docker.sock" not in content, (
            "R-D4/R12 violation: docker socket mounted in compose"
        )

    def test_test_bot_mirror_present(self):
        content = _read("docker-compose.test-bot.yml")
        assert "postgres-exporter:" in content, (
            "Step D.1.4: exporter must be mirrored into docker-compose.test-bot.yml"
        )
        assert "test_bot-pg_exporter" in content

    def test_compose_parses_as_yaml(self):
        _load_yaml("docker-compose.yml")


class TestPrometheusGates:
    def test_scrape_job_present(self):
        content = _read("monitoring/prometheus.yml")
        assert "postgres-exporter" in content, (
            "Step D.1.2: scrape job postgres-exporter missing"
        )
        assert "postgres-exporter:9187" in content

    def test_rule_files_wired(self):
        content = _read("monitoring/prometheus.yml")
        assert "rule_files:" in content, "Step D.4.4: rule_files not wired"
        assert "prometheus-rules.yml" in content

    def test_prometheus_yml_parses(self):
        data = _load_yaml("monitoring/prometheus.yml")
        jobs = [job["job_name"] for job in data["scrape_configs"]]
        assert "postgres-exporter" in jobs
        # rule_files list must point at the mounted rules file
        rules = data.get("rule_files") or []
        assert any("prometheus-rules.yml" in str(r) for r in rules)

    def test_rules_mounted_read_only_in_compose(self):
        content = _read("docker-compose.yml")
        assert "prometheus-rules.yml:/etc/prometheus/prometheus-rules.yml:ro" in content


# ══════════════════════════════════════════════════════════════════════════════
# Prometheus rules gates (Step D.4)
# ══════════════════════════════════════════════════════════════════════════════

class TestPrometheusRulesGates:
    def test_rules_file_parses(self):
        data = _load_yaml("monitoring/prometheus-rules.yml")
        assert isinstance(data.get("groups"), list) and data["groups"], (
            "rules file must contain at least one group"
        )

    def test_all_five_alerts_present(self):
        data = _load_yaml("monitoring/prometheus-rules.yml")
        alert_names = set()
        for group in data["groups"]:
            for rule in group.get("rules", []):
                if "alert" in rule:
                    alert_names.add(rule["alert"])
        missing = REQUIRED_ALERTS - alert_names
        assert not missing, f"missing alert rules: {sorted(missing)}"

    def test_alerts_have_expr_for_and_labels(self):
        data = _load_yaml("monitoring/prometheus-rules.yml")
        for group in data["groups"]:
            for rule in group.get("rules", []):
                if "alert" in rule:
                    assert rule.get("expr"), f"alert {rule['alert']} has no expr"
                    assert rule.get("for"), f"alert {rule['alert']} has no `for`"
                    assert rule.get("labels"), f"alert {rule['alert']} has no labels"

    def test_recording_rules_present(self):
        data = _load_yaml("monitoring/prometheus-rules.yml")
        record_names = set()
        for group in data["groups"]:
            for rule in group.get("rules", []):
                if "record" in rule:
                    record_names.add(rule["record"])
        assert record_names, "Step D.4.4: a few recording rules are required"

    def test_alerts_reference_contract_or_standard_metrics(self):
        """Every metric referenced by an alert expr must be known (R-D5 +
        standard postgres_exporter/up names) — keeps expressions honest."""
        data = _load_yaml("monitoring/prometheus-rules.yml")
        allowed = (CONTRACT_METRIC_NAMES | STANDARD_PG_METRICS
                   | PRE_EXISTING_BOT_METRICS)
        for group in data["groups"]:
            for rule in group.get("rules", []):
                expr = str(rule.get("expr", rule.get("record", "")))
                for name in _extract_metric_names(expr):
                    assert name in allowed, (
                        f"rule references unknown metric '{name}' "
                        f"(not in R-D5 contract nor standard pg names)"
                    )


# ══════════════════════════════════════════════════════════════════════════════
# Grafana provisioning + dashboards gates (Step D.4)
# ══════════════════════════════════════════════════════════════════════════════

class TestGrafanaProvisioningGates:
    def test_datasource_provisioning_parses(self):
        data = _load_yaml(
            "monitoring/grafana/provisioning/datasources/prometheus.yml")
        assert data.get("apiVersion") == 1
        assert any(
            d.get("type") == "prometheus" and "prometheus:9090" in d.get("url", "")
            for d in data["datasources"]
        ), "datasource must point at http://prometheus:9090"

    def test_dashboard_provider_parses(self):
        data = _load_yaml(
            "monitoring/grafana/provisioning/dashboards/provider.yml")
        assert data.get("apiVersion") == 1
        provider = data["providers"][0]
        assert provider.get("type") == "file"
        assert "/var/lib/grafana/dashboards" in provider.get("options", {}).get(
            "path", "")

    @pytest.mark.parametrize("dashboard", [
        "monitoring/grafana/dashboards/postgres_overview.json",
        "monitoring/grafana/dashboards/backups_overview.json",
    ])
    def test_dashboards_parse(self, dashboard):
        payload = json.loads(_read(dashboard))
        assert payload.get("title"), f"{dashboard} has no title"
        assert payload.get("panels"), f"{dashboard} has no panels"

    @pytest.mark.parametrize("dashboard", [
        "monitoring/grafana/dashboards/postgres_overview.json",
        "monitoring/grafana/dashboards/backups_overview.json",
    ])
    def test_dashboard_metrics_are_known(self, dashboard):
        """Dashboards reference only R-D5 contract + standard pg metric names."""
        payload = json.loads(_read(dashboard))
        allowed = (CONTRACT_METRIC_NAMES | STANDARD_PG_METRICS
                   | PRE_EXISTING_BOT_METRICS)
        for panel_expr in _dashboard_exprs(payload):
            for name in _extract_metric_names(panel_expr):
                assert name in allowed, (
                    f"{dashboard} references unknown metric '{name}' "
                    f"(R-D5 contract violation)"
                )

    def test_no_credentials_inside_dashboards(self):
        """R-D1: credentials live in .env, NEVER in dashboards JSON."""
        for dashboard in ("monitoring/grafana/dashboards/postgres_overview.json",
                          "monitoring/grafana/dashboards/backups_overview.json"):
            text = _read(dashboard)
            for forbidden in ("PG_MONITOR", "POSTGRES_PASSWORD", "GRAFANA_PASSWORD",
                              "BOT_TOKEN", "ENCRYPTION_KEY", "DATA_SOURCE_NAME"):
                assert forbidden not in text, (
                    f"R-D1 violation: '{forbidden}' leaked into {dashboard}"
                )

    def test_backups_dashboard_has_threshold_lines(self):
        """25 h backup threshold + 8 d drill threshold visualized (D-5)."""
        text = _read("monitoring/grafana/dashboards/backups_overview.json")
        assert "backup_last_success_age_seconds" in text
        assert "backup_drill_last_success_age_seconds" in text
        # 25h = 90000s and 8d = 691200s constant threshold lines
        assert "90000" in text, "25h threshold line missing"
        assert "691200" in text, "8d threshold line missing"

    def test_postgres_dashboard_panels(self):
        """The five required panel topics exist on postgres_overview."""
        text = _read("monitoring/grafana/dashboards/postgres_overview.json")
        for metric in ("pg_stat_activity_count",
                       "pg_stat_database_blks_hit",
                       "pg_stat_user_tables_n_dead_tup",
                       "pg_database_size_bytes",
                       "pg_stat_database_xact_commit"):
            assert metric in text, f"postgres_overview panel missing: {metric}"

    def test_grafana_mounts_read_only_in_compose(self):
        content = _read("docker-compose.yml")
        assert "./monitoring/grafana/provisioning:/etc/grafana/provisioning:ro" in content
        assert "./monitoring/grafana/dashboards:/var/lib/grafana/dashboards:ro" in content


# ══════════════════════════════════════════════════════════════════════════════
# Docs / env gates (Step D.1.3)
# ══════════════════════════════════════════════════════════════════════════════

class TestDocsAndEnvGates:
    def test_env_example_documents_pg_monitor(self):
        content = _read(".env.example")
        assert "PG_MONITOR_USER=bot_monitor" in content
        assert "PG_MONITOR_PASSWORD=" in content

    def test_runbook_exists_with_operator_sql(self):
        content = _read("docs/runbooks/db-monitoring.md")
        assert "[OPERATOR]" in content
        assert "CREATE ROLE bot_monitor LOGIN PASSWORD" in content
        assert "GRANT pg_monitor TO bot_monitor;" in content
        # R-D1: the runbook must forbid broad grants
        assert "pg_read_all_data" in content
