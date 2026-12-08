# Response signing conformance fixtures

These fixtures define shared inputs and expected results for the assignment
response signer and the client verifiers. Consumers pin an exact repository
revision and run their native implementation against these bytes. The files are
test data. Clients do not fetch them when they evaluate flags or verify a response.

The protocol, response signing v1, is an FFE profile of RFC 9421 HTTP Message
Signatures. It replaces an earlier, unreleased custom-transcript design, whose
files are removed. The applicable cases of that design are ported to `v1/`.

## Suites

| Path | Coverage | Consumers |
| --- | --- | --- |
| `v1/PROFILE.md` | The normative profile: request, response, verifier rules, chain and certificate rules, signer rules, skip reason, CORS and client state. | Signers and verifiers |
| `v1/corpus.json` | 264 response cases: 59 accepted and 205 rejected. 67 signer cases. See `v1/README.md`. | Verifiers consume `cases`. Signers consume `signing_cases`. |
| `chain/` | Generated RC-profile test-CA credentials and roots for chain building, root rotation, leaf and root EKU, and root path length. Also the real us1.staging DC intermediate. See `chain/README.md`. | Signers and verifiers |
| `rc-detached/` | The Remote Config detached-signature contract of libdd-rc: 1442 cases. `rc-detached/feature-flags-v1/` has 1152 chain-only cases for the FFE client chain verifier (profile `feature-flags-v1`), with expected results from `ci/feature-flags-v1-reference/run.py`. See `rc-detached/README.md`. | Mobile and RC verifiers, the RC FFE signer |

## Synthetic credentials

All certificates, identities, tokens and private keys in this suite are synthetic
test material. The included private keys are public, so that signer
implementations can be tested. These keys and certificates must never be trusted
or provisioned outside tests. The suite contains no production or staging
credentials and no customer responses. The one exception is the public staging
intermediate certificate in `chain/`, which has no private key.

## Validation and regeneration

```sh
python3 response-signing/generate-v1.py --check
python3 ci/verify-response-signing-v1-vectors.py
python3 ci/validate-response-signing-v1.py
python3 -m unittest discover -s ci -p 'test_validate_response_signing_v1.py'
```

`.github/workflows/validate-response-signing-v1.yml` runs these commands.
