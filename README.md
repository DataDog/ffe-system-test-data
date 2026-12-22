# ffe-system-test-data

The canonical behavioral contract for Datadog's Feature Flags & Experimentation
(FFE) implementations, expressed as shared test inputs and expected results.

## Overview

A fixture describes what an implementation must do with a particular
configuration, evaluation context, and set of options. The expected result can
include a value, reason, error code, selected allocation metadata, or emitted
events. The fixtures and their documented rules define the shared behavior
covered here; downstream projects implement that behavior in their own language.

## Contract ownership

**Downstream implementations must conform to this contract.** A language's
standard library, an existing SDK behavior, or the current backend deployment
does not redefine an expected result. For example, if a timestamp boundary test
distinguishes microseconds, the consumer must preserve that precision even when
its usual date type only stores milliseconds.

```mermaid
flowchart TD
    C["Canonical contract<br/>Fixtures, schemas, documented rules"]
    P["Configuration producers"]
    E["SDK and backend evaluators"]
    T["Downstream conformance tests"]
    C -->|implement required configuration semantics| P
    C -->|implement required behavior| E
    C -->|load inputs and expected results unchanged| T
    P -->|produce configuration| E
    E -->|return actual results| T
```

Configuration producers must emit the required fields with their defined
meaning. Evaluators implement parsing and evaluation. A downstream test adapter
maps the shared inputs and results to native APIs and checks the implementation
against the fixture. Rules-based tests can load `ufc-config.json` directly;
they do not need a running configuration compiler or deployed backend.

