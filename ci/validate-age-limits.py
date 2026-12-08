#!/usr/bin/env python3
"""Validate the flag age limit cases against their schema and step rules.

Usage:
    python3 ci/validate-age-limits.py [--schema PATH] [CASE_DIR]

Defaults:
    CASE_DIR = age-limits/cases
    SCHEMA   = schemas/age-limits.schema.json

Checks:
    1. Every *.json file under CASE_DIR is valid JSON without duplicate keys.
    2. Every case validates against the JSON Schema.
    3. The case name matches the filename stem.
    4. The steps start with one launch, the monotonic clock never decreases,
       and the wall clock decreases only at a wallClockChange step.
    5. Requests start once, get at most one response, and complete at most once.
    6. A pending cache read completes once, and only after a pending launch.
    7. A stored request time of kind valid is not after the launch, and one of
       kind future is after it.
    8. An evaluation with an error code has reason ERROR, the default value and
       no variant. Other evaluations have a variant and a value of their type.

It does not recompute the expected results.

Exit codes:
    0 = all valid
    1 = validation errors found
    2 = missing dependencies or bad arguments
"""

import argparse
import json
import sys
from pathlib import Path

try:
    import jsonschema
except ImportError:
    print(
        "ERROR: jsonschema package not installed. Install with: pip install jsonschema",
        file=sys.stderr,
    )
    sys.exit(2)


class DuplicateKeyError(ValueError):
    pass


def reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateKeyError(f"duplicate object key {key!r}")
        result[key] = value
    return result


def matches_type(value, variation_type):
    if variation_type == "boolean":
        return isinstance(value, bool)
    if variation_type == "string":
        return isinstance(value, str)
    if variation_type == "integer":
        return isinstance(value, (int, float)) and not isinstance(value, bool) and float(value).is_integer()
    if variation_type == "float":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if variation_type == "object":
        return isinstance(value, dict)
    return False


def check_steps(data):
    errors = []
    steps = data.get("steps")
    if not isinstance(steps, list) or not steps:
        return errors
    if steps[0].get("op") != "launch":
        errors.append("$.steps[0]: the first step must be launch")
    launches = [i for i, step in enumerate(steps) if step.get("op") == "launch"]
    if len(launches) > 1:
        errors.append(f"$.steps[{launches[1]}]: a case has exactly one launch")

    launch = steps[0] if steps[0].get("op") == "launch" else {}
    pending_read = launch.get("cacheRead") == "pending"
    if pending_read and data.get("cache") is None:
        errors.append("$.steps[0].cacheRead: a pending cache read needs a cache")
    read_completions = [i for i, step in enumerate(steps) if step.get("op") == "cacheReadCompletes"]
    if pending_read and len(read_completions) != 1:
        errors.append("$.steps: a pending cache read needs exactly one cacheReadCompletes step")
    if not pending_read and read_completions:
        errors.append(f"$.steps[{read_completions[0]}]: cacheReadCompletes needs a launch with cacheRead pending")

    if "initializationTimeout" not in data:
        for i, step in enumerate(steps):
            if step.get("op") == "initializationTimeout":
                errors.append(f"$.steps[{i}]: an initializationTimeout step needs the initializationTimeout field")

    started = set()
    answered = set()
    completed = set()
    previous = None
    for i, step in enumerate(steps):
        path = f"$.steps[{i}]"
        at = step.get("at", {})
        if previous is not None:
            if at.get("mono", 0) < previous.get("mono", 0):
                errors.append(f"{path}.at.mono: the monotonic clock must not decrease")
            if at.get("wall", 0) < previous.get("wall", 0) and step.get("op") != "wallClockChange":
                errors.append(f"{path}.at.wall: the wall clock decreases only at a wallClockChange step")
        previous = at

        op = step.get("op")
        request = step.get("request")
        if op == "setEvaluationContext":
            if request in started:
                errors.append(f"{path}.request: request {request!r} already started")
            started.add(request)
        elif op == "response":
            if request not in started:
                errors.append(f"{path}.request: request {request!r} has not started")
            elif request in answered:
                errors.append(f"{path}.request: request {request!r} already has a response")
            answered.add(request)

        expected = step.get("expected")
        if op != "evaluate" and isinstance(expected, dict):
            for completed_request in expected.get("completions", {}):
                if completed_request not in started:
                    errors.append(f"{path}.expected.completions: request {completed_request!r} has not started")
                elif completed_request in completed:
                    errors.append(f"{path}.expected.completions: request {completed_request!r} already completed")
                completed.add(completed_request)

        if op == "evaluate" and isinstance(expected, dict):
            errors.extend(check_evaluation(step, expected, path))
    return errors


