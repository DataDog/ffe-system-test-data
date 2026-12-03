#!/usr/bin/env python3
"""ffe-v1 chain-only reference verifier.

The chain rules are the v1 reference rules of DataDog/ffe-system-test-data#91:
`response_signing_certificates.py` in this folder is an unchanged copy of
`ci/response_signing_certificates.py` at commit
fa686d99b68de0e68246fc16ab4cd7bfb81f4c69 (see SOURCE.md). This script calls
its `validate_chain` function as `ci/verify-response-signing-v1-vectors.py`
step 9 does.

Three rules are not in `validate_chain`. This script adds them as wrapper
rules and does not change the copied file. Two come with the code and reason
codes of `ci/verify-response-signing-v1-vectors.py` (commit fa686d9):
- Step 6: 1 to 3 intermediates (`chain-count`).
- Step 11: the leaf signature, when a case has `leaf_signature`: 64 bytes r||s
  (`signature-length`), 1 <= r, s < n (`signature-encoding`), low-s only
  (`signature-high-s`), then the ECDSA P-256 SHA-256 check
  (`signature-mismatch`).

The third rule is an ffe-v1 addition (RFC 5280 section 4.1.2.2): the serial of
every certificate (leaf, intermediates, pinned root) is a positive, non-zero
INTEGER with 1 to 20 content octets (`certificate-serial`). It runs after
`validate_chain` and before the leaf signature.

Usage:
    python3 ci/ffe-v1-reference/run.py check [response-signing/rc-detached/ffe-v1]
    python3 ci/ffe-v1-reference/run.py adapter < cases.jsonl > results.jsonl

In adapter mode, each input line is one ffe-v1 case (the fields of a case in
a group file) and each output line is {"id", "verdict", "rule_code"}.
"""
import base64
import importlib.util
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
_spec = importlib.util.spec_from_file_location("certificates", HERE / "response_signing_certificates.py")
certs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(certs)

P256_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551


# The same as `der_integer` and `ecdsa_der` of the verify script (commit fa686d9).
def der_integer(value):
    raw = value.to_bytes((value.bit_length() + 8) // 8, "big")
    return b"\x02" + bytes([len(raw)]) + raw


def ecdsa_der(r, s):
    content = der_integer(r) + der_integer(s)
    return b"\x30" + bytes([len(content)]) + content


def serial_content(der_bytes):
    """The serialNumber INTEGER content of a certificate that `validate_chain` parsed."""
    return certs.der(der_bytes).items[0].items[1].content


def check_serial(der_bytes):
    content = serial_content(der_bytes)
    certs.require(1 <= len(content) <= 20 and content[0] < 0x80 and any(content), "certificate-serial")


def verify(case):
    """Returns None (accept) or the rule code of the first failed rule."""
    b64 = lambda value: base64.b64decode(value, validate=True)
    try:
        intermediates = [b64(item) for item in case["intermediates_b64"]]
        certs.require(1 <= len(intermediates) <= 3, "chain-count")
        leaf = certs.validate_chain(b64(case["root_b64"]), intermediates, b64(case["leaf_b64"]),
                                    case["now"], case["created"], case["expires"])
        for item in [b64(case["leaf_b64"])] + intermediates + [b64(case["root_b64"])]:
            check_serial(item)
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
            want = case["expected"]["ffe-v1"]
            got = verify(case)
            ok = (got is None) == (want["verdict"] == "accept") and got == want["rule_code"]
            if not ok:
                failures.append(f"{group['group']}/{case['name']}: want {want}, got {got}")
    for line in failures:
        print("FAIL " + line)
    print(f"{count} ffe-v1 cases, {len(failures)} failures")
    return 1 if failures else 0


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
    folder = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "response-signing/rc-detached/ffe-v1"
    sys.exit(check(folder))
