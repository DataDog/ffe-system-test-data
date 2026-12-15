#!/usr/bin/env python3
"""Independent reference verifier for FFE response signing v1 (RFC 9421 profile).

Sources: response-signing/v1/PROFILE.md, response-signing/v1/README.md,
RFC 9421 and RFC 8941. This script does not import or read the generator.
It has its own strict RFC 8941 parser and serializer, its own signature base
builder and its own verifier and signer rules. It imports
ci/response_signing_certificates.py only for the unchanged chain and certificate
rules (profile rule 8).

Usage:
    python3 ci/verify-response-signing-v1-vectors.py [--corpus FILE] [--signer-output FILE]
"""
import argparse
import base64
import collections
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "response-signing/v1/corpus.json"
CHAIN_MANIFEST = ROOT / "response-signing/chain/manifest.json"

_spec = importlib.util.spec_from_file_location("certificates", ROOT / "ci/response_signing_certificates.py")
certs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(certs)
Reject = certs.Reject

LABEL = "feature-flags"
TAG = "datadog.feature-flags.precomputed-assignments.v1"
ALG = "ecdsa-p256-sha256"
PROOF = "x-datadog-feature-flags-"
CERTIFICATE = PROOF + "signing-certificate"
CHAIN = PROOF + "signing-chain"
RESPONSE_DIGEST = PROOF + "content-digest"
SKIPPED = PROOF + "signing-skipped"
MINIMUM_LEAF = PROOF + "minimum-leaf-not-before"
SELECTION_IGNORED = "dd-flag-selection-ignored"
CAPABILITIES = "x-dd-feature-flags-capabilities"
ACT_ON = [SELECTION_IGNORED, MINIMUM_LEAF]

# Rule 2 allowed set, in the order of the PROFILE.md list.
REQUEST_DERIVED = ["@method", "@authority", "@path", "@query"]
REQUEST_HEADERS = ["content-digest", "dd-client-token", "authorization", "content-type", "dd-application-id",
                   "dd-assignment-token", "dd-service", "x-rkyv", CAPABILITIES]
REQUEST_ALLOWED = REQUEST_DERIVED + REQUEST_HEADERS
RESPONSE_ALLOWED = ["@status", "content-type", RESPONSE_DIGEST, CERTIFICATE, CHAIN, MINIMUM_LEAF, SELECTION_IGNORED]

# Rule 1: the fixed required set, from the PROFILE.md "Request" section.
PROFILE_REQUIRED = [("@status", False), ("content-type", False), (RESPONSE_DIGEST, False), (CERTIFICATE, False),
                    (CHAIN, False), ("@method", True), ("@authority", True), ("@path", True), ("@query", True),
                    ("content-digest", True), ("dd-client-token", True)]

P256_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
NONCE = re.compile(r"[0-9a-f]{32}")
KEYID = re.compile(r"[0-9a-f]{64}")
FLOOR = re.compile(r"0|[1-9][0-9]{0,15}")
MAX_REQUEST_BODY = 1024 * 1024
MAX_RESPONSE_BODY = 2 * 1024 * 1024

SDK_REASON = {
    **{code: "unsupported-request" for code in [
        "accept-signature", "request-digest", "duplicate-request-header", "request-header-not-ascii",
        "combined-semantic-header", "request-shape"]},
    **{code: "invalid-proof" for code in [
        "response-status", "signature-input-syntax", "signature-syntax", "duplicate-proof",
        "component-not-allowed", "component-duplicate", "required-component-missing",
        "request-header-not-covered", "parameter-alg", "parameter-tag", "parameter-nonce", "parameter-keyid",
        "parameter-created", "parameter-expires", "certificate-base64", "certificate-size", "chain-count",
        "chain-encoding", "covered-component-absent", "multiple-field-lines", "header-value-not-ascii",
        "parameter-unknown",
        "combined-response-header", "minimum-leaf-not-before-syntax",
        "response-digest-syntax", "signature-length", "signature-encoding", "signature-high-s"]},
    "missing-proof": "missing-proof",
    "response-too-large": "response-too-large",
    "response-time": "expired-proof",
    "response-digest": "invalid-signature",
    "signature-mismatch": "invalid-signature",
    # v1 chain and certificate codes (rule 8), with the v1 sdk_reason mapping.
    **{code: "invalid-certificate" for code in [
        "chain-link", "chain-name", "chain-root", "leaf-basic-constraints", "leaf-eku",
        "intermediate-basic-constraints", "intermediate-path-length", "intermediate-eku", "root-eku",
        "key-identifier", "critical-extension", "unsupported-constraint", "leaf-lifetime", "certificate-encoding",
        "name-constraints", "name-constraints-permitted", "leaf-san", "leaf-site-host", "certificate-serial"]},
    "certificate-time": "expired-proof",
}