def check_evaluation(step, expected, path):
    errors = []
    variation_type = step.get("variationType")
    default_value = step.get("defaultValue")
    if not matches_type(default_value, variation_type):
        errors.append(f"{path}.defaultValue: must match variationType {variation_type!r}")
    if expected.get("errorCode") is not None:
        if expected.get("reason") != "ERROR":
            errors.append(f"{path}.expected.reason: an evaluation with an error code has reason ERROR")
        if expected.get("value") != default_value:
            errors.append(f"{path}.expected.value: an evaluation with an error code returns the default value")
        if expected.get("variant") is not None:
            errors.append(f"{path}.expected.variant: an evaluation with an error code has no variant")
    else:
        if expected.get("reason") == "ERROR":
            errors.append(f"{path}.expected.errorCode: reason ERROR needs an error code")
        if expected.get("variant") is None:
            errors.append(f"{path}.expected.variant: a served value has a variant")
        if not matches_type(expected.get("value"), variation_type):
            errors.append(f"{path}.expected.value: must match variationType {variation_type!r}")
    return errors


def check_stored_time(data):
    cache = data.get("cache")
    steps = data.get("steps")
    if not isinstance(cache, dict) or not isinstance(steps, list) or not steps:
        return []
    stored = cache.get("storedRequestTime", {})
    launch_wall = steps[0].get("at", {}).get("wall")
    kind = stored.get("kind")
    if launch_wall is None or "wall" not in stored:
        return []
    if kind == "valid" and stored["wall"] > launch_wall:
        return ["$.cache.storedRequestTime: kind valid must not be after the launch wall clock; use kind future"]
    if kind == "future" and stored["wall"] <= launch_wall:
        return ["$.cache.storedRequestTime: kind future must be after the launch wall clock"]
    return []


def check_divergences(data):
    errors = []
    steps = data.get("steps", [])
    skipped = {entry.get("platform") for entry in data.get("_skip", [])}
    for i, divergence in enumerate(data.get("knownDivergences", [])):
        if divergence.get("step", 0) >= len(steps):
            errors.append(f"$.knownDivergences[{i}].step: no step has this index")
        if divergence.get("platform") in skipped:
            errors.append(f"$.knownDivergences[{i}].platform: a skipped platform cannot diverge")
    for field in ("_skip", "_include"):
        platforms = [entry.get("platform") for entry in data.get(field, [])]
        if len(platforms) != len(set(platforms)):
            errors.append(f"$.{field}: each platform occurs once")
    return errors


def validate_case(filepath, schema):
    """Validate one case file. Returns a list of error strings."""
    rel = filepath.relative_to(Path.cwd()) if filepath.is_relative_to(Path.cwd()) else filepath
    try:
        data = json.loads(filepath.read_text(encoding="utf-8"), object_pairs_hook=reject_duplicate_keys)
    except json.JSONDecodeError as error:
        return [f"{rel}: invalid JSON: {error}"]
    except DuplicateKeyError as error:
        return [f"{rel}: {error}"]

    errors = []
    validator = jsonschema.Draft202012Validator(schema)
    for error in sorted(validator.iter_errors(data), key=lambda e: tuple(str(p) for p in e.path)):
        json_path = ".".join(str(p) for p in error.absolute_path) or "$"
        errors.append(f"{rel}: schema: {json_path}: {error.message}")
    if errors or not isinstance(data, dict):
        return errors

    if data["name"] != filepath.stem:
        errors.append(f"{rel}: $.name: case name {data['name']!r} does not match filename {filepath.stem!r}")
    errors.extend(f"{rel}: {e}" for e in check_steps(data))
    errors.extend(f"{rel}: {e}" for e in check_stored_time(data))
    errors.extend(f"{rel}: {e}" for e in check_divergences(data))
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("case_dir", nargs="?", default="age-limits/cases")
    parser.add_argument("--schema", default="schemas/age-limits.schema.json")
    args = parser.parse_args()

    case_dir = Path(args.case_dir)
    schema_path = Path(args.schema)
    if not case_dir.is_dir():
        print(f"ERROR: case directory not found: {case_dir}", file=sys.stderr)
        sys.exit(2)
    if not schema_path.is_file():
        print(f"ERROR: schema file not found: {schema_path}", file=sys.stderr)
        sys.exit(2)

    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    cases = sorted(case_dir.rglob("*.json"))
    if not cases:
        print(f"ERROR: no .json files found in {case_dir}", file=sys.stderr)
        sys.exit(1)

    all_errors = []
    valid_count = 0
    names = {}
    for filepath in cases:
        errors = validate_case(filepath, schema)
        if filepath.stem in names:
            errors.append(f"{filepath}: case name also used by {names[filepath.stem]}")
        names[filepath.stem] = filepath
        for error in errors:
            print(f"  FAIL: {error}")
        all_errors.extend(errors)
        valid_count += not errors

    print(f"{valid_count} valid, {len(all_errors)} errors across {len(cases)} age limit cases")
    sys.exit(1 if all_errors else 0)


if __name__ == "__main__":
    main()
