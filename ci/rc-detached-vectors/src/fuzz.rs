//! Mutations for the differential harness.
//!
//! Each [`Item`] starts from a valid case (the core `valid` case, or a fresh
//! chain from the core keys) and applies one mutation. Most mutations are
//! structured: they change one protobuf field, one DER node, one INTEGER, one
//! time, one extension or the clock. The issuer re-signs a changed TBS, so the
//! input reaches the checks after the signature check. A few mutations
//! change random bytes.
//!
//! The generator is deterministic for a seed.

use std::{fs, path::Path};

use crate::{
    case::{envelope, pb_bytes, pb_varint},
    der::{self, El, Len, Tlv, integer_raw},
    oracle::Input,
    pki::{self, Ext, Issuer, Key, Spec, ext_basic_constraints, ext_eku, ext_san_dns, gen_time, utc_time},
};

const ENDPOINT: &str = "config.datadoghq.com";
const TIME: u64 = 1796083200;

/// SplitMix64.
pub struct Rng(u64);

impl Rng {
    pub fn next(&mut self) -> u64 {
        self.0 = self.0.wrapping_add(0x9e3779b97f4a7c15);
        let mut z = self.0;
        z = (z ^ (z >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94d049bb133111eb);
        z ^ (z >> 31)
    }
    pub fn below(&mut self, n: usize) -> usize {
        (self.next() % n as u64) as usize
    }
    pub fn pick<'a, T>(&mut self, v: &'a [T]) -> &'a T {
        &v[self.below(v.len())]
    }
    pub fn chance(&mut self, pct: u64) -> bool {
        self.next() % 100 < pct
    }
}

pub struct Item {
    pub input: Input,
    pub base: String,
    pub mutation: String,
}

pub struct Generator {
    rng: Rng,
    payload: Vec<u8>,
    root_der: Vec<u8>,
    us1_der: Vec<u8>,
    leaf_valid_der: Vec<u8>,
    root: Issuer,
    us1: Issuer,
    leaf_key: Key,
    ca_key: Key,
}

/// INTEGER contents at type edges.
fn edge_ints() -> Vec<Vec<u8>> {
    vec![
        vec![], vec![0], vec![1], vec![0x7f], vec![0x00, 0x80], vec![0x00, 0xff], vec![0x01, 0x00],
        vec![0x7f, 0xff], vec![0x00, 0x80, 0x00], vec![0x7f, 0xff, 0xff, 0xff], vec![0x00, 0x80, 0, 0, 0],
        vec![0x00, 0xff, 0xff, 0xff, 0xff], vec![0x01, 0, 0, 0, 0], vec![0x01, 0, 0, 0, 1],
        vec![0x7f, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff], vec![0x00, 0x80, 0, 0, 0, 0, 0, 0, 0],
        vec![0x01, 0, 0, 0, 0, 0, 0, 0, 0], vec![0xff], vec![0x80], vec![0x80, 0, 0, 0],
        vec![0x80, 0, 0, 0, 0, 0, 0, 0], vec![0xff, 0x7f], vec![0x00, 0x00, 0x01], vec![0x00; 21], vec![0x11; 33],
    ]
}

fn edge_lens() -> Vec<Len> {
    vec![
        Len::LongForm(1), Len::LongForm(2), Len::LongForm(3), Len::LongForm(4), Len::LongForm(5), Len::LongForm(8),
        Len::Raw(vec![0x89, 0, 0, 0, 0, 0, 0, 0, 0, 1]), Len::Raw(vec![0xff]), Len::Raw(vec![0x84, 0xff, 0xff, 0xff, 0xff]),
        Len::Raw(vec![0x84, 0x80, 0, 0, 0]), Len::Raw(vec![0x88, 0x80, 0, 0, 0, 0, 0, 0, 0]),
        Len::Indefinite, Len::IndefiniteNoEoc, Len::Delta(1), Len::Delta(-1), Len::Delta(2), Len::Delta(-2),
    ]
}

