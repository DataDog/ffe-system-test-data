#!/usr/bin/env python3
"""Runs libdd-rc on every feature-flags-v1 chain case and compares its verdict
with the corpus verdict.

libdd-rc is the canonical chain verifier (PROFILE.md "Sources of truth"). The
harness in `libdd-rc-main/` runs `TrustStore::verify` of libdd-rc main, at the
`rev` of its Cargo.toml. It takes a detached signature, so each case gets a
placeholder payload signature: `verify` checks the chain first, so the chain is
accepted when the only error is `Signature`.

Only the chain layer is compared. The leaf signature rules (`signature-*`) are
message-layer rules, which PROFILE.md owns and libdd-rc does not check, so a
case that fails only one of them is a chain accept for the comparison.

Usage:
    python3 ci/conformance/libdd_rc_oracle.py HARNESS [--write] [--candidate FILE] [--report FILE]

The verdicts are in `libdd-rc-verdicts.json`. Without `--write`, the script
fails when that file is stale, so a pin bump shows its verdict diff in the PR.
`libdd-rc-known-differences.json` lists accepted differences with an expiry
date: the script fails on an unlisted difference, on a listed case that no
longer differs as listed, and on a listed entry after its expiry date.
`--candidate` writes the verdicts of this run, for a CI artifact.
It also fails on any case where libdd-rc and the corpus differ.
"""
import argparse
import base64
import datetime
import json
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CASES = ROOT / "response-signing/rc-detached/feature-flags-v1"
SNAPSHOT = HERE / "libdd-rc-verdicts.json"
HARNESS_MANIFEST = HERE / "libdd-rc-main/Cargo.toml"
KNOWN = HERE / "libdd-rc-known-differences.json"
PROFILE = "feature-flags-v1"
HOST_PREFIX = "ff-cdn."
PLACEHOLDER_PAYLOAD = b"feature-flags-v1 chain-only"
# DER ECDSA-Sig-Value r = 1, s = 1: well formed, never valid.
PLACEHOLDER_SIGNATURE = bytes([0x30, 0x06, 0x02, 0x01, 0x01, 0x02, 0x01, 0x01])
SKI_OID = bytes([0x06, 0x03, 0x55, 0x1D, 0x0E])
# PROFILE.md rule 11: the leaf signature, a message-layer rule.
MESSAGE_LAYER_RULES = {"signature-length", "signature-encoding", "signature-high-s", "signature-mismatch"}


def tlv(data, offset):
    """(tag, content start, content end) of the DER element at offset, or None."""
    if offset + 2 > len(data):
        return None
    tag, length, offset = data[offset], data[offset + 1], offset + 2
    if length & 0x80:
        count = length & 0x7F
        if count == 0 or count > 4 or offset + count > len(data):
            return None
        length, offset = int.from_bytes(data[offset:offset + count], "big"), offset + count
    if offset + length > len(data):
        return None
    return tag, offset, offset + length


def subject_key_identifier(der):
    """The SKI of a certificate, read leniently: libdd-rc selects the leaf by it.
    A certificate without a readable SKI gets 20 zero bytes, as in v1-gen."""
    at = der.find(SKI_OID)
    while at >= 0:
        offset = at + len(SKI_OID)
        element = tlv(der, offset)
        if element and element[0] == 0x01:  # critical flag
            element = tlv(der, element[2])
        if element and element[0] == 0x04:
            inner = tlv(der, element[1])
            if inner and inner[0] == 0x04 and inner[2] == element[2]:
                return der[inner[1]:inner[2]]
        at = der.find(SKI_OID, at + 1)
    return bytes(20)


def pb_bytes(field, value):
    out, length = bytearray([field << 3 | 2]), len(value)
    while True:
        byte, length = length & 0x7F, length >> 7
        out.append(byte | (0x80 if length else 0))
        if not length:
            return bytes(out) + value


def adapter_input(case_id, case):
    leaf = base64.b64decode(case["leaf_b64"])
    signature = pb_bytes(1, subject_key_identifier(leaf)) + pb_bytes(2, PLACEHOLDER_SIGNATURE)
    return {
        "id": case_id,
        "trusted_roots": [case["root_b64"]],
        "certs": [case["leaf_b64"], *case["intermediates_b64"]],
        "endpoint_hostname": HOST_PREFIX + case["site"],
        "verification_time_unix": max(int(case["now"]), 0),
        "payload": base64.b64encode(PLACEHOLDER_PAYLOAD).decode(),
        "detached_signature": base64.b64encode(signature).decode(),
    }


def chain_expectation(expected):
    """The corpus verdict of the chain layer: a message-layer reject is a chain accept."""
    if expected["verdict"] == "reject" and expected["rule_code"] in MESSAGE_LAYER_RULES:
        return {"verdict": "accept", "rule_code": None}
    return expected


