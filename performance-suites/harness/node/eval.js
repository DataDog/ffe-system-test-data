'use strict'

// Evaluation time. Loads the provider from the CDN, checks each workflow flag for its expected variant,
// then times each workflow with tinybench. Run with `node --expose-gc`. Prints one JSON line on stdout.
//
// Environment:
//   WORKFLOWS_FILE   path to workflows.yaml (default /inputs/workflows.yaml)
//   ITERATIONS       timed calls per workflow (default 100000)
//   WARMUP           warmup calls per workflow (default 20000)
//   KEYS_FILE        optional output of expected_local.py: targeting keys of the shard-only flags, chosen for the
//                    shard salts of local UFC files. They replace the workflows.yaml keys of those flags only.
// Exposure logging is set with DD_FEATURE_FLAGS_EXPOSURES_DATADOG_LOGGING_ENABLED (dd-trace setting).

const { performance } = require('node:perf_hooks')

const tracer = require('dd-trace').init()
const { OpenFeature } = require('@openfeature/server-sdk')
const { Bench } = require('tinybench')
const { loadWorkflows } = require('./workflows')

const ITERATIONS = Number(process.env.ITERATIONS || 100_000)
const WARMUP = Number(process.env.WARMUP || 20_000)

// Some packages do not export package.json, so read it from node_modules.
function packageVersion (name) {
  const file = require('node:path').join(__dirname, 'node_modules', name, 'package.json')
  return JSON.parse(require('node:fs').readFileSync(file, 'utf8')).version
}

function gc () {
  if (global.gc) global.gc()
}

function detailsCall (client, wf, context) {
  switch (wf.type) {
    case 'BOOLEAN': return () => client.getBooleanDetails(wf.flag_key, wf.default, context)
    case 'STRING': return () => client.getStringDetails(wf.flag_key, wf.default, context)
    case 'INTEGER':
    case 'NUMERIC': return () => client.getNumberDetails(wf.flag_key, wf.default, context)
    case 'JSON': return () => client.getObjectDetails(wf.flag_key, wf.default, context)
    default: throw new Error(`unknown flag type ${wf.type} for ${wf.flag_key}`)
  }
}

function quantile (sorted, q) {
  if (sorted.length === 0) return null
  const pos = (sorted.length - 1) * q
  const lo = Math.floor(pos)
  const hi = Math.ceil(pos)
  return sorted[lo] + (sorted[hi] - sorted[lo]) * (pos - lo)
}

function summarize (samplesMs) {
  const s = Array.from(samplesMs).sort((a, b) => a - b)
  const ns = v => v === null ? null : v * 1e6
  const mean = s.reduce((a, b) => a + b, 0) / s.length
  return {
    count: s.length,
    p50_ns: ns(quantile(s, 0.50)),
    p90_ns: ns(quantile(s, 0.90)),
    p99_ns: ns(quantile(s, 0.99)),
    p999_ns: ns(quantile(s, 0.999)),
    mean_ns: ns(mean),
    min_ns: ns(s[0]),
    max_ns: ns(s[s.length - 1]),
  }
}

async function runTask (name, fn) {
  gc()
  const bench = new Bench({
    iterations: ITERATIONS,
    time: 0,
    warmup: true,
    warmupIterations: WARMUP,
    warmupTime: 0,
    retainSamples: true,
  })
  bench.add(name, fn)
  await bench.run()
  const task = bench.tasks[0]
  if (task.result.error) throw task.result.error
  return summarize(task.result.latency.samples)
}

async function main () {
  const workflows = loadWorkflows(process.env.WORKFLOWS_FILE || '/inputs/workflows.yaml')

  const t0 = performance.now()
  const provider = tracer.openfeature
  await OpenFeature.setProviderAndWait(provider)
  const readyMs = performance.now() - t0
  const client = OpenFeature.getClient('ffe-perf')
  const flagCount = Object.keys(provider.getConfiguration()?.flags ?? {}).length

  // Correctness first: check both contexts of each workflow. A workflow with a wrong result gets no number.
  const localKeys = process.env.KEYS_FILE
    ? JSON.parse(require('node:fs').readFileSync(process.env.KEYS_FILE, 'utf8'))
    : {}
  const results = []
  for (const wf of workflows) {
    const checks = {}
    for (const [kind, entry] of Object.entries(wf.contexts)) {
      const local = localKeys[wf.flag_key]?.[kind]
      // Offline: the targeting key comes from expected_local.py; the expected variant stays the one of workflows.yaml.
      if (local) entry.context = { ...entry.context, targetingKey: local.targetingKey }
      const { context, expected_variant: expected } = entry
      const details = await detailsCall(client, wf, context)()
      checks[kind] = {
        expected_variant: expected,
        targeting_key: context.targetingKey,
        targeting_key_source: local ? 'keys chosen for local UFC shard salts' : 'workflows.yaml',
        actual_variant: details.variant ?? null,
        reason: details.reason ?? null,
        error_code: details.errorCode ?? null,
        correct: details.variant === expected && details.errorCode === undefined,
      }
    }
    const timed = wf.contexts[wf.timed_context]
    results.push({
      workflow: wf.name,
      flag_key: wf.flag_key,
      timed_context: wf.timed_context,
      expected_variant: timed.expected_variant,
      checks,
      // Only the timed context gates the number. The other context's check is reported in `checks`.
      correct: checks[wf.timed_context].correct,
      all_checks_correct: Object.values(checks).every(c => c.correct),
      call: detailsCall(client, wf, timed.context),
    })
  }

  // Baseline: one awaited no-op call, to show the cost of the timer and the await alone.
  const baseline = await runTask('baseline-async-noop', async () => {})

  for (const r of results) {
    if (!r.correct) continue
    r.latency = await runTask(r.workflow, r.call)
    // Recheck after the timed loop: the result must not change during the run.
    const after = await r.call()
    if (after.variant !== r.expected_variant) {
      r.correct = false
      r.error = `variant changed during run: ${after.variant}`
      delete r.latency
    }
  }

  const out = {
    ok: true,
    exposure_logging: process.env.DD_FEATURE_FLAGS_EXPOSURES_DATADOG_LOGGING_ENABLED !== 'false',
    iterations: ITERATIONS,
    warmup_iterations: WARMUP,
    flag_count: flagCount,
    ready_ms: readyMs,
    baseline,
    workflows: results.map(({ call, ...rest }) => rest),
    rss_bytes: process.memoryUsage().rss,
    node_version: process.version,
    dd_trace_version: packageVersion('dd-trace'),
    openfeature_server_sdk_version: packageVersion('@openfeature/server-sdk'),
    tinybench_version: packageVersion('tinybench'),
  }
  process.stdout.write(JSON.stringify(out) + '\n')
  await OpenFeature.close()
  process.exit(0)
}

main().catch(error => {
  process.stdout.write(JSON.stringify({ ok: false, error: String(error?.stack ?? error) }) + '\n')
  process.exit(1)
})
