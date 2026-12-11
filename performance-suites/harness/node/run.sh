#!/usr/bin/env bash
# Runs the Node.js first-pass benchmark for one profile.
#
#   DD_API_KEY=<staging key> ./run.sh <small|large> <inputs dir> <out dir>
#
# Every timed run is a container on cores 2,3 (2 vCPU, 4 GB) and runs while this script holds the workspace lock.
# Before each timed run the script waits until the 1-minute load average is below 2.0.
set -euo pipefail

PROFILE=${1:?profile}
INPUTS=$(cd "${2:?inputs dir}" && pwd)
OUT=${3:?out dir}
READY_RUNS=${READY_RUNS:-20}
ITERATIONS=${ITERATIONS:-100000}
IMAGE=${IMAGE:-ffe-perf-node:latest}
LOCK=${LOCK:-/tmp/ffe-perf-ws.lock}
MAX_LOAD=${MAX_LOAD:-2.0}
LOAD_WAIT_LIMIT_S=${LOAD_WAIT_LIMIT_S:-900}

: "${DD_API_KEY:?DD_API_KEY must be set in the environment}"
mkdir -p "$OUT/$PROFILE"
OUT=$(cd "$OUT/$PROFILE" && pwd)

DOCKER_RUN=(docker run --rm --cpuset-cpus=2,3 --cpus=2 --memory=4g
  -e DD_API_KEY
  -e DD_SITE=datad0g.com
  -e DD_ENV="bench-$PROFILE"
  -e DD_SERVICE=ffe-perf-node
  -e DD_FEATURE_FLAGS_CONFIGURATION_SOURCE=agentless
  -e DD_TRACE_STARTUP_LOGS=false
  -v "$INPUTS:/inputs:ro")

wait_for_load () {
  local start=$SECONDS
  while :; do
    local load
    load=$(cut -d' ' -f1 /proc/loadavg)
    if awk -v l="$load" -v m="$MAX_LOAD" 'BEGIN { exit !(l < m) }'; then
      echo "$load"
      return 0
    fi
    if (( SECONDS - start > LOAD_WAIT_LIMIT_S )); then
      echo "load-wait-timeout:$load"
      return 0
    fi
    sleep 5
  done
}

# Runs one timed container. Writes <name>.json (stdout of the container) and <name>.env.json.
timed () {
  local name=$1; shift
  local load_at_start before after started_at
  load_at_start=$(wait_for_load)
  started_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  before=$(uptime)
  "${DOCKER_RUN[@]}" "$@" > "$OUT/$name.json" 2> "$OUT/$name.stderr" || true
  after=$(uptime)
  python3 -c 'import json,sys; print(json.dumps({"load_1m_at_start": sys.argv[1], "started_at": sys.argv[2], "uptime_before": sys.argv[3], "uptime_after": sys.argv[4]}))' \
    "$load_at_start" "$started_at" "$before" "$after" > "$OUT/$name.env.json"
  echo "$name: $(head -c 200 "$OUT/$name.json")"
}

locked () {
  for i in $(seq -w 1 "$READY_RUNS"); do
    timed "ready-$i" "$IMAGE" node --expose-gc ready.js
  done
  for exposure in true false; do
    timed "eval-exposure-$exposure" \
      -e DD_FEATURE_FLAGS_EXPOSURES_DATADOG_LOGGING_ENABLED=$exposure \
      -e PROFILE="$PROFILE" -e ITERATIONS="$ITERATIONS" -e WORKFLOWS_FILE=/inputs/workflows.yaml \
      "$IMAGE" node --expose-gc eval.js
  done
}

# Same lock as `flock /tmp/ffe-perf-ws.lock <command>`, held on a file descriptor for the whole timed part.
exec 9>>"$LOCK"
echo "waiting for $LOCK"
flock 9
echo "lock held"
locked
