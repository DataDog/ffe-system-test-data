#!/usr/bin/env python3
"""Validate the static shape of the UFC protobuf decoding vectors."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import NoReturn


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
VECTORS_PATH = Path("ufc-protobuf-decoding") / "decoding-vectors.json"
MESSAGE = "datadog.ffe.flagging.ufc.v1.FlagsConfiguration"
REFERENCE = {"implementation": "SwiftProtobuf", "version": "1.41.0"}
OUTCOMES = frozenset({"accepted", "rejected"})
HEX = re.compile(r"(?:[0-9a-f]{2})*")


class VectorValidationError(ValueError):
    """The vectors file is valid JSON but violates the documented format."""


def _fail(message: str) -> NoReturn:
    raise VectorValidationError(f"{VECTORS_PATH}: {message}")


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise VectorValidationError(f"duplicate object key {key!r}")
        result[key] = value
    return result


def _load(root: Path) -> object:
    try:
        return json.loads((root / VECTORS_PATH).read_text(encoding="utf-8"), object_pairs_hook=_reject_duplicate_keys)
    except json.JSONDecodeError as error:
        _fail(f"invalid JSON at line {error.lineno}, column {error.colno}: {error.msg}")
    except VectorValidationError as error:
        _fail(str(error))


def _check_keys(location: str, value: object, required: set[str]) -> dict[str, object]:
    if not isinstance(value, dict):
        _fail(f"{location} must be an object")
    missing = sorted(required.difference(value))
    if missing:
        _fail(f"{location} is missing {', '.join(missing)}")
    unknown = sorted(set(value).difference(required))
    if unknown:
        _fail(f"{location} has unknown fields {', '.join(unknown)}")
    return value


def _validate_case(index: int, case: object) -> tuple[str, str]:
    case = _check_keys(f"cases[{index}]", case, {"name", "input", "expected"})
    name = case["name"]
    if not isinstance(name, str) or not name:
        _fail(f"cases[{index}].name must be a non-empty string")
    location = f"case {name!r}"
    if not isinstance(case["input"], str) or not HEX.fullmatch(case["input"]):
        _fail(f"{location} input must be lowercase hex, two digits for each byte")
    expected = _check_keys(f"{location} expected", case["expected"], {"outcome"})
    if not isinstance(expected["outcome"], str) or expected["outcome"] not in OUTCOMES:
        _fail(f"{location} expected.outcome must be accepted or rejected")
    return name, case["input"]


def validate(root: Path) -> int:
    vectors = _check_keys("top-level value", _load(root), {"message", "reference", "cases"})
    if vectors["message"] != MESSAGE:
        _fail(f"message must be {MESSAGE}")
    reference = _check_keys("reference", vectors["reference"], {"implementation", "version"})
    if not all(isinstance(reference[key], str) and reference[key] for key in ("implementation", "version")):
        _fail("reference.implementation and reference.version must be non-empty strings")
    if reference != REFERENCE:
        _fail(f"reference must be {REFERENCE['implementation']} {REFERENCE['version']}")

    cases = vectors["cases"]
    if not isinstance(cases, list) or not cases:
        _fail("cases must be a non-empty array")
    names: set[str] = set()
    inputs: dict[str, str] = {}
    for index, case in enumerate(cases):
        name, input_hex = _validate_case(index, case)
        if name in names:
            _fail(f"case name {name!r} is repeated")
        if input_hex in inputs:
            _fail(f"case {name!r} has the same input as case {inputs[input_hex]!r}")
        names.add(name)
        inputs[input_hex] = name

    print(f"Validated {len(cases)} UFC protobuf decoding vectors.")
    return len(cases)


if __name__ == "__main__":
    try:
        validate(REPOSITORY_ROOT)
    except VectorValidationError as error:
        raise SystemExit(f"UFC protobuf decoding validation failed: {error}") from error
