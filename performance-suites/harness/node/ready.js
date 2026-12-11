'use strict'

// Time to ready: one process, one measurement. Prints one JSON line on stdout.
//
// The timer starts just before the provider is created (`tracer.openfeature` creates it and starts the CDN poll)
// and `OpenFeature.setProviderAndWait` is called. It stops when that promise resolves (provider READY).
// The harness also marks these points of the CDN download, from Node.js diagnostics channels:
//   request_start   the HTTP request to the CDN starts
//   headers         the response headers arrive
//   download_done   the last body byte arrives (before gunzip)
//   parse_done      JSON.parse of the configuration body returns
// dd-trace has no public hooks for these points, so the harness observes them from outside the SDK.

const { performance } = require('node:perf_hooks')
const dc = require('node:diagnostics_channel')

const processStartMs = performance.now() // ms since process time origin

const tracer = require('dd-trace').init()
const tracerInitMs = performance.now() - processStartMs
const { OpenFeature } = require('@openfeature/server-sdk')

const marks = {}
let wireBytes = 0
let contentEncoding
let contentLength
let statusCode
let bodyChars = 0

// The CDN host name contains this text. A local dry run against a mock server sets BENCH_CDN_HOST.
const CDN_HOST = process.env.BENCH_CDN_HOST || 'ff-cdn'

function isCdn (host) {
  return typeof host === 'string' && host.includes(CDN_HOST)
}

dc.subscribe('http.client.request.start', ({ request }) => {
  if (!isCdn(request.host) || marks.request_start !== undefined) return
  marks.request_start = performance.now()
})

dc.subscribe('http.client.response.finish', ({ request, response }) => {
  if (!isCdn(request.host) || marks.headers !== undefined) return
  marks.headers = performance.now()
  statusCode = response.statusCode
  contentEncoding = response.headers['content-encoding']
  contentLength = response.headers['content-length']
  response.on('data', chunk => { wireBytes += chunk.length })
  response.once('end', () => { marks.download_done = performance.now() })
})

// Observe the configuration parse. Only the first large parse after the download counts.
const originalParse = JSON.parse
JSON.parse = function parse (text, reviver) {
  if (marks.download_done === undefined || marks.parse_done !== undefined ||
      typeof text !== 'string' || text.length < 256) {
    return originalParse.call(this, text, reviver)
  }
  marks.parse_start = performance.now()
  const result = originalParse.call(this, text, reviver)
  marks.parse_done = performance.now()
  bodyChars = text.length
  return result
}

async function main () {
  const t0 = performance.now()
  const provider = tracer.openfeature
  await OpenFeature.setProviderAndWait(provider)
  const t1 = performance.now()
  JSON.parse = originalParse

  const configuration = provider.getConfiguration()
  const flagCount = configuration ? Object.keys(configuration.flags).length : 0
  const rssAfterLoad = process.memoryUsage().rss
  let rssAfterGc
  if (global.gc) {
    global.gc()
    rssAfterGc = process.memoryUsage().rss
  }

  const rel = name => marks[name] === undefined ? null : marks[name] - t0
  const out = {
    ok: flagCount > 0,
    provider_status: OpenFeature.getClient().providerStatus,
    flag_count: flagCount,
    time_to_ready_ms: t1 - t0,
    marks_ms: {
      request_start: rel('request_start'),
      headers: rel('headers'),
      download_done: rel('download_done'),
      parse_start: rel('parse_start'),
      parse_done: rel('parse_done'),
      ready: t1 - t0,
    },
    // performance.now() counts from the process time origin.
    process_start_to_ready_ms: t1,
    script_start_ms: processStartMs,
    tracer_init_ms: tracerInitMs,
    status_code: statusCode ?? null,
    content_encoding: contentEncoding ?? null,
    content_length: contentLength === undefined ? null : Number(contentLength),
    wire_body_bytes: wireBytes,
    decoded_body_chars: bodyChars,
    rss_after_load_bytes: rssAfterLoad,
    rss_after_gc_bytes: rssAfterGc ?? null,
    heap_used_bytes: process.memoryUsage().heapUsed,
    node_version: process.version,
    dd_trace_version: require('dd-trace/package.json').version,
  }
  process.stdout.write(JSON.stringify(out) + '\n')
  await OpenFeature.close()
  process.exit(0)
}

main().catch(error => {
  process.stdout.write(JSON.stringify({ ok: false, error: String(error?.message ?? error) }) + '\n')
  process.exit(1)
})
