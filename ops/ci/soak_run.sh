#!/usr/bin/env bash
# ops/ci/soak_run.sh — [V4 Phase F / PLAN_V4 §Step F.2 / ADR-0021]
# ============================================================================
# The nightly/weekly CI soak loop (~50 min default). The 24-hour soak stays a
# REAL-VPS gate (PLAN_V4 Phase G) — this is the treadmill between releases:
# the same bring-up as the subsystem job, one real backup to warm the chain,
# then a fixed sampling window.
#
# ABORT THRESHOLDS (documented per the Phase F contract):
#   * memory drift: after a 120 s warm-up, the backup sidecar and db2
#     containers must stay within +10% of their warm-up baseline
#     (docker stats --no-stream, MemUsage parsed in bytes; a sample whose
#     value exceeds baseline*1.10 → ABORT). 10% headroom covers normal cache
#     settling; a leak in an idle sidecar crosses it within minutes.
#   * log scans at 3 checkpoints (after warm-up, mid-soak, end-of-soak):
#     ZERO unresolved ERROR lines (same allowlist contract as
#     ops/ci/staging_run.sh step 10 — ships empty, entries require a
#     documented justification in the execution log).
#   * missing/renamed container or unparsable stats line → ABORT (a dead
#     container is a soak failure, not a skipped sample).
#   * SOAK_SAMPLES samples, evenly spaced: interval = SOAK_MINUTES*60/5.
#
# Environment inputs (optional):
#   SOAK_MINUTES      (50)  total soak window after warm-up
#   SOAK_SAMPLES      (5)   memory samples (3 checkpoints derive from them)
#   CI_COMPOSE_FILES / CI_COMPOSE_PROJECT / CI_ENV_FILE — same as staging_run.sh
#
# Exit 0 = soak clean; 1 = threshold violated (message prefixed SOAK-FAIL).
# ============================================================================
set -euo pipefail

SOAK_MINUTES="${SOAK_MINUTES:-50}"
SOAK_SAMPLES="${SOAK_SAMPLES:-5}"
COMPOSE_FILES="${CI_COMPOSE_FILES:-docker-compose.yml docker-compose.ci.yml}"
COMPOSE_PROJECT="${CI_COMPOSE_PROJECT:-ci_bot}"

DC=(docker compose)
for f in $COMPOSE_FILES; do DC+=(-f "$f"); done
DC+=(-p "$COMPOSE_PROJECT")

SOAK_TARGETS=("ci_bot-backup" "ci_bot-db2")
WARMUP_SECONDS=120

die() { echo "SOAK-FAIL: $*" >&2; exit 1; }

# ── one REAL backup via the documented trigger protocol (warms the chain) ────
# SOAK_TRIGGER_TIMEOUT (default 300) — the cron poller fires every minute,
# then pg_dump + encrypt + cloud upload run before trigger_done appears.
SOAK_TRIGGER_TIMEOUT="${SOAK_TRIGGER_TIMEOUT:-300}"
echo "==> soak: triggering one real backup (tier=daily, protocol v2)"
"${DC[@]}" exec -T backup sh -c 'rm -f /backup_cmds/trigger_done && printf "%s" "{\"admin_id\":0,\"tier\":\"daily\"}" > /backup_cmds/trigger_backup' \
    || die "cannot write the trigger_backup file"
waited=0
while ! "${DC[@]}" exec -T backup sh -c 'test -f /backup_cmds/trigger_done' >/dev/null 2>&1; do
    (( waited += 5 ))
    (( waited > SOAK_TRIGGER_TIMEOUT )) && die "no trigger_done within ${SOAK_TRIGGER_TIMEOUT}s"
    sleep 5
done
ack="$("${DC[@]}" exec -T backup sh -c 'cat /backup_cmds/trigger_done')"
printf '%s' "$ack" | python3 -c 'import json,sys
ack = json.load(sys.stdin)
assert ack.get("status") == "ok", f"trigger ack not ok: {ack}"
print("    warm-up backup ok:", ack.get("artifact"))' \
    || die "warm-up backup failed (see the sidecar logs)"

