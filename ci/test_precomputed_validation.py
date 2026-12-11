import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location('validator', ROOT / 'ci/validate-precomputed-fixtures.py')
validator = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(validator)


class PrecomputedValidationTest(unittest.TestCase):
    def setUp(self):
        self.schema = json.loads((ROOT / 'schemas/precomputed-assignment.schema.json').read_text())
        self.case = json.loads((ROOT / 'precomputed-assignments/cases/evaluator/numeric-number.json').read_text())
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

    def validate(self, value):
        path = Path(self.directory.name) / 'numeric-number.json'
        path.write_text(json.dumps(value))
        return validator.validate_fixture(path, self.schema)

    def test_valid_numeric_matrix(self):
        self.assertEqual([], self.validate(self.case))

    def test_restored_reason_is_allowed_on_success(self):
        self.case['evaluations'][0]['restoredReason'] = 'CACHED'
        self.assertEqual([], self.validate(self.case))

    def test_restored_reason_is_rejected_on_error(self):
        evaluation = self.case['evaluations'][0]
        evaluation['restoredReason'] = 'CACHED'
        evaluation['expectedResult'].update({'reason': 'ERROR', 'errorCode': 'TYPE_MISMATCH'})
        self.assertTrue(any('restoredReason' in error for error in self.validate(self.case)))

    def test_restored_reason_is_rejected_when_only_error_code_is_set(self):
        evaluation = self.case['evaluations'][0]
        evaluation['restoredReason'] = 'CACHED'
        evaluation['expectedResult']['errorCode'] = 'TYPE_MISMATCH'
        self.assertTrue(any('restoredReason' in error for error in self.validate(self.case)))

    def test_restored_reason_is_rejected_when_only_reason_is_error(self):
        evaluation = self.case['evaluations'][0]
        evaluation['restoredReason'] = 'CACHED'
        evaluation['expectedResult'].update({'reason': 'ERROR', 'errorCode': None})
        self.assertTrue(any('restoredReason' in error for error in self.validate(self.case)))

    def test_roku_platform_is_valid(self):
        self.case['_skip'] = [{'platform': 'roku', 'reason': 'Plain responses only.'}]
        self.assertEqual([], self.validate(self.case))

    def test_unknown_platform_fails(self):
        self.case['_skip'] = [{'platform': 'andriod'}]
        self.assertTrue(self.validate(self.case))

    def test_rejected_response_cannot_also_evaluate(self):
        self.case['expectedResponseError'] = 'INVALID_RESPONSE'
        self.assertTrue(self.validate(self.case))

    def test_empty_evaluations_require_rejection(self):
        self.case['evaluations'] = []
        self.assertTrue(self.validate(self.case))
        self.case['expectedResponseError'] = 'INVALID_RESPONSE'
        self.case['expectations'] = {'noUnmatchedEvents': True, 'exposures': [], 'evaluationEvents': []}
        self.assertEqual([], self.validate(self.case))

    def test_rejected_response_cannot_allow_or_expect_events(self):
        self.case['evaluations'] = []
        self.case['expectedResponseError'] = 'INVALID_RESPONSE'
        for expectations in [{}, {'noUnmatchedEvents': False},
                             {'noUnmatchedEvents': True, 'exposures': [{'_count': 1}]},
                             {'noUnmatchedEvents': True, 'evaluationEvents': [{'_count': 1}]}]:
            with self.subTest(expectations=expectations):
                self.case['expectations'] = expectations
                self.assertTrue(self.validate(self.case))

    def test_non_object_is_reported_not_crashed(self):
        self.assertTrue(self.validate([]))

    def test_malformed_expectations_are_reported_not_crashed(self):
        for value in [None, [], {"exposures": None}, {"exposures": [None]}]:
            self.case['expectations'] = value
            self.assertTrue(self.validate(self.case))

    def test_payload_keys_are_not_platform_filters(self):
        self.case['response']['custom'] = {'_skip': 'payload', '_include': 'payload'}
        self.assertEqual([], self.validate(self.case))

    def test_assignment_and_error_maps_are_mutually_exclusive(self):
        attributes = self.case['response']['data']['attributes']
        assigned_key = next(iter(attributes['flags']))
        attributes['flagEvaluationErrors'] = {
            assigned_key: {
                'reason': 'ERROR',
                'errorCode': 'GENERAL',
                'errorMessage': 'A prerequisite flag could not be evaluated',
                'dependencyEvaluations': [],
            }
        }
        self.assertTrue(self.validate(self.case))

    def test_error_entries_require_general_reason_and_code(self):
        attributes = self.case['response']['data']['attributes']
        for entry in [
            {},
            {'reason': 'ERROR'},
            {
                'reason': 'ERROR',
                'errorCode': 'FLAG_NOT_FOUND',
                'errorMessage': 'A prerequisite flag could not be evaluated',
                'dependencyEvaluations': [],
            },
        ]:
            with self.subTest(entry=entry):
                candidate = copy.deepcopy(self.case)
                candidate['response']['data']['attributes']['flagEvaluationErrors'] = {
                    'failed': entry
                }
                self.assertTrue(self.validate(candidate))

    def test_error_details_and_dependencies_are_optional(self):
        for entry in [
            {'reason': 'ERROR', 'errorCode': 'GENERAL'},
            {
                'reason': 'ERROR',
                'errorCode': 'GENERAL',
                'errorMessage': 'A prerequisite flag could not be evaluated',
                'dependencyEvaluations': [],
            },
        ]:
            with self.subTest(entry=entry):
                candidate = copy.deepcopy(self.case)
                candidate['response']['data']['attributes']['flagEvaluationErrors'] = {
                    'failed': entry
                }
                self.assertEqual([], self.validate(candidate))

    def test_dependency_evaluations_are_one_of_success_or_error(self):
        attributes = self.case['response']['data']['attributes']
        assigned_key = next(iter(attributes['flags']))
        for entry, valid in [
            ({'flagKey': 'parent', 'isPresentInAssignment': True}, True),
            ({'flagKey': 'parent', 'reason': 'ERROR', 'errorCode': 'GENERAL'}, True),
            ({'flagKey': 'parent'}, False),
            ({'flagKey': 'parent', 'isPresentInAssignment': True, 'errorCode': 'GENERAL'}, False),
            ({'flagKey': 'parent', 'reason': 'ERROR', 'errorCode': 'GENERAL',
              'isPresentInAssignment': False}, False),
        ]:
            with self.subTest(entry=entry):
                candidate = copy.deepcopy(self.case)
                candidate['response']['data']['attributes']['flags'][assigned_key][
                    'dependencyEvaluations'
                ] = [entry]
                self.assertEqual(not valid, bool(self.validate(candidate)))

    def test_dependency_encryption_scheme_is_validated_when_present(self):
        self.case['response']['data']['attributes']['obfuscation'] = {
            'scheme': 'flag-key-sha256-v1',
            'salt': '000102030405060708090a0b0c0d0e0f',
            'dependencyKeyEncryption': {
                'scheme': 'dependency-key-hkdf-sha256-aes-256-gcm-v1'
            },
        }
        self.assertEqual([], self.validate(self.case))
        self.case['response']['data']['attributes']['obfuscation'][
            'dependencyKeyEncryption'
        ]['scheme'] = 'unknown'
        self.assertTrue(self.validate(self.case))

    def test_new_nested_fixture_is_discovered(self):
        path = Path(self.directory.name) / 'new' / 'nested' / 'numeric-number.json'
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(self.case))
        self.assertEqual([path], validator.find_fixtures(Path(self.directory.name)))

    def test_empty_directory_fails(self):
        result = subprocess.run([sys.executable, str(ROOT / 'ci/validate-precomputed-fixtures.py'),
                                 '--schema', str(ROOT / 'schemas/precomputed-assignment.schema.json'), self.directory.name],
                                capture_output=True)
        self.assertEqual(1, result.returncode)


if __name__ == '__main__':
    unittest.main()
