#!/usr/bin/env python3
"""feature-flags-v1 chain-only reference verifier.

The chain rules are the v1 reference rules of `ci/response_signing_certificates.py`
in this repository. This script imports that file and calls its `validate_chain`
function as `ci/verify-response-signing-v1-vectors.py` step 9 does, with the
case `site` (see SOURCE.md).

Three rules are not in `validate_chain`. This script adds them as wrapper
rules. Two come with the code and reason codes of
`ci/verify-response-signing-v1-vectors.py`:
- Step 6: 1 to 6 intermediates (`chain-count`).
- Step 11: the leaf signature, when a case has `leaf_signature`: 64 bytes r||s
  (`signature-length`), 1 <= r, s < n (`signature-encoding`), low-s only
  (`signature-high-s`), then the ECDSA P-256 SHA-256 check
  (`signature-mismatch`).

The serial rule (RFC 5280 section 4.1.2.2) is `check_serials` of the same
file: the serial of every certificate (leaf, intermediates, pinned root) is an
INTEGER with 1 to 20 content octets (`certificate-serial`). A serial of 0 or a
negative serial is accepted, as in libdd-rc.
It runs after `validate_chain` and before the leaf signature, as in
`ci/verify-response-signing-v1-vectors.py` step 9.

Usage:
    python3 ci/feature-flags-v1-reference/run.py check [response-signing/rc-detached/feature-flags-v1]
    python3 ci/feature-flags-v1-reference/run.py write [response-signing/rc-detached/feature-flags-v1]
    python3 ci/feature-flags-v1-reference/run.py adapter < cases.jsonl > results.jsonl

`write` sets each `expected.feature-flags-v1` to the reference result. The
libdd-rc job (`ci/conformance/libdd_rc_oracle.py`) then checks those results
against libdd-rc.

In adapter mode, each input line is one feature-flags-v1 case (the fields of a case in
a group file) and each output line is {"id", "verdict", "rule_code"}.
"""
import base64
import importlib.util
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
_spec = importlib.util.spec_from_file_location("certificates", ROOT / "ci/response_signing_certificates.py")
certs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(certs)

P256_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551


# The same as `der_integer` and `ecdsa_der` of the verify script.
def der_integer(value):
    raw = value.to_bytes((value.bit_length() + 8) // 8, "big")
    return b"\x02" + bytes([len(raw)]) + raw


def ecdsa_der(r, s):
    content = der_integer(r) + der_integer(s)
    return b"\x30" + bytes([len(content)]) + content


def verify(case):
    """Returns None (accept) or the rule code of the first failed rule."""
    b64 = lambda value: base64.b64decode(value, validate=True)
    try:
        intermediates = [b64(item) for item in case["intermediates_b64"]]
        certs.require(1 <= len(intermediates) <= certs.MAX_CHAIN, "chain-count")
        leaf = certs.validate_chain(b64(case["root_b64"]), intermediates, b64(case["leaf_b64"]),
                                    case["now"], case["created"], case["expires"], case["site"])
        certs.check_serials(leaf["path"])
        signed = case.get("leaf_signature")
        if signed:
            signature = b64(signed["signature_b64"])
            certs.require(len(signature) == 64, "signature-length")
            r, s = int.from_bytes(signature[:32], "big"), int.from_bytes(signature[32:], "big")
            certs.require(1 <= r < P256_N and 1 <= s < P256_N, "signature-encoding")
            certs.require(s <= P256_N // 2, "signature-high-s")
            certs.require(certs.verify_signature(leaf["spki"], b64(signed["message_b64"]), ecdsa_der(r, s)),
                          "signature-mismatch")
        return None
    except certs.Reject as rejection:
        return rejection.reason


def check(folder):
    failures, count = [], 0
    for path in sorted(folder.glob("*.json")):
        group = json.loads(path.read_bytes())
        for case in group["cases"]:
            count += 1
            want = case["expected"]["feature-flags-v1"]
            got = verify(case)
            ok = (got is None) == (want["verdict"] == "accept") and got == want["rule_code"]
            if not ok:
                failures.append(f"{group['group']}/{case['name']}: want {want}, got {got}")
    for line in failures:
        print("FAIL " + line)
    print(f"{count} feature-flags-v1 cases, {len(failures)} failures")
    return 1 if failures else 0


def write(folder):
    for path in sorted(folder.glob("*.json")):
        group = json.loads(path.read_bytes())
        for case in group["cases"]:
            got = verify(case)
            case["expected"]["feature-flags-v1"] = {"verdict": "accept" if got is None else "reject", "rule_code": got}
        path.write_text(json.dumps(group, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return 0


def adapter():
    for line in sys.stdin:
        if not line.strip():
            continue
        case = json.loads(line)
        got = verify(case)
        print(json.dumps({"id": case.get("id", ""), "verdict": "accept" if got is None else "reject",
                          "rule_code": got}), flush=True)
    return 0


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "check"
    if mode == "adapter":
        sys.exit(adapter())
    folder = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "response-signing/rc-detached/feature-flags-v1"
    sys.exit(write(folder) if mode == "write" else check(folder))
