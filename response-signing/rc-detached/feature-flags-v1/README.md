# feature-flags-v1 chain-only cases

These cases test the X.509 chain verifier that each FFE client ships with the
RFC 9421 v1 protocol:
- Android `CertificateChainVerifier` (dd-sdk-android#4049).
- iOS `FlagsSigningCertificate.swift` (dd-sdk-ios#3357).
- Browser `verifyChain.ts` (openfeature-js-client#545).

**TEST ONLY.** Never trust these keys or certificates outside tests.

## Where the verdicts come from

libdd-rc is the source of every chain verdict. The chain rules are the "Chain
and certificate rules" section of `response-signing/v1/PROFILE.md`: what libdd-rc
main accepts, plus six SDK-only rules (ECDSA P-256 with SHA-256 only, a leaf
lifetime of at most 120 days and 5 minutes, at most 6 chain entries of at most
4096 bytes each, at least 1 chain entry, a leaf SAN entry that equals the site
host exactly, not a wildcard, and a strict DER certificate structure for every
chain entry, also one that is not on the path).

The `libdd-rc main` job of `.github/workflows/chain-conformance.yml` runs every
case through libdd-rc (`ci/conformance/libdd_rc_oracle.py`). It fails on any
difference from `expected.feature-flags-v1` that is not in
`ci/conformance/libdd-rc-known-differences.json`. When libdd-rc and a case
disagree, fix libdd-rc, or change the case to match libdd-rc. Do not add a
corpus-only rule. See `CONTRIBUTING.md`.

## Case format

Each file has `group`, `profile` (`feature-flags-v1`), `description`, `format`,
and `cases`. Each case has:
- `leaf_b64`: the leaf (base64 DER).
- `intermediates_b64`: the intermediates in order. Index 0 issued the leaf.
  Index `i + 1` issued index `i`.
- `root_b64`: the pinned root.
- `site`: the configured site (`datad0g.com`). The expected leaf SAN host is
  `ff-cdn.` + site.
- `now`, `created`, `expires`: Unix seconds. `created` and `expires` are the
  RFC 9421 signature parameters. Most cases use `created = expires = now`.
- Optional `leaf_signature`: `message_b64` and `signature_b64` (64 bytes, r || s).
  The verifier checks it with the leaf key after the chain, with the v1 rules:
  64 bytes, `1 <= r, s < n`, low-s only, then ECDSA P-256 SHA-256.
- `expected.feature-flags-v1`: `verdict` (`accept` or `reject`) and `rule_code`
  (the v1 reason code, `null` for accept). A client maps its own error to the
  rule code. The SDK reason of each rule code is in the table of
  `../../v1/README.md`. `chain-count` and `certificate-size` map to
  `invalid-proof`, also for a chain-only case; the other chain and certificate
  codes map to `invalid-certificate`, and `certificate-time` to `expired-proof`.
- Informative fields, for example `wycheproof_result`, `limbo_id`, `fuzz_mutation`.

## Groups

| Group | Cases | Accept | Reject | Content |
| --- | ---: | ---: | ---: | --- |
| `v1-rules` | 95 | 59 | 36 | The chain rules on the v1 base chain: leaf, intermediate and root rules (EKU, path length up to 255), policy, unknown and duplicate extensions, the 4096-byte limit, names, key identifiers (missing, mismatched, a leaf SKI that another certificate has, a root without AKI or SKI), 0 to 7 entries, their order, a root copy, unused entries and duplicate SKIs, and the time rules. |
| `v1-der` | 97 | 3 | 94 | DER length forms in the leaf TBS, the outer leaf and the intermediate extensions. |
| `v1-integers` | 63 | 32 | 31 | pathLenConstraint values 0 to 2^64+1, negative and non-minimal; leaf, intermediate and root serials; SKI and AKI lengths; AKI fields after the keyIdentifier. |
| `v1-validity` | 32 | 13 | 19 | Windows at 2^31, 2^32, 2049/2050 and 9998, malformed times, clocks at 0, 2^53/1000 and the 64-bit millisecond limit. |
| `v1-cert-ecdsa` | 11 | 2 | 9 | r and s edges in the intermediate signature on the leaf. |
| `v1-alg-mixed` | 17 | 1 | 16 | Each other signature algorithm once as the root and once as the intermediate. Only P-256 SHA-256 is accepted (SDK-only rule). |
| `v1-wycheproof-p1363` | 262 | 103 | 159 | Wycheproof ECDSA P-256 SHA-256 P1363 tests as leaf signatures. 70 tests that Wycheproof calls valid are rejects (`signature-high-s`), because v1 accepts only low-s leaf signatures. |
| `v1-limbo` | 4 | 0 | 4 | x509-limbo chains that reach a rule after the leaf checks. |
| `v1-fuzz-regressions` | 6 | 0 | 6 | Certificate mutations from fuzzing that an SDK verifier got wrong. |
| `v1-rc-profile` | 218 | 93 | 125 | The RC certificate profile on an RC-shaped chain (root R1, S1, name-constrained A1, leaf): chain depth, chain entries that are not on the path, name constraints (dNSName with wildcards, iPAddress, directoryName, URI and unsupported types, the field order, the constraints of the root and S1 on the intermediates below them), the leaf SAN and the site host, DNS name syntax, malformed SAN entries, forms that webpki accepts or does not read (encoded default values, unknown extension values, RDN order, a leaf copy, root extensions), the leaf pathLen, a SAN on a CA, the leaf basicConstraints and EKU, the issuer EKU, the value type and critical flag of each extension that webpki reads, a later same-SKI entry that webpki rejects, strict DER and time forms for each certificate, a time in an extension, and the 4096-byte limit for A1 and the root. |
| **Total** | **805** | **306** | **499** | |

The `v1-rc-profile` chains come from `rc_variants()` in
`response-signing/v1_certificates.py`. Their keys are synthetic keys derived from
public labels. The other groups are fixed files.

## Reference verifier

`ci/feature-flags-v1-reference/run.py` models the chain rules in Python
(`validate_chain` and `check_serials` of `ci/response_signing_certificates.py`,
which the RFC 9421 corpus verifier also uses), and gives the rule code of each
reject. CI checks that it agrees with every case:

```bash
python3 ci/feature-flags-v1-reference/run.py check
```

To regenerate the `v1-rc-profile` chains and then every expected value, run the
commands below, then the libdd-rc oracle (see `ci/conformance/README.md`). ECDSA
nonces are deterministic (RFC 6979), so a rerun writes the same bytes.

```bash
python3 response-signing/v1_certificates.py rc-profile response-signing/rc-detached/feature-flags-v1/v1-rc-profile.json
python3 ci/feature-flags-v1-reference/run.py write
```

The adapter mode reads one case for each line on stdin and writes
`{"id", "verdict", "rule_code"}` for each line:

```bash
python3 ci/feature-flags-v1-reference/run.py adapter < cases.jsonl
```
