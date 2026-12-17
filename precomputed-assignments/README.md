# Precomputed Assignment Fixtures (`precomputed-assignments/`)

These fixtures cover the Datadog precompute assignment API consumed by mobile
and browser SDKs which do not run the evaluator locally.

## Directory structure

```
precomputed-assignments/
  cases/
    evaluator/     # Core value resolution, types, defaults, errors
    emissions/     # Exposure and evaluation event behavior
    parsing/       # Malformed data handling, isolation (future)
  README.md
```

Test runners should recursively discover `*.json` files under `cases/`.

## Fixture structure

Each fixture file is a single JSON object:

```json
{
  "name": "fixture-name",
  "description": "What this fixture tests.",
  "context": {
    "targetingKey": "user-id",
    "attributes": {}
  },
  "response": { ... },
  "evaluations": [ ... ],
  "expectations": { ... }
}
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `name` | string | yes | Fixture identifier; must match filename stem |
| `description` | string | yes | What the fixture tests |
| `context` | object | yes | `targetingKey` and `attributes` for the evaluation context |
| `response` | object | yes | Mocked precomputed-assignments response (open-ended) |
| `evaluations` | array | yes | Typed flag evaluations to run |
| `expectations` | object | yes | Event matchers (see below) |
| `_skip` | array | no | Skip entire fixture for listed platforms |
| `_include` | array | no | Run fixture only for listed platforms |

The response `data.attributes.createdAt` is a string. The browser SDK rejects a
response whose `createdAt` is missing or invalid. Mobile SDKs may ignore it.
Every fixture response should set it.

### Assignment and evaluation-error maps

`response.data.attributes.flags` contains only complete assignments that legacy
clients can evaluate. A dependent evaluation that fails is absent from `flags`
and is represented for capable clients in the optional sibling
`flagEvaluationErrors` map:

```json
{
  "flags": {
    "successful-flag": {
      "variationType": "boolean",
      "variationValue": true
    }
  },
  "flagEvaluationErrors": {
    "failed-flag": {
      "reason": "ERROR",
      "errorCode": "GENERAL"
    }
  }
}
```

A flag key must occur in at most one map. Clients that support dependent flags
resolve an error entry with the caller's default value. Legacy clients ignore
the unknown sibling map and treat the failed flag as absent. Fixtures must never
invent a variation value or other legacy assignment fields for a failed
evaluation.

`errorMessage` and `dependencyEvaluations` are optional. Producers omit an
empty dependency list. Unknown fields are ignored, but each dependency entry
must be exactly one logical shape: a successful entry has
`isPresentInAssignment` and no error fields, while a failed entry has
`reason: "ERROR"` and `errorCode` and no `isPresentInAssignment`.

When any ancestor evaluation encounters an error, the requested root and each
intermediate failed ancestor report `GENERAL`. Only the originating failed node
retains its specific error code, such as `FLAG_NOT_FOUND`.

### Obfuscated dependency references

In an obfuscated response, keys in `flags` and `flagEvaluationErrors` use the
existing `flag-key-sha256-v1` digest. Each
`dependencyEvaluations[].flagKey` instead contains the plaintext dependency
key encrypted for its plaintext root flag key. A capable SDK already has the
root key supplied to the getter: it decrypts the dependency key, applies the
normal `flag-key-sha256-v1` digest to that plaintext key, and uses the digest
to find the dependency's top-level entry. Dependency telemetry uses the
recovered plaintext key.

The response declares the dependency scheme alongside the top-level hashing
scheme:

```json
{
  "obfuscation": {
    "scheme": "flag-key-sha256-v1",
    "salt": "000102030405060708090a0b0c0d0e0f",
    "dependencyKeyEncryption": {
      "scheme": "dependency-key-hkdf-sha256-aes-256-gcm-v1"
    }
  }
}
```

The encrypted value is unpadded base64url of `nonce || ciphertext || tag`:

- Cipher: AES-256-GCM with a 12-byte nonce and 16-byte tag.
- Extract: HKDF-SHA256 with the UTF-8 root flag key as input key material and
  the response obfuscation salt as the salt.
- Encryption key: HKDF-Expand of the extracted key with
  `datadog.feature-flags.dependency-key.v1\0enc` as `info`.
- Nonce key: HKDF-Expand of the extracted key with
  `datadog.feature-flags.dependency-key.v1\0nonce` as `info`.
- Nonce: the first 12 bytes of
  `HMAC-SHA256(nonceKey, "datadog.feature-flags.dependency-key.nonce.v1\0" ||
  UTF8(dependencyKey))`.
- AAD: `datadog.feature-flags.dependency-key.v1\0`.

The response salt is freshly generated for every response, so this
deterministic nonce is scoped to one root key and response salt. Authentication
or UTF-8 decoding failure makes the root evaluation fail with `PARSE_ERROR`;
SDKs must not fall back to interpreting the value as plaintext or as a digest.
Plain responses continue to carry plaintext dependency keys.
The envelope reveals the UTF-8 byte length of the dependency key. Flag keys
are not secrets, and this format is an obfuscation mechanism rather than a
confidentiality or authorization boundary.

## Evaluations

Each evaluation calls a typed getter on the SDK and asserts the result:

```json
{
  "flag": "flag-key",
  "variationType": "boolean",
  "defaultValue": false,
  "expectedResult": {
    "value": true,
    "reason": "TARGETING_MATCH",
    "errorCode": null,
    "variantKey": "on"
  }
}
```

`defaultValue` and `expectedResult.value` must use the JSON type declared by
`variationType`: boolean, string, integer, number for `float`, or object.
`float` accepts any JSON number; `integer` accepts only integral JSON numbers
(including `1.0`). Arrays and null are not valid for either field.

A runner compares numeric values numerically, including numbers inside object
values. `-0` and `0` are equal. Do not compare `expectedResult.value` with a
comparison that separates them, such as `Object.is`, Jest `toEqual` or
`toMatchObject`, or Node `assert.deepStrictEqual`.

Evaluations may carry `_skip` or `_include` to control per-platform applicability.

An evaluation may also carry `restoredReason`. A runner that evaluates a snapshot
restored from persistent storage compares the reason of a successful result with
`restoredReason` in place of `expectedResult.reason`. If the field is absent, the
restored reason of a successful result is `CACHED`. Value, variant key and error
fields keep their `expectedResult` meaning. Error results keep reason `ERROR`.
The iOS, Android and Flutter SDKs report `CACHED`. The browser SDK keeps the
stored reason, so a web restore pass compares `expectedResult.reason` and ignores
`restoredReason`. Event expectations apply to each pass separately.
The field is not part of `expectedResult`, so a runner with no restore pass needs
no change and ignores the field.

## Expectations and event matchers

The `expectations` block uses ordered, exclusive matchers to assert on emitted
exposure and evaluation events.

```json
"expectations": {
  "noUnmatchedEvents": true,
  "orderedEvents": true,
  "exposures": [
    {"_count": 1, "flag": "my-flag"}
  ],
  "evaluationEvents": [
    {"_count": 1, "evaluation_count": 2}
  ]
}
```

### Matcher semantics

Matchers are processed **in order**. Each received event is consumed by the
first matcher whose non-`_` fields are a subset of the event. Once consumed,
the event is unavailable to later matchers.

- `_count` *(required)*: how many events this matcher should consume.
- All other non-`_` keys are match fields compared against event data.
- A match field set to `null` asserts the field is either absent or null on
  the actual event.
- A matcher with only `_count` (no match fields) matches any event.

### `noUnmatchedEvents`

When `true`, the test runner asserts that all received events (both exposures
and evaluations) are consumed by matchers. No extra events allowed. Applies to
both event types.

### `orderedEvents`

When `true`, the test runner also asserts that events are emitted in matcher
order. This is useful when dependency evaluations or exposures must precede the
root flag's event. Runners that do not support ordered assertions may ignore the
field unless the fixture includes that platform explicitly.

### Control fields

All fields prefixed with `_` are control fields, not match fields:

| Field | Description |
|-------|-------------|
| `_count` | Number of events to consume (required on matchers) |
| `_skip` | Skip this matcher/evaluation/fixture for listed platforms |
| `_include` | Apply this matcher/evaluation/fixture only for listed platforms |

Test runners in dynamic languages should filter keys starting with `_` to
separate control from match fields. Typed runners can use the known set.

## Opt-in SDK diagnostic templates

The web-only [SDK diagnostics suite](suites/sdk-diagnostics/README.md) lives in
`suites/sdk-diagnostics/cases/`. Enable it explicitly. It is outside legacy
`cases/` discovery and is not imported by `ci/sync-precomputed-fixtures.py`.
Existing cases, event keys, and default validation/discovery retain their meaning.
The suite uses an optional versioned root `scenario` and permits empty
`evaluations` through a separate schema branch. Ordinary cases still require an
evaluation unless they assert `expectedResponseError`.

`expectations.diagnostics` is an optional exhaustive list of full diagnostic
envelope templates. `orderedDiagnostics` defaults to false. These templates use
the following rules, independently of exposure/evaluation subset matchers:

- Literal strings, numbers, and booleans match exactly without type coercion.
- The exact string `$any` requires a present value that is not null, `""`, `{}`,
  or `[]`, and is finite if numeric. `false` and `0` pass. Do not use truthiness.
  It is not a substring or glob; `prefix$any` is a literal string.
- String values starting with `$` are reserved tokens. Only `$any` is defined.
  A future literal-escape mechanism may allow literal reserved strings; none is
  implemented. Templates must not contain null or non-finite numbers.
- Objects have exactly the template's keys: missing and extra keys fail. `{}`
  explicitly requires an empty object. Arrays have equal length and are compared
  positionally; the current diagnostic contract has no arrays.
- Every captured diagnostic is paired with one template occurrence and vice
  versa. Find a complete one-to-one matching when unordered; do not greedily
  consume overlapping templates. Duplicate templates require duplicate events.
  When `orderedDiagnostics` is true, compare the lists positionally.
- Comparison is structural, not byte-based: object key order and numeric
  formatting do not matter (`1` equals `1.0`, but not `true` or `"1"`).
- An omitted `diagnostics` leaves diagnostics unchecked; `diagnostics: []`
  requires no diagnostics. Neither `noUnmatchedEvents` nor `orderedEvents`
  applies to diagnostics.
- Transport is outside the fixtures. Runners extract envelopes from JSONL lines
  or a JSON batch's `diagnostics` array and validate the wire contract separately.

`ci/diagnostic_matcher.py` is the Python reference matcher. Its `$any` checks a
value's own emptiness, not the contents of a nonempty container. Wire validation
is responsible for nested field types and the diagnostic contract's timing rules.

Diagnostic scenario `wait` steps observe natural delivery as it happens, without
an SDK flush or drain hook. Runners must not force delivery by simulating page
exit or close, or by triggering fetches. `timeoutMs` must cover the SDK's normal
batching, which can take about 30 seconds per batch in the browser. Every wait
in this suite uses 45000 ms; count and `quiescenceMs` semantics are unchanged.
Every case keeps `initializationTimeoutMs` explicit; the unset-default path is
not covered.

Validate the suite explicitly:

```bash
python3 ci/validate-precomputed-fixtures.py --suite sdk-diagnostics
```

The diagnostic suite is exempt from obfuscated companions: response encoding
does not affect lifecycle diagnostics. Its separate directory keeps it outside
the obfuscation generator; do not put suite paths in the legacy exceptions map.

## `_skip` and `_include`

Platform filters are always an array of `{platform, reason?}` objects,
regardless of where they appear (case, evaluation, or matcher level).

```json
"_skip": [
  {"platform": "web", "reason": "Browser SDK aggregates differently."}
]