The contract can be extended or corrected through review in this repository.
An implementation mismatch is evidence to investigate, not an automatic reason
to change an expectation. See [handling a mismatch](#handling-a-mismatch).

Contract changes can land before every consumer implements them. SDK release
readiness, backend rollout order, and supported product versions belong in the
downstream projects' changes and release plans. This README describes stable
behavior and does not need an update whenever a consumer ships support.

## Start here

| What you are implementing | Contract to read | Test integration |
| --- | --- | --- |
| An SDK or backend that evaluates UFC rules | [`ufc-config.json`](ufc-config.json), [`evaluation-cases/`](evaluation-cases/), and [optional capabilities](#optional-capabilities) | Load the configuration through the real ingestion path and evaluate each case with the native evaluator. |
| An SDK that consumes precomputed assignments | [Precomputed fixture guide](precomputed-assignments/README.md) and [schema](schemas/precomputed-assignment.schema.json) | Supply the mocked response, run the ordered evaluations, and check results and emitted events. |
| An assignment signer or response verifier | [Response signing fixtures](response-signing/README.md), the [profile](response-signing/v1/PROFILE.md) and [schema](schemas/response-signing-v1.schema.json) | Check signature bases, certificate chains, acceptance results and signer output with the native implementation. |
| An SDK that decodes the rules protobuf (`ufc.pb`) with its own decoder | [UFC protobuf decoding vectors](ufc-protobuf-decoding/README.md) | Decode each input with the production decoder and check that it is accepted or rejected. |

These families have different formats and runners. Passing one does not
establish coverage of the other. When changing the contract, also read
[CONTRIBUTING.md](CONTRIBUTING.md).

## Consumers

The following repositories consume the corpus as a git submodule:

- [openfeature-js-client](https://github.com/DataDog/openfeature-js-client)
- [dd-trace-go](https://github.com/DataDog/dd-trace-go)
- [dd-trace-java](https://github.com/DataDog/dd-trace-java)
- [dd-trace-php](https://github.com/DataDog/dd-trace-php)
- [libdatadog](https://github.com/DataDog/libdatadog)

The following repositories maintain copied snapshots:

- [dd-trace-py](https://github.com/DataDog/dd-trace-py), updated by `scripts/update-ffe-fixtures.py`
- [dd-trace-dotnet](https://github.com/DataDog/dd-trace-dotnet), updated by `Build.FfeFixtures.cs`
- [system-tests](https://github.com/DataDog/system-tests), maintained as checked-in parametric fixtures

Additional consumption mechanisms:

- [dd-source](https://github.com/DataDog/dd-source) uses a pinned Bazel `http_archive`.
- Purpose-built compatibility branches for [dd-trace-js](https://github.com/DataDog/dd-trace-js) and [dd-trace-rb](https://github.com/DataDog/dd-trace-rb) use submodules to run the advisory downstream suite. The compatibility branches for Python and .NET also use submodules, independently of their default-branch copy workflows.

## Directory Structure

```
ffe-system-test-data/
├── ufc-config.json          # Shared rules-based configuration, including malformed test inputs
├── evaluation-cases/
│   └── test-*.json          # Evaluation test case files
├── evaluation-suites/       # Optional self-contained, explicitly activated suites
│   ├── dependent-flags/
│   │   ├── ufc-config.json  # UFC containing only dependent-flag fixtures
│   │   └── cases/           # Evaluation cases for this feature
│   ├── flag-selection/
│   │   ├── ufc-config.json  # Flags a server double narrows to the SDK's flag selection
│   │   ├── flag-tags.json   # Tags of those flags, which UFC does not carry
│   │   └── cases/           # One flag selection per case file
│   ├── regex/
│   │   ├── ufc-config.json  # One MATCHES or NOT_MATCHES flag for each pattern
│   │   └── cases/           # Literal, dialect, backtracking, and unsupported-syntax cases
│   ├── scale/
│   │   ├── AGENTS.md        # How to generate the scale suites and add a dimension
│   │   ├── ufc-config.json  # Targeting structure at large N and N × M (generated)
│   │   └── cases/           # One case file for each dimension (generated)
│   └── scale-json/
│       ├── AGENTS.md        # Points to scale/AGENTS.md
│       ├── ufc-config.json  # JSON variant values up to 4 MB (generated)
│       └── cases/           # One case file for each dimension (generated)
├── precomputed-assignments/
│   ├── README.md            # Precomputed assignment fixture format
│   └── cases/               # Precomputed assignment fixtures, discovered recursively
├── flag-selection/
│   ├── README.md            # Flag selection semantics and vector format
│   └── selection-vectors.json # Server and SDK flag selection test vectors
├── ufc-protobuf-decoding/
│   ├── README.md            # Decoding rules of the rules protobuf and vector format
│   └── decoding-vectors.json # Bytes that a rules protobuf decoder accepts or rejects
├── schemas/                # Precomputed assignment fixture schema
└── ci/                     # Static validators and downstream comparison runner
```

## Usage

### Pin the fixture revision

Add this repository as a submodule to your project:

```bash
git submodule add https://github.com/DataDog/ffe-system-test-data path/to/ffe-data
```

Initialize and update submodules when cloning:

```bash
git clone --recurse-submodules <your-repo>
# or after cloning:
git submodule update --init --recursive
```

Commit the submodule pointer in the downstream repository so local runs and CI
use the same fixture commit. During development, a consumer can pin a fixture PR
commit; update to the merged fixture revision before landing the consumer change.
If a repository uses a generated snapshot instead, retain the source repository
and exact commit SHA and refresh it from that source. Do not hand-edit expected
results in a downstream copy.

### Implement the rules-based runner

1. Choose one canonical platform identifier from `ci/validate-fixtures.py`.
2. Select suites without loading configuration. `core` is selected by default;
   feature suites are explicitly enabled by the consuming repository.
3. Discover the selected suite's case files and parse each array. Keep case
   order within each file, including repeated evaluations. Fail if a selected
   fixture directory is missing or empty.
4. Apply `_skip`/`_include` to each case for the runner's canonical platform
   before test parametrization, setup, evaluation, telemetry expectations,
   counts, or any other side effect. An excluded case must not execute and must
   not influence drain markers or expected event counts.
5. If no applicable cases remain in a suite, report it as fully excluded and do
   not parse, send, or install that suite's UFC configuration.
6. For a suite with applicable cases, load its adjacent `ufc-config.json`
   through the consumer's real configuration parser and initialize its evaluator.
   Preserve malformed inputs used by isolation tests.
7. Run every remaining baseline case with default provider options, using
   `flag`, `variationType`, `defaultValue`, `targetingKey`, and `attributes` as
   supplied. Assert the expected value and reason, and any specified error code.
   Consumers exposing selected metadata must also check supplied `serialId` and
   `doLog` expectations against the actual selection.
8. For each capability the consumer implements, map its name to the native
   option and rerun every applicable case carrying that capability. Assert its
   expected result instead of the baseline result. Run capabilities separately.
9. Report the fixture SHA and executed and excluded case counts, including
   counts per supported capability. Fail if a supported capability discovers no
   applicable cases. Excluding every capability case must not look like
   successful capability support.

The legacy `core` suite uses root `ufc-config.json` and `evaluation-cases/`.
Feature suites use `evaluation-suites/<suite>/ufc-config.json` and the adjacent
`cases/` directory. Never parse the configuration of an unselected suite.
For the `flag-selection` suite, step 6 serves the UFC through a server double
instead of loading it, and step 7 starts the provider once per case file with
that file's `providerOptions` instead of default options; see
[flag selection suite](#flag-selection-suite).

For backward-compatible core-only consumers, the equivalent minimum flow is:

1. Discover every `evaluation-cases/*.json` file and parse its array. Keep case
   order within each file, including repeated evaluations. Fail if the fixture
   directory is missing or empty.
2. Apply the case filters. If none remain, report `core` as fully excluded and
   stop without loading configuration.
3. Load root `ufc-config.json`, then run the applicable cases using the remaining
   steps above.

The adapter may translate API names and native result containers. It must
preserve the meaning and precision of the inputs and expected results, including
`false`, `0`, empty values, and the distinction between absent and null fields.
For JSON values, this includes numbers: preserve each number's value; where the
platform has separate integer and floating-point types, return integers as
integers; and integers above 2^53 stay exact where the SDK's value type can hold
them.
Use SDK-local tests for behavior outside these fixtures, such as concurrency,
transport failures, and provider lifecycle.

## File Formats

### UFC Config (`ufc-config.json`)

The UFC (Universal Flag Configuration) file contains a document envelope and a
`flags` map. This is a complete minimal example of the rules-based format:

```json
{
  "createdAt": "2026-01-01T00:00:00Z",
  "format": "SERVER",
  "environment": { "name": "test" },
  "flags": {
    "flag-key": {
      "key": "flag-key",
      "enabled": true,
      "variationType": "BOOLEAN",
      "variations": { "on": { "key": "on", "value": true } },
      "allocations": [
        {
          "key": "ordinary",
          "rules": [],
          "splits": [{ "variationKey": "on", "shards": [] }],
          "doLog": false
        }
      ]
    }
  }
}
```

Valid allocations require an explicit boolean `doLog`. `false` is a valid
logging decision; omission and `null` are not valid substitutes. This input
requirement is separate from the optional `result.doLog` test expectation below.
Some fixtures deliberately contain malformed configuration to test error
handling; their presence does not make that input valid producer output.

#### Required allocation `doLog`

Every UFC allocation must include `doLog` as a JSON boolean.

| Input | Expected behavior |
| --- | --- |
| `true` | Accept the allocation with exposure logging enabled. |
| `false` | Accept the allocation with exposure logging disabled. |
| Omitted or `null` | Reject the affected flag with `ERROR` / `PARSE_ERROR`. |
| String, number, array, or object | Reject the affected flag with `ERROR` / `PARSE_ERROR`; do not coerce the value. |

Validate every allocation during configuration ingestion, even if another
allocation would match first. Return the caller default for a rejected flag.
Do not skip the invalid allocation or select a later fallback.
Valid neighboring flags must remain usable.

`test-case-dolog-required.json` covers missing and null values, strings
`"true"` and `"false"`, numbers `0` and `1`, an array, and an object.
It also checks invalid allocations before a fallback and after an unconditional
match. Positive controls reuse existing flags with explicit booleans.
These cases use the existing fixture format; no new capability is required.

The evaluation cases assert values and errors. SDK tests must also verify
that rejected flags emit no exposures and retain their normal evaluation-error
telemetry. This contract concerns JSON UFC allocation parsing. It does not
apply to precomputed assignment responses or to the protobuf and wire
artifacts under `rules-resources/`.

### Evaluation Test Cases (`evaluation-cases/test-*.json`)

Each evaluation case uses a universal schema with the following fields:

| Field | Type | Description |
|-------|------|-------------|
| `flag` | string | The flag key to evaluate |
| `variationType` | string | Expected type: `BOOLEAN`, `STRING`, `INTEGER`, `NUMERIC`, `JSON` |
| `defaultValue` | any | The default value passed to the evaluation call |
| `targetingKey` | string or null | The subject/user identifier for evaluation. Use `null` only for explicit missing-targeting-key coverage |
| `attributes` | object | Additional context attributes for targeting rules |
| `result.value` | any | The expected evaluation result value |
| `result.reason` | string | The expected OpenFeature reason: `STATIC`, `SPLIT`, `TARGETING_MATCH`, `DEFAULT`, `ERROR`, `DISABLED` |
| `result.errorCode` | string | Optional OpenFeature error code, such as `PARSE_ERROR` or `FLAG_NOT_FOUND` |
| `result.serialId` | integer or null | Optional expected selected split serial ID. `0` is valid; `null` requires no serial ID; omission leaves it unspecified |
| `result.doLog` | boolean | Optional expected selected allocation's logging decision |
| `result.features` | object | Optional exact feature maps for `HOOK`, `EXPOSURE`, and `EVALUATION`; empty maps assert no features, omission leaves routing unspecified |
| `capabilities` | object | Optional expected results when a named capability is enabled; uses the same result format |
| `providerOptions.flagSelection` | object | Only in a suite with `flag-tags.json`. Optional raw flag selection, `{"tags": [...], "keyPatterns": [...]}`, passed untouched to the SDK's flag selection provider option. See [flag selection suite](#flag-selection-suite) |
| `expectations.configurationRequest` | object | Required in a suite with `flag-tags.json`, not allowed elsewhere. The selection the SDK sends on its configuration request: canonical `selectedFlagTags` and `selectedFlagKeyPatterns` lists, or `{"flagSelection": null}` when it sends none |
| `configurationResponse.flagSelectionIgnored` | string | Only in a suite with `flag-tags.json`. Optional reason the server double gives for ignoring the valid selection it receives |
| `_skip` | array | Optional platforms that exclude this case |
| `_include` | array | Optional exclusive list of platforms that include this case |

The case's `variationType` selects the requested getter. The flag's own
`variationType` describes its configured value; numeric accessor cases can
intentionally use different types for these two fields.

Example:

```json
[
  {
    "flag": "flag-key",
    "variationType": "BOOLEAN",
    "defaultValue": false,
    "targetingKey": "user-123",
    "attributes": {},
    "result": { "value": true, "reason": "STATIC" }
  }
]
```

`_skip` and `_include` are mutually exclusive non-empty arrays of objects shaped
as `{"platform": "python", "reason": "optional explanation"}`. Each object
has exactly one required canonical `platform` and an optional non-empty
`reason`; a platform may appear only once. With neither field, the case applies
to every platform. `_skip` excludes listed platforms. `_include` includes only
listed platforms. The canonical platform list and fixture validation are in
[`ci/validate-fixtures.py`](ci/validate-fixtures.py).

The root configuration and cases form the legacy `core` suite. New feature
suites may be self-contained under `evaluation-suites/<suite>/`, with their own
`ufc-config.json` and `cases/` directory. Consumers explicitly opt into suites
and must not load the configuration for a suite they have not enabled.

### Optional capabilities

Every case still runs with default provider options and checks `result`.
For each supported entry in `capabilities`, enable that capability and repeat the
same evaluation. Check its expected result instead. Ignore unsupported entries,
not the baseline case. Capabilities run separately, not in combination.

A capability is a named optional behavior, not a release-status flag or a way
to exempt an implemented feature from conformance. A consumer that implements
the feature must wire its capability into the runner; updating the fixture pin
alone only adds baseline coverage.

`experimentationOptOutImmediate` enables immediate experimentation opt-out. The
input stays in `attributes.dd_experimentation_opt_out_at`. For example:

```json
{
  "flag": "integer-flag",
  "variationType": "INTEGER",
  "defaultValue": 0,
  "targetingKey": "5",
  "attributes": { "dd_experimentation_opt_out_at": "2026-10-19T12:00:00Z" },
  "result": { "value": 1, "reason": "SPLIT" },
  "capabilities": {
    "experimentationOptOutImmediate": { "value": 0, "reason": "DEFAULT" }
  }
}
```

The cases reuse `ufc-config.json`. Immediate mode skips allocations whose
`doLog` is true, then continues ordinary allocations. A valid
RFC3339 timestamp excludes immediately, including a future timestamp. A missing
attribute leaves evaluation unchanged. An invalid value returns the caller
default with `ERROR` / `INVALID_CONTEXT`. Default mode ignores the attribute.

Use the existing allocation `startAt`/`endAt` timestamp format and parsing
behavior. Do not introduce stricter timestamp syntax for opt-out alone.

Validation applies before allocation selection, including to ordinary flags with
`doLog=false`. Invalid input must not select an experiment or an ordinary fallback.
Do not coerce booleans, numbers, null, arrays, or objects into a timestamp or preference.
SDK diagnostics must identify the attribute and required format without echoing its value.
The caller must supply a valid timestamp to opt out, or omit the attribute to permit experimentation.

Existing readers can ignore the additional field and continue testing default
behavior. A supporting SDK adds the capability mapping to its existing reader;
updating the submodule alone does not test the enabled behavior. SDK tests retain
responsibility for telemetry, cache state, and provider lifecycle.

#### Future experiments only

`experimentationOptOutFutureExperimentsOnly` uses the same subject timestamp.
Map it to the provider's future-experiments-only mode, or
`DD_FEATURE_FLAGS_EXPERIMENTATION_OPT_OUT_MODE=future_experiments_only`.

| Allocation | With a valid subject cutoff |
| --- | --- |
| `doLog=false` | Evaluate normally. |
| `doLog=true`, activation before cutoff | Evaluate normally, including normal exposures. |
| `doLog=true`, activation at or after cutoff | Skip before targeting and sharding. Continue later allocations. |
| `doLog=true`, missing or null activation | Skip. Unknown activation does not establish an older experiment. |

The allocation field is `randomizationActivatedAt`, an optional RFC3339 timestamp.
Compare instants and preserve the fractional precision exercised by the cases;
rounding or truncating to milliseconds changes the required result. Choose a
native representation that retains the required precision. Do not use `startAt`,
`endAt`, the configuration's `createdAt`, or the SDK's clock as a substitute.
Existing schedule checks still apply to eligible allocations. No subject history
or SDK persistence is required.

The cutoff concerns allocation activation, not subject enrollment. An older
experiment can still assign a subject for the first time. Holdout allocations
use the same rule; the compiler supplies their activation metadata.

An absent subject timestamp preserves normal evaluation. Invalid subject input
returns `ERROR` / `INVALID_CONTEXT` before allocation selection, as in immediate mode.
Supply the time the subject opted out. A later cutoff keeps experiments activated
before that later time eligible, including experiments started after the subject
opted out. Targeting and schedules still apply.
Removing the attribute permits experimentation again.

The future-mode cases reuse existing flags. Added activation fields do not change
baseline or immediate results. Malformed activation parsing, configuration refresh,
exposure deduplication, and telemetry independence also need SDK-local tests.

### Selected split and allocation metadata

`test-case-serial-id-metadata.json` and `test-case-span-enrichment-inputs.json`
extract the reusable flag definitions and evaluation inputs from
[`system-tests` at `f2cbbc901577b80b8b6e7bf8757a46e0b8a10ce5`](https://github.com/DataDog/system-tests/tree/f2cbbc901577b80b8b6e7bf8757a46e0b8a10ce5/tests/parametric/test_ffe).
The nine flag definitions in `ufc-config.json` preserve the original configs'
serial IDs, targeting rules, variations, and `doLog` values.

Readers that expose selected split/allocation metadata should assert
`result.serialId` and `result.doLog` when present. Preserve the distinction
between a missing expectation, an explicit `null`, and the valid ID `0`.
The VIP and standard contexts select different allocations and serial IDs;
the repeated evaluations in the serial-ID file must run in order against the
same initialized evaluator. These expectations describe the UFC selection and
can be mapped to a native result or an SDK's evaluation-details metadata.

Existing readers can continue checking value, reason, and error code. They need
explicit metadata assertions to gain coverage for dropped zero IDs, fabricated
missing IDs, selecting the wrong split's ID, or losing the `doLog=false` decision.
The shared span-enrichment inputs provide IDs `100`, `108`, `128`, and `130` for
combined encoding and ID `200` with logging disabled. Downstream integration tests
retain trace construction, root-span propagation, subject hashing, encoding, and
capacity-limit assertions.

### Split features and destinations

`test-case-split-features.json` checks four evaluations across three flags:
scalar routing (including unknown/repeated destinations), malformed entries and
first-valid-key deduplication, and two allocations returning the same value with
different split features and `doLog` decisions.

Optional `result.features` contains exact maps for all three destinations:

```json
"features": {
  "HOOK": {"holdout.key": "holdout-q3", "shared": true},
  "EXPOSURE": {"shared": true},
  "EVALUATION": {"shared": true}
}
```

`{}` asserts no features at that destination; omitting `result.features` makes
no assertion. Compare original keys and scalar types without coercion, allowing
native integer/float representations of the same JSON number. Unexpected keys
must fail. The first valid entry for each key wins across destinations, even if
it only names unknown destinations; invalid entries do not reserve keys. Invalid
entries must not change flag selection. Destination names are case sensitive;
unknown, empty, and non-string destinations do not route values.

Downstream readers must explicitly assert these maps: updating the fixture pin
alone does not add coverage. Compare `HOOK` with callback features and the other
maps with selected event metadata or serialized event features, never with
expectations recomputed from configuration. Raw OpenFeature metadata is not a
destination-isolation boundary. These are selected metadata expectations;
`doLog=false` preserves them while suppressing exposure delivery. Downstream
integration tests own emission counts, consent, cache, and transport checks.

Count and byte limits are outside these cases: `dd-trace-go@885b16d2` caps features
at 256 entries and keys/string values at 256 UTF-8 bytes; inspection of the Java
parser at `dd-trace-java@fab3bc8b` shows no equivalent limits. Agree on that policy
before adding shared boundary expectations; Go's local limit tests remain.

### SDK-Specific Fields

The shared fixtures use universal result fields rather than SDK-specific
containers such as `variant` and `flagMetadata`. Adapters should read the native
evaluation result and map it to these fields. For additional SDK-local assertions:

- **variant**: Use the selected variation key. Equal result values do not
  necessarily identify the same variation.
- **flagMetadata**: Map the selected split's `serialId` and allocation's `doLog` to
  the SDK's metadata keys; assert the optional expected fields above directly

### Precomputed Assignment Fixtures (`precomputed-assignments/cases/*.json`)

Precomputed fixtures cover SDKs that consume Datadog's
`/precompute-assignments` API instead of evaluating UFC locally. Each case
contains the context, mocked precompute response, typed evaluations to run, and
expected exposure/flagevaluation emission counts.

| Field | Type | Description |
|-------|------|-------------|
| `name` | string | Fixture identifier (matches filename stem) |
| `description` | string | Human-readable description of what the fixture covers |
| `context` | object | Evaluation context: `targetingKey` (string or null) and `attributes` (object) |
| `response` | object | Full precomputed-assignments JSON:API envelope served by the mock CDN |
| `_skip` | array? | Skip fixture for listed platforms: `[{"platform": "web", "reason": "..."}]` |
| `_include` | array? | Run fixture only for listed platforms |
| `evaluations` | array | Ordered list of typed flag evaluations to run |
| `evaluations[].flag` | string | Flag key to evaluate |
| `evaluations[].variationType` | string | `boolean`, `string`, `integer`, `float`, or `object` |
| `evaluations[].defaultValue` | any | Default value passed to the OpenFeature client |
| `evaluations[].expectedResult` | object | Expected outcome (`value`, `reason`, `errorCode`, `variantKey`) |
| `evaluations[]._skip` | array? | Skip this evaluation for listed platforms |
| `expectations.noUnmatchedEvents` | bool? | Assert all received events are consumed by matchers |
| `expectations.exposures` | array? | Ordered, exclusive matchers for exposure events |
| `expectations.evaluationEvents` | array? | Ordered, exclusive matchers for evaluation events |

See [precomputed-assignments/README.md](precomputed-assignments/README.md) for further detail.

### Flag Selection Vectors (`flag-selection/selection-vectors.json`)

Flag selection vectors cover servers that narrow a flag configuration response
to the flags an SDK selected by tag or key pattern, through the
`selected_flag_tags` and `selected_flag_key_patterns` query parameters or the
`flag_selection` body field of `POST /precompute-assignments`. Each case gives
a selection and either the selected flag keys or the reason the selection is
ignored. Cases with an optional `sdk` field also give the canonical selection an
SDK sends, or the reason the SDK drops it. Validate them locally with
`python3 ci/validate-flag-selection.py`.

See [flag-selection/README.md](flag-selection/README.md) for the semantics and
how to run the cases against each request form. The
[flag selection suite](#flag-selection-suite) runs selections through an SDK
end to end.

### UFC Protobuf Decoding Vectors (`ufc-protobuf-decoding/decoding-vectors.json`)

Decoding vectors cover SDKs that decode the rules-based configuration protobuf
(`FlagsConfiguration` of `ufc.proto`) with their own decoder instead of a
protobuf library. Each case gives the encoded bytes and whether a decoder must
accept or reject them: unknown fields and groups, wire type and field header
rules, invalid UTF-8, truncated data and the nesting limit. The expected
outcomes are those of SwiftProtobuf 1.41.0. Validate the format locally with
`python3 ci/validate-ufc-protobuf-decoding.py`.

See [ufc-protobuf-decoding/README.md](ufc-protobuf-decoding/README.md) for the
rules and how to confirm a new case with the reference decoder.

## Automated Validation

Pull requests run a blocking static validation check over `ufc-config.json`
and every file in `evaluation-cases/`. It rejects invalid JSON, duplicate
object keys, malformed evaluation-case envelopes, mismatched flag or variation
map keys, and references to unknown flags without a `FLAG_NOT_FOUND`
expectation. Capability expectations may instead use `INVALID_CONTEXT` when
context validation precedes flag lookup. The baseline still requires `FLAG_NOT_FOUND`.
In a suite with `flag-tags.json`, it checks that the file names only the suite's
flags, that every case carries `expectations.configurationRequest`, that the flag
selection case fields have their documented shape and the same values across a
file, and that a request sends a selection only when `providerOptions.flagSelection`
is set. Other cases must not carry these fields. It does not recompute the
canonical selection or expected results.

The validator deliberately does not fully schema-check allocation internals.
Some fixtures contain malformed flag fields on purpose to verify that consumers
reject only the affected flag.

Consumers exclude malformed flags from the active evaluation map while retaining
their rejected keys for the current configuration. Evaluating a rejected key
returns the caller default with `ERROR` / `PARSE_ERROR`; a key absent from both
maps returns `ERROR` / `FLAG_NOT_FOUND`. Each configuration refresh replaces both
maps atomically so fixed or deleted flags do not leave stale rejection entries.

```bash
python3 ci/validate-fixtures.py
python3 -m unittest discover -s ci -p 'test_*.py'
```

For precomputed fixtures, install `jsonschema` and run
`python3 ci/validate-precomputed-fixtures.py`. See the
[precomputed fixture guide](precomputed-assignments/README.md#schema-and-validation).
Static validation checks fixture structure; it does not execute an SDK or prove
the expected behavior is correct.

The [downstream compatibility workflow](.github/workflows/downstream-compatibility.yml)
runs native consumer tests against the base and proposed fixture revisions.
Its results are advisory evidence for review, even when a new mismatch makes
the comparison job fail. Inspect the tested consumer revision, runner, and
capability coverage; a passing baseline run does not prove a new capability was
executed. Local or CI conformance also does not prove deployment readiness.

## Handling a mismatch

1. Record the fixture commit, consumer commit, case file and index, enabled
   capability, expected result, and actual result. Run through the real parser
   and evaluator to distinguish an adapter bug from an implementation bug.
2. Check the documented rule and reproduce the relevant boundary. Once the
   expectation is confirmed, fix the downstream implementation to meet it.
   Keep any temporary downstream exclusion explicit and tracked; it does not
   change the shared expectation or establish conformance.
3. If the fixture is wrong or the intended behavior needs to change, propose
   that correction here with a concrete example, rationale, and consumer impact.
   Obtain contract review before propagating changed expectations downstream.

For example, a consumer treating `.123001` seconds as equal to `.123` has lost
precision required by the opt-out boundary cases. Fix its timestamp handling;
do not round the fixture to make that implementation pass. Likewise, backend
support that has not shipped yet is a rollout dependency, not a defect in a
fixture defining the intended behavior.

## Evaluation Cases

### Identity, numeric and shard boundaries

The following core cases cover rules evaluation and typed value reads:

- A rule on `targetingKey` sees the context's targeting key. An absent `id`
  attribute falls back to that key; an explicit non-null `id`, including an
  empty string, takes precedence. These cases leave explicit `id: null`
  behavior unresolved. A missing key does not itself produce an error in an
  ordinary attribute condition. An empty string is a present key, including
  for a bounded shard; its hash may select the normal default. The fixtures
  do not supply a separate, conflicting `attributes.targetingKey`, which a
  single OpenFeature context cannot represent.
- Literal numeric attribute strings such as `inf`, `Infinity` and `NaN`,
  including the tested sign and case variants, do not satisfy `GT` or `LT`.
  The flag remains valid and evaluation returns the normal default. These
  cases do not define decimal-overflow string coercion or typed nonfinite
  numeric values.
- Shard counts and coordinates use the unsigned 32-bit domain. Out-of-domain
  fields reject the affected flag with `ERROR` / `PARSE_ERROR`; healthy flags
  remain usable. This domain does not constrain timestamp ranges.
- Version core components accept decimal values through `18446744073709551615`
  and reject larger components. Numeric prerelease identifiers have no such
  bound. An invalid subject version does not match; an invalid configured
  comparand rejects its flag with `PARSE_ERROR`.
- An unsharded selected split does not require a targeting key, even if a later
  split declares a shard dimension. A reached bounded shard still requires one.
  This does not define key requirements for a bounded full-range shard.
- Numeric getter cases exercise the existing lossless
  [numeric conversion policy](precomputed-assignments/README.md#mobile-conformance-and-numeric-types)
  for rules results. Integer reads accept whole values within the accessor
  range and reject fractions and out-of-range values with `TYPE_MISMATCH`.
  Double/Number reads preserve finite `NUMERIC` values, including `1e300` and
  `-1e300`, and accept exactly representable `INTEGER` values, including
  `9007199254740992`. An inexact integer conversion returns `TYPE_MISMATCH`
  without rounding the stored integer. Retain exact integer values through
  configuration ingestion and portable serialization. These cases do not ask
  an already-decoded protobuf `NUMERIC` double to recover its original JSON
  token, and do not transfer raw-token fractional rounding or decimal
  underflow/overflow expectations into that field. There is no global
  safe-integer limit for native Integer getters. Only the separate
  Integer-getter cases exclude consumers that expose one Number getter.

### Time-bounded holdout evaluation

`test-case-time-bounded-holdout-flag.json` exercises both groups of an active
holdout-shaped allocation. Membership and group shards must both match, and the
selected group reports `SPLIT` even when the allocation has start and end dates.
A matching targeting override takes precedence and reports `TARGETING_MATCH`;
subjects outside the holdout fall through to an unbounded rollout with `STATIC`.
Every case also asserts the selected serial ID and `doLog` decision. The existing
`test-case-start-and-end-date-flag.json` separately covers bounded, single-unsharded
allocations returning `DEFAULT`. These are evaluator expectations, not proof of
exposure delivery.

The holdout admits half of 5,120,000 membership buckets and divides members equally
across 10,000 group buckets. For its configured salts, the subject buckets are:

| Subject | Membership bucket | Group bucket | Selection without targeting override |
| --- | ---: | ---: | --- |
| `frank` | 536823 | 3789 | `status-quo` |
| `rupert` | 1703105 | 3308 | `status-quo` |
| `dave` | 2022416 | 8425 | `shipped` holdout group |
| `erin` | 649306 | 7166 | `shipped` holdout group |
| `alice` | 2852227 | 2390 | `shipped` rollout |
| `bob` | 3363725 | 738 | `shipped` rollout |

The active window runs from October 31, 2022 through October 31, 2050 and retains
`randomizationActivatedAt` on the holdout. The cases do not test exact clock
boundaries. Adding `tier: internal` overrides either holdout group; the two
targeting cases use `frank` and `dave`.

| File | Description |
|------|-------------|
| `test-case-boolean-false-assignment.json` | Boolean flag with false assignment via targeting |
| `test-case-boolean-one-of-matches.json` | Boolean flag with ONE_OF operator matching |
| `test-case-comparator-operator-flag.json` | Flag using comparator operators (GT, LT, etc.) |
| `test-case-disabled-flag.json` | Disabled flag returning DISABLED reason |
| `test-case-dolog-required.json` | Required boolean `doLog`, malformed flag isolation, and validation before allocation selection |
| `test-case-empty-flag.json` | Flag with empty configuration |
| `test-case-empty-string-variation.json` | Flag returning empty string as value |
| `test-case-experimentation-opt-out.json` | Baseline, immediate, and future opt-out behavior, including invalid subject input and ordinary fallbacks |
| `test-case-experimentation-opt-out-future.json` | Activation cutoffs, fractional precision, timezone offsets, and unknown activation |
| `test-case-experimentation-opt-out-do-log.json` | Ordinary allocations remain eligible when activation equals or follows the cutoff |
| `test-case-falsy-value-assignments.json` | Flags returning falsy values (0, false, empty) |
| `test-case-flag-with-empty-string.json` | Flag with empty string in configuration |
| `test-case-integer-flag.json` | Integer-typed flag evaluation |
| `test-case-kill-switch-flag.json` | Kill switch (emergency off) flag |
| `test-case-invalid-condition-operands.json` | Flags with invalid configured operands for GT, ONE_OF, and IS_NULL are removed without poisoning valid flags |
| `test-case-invalid-shard-bounds-isolation.json` | Flags with shard bounds outside Rust/schema integer ranges are removed without poisoning valid flags |
| `test-case-invalid-regex-isolation.json` | A flag with an invalid regular expression is removed without poisoning the configuration |
| `test-case-malformed-flag-isolation.json` | A structurally malformed flag is removed without poisoning valid flags |
| `test-case-variant-type-mismatch.json` | A flag whose variant violates its declared type is removed without poisoning valid neighboring flags |
| `test-case-microsecond-date-flag.json` | Flag with microsecond-precision date targeting |
| `test-case-missing-split-shards-isolation.json` | A flag with a split missing required `shards` is removed without poisoning valid flags |
| `test-case-mutually-exclusive-layer-allocations.json` | Shared layer sharding selects at most one experiment allocation across multiple flags, with an unallocated subject falling back in every flag |
| `test-case-new-user-onboarding-flag.json` | Multi-allocation onboarding flag with sharding |
| `test-case-non-finite-numeric-strings.json` | Literal infinity/NaN strings do not satisfy numeric comparisons; finite strings remain coercible |
| `test-case-no-allocations-flag.json` | Flag with no allocations (returns default) |
| `test-case-null-operator-flag.json` | Flag using IS_NULL operator |
| `test-case-null-shard-range-isolation.json` | A flag with a null shard range is removed without poisoning valid flags |
| `test-case-null-targeting-key.json` | Evaluations with an explicit null targeting key |
| `test-case-numeric-flag.json` | Numeric flag evaluation |
| `test-case-numeric-one-of.json` | Numeric ONE_OF operator matching |
| `test-case-of-7-empty-targeting-key.json` | Evaluation with empty targeting key |
| `test-case-numeric-one-of-default.json` | Numeric ONE_OF flag returning the default value when no rule matches |
| `test-case-reason-shard-shape.json` | Reasons follow the selected split, not how its shards are written: a full-range shard and adjacent covering ranges both give `SPLIT` in a date window; a 0% split beside an unsharded split leaves `STATIC`, or `DEFAULT` in a date window |
| `test-case-regex-flag.json` | Flag using regex matching operator |
| `test-case-rules-numeric-accessors.json` | Whole/fractional numeric cross-getter reads, large finite Numeric values, out-of-range Integer reads and exact/inexact Integer-to-Double conversion |
| `test-case-semver-comparison-flag.json` | Flag using semver comparison operators (SEMVER_EQ, SEMVER_NEQ, SEMVER_LT, SEMVER_LTE, SEMVER_GT, SEMVER_GTE), including prerelease ordering and invalid/missing attribute handling |
| `test-case-semver-precedence-flag.json` | SemVer precedence edge cases that are easy to get wrong: multi-digit numeric prerelease ordering (beta.2 < beta.11), build-metadata-ignored across every operator (EQ/NEQ/LT/LTE/GT/GTE), and alphanumeric prerelease ordering (alpha < alpha.1 < alpha.beta < beta < release) |
| `test-case-semver-version-parts.json` | Extended version-part support: one- and two-part versions normalize to three parts, and four- and five-part versions are accepted, covering both attributes and configured comparands |
| `test-case-semver-uint64-boundaries.json` | UInt64 core component boundaries, precision above 2^53, unrestricted numeric prerelease identifiers, and invalid configured comparand isolation |
| `test-case-semver-validation-flag.json` | SemVer 2 syntax boundaries retained by the extended parser, invalid syntax, non-string attributes, and invalid configured comparands |
| `test-case-semver-invalid-comparand-waterfall.json` | An invalid configured SemVer comparand in a non-last allocation of a waterfall must reject the whole flag at parse time rather than skipping it and falling through to a later valid default |
| `test-case-semver-invalid-comparand-categories.json` | Configured SemVer comparand boundaries: a valid hyphen-heavy prerelease matches, while invalid syntax (including consecutive dots and a Ruby-style `.DEV` suffix), v-prefixed, leading-zero, and non-string comparands reject their flag at parse time with PARSE_ERROR without poisoning the rest of the configuration |
| `test-case-serial-id-metadata.json` | Selected split IDs, including zero, absence, targeting, and repeated evaluations |
| `test-case-span-enrichment-inputs.json` | Selected IDs and logging decisions used by downstream span-enrichment tests |
| `test-case-start-and-end-date-flag.json` | Flag with start/end date time bounds |
| `test-case-split-features.json` | Selected-split feature routing, scalar/malformed inputs, first-valid-key handling, and logging decisions |
| `test-case-time-bounded-holdout-flag.json` | Both time-bounded holdout groups, unbounded rollout fallback, and targeting precedence with reason, serial ID, and logging assertions |
| `test-case-targeting-key-rule-attributes.json` | Context targetingKey in targeting operators, missing/empty keys, and id fallback with explicit non-null attribute precedence |
| `test-case-unconstrained-shard-targeting-key.json` | An unsharded first split needs no key even when a later split declares a shard dimension; a reached bounded shard still requires a key |
| `test-case-unknown-fields-tolerance.json` | Unknown UFC object fields are ignored |
| `test-case-unknown-operator-isolation.json` | A flag with an unknown operator is removed without poisoning valid flags |
| `test-flag-that-does-not-exist.json` | Non-existent flag returning the default value with `FLAG_NOT_FOUND` |
| `test-json-config-flag.json` | JSON-typed flag returning object value |
| `test-json-number-precision.json` | JSON values keep each number's value, including integers above 2^53 where the SDK's value type can hold them |
| `test-no-allocations-flag.json` | Another no-allocations variant |
| `test-special-characters.json` | Flag keys/values with special characters |
| `test-string-with-special-characters.json` | String values with special characters |

## Feature Evaluation Suites

Feature-specific UFC syntax, and fixtures that are too large or slow for every
core run, are isolated from the shared root configuration in
self-contained `evaluation-suites/<suite>/` directories. Consumers explicitly
activate the suites they support and use each suite's adjacent `ufc-config.json`
and `cases/` directory.

| Suite | Description |
|-------|-------------|
| `dependent-flags` | Direct and transitive dependencies, short-circuiting, repeated prerequisites, failure propagation, depth limiting, cycles, and unknown-field tolerance |
| `flag-selection` | SDK flag selection end to end: tags, key patterns, both, canonical form, a tag with interior whitespace, an empty selection, a selection that matches no flag, a selection at the tag-count and value-size limits with a long URL below the URL limit, which the SDK still sends, selections the SDK drops, and a selection the server ignores. Needs a server double; see below |
| `regex` | MATCHES and NOT_MATCHES in the dialect of the Rust `regex` crate: literal patterns, dialect differences, inputs that make a backtracking engine slow, and syntax that the dialect rejects. See below |
| `scale` | Standard UFC syntax at large N and N × M: lists of 10,000 entries and 500 × 100, small-integer lists, regex on 2 KB inputs and 1,000 distinct patterns, allocations × rules × conditions sweeps, SemVer and numeric ladders, time windows, rollouts and splits with shards, 1,000 variations, and 10,000 flags. See below |
| `scale-json` | JSON variant values from 719 nodes to 4 MB, and shapes that stress JSON parsing: 100,000-number arrays, a 1 MB string, and escapes. See below |

### Regex suite

`evaluation-suites/regex/` checks MATCHES and NOT_MATCHES in the dialect of
the Rust `regex` crate, which the libdatadog evaluator uses. Each flag has one
condition on the `value` attribute. A case returns `match` when the condition
holds, and the caller default `no-match` when it does not. Each pattern has its
own flag, so cases cannot overlap under first-match semantics.

| Case file | What it checks |
|-----------|----------------|
| `literals.json` | Patterns that are only text: anchors, escapes, a leading or trailing `.*`, and groups of literal alternatives |
| `semantics.json` | Places where regex dialects differ: `$` before a final line feed, `.` and line feeds, the `m`, `s`, `i`, and `u` flags, POSIX classes, counted repetition, Unicode word boundaries, Unicode `\d` and `\s`, and NOT_MATCHES with a missing attribute |
| `backtracking.json` | Nested quantifiers, overlapping alternatives, a leading `.*` on a 20,000-character input, and chains of `.*` |
| `unsupported-syntax.json` | Lookahead, lookbehind, backreferences, and atomic groups. The Rust `regex` crate rejects them, so the flag has a parse error |

CI evaluates every case with `ci/regex-conformance`, a small evaluator built on
the Rust `regex` crate at 1.13.1, pinned by its `Cargo.lock`. It fails on a
different value, reason, or error code, or on a different number of cases; add
a case and update the count in `.github/workflows/validate-fixtures.yml`. The
libdatadog rules-based evaluator also agreed with the 63 cases that predate the
Unicode `\d` and `\s` cases. The six Unicode cases were checked only against the
Rust `regex` crate. The
backtracking results are the same in every regex engine, but the inputs are
large enough that a backtracking engine can take seconds or more for one
evaluation. The JDK `java.util.regex` engine, for example, does not finish the
`.*` chain case. A linear-time engine finishes each case in microseconds.

Enable this suite only for an evaluator that uses the Rust dialect and a
linear-time engine. Other dialects differ on purpose in `semantics.json` and
`unsupported-syntax.json`: for example, `java.util.regex`, JavaScript `RegExp`,
and .NET `Regex` accept lookaround, and `java.util.regex` and .NET match `$`
before a final line feed.

### Scale suites

The `scale` and `scale-json` suites use only syntax from the root
configuration. They are separate suites because of their size (about 8 MB and
16 MB), and because some regex cases are slow for backtracking regex engines. A
consumer that does not enable them does not parse them. `scale` holds targeting
structure with small values. `scale-json` holds large JSON values, so a
benchmark of targeting does not parse them.

The expected results are behavior only. The suites do not define time or memory
limits, because those depend on the machine. A benchmark can load the same
configuration and cases as its input. Sharded flags have results that the
generator derives with the UFC hash. All values are synthetic.

Compare JSON values by value, as the core cases do: a JSON integer may come back
as an integer or as a float of equal value, and a float written as `5.0` may come
back as either.

Do not edit the suite files by hand. Change `ci/generate-scale-suite.py`, then
regenerate the files with `python3 ci/generate-scale-suite.py --write`. CI runs
`python3 ci/generate-scale-suite.py --check` and fails when the files differ, or
when the generator's reference evaluator disagrees with an expected result.
[`evaluation-suites/scale/AGENTS.md`](evaluation-suites/scale/AGENTS.md) lists
every dimension and the rules for adding one.

### Flag selection suite

`evaluation-suites/flag-selection/` checks that an SDK sends its flag selection
on the agentless configuration request and serves only the flags the server
returns. Each case file is one provider start, so every case in a file carries
the same `providerOptions`, `expectations.configurationRequest`, and
`configurationResponse`; the validator enforces this.

`flag-tags.json` holds the tags of the suite's flags as
`{"flags": [{"key": "<flag key>", "tags": ["<tag>", ...]}]}`, the shape of
`flags` in [`selection-vectors.json`](flag-selection/README.md#format). `flags`
is non-empty, each key names a flag in the suite's `ufc-config.json` at most
once, and each tag is a non-empty string.

The runner cannot load the suite's `ufc-config.json` directly. It serves it
through a server double that applies the selection in the request with the
[flag selection semantics](flag-selection/README.md) and the tags in
`flag-tags.json` (a flag that is not listed has no tags), and returns only the
selected flags. For each case file:

1. Configure the server double. When `configurationResponse.flagSelectionIgnored`
   is set, it answers a valid selection with every flag and that reason in the
   `DD-Flag-Selection-Ignored` header.
2. Start the provider in agentless mode against the server double, passing
   `providerOptions.flagSelection` untouched to the SDK's flag selection option.
   Omit the option when the field is absent.
3. Check the first configuration request: it carries each
   `expectations.configurationRequest` value as a repeated `selected_flag_tags`
   or `selected_flag_key_patterns` parameter, in order, with no parameter for an
   empty list, or no selection parameter for `{"flagSelection": null}`.
4. Evaluate the applicable cases as usual. A flag the server omitted evaluates
   to the caller default with `ERROR` / `FLAG_NOT_FOUND`.

An SDK sends no selection when the selection is empty after canonicalization,
breaks a limit in [flag-selection/README.md](flag-selection/README.md#semantics),
or would make the configuration request URL longer than 8192 bytes
([Fastly's URL limit](https://docs.fastly.com/products/network-services-resource-limits)).
The limit applies to the full URL, with scheme, host, path, and query, measured
in UTF-8 bytes after percent-encoding.
The long-URL case uses non-ASCII tags, so the URL is over that limit only once
percent-encoded.
The at-the-limits case has a percent-encoded URL of about 6.8 KB, which the SDK
must still send. Its `&`, `+`, `#`, and `%` characters reach the server intact
only when the SDK percent-encodes each value.

In `dependent-flags`, when dependency evaluation fails (a reached prerequisite is
missing or has no assignment, the depth limit is exceeded, or a cycle is found),
the requested root returns the caller default with reason `ERROR` and error code
`GENERAL`. A specific error code applies only to the flag where the failure
originates: a missing prerequisite reports `FLAG_NOT_FOUND` in its evaluation
event. The other failures have no more specific code and report `GENERAL`. Every
configured flag that fails because of a failed prerequisite, including
intermediate prerequisites and the requested root, reports `GENERAL`.

## Origin

These fixtures originated in the Go SDK (`dd-trace-go`). This repository now
owns the shared contract; Go and every other downstream implementation consume
it and are subject to the same conformance requirements.

## Downstream Updates

Add shared evaluator behaviour here, then update each consumer's
[pinned fixture revision](#pin-the-fixture-revision) and native test runner.
See [Updating Downstream Repositories](CONTRIBUTING.md#updating-downstream-repositories)
for the integration checklist. For the response signing chain corpus and its
libdd-rc pin, follow the [chain conformance runbook](ci/conformance/README.md#runbook).

### Informational Compatibility Preview

Fixture pull requests also run the canonical evaluation suite from Go, Java,
JavaScript, Python, Ruby, .NET, PHP, and `libdatadog` against both the
pull-request merge base and proposed head. Each job classifies the result as
compatible, a new regression, an improvement, or inconclusive and uploads the
two logs. A result is inconclusive when both revisions fail: whole-suite exit
codes alone cannot prove that every failure in the proposed fixture set already
existed at the merge base.

These compatibility jobs are intentionally advisory and are allowed to fail.
They must not be configured as required merge checks. Their purpose is to show
contributors where to start investigating; a mismatch can indicate either a
downstream implementation gap or an incorrect expectation in this repository.
The preview does not automatically update submodule pins, open issues, or
decide which side is wrong.

The executable entrypoints currently live on purpose-built consumer branches
based on each repository's default branch. This repository only orchestrates
those consumer-owned tests.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines on adding or modifying test cases.

## License

Unless explicitly stated otherwise, all files in this repository are licensed under the Apache 2.0 License.

This product includes software developed at Datadog (https://www.datadoghq.com/). Copyright 2026 Datadog, Inc.

See [LICENSE](LICENSE) for the full license text.
