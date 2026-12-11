#!/usr/bin/env python3
"""Expected variants of the shard-only workflow flags in local UFC files.

The local UFC files get their shard ranges and salts from generate.py, not from staging, so a shard-based
workflow flag can give a different variant than workflows.yaml says. This script computes the variant
for each workflow context from the local file itself, without the SDK: md5("<salt>-<targetingKey>"),
first 4 bytes as a big-endian integer, modulo totalShards. It handles allocations without rules only.

    python3 expected_local.py <workflows.yaml> <ufc.json> [<ufc.json> ...] > expected-local.json
"""
import hashlib
import json
import sys

import yaml


def shard(salt, key, total):
    return int(hashlib.md5(f"{salt}-{key}".encode()).hexdigest()[:8], 16) % total


def variant(flag, key):
    for allocation in flag["allocations"]:
        if allocation.get("rules"):
            return None  # not handled; the caller keeps the workflows.yaml expectation
        for split in allocation["splits"]:
            if all(any(r["start"] <= shard(s["salt"], key, s["totalShards"]) < r["end"] for r in s["ranges"])
                   for s in split["shards"]):
                return split["variationKey"]
    return None


def main():
    workflows = yaml.safe_load(open(sys.argv[1]))
    flags = {}
    for path in sys.argv[2:]:
        flags.update(json.load(open(path))["flags"])
    out = {}
    for wf in workflows["flags"]:
        flag = flags[wf["key"]]
        if any(a.get("rules") for a in flag["allocations"]):
            continue
        out[wf["key"]] = {kind: variant(flag, str(wf["contexts"][kind]["targetingKey"]))
                          for kind in ("matching", "non_matching")}
    json.dump(out, sys.stdout, indent=2)
    print()


if __name__ == "__main__":
    main()
