#!/usr/bin/env bash
# Runs the Go FFE performance harness: time to ready and evaluation time.
#
# Usage: DD_API_KEY=... ./run.sh [build|semver|ready|eval|all] [small|large ...]
#
# SOURCE=cdn (default) loads the staging CDN with DD_API_KEY. SOURCE=local
# serves the local UFC files (ufc/<profile>.json or build/<profile>.ufc.json,
# plus the workflows) from a ufcserve container through the SDK's agentless
# path, with the expected variants of the local shard ranges.
#
# Builds run on cores 4 and up. Timed runs hold the workspace lock
# /tmp/ffe-perf-ws.lock and run in a container on cores 2,3 with 2 vCPU,
# 4 GB and GOMAXPROCS=2. Before each timed run the script waits until the
# 1-minute load average is below 2.0 (at most LOAD_WAIT_S seconds) and
# records uptime before and after.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
SUITES="$(cd "$HERE/../.." && pwd)"
OUT="${OUT:-$SUITES/results/2026-12-first-pass/go/raw}"
BIN="$HERE/.bin"
IMAGE="${IMAGE:-golang:1.26-bookworm}"
LOCK=/tmp/ffe-perf-ws.lock
READY_RUNS="${READY_RUNS:-20}"
BENCHTIME="${BENCHTIME:-2s}"
COUNT="${COUNT:-10}"
PERCALL_N="${PERCALL_N:-200000}"
LOAD_WAIT_S="${LOAD_WAIT_S:-900}"
SOURCE="${SOURCE:-cdn}"
NET=ffe-perf-go
NPROC="$(nproc)"
BUILD_CPUS="4-$((NPROC - 1))"