def require(condition, reason):
    if not condition:
        raise Reject(reason)


# ---------------------------------------------------------------- strict RFC 8941

class SFError(Exception):
    pass


class Token(str):
    """An RFC 8941 token, kept apart from a string."""


class Item:
    def __init__(self, value, params):
        self.value, self.params = value, params  # params: list of (key, bare value)


class InnerList:
    def __init__(self, items, params):
        self.items, self.params = items, params


KEY_FIRST = set("abcdefghijklmnopqrstuvwxyz*")
KEY_CHARS = KEY_FIRST | set("0123456789_-.")
TCHAR = set("!#$%&'*+-.^_`|~0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")
ALPHA = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")
BASE64_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=")


class Parser:
    """RFC 8941 section 4.2. Differences: the parser records duplicate dictionary
    keys (all members are kept, in order) and fails on a duplicate parameter key."""

    def __init__(self, text):
        if not isinstance(text, str) or any(not 0x20 <= ord(ch) <= 0x7E and ch != "\t" for ch in text):
            raise SFError("non-ASCII input")
        self.s, self.i = text, 0

    def peek(self):
        return self.s[self.i] if self.i < len(self.s) else ""

    def take(self):
        ch = self.peek()
        if not ch:
            raise SFError("unexpected end")
        self.i += 1
        return ch

    def skip_sp(self):
        while self.peek() == " ":
            self.i += 1

    def skip_ows(self):
        while self.peek() in (" ", "\t") and self.peek():
            self.i += 1

    def top(self, method):
        self.skip_sp()
        value = method()
        self.skip_sp()
        if self.i != len(self.s):
            raise SFError("trailing characters")
        return value

    def dictionary(self):
        members = []
        while self.i < len(self.s):
            key = self.key()
            if self.peek() == "=":
                self.i += 1
                value = self.item_or_inner_list()
            else:
                value = Item(True, self.parameters())
            members.append((key, value))
            self.skip_ows()
            if self.i == len(self.s):
                return members
            if self.take() != ",":
                raise SFError("expected comma")
            self.skip_ows()
            if self.i == len(self.s):
                raise SFError("trailing comma")
        return members

    def item_or_inner_list(self):
        if self.peek() == "(":
            return self.inner_list()
        return self.item()

    def inner_list(self):
        if self.take() != "(":
            raise SFError("expected (")
        items = []
        while self.i < len(self.s):
            self.skip_sp()
            if self.peek() == ")":
                self.i += 1
                return InnerList(items, self.parameters())
            items.append(self.item())
            if self.peek() not in (" ", ")"):
                raise SFError("bad inner list separator")
        raise SFError("unterminated inner list")

    def item(self):
        value = self.bare_item()
        return Item(value, self.parameters())

    def parameters(self):
        params, seen = [], set()
        while self.peek() == ";":
            self.i += 1
            self.skip_sp()
            key = self.key()
            value = True
            if self.peek() == "=":
                self.i += 1
                value = self.bare_item()
            if key in seen:
                raise SFError("duplicate parameter key " + key)
            seen.add(key)
            params.append((key, value))
        return params

    def key(self):
        if self.peek() not in KEY_FIRST or not self.peek():
            raise SFError("bad key")
        start = self.i
        while self.peek() and self.peek() in KEY_CHARS:
            self.i += 1
        return self.s[start:self.i]

    def bare_item(self):
        ch = self.peek()
        if ch == "-" or ch.isdigit() and ch:
            return self.number()
        if ch == '"':
            return self.string()
        if ch == "*" or ch in ALPHA and ch:
            return self.token()
        if ch == ":":
            return self.byte_sequence()
        if ch == "?":
            return self.boolean()
        raise SFError("bad bare item")

    def number(self):
        sign = 1
        if self.peek() == "-":
            self.i += 1
            sign = -1
        if not self.peek().isdigit() or not self.peek():
            raise SFError("bad number")
        text, decimal = "", False
        while self.peek():
            ch = self.peek()
            if ch.isdigit():
                text += ch
            elif ch == "." and not decimal:
                if len(text) > 12:
                    raise SFError("decimal too long")
                text += ch
                decimal = True
            else:
                break
            self.i += 1
            if not decimal and len(text) > 15 or decimal and len(text) > 16:
                raise SFError("number too long")
        if not decimal:
            return sign * int(text)
        if text.endswith(".") or len(text.split(".")[1]) > 3:
            raise SFError("bad decimal")
        return sign * float(text)

    def string(self):
        self.take()
        out = []
        while True:
            ch = self.take()
            if ch == "\\":
                nxt = self.take()
                if nxt not in ('"', "\\"):
                    raise SFError("bad escape")
                out.append(nxt)
            elif ch == '"':
                return "".join(out)
            elif not 0x20 <= ord(ch) <= 0x7E:
                raise SFError("bad string character")
            else:
                out.append(ch)

    def token(self):
        start = self.i
        self.i += 1
        while self.peek() and (self.peek() in TCHAR or self.peek() in ":/"):
            self.i += 1
        return Token(self.s[start:self.i])

    def byte_sequence(self):
        self.take()
        end = self.s.find(":", self.i)
        if end < 0:
            raise SFError("unterminated byte sequence")
        text = self.s[self.i:end]
        self.i = end + 1
        if any(ch not in BASE64_CHARS for ch in text):
            raise SFError("bad base64 character")
        # PROFILE.md "Byte Sequences" (red-team F4): canonical base64 with padding only.
        # Missing padding and non-zero pad bits are a reject, unlike RFC 8941 4.2.7.
        if len(text) % 4:
            raise SFError("base64 padding")
        try:
            value = base64.b64decode(text, validate=True)
        except ValueError:
            raise SFError("bad base64")
        if base64.b64encode(value).decode() != text:
            raise SFError("base64 not canonical")
        return value

    def boolean(self):
        self.take()
        ch = self.take()
        if ch not in ("0", "1"):
            raise SFError("bad boolean")
        return ch == "1"


