# SDK diagnostics suite (opt-in, web)

These twelve scenarios exercise initialization, cache use, fetch retries,
context changes, readiness budgets, and lifecycle interruption. Consumers must
explicitly enable `precomputed-assignments/suites/sdk-diagnostics/cases/`.
Recursively discover JSON files only inside that suite once enabled. Every case
uses the existing `_include: [{"platform": "web", ...}]` applicability convention.
An unsupported scenario version is an error, not permission to ignore setup.

Legacy `precomputed-assignments/cases/` discovery and the snapshot importer do not
include this directory. The suite is exempt from obfuscated companions because
response encoding does not affect lifecycle diagnostics; the obfuscation
generator's existing input directory remains unchanged. No importer opt-in or
new snapshot format is introduced here.

## Diagnostic templates

`expectations.diagnostics` contains full literal envelopes. There are no macros,
references to shared blocks, or `_count` controls. `orderedDiagnostics` is false
by default and independent of the legacy event switches.

- Literal strings, numbers, and booleans compare exactly with no type coercion.
- `$any` is an exact token, not a substring or glob. The key must be present and
  its value must not be null, `""`, `{}`, or `[]`; a number must be finite.
  `false` and `0` pass. Do not implement this with a truthiness check.
- String values starting with `$` are reserved tokens; only `$any` is defined.
  A future literal-escape mechanism can address literal reserved strings, but
  none is implemented. Templates contain no nulls or non-finite numbers.
- Objects must have exactly the template's key set. Missing and extra keys fail.
  An empty object template matches only an empty object. `$any` tests a
  container's own emptiness, not its descendants.
- Arrays compare positionally with equal length. None occur in today's wire
  contract, but the reference matcher defines their behavior.
- The list is exhaustive: each captured diagnostic must be paired with one
  template occurrence and vice versa. Unordered matching finds a complete
  one-to-one assignment, including when templates overlap. Repeated templates
  represent repeated events. With `orderedDiagnostics: true`, list order matters.
- Matching is structural, never byte-based. Serializer key order and number
  formatting do not matter; `1` and `1.0` match, whereas `1`, `true`, and `"1"`
  are distinct JSON types. Signed zero equals zero.
- Omitting `diagnostics` means unchecked; an empty list asserts none. The old
  `noUnmatchedEvents` and `orderedEvents` never apply to diagnostics.
- Transport is not part of fixtures. Extract diagnostic envelopes from JSONL
  lines or a JSON batch's `diagnostics` array. Do not mix evaluation records into
  that stream. Validate the actual wire contract separately, including numeric
  types, finite timing values, identity exclusivity, and timing relationships.

The reference implementation is `ci/diagnostic_matcher.py`:

```python
assert_diagnostics(
    captured_envelopes,
    case["expectations"]["diagnostics"],
    ordered=case["expectations"].get("orderedDiagnostics", False),
)
```

## Scenario version 1 and browser mapping

The root `context` starts as `{"targetingKey": "user-a", "attributes": {}}`.
Map it to the OpenFeature context `{targetingKey: "user-a"}` by flattening
`attributes`. Context changes use `user-b`, with no cached entry for that subject.
The root response has an empty flag map and `createdAt: "2026-01-01T00:00:00Z"`.
These cases deliberately have `evaluations: []`; no flag evaluation is needed.

