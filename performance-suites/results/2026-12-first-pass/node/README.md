# Node.js server SDK: first-pass results

SDK: `dd-trace` 6.27.0 (commit `2ddeacc257f3`) with its Feature Flags OpenFeature provider and
`@openfeature/server-sdk` 1.23.0. Runtime: container 2 vCPU 4 GB, Node.js 26.15.0, Debian bookworm.
Harness: `performance-suites/harness/node`.

## Status

| Measurement | Small | Large |
|---|---|---|
| Evaluation, 6 workflows, exposure logging on and off | done (offline) | pending |
| Time to ready from the staging CDN | pending: no API key | pending: no API key |

## Conditions of the evaluation runs

- Offline. The staging CDN has no API key for the server SDKs yet. A local stand-in (`cdn-mock.js`) serves
  `ufc/small.json` and `ufc/workflows.json` (21 flags, 2,431 B gzip). The SDK reads them through its normal
  agentless source.
- The local UFC files have other shard salts than staging. For `bench-wf-percentage-rollout` and
  `bench-wf-ab-holdout`, the targeting keys were chosen for the local shard salts, so that each key gives the
  expected variant of `workflows.yaml`. `small/local-keys.json` lists the keys.
- All 6 workflows return the expected variant for the matching and the non-matching context.
- The timed context is the matching context. `bench-wf-layered-no-match` uses its non-matching context.
- 100,000 timed calls per workflow, after 20,000 warmup calls, with a GC between workflows.
- Each call is `await client.get<Type>Details(...)`. An awaited no-op call costs p50 160 ns, p99 480 ns.
- Each run held the workspace lock and started when cores 2 and 3 were each at least 90% idle.
  `summary.json` has the idle values and `uptime` before and after each run.

## Small: time per evaluation (ns)

| Workflow | Exposure on p50 / p90 / p99 | Exposure off p50 / p90 / p99 |
|---|---|---|
| bench-wf-percentage-rollout | 31,060 / 46,682 / 64,275 | 31,847 / 46,443 / 71,868 |
| bench-wf-beta-allowlist | 36,817 / 60,732 / 85,761 | 37,042 / 52,179 / 70,372 |
| bench-wf-internal-dogfood | 36,958 / 55,684 / 74,770 | 37,302 / 53,399 / 77,477 |
| bench-wf-mobile-version-gate | 35,259 / 52,437 / 72,436 | 35,524 / 44,724 / 66,177 |
| bench-wf-ab-holdout | 34,203 / 48,845 / 73,349 | 34,645 / 48,861 / 70,754 |
| bench-wf-layered-no-match | 25,109 / 29,072 / 50,248 | 26,091 / 41,567 / 56,351 |

Only `bench-wf-percentage-rollout` and `bench-wf-ab-holdout` have `doLog: true`, so only these 2 flags can
send exposures.

## Where the time goes

A CPU profile of the same run (not timed, other cores) shows:

- About a quarter of the time is in the exposure cache of the provider: it computes MD5 hashes of the cache key
  and value on each call. This code runs also when exposure logging is off, so the on and off times are almost
  the same.
- About 13% is garbage collection.
- A large part is the promise and async code of the OpenFeature SDK around each call.
