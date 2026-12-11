#!/usr/bin/env python3
"""Turn raw/<profile>/*.log into perf-result JSON files and one summary per profile.

    python3 make_results.py <results dir>

The perf-result schema has no fields for memory, config bytes or compression,
or for the non-matching context. summary-<profile>.json keeps those.
"""

import glob
import json
import os
import re
import statistics
import sys


HERE = os.path.dirname(os.path.abspath(__file__))
SDK_VERSION = "4.17.3"
SDK_COMMIT = "8801323b93b33b990f2229bb64826e01a0b56898"
HOST = {
    "model": "m5d.4xlarge",
    "cpu": "Intel(R) Xeon(R) Platinum 8175M CPU @ 2.50GHz",
    "cores": 16,
    "memory_gb": 61,
    "os": "Ubuntu 22.04.5 LTS (kernel 6.8.0-1069-aws)",
}
RUNTIME = {
    "kind": "container",
    "name": "container 2 vCPU 4 GB; CPython 3.12.16, Debian bookworm (python:3.12-slim-bookworm), cpuset 2,3",
    "cpu_limit": 2,
    "memory_limit_mb": 4096,
}
ENDPOINT = "ufc-server.ff-cdn.datad0g.com"
# The workflow context that each evaluation series uses. layered-no-match measures the no-match path.
PRIMARY_CONTEXT = {"bench-wf-layered-no-match": "non_matching"}


def parse_log(path):
    meta, result = {}, None
    with open(path) as f:
        for line in f:
            line = line.rstrip("\n")
            if line.startswith("RESULT "):
                result = json.loads(line[len("RESULT "):])
            else:
                m = re.match(r"^(started_at|uptime_before|uptime_after|cdn_tcp_connect_s|exit_status): (.*)$", line)
                if m:
                    meta[m.group(1)] = m.group(2)
    return meta, result


def load_avg(uptime_line):
    m = re.search(r"load average: ([0-9.]+)", uptime_line or "")
    return float(m.group(1)) if m else None


def pct(values, p):
    s = sorted(values)
    k = (len(s) - 1) * p / 100.0
    lo = int(k)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def network(rtts):
    rtts = [r for r in rtts if r is not None]
    return {"kind": "staging-cdn", "endpoint": ENDPOINT, "rtt_ms": round(statistics.median(rtts), 2) if rtts else None,
            "throttle": None}


def base(profile, measurement, workflow, exposure, started_at, before, after, rtts):
    return {
        "sdk": "dd-trace-py",
        "sdk_version": SDK_VERSION,
        "sdk_commit": SDK_COMMIT,
        "host": HOST,
        "runtime": RUNTIME,
        "network": network(rtts),
        "profile": profile,
        "measurement": measurement,
        "workflow": workflow,
        "exposure_logging": exposure,
        "started_at": started_at,
        "load_avg_before": before,
        "load_avg_after": after,
    }


def rtt_ms(meta):
    try:
        return float(meta.get("cdn_tcp_connect_s")) * 1000
    except (TypeError, ValueError):
        return None


