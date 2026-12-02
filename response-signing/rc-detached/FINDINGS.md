# Findings: libdd-rc and the native verifiers

Date: 2026-12-01. libdd-rc commit `15f78ce4`.

Native verifiers tested (in `libdd-rc-mobile-spike`, not changed). The tables below this list, except the algorithm policy table, are from these first builds:
- `android-native`: branch `leo.romanovsky/android-native-verifier-90bf91`, commit `febec9b`. It runs on a desktop JVM (OpenJDK 17), with the PKIX gate (default) and without it (`--no-pkix`).
- `ios-native`: branch `leo.romanovsky/ios-native-verifier-015807`, commit `c2e0c4f`. It runs on macOS with the public initializer (SecTrust gate on).

Runs:
- Corpus: 1266 cases (all groups except `fuzz-regressions`). The libdd-rc adapter gives 0 differences.
- Fuzz: 60000 inputs, seed 1. 95 disagreement signatures are saved in `groups/fuzz-regressions.json`.

| Verifier | Corpus verdict differences | Corpus error-class differences | Fuzz verdict differences (60000) |
| --- | ---: | ---: | ---: |
| android-native | 17 | 226 | 1854 |
| android-native (no PKIX) | 18 | 225 | 1266 |
| ios-native | 12 | 228 | 1281 |

Most error-class differences are a layer difference: libdd-rc loads a
certificate that the native parser rejects, so libdd-rc reports
`ChainVerify:CertMalformed` and the native verifier reports `MissingLeafCert`
or `ChainBuild`. The verdict is the same.

## libdd-rc defects

1. **Panic on a serial number longer than 20 bytes, or empty.**
   `rc_crypto::SerialNumber::new` asserts 1 to 20 bytes
   (`rc-crypto/src/certificate/serial_number.rs:80`).
   `UntrustedCert::from_der` calls it on untrusted bytes. A certificate with a
   21-byte serial (also a positive 20-byte value with the top bit set) panics
   the caller. Cases: `edge-integers/serial_20_bytes_value_21_bytes_der`,
   `serial_21_bytes`, `serial_32_bytes`, `serial_empty`, limbo
   `rfc5280::serial::too-long`.
2. **notAfter `99991231235959Z` cannot be loaded.** `rc_crypto::Validity`
   converts times to `jiff::Timestamp`, whose largest value is
   9999-12-30T22:00:00Z. RFC 5280 section 4.1.2.5 recommends
   `99991231235959Z` for "no well-defined expiration date". libdd-rc skips such
   a certificate (`MissingLeafCert` or `ChainBuild`). Cases:
   `edge-validity/validity_not_after_99991231235959z`,
   `validity_not_after_9999_12_30_220001`.
3. **A root without an AKI cannot be a trust anchor.** `Certificate::from_der`
   requires an AKI keyIdentifier on every certificate, also on a self-signed
   root. 415 of the selected limbo roots have no AKI.

## Native verifier accepts, libdd-rc rejects

| Input | libdd-rc | android-native | ios-native | Cases |
| --- | --- | --- | --- | --- |
| notBefore before 1970 (1950 UTCTime, 1949 and 1950 GeneralizedTime, 1969-12-31T23:59:59Z, year 0000) | `ChainVerify:CertMalformed` (webpki `BadDerTime`) | accept | accept | `edge-validity/validity_not_before_1950_utc` and 4 more |
| notAfter after 9999-12-30T22:00:00Z | `MissingLeafCert` / `ChainBuild` (defect 2) | accept | accept | `edge-validity/validity_not_after_99991231235959z` |
| Serial of 21 or more bytes, or empty | `Panic` (defect 1) | accept (empty: only without PKIX) | accept for 21 bytes, `MissingLeafCert` for longer or empty | `edge-integers/serial_21_bytes` |
| A critical CRL Distribution Points extension with a malformed value | `ChainVerify:CertMalformed` (`BadDer`) | accept without PKIX (it lists CRL DP as understood but does not parse it) | reject | `fuzz-regressions` signature `verdict|cert_tree|ChainVerify:CertMalformed|accept` |

