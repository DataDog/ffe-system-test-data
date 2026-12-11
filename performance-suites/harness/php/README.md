# PHP harness

This harness measures the PHP server SDK: the `ddtrace` extension (dd-trace-php 2.0.0) with its
OpenFeature provider `DDTrace\OpenFeature\DataDogProvider` and `open-feature/sdk`. The flag
configuration comes from the staging CDN (agentless delivery).

## What it measures

| Measurement | Script | Result |
|---|---|---|
| Time to ready, PHP CLI | `app/ttr_cli.php` | `<profile>-time_to_ready_cold-cli.json` |
| Time to ready, first PHP-FPM request after FPM start | `app/fpm_run.sh`, `app/fpm_ttr.php` | `<profile>-time_to_ready_cold-fpm.json` |
| Time to ready, later PHP-FPM request (5 s after) | same | `<profile>-time_to_ready_warm-fpm.json` |
| Evaluation per call, each workflow flag | `app/eval_bench.php` | `<profile>-evaluation-<workflow>-exposure-<on\|off>.json` |

Time to ready starts before `setProvider(new DataDogProvider())`. It stops at the first evaluation
that returns the expected variant of `bench-wf-beta-allowlist`. The first evaluation of a process
waits until the sidecar delivers the configuration, for up to 10 s.

The evaluation run calls `get<Type>Value` 100,000 times per workflow flag, after 10,000 warmup
calls, and times each call with `hrtime`. Before it times a flag, it checks the matching and
non-matching contexts from `workflows.yaml`. It publishes no number for a flag whose matching
context returns the wrong variant.

## How PHP gets the configuration

- The sidecar process (`datadog-ipc-helper`) fetches the CDN. PHP does not open a connection.
- The sidecar writes the configuration to shared memory. Each PHP process reads it from there.
  PHP-FPM workers and requests share the sidecar copy. Each worker parses its own copy.
- PHP keeps no object between requests. Each request creates the provider again. The provider
  is cheap, because the configuration stays in the extension.

## Exposure logging

The SDK has no setting that turns exposures off. The extension records an exposure for each
evaluation of an allocation with `doLog=true`.

- Exposure on: the CDN configuration as served. The extension buffers at most 1000 exposures per
  request and drops the rest until the request ends. The loop flushes the buffer every 500 calls,
  outside the timed calls, so it times the normal path. It uses `DDTrace\Testing\flush_ffe_exposures`.
- Exposure off: the same CDN payload with `doLog=false` on every allocation, loaded through
  `DD_FEATURE_FLAGS_CONFIGURATION_SOURCE=offline` and `DDTrace\Testing\ffe_load_config`.

## Run

```bash
docker build -t ffe-perf-php:2.0.0 performance-suites/harness/php
python3 performance-suites/harness/php/run.py --profile small --env-file <file with DD_API_KEY=...>
python3 performance-suites/harness/php/run.py --profile large --env-file <file with DD_API_KEY=...>
```

The runner holds `/tmp/ffe-perf-ws.lock` for each timed run, waits for a 1-minute load average
below 2.0, and runs each container on cores 2 and 3 with 2 CPUs and 4 GB.
Each result has a detail file in `raw/` with every run, `uptime` before and after, memory after
load, config bytes on the wire, and the check results.
