#!/usr/bin/env python3
"""Writes perf-result JSON files from the raw Java runs.

Usage: aggregate.py <raw dir> <out dir> <schema>

Reads ready-<profile>.jsonl (+ .meta.json) and eval-<profile>-<source>.json (+ .meta.json),
writes one perf-result object per file, and validates each file against the schema.
"""
import glob
import json
import os
import platform
import re
import statistics
import sys

RUNTIME = {
    "kind": "container",
    "cpu_limit": 2,
    "memory_limit_mb": 4096,
}


def pct(values, q):
    """Nearest-rank percentile."""
    s = sorted(values)
    k = max(0, min(len(s) - 1, int(round(q / 100.0 * len(s) + 0.5)) - 1))
    return s[k]


def load1(uptime):
    m = re.search(r"load average:\s*([0-9.]+)", uptime or "")
    return float(m.group(1)) if m else None


def host():
    cpu = "unknown"
    with open("/proc/cpuinfo") as f:
        for line in f:
            if line.startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
    with open("/proc/meminfo") as f:
        mem_kb = int(f.readline().split()[1])
    os_name = platform.platform()
    try:
        with open("/etc/os-release") as f:
            for line in f:
                if line.startswith("PRETTY_NAME="):
                    os_name = line.split("=", 1)[1].strip().strip('"') + " (kernel " + platform.release() + ")"
    except OSError:
        pass
    return {
        "model": "AWS EC2 workspace (instance type not exposed)",
        "cpu": cpu,
        "cores": os.cpu_count(),
        "memory_gb": round(mem_kb / 1024 / 1024, 1),
        "os": os_name,
    }


def sdk_fields(version):
    # The SDK writes "<version>~<commit>" in its dd-openfeature.version resource.
    v, _, commit = version.partition("~")
    return "dd-openfeature " + v, commit or "0000000"


def runtime(java_version):
    r = dict(RUNTIME)
    r["name"] = "container 2 vCPU 4 GB; Debian bookworm; Temurin " + java_version
    return r


def write(out_dir, name, obj, validator, written):
    errors = sorted(validator.iter_errors(obj), key=lambda e: e.path) if validator else []
    if errors:
        raise SystemExit(name + ": " + "; ".join(e.message for e in errors))
    path = os.path.join(out_dir, name)
    with open(path, "w") as f:
        json.dump(obj, f, indent=2)
        f.write("\n")
    written.append(path)


