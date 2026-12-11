"""Evaluation time per call for the 6 workflow flags. Prints one JSON line.

Exposure logging is set by the environment (DD_FFE_INTAKE_ENABLED), so the
runner starts one process per mode.

pyperf and pytest-benchmark report the mean of a batch, not a per-call
distribution. To get p50/p90/p99 per call, this script times every call with
time.perf_counter_ns() and reports the timer cost next to the result. A second,
untimed batch gives the mean per call without the timer cost.
"""

import gc
import json
import os
import statistics
import sys
import time

import common


ITERATIONS = int(os.environ.get("BENCH_ITERATIONS", "100000"))
WARMUP = int(os.environ.get("BENCH_WARMUP", "20000"))


def percentile(sorted_values, p):
    k = (len(sorted_values) - 1) * p / 100.0
    lo = int(k)
    hi = min(lo + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (k - lo)


def timer_overhead_ns(n=200000):
    pc = time.perf_counter_ns
    samples = [0] * n
    for i in range(n):
        a = pc()
        b = pc()
        samples[i] = b - a
    samples.sort()
    return percentile(samples, 50)


def main():
    from openfeature import api
    from ddtrace.openfeature import DataDogProvider
    import ddtrace

    provider = DataDogProvider()
    api.set_provider_and_wait(provider)
    client = api.get_client()
    workflows = common.load_workflows()

    # Correctness first. Count exposure events so the result shows whether the flag logs exposures.
    enqueued = []
    original_report = provider._report_exposure

    def counting_report(**kwargs):
        enqueued.append(kwargs.get("flag_key"))
        return original_report(**kwargs)

    provider._report_exposure = counting_report
    checks = []
    for wf, kind, raw_ctx, expected in common.cases(workflows):
        call, default = common.resolver(client, wf["value_type"])
        before = len(enqueued)
        d = call(wf["key"], default, common.evaluation_context(raw_ctx))
        checks.append(
            {
                "flag": wf["key"],
                "context": kind,
                "expected_variant": expected,
                "variant": d.variant,
                "value": d.value,
                "reason": str(d.reason),
                "error_code": str(d.error_code) if d.error_code else None,
                "exposure_reported": len(enqueued) > before,
                "pass": d.variant == expected,
            }
        )
    provider._report_exposure = original_report
    provider.clear_exposure_cache()

    overhead = timer_overhead_ns()
    pc = time.perf_counter_ns
    series = []
    for (wf, kind, raw_ctx, expected), check in zip(common.cases(workflows), checks):
        entry = {"flag": wf["key"], "context": kind, "iterations": ITERATIONS}
        series.append(entry)
        if not check["pass"]:
            entry["skipped"] = "variant mismatch"
            continue
        call, default = common.resolver(client, wf["value_type"])
        key = wf["key"]
        ctx = common.evaluation_context(raw_ctx)
        for _ in range(WARMUP):
            call(key, default, ctx)

        samples = [0] * ITERATIONS
        gc_before = sum(s["collections"] for s in gc.get_stats())
        for i in range(ITERATIONS):
            a = pc()
            call(key, default, ctx)
            b = pc()
            samples[i] = b - a
        gc_runs = sum(s["collections"] for s in gc.get_stats()) - gc_before

        t = pc()
        for _ in range(ITERATIONS):
            call(key, default, ctx)
        batch_mean = (pc() - t) / ITERATIONS

        samples.sort()
        entry.update(
            p50_ns=percentile(samples, 50),
            p90_ns=percentile(samples, 90),
            p99_ns=percentile(samples, 99),
            max_ns=samples[-1],
            mean_ns=statistics.fmean(samples),
            batch_mean_ns=batch_mean,
            gc_collections=gc_runs,
        )

    out = {
        "ddtrace_version": ddtrace.__version__,
        "python": sys.version.split()[0],
        "exposure_logging": os.environ.get("DD_FFE_INTAKE_ENABLED", "true").lower() != "false",
        "timer_overhead_p50_ns": overhead,
        "rss_bytes": common.rss_bytes(),
        "checks": checks,
        "series": series,
    }
    print("RESULT " + json.dumps(out), flush=True)
    api.shutdown()


if __name__ == "__main__":
    main()
