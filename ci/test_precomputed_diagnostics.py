"""Diagnostic template semantics, opt-in validation and legacy isolation."""

import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

import jsonschema

from diagnostic_matcher import assert_diagnostics, matches_template, template_errors

ROOT = Path(__file__).resolve().parent.parent
SUITE = ROOT / 'precomputed-assignments/suites/sdk-diagnostics/cases'
SPEC = importlib.util.spec_from_file_location('diagnostics_validator', ROOT / 'ci/validate-precomputed-fixtures.py')
validator = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(validator)


def event(value):
    return {'type': 'sdk_diagnostic', 'schema_version': 1,
            'payload': {'event_type': 'sdk_initialization', 'value': value}}


class DiagnosticMatcherTests(unittest.TestCase):
    def test_any_values(self):
        for value in [0, False, True, -0.0, 1.5, ' ', '*', '$literal', [None], {'x': None}]:
            with self.subTest(value=value):
                self.assertTrue(matches_template(value, '$any'))
        for value in ['', {}, [], None, float('nan'), float('inf'), -float('inf')]:
            with self.subTest(value=value):
                self.assertFalse(matches_template(value, '$any'))

    def test_missing_and_extra_keys_fail(self):
        self.assertFalse(matches_template({}, {'x': '$any'}))
        self.assertFalse(matches_template({'x': 1, 'extra': 2}, {'x': '$any'}))
        self.assertFalse(matches_template({'x': {'extra': 2}}, {'x': {}}))
        self.assertTrue(matches_template({'x': {}}, {'x': {}}))

    def test_no_coercion_and_structural_numbers(self):
        for actual, template in [(False, 0), (0, False), (True, 1), (1, True), ('1', 1),
                                 (1, '1'), ([], {}), ({}, []), ('anything', '*')]:
            with self.subTest(actual=actual, template=template):
                self.assertFalse(matches_template(actual, template))
        self.assertTrue(matches_template(1.0, 1))
        self.assertTrue(matches_template(-0.0, 0))
        self.assertTrue(matches_template({'b': 2.0, 'a': 1}, {'a': 1.0, 'b': 2}))
        self.assertTrue(matches_template('*', '*'))
        self.assertTrue(matches_template('prefix$any', 'prefix$any'))
        self.assertFalse(matches_template('prefix-value', 'prefix$any'))

    def test_arrays_are_positional_and_equal_length(self):
        self.assertTrue(matches_template([1, False], ['$any', False]))
        self.assertFalse(matches_template([False, 1], ['$any', False]))
        self.assertFalse(matches_template([1, 2], ['$any']))
        self.assertFalse(matches_template([1], ['$any', '$any']))

    def test_invalid_templates_raise(self):
        for template in [None, {'x': None}, ['$any', None], '$unknown', '$any-suffix',
                         '$', '$$any', float('nan'), float('inf')]:
            with self.subTest(template=template):
                with self.assertRaises(ValueError):
                    matches_template(1, template)

    def test_exhaustive_matching(self):
        assert_diagnostics([], [])
        assert_diagnostics([event(1), event(1)], [event(1), event(1)])
        for actual, expected in [([event(1)], []), ([], [event(1)]),
                                 ([event(1), event(2)], [event(1)]),
                                 ([event(1), event(1)], [event(1), event(2)])]:
            with self.subTest(actual=actual, expected=expected):
                with self.assertRaises(AssertionError):
                    assert_diagnostics(actual, expected)

    def test_ordered_and_unordered(self):
        assert_diagnostics([event(2), event(1)], [event(1), event(2)])
        assert_diagnostics([event(1), event(2)], [event(1), event(2)], ordered=True)
        with self.assertRaises(AssertionError):
            assert_diagnostics([event(2), event(1)], [event(1), event(2)], ordered=True)

    def test_unordered_matching_backtracks_for_overlapping_templates(self):
        assert_diagnostics([event(1), event(2)], [event('$any'), event(1)])
        with self.assertRaises(AssertionError):
            assert_diagnostics([event(1), event(2)], [event('$any'), event(1)], ordered=True)

    def test_envelope_discriminator_is_literal(self):
        for field, value in [('type', '$any'), ('schema_version', True), ('schema_version', 2)]:
            template = event(1)
            template[field] = value
            self.assertTrue(template_errors(template))
        template = event(1)
        template['payload']['event_type'] = '$any'
        self.assertTrue(template_errors(template))


