#!/usr/bin/env bash
# scripts/verify_release.sh — refuse a dirty release archive (Phase 10.6, gate G-G).
# Usage: bash scripts/verify_release.sh ../release_v2.1.0.zip
# Exit 0 = archive clean; exit 1 = offending entries printed above.
#
# Fails if the archive contains ANY of:
#   .env, .env.<anything> (any variant EXCEPT .env.example),
#   __pycache__ (dir entries or contents), .ruff_cache, .pytest_cache,
#   *.gpg, *.sig, *.db, *.sqlite*, coverage.xml, .coverage*
#
# v2 (Phase C / PLAN_V3 §Step C.4.4) — additionally refuses backup-subsystem
# material: *.rdb (Redis dumps — FSM/PII data), *.asc (exported GPG keys),
# backup-keys/ (the GPG homedir), backups/ content (artifacts + state),
# and the state files backup_state.json / drill_state.json by name anywhere
# (they live under backups/ on the volume, but a stray copy must not ship).
#
# v3 (Phase B / PLAN_V4 §Step B.2) — the subsystem now lives under ops/:
# refuses a REAL ops.env anywhere in the archive (the OPS_ENV seam's secrets
# file — same class as .env) while still allowing the ops.env.example
# template. Path checks otherwise unchanged: ops/ ships whole (scripts +
# tests + README + templates), scripts/ keeps the project tooling.
set -euo pipefail
ARCHIVE="${1:?usage: verify_release.sh <path-to-release.zip>}"

if [[ ! -f "$ARCHIVE" ]]; then
  echo "❌ verify_release: archive not found: ${ARCHIVE}"
  exit 1
fi

# unzip -Z1 → one stored entry name per line (robust against spaces in names).
mapfile -t entries < <(unzip -Z1 "$ARCHIVE" | sed 's|^\./||')

offending=()
for e in "${entries[@]}"; do
  base="${e##*/}"
  # Path-level offenders (cache dirs leave dir entries even when contents match).
  case "$e" in
    *__pycache__*|*/.ruff_cache*|*/.pytest_cache*|.ruff_cache*|.pytest_cache*)
      offending+=("$e"); continue ;;
    # [Phase C v2] the GPG homedir and the backups volume must never ship
    *backup-keys/*|backup-keys/*|*/backups/*|backups/*)
      offending+=("$e"); continue ;;
    # [phase-2.T2.4] internal operator phase docs (work orders / execution
    # logs) never ship to a customer — PHASE_*.md anywhere + docs/phases/*.
    # The customer-facing docs (docs/customers/*) stay legal.
    PHASE_*.md|*/PHASE_*.md|docs/phases/*|*/docs/phases/*)
      offending+=("$e"); continue ;;
  esac
  # Basename-level offenders.
  case "$base" in
    .env)                    offending+=("$e") ;;
    .env.*)                  [[ "$base" == ".env.example" ]] || offending+=("$e") ;;
    # [Phase B / PLAN_V4 v3] the OPS_ENV seam's real env file — a stray
    # ops/ops.env (or root ops.env) must never ship; the template stays legal.
    ops.env)                 offending+=("$e") ;;
    ops.env.example)         : ;;  # template — explicitly allowed
    # [Phase C v2] *.gpg/*.sig were already refused; add *.rdb (redis dumps)
    # and *.asc (exported armored public keys) to the same class.
    *.gpg|*.sig|*.asc|*.rdb) offending+=("$e") ;;
    *.db|*.sqlite|*.sqlite*) offending+=("$e") ;;
    # [Phase C v2] sidecar state files (secret-free but runtime data — a
    # release must not carry a previous host's backup history).
    backup_state.json|drill_state.json) offending+=("$e") ;;
    # Phase 10.7, finding 10.7-B (see the archived phase-10.7 mismatch record §2,
    # recoverable from git history at tag `pre-phase-a`): the original
    # `coverage.xml|.coverage*)` pattern also matched ".coveragerc" — the QA gate
    # CONFIG file that pytest.ini requires (--cov-config=.coveragerc). The script's
    # intent is to bar coverage DATA artifacts; .coveragerc is whitelisted exactly
    # like .env.example above. A planted .coverage data file is still rejected
    # (negative test re-run in the archived phase-10.7 report §3).
    coverage.xml)            offending+=("$e") ;;
    .coverage*)              [[ "$base" == ".coveragerc" ]] || offending+=("$e") ;;
  esac
done

if (( ${#offending[@]} > 0 )); then
  echo "❌ verify_release: FORBIDDEN entries in ${ARCHIVE} (${#offending[@]}):"
  printf '   %s\n' "${offending[@]}"
  echo "   Refusing this archive — rebuild it with scripts/make_release.sh."
  exit 1
fi

echo "✅ verify_release: ${ARCHIVE} is clean"
echo "   (no .env / .env.* other than .env.example, no ops.env (ops.env.example allowed),"
echo "    no __pycache__ / caches, no *.gpg / *.sig / *.asc / *.rdb, no *.db / *.sqlite*,"
echo "    no coverage artifacts, no backup-keys/ / backups/ content,"
echo "    no backup_state.json / drill_state.json,"
echo "    no internal phase docs (PHASE_*.md / docs/phases/* — docs/customers/* stays))"