| Field | Meaning and browser mapping |
|---|---|
| `version` | Must be 1. |
| `provider.applicationId` | `DatadogProvider` option `applicationId`; always `ffe-fixtures`. Do not also set `service`. |
| `provider.environment` | Provider option `env`; always `fixtures`. |
| `provider.initializationTimeoutMs` | Diagnostic-capable provider's initialization/readiness budget, in ms; required explicitly. Use 10000 except 200 for late readiness and 0 to disable. This is not a request timeout or the runner deadline. The older default-branch SDK inspected during design lacks this option; the companion runner must bind it to the captured SDK's readiness-budget API. |
| `provider.refetchAfterMs` | Provider option `refetchAfter`; 60000 for proactive cache readiness, otherwise 0 (always fetch before fallback). |
| `provider.fetch` | When present, set `flagConfigurationFetch = withRetry(withTimeout(fetch, requestTimeoutMs), retries)`. `retries` counts additional attempts; `requestTimeoutMs` applies to each attempt. Only the retry case supplies it: 500 ms, one retry. |
| `cache.state` | `absent`: available but empty IndexedDB, not missing/disabled IndexedDB. `present`: seed a readable entry for the initial context. `readError`: an available IndexedDB whose configuration read rejects. |
| `cache.response` | Optional seeded configuration response; defaults to the root response. Only valid for `present`. |
| `cache.ageMs` | Required for `present`; seed `precomputed.fetchedAt` at initialization time minus this age. Do not change response `createdAt`. Both cache cases use age 0. Only valid for `present`. |
| `requests` | Ordered attempt outcomes, consumed once across initialization, context changes, and retries. After exhaustion, return 200 with the root response. |
| `steps` | Ordered driver operations below. The first step initializes; initialize cannot recur within a case. |

**Keep the default fetch path.** With `provider.fetch` omitted, mock global
`fetch` for configuration requests and leave `flagConfigurationFetch` unset.
An opaque custom fetch changes the optional diagnostic `fetch` fields. Do not
replace the default path merely to install the mock server. In the retry case,
wrap that same abort-aware global fetch in the stated timeout/retry order.
Mock only configuration requests; route telemetry separately to the capture
intake. Omission of `provider.fetch` must not silently enable custom retries.

Seed IndexedDB through `IndexedDBFlagsCache` with a parsed configuration shaped
as `{assignmentAuthorized: false, precomputed: {response, context, fetchedAt}}`,
using the same client token and context as the provider. Await persistence before
starting initialization. Set the clock/age immediately before initialization so
the entry is fresh, and avoid introducing stale/expiry options or assignment
tokens. A fresh eligible cache entry with positive `refetchAfterMs` must produce
zero configuration requests; the runner must assert this in addition to matching
diagnostics. Cache state is isolated for every case; setup emits no diagnostics.

Request outcomes:

- `response`: status defaults to 200; response defaults to the root response.
  `delayHeadersMs` delays resolution with response headers, and `delayBodyMs`
  delays completion of the body read after headers. Both default to zero. Return
  an HTTP response for error statuses; do not turn an HTTP 500 into a network
  rejection. Delays and body reads must honor abort.
- `networkError`: reject the configuration fetch as a browser network failure
  (`TypeError`), without response headers or body.
- `hang`: never deliver headers; reject when the supplied abort signal aborts.
  This is essential for the first attempt of the timeout/retry case.

Steps:

| Step | Driver behavior |
|---|---|
| `initialize` with optional `await` | Start the provider with the root context. `await` defaults to true and waits for initialization settlement, ready or failed. With false, return once the first configuration attempt has started (or initialization has settled without fetching), leaving its promise pending. This request-start barrier makes pending close/page-exit cases deterministic. |
| `setContext` with `context` | Flatten the fixture context and call the browser's OpenFeature context-update API; wait for that update to settle. Keep the same provider lifecycle. |
| `closeProvider` | Invoke/await provider shutdown (`onClose`, or the equivalent OpenFeature close operation). |
| `pageExit` | Make document visibility hidden and dispatch `visibilitychange`, using the SDK's transport flush-on-exit path. Do not substitute `beforeunload`. Keep the test page alive to collect delivery and then close. |
| `wait` with `diagnostics`, `quiescenceMs`, `timeoutMs` | Observe a cumulative diagnostic count of at least N and/or an unchanged capture stream for the stated quiet interval. Both conditions must hold when both are present. The quiet interval starts only after the count threshold is met and resets on every new diagnostic. `timeoutMs` is a mandatory hard deadline; failure to satisfy the barrier fails the test. |