def _top(text, kind):
    parser = Parser(text)
    return parser.top(getattr(parser, kind))


def ser_bare(value):
    if value is True:
        return "?1"
    if value is False:
        return "?0"
    if isinstance(value, Token):
        return str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        text = ("%.3f" % value).rstrip("0")
        return text + "0" if text.endswith(".") else text
    if isinstance(value, str):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    if isinstance(value, bytes):
        return ":" + base64.b64encode(value).decode() + ":"
    raise SFError("cannot serialize")


def ser_params(params):
    return "".join(";" + key + ("" if value is True else "=" + ser_bare(value)) for key, value in params)


def ser_item(item):
    return ser_bare(item.value) + ser_params(item.params)


def ser_inner_list(inner):
    return "(" + " ".join(ser_item(item) for item in inner.items) + ")" + ser_params(inner.params)


# ---------------------------------------------------------------- HTTP helpers

def field_values(headers, name):
    """All field lines of `name` (case-insensitive), without leading and trailing OWS."""
    return [value.strip(" \t") for key, value in headers if key.lower() == name]


def printable(value):
    return all(0x20 <= ord(ch) <= 0x7E for ch in value)


def components(inner, reason):
    """Return [(name, is_request)] of an inner list of component identifiers."""
    result = []
    for item in inner.items:
        require(isinstance(item.value, str) and not isinstance(item.value, Token), reason)
        result.append((item.value, item.params))
    return result


def component_key(name, params, reason):
    """Validate one component against rule 2. Return (name, req)."""
    # SPEC: "Only the bare ;req parameter is allowed". The base is built from the
    # parsed value, so ";req=?1" is the same parsed value as ";req" and is accepted;
    # ";req=?0" and any other parameter are rejected.
    require(all(key == "req" and value is True for key, value in params), reason)
    req = bool(params)
    require(name in (REQUEST_ALLOWED if req else RESPONSE_ALLOWED), reason)
    return name, req


def parse_digest(value, reason):
    """`sha-256=:<32 bytes>:` as an RFC 8941 dictionary with exactly one member."""
    try:
        members = _top(value, "dictionary")
    except SFError:
        raise Reject(reason)
    require(len(members) == 1 and members[0][0] == "sha-256", reason)
    item = members[0][1]
    # PROFILE.md "Body digests": the sha-256 member has no parameters.
    require(isinstance(item, Item) and isinstance(item.value, bytes) and not item.params
            and len(item.value) == 32, reason)
    return item.value


