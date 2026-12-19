# Unless explicitly stated otherwise, all files in this repository are licensed under the
# Apache License Version 2.0. This product includes software developed at Datadog
# (https://www.datadoghq.com/). Copyright 2025-Present Datadog, Inc.
"""Exercise result parsing, pin rewriting and case comparison without native toolchains."""
import argparse
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import regex_compatibility as preview


def case(flag, key, value='a', skip=None):
    result = {'attributes': {'value': value}, 'flag': flag, 'targetingKey': key,
              'result': {'reason': 'TARGETING_MATCH', 'value': 'match'}}
    if skip:
        result['_skip'] = [{'platform': skip, 'reason': 'On purpose.'}]
    return result


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.sdk = self.root / 'sdk'
        self.sdk.mkdir()

    def test_case_names_of_ios_and_android(self):
        self.assertEqual(preview.CASE_NAME.findall('XCTAssertEqual failed - case-folding.json#3: no match'),
                         [('case-folding.json', '3')])
        self.assertEqual(preview.CASE_NAME.match('verbose-mode.json[11] regex-verbose-property {"value":"a"}').groups(),
                         ('verbose-mode.json', '11'))

    def test_android_report_separates_cases_from_suite_assertions(self):
        (self.root / 'TEST-regex.xml').write_text(f'''<testsuite>
          <testcase classname="{preview.ANDROID_TEST}" name="literals.json[0] regex-contains {{}}"/>
          <testcase classname="{preview.ANDROID_TEST}" name="literals.json[1] regex-contains {{}}"><failure message="x"/></testcase>
          <testcase classname="{preview.ANDROID_TEST}" name="M run every case W evaluate() {{regex suite}}()">
            <failure message="Expected size: 57 but was: 322&#10;more"/></testcase>
          <testcase classname="OtherTest" name="literals.json[2] unrelated"><failure/></testcase>
        </testsuite>''')
        report = preview.android_results(self.root)
        self.assertEqual(report['executed'], 2)
        self.assertEqual(report['cases'], [['literals.json', 1]])
        self.assertEqual(report['other'], ['M run every case W evaluate() {regex suite}(): Expected size: 57 but was: 322'])

    def test_android_report_without_the_suite_fails(self):
        (self.root / 'TEST-other.xml').write_text('<testsuite><testcase classname="OtherTest" name="a"/></testsuite>')
        with self.assertRaises(ValueError):
            preview.android_results(self.root)

    def test_ios_report_reads_case_names_from_failure_messages(self):
        messages = ['XCTAssertEqual failed: ("DEFAULT") is not equal to ("TARGETING_MATCH") - escapes.json#4',
                    'XCTAssertTrue failed - escapes.json#4: expected value',
                    'The shared rules fixtures are missing.']
        tests = {'testNodes': [{'nodeType': 'Test Plan', 'children': [{
            'nodeType': 'Test Case', 'name': 'testRegexSuite()',
            'children': [{'nodeType': 'Failure Message', 'name': message} for message in messages]}]}]}
        with patch.object(preview.subprocess, 'check_output', return_value=json.dumps(tests).encode()):
            report = preview.ios_results(self.root)
        self.assertEqual(report['cases'], [['escapes.json', 4]])
        self.assertEqual(report['other'], ['The shared rules fixtures are missing.'])

    def test_mobile_install_moves_only_the_regex_pin(self):
        pins = {'sources': [{'name': 'rules-core', 'commit': 'a' * 40}, {'name': 'rules-regex', 'commit': 'b' * 40}]}
        (self.sdk / 'ci').mkdir()
        (self.sdk / preview.PIN_FILE).write_text(json.dumps(pins))
        args = argparse.Namespace(platform='android', sdk=self.sdk, fixtures=self.root)
        with patch.object(preview, 'run') as run:
            preview.install(args, 'c' * 40, None)
        written = json.loads((self.sdk / preview.PIN_FILE).read_text())
        self.assertEqual([source['commit'] for source in written['sources']], ['a' * 40, 'c' * 40])
        self.assertEqual(run.call_args.args[0], ['python3', 'ci/sync-feature-flags-precomputed-fixtures.py'])

    def test_commands_see_their_working_directory_as_pwd(self):
        # The iOS Makefile reads $(PWD). A shell would correct a wrong PWD, so check it from Python.
        with (self.root / 'pwd.log').open('w') as log:
            preview.run([sys.executable, '-c', 'import os; print(os.environ["PWD"])'], cwd=self.sdk, log=log)
        self.assertEqual((self.root / 'pwd.log').read_text().strip(), str(self.sdk))

    def test_comparison_matches_cases_by_flag_and_targeting_key(self):
        base_cases = {('a.json', 0): case('f', 'f-0'), ('a.json', 1): case('g', 'g-0')}
        # The proposed fixtures add a case before the existing ones, so the indexes move.
        head_cases = {('a.json', 0): case('n', 'n-0', skip='android'), ('a.json', 1): case('f', 'f-0'),
                      ('a.json', 2): case('g', 'g-0')}
        base = {'cases': [['a.json', 0], ['a.json', 1]]}
        head = {'cases': [['a.json', 0], ['a.json', 1]]}
        rows = preview.compare('android', base, head, base_cases, head_cases)
        self.assertEqual([row['case'] for row in rows['new']], ['a.json#0'])
        self.assertTrue(rows['new'][0]['skipped_for_platform'])
        self.assertEqual([row['case'] for row in rows['still']], ['a.json#1'])
        self.assertEqual(rows['fixed'], ['a.json#1'])


if __name__ == '__main__':
    unittest.main()
