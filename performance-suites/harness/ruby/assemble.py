#!/usr/bin/env python3
"""Turns the raw JSONL from run.sh into perf-result files, one JSON per measurement.

    python3 assemble.py out/ ../../results/2026-12-first-pass/ruby/

It also copies the raw JSONL (RSS, bytes on the wire, compression, ips, correctness) next to the
results, because perf-result.schema.json has no fields for those values.
"""

import json
import pathlib
import re
import shutil
import statistics
import sys

SDK = "dd-trace-rb"
SDK_COMMIT = "4affdd9c679f6006e4581b1a3b7347fe2d6620d3"  # v2.49.0
HOST = {
    "model": "m5d.4xlarge",
    "cpu": "Intel(R) Xeon(R) Platinum 8175M CPU @ 2.50GHz",
    "cores": 16,
    "memory_gb": 61,
    "os": "Ubuntu 22.04.5 LTS (kernel 6.8.0-1069-aws)",
}
NETWORK = {"kind": "staging-cdn", "endpoint": "ufc-server.ff-cdn.datad0g.com", "rtt_ms": None, "throttle": None}


def runtime(ruby_version):
    return {
        "kind": "container",
        "name": f"container 2 vCPU 4 GB; {ruby_version}; Debian bookworm",
        "cpu_limit": 2,
        "memory_limit_mb": 4096,
    }


def load1(uptime):
    m = re.search(r"load average: ([0-9.]+)", uptime)
    return float(m.group(1)) if m else None


def percentile(values, fraction):
    s = sorted(values)
    idx = max(int(-(-len(s) * fraction // 1)) - 1, 0)
    return s[idx]


def median(values):
    values = [v for v in values if v is not None]
    return round(statistics.median(values), 3) if values else None


def startup_result(profile, rows):
    correct = [r for r in rows if all(c["ok"] for c in r["correctness"]) and r["http_status"] == 200]
    ttr = [r["time_to_ready_ms"] for r in correct]
    phases = {
        "activation": median([r["request_start_ms"] for r in correct]),
        "fetch": median([r["download_done_ms"] - r["request_start_ms"] for r in correct]),
        "parse": median([r["parse_done_ms"] - r["download_done_ms"] for r in correct]),
        "ready_event": median([r["time_to_ready_ms"] - r["parse_done_ms"] for r in correct]),
        "require": median([r["require_ms"] for r in correct]),
    }
    return {
        "sdk": SDK,
        "sdk_version": rows[0]["sdk_version"],
        "sdk_commit": SDK_COMMIT,
        "host": HOST,
        "runtime": runtime(rows[0]["ruby_version"]),
        "network": NETWORK,
        "profile": profile,
        "measurement": "time_to_ready_cold",
        "workflow": None,
        "exposure_logging": True,
        "phases": {k: v for k, v in phases.items() if v is not None},
        "n": len(ttr),
        "p50": round(percentile(ttr, 0.50), 3),
        "p90": round(percentile(ttr, 0.90), 3),
        "p99": round(percentile(ttr, 0.99), 3),
        "unit": "ms",
        "started_at": rows[0]["host"]["started_at"],
        "load_avg_before": load1(rows[0]["host"]["uptime_before"]),
        "load_avg_after": load1(rows[-1]["host"]["uptime_after"]),
    }, len(rows) - len(correct)


def eval_results(profile, row):
    for wf in row["workflows"]:
        if not wf["correct"]:
            continue
        s = wf["samples"]
        yield wf["flag"], {
            "sdk": SDK,
            "sdk_version": row["sdk_version"],
            "sdk_commit": SDK_COMMIT,
            "host": HOST,
            "runtime": runtime(row["ruby_version"]),
            "network": NETWORK,
            "profile": profile,
            "measurement": "evaluation",
            "workflow": wf["flag"],
            "exposure_logging": row["exposure_logging"],
            "phases": {},
            "n": s["count"],
            "p50": s["p50_us"],
            "p90": s["p90_us"],
            "p99": s["p99_us"],
            "unit": "us",
            "started_at": row["host"]["started_at"],
            "load_avg_before": load1(row["host"]["uptime_before"]),
            "load_avg_after": load1(row["host"]["uptime_after"]),
        }


def main(src, dst):
    src, dst = pathlib.Path(src), pathlib.Path(dst)
    dst.mkdir(parents=True, exist_ok=True)
    (dst / "raw").mkdir(exist_ok=True)
    for profile in ("small", "large"):
        startup = src / f"startup-{profile}.jsonl"
        if startup.exists():
            rows = [json.loads(line) for line in startup.read_text().splitlines() if line.strip()]
            result, rejected = startup_result(profile, rows)
            (dst / f"{profile}-time_to_ready_cold.json").write_text(json.dumps(result, indent=2) + "\n")
            shutil.copy(startup, dst / "raw" / startup.name)
            print(f"{profile} time_to_ready_cold: n={result['n']} rejected={rejected}")
        evals = src / f"eval-{profile}.jsonl"
        if evals.exists():
            for line in evals.read_text().splitlines():
                if not line.strip():
                    continue
                row = json.loads(line)
                mode = "exposures-on" if row["exposure_logging"] else "exposures-off"
                for flag, result in eval_results(profile, row):
                    (dst / f"{profile}-evaluation-{flag}-{mode}.json").write_text(json.dumps(result, indent=2) + "\n")
                bad = [w["flag"] for w in row["workflows"] if not w["correct"]]
                if bad:
                    print(f"{profile} {mode}: MISMATCH, no number published for {bad}")
            shutil.copy(evals, dst / "raw" / evals.name)


if __name__ == "__main__":
    main(*sys.argv[1:3])
