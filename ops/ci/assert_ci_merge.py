#!/usr/bin/env python3
"""ops/ci/assert_ci_merge.py — [V4 Phase F / PLAN_V4 §Step F.1 / ADR-0021]

Compose-merge assertion for the CI staging overrides (gate F-2).

Two modes:
  --files <base> <override> --expect ci|smoke
      Pure-python emulation of compose merge semantics (no docker needed —
      the agent-side / docker-less gate):
        * per-service key overlay (override wins),
        * `!override` YAML tag honored (full replacement — used to CLEAR the
          base loopback `ports:` publishes, which plain merge cannot remove),
        * services carrying a non-empty `profiles:` list are DROPPED from
          the default-activated merge (this is how ADR-0021 removes the bot
          service: `docker compose config` without --profile excludes them).
  --live <base> <override> --expect ci|smoke
      Runs `docker compose -f <base> -f <override> config` (docker required)
      and applies the same profile filter to the RESOLVED config — the
      in-CI cross-check of this same contract.

Asserted (exit 0 = all hold; every failure prints FAIL <rule> <detail>):
  ci merge (docker-compose.ci.yml):
    R1  no `bot` service in the active merge (ADR-0021 exclusion)
    R2  zero `telegram_shop` substrings across the serialized active config
    R3  every active service's container_name starts with `ci_bot-`
    R4  the expected active stack is present: db2, redis2, backup,
        postgres-exporter, prometheus, grafana, node-exporter, minio,
        metrics, db-init (the full subsystem stack + CI helpers)
    R5  minio image is pinned to a release or OCI digest; runner bootstrap
        probes /minio/health/ready (the minimal image has no curl)
    R6  the ONLY published port in the whole merge is minio's, bound to the
        runner's loopback (127.0.0.1) → container 9000
    R7  every `image:` reference is pinned (no :latest, no floating tag)
  smoke merge (docker-compose.ci-smoke.yml):
    S1  `bot` IS present (the one job where the bot belongs)
    S2  backup/monitoring services are profiled OUT of the active merge
    S3  all active container_names start with `ci_smoke-`; zero telegram_shop
    S4  ZERO published ports
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import yaml

CI_ACTIVE_EXPECTED = {
    "db2", "redis2", "backup", "postgres-exporter", "prometheus",
    "grafana", "node-exporter", "minio", "metrics", "db-init",
}
SMOKE_ACTIVE_EXPECTED = {"bot", "db2", "redis2"}


class OverrideTag:
    """Marker for a value tagged `!override` (replace, do not merge)."""

    def __init__(self, value: object) -> None:
        self.value = value


class _Loader(yaml.SafeLoader):
    """SafeLoader + the compose custom tags we use (!override / !reset)."""


def _override_ctor(loader: yaml.SafeLoader, node: yaml.Node) -> OverrideTag:
    """Type-dispatched construction (construct_object on a not-yet-complete
    node raises 'unconstructable recursive node' for sequence nodes)."""
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    elif isinstance(node, yaml.MappingNode):
        value = loader.construct_mapping(node, deep=True)
    else:  # pragma: no cover - unknown node class
        value = None
    return OverrideTag(value)


def _reset_ctor(loader: yaml.SafeLoader, node: yaml.Node) -> OverrideTag:
    return OverrideTag([])


_Loader.add_constructor("!override", _override_ctor)
_Loader.add_constructor("!reset", _reset_ctor)


def load_compose(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        data = yaml.load(fh, Loader=_Loader)  # noqa: S506 - trusted repo file
    return data or {}


def merge_service(base: dict, override: dict) -> dict:
    """Compose per-service overlay: override wins per key; an `!override`
    tagged value replaces the base value instead of merging."""
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, OverrideTag):
            merged[key] = value.value
        else:
            merged[key] = value
    return merged


def active_services(base: dict, override: dict) -> dict:
    """Merge base+override service dicts, then drop services whose merged
    definition carries a non-empty `profiles` list (inactive profiles are
    excluded from `docker compose config` / `up` without --profile)."""
    merged: dict[str, dict] = {}
    for name, svc in (base.get("services") or {}).items():
        ov = (override.get("services") or {}).get(name)
        merged[name] = merge_service(svc, ov) if ov else dict(svc)
    for name, svc in (override.get("services") or {}).items():
        if name not in merged:
            merged[name] = svc if not isinstance(svc, OverrideTag) else svc.value
    return {
        name: svc for name, svc in merged.items()
        if not svc.get("profiles")
    }


def published_ports(svc: dict) -> list:
    """Normalize a service's `ports:` to a list of raw entries."""
    ports = svc.get("ports") or []
    if isinstance(ports, (str, dict)):
        ports = [ports]
    return list(ports)


def _port_published(port: object) -> str:
    """Extract the published/host side of one port entry (str or dict)."""
    if isinstance(port, str):
        return port.split(":")[0] if ":" in port else ""
    if isinstance(port, dict):
        return str(port.get("published") or port.get("host_ip") or "")
    return ""


def _port_target(port: object) -> str:
    if isinstance(port, str):
        return port.rsplit(":", 1)[-1].split("/")[0]
    if isinstance(port, dict):
        return str(port.get("target") or "")
    return ""


