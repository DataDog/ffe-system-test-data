"""Certificate builder for the response-signing v1 chain and certificate cases.

The custom-transcript design generator had this code. generate-v1.py uses it for the
rule 8 cases that need their own certificates, and for the P-256 arithmetic and
DER helpers. The key labels and serial seeds are unchanged, so each certificate
has the same bytes as in the custom-transcript design corpus.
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
              not_before="2026-09-11T00:00:00", not_after="2036-09-08T03:18:08"):
    key = key or Key(label)
    name = utf8_name(common_name)
    extensions = [extension(BASIC_CONSTRAINTS, ca_basic_constraints(path_length), True),
                  extension(KEY_USAGE, CA_KEY_USAGE, True),
                  extension(SUBJECT_KEY_ID, octet(key.identifier)),
                  extension(AUTHORITY_KEY_ID, sequence(tlv(0x80, key.identifier)))]
    if purposes is not None:
        extensions.append(extension(EXTENDED_KEY_USAGE, eku_value(purposes)))
    return issue(label, key, name, key, name, not_before, not_after, extensions)


def make_ca(label, common_name, parent, not_before, not_after, path_length=0, purposes=None,
            key=None, basic=None, usage=CA_KEY_USAGE, extra=()):
    key = key or Key(label)
    basic = ca_basic_constraints(path_length) if basic is None else basic
    extensions = [extension(BASIC_CONSTRAINTS, basic, True), extension(KEY_USAGE, usage, True),
                  extension(SUBJECT_KEY_ID, octet(key.identifier)),
                  extension(AUTHORITY_KEY_ID, sequence(tlv(0x80, parent.key.identifier)))]
    if purposes is not None:
        extensions.append(extension(EXTENDED_KEY_USAGE, eku_value(purposes)))
    extensions.extend(extra)
    return issue(label, key, utf8_name(common_name), parent.key, parent.name, not_before, not_after, extensions)


def make_leaf(label, parent, not_before="2026-10-27T00:00:00", not_after="2026-10-30T00:00:00",
              purposes=(FFE_EKU,), key=None, basic=b"\x30\x00", usage=LEAF_KEY_USAGE,
              authority=None, issuer_name=None, extra=(), common_name="Synthetic Assignment Leaf"):
    key = key or Key(label)
    authority = parent.key.identifier if authority is None else authority
    extensions = [extension(BASIC_CONSTRAINTS, basic, True), extension(KEY_USAGE, usage, True),
                  extension(SUBJECT_KEY_ID, octet(key.identifier)),
                  extension(AUTHORITY_KEY_ID, sequence(tlv(0x80, authority)))]
    if purposes is not None:
        extensions.append(extension(EXTENDED_KEY_USAGE, eku_value(purposes)))
    extensions.extend(extra)
    return issue(label, key, utf8_name(common_name), parent.key, issuer_name or parent.name,
                 not_before, not_after, extensions)


SUPPLEMENT_NOW = timestamp("2026-10-30T04:00:00")


def small_root(prefix, name):
    """A root without key identifiers or path length, for the isolated supplements."""
    key = Key(prefix + "-root")
    subject = utf8_name(name)
    return issue(prefix + "-root", key, subject, key, subject, "2026-10-27T04:00:00", "2027-10-30T04:00:00",
                 [extension(BASIC_CONSTRAINTS, ca_basic_constraints(), True),
                  extension(KEY_USAGE, CA_KEY_USAGE, True)])


def small_ca(label, root, name, basic=None):
    basic = ca_basic_constraints(0) if basic is None else basic
    return issue(label, Key(label), utf8_name(name), root.key, root.name,
                 "2026-10-28T04:00:00", "2026-11-29T04:00:00",
                 [extension(BASIC_CONSTRAINTS, basic, True), extension(KEY_USAGE, CA_KEY_USAGE, True)])


def small_leaf(label, key, parent, name, basic=b"\x30\x00", extra=()):
    return issue(label, key, utf8_name(name), parent.key, parent.name,
                 "2026-10-29T04:00:00", "2026-11-01T04:00:00",
                 [extension(BASIC_CONSTRAINTS, basic, True), extension(KEY_USAGE, LEAF_KEY_USAGE, True),
                  extension(EXTENDED_KEY_USAGE, eku_value([FFE_EKU]))] + list(extra))
