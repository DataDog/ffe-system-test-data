# Ruby server Flags SDK benchmark

This harness measures the `datadog` gem 2.49.0 with its OpenFeature provider (`openfeature-sdk` 0.5.1)
on CRuby 3.3 (Debian bookworm), with agentless CDN delivery from `datad0g.com`.

`openfeature-sdk` 0.5.1 is the newest release that supports Ruby 3.3. Releases 0.6.0 and later need Ruby 3.4.

## Measurements

- `bench/startup.rb`: one time-to-ready sample per process. The timer starts just before
  `set_provider_and_wait` and stops when it returns (READY). The harness wraps SDK methods to mark
  the request start, the download end, and the parse end. It also records RSS, the bytes on the wire,
  and the `Content-Encoding` of the response.
- `bench/eval.rb`: `benchmark-ips` and 100,000 timed calls for each of the 6 workflow flags, through the
  OpenFeature client, with the matching context from `workflows.yaml`. Each flag must return its
  expected variant first. If it does not, the harness records the mismatch and does not time that flag.

## Run

```bash
./run.sh build
DD_API_KEY=... ./run.sh startup small
DD_API_KEY=... ./run.sh eval small
python3 assemble.py out ../../results/2026-12-first-pass/ruby
```

`run.sh` holds `/tmp/ffe-perf-ws.lock` for each timed container. It waits until the 1-minute load average
is below 2.0, and pins the container to cores 2 and 3 with 2 vCPU and 4 GB.

## Limits

- The container has no Datadog Agent. With exposure logging on, the SDK still builds and buffers exposure
  events in the evaluation path, but the background flush to the Agent fails.
- The per-call samples include the cost of two clock reads. `eval.rb` reports that cost as `timer_overhead`.
