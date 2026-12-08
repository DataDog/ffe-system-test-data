#!/usr/bin/env python3
"""Turns the test output of one SDK into the report of the summary step.

Usage:
    python3 ci/conformance/sdk_report.py SDK FORMAT RESULTS REPORT

FORMAT is `jest` (the `--json` output file), `junit` (a folder of JUnit XML
files) or `xcode` (an xcodebuild log). A case is a test whose name is
`<group>/<case>` or a jest test inside a `v1-*.json` block. The script fails
when no case ran or when a case differs from the corpus.
"""
import json
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ElementTree

HERE = Path(__file__).resolve().parent
CASE_ID = re.compile(r"^(v1-[\w.-]+)/(\S+)$")


def jest(path):
    cases, differences = 0, []
    for suite in json.loads(Path(path).read_text())["testResults"]:
        for test in suite["assertionResults"]:
            group = next((title for title in test["ancestorTitles"] if title.startswith("v1-")), None)
            if group is None:
                if test["status"] == "failed":
                    differences.append({"case": test["fullName"], "detail": first_line(test["failureMessages"])})
                continue
            cases += 1
            if test["status"] != "passed":
                differences.append({"case": group.removesuffix(".json") + "/" + test["title"],
                                    "detail": first_line(test["failureMessages"]) or test["status"]})
    return cases, differences


def junit(folder):
    cases, differences = 0, []
    for path in sorted(Path(folder).rglob("*.xml")):
        for test in ElementTree.parse(path).getroot().iter("testcase"):
            name = test.get("name", "")
            match = CASE_ID.match(name.split(" ")[-1]) or CASE_ID.match(name)
            failure = test.find("failure")
            if failure is None:
                failure = test.find("error")
            if match is None:
                if failure is not None:
                    differences.append({"case": name, "detail": first_line([failure.get("message") or ""])})
                continue
            cases += 1
            if failure is not None:
                differences.append({"case": match.group(0), "detail": first_line([failure.get("message") or ""])})
    return cases, differences


def xcode(path):
    log = Path(path).read_text(errors="replace")
    total = re.findall(r"total: (\d+) cases, (\d+) differences", log)
    cases = int(total[-1][0]) if total else 0
    # One line per case: "<group>/<case>: expected ..." at the start of a line, not inside the
    # failure message that repeats the difference dictionary.
    differences = {}
    for match in re.finditer(r"^\s*(v1-[\w.-]+/[\w.-]+): (.*)$", log, re.M):
        differences.setdefault(match.group(1), match.group(0).strip())
    return cases, [{"case": case, "detail": line} for case, line in sorted(differences.items())]


def first_line(messages):
    text = "\n".join(messages)
    text = re.sub(r"\x1b\[[0-9;]*m", "", text)
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


def main(sdk, form, results, report):
    spec = json.loads((HERE / "pins.json").read_text())["sdks"][sdk]
    cases, differences = {"jest": jest, "junit": junit, "xcode": xcode}[form](results)
    Path(report).write_text(json.dumps({
        "implementation": sdk, "ref": f"{spec['repository']}{'#%s' % spec['pull_request'] if 'pull_request' in spec else ''} {spec['branch']}",
        "cases": cases, "differences": differences}, indent=1))
    print(f"{sdk}: {cases} cases, {len(differences)} differences")
    for item in differences:
        print(f"DIFF {item['case']}: {item['detail']}")
    return 1 if cases == 0 or differences else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
