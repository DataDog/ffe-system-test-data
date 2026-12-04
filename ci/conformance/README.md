# Chain corpus conformance

`.github/workflows/chain-conformance.yml` runs every feature-flags-v1 chain case
(`response-signing/rc-detached/feature-flags-v1/`) through libdd-rc and the
three SDK verifiers, and fails on any verdict that differs from the corpus. See
PROFILE.md "Sources of truth" for why libdd-rc is the reference for this layer.

| File | Role |
| --- | --- |
| `pins.json` | The libdd-rc commit and the SDK branches. Move a branch to `main` here. |
| `libdd_rc_oracle.py` | Runs the libdd-rc `webpki-adapter` on each case and compares the chain verdict. |
| `libdd-rc-verdicts.json` | The libdd-rc verdict of each case. A pin bump changes it, so the PR shows the diff. |
| `export_chain_cases.py` | Writes this corpus where an SDK branch reads its pinned copy. |
| `sdk_report.py` | Turns jest, JUnit or xcodebuild output into one report per SDK. |
| `summary.py` | The table of case counts and the list of differences. |

The comparison is the chain layer only. A case that fails only a leaf signature
rule (`signature-*`, a message-layer rule) counts as a chain accept for
libdd-rc. libdd-rc gets a placeholder payload signature, so its `Signature`
error means that it accepted the chain.

To bump libdd-rc, change `commit` (and `ref`) in `pins.json`, build the adapter,
and run:

```bash
python3 ci/conformance/libdd_rc_oracle.py path/to/webpki-adapter --write
```

The iOS and Android branches still read the expected key `ffe-v1`, so the export
adds it next to `feature-flags-v1` (`expected_key` in `pins.json`).