fn edge_times() -> Vec<i64> {
    vec![
        0, 1, 86399, (1 << 31) - 1, 1 << 31, (1 << 32) - 1, 1 << 32, (1 << 32) + 1, 2524607999, 2524608000,
        1735689600, 2019686400, 1796083200, 1796083199, 1796083201, 253370764799, 253402214400, 253402300799,
    ]
}

/// Converts a parsed element to a [`Tlv`] tree. A constructed element whose
/// contents parse fully becomes a node with children.
pub fn to_tlv(e: &El) -> Tlv {
    if e.tag & 0x20 != 0 {
        let ch = e.children();
        let total: usize = ch.iter().map(|c| c.full.len()).sum();
        if total == e.content.len() {
            return Tlv::cons(e.tag, ch.iter().map(to_tlv).collect());
        }
    }
    Tlv::raw(e.tag, e.content.to_vec())
}

fn paths(t: &Tlv, cur: &mut Vec<usize>, out: &mut Vec<Vec<usize>>) {
    out.push(cur.clone());
    if let der::Body::Children(c) = &t.body {
        for (i, ch) in c.iter().enumerate() {
            cur.push(i);
            paths(ch, cur, out);
            cur.pop();
        }
    }
}

fn node_mut<'a>(t: &'a mut Tlv, path: &[usize]) -> &'a mut Tlv {
    let mut n = t;
    for &i in path {
        n = &mut n.children_mut()[i];
    }
    n
}

/// One structured change to a node of a DER tree. Returns its name.
fn mutate_tree(rng: &mut Rng, t: &mut Tlv) -> String {
    let mut all = vec![];
    paths(t, &mut vec![], &mut all);
    let path = rng.pick(&all).clone();
    let n = node_mut(t, &path);
    let at = format!("{path:?}").replace(' ', "");
    let tag = n.tag;
    match rng.below(9) {
        0 | 1 => {
            let l = rng.pick(&edge_lens()).clone();
            let s = format!("len{l:?}@{at}");
            n.len = l;
            s
        }
        2 if tag == 0x02 => {
            let v = rng.pick(&edge_ints()).clone();
            let s = format!("int{}@{at}", hex::encode(&v));
            *n = integer_raw(&v);
            s
        }
        2 | 3 => {
            if let der::Body::Raw(b) = &mut n.body {
                if !b.is_empty() {
                    let i = rng.below(b.len());
                    b[i] ^= 1 << rng.below(8);
                    return format!("bitflip{i}@{at}");
                }
            }
            n.tag ^= 0x20;
            format!("constructedbit@{at}")
        }
        4 => {
            let nt = *rng.pick(&[0x02u8, 0x04, 0x05, 0x13, 0x0c, 0x16, 0x17, 0x18, 0x30, 0x31, 0x80, 0xa0, 0x1f]);
            n.tag = nt;
            format!("tag{nt:02x}@{at}")
        }
        5 => match &mut n.body {
            der::Body::Children(c) if !c.is_empty() => {
                let i = rng.below(c.len());
                c.remove(i);
                format!("delchild{i}@{at}")
            }
            der::Body::Raw(b) if !b.is_empty() => {
                let k = rng.below(b.len());
                b.truncate(k);
                format!("truncate{k}@{at}")
            }
            _ => "noop".into(),
        },
        6 => match &mut n.body {
            der::Body::Children(c) if !c.is_empty() => {
                let i = rng.below(c.len());
                let d = c[i].clone();
                c.insert(i, d);
                format!("dupchild{i}@{at}")
            }
            der::Body::Raw(b) => {
                b.push(0);
                format!("append0@{at}")
            }
            _ => "noop".into(),
        },
        7 if tag == 0x17 || tag == 0x18 => {
            let u = *rng.pick(&edge_times());
            let s = format!("time{u}@{at}");
            *n = pki::time(u);
            s
        }
        _ => match &mut n.body {
            der::Body::Raw(b) => {
                b.extend(std::iter::repeat_n(0x41, 1 + rng.below(200)));
                format!("grow@{at}")
            }
            der::Body::Children(c) => {
                c.push(Tlv::raw(0x05, vec![]));
                format!("addnull@{at}")
            }
        },
    }
}

