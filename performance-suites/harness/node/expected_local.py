#!/usr/bin/env python3
"""Targeting keys for the shard-only workflow flags in local UFC files.

The local UFC files get their shard salts from generate.py, not from staging, so the workflows.yaml
targeting keys of a shard-only workflow flag can give another variant offline. For each such flag and
context, this script picks the first key "subject-NNNNN" that gives the expected variant of workflows.yaml
in the local file. It computes the variant without the SDK: md5("<salt>-<targetingKey>"), first 4 bytes
as a big-endian integer, modulo totalShards. It handles allocations without rules only.

    python3 expected_local.py <workflows.yaml> <ufc.json> [<ufc.json> ...] > local-keys.json
"""
import hashlib
import json
import sys

import yaml


def shard(salt, key, total):
    return int(hashlib.md5(f"{salt}-{key}".encode()).hexdigest()[:8], 16) % total


def variant(flag, key):
    for allocation in flag["allocations"]:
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
        out[wf["key"]] = {}
        for kind in ("matching", "non_matching"):
            expected = wf["contexts"][f"{kind}_variant"]
            original = str(wf["contexts"][kind]["targetingKey"])
            key = next(f"subject-{i:05d}" for i in range(1, 100_000) if variant(flag, f"subject-{i:05d}") == expected)
            out[wf["key"]][kind] = {
                "targetingKey": key,
                "expected_variant": expected,
                "workflows_yaml_targeting_key": original,
                "workflows_yaml_key_local_variant": variant(flag, original),
                "note": "keys chosen for local UFC shard salts",
            }
    json.dump(out, sys.stdout, indent=2)
    print()


if __name__ == "__main__":
    main()
