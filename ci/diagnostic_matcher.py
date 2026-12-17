"""Reference structural matcher for opt-in SDK diagnostic envelope templates.

This module does not change legacy exposure/evaluation subset matching and does
not validate the wire schema. Consumers must validate captured envelopes too.
"""

import math


def template_errors(template, path="$", *, envelope=True):
    """Reject null, non-JSON values and undefined reserved string tokens."""
    errors = []

    def visit(value, location):
        if value is None:
            errors.append(f"{location}: diagnostic templates cannot contain null")
        elif isinstance(value, str):
            if value.startswith("$") and value != "$any":
                errors.append(f"{location}: unknown reserved token {value!r}")
        elif type(value) is float:
            if not math.isfinite(value):
                errors.append(f"{location}: number must be finite")
        elif type(value) in (bool, int):
            pass
        elif isinstance(value, dict):
            for key, child in value.items():
                if not isinstance(key, str):
                    errors.append(f"{location}: object keys must be strings")
                visit(child, f"{location}.{key}")
        elif isinstance(value, list):
            for index, child in enumerate(value):
                visit(child, f"{location}[{index}]")
        else:
            errors.append(f"{location}: not a JSON value")

    visit(template, path)
    if envelope:
        if not isinstance(template, dict) or set(template) != {"type", "schema_version", "payload"}:
            errors.append(f"{path}: expected a full diagnostic envelope")
        else:
            if template["type"] != "sdk_diagnostic":
                errors.append(f"{path}.type: must be sdk_diagnostic")
            version = template["schema_version"]
            if type(version) not in (int, float) or version != 1:
                errors.append(f"{path}.schema_version: must be 1")
            payload = template["payload"]
            event = payload.get("event_type") if isinstance(payload, dict) else None
            if event not in ("sdk_initialization", "configuration_load", "provider_error"):
                errors.append(f"{path}.payload.event_type: unknown diagnostic event type")
    return errors


def _matches(actual, template):
    if isinstance(template, str) and template == "$any":
        if actual is None:
            return False
        if isinstance(actual, (str, dict, list)):
            return len(actual) > 0
        if type(actual) is float:
            return math.isfinite(actual)
        return type(actual) in (bool, int)
    if isinstance(template, dict):
        return (isinstance(actual, dict) and actual.keys() == template.keys()
                and all(_matches(actual[key], value) for key, value in template.items()))
    if isinstance(template, list):
        return (isinstance(actual, list) and len(actual) == len(template)
                and all(_matches(a, t) for a, t in zip(actual, template)))
    if type(template) in (int, float):
        return (type(actual) in (int, float)
                and (type(actual) is int or math.isfinite(actual)) and actual == template)
    return type(actual) is type(template) and actual == template


def matches_template(actual, template):
    """Match a JSON subtree; invalid templates raise ValueError, never match."""
    errors = template_errors(template, envelope=False)
    if errors:
        raise ValueError("; ".join(errors))
    return _matches(actual, template)


def assert_diagnostics(actual, templates, *, ordered=False):
    """Require a bijection between envelopes and templates, or raise AssertionError.

    Unordered matching uses augmenting paths, not greedy consumption: a broad
    template must not steal the only event that can satisfy a narrow template.
    Repeated identical templates describe multiple occurrences of that event.
    """
    for index, template in enumerate(templates):
        errors = template_errors(template, f"diagnostics[{index}]")
        if errors:
            raise ValueError("; ".join(errors))
    if len(actual) != len(templates):
        raise AssertionError(f"Expected {len(templates)} diagnostics, received {len(actual)}")
    if ordered:
        for index, (event, template) in enumerate(zip(actual, templates)):
            if not _matches(event, template):
                raise AssertionError(f"Diagnostic {index} does not match its ordered template")
        return

    candidates = [[index for index, event in enumerate(actual) if _matches(event, template)]
                  for template in templates]
    owners = {}

    def assign(template_index, visited):
        for event_index in candidates[template_index]:
            if event_index in visited:
                continue
            visited.add(event_index)
            if event_index not in owners or assign(owners[event_index], visited):
                owners[event_index] = template_index
                return True
        return False

    for index in range(len(templates)):
        if not assign(index, set()):
            raise AssertionError(f"No exhaustive one-to-one diagnostic matching; template {index} unmatched")
