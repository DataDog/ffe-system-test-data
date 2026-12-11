"""One cold start: provider init to READY over agentless CDN delivery. Prints one JSON line."""

import json
import sys
import time

t_process = time.perf_counter_ns()

import common  # noqa: E402


def main():
    t_import_start = time.perf_counter_ns()
    from openfeature import api
    from ddtrace.openfeature import DataDogProvider
    import ddtrace

    common.install_phase_marks()
    t_import_done = time.perf_counter_ns()
    rss_before = common.rss_bytes()

    # Timer starts at provider init.
    t0 = time.perf_counter_ns()
    provider = DataDogProvider()
    t_constructed = time.perf_counter_ns()
    error = None
    try:
        api.set_provider_and_wait(provider)
    except Exception as e:  # report, do not hide, a provider error
        error = f"{type(e).__name__}: {e}"
    t_ready = time.perf_counter_ns()

    rss_after = common.rss_bytes()
    status = str(api.get_client().get_provider_status())

    # One evaluation proves the configuration is usable; it is outside the timer.
    probe = None
    try:
        wf = common.load_workflows()[0]
        call, default = common.resolver(api.get_client(), wf["value_type"])
        d = call(wf["key"], default, common.evaluation_context(wf["contexts"]["matching"]))
        probe = {"flag": wf["key"], "variant": d.variant, "expected": wf["contexts"]["matching_variant"]}
    except Exception as e:
        probe = {"error": f"{type(e).__name__}: {e}"}

    def ms(t):
        return None if t is None else (t - t0) / 1e6

    out = {
        "ddtrace_version": ddtrace.__version__,
        "python": sys.version.split()[0],
        "import_ms": (t_import_done - t_import_start) / 1e6,
        "process_to_import_done_ms": (t_import_done - t_process) / 1e6,
        "constructed_ms": ms(t_constructed),
        "request_start_ms": ms(common.MARKS.get("request_start")),
        "download_done_ms": ms(common.MARKS.get("download_done")),
        "parse_done_ms": ms(common.MARKS.get("parse_done")),
        "ready_ms": ms(t_ready),
        "provider_status": status,
        "error": error,
        "rss_before_init_bytes": rss_before,
        "rss_after_ready_bytes": rss_after,
        "response": common.RESPONSE,
        "probe": probe,
    }
    print("RESULT " + json.dumps(out), flush=True)
    api.shutdown()


if __name__ == "__main__":
    main()
