#!/usr/bin/env bash
# Runs the Node.js first-pass benchmark for one profile.
#
#   DD_API_KEY=<staging key> ./run.sh <small|large> <inputs dir> <out dir>
#
# Offline mode reads local UFC files through a local CDN stand-in (cdn-mock.js) instead of the staging CDN:
#   SOURCE=local-ufc UFC_FILES="ufc/small.json ufc/workflows.json" ./run.sh small <inputs dir> <out dir>
# UFC_FILES are relative to the inputs dir. MEASURE=eval (or ready) runs one part only.
# EXPECTED_FILE (output of expected_local.py) gives the expected variants of shard-only flags in local files.
#
# Every timed run is a container on cores 2,3 (2 vCPU, 4 GB) and runs while this script holds the workspace lock.
# Before each timed run the script waits until cores 2 and 3 are each at least 90% idle over 5 seconds.
set -euo pipefail

PROFILE=${1:?profile}
INPUTS=$(cd "${2:?inputs dir}" && pwd)
OUT=${3:?out dir}
SOURCE=${SOURCE:-staging-cdn}
MEASURE=${MEASURE:-ready,eval}
READY_RUNS=${READY_RUNS:-20}
ITERATIONS=${ITERATIONS:-100000}
IMAGE=${IMAGE:-ffe-perf-node:latest}
LOCK=${LOCK:-/tmp/ffe-perf-ws.lock}
MIN_IDLE=${MIN_IDLE:-90}
IDLE_WAIT_LIMIT_S=${IDLE_WAIT_LIMIT_S:-1800}
MOCK_NAME=ffe-perf-node-cdn
NETWORK=ffe-perf-node

mkdir -p "$OUT/$PROFILE"
OUT=$(cd "$OUT/$PROFILE" && pwd)

DOCKER_RUN=(docker run --rm --cpuset-cpus=2,3 --cpus=2 --memory=4g
  -e DD_ENV="bench-$PROFILE"
  -e DD_SERVICE=ffe-perf-node
  -e DD_FEATURE_FLAGS_CONFIGURATION_SOURCE=agentless
  -e DD_TRACE_STARTUP_LOGS=false
  -v "$INPUTS:/inputs:ro")

if [[ "$SOURCE" == local-ufc ]]; then
  : "${UFC_FILES:?UFC_FILES must list the local UFC files}"
  docker network inspect "$NETWORK" >/dev/null 2>&1 || docker network create "$NETWORK" >/dev/null
  docker rm -f "$MOCK_NAME" >/dev/null 2>&1 || true
  mock_files=()
  for f in $UFC_FILES; do mock_files+=("/inputs/$f"); done
  # The stand-in runs away from the benchmark cores.
  docker run -d --name "$MOCK_NAME" --network "$NETWORK" --cpuset-cpus=4-$(($(nproc) - 1)) \
    -v "$INPUTS:/inputs:ro" "$IMAGE" node cdn-mock.js 8080 "${mock_files[@]}" >/dev/null
  trap 'docker rm -f "$MOCK_NAME" >/dev/null 2>&1 || true' EXIT
  sleep 2
  docker logs "$MOCK_NAME" | tee "$OUT/cdn-mock.log"
  DOCKER_RUN+=(--network "$NETWORK"
    -e DD_FEATURE_FLAGS_CONFIGURATION_SOURCE_AGENTLESS_BASE_URL="http://$MOCK_NAME:8080/api/v2/feature-flagging/config/rules-based/server"
    -e BENCH_CDN_HOST="$MOCK_NAME")
else
  : "${DD_API_KEY:?DD_API_KEY must be set in the environment}"
  : "${DD_SITE:=datad0g.com}"
  export DD_API_KEY DD_SITE
  DOCKER_RUN+=(-e DD_API_KEY -e DD_SITE)
fi
echo "$SOURCE" > "$OUT/source.txt"

# Waits until cores 2 and 3 are each at least MIN_IDLE % idle over 5 seconds. Prints "<idle 2> <idle 3>",
# with a "timeout:" prefix when the wait limit ends first.
wait_for_idle_cores () {
  local start=$SECONDS
  while :; do
    local idle
    idle=$(LC_ALL=C mpstat -P 2,3 5 1 | awk '$1 == "Average:" && ($2 == "2" || $2 == "3") { printf "%s ", $NF }')
    idle=${idle% }
    if awk -v i="$idle" -v m="$MIN_IDLE" 'BEGIN { split(i, a, " "); exit !(a[1] >= m && a[2] >= m) }'; then
      echo "$idle"
      return 0
    fi
    if (( SECONDS - start > IDLE_WAIT_LIMIT_S )); then
      echo "timeout:$idle"
      return 0
    fi
  done
}

# Runs one timed container. Writes <name>.json (stdout of the container) and <name>.env.json.
timed () {
  local name=$1; shift
  local idle before after started_at
  idle=$(wait_for_idle_cores)
  started_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  before=$(uptime)
  "${DOCKER_RUN[@]}" "$@" > "$OUT/$name.json" 2> "$OUT/$name.stderr" || true
  after=$(uptime)
  python3 -c 'import json,sys; print(json.dumps({"core_2_3_idle_pct_at_start": sys.argv[1], "started_at": sys.argv[2], "uptime_before": sys.argv[3], "uptime_after": sys.argv[4]}))' \
    "$idle" "$started_at" "$before" "$after" > "$OUT/$name.env.json"
  echo "$name: $(head -c 200 "$OUT/$name.json")"
}

locked () {
  if [[ ",$MEASURE," == *,ready,* ]]; then
    for i in $(seq -w 1 "$READY_RUNS"); do
      timed "ready-$i" "$IMAGE" node --expose-gc ready.js
    done
  fi
  if [[ ",$MEASURE," == *,eval,* ]]; then
    for exposure in true false; do
      timed "eval-exposure-$exposure" \
        -e DD_FEATURE_FLAGS_EXPOSURES_DATADOG_LOGGING_ENABLED=$exposure \
        -e ITERATIONS="$ITERATIONS" -e WORKFLOWS_FILE=/inputs/workflows.yaml \
        ${EXPECTED_FILE:+-e EXPECTED_FILE=/out/$(basename "$EXPECTED_FILE") -v "$(cd "$(dirname "$EXPECTED_FILE")" && pwd):/out:ro"} \
        "$IMAGE" node --expose-gc eval.js
    done
  fi
}

# Same lock as `flock /tmp/ffe-perf-ws.lock <command>`, held on a file descriptor for the whole timed part.
exec 9>>"$LOCK"
echo "waiting for $LOCK"
flock 9
echo "lock held"
locked
