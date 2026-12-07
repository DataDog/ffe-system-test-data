"""Regression checks for the UFC protobuf decoding vector validator."""

import contextlib
import importlib.util
import io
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


if __name__ == "__main__":
    unittest.main()
