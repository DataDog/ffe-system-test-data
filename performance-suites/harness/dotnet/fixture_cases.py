#!/usr/bin/env python3
"""Write a cases file from the repo's evaluation-cases fixtures (expected value, no variant).

Usage: fixture_cases.py <out.json> <evaluation-cases/*.json>...
Only fixtures with a scalar expected value and no error are used.
"""
import json
import os
import sys


def fmt(v):
    if isinstance(v, bool):
        return str(v).lower()
    if isinstance(v, float):
        return repr(v)
    return str(v)


cases = []
for path in sys.argv[2:]:
    for i, fx in enumerate(json.load(open(path))):
        value = fx["result"]["value"]
        if fx["variationType"] == "JSON" or isinstance(value, (dict, list)) or fx["result"].get("error"):
            continue
        if fx["variationType"] == "INTEGER" and isinstance(value, float):
            value = int(value)
        cases.append({
            "name": f"{os.path.basename(path)}#{i}",
            "flag": fx["flag"],
            "type": fx["variationType"],
            "context": {"targetingKey": fx.get("targetingKey") or "", "attributes": fx.get("attributes") or {}},
            "expected_value": fmt(value),
            "default_value": fmt(fx["defaultValue"]),
        })
json.dump(cases, open(sys.argv[1], "w"), indent=1)