impl Generator {
    pub fn new(dir: &Path, seed: u64) -> Self {
        let read = |p: &str| fs::read(dir.join(p)).unwrap();
        let key = |n: &str| Key::load_or_create(&dir.join("keys"), n);
        let root_der = read("certs/root.der");
        let us1_der = read("certs/intermediate_us1.der");
        Generator {
            rng: Rng(seed),
            payload: read("payloads/ffe_precomputed.json"),
            root: Issuer::from_cert(&root_der, key("root")),
            us1: Issuer::from_cert(&us1_der, key("intermediate_us1")),
            leaf_valid_der: read("certs/leaf_valid.der"),
            root_der,
            us1_der,
            leaf_key: key("leaf_valid"),
            ca_key: Key::load_or_create(&dir.join("keys/edge"), "edge_ca_1"),
        }
    }

    fn base_input(&self, certs: Vec<Vec<u8>>, cert_id: &[u8], sig: &[u8]) -> Input {
        Input {
            id: String::new(),
            trusted_roots: vec![self.root_der.clone()],
            certs,
            endpoint_hostname: ENDPOINT.into(),
            verification_time_unix: TIME,
            payload: self.payload.clone(),
            detached_signature: envelope(cert_id, sig),
        }
    }

    fn leaf_spec(&self, iss: &Issuer) -> Spec {
        Spec::leaf("FFE signer (fuzz)", ENDPOINT, self.leaf_key.spki.clone(), &pki::key_id(&self.leaf_key.spki), iss)
    }

    pub fn next(&mut self, i: usize) -> Item {
        let kind = self.rng.below(12);
        let (base, mutation, mut input) = match kind {
            0 => self.env_bytes(),
            1 | 2 => self.env_struct(),
            3 => self.sig_der(),
            4 | 5 => self.cert_tree(),
            6 | 7 => self.leaf_spec_mut(),
            8 => self.ca_spec_mut(),
            9 => self.clock(),
            10 => self.host(),
            _ => self.cert_set(),
        };
        input.id = format!("fuzz-{i}");
        Item { input, base, mutation }
    }

    fn valid_core(&self) -> (Vec<u8>, Vec<u8>) {
        (der::ski(&self.leaf_valid_der).unwrap(), self.leaf_key.sign(&self.payload))
    }

    fn core_input(&self, env: Vec<u8>) -> Input {
        let mut inp = self.base_input(vec![self.leaf_valid_der.clone(), self.us1_der.clone()], &[], &[]);
        inp.detached_signature = env;
        inp
    }

    fn env_bytes(&mut self) -> (String, String, Input) {
        let (cid, sig) = self.valid_core();
        let mut env = envelope(&cid, &sig);
        let mut m = vec![];
        for _ in 0..1 + self.rng.below(3) {
            match self.rng.below(4) {
                0 if !env.is_empty() => {
                    let p = self.rng.below(env.len());
                    env[p] ^= 1 << self.rng.below(8);
                    m.push(format!("flip{p}"));
                }
                1 if !env.is_empty() => {
                    let p = self.rng.below(env.len());
                    env[p] = *self.rng.pick(&[0x00, 0x01, 0x7f, 0x80, 0xff, 0x0a, 0x12]);
                    m.push(format!("set{p}"));
                }
                2 => {
                    let p = self.rng.below(env.len() + 1);
                    env.insert(p, (self.rng.next() & 0xff) as u8);
                    m.push(format!("insert{p}"));
                }
                _ if !env.is_empty() => {
                    let p = self.rng.below(env.len());
                    env.remove(p);
                    m.push(format!("delete{p}"));
                }
                _ => {}
            }
        }
        ("core/valid".into(), format!("env_bytes:{}", m.join(",")), self.core_input(env))
    }

