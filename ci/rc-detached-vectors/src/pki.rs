//! A certificate builder for edge cases.
//!
//! rcgen makes only valid certificates. This builder writes the TBS
//! certificate field by field as a [`Tlv`] tree, so a generator can change
//! any field or length and then sign the result.

use std::{fs, path::Path};

use aws_lc_rs::{
    rand::SystemRandom,
    signature::{ECDSA_P256_SHA256_ASN1_SIGNING, EcdsaKeyPair, KeyPair as _},
};
use rcgen::{KeyPair, PKCS_ECDSA_P256_SHA256};

use crate::der::{self, Len, Tlv, bit_string, boolean, integer_raw, octets, oid};

pub const OID_ECDSA_SHA256: &str = "1.2.840.10045.4.3.2";
pub const OID_EKU_CODE_SIGNING: &str = "1.3.6.1.5.5.7.3.3";
pub const OID_EKU_SERVER_AUTH: &str = "1.3.6.1.5.5.7.3.1";

/// A signing key and its SubjectPublicKeyInfo.
pub struct Key {
    pub pair: EcdsaKeyPair,
    pub spki: Vec<u8>,
    pub pkcs8_pem: String,
}

impl Key {
    pub fn from_rcgen(k: &KeyPair) -> Self {
        let pair = EcdsaKeyPair::from_pkcs8(&ECDSA_P256_SHA256_ASN1_SIGNING, &k.serialize_der())
            .unwrap();
        let spki = spki_p256(pair.public_key().as_ref());
        Key { pair, spki, pkcs8_pem: k.serialize_pem() }
    }

    /// Loads `dir/<name>.key.pem`, or makes a new key and saves it there.
    pub fn load_or_create(dir: &Path, name: &str) -> Self {
        let path = dir.join(format!("{name}.key.pem"));
        let k = match fs::read_to_string(&path) {
            Ok(pem) => KeyPair::from_pem(&pem).unwrap(),
            Err(_) => {
                let k = KeyPair::generate_for(&PKCS_ECDSA_P256_SHA256).unwrap();
                fs::create_dir_all(dir).unwrap();
                fs::write(&path, k.serialize_pem()).unwrap();
                k
            }
        };
        Self::from_rcgen(&k)
    }

    /// The uncompressed public point (65 bytes).
    pub fn public_point(&self) -> Vec<u8> {
        self.pair.public_key().as_ref().to_vec()
    }

    /// ECDSA P-256 SHA-256, ASN.1 DER. The signature is random.
    pub fn sign(&self, msg: &[u8]) -> Vec<u8> {
        self.pair.sign(&SystemRandom::new(), msg).unwrap().as_ref().to_vec()
    }
}

/// An EC P-256 SubjectPublicKeyInfo for a raw uncompressed point.
pub fn spki_p256(point: &[u8]) -> Vec<u8> {
    Tlv::seq(vec![
        Tlv::seq(vec![oid("1.2.840.10045.2.1"), oid("1.2.840.10045.3.1.7")]),
        bit_string(point),
    ])
    .encode()
}

pub fn alg(oid_str: &str) -> Tlv {
    Tlv::seq(vec![oid(oid_str)])
}

pub fn utf8(s: &str) -> Tlv {
    Tlv::raw(0x0c, s.as_bytes().to_vec())
}

/// `O=libdd-rc mobile spike (TEST ONLY), CN=<cn>`.
pub fn name(cn: &str) -> Tlv {
    let rdn = |o: &str, v: &str| Tlv::cons(0x31, vec![Tlv::seq(vec![oid(o), utf8(v)])]);
    Tlv::seq(vec![rdn("2.5.4.10", "libdd-rc mobile spike (TEST ONLY)"), rdn("2.5.4.3", cn)])
}

pub fn utc_time(s: &str) -> Tlv {
    Tlv::raw(0x17, s.as_bytes().to_vec())
}

pub fn gen_time(s: &str) -> Tlv {
    Tlv::raw(0x18, s.as_bytes().to_vec())
}

