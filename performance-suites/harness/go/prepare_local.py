#!/usr/bin/env python3
"""Prepare the local UFC inputs for offline runs.

Usage: prepare_local.py SUITES_DIR OUT_DIR

1. Writes OUT_DIR/workflows.local.json: ufc/workflows.json with doLog set as
   staging sets it (true only on allocations that split traffic).
2. Writes OUT_DIR/expected-local.json: the expected variant of each workflow
   case under the local shard ranges. The shard ranges in the local files come
   from local math, so for the 2 shard-based workflows the expectation in
   workflows.yaml (from staging) can differ. The other workflows keep the
   workflows.yaml expectation.
"""
import hashlib
import json
import pathlib
import sys

import yaml


def shard(salt, key, total):
    return int(hashlib.md5(f"{salt}-{key}".encode()).hexdigest()[:8], 16) % total


def split_variant(allocation, key):
    for s in allocation["splits"]:
        if all(any(r["start"] <= shard(sh["salt"], key, sh["totalShards"]) < r["end"] for r in sh["ranges"])
               for sh in s["shards"]):
            return s["variationKey"]
    return None


def main():
    suites, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    ufc = json.loads((suites / "ufc/workflows.json").read_text())
    for f in ufc["flags"].values():
        for a in f["allocations"]:
            a["doLog"] = any(s["shards"] for s in a["splits"])
    (out / "workflows.local.json").write_text(json.dumps(ufc))

    wfs = yaml.safe_load((suites / "workflows.yaml").read_text())["flags"]
    expected = {}
    for w in wfs:
        flag = ufc["flags"][w["key"]]
        sharded = [a for a in flag["allocations"] if any(s["shards"] for s in a["splits"])]
        for name in ("matching", "non_matching"):
            ctx = w["contexts"][name]
            variant = w["contexts"][f"{name}_variant"]
            source = "workflows.yaml"
            # Only rule-free shard allocations have a local expectation that
            # differs from staging; the workflows with rules use none.
            if sharded and all(not a.get("rules") for a in sharded):
                local = split_variant(sharded[0], ctx["targetingKey"])
                if local is not None:
                    variant, source = local, "local shard math"
            expected[f"{w['key']}/{name}"] = {"variant": variant, "source": source,
                                              "staging_variant": w["contexts"][f"{name}_variant"]}
    (out / "expected-local.json").write_text(json.dumps(expected, indent=2) + "\n")


if __name__ == "__main__":
    main()
