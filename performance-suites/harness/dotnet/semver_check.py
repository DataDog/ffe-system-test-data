#!/usr/bin/env python3
"""Check SEMVER rules in a profile: the .NET SDK against a small reference evaluator.

  semver_check.py prepare <ufc.json> <contexts.jsonl> <matrix.json>
      Select every flag with a SEMVER_* condition (except JSON flags) and write the input for
      the app's matrix mode.
  semver_check.py compare <ufc.json> <contexts.jsonl> <dotnet-out.json> <report.json>
      Evaluate the same flags and contexts here and compare the variant keys.

Use the configuration that the CDN served, so shard ranges are the backend's. The reference
evaluator implements the UFC rules that the benchmark profiles use: allocation time windows, rules
(any rule, all conditions), the operators in the profiles, and MD5 shards.
"""
import hashlib
import json
import re
import sys
from datetime import datetime, timezone


def load_ufc(path):
    doc = json.load(open(path))
    if "data" in doc:
        doc = doc["data"]["attributes"]
    return doc["flags"]


def load_contexts(path):
    return [json.loads(line) for line in open(path) if line.strip()]


def semver_flags(flags):
    out = []
    for key, flag in flags.items():
        if flag["variationType"] == "JSON":
            continue
        ops = {c["operator"] for a in flag["allocations"] for r in a.get("rules") or [] for c in r["conditions"]}
        if any(o.startswith("SEMVER_") for o in ops):
            out.append({"key": key, "type": flag["variationType"]})
    return out


SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$")


def parse_semver(v):
    m = SEMVER.match(v) if isinstance(v, str) else None
    if not m:
        return None
    pre = m.group(4)
    # SemVer 2.0 precedence: a release sorts after its prereleases.
    pre_key = (1,) if pre is None else (0,) + tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in pre.split("."))
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))), pre_key


def to_str(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def to_num(v):
    if isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def condition(c, attrs, key):
    name, op, want = c["attribute"], c["operator"], c["value"]
    value = attrs.get(name, key if name == "id" else None)
    if op == "IS_NULL":
        return (value is None) == want
    if value is None:
        return False
    if op == "ONE_OF":
        return to_str(value) in want
    if op == "NOT_ONE_OF":
        return to_str(value) not in want
    if op == "MATCHES":
        return re.search(want, to_str(value)) is not None
    if op == "NOT_MATCHES":
        return re.search(want, to_str(value)) is None
    if op in ("LT", "LTE", "GT", "GTE"):
        a, b = to_num(value), to_num(want)
        if a is None or b is None:
            return False
        return {"LT": a < b, "LTE": a <= b, "GT": a > b, "GTE": a >= b}[op]
    if op.startswith("SEMVER_"):
        a, b = parse_semver(value), parse_semver(want[0] if isinstance(want, list) else want)
        if a is None or b is None:
            return False
        return {"SEMVER_EQ": a == b, "SEMVER_NEQ": a != b, "SEMVER_LT": a < b, "SEMVER_LTE": a <= b,
                "SEMVER_GT": a > b, "SEMVER_GTE": a >= b}[op]
    raise ValueError(f"unsupported operator {op}")


def shard(salt, key, total):
    return int.from_bytes(hashlib.md5(f"{salt}-{key}".encode()).digest()[:4], "big") % total


def in_window(alloc, now):
    for field, before in (("startAt", True), ("endAt", False)):
        if alloc.get(field):
            t = datetime.fromisoformat(alloc[field].replace("Z", "+00:00"))
            if (before and now < t) or (not before and now >= t):
                return False
    return True


def evaluate(flag, ctx, now, stats=None):
    if not flag.get("enabled", True):
        return ""
    key, attrs = ctx["targetingKey"], ctx.get("attributes") or {}
    for alloc in flag["allocations"]:
        if not in_window(alloc, now):
            continue
        rules = alloc.get("rules") or []
        if rules and not any(all(condition(c, attrs, key) for c in r["conditions"]) for r in rules):
            continue
        if stats is not None and any(c["operator"].startswith("SEMVER_") for r in rules for c in r["conditions"]):
            stats["semver_allocation_decided"] += 1
        for split in alloc["splits"]:
            if all(any(r["start"] <= shard(s["salt"], key, s["totalShards"]) < r["end"] for r in s["ranges"])
                   for s in split.get("shards") or []):
                return split["variationKey"]
    return ""


def main():
    cmd = sys.argv[1]
    flags = load_ufc(sys.argv[2])
    contexts = load_contexts(sys.argv[3])
    selected = semver_flags(flags)
    if cmd == "prepare":
        json.dump({"flags": selected, "contexts": contexts}, open(sys.argv[4], "w"))
        print(f"{len(selected)} flags with SEMVER conditions, {len(contexts)} contexts")
        return
    dotnet = json.load(open(sys.argv[4]))
    now = datetime.now(timezone.utc)
    mismatches, total, by_kind = [], 0, {"match": 0, "default": 0}
    stats = {"semver_allocation_decided": 0}
    for f in selected:
        got_row = dotnet[f["key"]]
        for i, ctx in enumerate(contexts):
            want = evaluate(flags[f["key"]], ctx, now, stats)
            got = got_row[i]
            total += 1
            by_kind["default" if want == "" else "match"] += 1
            if want != got:
                mismatches.append({"flag": f["key"], "context": i, "targetingKey": ctx["targetingKey"], "expected": want, "dotnet": got})
    report = {"flags": len(selected), "contexts": len(contexts), "evaluations": total, "expected_variant_served": by_kind["match"],
              "expected_default": by_kind["default"],
              "decided_by_semver_rule": stats["semver_allocation_decided"], "mismatches": len(mismatches),
              "mismatched_flags": sorted({m["flag"] for m in mismatches}), "first_mismatches": mismatches[:50]}
    json.dump(report, open(sys.argv[5], "w"), indent=1)
    print(json.dumps({k: v for k, v in report.items() if k != "first_mismatches"})[:2000])


if __name__ == "__main__":
    main()
