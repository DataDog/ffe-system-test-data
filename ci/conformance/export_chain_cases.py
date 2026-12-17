#!/usr/bin/env python3
"""Writes the feature-flags-v1 chain cases of this checkout where an SDK branch
reads its pinned copy, so that the branch runs against this corpus.

Usage:
    python3 ci/conformance/export_chain_cases.py SDK SDK_CHECKOUT

SDK is a key of `pins.json` "sdks". The files go to its `fixture_dir`. With
`source_json`, a `SOURCE.json` lists each file and its SHA-256. When the
branch reads an older expected key (`expected_key`), each case also gets that
key with the same value, so the branch still compares verdicts and rule codes.
"""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CASES = ROOT / "response-signing/rc-detached/feature-flags-v1"
PROFILE = "feature-flags-v1"


def main(sdk, checkout):
    spec = json.loads((HERE / "pins.json").read_text())["sdks"][sdk]
    destination = Path(checkout) / spec["fixture_dir"]
    if destination.is_symlink() or destination.is_file():
        destination.unlink()
    elif destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True)
    files = {}
    for path in sorted(CASES.iterdir()):
        raw = path.read_bytes()
        if path.suffix == ".json" and spec["expected_key"] != PROFILE:
            group = json.loads(raw)
            for case in group["cases"]:
                case["expected"][spec["expected_key"]] = case["expected"][PROFILE]
            raw = (json.dumps(group, indent=2) + "\n").encode()
        (destination / path.name).write_bytes(raw)
        files[path.name] = hashlib.sha256(raw).hexdigest()
    if spec["source_json"]:
        write_source(destination, files)
    print(f"{sdk}: {len(files)} files to {destination} (expected key {spec['expected_key']})")


def write_source(destination, files):
    """The index of the Android and iOS fixture sync scripts."""
    commit = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True,
                            check=True).stdout.strip()
    (destination / "SOURCE.json").write_text(json.dumps({
        "repository": "https://github.com/DataDog/ffe-system-test-data.git",
        "commit": commit,
        "source": {"format": "tree", "path": "response-signing/rc-detached/feature-flags-v1/", "files": {}},
        "files": files,
    }, indent=2) + "\n")


if __name__ == "__main__":
    main(*sys.argv[1:])