def main():
    raw, out, schema_path = sys.argv[1:4]
    validator = None
    try:
        import jsonschema

        with open(schema_path) as f:
            validator = jsonschema.Draft202012Validator(json.load(f))
    except ImportError:
        print("jsonschema not installed; files are not validated", file=sys.stderr)

    h = host()
    written = []
    summary = {"ready": {}, "eval": {}, "correctness": {}}

    for path in sorted(glob.glob(os.path.join(raw, "ready-*.jsonl"))):
        profile = re.search(r"ready-(\w+)\.jsonl$", path).group(1)
        meta = json.load(open(path.replace(".jsonl", ".meta.json")))
        runs = [json.loads(l) for l in open(path) if l.strip()]
        ok = [r for r in runs if "ready_ms" in r]
        failed = len(runs) - len(ok)
        ready = [r["ready_ms"] for r in ok]
        applied = [r["config_applied_ms"] for r in ok if "config_applied_ms" in r]
        after_applied = [r["ready_ms"] - r["config_applied_ms"] for r in ok if "config_applied_ms" in r]
        sdk_version, sdk_commit = sdk_fields(ok[0]["sdk_version"])
        phases = {
            "fetch_decode_parse_done": round(statistics.median(applied), 3),
            "ready_event_after_config": round(statistics.median(after_applied), 3),
            "ready": round(statistics.median(ready), 3),
        }
        obj = {
            "sdk": "dd-trace-java",
            "sdk_version": sdk_version,
            "sdk_commit": sdk_commit,
            "host": h,
            "runtime": runtime(ok[0]["java_version"]),
            "network": {"kind": "staging-cdn", "endpoint": "ufc-server.ff-cdn.datad0g.com", "rtt_ms": None, "throttle": None},
            "profile": profile,
            "measurement": "time_to_ready_cold",
            "workflow": None,
            "exposure_logging": True,
            "phases": phases,
            "n": len(ready),
            "p50": round(pct(ready, 50), 3),
            "p90": round(pct(ready, 90), 3),
            "p99": round(pct(ready, 99), 3),
            "unit": "ms",
            "started_at": meta["started_at"],
            "load_avg_before": load1(meta["uptime_before"]),
            "load_avg_after": load1(meta["uptime_after"]),
        }
        write(out, "time_to_ready_cold-%s.json" % profile, obj, validator, written)
        rss = [r["rss_kb_after_load"] / 1024 for r in ok]
        summary["ready"][profile] = {
            "runs": len(runs),
            "failed_runs": failed,
            "ready_ms": {"p50": obj["p50"], "p90": obj["p90"], "p99": obj["p99"], "min": round(min(ready), 3), "max": round(max(ready), 3)},
            "config_applied_ms_p50": phases["fetch_decode_parse_done"],
            "rss_mb_after_load": {"p50": round(pct(rss, 50), 1), "max": round(max(rss), 1)},
            "heap_used_mb_after_load_p50": round(pct([r["heap_used_bytes_after_load"] / 1048576 for r in ok], 50), 1),
            "config_wire_bytes_gzip": ok[0].get("wire_bytes"),
            "config_decoded_bytes": ok[0].get("decoded_bytes"),
            "ufc_flag_count": ok[0].get("ufc_flag_count"),
            "second_request_ttlb_ms_p50": round(pct([r["wire_ttlb_ms_second_request"] for r in ok if "wire_ttlb_ms_second_request" in r], 50), 3),
            "jvm_uptime_at_main_ms_p50": pct([r["jvm_uptime_at_main_ms"] for r in ok], 50),
            "uptime_before": meta["uptime_before"],
            "uptime_after": meta["uptime_after"],
        }
        summary["correctness"][profile] = ok[-1].get("correctness")

    for path in sorted(glob.glob(os.path.join(raw, "eval-*.json"))):
        if path.endswith(".meta.json"):
            continue
        m = re.search(r"eval-(\w+)-(\w+)\.json$", path)
        profile, source = m.group(1), m.group(2)
        meta = json.load(open(path.replace(".json", ".meta.json")))
        ready_runs = os.path.join(raw, "ready-%s.jsonl" % profile)
        ref = next((json.loads(l) for l in open(ready_runs) if '"sdk_version"' in l), None) if os.path.exists(ready_runs) else None
        sdk_version, sdk_commit = sdk_fields(ref["sdk_version"]) if ref else ("dd-openfeature", "0000000")
        java_version = ref["java_version"] if ref else "21"
        for b in json.load(open(path)):
            p = b["params"]
            pm = b["primaryMetric"]
            hist = pm.get("rawDataHistogram") or []
            n = sum(int(c) for fork in hist for it in fork for _, c in it)
            sp = pm["scorePercentiles"]
            obj = {
                "sdk": "dd-trace-java",
                "sdk_version": sdk_version,
                "sdk_commit": sdk_commit,
                "host": h,
                "runtime": runtime(java_version),
                "network": (
                    {"kind": "staging-cdn", "endpoint": "ufc-server.ff-cdn.datad0g.com", "rtt_ms": None, "throttle": None}
                    if source == "staging"
                    else {"kind": "local-mock", "endpoint": "127.0.0.1 (generated UFC in the CDN format)", "rtt_ms": None, "throttle": None}
                ),
                "profile": profile,
                "measurement": "evaluation",
                "workflow": p["workflow"],
                "exposure_logging": p["exposure"] == "on",
                "phases": {},
                "n": max(n, 1),
                "p50": round(sp["50.0"], 1),
                "p90": round(sp["90.0"], 1),
                "p99": round(sp["99.0"], 1),
                "unit": "ns",
                "started_at": meta["started_at"],
                "load_avg_before": load1(meta["uptime_before"]),
                "load_avg_after": load1(meta["uptime_after"]),
            }
            name = "evaluation-%s-%s-exposure-%s.json" % (profile, p["workflow"], p["exposure"])
            write(out, name, obj, validator, written)
            summary["eval"].setdefault(profile, {})["%s exposure=%s" % (p["workflow"], p["exposure"])] = {
                "n": obj["n"], "p50": obj["p50"], "p90": obj["p90"], "p99": obj["p99"], "p99.9": round(sp["99.9"], 1), "source": source
            }
        summary["eval"].setdefault(profile, {})["_meta"] = meta

    with open(os.path.join(out, "summary.json"), "w") as f:
        json.dump(summary, f, indent=2)
        f.write("\n")
    print("\n".join(written))


if __name__ == "__main__":
    main()
