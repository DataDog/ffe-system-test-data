#!/usr/bin/env node
// Exports the exact staging rules configuration of a benchmark environment as a UFC JSON file.
//
// The script fetches the browser rules configuration (protobuf) from the client CDN with a client
// token, decodes it with @datadog/flagging-core (installed by `npm --prefix tools/ufc ci`), and writes
// UFC JSON with the staging shard salts, shard ranges, allocation keys and default allocations.
// So a context gives the same variant offline and in staging.
//
// Usage (BENCH_CLIENT_TOKEN is the client token of the environment):
//   node performance-suites/export-ufc.mjs bench-small
//   node performance-suites/export-ufc.mjs bench-large
//
// Output: build/<env>.ufc.json. The file is also copied to ufc/<env>.json when it is 512 KiB or smaller.
import { createRequire } from 'node:module';
import { promises as fs } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(path.join(ROOT, '..', 'tools', 'ufc', 'package.json'));
const { configurationFromRulesBinary } = require('@datadog/flagging-core/rules-based');

const CLIENT_URL = 'https://ufc-client.ff-cdn.datad0g.com/api/v2/feature-flagging/config/rules-based/client';
const COMMIT_LIMIT_BYTES = 512 * 1024;
const VARIATION_TYPES = { 1: 'STRING', 2: 'INTEGER', 3: 'NUMERIC', 4: 'BOOLEAN', 5: 'JSON' };
const REASONS = { 1: 'TARGETING_MATCH', 2: 'SPLIT', 3: 'STATIC', 4: 'DEFAULT' };
const NUMERIC = { 1: 'LT', 2: 'LTE', 3: 'GT', 4: 'GTE' };
const VERSION = { 1: 'SEMVER_EQ', 2: 'SEMVER_NEQ', 3: 'SEMVER_LT', 4: 'SEMVER_LTE', 5: 'SEMVER_GT', 6: 'SEMVER_GTE' };

function convert(config) {
  const s = (i) => config.strings[i];
  const attribute = (i) => {
    const kind = config.attributes[i].kind;
    if (kind.case === 'targetingKey') return 'id';
    const segments = kind.value.segments;
    if (segments.length !== 1 || segments[0].kind.case !== 'objectKeyStringIndex') {
      throw new Error(`unsupported attribute path ${i}`);
    }
    return s(segments[0].kind.value);
  };
  const version = (i) => {
    const v = config.versions[i];
    return v.components.join('.') + (v.prerelease.length ? `-${v.prerelease.join('.')}` : '');
  };
  const leaf = (index) => {
    const { case: kind, value: c } = config.conditions[index].kind;
    switch (kind) {
      case 'stringMembership':
        return { attribute: attribute(c.attributeIndex), operator: c.negate ? 'NOT_ONE_OF' : 'ONE_OF', value: c.stringIndexes.map(s) };
      case 'regex':
        return { attribute: attribute(c.attributeIndex), operator: c.negate ? 'NOT_MATCHES' : 'MATCHES', value: config.regexes[c.regexIndex] };
      case 'numeric':
        return { attribute: attribute(c.attributeIndex), operator: NUMERIC[c.comparator], value: c.comparand };
      case 'version':
        return { attribute: attribute(c.attributeIndex), operator: VERSION[c.comparator], value: version(c.versionIndex) };
      case 'attributePresence':
        return { attribute: attribute(c.attributeIndex), operator: 'IS_NULL', value: c.expectNull };
      default:
        throw new Error(`unsupported condition kind ${kind}`);
    }
  };
  // A targeting condition is any(all(leaf...)...), all(leaf...) or one leaf. UFC rules are OR of AND.
  const rule = (index) => {
    const { case: kind, value } = config.conditions[index].kind;
    if (kind === 'all') return { conditions: value.conditionIndexes.map(leaf) };
    if (kind === 'any') throw new Error('nested any is not representable in UFC');
    return { conditions: [leaf(index)] };
  };
  const rules = (index) => {
    const { case: kind, value } = config.conditions[index].kind;
    return kind === 'any' ? value.conditionIndexes.map(rule) : [rule(index)];
  };
  const value = (type, v) => {
    switch (v.case) {
      case 'stringValueIndex': return s(v.value);
      case 'jsonStringIndex': return JSON.parse(config.jsonStrings[v.value]);
      case 'integerValue': return Number(v.value);
      default: return v.value;
    }
  };

  const flags = {};
  for (const key of Object.keys(config.flags).sort()) {
    const flag = config.flags[key];
    const type = VARIATION_TYPES[flag.variationType];
    const keys = flag.variations.map((v) => s(v.keyStringIndex));
    const variations = {};
    flag.variations.forEach((v, i) => { variations[keys[i]] = { key: keys[i], value: value(type, v.value) }; });
    const allocations = flag.allocations.map((alloc) => {
      const shards = alloc.partitionKey.map((pk) => {
        if (pk.kind.case !== 'shardMd5') throw new Error(`${key}: unsupported partition key ${pk.kind.case}`);
        if (config.attributes[pk.kind.value.attributeIndex].kind.case !== 'targetingKey') {
          throw new Error(`${key}: shard on an attribute other than the targeting key`);
        }
        // The protobuf salt ends with "-". UFC JSON adds "-" between salt and targeting key.
        const salt = pk.kind.value.salt;
        if (!salt.endsWith('-')) throw new Error(`${key}: unexpected salt format`);
        return { salt: salt.slice(0, -1), totalShards: Number(pk.kind.value.totalShards) };
      });
      if (shards.length > 1) throw new Error(`${key}: more than one partition key`);
      const out = { key: alloc.key };
      if (alloc.targetingConditionIndex !== undefined) out.rules = rules(alloc.targetingConditionIndex);
      out.splits = alloc.splits.map((split) => {
        const item = {
          variationKey: keys[split.variationIndex],
          shards: split.ranges.length ? [{ ...shards[0], ranges: split.ranges.map((r) => ({ start: Number(r.from ?? 0n), end: Number(r.to ?? 0n) })) }] : [],
          reason: REASONS[split.reason] ?? 'UNKNOWN',
        };
        if (split.serialId !== undefined) item.serialId = split.serialId;
        return item;
      });
      out.doLog = alloc.logExposureEvent;
      return out;
    });
    flags[key] = { key, enabled: true, variationType: type, variations, allocations };
  }
  const created = config.createdAt ? new Date(Number(config.createdAt.seconds) * 1000).toISOString() : null;
  return { createdAt: created, format: 'SERVER', environment: { name: config.environmentName }, flags };
}

