# Chain corpus conformance

`.github/workflows/chain-conformance.yml` runs every feature-flags-v1 chain case
(`response-signing/rc-detached/feature-flags-v1/`) through libdd-rc and the
three SDK verifiers, and fails on any verdict that differs from the corpus. See
PROFILE.md "Sources of truth" for why libdd-rc is the reference for this layer.

| File | Role |
| --- | --- |
| `pins.json` | The SDK branches. Move a branch to `main` here. |
| `libdd-rc-main/` | The harness: `rc_x509_trust::TrustStore::verify` of libdd-rc main. Its `Cargo.toml` `rev` is the libdd-rc pin. |
| `libdd_rc_oracle.py` | Runs the harness on each case and compares the chain verdict. |
| `libdd-rc-verdicts.json` | The libdd-rc verdict of each case. A pin bump changes it, so the PR shows the diff. |
| `libdd-rc-known-differences.json` | Accepted libdd-rc differences, each with an expiry date and a reason. An unlisted difference, an expired entry, or a listed case that no longer differs fails the job. |
| `export_chain_cases.py` | Writes this corpus where an SDK branch reads its pinned copy. |
| `sdk_report.py` | Turns jest, JUnit or xcodebuild output into one report per SDK. |
| `summary.py` | The table of case counts and the list of differences. |

The comparison is the chain layer only. A case that fails only a leaf signature
rule (`signature-*`, a message-layer rule) counts as a chain accept for
libdd-rc. libdd-rc gets a placeholder payload signature. `TrustStore::verify` checks the
chain before the signature, so its `Signature` error means that it accepted the
chain. `verify_chain` is not public and `verify` reads the current time, so the
harness sets the clock with the patched `rustls-pki-types` of
`ci/rc-detached-vectors/vendor`. The harness does not fork libdd-rc.

To bump libdd-rc, change every `rev` in `libdd-rc-main/Cargo.toml`, build the
harness (it needs `protoc`), and run:

```bash
python3 ci/conformance/libdd_rc_oracle.py ci/conformance/libdd-rc-main/target/release/libdd-rc-main-adapter --write
```

The CI job also uploads the verdicts of each run and the harness `Cargo.lock`.

Every pinned branch reads the expected key `feature-flags-v1`. If a branch reads
an older key, set `expected_key` in `pins.json`: the export then adds that key
next to `feature-flags-v1`. A merged SDK pins `main` and has no `pull_request`.
