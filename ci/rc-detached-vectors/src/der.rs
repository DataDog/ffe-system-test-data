//! A small DER reader and writer for test data.
//!
//! The writer can make encodings that are not valid DER (long-form lengths,
//! indefinite lengths, wrong lengths). The generators use this to make
//! integer and encoding edge cases.

/// How the writer encodes a length.
#[derive(Clone, Debug, PartialEq)]
pub enum Len {
    /// The minimal DER length.
    Der,
    /// Long form with exactly `n` length bytes (for example `0x81 0x05`).
    LongForm(usize),
    /// `0x80` and an end-of-contents marker (`00 00`) after the contents.
    Indefinite,
    /// `0x80` with no end-of-contents marker.
    IndefiniteNoEoc,
    /// The real length plus `delta` (can be negative).
    Delta(i64),
    /// These exact header length bytes.
    Raw(Vec<u8>),
}

/// A tag-length-value node.
#[derive(Clone, Debug)]
pub struct Tlv {
    pub tag: u8,
    pub len: Len,
    pub body: Body,
}

#[derive(Clone, Debug)]
pub enum Body {
    Raw(Vec<u8>),
    Children(Vec<Tlv>),
}

pub fn encode_len(n: usize, enc: &Len) -> Vec<u8> {
    match enc {
        Len::Der => {
            if n < 0x80 {
                vec![n as u8]
            } else {
                let b = n.to_be_bytes();
                let first = b.iter().position(|&x| x != 0).unwrap();
                let mut out = vec![0x80 | (b.len() - first) as u8];
                out.extend_from_slice(&b[first..]);
                out
            }
        }
        Len::LongForm(k) => {
            let b = (n as u128).to_be_bytes();
            let mut out = vec![0x80 | *k as u8];
            out.extend_from_slice(&b[b.len() - k..]);
            out
        }
        Len::Indefinite | Len::IndefiniteNoEoc => vec![0x80],
        Len::Delta(d) => encode_len((n as i64 + d) as usize, &Len::Der),
        Len::Raw(r) => r.clone(),
    }
}

impl Tlv {
    pub fn raw(tag: u8, body: impl Into<Vec<u8>>) -> Self {
        Tlv { tag, len: Len::Der, body: Body::Raw(body.into()) }
    }
    pub fn cons(tag: u8, children: Vec<Tlv>) -> Self {
        Tlv { tag, len: Len::Der, body: Body::Children(children) }
    }
    pub fn seq(children: Vec<Tlv>) -> Self {
        Self::cons(0x30, children)
    }
    pub fn with_len(mut self, len: Len) -> Self {
        self.len = len;
        self
    }
    /// A node whose encoding is exactly `bytes` (tag and length included).
    pub fn verbatim(bytes: Vec<u8>) -> Self {
        Tlv { tag: 0, len: Len::Raw(vec![]), body: Body::Raw(bytes) }.mark_verbatim()
    }
    fn mark_verbatim(mut self) -> Self {
        self.tag = VERBATIM;
        self
    }

    pub fn encode(&self) -> Vec<u8> {
        let content = match &self.body {
            Body::Raw(b) => b.clone(),
            Body::Children(c) => c.iter().flat_map(|t| t.encode()).collect(),
        };
        if self.tag == VERBATIM {
            return content;
        }
        let mut out = vec![self.tag];
        out.extend(encode_len(content.len(), &self.len));
        out.extend_from_slice(&content);
        if self.len == Len::Indefinite {
            out.extend_from_slice(&[0, 0]);
        }
        out
    }

    pub fn children_mut(&mut self) -> &mut Vec<Tlv> {
        match &mut self.body {
            Body::Children(c) => c,
            Body::Raw(_) => panic!("not a constructed node"),
        }
    }
}

/// A tag value that no generator uses. It marks a verbatim node.
const VERBATIM: u8 = 0xFF;

/// DER INTEGER with exactly these content bytes.
pub fn integer_raw(content: &[u8]) -> Tlv {
    Tlv::raw(0x02, content.to_vec())
}