class DiagnosticValidationTests(unittest.TestCase):
    def setUp(self):
        self.schema = json.loads((ROOT / 'schemas/precomputed-assignment.schema.json').read_text())
        self.case = json.loads((SUITE / 'initialization-ready-fetch.json').read_text())
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def validate(self, data, suite='sdk-diagnostics', filename=None):
        path = Path(self.temp.name) / (filename or self.case['name'] + '.json')
        path.write_text(json.dumps(data))
        return validator.validate_fixture(path, self.schema, suite)

    def test_schema_and_all_suite_cases(self):
        jsonschema.Draft202012Validator.check_schema(self.schema)
        paths = sorted(SUITE.glob('*.json'))
        self.assertEqual(12, len(paths))
        for path in paths:
            with self.subTest(path=path.name):
                self.assertEqual([], validator.validate_fixture(path, self.schema, 'sdk-diagnostics'))

    def test_explicit_suite_required(self):
        self.assertEqual([], self.validate(self.case))
        self.assertTrue(self.validate(self.case, suite=None))
        del self.case['scenario']
        self.assertTrue(self.validate(self.case))
        self.assertTrue(self.validate(self.case, suite=None))

    def test_filename_agreement(self):
        self.assertTrue(self.validate(self.case, filename='other.json'))

    def test_invalid_templates(self):
        for value in [None, '$unknown', float('nan'), float('inf')]:
            candidate = copy.deepcopy(self.case)
            candidate['expectations']['diagnostics'][0]['payload']['timestamp'] = value
            with self.subTest(value=value):
                self.assertTrue(self.validate(candidate))
        for field, value in [('type', 'flagevaluation'), ('schema_version', 2), ('schema_version', True)]:
            candidate = copy.deepcopy(self.case)
            candidate['expectations']['diagnostics'][0][field] = value
            self.assertTrue(self.validate(candidate))
        self.case['expectations']['diagnostics'][0]['payload']['event_type'] = 'unknown'
        self.assertTrue(self.validate(self.case))

    def test_identity_and_platform(self):
        self.case['expectations']['diagnostics'][0]['payload']['service_id'] = 'service'
        self.assertTrue(self.validate(self.case))
        del self.case['expectations']['diagnostics'][0]['payload']['application_id']
        self.assertEqual([], self.validate(self.case))
        self.case['_include'] = [{'platform': 'ios'}]
        self.assertTrue(self.validate(self.case))

    def test_scenario_required_options_and_closed_shapes(self):
        for field in ['applicationId', 'environment', 'initializationTimeoutMs', 'refetchAfterMs']:
            candidate = copy.deepcopy(self.case)
            del candidate['scenario']['provider'][field]
            self.assertTrue(self.validate(candidate))
        for key, value in [('version', 2), ('requests', [{'outcome': 'hang', 'status': 200}]),
                           ('cache', {'state': 'present'}),
                           ('cache', {'state': 'absent', 'ageMs': 0}),
                           ('steps', [{'action': 'wait', 'diagnostics': 1, 'timeoutMs': 1}])]:
            candidate = copy.deepcopy(self.case)
            candidate['scenario'][key] = value
            with self.subTest(key=key, value=value):
                self.assertTrue(self.validate(candidate))

    def test_legacy_cases_still_require_evaluations(self):
        legacy = json.loads((ROOT / 'precomputed-assignments/cases/emissions/duplicate-evaluation.json').read_text())
        legacy['evaluations'] = []
        self.assertTrue(self.validate(legacy, suite=None, filename=legacy['name'] + '.json'))

    def test_new_expectation_keys_are_optional_and_legacy_nulls_are_unchanged(self):
        legacy = json.loads((ROOT / 'precomputed-assignments/cases/emissions/serial-id-on-exposure.json').read_text())
        self.assertEqual([], self.validate(legacy, suite=None, filename=legacy['name'] + '.json'))
        legacy['expectations'].update(diagnostics=[], orderedDiagnostics=False)
        self.assertEqual([], self.validate(legacy, suite=None, filename=legacy['name'] + '.json'))

    def test_legacy_discovery_excludes_suite(self):
        paths = validator.find_fixtures(ROOT / 'precomputed-assignments/cases')
        self.assertTrue(paths)
        self.assertFalse(set(paths) & set(SUITE.glob('*.json')))


if __name__ == '__main__':
    unittest.main()