mode="${1:-all}"
shift || true
profiles=("$@")
[[ ${#profiles[@]} -eq 0 ]] && profiles=(small large)

mkdir -p "$OUT" "$BIN"

run_build() {
	local lockcmd=()
	[[ $NPROC -lt 8 ]] && lockcmd=(flock "$LOCK")
	"${lockcmd[@]}" docker run --rm --cpuset-cpus="$BUILD_CPUS" \
		-v "$HERE":/src -v "$(go env GOMODCACHE)":/go/pkg/mod -w /src \
		-e CGO_ENABLED=0 -e GOFLAGS=-mod=mod -u "$(id -u):$(id -g)" -e GOCACHE=/tmp/gocache \
		"$IMAGE" sh -c 'go build -o .bin/ready ./cmd/ready && go build -o .bin/semvercheck ./cmd/semvercheck && go build -o .bin/ufcserve ./cmd/ufcserve && go test -c -o .bin/eval.test ./eval && go version > .bin/go-version'
	cp "$BIN/go-version" "$OUT/go-version"
}

profile_ufc() {
	if [[ -f "$SUITES/ufc/$1.json" ]]; then echo "ufc/$1.json"; else echo "build/$1.ufc.json"; fi
}

# semver_profile checks SEMVER_* on the configuration. Not timed.
semver_profile() {
	local src=()
	[[ $SOURCE == local ]] && src=(-ufc "/suites/$(profile_ufc "$1")")
	docker run --rm --cpuset-cpus="$BUILD_CPUS" -e DD_API_KEY -e DD_SITE=datad0g.com -e DD_ENV="bench-$1" \
		-v "$BIN":/bin-h:ro -v "$SUITES":/suites:ro \
		"$IMAGE" /bin-h/semvercheck "${src[@]}" -contexts "/suites/contexts/$1.jsonl" >"$OUT/semver-$SOURCE-$1.json"
}

# start_server starts ufcserve for a profile on cores outside the benchmark
# cores. It prints the extra docker run arguments for the timed container.
start_server() {
	docker network inspect "$NET" >/dev/null 2>&1 || docker network create "$NET" >/dev/null
	docker rm -f ufcserve-go >/dev/null 2>&1 || true
	python3 "$HERE/prepare_local.py" "$SUITES" "$OUT/local" >&2
	docker run -d --name ufcserve-go --network "$NET" --cpuset-cpus="$BUILD_CPUS" \
		-v "$BIN":/bin-h:ro -v "$SUITES":/suites:ro -v "$OUT/local":/local:ro \
		"$IMAGE" /bin-h/ufcserve -addr :8080 -env "bench-$1" "/suites/$(profile_ufc "$1")" /local/workflows.local.json >/dev/null
	sleep 2
	echo --network "$NET" -e DD_FEATURE_FLAGS_CONFIGURATION_SOURCE_AGENTLESS_BASE_URL=http://ufcserve-go:8080/config \
		-e EXPECTED_JSON=/local/expected-local.json -v "$OUT/local":/local:ro
}

stop_server() {
	docker logs ufcserve-go >"$OUT/ufcserve-$1.log" 2>&1 || true
	docker rm -f ufcserve-go >/dev/null 2>&1 || true
}

load1() { cut -d' ' -f1 /proc/loadavg; }

# wait_load prints "met" or "timeout" after waiting for load1 < 2.0.
wait_load() {
	local start=$SECONDS
	while awk -v l="$(load1)" 'BEGIN{exit !(l >= 2.0)}'; do
		if ((SECONDS - start >= LOAD_WAIT_S)); then
			echo timeout
			return
		fi
		sleep 5
	done
	echo met
}

docker_timed() {
	docker run --rm --cpuset-cpus=2,3 --cpus=2 --memory=4g \
		-e GOMAXPROCS=2 -e DD_API_KEY \
		-e DD_FEATURE_FLAGS_CONFIGURATION_SOURCE=agentless \
		-e DD_SITE=datad0g.com -e DD_ENV="bench-$1" \
		-e WORKFLOWS_YAML=/suites/workflows.yaml \
		-v "$BIN":/bin-h:ro -v "$SUITES/workflows.yaml":/suites/workflows.yaml:ro -v "$OUT":/out \
		"${@:2}"
}

# meta writes one JSON line with the run context.
meta() {
	printf '{"kind":"%s","profile":"%s","run":%s,"load_gate":"%s","uptime_before":"%s","uptime_after":"%s","started_at":"%s"}\n' \
		"$1" "$2" "$3" "$4" "$5" "$6" "$7"
}

ready_profile() {
	local p=$1 f="$OUT/ready-$p.jsonl"
	: >"$f"
	for i in $(seq 1 "$READY_RUNS"); do
		local gate before after started line
		gate=$(wait_load)
		before=$(uptime)
		started=$(date -u +%FT%TZ)
		line=$(docker_timed "$p" "$IMAGE" /bin-h/ready || true)
		after=$(uptime)
		echo "{\"meta\":$(meta ready "$p" "$i" "$gate" "$before" "$after" "$started"),\"result\":${line:-null}}" >>"$f"
		echo "ready $p run $i: $(echo "$line" | head -c 120)" >&2
	done
}

eval_profile() {
	local p=$1 extra=()
	[[ $SOURCE == local ]] && read -r -a extra <<<"$(start_server "$p")"
	for exp in on off; do
		local enabled=true
		[[ $exp == off ]] && enabled=false
		local gate before after started base="$OUT/eval-$SOURCE-$p-exposure-$exp"
		gate=$(wait_load)
		before=$(uptime)
		started=$(date -u +%FT%TZ)
		docker_timed "$p" "${extra[@]}" -e DD_FEATURE_FLAGS_EXPOSURES_DATADOG_LOGGING_ENABLED=$enabled \
			-e PERCALL_OUT="/out/$(basename "$base")-percall.json" -e PERCALL_N="$PERCALL_N" \
			"$IMAGE" /bin-h/eval.test -test.run '^TestPerCallSamples$' -test.bench '^BenchmarkWorkflow$' \
			-test.benchmem -test.benchtime="$BENCHTIME" -test.count="$COUNT" \
			>"$base-bench.txt" 2>"$base-stderr.txt" || echo "eval $p $exp exited $?" >&2
		after=$(uptime)
		meta eval "$p" 0 "$gate" "$before" "$after" "$started" >"$base-meta.json"
	done
	[[ $SOURCE == local ]] && stop_server "$p"
	return 0
}

case "$mode" in
build) run_build ;;
ready) for p in "${profiles[@]}"; do flock "$LOCK" "$0" _ready "$p"; done ;;
eval) for p in "${profiles[@]}"; do flock "$LOCK" "$0" _eval "$p"; done ;;
semver) for p in "${profiles[@]}"; do semver_profile "$p"; done ;;
_ready) ready_profile "${profiles[0]}" ;;
_eval) eval_profile "${profiles[0]}" ;;
all)
	run_build
	"$0" semver "${profiles[@]}"
	"$0" ready "${profiles[@]}"
	"$0" eval "${profiles[@]}"
	;;
*) echo "unknown mode $mode" >&2; exit 2 ;;
esac
