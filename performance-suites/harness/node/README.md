# Node.js server SDK benchmark

This harness measures the Datadog Feature Flags provider in `dd-trace` (Node.js) with the OpenFeature server SDK.
The provider gets its configuration from the staging CDN (agentless delivery).

## What it measures

- **Time to ready** (`ready.js`): a new process per run. The timer starts when the provider is created and
  `OpenFeature.setProviderAndWait` is called. It stops at READY. The harness also records when the CDN request
  starts, when the download ends, and when the JSON parse ends. It records RSS after load and the configuration
  bytes on the wire.
- **Evaluation time** (`eval.js`): loads the provider, checks each workflow flag in `workflows.yaml` for its
  expected variant, then times 100,000 calls per workflow with `tinybench`. A workflow with a wrong result gets
  no number. It runs once with exposure logging on and once with it off.

## Run

Build the image, then run each profile. The staging API key comes from the environment (see `../../STAGING.md`).

```bash
docker build -t ffe-perf-node:latest .
./meta.sh out
DD_API_KEY=... ./run.sh small ../.. out/raw
DD_API_KEY=... ./run.sh large ../.. out/raw
node summarize.js out/raw out/meta.json ../../results/2026-12-first-pass/node
```

Offline, without an API key, `run.sh` serves local UFC files through `cdn-mock.js`. The SDK reads them through its
normal agentless source. The local files have other shard salts than staging, so `expected_local.py` picks
targeting keys for the shard-only workflow flags that give the expected variant in the local file:

```bash
python3 expected_local.py ../../workflows.yaml ../../ufc/small.json ../../ufc/workflows.json > out/local-keys-small.json
SOURCE=local-ufc MEASURE=eval UFC_FILES="ufc/small.json ufc/workflows.json" \
  KEYS_FILE=$PWD/out/local-keys-small.json ./run.sh small ../.. out/raw
```

`run.sh` holds the workspace lock `/tmp/ffe-perf-ws.lock` during the timed runs. Each timed run is a container on
cores 2 and 3 with 2 vCPU and 4 GB. Before each run, it waits until cores 2 and 3 are each at least 90% idle
over 5 seconds (`mpstat`). Each result records the load average and the core 2 and 3 idle values.

## Rules

- The timed context is the matching context of each workflow. `bench-wf-layered-no-match` uses its non-matching
  context, because that workflow measures a context that matches no rule.
- Per-call times include one awaited promise and one timer read. The `baseline` entry in `summary.json` gives the
  cost of an awaited no-op call.
