# ffe-v1 reference verifier

`response_signing_certificates.py` is an unchanged copy of
`ci/response_signing_certificates.py` from DataDog/ffe-system-test-data#91
(branch `leo.romanovsky/response-signing-rfc9421`), commit
`fa686d99b68de0e68246fc16ab4cd7bfb81f4c69`.

SHA-256 of the copy: `4cffd95bb80bf1e1359084f2578628b79125b8780f80384019be6bcdd92eec65`.

Do not edit the copy. When #91 changes the chain rules, copy the new file, update
the commit and the hash here, and regenerate the ffe-v1 cases.

`run.py` adds two rules from `ci/verify-response-signing-v1-vectors.py` of the
same commit: the chain count (step 6) and the leaf signature (step 11). It also
adds the ffe-v1 serial rule (`certificate-serial`), which #91 does not have. It needs
Python 3 and the OpenSSL command line tool.
