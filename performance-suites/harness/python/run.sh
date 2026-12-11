#!/usr/bin/env bash
# Python server Flags SDK benchmark runner.
#
#   DD_API_KEY=... ./run.sh build
#   DD_API_KEY=... ./run.sh startup small|large   # 20 cold starts
#   DD_API_KEY=... ./run.sh eval small|large      # exposure logging on, then off
#
# Timed runs hold the workspace lock and run in a container pinned to cores 2,3.
# Raw output goes to raw/<profile>/. make_results.py writes the perf-result files.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
SUITES="$(cd "$HERE/../.." && pwd)"
IMAGE="ffe-perf-python:4.17.3"
LOCK=/tmp/ffe-perf-ws.lock
STARTS="${STARTS:-20}"
DOCKER_LIMITS=(--cpuset-cpus=2,3 --cpus=2 --memory=4g)

wait_for_quiet_host() {
  while true; do
    load=$(cut -d' ' -f1 /proc/loadavg)
    if awk -v l="$load" 'BEGIN{exit !(l < 2.0)}'; then return; fi
    echo "load average $load >= 2.0; waiting" >&2
    sleep 15
  done
}

container_env() {
  local profile=$1
  echo --env DD_API_KEY \
    --env DD_FEATURE_FLAGS_CONFIGURATION_SOURCE=agentless \
    --env DD_SITE=datad0g.com \
    --env "DD_ENV=bench-$profile" \
    --env DD_SERVICE=ffe-perf-python \
    --env DD_TRACE_ENABLED=false \
    --env DD_INSTRUMENTATION_TELEMETRY_ENABLED=false
}

# One timed container run. Writes uptime before and after next to the output.
timed_run() {
  local out=$1; shift
  : "${DD_API_KEY:?DD_API_KEY is not set}"
  wait_for_quiet_host
  { echo "started_at: $(date -u +%Y-%m-%dT%H:%M:%SZ)"; echo "uptime_before: $(uptime)"
    echo "cdn_tcp_connect_s: $(curl -s -o /dev/null -w '%{time_connect}' https://ufc-server.ff-cdn.datad0g.com/ || echo null)"; } > "$out"
  docker run --rm "${DOCKER_LIMITS[@]}" "$@" >> "$out" 2>&1 || echo "exit_status: $?" >> "$out"
  { echo "uptime_after: $(uptime)"; } >> "$out"
}

case "${1:-}" in
  build)
    taskset -c "4-$(($(nproc) - 1))" docker build -q -t "$IMAGE" "$HERE"
    ;;
  startup)
    profile=$2; dir="$HERE/raw/$profile"; mkdir -p "$dir"
    # shellcheck disable=SC2046
    exec flock "$LOCK" bash -c "$(declare -f wait_for_quiet_host timed_run); DOCKER_LIMITS=(${DOCKER_LIMITS[*]});
      for i in \$(seq -w 1 $STARTS); do
        timed_run '$dir/startup-'\$i'.log' $(container_env "$profile") -v '$SUITES:/suites:ro' '$IMAGE' app/startup.py
      done"
    ;;
  eval)
    profile=$2; dir="$HERE/raw/$profile"; mkdir -p "$dir"
    # shellcheck disable=SC2046
    exec flock "$LOCK" bash -c "$(declare -f wait_for_quiet_host timed_run); DOCKER_LIMITS=(${DOCKER_LIMITS[*]});
      timed_run '$dir/eval-exposure-on.log' $(container_env "$profile") --env DD_FFE_INTAKE_ENABLED=true -v '$SUITES:/suites:ro' '$IMAGE' app/eval_bench.py
      timed_run '$dir/eval-exposure-off.log' $(container_env "$profile") --env DD_FFE_INTAKE_ENABLED=false -v '$SUITES:/suites:ro' '$IMAGE' app/eval_bench.py"
    ;;
  *)
    sed -n 2,9p "$0"; exit 2
    ;;
esac
