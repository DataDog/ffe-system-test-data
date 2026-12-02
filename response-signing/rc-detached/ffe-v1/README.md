# ffe-v1 chain-only cases

These cases test the one X.509 chain verifier that each FFE client ships in the
RFC 9421 v1 stack:
- Android `ResponseSigningVerifier` (dd-sdk-android#4267).
- iOS `FlagsSigningCertificate.swift` (dd-sdk-ios#3526).
- Browser `verification.ts` (openfeature-js-client#504).

**TEST ONLY.** The keys in `../keys/` are public test keys.

## The ffe-v1 profile

The profile is the "Chain and certificate rules" section of
`response-signing/v1/PROFILE.md` (DataDog/ffe-system-test-data#91), with two
additions:
- Every certificate signature is ECDSA P-256 with SHA-256 (`ecdsa-with-SHA256`
  in the TBS and in the outer AlgorithmIdentifier).
- Every certificate SPKI, the leaf SPKI included, is `id-ecPublicKey` with
  `prime256v1` and an uncompressed point.

The main rules:
- Strict DER. Each extension at most once. Name constraints, policy mappings,
  policy constraints and inhibitAnyPolicy cause a reject. An unknown critical
  extension causes a reject.
- Leaf: critical basicConstraints with cA FALSE and no path length. Critical
  keyUsage with digitalSignature only. The EKU has the FFE EKU and not
  anyExtendedKeyUsage. `not_after - not_before <= 432300`.
- Intermediate `i` (index 0 issued the leaf): critical basicConstraints with cA
  TRUE and a path length of at least `i`. Critical keyUsage with keyCertSign
  and cRLSign. The EKU is absent, or has the FFE EKU or anyExtendedKeyUsage.
- Pinned root: an EKU must have the FFE EKU or anyExtendedKeyUsage. A path
  length must be at least the number of intermediates.
- Chain: 1 to 3 ordered intermediates. Each certificate is at most 4096 bytes.
  Names chain, AKI equals the issuer SKI when both are present, and each
  certificate lies inside the validity of its issuer.
- Time, for the leaf, each intermediate and the pinned root:
  `not_before <= now < not_after`, `not_before <= created`, `expires <= not_after`.

The FFE EKU is the placeholder `1.3.6.1.4.1.99999.1.1`, as in #91.

The ffe-v1 profile is normative for the FFE clients. libdd-rc is an informative
oracle only. Its own `libdd-rc` profile (`../groups/`) does not change.

## Case format

Each file has `group`, `profile` (`ffe-v1`), `description`, an optional
`source`, and `cases`. Each case has:
- `leaf_b64`: the leaf (base64 DER).
- `intermediates_b64`: the intermediates in order. Index 0 issued the leaf.
  Index `i + 1` issued index `i`.
- `root_b64`: the pinned root.
- `now`, `created`, `expires`: Unix seconds. `created` and `expires` are the
  RFC 9421 signature parameters. Most cases use `created = expires = now`.
- Optional `leaf_signature`: `message_b64` and `signature_b64` (64 bytes, r || s).
  The verifier checks it with the leaf key after the chain, with the v1 rules:
  64 bytes, `1 <= r, s < n`, low-s only, then ECDSA P-256 SHA-256.
- `expected.ffe-v1`: `verdict` (`accept` or `reject`) and `rule_code` (the v1
  reason code, `null` for accept). The verdict is normative. A client maps its
  own error to the rule code.
- `expected.libdd-rc`: informative. The libdd-rc result for the same chain
  (`mode: chain` uses a placeholder payload signature, so `Signature` means the
  chain is accepted).
- Informative fields, for example `wycheproof_result`, `limbo_id`, `fuzz_mutation`.

## Groups

| Group | Cases | Accept | Reject | Content |
| --- | ---: | ---: | ---: | --- |
| `v1-rules` | 67 | 15 | 52 | The v1 rules on the v1 base chain: leaf, intermediate and root rules, forbidden, unknown and duplicate extensions, the 4096-byte limit, validity containment, names, key identifiers, 0 to 4 intermediates and their order, and the time rules. |
| `v1-der` | 97 | 3 | 94 | Port of `edge-der`: DER length forms in the leaf TBS, the outer leaf and the intermediate extensions. |
| `v1-integers` | 46 | 36 | 10 | Port of `edge-integers`: pathLenConstraint values 0 to 2^64+1, negative and non-minimal; leaf serials; SKI and AKI lengths. |
| `v1-validity` | 32 | 11 | 21 | Port of `edge-validity`: windows at 2^31, 2^32, 2049/2050 and 9998, malformed times, clocks at 0, 2^53/1000 and the 64-bit millisecond limit. |
| `v1-cert-ecdsa` | 11 | 2 | 9 | Port of `edge-ecdsa` as certificate signatures: r and s edges in the intermediate signature on the leaf. |
| `v1-alg-mixed` | 81 | 1 | 80 | Port of `alg-mixed` on v1-profile certificates. Only P-256 SHA-256 for root and intermediate is accepted. |
| `v1-wycheproof-p1363` | 262 | 103 | 159 | Wycheproof ECDSA P-256 SHA-256 P1363 tests (commit `c0cfeee0`) as leaf signatures. |
| `v1-limbo` | 297 | 0 | 297 | Port of `limbo` and `limbo-chain` (commit `b1242378`) as ordered chains. |
| `v1-fuzz-regressions` | 83 | 0 | 83 | Port of the certificate mutations in `fuzz-regressions` as ordered chains. |
| **Total** | **976** | | | |

Notes:
- The edge ports use a v1 base chain: the core root as the pinned root, a v1
  intermediate (key `keys/edge/edge_ca_6`) and a v1 leaf (key `leaf_valid`)
  with the EKU {FFE, codeSigning} and a lifetime of 432000 s. codeSigning is
  allowed by v1 ("other EKU OIDs are allowed") and lets the libdd-rc column
  reach its real rules. Each case changes one thing on this base.
- The limbo and fuzz-regression certificates do not follow the v1 profile (no
  FFE EKU, long leaf lifetimes, name constraints). So these ports are rejects,
  most of them `leaf-eku`. They still test that a v1 verifier rejects them and
  parses them without a crash. 126 limbo cases have no intermediate or no
  ordered chain, and 12 fuzz regressions are not chain cases (envelope, host
  or certificate-set mutations). These stay libdd-rc-only.
- In Wycheproof, 70 tests that Wycheproof calls valid are rejects in ffe-v1
  (`signature-high-s`), because v1 accepts only low-s leaf signatures.

## libdd-rc-only groups

These `../groups/` cases need the RC detached envelope or the SKI certificate
pool, so they have no chain-only form: `edge-envelope`, `edge-payload`, the
pool cases of `core` (unknown `cert_id`, missing intermediate, unrelated
certificates) and the `edge-chain` loops. The `wycheproof-ecdsa-p256` DER
signatures are the libdd-rc payload signature form; v1 uses
`v1-wycheproof-p1363` instead.

## Reference verifier

`ci/ffe-v1-reference/run.py` gives every `expected.ffe-v1` value. It calls
`validate_chain` of an unchanged copy of `ci/response_signing_certificates.py`
from #91 at commit `0d4ed55` (see `ci/ffe-v1-reference/SOURCE.md`). It adds two
rules from `ci/verify-response-signing-v1-vectors.py` of the same commit: the
chain count (step 6, `chain-count`) and the leaf signature (step 11). The
reference already enforces the two additions of this profile: its
`parse_certificate` requires `ecdsa-with-SHA256` and a P-256 SPKI for every
certificate. No rule had to be added to the reference.

```bash
python3 ci/ffe-v1-reference/run.py check
```

The adapter mode reads one case for each line on stdin and writes
`{"id", "verdict", "rule_code"}` for each line:

```bash
python3 ci/ffe-v1-reference/run.py adapter < cases.jsonl
```

Regenerate the cases (it needs the keys of `alg-gen` in `../keys/alg/` and a
Wycheproof checkout at commit `c0cfeee0`):

```bash
cargo run --release --manifest-path ci/rc-detached-vectors/Cargo.toml --bin v1-gen -- \
  response-signing/rc-detached <wycheproof-checkout>
```
