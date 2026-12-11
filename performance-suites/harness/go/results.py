#!/usr/bin/env python3
"""Convert the raw harness output to perf-result JSONL files.

Usage: results.py RAW_DIR OUT_DIR

Writes one perf-result file per measurement (schema
performance-suites/perf-result.schema.json) and summary.json with the values
that the schema has no field for: allocations per call, testing.B ns/op,
RSS after load, config bytes, correctness and the SEMVER check.
"""
import json
import math
import pathlib
import re
import statistics
import sys

SDK = "dd-trace-go"
SDK_VERSION = "v2.12.0"
SDK_COMMIT = "2b09354014897e167caf1fd7616d2380897bc16a"
HOST = {"model": "m5d.4xlarge", "cpu": "Intel(R) Xeon(R) Platinum 8175M CPU @ 2.50GHz",
        "cores": 16, "memory_gb": 61, "os": "Ubuntu 22.04.5 LTS (Linux 6.8.0-1069-aws)"}
ENDPOINT = "ufc-server.ff-cdn.datad0g.com"
WORKFLOWS = ["bench-wf-percentage-rollout", "bench-wf-beta-allowlist", "bench-wf-internal-dogfood",
             "bench-wf-mobile-version-gate", "bench-wf-ab-holdout", "bench-wf-layered-no-match"]


def nearest_rank(values, q):
    s = sorted(values)
    return s[max(0, math.ceil(q * len(s)) - 1)]


def load1(uptime):
    m = re.search(r"load average: ([0-9.]+)", uptime or "")
    return float(m.group(1)) if m else None


def runtime(go_version):
    return {"kind": "container", "name": f"container 2 vCPU 4 GB; {go_version}; golang:1.26-bookworm",
            "cpu_limit": 2, "memory_limit_mb": 4096}


def base(profile, measurement, workflow, exposure, go_version, rtt):
    return {"sdk": SDK, "sdk_version": SDK_VERSION, "sdk_commit": SDK_COMMIT, "host": HOST,
            "runtime": runtime(go_version),
            "network": {"kind": "staging-cdn", "endpoint": ENDPOINT, "rtt_ms": rtt, "throttle": None},
            "profile": profile, "measurement": measurement, "workflow": workflow,
            "exposure_logging": exposure}


def write(path, obj):
    path.write_text(json.dumps(obj, separators=(",", ":")) + "\n")


def parse_bench(text):
    """Return {case: {"ns_op": [...], "b_op": [...], "allocs_op": [...]}} from go test -bench output."""
    out = {}
    pat = re.compile(r"^BenchmarkWorkflow/(\S+?)(?:-\d+)?\s+\d+\s+([0-9.]+) ns/op\s+([0-9.]+) B/op\s+([0-9.]+) allocs/op")
    for line in text.splitlines():
        m = pat.match(line)
        if m:
            d = out.setdefault(m.group(1), {"ns_op": [], "b_op": [], "allocs_op": []})
            d["ns_op"].append(float(m.group(2)))
            d["b_op"].append(float(m.group(3)))
            d["allocs_op"].append(float(m.group(4)))
    return out


