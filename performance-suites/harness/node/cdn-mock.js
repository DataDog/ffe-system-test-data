'use strict'

// Local stand-in for the agentless CDN, for offline runs. It serves the flags of one or more local UFC files as one
// configuration, in the CDN's JSON:API envelope, gzip-encoded, with an ETag (HTTP 304 when it matches).
// The SDK reads it through its normal agentless source: set DD_FEATURE_FLAGS_CONFIGURATION_SOURCE_AGENTLESS_BASE_URL.
//   node cdn-mock.js <port> <ufc.json> [<ufc.json> ...]

const fs = require('node:fs')
const http = require('node:http')
const zlib = require('node:zlib')
const crypto = require('node:crypto')

const [port, ...files] = process.argv.slice(2)
const configurations = files.map(file => JSON.parse(fs.readFileSync(file, 'utf8')))
const merged = { ...configurations[0], flags: {} }
for (const configuration of configurations) Object.assign(merged.flags, configuration.flags)

const json = JSON.stringify({ data: { type: 'universal-flag-configuration', id: '1', attributes: merged } })
const body = zlib.gzipSync(json)
const etag = `"${crypto.createHash('sha256').update(json).digest('hex').slice(0, 16)}"`

http.createServer((request, response) => {
  if (request.headers['if-none-match'] === etag) {
    response.writeHead(304, { etag })
    response.end()
    return
  }
  response.writeHead(200, {
    'content-type': 'application/vnd.api+json',
    'content-encoding': 'gzip',
    'content-length': body.length,
    etag,
  })
  response.end(body)
}).listen(Number(port), '0.0.0.0', () => {
  process.stdout.write(`serving ${Object.keys(merged.flags).length} flags, ${json.length} bytes ` +
    `(${body.length} gzip) on ${port}\n`)
})
