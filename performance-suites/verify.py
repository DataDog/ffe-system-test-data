#!/usr/bin/env python3
"""Checks a benchmark environment in staging and records sizes.

For one environment the script:
  1. fetches precompute assignments for the first context of contexts/<profile>.jsonl,
  2. fetches the server rules configuration from the agentless CDN,
  3. counts flags, allocations, conditions, operators and shard ranges, and compares them with
     build/<profile>.stats.json and the workflow flags,
  4. checks that each workflow flag returns its expected variant through precompute.

Credentials: DD_API_KEY (server CDN) and the client token in BENCH_CLIENT_TOKEN (precompute).
A server CDN error is recorded in the report and does not stop the precompute checks.
The script never prints a key. It writes build/verify-<env>.json.

Usage:
  python3 verify.py --env bench-small --profile small
  python3 verify.py --env bench-large --profile large --find-contexts
"""
import argparse
import gzip
import hashlib
import re
import json
import os
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent
BUILD = ROOT / "build"
SITE = "datad0g.com"
PRECOMPUTE_URL = f"https://preview.ff-cdn.{SITE}/precompute-assignments"
SERVER_URL = f"https://ufc-server.ff-cdn.{SITE}/api/v2/feature-flagging/config/rules-based/server"
WORKFLOW_PREFIX = "bench-wf-"


def precompute(token, env, context):
    attributes = {"targetingKey": context["targetingKey"]}
    attributes.update({k: v if isinstance(v, str) else json.dumps(v) for k, v in context["attributes"].items()})
    body = {"data": {"type": "precompute-assignments-request", "attributes": {
        "env": {"dd_env": env}, "source": {"sdk_name": "bench-verify", "sdk_version": "0"},
        "subject": {"targeting_key": context["targetingKey"], "targeting_attributes": attributes}}}}
    start = time.perf_counter()
    response = requests.post(PRECOMPUTE_URL, params={"dd_env": env}, json=body, timeout=60, stream=True, headers={
        "dd-client-token": token, "Content-Type": "application/vnd.api+json", "Accept-Encoding": "gzip"})
    raw = response.raw.read()
    elapsed = (time.perf_counter() - start) * 1000
    response.raise_for_status()
    payload = gzip.decompress(raw) if response.headers.get("content-encoding") == "gzip" else raw
    flags = json.loads(payload)["data"]["attributes"]["flags"]
    return {"bytes": len(payload), "wire_bytes": len(raw),
            "content_encoding": response.headers.get("content-encoding"), "ms": round(elapsed, 1)}, flags


def server_config(api_key, env):
    start = time.perf_counter()
    response = requests.get(SERVER_URL, params={"dd_env": env}, timeout=120, stream=True,
                            headers={"DD-API-KEY": api_key, "Accept-Encoding": "gzip"})
    raw = response.raw.read()
    elapsed = (time.perf_counter() - start) * 1000
    if response.status_code != 200:
        return {"error": f"HTTP {response.status_code}", "ms": round(elapsed, 1)}, None
    body = gzip.decompress(raw) if response.headers.get("content-encoding") == "gzip" else raw
    return {"wire_bytes": len(raw), "bytes": len(body), "content_encoding": response.headers.get("content-encoding"),
            "content_type": response.headers.get("content-type"), "ms": round(elapsed, 1)}, json.loads(body)


