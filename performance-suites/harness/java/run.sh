#!/usr/bin/env bash
# Java server Flags SDK (dd-openfeature) benchmark: time to ready and evaluation time.
#
# Usage:
#   run.sh build                 build the jar (pinned away from the benchmark cores) and image
#   run.sh ready <profile>       20 new-process time-to-ready runs against the staging CDN
#   run.sh eval <profile> [src]  JMH evaluation time; src is local (default) or staging
#   run.sh all                   build, then ready and eval for small and large
#
# Timed runs take the shared workspace lock, wait for the 1-minute load average to be
# below 2.0, and run in a container pinned to cores 2,3 with 2 vCPU and 4 GB.
# DD_API_KEY must be set in the environment for staging runs. It is passed by name only.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
SUITES="$(cd "$HERE/../.." && pwd)"
OUT="$SUITES/results/2026-12-first-pass/java/raw"
IMAGE="ffe-perf-java:local"
LOCK="/tmp/ffe-perf-ws.lock"
RUNS="${RUNS:-20}"
LOAD_MAX="${LOAD_MAX:-2.0}"
JMH_TIME="${JMH_TIME:-2s}"
DOCKER_LIMITS=(--cpuset-cpus=2,3 --cpus=2 --memory=4g)
NPROC="$(nproc)"

log() { echo "[$(date -u +%H:%M:%S)] $*" >&2; }

pinned() {
  # Builds run away from the benchmark cores; on small hosts, under the lock.
  if [ "$NPROC" -lt 8 ]; then
    flock "$LOCK" "$@"
  else
    taskset -c "4-$((NPROC - 1))" "$@"
  fi
}

wait_load() {
  local l
  while true; do
    l="$(cut -d' ' -f1 /proc/loadavg)"
    if awk -v l="$l" -v m="$LOAD_MAX" 'BEGIN { exit !(l < m) }'; then
      return 0
    fi
    log "load average $l >= $LOAD_MAX; waiting"
    sleep 15
  done
}

cmd_build() {
  (cd "$HERE" && pinned mvn -q -B package -DskipTests)
  (cd "$HERE" && pinned docker build -q -t "$IMAGE" . >/dev/null)
  log "built $IMAGE"
}

common_env() {
  local profile="$1"
  echo -e "DD_FEATURE_FLAGS_CONFIGURATION_SOURCE=agentless\nDD_SITE=datad0g.com\nDD_ENV=bench-$profile\nDD_SERVICE=ffe-perf-java\nBENCH_PROFILE=$profile"
}

# Runs inside the lock: RUNS new-process starts of one profile.
cmd__ready_locked() {
  local profile="$1" out="$OUT/ready-$profile.jsonl" meta="$OUT/ready-$profile.meta.json"
  : > "$out"
  local before; before="$(uptime)"
  local started; started="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  for i in $(seq 1 "$RUNS"); do
    wait_load
    local load_before; load_before="$(cut -d' ' -f1-3 /proc/loadavg)"
    local line
    line="$(docker run --rm "${DOCKER_LIMITS[@]}" \
      --env-file <(common_env "$profile") -e DD_API_KEY \
      -v "$SUITES:/perf-suites:ro" "$IMAGE" \
      java -cp /app/ffe-perf.jar bench.ReadyMain 2>/dev/null | grep '^RESULT ' | sed 's/^RESULT //')" || true
    if [ -z "$line" ]; then
      log "run $i: no result"
      line='{"error":"no result"}'
    fi
    python3 -c 'import json,sys; d=json.loads(sys.argv[1]); d["run"]=int(sys.argv[2]); d["load_before"]=sys.argv[3]; print(json.dumps(d))' \
      "$line" "$i" "$load_before" >> "$out"
    log "ready $profile run $i: $(python3 -c 'import json,sys; print(json.loads(sys.argv[1]).get("ready_ms"))' "$line") ms"
  done
  local after; after="$(uptime)"
  python3 - "$meta" "$before" "$after" "$started" "$NPROC" <<'PY'
import json, sys
json.dump({"uptime_before": sys.argv[2].strip(), "uptime_after": sys.argv[3].strip(),
           "started_at": sys.argv[4], "host_nproc": int(sys.argv[5])}, open(sys.argv[1], "w"), indent=2)
PY
}

cmd_ready() {
  local profile="$1"
  mkdir -p "$OUT"
  [ -n "${DD_API_KEY:-}" ] || { log "DD_API_KEY is not set"; exit 1; }
  log "ready $profile: waiting for $LOCK"
  flock "$LOCK" "$0" _ready_locked "$profile"
}

cmd__eval_locked() {
  local profile="$1" src="$2" ids="$3"
  local tag="eval-$profile-$src"
  local before; before="$(uptime)"
  local started; started="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  wait_load
  docker run --rm "${DOCKER_LIMITS[@]}" \
    --env-file <(common_env "$profile") -e DD_API_KEY \
    -v "$SUITES:/perf-suites:ro" -v "$OUT:/out" "$IMAGE" \
    java -jar /app/ffe-perf.jar WorkflowEvalBenchmark \
      -p profile="$profile" -p workflow="$ids" -p exposure=on,off -p source="$src" \
      -f 2 -wi 3 -i 5 -w "$JMH_TIME" -r "$JMH_TIME" \
      -rf json -rff "/out/$tag.json" > "$OUT/$tag.log" 2>&1 || log "JMH exited non-zero; see $tag.log"
  local after; after="$(uptime)"
  python3 - "$OUT/$tag.meta.json" "$before" "$after" "$started" "$NPROC" "$JMH_TIME" <<'PY'
import json, sys
json.dump({"uptime_before": sys.argv[2].strip(), "uptime_after": sys.argv[3].strip(),
           "started_at": sys.argv[4], "host_nproc": int(sys.argv[5]),
           "jmh": {"mode": "SampleTime", "forks": 2, "warmup_iterations": 3,
                   "measurement_iterations": 5, "iteration_time": sys.argv[6]}},
          open(sys.argv[1], "w"), indent=2)
PY
}

cmd_eval() {
  local profile="$1" src="${2:-local}"
  mkdir -p "$OUT"
  if [ "$src" = staging ]; then
    [ -n "${DD_API_KEY:-}" ] || { log "DD_API_KEY is not set"; exit 1; }
  fi
  local ids
  ids="$(PERF_SUITES_DIR="$SUITES" java -cp "$HERE/target/ffe-perf.jar" bench.ListWorkflows "$profile")"
  log "eval $profile ($src) workflows: $ids; waiting for $LOCK"
  flock "$LOCK" "$0" _eval_locked "$profile" "$src" "$ids"
}

cmd_all() {
  cmd_build
  for p in small large; do
    cmd_ready "$p"
    cmd_eval "$p" "${EVAL_SOURCE:-local}"
  done
}

sub="${1:-}"; shift || true
case "$sub" in
  build|ready|eval|all|_ready_locked|_eval_locked) "cmd_$sub" "$@" ;;
  *) sed -n '2,12p' "$0"; exit 2 ;;
esac
