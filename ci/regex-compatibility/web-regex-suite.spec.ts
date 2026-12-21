// Unless explicitly stated otherwise, all files in this repository are licensed under the Apache License Version 2.0.
// This product includes software developed at Datadog (https://www.datadoghq.com/). Copyright 2025-Present Datadog, Inc.
//
// ci/regex_compatibility.py copies this file into a disposable checkout of DataDog/openfeature-js-client, as
// packages/core/test/evaluation/. The browser SDK has no runner for the regex suite, so this one evaluates every case
// with the SDK's own evaluator and writes one result per case to REGEX_PREVIEW_RESULTS.
import fs from 'node:fs'
import path from 'node:path'
import type { EvaluationContext, Logger } from '@openfeature/core'
import { evaluateRulesBasedConfiguration, type UniversalFlagConfigurationV1 } from '../../src/evaluation'

type PlatformFilter = { platform: string; reason?: string }[]

type RegexCase = {
  attributes: Record<string, unknown>
  // Every flag of the suite is a STRING flag.
  defaultValue: string
  flag: string
  result: { value: string; reason: string; errorCode?: string }
  targetingKey: string
  _skip?: PlatformFilter
  _include?: PlatformFilter
}

const PLATFORM = 'web'
// The inputs of backtracking.json can take seconds or more in a backtracking engine, such as JavaScript's.
const SKIPPED_FILES = new Set(['backtracking.json'])
const suite = path.join(__dirname, '../ffe-system-test-data/evaluation-suites/regex')
const logger: Logger = { error: () => {}, warn: () => {}, info: () => {}, debug: () => {} }

function applies(testCase: RegexCase): boolean {
  if (testCase._skip?.some((entry) => entry.platform === PLATFORM)) return false
  return testCase._include === undefined || testCase._include.some((entry) => entry.platform === PLATFORM)
}

describe('ffe-system-test-data regex suite (compatibility preview)', () => {
  it('evaluates every case like the Rust regex crate', () => {
    const configuration = JSON.parse(
      fs.readFileSync(path.join(suite, 'ufc-config.json'), 'utf8')
    ) as UniversalFlagConfigurationV1
    const results: { file: string; index: number; flag: string; passed: boolean; actual: unknown }[] = []
    const files = fs
      .readdirSync(path.join(suite, 'cases'))
      .filter((file) => file.endsWith('.json') && !SKIPPED_FILES.has(file))
      .sort()
    for (const file of files) {
      const cases = JSON.parse(fs.readFileSync(path.join(suite, 'cases', file), 'utf8')) as RegexCase[]
      cases.forEach((testCase, index) => {
        if (!applies(testCase)) return
        const context: EvaluationContext = { targetingKey: testCase.targetingKey, ...testCase.attributes }
        const actual = evaluateRulesBasedConfiguration(
          configuration,
          'string',
          testCase.flag,
          testCase.defaultValue,
          context,
          logger
        )
        const expected = testCase.result
        const passed =
          actual.value === expected.value &&
          actual.reason === expected.reason &&
          (expected.errorCode === undefined || actual.errorCode === expected.errorCode)
        results.push({
          file,
          index,
          flag: testCase.flag,
          passed,
          actual: { value: actual.value, reason: actual.reason, errorCode: actual.errorCode ?? null },
        })
      })
    }
    fs.writeFileSync(process.env.REGEX_PREVIEW_RESULTS ?? 'regex-preview-results.json', JSON.stringify(results))
    expect(results.length).toBeGreaterThan(0)
    expect(results.filter((result) => !result.passed)).toEqual([])
  })
})