def parse_accept_signature(headers, reason="accept-signature"):
    """Return (required components [(name, req)], nonce) from the request Accept-Signature."""
    lines = field_values(headers, "accept-signature")
    require(len(lines) == 1, reason)
    try:
        members = _top(lines[0], "dictionary")
    except SFError:
        raise Reject(reason)
    labelled = [value for key, value in members if key == LABEL]
    # PROFILE.md "Request": exactly one member, label `feature-flags`. Another label is a reject.
    require(len(members) == 1, reason)
    require(len(labelled) == 1 and isinstance(labelled[0], InnerList), reason)
    inner = labelled[0]
    required = [component_key(name, params, reason) for name, params in components(inner, reason)]
    # PROFILE.md "Request" and rule 1: exactly the required set, each component once.
    require(len(set(required)) == len(required), reason)
    require(set(required) == set(PROFILE_REQUIRED), reason)
    # Exactly the parameters nonce, tag and alg.
    require(sorted(key for key, _ in inner.params) == ["alg", "nonce", "tag"], reason)
    params = dict(inner.params)
    nonce = params.get("nonce")
    require(isinstance(nonce, str) and not isinstance(nonce, Token) and NONCE.fullmatch(nonce), reason)
    require(params.get("tag") == TAG and not isinstance(params.get("tag"), Token), reason)
    require(params.get("alg") == ALG and not isinstance(params.get("alg"), Token), reason)
    return required, nonce


def check_request_digest(request, reason="request-digest"):
    lines = field_values(request["headers"], "content-digest")
    require(len(lines) == 1, reason)
    digest = parse_digest(lines[0], reason)
    require(digest == hashlib.sha256(base64.b64decode(request["body_base64"])).digest(), reason)


def derived_value(name, request, response):
    if name == "@status":
        return "%03d" % response["status"]
    url = urlsplit(request["url"])
    if name == "@method":
        return request["method"]
    if name == "@authority":
        host = url.hostname.lower()
        authority = "[" + host + "]" if ":" in host else host
        default = {"https": 443, "http": 80}.get(url.scheme.lower())
        if url.port is not None and url.port != default:
            authority += ":%d" % url.port
        return authority
    if name == "@path":
        return url.path or "/"
    if name == "@query":
        return "?" + url.query
    raise AssertionError(name)


def ffe_members(lines, reason):
    """Parse each field line. Return every `feature-flags` member value, in order."""
    found = []
    for line in lines:
        try:
            members = _top(line, "dictionary")
        except SFError:
            raise Reject(reason)
        # SPEC: a duplicate key of another label is ignored, like the label itself (rule 7).
        found += [value for key, value in members if key == LABEL]
    return found


# ---------------------------------------------------------------- verifier

def has_repeated_lines(headers):
    names = [name.lower() for name, _ in headers]
    return len(names) != len(set(names))


def joined(headers, separator):
    """Headers as a joining stack shows them: one value per name, with leading and
    trailing SP and HTAB trimmed. iOS URLRequest joins request lines with ",";
    HTTPURLResponse and browser fetch join response lines with ", "."""
    result = {}
    for name, value in headers:
        key, value = name.lower(), value.strip(" \t")
        result[key] = result[key] + separator + value if key in result else value
    return [[name, value] for name, value in result.items()]


PROOF_HEADERS = ["signature-input", "signature", RESPONSE_DIGEST, CERTIFICATE, CHAIN]


def informative(case):
    """PROFILE.md rule 6 (1238228): cases whose rule code is informative."""
    request, response = case["request"]["headers"], case["response"]["headers"]
    if has_repeated_lines(request) or has_repeated_lines(response):
        return True
    # A single request value with "," can be two lines that iOS URLRequest joined.
    if any(name.lower() in REQUEST_HEADERS and name.lower() != CAPABILITIES and "," in value
           for name, value in request):
        return True
    # A comma in a proof header can be two response lines that a stack joined
    # (PROFILE.md 13a136c). The chain separates its entries with "," and no space,
    # so only ", " counts there.
    return any(name.lower() in PROOF_HEADERS and (", " if name.lower() == CHAIN else ",") in value
               for name, value in response)


