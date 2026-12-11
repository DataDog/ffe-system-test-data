# Python server SDK harness

Measures `ddtrace` 4.17.3 with its OpenFeature provider (`ddtrace.openfeature.DataDogProvider`)
and agentless CDN delivery, in a CPython 3.12 Debian bookworm container.

## Run

```bash
DD_API_KEY=<staging key> ./run.sh build
DD_API_KEY=<staging key> ./run.sh startup small
DD_API_KEY=<staging key> ./run.sh eval small
python3 make_results.py ../../results/2026-12-first-pass/python
```

Repeat `startup` and `eval` for `large`. Each timed run holds `/tmp/ffe-perf-ws.lock`, waits for a
1-minute load average below 2.0, and runs in a container pinned to cores 2 and 3 (2 vCPU, 4 GB).

## What it measures

- **Time to ready** (`app/startup.py`): a new process for each of 20 starts. The timer starts at
  `DataDogProvider()` and stops when `set_provider_and_wait` returns READY. Phase marks:
  `fetch` (first HTTP 200 body read), `parse` (the native evaluator holds the configuration) and
  `ready_event`. It also records RSS after READY, the configuration bytes on the wire and the
  `Content-Encoding`.
- **Evaluation** (`app/eval_bench.py`): loads the provider, checks that each workflow flag returns
  its expected variant, warms up, then times 100,000 calls per workflow. A workflow with a wrong
  variant gets no number. Exposure logging is on with `DD_FFE_INTAKE_ENABLED=true` and off with
  `DD_FFE_INTAKE_ENABLED=false`.

pyperf and pytest-benchmark report the mean of a batch, not a per-call distribution. So the
harness times every call with `time.perf_counter_ns()` and reports the timer cost (about 100 ns)
next to the result. An untimed batch gives the mean per call as a cross-check.

`bench-wf-layered-no-match` uses its non-matching context, because that workflow measures the
path where no rule matches. All other workflows use the matching context. The summary file has
both contexts.
