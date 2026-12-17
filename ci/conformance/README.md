# Chain corpus conformance

`.github/workflows/chain-conformance.yml` runs every feature-flags-v1 chain case
(`response-signing/rc-detached/feature-flags-v1/`) through libdd-rc and the
three SDK verifiers. The libdd-rc job also runs the chain of each v1 response
case (`response-signing/v1/corpus.json`) that reaches the chain step, with the
case ID `v1/<id>`. libdd-rc is the source of the chain verdicts (PROFILE.md
"Sources of truth").

| File | Role |
| --- | --- |
| `pins.json` | The SDK branches. Move a branch to `main` here. |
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

To bump libdd-rc, change every `rev` in `libdd-rc-main/Cargo.toml`, build the
harness (it needs `protoc`), and run:

```bash
python3 ci/conformance/libdd_rc_oracle.py ci/conformance/libdd-rc-main/target/release/libdd-rc-main-adapter
```

Remove each `libdd-rc-fix` entry whose fix is in the new pin, and change the
cases that the new pin decides differently (see
`response-signing/rc-detached/feature-flags-v1/README.md`).

Every pinned branch reads the expected key `feature-flags-v1`. If a branch reads
an older key, set `expected_key` in `pins.json`: the export then adds that key
next to `feature-flags-v1`. A merged SDK pins `main` and has no `pull_request`.