def main():
    raw, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    go_version = (raw / "go-version").read_text().strip() if (raw / "go-version").exists() else "go"
    summary = {"sdk": SDK, "sdk_version": SDK_VERSION, "sdk_commit": SDK_COMMIT, "host": HOST,
               "runtime_label": "container 2 vCPU 4 GB", "profiles": {}}

    for profile in ("small", "large"):
        ps = summary["profiles"].setdefault(profile, {})
        f = raw / f"ready-{profile}.jsonl"
        rtt = None
        if f.exists():
            runs = [json.loads(line) for line in f.read_text().splitlines() if line.strip()]
            ok = [r for r in runs if r["result"] and not r["result"].get("error")]
            ttr = [r["result"]["time_to_ready_ms"] for r in ok]
            probes = [r["result"]["config_probe"] for r in ok if r["result"].get("config_probe")]
            rtts = [p["tcp_connect_ms"] for p in probes if p.get("tcp_connect_ms")]
            rtt = round(statistics.median(rtts), 3) if rtts else None
            if ttr:
                rec = base(profile, "time_to_ready_cold", None, True, go_version, rtt)
                rec.update({
                    "phases": {
                        "new_provider": round(statistics.median(r["result"]["new_provider_ms"] for r in ok), 3),
                        "set_provider_and_wait": round(statistics.median(r["result"]["set_provider_and_wait_ms"] for r in ok), 3),
                    },
                    "n": len(ttr), "p50": round(nearest_rank(ttr, .5), 3), "p90": round(nearest_rank(ttr, .9), 3),
                    "p99": round(nearest_rank(ttr, .99), 3), "unit": "ms",
                    "started_at": runs[0]["meta"]["started_at"],
                    "load_avg_before": load1(runs[0]["meta"]["uptime_before"]),
                    "load_avg_after": load1(runs[-1]["meta"]["uptime_after"]),
                })
                write(out / f"time-to-ready-{profile}.jsonl", rec)
            rss = [r["result"]["rss_bytes_after_load"] for r in ok]
            correctness = ok[0]["result"].get("correctness") if ok else None
            ps["time_to_ready"] = {
                "runs": len(runs), "ok_runs": len(ok),
                "errors": [r["result"].get("error") if r["result"] else "no output" for r in runs if r not in ok],
                "min_ms": min(ttr) if ttr else None, "max_ms": max(ttr) if ttr else None,
                "rss_bytes_after_load_median": statistics.median(rss) if rss else None,
                "heap_alloc_bytes_after_load_median": statistics.median(
                    r["result"]["heap_alloc_bytes_after_load"] for r in ok) if ok else None,
                "config_wire_bytes": probes[0]["wire_bytes"] if probes else None,
                "config_decoded_bytes": probes[0]["decoded_bytes"] if probes else None,
                "config_content_encoding": probes[0]["content_encoding"] if probes else None,
                "config_probe_total_ms_median": statistics.median(p["total_ms"] for p in probes) if probes else None,
                "tcp_rtt_ms_median": rtt,
                "download_and_parse_marks": "not exposed by the SDK without tracer debug mode",
                "load_gate": [r["meta"]["load_gate"] for r in runs],
                "uptime": [[r["meta"]["uptime_before"], r["meta"]["uptime_after"]] for r in runs],
                "correctness_first_run": correctness,
            }

        for exp in ("on", "off"):
            stem = raw / f"eval-{profile}-exposure-{exp}"
            pc_file = stem.parent / f"{stem.name}-percall.json"
            if not pc_file.exists():
                continue
            meta = json.loads((stem.parent / f"{stem.name}-meta.json").read_text())
            bench = parse_bench((stem.parent / f"{stem.name}-bench.txt").read_text())
            stderr = (stem.parent / f"{stem.name}-stderr.txt").read_text()
            correctness = [json.loads(line.split("correctness: ", 1)[1])
                           for line in stderr.splitlines() if line.startswith("correctness: ")]
            es = ps.setdefault(f"evaluation_exposure_{exp}", {
                "load_gate": meta["load_gate"], "uptime_before": meta["uptime_before"],
                "uptime_after": meta["uptime_after"], "correctness": correctness, "cases": {}})
            for pc in json.loads(pc_file.read_text()):
                b = bench.get(pc["case"], {})
                es["cases"][pc["case"]] = {
                    "percall": pc,
                    "testing_b_ns_op_median": statistics.median(b["ns_op"]) if b else None,
                    "testing_b_ns_op_all": b.get("ns_op"),
                    "allocs_op": statistics.median(b["allocs_op"]) if b else None,
                    "bytes_op": statistics.median(b["b_op"]) if b else None,
                }
                wf, ctx = pc["case"].split("/")
                if ctx != "matching" or pc.get("skipped"):
                    continue
                rec = base(profile, "evaluation", wf, exp == "on", go_version, rtt)
                rec.update({"phases": {}, "n": pc["n"], "p50": pc["p50_ns"], "p90": pc["p90_ns"],
                            "p99": pc["p99_ns"], "unit": "ns", "started_at": meta["started_at"],
                            "load_avg_before": load1(meta["uptime_before"]),
                            "load_avg_after": load1(meta["uptime_after"])})
                write(out / f"evaluation-{profile}-{wf.removeprefix('bench-wf-')}-exposure-{exp}.jsonl", rec)

        sv = raw / f"semver-{profile}.json"
        if sv.exists():
            ps["semver_check"] = json.loads(sv.read_text())

    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")


if __name__ == "__main__":
    main()
