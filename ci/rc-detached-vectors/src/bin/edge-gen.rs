//! Generates the integer and encoding edge groups in `groups/`.
//!
//! The cases reuse the core PKI (`root`, `intermediate_us1`, `leaf_valid`)
//! and the keys in `keys/`. New CA keys go to `keys/edge/`. Each `expected`
//! value is the libdd-rc result from `oracle::run`.
//!
//! ```text
//! cargo run --bin edge-gen -- response-signing/rc-detached
//! ```

use std::{fs, path::{Path, PathBuf}};

use rcvectors::{
    case::{Defaults, GroupCase, GroupFile, b64, envelope, pb_bytes, pb_varint, record, write_group},
    der::{Len, Tlv, integer_raw, uint_content},
    oracle::{self, Input},
    pki::{self, Ext, Issuer, Key, Spec, ext_aki, ext_basic_constraints, ext_ski, gen_time, utc_time},
};
use serde_json::{Map, Value, json};

const ENDPOINT: &str = "config.datadoghq.com";
const CORE_TIME: u64 = 1796083200; // 2026-12-01T00:00:00Z
const PAYLOAD: &str = "payloads/ffe_precomputed.json";

/// P-256 group order n.
const N: [u8; 32] = hex_literal("ffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551");

const fn hex_literal(s: &str) -> [u8; 32] {
    let b = s.as_bytes();
    let mut out = [0u8; 32];
    let mut i = 0;
    while i < 32 {
        let h = (b[2 * i] as char).to_digit(16).unwrap() as u8;
        let l = (b[2 * i + 1] as char).to_digit(16).unwrap() as u8;
        out[i] = h << 4 | l;
        i += 1;
    }
    out
}

struct Ctx {
    dir: PathBuf,
    payload: Vec<u8>,
    root_der: Vec<u8>,
    us1_der: Vec<u8>,
    leaf_valid_der: Vec<u8>,
    root: Issuer,
    us1: Issuer,
    leaf_key: Key,
    root_long_der: Vec<u8>,
    root_long: Issuer,
    ca_keys: Vec<Key>,
}

/// One case before the oracle runs.
struct Draft {
    name: String,
    description: String,
    certs: Vec<String>,
    certs_der: Vec<Vec<u8>>,
    roots: Option<Vec<String>>,
    time: Option<u64>,
    payload: PayloadSrc,
    envelope: Vec<u8>,
    info: Map<String, Value>,
}

#[derive(Clone)]
enum PayloadSrc {
    File(&'static str),
    Repeat(u8, usize),
}

impl Ctx {
    fn new(dir: &Path) -> Self {
        let read = |p: &str| fs::read(dir.join(p)).unwrap_or_else(|e| panic!("{p}: {e}"));
        let key = |n: &str| Key::load_or_create(&dir.join("keys"), n);
        let root_der = read("certs/root.der");
        let us1_der = read("certs/intermediate_us1.der");
        let root = Issuer::from_cert(&root_der, key("root"));
        let us1 = Issuer::from_cert(&us1_der, key("intermediate_us1"));
        let ca_keys = (1..=8).map(|i| Key::load_or_create(&dir.join("keys/edge"), &format!("edge_ca_{i}"))).collect();

        // The core root again, with the same key, name and SKI, valid from 1970
        // to 9998. The clock cases trust it, so that anchor validity never
        // decides a clock case.
        let root_long_der = match fs::read(dir.join("certs/edge/root_long_validity.der")) {
            Ok(d) => d,
            Err(_) => {
                let mut s = Spec::ca("unused", root.key.spki.clone(), &root.ski, &root);
                s.subject = Tlv::verbatim(root.subject.clone());
                s.not_before = utc_time(WIDE_NOT_BEFORE);
                s.not_after = gen_time(WIDE_NOT_AFTER);
                s.extensions = vec![ext_basic_constraints(true, None), pki::ext_key_usage(0x06, 1), ext_ski(&root.ski), ext_aki(&root.ski)];
                let d = pki::issue(&s, &root);
                fs::create_dir_all(dir.join("certs/edge")).unwrap();
                fs::write(dir.join("certs/edge/root_long_validity.der"), &d).unwrap();
                d
            }
        };
        let root_long = Issuer::from_cert(&root_long_der, key("root"));
        Ctx {
            dir: dir.to_path_buf(),
            payload: read(PAYLOAD),
            leaf_valid_der: read("certs/leaf_valid.der"),
            root_der,
            us1_der,
            root,
            us1,
            leaf_key: key("leaf_valid"),
            root_long_der,
            root_long,
            ca_keys,
        }
    }

    fn leaf_ski(&self) -> Vec<u8> {
        pki::key_id(&self.leaf_key.spki)
    }

    /// The edge leaf: like `leaf_valid`, issued by `issuer`, with the leaf key.
    fn leaf_spec(&self, issuer: &Issuer) -> Spec {
        Spec::leaf("FFE signer (edge)", ENDPOINT, self.leaf_key.spki.clone(), &self.leaf_ski(), issuer)
    }

    fn ca_issuer(&self, i: usize, subject: &Tlv, ski: &[u8]) -> Issuer {
        Issuer { subject: subject.encode(), ski: ski.to_vec(), key: clone_key(&self.ca_keys[i]) }
    }

    fn sig(&self) -> Vec<u8> {
        self.leaf_key.sign(&self.payload)
    }

    fn draft(&self, name: &str, desc: &str) -> Draft {
        Draft {
            name: name.into(),
            description: desc.into(),
            certs: vec![],
            certs_der: vec![],
            roots: None,
            time: None,
            payload: PayloadSrc::File(PAYLOAD),
            envelope: envelope(&self.leaf_ski(), &self.sig()),
            info: Map::new(),
        }
    }

    /// A draft with `leaf` under `intermediate_us1`.
    fn under_us1(&self, name: &str, desc: &str, leaf: Vec<u8>) -> Draft {
        let mut d = self.draft(name, desc);
        d.certs_der = vec![leaf];
        d.certs = vec!["certs/intermediate_us1.der".into()];
        d
    }

    fn payload_bytes(&self, p: &PayloadSrc) -> Vec<u8> {
        match p {
            PayloadSrc::File(f) => fs::read(self.dir.join(f)).unwrap(),
            PayloadSrc::Repeat(b, n) => vec![*b; *n],
        }
    }

