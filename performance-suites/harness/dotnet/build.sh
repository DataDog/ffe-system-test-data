#!/usr/bin/env bash
# Publish the app and build the benchmark image. Pinned away from the benchmark CPUs (2,3).
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
tracer=${TRACER_VERSION:-3.60.0}
openfeature=${FFE_OPENFEATURE_VERSION:-2.3.3}
cpus="4-$(($(nproc) - 1))"

rm -rf "$here/publish"
taskset -c "$cpus" dotnet publish "$here/app/FfeBench.csproj" -c Release -o "$here/publish" \
  -p:FfeOpenFeatureVersion="$openfeature"
taskset -c "$cpus" docker build --build-arg TRACER_VERSION="$tracer" -t "ffe-bench-dotnet:$tracer" "$here"