/// The RFC 5280 time encoding for a Unix time: UTCTime up to 2049, else
/// GeneralizedTime.
pub fn time(unix: i64) -> Tlv {
    let t = time::OffsetDateTime::from_unix_timestamp(unix).unwrap();
    let (y, mo, d) = (t.year(), t.month() as u8, t.day());
    let (h, mi, s) = (t.hour(), t.minute(), t.second());
    if (1950..2050).contains(&y) {
        utc_time(&format!("{:02}{mo:02}{d:02}{h:02}{mi:02}{s:02}Z", y % 100))
    } else {
        gen_time(&format!("{y:04}{mo:02}{d:02}{h:02}{mi:02}{s:02}Z"))
    }
}

/// One extension. `value` is the DER inside the OCTET STRING.
#[derive(Clone)]
pub struct Ext {
    pub oid: String,
    pub critical: bool,
    pub value: Tlv,
}

impl Ext {
    pub fn tlv(&self) -> Tlv {
        let mut c = vec![oid(&self.oid)];
        if self.critical {
            c.push(boolean(true));
        }
        c.push(octets(&self.value.encode()));
        Tlv::seq(c)
    }
}

pub fn ext_basic_constraints(ca: bool, path_len: Option<Tlv>) -> Ext {
    let mut c = vec![];
    if ca {
        c.push(boolean(true));
    }
    c.extend(path_len);
    Ext { oid: "2.5.29.19".into(), critical: true, value: Tlv::seq(c) }
}

/// keyUsage with `bits` as the first byte. `unused` is the number of unused bits.
pub fn ext_key_usage(byte: u8, unused: u8) -> Ext {
    Ext { oid: "2.5.29.15".into(), critical: true, value: Tlv::raw(0x03, vec![unused, byte]) }
}

pub fn ext_eku(oids: &[&str]) -> Ext {
    Ext { oid: "2.5.29.37".into(), critical: false, value: Tlv::seq(oids.iter().map(|o| oid(o)).collect()) }
}

pub fn ext_san_dns(names: &[&str]) -> Ext {
    Ext {
        oid: "2.5.29.17".into(),
        critical: false,
        value: Tlv::seq(names.iter().map(|n| Tlv::raw(0x82, n.as_bytes().to_vec())).collect()),
    }
}

pub fn ext_ski(id: &[u8]) -> Ext {
    Ext { oid: "2.5.29.14".into(), critical: false, value: octets(id) }
}

pub fn ext_aki(id: &[u8]) -> Ext {
    Ext { oid: "2.5.29.35".into(), critical: false, value: Tlv::seq(vec![Tlv::raw(0x80, id.to_vec())]) }
}

pub fn ext_name_constraints_dns(permitted: &str) -> Ext {
    Ext {
        oid: "2.5.29.30".into(),
        critical: true,
        value: Tlv::seq(vec![Tlv::cons(
            0xa0,
            vec![Tlv::seq(vec![Tlv::raw(0x82, permitted.as_bytes().to_vec())])],
        )]),
    }
}

/// The fields of a TBS certificate.
#[derive(Clone)]
pub struct Spec {
    pub serial: Tlv,
    pub sig_alg: Tlv,
    pub issuer: Tlv,
    pub not_before: Tlv,
    pub not_after: Tlv,
    pub subject: Tlv,
    pub spki: Vec<u8>,
    pub extensions: Vec<Ext>,
}

/// 2025-01-01T00:00:00Z and 2034-01-01T00:00:00Z, the window of the core vectors.
pub const DEFAULT_NOT_BEFORE: i64 = 1735689600;
pub const DEFAULT_NOT_AFTER: i64 = 2019686400;

impl Spec {
    /// A leaf like `leaf_valid`: CA:FALSE, digitalSignature, codeSigning, one DNS SAN.
    pub fn leaf(cn: &str, san: &str, spki: Vec<u8>, ski: &[u8], issuer: &Issuer) -> Self {
        Spec {
            serial: integer_raw(&der::uint_content(&serial_for(cn))),
            sig_alg: alg(OID_ECDSA_SHA256),
            issuer: Tlv::verbatim(issuer.subject.clone()),
            not_before: time(DEFAULT_NOT_BEFORE),
            not_after: time(DEFAULT_NOT_AFTER),
            subject: name(cn),
            spki,
            extensions: vec![
                ext_basic_constraints(false, None),
                ext_key_usage(0x80, 7),
                ext_eku(&[OID_EKU_CODE_SIGNING]),
                ext_san_dns(&[san]),
                ext_ski(ski),
                ext_aki(&issuer.ski),
            ],
        }
    }

