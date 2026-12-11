#!/usr/bin/env bash
# Driver for the Ruby Flags SDK benchmarks on the shared workspace.
#
#   DD_API_KEY=... ./run.sh build
#   DD_API_KEY=... ./run.sh startup small|large   # 20 new processes
#   DD_API_KEY=... ./run.sh eval small|large      # exposure logging on and off
#
# Timed runs hold the workspace lock, wait until the 1-minute load average is below 2.0,
# and run in a container pinned to cores 2,3 with 2 vCPU and 4 GB.
# The API key goes to the container through the environment. It is never on a command line.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
SUITES="$(cd "$HERE/../.." && pwd)"
IMAGE="${IMAGE:-ffe-perf-ruby:2.49.0}"
LOCK="${LOCK:-/tmp/ffe-perf-ws.lock}"
OUT="${OUT:-$HERE/out}"
RUNS="${RUNS:-20}"
LOAD_MAX="${LOAD_MAX:-2.0}"
LOAD_WAIT_MAX_S="${LOAD_WAIT_MAX_S:-1800}"
DOCKER_LIMITS=(--cpuset-cpus=2,3 --cpus=2 --memory=4g)

build() {
  taskset -c "4-$(($(nproc) - 1))" docker build -q -t "$IMAGE" "$HERE"
}

load1() { cut -d' ' -f1 /proc/loadavg; }

wait_for_quiet_host() {
  local waited=0
  while awk -v l="$(load1)" -v m="$LOAD_MAX" 'BEGIN { exit !(l >= m) }'; do
    if ((waited >= LOAD_WAIT_MAX_S)); then
      echo "load average still $(load1) after ${waited}s; running anyway" >&2
      return 1
    fi
    sleep 10
    waited=$((waited + 10))
  done
}

# Runs one container and writes one JSON line: the bench output plus host context.
timed_container() {
  local out_file="$1" script="$2"; shift 2
  local quiet=true
  wait_for_quiet_host || quiet=false
  local before after line started
  started="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  before="$(uptime)"
  line="$(docker run --rm "${DOCKER_LIMITS[@]}" \
    -e DD_API_KEY -e "DD_ENV=bench-$PROFILE" "$@" \
    -v "$SUITES/workflows.yaml:/inputs/workflows.yaml:ro" \
    "$IMAGE" "bench/$script" | tail -n 1)"
  after="$(uptime)"
  ruby_json_merge "$line" "$before" "$after" "$quiet" "$started" >>"$out_file"
}

ruby_json_merge() {
  python3 -c '
import json, sys
rec = json.loads(sys.argv[1])
rec["host"] = {"uptime_before": sys.argv[2].strip(), "uptime_after": sys.argv[3].strip(),
               "load_below_limit_at_start": sys.argv[4] == "true", "started_at": sys.argv[5]}
print(json.dumps(rec))' "$@"
}

startup() {
  mkdir -p "$OUT"
  local f="$OUT/startup-$PROFILE.jsonl"
  : >"$f"
  for i in $(seq 1 "$RUNS"); do
    flock "$LOCK" bash -c "$(declare -f timed_container wait_for_quiet_host load1 ruby_json_merge); \
      $(declare -p DOCKER_LIMITS SUITES IMAGE PROFILE LOAD_MAX LOAD_WAIT_MAX_S); \
      timed_container '$f' startup.rb"
    echo "startup $PROFILE run $i/$RUNS done" >&2
  done
}

eval_bench() {
  mkdir -p "$OUT"
  local f="$OUT/eval-$PROFILE.jsonl"
  : >"$f"
  for exposures in true false; do
    flock "$LOCK" bash -c "$(declare -f timed_container wait_for_quiet_host load1 ruby_json_merge); \
      $(declare -p DOCKER_LIMITS SUITES IMAGE PROFILE LOAD_MAX LOAD_WAIT_MAX_S); \
      timed_container '$f' eval.rb -e DD_FEATURE_FLAGS_EXPOSURES_DATADOG_LOGGING_ENABLED=$exposures"
    echo "eval $PROFILE exposures=$exposures done" >&2
  done
}

cmd="${1:?usage: run.sh build|startup|eval [small|large]}"
PROFILE="${2:-small}"
case "$cmd" in
  build) build ;;
  startup) : "${DD_API_KEY:?DD_API_KEY must be set}"; export DD_API_KEY; startup ;;
  eval) : "${DD_API_KEY:?DD_API_KEY must be set}"; export DD_API_KEY; eval_bench ;;
  *) echo "unknown command: $cmd" >&2; exit 2 ;;
esac
