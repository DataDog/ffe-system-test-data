#!/usr/bin/env bash
# Writes meta.json: host, SDK commit and the round-trip time to the CDN. Run outside the lock.
#   ./meta.sh <out dir>
set -euo pipefail
OUT=${1:?out dir}
mkdir -p "$OUT"
DD_TRACE_VERSION=$(node -p "require('./package-lock.json').packages['node_modules/dd-trace'].version")
SDK_COMMIT=$(gh api "repos/DataDog/dd-trace-js/commits/v$DD_TRACE_VERSION" --jq .sha)
CDN_HOST=ufc-server.ff-cdn.datad0g.com
# TCP connect time to the CDN, 5 samples, from the host.
RTTS=$(for _ in 1 2 3 4 5; do curl -s -o /dev/null -m 10 -w '%{time_connect}\n' "https://$CDN_HOST/" || true; done)
. /etc/os-release
python3 - "$OUT/meta.json" "$DD_TRACE_VERSION" "$SDK_COMMIT" "$CDN_HOST" "$RTTS" "$PRETTY_NAME" "$(uname -r)" <<'EOF'
import json, os, statistics, sys
out, version, commit, host, rtts, os_name, kernel = sys.argv[1:]
cpu = next(l.split(':', 1)[1].strip() for l in open('/proc/cpuinfo') if l.startswith('model name'))
mem_kb = int(next(l.split()[1] for l in open('/proc/meminfo') if l.startswith('MemTotal')))
values = [float(v) * 1000 for v in rtts.split() if float(v) > 0]
json.dump({
    'sdk_version': version,
    'sdk_commit': commit,
    'host': {
        'model': 'AWS EC2 Datadog workspace (instance type not readable)',
        'cpu': cpu,
        'cores': os.cpu_count(),
        'memory_gb': round(mem_kb / 1024 / 1024, 1),
        'os': f'{os_name}, kernel {kernel}',
    },
    'network': {'kind': 'staging-cdn', 'endpoint': host,
                'rtt_ms': round(statistics.median(values), 2) if values else None, 'throttle': None},
}, open(out, 'w'), indent=2)
EOF
cat "$OUT/meta.json"
