# Response signing conformance fixtures

These fixtures define shared inputs and expected results for the assignment
response signer and the client verifiers. Consumers pin an exact repository
revision and run their native implementation against these bytes. The files are
test data. Clients do not fetch them when they evaluate flags or verify a response.

The protocol is an FFE profile of RFC 9421 HTTP Message Signatures. Its public name
is v1. Its internal name is v1s. It replaces the earlier, unreleased
custom-transcript v1, whose files are removed. The applicable custom-transcript v1
cases are ported to `v1s/`.

## Suites

| Path | Coverage | Consumers |
| --- | --- | --- |
| `v1s/PROFILE.md` | The normative profile: request, response, verifier rules, chain and certificate rules, signer rules, skip reason, CORS and client state. | Signers and verifiers |
| `v1s/corpus.json` | 245 response cases: 56 accepted and 189 rejected. 65 signer cases. See `v1s/README.md`. | Verifiers consume `cases`. Signers consume `signing_cases`. |
| `chain/` | Static test-CA credentials and roots for chain building, root rotation, leaf and root EKU, and root path length. Also the real us1.staging DC intermediate. See `chain/README.md`. | Signers and verifiers |

## Synthetic credentials

All certificates, identities, tokens and private keys in this suite are synthetic
test material. The included private keys are public, so that signer
implementations can be tested. These keys and certificates must never be trusted
or provisioned outside tests. The suite contains no production or staging
credentials and no customer responses. The one exception is the public staging
intermediate certificate in `chain/`, which has no private key.

## Validation and regeneration

```sh
python3 response-signing/generate-v1s.py --check
python3 ci/verify-response-signing-v1s-vectors.py
python3 ci/validate-response-signing-v1s.py
python3 -m unittest discover -s ci -p 'test_validate_response_signing_v1s.py'
```

`.github/workflows/validate-response-signing-v1s.yml` runs these commands.
