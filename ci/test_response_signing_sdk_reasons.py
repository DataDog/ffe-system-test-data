"""Checks that the v1 rule codes map to the same SDK reasons everywhere.

The v1 README table, the generator, and the independent verifier each list the
mapping. The feature-flags-v1 chain cases carry a rule code and no SDK reason,
so these checks are the only ones that see the mapping of a code such as
`certificate-serial`, which no v1 response case uses.
"""

import base64
import importlib.util
import json
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


verifier = load("verify_response_signing_v1_vectors", "ci/verify-response-signing-v1-vectors.py")
generator = load("generate_v1", "response-signing/generate-v1.py")
certs = load("response_signing_certificates", "ci/response_signing_certificates.py")


def readme_reasons():
    """The rule code to SDK reason table of `response-signing/v1/README.md`."""
    reasons = {}
    for line in (ROOT / "response-signing/v1/README.md").read_text().splitlines():
        cells = [cell.strip() for cell in line.split("|")[1:-1]]
        if len(cells) < 3 or not cells[0].isdigit():
            continue
        reason = cells[2].strip("`")
        for code in re.findall(r"`([a-z0-9-]+)`", cells[1]):
            reasons.setdefault(code, set()).add(reason)
    return reasons


def chain_cases():
    for path in sorted((ROOT / "response-signing/rc-detached/feature-flags-v1").glob("*.json")):
        yield from json.loads(path.read_bytes())["cases"]


class SdkReasonTest(unittest.TestCase):
    def test_generator_and_verifier_maps_agree(self):
        self.assertEqual(generator.SDK_REASONS, verifier.SDK_REASON)

    def test_readme_table_agrees_with_the_verifier_map(self):
        table = readme_reasons()
        self.assertEqual(set(table), set(verifier.SDK_REASON))
        for code, reasons in table.items():
            self.assertEqual(reasons, {verifier.SDK_REASON[code]}, code)

    def test_every_chain_rule_code_has_an_sdk_reason(self):
        codes = {case["expected"]["feature-flags-v1"]["rule_code"] for case in chain_cases()} - {None}
        self.assertEqual(codes - set(verifier.SDK_REASON), set())

    def test_certificate_serial_is_invalid_certificate(self):
        self.assertEqual(verifier.SDK_REASON["certificate-serial"], "invalid-certificate")

    def test_check_serials_rejects_each_serial_case(self):
        cases = [case for case in chain_cases() if case["expected"]["feature-flags-v1"]["rule_code"] == "certificate-serial"]
        self.assertTrue(cases)
        for case in cases:
            ders = [base64.b64decode(item) for item in [case["leaf_b64"], *case["intermediates_b64"], case["root_b64"]]]
            with self.assertRaises(certs.Reject) as raised:
                certs.check_serials(ders)
            self.assertEqual(raised.exception.reason, "certificate-serial", case["name"])


if __name__ == "__main__":
    unittest.main()
