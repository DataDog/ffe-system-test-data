"""Regression checks for the response-signing v1s shape validator."""

import contextlib
import importlib.util
import io
from pathlib import Path
import shutil
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "validate_response_signing_v1s", ROOT / "ci/validate-response-signing-v1s.py"
)
assert SPEC is not None and SPEC.loader is not None
validator = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(validator)


def copy_tree():
    directory = Path(tempfile.mkdtemp())
    for part in ["schemas/response-signing-v1s.schema.json", "response-signing/v1s", "response-signing/chain"]:
        source, target = ROOT / part, directory / part
        target.parent.mkdir(parents=True, exist_ok=True)
        (shutil.copytree if source.is_dir() else shutil.copyfile)(source, target)
    return directory


class ResponseSigningV2ValidationTest(unittest.TestCase):
    def test_committed_corpus_is_valid(self):
        with contextlib.redirect_stdout(io.StringIO()):
            validator.validate(ROOT)

    def test_changed_corpus_bytes_fail_the_pinned_hash(self):
        directory = copy_tree()
        self.addCleanup(shutil.rmtree, directory)
        path = directory / "response-signing/v1s/corpus.json"
        path.write_text(path.read_text().replace('"expected_accept": true', '"expected_accept": false', 1))
        with self.assertRaises(AssertionError):
            validator.validate(directory)

    def test_duplicate_object_keys_are_rejected(self):
        directory = copy_tree()
        self.addCleanup(shutil.rmtree, directory)
        path = directory / "response-signing/v1s/manifest.json"
        path.write_text(path.read_text().replace('"schema_version": 1', '"schema_version": 0, "schema_version": 1', 1))
        with self.assertRaises(ValueError):
            validator.validate(directory)


if __name__ == "__main__":
    unittest.main()
