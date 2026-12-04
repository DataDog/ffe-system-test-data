# feature-flags-v1 reference verifier

`run.py` imports `ci/response_signing_certificates.py` of this repository. The
RFC 9421 corpus verifier `ci/verify-response-signing-v1-vectors.py` uses the
same file, so the feature-flags-v1 cases and the corpus have one set of chain rules.

Before the RC certificate profile, this folder held a copy of that file from
DataDog/ffe-system-test-data#91 at commit
`fa686d99b68de0e68246fc16ab4cd7bfb81f4c69`. The RC profile changes the chain
rules, so the copy is removed. When the chain rules change, regenerate the
feature-flags-v1 cases.

`run.py` adds two rules from `ci/verify-response-signing-v1-vectors.py`: the
chain count (step 6) and the leaf signature (step 11). It also adds the feature-flags-v1
serial rule (`certificate-serial`). It needs Python 3 and the OpenSSL command
line tool.
