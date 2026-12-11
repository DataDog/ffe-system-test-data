'use strict'

// Turns the raw runs of run.sh into perf-result files (performance-suites/perf-result.schema.json).
//   node summarize.js <raw dir> <meta.json> <results dir>
// Writes, per profile:
//   time_to_ready_cold.json                       one perf-result
//   evaluation.<workflow>.exposure-<on|off>.json  one perf-result per correct workflow
//   summary.json                                  memory, config bytes, correctness checks and per-run values

const fs = require('node:fs')
const path = require('node:path')

const [rawDir, metaFile, resultsDir] = process.argv.slice(2)
const meta = JSON.parse(fs.readFileSync(metaFile, 'utf8'))

function quantile (values, q) {
  const s = [...values].sort((a, b) => a - b)
  const pos = (s.length - 1) * q
  const lo = Math.floor(pos)
  const hi = Math.ceil(pos)
  return s[lo] + (s[hi] - s[lo]) * (pos - lo)
}

const median = values => quantile(values, 0.5)
const round = (v, digits = 3) => v === null || v === undefined ? v : Number(v.toFixed(digits))

function load1m (uptime) {
  const m = /load average:\s*([\d.]+)/.exec(uptime)
  return m ? Number(m[1]) : null
}

function readJson (file) {
  try {
    return JSON.parse(fs.readFileSync(file, 'utf8').trim().split('\n').pop())
  } catch {
    return undefined
  }
}

const LOCAL_NETWORK = { kind: 'local-mock', endpoint: 'cdn-mock.js container (local UFC files)', rtt_ms: null, throttle: null }

function readSource (dir) {
  try {
    return fs.readFileSync(path.join(dir, 'source.txt'), 'utf8').trim()
  } catch {
    return 'staging-cdn'
  }
}

let network = meta.network

function base (profile, runtimeName) {
  return {
    sdk: 'dd-trace-js',
    sdk_version: meta.sdk_version,
    sdk_commit: meta.sdk_commit,
    host: meta.host,
    runtime: { kind: 'container', name: runtimeName, cpu_limit: 2, memory_limit_mb: 4096 },
    network,
    profile,
  }
}

function write (file, value) {
  fs.mkdirSync(path.dirname(file), { recursive: true })
  fs.writeFileSync(file, JSON.stringify(value, null, 2) + '\n')
}

for (const profile of fs.readdirSync(rawDir).sort()) {
  const dir = path.join(rawDir, profile)
  const outDir = path.join(resultsDir, profile)
  const source = readSource(dir)
  network = source === 'local-ufc' ? LOCAL_NETWORK : meta.network
  const summary = { profile, source, ready_runs: [], evaluation: {} }

  const readyNames = fs.readdirSync(dir).filter(f => /^ready-\d+\.json$/.test(f)).sort()
  const runs = readyNames.map(f => ({
    result: readJson(path.join(dir, f)),
    env: readJson(path.join(dir, f.replace('.json', '.env.json'))),
  }))
  const ok = runs.filter(r => r.result?.ok)
  let runtimeName
  for (const r of runs) {
    summary.ready_runs.push({ ...r.result, ...r.env })
  }
  if (ok.length > 0) {
    runtimeName = `container 2 vCPU 4 GB; Node.js ${ok[0].result.node_version} (Debian bookworm)`
    const m = name => ok.map(r => r.result.marks_ms[name])
    const phase = (from, to) => median(ok.map(r => r.result.marks_ms[to] - (from ? r.result.marks_ms[from] : 0)))
    const ready = m('ready')
    write(path.join(outDir, 'time_to_ready_cold.json'), {
      ...base(profile, runtimeName),
      measurement: 'time_to_ready_cold',
      workflow: null,
      // dd-trace default: exposure logging is on.
      exposure_logging: true,
      phases: {
        create_to_request: round(phase(null, 'request_start')),
        fetch: round(phase('request_start', 'download_done')),
        gunzip: round(phase('download_done', 'parse_start')),
        parse: round(phase('parse_start', 'parse_done')),
        store_and_ready_event: round(phase('parse_done', 'ready')),
      },
      n: ok.length,
      p50: round(quantile(ready, 0.5)),
      p90: round(quantile(ready, 0.9)),
      p99: round(quantile(ready, 0.99)),
      unit: 'ms',
      started_at: ok[0].env.started_at,
      load_avg_before: load1m(ok[0].env.uptime_before),
      load_avg_after: load1m(ok[ok.length - 1].env.uptime_after),
    })
    summary.time_to_ready = {
      runs: runs.length,
      ok_runs: ok.length,
      flag_count: ok[0].result.flag_count,
      rss_after_load_bytes_median: median(ok.map(r => r.result.rss_after_load_bytes)),
      rss_after_gc_bytes_median: median(ok.map(r => r.result.rss_after_gc_bytes)),
      config_wire_body_bytes: median(ok.map(r => r.result.wire_body_bytes)),
      config_content_encoding: ok[0].result.content_encoding,
      config_decoded_chars: median(ok.map(r => r.result.decoded_body_chars)),
      process_start_to_ready_ms_median: round(median(ok.map(r => r.result.process_start_to_ready_ms))),
      tracer_init_ms_median: round(median(ok.map(r => r.result.tracer_init_ms))),
    }
  }

  for (const exposure of ['true', 'false']) {
    const result = readJson(path.join(dir, `eval-exposure-${exposure}.json`))
    const env = readJson(path.join(dir, `eval-exposure-${exposure}.env.json`))
    if (!result) continue
    summary.evaluation[`exposure_${exposure === 'true' ? 'on' : 'off'}`] = { ...result, ...env }
    if (!result.ok) continue
    const name = runtimeName ?? `container 2 vCPU 4 GB; Node.js ${result.node_version} (Debian bookworm)`
    for (const wf of result.workflows) {
      if (!wf.correct || !wf.latency) continue
      write(path.join(outDir, `evaluation.${wf.workflow}.exposure-${exposure === 'true' ? 'on' : 'off'}.json`), {
        ...base(profile, name),
        measurement: 'evaluation',
        workflow: wf.workflow,
        exposure_logging: result.exposure_logging,
        phases: {},
        n: wf.latency.count,
        p50: round(wf.latency.p50_ns, 1),
        p90: round(wf.latency.p90_ns, 1),
        p99: round(wf.latency.p99_ns, 1),
        unit: 'ns',
        started_at: env.started_at,
        load_avg_before: load1m(env.uptime_before),
        load_avg_after: load1m(env.uptime_after),
      })
    }
  }
  write(path.join(outDir, 'summary.json'), summary)
}
