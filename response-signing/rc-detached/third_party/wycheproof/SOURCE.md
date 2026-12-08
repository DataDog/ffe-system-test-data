# Wycheproof test data

- Repository: https://github.com/C2SP/wycheproof
- Commit: `c0cfeee0654850a5f407628a00381e6e685227cd` (2026-11-29)
- File: `testvectors_v1/ecdsa_secp256r1_sha256_test.json`
- License: Apache License 2.0 (`LICENSE` in this folder, copied from that commit)

`../../groups/wycheproof-ecdsa-p256.json` holds the `msg`, `sig`, `tcId`, `comment`,
`flags` and `result` of each test, and a leaf certificate for each test group key.
`ci/rc-detached-vectors/src/bin/import-wycheproof.rs` makes the file.
