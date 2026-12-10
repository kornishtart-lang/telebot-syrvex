#!/usr/bin/env bash
# scripts/make_release.sh — build a clean, reproducible release archive.
# Usage: bash scripts/make_release.sh v2.1.0   →  ../release_<name>.zip
# [V4 Phase B / PLAN_V4] ops/ (backup + DB-management subsystem, incl.
# ops/tests) ships in the release — the folder is the portable unit (ADR-0020).
# A stray real ops.env is excluded by name (mirrored by scripts/verify_release.sh
# v3, which refuses it while allowing ops.env.example).
set -euo pipefail
NAME="${1:?usage: make_release.sh <version-tag>}"
cd "$(dirname "$0")/.."
# [Phase C / PLAN_V3 §Step C.4.5] backup-subsystem exclusions added:
#   *.rdb (redis dumps), *.asc (exported GPG keys), backup-keys/ (the GPG
#   homedir), backups/ (artifacts + state), and the sidecar state files by
#   name — mirrored by scripts/verify_release.sh v2 which refuses all of them.
zip -r "../release_${NAME}.zip" . \
  -x ".venv/*" "venv/*" ".git/*" ".ruff_cache/*" ".pytest_cache/*" \
     "__pycache__/*" "*/__pycache__/*" "*.pyc" "htmlcov/*" ".coverage*" \
     "coverage.xml" "*.db" "*.sqlite*" ".env" ".env.*" "!/.env.example" \
     "test_store.db" "*.log" "*.gpg" "*.sig" "BLOCKER_REPORT.md" \
     "*.rdb" "*.asc" "backup-keys/*" "*/backup-keys/*" \
     "backups/*" "*/backups/*" "backup_state.json" "*/backup_state.json" \
     "drill_state.json" "*/drill_state.json" \
     "ops.env" "*/ops.env" \
     "PHASE_*.md" "docs/phases/*"
# DEV-GG (Phase 10.6, documented deviation): "!/.env.example" is a silent no-op on
# Info-ZIP — negation is NOT supported inside -x lists (verified empirically:
# patterns "!.env.example", "!/.env.example", "!./.env.example" all fail), so the
# whitelist in the contract drops the canonical template together with ".env.*".
# Re-add it explicitly: .env.example is the ONLY .env* variant a release may ship
# (independently enforced by scripts/verify_release.sh).
if [[ -f .env.example ]]; then
  zip -q "../release_${NAME}.zip" .env.example
fi
# Phase 10.7, finding 10.7-A (see the archived phase-10.7 mismatch record §2,
# recoverable from git history at tag `pre-phase-a`): the contract-verbatim
# ".coverage*" exclusion also matches ".coveragerc" (collateral documented as DEV-GG
# in the archived phase-10.6 report §4). Phase 10.7 must re-run the QA battery ON THE RELEASE
# TREE, and without .coveragerc that battery fails: pytest.ini passes
# --cov-config=.coveragerc, so coverage silently falls back to defaults (the
# 50.38%-style measurement artifact) and test_coveragerc_fail_under_is_at_least_35
# fails. Same guarded re-add pattern as .env.example above — the exclusion list
# itself stays byte-identical to the contract.
if [[ -f .coveragerc ]]; then
  zip -q "../release_${NAME}.zip" .coveragerc
fi
# [Phase B / PLAN_V4] ops/ ships whole (incl. ops/ops.env.example — never
# excluded: the -x list only bars a REAL ops.env by exact name, and Info-ZIP
# has no negation problem here because "ops.env" does not glob-match
# "ops.env.example"). No guarded re-add is needed; this comment exists so
# nobody adds an "ops.env*" exclusion that would eat the template.
#
# [phase-2.T2.4] internal operator phase docs (work orders / execution logs)
# never ship to a customer: PHASE_*.md in the root + docs/phases/*. The
# customer-facing docs (docs/customers/*) DO ship. Every exclusion here has
# a mirrored refusal in scripts/verify_release.sh — adding one there without
# the other breaks the verification contract (see ops/tests/test_release_exclusions.py).
echo "✅ release_${NAME}.zip built"
