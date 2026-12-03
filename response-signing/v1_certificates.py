"""Certificate builder for the response-signing v1 chain and certificate cases.

The custom-transcript design generator had this code. generate-v1.py uses it for the
rule 8 cases that need their own certificates, and for the P-256 arithmetic and
DER helpers. The key labels and serial seeds are those of the custom-transcript
design corpus. Each leaf EKU has codeSigning, and each certificate has an SKI,
and each leaf and intermediate an AKI, so the bytes differ from that corpus.
"""
import calendar
import hashlib
import hmac

# PLACEHOLDER: 1.3.6.1.4.1.99999 is not a Datadog-owned arc. Datadog must
# assign the production FFE assignment-signing EKU OID before release. Change it
# here only, then regenerate every fixture file.
FFE_EKU = "1.3.6.1.4.1.99999.1.1"
OTHER_PRODUCT_EKU = "1.3.6.1.4.1.99999.1.2"
ANY_EKU = "2.5.29.37.0"
CODE_SIGNING_EKU = "1.3.6.1.5.5.7.3.3"


# ---------------------------------------------------------------------------
# P-256 ECDSA (FIPS 186-4) with RFC 6979 nonces.

CURVE_P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
CURVE_A = CURVE_P - 3
CURVE_B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
CURVE_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
GENERATOR = (0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296,
             0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5)


def point_add(left, right):
    if left is None:
        return right
    if right is None:
        return left
    if left[0] == right[0] and (left[1] + right[1]) % CURVE_P == 0:
        return None
    if left == right:
        slope = (3 * left[0] * left[0] + CURVE_A) * pow(2 * left[1], -1, CURVE_P)
    else:
        slope = (right[1] - left[1]) * pow(right[0] - left[0], -1, CURVE_P)
    x = (slope * slope - left[0] - right[0]) % CURVE_P
    return x, (slope * (left[0] - x) - left[1]) % CURVE_P


def point_multiply(scalar, point):
    result = None
    while scalar:
        if scalar & 1:
            result = point_add(result, point)
        point = point_add(point, point)
        scalar >>= 1
    return result


