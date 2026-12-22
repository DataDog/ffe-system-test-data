# Chain corpus conformance

`.github/workflows/chain-conformance.yml` runs every feature-flags-v1 chain case
(`response-signing/rc-detached/feature-flags-v1/`) through libdd-rc and the
three SDK verifiers. The libdd-rc job also runs the chain of each v1 response
case (`response-signing/v1/corpus.json`) that reaches the chain step, with the
case ID `v1/<id>`. libdd-rc is the source of the chain verdicts (PROFILE.md
"Sources of truth").

| File | Role |
| --- | --- |
| `pins.json` | The SDK branches. Move a branch to the SDK default branch here. |
| `libdd-rc-main/` | The harness: `rc_x509_trust::TrustStore::verify` of libdd-rc main. Its `Cargo.toml` `rev` is the libdd-rc pin. |
| `libdd_rc_oracle.py` | Runs the harness on each case and compares the chain verdict with the corpus. |
| `libdd-rc-known-differences.json` | The only allowed differences, by case ID, each with a kind: `sdk-only`, `message-layer`, `libdd-rc-fix` (a libdd-rc bug with an open fix) or `temporary` (with an `expires` date). An unlisted difference, an expired entry, or a listed case that no longer differs fails the job. |
| `export_chain_cases.py` | Writes this corpus where an SDK branch reads its pinned copy. |
| `sdk_report.py` | Turns jest, JUnit or xcodebuild output into one report per SDK. It fails when the cases that ran are not exactly the exported corpus. |
| `summary.py` | The table of case counts and SDK commits, and the list of differences. |

The comparison is the chain layer only. A case that fails only a leaf signature
rule (`signature-*`, a message-layer rule) counts as a chain accept for
libdd-rc. libdd-rc gets a placeholder payload signature. `TrustStore::verify`
checks the chain before the signature, so its `Signature` error means that it
accepted the chain. `verify_chain` is not public and `verify` reads the current
time, so the harness sets the clock with the patched `rustls-pki-types` in
`libdd-rc-main/vendor/`. The harness does not fork libdd-rc.

Every pinned branch reads the expected key `feature-flags-v1`. If a branch reads
an older key, set `expected_key` in `pins.json`: the export then adds that key
next to `feature-flags-v1`.

## Runbook

One person with an agent can do these steps alone. The flow is: libdd-rc
changes, the corpus follows libdd-rc, and each SDK follows the corpus.

### What starts the flow

The `libdd-rc bump` workflow (`.github/workflows/libdd-rc-bump.yml`) runs each
Monday. You can also start it from the Actions tab. When libdd-rc main has a new
commit, the workflow does steps 1 to 7 below:

- If the harness builds and the oracle passes, the workflow opens a draft bump
  PR. Review the SDK jobs of that PR (see "Read the results").
- If the build or the oracle fails, the workflow fails and opens no PR. Its
  summary shows the oracle output with the case IDs. Do the steps below by
  hand, from step 6.

Dependabot does not move a Cargo git dependency that is pinned by `rev`, so
the workflow does this work.

### Bump libdd-rc in this repository

1. Get the newest libdd-rc main commit.
2. In `libdd-rc-main/Cargo.toml`, set every `rev` to that commit.
3. Update the lock file:

   ```bash
   cargo update --manifest-path ci/conformance/libdd-rc-main/Cargo.toml -p rc-x509-trust -p rc-x509-roots -p rc-crypto -p rc-x509-proto
   ```

4. Make sure that `rustls-pki-types` in `Cargo.lock` has the same version as
   `libdd-rc-main/vendor/rustls-pki-types/Cargo.toml`. If it does not, update
   the vendored copy and keep its clock patch.
5. Build the harness. The build needs `protoc`.

   ```bash
   cargo build --locked --release --manifest-path ci/conformance/libdd-rc-main/Cargo.toml
   ```

6. If a `TrustStore` API change breaks the build, fix
   `libdd-rc-main/src/main.rs`. Do not change how libdd-rc decides a chain.
