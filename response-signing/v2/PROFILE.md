# Response signing v2: an RFC 9421 profile (draft)

Status: draft for a prototype. Nothing in production uses v2.

v2 carries the v1 security properties in the standard format of
[RFC 9421 HTTP Message Signatures](https://www.rfc-editor.org/rfc/rfc9421).
The edge signs each assignment response. The signature also covers the request
that the SDK sent. The X.509 chain rules, the time rules and the client state
(high-water mark and leaf floor) do not change from v1.

## What changes from v1

| v1 | v2 |
| --- | --- |
| Custom binary transcript with `lp()` fields | RFC 9421 signature base (text lines) |
| Domain `datadog.feature-flags.precomputed-assignments.v1\0` | `tag="datadog.feature-flags.precomputed-assignments.v2"` |
| Request headers `x-datadog-feature-flags-signature-version`, `x-datadog-feature-flags-request-nonce`, capability `response-signing-v1` | Request header `Accept-Signature` (RFC 9421 section 5.1) with the nonce |
| Proof headers `signature`, `issued-at`, `expires-at`, `certificate-id` | `Signature-Input` and `Signature`, with `created`, `expires`, `keyid` and `nonce` |
| Signed header lists (`x-datadog-feature-flags-signed-headers`, `x-datadog-feature-flags-signed-response-headers`) | The covered component list in `Signature-Input`, checked by the verifier rules below |
| DER ECDSA signature | `ecdsa-p256-sha256`: raw `r \|\| s`, 64 bytes (RFC 9421 section 3.3.4) |
| `SHA256(request body)`, `SHA256(response body)` in the transcript | Digest headers, covered as components (see "Body digests") |

These headers do not change: `x-datadog-feature-flags-signing-certificate` (leaf
DER, standard base64), `x-datadog-feature-flags-signing-chain` (1 to 3
intermediates) and `x-datadog-feature-flags-minimum-leaf-not-before`.

## Request

An SDK that wants a signed response sends:

```
Accept-Signature: ffe=("@status" "content-type" "x-datadog-feature-flags-content-digest" "x-datadog-feature-flags-signing-certificate" "x-datadog-feature-flags-signing-chain" "@method";req "@authority";req "@path";req "@query";req "content-digest";req "dd-client-token";req);nonce="<nonce>";tag="datadog.feature-flags.precomputed-assignments.v2";alg="ecdsa-p256-sha256"
Content-Digest: sha-256=:<base64 SHA-256 of the request body>:
```

- The label is `ffe`. A response signature with another label is not a v2 proof.
- `<nonce>` is 32 lowercase hex digits from a CSPRNG (16 bytes). It is a new value for each request.
- The list in `Accept-Signature` is exactly the required set (rule 1), each component once, with no extra components. The edge adds the other components that rule 3 needs.
- `Accept-Signature` has exactly one member, label `ffe`. Its parameters are exactly `nonce`, `tag` and `alg`, each once, and all three are required. `tag` and `alg` have the profile values. Any other parameter, including `created`, `expires` and `keyid`, means the edge does not sign.
- The edge returns the response unsigned in two cases, and logs them differently:
  - `Accept-Signature` cannot be parsed as RFC 8941, or has no `ffe` member with the v2 `tag`. The request shows no v2 intent, so the v1 rules apply.
  - The `ffe` member has the v2 `tag`, but breaks another rule here: a bad nonce, `alg` or parameter, a duplicate component, a second `ffe` member, or a component outside the allowed set. This is a v2 `invalid_request`.
  In both cases a `required` SDK rejects the unsigned response.
- `x-use-cache` (a staging cache-bypass header) is deliberately unbound in v2, as in the v1 signed header lists. It is not in the allowed set. It does not change the response content.
- The edge never emits `x-datadog-feature-flags-minimum-leaf-not-before` in this prototype. It covers `dd-flag-selection-ignored` every time it emits it.
- The SDK sends `Content-Digest` over the exact request body bytes that it sends. The SDK does not compress the request body.

## Response

```
Signature-Input: ffe=("@status" "content-type" ... "dd-client-token";req);created=1796140000;expires=1796140300;nonce="<nonce>";keyid="<leaf SHA-256, 64 lowercase hex>";alg="ecdsa-p256-sha256";tag="datadog.feature-flags.precomputed-assignments.v2"
Signature: ffe=:<base64 of r || s>:
x-datadog-feature-flags-content-digest: sha-256=:<base64 SHA-256 of the decoded response body>:
x-datadog-feature-flags-signing-certificate: <leaf DER, base64>
x-datadog-feature-flags-signing-chain: <int[0]>,<int[1]>
```

`keyid` is the SHA-256 of the leaf DER, in lowercase hex. It replaces the v1
`certificate-id` header.

## Body digests

RFC 9530 `Content-Digest` is over the content as sent, after content coding
(gzip, br). iOS `URLSession`, Android OkHttp and browser `fetch` decode the
content before the SDK sees it. So the SDK cannot compute the RFC 9530 value of a
compressed response.

Both digest headers are an RFC 8941 Dictionary with exactly one member, `sha-256`.
Its value is a Byte Sequence of exactly 32 bytes, with no parameters. Any other
member or form causes a reject.

- **Response:** the edge sends `x-datadog-feature-flags-content-digest`. It has the
  RFC 9530 syntax (`sha-256=:...:`), but it is over the application bytes after
  content decoding. This is the same body rule as v1. The verifier computes the
  digest of the bytes it got, and compares it with the header before it builds
  the signature base.
- **Request:** the SDK sends a standard `Content-Digest`, because it does not
  compress the request body. The edge must check that `Content-Digest` matches
  the request body that it received. If it does not match, the edge must not
  sign. Without this check, a MITM could change the request body and keep the
  header, and the edge would sign a response for a different request.

## Verifier rules

The verifier builds the signature base from its own copy of the request and from
the response it received. It never uses a base that the server sends.

1. **Required set.** The required set is the component list in the "Request"
   section above. It is fixed by this profile. An SDK must send that full list in
   `Accept-Signature`, and the verifier rejects a configuration that sends less
   (`accept-signature`). `Signature-Input` label `ffe` must cover every component
   of the required set, in any order. The verifier checks against the profile
   list, not only against the list that it sent.
2. **Allowed set.** Every covered component must be in this list. Any other
   component causes a reject.
   - Request (`;req`): `@method`, `@authority`, `@path`, `@query`, `content-digest`,
     `dd-client-token`, `authorization`, `content-type`, `dd-application-id`,
     `dd-assignment-token`, `dd-service`, `x-rkyv`, `x-dd-feature-flags-capabilities`.
   - Response: `@status`, `content-type`, `x-datadog-feature-flags-content-digest`,
     `x-datadog-feature-flags-signing-certificate`, `x-datadog-feature-flags-signing-chain`,
     `x-datadog-feature-flags-minimum-leaf-not-before`, `dd-flag-selection-ignored`.
3. **Bind what you sent.** For each request header in the allowed set that the SDK
   sent, the signature must cover it with `;req`. A response that does not cover
   one causes a reject. This blocks a MITM that strips or adds a request header
   in flight. It also binds `dd-assignment-token` and `dd-service` (red-team gap D2).
4. **Bind what you act on.** The SDK acts on `dd-flag-selection-ignored` and
   `x-datadog-feature-flags-minimum-leaf-not-before` only when the signature covers
   them.
5. **Single values only.** A covered header that has more than one field line, or
   a value with a character outside printable ASCII (0x20 to 0x7E), causes a reject.
   The SDK rejects a comma in a covered request header that it set, except in
   `x-dd-feature-flags-capabilities`. The SDK also rejects a comma in a covered
   response header value, except in `x-datadog-feature-flags-signing-chain`. So a
   stack that joins two field lines into one value fails as `invalid-proof`, not
   as `invalid-signature`, on every platform.
   Some HTTP stacks (browser `fetch` `Headers`, iOS `HTTPURLResponse`) join
   repeated field lines with `, ` (or `,` for an iOS `URLRequest`) before the SDK
   sees them. So for cases with repeated field lines, in a request or a response,
   and for cases with a comma in a proof header (`Signature-Input`, `Signature`, a
   digest or the certificate), or `, ` in the chain (the chain separates its
   entries with `,` and no space), the corpus `sdk_reason` is normative and
   the rule code is informative. A verifier must reject these cases, but it can
   report a different rule code. A repeated `x-dd-feature-flags-capabilities`
   request line cannot be detected on every platform, because that value can hold
   commas. This is not a gap: the SDK sets that header itself, and a line that a
   MITM adds changes the value that the edge signs, so the signature fails.
6. **Parameters.** `alg` must be `ecdsa-p256-sha256`. `tag` must be
   `datadog.feature-flags.precomputed-assignments.v2`. `nonce` must equal the nonce
   that the SDK sent. `keyid` must equal the SHA-256 of the leaf DER. `created`
   and `expires` must be present. No other signature parameter is allowed, and an
   unknown one causes a reject. Each parameter appears at most once. The
   `Signature` member has no parameters. A component parameter other than `req`
   causes a reject. `;req` and `;req=?1` have the same parsed value (Boolean true),
   so both are accepted.
7. **One signature.** The response must have exactly one `Signature-Input` label
   `ffe` and one `Signature` label `ffe`. Other labels are ignored. A second `ffe`
   member causes a reject, in the same field line or in another one. RFC 8941
   keeps the last value of a duplicate key, so the SDK must use a parser that
   reports duplicate dictionary keys and duplicate parameter keys.
8. **Chain.** The v1 chain rules apply to the leaf and the intermediates, under the
   pinned root. They do not change.
9. **Time.** The v1 time rules apply, with `issued_at = created` and
   `expires_at = expires`: `created <= now + 30`, `now < expires`,
   `created < expires`, `expires - created <= 300`, and the certificate windows.
10. **Client state.** The v1 `issued-at` high-water mark and the leaf floor apply,
    with `created` in place of `issued-at`.
11. **Signature.** Verify `ecdsa-p256-sha256` over the signature base with the leaf
    key. A signature that is not 64 bytes causes a reject.
12. **Body.** The SDK parses the same bytes that it hashed, and only after all
    checks pass.

## Signer rules

The edge refuses to sign, and returns the response unsigned, when any of these is
true:

- `Content-Digest` is missing, malformed, or does not match the request body.
- `Accept-Signature` breaks a rule in the "Request" section.
- A request header that rule 3 needs has more than one field line, or a value that
  rule 5 rejects.

When a request breaks more than one rule, any refusal code is valid. Each corpus
signer case breaks exactly one rule.

## Signature base

The base follows RFC 9421 section 2.5. Example for a POST with no query:

```
"@status": 200
"content-type": application/json
"x-datadog-feature-flags-content-digest": sha-256=:X48E9qOokqqrvdts8nOJRJN3OWDUoyWxBf7kbu9DBPE=:
"x-datadog-feature-flags-signing-certificate": MIIB...
"x-datadog-feature-flags-signing-chain": MIIB...,MIIB...
"@method";req: POST
"@authority";req: preview.ff-cdn.datad0g.com
"@path";req: /precompute-assignments
"@query";req: ?
"content-digest";req: sha-256=:...:
"dd-client-token";req: pub...
"@signature-params": ("@status" "content-type" ...);created=...;expires=...;nonce="...";keyid="...";alg="ecdsa-p256-sha256";tag="datadog.feature-flags.precomputed-assignments.v2"
```

- `@authority` is lowercase. An IPv6 host is in brackets. A port is present only
  when it is not the default for the scheme. This is the v1 rule.
- `@path` keeps the request escaping. `@query` is `?` plus the raw query, and `?`
  alone when the query is empty or absent (RFC 9421 section 2.2.7). This differs
  from v1, which signs `lp("")` when the URL has no `?`.
- Header values are trimmed of leading and trailing whitespace (RFC 9421 section 2.1).
- The `@signature-params` line is the parsed `ffe` member serialized again
  (RFC 8941 section 4.1). It is not a copy of the raw `Signature-Input` bytes. So
  extra whitespace that RFC 8941 allows does not change the base.
- The SDK must not log the signature base, because it contains the client token
  and `authorization` in clear text.

## Threat coverage

The rows refer to the black-box red-team report of 2026-11-21.

| Attack | Blocked by |
| --- | --- |
| Body tampering (1a to 1c) | `x-datadog-feature-flags-content-digest` and rule 12 |
| Replay to another nonce (2a) | rule 6 (`nonce`) |
| Replay to another subject, env or token (2b to 2d) | `content-digest;req`, `dd-client-token;req`, the edge request-digest check |
| Replay to another app or host (2e) | `@authority;req`, `dd-application-id;req` with rule 3 |
| Old response (2f) | rule 9 |
| Strip proof or downgrade (3a, 3b) | `required` mode rejects a response without label `ffe` |
| Attacker chain or leaf (4a to 4e) | rule 8, and the chain headers are covered |
| Proof header tricks (5a) | rules 5 and 7 |
| Unbound request headers (5e, D2) | rule 3 |
| Unsigned response header (5f) | rule 4 |
| Signature from another product or version | rule 6 (`tag`, `alg`) |

Not changed by v2: local device control (9), the leaf lifetime and revocation
(D1), and the edge signing data that it got from a stale cache (D4).

## Open questions

- Is a Datadog header for the response digest acceptable, or must signed responses use `Content-Encoding: identity` so the standard `Content-Digest` works?
- Does the browser need `Accept-Signature` and `Signature-Input` in the CORS allow and expose lists? (Yes for a cross-origin page.)
- Do we keep a request capability (`response-signing-v2`) in `x-dd-feature-flags-capabilities` for edge routing, or is `Accept-Signature` enough?
