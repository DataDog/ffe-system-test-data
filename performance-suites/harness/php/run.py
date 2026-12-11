#!/usr/bin/env python3
"""First-pass benchmark runner for the PHP server SDK (dd-trace-php + OpenFeature provider).

Every timed run is one container pinned to the benchmark cores. The runner takes the shared
workspace lock for each timed run, waits until the 1-minute load average is below the limit,
and records `uptime` before and after the run.

Usage:
  run.py --profile small --env-file <file with DD_API_KEY=...> [--what bytes,ttr-cli,ttr-fpm,eval]

The env file goes to docker with --env-file. The runner never reads or prints the key.
"""

import argparse
import datetime
import json
import os
import pathlib
import platform
import shlex
import statistics
import subprocess
import sys

import yaml

HERE = pathlib.Path(__file__).resolve().parent
SUITES = HERE.parents[1]
RESULTS = SUITES / "results" / "2026-12-first-pass" / "php"
IMAGE = "ffe-perf-php:2.0.0"
SDK_VERSION = "2.0.0"
SDK_COMMIT = "40e4fb9be4eed6cf108dae79583b3817323a7081"
LOCK = "/tmp/ffe-perf-ws.lock"
CPUSET = "2,3"
LOAD_LIMIT = 2.0
SITE = "datad0g.com"
CDN_HOST = "ufc-server.ff-cdn." + SITE
CDN_PATH = "/api/v2/feature-flagging/config/rules-based/server"
RUNTIME_LABEL = "container 2 vCPU 4 GB"
DOCKER = ["docker", "run", "--rm", "--cpuset-cpus=" + CPUSET, "--cpus=2", "--memory=4g"]
PHP_CLI = "PHP 8.3.37 CLI, ddtrace 2.0.0, open-feature/sdk 2.4.0"
PHP_FPM = "PHP 8.3.37 PHP-FPM (pm static, 2 workers), ddtrace 2.0.0, open-feature/sdk 2.4.0"


def host_info():
    model = pathlib.Path("/sys/devices/virtual/dmi/id/product_name").read_text().strip()
    cpu = next(l.split(":", 1)[1].strip() for l in open("/proc/cpuinfo") if l.startswith("model name"))
    mem_kb = int(next(l.split()[1] for l in open("/proc/meminfo") if l.startswith("MemTotal")))
    os_name = next(l.split("=", 1)[1].strip().strip('"') for l in open("/etc/os-release") if l.startswith("PRETTY_NAME"))
    return {"model": model, "cpu": cpu, "cores": os.cpu_count(), "memory_gb": round(mem_kb / 1024 / 1024, 1),
            "os": f"{os_name}, kernel {platform.release()}"}


def parse_load(up):
    if not up or "load average:" not in up:
        return None
    return float(up.split("load average:")[1].split(",")[0])