## Native verifier rejects, libdd-rc accepts

| Input | android-native | ios-native |
| --- | --- | --- |
| Envelope with a repeated `cert_id` or `signature` (prost keeps the last value) | `Envelope` | accept |
| Envelope with an unknown group field (wire types 3 and 4) | `Envelope` | `Envelope` |
| Envelope larger than 4096 bytes (a large unknown field) | `Envelope` | accept |
| Leaf with two SKI extensions, `cert_id` = the first | `MissingLeafCert` | `MissingLeafCert` |
| Duplicate unknown extension | `MissingLeafCert` | `MissingLeafCert` |
| Trailing bytes or a bad encoding inside the SKI, AKI or keyUsage extension value | `MissingLeafCert` / `ChainBuild` | `MissingLeafCert` / `ChainBuild` |
| Leaf SPKI with a changed algorithm or curve OID, or a long-form length in it (libdd-rc uses only the key bits of the leaf) | `Signature` | `Stricter:platformTrust` |
| Wildcard DNS SAN `*.datadoghq.com` | `LeafNameMismatch` | `LeafNameMismatch` |
| Endpoint hostname with one trailing dot | accept | `Setup` |
| Trust anchor expired at the clock (`edge-validity/validity_clock_2_31_minus_1_short_anchor`) | accept | `Stricter:platformTrust` |
| Intermediate with keyUsage and no keyCertSign | `Stricter:ISSUER_KEY_USAGE` | `Stricter:platformTrust` |
| Inputs that the platform PKIX or SecTrust rejects (for example an empty name constraint, a constructed bit in a name attribute) | `Stricter:PLATFORM_PKIX` | `Stricter:platformTrust` |
| Wycheproof tc350 and tc479 (valid signatures where the x-coordinate of kG is at least n) | `Signature` (desktop JDK 17 SunEC; not checked on Android Conscrypt) | accept |

## Algorithm policy (`mobile-p256` profile, `alg-mixed` group)

`mobile-p256` differs from libdd-rc only in the certificate signature
algorithms: ECDSA P-256 with SHA-256 only (see the README). libdd-rc accepts
all 81 `alg-mixed` chains. 80 of them break the policy. The verdict is
normative; the error kind is informative.

Corpus run against `mobile-p256` (1442 cases), with the builds of 2026-12-01:

| Verifier (build) | Verdict differences | Details |
| --- | ---: | --- |
| android-native (`b13fad6`, PKIX gate on) | 9 | 0 in `alg-mixed`. 7 from the desktop JVM PKIX gate (`Stricter:PLATFORM_PKIX`, for example a duplicate SKI extension). 2 Wycheproof cases (tc350, tc479) from desktop JDK 17 SunEC. |
| android-native (`b13fad6`, no PKIX) | 2 | Only Wycheproof tc350 and tc479 (desktop JDK 17 SunEC). |
| ios-native (`e4415a2`) | 0 | |
| thin Rust reference, `--p256-only` | 2 | It rejects `fuzz-regressions/fuzz_086` and `fuzz_088` (a leaf whose SPKI algorithm OID is not EC P-256) with `ChainVerify:Unsupported`. The profile result is accept, because the leaf key type is not checked. |

The first corpus runs (android-native `febec9b`, ios-native `c2e0c4f`) used
adapter builds from before the P-256 policy changes. Those builds accepted the
ECDSA mixes (24 and 8 chains). The table above replaces those results.

## Error-class differences with the same verdict

- libdd-rc checks the signature length (more than 120 bytes) and an empty
  signature before `cert_id` and before the chain (`Envelope:*`). Both native
  verifiers report `Signature` (Android after the chain checks).
- A certificate that the native parser rejects and libdd-rc loads gives
  `MissingLeafCert` or `ChainBuild` in the native verifier and
  `ChainVerify:CertMalformed` (or another `ChainVerify` kind) in libdd-rc.
- Roots that libdd-rc loads, but a native constructor rejects (RSA roots in
  `limbo-chain`), give `Setup` in the native verifier.