    fn env_struct(&mut self) -> (String, String, Input) {
        let (cid, sig) = self.valid_core();
        let r = &mut self.rng;
        let cid_v: Vec<u8> = match r.below(6) {
            0 => cid.clone(),
            1 => cid[..r.below(cid.len() + 1)].to_vec(),
            2 => [&cid[..], &vec![0u8; r.below(60)][..]].concat(),
            3 => vec![0xab; *r.pick(&[0usize, 1, 15, 16, 17, 63, 64, 65, 200])],
            _ => cid.clone(),
        };
        let sig_v: Vec<u8> = match r.below(6) {
            0 => sig[..r.below(sig.len() + 1)].to_vec(),
            1 => vec![0x30; *r.pick(&[0usize, 1, 8, 119, 120, 121, 255, 300])],
            _ => sig.clone(),
        };
        let mut fields: Vec<Vec<u8>> = vec![];
        let mut desc = vec![];
        let enc_field = |r: &mut Rng, f: u64, v: &[u8], desc: &mut Vec<String>| -> Vec<u8> {
            let mut o = vec![];
            match r.below(8) {
                0 => {
                    // Non-minimal length varint with k bytes.
                    let k = 2 + r.below(9);
                    o.push((f << 3 | 2) as u8);
                    let mut n = v.len() as u64;
                    for j in 0..k {
                        let b = (n & 0x7f) as u8;
                        n >>= 7;
                        o.push(if j + 1 < k { b | 0x80 } else { b });
                    }
                    desc.push(format!("f{f}len{k}bytes"));
                }
                1 => {
                    let big = *r.pick(&[1u64 << 31, (1 << 31) + v.len() as u64, (1 << 32) + v.len() as u64, (1 << 63) + v.len() as u64, u64::MAX, v.len() as u64 + 1]);
                    pb_varint(&mut o, f << 3 | 2);
                    pb_varint(&mut o, big);
                    desc.push(format!("f{f}len{big}"));
                }
                2 => {
                    pb_varint(&mut o, f << 3 | *r.pick(&[0u64, 1, 3, 4, 5, 6, 7]));
                    desc.push(format!("f{f}wiretype"));
                }
                3 => {
                    pb_varint(&mut o, (1u64 << 32 | f) << 3 | 2);
                    pb_varint(&mut o, v.len() as u64);
                    desc.push(format!("f{f}key2^32"));
                }
                _ => {
                    pb_bytes(&mut o, f, v);
                    return o;
                }
            }
            o.extend_from_slice(v);
            o
        };
        fields.push(enc_field(r, 1, &cid_v, &mut desc));
        fields.push(enc_field(r, 2, &sig_v, &mut desc));
        for _ in 0..r.below(3) {
            let mut u = vec![];
            match r.below(6) {
                0 => { pb_varint(&mut u, 3 << 3); pb_varint(&mut u, r.next()); desc.push("unk_varint".into()); }
                1 => { pb_varint(&mut u, 4 << 3 | 1); u.extend([1u8; 8]); desc.push("unk_fixed64".into()); }
                2 => { pb_varint(&mut u, 5 << 3 | 5); u.extend([1u8; 4]); desc.push("unk_fixed32".into()); }
                3 => { pb_bytes(&mut u, 1 + r.below(1 << 20) as u64, &vec![0x5a; r.below(5000)]); desc.push("unk_bytes".into()); }
                4 => { pb_varint(&mut u, 6 << 3 | 3); pb_varint(&mut u, 6 << 3 | 4); desc.push("unk_group".into()); }
                _ => { let f = *r.pick(&[1u64, 2]); pb_bytes(&mut u, f, if f == 1 { &cid } else { &sig }); desc.push(format!("dup_f{f}")); }
            }
            let p = r.below(fields.len() + 1);
            fields.insert(p, u);
        }
        if r.chance(20) {
            fields.swap(0, 1);
            desc.push("swap".into());
        }
        let mut env = fields.concat();
        if r.chance(10) && !env.is_empty() {
            let k = r.below(env.len());
            env.truncate(k);
            desc.push(format!("truncate{k}"));
        }
        ("core/valid".into(), format!("env_struct:{}", desc.join(",")), self.core_input(env))
    }

