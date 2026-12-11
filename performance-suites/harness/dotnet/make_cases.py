#!/usr/bin/env python3
"""Write the benchmark cases file from workflows.yaml.

Each workflow gives two cases: the matching context and the non-matching context, each with its
expected variant. Usage: make_cases.py <workflows.yaml> <out.json> [--matching-only]
"""
import json
import sys

import yaml


def main():
    src, out = sys.argv[1], sys.argv[2]
    matching_only = "--matching-only" in sys.argv
    doc = yaml.safe_load(open(src))
    cases = []
    for flag in doc["flags"]:
        ctx = flag["contexts"]
        kinds = ["matching"] if matching_only else ["matching", "non_matching"]
        for kind in kinds:
            cases.append({
                "name": f"{flag['key']}:{kind}",
                "flag": flag["key"],
                "type": flag["value_type"],
                "context": ctx[kind],
                "expected_variant": ctx[f"{kind}_variant"],
            })
    json.dump(cases, open(out, "w"), indent=1)


if __name__ == "__main__":
    main()