def startup(profile, raw, out):
    runs = [parse_log(p) for p in sorted(glob.glob(os.path.join(raw, "startup-*.log")))]
    ok = [(m, r) for m, r in runs if r and not r["error"] and r["ready_ms"] is not None]
    failed = len(runs) - len(ok)
    if not ok:
        return {"runs": len(runs), "failed": failed}
    ready = [r["ready_ms"] for _, r in ok]
    download = [r["download_done_ms"] for _, r in ok if r["download_done_ms"] is not None]
    parse = [r["parse_done_ms"] - r["download_done_ms"] for _, r in ok
             if r["parse_done_ms"] is not None and r["download_done_ms"] is not None]
    ready_event = [r["ready_ms"] - r["parse_done_ms"] for _, r in ok if r["parse_done_ms"] is not None]
    result = base(profile, "time_to_ready_cold", None, True, ok[0][0]["started_at"],
                  load_avg(ok[0][0].get("uptime_before")), load_avg(ok[-1][0].get("uptime_after")),
                  [rtt_ms(m) for m, _ in ok])
    result.update(
        phases={
            "construct": round(statistics.median(r["constructed_ms"] for _, r in ok), 3),
            "fetch": round(statistics.median(download), 3),
            "parse": round(statistics.median(parse), 3),
            "ready_event": round(statistics.median(ready_event), 3),
        },
        n=len(ready), p50=round(pct(ready, 50), 3), p90=round(pct(ready, 90), 3), p99=round(pct(ready, 99), 3),
        unit="ms",
    )
    with open(os.path.join(out, f"time_to_ready_cold-{profile}.json"), "w") as f:
        json.dump(result, f, indent=2)
        f.write("\n")
    rss = [r["rss_after_ready_bytes"] for _, r in ok]
    rss_before = [r["rss_before_init_bytes"] for _, r in ok]
    wire = [r["response"].get("wire_bytes") for _, r in ok]
    enc = sorted({str(r["response"].get("content_encoding")) for _, r in ok})
    return {
        "runs": len(runs),
        "failed": failed,
        "ready_ms": {"p50": pct(ready, 50), "p90": pct(ready, 90), "p99": pct(ready, 99), "min": min(ready), "max": max(ready)},
        "import_ms_p50": statistics.median(r["import_ms"] for _, r in ok),
        "rss_after_ready_mb_p50": statistics.median(rss) / 2**20,
        "rss_added_by_provider_mb_p50": statistics.median(a - b for a, b in zip(rss, rss_before)) / 2**20,
        "config_wire_bytes": sorted(set(wire)),
        "content_encoding": enc,
        "flag_count": sorted({r["response"].get("flag_count") for _, r in ok}),
        "probe_pass": all(r["probe"].get("variant") == r["probe"].get("expected") for _, r in ok),
    }


def evaluation(profile, raw, out):
    summary = {}
    for mode in ("on", "off"):
        path = os.path.join(raw, f"eval-exposure-{mode}.log")
        if not os.path.exists(path):
            continue
        meta, r = parse_log(path)
        if r is None:
            summary[mode] = {"error": "no result", "exit_status": meta.get("exit_status")}
            continue
        mismatches = [c for c in r["checks"] if not c["pass"]]
        summary[mode] = {"timer_overhead_p50_ns": r["timer_overhead_p50_ns"], "rss_mb": r["rss_bytes"] / 2**20,
                         "mismatches": mismatches, "checks": r["checks"], "series": r["series"]}
        for s in r["series"]:
            if s.get("skipped") or s["context"] != PRIMARY_CONTEXT.get(s["flag"], "matching"):
                continue
            result = base(profile, "evaluation", s["flag"], r["exposure_logging"], meta["started_at"],
                          load_avg(meta.get("uptime_before")), load_avg(meta.get("uptime_after")), [rtt_ms(meta)])
            result.update(phases={}, n=s["iterations"], p50=round(s["p50_ns"] / 1000, 3),
                          p90=round(s["p90_ns"] / 1000, 3), p99=round(s["p99_ns"] / 1000, 3), unit="us")
            name = f"evaluation-{profile}-{s['flag'].removeprefix('bench-wf-')}-exposure-{mode}.json"
            with open(os.path.join(out, name), "w") as f:
                json.dump(result, f, indent=2)
                f.write("\n")
    return summary


def main():
    out = sys.argv[1]
    os.makedirs(out, exist_ok=True)
    for profile in ("small", "large"):
        raw = os.path.join(HERE, "raw", profile)
        if not os.path.isdir(raw):
            continue
        summary = {"profile": profile, "startup": startup(profile, raw, out), "evaluation": evaluation(profile, raw, out)}
        with open(os.path.join(out, f"summary-{profile}.json"), "w") as f:
            json.dump(summary, f, indent=2)
            f.write("\n")


if __name__ == "__main__":
    main()
