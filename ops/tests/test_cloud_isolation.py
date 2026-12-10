"""ops/tests/test_cloud_isolation.py — [phase-2.T2.3 / PHASE_2-P2.3]

الغاية في سطر واحد: منع تسريب نسخ زبون إلى مسار زبون آخر بالخطأ
الإملائي — كل مسار سحابي افتراضي/مُرندَر (offsite أو central) يجب أن
يحمل مقطع معرف النشر (isolation by path على السيرفر المركزي متعدد
الزبائن).

The bug this locks out (found by direct inspection, reported to the operator):
the .env.example default was BACKUP_CLOUD_PATH=offsite:shopbot-backups/backups
and the kit rendered offsite:${CLOUD_BUCKET:-shopbot-backups}/backups — NO
deployment-id segment. On one central server for several customers every
deployment would upload into the SAME path, and the per-customer prefix
policy (shopbot-backups/<deployment>/* only) would refuse the upload
outright — G1 would fail later.
"""
from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
ENV_EXAMPLE = REPO / ".env.example"
OPS_ENV_EXAMPLE = REPO / "ops" / "ops.env.example"
KIT = REPO / "ops" / "provision" / "new_deployment.sh"
BOOTSTRAP = REPO / "bootstrap.sh"

# An id-bearing segment: the live ${DEPLOYMENT_ID} expansion, the documented
# <deployment-id> placeholder, or a concrete example id (customer-01/07).
_ID_SEGMENTS = (r"\$\{DEPLOYMENT_ID\}", r"<deployment-id>", r"customer-0[0-9]+")


def _offsite_path_literals(text: str) -> list[str]:
    """Every `offsite:<something>` path literal in the file."""
    return re.findall(r"offsite:[^\s\"'`)]+", text)


def _central_path_literals(text: str) -> list[str]:
    """Every `central:<something>` path literal in the file ([PHASE_2/P2.2])."""
    return re.findall(r"central:[^\s\"'`)]+", text)


def _assert_isolated(path: Path, literals: list[str]) -> None:
    for lit in literals:
        assert any(re.search(seg, lit) for seg in _ID_SEGMENTS), (
            f"{path.name}: path literal without a deployment-id segment: "
            f"{lit!r} — a customer's backups would land in another "
            "customer's path by one typo"
        )


def test_env_example_default_carries_deployment_id() -> None:
    """(أ) the .env.example default must follow the isolation pattern."""
    text = ENV_EXAMPLE.read_text(encoding="utf-8")
    m = re.search(r"^BACKUP_CLOUD_PATH=(.+)$", text, re.M)
    assert m, "BACKUP_CLOUD_PATH missing from .env.example"
    assert m.group(1).strip() == "offsite:shopbot-backups/<deployment-id>/backups", (
        "[phase-2.T2.3] the .env.example default must be "
        f"offsite:shopbot-backups/<deployment-id>/backups — got {m.group(1)!r}"
    )


def test_render_expression_carries_deployment_id() -> None:
    """(ب) the kit's render expression must contain ${DEPLOYMENT_ID} inside
    the path segment (a shared path would be refused by the per-customer
    prefix policy on the central server)."""
    text = KIT.read_text(encoding="utf-8")
    assert (
        "offsite:${CLOUD_BUCKET:-shopbot-backups}/${DEPLOYMENT_ID}/backups" in text
    ), (
        "[phase-2.T2.3] the render expression lost its ${DEPLOYMENT_ID} "
        "path segment — customer backups would share one cloud path"
    )
    # the old shared-path render must be gone
    assert 'offsite:${CLOUD_BUCKET:-shopbot-backups}/backups"' not in text, (
        "[phase-2.T2.3] the pre-fix shared-path render is still present"
    )
    # an explicit --cloud-path override is honored verbatim
    assert "--cloud-path" in text and "CLOUD_PATH_OVERRIDE" in text, (
        "[phase-2.T2.3] the explicit --cloud-path override disappeared"
    )


def test_no_offsite_default_or_example_without_deployment_segment() -> None:
    """(ج) scan every config-producing surface: ANY offsite: path literal
    that is a default, a render, or their documentation examples must carry
    a deployment-id segment. (Test sandboxes with their own throwaway paths
    are out of scope — they never reach a customer's server.)
    [P2.3 gap] ops/ops.env.example joined the scan — its cloud-path example
    was still the pre-T2.3 unscoped `offsite:shopbot-backups/backups`, the
    exact drift class this gate exists to catch."""
    for path in (ENV_EXAMPLE, OPS_ENV_EXAMPLE, KIT, BOOTSTRAP):
        text = path.read_text(encoding="utf-8")
        _assert_isolated(path, _offsite_path_literals(text))


def test_no_unscoped_central_default_or_example() -> None:
    """[PHASE_2 / P2.2] the central-replication layer obeys the same
    isolation rule: every central:<bucket>/<path> default/render/example
    carries the deployment-id segment (central server = multi-customer by
    design; its per-deployment access key is prefix-scoped to
    <deployment-id>/* and would refuse a shared path outright)."""
    for path in (ENV_EXAMPLE, OPS_ENV_EXAMPLE, KIT, BOOTSTRAP):
        text = path.read_text(encoding="utf-8")
        _assert_isolated(path, _central_path_literals(text))


def test_ops_env_example_cloud_path_carries_deployment_id() -> None:
    """[P2.3] the ops/ env-contract example value itself (the line the R13
    check-2 reader copies from) must model the isolated path — the template
    teaches; an unscoped example gets pasted verbatim."""
    text = OPS_ENV_EXAMPLE.read_text(encoding="utf-8")
    m = re.search(r"^BACKUP_CLOUD_PATH=(.+)$", text, re.M)
    assert m, "BACKUP_CLOUD_PATH missing from ops/ops.env.example"
    assert m.group(1).strip() == "offsite:shopbot-backups/<deployment-id>/backups", (
        "[P2.3] the ops/ops.env.example cloud-path example must be "
        f"offsite:shopbot-backups/<deployment-id>/backups — got {m.group(1)!r}"
    )


def test_bootstrap_default_path_carries_deployment_id() -> None:
    """bootstrap init's suggested default (and its example text) must carry
    the deployment id + the /backups segment — same isolation pattern."""
    text = BOOTSTRAP.read_text(encoding="utf-8")
    assert "offsite:shopbot-backups/${DEPLOYMENT_ID}/backups" in text, (
        "[phase-2.T2.3] bootstrap init's cloud-path default lost its "
        "${DEPLOYMENT_ID}/backups segment"
    )