def verify(request, response, now, anchor_der, site):
    """Verify as the SDK does. Return (signature base text, verified response headers)."""
    rheaders, sheaders = request["headers"], response["headers"]

    # Step 1: the SDK's own request. Its shape comes first.
    url = urlsplit(request["url"])
    require(request["method"] == "POST" and url.scheme.lower() == "https" and url.username is None
            and url.password is None and "#" not in request["url"] and url.hostname
            and len(base64.b64decode(request["body_base64"])) <= MAX_REQUEST_BODY, "request-shape")
    required, nonce = parse_accept_signature(rheaders)
    check_request_digest(request)
    for name in REQUEST_HEADERS:
        require(len(field_values(rheaders, name)) <= 1, "duplicate-request-header")
    for name in REQUEST_HEADERS:
        # SPEC: rule 5 is read on the field value after OWS removal (RFC 9110 5.5).
        require(all(printable(value) for value in field_values(rheaders, name)), "request-header-not-ascii")
    for name in REQUEST_HEADERS:
        if name != CAPABILITIES:
            require(not any("," in value for value in field_values(rheaders, name)), "combined-semantic-header")

    # The response body size, after step 1 and before the proof.
    require(len(base64.b64decode(response["body_base64"])) <= MAX_RESPONSE_BODY, "response-too-large")

    # Step 2.
    require(response["status"] == 200, "response-status")

    # Step 3: proof field syntax, presence and uniqueness.
    input_members = ffe_members(field_values(sheaders, "signature-input"), "signature-input-syntax")
    for member in input_members:
        require(isinstance(member, InnerList), "signature-input-syntax")
        components(member, "signature-input-syntax")
    signature_members = ffe_members(field_values(sheaders, "signature"), "signature-syntax")
    for member in signature_members:
        # Rule 6: the Signature member has no parameters.
        require(isinstance(member, Item) and isinstance(member.value, bytes) and not member.params,
                "signature-syntax")
    proof_lines = {name: field_values(sheaders, name) for name in (CERTIFICATE, CHAIN, RESPONSE_DIGEST)}
    # An empty proof header is absent.
    require(input_members and signature_members and all(any(lines) for lines in proof_lines.values()),
            "missing-proof")
    require(len(input_members) == 1 and len(signature_members) == 1, "duplicate-proof")
    require(all(len(lines) == 1 for lines in proof_lines.values()), "duplicate-proof")
    signature_input, signature = input_members[0], signature_members[0].value

    # Step 4: covered components.
    covered = [component_key(name, params, "component-not-allowed")
               for name, params in components(signature_input, "component-not-allowed")]
    require(len(set(covered)) == len(covered), "component-duplicate")
    for component in required:
        require(component in covered, "required-component-missing")
    for name in REQUEST_HEADERS:
        if field_values(rheaders, name):
            require((name, True) in covered, "request-header-not-covered")

    # Step 5: signature parameters (rule 6).
    params = dict(signature_input.params)

    def string_param(key):
        value = params.get(key)
        return value if isinstance(value, str) and not isinstance(value, Token) else None

    require(string_param("alg") == ALG, "parameter-alg")
    require(string_param("tag") == TAG, "parameter-tag")
    require(string_param("nonce") == nonce, "parameter-nonce")
    keyid = string_param("keyid")
    require(keyid is not None and KEYID.fullmatch(keyid), "parameter-keyid")
    for key in ("created", "expires"):
        value = params.get(key)
        require(isinstance(value, int) and not isinstance(value, bool) and value >= 0, "parameter-" + key)
    created, expires = params["created"], params["expires"]
    # Rule 6: no other signature parameter is allowed.
    require(set(params) <= {"alg", "tag", "nonce", "keyid", "created", "expires"}, "parameter-unknown")

    # Step 6: certificate and chain headers.
    leaf_der = certs.canonical_base64(proof_lines[CERTIFICATE][0], "certificate-base64", "certificate-size")
    entries = proof_lines[CHAIN][0].split(",")
    require(1 <= len(entries) <= certs.MAX_CHAIN, "chain-count")
    # SPEC: "the v1 chain header rules" are read as the v1 code: each entry is
    # canonical base64 without spaces, and an oversized entry is `certificate-size`.
    chain = [certs.canonical_base64(entry, "chain-encoding") for entry in entries]
    require(keyid == hashlib.sha256(leaf_der).hexdigest(), "parameter-keyid")

    # Step 7: component values.
    lines = []
    response_values = {}
    for name, req in covered:
        if name.startswith("@"):
            continue
        found = field_values(rheaders if req else sheaders, name)
        require(found, "covered-component-absent")
        if not req:
            response_values[name] = found
    for name, found in response_values.items():
        require(len(found) == 1, "multiple-field-lines")
    for name, found in response_values.items():
        require(printable(found[0]), "header-value-not-ascii")
    for name, found in response_values.items():
        # Rule 5 (PROFILE.md bd4ea68): a comma in a covered response value is a
        # reject, except in the chain header. A joined pair of field lines fails here.
        require(name == CHAIN or "," not in found[0], "combined-response-header")
    if MINIMUM_LEAF in response_values:
        # Rule 10: Unix seconds, 1 to 16 digits, no leading zero, at most 2^53 - 1.
        floor = response_values[MINIMUM_LEAF][0]
        require(FLOOR.fullmatch(floor) and int(floor) <= 2 ** 53 - 1, "minimum-leaf-not-before-syntax")
    for name, req in covered:
        if name.startswith("@"):
            value = derived_value(name, request, response)
        else:
            value = field_values(rheaders if req else sheaders, name)[0]
        lines.append(ser_bare(name) + (";req" if req else "") + ": " + value)
    lines.append('"@signature-params": ' + ser_inner_list(signature_input))
    base = "\n".join(lines)

    # Step 8: proof time (rule 9).
    require(created <= now + 30 and now < expires and created < expires and expires - created <= 300,
            "response-time")

    # Step 9: v1 chain rules (rule 8).
    leaf = certs.validate_chain(anchor_der, chain, leaf_der, now, created, expires, site)
    certs.check_serials(leaf["path"])

    # Step 10: response body digest.
    digest = parse_digest(proof_lines[RESPONSE_DIGEST][0], "response-digest-syntax")
    body = base64.b64decode(response["body_base64"])
    require(digest == hashlib.sha256(body).digest(), "response-digest")

    # Step 11: signature (rule 11).
    require(len(signature) == 64, "signature-length")
    r, s = int.from_bytes(signature[:32], "big"), int.from_bytes(signature[32:], "big")
    require(1 <= r < P256_N and 1 <= s < P256_N, "signature-encoding")
    # Rule 11 (red-team F5): low-s only.
    require(s <= P256_N // 2, "signature-high-s")
    require(certs.verify_signature(leaf["spki"], base.encode("ascii"), ecdsa_der(r, s)), "signature-mismatch")

    # Rule 4: act only on covered act-on headers.
    verified = {name: response_values[name][0] for name in ACT_ON if name in response_values}
    return base, verified


def der_integer(value):
    raw = value.to_bytes((value.bit_length() + 8) // 8, "big")
    return b"\x02" + bytes([len(raw)]) + raw


def ecdsa_der(r, s):
    content = der_integer(r) + der_integer(s)
    return b"\x30" + bytes([len(content)]) + content


# ---------------------------------------------------------------- signer rules

CREDENTIAL_KEYS = {"version", "generation", "private_key_pkcs8_der_base64", "certificate_der_base64",
                   "intermediates_der_base64"}


def signer_decision(case, anchor_der):
    """Return None when the signer must sign, else the refusal rule code."""
    request, now = case["request"], case["now"]
    headers = request["headers"]
    # PROFILE.md "Request": a request with no v1 intent is returned unsigned, with no
    # skip header, whatever else it breaks, so that check comes first. Then the signer
    # table order: the request digest before Accept-Signature.
    # A second Content-Digest line is read as malformed (`request-digest`), as for the verifier.
    try:
        require(not no_v1_intent(headers), "accept-signature")
        check_request_digest(request)
        required, _ = parse_accept_signature(headers)
        for name in REQUEST_HEADERS:
            require(len(field_values(headers, name)) <= 1, "duplicate-request-header")
        for name in REQUEST_HEADERS:
            # PROFILE.md "Signer rules": a value that rule 5 rejects.
            for value in field_values(headers, name):
                require(printable(value) and (name == CAPABILITIES or "," not in value), "request-header-value")
        for name, req in required:
            require(not req or name.startswith("@") or field_values(headers, name), "component-absent")
        credential = case["credential"]
        require(isinstance(credential, dict) and set(credential) == CREDENTIAL_KEYS, "credential")
        require(credential["version"] == 1, "credential")
        require(isinstance(credential["generation"], str) and 0 < len(credential["generation"]) <= 128,
                "credential")
        intermediates = credential["intermediates_der_base64"]
        require(isinstance(intermediates, list) and 1 <= len(intermediates) <= certs.MAX_CHAIN, "credential")
        try:
            chain = [certs.canonical_base64(item, "credential") for item in intermediates]
            leaf_der = certs.canonical_base64(credential["certificate_der_base64"], "credential")
            key = base64.b64decode(credential["private_key_pkcs8_der_base64"], validate=True)
            leaf = certs.parse_certificate(leaf_der)
            expires = min(now + 300, leaf["not_after"])
            require(now < expires, "credential")
            leaf = certs.validate_chain(anchor_der, chain, leaf_der, now, now, expires, case["site"])
            certs.check_serials(leaf["path"])
        except (Reject, ValueError, TypeError):
            raise Reject("credential")
        require(certs.public_from_private(key) == leaf["spki"], "key-mismatch")
    except Reject as rejection:
        return rejection.reason
    return None


def no_v1_intent(headers):
    """PROFILE.md "Request": Accept-Signature cannot be parsed as RFC 8941, or has no
    `feature-flags` member with the v1 tag. The request then shows no v1 intent."""
    for line in field_values(headers, "accept-signature"):
        try:
            members = _top(line, "dictionary")
        except SFError:
            return True
        for key, value in members:
            if key == LABEL and isinstance(value, InnerList) and dict(value.params).get("tag") == TAG:
                return False
    return True


def skip_reason(case, decision):
    """PROFILE.md "Skip reason": the expected `x-datadog-feature-flags-signing-skipped` value."""
    if decision is None or (decision == "accept-signature" and no_v1_intent(case["request"]["headers"])):
        return None
    if decision == "request-digest":
        if not field_values(case["request"]["headers"], "content-digest"):
            return "request_digest_missing"
        return "request_digest_mismatch"
    if decision in ("credential", "key-mismatch"):
        return "signing_unavailable"
    return "invalid_request"


def has_ffe_signature(response):
    for name in ("signature-input", "signature"):
        for line in field_values(response.get("headers", []), name):
            try:
                members = _top(line, "dictionary")
            except SFError:
                return True  # An unparsable proof line is not a clean refusal.
            if any(key == LABEL for key, _ in members):
                return True
    return False


# ---------------------------------------------------------------- runner

def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--corpus", type=Path, default=CORPUS)
    parser.add_argument("--signer-output", type=Path)
    args = parser.parse_args()

    corpus = json.loads(args.corpus.read_bytes())
    default_now = corpus.get("now")
    if default_now is None:
        default_now = json.loads(CHAIN_MANIFEST.read_bytes())["now"]
    default_anchor = base64.b64decode(corpus["anchor_der_base64"])
    failures = []
    groups = collections.Counter()

    def fail(case_id, detail):
        failures.append(f"FAIL {case_id}: {detail}")

    for case in corpus.get("cases", []):
        cid = case["id"]
        groups[case.get("group", "?")] += 1
        anchor = base64.b64decode(case["anchor_der_base64"]) if "anchor_der_base64" in case else default_anchor
        now = case.get("now", default_now)
        try:
            (base, verified), reason = verify(case["request"], case["response"], now, anchor, case["site"]), None
        except Reject as rejection:
            base, verified, reason = None, None, rejection.reason
        accepted = reason is None
        if accepted != case["expected_accept"]:
            expected = "accept" if case["expected_accept"] else "reject " + str(case.get("rejection_reason"))
            fail(cid, f"expected {expected}, got {'accept' if accepted else 'reject ' + reason}")
            continue
        if accepted:
            if base != case.get("signature_base"):
                expected = (case.get("signature_base") or "").split("\n")
                got = base.split("\n")
                diff = next((i for i in range(max(len(got), len(expected)))
                             if i >= len(got) or i >= len(expected) or got[i] != expected[i]), None)
                fail(cid, f"signature base differs at line {diff}: expected "
                          f"{expected[diff] if diff is not None and diff < len(expected) else None!r}, got "
                          f"{got[diff] if diff is not None and diff < len(got) else None!r}")
            if has_repeated_lines(case["request"]["headers"]) or has_repeated_lines(case["response"]["headers"]):
                # A joining stack must accept an accepted case too.
                try:
                    verify(dict(case["request"], headers=joined(case["request"]["headers"], ",")),
                           dict(case["response"], headers=joined(case["response"]["headers"], ", ")), now, anchor, case["site"])
                except Reject as rejection:
                    fail(cid, f"rejected with joined field lines: {rejection.reason}")
            if verified != case.get("verified_response_headers"):
                fail(cid, f"verified_response_headers: expected {case.get('verified_response_headers')}, "
                          f"got {verified}")
        else:
            if reason != case.get("rejection_reason"):
                fail(cid, f"expected rejection_reason {case.get('rejection_reason')}, got {reason}")
            expected_sdk = SDK_REASON.get(case.get("rejection_reason"))
            if case.get("sdk_reason") != expected_sdk:
                fail(cid, f"sdk_reason {case.get('sdk_reason')} does not match the README table "
                          f"({expected_sdk}) for {case.get('rejection_reason')}")
            # PROFILE.md rule 6: with repeated field lines, sdk_reason is normative.
            # Verify again as a stack that joins repeated lines with ", " does.
            repeated = informative(case)
            if repeated != bool(case.get("rule_code_informative")):
                fail(cid, f"rule_code_informative must be {repeated}")
            if case.get("platform_dependent") and not repeated:
                fail(cid, "platform_dependent case must have rule_code_informative")
            if repeated:
                try:
                    verify(dict(case["request"], headers=joined(case["request"]["headers"], ",")),
                           dict(case["response"], headers=joined(case["response"]["headers"], ", ")), now, anchor, case["site"])
                    fail(cid, "accepted after joining repeated field lines")
                except Reject as rejection:
                    # A platform-dependent case must reject on both stacks, with any reason.
                    if not case.get("platform_dependent") and \
                            SDK_REASON.get(rejection.reason) != case.get("sdk_reason"):
                        fail(cid, f"joined field lines give {rejection.reason} "
                                  f"({SDK_REASON.get(rejection.reason)}), not sdk_reason {case.get('sdk_reason')}")

    signing = corpus.get("signing_cases", [])
    must_sign = {}
    for case in signing:
        cid = case["id"]
        anchor = base64.b64decode(case["anchor_der_base64"]) if "anchor_der_base64" in case else default_anchor
        case = dict(case, now=case.get("now", default_now))
        decision = signer_decision(case, anchor)
        must_sign[cid] = (decision is None, case, anchor)
        if (decision is None) != case["expected_signing"]:
            fail(cid, f"expected signing={case['expected_signing']}, signer rules give "
                      f"{'sign' if decision is None else 'refuse ' + decision}")
        elif decision is not None and decision != case.get("refusal_reason"):
            fail(cid, f"expected refusal_reason {case.get('refusal_reason')}, got {decision}")
        if decision == "accept-signature" and case.get("no_v1_intent") != no_v1_intent(case["request"]["headers"]):
            fail(cid, f"no_v1_intent must be {no_v1_intent(case['request']['headers'])}")
        if case.get("skip_reason") != skip_reason(case, decision):
            fail(cid, f"skip_reason must be {skip_reason(case, decision)}")
        if case["expected_signing"]:
            example = case.get("example_response")
            if example is None:
                fail(cid, "must-sign case has no example_response")
            else:
                try:
                    verify(case["request"], example, case["now"], anchor, case["site"])
                except Reject as rejection:
                    fail(cid, f"example_response rejected: {rejection.reason}")
        elif "example_response" in case and case["example_response"] is not None:
            fail(cid, "must-refuse case has an example_response")

    signer_checked = 0
    if args.signer_output:
        output = json.loads(args.signer_output.read_bytes())
        for cid, response in output.items():
            if cid not in must_sign:
                fail(cid, "signer output names an unknown signer case")
                continue
            signer_checked += 1
            sign, case, anchor = must_sign[cid]
            label = cid + " (signer output)"
            if sign:
                if response is None:
                    fail(label, "signer refused a must-sign case")
                    continue
                try:
                    verify(case["request"], response, case["now"], anchor, case["site"])
                except Reject as rejection:
                    fail(label, f"signed response rejected: {rejection.reason}")
                    continue
                origin = case["origin_response"]
                if base64.b64decode(response["body_base64"]) != base64.b64decode(origin["body_base64"]):
                    fail(label, "signed body differs from origin_response body")
            elif response is not None and has_ffe_signature(response):
                fail(label, "must-refuse case has a feature-flags signature")
            elif response is not None:
                skipped = field_values(response.get("headers", []), SKIPPED)
                expected = case.get("skip_reason")
                if skipped != ([expected] if expected else []):
                    fail(label, f"{SKIPPED} is {skipped}, expected {expected}")

    chain_problems, chain_count = certs.chain_failures(CHAIN_MANIFEST.parent)
    failures += chain_problems
    for line in failures:
        print(line)
    group_text = ", ".join(f"{name} {count}" for name, count in sorted(groups.items()))
    extra = f", {signer_checked} signer outputs" if args.signer_output else ""
    print(f"v1 independent verifier: {sum(groups.values())} response cases ({group_text}), "
          f"{len(signing)} signer cases{extra}, {chain_count} chain cases, {len(failures)} failures")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