# ── stats sampling: bytes of MemUsage ("12.34MiB / 512MiB" → bytes) ──────────
sample_mem() { # sample_mem <container> → bytes
    local raw
    raw="$("${DC[@]}" stats --no-stream --format '{{.MemUsage}}' "$1" 2>/dev/null \
        | head -1 | cut -d'/' -f1 | tr -d ' ')"
    [[ -n "$raw" ]] || die "cannot sample memory for $1 (container missing?)"
    python3 - "$raw" <<'PYEOF'
import re, sys
value = sys.argv[1].strip()
match = re.fullmatch(r"([0-9.]+)([KMGT]?i?B)", value, re.IGNORECASE)
if not match:
    print(f"SOAK-FAIL: unparsable MemUsage: {value!r}")
    sys.exit(1)
number = float(match.group(1))
unit = match.group(2).upper().replace("I", "I")
factors = {"B": 1, "KB": 10**3, "KIB": 2**10, "MB": 10**6, "MIB": 2**20,
           "GB": 10**9, "GIB": 2**30, "TB": 10**12, "TIB": 2**40}
print(int(number * factors[unit]))
PYEOF
}

scan_logs() { # scan_logs <checkpoint-label> — zero unresolved ERROR
    local label="$1" bad
    bad="$("${DC[@]}" logs --no-color 2>&1 | grep -cE '\bERROR\b' || true)"
    if [[ "$bad" -ne 0 ]]; then
        "${DC[@]}" logs --no-color 2>&1 | grep -E '\bERROR\b' | head -10 >&2 || true
        die "checkpoint ${label}: ${bad} ERROR line(s) in compose logs"
    fi
    echo "    checkpoint ${label}: 0 ERROR lines"
}

echo "==> soak: warm-up ${WARMUP_SECONDS}s (one real backup already ran via the trigger protocol)"
sleep "$WARMUP_SECONDS"

declare -A BASELINE
for c in "${SOAK_TARGETS[@]}"; do
    BASELINE["$c"]="$(sample_mem "$c")"
    echo "    warm-up baseline ${c}: ${BASELINE[$c]} bytes"
done
scan_logs warm-up

INTERVAL=$(( SOAK_MINUTES * 60 / SOAK_SAMPLES ))
[[ "$INTERVAL" -ge 30 ]] || die "SOAK_MINUTES=${SOAK_MINUTES} too short for ${SOAK_SAMPLES} samples (interval ${INTERVAL}s < 30s)"

for i in $(seq 1 "$SOAK_SAMPLES"); do
    if [[ "$i" -lt "$SOAK_SAMPLES" ]]; then
        echo "==> soak sample ${i}/${SOAK_SAMPLES} (sleep ${INTERVAL}s)"
        sleep "$INTERVAL"
    else
        echo "==> soak sample ${i}/${SOAK_SAMPLES} (final)"
    fi
    for c in "${SOAK_TARGETS[@]}"; do
        CUR="$(sample_mem "$c")"
        LIMIT=$(( BASELINE[$c] * 110 / 100 ))
        echo "    ${c}: ${CUR} bytes (baseline ${BASELINE[$c]}, limit ${LIMIT})"
        (( CUR <= LIMIT )) || die "${c} drifted beyond +10% after warm-up: ${CUR} > ${LIMIT} bytes (sample ${i})"
    done
    if [[ "$i" -eq $(( (SOAK_SAMPLES + 1) / 2 )) || "$i" -eq "$SOAK_SAMPLES" ]]; then
        scan_logs "sample-${i}"
    fi
done

echo "SOAK CLEAN: ${SOAK_SAMPLES} samples over ${SOAK_MINUTES} min, drift ≤ 10%, 3 log checkpoints, 0 ERROR"
