#!/usr/bin/env bash
# Timed runs for the FFE .NET benchmark. Raw results go to $RAW_DIR as one JSON line per run.
#
#   DD_API_KEY=... ./run.sh <profile> [startup|eval|all]
#
# Needs: the ffe-bench-dotnet image (./build.sh), the staging API key in DD_API_KEY.
# Every timed run holds /tmp/ffe-perf-ws.lock, waits for 1-minute load < 2.0, and runs in a
# container pinned to CPUs 2,3 with 4 GB. uptime is recorded before and after each run.
set -euo pipefail

profile=${1:?profile: small or large}
what=${2:-all}
here=$(cd "$(dirname "$0")" && pwd)
suites=${SUITES_DIR:-$(cd "$here/../.." && pwd)}
raw=${RAW_DIR:-$suites/results/2026-12-first-pass/dotnet/raw}
image=${IMAGE:-ffe-bench-dotnet:3.60.0}
starts=${STARTS:-20}
lock=/tmp/ffe-perf-ws.lock
max_load=${MAX_LOAD:-2.0}
: "${DD_API_KEY:?set DD_API_KEY from the source that STAGING.md names}"

mkdir -p "$raw"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
python3 "$here/make_cases.py" "$suites/workflows.yaml" "$work/cases.json"
python3 "$here/make_cases.py" "$suites/workflows.yaml" "$work/matching.json" --matching-only
if [[ -f "$suites/contexts/$profile-semver.json" ]]; then
  cp "$suites/contexts/$profile-semver.json" "$work/semver.json"
fi

wait_for_quiet() {
  local waited=0
  while :; do
    local load1
    load1=$(cut -d' ' -f1 /proc/loadavg)
    if awk -v l="$load1" -v m="$max_load" 'BEGIN { exit !(l < m) }'; then
      echo "$waited"
      return
    fi
    sleep 5
    waited=$((waited + 5))
  done
}

# run_one <label> <mode> <cases> [extra docker args...]
run_one() {
  local label=$1 mode=$2 cases=$3
  shift 3
  local waited started before after out
  waited=$(wait_for_quiet)
  started=$(date -u +%Y-%m-%dT%H:%M:%S.%3NZ)
  before=$(uptime)
  out=$(docker run --rm --cpuset-cpus=2,3 --cpus=2 --memory=4g \
    -e DD_API_KEY -e DD_ENV="bench-$profile" "$@" \
    -v "$work/$cases:/bench/cases.json:ro" "$image" "$mode" /bench/cases.json | grep '^RESULT ' | cut -c8-)
  after=$(uptime)
  python3 - "$label" "$profile" "$waited" "$before" "$after" "$started" "$out" >>"$raw/$profile-$label.jsonl" <<'PY'
import json, sys
label, profile, waited, before, after, started, out = sys.argv[1:]
rec = json.loads(out)
rec.update(label=label, profile=profile, load_wait_s=int(waited), uptime_before=before.strip(), uptime_after=after.strip(),
           started_at=started)
print(json.dumps(rec))
PY
  echo "$label done: $(uptime)" >&2
}

timed() {
  # TCP connect time to the CDN, from the host, once per batch.
  curl -s -o /dev/null -w '{"connect_s": %{time_connect}, "label": "rtt", "profile": "'"$profile"'"}\n' \
    "https://ufc-server.ff-cdn.datad0g.com/" >>"$raw/$profile-rtt.jsonl" || true
  if [[ $what == all || $what == startup ]]; then
    for i in $(seq 1 "$starts"); do
      run_one startup startup cases.json
    done
  fi
  if [[ $what == all || $what == eval ]]; then
    run_one eval-exposures-on eval matching.json -e DD_FEATURE_FLAGS_EXPOSURES_DATADOG_LOGGING_ENABLED=true
    run_one eval-exposures-off eval matching.json -e DD_FEATURE_FLAGS_EXPOSURES_DATADOG_LOGGING_ENABLED=false
  fi
  if [[ ($what == all || $what == check) && -f $work/semver.json ]]; then
    run_one semver-check check semver.json
  fi
}

export -f run_one wait_for_quiet timed
export profile what work raw image starts max_load
flock "$lock" bash -c timed