Wait steps observe natural delivery as it happens, without an SDK flush or drain
hook. Runners must not force delivery by simulating page exit or close, or by
triggering configuration fetches. `timeoutMs` must cover the SDK's normal
batching, which can take about 30 seconds per batch in the browser. Every wait
in this suite uses 45000 ms. Count all diagnostics from initialization onward,
including unexpected ones; never reset the stream between steps. Counts are
barriers, not the final assertion: always perform exhaustive matching afterward.
The final 100 ms quiescence window follows the expected count; it is not an
arbitrary sleep used to trigger provider behavior. Virtual clock advancement may
drive scheduled delays/budgets, but must preserve the
barrier semantics and allow asynchronous IndexedDB work to settle.

Every case keeps `initializationTimeoutMs` explicit; the unset-default path is
not covered.

Expected provider initialization/context failures do not stop the scenario before
its diagnostics can be checked. Record those rejections and verify the expected
failed diagnostic sequence; do not swallow unrelated runner or setup exceptions.
Keep capture active through cleanup and natural delivery to detect shutdown
duplicates, and restore global fetch, visibility, timers, and isolated IndexedDB
afterward.

## Cases and captured expectations

| Case | Expected sequence |
|---|---|
| `initialization-ready-fetch` | One fetched ready report; the successful init load is folded into it. |
| `initialization-ready-cache-proactive` | One cache-ready report, only the provider-ready milestone, no request. |
| `initialization-cached-fallback` | HTTP load failure, then cache fallback initialization. |
| `initialization-failed-http-error` | HTTP load failure, fallback cache miss, failed initialization. |
| `initialization-failed-network-error` | Network load failure, fallback cache miss, failed initialization. |
| `fetch-timeout-then-retry-success` | One fetched ready report with two attempts and timeout/retry telemetry. |
| `context-change-installed` | Initial ready, then an installed context-change load. |
| `context-change-failed` | Initial ready, HTTP failure, cache miss for user-b, one provider error. |
| `close-while-pending` | One incomplete report with `provider_closed`, load phase. |
| `page-exit-while-pending` | One incomplete report with `page_exit`, load phase; subsequent close adds none. |
| `init-timeout-then-late-ready` | Budget-exhausted incomplete report at 200 ms, then ready after headers at 1500 ms; ordered. |
| `init-timeout-disabled` | One ready report with limit 0 and exhausted false. |

All multi-event cases assert order: prerequisite load failures precede the
initialization/provider error they cause. Every init report includes its effective
budget. Cache configurations include load, parse, and install timings just like
fetched configurations. There is no proactive first-visit cache-miss diagnostic;
cache misses appear only when fallback is needed after a failed fetch.

The owner supplied captured browser envelopes for these exact twelve scenarios,
each run three times with identical event sets/order and successful SDK contract
checks. These files expand those envelopes literally, replacing only the supplied
variable fields with `$any`. That supplied evidence is not a native SDK run by
this repository's validator. Before marking the fixture PR ready, run the suite
through the companion `rum-sdk-integration-test-framework` PR and record the SDK,
runner and fixture revisions and results there.

## Validation

```bash
python3 ci/validate-precomputed-fixtures.py --suite sdk-diagnostics
python3 -m unittest discover -s ci -p 'test_precomputed*.py'
python3 ci/validate-precomputed-fixtures.py
python3 ci/precomputed_obfuscation.py --check
```

The suite schema is the explicit `scenario` branch of
`schemas/precomputed-assignment.schema.json`. The validator checks schema,
filename/name agreement, envelope discriminators, reserved tokens, and null/
non-finite template rejection. It does not execute the SDK or prove timing
containment; those remain runner/wire-contract assertions. The reference matcher
tests type boundaries, `$any`, exact keys, exhaustive matching and ordering.
