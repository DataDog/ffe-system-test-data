# x509-limbo test data

- Repository: https://github.com/C2SP/x509-limbo
- Commit: `b12423782a88abead01141fa6582254e3eb49e74` (2026-11-17)
- File: `limbo.json`
- License: Apache License 2.0 (`LICENSE` in this folder, copied from that commit)

`../../groups/limbo.json` and `../../groups/limbo-chain.json` hold the certificates,
peer names, validation times, descriptions and expected results of the selected
test cases. `ci/rc-detached-vectors/src/bin/import-limbo.rs` makes the files and
`DISAGREEMENTS.md`.

Changes to the limbo data:
- A root without an AKI gets an AKI keyIdentifier (and an SKI if it has none).
  The root signature is not changed, because a trust anchor signature is not
  checked. These cases have `"limbo_root_adapted": true`.
- In verify mode, the limbo peer key signs `payloads/ffe_precomputed.json`.
