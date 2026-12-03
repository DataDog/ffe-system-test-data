# Response signing certificate-chain credentials

These files test how a client verifier builds and checks a certificate chain
(PROFILE.md rule 8 in `../v1/`).
They are test data only. Never trust these keys or certificates outside tests.

Before this folder existed, the iOS, Android and browser SDKs each kept a copy of these
files. The copies were byte-identical. SDKs now take them from this folder at a pinned
commit, together with `../v1/`.

`manifest.json` records the SHA-256 of each file and the expected result. Each
rejected entry also has a `rejection_reason` rule code, the same codes as `../v1/`.
`ci/validate-response-signing-v1.py` checks the hashes and the credential shape.
`ci/verify-response-signing-v1-vectors.py` checks each expected result at the fixed
time `now` in `manifest.json` (2026-11-19T12:00:00Z).

## Credentials

`generate-chain.py` generates the credentials, the roots and `manifest.json` in
the RC certificate profile. Each chain has the RC shape: root, S1 (pathLen 1), A1
(pathLen 0, critical nameConstraints permitted `DNS:ff-cdn.datad0g.com`) and a leaf.
The leaf has no basicConstraints, a critical keyUsage digitalSignature, the EKU
codeSigning and the SAN `DNS:ff-cdn.datad0g.com`. The keys are synthetic keys of
`../v1_certificates.py`, derived from public labels. They are not the RC test chain
keys. A second run gives the same bytes.

Each credential JSON file holds the leaf private key (PKCS #8 DER), the leaf
certificate and `intermediates_der_base64`. Index 0 issued the leaf. Pin
`root-a.pem` or `root-b.pem` as the trust anchor. The manifest `site` is
`datad0g.com`, so the expected leaf SAN host is `ff-cdn.datad0g.com`.

| Credential | Chain | Anchor | Expected result |
| --- | --- | --- | --- |
| `two-intermediates.json` | root A, S1, A1, leaf (the RC shape) | `root-a.pem` | accept |
| `backup-root.json` | the same layout under root B | `root-b.pem` | accept |
| `rotated-lower-intermediate.json` | a new A1 under the same S1 | `root-a.pem` | accept |
| `one-intermediate.json` | root A, A1, leaf | `root-a.pem` | accept |
| `codesigning-leaf.json` | root A, A1, leaf with only `codeSigning` | `root-a.pem` | accept (codeSigning is the RC leaf EKU) |
| `other-product.json` | the leaf EKU is only the product B OID | `root-a.pem` | reject (`leaf-eku`) |
| `server-auth-leaf.json` | the leaf EKU is codeSigning and serverAuth | `root-a.pem` | reject (`leaf-eku`) |
| `request-host-leaf.json` | the leaf SAN is the request host `preview.ff-cdn.datad0g.com` | `root-a.pem` | reject (`leaf-site-host`) |
| `missing-upper-intermediate.json` | A1 only, without S1 | `root-a.pem` | reject (`chain-root`) |
| `unrelated-root.json` | a chain under a root that is not pinned | `root-a.pem` | reject (`chain-root`) |

Each leaf spans 72 hours and 30 seconds, at most 259500 seconds (72 hours and 5
minutes) as rule F16 requires. The leaves start one second apart, from
2026-11-18T04:20:22Z, as in the earlier credentials. So the leaf of
`rotated-lower-intermediate.json` (04:20:23) is newer than the leaf of
`two-intermediates.json` (04:20:22), and the pair tests the leaf floor
(`x-datadog-feature-flags-minimum-leaf-not-before`). The `root-eku-chain.json` leaf
starts at 2026-11-18T00:00:00Z. Tests must use
the fixed `now` in `manifest.json` (2026-11-19T12:00:00Z).

## Root rule variants

All root variants have the same root key and subject, so each one can anchor
`root-eku-chain.json` (root, A1, leaf). Each variant changes only one root rule.

| Root | Expected result |
| --- | --- |
| `root-eku-none.pem` | accept (no EKU) |
| `root-eku-ffe.pem` | reject (`root-eku`: the FFE OID without codeSigning) |
| `root-eku-any.pem` | reject (`root-eku`: `anyExtendedKeyUsage` without codeSigning) |
| `root-eku-codesigning-ffe.pem` | accept (the EKU has codeSigning) |
| `root-eku-codesigning.pem` | accept (an issuer EKU with codeSigning is accepted) |
| `root-eku-server-auth.pem` | reject (`root-eku`: an EKU without codeSigning) |
| `root-pathlen-0.pem` | reject (`root-path-length`: the path length is less than the number of intermediates) |

## Staging intermediate

`staging-us1-dc-intermediate.pem` is the real `us1.staging.dog` DC intermediate
(`CN=Datadog Customer Signing Intermediate CA - us1.staging.dog`). A test can check
that it chains to the pinned staging root
(`CN=Datadog Customer Signing Root CA - staging`, SHA-256
`0e469f3cecc9cd51fd64373879636540512d56e99eecd70361c78b98c47ea934`).

The leaf EKU is codeSigning only. The OID `1.3.6.1.4.1.99999.1.1` (the former FFE EKU
placeholder) appears only in the root variants, where an issuer EKU must also have
codeSigning.