    fn sig_der(&mut self) -> (String, String, Input) {
        let (cid, sig) = self.valid_core();
        let mut t = to_tlv(&El::parse(&sig).unwrap());
        let m = mutate_tree(&mut self.rng, &mut t);
        ("core/valid".into(), format!("sig_der:{m}"), self.core_input(envelope(&cid, &t.encode())))
    }

    /// A tree mutation of the leaf (70%) or the intermediate. A change inside
    /// the TBS is re-signed by the issuer.
    fn cert_tree(&mut self) -> (String, String, Input) {
        let leaf_target = self.rng.chance(70);
        let (der_in, issuer) = if leaf_target { (self.leaf_valid_der.clone(), &self.us1) } else { (self.us1_der.clone(), &self.root) };
        let mut t = to_tlv(&El::parse(&der_in).unwrap());
        let m = mutate_tree(&mut self.rng, &mut t);
        let resign = m.contains("@[0") && self.rng.chance(85);
        let out = if resign {
            let tbs = t.children_mut()[0].encode();
            let sig = issuer.key.sign(&tbs);
            pki::cert_from_parts(Tlv::verbatim(tbs), pki::alg(pki::OID_ECDSA_SHA256), &sig).encode()
        } else {
            t.encode()
        };
        let (cid, sig) = self.valid_core();
        let certs = if leaf_target { vec![out, self.us1_der.clone()] } else { vec![self.leaf_valid_der.clone(), out] };
        let what = if leaf_target { "leaf" } else { "intermediate" };
        ("core/valid".into(), format!("cert_tree:{what}:{m}{}", if resign { ":resigned" } else { "" }), self.base_input(certs, &cid, &sig))
    }

    fn random_ext(&mut self, leaf: bool) -> (Ext, String) {
        let r = &mut self.rng;
        match r.below(10) {
            0 => {
                let ca = r.chance(50);
                let pl = if r.chance(50) { Some(integer_raw(r.pick(&edge_ints()))) } else { None };
                let d = format!("bc(ca={ca},pl={:?})", pl.as_ref().map(|t| hex::encode(t.encode())));
                (ext_basic_constraints(ca, pl), d)
            }
            1 => {
                let b = (r.next() & 0xff) as u8;
                let u = r.below(8) as u8;
                (pki::ext_key_usage(b, u), format!("ku({b:02x},{u})"))
            }
            2 => {
                let all = [pki::OID_EKU_CODE_SIGNING, pki::OID_EKU_SERVER_AUTH, "2.5.29.37.0", "1.3.6.1.5.5.7.3.2", "1.3.6.1.5.5.7.3.3.1"];
                let n = r.below(4);
                let o: Vec<&str> = (0..n).map(|_| *r.pick(&all)).collect();
                (ext_eku(&o), format!("eku({})", o.join("+")))
            }
            3 => {
                let names = ["config.datadoghq.com", "CONFIG.DATADOGHQ.COM", "config.datadoghq.com.", "*.datadoghq.com", "*.com", "config.datadoghq.co", "config..datadoghq.com", "", "config.datadoghq.com\u{0}", "xn--config.datadoghq.com", "*fig.datadoghq.com", "config.datadoghq.com.evil", "*.*.com"];
                let n = 1 + r.below(2);
                let s: Vec<&str> = (0..n).map(|_| *r.pick(&names)).collect();
                (ext_san_dns(&s), format!("san({})", s.join("|")))
            }
            4 => {
                let d = *r.pick(&["datadoghq.com", ".datadoghq.com", "com", "datadoghq.eu", "", "DATADOGHQ.COM", "config.datadoghq.com"]);
                (pki::ext_name_constraints_dns(d), format!("nc({d})"))
            }
            5 => (Ext { oid: "1.2.3.4.5".into(), critical: r.chance(50), value: Tlv::raw(0x05, vec![]) }, "unknown_ext".into()),
            6 => {
                let mut e = pki::ext_san_dns(&[ENDPOINT]);
                e.critical = true;
                (e, "san_critical".into())
            }
            7 => {
                let mut e = ext_eku(&[pki::OID_EKU_CODE_SIGNING]);
                e.critical = true;
                (e, "eku_critical".into())
            }
            8 => (Ext { oid: "2.5.29.17".into(), critical: false, value: Tlv::seq(vec![Tlv::raw(0x87, vec![127, 0, 0, 1])]) }, "san_ip".into()),
            _ => {
                let _ = leaf;
                (Ext { oid: "2.5.29.19".into(), critical: r.chance(50), value: Tlv::seq(vec![]) }, "bc_empty".into())
            }
        }
    }

