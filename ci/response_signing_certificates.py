"""X.509 chain and certificate rules of FFE response signing (PROFILE.md rule 8).

The custom-transcript design verifier had these rules. v1 keeps them unchanged, so
the independent v1 verifier imports this module. It does not import the
generator. It has its own strict DER reader, certificate profile and chain rules.
The OpenSSL command line tool verifies each ECDSA signature and derives public
keys from private keys.
"""
import base64
import calendar
import datetime
import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess
import tempfile

ANY_EKU = "2.5.29.37.0"
CODE_SIGNING_EKU = "1.3.6.1.5.5.7.3.3"
# A leaf EKU and an intermediate EKU, when present, contain codeSigning, as
# libdd-rc and webpki `required_if_present(codeSigning)` check them. Other OIDs
# can be in it too. webpki does not check the EKU of a trust anchor, so the root
# keeps its own rule.
ROOT_EKUS = {CODE_SIGNING_EKU, ANY_EKU}
# The SKI and the AKI keyIdentifier have 16 to 64 bytes, as libdd-rc requires.
KEY_IDENTIFIER_SIZES = range(16, 65)
# webpki reads a pathLenConstraint as one octet.
MAX_PATH_LENGTH = 255
# The expected leaf SAN host for each site (PROFILE.md "Expected host"). The
# production entries wait for RC; a site with no entry fails closed.
SITE_HOSTS = {"datad0g.com": "ff-cdn.datad0g.com"}
# A DNS label in the preferred name syntax (RFC 5280 section 4.2.1.6, RFC 1034 and
# RFC 1123): 1 to 63 letters, digits and hyphens, no hyphen first or last.
DNS_LABEL = re.compile(r"[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?")
MAX_CERTIFICATE = 4096
MAX_BASE64 = 4 * -(-MAX_CERTIFICATE // 3)
MAX_SAFE_INTEGER = 2 ** 53 - 1
# jiff Timestamp::MAX (9999-12-30T22:00:00Z). libdd-rc rejects a later Validity time
# in every sent certificate (`InvalidDer::InvalidTimestamp`).
MAX_TIME = 253402207200
# F16: the leaf validity span is at most 120 days and 5 minutes. The limit was
# 72 hours; it is 120 days until the leaf rotator ships, so that one staging leaf
# lasts through that work.
MAX_LEAF_LIFETIME = 120 * 86400 + 300
# libdd-rc MAX_INTERMEDIATES: a built path has at most 6 intermediates. The chain
# header also has at most 6 entries (`chain-count`).
MAX_CHAIN = 6
FORBIDDEN_EXTENSIONS = {"2.5.29.33", "2.5.29.36", "2.5.29.54"}
# The signed certificate timestamp list (RFC 6962). webpki reads it and accepts it critical.
SCT_LIST = "1.3.6.1.4.1.11129.2.4.2"
# The extensions whose value libdd-rc reads (webpki and rc-crypto). It reads only
# the start of the AKI (see authority_key_identifier), so the AKI is not in it.
READ_EXTENSIONS = {"2.5.29.14", "2.5.29.15", "2.5.29.17", "2.5.29.19", "2.5.29.30", "2.5.29.31", "2.5.29.37",
                   SCT_LIST}
# The extensions that webpki accepts critical. A critical SKI or AKI is a reject.
UNDERSTOOD_EXTENSIONS = {"2.5.29.15", "2.5.29.17", "2.5.29.19", "2.5.29.30", "2.5.29.31", "2.5.29.37", SCT_LIST}


class Reject(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def require(condition, reason):
    if not condition:
        raise Reject(reason)


# ---------------------------------------------------------------- strict DER

class Node:
    def __init__(self, tag, content, items):
        self.tag, self.content, self.items = tag, content, items


def der(data, reason="certificate-encoding", times=True, minimal_integers=True, set_order=True):
    """Parse one complete strict-DER value. Raise Reject(reason) on any BER form.

    With `times` False, a UTCTime or GeneralizedTime is not checked: libdd-rc does not
    read the time form inside an extension or in the pinned root. With
    `minimal_integers` False, an INTEGER may have a redundant leading octet:
    libdd-rc (webpki and x509-parser) accepts that in the serial, in a name
    attribute and in an extension that it does not read. basicConstraints is read
    with the default, because webpki rejects a nonminimal pathLen. With
    `set_order` False, the items of a SET OF can be in any order: webpki does
    not check the order of the attributes in a name RDN."""
    budget = [512]

    def read(offset, limit, depth):
        require(depth <= 24 and budget[0] > 0 and offset + 2 <= limit, reason)
        budget[0] -= 1
        tag = data[offset]
        require(tag & 0x1F != 0x1F, reason)
        length = data[offset + 1]
        cursor = offset + 2
        if length & 0x80:
            count = length & 0x7F
            require(1 <= count <= 3 and cursor + count <= limit and data[cursor] != 0, reason)
            length = int.from_bytes(data[cursor:cursor + count], "big")
            cursor += count
            require(length >= 128, reason)
        end = cursor + length
        require(end <= limit, reason)
        content = data[cursor:end]
        if tag & 0x20:
            require(tag & 0xC0 or tag in (0x30, 0x31), reason)
            items, position, previous = [], cursor, None
            while position < end:
                child, following = read(position, end, depth + 1)
                raw = data[position:following]
                if tag == 0x31 and set_order:
                    require(previous is None or previous <= raw, reason)
                    previous = raw
                items.append(child)
                position = following
            return Node(tag, content, items), end
        if tag == 0x01:
            require(content in (b"\x00", b"\xff"), reason)
        elif tag == 0x02:
            require(content and (not minimal_integers or not (len(content) > 1 and (
                (content[0] == 0 and content[1] < 0x80) or (content[0] == 0xFF and content[1] >= 0x80)))), reason)
        elif tag == 0x03:
            require(content and content[0] <= 7 and (len(content) > 1 or content[0] == 0), reason)
            require(content[-1] & ((1 << content[0]) - 1) == 0, reason)
        elif tag == 0x05:
            require(not content, reason)
        elif tag == 0x06:
            require(content and content[-1] < 0x80, reason)
            require(all(byte != 0x80 or (i and content[i - 1] >= 0x80) for i, byte in enumerate(content)), reason)
        elif tag in (0x17, 0x18) and times:
            decode_time(tag, content, reason)
        return Node(tag, content, None), end

    require(isinstance(data, bytes) and data, reason)
    node, end = read(0, len(data), 0)
    require(end == len(data), reason)
    return node


def decode_time(tag, content, reason):
    text = content.decode("ascii", "replace")
    width = 2 if tag == 0x17 else 4
    require(re.fullmatch(r"[0-9]{%d}Z" % (width + 10), text), reason)
    year = int(text[:width])
    if width == 2:
        year += 1900 if year >= 50 else 2000
    # webpki rejects a time before 1970 (BadDerTime), so no time can be before the Unix epoch.
    require(year >= 1970, reason)
    fields = [int(text[width + i:width + i + 2]) for i in range(0, 10, 2)]
    try:
        moment = datetime.datetime(year, *fields, tzinfo=datetime.timezone.utc)
    except ValueError:
        raise Reject(reason)
    return calendar.timegm(moment.utctimetuple())


def oid_text(content):
    values, current = [], 0
    for byte in content:
        current = (current << 7) | (byte & 0x7F)
        if not byte & 0x80:
            values.append(current)
            current = 0
    first = min(values[0] // 40, 2)
    return ".".join(str(v) for v in [first, values[0] - 40 * first] + values[1:])


def encoded(node):
    """Re-encode a parsed node; strict DER makes this the original bytes."""
    content = node.content
    size = len(content)
    length = bytes([size]) if size < 128 else bytes([0x80 | ((size.bit_length() + 7) // 8)]) + \
        size.to_bytes((size.bit_length() + 7) // 8, "big")
    return bytes([node.tag]) + length + content


# ---------------------------------------------------------------- certificates

P256_SPKI_ALGORITHM = bytes.fromhex("301306072a8648ce3d020106082a8648ce3d030107")
ECDSA_SHA256 = bytes.fromhex("300a06082a8648ce3d040302")


def parse_certificate(data, anchor=False):
    """With `anchor`, the validity is not checked: webpki does not check the validity
    of a trust anchor."""
    require(0 < len(data) <= MAX_CERTIFICATE, "certificate-size")
    root = der(data, times=not anchor, minimal_integers=False, set_order=False)
    bad = "certificate-encoding"
    require(root.tag == 0x30 and len(root.items) == 3, bad)
    tbs, algorithm, signature = root.items
    require(tbs.tag == 0x30 and len(tbs.items) == 8, bad)
    version, serial, inner_algorithm, issuer, validity, subject, spki, extensions = tbs.items
    require(encoded(version) == b"\xa0\x03\x02\x01\x02" and serial.tag == 0x02, bad)
    require(encoded(algorithm) == ECDSA_SHA256 and encoded(inner_algorithm) == ECDSA_SHA256, bad)
    require(signature.tag == 0x03 and signature.content[:1] == b"\x00", bad)
    for name in (issuer, subject):
        require(name.tag == 0x30, bad)
        for rdn in name.items:
            require(rdn.tag == 0x31 and rdn.items, bad)
            for attribute in rdn.items:
                require(attribute.tag == 0x30 and len(attribute.items) == 2 and attribute.items[0].tag == 0x06, bad)
    require(validity.tag == 0x30 and len(validity.items) == 2, bad)
    if anchor:
        times = [None, None]
    else:
        times = [decode_time(item.tag, item.content, bad) for item in validity.items
                 if item.tag in (0x17, 0x18)]
        require(len(times) == 2 and times[0] <= times[1] <= MAX_SAFE_INTEGER, bad)
    require(spki.tag == 0x30 and len(spki.items) == 2 and encoded(spki.items[0]) == P256_SPKI_ALGORITHM, bad)
    point = spki.items[1].content
    require(spki.items[1].tag == 0x03 and len(point) == 66 and point[:2] == b"\x00\x04", bad)
    require(extensions.tag == 0xA3 and len(extensions.items) == 1 and extensions.items[0].tag == 0x30, bad)
    parsed = []
    for item in extensions.items[0].items:
        require(item.tag == 0x30 and len(item.items) in (2, 3) and item.items[0].tag == 0x06, bad)
        critical = False
        if len(item.items) == 3:
            # webpki accepts an encoded critical FALSE, which DER leaves out.
            require(item.items[1].tag == 0x01, bad)
            critical = item.items[1].content == b"\xff"
        require(item.items[-1].tag == 0x04, bad)
        parsed.append((oid_text(item.items[0].content), critical, item.items[-1].content))
    return {"der": data, "tbs": encoded(tbs), "signature": signature.content[1:],
            "issuer": encoded(issuer), "subject": encoded(subject), "spki": encoded(spki),
            "not_before": times[0], "not_after": times[1], "extensions": parsed}


def valid_dns_name(raw, constraint=False):
    """A dNSName as webpki reads it: at most 253 ASCII bytes, labels of 1 to 63
    letters, digits, hyphens and `_`, no hyphen first or last, and a last label
    that is not only digits. So an empty label, a trailing dot, a space and a
    byte above 0x7F are rejects.

    A leaf SAN entry can start with a `*` label, followed by at least two labels.
    A nameConstraints subtree (`constraint`) cannot, but it can be empty (every
    name) or start with a dot (the names below it).
    """
    if not (len(raw) <= 253 and raw.isascii()):
        return False
    text = raw.decode("ascii")
    minimum = 1
    if constraint:
        if text == "":
            return True
        text = text[1:] if text.startswith(".") else text
    elif text.startswith("*."):
        text, minimum = text[2:], 2
    labels = text.split(".")
    if len(labels) < minimum or all(character in "0123456789" for character in labels[-1]):
        return False
    return all(DNS_LABEL.fullmatch(label) for label in labels)


def general_name(node, reason):
    """A GeneralName as webpki reads it: (type, value). webpki reads the content of
    a dNSName (in ASCII lowercase, not checked) and of an iPAddress only. An
    unknown tag is a reject (`reason`), as in webpki (`BadDer`)."""
    if node.tag == 0x82:
        return "dns", bytes(byte + 32 if 65 <= byte <= 90 else byte for byte in node.content).decode("utf-8", "replace")
    if node.tag == 0x87:
        return "ip", node.content
    if node.tag == 0xA4:
        return "directory", None
    if node.tag == 0x86:
        return "uri", None
    # otherName, rfc822Name, x400Address, ediPartyName and registeredID.
    require(node.tag in (0xA0, 0x81, 0xA3, 0xA5, 0x88), reason)
    return "unsupported", node.tag & 0x1F


def name_constraints(value):
    """(permitted, excluded) GeneralName subtrees of a nameConstraints, as webpki reads it.

    `[0]` at most once and first, `[1]` at most once, and nothing else. Each
    part is None when it is absent. Each GeneralSubtree has a base and no
    minimum or maximum. A dNSName base has the subtree syntax of valid_dns_name.
    webpki does not read inside an otherName or a directoryName base, so an INTEGER
    there can have a redundant leading octet and a SET OF can be in any order.
    """
    node = der(value, minimal_integers=False, set_order=False)
    parts = list(node.items or [])

    def subtrees(tag):
        if not parts or parts[0].tag != tag:
            return None
        names = []
        for subtree in parts.pop(0).items or []:
            require(subtree.tag == 0x30 and subtree.items is not None and len(subtree.items) == 1,
                    "name-constraints")
            base = subtree.items[0]
            name = general_name(base, "name-constraints")
            if name[0] == "dns":
                require(valid_dns_name(base.content, constraint=True), "name-constraints")
            names.append(name)
        return names

    permitted = subtrees(0xA0)
    excluded = subtrees(0xA1)
    require(node.tag == 0x30 and not parts, "name-constraints")
    return permitted, excluded


def subject_alt_names(value):
    """The valid dNSName entries of the leaf SAN, in lowercase. webpki skips a
    malformed entry, except under a dNSName subtree (see validate_chain). Other
    name types are allowed and not read here. As in name_constraints, an INTEGER
    can have a redundant leading octet and a SET OF can be in any order."""
    node = der(value, minimal_integers=False, set_order=False)
    require(node.tag == 0x30 and node.items, "leaf-san")
    return [item.content.decode().lower() for item in node.items
            if item.tag == 0x82 and valid_dns_name(item.content)]


def dns_inside(name, subtree, excluded=False):
    """The webpki dNSName constraint, for names in ASCII lowercase: an empty subtree
    has every name, `.x` has the names below x, and `x` has x and the names below
    it. A wildcard name `*.x` is in a permitted subtree only when every name that
    it covers is in it. It is in an excluded subtree when one name that it covers
    is in it (CVE-2025-61727), for example `*.x` and `a.x`. None when the name or
    the subtree is malformed: webpki rejects the chain."""
    presented, reference = name.encode(), subtree.encode()
    if not (valid_dns_name(presented) and valid_dns_name(reference, constraint=True)):
        return None
    if len(presented) > len(reference):
        if not reference:
            return True
        if reference[:1] == b".":
            presented = presented[len(presented) - len(reference):]
        else:
            presented = presented[len(presented) - len(reference) - 1:]
            if presented[:1] != b".":
                return False
            presented = presented[1:]
    if excluded and presented[:1] == b"*":
        # The wildcard label covers one label of the subtree: skip it.
        presented = presented[1:]
        while True:
            if not reference:
                return False
            reference = reference[1:]
            if reference[:1] == b".":
                break
    while presented:
        byte, presented = presented[0], presented[1:]
        if reference[:1] != bytes([byte]):
            return False
        reference = reference[1:]
        if not presented and byte == 0x2E:
            return None
    return not reference


def ip_inside(address, subtree):
    """The webpki iPAddress constraint: a 4-byte address and an 8-byte range (or 16
    and 32 bytes) match when the address is in the range. An address of the other
    family is not in the range. None for another length or a mask that is not
    contiguous: webpki rejects the chain."""
    sizes = (len(address), len(subtree))
    if sizes in ((4, 32), (16, 8)):
        return False
    if sizes not in ((4, 8), (16, 32)):
        return None
    seen_zero_bit = False
    for index, byte in enumerate(address):
        mask = subtree[len(address) + index]
        leading_ones = 8 - (~mask & 0xFF).bit_length()
        trailing_zeros = 8 if mask == 0 else (mask & -mask).bit_length() - 1
        if leading_ones + trailing_zeros != 8 or (seen_zero_bit and mask != 0):
            return None
        seen_zero_bit = seen_zero_bit or mask != 0xFF
        if (byte ^ subtree[index]) & mask:
            return False
    return True


def permits(constraints, name):
    """webpki `check_presented_id_conforms_to_constraints`: when the permitted
    subtrees have a name of the type of `name`, one of them has `name`. No
    excluded subtree has `name`. A directoryName or URI subtree has every name of
    its type, and a permitted one has none. A subtree of an unsupported type
    rejects every name of that type. A malformed name or subtree is a reject."""
    kind, value = name
    for subtrees, excluded in ((constraints[0], False), (constraints[1], True)):
        if subtrees is None:
            continue
        matched = mismatched = False
        for subtree_kind, subtree in subtrees:
            if kind != subtree_kind:
                continue
            if kind == "dns":
                inside = dns_inside(value, subtree, excluded)
            elif kind == "ip":
                inside = ip_inside(value, subtree)
            elif kind in ("directory", "uri"):
                inside = excluded
            elif value == subtree:
                return False
            else:
                continue
            if inside is None or (excluded and inside):
                return False
            if not excluded:
                matched = matched or inside
                mismatched = mismatched or not inside
        if mismatched and not matched:
            return False
    return True


def has_dns_subtree(constraints):
    return any(kind == "dns" for kind, _ in (constraints[0] or []) + (constraints[1] or []))


def header(data, offset, limit):
    """The (start, end) content bounds of a minimal DER header at offset, inside limit, or None."""
    if offset + 2 > limit:
        return None
    length, start = data[offset + 1], offset + 2
    if length & 0x80:
        count = length & 0x7F
        if not (1 <= count <= 3 and start + count <= limit and data[start] != 0):
            return None
        length = int.from_bytes(data[start:start + count], "big")
        start += count
        if length < 128:
            return None
    return (start, start + length) if start + length <= limit else None


def authority_key_identifier(value):
    """The AKI keyIdentifier as libdd-rc reads it (x509-parser): a SEQUENCE that starts with [0].

    libdd-rc ignores the fields and bytes after [0] (authorityCertIssuer,
    authorityCertSerialNumber, other data), so this does not read them. None
    when the value is not a SEQUENCE or [0] is not its first item.
    """
    sequence = header(value, 0, len(value)) if value[:1] == b"\x30" else None
    if sequence is None or value[sequence[0]:sequence[0] + 1] != b"\x80":
        return None
    identifier = header(value, sequence[0], sequence[1])
    return value[identifier[0]:identifier[1]] if identifier else None


def has_value_type(identifier, tag, role):
    if identifier == "2.5.29.15":
        return tag == 0x03
    if identifier == "2.5.29.31":
        return tag == 0x30
    if identifier == "2.5.29.17":
        return role == "leaf" or tag == 0x30
    if identifier == "2.5.29.30":
        return role != "leaf" or tag == 0x30
    return identifier != SCT_LIST or tag == 0x04


def check_profile(certificate, role, index=0, count=0):
    """role is 'leaf', 'intermediate' (index 0 issued the leaf) or 'anchor' (above `count` intermediates)."""
    values = {}
    for identifier, critical, value in certificate["extensions"]:
        require(identifier not in values, "certificate-encoding")
        # libdd-rc reads only the start of the AKI (see authority_key_identifier),
        # so its other bytes have no DER rule.
        # The value of an extension that libdd-rc does not know is not read.
        # The value type is the one that webpki and x509-parser require: a BIT STRING
        # for a keyUsage, a SEQUENCE for a cRLDistributionPoints, an issuer SAN and a
        # leaf nameConstraints, and an OCTET STRING for a timestamp list. The readers
        # below check the other values.
        if identifier == "2.5.29.31":
            # webpki checks only that a cRLDistributionPoints value is one SEQUENCE
            # TLV. It does not read inside it, so the inner bytes have no DER rule.
            span = header(value, 0, len(value)) if value[:1] == b"\x30" else None
            require(span is not None and span[1] == len(value), "certificate-encoding")
        elif identifier in READ_EXTENSIONS:
            node = der(value, times=False, minimal_integers=False, set_order=False)
            require(has_value_type(identifier, node.tag, role), "certificate-encoding")
        # webpki ignores a policy extension that is not critical, as libdd-rc does.
        # It does not check the extensions of the pinned root (a trust anchor).
        if role != "anchor":
            require(identifier not in FORBIDDEN_EXTENSIONS or not critical, "unsupported-constraint")
            require(identifier in UNDERSTOOD_EXTENSIONS or not critical, "critical-extension")
        values[identifier] = (critical, value)
    if "2.5.29.14" in values:
        node = der(values["2.5.29.14"][1])
        require(node.tag == 0x04 and len(node.content) in KEY_IDENTIFIER_SIZES, "key-identifier")
        certificate["ski"] = node.content
    if "2.5.29.35" in values:
        aki = authority_key_identifier(values["2.5.29.35"][1])
        require(aki is not None and len(aki) in KEY_IDENTIFIER_SIZES, "key-identifier")
        certificate["aki"] = aki
    # libdd-rc applies the nameConstraints of each intermediate and of the pinned
    # root, critical or not. It does not apply those of the leaf.
    if "2.5.29.30" in values and role != "leaf":
        certificate["constraints"] = name_constraints(values["2.5.29.30"][1])
    # The SAN entries, not decoded. webpki decodes them only when it needs them: for
    # the name constraints of an issuer above, and for the leaf site host.
    if "2.5.29.17" in values:
        certificate["san"] = der(values["2.5.29.17"][1], minimal_integers=False, set_order=False).items or []
    if role == "leaf":
        require("2.5.29.17" in values, "leaf-san")
        certificate["names"] = subject_alt_names(values["2.5.29.17"][1])
    purposes = None
    if "2.5.29.37" in values:
        node = der(values["2.5.29.37"][1])
        role_reason = {"leaf": "leaf-eku", "intermediate": "intermediate-eku", "anchor": "root-eku"}[role]
        require(node.tag == 0x30 and node.items and all(item.tag == 0x06 for item in node.items), role_reason)
        purposes = {oid_text(item.content) for item in node.items}

    def basic(reason):
        critical, value = values.get("2.5.29.19", (False, None))
        require(value is not None, reason)
        node = der(value)
        require(node.tag == 0x30 and len(node.items) <= 2, reason)
        items = list(node.items)
        ca = False
        if items and items[0].tag == 0x01:
            # DER leaves out the default FALSE, but webpki accepts it encoded.
            ca = items[0].content == b"\xff"
            items.pop(0)
        path_length = None
        if items:
            require(len(items) == 1 and items[0].tag == 0x02 and items[0].content[0] < 0x80, reason)
            path_length = int.from_bytes(items[0].content, "big")
        return critical, ca, path_length

    if role == "leaf":
        if "2.5.29.19" in values:
            _, ca, path_length = basic("leaf-basic-constraints")
            require(not ca, "leaf-basic-constraints")
            # webpki reads a pathLen as one octet, also for the leaf.
            require(path_length is None or path_length <= MAX_PATH_LENGTH, "leaf-basic-constraints")
        # libdd-rc does not check the keyUsage of the leaf.
        require(purposes is None or CODE_SIGNING_EKU in purposes, "leaf-eku")
    elif role == "intermediate":
        critical, ca, path_length = basic("intermediate-basic-constraints")
        # libdd-rc accepts a basicConstraints that is not critical, and no pathLen.
        require(ca, "intermediate-basic-constraints")
        require(path_length is None or index <= path_length <= MAX_PATH_LENGTH, "intermediate-path-length")
        require(purposes is None or CODE_SIGNING_EKU in purposes, "intermediate-eku")
    # libdd-rc does not check the basicConstraints or the EKU of the pinned root.
    # Every certificate, the pinned root included, needs an SKI and an AKI
    # keyIdentifier, as libdd-rc requires.
    require("ski" in certificate and "aki" in certificate, "key-identifier")


# ---------------------------------------------------------------- signatures

_CACHE = {}


def openssl(*arguments, data=None):
    return subprocess.run(["openssl", *arguments], input=data, capture_output=True)


def ecdsa_der(signature):
    node = der(signature, "signature-encoding")
    require(node.tag == 0x30 and len(node.items) == 2, "signature-encoding")
    for item in node.items:
        require(item.tag == 0x02 and item.content[0] < 0x80 and len(item.content) <= 33
                and any(item.content), "signature-encoding")


def verify_signature(spki, message, signature):
    key = hashlib.sha256(spki + b"|" + signature + b"|" + message).digest()
    if key not in _CACHE:
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "key.der").write_bytes(spki)
            (folder / "signature.der").write_bytes(signature)
            (folder / "message").write_bytes(message)
            result = openssl("dgst", "-sha256", "-verify", str(folder / "key.der"), "-keyform", "DER",
                             "-signature", str(folder / "signature.der"), str(folder / "message"))
            _CACHE[key] = result.returncode == 0
    return _CACHE[key]


def public_from_private(pkcs8):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "key.der"
        path.write_bytes(pkcs8)
        result = openssl("pkey", "-inform", "DER", "-in", str(path), "-pubout", "-outform", "DER")
    require(result.returncode == 0, "credential")
    return result.stdout


# ---------------------------------------------------------------- chain

def canonical_base64(value, reason, size_reason="certificate-size"):
    require(isinstance(value, str) and value, reason)
    require(len(value) <= MAX_BASE64, size_reason)
    require(re.fullmatch(r"(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?", value), reason)
    raw = base64.b64decode(value)
    require(base64.b64encode(raw).decode() == value, reason)
    require(len(raw) <= MAX_CERTIFICATE, size_reason)
    return raw


def strict_signature(signature):
    """True when an issuer signature is one strict-DER ECDSA-Sig-Value."""
    try:
        ecdsa_der(signature)
    except Reject:
        return False
    return True


def cache_identifier(data):
    """The SKI under which libdd-rc caches a sent certificate, or None.

    libdd-rc caches a certificate only when it has an SKI and an AKI
    keyIdentifier of 16 to 64 bytes. The cache takes the certificates that the
    libdd-rc parser (x509-parser and rc-crypto `Certificate::from_der`) accepts,
    so a later one replaces an earlier one with the same SKI. webpki applies the
    other rules only on the path. So this reads only what that parser checks,
    and strict DER (an SDK-only rule): the serial length, each extension at most
    once, a keyUsage BIT STRING and a notAfter of at most `MAX_TIME`. It does not
    apply the Time rule, the algorithm rule or the unique-ID rule. It raises
    Reject when the certificate fails these checks.
    """
    require(0 < len(data) <= MAX_CERTIFICATE, "certificate-size")
    bad = "certificate-encoding"
    root = der(data, times=False, minimal_integers=False, set_order=False)
    fields = (root.items[0].items or []) if root.items else []
    offset = 1 if fields and fields[0].tag == 0xA0 else 0
    require(root.tag == 0x30 and len(root.items) == 3 and len(fields) > offset + 3, bad)
    require(fields[offset].tag == 0x02 and 1 <= len(fields[offset].content) <= 20, "certificate-serial")
    validity = fields[offset + 3]
    if validity.tag == 0x30 and len(validity.items or []) == 2 and validity.items[1].tag == 0x18:
        # jiff, which libdd-rc uses, cannot hold a later time (`InvalidDer::InvalidTimestamp`).
        try:
            not_after = decode_time(0x18, validity.items[1].content, bad)
        except Reject:
            not_after = None
        require(not_after is None or not_after <= MAX_TIME, bad)
    last = fields[-1]
    if last.tag != 0xA3 or len(last.items) != 1:
        return None
    values = {}
    for item in last.items[0].items or []:
        parts = item.items or []
        require(item.tag == 0x30 and len(parts) >= 2 and parts[0].tag == 0x06 and parts[-1].tag == 0x04, bad)
        identifier = oid_text(parts[0].content)
        require(identifier not in values, bad)
        values[identifier] = parts[-1].content
    if "2.5.29.15" in values:
        try:
            usage = der(values["2.5.29.15"]).tag
        except Reject:
            usage = None
        require(usage == 0x03, bad)
    try:
        node = der(values["2.5.29.14"])
        aki = authority_key_identifier(values["2.5.29.35"])
    except (Reject, KeyError):
        return None
    if node.tag != 0x04 or len(node.content) not in KEY_IDENTIFIER_SIZES:
        return None
    return node.content if aki is not None and len(aki) in KEY_IDENTIFIER_SIZES else None


def validate_chain(anchor_der, intermediate_ders, leaf_der, now, issued_at, expires_at, site):
    """The chain rules on the path that libdd-rc builds. Returns the leaf; leaf["path"] is the path DER list.

    libdd-rc caches each sent certificate by its SKI (a later one replaces an
    earlier one with the same SKI). From the leaf, it follows each AKI to the
    cached certificate with that SKI, until an AKI is the SKI of the pinned root.
    So the sent order does not matter. A certificate that is not on the path
    gets only the libdd-rc read (`cache_identifier`) and the SKI and AKI checks.
    """
    leaf = parse_certificate(leaf_der)
    check_profile(leaf, "leaf")
    anchor = parse_certificate(anchor_der, anchor=True)
    cache, undecoded = {}, None
    for data in intermediate_ders:
        # libdd-rc caches a byte-identical copy of the leaf as the leaf itself.
        if data == leaf_der:
            continue
        try:
            identifier = cache_identifier(data)
        except Reject as rejection:
            # The path may need it: report it if no cached certificate has the next AKI.
            undecoded = undecoded or rejection
            continue
        if identifier is not None:
            cache[identifier] = data
    anchor_values = {identifier: value for identifier, _, value in anchor["extensions"]}
    anchor_ski = der(anchor_values["2.5.29.14"]).content if "2.5.29.14" in anchor_values else None
    # libdd-rc selects the leaf by its SKI, so no cached certificate can have it.
    require(leaf["ski"] not in cache, "key-identifier")
    intermediates, current = [], leaf
    while current["aki"] != anchor_ski:
        require(len(intermediates) < MAX_CHAIN, "chain-count")
        if current["aki"] not in cache and undecoded:
            raise undecoded
        require(current["aki"] in cache, "key-identifier")
        current = parse_certificate(cache[current["aki"]])
        check_profile(current, "intermediate", len(intermediates))
        intermediates.append(current)
    check_profile(anchor, "anchor", count=len(intermediates))
    path = [leaf] + intermediates + [anchor]
    for position in range(len(path) - 1):
        child, parent = path[position], path[position + 1]
        link = "chain-root" if parent is anchor else "chain-link"
        require(strict_signature(child["signature"])
                and verify_signature(parent["spki"], child["tbs"], child["signature"]), link)
        require(child["issuer"] == parent["subject"], "chain-name" if parent is not anchor else link)
    # RFC 5280 section 4.2.1.10, as webpki applies it: the nameConstraints of each
    # intermediate and of the pinned root apply to every certificate below it, to
    # each SAN entry and to the subject, a directoryName.
    for index, item in enumerate(intermediates + [anchor]):
        if "constraints" not in item:
            continue
        for position, certificate in enumerate([leaf] + intermediates[:index]):
            try:
                names = [general_name(entry, "name-constraints-permitted") for entry in certificate.get("san", [])]
            except Reject:
                raise Reject("name-constraints-permitted")
            names.append(("directory", None))
            # webpki skips a malformed leaf dNSName, except under a dNSName subtree.
            if position == 0 and has_dns_subtree(item["constraints"]):
                require(all(kind != "dns" or valid_dns_name(value.encode()) for kind, value in names), "leaf-san")
            require(all(permits(item["constraints"], name) for name in names), "name-constraints-permitted")
    # The leaf SAN entries are read in order until the site host, and an entry of
    # an unknown type before it is a reject, as in webpki. A wildcard entry does
    # not match (an SDK rule).
    host = SITE_HOSTS.get(site)
    for entry in leaf["san"]:
        try:
            name = general_name(entry, "leaf-site-host")
        except Reject:
            raise Reject("leaf-site-host")
        if host is not None and name == ("dns", host.lower()):
            break
    else:
        raise Reject("leaf-site-host")
    require(leaf["not_after"] - leaf["not_before"] <= MAX_LEAF_LIFETIME, "leaf-lifetime")
    for item in path[:-1]:
        # RFC 5280 section 4.1.2.5: the validity includes notAfter.
        require(item["not_before"] <= now <= item["not_after"], "certificate-time")
        require(item["not_before"] <= issued_at and expires_at <= item["not_after"], "certificate-time")
    # libdd-rc parses every sent entry before it builds the path, and a parse
    # error rejects the whole cert push (rc-x509-client
    # `DeferredVerifierState::add_certs`). So an entry that is not on the path, or
    # that a later entry replaced, must pass the libdd-rc read in
    # `cache_identifier`, and needs an SKI and an AKI keyIdentifier of 16 to 64
    # bytes. Strict DER applies to it too: this is SDK-only, because libdd-rc
    # reads strict DER only on the path (webpki). The other parse_certificate
    # rules apply only on the path, as in libdd-rc.
    on_path = {item["der"] for item in intermediates}
    for data in intermediate_ders:
        if data not in on_path:
            require(cache_identifier(data) is not None, "key-identifier")
    leaf["path"] = [item["der"] for item in path]
    return leaf


def check_serials(certificate_ders):
    """Each serial has 1 to 20 content octets, as libdd-rc requires. A serial of 0
    or a negative serial is accepted, as in libdd-rc (RFC 5280 section 4.1.2.2 asks
    certificate users to tolerate them), and so is a serial with a redundant leading
    octet. Run it after `validate_chain`, which parsed each certificate."""
    for item in certificate_ders:
        content = der(item, times=False, minimal_integers=False, set_order=False).items[0].items[1].content
        require(1 <= len(content) <= 20, "certificate-serial")


# ---------------------------------------------------------------- transcript


def pem_der(text):
    lines = text.strip().splitlines()
    require(lines[0] == "-----BEGIN CERTIFICATE-----" and lines[-1] == "-----END CERTIFICATE-----", "credential")
    return base64.b64decode("".join(lines[1:-1]), validate=True)


def chain_failures(directory):
    """Check each response-signing/chain expectation with the chain rules at the manifest `now`."""
    manifest = json.loads((directory / "manifest.json").read_bytes())
    now, failures, count = manifest["now"], [], 0
    for name, entry in sorted(manifest["files"].items()):
        if "expected" not in entry:
            continue
        credential_name = entry.get("credential", name)
        anchor_name = entry.get("anchor", name)
        credential = json.loads((directory / credential_name).read_bytes())
        anchor = pem_der((directory / anchor_name).read_text())
        leaf_der = base64.b64decode(credential["certificate_der_base64"], validate=True)
        chain = [base64.b64decode(item, validate=True) for item in credential["intermediates_der_base64"]]
        count += 1
        try:
            expires_at = min(now + 300, parse_certificate(leaf_der)["not_after"])
            validate_chain(anchor, chain, leaf_der, now, now, expires_at, manifest["site"])
            reason = None
        except Reject as rejection:
            reason = rejection.reason
        if entry["expected"] == "accept" and reason is not None:
            failures.append(f"chain/{name}: expected accept, got reason {reason}")
        elif entry["expected"] != "accept" and reason != entry["rejection_reason"]:
            failures.append(f"chain/{name}: expected reason {entry['rejection_reason']}, got {reason}")
    return failures, count