7. Run the oracle:

   ```bash
   python3 ci/conformance/libdd_rc_oracle.py ci/conformance/libdd-rc-main/target/release/libdd-rc-main-adapter
   ```

8. If the oracle says that a known difference no longer differs, remove that
   entry from `libdd-rc-known-differences.json`. This is the usual result for a
   `libdd-rc-fix` entry whose fix is in the new pin.
9. If the oracle reports a new difference, write down the case IDs. Change the
   verdict of each case to the libdd-rc verdict (see
   `response-signing/rc-detached/feature-flags-v1/README.md`). If the new
   verdict is a libdd-rc bug, fix libdd-rc instead, and list the case as
   `libdd-rc-fix` until the fix is in the pin.
10. Make the reference agree with the corpus, then run it:

    ```bash
    python3 ci/feature-flags-v1-reference/run.py check
    ```

11. Open the pull request. The `chain-conformance` workflow runs libdd-rc and
    the three SDK jobs.

### Read the results

The Summary job writes one table. Each row is one implementation, with the ref,
the SDK commit, the number of cases, the number of differences and the number
of known differences. Under the table, the job lists each difference by case ID,
with the corpus verdict and the implementation verdict.

Each job also uploads `report-<implementation>.json`:

- `differences`: the cases where the implementation does not give the corpus
  verdict.
- `known`: for libdd-rc, the listed differences that still differ.
- `coverage`: for an SDK, the cases that are missing, extra, skipped or
  repeated in its test run.
- `failures`: the errors that stopped the job.

A failing libdd-rc job blocks the change. A failing SDK job shows that the SDK
verifier needs a fix in its own repository. It does not block the corpus change
by itself, because the downstream results are advisory (see CONTRIBUTING.md
"Testing").

### The corpus pin of each SDK

| SDK | Default branch | Pin | Test command |
| --- | --- | --- | --- |
| Android, `DataDog/dd-sdk-android` | `develop` | `ci/feature-flags-precomputed-fixtures.json`, the `commit` field of the `response-signing-v1` and `response-signing-feature-flags-v1` entries | `./gradlew :features:dd-sdk-android-flags:testDebugUnitTest --tests '*CertificateChainFeatureFlagsV1ConformanceTest'` |
| iOS, `DataDog/dd-sdk-ios` | `develop` | `ci/feature-flags-precomputed-fixtures.json`, the `commit` field of the `feature-flags-v1-chain` and `response-signing-v1` entries | `xcodebuild test -project Datadog/Datadog.xcodeproj -scheme DatadogFlags -destination 'id=<simulator>' -only-testing:DatadogFlagsTests/FFEV1ChainCasesTests` |
| Browser, `DataDog/openfeature-js-client` | `main` | The submodule `packages/browser/test/ffe-response-signing-v1-data` | `yarn jest test/transport/responseSigning/chain/featureFlagsV1Chain.spec.ts`, in `packages/browser` |

On Android and iOS, `update: false` on an entry keeps the pin when the weekly
fixture update runs. In the browser repository, a Dependabot `ignore` entry for
the submodule does the same. These hold a pin to an unmerged ffe-data commit.
Remove them when the pin moves to a commit on ffe-data `main`.

### Downstream order

1. Merge the ffe-data change with a merge commit.
2. In each SDK, open one small pull request. It moves the pin to the merge
   commit, and it fixes the verifier if the SDK job failed.
3. Merge the SDK pull requests.
4. If an SDK pull request used a new branch in `pins.json`, set that SDK entry
   back to the SDK default branch.

### `pins.json` after a merge

- Each SDK entry names the SDK default branch (`develop` for Android and iOS,
  `main` for the browser) and has no `pull_request`.
- Name an SDK pull request branch only while that pull request is open.
- Delete an SDK branch only after `pins.json` no longer names it.

### Give an agent this

- The libdd-rc commit or pull request.
- The case IDs whose verdict changed, from the oracle output.
- The SDK repositories and the pin files in the table above.
- The commands: the oracle, `ci/feature-flags-v1-reference/run.py check`, and
  the test command of each SDK.
- The result to get: every `chain-conformance` job passes, and
  `libdd-rc-known-differences.json` has no new entry.
