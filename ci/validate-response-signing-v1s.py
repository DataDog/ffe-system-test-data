#!/usr/bin/env python3
"""Validate the shape and pinned bytes of the response-signing v1s (RFC 9421 profile, public name v1) conformance data.

Structural validation does not prove cryptographic correctness. Run
ci/verify-response-signing-v1s-vectors.py for that.
"""

import base64
import binascii
import gzip
import hashlib
import json
from pathlib import Path

import jsonschema

SIGNATURE_PARAMS = '"@signature-params": '


def reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate object key {key!r}")
        result[key] = value
    return result


def load(path):
    return json.loads(path.read_bytes(), object_pairs_hook=reject_duplicate_keys)


def decode(value, label):
    try:
        return base64.b64decode(value, validate=True)
    except binascii.Error:
        raise AssertionError(f"{label}: not base64")


def check_wire_body(response, label):
    """Compressed transport bytes must decode to the application bytes."""
    if "wire_body_base64" not in response:
        return
    encodings = [v for k, v in response["headers"] if k.lower() == "content-encoding"]
    assert encodings == ["gzip"], label
    assert gzip.decompress(decode(response["wire_body_base64"], label)) == \
        decode(response["body_base64"], label), label


def check_messages(case, label, response_key="response"):
    decode(case["request"]["body_base64"], label)
    decode(case[response_key]["body_base64"], label)
    check_wire_body(case[response_key], label)
    if "anchor_der_base64" in case:
        decode(case["anchor_der_base64"], label)


MAX_INTERMEDIATES = 3


def check_credential(credential, label):
    assert credential["version"] == 1, label
    intermediates = credential["intermediates_der_base64"]
    assert 1 <= len(intermediates) <= MAX_INTERMEDIATES, label
    for value in [credential["certificate_der_base64"], credential["private_key_pkcs8_der_base64"], *intermediates]:
        base64.b64decode(value, validate=True)


def validate_chain(root):
    directory = root / "response-signing/chain"
    manifest = load(directory / "manifest.json")
    assert manifest["schema_version"] == 1
    on_disk = {p.name for p in directory.iterdir()} - {"manifest.json", "README.md"}
    assert set(manifest["files"]) == on_disk, sorted(on_disk ^ set(manifest["files"]))
    for name, expected in manifest["files"].items():
        raw = (directory / name).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == expected["sha256"], name
        if name.endswith(".json"):
            check_credential(json.loads(raw, object_pairs_hook=reject_duplicate_keys), name)
        elif name.endswith(".pem"):
            lines = raw.decode().strip().splitlines()
            assert lines[0] == "-----BEGIN CERTIFICATE-----" and lines[-1] == "-----END CERTIFICATE-----", name
            base64.b64decode("".join(lines[1:-1]), validate=True)
        for key in ("anchor", "credential"):
            if key in expected:
                assert expected[key] in manifest["files"], (name, expected[key])
    print(f"chain: {len(manifest['files'])} files validated")


def validate(root):
    directory = root / "response-signing/v1s"
    chain = root / "response-signing/chain"
    schema = json.loads((root / "schemas/response-signing-v1s.schema.json").read_text(),
                        object_pairs_hook=reject_duplicate_keys)
    jsonschema.Draft202012Validator.check_schema(schema)
    manifest = load(directory / "manifest.json")
    assert manifest["schema_version"] == 1
    assert manifest["generator"] == "response-signing/generate-v1s.py"
    assert set(manifest["files"]) == {"corpus.json"}
    assert hashlib.sha256((chain / "manifest.json").read_bytes()).hexdigest() == manifest["chain_manifest_sha256"]
    chain_files = set(load(chain / "manifest.json")["files"])
    expected = manifest["files"]["corpus.json"]
    raw = (directory / "corpus.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == expected["sha256"], "corpus.json hash"
    corpus = json.loads(raw, object_pairs_hook=reject_duplicate_keys)
    jsonschema.validate(corpus, schema)
    assert corpus["now"] == load(chain / "manifest.json")["now"]
    assert corpus["anchor"] in chain_files
    decode(corpus["anchor_der_base64"], "anchor")

    cases = corpus["cases"]
    ids = [case["id"] for case in cases]
    assert len(ids) == len(set(ids)), "duplicate case id"
    assert len(cases) == expected["response_cases"]
    assert sum(case["expected_accept"] for case in cases) == expected["accepted"]
    assert sum("spec_reading" in case for case in cases) == expected["spec_reading_cases"]
    groups = {}
    for case in cases:
        label = case["id"]
        entry = groups.setdefault(case["group"], {"accepted": 0, "rejected": 0})
        entry["accepted" if case["expected_accept"] else "rejected"] += 1
        if case["group"] == "certificates":
            # Built by response-signing/v1s_certificates.py, with its own root.
            assert case["credential"] is None and case["anchor"] is None and "anchor_der_base64" in case, label
        else:
            assert case["credential"] in chain_files and case["anchor"] in chain_files, label
            assert ("anchor_der_base64" in case) == (case["anchor"] != corpus["anchor"]), label
        check_messages(case, label)
        if case["expected_accept"]:
            assert case["rejection_reason"] is None and "sdk_reason" not in case, label
            assert "rule_code_informative" not in case, label
            base = case["signature_base"]
            assert not base.endswith("\n") and base.split("\n")[-1].startswith(SIGNATURE_PARAMS), label
            assert set(case["verified_response_headers"]) <= {
                "dd-flag-selection-ignored", "x-datadog-feature-flags-minimum-leaf-not-before"}, label
        else:
            assert case["rejection_reason"] and case.get("sdk_reason"), label
            if case.get("platform_dependent"):
                assert case.get("rule_code_informative"), label
            assert "signature_base" not in case and "verified_response_headers" not in case, label
    assert groups == expected["groups"], groups

    signers = corpus["signing_cases"]
    signer_ids = [case["id"] for case in signers]
    assert len(signer_ids) == len(set(signer_ids)) and not set(signer_ids) & set(ids)
    assert len(signers) == expected["signing_cases"]
    assert sum(case["expected_signing"] for case in signers) == expected["signing_accepted"]
    for case in signers:
        label = case["id"]
        assert set(case["credential_source"]) <= chain_files | {"response-signing/v1s_certificates.py"}, label
        check_messages(case, label, "origin_response")
        assert case["expected_signing"] == ("example_response" in case), label
        assert case["expected_signing"] == (case["refusal_reason"] is None), label
        assert ("no_v1s_intent" in case) == (case["refusal_reason"] == "accept-signature"), label
        if case["expected_signing"] or case.get("no_v1s_intent"):
            assert case["skip_reason"] is None, label
        else:
            assert case["skip_reason"] is not None, label
        if "intermediate_der_base64" in case["credential"]:
            # The removed credential field must never sign.
            assert case["expected_signing"] is False, label
        if case["expected_signing"]:
            decode(case["example_response"]["body_base64"], label)
            assert case["example_response"]["body_base64"] == case["origin_response"]["body_base64"], label
    print(f"v1s/corpus.json: {len(cases)} response cases ({expected['accepted']} accepted), "
          f"{len(signers)} signer cases validated")


if __name__ == "__main__":
    validate(Path(__file__).resolve().parents[1])
    validate_chain(Path(__file__).resolve().parents[1])