    fn finish(&self, d: Draft) -> GroupCase {
        let roots = d.roots.clone().unwrap_or_else(|| vec!["certs/root.der".into()]);
        let mut certs: Vec<Vec<u8>> = d.certs.iter().map(|c| fs::read(self.dir.join(c)).unwrap()).collect();
        certs.extend(d.certs_der.iter().cloned());
        let input = Input {
            id: d.name.clone(),
            trusted_roots: roots.iter().map(|r| fs::read(self.dir.join(r)).unwrap()).collect(),
            certs,
            endpoint_hostname: ENDPOINT.into(),
            verification_time_unix: d.time.unwrap_or(CORE_TIME),
            payload: self.payload_bytes(&d.payload),
            detached_signature: d.envelope.clone(),
        };
        let out = oracle::run(&input);
        let mut c = GroupCase {
            name: d.name,
            description: d.description,
            certs: d.certs,
            certs_b64: d.certs_der.iter().map(|x| b64(x)).collect(),
            trusted_roots: d.roots,
            verification_time_unix: d.time,
            detached_signature_b64: b64(&d.envelope),
            info: d.info,
            ..Default::default()
        };
        match d.payload {
            PayloadSrc::File(f) => c.payload_file = Some(f.into()),
            PayloadSrc::Repeat(b, n) => {
                c.payload_repeat = Some(rcvectors::case::PayloadRepeat { byte_hex: format!("{b:02x}"), count: n })
            }
        }
        record(&mut c, &out);
        c
    }
}

fn clone_key(k: &Key) -> Key {
    Key::from_rcgen(&rcgen::KeyPair::from_pem(&k.pkcs8_pem).unwrap())
}

fn group(name: &str, description: &str, cases: Vec<GroupCase>) -> GroupFile {
    GroupFile {
        group: name.into(),
        description: description.into(),
        source: None,
        mode: "verify".into(),
        defaults: Defaults {
            trusted_roots: vec!["certs/root.der".into()],
            endpoint_hostname: ENDPOINT.into(),
            verification_time_unix: CORE_TIME,
        },
        cases,
    }
}

fn info(d: &mut Draft, k: &str, v: impl Into<Value>) {
    d.info.insert(k.into(), v.into());
}

// --- envelope ---------------------------------------------------------------

fn envelope_group(cx: &Ctx) -> Vec<GroupCase> {
    let cid = rcvectors::der::ski(&cx.leaf_valid_der).unwrap();
    let sig = cx.leaf_key.sign(&cx.payload);
    let out = std::cell::RefCell::new(vec![]);
    let add = |name: &str, desc: &str, env: Vec<u8>| {
        let mut d = cx.draft(name, desc);
        d.certs = vec!["certs/leaf_valid.der".into(), "certs/intermediate_us1.der".into()];
        d.envelope = env;
        out.borrow_mut().push(cx.finish(d));
    };
    let canon = envelope(&cid, &sig);
    let f1 = |v: &[u8]| { let mut o = vec![]; pb_bytes(&mut o, 1, v); o };
    let f2 = |v: &[u8]| { let mut o = vec![]; pb_bytes(&mut o, 2, v); o };
    let cat = |parts: &[&[u8]]| parts.concat();

    add("envelope_canonical", "The canonical envelope: field 1, then field 2.", canon.clone());
    add("envelope_fields_swapped", "Field 2 (signature) comes before field 1 (cert_id).", cat(&[&f2(&sig), &f1(&cid)]));
    add("envelope_cert_id_repeated_last_valid", "cert_id occurs two times. The first value is 20 bytes of 0xAB, the last value is the real SKI. Protobuf keeps the last value.", cat(&[&f1(&[0xab; 20]), &f1(&cid), &f2(&sig)]));
    add("envelope_cert_id_repeated_first_valid", "cert_id occurs two times. The first value is the real SKI, the last value is 20 bytes of 0xAB.", cat(&[&f1(&cid), &f1(&[0xab; 20]), &f2(&sig)]));
    add("envelope_signature_repeated_last_valid", "signature occurs two times. The first value is 64 bytes of 0x42, the last value is valid.", cat(&[&f1(&cid), &f2(&[0x42; 64]), &f2(&sig)]));
    add("envelope_signature_repeated_first_valid", "signature occurs two times. The first value is valid, the last value is 64 bytes of 0x42.", cat(&[&f1(&cid), &f2(&sig), &f2(&[0x42; 64])]));
    add("envelope_cert_id_repeated_last_empty", "cert_id occurs two times. The last value is empty.", cat(&[&f1(&cid), &f2(&sig), &f1(&[])]));

    // Unknown fields of each wire type.
    let mut u = vec![]; pb_varint(&mut u, 3 << 3); pb_varint(&mut u, 300);
    add("envelope_unknown_varint_field", "Unknown field 3 (varint) before the known fields.", cat(&[&u, &canon]));
    let mut u = vec![]; pb_varint(&mut u, 4 << 3 | 1); u.extend([7u8; 8]);
    add("envelope_unknown_fixed64_field", "Unknown field 4 (fixed64) after the known fields.", cat(&[&canon, &u]));
    let mut u = vec![]; pb_varint(&mut u, 5 << 3 | 5); u.extend([7u8; 4]);
    add("envelope_unknown_fixed32_field", "Unknown field 5 (fixed32) between the known fields.", cat(&[&f1(&cid), &u, &f2(&sig)]));
    let mut u = vec![]; pb_bytes(&mut u, 15, b"unknown");
    add("envelope_unknown_bytes_field", "Unknown field 15 (length-delimited).", cat(&[&canon, &u]));
    let mut u = vec![]; pb_bytes(&mut u, (1 << 29) - 1, b"x");
    add("envelope_unknown_max_field_number", "Unknown field number 2^29-1, the largest valid number.", cat(&[&canon, &u]));
    let mut u = vec![]; pb_varint(&mut u, (1u64 << 29) << 3 | 2); pb_varint(&mut u, 1); u.push(b'x');
    add("envelope_field_number_2_29", "Field number 2^29, one more than the largest valid number.", cat(&[&canon, &u]));
    let mut u = vec![]; pb_varint(&mut u, (1u64 << 32 | 1) << 3 | 2); pb_varint(&mut u, 1); u.push(b'x');
    add("envelope_field_number_2_32_plus_1", "Field number 2^32+1. A 32-bit truncation gives field 1.", cat(&[&canon, &u]));
    add("envelope_field_number_0", "A field with number 0 (key 0x02).", cat(&[&canon, &[0x02, 0x01, 0x00]]));
    let mut u = vec![]; pb_varint(&mut u, 6 << 3 | 3); pb_varint(&mut u, 7 << 3); pb_varint(&mut u, 1); pb_varint(&mut u, 6 << 3 | 4);
    add("envelope_unknown_group_field", "Unknown field 6 as a group (wire types 3 and 4) that holds a varint field.", cat(&[&canon, &u]));
    let mut u = vec![]; pb_varint(&mut u, 6 << 3 | 3);
    add("envelope_unterminated_group", "Unknown field 6 starts a group that does not end.", cat(&[&canon, &u]));
    let mut u = vec![]; pb_varint(&mut u, 6 << 3 | 4);
    add("envelope_lone_end_group", "An end-group key with no start-group key.", cat(&[&canon, &u]));
    add("envelope_wire_type_6", "Unknown field 6 with the reserved wire type 6.", cat(&[&canon, &[6 << 3 | 6, 0]]));
    add("envelope_wire_type_7", "Unknown field 6 with the reserved wire type 7.", cat(&[&canon, &[6 << 3 | 7, 0]]));

    // Wrong wire types for known fields.
    let mut w = vec![]; pb_varint(&mut w, 1 << 3); pb_varint(&mut w, 5);
    add("envelope_cert_id_wire_type_varint", "Field 1 has wire type 0 (varint), not 2.", cat(&[&w, &canon]));
    let mut w = vec![]; pb_varint(&mut w, 2 << 3 | 5); w.extend([0u8; 4]);
    add("envelope_signature_wire_type_fixed32", "Field 2 has wire type 5 (fixed32), not 2.", cat(&[&canon, &w]));
    let mut w = vec![]; pb_varint(&mut w, 1 << 3 | 3); pb_varint(&mut w, 1 << 3 | 4);
    add("envelope_cert_id_as_group", "Field 1 is an empty group.", cat(&[&canon, &w]));

    // Varint forms of the length of field 1.
    let lenvar = |bytes: &[u8]| { let mut o = vec![0x0a]; o.extend_from_slice(bytes); o.extend_from_slice(&cid); o.extend(f2(&sig)); o };
    let n = cid.len() as u8;
    add("envelope_length_overlong_2_bytes", "The cert_id length is a 2-byte varint (non-minimal).", lenvar(&[n | 0x80, 0x00]));
    add("envelope_length_overlong_5_bytes", "The cert_id length is a 5-byte varint (non-minimal).", lenvar(&[n | 0x80, 0x80, 0x80, 0x80, 0x00]));
    add("envelope_length_overlong_10_bytes", "The cert_id length is a 10-byte varint (non-minimal). The 10th byte is 0x00.", lenvar(&[n | 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x00]));
    add("envelope_length_overlong_11_bytes", "The cert_id length is an 11-byte varint.", lenvar(&[n | 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x00]));
    add("envelope_length_10th_byte_01", "The cert_id length is a 10-byte varint with bit 63 set (2^63 + 20).", lenvar(&[n | 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x01]));
    add("envelope_length_10th_byte_02", "The cert_id length is a 10-byte varint whose value is more than 64 bits.", lenvar(&[n | 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x02]));
    let big = |name: &str, desc: &str, v: u64| {
        let mut o = vec![0x0a]; pb_varint(&mut o, v); o.extend_from_slice(&cid); o.extend(f2(&sig));
        let mut d = cx.draft(name, desc);
        d.certs = vec!["certs/leaf_valid.der".into(), "certs/intermediate_us1.der".into()];
        d.envelope = o;
        info(&mut d, "varint_value", v.to_string());
        out.borrow_mut().push(cx.finish(d));
    };
    big("envelope_length_2_31", "The cert_id length is 2^31. A signed 32-bit length is negative.", 1 << 31);
    big("envelope_length_2_31_plus_20", "The cert_id length is 2^31+20.", (1 << 31) + 20);
    big("envelope_length_2_32_plus_20", "The cert_id length is 2^32+20. A 32-bit truncation gives 20, the real length.", (1 << 32) + 20);
    big("envelope_length_2_63_plus_20", "The cert_id length is 2^63+20. A signed 64-bit length is negative.", (1 << 63) + 20);
    big("envelope_length_2_64_minus_1", "The cert_id length is 2^64-1.", u64::MAX);
    big("envelope_length_past_end", "The cert_id length is one byte more than the remaining bytes.", (canon.len() - 2 + 1) as u64);
    let key = |name: &str, desc: &str, k: &[u8]| {
        let mut o = k.to_vec(); pb_varint(&mut o, cid.len() as u64); o.extend_from_slice(&cid); o.extend(f2(&sig));
        let mut d = cx.draft(name, desc);
        d.certs = vec!["certs/leaf_valid.der".into(), "certs/intermediate_us1.der".into()];
        d.envelope = o;
        out.borrow_mut().push(cx.finish(d));
    };
    key("envelope_key_overlong_2_bytes", "The key of field 1 is a 2-byte varint (0x8a 0x00).", &[0x8a, 0x00]);
    key("envelope_key_overlong_10_bytes", "The key of field 1 is a 10-byte varint.", &[0x8a, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x00]);
    key("envelope_key_2_35_plus_field_1", "The key varint is (2^32 + 1) << 3 | 2. A 32-bit truncation gives field 1.", &{ let mut k = vec![]; pb_varint(&mut k, (1u64 << 35) | 0x0a); k });

    // Truncation and missing fields.
    for (cut, what) in [(1, "after the first key"), (2, "after the first length"), (10, "inside cert_id"), (canon.len() - 1, "one byte before the end")] {
        add(&format!("envelope_truncated_at_{cut}"), &format!("The envelope is cut {what} ({cut} bytes)."), canon[..cut].to_vec());
    }
    add("envelope_truncated_in_length_varint", "The envelope ends inside a multi-byte length varint.", vec![0x0a, 0x94]);
    add("envelope_empty", "The envelope has zero bytes.", vec![]);
    add("envelope_only_cert_id", "The envelope has no signature field.", f1(&cid));
    add("envelope_only_signature", "The envelope has no cert_id field.", f2(&sig));
    add("envelope_signature_empty", "The signature field is present with zero bytes.", cat(&[&f1(&cid), &f2(&[])]));
    add("envelope_trailing_zero_byte", "One 0x00 byte after the last field.", cat(&[&canon, &[0]]));
    add("envelope_large_unknown_field", "An unknown field of 8192 bytes after the known fields.", cat(&[&canon, &{ let mut u = vec![]; pb_bytes(&mut u, 9, &[0x5a; 8192]); u }]));

    // cert_id and signature lengths.
    for n in [15usize, 16, 64, 65] {
        let mut id = cid.clone();
        id.resize(n, 0xcd);
        add(&format!("envelope_cert_id_{n}_bytes"), &format!("cert_id has {n} bytes (the SKI, cut or padded with 0xCD). libdd-rc CertId takes 16 to 64 bytes."), envelope(&id, &sig));
    }
    add("envelope_cert_id_0_bytes", "cert_id is present and empty.", envelope(&[], &sig));
    add("envelope_signature_120_bytes", "The signature is 120 bytes of 0x30 (the libdd-rc maximum length).", envelope(&cid, &[0x30; 120]));
    add("envelope_signature_121_bytes", "The signature is 121 bytes of 0x30 (one more than the libdd-rc maximum).", envelope(&cid, &[0x30; 121]));
    add("envelope_signature_121_bytes_unknown_cert_id", "The signature is 121 bytes and cert_id is unknown. The order of the checks decides the error.", envelope(&[0xab; 20], &[0x30; 121]));
    add("envelope_cert_id_65_bytes_signature_121_bytes", "cert_id has 65 bytes and the signature has 121 bytes. The order of the checks decides the error.", envelope(&[0xab; 65], &[0x30; 121]));
    out.into_inner()
}

// --- DER lengths in the certificate and the signature ------------------------

fn der_group(cx: &Ctx) -> Vec<GroupCase> {
    let encs: Vec<(&str, Len)> = vec![
        ("long_form_1", Len::LongForm(1)),
        ("long_form_2", Len::LongForm(2)),
        ("long_form_3", Len::LongForm(3)),
        ("long_form_4", Len::LongForm(4)),
        ("long_form_5", Len::LongForm(5)),
        ("long_form_8", Len::LongForm(8)),
        ("long_form_9", Len::LongForm(9)),
        ("long_form_0", Len::Raw(vec![0x80 | 0x7f])),
        ("indefinite", Len::Indefinite),
        ("indefinite_no_eoc", Len::IndefiniteNoEoc),
        ("past_end", Len::Delta(1)),
        ("short_by_one", Len::Delta(-1)),
    ];
    // Paths in the TBS tree (see `Spec::tbs`) and what they name.
    let tbs_paths: Vec<(&str, Vec<usize>)> = vec![
        ("tbs", vec![]),
        ("serial", vec![1]),
        ("validity", vec![4]),
        ("subject", vec![5]),
        ("extensions", vec![7]),
        ("san_extension", vec![7, 0, 3]),
    ];
    let mut out = vec![];
    for (pname, path) in &tbs_paths {
        for (ename, enc) in &encs {
            // A long form needs more length bytes than the minimal form, or it
            // is minimal (and so not an edge case).
            let mut tbs = cx.leaf_spec(&cx.us1).tbs();
            pki::set_len(&mut tbs, path, enc.clone());
            let leaf = pki::sign_tbs(&tbs, &cx.us1.key);
            let mut d = cx.under_us1(
                &format!("cert_{pname}_length_{ename}"),
                &format!("The leaf {pname} uses a {} length. The issuer signs the changed TBS bytes.", ename.replace('_', " ")),
                leaf,
            );
            info(&mut d, "length_encoding", format!("{enc:?}"));
            out.push(cx.finish(d));
        }
    }
    // The outer certificate SEQUENCE. The TBS signature stays valid.
    for (ename, enc) in &encs {
        let tbs = cx.leaf_spec(&cx.us1).tbs().encode();
        let sig = cx.us1.key.sign(&tbs);
        let cert = pki::cert_from_parts(Tlv::verbatim(tbs), pki::alg(pki::OID_ECDSA_SHA256), &sig).with_len(enc.clone()).encode();
        let mut d = cx.under_us1(&format!("cert_outer_length_{ename}"), &format!("The outer certificate SEQUENCE uses a {} length.", ename.replace('_', " ")), cert);
        info(&mut d, "length_encoding", format!("{enc:?}"));
        out.push(cx.finish(d));
    }
    // Trailing data after the certificate.
    let good = pki::issue(&cx.leaf_spec(&cx.us1), &cx.us1);
    let mut t = good.clone();
    t.push(0);
    out.push(cx.finish(cx.under_us1("cert_trailing_zero_byte", "One 0x00 byte after the leaf certificate.", t)));
    out.push(cx.finish(cx.under_us1("cert_baseline", "The edge leaf with DER lengths. It must be accepted.", good)));

    // DER lengths in the payload signature (Ecdsa-Sig-Value).
    let sig = cx.sig();
    let (r, s) = split_sig(&sig);
    let sig_with = |outer: Len, rl: Len| {
        Tlv::seq(vec![integer_raw(&r).with_len(rl), integer_raw(&s)]).with_len(outer).encode()
    };
    for (ename, enc) in &encs {
        let mut d = cx.under_us1(&format!("sig_outer_length_{ename}"), &format!("The payload signature SEQUENCE uses a {} length.", ename.replace('_', " ")), pki::issue(&cx.leaf_spec(&cx.us1), &cx.us1));
        d.envelope = envelope(&cx.leaf_ski(), &sig_with(enc.clone(), Len::Der));
        out.push(cx.finish(d));
        let mut d = cx.under_us1(&format!("sig_r_length_{ename}"), &format!("The INTEGER r of the payload signature uses a {} length.", ename.replace('_', " ")), pki::issue(&cx.leaf_spec(&cx.us1), &cx.us1));
        d.envelope = envelope(&cx.leaf_ski(), &sig_with(Len::Der, enc.clone()));
        out.push(cx.finish(d));
    }
    out
}

/// The r and s INTEGER contents of a DER signature.
fn split_sig(sig: &[u8]) -> (Vec<u8>, Vec<u8>) {
    let e = rcvectors::der::El::parse(sig).unwrap();
    let c = e.children();
    (c[0].content.to_vec(), c[1].content.to_vec())
}

fn be32(content: &[u8]) -> [u8; 32] {
    let v: Vec<u8> = content.iter().copied().skip_while(|&b| b == 0).collect();
    let mut out = [0u8; 32];
    out[32 - v.len()..].copy_from_slice(&v);
    out
}

fn sub(a: &[u8; 32], b: &[u8; 32]) -> [u8; 32] {
    let mut out = [0u8; 32];
    let mut borrow = 0i16;
    for i in (0..32).rev() {
        let mut d = a[i] as i16 - b[i] as i16 - borrow;
        borrow = if d < 0 { d += 256; 1 } else { 0 };
        out[i] = d as u8;
    }
    out
}

fn add_be(a: &[u8; 32], b: &[u8; 32]) -> Vec<u8> {
    let mut out = vec![0u8; 33];
    let mut carry = 0u16;
    for i in (0..32).rev() {
        let s = a[i] as u16 + b[i] as u16 + carry;
        out[i + 1] = s as u8;
        carry = s >> 8;
    }
    out[0] = carry as u8;
    out
}

// --- ECDSA r and s ----------------------------------------------------------

fn ecdsa_group(cx: &Ctx) -> Vec<GroupCase> {
    let leaf = pki::issue(&cx.leaf_spec(&cx.us1), &cx.us1);
    let sig = cx.sig();
    let (r, s) = split_sig(&sig);
    let (r32, s32) = (be32(&r), be32(&s));
    let enc = |rc: &[u8], sc: &[u8]| Tlv::seq(vec![integer_raw(rc), integer_raw(sc)]).encode();
    let mut out = vec![];
    let mut add = |name: &str, desc: &str, sig: Vec<u8>| {
        let mut d = cx.under_us1(name, desc, leaf.clone());
        d.envelope = envelope(&cx.leaf_ski(), &sig);
        info(&mut d, "signature_hex", hex::encode(&sig));
        out.push(cx.finish(d));
    };
    add("ecdsa_valid", "A valid signature (the base of this group).", sig.clone());
    let high_s = sub(&N, &s32);
    add("ecdsa_high_s", "s is replaced with n - s. The signature is still mathematically valid.", enc(&r, &uint_content(&high_s)));
    add("ecdsa_r_zero", "r = 0.", enc(&[0], &s));
    add("ecdsa_s_zero", "s = 0.", enc(&r, &[0]));
    add("ecdsa_r_s_zero", "r = 0 and s = 0.", enc(&[0], &[0]));
    add("ecdsa_r_n", "r = n.", enc(&uint_content(&N), &s));
    add("ecdsa_s_n", "s = n.", enc(&r, &uint_content(&N)));
    add("ecdsa_r_plus_n", "r is replaced with r + n (more than 256 bits if r + n >= 2^256).", enc(&uint_content(&add_be(&r32, &N)), &s));
    add("ecdsa_s_plus_n", "s is replaced with s + n.", enc(&r, &uint_content(&add_be(&s32, &N))));
    add("ecdsa_r_one_s_one", "r = 1 and s = 1.", enc(&[1], &[1]));
    add("ecdsa_r_negative", "r has its sign bit set: the leading 0x00 is removed or the top bit is forced.", enc(&{ let mut v = r32.to_vec(); v[0] |= 0x80; v }, &s));
    add("ecdsa_r_minus", "r is the two's complement negative -r.", enc(&neg(&r32), &s));
    add("ecdsa_r_extra_leading_zero", "r has one extra 0x00 byte (non-minimal INTEGER).", enc(&[&[0u8][..], &r].concat(), &s));
    add("ecdsa_s_extra_leading_zeros", "s has two extra 0x00 bytes (non-minimal INTEGER).", enc(&r, &[&[0u8, 0][..], &s].concat()));
    add("ecdsa_r_empty", "r is an INTEGER with no content bytes.", enc(&[], &s));
    add("ecdsa_r_33_bytes_value", "r is 2^256 (33 bytes).", enc(&[&[1u8][..], &[0u8; 32][..]].concat(), &s));
    add("ecdsa_trailing_byte", "One 0x00 byte after the signature SEQUENCE.", [&sig[..], &[0]].concat());
    add("ecdsa_extra_integer", "A third INTEGER in the SEQUENCE.", Tlv::seq(vec![integer_raw(&r), integer_raw(&s), integer_raw(&[1])]).encode());
    add("ecdsa_r_s_swapped", "r and s are swapped.", enc(&s, &r));
    add("ecdsa_raw_p1363", "The signature is r || s (64 bytes, IEEE P1363), not DER.", [&r32[..], &s32[..]].concat());
    add("ecdsa_set_not_sequence", "The outer tag is SET (0x31), not SEQUENCE.", { let mut v = sig.clone(); v[0] = 0x31; v });
    add("ecdsa_r_tag_bit_string", "The tag of r is BIT STRING (0x03), not INTEGER.", Tlv::seq(vec![Tlv::raw(0x03, r.clone()), integer_raw(&s)]).encode());
    out
}

fn neg(v: &[u8; 32]) -> Vec<u8> {
    // Two's complement of the positive value, as a minimal negative INTEGER.
    let mut b: Vec<u8> = [&[0u8][..], &v[..]].concat();
    for x in b.iter_mut() {
        *x = !*x;
    }
    for x in b.iter_mut().rev() {
        let (n, c) = x.overflowing_add(1);
        *x = n;
        if !c {
            break;
        }
    }
    while b.len() > 1 && b[0] == 0xff && b[1] & 0x80 != 0 {
        b.remove(0);
    }
    b
}

// --- integers: pathLen, serial, SKI, AKI -------------------------------------

fn integer_group(cx: &Ctx) -> Vec<GroupCase> {
    let mut out = vec![];
    let ints: Vec<(&str, Vec<u8>)> = vec![
        ("0", vec![0]),
        ("1", vec![1]),
        ("127", vec![0x7f]),
        ("128", vec![0x00, 0x80]),
        ("255", vec![0x00, 0xff]),
        ("256", vec![0x01, 0x00]),
        ("2_31_minus_1", vec![0x7f, 0xff, 0xff, 0xff]),
        ("2_31", vec![0x00, 0x80, 0, 0, 0]),
        ("2_32", vec![0x01, 0, 0, 0, 0]),
        ("2_32_plus_1", vec![0x01, 0, 0, 0, 1]),
        ("2_63", vec![0x00, 0x80, 0, 0, 0, 0, 0, 0, 0]),
        ("2_64", vec![0x01, 0, 0, 0, 0, 0, 0, 0, 0]),
        ("2_64_plus_1", vec![0x01, 0, 0, 0, 0, 0, 0, 0, 1]),
        ("minus_1", vec![0xff]),
        ("minus_128", vec![0x80]),
        ("minus_2_31", vec![0x80, 0, 0, 0]),
        ("non_minimal_1", vec![0x00, 0x01]),
        ("non_minimal_0_5_bytes", vec![0, 0, 0, 0, 0]),
        ("empty", vec![]),
    ];
    // pathLen on a new CA under the root. Shape A: root -> CA(pathLen) -> leaf.
    // Shape B: root -> CA(pathLen) -> CA -> leaf (pathLen 0 must fail).
    let ca_subject = pki::name("Spike Edge CA (pathLen)");
    let ca_ski = pki::key_id(&cx.ca_keys[0].spki);
    let sub_subject = pki::name("Spike Edge sub-CA");
    let sub_ski = pki::key_id(&cx.ca_keys[1].spki);
    for (vname, content) in &ints {
        let mut ca = Spec::ca("unused", cx.ca_keys[0].spki.clone(), &ca_ski, &cx.root);
        ca.subject = ca_subject.clone();
        ca.set_ext(ext_basic_constraints(true, Some(integer_raw(content))));
        let ca_der = pki::issue(&ca, &cx.root);
        let ca_iss = cx.ca_issuer(0, &ca_subject, &ca_ski);
        let leaf = pki::issue(&cx.leaf_spec(&ca_iss), &ca_iss);
        let mut d = cx.draft(&format!("pathlen_{vname}_no_sub_ca"), &format!("root -> CA with pathLenConstraint INTEGER {} -> leaf.", hex::encode(content)));
        d.certs_der = vec![leaf, ca_der.clone()];
        info(&mut d, "integer_hex", hex::encode(content));
        out.push(cx.finish(d));

        let mut sub = Spec::ca("unused", cx.ca_keys[1].spki.clone(), &sub_ski, &ca_iss);
        sub.subject = sub_subject.clone();
        let sub_der = pki::issue(&sub, &ca_iss);
        let sub_iss = cx.ca_issuer(1, &sub_subject, &sub_ski);
        let leaf = pki::issue(&cx.leaf_spec(&sub_iss), &sub_iss);
        let mut d = cx.draft(&format!("pathlen_{vname}_one_sub_ca"), &format!("root -> CA with pathLenConstraint INTEGER {} -> sub-CA -> leaf. A pathLen of 0 forbids the sub-CA.", hex::encode(content)));
        d.certs_der = vec![leaf, sub_der, ca_der];
        info(&mut d, "integer_hex", hex::encode(content));
        out.push(cx.finish(d));
    }

    // Serial numbers on the leaf.
    let serials: Vec<(&str, Vec<u8>)> = vec![
        ("0", vec![0]),
        ("1", vec![1]),
        ("minus_1", vec![0xff]),
        ("minus_2_159", { let mut v = vec![0x80]; v.extend([0u8; 19]); v }),
        ("20_bytes", { let mut v = vec![0x7f]; v.extend([0x11u8; 19]); v }),
        ("20_bytes_value_21_bytes_der", { let mut v = vec![0x00, 0x80]; v.extend([0x11u8; 19]); v }),
        ("21_bytes", { let mut v = vec![0x01]; v.extend([0x11u8; 20]); v }),
        ("32_bytes", { let mut v = vec![0x01]; v.extend([0x11u8; 31]); v }),
        ("non_minimal", vec![0x00, 0x01]),
        ("empty", vec![]),
    ];
    for (vname, content) in &serials {
        let mut s = cx.leaf_spec(&cx.us1);
        s.serial = integer_raw(content);
        let mut d = cx.under_us1(&format!("serial_{vname}"), &format!("The leaf serial is INTEGER {}.", hex::encode(content)), pki::issue(&s, &cx.us1));
        info(&mut d, "integer_hex", hex::encode(content));
        out.push(cx.finish(d));
    }

    // SKI lengths on the leaf. cert_id is the same SKI.
    for n in [0usize, 1, 15, 16, 20, 32, 64, 65] {
        let id: Vec<u8> = (0..n).map(|i| (i as u8).wrapping_mul(7).wrapping_add(0x21)).collect();
        let mut s = cx.leaf_spec(&cx.us1);
        s.set_ext(ext_ski(&id));
        let mut d = cx.under_us1(&format!("ski_{n}_bytes"), &format!("The leaf SKI has {n} bytes. cert_id is the same {n} bytes."), pki::issue(&s, &cx.us1));
        d.envelope = envelope(&id, &cx.sig());
        out.push(cx.finish(d));
    }
    // AKI lengths: a CA with an SKI of n bytes, and a leaf whose AKI is that SKI.
    for n in [0usize, 1, 15, 16, 20, 32, 64, 65] {
        let id: Vec<u8> = (0..n).map(|i| (i as u8).wrapping_mul(13).wrapping_add(0x41)).collect();
        let subject = pki::name("Spike Edge CA (AKI length)");
        let mut ca = Spec::ca("unused", cx.ca_keys[2].spki.clone(), &id, &cx.root);
        ca.subject = subject.clone();
        let ca_der = pki::issue(&ca, &cx.root);
        let iss = cx.ca_issuer(2, &subject, &id);
        let mut d = cx.draft(&format!("aki_{n}_bytes"), &format!("The CA SKI and the leaf AKI keyIdentifier have {n} bytes."));
        d.certs_der = vec![pki::issue(&cx.leaf_spec(&iss), &iss), ca_der];
        out.push(cx.finish(d));
    }
    // Missing and odd key identifiers.
    let mut s = cx.leaf_spec(&cx.us1);
    s.remove_ext("2.5.29.14");
    out.push(cx.finish(cx.under_us1("ski_missing", "The leaf has no SKI extension.", pki::issue(&s, &cx.us1))));
    let mut s = cx.leaf_spec(&cx.us1);
    s.remove_ext("2.5.29.35");
    out.push(cx.finish(cx.under_us1("aki_missing", "The leaf has no AKI extension.", pki::issue(&s, &cx.us1))));
    let mut s = cx.leaf_spec(&cx.us1);
    s.set_ext(Ext { oid: "2.5.29.35".into(), critical: false, value: Tlv::seq(vec![]) });
    out.push(cx.finish(cx.under_us1("aki_empty_sequence", "The leaf AKI is an empty SEQUENCE (no keyIdentifier).", pki::issue(&s, &cx.us1))));
    let mut s = cx.leaf_spec(&cx.us1);
    s.set_ext(Ext { oid: "2.5.29.35".into(), critical: false, value: Tlv::seq(vec![Tlv::raw(0x80, cx.us1.ski.clone()), Tlv::cons(0xa1, vec![Tlv::cons(0xa4, vec![Tlv::verbatim(cx.root.subject.clone())])]), Tlv::raw(0x82, vec![1])]) });
    out.push(cx.finish(cx.under_us1("aki_with_issuer_and_serial", "The leaf AKI has keyIdentifier, authorityCertIssuer and authorityCertSerialNumber.", pki::issue(&s, &cx.us1))));
    let mut s = cx.leaf_spec(&cx.us1);
    s.extensions.push(ext_ski(&[0xee; 20]));
    let mut d = cx.under_us1("ski_duplicate_extension", "The leaf has two SKI extensions. cert_id is the first one.", pki::issue(&s, &cx.us1));
    d.envelope = envelope(&cx.leaf_ski(), &cx.sig());
    out.push(cx.finish(d));
    let mut s = cx.leaf_spec(&cx.us1);
    s.extensions.push(ext_ski(&[0xee; 20]));
    let mut d = cx.under_us1("ski_duplicate_extension_second_id", "The leaf has two SKI extensions. cert_id is the second one.", pki::issue(&s, &cx.us1));
    d.envelope = envelope(&[0xee; 20], &cx.sig());
    out.push(cx.finish(d));
    out
}

// --- validity encodings and clock edges --------------------------------------

fn validity_group(cx: &Ctx) -> Vec<GroupCase> {
    // root_long -> CA (1970..9998) -> leaf (custom window).
    let subject = pki::name("Spike Edge CA (long validity)");
    let ski = pki::key_id(&cx.ca_keys[3].spki);
    let mut ca = Spec::ca("unused", cx.ca_keys[3].spki.clone(), &ski, &cx.root_long);
    ca.subject = subject.clone();
    ca.not_before = utc_time(WIDE_NOT_BEFORE);
    ca.not_after = gen_time(WIDE_NOT_AFTER);
    let ca_der = pki::issue(&ca, &cx.root_long);
    let iss = cx.ca_issuer(3, &subject, &ski);
    let mut out = vec![];
    let mut add = |name: &str, desc: &str, nb: Tlv, na: Tlv, time: u64, roots: Option<&str>| {
        let mut s = cx.leaf_spec(&iss);
        s.not_before = nb.clone();
        s.not_after = na.clone();
        let mut d = cx.draft(name, desc);
        d.certs_der = vec![pki::issue(&s, &iss), ca_der.clone()];
        d.roots = Some(vec![roots.unwrap_or("certs/edge/root_long_validity.der").into()]);
        d.time = Some(time);
        info(&mut d, "not_before_der_hex", hex::encode(nb.encode()));
        info(&mut d, "not_after_der_hex", hex::encode(na.encode()));
        out.push(cx.finish(d));
    };
    let t = |u: i64| pki::time(u);
    let wide = (utc_time(WIDE_NOT_BEFORE), gen_time(WIDE_NOT_AFTER));
    let n9999 = gen_time("99991231235959Z");
    add("validity_wide_1970_to_9998", "notBefore 1970-01-01T00:00:00Z (UTCTime), notAfter 9998-12-31T23:59:59Z (GeneralizedTime).", wide.0.clone(), wide.1.clone(), CORE_TIME, None);
    add("validity_not_before_1950_utc", "notBefore UTCTime 500101000000Z (1950-01-01), before the Unix epoch.", utc_time("500101000000Z"), wide.1.clone(), CORE_TIME, None);
    add("validity_not_before_1969_12_31_235959", "notBefore UTCTime 691231235959Z, one second before the Unix epoch.", utc_time("691231235959Z"), wide.1.clone(), CORE_TIME, None);
    add("validity_not_after_99991231235959z", "notAfter 99991231235959Z, the RFC 5280 value for no well-defined expiration date.", wide.0.clone(), n9999.clone(), CORE_TIME, None);
    add("validity_not_after_9999_12_30_220000", "notAfter 9999-12-30T22:00:00Z.", wide.0.clone(), gen_time("99991230220000Z"), CORE_TIME, None);
    add("validity_not_after_9999_12_30_220001", "notAfter 9999-12-30T22:00:01Z.", wide.0.clone(), gen_time("99991230220001Z"), CORE_TIME, None);
    add("validity_not_before_1949_generalized", "notBefore 1949-12-31T23:59:59Z as GeneralizedTime.", gen_time("19491231235959Z"), wide.1.clone(), CORE_TIME, None);
    add("validity_not_before_1950_generalized", "notBefore 1950-01-01 as GeneralizedTime. RFC 5280 requires UTCTime for 1950 to 2049.", gen_time("19500101000000Z"), wide.1.clone(), CORE_TIME, None);
    add("validity_not_after_2049_generalized", "notAfter 2049-12-31T23:59:59Z as GeneralizedTime. RFC 5280 requires UTCTime here.", wide.0.clone(), gen_time("20491231235959Z"), CORE_TIME, None);
    add("validity_not_after_utc_49_at_end", "notAfter UTCTime 491231235959Z (2049). The clock is exactly notAfter.", wide.0.clone(), utc_time("491231235959Z"), 2524607999, None);
    add("validity_not_after_utc_49_after_end", "notAfter UTCTime 491231235959Z (2049). The clock is notAfter + 1 s.", wide.0.clone(), utc_time("491231235959Z"), 2524608000, None);
    add("validity_not_after_utc_50_is_1950", "notAfter UTCTime 500101000000Z. This is 1950, not 2050, so the leaf is expired.", wide.0.clone(), utc_time("500101000000Z"), CORE_TIME, None);
    add("validity_not_before_2050_generalized_at_start", "notBefore 2050-01-01T00:00:00Z as GeneralizedTime. The clock is exactly notBefore.", gen_time("20500101000000Z"), wide.1.clone(), 2524608000, None);
    add("validity_not_before_2050_generalized_before_start", "notBefore 2050-01-01T00:00:00Z. The clock is notBefore - 1 s.", gen_time("20500101000000Z"), wide.1.clone(), 2524607999, None);
    add("validity_not_after_9999_at_end", "notAfter 9999-12-31T23:59:59Z. The clock is exactly notAfter (253402300799).", wide.0.clone(), n9999.clone(), 253402300799, None);
    add("validity_not_after_9998_at_end", "notAfter 9998-12-31T23:59:59Z. The clock is exactly notAfter (253370764799).", wide.0.clone(), wide.1.clone(), 253370764799, None);
    add("validity_not_after_9998_after_end", "notAfter 9998-12-31T23:59:59Z. The clock is notAfter + 1 s.", wide.0.clone(), wide.1.clone(), 253370764800, None);
    add("validity_not_after_2_31_minus_1_at_end", "notAfter 2038-01-19T03:14:07Z (2^31-1). The clock is exactly notAfter.", t(DEFAULT_NB), t((1 << 31) - 1), (1 << 31) - 1, None);
    add("validity_not_after_2_31_minus_1_after_end", "notAfter 2^31-1. The clock is 2^31.", t(DEFAULT_NB), t((1 << 31) - 1), 1 << 31, None);
    add("validity_not_before_2_31_before_start", "notBefore 2^31 (2038-01-19T03:14:08Z). The clock is 2^31-1.", t(1 << 31), wide.1.clone(), (1 << 31) - 1, None);
    add("validity_not_before_2_31_at_start", "notBefore 2^31. The clock is 2^31.", t(1 << 31), wide.1.clone(), 1 << 31, None);
    add("validity_not_after_2_32_at_end", "notAfter 2106-02-07T06:28:16Z (2^32). The clock is exactly notAfter.", t(DEFAULT_NB), t(1 << 32), 1 << 32, None);
    add("validity_not_after_2_32_after_end", "notAfter 2^32. The clock is 2^32 + 1.", t(DEFAULT_NB), t(1 << 32), (1 << 32) + 1, None);
    add("validity_not_after_2_32_minus_1_clock_2_32", "notAfter 2^32 - 1. The clock is 2^32. A 32-bit clock wraps to 0.", t(DEFAULT_NB), t((1 << 32) - 1), 1 << 32, None);
    add("validity_not_before_2_32_before_start", "notBefore 2^32. The clock is 2^32 - 1.", t(1 << 32), wide.1.clone(), (1 << 32) - 1, None);
    add("validity_not_before_at_start", "notBefore 2025-01-01. The clock is exactly notBefore.", t(DEFAULT_NB), t(DEFAULT_NA), DEFAULT_NB as u64, None);
    add("validity_not_before_minus_1", "notBefore 2025-01-01. The clock is notBefore - 1 s.", t(DEFAULT_NB), t(DEFAULT_NA), DEFAULT_NB as u64 - 1, None);
    add("validity_not_after_at_end", "notAfter 2034-01-01. The clock is exactly notAfter.", t(DEFAULT_NB), t(DEFAULT_NA), DEFAULT_NA as u64, None);
    add("validity_not_after_plus_1", "notAfter 2034-01-01. The clock is notAfter + 1 s.", t(DEFAULT_NB), t(DEFAULT_NA), DEFAULT_NA as u64 + 1, None);
    add("validity_zero_length_window", "notBefore = notAfter = 2026-12-01. The clock is the same second.", t(CORE_TIME as i64), t(CORE_TIME as i64), CORE_TIME, None);
    add("validity_not_before_after_not_after", "notBefore 2027-01-01 is after notAfter 2026-01-01.", t(1798761600), t(1767225600), CORE_TIME, None);
    add("validity_clock_0", "The leaf is valid 1970 to 9998. The clock is 0 (1970-01-01).", wide.0.clone(), wide.1.clone(), 0, None);
    add("validity_clock_2_53_div_1000", "The clock is 9007199254740 s (floor of 2^53/1000). Every X.509 time is before it.", wide.0.clone(), wide.1.clone(), 9007199254740, None);
    add("validity_clock_2_53_div_1000_plus_1", "The clock is 9007199254741 s (above 2^53/1000).", wide.0.clone(), wide.1.clone(), 9007199254741, None);
    add("validity_clock_i64_max_millis", "The clock is 9223372036854775 s, the largest value whose milliseconds fit in a signed 64-bit integer.", wide.0.clone(), wide.1.clone(), 9223372036854775, None);
    add("validity_clock_2_31_minus_1_short_anchor", "The leaf and CA are valid at 2^31-1, but the trusted root (certs/root.der) expired in 2034. webpki does not check anchor validity.", wide.0.clone(), wide.1.clone(), (1 << 31) - 1, Some("certs/root.der"));

    // Malformed time strings.
    let bad: Vec<(&str, &str, Tlv)> = vec![
        ("utc_no_seconds", "UTCTime without seconds (2501010000Z).", utc_time("2501010000Z")),
        ("utc_fraction", "UTCTime with a fraction (250101000000.5Z).", utc_time("250101000000.5Z")),
        ("utc_offset", "UTCTime with a +0000 offset, not Z.", utc_time("250101000000+0000")),
        ("utc_no_z", "UTCTime without Z.", utc_time("250101000000")),
        ("utc_lowercase_z", "UTCTime with a lower-case z.", utc_time("250101000000z")),
        ("generalized_fraction", "GeneralizedTime with a fraction (20250101000000.5Z).", gen_time("20250101000000.5Z")),
        ("generalized_offset", "GeneralizedTime with a +0000 offset.", gen_time("20250101000000+0000")),
        ("generalized_year_0000", "GeneralizedTime year 0000.", gen_time("00000101000000Z")),
        ("month_13", "UTCTime month 13.", utc_time("251301000000Z")),
        ("month_00", "UTCTime month 00.", utc_time("250001000000Z")),
        ("day_00", "UTCTime day 00.", utc_time("250100000000Z")),
        ("feb_29_2027", "UTCTime 2027-02-29 (not a leap year).", utc_time("270229000000Z")),
        ("feb_30_2028", "UTCTime 2028-02-30.", utc_time("280230000000Z")),
        ("hour_24", "UTCTime hour 24.", utc_time("250101240000Z")),
        ("second_60", "UTCTime second 60 (a leap second).", utc_time("250101000060Z")),
        ("non_digit", "UTCTime with a letter in the year (2a0101000000Z).", utc_time("2a0101000000Z")),
        ("utc_tag_with_generalized_body", "Tag UTCTime with a 15-character GeneralizedTime body.", utc_time("20250101000000Z")),
        ("generalized_tag_with_utc_body", "Tag GeneralizedTime with a 13-character UTCTime body.", gen_time("250101000000Z")),
    ];
    for (n, desc, tm) in bad {
        add(&format!("validity_not_before_{n}"), &format!("notBefore is {desc}"), tm, wide.1.clone(), CORE_TIME, None);
    }
    add("validity_feb_29_2028_valid", "notBefore UTCTime 2028-02-29 (a leap day). The clock is that second.", utc_time("280229000000Z"), wide.1.clone(), 1835395200, None);
    out
}

/// The notBefore of the long-validity root and CA. webpki rejects times before 1970.
const WIDE_NOT_BEFORE: &str = "700101000000Z";

/// The notAfter of the long-validity root and CA. libdd-rc cannot load 99991231235959Z.
const WIDE_NOT_AFTER: &str = "99981231235959Z";

const DEFAULT_NB: i64 = pki::DEFAULT_NOT_BEFORE;
const DEFAULT_NA: i64 = pki::DEFAULT_NOT_AFTER;

// --- chain length -------------------------------------------------------------

fn chain_group(cx: &Ctx) -> Vec<GroupCase> {
    let mut out = vec![];
    let subjects: Vec<Tlv> = (0..8).map(|i| pki::name(&format!("Spike Edge chain CA {}", i + 1))).collect();
    let skis: Vec<Vec<u8>> = (0..8).map(|i| pki::key_id(&cx.ca_keys[i].spki)).collect();
    // Builds root -> CA1 -> ... -> CAn -> leaf. `path_len` is set on CA1.
    let build = |n: usize, path_len: Option<u8>| -> Vec<Vec<u8>> {
        let mut certs = vec![];
        let mut issuer_subject = cx.root.subject.clone();
        let mut issuer_ski = cx.root.ski.clone();
        let mut issuer_key = clone_key(&cx.root.key);
        for i in 0..n {
            let iss = Issuer { subject: issuer_subject.clone(), ski: issuer_ski.clone(), key: issuer_key };
            let mut s = Spec::ca("unused", cx.ca_keys[i].spki.clone(), &skis[i], &iss);
            s.subject = subjects[i].clone();
            if i == 0 {
                if let Some(p) = path_len {
                    s.set_ext(ext_basic_constraints(true, Some(integer_raw(&[p]))));
                }
            }
            certs.push(pki::issue(&s, &iss));
            issuer_subject = subjects[i].encode();
            issuer_ski = skis[i].clone();
            issuer_key = clone_key(&cx.ca_keys[i]);
        }
        let iss = Issuer { subject: issuer_subject, ski: issuer_ski, key: issuer_key };
        certs.insert(0, pki::issue(&cx.leaf_spec(&iss), &iss));
        certs
    };
    for n in 1..=8 {
        let mut d = cx.draft(&format!("chain_{n}_intermediates"), &format!("root -> {n} CA certificates without pathLen -> leaf. libdd-rc allows at most 6 intermediates."));
        d.certs_der = build(n, None);
        out.push(cx.finish(d));
    }
    for (n, p) in [(3usize, 1u8), (3, 2), (6, 4), (6, 5)] {
        let mut d = cx.draft(&format!("chain_{n}_intermediates_top_pathlen_{p}"), &format!("root -> {n} CA certificates -> leaf. The top CA has pathLenConstraint {p}."));
        d.certs_der = build(n, Some(p));
        out.push(cx.finish(d));
    }
    // Two CAs whose AKIs name each other: the walk has a loop.
    let (sa, sb) = (pki::name("Spike Edge loop CA A"), pki::name("Spike Edge loop CA B"));
    let (ka, kb) = (pki::key_id(&cx.ca_keys[4].spki), pki::key_id(&cx.ca_keys[5].spki));
    let ia = cx.ca_issuer(4, &sa, &ka);
    let ib = cx.ca_issuer(5, &sb, &kb);
    let mut a = Spec::ca("unused", cx.ca_keys[4].spki.clone(), &ka, &ib);
    a.subject = sa.clone();
    let mut b = Spec::ca("unused", cx.ca_keys[5].spki.clone(), &kb, &ia);
    b.subject = sb.clone();
    let mut d = cx.draft("chain_loop_two_cas", "CA A is issued by CA B, and CA B by CA A. The leaf is under CA A. No path reaches the root.");
    d.certs_der = vec![pki::issue(&cx.leaf_spec(&ia), &ia), pki::issue(&a, &ib), pki::issue(&b, &ia)];
    out.push(cx.finish(d));
    let mut s = Spec::ca("unused", cx.ca_keys[4].spki.clone(), &ka, &ia);
    s.subject = sa.clone();
    let mut d = cx.draft("chain_self_issued_ca", "A CA whose AKI is its own SKI (self-signed, not trusted). The leaf is under it.");
    d.certs_der = vec![pki::issue(&cx.leaf_spec(&ia), &ia), pki::issue(&s, &ia)];
    out.push(cx.finish(d));
    let mut d = cx.draft("chain_leaf_issued_by_root", "The leaf is issued directly by the root (0 intermediates).");
    d.certs_der = vec![pki::issue(&cx.leaf_spec(&cx.root), &cx.root)];
    out.push(cx.finish(d));
    let _ = (&cx.root_der, &cx.us1_der, &cx.root_long_der);
    out
}

// --- payload size ---------------------------------------------------------------

fn payload_group(cx: &Ctx) -> Vec<GroupCase> {
    let leaf = pki::issue(&cx.leaf_spec(&cx.us1), &cx.us1);
    let mut out = vec![];
    for n in [1usize, 65535, 65536, 65537, 16777215, 16777216, 16777217] {
        let p = vec![0x61u8; n];
        let mut d = cx.under_us1(&format!("payload_{n}_bytes"), &format!("The payload is {n} bytes of 0x61 ('a')."), leaf.clone());
        d.payload = PayloadSrc::Repeat(0x61, n);
        d.envelope = envelope(&cx.leaf_ski(), &cx.leaf_key.sign(&p));
        out.push(cx.finish(d));
    }
    let p = vec![0x61u8; 65537];
    let mut d = cx.under_us1("payload_65537_bytes_signed_65536", "The payload is 65537 bytes, but the signature covers the first 65536 bytes.", leaf.clone());
    d.payload = PayloadSrc::Repeat(0x61, 65537);
    d.envelope = envelope(&cx.leaf_ski(), &cx.leaf_key.sign(&p[..65536]));
    out.push(cx.finish(d));
    let mut d = cx.under_us1("payload_empty_signed_one_byte", "The payload is empty, but the signature covers one 0x00 byte.", leaf);
    d.payload = PayloadSrc::File("payloads/empty.bin");
    d.envelope = envelope(&cx.leaf_ski(), &cx.leaf_key.sign(&[0]));
    out.push(cx.finish(d));
    out
}

fn main() {
    let dir: PathBuf = std::env::args().nth(1).unwrap_or_else(|| "response-signing/rc-detached".into()).into();
    let cx = Ctx::new(&dir);
    let groups: Vec<(&str, &str, Vec<GroupCase>)> = vec![
        ("edge-envelope.json", "edge-envelope: protobuf encodings of the DetachedSignature envelope (varints, lengths, field order, repeated, unknown and wrong-type fields, truncation).", envelope_group(&cx)),
        ("edge-der.json", "edge-der: DER length encodings in the leaf certificate and in the payload signature (long form, indefinite, past end).", der_group(&cx)),
        ("edge-integers.json", "edge-integers: INTEGER values of pathLenConstraint and serialNumber, and SKI and AKI lengths.", integer_group(&cx)),
        ("edge-validity.json", "edge-validity: UTCTime and GeneralizedTime encodings, and verification clocks at 32-bit, 2^53/1000 and window edges.", validity_group(&cx)),
        ("edge-ecdsa.json", "edge-ecdsa: payload signature values r and s at 0, n and n + r, high-s, and DER INTEGER forms.", ecdsa_group(&cx)),
        ("edge-chain.json", "edge-chain: chain length limits, pathLen on deep chains, and loops.", chain_group(&cx)),
        ("edge-payload.json", "edge-payload: payload sizes at 2^16 and 2^24.", payload_group(&cx)),
    ];
    for (file, desc, cases) in groups {
        let name = file.trim_end_matches(".json");
        let mut g = group(name, desc.split_once(": ").unwrap().1, cases);
        g.defaults.trusted_roots = vec!["certs/root.der".into()];
        let acc = g.cases.iter().filter(|c| c.expected == "accept").count();
        println!("{file}: {} cases ({acc} accept)", g.cases.len());
        write_group(&dir, file, &g);
    }
    let _ = json!({});
}
