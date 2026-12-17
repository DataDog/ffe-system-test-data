#!/usr/bin/env python3
"""Turns the test output of one SDK into the report of the summary step.

Usage:
    python3 ci/conformance/sdk_report.py SDK FORMAT RESULTS REPORT [SDK_COMMIT]

FORMAT is `jest` (the `--json` output file), `junit` (a folder of JUnit XML
files) or `xcode` (an xcodebuild log). A case is a test whose name is
`<group>/<case>` or a jest test inside a `v1-*.json` block. SDK_COMMIT is the
SDK commit that ran, for the report.

The script fails when a case differs from the corpus, or when the cases that
ran are not exactly the exported corpus: a missing, extra, skipped or repeated
case. The xcode log has no case list, so for iOS the script compares the count.
"""
import collections
import json
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ElementTree

HERE = Path(__file__).resolve().parent
CASES = HERE.parents[1] / "response-signing/rc-detached/feature-flags-v1"
CASE_ID = re.compile(r"^(v1-[\w.-]+)/(\S+)$")


def corpus_ids():
    """The `<group>/<case>` IDs that export_chain_cases.py exports."""
    return {f"{path.stem}/{case['name']}" for path in sorted(CASES.glob("v1-*.json"))
            for case in json.loads(path.read_text())["cases"]}


def jest(path):
    ran, skipped, differences = [], [], []
    for suite in json.loads(Path(path).read_text())["testResults"]:
        for test in suite["assertionResults"]:
            group = next((title for title in test["ancestorTitles"] if title.startswith("v1-")), None)
            if group is None:
                if test["status"] == "failed":
                    differences.append({"case": test["fullName"], "detail": first_line(test["failureMessages"])})
                continue
            case = group.removesuffix(".json") + "/" + test["title"]
            if test["status"] in ("pending", "skipped", "todo", "disabled"):
                skipped.append(case)
                continue
            ran.append(case)
            if test["status"] != "passed":
                differences.append({"case": case, "detail": first_line(test["failureMessages"]) or test["status"]})
    return ran, skipped, differences


def junit(folder):
    ran, skipped, differences = [], [], []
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
            if test.find("skipped") is not None:
                skipped.append(match.group(0))
                continue
            ran.append(match.group(0))
            if failure is not None:
                differences.append({"case": match.group(0), "detail": first_line([failure.get("message") or ""])})
    return ran, skipped, differences


def xcode(path):
    """The log has a total and the differences, but no list of the cases that ran."""
    log = Path(path).read_text(errors="replace")
    total = re.findall(r"total: (\d+) cases, (\d+) differences", log)
    cases = int(total[-1][0]) if total else 0
    known = corpus_ids()
    # A difference is "<group>/<case>: expected ...". The XCTest failure line repeats
    # every difference inside one dictionary, so a difference can also be mid-line.
    differences = {}
    for match in re.finditer(r"(v1-[\w.-]+/[\w.-]+): (expected [^\"\n]*)", log):
        if match.group(1) in known:
            differences.setdefault(match.group(1), match.group(0).strip())
    return cases, [{"case": case, "detail": line} for case, line in sorted(differences.items())]


def first_line(messages):
    text = "\n".join(messages)
    text = re.sub(r"\x1b\[[0-9;]*m", "", text)
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


def coverage(ran, skipped):
    """The ways the cases that ran differ from the exported corpus."""
    expected = corpus_ids()
    counts = collections.Counter(ran)
    problems = {
        "missing": sorted(expected - set(ran) - set(skipped)),
        "extra": sorted((set(ran) | set(skipped)) - expected),
        "skipped": sorted(set(skipped)),
        "repeated": sorted(case for case, count in counts.items() if count > 1),
    }
    return {kind: cases for kind, cases in problems.items() if cases}


def main(sdk, form, results, report, commit=None):
    spec = json.loads((HERE / "pins.json").read_text())["sdks"][sdk]
    if form == "xcode":
        cases, differences = xcode(results)
        expected = len(corpus_ids())
        problems = {} if cases == expected else {"count": [f"{cases} cases ran, the corpus has {expected}"]}
    else:
        ran, skipped, differences = {"jest": jest, "junit": junit}[form](results)
        cases, problems = len(ran), coverage(ran, skipped)
    ref = f"{spec['repository']}{'#%s' % spec['pull_request'] if 'pull_request' in spec else ''} {spec['branch']}"
    Path(report).write_text(json.dumps({
        "implementation": sdk, "ref": ref, "commit": commit, "cases": cases,
        "coverage": problems, "differences": differences}, indent=1))
    print(f"{sdk} {(commit or '')[:9]}: {cases} cases, {len(differences)} differences")
    for kind, items in problems.items():
        print(f"COVERAGE {kind} ({len(items)}): " + ", ".join(items[:20]))
    for item in differences:
        print(f"DIFF {item['case']}: {item['detail']}")
    return 1 if cases == 0 or differences or problems else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