    fn random_validity(&mut self, s: &mut Spec) -> String {
        let r = &mut self.rng;
        let nb = *r.pick(&edge_times());
        let na = *r.pick(&edge_times());
        let enc = |r: &mut Rng, u: i64| -> Tlv {
            match r.below(4) {
                0 => {
                    let t = time::OffsetDateTime::from_unix_timestamp(u).unwrap();
                    gen_time(&format!("{:04}{:02}{:02}{:02}{:02}{:02}Z", t.year(), t.month() as u8, t.day(), t.hour(), t.minute(), t.second()))
                }
                1 if (1950..2050).contains(&time::OffsetDateTime::from_unix_timestamp(u).unwrap().year()) => pki::time(u),
                1 => utc_time("491231235959Z"),
                _ => pki::time(u),
            }
        };
        s.not_before = enc(r, nb);
        s.not_after = enc(r, na);
        format!("validity({nb},{na})")
    }

    fn leaf_spec_mut(&mut self) -> (String, String, Input) {
        let mut s = self.leaf_spec(&self.us1);
        let mut d = vec![];
        for _ in 0..1 + self.rng.below(3) {
            match self.rng.below(6) {
                0 => d.push(self.random_validity(&mut s)),
                1 => {
                    let v = self.rng.pick(&edge_ints()).clone();
                    d.push(format!("serial({})", hex::encode(&v)));
                    s.serial = integer_raw(&v);
                }
                2 => {
                    let oid = self.rng.pick(&["2.5.29.19", "2.5.29.15", "2.5.29.37", "2.5.29.17", "2.5.29.14", "2.5.29.35"]).to_string();
                    d.push(format!("drop({oid})"));
                    s.remove_ext(&oid);
                }
                3 => {
                    let (e, n) = self.random_ext(true);
                    d.push(format!("dup:{n}"));
                    s.extensions.push(e);
                }
                _ => {
                    let (e, n) = self.random_ext(true);
                    d.push(n);
                    s.set_ext(e);
                }
            }
        }
        let leaf = pki::issue(&s, &self.us1);
        let cid = der::ski(&leaf).unwrap_or_else(|| pki::key_id(&self.leaf_key.spki));
        let sig = self.leaf_key.sign(&self.payload);
        let mut inp = self.base_input(vec![leaf, self.us1_der.clone()], &cid, &sig);
        if self.rng.chance(30) {
            inp.verification_time_unix = *self.rng.pick(&edge_times()) as u64;
        }
        ("fresh leaf under intermediate_us1".into(), format!("leaf_spec:{}", d.join(",")), inp)
    }

