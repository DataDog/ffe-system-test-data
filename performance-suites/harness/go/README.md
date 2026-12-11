# Go harness (dd-trace-go OpenFeature provider)

This harness measures `dd-trace-go` v2.12.0 with its OpenFeature provider and agentless CDN delivery.

## Measurements

- **Time to ready** (`cmd/ready`): one new process per run. The timer starts before `NewDatadogProvider` and stops when `SetProviderAndWait` returns. After READY, the command records RSS, checks the 6 workflow flags, and makes one separate GET of the same endpoint to record the config bytes on the wire. The SDK does not expose download or parse marks without tracer debug mode.
- **Evaluation** (`eval`): `testing.B` benchmarks and per-call samples through the OpenFeature client, after the provider loads from the CDN. A workflow that returns an unexpected variant gets no number.
- **SEMVER check** (`cmd/semvercheck`): one probe flag for each `SEMVER_*` condition of the staged configuration. Each probe is evaluated with every `app_version` of the profile contexts and compared to an independent semver comparison.

## Run

```bash
DD_API_KEY=... ./run.sh all small large
python3 results.py ../../results/2026-12-first-pass/go/raw ../../results/2026-12-first-pass/go
```

To run without an API key, set `SOURCE=local`. Then `cmd/ufcserve` serves the local UFC files and the workflows, and the SDK loads them through its agentless path. The shard ranges of the local files come from local math, so `prepare_local.py` computes the expected variants of the 2 shard-based workflows from those ranges.

`run.sh` builds on cores 4 and up. Timed runs hold `/tmp/ffe-perf-ws.lock` and run in a container on cores 2 and 3 (`--cpus=2 --memory=4g`, `GOMAXPROCS=2`). Before each timed run, the script waits until the 1-minute load average is below 2.0, for no more than `LOAD_WAIT_S` seconds. It records `uptime` before and after each run.