def ufc_stats(ufc, prefix):
    flags = {k: v for k, v in ufc["flags"].items() if k.startswith(prefix)}
    ops, attrs, conditions, allocations, ranges_per_flag, list_sizes = {}, set(), 0, 0, [], []
    for flag in flags.values():
        ranges = 0
        for alloc in flag.get("allocations", []):
            allocations += 1
            for rule in alloc.get("rules") or []:
                for c in rule.get("conditions", []):
                    conditions += 1
                    ops[c["operator"]] = ops.get(c["operator"], 0) + 1
                    attrs.add(c["attribute"])
                    if isinstance(c.get("value"), list):
                        list_sizes.append(len(c["value"]))
            for split in alloc.get("splits", []):
                for shard in split.get("shards", []):
                    ranges += len(shard.get("ranges", []))
        ranges_per_flag.append(ranges)
    ranges_per_flag.sort()
    list_sizes.sort()
    pick = lambda xs, p: xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))] if xs else 0
    return {"flags": len(flags), "allocations": allocations, "conditions": conditions,
            "operators": dict(sorted(ops.items())), "distinct_attributes": len(attrs),
            "list_size": {"p50": pick(list_sizes, 50), "p90": pick(list_sizes, 90), "p99": pick(list_sizes, 99),
                          "max": list_sizes[-1] if list_sizes else 0},
            "shard_ranges_per_flag": {"avg": round(sum(ranges_per_flag) / max(1, len(ranges_per_flag)), 2),
                                      "p99": pick(ranges_per_flag, 99), "max": ranges_per_flag[-1] if ranges_per_flag else 0}}


# ---------------------------------------------------------------- local UFC check

def _semver(v):
    core, _, pre = str(v).partition("-")
    parts = [int(x) for x in core.split(".")[:3]] + [0] * (3 - len(core.split(".")[:3]))
    return parts, pre


def _semver_cmp(a, b):
    (ca, pa), (cb, pb) = _semver(a), _semver(b)
    if ca != cb:
        return (ca > cb) - (ca < cb)
    if pa == pb:
        return 0
    if not pa or not pb:
        return 1 if not pa else -1
    return (pa > pb) - (pa < pb)


def _condition(c, attributes):
    value = attributes.get(c["attribute"])
    op, target = c["operator"], c["value"]
    if op == "IS_NULL":
        return (value is None) == target
    if value is None:
        return False
    text = str(value).lower() if isinstance(value, bool) else str(value)
    if op == "ONE_OF":
        return text in target
    if op == "NOT_ONE_OF":
        return text not in target
    if op == "MATCHES":
        return re.search(target, text) is not None
    if op == "NOT_MATCHES":
        return re.search(target, text) is None
    if op.startswith("SEMVER_"):
        try:
            r = _semver_cmp(text, target)
        except ValueError:
            return False
        return {"SEMVER_EQ": r == 0, "SEMVER_NEQ": r != 0, "SEMVER_LT": r < 0, "SEMVER_LTE": r <= 0,
                "SEMVER_GT": r > 0, "SEMVER_GTE": r >= 0}[op]
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return {"LT": number < target, "LTE": number <= target, "GT": number > target, "GTE": number >= target}[op]


def local_variant(flag, targeting_key, attributes):
    """Minimal UFC evaluation: first allocation whose rules match, then first split whose shards match."""
    attributes = {"id": targeting_key, **attributes}
    for alloc in flag["allocations"]:
        rules = alloc.get("rules")
        if rules and not any(all(_condition(c, attributes) for c in r["conditions"]) for r in rules):
            continue
        for split in alloc["splits"]:
            def hit(shard):
                digest = hashlib.md5(f"{shard['salt']}-{targeting_key}".encode()).hexdigest()
                n = int(digest[:8], 16) % shard["totalShards"]
                return any(r["start"] <= n < r["end"] for r in shard["ranges"])
            if all(hit(shard) for shard in split["shards"]):
                return split["variationKey"]
    return None


def check_local_ufc(token, env, path, contexts):
    """Compares the local UFC file with precompute: same variant for every flag and context."""
    ufc = json.loads(Path(path).read_text())
    mismatches, compared = [], 0
    for ctx in contexts:
        _, remote = precompute(token, env, ctx)
        attrs = {k: v for k, v in ctx["attributes"].items()}
        for key, flag in ufc["flags"].items():
            local = local_variant(flag, ctx["targetingKey"], attrs)
            got = (remote.get(key) or {}).get("variationKey")
            compared += 1
            if local != got:
                mismatches.append({"flag": key, "subject": ctx["targetingKey"], "local": local, "staging": got})
    return {"file": str(path), "contexts": len(contexts), "comparisons": compared, "mismatches": mismatches[:20],
            "mismatch_count": len(mismatches)}


