# Flag Age Limit Cases (`age-limits/`)

These cases define how a client SDK applies the two flag age limits:

- `staleAfter`: past this age, the client still serves the flags. Evaluations
  return the flag value and variant with reason `STALE`.
- `expireAfter`: past this age, the client stops serving the flags.
  Evaluations return the default value with reason `ERROR`.

Both limits are in seconds. Both count from the start of the request that
fetched the flags. Each case is one client scenario: the limits, the stored
cache at launch, and a time-ordered list of steps with expected results. A case
holds data only. Each SDK runs the cases with its own runner.

Schema: [`schemas/age-limits.schema.json`](../schemas/age-limits.schema.json).

## Contract

The expected results come from the iOS implementation. The Android and browser
implementations were compared case by case. A case marks each known
difference in `knownDivergences`. Each entry is an open decision. It does not
change the expected result.

Limits:

- `null` means no limit.
- `0` is a valid limit. With `expireAfter` 0, the client serves no flags. With
  `staleAfter` 0, every served value has reason `STALE`.
- At an age equal to a limit, the limit applies.
- When `staleAfter` is not less than `expireAfter`, the flags expire without a
  stale period.

Clocks:

- The age of flags fetched in this process uses the monotonic clock for the
  timers and the install check.
- An evaluation checks the age on the wall clock. A step forward of the wall
  clock can retire flags at the next evaluation. A step back cannot keep flags
  past the monotonic deadline, because the timer retires them.
- The age of cached flags uses the stored request time on the wall clock. The
  client keeps only the rest of each limit, on the monotonic clock from the
  load.

Stored request time:

| Kind | Meaning | Result |
|------|---------|--------|
| `valid` | A time at or before the launch wall clock | The cache loads if it is not past `expireAfter` |
| `future` | A time after the launch wall clock | The cache loads with age 0 |
| `missing` | The stored cache has no time field | The cache does not load |
| `null` | The time field is JSON `null` | The cache does not load |
| `malformed` | The time field holds `raw`, which does not decode as a time | The cache does not load |

A cache that does not load is not an expiry. The client reports no
`flagsExpired` for it.

## Format

```json
{
  "name": "stale-then-expire",
  "description": "Ready flags become stale at staleAfter and expire at expireAfter.",
  "caseIds": ["C4", "A1"],
  "limits": {"staleAfter": 60, "expireAfter": 120},
  "cache": null,
  "steps": [
    {"op": "launch", "at": {"wall": 1000, "mono": 0}, "expected": {"state": "notReady"}},
    {"op": "setEvaluationContext", "at": {"wall": 1000, "mono": 0}, "request": "r1",
     "context": {"targetingKey": "subject", "attributes": {}}, "expected": {"state": "reconciling"}},
    {"op": "response", "at": {"wall": 1000, "mono": 0}, "request": "r1",
     "result": {"type": "success", "assignments": {"flag": {"...": "..."}}},
     "expected": {"state": "ready", "completions": {"r1": null}}},
    {"op": "fireTimers", "at": {"wall": 1060, "mono": 60}, "expected": {"state": "stale"}},
    {"op": "evaluate", "at": {"wall": 1060, "mono": 60}, "flag": "flag",
     "variationType": "boolean", "defaultValue": false,
     "expected": {"value": true, "variant": "on", "reason": "STALE", "errorCode": null, "state": "stale"}}
  ]
}
```

### Top-level fields

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `name` | string | yes | Kebab-case identifier. Must match the filename stem |
| `description` | string | yes | What the case tests |
| `caseIds` | array | no | IDs from the age-limit case list, for example `K4` |
| `limits.staleAfter` | number or null | yes | Seconds, or `null` for no limit |
| `limits.expireAfter` | number or null | yes | Seconds, or `null` for no limit |
| `initializationTimeout` | number | no | Initialization timeout in seconds. Absent means no timeout |
| `cache` | object or null | yes | The stored flags at launch, or `null` for an empty store |
| `cache.storedRequestTime` | object | yes | `kind` and, for `valid` and `future`, `wall` (seconds since the Unix epoch). For `malformed`, `raw` is the JSON value to store |
| `cache.context` | object | yes | The evaluation context of the stored flags |
| `cache.assignments` | object | yes | The stored flag assignments, in the precomputed assignment format |
| `steps` | array | yes | The steps, in time order |
| `knownDivergences` | array | no | SDK results that differ from the expected results: `platform`, `step` (index), `actual`, `decision` |
| `_skip`, `_include` | array | no | Platform filters, as in the precomputed fixtures. They describe API applicability only |