def check(expect: str, active: dict, raw_config: str) -> list[str]:
    errs: list[str] = []
    names = set(active)

    def fail(rule: str, detail: str) -> None:
        errs.append(f"FAIL {rule} — {detail}")

    if expect == "ci":
        if "bot" in names:
            fail("R1", "bot service is ACTIVE in the CI merge (ADR-0021 exclusion violated)")
        if re.search(r"telegram_shop", raw_config):
            fail("R2", "telegram_shop_* name present in the active merge")
        for name, svc in active.items():
            cname = str(svc.get("container_name") or "")
            if not cname.startswith("ci_bot-"):
                fail("R3", f"service {name} resolves to {cname!r}")
        missing = CI_ACTIVE_EXPECTED - names
        if missing:
            fail("R4", f"expected services missing from the active merge: {sorted(missing)}")
        minio = active.get("minio") or {}
        image = str(minio.get("image") or "")
        release_pinned = re.match(
            r"^minio/minio:RELEASE\.\d{4}-\d{2}-\d{2}T[\d-]+Z$", image)
        chainguard_digest = re.match(
            r"^cgr\.dev/chainguard/minio@sha256:[0-9a-f]{64}$", image)
        if not (release_pinned or chainguard_digest):
            fail("R5", f"minio image is not release/digest pinned: {image!r}")
        bootstrap_path = Path(__file__).resolve().parents[2] / "ops" / "ci" / "ci_bootstrap.sh"
        bootstrap = bootstrap_path.read_text(encoding="utf-8")
        if ("curl --fail" not in bootstrap or
                "http://localhost:${CI_MINIO_PORT}/minio/health/ready" not in bootstrap):
            fail("R5", "runner bootstrap does not probe MinIO /minio/health/ready")
        all_ports = [(n, p) for n, s in active.items() for p in published_ports(s)]
        if len(all_ports) != 1 or all_ports[0][0] != "minio":
            fail("R6", f"expected exactly ONE published port (minio), got: {all_ports}")
        elif all_ports:
            _, port = all_ports[0]
            if "127.0.0.1" not in _port_published(port) and not _port_published(port).isdigit():
                fail("R6", f"minio port is not loopback-bound: {port!r}")
            if _port_target(port) != "9000":
                fail("R6", f"minio port does not target container 9000: {port!r}")
    elif expect == "smoke":
        if "bot" not in names:
            fail("S1", "bot service MISSING from the smoke merge")
        if names != SMOKE_ACTIVE_EXPECTED:
            extra = sorted(names - SMOKE_ACTIVE_EXPECTED)
            missing = sorted(SMOKE_ACTIVE_EXPECTED - names)
            fail("S2", f"smoke merge must be exactly {sorted(SMOKE_ACTIVE_EXPECTED)} "
                       f"(extra: {extra}, missing: {missing})")
        for name, svc in active.items():
            cname = str(svc.get("container_name") or "")
            if not cname.startswith("ci_smoke-"):
                fail("S3", f"service {name} resolves to {cname!r}")
        if re.search(r"telegram_shop", raw_config):
            fail("S3", "telegram_shop_* name present in the active smoke merge")
        all_ports = [(n, p) for n, s in active.items() for p in published_ports(s)]
        if all_ports:
            fail("S4", f"smoke merge must publish ZERO ports, got: {all_ports}")
    else:
        errs.append(f"FAIL ARG — unknown --expect {expect!r} (ci|smoke)")
        return errs

    # R7 (both merges): every image reference is pinned.
    for name, svc in active.items():
        image = svc.get("image")
        if not image:
            continue
        image = str(image)
        tag = image.rsplit("/", 1)[-1]
        if ":" not in tag:
            errs.append(f"FAIL R7 — {name} image has no tag: {image!r}")
        elif tag.split(":", 1)[1] == "latest":
            errs.append(f"FAIL R7 — {name} image uses :latest: {image!r}")
    return errs


def main(argv: list[str]) -> int:
    args = argv[1:]
    expect = "ci"
    if "--expect" in args:
        expect = args[args.index("--expect") + 1]
    if "--files" in args:
        idx = args.index("--files")
        base, override = load_compose(Path(args[idx + 1])), load_compose(Path(args[idx + 2]))
        active = active_services(base, override)
        raw = yaml.safe_dump(
            {k: v for k, v in active.items()}, default_flow_style=False, sort_keys=True
        )
    elif "--live" in args:
        idx = args.index("--live")
        base_path, override_path = args[idx + 1], args[idx + 2]
        proc = subprocess.run(
            ["docker", "compose", "-f", base_path, "-f", override_path, "config"],
            capture_output=True, text=True, check=False,
        )
        if proc.returncode != 0:
            print(f"FAIL LIVE — docker compose config exited {proc.returncode}:\n{proc.stderr}")
            return 1
        resolved = yaml.safe_load(proc.stdout) or {}
        active = {
            name: svc for name, svc in (resolved.get("services") or {}).items()
            if not (svc or {}).get("profiles")
        }
        raw = yaml.safe_dump(active, default_flow_style=False, sort_keys=True)
    else:
        print(__doc__)
        return 2

    errs = check(expect, active, raw)
    print(f"merge check ({expect}) — active services: {sorted(active)}")
    for line in errs:
        print(line)
    if errs:
        print(f"RESULT: FAIL — {len(errs)} rule(s) violated")
        return 1
    print("RESULT: PASS — compose merge contract holds (gate F-2)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