function render(ufc) {
  // One flag per line, so a diff names the flags that changed.
  const lines = Object.entries(ufc.flags).map(([k, v]) => `  ${JSON.stringify(k)}:${JSON.stringify(v)}`);
  const header = `{"createdAt":${JSON.stringify(ufc.createdAt)},"format":"SERVER","environment":${JSON.stringify(ufc.environment)},"flags":{\n`;
  return `${header}${lines.join(',\n')}\n}}\n`;
}

async function main() {
  const env = process.argv[2];
  const token = process.env.BENCH_CLIENT_TOKEN;
  if (!env?.startsWith('bench-') || !token) {
    console.error('usage: BENCH_CLIENT_TOKEN=... node export-ufc.mjs bench-<profile>');
    process.exit(2);
  }
  const url = new URL(CLIENT_URL);
  url.searchParams.set('dd_env', env);
  const response = await fetch(url, { headers: { 'dd-client-token': token } });
  if (!response.ok) throw new Error(`client config ${env}: HTTP ${response.status}`);
  const binary = new Uint8Array(await response.arrayBuffer());
  const ufc = convert(configurationFromRulesBinary(binary).rules.response);
  const text = render(ufc);
  await fs.mkdir(path.join(ROOT, 'build'), { recursive: true });
  await fs.writeFile(path.join(ROOT, 'build', `${env}.ufc.json`), text);
  await fs.writeFile(path.join(ROOT, 'build', `${env}.client.pb`), binary);
  const bytes = Buffer.byteLength(text);
  if (bytes <= COMMIT_LIMIT_BYTES) await fs.writeFile(path.join(ROOT, 'ufc', `${env}.json`), text);
  console.log(JSON.stringify({ env, flags: Object.keys(ufc.flags).length, protobuf_bytes: binary.length, ufc_bytes: bytes, committed: bytes <= COMMIT_LIMIT_BYTES }));
}

main().catch((error) => { console.error(error.message); process.exit(1); });
