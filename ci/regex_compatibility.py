#!/usr/bin/env python3
# Unless explicitly stated otherwise, all files in this repository are licensed under the
# Apache License Version 2.0. This product includes software developed at Datadog
# (https://www.datadoghq.com/). Copyright 2025-Present Datadog, Inc.
"""Preview the base and proposed regex suites against one client SDK checkout, and list the cases it fails.

Each SDK gets the fixtures the way it pulls them: the browser SDK (web) through its ffe-system-test-data submodule,
iOS and Android through the `rules-regex` pin of their fixture importer. The browser SDK has no regex suite runner,
so regex-compatibility/web-regex-suite.spec.ts runs the suite with its evaluator.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET

SUITE = 'evaluation-suites/regex'
WEB_SUBMODULE = 'packages/core/test/ffe-system-test-data'
WEB_SPEC = 'packages/core/test/evaluation/ffe-regex-suite-preview.spec.ts'
PIN_FILE = 'ci/feature-flags-precomputed-fixtures.json'
PIN_NAME = 'rules-regex'
IOS_TEST = 'DatadogFlagsTests/RulesSystemTestDataTests/testRegexSuite'
ANDROID_MODULE = 'features/dd-sdk-android-flags'
ANDROID_TEST = 'com.datadog.android.flags.internal.rules.RulesRegexSystemTestDataTest'
# iOS names a case `file#index`, Android `file[index]`.
CASE_NAME = re.compile(r'([A-Za-z0-9._-]+\.json)(?:#|\[)(\d+)')
PLATFORMS = ('web', 'ios', 'android')


def run(command, cwd=None, env=None, log=None):
    if cwd is not None:
        # The iOS Makefile builds its paths from $(PWD), which a child process otherwise inherits from this one.
        env = {**(os.environ if env is None else env), 'PWD': str(cwd)}
    return subprocess.run(command, cwd=cwd, env=env, check=True, stdout=log, stderr=subprocess.STDOUT if log else None)


def install(args, sha, log):
    """Points the SDK checkout at the fixtures at `sha`."""
    if args.platform == 'web':
        checkout = args.sdk / WEB_SUBMODULE
        run(['git', '-C', str(args.sdk), 'submodule', 'update', '--init', '--depth', '1', '--', WEB_SUBMODULE], log=log)
        run(['git', '-c', 'protocol.file.allow=always', '-C', str(checkout), 'fetch', '--no-tags', str(args.fixtures),
             sha], log=log)
        run(['git', '-C', str(checkout), 'checkout', '--detach', 'FETCH_HEAD'], log=log)
        shutil.copyfile(Path(__file__).with_name('regex-compatibility') / 'web-regex-suite.spec.ts', args.sdk / WEB_SPEC)
        return
    path = args.sdk / PIN_FILE
    pins = json.loads(path.read_text())
    sources = [source for source in pins['sources'] if source.get('name') == PIN_NAME]
    if len(sources) != 1:
        raise ValueError(f'{PIN_FILE} must have one {PIN_NAME} source')
    sources[0]['commit'] = sha
    path.write_text(json.dumps(pins, indent=2) + '\n')
    pull = ['make', 'feature-flags-fixtures-pull'] if args.platform == 'ios' else \
        ['python3', 'ci/sync-feature-flags-precomputed-fixtures.py']
    run(pull, cwd=args.sdk, log=log)


def native_command(platform, output):
    if platform == 'web':
        return ['yarn', 'workspace', '@datadog/flagging-core', 'run', 'jest', '--ci', WEB_SPEC.split('/', 2)[2]]
    if platform == 'android':
        task = ':' + ANDROID_MODULE.replace('/', ':')
        return ['./gradlew', task + ':cleanTestDebugUnitTest', task + ':testDebugUnitTest', '--tests', ANDROID_TEST,
                '--no-daemon', '--no-build-cache', '--console=plain']
    return ['xcodebuild', 'test', '-workspace', 'Datadog.xcworkspace', '-scheme', 'DatadogFlags',
            '-destination', os.environ['IOS_DESTINATION'], '-only-testing:' + IOS_TEST,
            '-resultBundlePath', str(output / 'tests.xcresult'), 'CODE_SIGNING_ALLOWED=NO']


def web_results(output):
    results = json.loads((output / 'results.json').read_text())
    return {'executed': len(results), 'cases': [[r['file'], r['index']] for r in results if not r['passed']],
            'other': []}


def android_results(directory):
    tests = []
    for file in directory.glob('TEST-*.xml'):
        tests.extend(c for c in ET.parse(file).getroot().iter('testcase') if c.get('classname') == ANDROID_TEST)
    cases, other, executed = [], [], 0
    for test in tests:
        name = CASE_NAME.match(test.get('name', ''))
        failure = test.find('failure') if test.find('failure') is not None else test.find('error')
        executed += 1 if name else 0
        if failure is None:
            continue
        if name:
            cases.append([name.group(1), int(name.group(2))])
        else:
            other.append(test.get('name', '') + ': ' + (failure.get('message') or '').splitlines()[0][:300])
    if not tests:
        raise ValueError('No regex suite test in the JUnit reports')
    return {'executed': executed, 'cases': cases, 'other': other}


def ios_results(output):
    # The summary keeps one failure per test, and one XCTest runs every case, so read each failure message.
    raw = subprocess.check_output(['xcrun', 'xcresulttool', 'get', 'test-results', 'tests',
                                   '--path', str(output / 'tests.xcresult')])
    (output / 'tests.json').write_bytes(raw)
    tests = []

    def collect(node):
        if node.get('nodeType') == 'Test Case':
            tests.append(node)
        for child in node.get('children', []):
            collect(child)
    for node in json.loads(raw).get('testNodes', []):
        collect(node)
    if not tests:
        raise ValueError('The regex suite test did not run')
    cases, other = set(), []
    for test in tests:
        for message in test.get('children', []):
            if message.get('nodeType') != 'Failure Message':
                continue
            names = CASE_NAME.findall(message.get('name', ''))
            cases.update((file, int(index)) for file, index in names)
            if not names:
                other.append(message.get('name', '')[:300])
    # Only the failed cases are known.
    return {'executed': None, 'cases': sorted([file, index] for file, index in cases), 'other': other}


def run_revision(args, label, sha):
    output = args.output / label
    output.mkdir()  # Never reuse stale results from an earlier attempt.
    result = {'fixture_sha': sha, 'status': 'setup-failure'}
    try:
        with (output / 'test.log').open('w') as log:
            install(args, sha, log)
            result['status'] = 'build-or-runner-failure'
            if args.platform == 'android':
                # A compilation failure must not reuse the base run's JUnit report.
                reports = args.sdk / ANDROID_MODULE / 'build/test-results/testDebugUnitTest'
                if reports.exists():
                    shutil.rmtree(reports)
            env = {**os.environ, 'PWD': str(args.sdk), 'REGEX_PREVIEW_RESULTS': str(output / 'results.json'),
                   'SKIP_LINT': '1', 'USE_TEST_VISIBILITY': '0'}
            log.flush()
            result['exit_code'] = subprocess.run(native_command(args.platform, output), cwd=args.sdk, env=env,
                                                 stdout=log, stderr=subprocess.STDOUT).returncode
        if args.platform == 'web':
            report = web_results(output)
        elif args.platform == 'android':
            reports = args.sdk / ANDROID_MODULE / 'build/test-results/testDebugUnitTest'
            if reports.exists():
                shutil.copytree(reports, output / 'junit')
            report = android_results(output / 'junit')
        else:
            report = ios_results(output)
        result.update(report)
        result['status'] = 'completed'
    except (OSError, ValueError, KeyError, ET.ParseError, subprocess.CalledProcessError) as error:
        result['error'] = str(error)
    (output / 'result.json').write_text(json.dumps(result, indent=2) + '\n')
    print(f'{label}: {result["status"]}', flush=True)
    return result


def suite_cases(fixtures, sha):
    """The cases of the regex suite at `sha`, by file and index."""
    cases = {}
    listing = subprocess.check_output(['git', '-C', str(fixtures), 'ls-tree', '--name-only', f'{sha}:{SUITE}/cases'])
    for file in listing.decode().split():
        if file.endswith('.json'):
            text = subprocess.check_output(['git', '-C', str(fixtures), 'show', f'{sha}:{SUITE}/cases/{file}'])
            for index, case in enumerate(json.loads(text)):
                cases[(file, index)] = case
    return cases


def identity(file, case):
    return file, case.get('flag'), case.get('targetingKey')


def compare(platform, base, head, base_cases, head_cases):
    """Lists the head failures as new or already failing at the base, and the base failures that head fixes."""
    def failed(revision, cases):
        return {identity(file, cases[(file, index)]): (file, index)
                for file, index in revision.get('cases', []) if (file, index) in cases}
    base_failed, head_failed = failed(base, base_cases), failed(head, head_cases)
    rows = {'new': [], 'still': []}
    for key, (file, index) in sorted(head_failed.items(), key=lambda item: item[1]):
        case = head_cases[(file, index)]
        skips = [entry for entry in case.get('_skip', []) if entry.get('platform') == platform]
        rows['still' if key in base_failed else 'new'].append({
            'case': f'{file}#{index}', 'flag': case.get('flag'), 'input': case.get('attributes', {}).get('value'),
            'expected': case.get('result'), 'skipped_for_platform': bool(skips)})
    rows['fixed'] = sorted(f'{file}#{index}' for key, (file, index) in base_failed.items() if key not in head_failed)
    return rows


def summary(args, sdk_sha, base, head, rows):
    def cell(revision):
        if revision['status'] != 'completed':
            return revision['status']
        executed = 'unknown' if revision.get('executed') is None else revision['executed']
        return f'{len(revision["cases"])} failed of {executed} cases'
    text = (f'### {args.platform} regex suite preview\n\n'
            f'SDK commit: `{sdk_sha}`\n\n'
            '| Fixtures | Revision | Result |\n| --- | --- | --- |\n'
            f'| Base | `{base["fixture_sha"]}` | {cell(base)} |\n'
            f'| Proposed | `{head["fixture_sha"]}` | {cell(head)} |\n\n'
            f'{len(rows["new"])} cases fail only with the proposed fixtures, {len(rows["still"])} fail with both, '
            f'and {len(rows["fixed"])} fail only with the base fixtures. A case marked `skipped_for_platform` has '
            'a `_skip` entry for this platform that the SDK test does not apply. '
            'Advisory unit-test evidence: inspect the native logs before deciding whether the SDK or the fixture '
            'needs a fix.\n')
    for title, key in [('Fail only with the proposed fixtures', 'new'), ('Fail with both', 'still'),
                       ('Fail only with the base fixtures', 'fixed')]:
        if rows[key]:
            # JSON escaping prevents inputs and test names from injecting Markdown/HTML.
            details = json.dumps(rows[key], indent=2, ensure_ascii=True).replace('`', '\\u0060').replace('<', '\\u003c')
            text += f'\n<details><summary>{title} ({len(rows[key])})</summary>\n\n```json\n{details}\n```\n\n</details>\n'
    for label, revision in [('Base', base), ('Proposed', head)]:
        if revision.get('other'):
            details = json.dumps(revision['other'][:20], indent=2).replace('`', '\\u0060').replace('<', '\\u003c')
            text += f'\n{label} failures outside the cases (first 20):\n\n```json\n{details}\n```\n'
    return text


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--platform', choices=PLATFORMS, required=True)
    for name in ('fixtures', 'sdk', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--base', required=True)
    parser.add_argument('--head', required=True)
    args = parser.parse_args()
    args.fixtures, args.sdk, args.output = (p.resolve() for p in (args.fixtures, args.sdk, args.output))
    args.output.mkdir(parents=True, exist_ok=True)
    sdk_sha = subprocess.check_output(['git', '-C', str(args.sdk), 'rev-parse', 'HEAD']).decode().strip()
    base_sha, head_sha = [subprocess.check_output(['git', '-C', str(args.fixtures), 'rev-parse', '--verify',
                                                   s + '^{commit}']).decode().strip() for s in (args.base, args.head)]
    base = run_revision(args, 'base', base_sha)
    head = run_revision(args, 'head', head_sha)
    rows = compare(args.platform, base, head, suite_cases(args.fixtures, base_sha), suite_cases(args.fixtures, head_sha))
    (args.output / 'comparison.json').write_text(json.dumps(
        {'platform': args.platform, 'sdk_sha': sdk_sha, 'base': base, 'head': head, **rows}, indent=2) + '\n')
    text = summary(args, sdk_sha, base, head, rows)
    print(text)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as file:
            file.write(text)
    completed = base['status'] == head['status'] == 'completed'
    if completed and (rows['new'] or head.get('other')):
        print(f'::warning title=Regex suite preview::{args.platform}: {len(rows["new"])} cases fail only with the '
              'proposed fixtures; see the job summary.')
    # Completed comparisons are advisory. Setup/execution gaps must stay visibly failed.
    return 0 if completed else 1


if __name__ == '__main__':
    raise SystemExit(main())
