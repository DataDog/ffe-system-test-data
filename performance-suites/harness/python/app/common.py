"""Shared helpers for the Python Flags SDK benchmark: workflows, contexts and phase marks."""

import os
import time

import yaml


WORKFLOWS_PATH = os.environ.get("BENCH_WORKFLOWS", "/suites/workflows.yaml")

# Phase marks in time.perf_counter_ns(). install_phase_marks() fills them.
MARKS = {}
RESPONSE = {}


def load_workflows(path=WORKFLOWS_PATH):
    with open(path) as f:
        return yaml.safe_load(f)["flags"]


def evaluation_context(raw):
    from openfeature.evaluation_context import EvaluationContext

    return EvaluationContext(targeting_key=raw.get("targetingKey"), attributes=dict(raw.get("attributes") or {}))


def resolver(client, value_type):
    """Return the typed OpenFeature details call for a workflow value type."""
    return {
        "BOOLEAN": (client.get_boolean_details, False),
        "STRING": (client.get_string_details, ""),
        "INTEGER": (client.get_integer_details, 0),
        "NUMERIC": (client.get_float_details, 0.0),
        "JSON": (client.get_object_details, {}),
    }[value_type]


def cases(workflows):
    """Yield (workflow, context kind, context, expected variant) for both contexts of each workflow."""
    for wf in workflows:
        c = wf["contexts"]
        yield wf, "matching", c["matching"], c["matching_variant"]
        yield wf, "non_matching", c["non_matching"], c["non_matching_variant"]


def install_phase_marks():
    """Wrap ddtrace internals to mark config download done and parse done.

    download_done: the first HTTP 200 body from the agentless endpoint is read.
    parse_done: the native evaluator holds the parsed configuration.
    The wrappers add one function call per poll and do not touch evaluation.
    """
    from ddtrace.internal.openfeature import _agentless_source
    from ddtrace.internal.openfeature import _native

    original_request = _agentless_source.AgentlessConfigurationSource._request

    def request(self):
        MARKS.setdefault("request_start", time.perf_counter_ns())
        response = original_request(self)
        if response.status == 200 and "download_done" not in MARKS:
            MARKS["download_done"] = time.perf_counter_ns()
            RESPONSE.update(
                status=response.status,
                wire_bytes=len(response.body or b""),
                content_encoding=response.content_encoding,
            )
        elif "download_done" not in MARKS:
            RESPONSE.setdefault("non_200", []).append(response.status)
        return response

    _agentless_source.AgentlessConfigurationSource._request = request

    original_process = _native.process_ffe_configuration

    def process(config):
        MARKS.setdefault("native_parse_start", time.perf_counter_ns())
        ok = original_process(config)
        if ok and "parse_done" not in MARKS:
            MARKS["parse_done"] = time.perf_counter_ns()
            RESPONSE["flag_count"] = len(config.get("flags") or {})
        return ok

    _native.process_ffe_configuration = process


def rss_bytes():
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    return None