def rfc6979_nonce(secret, digest_bytes):
    key_bytes = secret.to_bytes(32, "big")
    message = (int.from_bytes(digest_bytes, "big") % CURVE_N).to_bytes(32, "big")
    v, k = b"\x01" * 32, b"\x00" * 32
    k = hmac.new(k, v + b"\x00" + key_bytes + message, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    k = hmac.new(k, v + b"\x01" + key_bytes + message, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    while True:
        v = hmac.new(k, v, hashlib.sha256).digest()
        candidate = int.from_bytes(v, "big")
        if 1 <= candidate < CURVE_N:
            return candidate
        k = hmac.new(k, v + b"\x00", hashlib.sha256).digest()
        v = hmac.new(k, v, hashlib.sha256).digest()


def ecdsa_sign(secret, message, high_s=False):
    digest_bytes = hashlib.sha256(message).digest()
    e = int.from_bytes(digest_bytes, "big")
    nonce = rfc6979_nonce(secret, digest_bytes)
    r = point_multiply(nonce, GENERATOR)[0] % CURVE_N
    s = pow(nonce, -1, CURVE_N) * (e + r * secret) % CURVE_N
    assert r and s
    if s > CURVE_N // 2:
        s = CURVE_N - s
    if high_s:
        # The same signature with s replaced by n - s. ECDSA accepts both forms,
        # and the edge signer emits the high-S form about half of the time.
        s = CURVE_N - s
    return sequence(integer(r), integer(s))


def ecdsa_verify(public, message, signature):
    """Self-check only: the separate CI verifier uses OpenSSL instead."""
    fields = children(signature)
    r, s = (int.from_bytes(value[2:], "big") for value in fields)
    point = (int.from_bytes(public[1:33], "big"), int.from_bytes(public[33:], "big"))
    e = int.from_bytes(hashlib.sha256(message).digest(), "big")
    w = pow(s, -1, CURVE_N)
    total = point_add(point_multiply(e * w % CURVE_N, GENERATOR), point_multiply(r * w % CURVE_N, point))
    return total is not None and total[0] % CURVE_N == r


class Key:
    """Synthetic P-256 key derived from a fixed public label."""

    def __init__(self, label):
        seed = hashlib.sha256(b"ffe response-signing v1 synthetic key/" + label.encode()).digest()
        self.secret = int.from_bytes(seed, "big") % (CURVE_N - 1) + 1
        x, y = point_multiply(self.secret, GENERATOR)
        self.public = b"\x04" + x.to_bytes(32, "big") + y.to_bytes(32, "big")
        self.identifier = hashlib.sha1(self.public).digest()

    def sign(self, message, high_s=False):
        return ecdsa_sign(self.secret, message, high_s)

    def pkcs8(self):
        ec_private_key = sequence(integer(1), octet(self.secret.to_bytes(32, "big")),
                                  tlv(0xA1, bitstring(self.public)))
        return sequence(integer(0), sequence(oid("1.2.840.10045.2.1"), oid("1.2.840.10045.3.1.7")),
                        octet(ec_private_key))


# ---------------------------------------------------------------------------
# DER encoding.


def tlv(tag, content):
    size = len(content)
    if size < 128:
        length = bytes([size])
    else:
        raw = size.to_bytes((size.bit_length() + 7) // 8, "big")
        length = bytes([0x80 | len(raw)]) + raw
    return bytes([tag]) + length + content


def sequence(*items):
    return tlv(0x30, b"".join(items))


def integer(value):
    assert value >= 0
    raw = value.to_bytes(value.bit_length() // 8 + 1, "big")
    return tlv(0x02, raw)


def oid(dotted):
    parts = [int(part) for part in dotted.split(".")]
    body = bytearray([40 * parts[0] + parts[1]])
    for part in parts[2:]:
        chunk = [part & 0x7F]
        part >>= 7
        while part:
            chunk.append(0x80 | (part & 0x7F))
            part >>= 7
        body.extend(reversed(chunk))
    return tlv(0x06, bytes(body))


def octet(value):
    return tlv(0x04, value)


def bitstring(value):
    return tlv(0x03, b"\x00" + value)


def utf8_name(common_name):
    return sequence(tlv(0x31, sequence(oid("2.5.4.3"), tlv(0x0C, common_name.encode()))))


def der_time(text):
    seconds = timestamp(text)
    year = int(text[:4])
    compact = text.replace("-", "").replace(":", "").replace("T", "")
    if 1950 <= year < 2050:
        return tlv(0x17, (compact[2:] + "Z").encode()), seconds
    return tlv(0x18, (compact + "Z").encode()), seconds


def timestamp(text):
    return calendar.timegm((int(text[:4]), int(text[5:7]), int(text[8:10]),
                            int(text[11:13]), int(text[14:16]), int(text[17:19])))


def children(data):
    """Split one DER value into its raw child values (for generated input only)."""
    def bounds(offset):
        length = data[offset + 1]
        start = offset + 2
        if length & 0x80:
            count = length & 0x7F
            length = int.from_bytes(data[start:start + count], "big")
            start += count
        return start, start + length
    start, end = bounds(0)
    result = []
    while start < end:
        _, next_offset = bounds(start)
        result.append(data[start:next_offset])
        start = next_offset
    return result


# ---------------------------------------------------------------------------
# Certificates.

ALGORITHM = sequence(oid("1.2.840.10045.4.3.2"))
BASIC_CONSTRAINTS = oid("2.5.29.19")
KEY_USAGE = oid("2.5.29.15")
EXTENDED_KEY_USAGE = oid("2.5.29.37")
SUBJECT_KEY_ID = oid("2.5.29.14")
AUTHORITY_KEY_ID = oid("2.5.29.35")
LEAF_KEY_USAGE = b"\x03\x02\x07\x80"  # digitalSignature
CA_KEY_USAGE = b"\x03\x02\x01\x06"  # keyCertSign and cRLSign


def extension(identifier, value, critical=False):
    return sequence(identifier, b"\x01\x01\xff" if critical else b"", octet(value))


def ca_basic_constraints(path_length=None):
    return sequence(b"\x01\x01\xff", b"" if path_length is None else integer(path_length))


def eku_value(purposes):
    return sequence(*[oid(purpose) for purpose in purposes])


class Node:
    """One certificate with its subject key and encoded subject name."""

    def __init__(self, key, name, der, not_before, not_after):
        self.key, self.name, self.der = key, name, der
        self.not_before, self.not_after = not_before, not_after


def issue(label, subject_key, subject_name, issuer_key, issuer_name, not_before, not_after, extensions):
    serial_seed = bytearray(hashlib.sha256(b"serial/" + label.encode()).digest()[:16])
    serial_seed[0] = 0x40 | (serial_seed[0] & 0x3F)
    start, start_seconds = der_time(not_before)
    end, end_seconds = der_time(not_after)
    spki = sequence(sequence(oid("1.2.840.10045.2.1"), oid("1.2.840.10045.3.1.7")),
                    bitstring(subject_key.public))
    tbs = sequence(tlv(0xA0, integer(2)), integer(int.from_bytes(serial_seed, "big")), ALGORITHM,
                   issuer_name, sequence(start, end), subject_name, spki,
                   tlv(0xA3, sequence(*extensions)))
    der = sequence(tbs, ALGORITHM, bitstring(issuer_key.sign(tbs)))
    return Node(subject_key, subject_name, der, start_seconds, end_seconds)


def make_root(label, common_name, key=None, path_length=None, purposes=None,
              not_before="2026-09-11T00:00:00", not_after="2036-09-08T03:18:08", subject_id=True, authority=True):
    """subject_id and authority add the SKI and the AKI."""
    key = key or Key(label)
    name = utf8_name(common_name)
    extensions = [extension(BASIC_CONSTRAINTS, ca_basic_constraints(path_length), True),
                  extension(KEY_USAGE, CA_KEY_USAGE, True)]
    if subject_id:
        extensions.append(extension(SUBJECT_KEY_ID, octet(key.identifier)))
    if authority:
        extensions.append(extension(AUTHORITY_KEY_ID, sequence(tlv(0x80, key.identifier))))
    if purposes is not None:
        extensions.append(extension(EXTENDED_KEY_USAGE, eku_value(purposes)))
    return issue(label, key, name, key, name, not_before, not_after, extensions)


def make_ca(label, common_name, parent, not_before, not_after, path_length=0, purposes=None,
            key=None, basic=None, usage=CA_KEY_USAGE, extra=(), subject_id=None, authority=None):
    """subject_id and authority replace the SKI and the AKI keyIdentifier. b"" leaves the extension out."""
    key = key or Key(label)
    basic = ca_basic_constraints(path_length) if basic is None else basic
    subject_id = key.identifier if subject_id is None else subject_id
    authority = parent.key.identifier if authority is None else authority
    extensions = [extension(BASIC_CONSTRAINTS, basic, True), extension(KEY_USAGE, usage, True)]
    if subject_id:
        extensions.append(extension(SUBJECT_KEY_ID, octet(subject_id)))
    if authority:
        extensions.append(extension(AUTHORITY_KEY_ID, sequence(tlv(0x80, authority))))
    if purposes is not None:
        extensions.append(extension(EXTENDED_KEY_USAGE, eku_value(purposes)))
    extensions.extend(extra)
    return issue(label, key, utf8_name(common_name), parent.key, parent.name, not_before, not_after, extensions)


def site_san():
    """The leaf SAN DNS:ff-cdn.datad0g.com, not critical."""
    return extension(oid("2.5.29.17"), sequence(tlv(0x82, b"ff-cdn.datad0g.com")))


def make_leaf(label, parent, not_before="2026-10-27T00:00:00", not_after="2026-10-30T00:00:00",
              purposes=(CODE_SIGNING_EKU,), key=None, basic=b"\x30\x00", usage=LEAF_KEY_USAGE,
              authority=None, issuer_name=None, extra=(), common_name="Synthetic Assignment Leaf", san=True,
              subject_id=None):
    """A leaf in the v1 profile. san adds the SAN DNS:ff-cdn.datad0g.com (the RC site host).

    subject_id and authority replace the SKI and the AKI keyIdentifier. b"" leaves the extension out.
    """
    key = key or Key(label)
    authority = parent.key.identifier if authority is None else authority
    subject_id = key.identifier if subject_id is None else subject_id
    extensions = [extension(BASIC_CONSTRAINTS, basic, True), extension(KEY_USAGE, usage, True)]
    if subject_id:
        extensions.append(extension(SUBJECT_KEY_ID, octet(subject_id)))
    if authority:
        extensions.append(extension(AUTHORITY_KEY_ID, sequence(tlv(0x80, authority))))
    if purposes is not None:
        extensions.append(extension(EXTENDED_KEY_USAGE, eku_value(purposes)))
    if san:
        extensions.append(site_san())
    extensions.extend(extra)
    return issue(label, key, utf8_name(common_name), parent.key, issuer_name or parent.name,
                 not_before, not_after, extensions)


SUPPLEMENT_NOW = timestamp("2026-10-30T04:00:00")


def key_ids(key, issuer_key):
    """The SKI of key and the AKI keyIdentifier of issuer_key."""
    return [extension(SUBJECT_KEY_ID, octet(key.identifier)),
            extension(AUTHORITY_KEY_ID, sequence(tlv(0x80, issuer_key.identifier)))]


def small_root(prefix, name):
    """A root with an SKI, but without an AKI or a path length, for the isolated supplements."""
    key = Key(prefix + "-root")
    subject = utf8_name(name)
    return issue(prefix + "-root", key, subject, key, subject, "2026-10-27T04:00:00", "2027-10-30T04:00:00",
                 [extension(BASIC_CONSTRAINTS, ca_basic_constraints(), True),
                  extension(KEY_USAGE, CA_KEY_USAGE, True), extension(SUBJECT_KEY_ID, octet(key.identifier))])


def small_ca(label, root, name, basic=None):
    basic = ca_basic_constraints(0) if basic is None else basic
    key = Key(label)
    return issue(label, key, utf8_name(name), root.key, root.name,
                 "2026-10-28T04:00:00", "2026-11-29T04:00:00",
                 [extension(BASIC_CONSTRAINTS, basic, True), extension(KEY_USAGE, CA_KEY_USAGE, True)]
                 + key_ids(key, root.key))


def small_leaf(label, key, parent, name, basic=b"\x30\x00", extra=()):
    return issue(label, key, utf8_name(name), parent.key, parent.name,
                 "2026-10-29T04:00:00", "2026-11-01T04:00:00",
                 [extension(BASIC_CONSTRAINTS, basic, True), extension(KEY_USAGE, LEAF_KEY_USAGE, True),
                  extension(EXTENDED_KEY_USAGE, eku_value([CODE_SIGNING_EKU])), site_san()]
                 + key_ids(key, parent.key) + list(extra))


# ---------------------------------------------------------------------------
# RC certificate profile: root R1 -> S1 (pathLen 1) -> name-constrained A1
# (pathLen 0) -> leaf with SAN and EKU codeSigning. The shape follows the RC
# test chain. The keys are synthetic, as above. They are not the RC keys.

SUBJECT_ALT_NAME = oid("2.5.29.17")
NAME_CONSTRAINTS = oid("2.5.29.30")
RC_SITE = "datad0g.com"
RC_HOST = "ff-cdn." + RC_SITE


def rc_name(*attributes):
    """A name with one RDN for each (OID, text) pair, in order."""
    return sequence(*[tlv(0x31, sequence(oid(identifier), tlv(0x0C, text.encode())))
                      for identifier, text in attributes])


def dns_name(text):
    return tlv(0x82, text.encode())


def san_value(names):
    return sequence(*names)


def name_constraints_value(permitted=(), excluded=()):
    """permitted and excluded are lists of GeneralName DER values."""
    subtrees = b""
    if permitted:
        subtrees += tlv(0xA0, b"".join(sequence(name) for name in permitted))
    if excluded:
        subtrees += tlv(0xA1, b"".join(sequence(name) for name in excluded))
    return sequence(subtrees)


def rc_issue(label, subject_key, subject_name, issuer_key, issuer_name, not_before, not_after,
             extensions, serial_octets=20):
    """issue() with an RC-sized serial: 19 or 20 content octets, positive."""
    seed = bytearray(hashlib.sha256(b"rc serial/" + label.encode()).digest()[:serial_octets])
    seed[0] = 0x40 | (seed[0] & 0x3F)
    start, start_seconds = der_time(not_before)
    end, end_seconds = der_time(not_after)
    spki = sequence(sequence(oid("1.2.840.10045.2.1"), oid("1.2.840.10045.3.1.7")),
                    bitstring(subject_key.public))
    tbs = sequence(tlv(0xA0, integer(2)), integer(int.from_bytes(seed, "big")), ALGORITHM,
                   issuer_name, sequence(start, end), subject_name, spki,
                   tlv(0xA3, sequence(*extensions)))
    der = sequence(tbs, ALGORITHM, bitstring(issuer_key.sign(tbs)))
    return Node(subject_key, subject_name, der, start_seconds, end_seconds)


def make_rc_root(label="rc-root-r1", not_before="2026-09-11T00:00:00", not_after="2046-09-06T00:00:00",
                 extra=(), key=None, common_name="Synthetic Attestation Root R1", path_length=None, purposes=None):
    """Root R1: critical KU and BC (cA TRUE, no pathLen by default), SKI, no AKI."""
    key = key or Key(label)
    name = rc_name(("2.5.4.3", common_name), ("2.5.4.10", "Synthetic Test"), ("2.5.4.11", "Remote Config"))
    extensions = [extension(SUBJECT_KEY_ID, octet(key.identifier)),
                  extension(KEY_USAGE, CA_KEY_USAGE, True),
                  extension(BASIC_CONSTRAINTS, ca_basic_constraints(path_length), True)] + list(extra)
    if purposes is not None:
        extensions.append(extension(EXTENDED_KEY_USAGE, eku_value(purposes)))
    return rc_issue(label, key, name, key, name, not_before, not_after, extensions)


def make_rc_ca(label, common_name, parent, not_before, not_after, path_length, constraints=None,
               constraints_critical=True, purposes=None, extra=()):
    """S1 (constraints None) or A1 (constraints is a nameConstraints value)."""
    key = Key(label)
    extensions = [extension(BASIC_CONSTRAINTS, ca_basic_constraints(path_length), True),
                  extension(KEY_USAGE, CA_KEY_USAGE, True),
                  extension(SUBJECT_KEY_ID, octet(key.identifier)),
                  extension(AUTHORITY_KEY_ID, sequence(tlv(0x80, parent.key.identifier)))]
    if constraints is not None:
        extensions.append(extension(NAME_CONSTRAINTS, constraints, constraints_critical))
    if purposes is not None:
        extensions.append(extension(EXTENDED_KEY_USAGE, eku_value(purposes)))
    extensions.extend(extra)
    return rc_issue(label, key, rc_name(("2.5.4.3", common_name)), parent.key, parent.name,
                    not_before, not_after, extensions)


def make_rc_leaf(label, parent, not_before="2026-10-27T00:00:00", not_after="2026-10-30T00:00:00",
                 names=(RC_HOST,), san=None, san_critical=False, purposes=(CODE_SIGNING_EKU,),
                 basic=None, basic_critical=True, key=None, extra=()):
    """Leaf: critical KU digitalSignature, EKU, SKI, AKI, SAN. No basicConstraints by default.

    names gives the SAN dNSName entries. san replaces the whole SAN value. basic
    adds a critical basicConstraints value.
    """
    key = key or Key(label)
    extensions = [extension(KEY_USAGE, LEAF_KEY_USAGE, True)]
    if purposes is not None:
        extensions.append(extension(EXTENDED_KEY_USAGE, eku_value(purposes)))
    extensions += [extension(SUBJECT_KEY_ID, octet(key.identifier)),
                   extension(AUTHORITY_KEY_ID, sequence(tlv(0x80, parent.key.identifier)))]
    value = san if san is not None else (san_value([dns_name(name) for name in names]) if names else None)
    if value is not None:
        extensions.append(extension(SUBJECT_ALT_NAME, value, san_critical))
    if basic is not None:
        extensions.append(extension(BASIC_CONSTRAINTS, basic, basic_critical))
    extensions.extend(extra)
    return rc_issue(label, key, rc_name(("2.5.4.3", RC_HOST)), parent.key, parent.name,
                    not_before, not_after, extensions, serial_octets=19)


def make_rc_chain(prefix="rc", permitted=(RC_HOST,)):
    """The RC base chain: (root, s1, a1, leaf). Validity nests as in the RC chain."""
    root = make_rc_root(prefix + "-root-r1")
    s1 = make_rc_ca(prefix + "-s1", "Synthetic Attestation S1", root,
                    "2026-09-12T00:00:00", "2031-09-11T00:00:00", 1)
    a1 = make_rc_ca(prefix + "-a1", RC_HOST + " Synthetic Attestation A1", s1,
                    "2026-09-13T00:00:00", "2027-09-13T00:00:00", 0,
                    constraints=name_constraints_value([dns_name(name) for name in permitted]))
    leaf = make_rc_leaf(prefix + "-leaf", a1)
    return root, s1, a1, leaf



RC_NOW = timestamp("2026-10-28T00:00:00")


def rc_variants():
    """RC-profile chains for the v1-rc-profile cases.

    Returns name -> (description, root, [intermediates], leaf). Index 0 of the
    intermediates issued the leaf. Each entry changes one thing on the base
    chain. The reference verifier gives the expected result. The base root has an
    SKI and no AKI.
    """
    root, s1, a1, leaf = make_rc_chain()
    nc = name_constraints_value
    host = dns_name(RC_HOST)
    window = ("2026-09-13T00:00:00", "2027-09-13T00:00:00")
    upper = ("2026-09-12T00:00:00", "2031-09-11T00:00:00")
    a1_name = RC_HOST + " Synthetic Attestation A1"

    def a1_with(label, **options):
        return make_rc_ca(label, a1_name, s1, *window, 0, **options)

    out = {"rc_valid": ("The RC base chain: root R1, S1 (pathLen 1), A1 (pathLen 0, critical nameConstraints "
                        "permitted DNS:ff-cdn.datad0g.com), and a leaf with no basicConstraints, EKU codeSigning "
                        "and SAN DNS:ff-cdn.datad0g.com. Two intermediates.", root, [a1, s1], leaf)}

    def add(name, text, chain_root, intermediates, chain_leaf):
        out[name] = (text, chain_root, intermediates, chain_leaf)

    # Chain depth.
    a1_root = make_rc_ca("rc-a1-under-root", a1_name, root, *window, 0, constraints=nc([host]))
    add("rc_one_intermediate", "A1 directly under the root: one intermediate.", root, [a1_root],
        make_rc_leaf("rc-leaf-one", a1_root))
    s0 = make_rc_ca("rc-s0", "Synthetic Attestation S0", root, *upper, 2)
    s1_deep = make_rc_ca("rc-s1-deep", "Synthetic Attestation S1", s0, *upper, 1)
    a1_deep = make_rc_ca("rc-a1-deep", a1_name, s1_deep, *window, 0, constraints=nc([host]))
    add("rc_three_intermediates", "Three intermediates (A1, S1, S0): the most the chain header allows.", root,
        [a1_deep, s1_deep, s0], make_rc_leaf("rc-leaf-deep", a1_deep))
    s00 = make_rc_ca("rc-s00", "Synthetic Attestation S00", root, *upper, 3)
    s0_four = make_rc_ca("rc-s0-four", "Synthetic Attestation S0", s00, *upper, 2)
    s1_four = make_rc_ca("rc-s1-four", "Synthetic Attestation S1", s0_four, *upper, 1)
    a1_four = make_rc_ca("rc-a1-four", a1_name, s1_four, *window, 0, constraints=nc([host]))
    add("rc_four_intermediates", "Four intermediates: more than the chain header allows.", root,
        [a1_four, s1_four, s0_four, s00], make_rc_leaf("rc-leaf-four", a1_four))
    # nameConstraints on A1.
    for name, text, options in [
        ("rc_nc_not_critical", "The A1 nameConstraints is not critical (RFC 5280 section 4.2.1.10: CAs MUST mark it critical).",
         {"constraints": nc([host]), "constraints_critical": False}),
        ("rc_nc_excluded", "The A1 nameConstraints has permitted DNS:ff-cdn.datad0g.com and excluded "
         "DNS:preview.ff-cdn.datad0g.com.", {"constraints": nc([host], [dns_name("preview." + RC_HOST)])}),
        ("rc_nc_excluded_only", "The A1 nameConstraints has excluded subtrees only.",
         {"constraints": nc([], [dns_name("example.com")])}),
        ("rc_nc_ip_subtree", "The A1 permitted subtree is an iPAddress.", {"constraints": nc([tlv(0x87, bytes(8))])}),
        ("rc_nc_uri_subtree", "The A1 permitted subtree is a uniformResourceIdentifier.",
         {"constraints": nc([tlv(0x86, RC_HOST.encode())])}),
        ("rc_nc_empty", "The A1 nameConstraints is an empty SEQUENCE.", {"constraints": sequence()}),
        ("rc_nc_empty_dns", "The A1 permitted subtree is an empty dNSName.", {"constraints": nc([dns_name("")])}),
        ("rc_nc_leading_dot", "The A1 permitted subtree is DNS:.ff-cdn.datad0g.com (leading dot).",
         {"constraints": nc([dns_name("." + RC_HOST)])}),
        ("rc_nc_wildcard", "The A1 permitted subtree is DNS:*.datad0g.com.",
         {"constraints": nc([dns_name("*." + RC_SITE)])}),
        ("rc_nc_minimum", "The A1 permitted GeneralSubtree has an explicit minimum 0.",
         {"constraints": sequence(tlv(0xA0, sequence(host, tlv(0x80, b"\x00"))))}),
        ("rc_nc_maximum", "The A1 permitted GeneralSubtree has a maximum.",
         {"constraints": sequence(tlv(0xA0, sequence(host, tlv(0x81, b"\x01"))))}),
        ("rc_nc_parent_domain", "The A1 permitted subtree is DNS:datad0g.com. The leaf name is inside it.",
         {"constraints": nc([dns_name(RC_SITE)])}),
        ("rc_nc_two_permitted", "The A1 permitted subtrees are DNS:ff-cdn.datad0g.com and DNS:other.example.",
         {"constraints": nc([host, dns_name("other.example")])}),
        ("rc_nc_uppercase", "The A1 permitted subtree is DNS:FF-CDN.DATAD0G.COM (ASCII case-insensitive match).",
         {"constraints": nc([dns_name(RC_HOST.upper())])}),
        ("rc_nc_other_domain", "The A1 permitted subtree is DNS:ff-cdn.datadoghq.com. The leaf name is outside it.",
         {"constraints": nc([dns_name("ff-cdn.datadoghq.com")])}),
        ("rc_nc_label_suffix", "The A1 permitted subtree is DNS:cdn.datad0g.com. ff-cdn.datad0g.com ends with the "
         "text but not with a label boundary, so it is outside.", {"constraints": nc([dns_name("cdn." + RC_SITE)])}),
        ("rc_nc_absent", "A1 has no nameConstraints. The leaf SAN still equals the site host.", {}),
    ]:
        issuer = a1_with("rc-a1-" + name, **options)
        add(name, text, root, [issuer, s1], make_rc_leaf("rc-leaf-" + name, issuer))
    # nameConstraints on S1 too: every permitted subtree in the chain applies.
    for name, text, subtree in [
        ("rc_nc_s1_disjoint", "S1 permits DNS:other.example and A1 permits DNS:ff-cdn.datad0g.com. The leaf name is "
         "outside the S1 subtree.", "other.example"),
        ("rc_nc_s1_parent", "S1 permits DNS:datad0g.com and A1 permits DNS:ff-cdn.datad0g.com.", RC_SITE),
    ]:
        upper_ca = make_rc_ca("rc-s1-" + name, "Synthetic Attestation S1", root, *upper, 1,
                              constraints=nc([dns_name(subtree)]))
        lower_ca = make_rc_ca("rc-a1-" + name, a1_name, upper_ca, *window, 0, constraints=nc([host]))
        add(name, text, root, [lower_ca, upper_ca], make_rc_leaf("rc-leaf-" + name, lower_ca))
    # nameConstraints on the root and on the leaf.
    root_nc = make_rc_root("rc-root-nc", extra=[extension(NAME_CONSTRAINTS, nc([host]), True)])
    s1_r = make_rc_ca("rc-s1-root-nc", "Synthetic Attestation S1", root_nc, *upper, 1)
    a1_r = make_rc_ca("rc-a1-root-nc", a1_name, s1_r, *window, 0, constraints=nc([host]))
    add("rc_nc_on_root", "The pinned root has a critical nameConstraints.", root_nc, [a1_r, s1_r],
        make_rc_leaf("rc-leaf-root-nc", a1_r))
    add("rc_nc_on_leaf", "The leaf has a critical nameConstraints.", root, [a1, s1],
        make_rc_leaf("rc-leaf-nc", a1, extra=[extension(NAME_CONSTRAINTS, nc([host]), True)]))
    # Leaf SAN and the site host.
    for name, text, options in [
        ("rc_san_missing", "The leaf has no subjectAltName.", {"names": ()}),
        ("rc_san_request_host", "The leaf SAN is DNS:preview.ff-cdn.datad0g.com, the staging request host. It is "
         "inside the A1 subtree, but the expected host is ff-cdn. + site, not the request host.",
         {"names": ("preview." + RC_HOST,)}),
        ("rc_san_other_site", "The leaf SAN is DNS:ff-cdn.datadoghq.com, the host of another site.",
         {"names": ("ff-cdn.datadoghq.com",)}),
        ("rc_san_uppercase", "The leaf SAN is DNS:FF-CDN.DATAD0G.COM (ASCII case-insensitive match).",
         {"names": (RC_HOST.upper(),)}),
        ("rc_san_critical", "The leaf subjectAltName is critical.", {"san_critical": True}),
        ("rc_san_host_and_request_host", "The leaf SAN has DNS:ff-cdn.datad0g.com and "
         "DNS:preview.ff-cdn.datad0g.com. Both are inside the A1 subtree.",
         {"names": (RC_HOST, "preview." + RC_HOST)}),
        ("rc_san_host_and_outside", "The leaf SAN has DNS:ff-cdn.datad0g.com and DNS:other.example. "
         "other.example is outside the A1 subtree.", {"names": (RC_HOST, "other.example")}),
        ("rc_san_ip_entry", "The leaf SAN has DNS:ff-cdn.datad0g.com and an iPAddress.",
         {"san": san_value([host, tlv(0x87, bytes(4))])}),
        ("rc_san_uri_entry", "The leaf SAN has DNS:ff-cdn.datad0g.com and a URI.",
         {"san": san_value([host, tlv(0x86, b"https://ff-cdn.datad0g.com/")])}),
        ("rc_san_empty", "The leaf subjectAltName is an empty SEQUENCE.", {"san": sequence()}),
        ("rc_san_empty_dns", "The leaf SAN has DNS:ff-cdn.datad0g.com and an empty dNSName.",
         {"san": san_value([host, dns_name("")])}),
        ("rc_san_wildcard", "The leaf SAN is DNS:*.datad0g.com.", {"names": ("*." + RC_SITE,)}),
        ("rc_san_trailing_dot", "The leaf SAN is DNS:ff-cdn.datad0g.com. (trailing dot).",
         {"names": (RC_HOST + ".",)}),
    ]:
        add(name, text, root, [a1, s1], make_rc_leaf("rc-leaf-" + name, a1, **options))
    # The site host without nameConstraints in the chain.
    a1_free = a1_with("rc-a1-free")
    add("rc_san_request_host_no_nc", "No nameConstraints in the chain, and the leaf SAN is "
        "DNS:preview.ff-cdn.datad0g.com.", root, [a1_free, s1],
        make_rc_leaf("rc-leaf-free-preview", a1_free, names=("preview." + RC_HOST,)))
    # Leaf basicConstraints and EKU.
    for name, text, options in [
        ("rc_leaf_bc_critical", "The leaf has a critical basicConstraints with cA FALSE.", {"basic": sequence()}),
        ("rc_leaf_bc_not_critical", "The leaf has a basicConstraints with cA FALSE that is not critical.",
         {"basic": sequence(), "basic_critical": False}),
        ("rc_leaf_bc_ca", "The leaf basicConstraints has cA TRUE.", {"basic": ca_basic_constraints()}),
        ("rc_leaf_bc_path_length", "The leaf basicConstraints has cA FALSE (default) and a pathLen 0.",
         {"basic": sequence(integer(0))}),
        ("rc_leaf_eku_ffe", "The leaf EKU is the FFE OID only.", {"purposes": (FFE_EKU,)}),
        ("rc_leaf_eku_code_signing_and_ffe", "The leaf EKU is codeSigning and the FFE OID.",
         {"purposes": (CODE_SIGNING_EKU, FFE_EKU)}),
        ("rc_leaf_eku_code_signing_and_server_auth", "The leaf EKU is codeSigning and serverAuth. The leaf EKU "
         "contains codeSigning, and other OIDs are allowed.", {"purposes": (CODE_SIGNING_EKU, "1.3.6.1.5.5.7.3.1")}),
        ("rc_leaf_eku_server_auth", "The leaf EKU is serverAuth only.", {"purposes": ("1.3.6.1.5.5.7.3.1",)}),
        ("rc_leaf_eku_any", "The leaf EKU is codeSigning and anyExtendedKeyUsage.",
         {"purposes": (CODE_SIGNING_EKU, ANY_EKU)}),
        ("rc_leaf_eku_any_only", "The leaf EKU is anyExtendedKeyUsage only.", {"purposes": (ANY_EKU,)}),
        ("rc_leaf_eku_missing", "The leaf has no EKU.", {"purposes": None}),
    ]:
        add(name, text, root, [a1, s1], make_rc_leaf("rc-leaf-" + name, a1, **options))
    # Issuer EKU on A1.
    for name, text, purposes in [
        ("rc_issuer_eku_code_signing", "A1 has EKU codeSigning.", (CODE_SIGNING_EKU,)),
        ("rc_issuer_eku_ffe", "A1 has EKU FFE.", (FFE_EKU,)),
        ("rc_issuer_eku_any", "A1 has EKU anyExtendedKeyUsage.", (ANY_EKU,)),
        ("rc_issuer_eku_code_signing_and_ffe", "A1 has EKU codeSigning and FFE.", (CODE_SIGNING_EKU, FFE_EKU)),
        ("rc_issuer_eku_code_signing_and_any", "A1 has EKU codeSigning and anyExtendedKeyUsage.",
         (CODE_SIGNING_EKU, ANY_EKU)),
        ("rc_issuer_eku_server_auth", "A1 has EKU serverAuth only.", ("1.3.6.1.5.5.7.3.1",)),
    ]:
        issuer = a1_with("rc-a1-" + name, constraints=nc([host]), purposes=purposes)
        add(name, text, root, [issuer, s1], make_rc_leaf("rc-leaf-" + name, issuer))
    return out


if __name__ == "__main__":
    # `python3 v1_certificates.py rc-variants`: one JSON line for each RC-profile case (for v1-gen).
    import base64
    import json
    import sys
    assert sys.argv[1:] == ["rc-variants"], "usage: v1_certificates.py rc-variants"
    encode = lambda value: base64.b64encode(value).decode()
    for case_name, (text, chain_root, intermediates, chain_leaf) in rc_variants().items():
        print(json.dumps({"name": case_name, "description": text, "now": RC_NOW, "root_b64": encode(chain_root.der),
                          "intermediates_b64": [encode(item.der) for item in intermediates],
                          "leaf_b64": encode(chain_leaf.der)}))
