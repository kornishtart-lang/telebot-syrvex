# docs/history — pointer only (v4 Phase A, PLAN_V4; created 2026-11-02)

The 262 KB v1–v3 history layer was archived OUTSIDE this repository into
`v3_history_archive_20261101.zip` (kept operator-side, never shipped in a release):
worklog.md, CHANGES.md, CHANGELOG_FINAL.md, docs/phases/V3_EXECUTION_LOG.md, plus the four
retired bringup/ runbooks (CUTOVER, DBCLEANUP, SOAK, PHASE_F_HANDOVER).
The living record is git history (tag `pre-phase-a` preserves the full content) plus
`docs/phases/V4_EXECUTION_LOG.md` (the single v4 evidence file, R8).
Living-docs index: `docs/adr/` = 13 standing architecture decisions ·
`docs/runbooks/` = 5 operational runbooks · `docs/qa/` = 4 QA reports.

In-tree history files (kept here, not in the external zip):
`SECURITY_ROTATION_Advisory.md` — moved here from the repo root by Phase G
(v4.0), CLOSED for all new deployments (fresh-secrets provisioning kit);
still mandatory reading for pre-v4-era deployments on leaked-era secrets.