def timed(cmd, max_wait_s=3600):
    """Runs cmd under the workspace lock, after the 1-minute load average drops below the limit.

    The lock is held while the runner waits for the load, so no other session starts a timed run.
    """
    gate = (
        f"t=0; while [ \"$(awk '{{print ($1 < {LOAD_LIMIT})}}' /proc/loadavg)\" != 1 ]; do "
        f"t=$((t+5)); if [ $t -gt {max_wait_s} ]; then echo LOADWAIT_TIMEOUT >&2; break; fi; sleep 5; done; "
        "echo \"UPTIME_BEFORE $(uptime)\" >&2; "
    )
    script = gate + shlex.join(cmd) + "; rc=$?; echo \"UPTIME_AFTER $(uptime)\" >&2; exit $rc"
    p = subprocess.run(["flock", LOCK, "sh", "-c", script], capture_output=True, text=True)
    meta = {"uptime_before": None, "uptime_after": None, "load_wait_timeout": False}
    err = []
    for line in p.stderr.splitlines():
        if line.startswith("UPTIME_BEFORE "):
            meta["uptime_before"] = line[len("UPTIME_BEFORE "):]
            meta["started_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
        elif line.startswith("UPTIME_AFTER "):
            meta["uptime_after"] = line[len("UPTIME_AFTER "):]
        elif line == "LOADWAIT_TIMEOUT":
            meta["load_wait_timeout"] = True
        else:
            err.append(line)
    if p.returncode != 0:
        sys.stderr.write("\n".join(err[-40:]) + "\n")
        raise SystemExit(f"timed run failed: rc={p.returncode}")
    meta["started_at"] = meta.get("started_at") or datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    meta["load_avg_before"] = parse_load(meta["uptime_before"])
    meta["load_avg_after"] = parse_load(meta["uptime_after"])
    meta["stderr_tail"] = err[-10:]
    return p.stdout, meta


def docker_cmd(profile, env_file, work, extra_env, args):
    cmd = DOCKER + ["--env-file", str(env_file), "-v", f"{work}:/inputs:ro",
                    "-e", "BENCH_WORKFLOWS=/inputs/workflows.json",
                    "-e", "DD_FEATURE_FLAGS_CONFIGURATION_SOURCE=agentless",
                    "-e", f"DD_SITE={SITE}", "-e", f"DD_ENV=bench-{profile}",
                    "-e", "DD_SERVICE=ffe-perf-php", "-e", "DD_TRACE_LOG_LEVEL=error"]
    for k, v in extra_env.items():
        cmd += ["-e", f"{k}={v}"]
    return cmd + [IMAGE] + args


def pct(values, q):
    s = sorted(values)
    return s[int(q * (len(s) - 1))]


def summarize_ms(ns_values):
    ms = [v / 1e6 for v in ns_values]
    return {"n": len(ms), "p50": round(pct(ms, .5), 3), "p90": round(pct(ms, .9), 3),
            "p99": round(pct(ms, .99), 3), "unit": "ms"}


def base_result(profile, measurement, runtime_name, exposure, rtt_ms, workflow=None):
    return {
        "sdk": "dd-trace-php", "sdk_version": SDK_VERSION, "sdk_commit": SDK_COMMIT,
        "host": host_info(),
        "runtime": {"kind": "container", "name": f"{RUNTIME_LABEL}; {runtime_name}",
                    "cpu_limit": 2, "memory_limit_mb": 4096},
        "network": {"kind": "staging-cdn", "endpoint": CDN_HOST, "rtt_ms": rtt_ms, "throttle": None},
        "profile": profile, "measurement": measurement, "workflow": workflow,
        "exposure_logging": exposure,
    }


def with_run_meta(r, first, last):
    r["started_at"] = first["started_at"]
    r["load_avg_before"] = first["load_avg_before"]
    r["load_avg_after"] = last["load_avg_after"]
    return r


def write(name, result, detail):
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / f"{name}.json").write_text(json.dumps(result, indent=2) + "\n")
    raw = RESULTS / "raw"
    raw.mkdir(exist_ok=True)
    (raw / f"{name}.detail.json").write_text(json.dumps(detail, indent=2) + "\n")
    print(f"wrote {name}: n={result['n']} p50={result['p50']} p90={result['p90']} p99={result['p99']} {result['unit']}")


def median_memory(rows):
    return {k: statistics.median(r[k] for r in rows) for k in rows[0]}


def run_bytes(profile, env_file, work):
    """Config bytes on the wire: the same request the sidecar sends, with gzip accepted.

    It also saves the decoded payload for the exposure-off evaluation run.
    """
    script = (
        f'url="https://{CDN_HOST}{CDN_PATH}?dd_env=bench-{profile}"; '
        'curl -sS -o /tmp/c.body -H "DD-API-KEY: $DD_API_KEY" -H "Accept-Encoding: gzip" -D /tmp/c.hdr '
        '-w \'{"http":%{http_code},"wire_bytes":%{size_download},"connect_s":%{time_connect},'
        '"tls_s":%{time_appconnect},"ttfb_s":%{time_starttransfer},"total_s":%{time_total}}\' "$url"; echo; '
        'if grep -qi "^content-encoding: *gzip" /tmp/c.hdr; then gzip -dc /tmp/c.body > /out/cdn.json; '
        'else cp /tmp/c.body /out/cdn.json; fi; wc -c < /out/cdn.json; '
        'grep -i "^content-encoding" /tmp/c.hdr || echo none'
    )
    out_dir = work / f"cdn-{profile}"
    out_dir.mkdir(exist_ok=True)
    os.chmod(out_dir, 0o777)
    cmd = DOCKER + ["--env-file", str(env_file), "-v", f"{out_dir}:/out", IMAGE, "sh", "-c", script]
    out, meta = timed(cmd)
    lines = out.strip().splitlines()
    info = json.loads(lines[0])
    info["decoded_bytes"] = int(lines[1])
    info["content_encoding"] = lines[2].strip()
    info.update(meta)
    return info, out_dir / "cdn.json"