/// Minimal DER INTEGER content for an unsigned big-endian value.
pub fn uint_content(be: &[u8]) -> Vec<u8> {
    let first = be.iter().position(|&x| x != 0).unwrap_or(be.len());
    let mut v = be[first..].to_vec();
    if v.is_empty() {
        v.push(0);
    }
    if v[0] & 0x80 != 0 {
        v.insert(0, 0);
    }
    v
}

pub fn oid(dotted: &str) -> Tlv {
    let parts: Vec<u64> = dotted.split('.').map(|p| p.parse().unwrap()).collect();
    let mut body = vec![(parts[0] * 40 + parts[1]) as u8];
    for &p in &parts[2..] {
        let mut stack = vec![(p & 0x7f) as u8];
        let mut v = p >> 7;
        while v > 0 {
            stack.push(0x80 | (v & 0x7f) as u8);
            v >>= 7;
        }
        stack.reverse();
        body.extend(stack);
    }
    Tlv::raw(0x06, body)
}

pub fn octets(b: &[u8]) -> Tlv {
    Tlv::raw(0x04, b.to_vec())
}

pub fn bit_string(b: &[u8]) -> Tlv {
    let mut v = vec![0];
    v.extend_from_slice(b);
    Tlv::raw(0x03, v)
}

pub fn boolean(v: bool) -> Tlv {
    Tlv::raw(0x01, vec![if v { 0xff } else { 0 }])
}

/// A parsed DER element (strict DER, definite lengths only).
#[derive(Clone, Copy, Debug)]
pub struct El<'a> {
    pub tag: u8,
    /// The full encoding (header and contents).
    pub full: &'a [u8],
    pub content: &'a [u8],
}

/// Reads one element from the start of `b`. Returns it and the rest.
pub fn read(b: &[u8]) -> Option<(El<'_>, &[u8])> {
    let tag = *b.first()?;
    let l0 = *b.get(1)? as usize;
    let (len, hdr) = if l0 < 0x80 {
        (l0, 2)
    } else {
        let k = l0 & 0x7f;
        if k == 0 || k > 8 {
            return None;
        }
        let mut n = 0usize;
        for i in 0..k {
            n = (n << 8) | *b.get(2 + i)? as usize;
        }
        (n, 2 + k)
    };
    let end = hdr.checked_add(len)?;
    if end > b.len() {
        return None;
    }
    Some((El { tag, full: &b[..end], content: &b[hdr..end] }, &b[end..]))
}

impl<'a> El<'a> {
    pub fn parse(b: &'a [u8]) -> Option<Self> {
        read(b).map(|(e, _)| e)
    }
    pub fn children(&self) -> Vec<El<'a>> {
        let mut out = vec![];
        let mut rest = self.content;
        while !rest.is_empty() {
            match read(rest) {
                Some((e, r)) => {
                    out.push(e);
                    rest = r;
                }
                None => break,
            }
        }
        out
    }
}

/// The parts of a certificate that the generators need.
pub struct CertParts<'a> {
    pub tbs: El<'a>,
    pub subject: El<'a>,
    pub issuer: El<'a>,
    pub spki: El<'a>,
    pub extensions: Vec<(Vec<u8>, El<'a>)>,
}

pub fn cert_parts(der: &[u8]) -> Option<CertParts<'_>> {
    let cert = El::parse(der)?;
    let tbs = *cert.children().first()?;
    let f = tbs.children();
    let off = if f.first()?.tag == 0xa0 { 1 } else { 0 };
    let issuer = *f.get(off + 2)?;
    let subject = *f.get(off + 4)?;
    let spki = *f.get(off + 5)?;
    let mut extensions = vec![];
    if let Some(ext) = f.iter().find(|e| e.tag == 0xa3) {
        for e in ext.children().first()?.children() {
            let c = e.children();
            let value = *c.last()?;
            extensions.push((c.first()?.content.to_vec(), value));
        }
    }
    Some(CertParts { tbs, subject, issuer, spki, extensions })
}

const OID_SKI: &[u8] = &[0x55, 0x1d, 0x0e];

/// The Subject Key Identifier of a certificate, if it has one.
pub fn ski(der: &[u8]) -> Option<Vec<u8>> {
    let parts = cert_parts(der)?;
    let (_, v) = parts.extensions.iter().find(|(o, _)| o == OID_SKI)?;
    El::parse(v.content).map(|e| e.content.to_vec())
}
