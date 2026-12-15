#!/usr/bin/env python3
"""Prints one table of case counts per implementation and every difference
from the corpus, and appends it to the GitHub step summary.

Usage:
    python3 ci/conformance/summary.py REPORT_FOLDER

A missing report means that its job did not finish; it counts as a failure.
"""
import collections
import json
import os
from pathlib import Path
import sys

IMPLEMENTATIONS = ["libdd-rc", "browser", "android", "ios"]


def main(folder):
    reports = {}
    for path in Path(folder).rglob("*.json"):
        report = json.loads(path.read_text())
        reports[report["implementation"]] = report
    lines = ["## Chain corpus conformance", "", "| Implementation | Ref | Commit | Cases | Differences | Known |",
             "| --- | --- | --- | --- | --- | --- |"]
    failed = False
    for name in IMPLEMENTATIONS:
        report = reports.get(name)
        if report is None:
            lines.append(f"| {name} | | | no report | the job did not finish | |")
            failed = True
            continue
        count = len(report["differences"])
        failed = failed or count > 0 or report["cases"] == 0 or bool(report.get("failures")) \
            or bool(report.get("coverage"))
        commit = f"`{report['commit'][:9]}`" if report.get("commit") else ""
        lines.append(f"| {name} | `{report['ref']}` | {commit} | {report['cases']} | {count} "
                     f"| {len(report.get('known', []))} |")
    for name in IMPLEMENTATIONS:
        report = reports.get(name)
        for failure in (report or {}).get("failures", []):
            lines += ["", f"- **{name}:** {failure}"]
        for kind, cases in (report or {}).get("coverage", {}).items():
            lines += ["", f"- **{name}:** {kind} cases ({len(cases)}): " + ", ".join(f"`{c}`" for c in cases[:20])]
        if not report or not report["differences"]:
            continue
        lines += ["", f"### {name}: {len(report['differences'])} differences", ""]
        if any("rule_code" in item for item in report["differences"]):
            lines += ["| Corpus rule code | Corpus | " + name + " | Cases |", "| --- | --- | --- | --- |"]
            groups = collections.Counter((item["rule_code"] or "accept", item["corpus"], item["implementation"])
                                         for item in report["differences"])
            for (rule, want, got), count in sorted(groups.items(), key=lambda kv: (-kv[1], kv[0])):
                lines.append(f"| `{rule}` | {want} | {got} | {count} |")
            lines.append("")
        for item in sorted(report["differences"], key=lambda i: (i.get("rule_code") or "", i["case"])):
            if "corpus" in item:
                got = "accept" if item["implementation"] == "accept" else f"reject (`{item['error']}`)"
                want = "accept" if item["corpus"] == "accept" else f"reject (`{item['rule_code']}`)"
                lines.append(f"- `{item['case']}`: corpus {want}, {name} {got}")
            else:
                lines.append(f"- `{item['case']}`: {item['detail']}")
    text = "\n".join(lines) + "\n"
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
            summary.write(text)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
