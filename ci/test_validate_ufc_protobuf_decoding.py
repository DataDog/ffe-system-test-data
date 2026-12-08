"""Regression checks for the UFC protobuf decoding vector validator."""

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "validate_ufc_protobuf_decoding", ROOT / "ci/validate-ufc-protobuf-decoding.py"
)
assert SPEC is not None and SPEC.loader is not None
validator = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(validator)


class UfcProtobufDecodingValidationTest(unittest.TestCase):
    def test_committed_vectors_are_valid(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertGreater(validator.validate(ROOT), 0)

    def test_invalid_vectors_are_rejected(self):
        first = '{"name": "unknown group", "input": "c33e0801c43e", "expected": {"outcome": "accepted"}}'
        mutations = {
            "duplicate key": ('"input": "c33e0801c43e"', '"input": "00", "input": "c33e0801c43e"'),
            "uppercase hex": ('"input": "c33e0801c43e"', '"input": "C33E0801C43E"'),
            "odd hex": ('"input": "c33e0801c43e"', '"input": "c33e0801c43"'),
            "unknown outcome": ('"outcome": "accepted"}}', '"outcome": "skipped"}}'),
            "unknown field": ('"name": "unknown group",', '"name": "unknown group", "note": "",'),
            "repeated name": (first, first + ",\n    " + first.replace("c33e0801c43e", "00")),
            "repeated input": (first, first + ",\n    " + first.replace("unknown group", "same bytes")),
            "other message": ('"datadog.ffe.flagging.ufc.v1.FlagsConfiguration"', '"datadog.ffe.flagging.ufc.v1.Flag"'),
        }
        source = (ROOT / validator.VECTORS_PATH).read_text(encoding="utf-8")
        for name, (old, new) in mutations.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as directory:
                self.assertIn(old, source)
                path = Path(directory) / validator.VECTORS_PATH
                path.parent.mkdir(parents=True)
                path.write_text(source.replace(old, new, 1), encoding="utf-8")
                with self.assertRaises(validator.VectorValidationError):
                    validator.validate(Path(directory))

    def test_structurally_invalid_vectors_are_rejected(self):
        reference = {"implementation": "SwiftProtobuf", "version": "1.41.0"}
        case = {"name": "unknown group", "input": "c33e0801c43e", "expected": {"outcome": "accepted"}}

        def document(**overrides):
            value = {"message": validator.MESSAGE, "reference": reference, "cases": [case]}
            value.update(overrides)
            return json.dumps(value)

        def with_case(**overrides):
            return document(cases=[{**case, **overrides}])

        documents = {
            "invalid JSON": ("{", r"invalid JSON at line 1"),
            "top-level array": ("[]", r"top-level value must be an object"),
            "missing cases": (json.dumps({"message": validator.MESSAGE, "reference": reference}), r"top-level value is missing cases"),
            "unknown top-level field": (document(comment=""), r"top-level value has unknown fields comment"),
            "reference not an object": (document(reference="SwiftProtobuf"), r"reference must be an object"),
            "empty reference version": (document(reference={**reference, "version": ""}), r"reference\.implementation and reference\.version must be non-empty strings"),
            "other reference version": (document(reference={**reference, "version": "1.42.0"}), r"reference must be SwiftProtobuf 1\.41\.0"),
            "empty cases": (document(cases=[]), r"cases must be a non-empty array"),
            "cases not an array": (document(cases={}), r"cases must be a non-empty array"),
            "case not an object": (document(cases=["c33e"]), r"cases\[0\] must be an object"),
            "case without expected": (document(cases=[{"name": "n", "input": "00"}]), r"cases\[0\] is missing expected"),
            "empty name": (with_case(name=""), r"cases\[0\]\.name must be a non-empty string"),
            "non-string name": (with_case(name=1), r"cases\[0\]\.name must be a non-empty string"),
            "non-string input": (with_case(input=0), r"input must be lowercase hex"),
            "expected not an object": (with_case(expected="accepted"), r"expected must be an object"),
            "unknown expected field": (with_case(expected={"outcome": "accepted", "values": {}}), r"expected has unknown fields values"),
            "unhashable outcome": (with_case(expected={"outcome": []}), r"expected\.outcome must be accepted or rejected"),
        }
        for name, (text, message) in documents.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / validator.VECTORS_PATH
                path.parent.mkdir(parents=True)
                path.write_text(text, encoding="utf-8")
                with self.assertRaisesRegex(validator.VectorValidationError, message):
                    validator.validate(Path(directory))


if __name__ == "__main__":
    unittest.main()