def make_nolog(cdn_json, dest):
    """Copies the CDN payload with doLog=false on every allocation. Returns the count changed."""
    doc = json.loads(cdn_json.read_text())
    ufc = doc.get("data", {}).get("attributes", doc) if isinstance(doc.get("data"), dict) else doc
    changed = 0
    for flag in ufc.get("flags", {}).values():
        for alloc in flag.get("allocations", []):
            if alloc.get("doLog", True):
                changed += 1
            alloc["doLog"] = False
    dest.write_text(json.dumps(doc))
    return changed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", required=True, choices=["small", "large"])
    ap.add_argument("--env-file", required=True)
    ap.add_argument("--what", default="bytes,ttr-cli,ttr-fpm,eval")
    ap.add_argument("--runs", type=int, default=20)
    ap.add_argument("--iterations", type=int, default=100000)
    ap.add_argument("--warmup", type=int, default=10000)
    ap.add_argument("--workflows", default=str(SUITES / "workflows.yaml"))
    ap.add_argument("--work", default=os.environ.get("BENCH_WORK", "/tmp/ffe-perf-php"))
    a = ap.parse_args()
    p = a.profile
    work = pathlib.Path(a.work) / p
    work.mkdir(parents=True, exist_ok=True)
    (work / "workflows.json").write_text(json.dumps(yaml.safe_load(pathlib.Path(a.workflows).read_text())))
    env_file = pathlib.Path(a.env_file)
    what = set(a.what.split(","))

    bytes_path = work / "bytes.json"
    if "bytes" in what:
        info, cdn_json = run_bytes(p, env_file, work)
        info["nolog_allocations_changed"] = make_nolog(cdn_json, work / "ufc-nolog.json")
        bytes_path.write_text(json.dumps(info, indent=2))
        print(f"bytes {p}: http={info['http']} wire={info['wire_bytes']} decoded={info['decoded_bytes']} "
              f"encoding={info['content_encoding']} connect={info['connect_s']}s")
    bytes_info = json.loads(bytes_path.read_text()) if bytes_path.exists() else None
    rtt_ms = round(bytes_info["connect_s"] * 1000, 2) if bytes_info else None

    if "ttr-cli" in what:
        runs = []
        for _ in range(a.runs):
            out, meta = timed(docker_cmd(p, env_file, work, {}, ["php", "/bench/app/ttr_cli.php"]))
            runs.append({**json.loads(out.strip().splitlines()[-1]), **meta})
        ok = [r for r in runs if r["ready"]]
        res = base_result(p, "time_to_ready_cold", PHP_CLI, True, rtt_ms)
        res["phases"] = {
            "provider_init": round(statistics.median(r["provider_init_ns"] for r in ok) / 1e6, 3),
            "first_evaluation": round(statistics.median(r["first_eval_ns"] for r in ok) / 1e6, 3),
            "php_request_start_to_ready": round(statistics.median(r["request_start_to_ready_ns"] for r in ok) / 1e6, 3),
        }
        res.update(summarize_ms([r["ttr_ns"] for r in ok]))
        write(f"{p}-time_to_ready_cold-cli", with_run_meta(res, runs[0], runs[-1]), {
            "not_ready_runs": len(runs) - len(ok),
            "check_mismatches": [c for r in runs for c in r["checks"] if not c["ok"]],
            "config_bytes": bytes_info,
            "memory_after_load_median": median_memory([r["memory_after_load"] for r in ok]),
            "runs": runs,
        })

    if "ttr-fpm" in what:
        runs = []
        for _ in range(a.runs):
            out, meta = timed(docker_cmd(p, env_file, work, {}, ["sh", "/bench/app/fpm_run.sh"]))
            runs.append({"requests": [json.loads(l) for l in out.splitlines() if l.startswith("{")], **meta})
        for label, meas in (("first", "time_to_ready_cold"), ("later", "time_to_ready_warm")):
            reqs = [next(q for q in r["requests"] if q["label"] == label) for r in runs]
            ok = [q for q in reqs if q["server"]["ready"]]
            res = base_result(p, meas, PHP_FPM, True, rtt_ms)
            res["phases"] = {
                "php_request_start_to_ready": round(statistics.median(q["server"]["request_start_to_ready_ns"] for q in ok) / 1e6, 3),
                "fastcgi_request_wall": round(statistics.median(q["client_wall_ns"] for q in ok) / 1e6, 3),
                "fpm_start_to_response": round(statistics.median(q["since_fpm_start_ns"] for q in ok) / 1e6, 3),
            }
            res.update(summarize_ms([q["server"]["ttr_ns"] for q in ok]))
            second = [q for r in runs for q in r["requests"] if q["label"].startswith("second")]
            write(f"{p}-{meas}-fpm", with_run_meta(res, runs[0], runs[-1]), {
                "request": label,
                "not_ready_runs": len(reqs) - len(ok),
                "check_mismatches": [c for q in reqs for c in q["server"].get("checks", []) if not c["ok"]],
                "second_requests_ttr_ms": summarize_ms([q["server"]["ttr_ns"] for q in second if q["server"]["ready"]]),
                "config_bytes": bytes_info,
                "memory_after_load_median": median_memory([q["server"]["memory_after_load"] for q in ok]),
                "runs": runs,
            })

    if "eval" in what:
        for exposure in ("on", "off"):
            env = {}
            if exposure == "off":
                if not (work / "ufc-nolog.json").exists():
                    print("exposure off: no doLog=false payload; run --what bytes first", file=sys.stderr)
                    continue
                # No SDK setting turns exposures off. This run loads the same CDN payload with
                # doLog=false on every allocation, through the offline source. Same native engine.
                env = {"DD_FEATURE_FLAGS_CONFIGURATION_SOURCE": "offline",
                       "BENCH_OFFLINE_CONFIG": "/inputs/ufc-nolog.json"}
            args = ["php", "/bench/app/eval_bench.php", str(a.iterations), str(a.warmup), exposure]
            out, meta = timed(docker_cmd(p, env_file, work, env, args))
            run = json.loads(out.strip().splitlines()[-1])
            for row in run["results"]:
                name = f"{p}-evaluation-{row['flag'].removeprefix('bench-wf-')}-exposure-{exposure}"
                if "samples_ns" not in row:
                    print(f"{name}: NO NUMBER ({row['skipped']}): {json.dumps(row['checks'])}", file=sys.stderr)
                    (RESULTS / "raw").mkdir(parents=True, exist_ok=True)
                    (RESULTS / "raw" / f"{name}.mismatch.json").write_text(json.dumps({**row, **meta}, indent=2) + "\n")
                    continue
                s = row["samples_ns"]
                res = base_result(p, "evaluation", PHP_CLI + "; OpenFeature client get<Type>Value",
                                  exposure == "on", rtt_ms, row["flag"])
                if exposure == "off":
                    res["network"] = {"kind": "offline", "endpoint": f"{CDN_HOST} payload loaded offline with doLog=false",
                                      "rtt_ms": None, "throttle": None}
                res["phases"] = {}
                res.update({"n": row["iterations"], "p50": round(s["p50"] / 1000, 3), "p90": round(s["p90"] / 1000, 3),
                            "p99": round(s["p99"] / 1000, 3), "unit": "us"})
                write(name, with_run_meta(res, meta, meta), {
                    **row, **meta, "timer_overhead_ns": run["timer_overhead_ns"],
                    "exposure_flush": run["exposure_flush"], "memory_after_load": run["memory_after_load"],
                })


if __name__ == "__main__":
    main()
