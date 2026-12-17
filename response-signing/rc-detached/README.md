# Remote Config chain fixtures

`feature-flags-v1/` has the chain-only cases for the X.509 chain verifier that
each FFE client ships with the RFC 9421 v1 protocol (`../v1/`). The chains have
the Remote Config (RC) certificate profile, and
[libdd-rc](https://github.com/DataDog/libdd-rc) gives their verdicts. See
[`feature-flags-v1/README.md`](feature-flags-v1/README.md).

These files are test data only. Never trust these keys or certificates outside
tests.

`third_party/` has the source and license of the Wycheproof and x509-limbo
test data that some cases use.