def cases():
    for path in sorted(CASES.glob("*.json")):
        group = json.loads(path.read_bytes())
        for case in group["cases"]:
            yield f"{group['group']}/{case['name']}", case


def pinned_commit():
    """The libdd-rc rev of the harness. Every libdd-rc crate must have the same one."""
    revs = set(re.findall(r'libdd-rc", rev = "([0-9a-f]{40})"', HARNESS_MANIFEST.read_text()))
    assert len(revs) == 1, f"libdd-rc-main/Cargo.toml pins more than one libdd-rc rev: {revs}"
    return revs.pop()


def run(adapter):
    inputs, expected = [], {}
    for case_id, case in cases():
        inputs.append(json.dumps(adapter_input(case_id, case)))
        expected[case_id] = chain_expectation(case["expected"][PROFILE])
    result = subprocess.run([adapter], input="\n".join(inputs) + "\n", capture_output=True, text=True,
                            check=True)
    verdicts = {}
    for row in map(json.loads, result.stdout.splitlines()):
        # The placeholder signature never verifies: `Signature` means the chain passed.
        accept = row["error"] == "Signature"
        verdicts[row["id"]] = {"verdict": "accept" if accept else "reject", "error": row["error"]}
    assert set(verdicts) == set(expected), "the adapter skipped cases"
    return verdicts, expected


def known_differences(today):
    """case ID -> (listed libdd-rc result, reason). Expired entries are failures."""
    known, failures = {}, []
    for entry in json.loads(KNOWN.read_text())["entries"] if KNOWN.exists() else []:
        if today > datetime.date.fromisoformat(entry["expires"]):
            failures.append(f"known differences expired on {entry['expires']} ({len(entry['cases'])} cases): "
                            f"{entry['reason']}")
            continue
        for case_id in entry["cases"]:
            known[case_id] = (entry["libdd_rc"], entry["reason"])
    return known, failures


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("adapter", help="the libdd-rc-main-adapter binary")
    parser.add_argument("--write", action="store_true", help="rewrite libdd-rc-verdicts.json")
    parser.add_argument("--candidate", type=Path, help="write the verdicts of this run to this file")
    parser.add_argument("--report", type=Path, help="write a JSON report for the summary step")
    options = parser.parse_args()
    commit = pinned_commit()
    verdicts, expected = run(options.adapter)
    snapshot = {"libdd_rc_commit": commit, "verdicts": dict(sorted(verdicts.items()))}
    text = json.dumps(snapshot, indent=1, sort_keys=True) + "\n"
    failures = []
    if options.candidate:
        options.candidate.write_text(text)
    if options.write:
        SNAPSHOT.write_text(text)
    elif not SNAPSHOT.exists() or SNAPSHOT.read_text() != text:
        old = json.loads(SNAPSHOT.read_text())["verdicts"] if SNAPSHOT.exists() else {}
        changed = sorted(k for k in verdicts if old.get(k) != verdicts[k])
        failures.append(f"libdd-rc-verdicts.json is stale for {len(changed)} cases (run with --write): "
                        + ", ".join(changed[:20]))
    all_differences = sorted(
        (case_id, expected[case_id]["verdict"], expected[case_id]["rule_code"], verdicts[case_id]["verdict"],
         verdicts[case_id]["error"])
        for case_id in verdicts if verdicts[case_id]["verdict"] != expected[case_id]["verdict"])
    known, expired = known_differences(datetime.datetime.now(datetime.timezone.utc).date())
    failures += expired
    listed = {c for c, _, _, g, e in all_differences
              if c in known and known[c][0] == {"verdict": g, "error": e}}
    for case_id in sorted(set(known) - listed):
        failures.append(f"{case_id} is a known difference, but libdd-rc now gives {verdicts.get(case_id)}: "
                        "remove it from libdd-rc-known-differences.json")
    differences = [d for d in all_differences if d[0] not in listed]
    accepts = sum(v["verdict"] == "accept" for v in verdicts.values())
    print(f"libdd-rc {commit[:9]}: {len(verdicts)} cases, {accepts} accept, {len(all_differences)} differ from "
          f"the corpus ({len(listed)} known, {len(differences)} not known)")
    for case_id, want, code, got, error in differences:
        print(f"DIFF {case_id}: corpus {want} ({code}), libdd-rc {got} ({error})")
    if options.report:
        options.report.write_text(json.dumps({
            "implementation": "libdd-rc", "ref": f"main {commit}", "cases": len(verdicts), "accept": accepts,
            "known": [{"case": c, "reason": known[c][1]} for c in sorted(listed)],
            "failures": failures,
            "differences": [{"case": c, "corpus": w, "rule_code": r, "implementation": g, "error": e}
                            for c, w, r, g, e in differences]}, indent=1))
    for line in failures:
        print("FAIL " + line)
    return 1 if failures or differences else 0


if __name__ == "__main__":
    sys.exit(main())