"_include": [
  {"platform": "web"}
]
```

- **Default** (neither present): applies to all platforms.
- `_skip`: applies to all platforms except listed.
- `_include`: applies only to listed platforms.
- **Mutually exclusive**: specifying both is invalid.
- `reason` is optional.

Valid platform identifiers: `web`, `ios`, `android`, `react-native`, `flutter`,
`maui`, `kotlin-multiplatform`, `electron`, `unity`, `roku`.

## How to implement a test runner

1. Recursively discover `*.json` files under `precomputed-assignments/cases/`.
2. For each fixture, check `_skip`/`_include` at case level. Skip if the
   current platform is excluded.
3. Initialize the SDK with `context`. Preserve every numeric literal in `response`
   exactly as written in the fixture. Feed `response` as the mocked server
   payload.
4. Walk `evaluations` in order. For each evaluation not skipped for the current
   platform, call the typed getter (e.g., `getBooleanValue`) with `flag`,
   `defaultValue`. Assert against `expectedResult`.
5. Flush the SDK.
6. Collect emitted exposure and evaluation events.
7. Walk `expectations.exposures` matchers in order. For each applicable matcher
   (not skipped for the current platform), greedily consume up to `_count`
   events whose fields are a superset of the matcher's non-`_` fields. Fail if
   fewer than `_count` matched.
8. Repeat step 7 for `expectations.evaluationEvents`.
9. If `noUnmatchedEvents` is `true`, fail if any unconsumed events remain.

## Field naming

- All schema field names use **camelCase** (`expectedResult`, `variationType`).
- Snake_case in matchers is only for wire-format fields that match emitted
  event schemas (e.g., `evaluation_count`, `serial_id`).
- Fixture filenames use **kebab-case**.

## Schema and validation

The fixture schema is defined in `schemas/precomputed-assignment.schema.json`.
Validate fixtures locally with:

```bash
python3 ci/validate-precomputed-fixtures.py
```

## Mobile conformance and numeric types

Numeric reads depend on the value, not the `integer`, `float`, or `number` label.
Integer getters accept only mathematically whole original JSON values within the
accessor range. A fractional token must return the default with `TYPE_MISMATCH`,
even if a JSON decoder would round it to an integer (for example,
`1.00000000000000001` or `4503599627370497.5`).

Double getters round fractional values to the nearest finite Double: for example,
`1.20000000000000001` resolves to `1.2`. Whole values succeed only if the Double
represents that original integer exactly. Overflow and nonzero values that
underflow to zero return the default with `TYPE_MISMATCH`. Signed zero is
numerically equivalent to zero. These rules apply before and after cache restore.

No global safe-integer limit is imposed on native Integer getters. React Native
and web expose one Number getter; native Integer cases use explicit platform
filters. Boundary fixtures cover native 32-bit and 64-bit accessors separately.

The precompute service retains `number`. No numeric capability is introduced.
See FFL-3568 and FFL-3564 for the numeric conversion decision.

Discover cases recursively. Do not maintain a filename list. Fail when the
corpus is missing or empty. Report the fixture revision, executed evaluations,
and exclusions. New JSON files require a snapshot refresh, not runner edits.
The generated `index.json` supports environments that cannot enumerate packaged
resources. It must be regenerated from the complete directory, never edited.

`expectedResponseError: "INVALID_RESPONSE"` requires rejection of the complete
response before installation. Such a case has no evaluations or emitted events;
require `noUnmatchedEvents: true` and empty event matchers. Assert rejection
explicitly; do not catch every exception as a successful expected rejection.

The obfuscation cases use `flag-key-sha256-v1`. Hash the UTF-8 domain prefix
`datadog.feature-flags.flag-key.v1\0`, the decoded 16-byte salt, and the unchanged
UTF-8 flag key. Digest vectors are fixed JSON data. Never derive an expected
digest using the SDK being tested. Lookup uses the caller's plaintext key;
emitted events retain that plaintext identity. Missing encoded lookups must not
retry plaintext lookup. Unsupported consumers must reject encoded responses.

The corpus checks duplicate evaluations after one flush. Every consumer must
aggregate them into one event with `evaluation_count: 2`. Exposure deduplication is independent.
Runners must inspect real event records, not synthesize them from expectations.
Feed `response` to the SDK with every number spelled as in the fixture file.
Parsing and re-encoding through floating-point values can change `5.0` to `5`
or `9007199254740993.5` to `9007199254740994`, hiding decoder defects.
Keep native bridge and deployed-backend proof separate from mocked conformance.

## Plain and obfuscated coverage

Every plain response fixture has a generated obfuscated companion. This checks
that encoding preserves public evaluation results and emitted events. Dedicated
malformed-encoding cases, unsupported-consumer cases, and fixed hash vectors
remain separate. They do not require plain counterparts.

Edit the plain fixture, then regenerate its companions:

```bash
python3 ci/precomputed_obfuscation.py --write
python3 ci/precomputed_obfuscation.py --check
python3 ci/validate-precomputed-fixtures.py
```

The generator discovers plain JSON files recursively. It changes response-map
keys, response-internal flag references such as `dependencyEvaluations.flagKey`,
and encoding metadata. Public lookup keys, values, results, and root event
identities stay unchanged. In obfuscated responses, dependency references are
AES-256-GCM ciphertexts derived from the plaintext root key and response salt.
Capable SDKs decrypt them for plaintext telemetry, then hash the recovered key
for top-level lookup. The generated platform
filter intersects the source filter with consumers that support obfuscation. Web
remains explicitly opt-in per source fixture until its complete corpus is enabled.
Evaluation and event filters remain unchanged.

Generated files are under `cases/obfuscation/generated/`, preserving source
categories and nested paths. Do not edit these files directly. CI compares them
with freshly generated content and rejects missing, stale, or orphaned files.
Adding a normal case needs no generator list or SDK runner change.

When encoding does not apply, add the source path and a reason to
`obfuscation-exceptions.json`. CI rejects blank reasons and stale paths. An SDK
failure is not a reason for an exception. All current plain fixtures have
companions; the exception map is empty.

The independent digest vectors remain fixed. Generator regression tests check
those known digests, including Unicode, whitespace, and embedded NUL keys.

## Snapshot maintenance

### Preview client compatibility in fixture PRs

The [mobile compatibility workflow](../.github/workflows/mobile-compatibility.yml)
runs the iOS canonical XCTest suite on an iOS Simulator and the Android canonical
JVM unit suite on Linux. Each job checks out its SDK once, records the resolved
commit, and runs that same code against the fixture merge base and proposed head.
Snapshots are imported into disposable CI checkouts; SDK repositories are not
updated or published. The SDK refs temporarily select the development branches
containing the canonical runners. After those land, change the workflow refs to
the SDKs' default branches (`develop`).

The PR's Actions summaries show both fixture revisions, the SDK commit, test
counts, and failures. Artifacts contain separate logs, JUnit XML or Xcode result
bundles, and `comparison.json`. Test mismatches are advisory. Missing tests,
snapshot failures, and build/runner failures make the preview incomplete and are
reported separately. When both revisions fail, the result is inconclusive, not
proof that the proposed fixtures introduce no additional failures.

These jobs run the checked-out SDK runners unchanged. Their coverage and numeric
parsing limitations still apply: a green run does not prove preservation of raw
numeric literals, native-device behavior, or deployed-backend compatibility.

### Refresh consumer snapshots

Consumers can copy `ci/sync-precomputed-fixtures.py` and configure the destination
in `ci/precomputed-fixtures.json`. The importer copies committed source bytes,
records the full SHA and file digests in `SOURCE.json`, generates `index.json`,
and writes byte-preserving `responses/cases/...json` payloads for native runners.
The response files preserve original numeric tokens, including overflow values.
The importer refreshes the complete snapshot
and removes deleted cases. `--check` compares the complete snapshot with its
recorded source commit. `--source` permits testing a committed local fixture
branch before publication. Tests use the checked-in snapshot without networking.

Fixture PRs can expose existing SDK defects. Record those failures rather than
changing expectations or adding local skips. Platform filters describe API
applicability, not temporary implementation failures. `unity` is the identifier
for the Unity Flags implementation. `roku` is the identifier for the Roku Flags
implementation.

`--verify` checks local file digests and the discovery index without networking.
Use it in consumer CI. `--check` also verifies upstream provenance. For Unity,
set `unityMetadata: true` to preserve existing asset GUIDs and create missing metadata.

Unsupported variation types produce `PARSE_ERROR` for that flag without preventing
evaluation of healthy sibling flags. A supported flag read with the wrong getter returns `TYPE_MISMATCH`.
Missing `extraLogging` is equivalent to an empty object.
