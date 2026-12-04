# Remote Config detached-signature fixtures

These fixtures test verifiers of the Remote Config (RC) detached-signature
contract. This is the contract of
[libdd-rc](https://github.com/DataDog/libdd-rc) `rc-x509-trust`
(`TrustStore::verify`). It is different from the header-based v1 protocol in
`../v1/`. These files are test data only. Never trust these keys or
certificates outside tests.

The private keys in `keys/` are public synthetic test keys. Signers use them to
make test signatures.

**libdd-rc is the oracle.** Every `expected` value and every `libdd_rc_error`
value is what the real libdd-rc code returns at commit
`15f78ce43f64ec0cd1e7582cdd3c29c0d8eaddfb`. A verifier conforms if it gives the
same verdict and the same error class as the expected result of its profile
for every case.

## FFE client profile (feature-flags-v1)

The FFE clients do not aim for libdd-rc parity. Each client ships one X.509
chain verifier, the one of the RFC 9421 v1 stack. Its profile is `feature-flags-v1`.
`feature-flags-v1/` holds 1135 chain-only cases for it (leaf, ordered intermediates,
pinned root, clock), with the expected result of the v1 reference verifier and
the libdd-rc result as an informative column. See `feature-flags-v1/README.md`.

The libdd-rc profiles below do not change. libdd-rc is an informative oracle
for the FFE clients.

## Profiles

| Profile | Expected result |
| --- | --- |
| `libdd-rc` | The real libdd-rc result (`expected`, `libdd_rc_error`). libdd-rc is always checked against this profile. |
| `mobile-p256` | The mobile verifier policy (see below). |

**Mobile policy: the mobile verifiers accept only ECDSA P-256 with SHA-256
for every certificate signature, and they follow libdd-rc in all other
rules.** The `mobile-p256` profile uses this definition:
- Every certificate signature on the path must be ECDSA P-256 with SHA-256.
  This applies to the leaf and to each intermediate. So each of these
  certificates must have the signature algorithm `ecdsa-with-SHA256`, and its
  issuer key (an intermediate or the root) must be an EC P-256 key. The root
  self-signature is not checked.
- P-256 with SHA-384 or SHA-512 is a reject. So are P-384, P-521, Ed25519 and
  RSA.
- The payload signature is ECDSA P-256 with SHA-256 (ASN.1 DER), as in libdd-rc.
- The leaf key is not checked for its algorithm OID or curve OID. As in
  libdd-rc, the verifier uses only the leaf key bits as a P-256 point. So
  `mobile-p256` differs from libdd-rc ONLY in the certificate signature
  algorithms.

The `mobile-p256` profile tests this policy:
- If libdd-rc accepts the chain and a certificate signature on the path is not
  ECDSA P-256 with SHA-256, the `mobile-p256` result is `reject`.
- The verdict is normative. The error kind `ChainVerify:Unsupported` is the
  intended kind, but it is informative for now (`"rule_code_informative": true`).
  `diff-run` compares these entries by verdict only.
- In all other cases, the `mobile-p256` result is the libdd-rc result.

A case stores a profile result in `profiles` only when it differs from
`expected`. A case with no `profiles` entry has the same expected result for
every profile. `vector-check` computes the profile rule again
(`ci/rc-detached-vectors/src/profile.rs`) and fails if a stored entry is
different. 80 cases have a `mobile-p256` entry, all in `alg-mixed`.

## Layout

| Path | Content |
| --- | --- |
| `certs/` | Test PKI in DER and PEM. `root.der` is the only trusted root of the core cases. |
| `certs/edge/root_long_validity.der` | The core root again (same key, name and SKI), valid from 1970-01-01 to 9998-12-31. The clock cases trust it. |
| `keys/` | Test private keys (PKCS #8 PEM). `keys/edge/` holds the CA keys of the edge groups. |
| `payloads/` | Signed payloads. `ffe_precomputed.json` is an FFE precomputed-assignments response with lower-case `variationType` values. `ffe_precomputed_tampered.json` changes one value and is still valid JSON. |
| `vectors.json` | The core group: 20 cases. These bytes do not change. |
| `groups/*.json` | The other groups (see [Case groups](#case-groups)). |
| `third_party/` | The license, the source commit and the limbo disagreement list of the copied test data. |
| `FINDINGS.md` | The differences that the corpus and the fuzz harness found between libdd-rc and the native verifiers. |

## Case groups

| Group | Mode | Cases | Accept | Reject | Content |
| --- | --- | ---: | ---: | ---: | --- |
| `core` (`vectors.json`) | verify | 20 | 5 | 15 | The original cases: one case for each rule. |
| `alg-mixed` | verify | 81 | 81 | 0 | Root x intermediate signature algorithms (9 x 9): P-256 with SHA-256, SHA-384 and SHA-512, P-384 with SHA-384, P-521 with SHA-512, Ed25519, and RSA-2048 with SHA-256, SHA-384 and SHA-512, with a P-256 leaf. 49 of the pairs are the case set of the thin Rust reference tool `thin-rust/reference/algtest` (libdd-rc-mobile-spike). The keys are new (`keys/alg/`). For `mobile-p256`, 80 cases are `reject` (`ChainVerify:Unsupported`). Only P-256 SHA-256 for root and intermediate is `accept`. |
| `edge-envelope` | verify | 58 | 16 | 42 | Protobuf `DetachedSignature` encodings: field order, repeated fields, unknown fields of each wire type, groups, wrong wire types, field numbers 0, 2^29 and 2^32+1, overlong and 10/11-byte varints, lengths 2^31, 2^32+20, 2^63+20 and 2^64-1, truncation, `cert_id` 15/16/64/65 bytes, signature 120/121 bytes. |
| `edge-der` | verify | 110 | 4 | 106 | DER length forms (long form with 0, 1, 2, 3, 4, 5, 8, 9 length bytes, indefinite, indefinite without end marker, past end, short by one) in the leaf TBS, serial, validity, subject, extensions, SAN, the outer certificate and the payload signature. |
| `edge-integers` | verify | 70 | 25 | 45 | `pathLenConstraint` INTEGER values 0, 1, 127, 128, 255, 256, 2^31-1, 2^31, 2^32, 2^32+1, 2^63, 2^64, 2^64+1, -1, -128, -2^31, non-minimal and empty, with and without a sub-CA. Serial 0, 1, -1, -2^159, 20, 21 and 32 bytes, non-minimal, empty. SKI and AKI of 0, 1, 15, 16, 20, 32, 64, 65 bytes, missing, duplicate. |
| `edge-validity` | verify | 55 | 15 | 40 | UTCTime and GeneralizedTime boundaries (1949, 1950, 1969/1970, 2049/2050, 9998, 9999-12-30T22:00, 99991231235959Z), malformed time strings, and clocks at 0, 2^31-1, 2^31, 2^32, exact notBefore and notAfter, 2^53/1000 and the signed 64-bit millisecond limit. |
| `edge-ecdsa` | verify | 22 | 2 | 20 | Payload signature r and s: 0, 1, n, value + n, high-s, negative, extra leading zeros, empty, 2^256, swapped, P1363, wrong tags, trailing bytes. |
| `edge-chain` | verify | 15 | 9 | 6 | 1 to 8 intermediates (libdd-rc allows 6), pathLen on deep chains, loops, a self-issued CA, a leaf issued by the root. |
| `edge-payload` | verify | 9 | 7 | 2 | Payloads of 1, 2^16-1, 2^16, 2^16+1, 2^24-1, 2^24 and 2^24+1 bytes. |
| `wycheproof-ecdsa-p256` | verify | 484 | 174 | 310 | Wycheproof ECDSA P-256 SHA-256 DER tests. Each test group key is a leaf key. |
| `limbo` | verify | 174 | 2 | 172 | x509-limbo cases with a P-256 leaf key. The leaf key signs the payload. |
| `limbo-chain` | chain | 249 | 0 | 249 | x509-limbo cases without a usable P-256 leaf key. |
| `fuzz-regressions` | verify | 95 | 13 | 82 | Inputs where the fuzz harness found a native verifier that differs from libdd-rc. |
| **Total** | | **1442** | | | |

In `chain` mode, the payload signature is a placeholder (r = 1, s = 1). A
libdd-rc `Signature` error then means that the chain is accepted. The native
verifiers check the payload signature last, so the same rule applies to them.

### Sources of copied data

| Source | Commit | License | Selection |
| --- | --- | --- | --- |
| [x509-limbo](https://github.com/C2SP/x509-limbo) | `b12423782a88abead01141fa6582254e3eb49e74` | Apache-2.0 | SERVER cases. Not `crl::`, `online::`, `rfc9881::` (ML-DSA) or `has-crl`. Every 40th `bettertls::` case. |
| [Wycheproof](https://github.com/C2SP/wycheproof) | `c0cfeee0654850a5f407628a00381e6e685227cd` | Apache-2.0 | `testvectors_v1/ecdsa_secp256r1_sha256_test.json`, all 484 tests. |

libdd-rc cannot load a root without an AKI keyIdentifier. Most limbo roots have
none. The importer adds an AKI (and an SKI if it is missing) to those roots and
keeps the old signature, because a trust anchor signature is not checked. These
cases have `"limbo_root_adapted": true`.

Most limbo leaves have a serverAuth EKU. libdd-rc requires codeSigning when an
EKU is present, so most limbo cases stop at `ChainVerify:RequiredEKU`. webpki
checks DER, validity and basic constraints before EKU, so those checks still
run. `third_party/x509-limbo/DISAGREEMENTS.md` lists the 64 cases where the
libdd-rc verdict is not the limbo verdict. Of these, 63 are cases that limbo
accepts and libdd-rc rejects by its policy (codeSigning EKU, SKI and AKI
required, CA:TRUE leaf rejected). One case (`webpki::eku::ee-without-eku`) is
a case that limbo rejects and libdd-rc accepts: libdd-rc accepts a leaf with no
EKU extension by design.

## Verification contract

Inputs:
- The trusted roots.
- A set of untrusted certificates.
- The endpoint hostname, for example `config.datadoghq.com`.
- The verification time.
- The payload bytes.
- A detached signature envelope:
  `rc.x509.signature.v1.DetachedSignature { bytes cert_id = 1; bytes signature = 2; }`.

libdd-rc order (`rc-x509-client` `Active::handle_dispatch`, then `TrustStore::verify`):
1. Decode the envelope as protobuf (prost). Repeated fields keep the last
   value. Unknown fields (also groups) are skipped. Else `Envelope:Decode`.
2. An empty `signature` is `Envelope:MissingSignature`.
3. A `signature` of more than 120 bytes is `Envelope:MalformedSignature`.
4. A `cert_id` that is not 16 to 64 bytes is `Envelope:CertIdInvalidLength`.
5. Find the leaf certificate whose Subject Key Identifier is equal to `cert_id`.
   If there is none, reject (`MissingLeafCert`). A certificate that libdd-rc
   cannot parse never enters the cache.
6. Build the chain from the leaf to a trusted root. Follow AKI to SKI. If a link
   is missing, or there are more than 6 intermediates, reject (`ChainBuild`).
7. Verify the chain with webpki (`ChainVerify:<variant>`): signatures, name
   chaining, `CA:TRUE` on issuers, no `CA:TRUE` on the leaf,
   `pathLenConstraint`, validity windows at the verification time, and name
   constraints. The trust anchor validity is not checked.
8. If a certificate in the path has an EKU extension, it must include
   `codeSigning` (`1.3.6.1.5.5.7.3.3`). A certificate with no EKU extension is accepted.
9. The leaf must have a DNS SAN that matches `endpoint_hostname`. This is the DC pin.
10. Verify the signature over the payload bytes with the leaf key. The algorithm
    is ECDSA P-256 with SHA-256. The signature is ASN.1 DER (`Signature`).

A libdd-rc panic is recorded as `Panic:<function>` (see `FINDINGS.md`).
Setup errors are `Setup:RootRejected` and `Setup:Hostname`.

Revocation: libdd-rc passes no CRL. The vectors do not test CRLs.

Clock: verifiers must take the clock as an input. The default is
`verification_time_unix` (2026-12-01T00:00:00Z). A case can set its own
`verification_time_unix`.

## Case format

`vectors.json` keeps its first format. Paths are relative to this folder. Each case has:
- `certs`: untrusted DER files.
- `envelope`: `cert_id_hex`, `signature_b64` and `detached_signature_proto_b64`.
- `expected`: `accept` or `reject`.
- `libdd_rc_error`: the libdd-rc error kind.

Each file in `groups/` has `group`, `description`, `mode`, an optional `source`,
`defaults` (`trusted_roots`, `endpoint_hostname`, `verification_time_unix`) and
`cases`. Each case has:
- `certs` (paths) and `certs_b64` (base64 DER), in this order.
- Optional `trusted_roots` (paths) or `trusted_roots_b64`. They replace the default roots.
- Optional `endpoint_hostname` and `verification_time_unix`.
- One payload: `payload_file`, `payload_b64`, or `payload_repeat`
  (`{"byte_hex": "61", "count": 65537}` means 65537 bytes of 0x61).
- `detached_signature_b64`: the envelope bytes that the verifier receives.
- `expected` and `libdd_rc_error`.
- Optional `profiles`: `{"mobile-p256": {"expected": "reject", "error": "ChainVerify:Unsupported", "rule_code_informative": true}}`.
  With `rule_code_informative`, only `expected` (the verdict) is normative.
- Informative fields, for example `wycheproof_result`, `limbo_expected_result`,
  `fuzz_mutation` and `found_with`.

Each test must map the verifier error to `libdd_rc_error`. The harness compares
error classes: all `Envelope:*` kinds are one class, and all `Setup*` kinds are
one class.

## Tools

`ci/rc-detached-vectors/` holds the tools:

| Binary | Use |
| --- | --- |
| `pki-gen` | Makes the core PKI and `vectors.json`. Do not run it: the core bytes are fixed. |
| `vector-check` | Runs every case through libdd-rc and fails if a result differs from `expected`. |
| `edge-gen` | Makes the `edge-*` groups. |
| `import-wycheproof` | Makes `wycheproof-ecdsa-p256.json` from a Wycheproof checkout. |
| `alg-gen` | Makes `alg-mixed.json`. It uses the `p256` crate for P-256 with SHA-384 and SHA-512, because rcgen and aws-lc-rs have no signer for them. |
| `profile-sync` | Writes the `profiles` field of every group case from the libdd-rc result and the profile rule. |
| `import-limbo` | Makes `limbo.json`, `limbo-chain.json` and `third_party/x509-limbo/DISAGREEMENTS.md`. |
| `adapter-libdd-rc` | The libdd-rc adapter (JSON lines). |
| `diff-run` | The differential harness (`corpus` and `fuzz` modes). |

`vector-check` uses a patched copy of `rustls-pki-types` (`vendor/`, see
`PATCH.md`). The patch fixes `UnixTime::now()` to the case verification time.
No other libdd-rc or webpki code changes. The build needs `protoc`, because
`rc-x509-proto` compiles the protobuf types.

```bash
cargo run --release --manifest-path ci/rc-detached-vectors/Cargo.toml --bin vector-check -- response-signing/rc-detached --quiet
```

The generators reuse the keys in `keys/`. The certificates and signatures change
on each run, because ECDSA signatures are random. `expected` always comes from
libdd-rc, so a new run stays correct.

```bash
cargo run --release --manifest-path ci/rc-detached-vectors/Cargo.toml --bin edge-gen -- response-signing/rc-detached
```

## Differential harness

An adapter is a program that reads one JSON object for each line on stdin and
writes one JSON object for each line on stdout, in the same order.

Input line (all byte fields are base64):

```json
{"id": "core/valid", "trusted_roots": ["..."], "certs": ["..."], "endpoint_hostname": "config.datadoghq.com", "verification_time_unix": 1796083200, "payload": "...", "detached_signature": "..."}
```

Output line:

```json
{"id": "core/valid", "verdict": "reject", "error": "ChainVerify:CertExpired", "detail": "free text"}
```

`error` is `null` when the verdict is `accept`. A rule with no libdd-rc
equivalent uses `Stricter:<name>`. A constructor error uses `Setup`.

Build the adapters. The native verifiers stay in `libdd-rc-mobile-spike`. The
adapter builds read their sources and do not change them.

```bash
export ANDROID_NATIVE_DIR=$HOME/go/src/github.com/DataDog/libdd-rc-mobile-spike/android-native
export IOS_NATIVE_DIR=$HOME/go/src/github.com/DataDog/libdd-rc-mobile-spike/ios-native
cargo build --release --manifest-path ci/rc-detached-vectors/Cargo.toml
"$ANDROID_NATIVE_DIR/gradlew" -p ci/rc-detached-vectors/adapters/android-native-jvm installDist
swift build -c release --package-path ci/rc-detached-vectors/adapters/ios-native-swift
```

Run the corpus through each adapter:

```bash
T=ci/rc-detached-vectors
AJ=$T/adapters/android-native-jvm/build/install/android-native-jvm-adapter/bin/android-native-jvm-adapter
IS=$T/adapters/ios-native-swift/.build/release/IOSNativeAdapter
$T/target/release/diff-run corpus response-signing/rc-detached \
  --adapter "libdd-rc=$T/target/release/adapter-libdd-rc" \
  --adapter "android-native=$AJ" --adapter "android-native-nopkix=$AJ --no-pkix" \
  --adapter "ios-native=$IS"
```

Compare a mobile verifier with the `mobile-p256` profile. An adapter without
`--profile` is compared with `libdd-rc`:

```bash
$T/target/release/diff-run corpus response-signing/rc-detached \
  --adapter "ios-native=$IS" --profile ios-native=mobile-p256
```

Fuzz. The mutations are structured: protobuf fields, DER nodes (length,
INTEGER value, tag, time, child removal and duplication), certificate fields
(validity, serial, basic constraints, keyUsage, EKU, SAN, name constraints,
unknown and duplicate extensions), the clock, the hostname and the certificate
set. The issuer re-signs a changed TBS, so most inputs reach the checks after
the certificate signature. A seed makes a run repeatable. `--save` adds one case
for each new disagreement signature to `groups/fuzz-regressions.json`. In fuzz
mode, the profile result comes from the same rule (`profile.rs`).

```bash
$T/target/release/diff-run fuzz response-signing/rc-detached --iterations 60000 --seed 1 \
  --adapter "android-native=$AJ" --adapter "ios-native=$IS" --save --report /tmp/fuzz.json
```

The Android adapter runs the Kotlin code on a desktop JVM. The JVM crypto
provider (SunEC) and the JVM PKIX provider are not the Android ones. A
difference that comes from the platform must be checked on a device.