    /// A fresh CA (key edge_ca_1) under the root, with changed fields, and a
    /// leaf (and sometimes a sub-CA) under it.
    fn ca_spec_mut(&mut self) -> (String, String, Input) {
        let subject = pki::name("Spike Fuzz CA");
        let ski = pki::key_id(&self.ca_key.spki);
        let mut s = Spec::ca("unused", self.ca_key.spki.clone(), &ski, &self.root);
        s.subject = subject.clone();
        let mut d = vec![];
        for _ in 0..1 + self.rng.below(3) {
            match self.rng.below(4) {
                0 => {
                    let v = self.rng.pick(&edge_ints()).clone();
                    d.push(format!("pathlen({})", hex::encode(&v)));
                    s.set_ext(ext_basic_constraints(true, Some(integer_raw(&v))));
                }
                1 => d.push(self.random_validity(&mut s)),
                _ => {
                    let (e, n) = self.random_ext(false);
                    d.push(n);
                    s.set_ext(e);
                }
            }
        }
        let ca = pki::issue(&s, &self.root);
        let iss = Issuer { subject: subject.encode(), ski: ski.clone(), key: Key::from_rcgen(&rcgen::KeyPair::from_pem(&self.ca_key.pkcs8_pem).unwrap()) };
        let mut certs = vec![];
        let leaf = if self.rng.chance(40) {
            // A sub-CA (intermediate_us1 key) under the fuzz CA.
            let sub_subject = pki::name("Spike Fuzz sub-CA");
            let mut sub = Spec::ca("unused", self.us1.key.spki.clone(), &self.us1.ski, &iss);
            sub.subject = sub_subject.clone();
            certs.push(pki::issue(&sub, &iss));
            d.push("subca".into());
            let sub_iss = Issuer { subject: sub_subject.encode(), ski: self.us1.ski.clone(), key: Key::from_rcgen(&rcgen::KeyPair::from_pem(&self.us1.key.pkcs8_pem).unwrap()) };
            pki::issue(&self.leaf_spec(&sub_iss), &sub_iss)
        } else {
            pki::issue(&self.leaf_spec(&iss), &iss)
        };
        certs.insert(0, leaf);
        certs.push(ca);
        let sig = self.leaf_key.sign(&self.payload);
        let mut inp = self.base_input(certs, &pki::key_id(&self.leaf_key.spki), &sig);
        if self.rng.chance(30) {
            inp.verification_time_unix = *self.rng.pick(&edge_times()) as u64;
        }
        ("fresh CA under root".into(), format!("ca_spec:{}", d.join(",")), inp)
    }

    fn clock(&mut self) -> (String, String, Input) {
        let (cid, sig) = self.valid_core();
        let mut inp = self.core_input(envelope(&cid, &sig));
        let t = match self.rng.below(3) {
            0 => *self.rng.pick(&edge_times()) as u64,
            1 => (*self.rng.pick(&[1735689600i64, 2019686400]) + self.rng.below(5) as i64 - 2) as u64,
            _ => *self.rng.pick(&[9007199254740u64, 9007199254741, 9223372036854775, 1 << 40]),
        };
        inp.verification_time_unix = t;
        ("core/valid".into(), format!("clock:{t}"), inp)
    }

    fn host(&mut self) -> (String, String, Input) {
        let (cid, sig) = self.valid_core();
        let mut inp = self.core_input(envelope(&cid, &sig));
        let h = *self.rng.pick(&["CONFIG.DATADOGHQ.COM", "config.datadoghq.com.", "config.datadoghq.com..", "", ".", "config.datadoghq.co", "onfig.datadoghq.com", "127.0.0.1", "::1", "config.datadoghq.com ", "conFig.datadoghq.com", "config_x.datadoghq.com", "*.datadoghq.com", "datadoghq.com", "xn--cnfig-1ta.datadoghq.com"]);
        inp.endpoint_hostname = h.into();
        ("core/valid".into(), format!("host:{h:?}"), inp)
    }

    fn cert_set(&mut self) -> (String, String, Input) {
        let (cid, sig) = self.valid_core();
        let mut inp = self.core_input(envelope(&cid, &sig));
        let m = match self.rng.below(6) {
            0 => { inp.certs.reverse(); "reverse" }
            1 => { inp.certs.push(self.leaf_valid_der.clone()); "dup_leaf" }
            2 => { inp.certs.push(self.root_der.clone()); "add_root" }
            3 => { inp.certs = vec![self.leaf_valid_der.clone(), self.root_der.clone()]; "root_as_intermediate" }
            4 => { inp.trusted_roots.push(self.us1_der.clone()); "us1_trusted" }
            _ => { inp.trusted_roots = vec![self.us1_der.clone()]; "only_us1_trusted" }
        };
        ("core/valid".into(), format!("cert_set:{m}"), inp)
    }
}