    /// A CA with keyCertSign and cRLSign, and no pathLen or name constraints.
    pub fn ca(cn: &str, spki: Vec<u8>, ski: &[u8], issuer: &Issuer) -> Self {
        let mut s = Self::leaf(cn, "unused.invalid", spki, ski, issuer);
        s.extensions = vec![
            ext_basic_constraints(true, None),
            ext_key_usage(0x06, 1),
            ext_ski(ski),
            ext_aki(&issuer.ski),
        ];
        s
    }

    pub fn set_ext(&mut self, e: Ext) {
        match self.extensions.iter_mut().find(|x| x.oid == e.oid) {
            Some(x) => *x = e,
            None => self.extensions.push(e),
        }
    }

    pub fn remove_ext(&mut self, oid: &str) {
        self.extensions.retain(|x| x.oid != oid);
    }

    /// The TBS tree. Index 0 is `[0] version`.
    pub fn tbs(&self) -> Tlv {
        let mut f = vec![
            Tlv::cons(0xa0, vec![integer_raw(&[2])]),
            self.serial.clone(),
            self.sig_alg.clone(),
            self.issuer.clone(),
            Tlv::seq(vec![self.not_before.clone(), self.not_after.clone()]),
            self.subject.clone(),
            Tlv::verbatim(self.spki.clone()),
        ];
        if !self.extensions.is_empty() {
            f.push(Tlv::cons(0xa3, vec![Tlv::seq(self.extensions.iter().map(Ext::tlv).collect())]));
        }
        Tlv::seq(f)
    }
}

/// A simple serial from a name, so the serials differ.
fn serial_for(cn: &str) -> Vec<u8> {
    let d = aws_lc_rs::digest::digest(&aws_lc_rs::digest::SHA256, cn.as_bytes());
    let mut v = d.as_ref()[..16].to_vec();
    v[0] &= 0x7f;
    v[0] |= 0x01;
    v
}

/// The key ID that the generators use: the first 20 bytes of SHA-256 over the SPKI.
pub fn key_id(spki: &[u8]) -> Vec<u8> {
    aws_lc_rs::digest::digest(&aws_lc_rs::digest::SHA256, spki).as_ref()[..20].to_vec()
}

/// An issuer: its subject name bytes, its SKI and its key.
pub struct Issuer {
    pub subject: Vec<u8>,
    pub ski: Vec<u8>,
    pub key: Key,
}

impl Issuer {
    /// An issuer from an existing certificate and its key.
    pub fn from_cert(der: &[u8], key: Key) -> Self {
        let p = der::cert_parts(der).unwrap();
        Issuer { subject: p.subject.full.to_vec(), ski: der::ski(der).unwrap(), key }
    }
}

/// Signs `tbs` and returns the certificate.
pub fn sign_tbs(tbs: &Tlv, key: &Key) -> Vec<u8> {
    let tbs_der = tbs.encode();
    let sig = key.sign(&tbs_der);
    cert_from_parts(Tlv::verbatim(tbs_der), alg(OID_ECDSA_SHA256), &sig).encode()
}

pub fn cert_from_parts(tbs: Tlv, alg: Tlv, sig: &[u8]) -> Tlv {
    Tlv::seq(vec![tbs, alg, bit_string(sig)])
}

/// Builds a certificate from `spec`, signed by `issuer`.
pub fn issue(spec: &Spec, issuer: &Issuer) -> Vec<u8> {
    sign_tbs(&spec.tbs(), &issuer.key)
}

/// A length override on the node at `path` (child indices from the root).
pub fn set_len(t: &mut Tlv, path: &[usize], len: Len) {
    let mut n = t;
    for &i in path {
        n = &mut n.children_mut()[i];
    }
    n.len = len;
}
