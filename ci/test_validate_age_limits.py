import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location('age_limits_validator', ROOT / 'ci/validate-age-limits.py')
validator = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(validator)


class AgeLimitValidationTest(unittest.TestCase):
    def setUp(self):
        self.schema = json.loads((ROOT / 'schemas/age-limits.schema.json').read_text())
        self.stale = json.loads((ROOT / 'age-limits/cases/stale-then-expire.json').read_text())
        self.cached = json.loads((ROOT / 'age-limits/cases/stored-time-future.json').read_text())
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

    def validate(self, value, name=None):
        path = Path(self.directory.name) / f"{name or value['name']}.json"
        path.write_text(json.dumps(value))
        return validator.validate_case(path, self.schema)

    def test_every_case_is_valid(self):
        for path in sorted((ROOT / 'age-limits/cases').glob('*.json')):
            with self.subTest(case=path.name):
                self.assertEqual([], validator.validate_case(path, self.schema))

    def test_name_must_match_filename(self):
        self.assertTrue(self.validate(self.stale, name='other-name'))

    def test_duplicate_keys_fail(self):
        path = Path(self.directory.name) / 'stale-then-expire.json'
        path.write_text('{"name": "a", "name": "b"}')
        self.assertTrue(validator.validate_case(path, self.schema))

    def test_first_step_must_be_launch(self):
        self.stale['steps'].insert(0, self.stale['steps'].pop(1))
        self.assertTrue(self.validate(self.stale))

    def test_monotonic_clock_must_not_decrease(self):
        self.stale['steps'][-1]['at']['mono'] = 1
        self.assertTrue(self.validate(self.stale))

    def test_wall_clock_decreases_only_at_a_clock_change(self):
        self.stale['steps'][-1]['at']['wall'] = 900
        self.assertTrue(self.validate(self.stale))
        self.stale['steps'][-1]['op'] = 'wallClockChange'
        self.stale['steps'][-1]['expected'] = {'state': 'error'}
        for field in ('flag', 'variationType', 'defaultValue'):
            del self.stale['steps'][-1][field]
        self.assertEqual([], self.validate(self.stale))

    def test_response_needs_a_started_request(self):
        self.stale['steps'][2]['request'] = 'r9'
        self.assertTrue(self.validate(self.stale))

    def test_request_completes_once(self):
        self.stale['steps'][4]['expected']['completions'] = {'r1': None}
        self.assertTrue(self.validate(self.stale))

    def test_unknown_completion_error_fails(self):
        self.stale['steps'][2]['expected']['completions'] = {'r1': 'timeout'}
        self.assertTrue(self.validate(self.stale))

    def test_error_evaluation_returns_the_default(self):
        evaluation = self.stale['steps'][-1]
        evaluation['expected']['value'] = True
        self.assertTrue(self.validate(self.stale))

    def test_error_code_needs_reason_error(self):
        self.stale['steps'][-1]['expected']['reason'] = 'STALE'
        self.assertTrue(self.validate(self.stale))

    def test_served_value_needs_a_variant(self):
        self.stale['steps'][3]['expected']['variant'] = None
        self.assertTrue(self.validate(self.stale))

    def test_stored_time_kind_matches_the_launch(self):
        self.cached['cache']['storedRequestTime']['wall'] = 900
        self.assertTrue(self.validate(self.cached))
        self.cached['cache']['storedRequestTime']['kind'] = 'valid'
        self.assertEqual([], self.validate(self.cached))

    def test_malformed_stored_time_is_not_a_number(self):
        self.cached['cache']['storedRequestTime'] = {'kind': 'malformed', 'raw': 5}
        self.assertTrue(self.validate(self.cached))

    def test_pending_cache_read_needs_one_completion(self):
        self.cached['steps'][0]['cacheRead'] = 'pending'
        self.assertTrue(self.validate(self.cached))

    def test_initialization_timeout_step_needs_the_field(self):
        case = json.loads((ROOT / 'age-limits/cases/initialization-timeout-retires-startup-cache.json').read_text())
        del case['initializationTimeout']
        self.assertTrue(self.validate(case))

    def test_known_divergence_names_an_existing_step(self):
        self.stale['knownDivergences'] = [{'platform': 'web', 'step': 99, 'actual': 'x', 'decision': 'y'}]
        self.assertTrue(self.validate(self.stale))
        self.stale['knownDivergences'][0]['step'] = 3
        self.assertEqual([], self.validate(self.stale))

    def test_skip_and_include_are_mutually_exclusive(self):
        case = copy.deepcopy(self.stale)
        case['_skip'] = [{'platform': 'web'}]
        case['_include'] = [{'platform': 'ios'}]
        self.assertTrue(self.validate(case))


if __name__ == '__main__':
    unittest.main()
