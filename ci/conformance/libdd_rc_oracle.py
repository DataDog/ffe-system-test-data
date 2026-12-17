#!/usr/bin/env python3
"""Runs libdd-rc on every chain case and compares its verdict with the corpus
verdict.

The chain cases are the feature-flags-v1 cases, and each v1 response case
(`response-signing/v1/corpus.json`) that reaches the chain step (PROFILE.md rule
8). A v1 case that the reference rejects before that step has no chain verdict.

libdd-rc is the source of the chain verdicts (PROFILE.md "Sources of truth").
The harness in `libdd-rc-main/` runs `TrustStore::verify` of libdd-rc main, at
the `rev` of its Cargo.toml. It takes a detached signature, so each case gets a
placeholder payload signature: `verify` checks the chain first, so the chain is
accepted when the only error is `Signature`.

Only the chain layer is compared. The leaf signature rules (`signature-*`) are
message-layer rules, which PROFILE.md owns and libdd-rc does not check, so a
case that fails only one of them is a chain accept for the comparison.

Usage:
    python3 ci/conformance/libdd_rc_oracle.py HARNESS [--candidate FILE] [--report FILE]

`libdd-rc-known-differences.json` lists the only allowed differences, by case
ID, each with its `kind` (see that file). The script fails on an unlisted
difference in either direction, on a listed case that no longer differs as
listed, and on a `temporary` entry after its `expires` date (UTC).
`--candidate` writes the libdd-rc verdicts of this run, for a CI artifact.
"""
import argparse
import base64
import datetime
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CASES = ROOT / "response-signing/rc-detached/feature-flags-v1"
V1_CORPUS = ROOT / "response-signing/v1/corpus.json"
V1_VERIFIER = ROOT / "ci/verify-response-signing-v1-vectors.py"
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
    yield from v1_cases()


def v1_cases():
    """The v1 response cases that reach rule 8, as chain cases with the corpus verdict.

    The v1 reference runs each case and records the chain that it passes to the
    chain step. The chain verdict is a reject when the corpus reject reason comes
    from that step, and an accept when the case passes it."""
    spec = importlib.util.spec_from_file_location("v1_verifier", V1_VERIFIER)
    verifier = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verifier)
    certs = verifier.certs
    validate_chain, check_serials = certs.validate_chain, certs.check_serials
    corpus = json.loads(V1_CORPUS.read_bytes())
    for case in corpus["cases"]:
        anchor = base64.b64decode(case.get("anchor_der_base64", corpus["anchor_der_base64"]))
        now = case.get("now", corpus["now"])
        chain, state = {}, {"step": None}

        def capture(anchor_der, intermediate_ders, leaf_der, *rest):
            chain.update(root_b64=base64.b64encode(anchor_der).decode(), leaf_b64=base64.b64encode(leaf_der).decode(),
                         intermediates_b64=[base64.b64encode(item).decode() for item in intermediate_ders])
            state["step"] = "chain"
            return validate_chain(anchor_der, intermediate_ders, leaf_der, *rest)

        def serials(certificate_ders):
            check_serials(certificate_ders)
            state["step"] = "after"

        certs.validate_chain, certs.check_serials = capture, serials
        try:
            verifier.verify(case["request"], case["response"], now, anchor, case["site"])
            reason = None
        except certs.Reject as rejection:
            reason = rejection.reason
        finally:
            certs.validate_chain, certs.check_serials = validate_chain, check_serials
        assert reason == case["rejection_reason"], f"v1 {case['id']}: the reference gives {reason}"
        if state["step"] is None:
            continue
        rejected = state["step"] == "chain" and reason is not None
        yield f"v1/{case['id']}", dict(chain, site=case["site"], now=now, expected={PROFILE: {
            "verdict": "reject" if rejected else "accept", "rule_code": reason if rejected else None}})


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


KINDS = {"sdk-only", "message-layer", "libdd-rc-fix", "temporary"}


def known_differences(today):
    """case ID -> (listed libdd-rc result, reason). An expired temporary entry is a failure."""
    known, failures = {}, []
    for entry in json.loads(KNOWN.read_text())["entries"]:
        assert entry["kind"] in KINDS, f"unknown kind {entry['kind']!r}"
        if entry["kind"] == "temporary" and today > datetime.date.fromisoformat(entry["expires"]):
            failures.append(f"known differences expired on {entry['expires']} ({len(entry['cases'])} cases): "
                            f"{entry['reason']}")
            continue
        for case_id in entry["cases"]:
            assert case_id not in known, f"{case_id} is listed twice"
            known[case_id] = (entry["libdd_rc"], f"{entry['kind']}: {entry['reason']}")
    return known, failures


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("adapter", help="the libdd-rc-main-adapter binary")
    parser.add_argument("--candidate", type=Path, help="write the libdd-rc verdicts of this run to this file")
    parser.add_argument("--report", type=Path, help="write a JSON report for the summary step")
    options = parser.parse_args()
    commit = pinned_commit()
    verdicts, expected = run(options.adapter)
    if options.candidate:
        options.candidate.write_text(json.dumps({"libdd_rc_commit": commit, "verdicts": dict(sorted(verdicts.items()))},
                                                indent=1, sort_keys=True) + "\n")
    failures = []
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
