#!/usr/bin/env python3
"""Turn raw .NET benchmark runs into perf-result lines and a summary.

Usage: aggregate.py <raw-dir> <out-dir> <schema.json>

Writes <out-dir>/<profile>.perf-results.jsonl (one perf-result object per measurement, validated
against the schema) and <out-dir>/<profile>.summary.json (RSS, config bytes, allocations,
correctness and uptime, which the schema has no fields for). A workflow whose expected variant
does not match in any run gets no evaluation number.
"""
import glob
import json
import math
import os
import re
import statistics
import sys

import jsonschema

SDK = "dd-trace-dotnet"
SDK_VERSION = "3.60.0 (Datadog.FeatureFlags.OpenFeature 2.3.3, OpenFeature 2.3.0)"
SDK_COMMIT = os.environ.get("SDK_COMMIT", "")
HOST = {"model": "AWS EC2, 16 vCPU (Datadog workspace)", "cpu": "Intel(R) Xeon(R) Platinum 8175M CPU @ 2.50GHz",
        "cores": 16, "memory_gb": 61, "os": "Ubuntu 22.04.5 LTS, kernel 6.8.0-1069-aws, Docker 28.5.1"}
RUNTIME = {"kind": "container", "name": "container 2 vCPU 4 GB; .NET 8 runtime, Debian bookworm, tracer automatic instrumentation",
           "cpu_limit": 2, "memory_limit_mb": 4096}
ENDPOINT = "ufc-server.ff-cdn.datad0g.com"


def load(path):
    return [json.loads(line) for line in open(path) if line.strip()] if os.path.exists(path) else []


def load_avg(uptime):
    m = re.search(r"load average: ([0-9.]+)", uptime)
    return float(m.group(1)) if m else None


def pct(values, q):
    """Nearest-rank percentile."""
    s = sorted(values)
    return s[min(len(s) - 1, max(0, math.ceil(q * len(s)) - 1))]


def base(profile, measurement, workflow, exposures, rtt_ms):
    return {"sdk": SDK, "sdk_version": SDK_VERSION, "sdk_commit": SDK_COMMIT, "host": HOST, "runtime": RUNTIME,
            "network": {"kind": "staging-cdn", "endpoint": ENDPOINT, "rtt_ms": rtt_ms, "throttle": None},
            "profile": profile, "measurement": measurement, "workflow": workflow, "exposure_logging": exposures}


def main():
    raw, out, schema_path = sys.argv[1:4]
    schema = json.load(open(schema_path))
    os.makedirs(out, exist_ok=True)
    profiles = sorted({os.path.basename(p).split("-")[0] for p in glob.glob(f"{raw}/*.jsonl")})
    for profile in profiles:
        rtt = load(f"{raw}/{profile}-rtt.jsonl")
        rtt_ms = round(statistics.median(r["connect_s"] for r in rtt) * 1000, 2) if rtt else None
        startup = load(f"{raw}/{profile}-startup.jsonl")
        evals = {e: load(f"{raw}/{profile}-eval-exposures-{e}.jsonl") for e in ("on", "off")}
        semver = load(f"{raw}/{profile}-semver-check.jsonl")
        results, summary = [], {"profile": profile, "sdk_version": SDK_VERSION}

        # Correctness from every run: a workflow fails if any of its cases fails in any run.
        failed = {}
        for rec in startup + evals["on"] + evals["off"]:
            for c in rec["correctness"]:
                if not c["pass"]:
                    failed.setdefault(c["flag"], set()).add(f'{c["name"]}: got {c["variant"]!r} ({c["error"]})')
        summary["correctness"] = {
            "runs_checked": len(startup) + len(evals["on"]) + len(evals["off"]),
            "cases_per_startup_run": len(startup[0]["correctness"]) if startup else 0,
            "failed_workflows": {k: sorted(v) for k, v in failed.items()},
        }
        if semver:
            cs = semver[-1]["correctness"]
            summary["semver_check"] = {"cases": len(cs), "failed": [c for c in cs if not c["pass"]]}

        ready = [r for r in startup if r["all_pass"] and r["provider_status"] == "Ready"]
        if ready:
            t = [r["time_to_ready_ms"] for r in ready]
            rec = base(profile, "time_to_ready_cold", None, True, rtt_ms)
            rec.update(phases={}, n=len(t), p50=round(pct(t, .5), 3), p90=round(pct(t, .9), 3), p99=round(pct(t, .99), 3),
                       unit="ms", started_at=ready[0]["started_at"],
                       load_avg_before=load_avg(ready[0]["uptime_before"]), load_avg_after=load_avg(ready[-1]["uptime_after"]))
            results.append(rec)
            wire = [r["config_wire"] for r in ready if "wire_bytes" in r["config_wire"]]
            summary["time_to_ready_cold_ms"] = {"n": len(t), "min": min(t), "p50": pct(t, .5), "p90": pct(t, .9), "p99": pct(t, .99), "max": max(t)}
            summary["process_start_to_ready_ms_p50"] = pct([r["process_start_to_ready_ms"] for r in ready], .5)
            summary["process_start_to_main_ms_p50"] = pct([r["process_start_to_main_ms"] for r in ready], .5)
            summary["rss_after_load_mb"] = {q: round(pct([r["rss_after_load_bytes"] for r in ready], v) / 2**20, 1)
                                            for q, v in (("p50", .5), ("max", 1))}
            summary["managed_heap_mb_p50"] = round(pct([r["managed_heap_bytes"] for r in ready], .5) / 2**20, 1)
            if wire:
                summary["config_wire"] = {"content_encoding": wire[0]["content_encoding"],
                                          "wire_bytes": statistics.median(w["wire_bytes"] for w in wire),
                                          "decoded_bytes": statistics.median(w["decoded_bytes"] for w in wire),
                                          "separate_fetch_ms_p50": pct([w["fetch_ms"] for w in wire], .5)}
            summary["startup_runs"] = [{k: r[k] for k in ("started_at", "time_to_ready_ms", "uptime_before", "uptime_after", "load_wait_s")}
                                       for r in startup]
        summary["startup_runs_not_ready"] = len(startup) - len(ready)

        summary["evaluation"] = {}
        for exp, recs in evals.items():
            for rec in recs:
                for e in rec["evaluations"]:
                    key = f'{e["flag"]}:exposures-{exp}'
                    if e["flag"] in failed:
                        summary["evaluation"][key] = {"published": False, "reason": "expected variant does not match"}
                        continue
                    r = base(profile, "evaluation", e["flag"], exp == "on", rtt_ms)
                    r.update(phases={}, n=rec["sample_calls"], p50=round(e["p50_ns"], 1), p90=round(e["p90_ns"], 1),
                             p99=round(e["p99_ns"], 1), unit="ns", started_at=rec["started_at"],
                             load_avg_before=load_avg(rec["uptime_before"]), load_avg_after=load_avg(rec["uptime_after"]))
                    results.append(r)
                    summary["evaluation"][key] = {k: e[k] for k in e if k not in ("name", "flag")} | {
                        "published": True, "warmup_calls": rec["warmup_calls"], "timer_overhead_ns": rec["timer_overhead_ns"],
                        "uptime_before": rec["uptime_before"], "uptime_after": rec["uptime_after"]}

        for r in results:
            jsonschema.validate(r, schema)
        with open(f"{out}/{profile}.perf-results.jsonl", "w") as f:
            for r in results:
                f.write(json.dumps(r) + "\n")
        json.dump(summary, open(f"{out}/{profile}.summary.json", "w"), indent=1)
        print(f"{profile}: {len(results)} perf-result lines")


if __name__ == "__main__":
    main()