### Steps

Every step has `op` and `at`. `at.wall` is the wall clock in seconds since the
Unix epoch. `at.mono` is the monotonic clock in seconds from an arbitrary
origin. The runner sets both clocks to `at` before it runs the step. The
monotonic clock never decreases. The wall clock decreases only at a
`wallClockChange` step.

| `op` | Fields | What the runner does |
|------|--------|----------------------|
| `launch` | `cacheRead` | Writes `cache` to the SDK store, then creates the client with `limits`. With `cacheRead: "pending"`, the startup cache read does not finish until a `cacheReadCompletes` step |
| `cacheReadCompletes` | | Lets the pending startup cache read finish |
| `setEvaluationContext` | `request`, `context` | Calls `setEvaluationContext(context)`. The SDK starts a request with ID `request`. The request does not complete until its `response` step |
| `response` | `request`, `result` | Completes the request with `result`: `success` with `assignments`, `networkFailure`, or `authorizationRejected` (HTTP 401 with JSON:API error code `ASSIGNMENT_AUTHORIZATION_FAILED`) |
| `fireTimers` | | Runs every age-limit timer whose monotonic deadline is at or before `at.mono` |
| `wallClockChange` | | Sends the platform signal for a wall clock change, if the platform has one |
| `initializationTimeout` | | Runs the initialization timeout |
| `evaluate` | `flag`, `variationType`, `defaultValue` | Evaluates the flag through the public client API |

The SDK runs no age-limit timer between steps. Only a `fireTimers` step runs
timers. A runner must replace the SDK timer scheduler, or advance a fake timer,
to do this.

### Expected results

Each step except `evaluate` can have `expected`:

- `state`: the client state after the step.
- `completions`: the requests that complete during the step, by request ID.
  The value is the completion error, or `null` for success. When `completions`
  is present, no other request completes during the step.

An `evaluate` step has `expected` with all of these fields:

| Field | Description |
|-------|-------------|
| `value` | The returned value. With an error code, it is the default value |
| `variant` | The variant key, or `null` with an error code |
| `reason` | `CACHED`, `STALE`, the server reason of the assignment, or `ERROR` |
| `errorCode` | `GENERAL`, `PROVIDER_NOT_READY`, or `null` |
| `state` | The client state after the evaluation |

Client states: `notReady`, `ready`, `reconciling`, `stale`, `error`. They map to
the OpenFeature provider statuses `NOT_READY`, `READY`, `RECONCILING`,
`STALE`, and `ERROR`.

Completion errors:

| Value | Meaning |
|-------|---------|
| `null` | The context update succeeded |
| `flagsExpired` | The response was already over `expireAfter`, or the update failed after `expireAfter` retired the flags of the same context |
| `networkError` | The request failed, and no expiry is the cause |
| `assignmentAuthorizationFailed` | The server rejected subject authorization. This error stays visible past the limits, so the app can renew its token |
| `initializationTimedOut` | The first context did not become ready before the initialization timeout |

A runner maps these names to the SDK's own error types.

## Case IDs

`caseIds` reuse the IDs of the age-limit case list that the SDK tests use:

| Prefix | Area |
|--------|------|
| `C` | Configuration of the limits |
| `A` | Age of flags fetched in this process |
| `F` | Failed refresh and fallback |
| `R` | A refresh in flight (`reconciling`) |
| `L` | A late response |
| `K` | Cached flags loaded at launch |
| `T` | Telemetry and served values |

A case without `caseIds` covers a rule that has no ID in that list.

## Running the cases

For each case file:

1. Skip the case if `_skip` lists the platform, or if `_include` does not.
2. Use a fake wall clock, a fake monotonic clock, a controllable timer
   scheduler, and a network double that holds each request until its
   `response` step.
3. Run the steps in order. After each step, compare the client state and the
   completions with `expected`. For an `evaluate` step, also compare the
   value, variant, reason, and error code.
4. Report a mismatch with the case name and the step index.

Do not change an expected result to make an SDK pass. A mismatch that
`knownDivergences` lists is a known open decision. Report it as a failure until
the decision is made.

## Validation

```bash
python3 ci/validate-age-limits.py
python3 -m unittest discover -s ci -p 'test_validate_age_limits.py'
```

Checks: valid JSON without duplicate keys, the JSON Schema, a name that
matches the filename, one `launch` as the first step, clock order, request and
completion order, the pending cache read, the stored time kind against the
launch wall clock, and the consistency of each evaluation result. It does not
recompute the expected results.