def check_workflows(token, env, find):
    import yaml
    spec = yaml.safe_load((ROOT / "workflows.yaml").read_text())
    results = []
    for wf in spec["flags"]:
        c = wf["contexts"]
        for label in ("matching", "non_matching"):
            _, flags = precompute(token, env, c[label])
            got = (flags.get(wf["key"]) or {}).get("variationKey")
            expected = c[f"{label}_variant"]
            results.append({"flag": wf["key"], "context": label, "expected": expected, "got": got, "ok": got == expected})
        if find:
            # Shard-based workflows: list subjects per variant, to choose stable contexts.
            seen = {}
            for i in range(1, 61):
                ctx = {"targetingKey": f"subject-{i:05d}", "attributes": {}}
                _, flags = precompute(token, env, ctx)
                seen.setdefault((flags.get(wf["key"]) or {}).get("variationKey"), []).append(ctx["targetingKey"])
            results.append({"flag": wf["key"], "subjects_by_variant": {k: v[:5] for k, v in seen.items()}})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--env", required=True)
    parser.add_argument("--profile", required=True, choices=["small", "large"])
    parser.add_argument("--find-contexts", action="store_true", help="list subjects per variant for each workflow")
    parser.add_argument("--local-ufc", help="UFC file to compare with precompute, for example ufc/bench-small.json")
    parser.add_argument("--local-contexts", type=int, default=50, help="profile contexts to compare (plus the workflow contexts)")
    args = parser.parse_args()
    token, api_key = os.environ.get("BENCH_CLIENT_TOKEN"), os.environ.get("DD_API_KEY")
    if not token or not api_key:
        sys.exit("BENCH_CLIENT_TOKEN and DD_API_KEY must be set")

    context = json.loads((ROOT / "contexts" / f"{args.profile}.jsonl").read_text().splitlines()[0])
    pre_meta, pre_flags = precompute(token, args.env, context)
    server_meta, ufc = server_config(api_key, args.env)
    prefix = f"bench-{args.profile[0]}-"
    report = {
        "env": args.env, "profile": args.profile, "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "precompute": {**pre_meta, "flags": len(pre_flags),
                       "profile_flags": sum(1 for k in pre_flags if k.startswith(prefix)),
                       "workflow_flags": sum(1 for k in pre_flags if k.startswith(WORKFLOW_PREFIX)),
                       "context": context["targetingKey"]},
        "server": server_meta if ufc is None else {
            **server_meta, "flags_total": len(ufc.get("flags", {})),
            "profile": ufc_stats(ufc, prefix), "workflows": ufc_stats(ufc, WORKFLOW_PREFIX)},
        "spec": json.loads((BUILD / f"{args.profile}.stats.json").read_text()),
        "workflow_checks": check_workflows(token, args.env, args.find_contexts),
    }
    if args.local_ufc:
        import yaml
        wf_contexts = [wf["contexts"][label] for wf in yaml.safe_load((ROOT / "workflows.yaml").read_text())["flags"]
                       for label in ("matching", "non_matching")]
        lines = (ROOT / "contexts" / f"{args.profile}.jsonl").read_text().splitlines()[: args.local_contexts]
        report["local_ufc_check"] = check_local_ufc(token, args.env, args.local_ufc,
                                                    wf_contexts + [json.loads(line) for line in lines])
        print({k: v for k, v in report["local_ufc_check"].items() if k != "mismatches"})
        for m in report["local_ufc_check"]["mismatches"][:5]:
            print("  mismatch", m)
    out = BUILD / f"verify-{args.env}.json"
    out.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({k: report[k] for k in ("precompute", "server")}, indent=2))
    for r in report["workflow_checks"]:
        print(r)
    local_ok = report.get("local_ufc_check", {}).get("mismatch_count", 0) == 0
    return 0 if local_ok and all(r.get("ok", True) for r in report["workflow_checks"]) else 1


if __name__ == "__main__":
    sys.exit(main())
