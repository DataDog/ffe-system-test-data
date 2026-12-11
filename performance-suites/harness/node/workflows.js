'use strict'

// Reads the 6 workflow flags and their contexts from performance-suites/workflows.yaml.
//
// The timed context is the matching context, except for bench-wf-layered-no-match: that workflow measures
// a context that matches none of the rules, so it uses the non-matching context.

const fs = require('node:fs')
const YAML = require('yaml')

const DEFAULTS = { BOOLEAN: false, STRING: '__default__', INTEGER: -1, NUMERIC: -1, JSON: {} }
const NO_MATCH_WORKFLOWS = new Set(['bench-wf-layered-no-match'])

/**
 * @param {string} file
 * @returns {Array<{ name: string, flag_key: string, type: string, default: unknown, timed_context: string,
 *   contexts: Record<string, { context: object, expected_variant: string }> }>}
 */
function loadWorkflows (file) {
  const doc = YAML.parse(fs.readFileSync(file, 'utf8'))
  return doc.flags.map(flag => {
    const type = String(flag.value_type).toUpperCase()
    const toContext = c => ({ targetingKey: String(c.targetingKey), ...(c.attributes ?? {}) })
    return {
      name: flag.key,
      flag_key: flag.key,
      type,
      default: DEFAULTS[type],
      timed_context: NO_MATCH_WORKFLOWS.has(flag.key) ? 'non_matching' : 'matching',
      contexts: {
        matching: { context: toContext(flag.contexts.matching), expected_variant: flag.contexts.matching_variant },
        non_matching: {
          context: toContext(flag.contexts.non_matching),
          expected_variant: flag.contexts.non_matching_variant,
        },
      },
    }
  })
}

module.exports = { loadWorkflows }
